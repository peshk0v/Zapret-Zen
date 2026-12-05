//! Runtime cache for macOS: `~/Library/Caches/Zapret-Zen`.
//!
//! The engine is not supported on macOS, so `prepare_runtime_directory` is a
//! no-op that leaves the built runtime tree untouched. The cache root still
//! exists because the sidecar and the tg-ws-proxy component write logs and small
//! artefacts there.

use std::path::{Path, PathBuf};

use crate::traits::{PlatformError, Result};

use super::engine;

/// Directory name under `~/Library/Caches`.
pub const CACHE_DIR_NAME: &str = "Zapret-Zen";

/// Resolve the cache root from an explicit home directory (injected by tests).
pub fn cache_root_for_home(home: &Path) -> PathBuf {
    home.join("Library").join("Caches").join(CACHE_DIR_NAME)
}

/// Resolve the cache root from the process environment.
///
/// Returns `None` when neither `HOME` nor `$USER` is available — the caller then
/// reports a clear error rather than guessing a path.
pub fn runtime_cache_root() -> Option<PathBuf> {
    home_dir().map(|home| cache_root_for_home(&home))
}

pub fn home_dir() -> Option<PathBuf> {
    std::env::var_os("HOME")
        .filter(|value| !value.is_empty())
        .map(PathBuf::from)
}

/// Create the cache root from the process environment, returning the path.
pub fn ensure_cache_root() -> Result<PathBuf> {
    let home = home_dir().ok_or_else(|| {
        PlatformError::Other(
            "cannot choose a cache directory on macOS: HOME is not set".to_string(),
        )
    })?;
    ensure_for_home(&home)
}

/// Create the cache root under an explicit home directory (testable seam).
pub fn ensure_for_home(home: &Path) -> Result<PathBuf> {
    let root = cache_root_for_home(home);
    std::fs::create_dir_all(&root).map_err(|error| {
        PlatformError::Other(format!(
            "cannot create cache directory {}: {error}",
            root.display()
        ))
    })?;
    Ok(root)
}

/// Mark the built runtime tree as usable by the engine.
///
/// There is no macOS engine, so this is a no-op: nothing is chmod-ed and no
/// files are touched. It exists so the supervisor stays platform-neutral.
pub fn prepare_runtime_directory(_root: &Path) -> Result<()> {
    if engine::engine_supported() {
        // A future macOS engine would need `0755` here; until then there is
        // nothing to prepare.
        return Err(engine::capture_unsupported());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static COUNTER: AtomicU64 = AtomicU64::new(0);

    fn temp_home(tag: &str) -> PathBuf {
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let path =
            std::env::temp_dir().join(format!("zen-macos-home-{tag}-{}-{id}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(&path).unwrap();
        path
    }

    #[test]
    fn cache_root_is_under_library_caches() {
        let home = PathBuf::from("/Users/alice");
        assert_eq!(
            cache_root_for_home(&home),
            PathBuf::from("/Users/alice/Library/Caches/Zapret-Zen")
        );
    }

    #[test]
    fn ensure_for_home_creates_the_injected_directory() {
        let home = temp_home("ensure");
        let root = ensure_for_home(&home).unwrap();
        assert_eq!(root, cache_root_for_home(&home));
        assert!(root.is_dir());
        let _ = std::fs::remove_dir_all(home);
    }

    #[test]
    fn prepare_runtime_directory_is_a_noop_without_an_engine() {
        let home = temp_home("prepare");
        let tree = home.join("runtime");
        std::fs::create_dir_all(&tree).unwrap();
        // No engine on macOS: the call succeeds and touches nothing.
        prepare_runtime_directory(&tree).unwrap();
        let _ = std::fs::remove_dir_all(home);
    }
}
