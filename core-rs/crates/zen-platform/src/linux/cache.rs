//! Runtime cache for the Linux engine.
//!
//! `nfqws2` drops privileges after start and loses `CAP_DAC_OVERRIDE`. A cache
//! under `~` is then unreadable unless every ancestor is world-executable, so a
//! system session uses `/var/cache/zapret` and checks `o+x` explicitly. A user
//! session uses `$XDG_CACHE_HOME/zapret`.
//!
//! Directories are created `0755`; lists are written `0644` (the daemon reads
//! them without root). A system-mode path under `$HOME` is refused unless
//! `ZAPRET_ZEN_ALLOW_HOME_CACHE=1` is set deliberately.

use std::path::{Path, PathBuf};

use std::os::unix::fs::PermissionsExt;

use crate::traits::{PlatformError, Result};

use super::privileges;

pub const SYSTEM_CACHE_ROOT: &str = "/var/cache/zapret";
pub const HOME_CACHE_OVERRIDE: &str = "ZAPRET_ZEN_ALLOW_HOME_CACHE";
const DIRECTORY_MODE: u32 = 0o755;
const FILE_MODE: u32 = 0o644;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CacheMode {
    /// Root/systemd service: the engine drops privileges after start.
    System,
    /// Desktop session: the engine runs as the same user.
    User,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CacheLayout {
    path: PathBuf,
    mode: CacheMode,
}

impl CacheLayout {
    pub fn system(path: impl Into<PathBuf>) -> Self {
        Self {
            path: path.into(),
            mode: CacheMode::System,
        }
    }

    pub fn user(path: impl Into<PathBuf>) -> Self {
        Self {
            path: path.into(),
            mode: CacheMode::User,
        }
    }

    /// Root lives in the system cache; everyone else in the XDG cache.
    pub fn for_current() -> Result<Self> {
        let home = home_dir();
        if privileges::current().is_root() {
            let path = PathBuf::from(SYSTEM_CACHE_ROOT);
            validate_system_path(&path, home.as_deref(), allow_home_cache())?;
            Ok(Self::system(path))
        } else {
            let path = user_cache_path(std::env::var_os("XDG_CACHE_HOME").map(PathBuf::from), home)
                .ok_or_else(|| {
                    PlatformError::Other(
                        "cannot choose a cache directory: set XDG_CACHE_HOME or HOME".to_string(),
                    )
                })?;
            Ok(Self::user(path))
        }
    }

    pub fn mode(&self) -> CacheMode {
        self.mode
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    /// Create the cache root and enforce the permissions the engine will see
    /// after dropping privileges.
    pub fn ensure(&self) -> Result<()> {
        if self.mode == CacheMode::System {
            validate_system_path(&self.path, home_dir().as_deref(), allow_home_cache())?;
        }
        std::fs::create_dir_all(&self.path).map_err(|error| {
            PlatformError::Other(format!(
                "cannot create cache directory {}: {error}",
                self.path.display()
            ))
        })?;
        set_mode(&self.path, DIRECTORY_MODE)?;
        if self.mode == CacheMode::System {
            check_world_executable(&self.path)?;
        }
        Ok(())
    }

    /// Harden a built runtime tree: directories `0755`, data files `0644`,
    /// executables `0755`, and (system mode) every ancestor `o+x`.
    pub fn prepare_tree(&self, root: &Path) -> Result<()> {
        if self.mode == CacheMode::System {
            check_world_executable(root)?;
        }
        prepare_tree(root)
    }
}

pub fn home_dir() -> Option<PathBuf> {
    std::env::var_os("HOME")
        .filter(|value| !value.is_empty())
        .map(PathBuf::from)
}

pub fn allow_home_cache() -> bool {
    std::env::var(HOME_CACHE_OVERRIDE)
        .map(|value| {
            matches!(
                value.trim().to_ascii_lowercase().as_str(),
                "1" | "true" | "yes" | "on"
            )
        })
        .unwrap_or(false)
}

pub fn user_cache_path(xdg_cache_home: Option<PathBuf>, home: Option<PathBuf>) -> Option<PathBuf> {
    let base = xdg_cache_home
        .filter(|path| !path.as_os_str().is_empty())
        .or_else(|| home.map(|home| home.join(".cache")))?;
    Some(base.join("zapret"))
}

/// A system cache must not live under `$HOME` without explicit consent.
pub fn validate_system_path(path: &Path, home: Option<&Path>, allow_home: bool) -> Result<()> {
    if allow_home {
        return Ok(());
    }
    let Some(home) = home else {
        return Ok(());
    };
    if path.starts_with(home) {
        return Err(PlatformError::Other(format!(
            "refusing the system cache inside the home directory: {}. \
             The engine drops privileges and cannot read {} (each parent needs o+x). \
             Use {SYSTEM_CACHE_ROOT} or set {HOME_CACHE_OVERRIDE}=1 if you really need a custom path.",
            path.display(),
            path.display()
        )));
    }
    Ok(())
}

/// Every directory on the way to `path` must be searchable by "others".
pub fn check_world_executable(path: &Path) -> Result<()> {
    for ancestor in path.ancestors() {
        if ancestor.as_os_str().is_empty() {
            continue;
        }
        let metadata = match std::fs::metadata(ancestor) {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
            Err(error) => {
                return Err(PlatformError::Other(format!(
                    "cannot inspect cache path {}: {error}",
                    ancestor.display()
                )));
            }
        };
        if !metadata.is_dir() {
            continue;
        }
        let mode = metadata.permissions().mode() & 0o777;
        if mode & 0o001 == 0 {
            return Err(PlatformError::Other(format!(
                "cache path is not readable after the engine drops privileges: {} has mode {:o}, \
                 missing o+x. Run `chmod o+x \"{}\"` on every parent or use {SYSTEM_CACHE_ROOT}.",
                ancestor.display(),
                mode,
                ancestor.display()
            )));
        }
    }
    Ok(())
}

/// Recursively set `0755` on directories and `0644` on data files. Files that
/// already have an executable bit (the engine binary) stay `0755`.
pub fn prepare_tree(root: &Path) -> Result<()> {
    let metadata = std::fs::metadata(root).map_err(|error| {
        PlatformError::Other(format!(
            "cannot inspect runtime {}: {error}",
            root.display()
        ))
    })?;
    if metadata.is_dir() {
        set_mode(root, DIRECTORY_MODE)?;
        let entries = std::fs::read_dir(root).map_err(|error| {
            PlatformError::Other(format!("cannot read runtime {}: {error}", root.display()))
        })?;
        for entry in entries {
            let entry = entry.map_err(|error| {
                PlatformError::Other(format!("cannot read runtime {}: {error}", root.display()))
            })?;
            prepare_tree(&entry.path())?;
        }
        return Ok(());
    }
    let mode = metadata.permissions().mode() & 0o777;
    let target = if mode & 0o111 != 0 {
        DIRECTORY_MODE
    } else {
        FILE_MODE
    };
    set_mode(root, target)
}

fn set_mode(path: &Path, mode: u32) -> Result<()> {
    let mut permissions = std::fs::metadata(path)
        .map_err(|error| {
            PlatformError::Other(format!("cannot inspect {}: {error}", path.display()))
        })?
        .permissions();
    permissions.set_mode(mode);
    std::fs::set_permissions(path, permissions).map_err(|error| {
        PlatformError::Other(format!(
            "cannot set mode {mode:o} on {}: {error}",
            path.display()
        ))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static COUNTER: AtomicU64 = AtomicU64::new(0);

    fn temp_root(tag: &str) -> PathBuf {
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let root =
            std::env::temp_dir().join(format!("zen-linux-cache-{tag}-{}-{id}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).expect("temp root");
        root
    }

    fn chmod(path: &Path, mode: u32) {
        let mut permissions = std::fs::metadata(path).unwrap().permissions();
        permissions.set_mode(mode);
        std::fs::set_permissions(path, permissions).unwrap();
    }

    #[test]
    fn a_system_cache_under_home_is_rejected_with_an_o_x_hint() {
        let home = temp_root("home");
        let cache = home.join(".cache").join("zapret");
        let error = validate_system_path(&cache, Some(&home), false).unwrap_err();
        let message = error.to_string();
        assert!(message.contains("o+x"), "{message}");
        assert!(message.contains("home directory"), "{message}");
        let _ = std::fs::remove_dir_all(home);
    }

    #[test]
    fn explicit_consent_allows_a_home_cache() {
        let home = temp_root("consent");
        let cache = home.join(".cache").join("zapret");
        assert!(validate_system_path(&cache, Some(&home), true).is_ok());
        let _ = std::fs::remove_dir_all(home);
    }

    #[test]
    fn a_parent_without_o_x_is_named_in_the_error() {
        let home = temp_root("private-home");
        let cache = home.join("cache");
        std::fs::create_dir_all(&cache).unwrap();
        chmod(&home, 0o700);
        chmod(&cache, 0o755);
        let error = check_world_executable(&cache).unwrap_err();
        let message = error.to_string();
        assert!(message.contains("o+x"), "{message}");
        assert!(message.contains("private-home"), "{message}");
        let _ = std::fs::remove_dir_all(home);
    }

    #[test]
    fn world_executable_paths_pass() {
        let root = temp_root("public");
        let cache = root.join("zapret");
        std::fs::create_dir_all(&cache).unwrap();
        chmod(&root, 0o755);
        chmod(&cache, 0o755);
        assert!(check_world_executable(&cache).is_ok());
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn prepare_tree_makes_dirs_and_files_readable_by_the_engine() {
        let root = temp_root("tree");
        let bin = root.join("bin");
        let lists = root.join("lists");
        std::fs::create_dir_all(&bin).unwrap();
        std::fs::create_dir_all(&lists).unwrap();
        std::fs::write(bin.join("nfqws2"), b"#!/bin/sh\n").unwrap();
        std::fs::write(lists.join("list-general.txt"), b"example.com\n").unwrap();
        chmod(&bin, 0o700);
        chmod(&lists, 0o700);
        chmod(&bin.join("nfqws2"), 0o700);
        chmod(&lists.join("list-general.txt"), 0o600);

        prepare_tree(&root).unwrap();

        assert_eq!(
            std::fs::metadata(&bin).unwrap().permissions().mode() & 0o777,
            0o755
        );
        assert_eq!(
            std::fs::metadata(&lists).unwrap().permissions().mode() & 0o777,
            0o755
        );
        assert_eq!(
            std::fs::metadata(bin.join("nfqws2"))
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o755
        );
        assert_eq!(
            std::fs::metadata(lists.join("list-general.txt"))
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o644
        );
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn user_cache_path_prefers_xdg_then_home() {
        assert_eq!(
            user_cache_path(Some(PathBuf::from("/xdg")), Some(PathBuf::from("/home/u"))),
            Some(PathBuf::from("/xdg/zapret"))
        );
        assert_eq!(
            user_cache_path(None, Some(PathBuf::from("/home/u"))),
            Some(PathBuf::from("/home/u/.cache/zapret"))
        );
        assert_eq!(user_cache_path(None, None), None);
    }
}
