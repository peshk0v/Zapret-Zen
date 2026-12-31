//! Runtime cache for macOS: `~/Library/Caches/Zapret-Zen`.
//!
//! The cache root holds active runtime generations (including `utunws2`) and
//! logs. The engine opens its privileged descriptors before dropping to the
//! desktop user, so the user-owned runtime tree does not need root chmods.

use std::path::{Path, PathBuf};

use crate::traits::{PlatformError, Result};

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
/// The runtime lives in the user's Library cache/profile and `utunws2` drops
/// to that user before reading Lua/lists, so no root chmod pass is needed.
pub fn prepare_runtime_directory(_root: &Path) -> Result<()> {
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
