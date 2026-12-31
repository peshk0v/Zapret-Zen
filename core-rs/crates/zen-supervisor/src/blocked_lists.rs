//! Download and refresh of the external blocked-address lists.
//!
//! Parsing and validation live in [`zen_core::blocked_lists`]. This module only
//! moves bytes (system `curl` via [`HttpClient`]), persists the analyzed lists
//! under `data_dir/blocked_lists` and refreshes the visible runtime. The
//! runtime builder merges those lists into `ipset-all.txt` / `ipset-exclude.txt`.

use std::path::PathBuf;
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};
use zen_core::blocked_lists::{
    self, LIST_SOURCES, ListSource, REFRESH_INTERVAL_SECONDS, SOURCE_BRANCH, SOURCE_REPO,
    SourceInput,
};
use zen_core::jsonio::{read_json_value, write_json_pretty};
use zen_core::lists;
use zen_platform::http::HttpClient;

use crate::protocol::ActionError;
use crate::supervisor::Supervisor;

/// Safety cap for a single downloaded text list (the largest upstream file is
/// well below this).
const MAX_LIST_BYTES: usize = 64 * 1024 * 1024;
const DOWNLOAD_CONNECT_SECS: u64 = 10;
const DOWNLOAD_MAX_SECS: u64 = 120;

fn unix_now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs() as i64)
        .unwrap_or(0)
}

impl Supervisor {
    pub fn blocked_lists_dir(&self) -> PathBuf {
        self.paths.data_dir.join("blocked_lists")
    }

    /// Download the upstream text lists (unless the cached state is fresh),
    /// analyze them and refresh the runtime lists.
    pub fn refresh_blocked_lists(&mut self, force: bool) -> Result<Value, ActionError> {
        let client = HttpClient::system().map_err(|error| ActionError::new(error.to_string()))?;
        self.refresh_blocked_lists_with(&client, force, unix_now())
    }

    /// Testable core: `force` skips the freshness check, `now` is Unix seconds.
    pub fn refresh_blocked_lists_with(
        &mut self,
        client: &HttpClient,
        force: bool,
        now: i64,
    ) -> Result<Value, ActionError> {
        let root = self.blocked_lists_dir();
        let state_path = root.join("state.json");
        let lists_dir = root.join("lists");
        let raw_dir = root.join("raw");
        let state = read_json_value(&state_path, Value::Object(serde_json::Map::new()));
        let fetched_at = state.get("fetched_at").and_then(Value::as_i64).unwrap_or(0);
        let lists_present = lists_dir.join("ipset-all.txt").is_file()
            && lists_dir.join("ipset-exclude.txt").is_file();
        if !force
            && fetched_at > 0
            && lists_present
            && now.saturating_sub(fetched_at) < REFRESH_INTERVAL_SECONDS
        {
            return Ok(json!({
                "updated": false,
                "reason": "fresh",
                "fetched_at": fetched_at,
                "blocked_count": state.get("blocked_count").cloned().unwrap_or(json!(0)),
                "whitelist_count": state.get("whitelist_count").cloned().unwrap_or(json!(0)),
            }));
        }

        let mut downloaded: Vec<(ListSource, String)> = Vec::with_capacity(LIST_SOURCES.len());
        for source in LIST_SOURCES {
            let mut last_error = String::new();
            let mut body: Option<String> = None;
            for url in blocked_lists::source_urls(&source) {
                match client.get_text_limited(
                    &url,
                    DOWNLOAD_CONNECT_SECS,
                    DOWNLOAD_MAX_SECS,
                    MAX_LIST_BYTES,
                ) {
                    Ok(text) => {
                        body = Some(text);
                        break;
                    }
                    Err(error) => last_error = error.to_string(),
                }
            }
            let Some(text) = body else {
                return Err(ActionError::new(format!(
                    "blocked lists: cannot download {}: {last_error}",
                    source.name
                )));
            };
            downloaded.push((source, text));
        }

        let inputs: Vec<SourceInput> = downloaded
            .iter()
            .map(|(source, text)| SourceInput {
                name: source.name.to_string(),
                category: source.category.to_string(),
                text: text.clone(),
            })
            .collect();
        let analysis =
            blocked_lists::analyze(&inputs).map_err(|error| ActionError::new(error.to_string()))?;
        if analysis.blocked.is_empty() && analysis.whitelist.is_empty() {
            return Err(ActionError::new(
                "blocked lists: analysis produced no entries",
            ));
        }

        std::fs::create_dir_all(&raw_dir)?;
        std::fs::create_dir_all(&lists_dir)?;
        for (source, text) in &downloaded {
            std::fs::write(raw_dir.join(format!("{}.txt", source.name)), text)?;
        }
        lists::write_list_lines(&lists_dir.join("ipset-all.txt"), &analysis.blocked)
            .map_err(|error| ActionError::new(error.to_string()))?;
        lists::write_list_lines(&lists_dir.join("ipset-exclude.txt"), &analysis.whitelist)
            .map_err(|error| ActionError::new(error.to_string()))?;

        let blocked_count = analysis.blocked_count;
        let whitelist_count = analysis.whitelist_count;
        let removed = analysis.blocked_removed_by_whitelist;
        let state = json!({
            "source": format!("{SOURCE_REPO}@{SOURCE_BRANCH}"),
            "fetched_at": now,
            "blocked_count": blocked_count,
            "whitelist_count": whitelist_count,
            "blocked_removed_by_whitelist": removed,
            "files": analysis.files,
        });
        write_json_pretty(&state_path, &state)
            .map_err(|error| ActionError::new(error.to_string()))?;

        // Apply the new lists right away. A running engine is asked to reload
        // its lists in place (no restart); otherwise only the visible runtime
        // is refreshed for the next start.
        let (reloaded, reload_error) = match self.reload_running_engine_lists() {
            Ok(reloaded) => (reloaded, None),
            Err(error) => (false, Some(error.to_string())),
        };
        let runtime_refreshed = if reloaded {
            true
        } else {
            self.rebuild_runtime().is_ok()
        };

        Ok(json!({
            "updated": true,
            "fetched_at": now,
            "blocked_count": blocked_count,
            "whitelist_count": whitelist_count,
            "blocked_removed_by_whitelist": removed,
            "files": state.get("files").cloned().unwrap_or(json!([])),
            "reloaded": reloaded,
            "reload_error": reload_error,
            "runtime_refreshed": runtime_refreshed,
        }))
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use crate::testing::FakePlatform;
    use std::os::unix::fs::PermissionsExt;
    use std::path::Path;
    use std::sync::atomic::{AtomicU64, Ordering};
    use zen_core::paths::AppPaths;

    const LIST_BODY: &str = r#"#!/bin/sh
url=""
for arg in "$@"; do url="$arg"; done
case "$url" in
  *text/ru-whitelist.txt*) printf '10.0.0.0/8\n2001:db8::/32\n' ;;
  *text/ru-blocked-community.txt*) printf '5.6.7.8/32\n10.0.0.0/8\n' ;;
  *text/re-filter.txt*) printf 'not-an-ip\n9.9.9.0/24\n' ;;
  *text/ru-blocked.txt*) printf '1.2.3.4/32\n' ;;
  *) exit 22 ;;
esac
"#;

    fn temp_root(tag: &str) -> PathBuf {
        static COUNTER: AtomicU64 = AtomicU64::new(0);
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let root = std::env::temp_dir().join(format!(
            "zen-blocked-lists-{tag}-{}-{id}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        root
    }

    fn fake_curl(root: &Path, name: &str, body: &str) -> PathBuf {
        let script = root.join(name);
        std::fs::write(&script, body).unwrap();
        let mut permissions = std::fs::metadata(&script).unwrap().permissions();
        permissions.set_mode(0o755);
        std::fs::set_permissions(&script, permissions).unwrap();
        script
    }

    #[test]
    fn refresh_downloads_analyzes_and_caches() {
        let root = temp_root("refresh");
        let script = fake_curl(&root, "curl", LIST_BODY);
        let client = HttpClient::with_curl(&script);
        let paths = AppPaths::portable(&root);
        let mut supervisor =
            Supervisor::with_platform(paths, Box::new(FakePlatform::new())).unwrap();

        let first = supervisor
            .refresh_blocked_lists_with(&client, false, 1_000_000)
            .unwrap();
        assert_eq!(first["updated"], json!(true));
        assert_eq!(first["blocked_count"], json!(3));
        assert_eq!(first["whitelist_count"], json!(2));
        assert_eq!(first["blocked_removed_by_whitelist"], json!(1));

        let blocked =
            std::fs::read_to_string(root.join("data/blocked_lists/lists/ipset-all.txt")).unwrap();
        assert_eq!(
            blocked.lines().collect::<Vec<_>>(),
            vec!["1.2.3.4/32", "5.6.7.8/32", "9.9.9.0/24"]
        );
        let whitelist =
            std::fs::read_to_string(root.join("data/blocked_lists/lists/ipset-exclude.txt"))
                .unwrap();
        assert_eq!(
            whitelist.lines().collect::<Vec<_>>(),
            vec!["10.0.0.0/8", "2001:db8::/32"]
        );
        let state = read_json_value(&root.join("data/blocked_lists/state.json"), Value::Null);
        assert_eq!(state["fetched_at"], json!(1_000_000));
        assert_eq!(state["files"][2]["invalid"], json!(1));

        let second = supervisor
            .refresh_blocked_lists_with(&client, false, 1_000_060)
            .unwrap();
        assert_eq!(second["updated"], json!(false));
        assert_eq!(second["reason"], json!("fresh"));

        let forced = supervisor
            .refresh_blocked_lists_with(&client, true, 1_000_060)
            .unwrap();
        assert_eq!(forced["updated"], json!(true));

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn failed_download_keeps_previous_lists() {
        let root = temp_root("failure");
        let good = fake_curl(&root, "curl-good", LIST_BODY);
        let bad = fake_curl(&root, "curl-bad", "#!/bin/sh\nexit 22\n");
        let paths = AppPaths::portable(&root);
        let mut supervisor =
            Supervisor::with_platform(paths, Box::new(FakePlatform::new())).unwrap();
        supervisor
            .refresh_blocked_lists_with(&HttpClient::with_curl(&good), false, 1_000_000)
            .unwrap();

        let error = supervisor
            .refresh_blocked_lists_with(&HttpClient::with_curl(&bad), true, 2_000_000)
            .unwrap_err();
        assert!(error.to_string().contains("cannot download"));
        let blocked =
            std::fs::read_to_string(root.join("data/blocked_lists/lists/ipset-all.txt")).unwrap();
        assert!(blocked.contains("1.2.3.4/32"));

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn refresh_hot_reloads_lists_in_a_running_engine() {
        let root = temp_root("hot-reload");
        let script = fake_curl(&root, "curl", LIST_BODY);
        let client = HttpClient::with_curl(&script);
        let paths = AppPaths::portable(&root);
        std::fs::create_dir_all(&paths.data_dir).unwrap();
        std::fs::write(
            paths.components_path(),
            r#"[{"id":"zapret","name":"Zapret","command":[]}]"#,
        )
        .unwrap();
        let base = paths.zapret_runtime(zen_core::paths::LINUX_RUNTIME_PACK);
        for folder in ["bin", "lists", "lua", "utils"] {
            std::fs::create_dir_all(base.join(folder)).unwrap();
        }
        std::fs::write(
            base.join("general.bat"),
            "\"%BIN%winws2.exe\" --wf-tcp-out=80,443 --filter-tcp=443 --new\n",
        )
        .unwrap();
        std::fs::write(base.join("bin").join("nfqws2"), b"").unwrap();

        let fake = FakePlatform::linux();
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let mut supervisor = Supervisor::with_platform(paths, Box::new(fake.clone())).unwrap();
        *fake.state.spawn_log.lock().unwrap() = Some((
            supervisor.paths.logs_dir.join("zapret.log"),
            "nfqws2: attached to queue 200".to_string(),
        ));

        let state = supervisor
            .start(zen_core::components::ZAPRET)
            .expect("start");
        assert_eq!(state.status, zen_core::components::STATUS_RUNNING);
        let pid = state.pid.expect("engine pid");

        let result = supervisor
            .refresh_blocked_lists_with(&client, false, 1_000_000)
            .unwrap();
        assert_eq!(result["updated"], json!(true));
        assert_eq!(result["reloaded"], json!(true));
        assert!(result["reload_error"].is_null());

        let reloads = fake.state.reloads.lock().unwrap();
        assert_eq!(reloads.len(), 1);
        assert_eq!(reloads[0].0, pid);
        assert!(reloads[0].1.ends_with("nfqws2"));
        drop(reloads);
        assert_eq!(
            supervisor.state(zen_core::components::ZAPRET).status,
            zen_core::components::STATUS_RUNNING
        );
        assert_eq!(fake.state.spawned.lock().unwrap().len(), 1);
        assert!(fake.state.terminated.lock().unwrap().is_empty());

        // The running runtime lists were updated in place for the reload.
        let active_lists: Vec<PathBuf> = std::fs::read_dir(&supervisor.paths.merged_runtime_dir)
            .unwrap()
            .flatten()
            .map(|entry| entry.path())
            .filter(|path| {
                path.file_name()
                    .and_then(|name| name.to_str())
                    .is_some_and(|name| name.starts_with("_active_"))
            })
            .map(|path| path.join("lists").join("ipset-all.txt"))
            .filter(|path| path.is_file())
            .collect();
        assert!(!active_lists.is_empty(), "active runtime lists not found");
        let any_updated = active_lists.iter().any(|path| {
            std::fs::read_to_string(path)
                .map(|text| text.lines().any(|line| line == "1.2.3.4/32"))
                .unwrap_or(false)
        });
        assert!(any_updated, "running runtime lists were not updated");

        let _ = std::fs::remove_dir_all(&root);
    }
}
