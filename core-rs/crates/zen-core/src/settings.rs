//! Persistent application settings.
//!
//! The JSON file is the same `data/settings.json` the Python UI already writes.
//! Field names and defaults mirror `zapret_zen.domain.models.AppSettings`, and
//! [`load_settings`] reproduces `SettingsManager.load()` migration by migration
//! (`src/zapret_zen/services/settings.py:38`) so both writers agree on the
//! resulting file.
//!
//! Values are kept as JSON, not as the typed [`AppSettings`]: Python builds the
//! dataclass with `AppSettings(**raw)` and never validates field types, so a
//! wrong-typed value that no migration touches survives the round trip. The
//! typed model is only used for defaults, `known_keys()` and typed consumers
//! (the supervisor).
//!
//! The two OS-dependent migrations stay out of the core: when `language` or
//! `theme` are missing the file is left untouched here and the Python UI decides
//! the value (UI language and Windows app theme).

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::error::{CoreError, Result};
use crate::routing::model::RoutingSettings;

pub const YOUTUBE_WS_MODES: [&str; 4] = ["disabled", "ws-fake", "ws-disorder", "ws-disorder2"];
pub const DEFAULT_YOUTUBE_WS_MODE: &str = "ws-disorder";
pub const IPSET_MODES: [&str; 3] = ["loaded", "none", "any"];
pub const GAME_FILTER_MODES: [&str; 4] = ["disabled", "tcp", "udp", "tcpudp"];
pub const CURRENT_THEMES: [&str; 3] = ["light", "dark", "oled"];

/// Service ids accepted in `selected_service_ids`
/// (`service_catalog.SERVICE_PRESET_IDS`).
pub const SERVICE_PRESET_IDS: [&str; 21] = [
    "discord",
    "youtube",
    "telegram-desktop",
    "roblox",
    "dnd",
    "tiktok",
    "instagram",
    "epic-games",
    "battle-net",
    "spotify",
    "reddit",
    "x-twitter",
    "github",
    "riot-games",
    "league-of-legends",
    "figma",
    "ai",
    "netflix",
    "facebook",
    "wplace",
    "facetime",
];

const DEFAULT_ACCENT: &str = "#7380ff";
const LIGHT_BLUE_ACCENT: &str = "#3b82f6";
const DEFAULT_DC_IP: &str = "2:149.154.167.220\n4:149.154.167.220";
const LEGACY_DC_IP: &str = "2:149.154.167.51\n4:149.154.167.91";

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
    pub favorite_service_ids: Vec<String>,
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
    pub advanced_window_geometry: String,
    /// Domain → strategy routes. Opaque entries: Python owns the shape
    /// (`zapret_zen.domain.routing`), the core only has to keep the key in
    /// `known_keys()` so loading and saving never drops it.
    pub routing_rules: Vec<Value>,
    /// Monotonic revision of the routing configuration. Bumped whenever
    /// `routing_rules` change so stale writers can detect a conflict.
    pub routing_revision: u64,
    /// Canonical typed routing configuration (null until the API writes it;
    /// legacy `routing_rules` remains the UI-compatible projection).
    pub routing_config: Value,
    /// Centralised routing behaviour settings (auto-apply, schedule, policy,
    /// history retention).
    pub routing_settings: RoutingSettings,
}

impl Default for AppSettings {
    fn default() -> Self {
        Self {
            theme: "light".into(),
            accent_color: DEFAULT_ACCENT.into(),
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
            tg_proxy_dc_ip: DEFAULT_DC_IP.into(),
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
            favorite_service_ids: Vec::new(),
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
            advanced_window_geometry: String::new(),
            routing_rules: Vec::new(),
            routing_revision: 0,
            routing_config: Value::Null,
            routing_settings: RoutingSettings::default(),
        }
    }
}

impl AppSettings {
    /// Every key the core understands. Mirrors Python's `allowed` set.
    pub fn known_keys() -> Vec<String> {
        Self::to_values(&Self::default())
            .map(|values| values.keys().cloned().collect())
            .unwrap_or_default()
    }

    /// Settings as a JSON object in dataclass field order.
    pub fn to_values(&self) -> Option<Map<String, Value>> {
        match serde_json::to_value(self).ok()? {
            Value::Object(map) => Some(map),
            _ => None,
        }
    }

    /// Best-effort typed view of a loaded settings map.
    ///
    /// Keys that do not deserialize keep their default, exactly like the
    /// previous implementation; the raw map stays the source of truth for the
    /// file itself.
    pub fn from_values(values: &Map<String, Value>) -> Self {
        let defaults = Self::to_values(&Self::default()).unwrap_or_default();
        let mut merged = defaults.clone();
        for key in Self::known_keys() {
            let Some(incoming) = values.get(&key) else {
                continue;
            };
            merged.insert(key.clone(), incoming.clone());
            if serde_json::from_value::<Self>(Value::Object(merged.clone())).is_err() {
                match defaults.get(&key) {
                    Some(value) => {
                        merged.insert(key, value.clone());
                    }
                    None => {
                        merged.remove(&key);
                    }
                }
            }
        }
        serde_json::from_value(Value::Object(merged)).unwrap_or_default()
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

    /// Bring values into the ranges and enumerations the core accepts in place.
    ///
    /// This is the typed path used after `SettingsStore::update`; loading a file
    /// goes through [`analyze_settings`] instead, which follows Python's
    /// `load()` rule by rule.
    ///
    /// Returns `true` when something was changed.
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

        let game =
            normalize_game_filter_mode(Some(Value::String(self.zapret_game_filter_mode.clone())));
        if self.zapret_game_filter_mode != game {
            self.zapret_game_filter_mode = game;
            changed = true;
        }

        if self.selected_runtime_mode != "zapret" {
            self.selected_runtime_mode = "zapret".into();
            changed = true;
        }

        let ws_mode = normalize_youtube_ws_mode(&Value::String(self.youtube_ws_mode.clone()));
        if self.youtube_ws_mode != ws_mode {
            self.youtube_ws_mode = ws_mode;
            changed = true;
        }

        let mut service_ids: Vec<String> = Vec::new();
        for item in &self.selected_service_ids {
            let value = item.trim().to_string();
            if !value.is_empty() && !service_ids.contains(&value) {
                service_ids.push(value);
            }
        }
        if service_ids != self.selected_service_ids {
            self.selected_service_ids = service_ids;
            changed = true;
        }

        if self.tg_proxy_port == 0 {
            self.tg_proxy_port = 1443;
            changed = true;
        }

        let dc_raw = self.tg_proxy_dc_ip.trim().to_string();
        if dc_raw.is_empty() || dc_raw == LEGACY_DC_IP {
            self.tg_proxy_dc_ip = DEFAULT_DC_IP.into();
            changed = true;
        } else {
            let dc_ips = parse_dc_ids(&dc_raw);
            if !dc_ips.contains(&2) && dc_ips.contains(&4) {
                self.tg_proxy_dc_ip = DEFAULT_DC_IP.into();
                changed = true;
            }
        }

        changed
    }
}

// ---------------------------------------------------------------------------
// Python value semantics
// ---------------------------------------------------------------------------

/// `bool(value)` for parsed JSON.
fn py_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(flag) => *flag,
        Value::Number(number) => number.as_f64().map(|raw| raw != 0.0).unwrap_or(true),
        Value::String(text) => !text.is_empty(),
        Value::Array(items) => !items.is_empty(),
        Value::Object(map) => !map.is_empty(),
    }
}

/// `str(value)` for parsed JSON, close enough for the values settings use.
fn py_str(value: &Value) -> String {
    match value {
        Value::Null => "None".into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::Number(number) => {
            if number.is_f64() {
                let raw = number.as_f64().unwrap_or_default();
                if raw.is_finite() && raw.fract() == 0.0 && raw.abs() < 1e16 {
                    format!("{raw:.1}")
                } else {
                    format!("{raw}")
                }
            } else {
                number.to_string()
            }
        }
        Value::String(text) => text.clone(),
        other => other.to_string(),
    }
}

/// `int(value)`, `None` where Python would raise `ValueError`/`TypeError`.
///
/// Python integers are unbounded; values outside `i64` saturate, which is enough
/// for every clamp in `load()`.
fn py_int(value: &Value) -> Option<i64> {
    match value {
        Value::Bool(true) => Some(1),
        Value::Bool(false) => Some(0),
        Value::Number(number) => {
            if let Some(int) = number.as_i64() {
                Some(int)
            } else if let Some(uint) = number.as_u64() {
                Some(i64::try_from(uint).unwrap_or(i64::MAX))
            } else {
                let raw = number.as_f64()?;
                if raw.is_nan() {
                    None
                } else if raw >= i64::MAX as f64 {
                    Some(i64::MAX)
                } else if raw <= i64::MIN as f64 {
                    Some(i64::MIN)
                } else {
                    Some(raw.trunc() as i64)
                }
            }
        }
        Value::String(text) => text.trim().parse::<i64>().ok(),
        _ => None,
    }
}

/// `left == right` for a JSON value and a Python int (`True == 1`, `3.0 == 3`).
fn py_equals_int(value: &Value, number: i64) -> bool {
    match value {
        Value::Bool(flag) => (*flag as i64) == number,
        Value::Number(raw) => {
            if let Some(int) = raw.as_i64() {
                int == number
            } else {
                raw.as_f64() == Some(number as f64)
            }
        }
        _ => false,
    }
}

/// Python's legacy theme table: `(theme, accent)` for an old theme id.
///
/// `None` means the value is already a current theme and needs no migration.
fn migrate_legacy_theme(old_theme: &str) -> Option<(&'static str, &'static str)> {
    if CURRENT_THEMES.contains(&old_theme) {
        return None;
    }
    let lower = old_theme.to_lowercase().replace(' ', "_");
    Some(match old_theme {
        "midnight" => ("dark", DEFAULT_ACCENT),
        _ if lower == "light_blue" => ("light", LIGHT_BLUE_ACCENT),
        _ if lower == "night" || lower == "dark" => ("dark", DEFAULT_ACCENT),
        _ if lower == "oled" => ("oled", DEFAULT_ACCENT),
        _ => ("light", DEFAULT_ACCENT),
    })
}

/// `settings_game_filter_mode(raw)` restricted to what `load()` accepts.
fn normalize_game_filter_mode(raw: Option<Value>) -> String {
    match raw.as_ref().and_then(Value::as_str) {
        Some("all") | Some("tcpudp") => "tcpudp".into(),
        Some("tcp") => "tcp".into(),
        Some("udp") => "udp".into(),
        Some("disabled") => "disabled".into(),
        _ => "disabled".into(),
    }
}

fn normalize_youtube_ws_mode(raw: &Value) -> String {
    let text = if py_truthy(raw) {
        py_str(raw)
    } else {
        String::new()
    };
    let normalized = text.trim().to_lowercase();
    if YOUTUBE_WS_MODES.contains(&normalized.as_str()) {
        normalized
    } else {
        DEFAULT_YOUTUBE_WS_MODE.into()
    }
}

/// `steam â†’ clouds`, `twitch â†’ fortnite`; all non-empty ids from the
/// extended catalog are preserved (deduplicated, original order kept).
fn migrate_service_ids(items: &[Value]) -> Vec<String> {
    let mut migrated = Vec::new();
    for item in items {
        let Some(raw) = item.as_str() else {
            continue;
        };
        let text = raw.trim().to_string();
        if text.is_empty() {
            continue;
        }
        let mapped = match text.as_str() {
            "steam" => "clouds".to_string(),
            "twitch" => "fortnite".to_string(),
            _ => text,
        };
        if !migrated.contains(&mapped) {
            migrated.push(mapped);
        }
    }
    migrated
}

/// Fortnite needs `ipset=any` and the TCP+UDP game filter.
fn apply_fortnite_modes(values: &mut Map<String, Value>) -> bool {
    let mut changed = false;
    if values.get("zapret_ipset_mode").and_then(Value::as_str) != Some("any") {
        values.insert("zapret_ipset_mode".into(), Value::String("any".into()));
        changed = true;
    }
    if values
        .get("zapret_game_filter_mode")
        .and_then(Value::as_str)
        != Some("tcpudp")
    {
        values.insert(
            "zapret_game_filter_mode".into(),
            Value::String("tcpudp".into()),
        );
        changed = true;
    }
    changed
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

// ---------------------------------------------------------------------------
// Loading (parity with SettingsManager.load)
// ---------------------------------------------------------------------------

/// Result of reading and migrating `settings.json`.
#[derive(Debug, Clone)]
pub struct LoadedSettings {
    /// In-memory settings after migrations, as Python's `asdict(settings)`.
    pub values: Map<String, Value>,
    /// Non-fatal findings: invalid file, unexpected types, deferred OS lookups.
    pub warnings: Vec<String>,
    /// `true` when Python's `load()` would rewrite the file.
    pub changed: bool,
}

impl LoadedSettings {
    pub fn to_json(&self) -> Result<String> {
        serde_json::to_string(&Value::Object(self.values.clone()))
            .map_err(|error| CoreError::Other(error.to_string()))
    }
}

/// Read `settings.json`, run every migration, and report whether the file has
/// to be rewritten. Does not write anything.
pub fn analyze_settings(path: &Path) -> Result<LoadedSettings> {
    let mut warnings = Vec::new();
    let raw = read_known_values(path, &mut warnings);

    let mut values = AppSettings::to_values(&AppSettings::default()).unwrap_or_default();
    for (key, value) in &raw {
        values.insert(key.clone(), value.clone());
    }

    let changed = apply_migrations(path, &mut values, &raw, &mut warnings);
    Ok(LoadedSettings {
        values,
        warnings,
        changed,
    })
}

/// Read, migrate and â€” when needed â€” rewrite `settings.json` like `load()` does.
pub fn load_settings(path: &Path) -> Result<LoadedSettings> {
    let loaded = analyze_settings(path)?;
    if loaded.changed {
        write_settings_file(path, &loaded.values)?;
    }
    Ok(loaded)
}

/// Migrated settings as a compact JSON object (the `settings_load_json` bridge).
pub fn load_settings_json(path: &Path) -> Result<String> {
    load_settings(path)?.to_json()
}

/// Filter an already serialized settings object to known keys and write it.
///
/// Unknown keys already present in the on-disk file are preserved, so a newer
/// version of the app (or a rollback) does not lose settings it does not know
/// about yet. Returns warnings for defaults filled in for missing keys. Invalid
/// JSON is a [`CoreError::InvalidInput`].
pub fn save_settings_json(path: &Path, payload: &str) -> Result<Vec<String>> {
    let value: Value =
        serde_json::from_str(payload.trim_start_matches('\u{feff}')).map_err(|error| {
            CoreError::InvalidInput(format!("settings payload is not valid JSON: {error}"))
        })?;
    let Value::Object(object) = value else {
        return Err(CoreError::InvalidInput(
            "settings payload root is not an object".into(),
        ));
    };

    let known = AppSettings::known_keys();
    let defaults = AppSettings::to_values(&AppSettings::default()).unwrap_or_default();
    let mut warnings = Vec::new();
    let missing: Vec<&String> = known
        .iter()
        .filter(|key| !object.contains_key(*key))
        .collect();
    if !missing.is_empty() {
        warnings.push(format!("filled default settings keys: {missing:?}"));
    }

    let _lock = SettingsFileLock::acquire(path)?;
    let existing = std::fs::read_to_string(path)
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')).ok())
        .and_then(|value| match value {
            Value::Object(map) => Some(map),
            _ => None,
        });
    let mut values = Map::new();
    if let Some(existing) = existing {
        for (key, value) in existing {
            if !known.contains(&key) {
                values.insert(key, value);
            }
        }
    }
    for key in &known {
        let value = object
            .get(key)
            .cloned()
            .or_else(|| defaults.get(key).cloned())
            .unwrap_or(Value::Null);
        values.insert(key.clone(), value);
    }
    write_settings_file(path, &values)?;
    Ok(warnings)
}

fn read_known_values(path: &Path, warnings: &mut Vec<String>) -> Map<String, Value> {
    let mut raw = Map::new();
    let Some(text) = read_settings_text(path) else {
        // Missing or unreadable: Python's `read_json(..., default={})`.
        return raw;
    };
    if text.trim().is_empty() {
        backup_invalid(path, "empty");
        warnings.push("settings.json is empty".into());
        return raw;
    }
    match serde_json::from_str::<Value>(&text) {
        Ok(Value::Object(object)) => {
            let known = AppSettings::known_keys();
            for (key, value) in object {
                if known.contains(&key) {
                    raw.insert(key, value);
                }
            }
        }
        Ok(_) => {
            backup_invalid(path, "invalid");
            warnings.push("settings.json root is not an object".into());
        }
        Err(error) => {
            backup_invalid(path, "invalid");
            warnings.push(format!("settings.json is not valid JSON: {error}"));
        }
    }
    raw
}

fn read_settings_text(path: &Path) -> Option<String> {
    let bytes = std::fs::read(path).ok()?;
    // Python reads with `utf-8-sig`: a leading BOM is dropped.
    Some(
        String::from_utf8_lossy(&bytes)
            .trim_start_matches('\u{feff}')
            .to_string(),
    )
}

/// Unknown keys currently on disk (preserved across saves/updates).
fn read_unknown_values(path: &Path) -> Map<String, Value> {
    let Some(text) = read_settings_text(path) else {
        return Map::new();
    };
    let Ok(Value::Object(object)) = serde_json::from_str::<Value>(&text) else {
        return Map::new();
    };
    let known = AppSettings::known_keys();
    object
        .into_iter()
        .filter(|(key, _)| !known.contains(key))
        .collect()
}

fn apply_migrations(
    path: &Path,
    values: &mut Map<String, Value>,
    raw: &Map<String, Value>,
    warnings: &mut Vec<String>,
) -> bool {
    let mut changed = false;

    // One-time migration: preserve defaults from components.json on first load.
    if !raw
        .get("component_selection_initialized")
        .map(py_truthy)
        .unwrap_or(false)
    {
        if let Some(items) = read_component_defaults(path) {
            let mut enabled_defaults = Vec::new();
            let mut autostart_defaults = Vec::new();
            for item in items {
                let Value::Object(item) = item else {
                    continue;
                };
                let cid = py_str(item.get("id").unwrap_or(&Value::Null))
                    .trim()
                    .to_string();
                if cid.is_empty() {
                    continue;
                }
                if item.get("enabled").map(py_truthy).unwrap_or(false) {
                    enabled_defaults.push(Value::String(cid.clone()));
                }
                if item.get("autostart").map(py_truthy).unwrap_or(false) {
                    autostart_defaults.push(Value::String(cid));
                }
            }
            values.insert(
                "enabled_component_ids".into(),
                Value::Array(enabled_defaults),
            );
            values.insert(
                "autostart_component_ids".into(),
                Value::Array(autostart_defaults),
            );
        }
        values.insert("component_selection_initialized".into(), Value::Bool(true));
        changed = true;
    }

    // Language: the OS lookup lives in Python. Keep the default and do not mark
    // the file dirty on this rule alone.
    if !raw.get("language").map(py_truthy).unwrap_or(false) {
        warnings.push(
            "language is unset; the UI keeps the default until Python detects the system language"
                .into(),
        );
    }

    let old_theme = raw.get("theme").cloned().unwrap_or(Value::Null);
    let old_accent = raw.get("accent_color").cloned().unwrap_or(Value::Null);
    let accent_missing = !py_truthy(&old_accent);
    if py_truthy(&old_theme) {
        match old_theme.as_str() {
            Some(theme) => {
                if let Some((new_theme, accent)) = migrate_legacy_theme(theme) {
                    values.insert("theme".into(), Value::String(new_theme.into()));
                    if accent_missing {
                        values.insert("accent_color".into(), Value::String(accent.into()));
                    }
                    changed = true;
                }
            }
            None => {
                // Python would fail on `.lower()` here; fall back to the table's
                // "other external themes" branch instead of panicking.
                values.insert("theme".into(), Value::String("light".into()));
                if accent_missing {
                    values.insert("accent_color".into(), Value::String(DEFAULT_ACCENT.into()));
                }
                changed = true;
                warnings.push("settings theme is not a string; using \"light\"".into());
            }
        }
    } else {
        // Python detects the Windows app theme; the core keeps the default.
        warnings.push(
            "theme is unset; the UI keeps the default until Python detects the system theme".into(),
        );
    }
    if let Value::String(accent) = &old_accent {
        if accent.chars().count() == 7 && accent.starts_with('#') {
            values.insert("accent_color".into(), Value::String(accent.clone()));
        }
    }

    let ipset_valid = raw
        .get("zapret_ipset_mode")
        .and_then(Value::as_str)
        .map(|mode| IPSET_MODES.contains(&mode))
        .unwrap_or(false);
    if !ipset_valid {
        values.insert("zapret_ipset_mode".into(), Value::String("loaded".into()));
        changed = true;
    }

    let raw_game = raw.get("zapret_game_filter_mode").cloned();
    match raw_game.as_ref().and_then(Value::as_str) {
        // `all` and `tcpudp` both land on `tcpudp`, and Python marks the file
        // as changed even when the value already matches.
        Some("all") | Some("tcpudp") => {
            values.insert(
                "zapret_game_filter_mode".into(),
                Value::String("tcpudp".into()),
            );
            changed = true;
        }
        Some("auto") => {
            values.insert(
                "zapret_game_filter_mode".into(),
                Value::String("disabled".into()),
            );
            changed = true;
        }
        Some("disabled") | Some("tcp") | Some("udp") => {}
        _ => {
            values.insert(
                "zapret_game_filter_mode".into(),
                Value::String("disabled".into()),
            );
            changed = true;
        }
    }

    if raw.get("selected_runtime_mode").and_then(Value::as_str) != Some("zapret") {
        values.insert(
            "selected_runtime_mode".into(),
            Value::String("zapret".into()),
        );
        changed = true;
    }

    let raw_ws_mode = raw.get("youtube_ws_mode").cloned().unwrap_or(Value::Null);
    let normalized_ws_mode = normalize_youtube_ws_mode(&raw_ws_mode);
    let raw_ws_text = if py_truthy(&raw_ws_mode) {
        py_str(&raw_ws_mode)
    } else {
        String::new()
    };
    let known_ws_mode = YOUTUBE_WS_MODES.contains(&raw_ws_text.trim().to_lowercase().as_str());
    values.insert("youtube_ws_mode".into(), Value::String(normalized_ws_mode));
    if !known_ws_mode {
        // An unknown or missing mode falls back to the default and is persisted;
        // a valid value with unusual casing is normalized in memory only.
        changed = true;
    }

    // Keep the backup count inside the slider range.
    let keep_raw = values
        .get("update_backup_keep_count")
        .cloned()
        .unwrap_or(Value::Null);
    let keep = py_int(&keep_raw).unwrap_or(2).clamp(1, 5);
    if !py_equals_int(&keep_raw, keep) {
        values.insert("update_backup_keep_count".into(), Value::from(keep));
        changed = true;
    }

    let dc_raw = values.get("tg_proxy_dc_ip").cloned().unwrap_or(Value::Null);
    let dc_text = if py_truthy(&dc_raw) {
        py_str(&dc_raw)
    } else {
        String::new()
    };
    let dc_text = dc_text.trim().to_string();
    let dc_tokens = dc_text.replace('\n', ",");
    let mut dc_present: Vec<&str> = Vec::new();
    for part in dc_tokens.split(',') {
        let token = part.trim();
        if !token.is_empty() && token.contains(':') {
            dc_present.push(token.split(':').next().unwrap_or(""));
        }
    }
    if !dc_present.contains(&"2") && dc_present.contains(&"4") {
        values.insert("tg_proxy_dc_ip".into(), Value::String(DEFAULT_DC_IP.into()));
        changed = true;
    }

    let raw_service_ids = raw
        .get("selected_service_ids")
        .cloned()
        .unwrap_or(Value::Array(Vec::new()));
    match raw_service_ids {
        Value::Array(items) => {
            let migrated = migrate_service_ids(&items);
            let migrated_values: Vec<Value> = migrated.iter().cloned().map(Value::String).collect();
            let current = values
                .get("selected_service_ids")
                .cloned()
                .unwrap_or(Value::Array(Vec::new()));
            if Value::Array(migrated_values.clone()) != current {
                values.insert("selected_service_ids".into(), Value::Array(migrated_values));
                changed = true;
            }
            if migrated.iter().any(|item| item == "fortnite") && apply_fortnite_modes(values) {
                changed = true;
            }
        }
        _ => {
            values.insert("selected_service_ids".into(), Value::Array(Vec::new()));
            changed = true;
        }
    }

    changed
}

/// Component defaults from `components.json`, `None` when the file is not a list.
fn read_component_defaults(settings_path: &Path) -> Option<Vec<Value>> {
    let components_path = settings_path.parent()?.join("components.json");
    let Some(text) = read_settings_text(&components_path) else {
        // Missing or unreadable file: Python's `read_json(..., default=[])`.
        return Some(Vec::new());
    };
    match serde_json::from_str::<Value>(&text) {
        Ok(Value::Array(items)) => Some(items),
        Ok(_) => None,
        Err(_) => Some(Vec::new()),
    }
}

// ---------------------------------------------------------------------------
// Cross-process file lock
// ---------------------------------------------------------------------------

/// Advisory lock next to `settings.json`. Both the Python bridge and the Rust
/// supervisor write through the core, so a shared lock prevents a
/// read-modify-write race from losing a concurrent update.
struct SettingsFileLock {
    path: PathBuf,
}

impl SettingsFileLock {
    fn acquire(settings_path: &Path) -> Result<Self> {
        let file_name = settings_path
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("settings.json");
        let lock_path = settings_path.with_file_name(format!("{file_name}.lock"));
        if let Some(parent) = lock_path.parent() {
            std::fs::create_dir_all(parent).map_err(|error| CoreError::io(parent, error))?;
        }
        for _ in 0..200 {
            match std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&lock_path)
            {
                Ok(_) => return Ok(Self { path: lock_path }),
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {
                    std::thread::sleep(std::time::Duration::from_millis(5));
                }
                Err(error) => return Err(CoreError::io(&lock_path, error)),
            }
        }
        Err(CoreError::Other(format!(
            "timed out waiting for settings lock {}",
            lock_path.display()
        )))
    }
}

impl Drop for SettingsFileLock {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.path);
    }
}

// ---------------------------------------------------------------------------
// Store
// ---------------------------------------------------------------------------

/// Settings file facade with tolerant loading and atomic saving.
#[derive(Debug, Clone)]
pub struct SettingsStore {
    path: PathBuf,
    settings: AppSettings,
    values: Map<String, Value>,
    unknown: Map<String, Value>,
    warnings: Vec<String>,
}

impl SettingsStore {
    /// Open without touching the file (the supervisor writes lazily).
    pub fn open(path: impl Into<PathBuf>) -> Result<Self> {
        let path = path.into();
        let loaded = analyze_settings(&path)?;
        let unknown = read_unknown_values(&path);
        Ok(Self {
            path,
            settings: AppSettings::from_values(&loaded.values),
            values: loaded.values,
            unknown,
            warnings: loaded.warnings,
        })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn get(&self) -> &AppSettings {
        &self.settings
    }

    /// Raw values after migrations, including any tolerated type mismatches.
    pub fn values(&self) -> &Map<String, Value> {
        &self.values
    }

    pub fn warnings(&self) -> &[String] {
        &self.warnings
    }

    pub fn reload(&mut self) -> Result<()> {
        let loaded = analyze_settings(&self.path)?;
        self.settings = AppSettings::from_values(&loaded.values);
        self.values = loaded.values;
        self.unknown = read_unknown_values(&self.path);
        self.warnings = loaded.warnings;
        Ok(())
    }

    /// Merge a change into the on-disk settings.
    ///
    /// The file is locked and reloaded first so another writer (the Python UI
    /// via PyO3 or a second supervisor) cannot be overwritten with a stale
    /// in-memory copy. Unknown keys from newer/older app versions are kept.
    pub fn update<F: FnOnce(&mut AppSettings)>(&mut self, change: F) -> Result<&AppSettings> {
        let _lock = SettingsFileLock::acquire(&self.path)?;
        self.reload()?;
        change(&mut self.settings);
        self.settings.normalize();
        let mut values = self.settings.to_values().unwrap_or_default();
        for (key, value) in &self.unknown {
            values.insert(key.clone(), value.clone());
        }
        self.values = values;
        self.save()?;
        Ok(&self.settings)
    }

    /// Save with the same "temp file + replace, fall back to in-place" strategy
    /// as `StorageManager.write_json`, so a locked file never loses settings.
    /// Unknown keys from newer/older app versions stay in the file.
    pub fn save(&self) -> Result<()> {
        let mut values = self.values.clone();
        for (key, value) in &self.unknown {
            values.insert(key.clone(), value.clone());
        }
        write_settings_file(&self.path, &values)
    }
}

fn write_settings_file(path: &Path, values: &Map<String, Value>) -> Result<()> {
    let text = serde_json::to_string_pretty(&Value::Object(values.clone()))
        .map_err(|error| CoreError::Other(error.to_string()))?;
    let newline = settings_newline();
    let mut bytes = if newline == "\r\n" {
        text.replace('\n', "\r\n").into_bytes()
    } else {
        text.into_bytes()
    };
    bytes.extend_from_slice(newline.as_bytes());
    write_atomic(path, &bytes)
}

/// Line ending the file is written with.
///
/// `StorageManager.write_json` opens the file in text mode, so Python produces
/// the host convention (CRLF on Windows, LF elsewhere). Following the same rule
/// keeps a Rust rewrite byte-identical to a Python rewrite of the same file.
fn settings_newline() -> &'static str {
    if std::env::consts::OS == "windows" {
        "\r\n"
    } else {
        "\n"
    }
}

/// Copy a damaged settings file next to the original, like
/// `StorageManager._backup_invalid_json` (`<name>.<reason>-<stamp>.bak`).
fn backup_invalid(path: &Path, reason: &str) {
    let name = path
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or("settings.json");
    let backup = path.with_file_name(format!("{name}.{reason}-{}.bak", utc_stamp()));
    let _ = std::fs::copy(path, backup);
}

fn utc_stamp() -> String {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default();
    let seconds = now.as_secs() as i64;
    let micros = now.subsec_micros();
    let days = seconds.div_euclid(86_400);
    let rest = seconds.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    format!(
        "{year:04}{month:02}{day:02}-{:02}{:02}{:02}-{micros:06}",
        rest / 3600,
        (rest % 3600) / 60,
        rest % 60
    )
}

/// Howard Hinnant's `civil_from_days`.
fn civil_from_days(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let year = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let month = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (if month <= 2 { year + 1 } else { year }, month, day)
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
            "2:149.154.167.220\n4:149.154.167.220"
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
    fn roundtrip_preserves_unknown_keys() {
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
        assert_eq!(saved.get("unknown_key").unwrap(), &Value::from(42));
        assert_eq!(saved.get("theme").unwrap(), "dark");
    }

    #[test]
    fn wrong_type_is_preserved_in_values_and_default_in_model() {
        let dir = temp_dir("badtype");
        let path = dir.join("settings.json");
        std::fs::write(&path, r#"{"tg_proxy_port":"not-a-port","theme":"dark"}"#).unwrap();

        let loaded = analyze_settings(&path).unwrap();
        assert_eq!(
            loaded.values.get("tg_proxy_port"),
            Some(&Value::String("not-a-port".into()))
        );
        let store = SettingsStore::open(&path).unwrap();
        assert_eq!(store.get().tg_proxy_port, 1443);
        assert_eq!(store.get().theme, "dark");
    }

    #[test]
    fn dc_ids_default_and_parse() {
        assert_eq!(parse_dc_ids(""), vec![2, 4]);
        assert_eq!(parse_dc_ids("4:149.154.167.91"), vec![4]);
        assert_eq!(parse_dc_ids("1:1.2.3.4\n2:5.6.7.8"), vec![1, 2]);
    }

    #[test]
    fn legacy_themes_follow_python_table() {
        assert_eq!(
            migrate_legacy_theme("midnight"),
            Some(("dark", DEFAULT_ACCENT))
        );
        assert_eq!(
            migrate_legacy_theme("Light Blue"),
            Some(("light", LIGHT_BLUE_ACCENT))
        );
        assert_eq!(
            migrate_legacy_theme("night"),
            Some(("dark", DEFAULT_ACCENT))
        );
        assert_eq!(migrate_legacy_theme("OLED"), Some(("oled", DEFAULT_ACCENT)));
        assert_eq!(
            migrate_legacy_theme("solarized"),
            Some(("light", DEFAULT_ACCENT))
        );
        assert_eq!(migrate_legacy_theme("dark"), None);
        assert_eq!(migrate_legacy_theme("light"), None);
        assert_eq!(migrate_legacy_theme("oled"), None);
    }

    #[test]
    fn fortnite_rules_force_modes() {
        let mut values = AppSettings::to_values(&AppSettings::default()).unwrap();
        values.insert("zapret_ipset_mode".into(), Value::String("none".into()));
        values.insert(
            "zapret_game_filter_mode".into(),
            Value::String("tcp".into()),
        );
        assert!(apply_fortnite_modes(&mut values));
        assert_eq!(
            values.get("zapret_ipset_mode").and_then(Value::as_str),
            Some("any")
        );
        assert_eq!(
            values
                .get("zapret_game_filter_mode")
                .and_then(Value::as_str),
            Some("tcpudp")
        );
        assert!(!apply_fortnite_modes(&mut values));
    }

    #[test]
    fn steam_and_twitch_are_migrated_and_unknown_catalog_ids_survive() {
        let items = vec![
            Value::String("steam".into()),
            Value::String("twitch".into()),
            Value::String("youtube".into()),
            Value::String(" bogus ".into()),
            Value::String(" discord ".into()),
            Value::String("discord".into()),
            Value::Number(5.into()),
        ];
        assert_eq!(
            migrate_service_ids(&items),
            vec!["clouds", "fortnite", "youtube", "bogus", "discord"]
        );
    }

    #[test]
    fn save_preserves_unknown_keys_and_fills_missing_ones() {
        let dir = temp_dir("save");
        let path = dir.join("settings.json");
        std::fs::write(&path, r#"{"theme":"light","extra":1}"#).unwrap();
        let warnings = save_settings_json(&path, r#"{"theme":"dark"}"#).unwrap();
        assert!(warnings.iter().any(|item| item.contains("tg_proxy_port")));
        let saved: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
        assert_eq!(saved.get("theme").unwrap(), "dark");
        assert_eq!(saved.get("extra").unwrap(), &Value::from(1));
        assert_eq!(saved.get("tg_proxy_port").unwrap(), &Value::from(1443u64));
    }

    #[test]
    fn routing_rules_survive_a_load_save_round_trip() {
        let dir = temp_dir("routing");
        let path = dir.join("settings.json");
        let rules = r#"[
            {"id":"youtube","enabled":true,"hostlist":["googlevideo.com"],
             "strategy_id":"base|general.bat","sections":[]}
        ]"#;
        std::fs::write(
            &path,
            format!(r#"{{"theme":"dark","routing_rules":{rules}}}"#),
        )
        .unwrap();

        let loaded = analyze_settings(&path).unwrap();
        let stored = loaded
            .values
            .get("routing_rules")
            .and_then(Value::as_array)
            .expect("routing_rules must be known to the loader");
        assert_eq!(stored.len(), 1);
        assert_eq!(
            stored[0].get("strategy_id").and_then(Value::as_str),
            Some("base|general.bat")
        );

        let mut store = SettingsStore::open(&path).unwrap();
        assert_eq!(store.get().routing_rules.len(), 1);
        store
            .update(|settings| settings.theme = "light".into())
            .unwrap();
        let saved: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
        assert_eq!(
            saved
                .get("routing_rules")
                .unwrap()
                .as_array()
                .unwrap()
                .len(),
            1
        );
    }

    #[test]
    fn missing_routing_rules_default_to_an_empty_list() {
        let dir = temp_dir("routing-default");
        let path = dir.join("settings.json");
        std::fs::write(&path, r#"{"theme":"dark"}"#).unwrap();
        let loaded = analyze_settings(&path).unwrap();
        assert_eq!(
            loaded.values.get("routing_rules"),
            Some(&Value::Array(Vec::new()))
        );
    }

    #[test]
    fn save_rejects_invalid_json() {
        let dir = temp_dir("save-invalid");
        let path = dir.join("settings.json");
        assert!(save_settings_json(&path, "{not json").is_err());
        assert!(!path.exists());
    }

    #[test]
    fn invalid_json_is_backed_up_next_to_the_file() {
        let dir = temp_dir("backup");
        let path = dir.join("settings.json");
        std::fs::write(&path, "{oops").unwrap();
        let loaded = analyze_settings(&path).unwrap();
        assert!(loaded.changed);
        let backups: Vec<PathBuf> = std::fs::read_dir(&dir)
            .unwrap()
            .filter_map(|entry| entry.ok())
            .map(|entry| entry.path())
            .filter(|path| path.to_string_lossy().contains(".invalid-"))
            .collect();
        assert_eq!(backups.len(), 1);
        assert_eq!(std::fs::read_to_string(&backups[0]).unwrap(), "{oops");
    }
}
