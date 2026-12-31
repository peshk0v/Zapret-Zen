//! Filesystem layout, mirroring `zapret_zen.domain.models.AppPaths`.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::error::Result;

/// Windows engine pack shipped in the repository.
pub const WINDOWS_RUNTIME_PACK: &str = "zapret-discord-youtube";
/// Linux engine pack: `nfqws2`, Lua libraries and lists, built by
/// `scripts/build_nfqws2.sh`.
pub const LINUX_RUNTIME_PACK: &str = "zapret2-linux";
/// macOS engine pack: `utunws2`, Lua libraries, lists and helper data, built by
/// `scripts/build_macos_utunws2.sh` and staged by `scripts/package_macos.py`.
pub const MACOS_RUNTIME_PACK: &str = "zapret2-macos";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AppPaths {
    pub install_root: PathBuf,
    pub core_dir: PathBuf,
    pub runtime_dir: PathBuf,
    pub configs_dir: PathBuf,
    pub default_packs_dir: PathBuf,
    pub mods_dir: PathBuf,
    pub merged_runtime_dir: PathBuf,
    pub backups_dir: PathBuf,
    pub cache_dir: PathBuf,
    pub logs_dir: PathBuf,
    pub data_dir: PathBuf,
    pub ui_assets_dir: PathBuf,
    pub themes_dir: PathBuf,
    pub is_portable: bool,
}

impl AppPaths {
    pub fn new(install_root: impl Into<PathBuf>, data_root: impl Into<PathBuf>) -> Self {
        let install_root: PathBuf = install_root.into();
        let data_root: PathBuf = data_root.into();
        Self {
            core_dir: install_root.join("core"),
            runtime_dir: install_root.join("runtime"),
            configs_dir: install_root.join("configs"),
            default_packs_dir: install_root.join("default_packs"),
            mods_dir: install_root.join("mods"),
            merged_runtime_dir: install_root.join("merged_runtime"),
            ui_assets_dir: install_root.join("ui_assets"),
            themes_dir: install_root.join("themes"),
            backups_dir: data_root.join("backups"),
            cache_dir: data_root.join("cache"),
            logs_dir: data_root.join("logs"),
            data_dir: data_root.join("data"),
            is_portable: data_root.starts_with(&install_root),
            install_root,
        }
    }

    /// Portable / development layout: state lives inside the install directory.
    pub fn portable(install_root: impl Into<PathBuf>) -> Self {
        let install_root = install_root.into();
        Self::new(install_root.clone(), install_root)
    }

    /// Installed layout: state lives in the per-user data directory.
    ///
    /// On Linux the package directory is read-only, so runtime/configs/mods
    /// and state live in `~/.zapret-zen`. On macOS state lives in
    /// `~/Library/Application Support/Zapret-Zen`, cache in
    /// `~/Library/Caches/Zapret-Zen` and logs in `~/Library/Logs/Zapret-Zen`,
    /// matching the Python bootstrap. Windows keeps them next to the
    /// executable and only stores state in `%APPDATA%`.
    pub fn installed(install_root: impl Into<PathBuf>) -> Self {
        let install_root = install_root.into();
        let data_root = user_data_root(&install_root);
        #[cfg(target_os = "windows")]
        {
            Self::new(install_root, data_root)
        }
        #[cfg(not(target_os = "windows"))]
        {
            let cache_dir = user_cache_root(&install_root);
            let logs_dir = user_logs_root(&install_root);
            Self {
                core_dir: install_root.join("core"),
                runtime_dir: data_root.join("runtime"),
                configs_dir: data_root.join("configs"),
                default_packs_dir: data_root.join("default_packs"),
                mods_dir: data_root.join("mods"),
                merged_runtime_dir: data_root.join("merged_runtime"),
                ui_assets_dir: install_root.join("ui_assets"),
                themes_dir: data_root.join("themes"),
                backups_dir: data_root.join("backups"),
                cache_dir,
                logs_dir,
                data_dir: data_root.join("data"),
                is_portable: false,
                install_root,
            }
        }
    }

    /// Root of the repository/bundle `strategies/` directory.
    pub fn strategies_dir(&self) -> PathBuf {
        self.install_root.join("strategies")
    }

    /// Directory that holds the built-in strategies of a runtime pack.
    pub fn strategy_pack(&self, runtime_pack: &str) -> PathBuf {
        let name = match runtime_pack {
            LINUX_RUNTIME_PACK => "zapret2-linux",
            // The POSIX engine pack shares the nfqws2 strategy set: the macOS
            // pack adds utun/BPF transport and uses the same zapret2 args/Lua.
            MACOS_RUNTIME_PACK => "zapret2-linux",
            _ => "zapret",
        };
        self.strategies_dir().join(name)
    }

    pub fn settings_path(&self) -> PathBuf {
        self.data_dir.join("settings.json")
    }

    pub fn components_path(&self) -> PathBuf {
        self.data_dir.join("components.json")
    }

    pub fn installed_mods_path(&self) -> PathBuf {
        self.data_dir.join("installed_mods.json")
    }

    pub fn merge_state_path(&self) -> PathBuf {
        self.data_dir.join("merge_state.json")
    }

    pub fn overrides_path(&self) -> PathBuf {
        self.data_dir.join("file_overrides.json")
    }

    /// Base runtime of the platform selected by the caller.
    pub fn zapret_runtime(&self, pack: &str) -> PathBuf {
        self.runtime_dir.join(pack)
    }

    /// Windows pack, kept for the Python facade and the parity fixtures.
    pub fn base_zapret_runtime(&self) -> PathBuf {
        self.zapret_runtime(WINDOWS_RUNTIME_PACK)
    }

    pub fn tg_ws_proxy_runtime(&self) -> PathBuf {
        self.runtime_dir.join("tg-ws-proxy")
    }

    /// Create every directory the Python bootstrap creates today.
    pub fn ensure_layout(&self) -> Result<()> {
        for dir in self.directories() {
            match std::fs::create_dir_all(dir) {
                Ok(()) => {}
                // The package directory is read-only in system installs; its
                // bundled runtime/assets are used as-is, so only the profile
                // directories under the data root need to be created.
                Err(error) if error.kind() == std::io::ErrorKind::PermissionDenied => {}
                Err(error) => return Err(crate::error::CoreError::io(dir, error)),
            }
        }
        Ok(())
    }

    pub fn directories(&self) -> Vec<&Path> {
        vec![
            self.core_dir.as_path(),
            self.runtime_dir.as_path(),
            self.configs_dir.as_path(),
            self.default_packs_dir.as_path(),
            self.mods_dir.as_path(),
            self.merged_runtime_dir.as_path(),
            self.backups_dir.as_path(),
            self.cache_dir.as_path(),
            self.logs_dir.as_path(),
            self.data_dir.as_path(),
            self.ui_assets_dir.as_path(),
            self.themes_dir.as_path(),
        ]
    }
}

/// macOS profile roots `(application support, caches, logs)` for a home dir.
pub fn macos_profile_roots(home: &Path) -> (PathBuf, PathBuf, PathBuf) {
    let library = home.join("Library");
    (
        library.join("Application Support").join("Zapret-Zen"),
        library.join("Caches").join("Zapret-Zen"),
        library.join("Logs").join("Zapret-Zen"),
    )
}

/// Per-user state directory.
///
/// Windows: `%APPDATA%\Zapret-Zen` (same as the Python build).
/// Linux: `~/.zapret-zen` — one profile per user, regardless of how the app
/// was installed, mirroring the Windows AppData layout.
/// macOS: `~/Library/Application Support/Zapret-Zen`.
pub fn user_data_root(install_root: &Path) -> PathBuf {
    #[cfg(target_os = "windows")]
    {
        if let Some(appdata) = std::env::var_os("APPDATA") {
            return PathBuf::from(appdata).join("Zapret-Zen");
        }
    }
    #[cfg(target_os = "macos")]
    {
        if let Some(home) = std::env::var_os("HOME") {
            return macos_profile_roots(&PathBuf::from(home)).0;
        }
    }
    #[cfg(all(not(target_os = "windows"), not(target_os = "macos")))]
    {
        if let Some(home) = std::env::var_os("HOME") {
            return PathBuf::from(home).join(".zapret-zen");
        }
    }
    install_root.join("userdata")
}

/// Per-user cache directory: `~/Library/Caches/Zapret-Zen` on macOS,
/// `<data_root>/cache` elsewhere.
pub fn user_cache_root(install_root: &Path) -> PathBuf {
    #[cfg(target_os = "macos")]
    {
        if let Some(home) = std::env::var_os("HOME") {
            return macos_profile_roots(&PathBuf::from(home)).1;
        }
    }
    user_data_root(install_root).join("cache")
}

/// Per-user log directory: `~/Library/Logs/Zapret-Zen` on macOS,
/// `<data_root>/logs` elsewhere.
pub fn user_logs_root(install_root: &Path) -> PathBuf {
    #[cfg(target_os = "macos")]
    {
        if let Some(home) = std::env::var_os("HOME") {
            return macos_profile_roots(&PathBuf::from(home)).2;
        }
    }
    user_data_root(install_root).join("logs")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn portable_layout_keeps_state_inside_install_root() {
        let paths = AppPaths::portable("/opt/zapret-zen");
        assert!(paths.is_portable);
        assert_eq!(paths.data_dir, PathBuf::from("/opt/zapret-zen/data"));
        assert_eq!(
            paths.settings_path(),
            PathBuf::from("/opt/zapret-zen/data/settings.json")
        );
    }

    #[test]
    fn layout_paths_match_python_names() {
        let paths = AppPaths::portable("/app");
        assert_eq!(
            paths.base_zapret_runtime(),
            PathBuf::from("/app/runtime/zapret-discord-youtube")
        );
        assert_eq!(
            paths.overrides_path(),
            PathBuf::from("/app/data/file_overrides.json")
        );
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn linux_state_lives_in_home_profile() {
        if std::env::var_os("HOME").is_some() {
            let root = user_data_root(Path::new("/opt/zapret-zen"));
            #[cfg(target_os = "macos")]
            assert_eq!(root.file_name().unwrap(), "Zapret-Zen");
            #[cfg(not(target_os = "macos"))]
            assert_eq!(root.file_name().unwrap(), ".zapret-zen");
        }
    }

    #[test]
    fn macos_profile_roots_match_python_layout() {
        let (data, cache, logs) = macos_profile_roots(Path::new("/Users/alice"));
        assert_eq!(
            data,
            PathBuf::from("/Users/alice/Library/Application Support/Zapret-Zen")
        );
        assert_eq!(
            cache,
            PathBuf::from("/Users/alice/Library/Caches/Zapret-Zen")
        );
        assert_eq!(logs, PathBuf::from("/Users/alice/Library/Logs/Zapret-Zen"));
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn installed_layout_keeps_writable_state_in_the_profile() {
        let Some(home) = std::env::var_os("HOME") else {
            return;
        };
        let home_path = PathBuf::from(home);
        #[cfg(target_os = "macos")]
        let profile = home_path
            .join("Library")
            .join("Application Support")
            .join("Zapret-Zen");
        #[cfg(not(target_os = "macos"))]
        let profile = home_path.join(".zapret-zen");
        let paths = AppPaths::installed("/opt/zapret-zen");
        assert_eq!(paths.runtime_dir, profile.join("runtime"));
        assert_eq!(paths.configs_dir, profile.join("configs"));
        assert_eq!(paths.mods_dir, profile.join("mods"));
        assert_eq!(paths.merged_runtime_dir, profile.join("merged_runtime"));
        assert_eq!(paths.themes_dir, profile.join("themes"));
        assert_eq!(paths.data_dir, profile.join("data"));
        assert_eq!(
            paths.ui_assets_dir,
            PathBuf::from("/opt/zapret-zen/ui_assets")
        );
        #[cfg(target_os = "macos")]
        {
            assert_eq!(
                paths.cache_dir,
                home_path.join("Library").join("Caches").join("Zapret-Zen")
            );
            assert_eq!(
                paths.logs_dir,
                home_path.join("Library").join("Logs").join("Zapret-Zen")
            );
        }
        #[cfg(not(target_os = "macos"))]
        {
            assert_eq!(paths.cache_dir, profile.join("cache"));
            assert_eq!(paths.logs_dir, profile.join("logs"));
        }
        assert!(!paths.is_portable);
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn ensure_layout_tolerates_a_read_only_install_root() {
        use std::fs;
        use std::os::unix::fs::PermissionsExt;

        let base = std::env::temp_dir().join(format!("zen-ro-{}", std::process::id()));
        let install = base.join("install");
        let data = base.join("data");
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&install).unwrap();
        fs::set_permissions(&install, fs::Permissions::from_mode(0o555)).unwrap();
        let paths = AppPaths::new(&install, &data);
        let result = paths.ensure_layout();
        let data_dir_created = data.join("data").is_dir();
        fs::set_permissions(&install, fs::Permissions::from_mode(0o755)).unwrap();
        let _ = fs::remove_dir_all(&base);
        result.unwrap();
        assert!(data_dir_created);
    }
}
