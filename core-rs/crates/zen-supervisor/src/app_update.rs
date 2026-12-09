//! Application self-update orchestration.
//!
//! This module owns the pieces that are not pure domain logic:
//!
//! * the background refresh of the dynamic mirror registry
//!   (`update_mirrors.json`), and
//! * the cache fallback used when the registry is unreachable or invalid.
//!
//! The registry only selects *where* releases are fetched from. SHA-256
//! verification is always driven by the release metadata/`SHA256SUMS.txt`, so a
//! mirror entry can never disable it. A failed refresh is silent: the app keeps
//! running on the cache, then on the built-in list.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};
use zen_core::install::{InstallMethod, TargetArch};
use zen_core::mirrors::{self, MirrorCache, MirrorKind, RefreshStatus};
use zen_core::paths::AppPaths;
use zen_core::updates::{self, ReleaseEntry};
use zen_platform::http::HttpClient;

/// Short timeouts so a blocked registry host cannot linger in the background.
pub const MIRROR_CONNECT_TIMEOUT_SECS: u64 = 6;
pub const MIRROR_REQUEST_TIMEOUT_SECS: u64 = 12;
/// Diagnostic log of registry refreshes (never user-facing).
pub const MIRROR_LOG_FILE: &str = "update_mirrors.log";

/// `cache/update_mirrors_cache.json`.
pub fn mirror_cache_path(paths: &AppPaths) -> PathBuf {
    paths.cache_dir.join(mirrors::CACHE_FILE)
}

/// Load the accepted registry; a missing or corrupt cache is `None`.
pub fn load_mirror_cache(paths: &AppPaths) -> Option<MirrorCache> {
    let text = std::fs::read_to_string(mirror_cache_path(paths)).ok()?;
    let value: Value = serde_json::from_str(text.trim_start_matches('\u{feff}')).ok()?;
    MirrorCache::from_json(&value)
}

/// Persist the accepted registry atomically (`write` + `rename`).
pub fn write_mirror_cache(paths: &AppPaths, cache: &MirrorCache) -> std::io::Result<()> {
    let path = mirror_cache_path(paths);
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let mut bytes = serde_json::to_vec_pretty(&cache.to_json())
        .map_err(|error| std::io::Error::other(error.to_string()))?;
    bytes.push(b'\n');
    atomic_write(&path, &bytes)
}

/// `cache/installed_build_stamp.json` (`_INSTALL_BUILD_STAMP_FILE`).
pub const BUILD_STAMP_FILE: &str = "installed_build_stamp.json";
/// Timeouts and size caps for the release metadata requests.
const META_CONNECT_TIMEOUT_SECS: u64 = 6;
const META_REQUEST_TIMEOUT_SECS: u64 = 12;
const MAX_JSON_BYTES: usize = 8 * 1024 * 1024;
const MAX_HTML_BYTES: usize = 4 * 1024 * 1024;
const MAX_ATOM_BYTES: usize = 2 * 1024 * 1024;

/// Inputs for one application update check.
#[derive(Debug, Clone, Copy)]
pub struct CheckRequest<'a> {
    pub current_version: &'a str,
    pub update_branch: &'a str,
    pub force: bool,
    pub method: InstallMethod,
    pub arch: TargetArch,
}

/// Current time as epoch seconds.
pub fn now_epoch() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs() as i64)
        .unwrap_or(0)
}

/// Time the running build was installed (`_installed_build_timestamp`).
pub fn installed_build_timestamp(paths: &AppPaths) -> Option<i64> {
    let stamp = paths.cache_dir.join(BUILD_STAMP_FILE);
    if let Ok(text) = std::fs::read_to_string(stamp) {
        if let Ok(value) = serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')) {
            let installed_at = value
                .get("installed_at")
                .map(zen_core::jsonio::python_str)
                .unwrap_or_default();
            if let Some(parsed) = updates::parse_github_datetime(&installed_at) {
                return Some(parsed);
            }
        }
    }
    let executable = std::env::current_exe().ok()?;
    let modified = std::fs::metadata(executable).ok()?.modified().ok()?;
    modified
        .duration_since(UNIX_EPOCH)
        .ok()
        .map(|duration| duration.as_secs() as i64)
}

fn read_check_cache(paths: &AppPaths) -> Option<Value> {
    let text = std::fs::read_to_string(updates::cache_path(paths)).ok()?;
    serde_json::from_str(text.trim_start_matches('\u{feff}')).ok()
}

fn write_check_cache(paths: &AppPaths, payload: &Value) -> std::io::Result<()> {
    let path = updates::cache_path(paths);
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let mut bytes = serde_json::to_vec_pretty(payload)
        .map_err(|error| std::io::Error::other(error.to_string()))?;
    bytes.push(b'\n');
    atomic_write(&path, &bytes)
}

/// Remember a check result in `app_update_check.json` when the status is
/// terminal (`available`/`up-to-date`).
fn finish(paths: &AppPaths, result: Value, branch: &str, now: i64) -> Value {
    if let Some(payload) = updates::cache_payload(&result, branch, now) {
        let _ = write_check_cache(paths, &payload);
    }
    result
}

/// Check GitHub/SourceForge/Codeberg (and the Atom fallback) for a newer app.
///
/// The cache is consulted first unless `force`; on total failure a stale cache
/// result is returned, otherwise a normal `status=error` object. This never
/// panics and never shows UI: the caller decides whether to surface the result.
pub fn check_app_update(
    paths: &AppPaths,
    request: &CheckRequest<'_>,
    progress: &mut dyn FnMut(&str, &str),
) -> Value {
    let now = now_epoch();
    let cache = read_check_cache(paths);
    if !request.force {
        if let Some(cache) = cache.as_ref() {
            if let Some(result) = updates::cached_check_result(
                cache,
                request.current_version,
                request.update_branch,
                false,
                now,
            ) {
                return result;
            }
        }
    }

    let installed = installed_build_timestamp(paths);
    let include_prerelease = updates::channel_includes_prerelease(request.update_branch);
    let mut errors: Vec<String> = Vec::new();
    if let Ok(client) = HttpClient::system() {
        for mirror in effective_mirrors(paths) {
            progress(&format!("check-{}", mirror.kind.as_str()), &mirror.id);
            match mirror.kind {
                MirrorKind::GitHub | MirrorKind::Codeberg => {
                    let source = if mirror.kind == MirrorKind::Codeberg {
                        "codeberg"
                    } else {
                        ""
                    };
                    match fetch_release_json(&client, &mirror.api) {
                        Ok(payload) => {
                            let parsed =
                                updates::parse_release_payload(&payload, include_prerelease);
                            if parsed.is_empty() {
                                errors.push(format!("{}: no releases", mirror.id));
                                continue;
                            }
                            let result = updates::compose_from_parsed(
                                &parsed,
                                request.current_version,
                                request.method,
                                request.arch,
                                installed,
                                source,
                            );
                            return finish(paths, result, request.update_branch, now);
                        }
                        Err(error) => errors.push(format!("{}: {error}", mirror.id)),
                    }
                }
                MirrorKind::SourceForge => {
                    let page = format!("{}/files/", mirror.project_url.trim_end_matches('/'));
                    match client.get_text_limited(
                        &page,
                        META_CONNECT_TIMEOUT_SECS,
                        META_REQUEST_TIMEOUT_SECS,
                        MAX_HTML_BYTES,
                    ) {
                        Ok(html) => {
                            if let Some(result) = updates::compose_sourceforge_result(
                                &html,
                                request.current_version,
                                request.method,
                                request.arch,
                                include_prerelease,
                            ) {
                                return finish(paths, result, request.update_branch, now);
                            }
                            errors.push("sourceforge: no versions".to_string());
                        }
                        Err(error) => errors.push(format!("sourceforge: {error}")),
                    }
                }
            }
        }

        progress("check-github-fallback", "");
        if let Ok(text) = client.get_text_limited(
            updates::ATOM_FEED,
            META_CONNECT_TIMEOUT_SECS,
            META_REQUEST_TIMEOUT_SECS,
            MAX_ATOM_BYTES,
        ) {
            let mut entries = updates::normalize_atom_entries(&text);
            if !include_prerelease {
                entries
                    .retain(|entry: &ReleaseEntry| !updates::is_prerelease_version(&entry.version));
            }
            if !entries.is_empty() {
                let result = updates::compose_atom_result(
                    &entries,
                    request.current_version,
                    request.method,
                    request.arch,
                    installed,
                );
                return finish(paths, result, request.update_branch, now);
            }
        }
    } else {
        errors.push("curl is not available".to_string());
    }

    if let Some(cache) = cache.as_ref() {
        if let Some(result) = updates::cached_check_result(
            cache,
            request.current_version,
            request.update_branch,
            true,
            now,
        ) {
            return result;
        }
    }
    json!({
        "status": "error",
        "current_version": request.current_version,
        "latest_version": request.current_version,
        "error": updates::friendly_network_error("other"),
        "html_url": format!("{}/releases", updates::REPO_URL),
        "releases": [],
        "install_method": request.method.as_str(),
        "managed_by_package_manager": request.method.managed_by_package_manager(),
        "self_update_allowed": request.method.self_update_allowed(),
        "_debug": errors,
    })
}

fn fetch_release_json(client: &HttpClient, url: &str) -> Result<Value, String> {
    let text = client
        .get_text_limited(
            url,
            META_CONNECT_TIMEOUT_SECS,
            META_REQUEST_TIMEOUT_SECS,
            MAX_JSON_BYTES,
        )
        .map_err(|error| error.to_string())?;
    let text = text.trim_start_matches('\u{feff}');
    if text.trim().is_empty() {
        return Err("empty response".to_string());
    }
    serde_json::from_str(text).map_err(|error| format!("invalid JSON: {error}"))
}

fn atomic_write(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    let temporary = path.with_extension(format!("tmp-{}", std::process::id()));
    {
        let mut file = std::fs::File::create(&temporary)?;
        file.write_all(bytes)?;
        file.flush()?;
        file.sync_all()?;
    }
    std::fs::rename(&temporary, path)
}

/// Mirrors to query now: accepted cache first, then built-in fallbacks.
pub fn effective_mirrors(paths: &AppPaths) -> Vec<mirrors::Mirror> {
    let cache = load_mirror_cache(paths);
    mirrors::effective_mirrors(cache.as_ref())
}

/// Refresh the registry from the primary URL and the CDN fallback.
///
/// Never returns an error to the caller: offline, blocked and malformed
/// responses are recorded in the debug log and the previous state is kept.
pub fn refresh_update_mirrors(paths: &AppPaths) -> Value {
    let previous = load_mirror_cache(paths);
    let urls = vec![
        mirrors::PRIMARY_URL.to_string(),
        mirrors::FALLBACK_URL.to_string(),
    ];
    let client = HttpClient::system();
    let outcome = mirrors::refresh_from(&urls, previous.as_ref(), |url| {
        let client = client.as_ref().map_err(ToString::to_string)?;
        client
            .get_text_limited(
                url,
                MIRROR_CONNECT_TIMEOUT_SECS,
                MIRROR_REQUEST_TIMEOUT_SECS,
                mirrors::MAX_FILE_BYTES,
            )
            .map(String::into_bytes)
            .map_err(|error| error.to_string())
    });
    let write_error = if outcome.should_write() {
        match outcome.cache.as_ref() {
            Some(cache) => write_mirror_cache(paths, cache)
                .err()
                .map(|error| error.to_string()),
            None => None,
        }
    } else {
        None
    };
    let effective = outcome.effective_mirrors(previous.as_ref());
    append_log(paths, &outcome, &effective, write_error.as_deref());
    let error_text = write_error.or_else(|| {
        if outcome.error.is_empty() {
            None
        } else {
            Some(outcome.error.clone())
        }
    });
    json!({
        "status": outcome.status.as_str(),
        "changed": outcome.status == RefreshStatus::Updated,
        "source": outcome.source,
        "mirrors": effective
            .iter()
            .map(|mirror| json!({
                "id": mirror.id,
                "kind": mirror.kind.as_str(),
                "enabled": mirror.enabled,
            }))
            .collect::<Vec<_>>(),
        "warnings": outcome.warnings,
        "error": error_text,
    })
}

fn append_log(
    paths: &AppPaths,
    outcome: &mirrors::RefreshOutcome,
    effective: &[mirrors::Mirror],
    write_error: Option<&str>,
) {
    let line = format!(
        "[{}] mirrors refresh: status={} source={} enabled={} warnings={} error={} write_error={}",
        timestamp(),
        outcome.status.as_str(),
        outcome.source.as_deref().unwrap_or("-"),
        effective.len(),
        outcome.warnings.len(),
        if outcome.error.is_empty() {
            "-"
        } else {
            outcome.error.as_str()
        },
        write_error.unwrap_or("-"),
    );
    let path = paths.logs_dir.join(MIRROR_LOG_FILE);
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if let Ok(mut file) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
    {
        let _ = writeln!(file, "{line}");
    }
}

fn timestamp() -> String {
    let seconds = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs())
        .unwrap_or(0);
    zen_core::updates::format_epoch(seconds as i64, true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use zen_core::paths::AppPaths;

    fn temp_paths(tag: &str) -> AppPaths {
        let root = std::env::temp_dir().join(format!(
            "zen-mirrors-{tag}-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        let paths = AppPaths::portable(&root);
        paths.ensure_layout().unwrap();
        paths
    }

    fn sample_cache() -> MirrorCache {
        let bytes = include_str!("../../../../update_mirrors.json");
        let parsed = mirrors::parse(bytes.as_bytes()).unwrap();
        MirrorCache::from_parsed(&parsed, bytes.as_bytes())
    }

    #[test]
    fn cache_roundtrips_through_atomic_write() {
        let paths = temp_paths("roundtrip");
        let cache = sample_cache();
        write_mirror_cache(&paths, &cache).unwrap();
        assert_eq!(load_mirror_cache(&paths).unwrap(), cache);
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn missing_cache_falls_back_to_builtins() {
        let paths = temp_paths("missing");
        assert!(load_mirror_cache(&paths).is_none());
        assert_eq!(effective_mirrors(&paths), mirrors::default_mirrors());
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn installed_build_stamp_is_read_from_the_cache() {
        let paths = temp_paths("stamp");
        let stamp = paths.cache_dir.join(BUILD_STAMP_FILE);
        std::fs::write(
            &stamp,
            br#"{"installed_at":"2024-01-01T00:00:00+00:00","exe_mtime":"x"}"#,
        )
        .unwrap();
        assert_eq!(
            installed_build_timestamp(&paths),
            Some(zen_core::updates::parse_github_datetime("2024-01-01T00:00:00Z").unwrap())
        );
        std::fs::write(&stamp, b"{broken").unwrap();
        // Falls back to the executable mtime, which is always present here.
        assert!(installed_build_timestamp(&paths).is_some());
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn corrupt_cache_is_ignored() {
        let paths = temp_paths("corrupt");
        std::fs::write(mirror_cache_path(&paths), b"{not json").unwrap();
        assert!(load_mirror_cache(&paths).is_none());
        assert_eq!(effective_mirrors(&paths), mirrors::default_mirrors());
        let _ = std::fs::remove_dir_all(paths.install_root);
    }
}
