//! Persistent application settings.
//!
//! The JSON file is the same `data/settings.json` the Python UI already writes.
//! Field names and defaults mirror `zapret_zen.domain.models.AppSettings` so the
//! Rust core can be introduced behind a feature flag without migrating user data.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::error::{CoreError, Result};

pub const YOUTUBE_WS_MODES: [&str; 4] = ["disabled", "ws-fake", "ws-disorder", "ws-disorder2"];
pub const DEFAULT_YOUTUBE_WS_MODE: &str = "ws-disorder";
pub const IPSET_MODES: [&str; 3] = ["loaded", "none", "any"];
pub const GAME_FILTER_MODES: [&str; 4] = ["disabled", "tcp", "udp", "tcpudp"];

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct AppSettings {
    pub theme: String,
    pub accent_color: String,
    pub language: String,
    pub start_in_tray: bool,
    pub autostart_windows: bool,
    pub auto_run_components: bool,
    pub check_updates_on_start: bool,
    pub auto_update_enabled: bool,
    pub update_backup_keep_count: i64,
    pub update_branch: String,
    pub notifications_enabled: bool,
    pub tray_notifications_enabled: bool,
    pub work_root: String,
    pub active_profile_id: String,
    pub enabled_component_ids: Vec<String>,
    pub autostart_component_ids: Vec<String>,
    pub component_selection_initialized: bool,
    pub enabled_mod_ids: Vec<String>,
    pub pending_mod_welcome: BTreeMap<String, String>,
    pub seen_mod_welcomes: BTreeMap<String, String>,
    pub mods_index_url: String,
    pub app_update_url: String,
    pub tg_proxy_host: String,
    pub tg_proxy_port: u16,
    pub tg_proxy_secret: String,
    pub tg_proxy_dc_ip: String,
    pub tg_proxy_cfproxy_enabled: bool,
    pub tg_proxy_cfproxy_priority: bool,
    pub tg_proxy_cfproxy_domain: String,
    pub tg_proxy_fake_tls_domain: String,
    pub tg_proxy_buf_kb: i64,
    pub tg_proxy_pool_size: i64,
    pub tg_proxy_link_prompt_signature: String,
    pub tg_proxy_link_dialog_shown: bool,
    pub tg_proxy_media_mode: String,
    pub tg_proxy_tuning_done: bool,
    pub selected_zapret_general: String,
    pub favorite_zapret_generals: Vec<String>,
    pub general_autotest_done: bool,
    pub selected_service_ids: Vec<String>,
    pub selected_runtime_mode: String,
    pub zapret_ipset_mode: String,
    pub zapret_game_filter_mode: String,
    pub youtube_ws_mode: String,
    pub zapret_udp_exclude_ports: String,
    pub zapret_block_quic: bool,
    pub selected_dns_preset: String,
    pub dns_custom_server: bool,
    pub dns_custom_doh: String,
    pub apply_update_on_next_launch: bool,
    pub dismissed_app_update_key: String,
    pub dismissed_component_updates: BTreeMap<String, String>,
    pub discord_rpc_enabled: bool,
    pub window_geometry: String,
}

impl Default for AppSettings {
    fn default() -> Self {
        Self {
            theme: "light".into(),
            accent_color: "#7380ff".into(),
            language: "en".into(),
            start_in_tray: false,
            autostart_windows: false,
            auto_run_components: false,
            check_updates_on_start: false,
            auto_update_enabled: true,
            update_backup_keep_count: 2,
            update_branch: "release".into(),
            notifications_enabled: true,
            tray_notifications_enabled: true,
            work_root: String::new(),
            active_profile_id: "default".into(),
            enabled_component_ids: Vec::new(),
            autostart_component_ids: Vec::new(),
            component_selection_initialized: false,
            enabled_mod_ids: Vec::new(),
            pending_mod_welcome: BTreeMap::new(),
            seen_mod_welcomes: BTreeMap::new(),
            mods_index_url: String::new(),
            app_update_url: String::new(),
            tg_proxy_host: "127.0.0.1".into(),
            tg_proxy_port: 1443,
            tg_proxy_secret: String::new(),
            tg_proxy_dc_ip: "2:149.154.167.51\n4:149.154.167.91".into(),
            tg_proxy_cfproxy_enabled: true,
            tg_proxy_cfproxy_priority: true,
            tg_proxy_cfproxy_domain: String::new(),
            tg_proxy_fake_tls_domain: String::new(),
            tg_proxy_buf_kb: 256,
            tg_proxy_pool_size: 4,
            tg_proxy_link_prompt_signature: String::new(),
            tg_proxy_link_dialog_shown: false,
            tg_proxy_media_mode: "default".into(),
            tg_proxy_tuning_done: false,
            selected_zapret_general: String::new(),
            favorite_zapret_generals: Vec::new(),
            general_autotest_done: false,
            selected_service_ids: Vec::new(),
            selected_runtime_mode: "zapret".into(),
            zapret_ipset_mode: "loaded".into(),
            zapret_game_filter_mode: "disabled".into(),
            youtube_ws_mode: DEFAULT_YOUTUBE_WS_MODE.into(),
            zapret_udp_exclude_ports: "51820".into(),
            zapret_block_quic: false,
            selected_dns_preset: String::new(),
            dns_custom_server: false,
            dns_custom_doh: String::new(),
            apply_update_on_next_launch: false,
            dismissed_app_update_key: String::new(),
            dismissed_component_updates: BTreeMap::new(),
            discord_rpc_enabled: true,
            window_geometry: String::new(),
        }
    }
}

impl AppSettings {
    /// Every key the core understands. Mirrors Python's `allowed` set.
    pub fn known_keys() -> Vec<String> {
        let value = serde_json::to_value(Self::default()).expect("settings serialize");
        value
            .as_object()
            .map(|object| object.keys().cloned().collect())
            .unwrap_or_default()
    }

    /// Session JSON shape used by the UI (`_snapshot` in backend_worker.py).
    pub fn ui_snapshot(&self) -> Value {
        serde_json::json!({
            "selected_zapret_general": self.selected_zapret_general,
            "favorite_zapret_generals": self.favorite_zapret_generals,
            "enabled_mod_ids": self.enabled_mod_ids,
            "selected_service_ids": self.selected_service_ids,
            "zapret_ipset_mode": self.zapret_ipset_mode,
            "zapret_game_filter_mode": self.zapret_game_filter_mode,
            "zapret_udp_exclude_ports": self.zapret_udp_exclude_ports,
            "youtube_ws_mode": self.youtube_ws_mode,
            "selected_runtime_mode": self.selected_runtime_mode,
            "autostart_windows": self.autostart_windows,
            "apply_update_on_next_launch": self.apply_update_on_next_launch,
            "selected_dns_preset": self.selected_dns_preset,
            "dns_custom_server": self.dns_custom_server,
            "dns_custom_doh": self.dns_custom_doh,
        })
    }

    /// Bring values into the ranges and enumerations the core accepts.
    ///
    /// Returns `true` when something was changed and the file should be rewritten.
    pub fn normalize(&mut self) -> bool {
        let mut changed = false;

        let keep = self.update_backup_keep_count.clamp(1, 5);
        if keep != self.update_backup_keep_count {
            self.update_backup_keep_count = keep;
            changed = true;
        }

        if !IPSET_MODES.contains(&self.zapret_ipset_mode.as_str()) {
            self.zapret_ipset_mode = "loaded".into();
            changed = true;
        }

        let game = self.zapret_game_filter_mode.to_ascii_lowercase();
        let game = if game == "all" {
            "tcpudp".to_string()
        } else {
            game
        };
        if !GAME_FILTER_MODES.contains(&game.as_str()) {
            self.zapret_game_filter_mode = "disabled".into();
            changed = true;
        } else if self.zapret_game_filter_mode != game {
            self.zapret_game_filter_mode = game;
            changed = true;
        }

        if self.selected_runtime_mode != "zapret" {
            self.selected_runtime_mode = "zapret".into();
            changed = true;
        }

        let ws_mode = self.youtube_ws_mode.trim().to_ascii_lowercase();
        if !YOUTUBE_WS_MODES.contains(&ws_mode.as_str()) {
            self.youtube_ws_mode = DEFAULT_YOUTUBE_WS_MODE.into();
            changed = true;
        } else if self.youtube_ws_mode != ws_mode {
            self.youtube_ws_mode = ws_mode;
            changed = true;
        }

        let deduped: Vec<String> = {
            let mut seen = std::collections::BTreeSet::new();
            self.selected_service_ids
                .iter()
                .map(|item| item.trim().to_string())
                .filter(|item| !item.is_empty() && seen.insert(item.clone()))
                .collect()
        };
        if deduped != self.selected_service_ids {
            self.selected_service_ids = deduped;
            changed = true;
        }

        if self.tg_proxy_port == 0 {
            self.tg_proxy_port = 1443;
            changed = true;
        }

        let dc_ips = parse_dc_ids(&self.tg_proxy_dc_ip);
        if !dc_ips.contains(&2) && dc_ips.contains(&4) {
            self.tg_proxy_dc_ip = "2:149.154.167.51\n4:149.154.167.91".into();
            changed = true;
        }

        changed
    }
}

pub fn parse_dc_ids(value: &str) -> Vec<u8> {
    let mut ids = Vec::new();
    for raw in value.lines() {
        let head = raw.split(':').next().unwrap_or("").trim();
        if let Ok(id) = head.parse::<u8>() {
            if id > 0 && !ids.contains(&id) {
                ids.push(id);
            }
        }
    }
    if ids.is_empty() { vec![2, 4] } else { ids }
}

/// Settings file facade with tolerant loading and atomic saving.
#[derive(Debug, Clone)]
pub struct SettingsStore {
    path: PathBuf,
    settings: AppSettings,
    warnings: Vec<String>,
}

impl SettingsStore {
    pub fn open(path: impl Into<PathBuf>) -> Result<Self> {
        let path = path.into();
        let (settings, warnings) = load_tolerant(&path)?;
        Ok(Self {
            path,
            settings,
            warnings,
        })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn get(&self) -> &AppSettings {
        &self.settings
    }

    pub fn warnings(&self) -> &[String] {
        &self.warnings
    }

    pub fn reload(&mut self) -> Result<()> {
        let (settings, warnings) = load_tolerant(&self.path)?;
        self.settings = settings;
        self.warnings = warnings;
        Ok(())
    }

    pub fn update<F: FnOnce(&mut AppSettings)>(&mut self, change: F) -> Result<&AppSettings> {
        change(&mut self.settings);
        self.settings.normalize();
        self.save()?;
        Ok(&self.settings)
    }

    /// Save with the same "temp file + replace, fall back to in-place" strategy
    /// as `StorageManager.write_json`, so a locked file never loses settings.
    pub fn save(&self) -> Result<()> {
        let payload = serde_json::to_vec_pretty(&self.settings)
            .map_err(|error| CoreError::Other(error.to_string()))?;
        let mut bytes = payload;
        bytes.push(b'\n');
        write_atomic(&self.path, &bytes)
    }
}

fn load_tolerant(path: &Path) -> Result<(AppSettings, Vec<String>)> {
    if !path.exists() {
        return Ok((AppSettings::default(), Vec::new()));
    }
    let raw = std::fs::read_to_string(path).map_err(|error| CoreError::io(path, error))?;
    if raw.trim().is_empty() {
        return Ok((
            AppSettings::default(),
            vec!["settings file is empty".into()],
        ));
    }
    let value: Value = match serde_json::from_str(&raw) {
        Ok(value) => value,
        Err(error) => {
            backup_invalid(path);
            return Ok((
                AppSettings::default(),
                vec![format!("settings.json is not valid JSON: {error}")],
            ));
        }
    };
    let Some(object) = value.as_object() else {
        backup_invalid(path);
        return Ok((
            AppSettings::default(),
            vec!["settings.json root is not an object".into()],
        ));
    };

    let mut warnings = Vec::new();
    let mut merged = serde_json::to_value(AppSettings::default())
        .map_err(|error| CoreError::Other(error.to_string()))?
        .as_object()
        .cloned()
        .unwrap_or_default();

    for key in AppSettings::known_keys() {
        let Some(incoming) = object.get(&key) else {
            continue;
        };
        merged.insert(key.clone(), incoming.clone());
        if serde_json::from_value::<AppSettings>(Value::Object(merged.clone())).is_err() {
            // Wrong type for this key: keep the default and remember it.
            let default_value = serde_json::to_value(AppSettings::default())
                .ok()
                .and_then(|value| value.get(&key).cloned());
            match default_value {
                Some(value) => {
                    merged.insert(key.clone(), value);
                }
                None => {
                    merged.remove(&key);
                }
            }
            warnings.push(format!(
                "settings key {key:?} has an unexpected type; default kept"
            ));
        }
    }

    let mut settings: AppSettings = serde_json::from_value(Value::Object(merged))
        .map_err(|error| CoreError::Other(error.to_string()))?;
    if settings.normalize() {
        warnings.push("settings were normalized on load".into());
    }
    Ok((settings, warnings))
}

fn backup_invalid(path: &Path) {
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|value| value.as_secs())
        .unwrap_or_default();
    let backup = path.with_file_name(format!(
        "{}.invalid-{stamp}.bak",
        path.file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("settings.json")
    ));
    let _ = std::fs::copy(path, backup);
}

/// Write bytes to `path` atomically where the filesystem allows it.
pub fn write_atomic(path: &Path, bytes: &[u8]) -> Result<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|error| CoreError::io(parent, error))?;
    }
    let temp = path.with_extension(format!("tmp-{}", std::process::id()));
    std::fs::write(&temp, bytes).map_err(|error| CoreError::io(&temp, error))?;
    match std::fs::rename(&temp, path) {
        Ok(()) => Ok(()),
        Err(_) => {
            let result = std::fs::write(path, bytes).map_err(|error| CoreError::io(path, error));
            let _ = std::fs::remove_file(&temp);
            result
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(tag: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("zen-core-settings-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn defaults_match_python() {
        let settings = AppSettings::default();
        assert_eq!(settings.tg_proxy_port, 1443);
        assert_eq!(settings.youtube_ws_mode, "ws-disorder");
        assert_eq!(
            settings.tg_proxy_dc_ip,
            "2:149.154.167.51\n4:149.154.167.91"
        );
        assert!(!settings.check_updates_on_start);
        assert!(settings.auto_update_enabled);
    }

    #[test]
    fn normalizes_invalid_enum_values() {
        let mut settings = AppSettings {
            zapret_ipset_mode: "bogus".into(),
            zapret_game_filter_mode: "all".into(),
            youtube_ws_mode: "".into(),
            update_backup_keep_count: 99,
            selected_runtime_mode: "other".into(),
            ..Default::default()
        };
        assert!(settings.normalize());
        assert_eq!(settings.zapret_ipset_mode, "loaded");
        assert_eq!(settings.zapret_game_filter_mode, "tcpudp");
        assert_eq!(settings.youtube_ws_mode, DEFAULT_YOUTUBE_WS_MODE);
        assert_eq!(settings.update_backup_keep_count, 5);
        assert_eq!(settings.selected_runtime_mode, "zapret");
    }

    #[test]
    fn roundtrip_keeps_known_keys_only() {
        let dir = temp_dir("roundtrip");
        let path = dir.join("settings.json");
        std::fs::write(
            &path,
            r#"{"theme":"dark","unknown_key":42,"tg_proxy_port":9050}"#,
        )
        .unwrap();

        let store = SettingsStore::open(&path).unwrap();
        assert_eq!(store.get().theme, "dark");
        assert_eq!(store.get().tg_proxy_port, 9050);
        store.save().unwrap();

        let saved: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
        assert!(saved.get("unknown_key").is_none());
        assert_eq!(saved.get("theme").unwrap(), "dark");
    }

    #[test]
    fn wrong_type_falls_back_to_default() {
        let dir = temp_dir("badtype");
        let path = dir.join("settings.json");
        std::fs::write(&path, r#"{"tg_proxy_port":"not-a-port","theme":"dark"}"#).unwrap();

        let store = SettingsStore::open(&path).unwrap();
        assert_eq!(store.get().tg_proxy_port, 1443);
        assert_eq!(store.get().theme, "dark");
        assert!(!store.warnings().is_empty());
    }

    #[test]
    fn dc_ids_default_and_parse() {
        assert_eq!(parse_dc_ids(""), vec![2, 4]);
        assert_eq!(parse_dc_ids("4:149.154.167.91"), vec![4]);
        assert_eq!(parse_dc_ids("1:1.2.3.4\n2:5.6.7.8"), vec![1, 2]);
    }
}
