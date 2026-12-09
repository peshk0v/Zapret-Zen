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
use zen_core::mirrors::{self, MirrorCache, RefreshStatus};
use zen_core::paths::AppPaths;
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
    fn corrupt_cache_is_ignored() {
        let paths = temp_paths("corrupt");
        std::fs::write(mirror_cache_path(&paths), b"{not json").unwrap();
        assert!(load_mirror_cache(&paths).is_none());
        assert_eq!(effective_mirrors(&paths), mirrors::default_mirrors());
        let _ = std::fs::remove_dir_all(paths.install_root);
    }
}
