//! Parity fixtures for `SettingsManager.load()`
//! (`src/zapret_zen/services/settings.py:38`).
//!
//! Every file in `tests/fixtures/settings/` is loaded through the Rust pipeline
//! and checked twice: generically (only known keys, complete object) and against
//! the migration this fixture exists for. The Python side of the same comparison
//! lives in `tests/test_settings_parity.py`, which runs
//! `SettingsManager.load()` over the very same files and compares `asdict()`
//! with `settings_load_json`.
//!
//! Each fixture is copied into a temporary data directory together with the
//! `components.json` below, because the first-load migration reads component
//! defaults from there.

use std::path::{Path, PathBuf};

use serde_json::{Map, Value};
use zen_core::settings::{
    AppSettings, DEFAULT_YOUTUBE_WS_MODE, LoadedSettings, analyze_settings, load_settings,
};

const COMPONENTS: &str = r#"[
  {"id": "zapret", "name": "Zapret", "command": ["cmd.exe", "/c", "general.bat"], "enabled": true, "autostart": false},
  {"id": "tg-ws-proxy", "name": "Tg-Ws-Proxy", "command": [], "enabled": true, "autostart": true},
  {"id": "dns-manager", "name": "DNS Manager", "command": [], "enabled": false, "autostart": false},
  {"id": "  ", "name": "No id"},
  "not-an-object"
]"#;

fn fixtures_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/settings")
}

fn fixtures() -> Vec<String> {
    let mut names: Vec<String> = std::fs::read_dir(fixtures_dir())
        .expect("fixtures directory")
        .filter_map(|entry| entry.ok())
        .map(|entry| entry.file_name().to_string_lossy().to_string())
        .filter(|name| name.ends_with(".json"))
        .collect();
    names.sort();
    names
}

/// Copy one fixture into a fresh data directory with `components.json`.
fn stage(name: &str, tag: &str) -> PathBuf {
    let root = std::env::temp_dir().join(format!(
        "zen-settings-parity-{tag}-{}-{name}",
        std::process::id()
    ));
    let _ = std::fs::remove_dir_all(&root);
    std::fs::create_dir_all(&root).unwrap();
    std::fs::copy(fixtures_dir().join(name), root.join("settings.json")).unwrap();
    std::fs::write(root.join("components.json"), COMPONENTS).unwrap();
    root
}

fn get<'a>(loaded: &'a LoadedSettings, key: &str) -> &'a Value {
    loaded
        .values
        .get(key)
        .unwrap_or_else(|| panic!("settings value {key:?} is missing"))
}

fn text<'a>(loaded: &'a LoadedSettings, key: &str) -> &'a str {
    get(loaded, key)
        .as_str()
        .unwrap_or_else(|| panic!("settings value {key:?} is not a string"))
}

#[test]
fn fixtures_cover_the_required_cases() {
    let names = fixtures();
    for required in [
        "empty.json",
        "legacy-midnight.json",
        "broken-types.json",
        "extra-keys.json",
        "full-valid.json",
    ] {
        assert!(
            names.iter().any(|name| name == required),
            "fixture {required} is missing"
        );
    }
    assert!(
        names.len() >= 5,
        "at least five fixtures expected: {names:?}"
    );
}

#[test]
fn every_fixture_loads_only_known_keys() {
    let known: Vec<String> = AppSettings::known_keys();
    for name in fixtures() {
        let root = stage(&name, "keys");
        let loaded = analyze_settings(&root.join("settings.json")).unwrap();
        let keys: Vec<String> = loaded.values.keys().cloned().collect();
        assert_eq!(keys, known, "{name}: keys differ from AppSettings");
        for key in keys {
            assert!(
                loaded.values.get(&key).is_some(),
                "{name}: key {key} is empty"
            );
        }
        assert!(loaded.changed, "{name}: load() should rewrite the file");
        let _ = std::fs::remove_dir_all(&root);
    }
}

#[test]
fn empty_file_uses_defaults_and_backs_up() {
    let root = stage("empty.json", "empty");
    let loaded = analyze_settings(&root.join("settings.json")).unwrap();

    assert!(loaded.changed);
    assert!(
        loaded
            .warnings
            .iter()
            .any(|warning| warning.contains("empty")),
        "warnings: {:?}",
        loaded.warnings
    );
    let backups: Vec<String> = std::fs::read_dir(&root)
        .unwrap()
        .filter_map(|entry| entry.ok())
        .map(|entry| entry.file_name().to_string_lossy().to_string())
        .filter(|name| name.starts_with("settings.json.empty-") && name.ends_with(".bak"))
        .collect();
    assert_eq!(backups.len(), 1, "backups: {backups:?}");

    assert_eq!(text(&loaded, "theme"), "system");
    assert_eq!(text(&loaded, "language"), "en");
    // First-load component migration reads components.json.
    assert_eq!(
        get(&loaded, "enabled_component_ids"),
        &serde_json::json!(["zapret", "tg-ws-proxy"])
    );
    assert_eq!(
        get(&loaded, "autostart_component_ids"),
        &serde_json::json!(["tg-ws-proxy"])
    );
    assert_eq!(
        get(&loaded, "component_selection_initialized"),
        &Value::Bool(true)
    );
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn invalid_json_is_backed_up_and_replaced_with_defaults() {
    let root = stage("invalid-json.json", "invalid");
    let loaded = analyze_settings(&root.join("settings.json")).unwrap();

    assert!(loaded.changed);
    assert!(
        loaded
            .warnings
            .iter()
            .any(|warning| warning.contains("not valid JSON")),
        "warnings: {:?}",
        loaded.warnings
    );
    let backups: Vec<String> = std::fs::read_dir(&root)
        .unwrap()
        .filter_map(|entry| entry.ok())
        .map(|entry| entry.file_name().to_string_lossy().to_string())
        .filter(|name| name.starts_with("settings.json.invalid-") && name.ends_with(".bak"))
        .collect();
    assert_eq!(backups.len(), 1, "backups: {backups:?}");

    assert_eq!(text(&loaded, "theme"), "system");
    assert_eq!(text(&loaded, "language"), "en");
    assert_eq!(
        get(&loaded, "enabled_component_ids"),
        &serde_json::json!(["zapret", "tg-ws-proxy"])
    );
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn legacy_midnight_becomes_dark() {
    let root = stage("legacy-midnight.json", "midnight");
    let loaded = analyze_settings(&root.join("settings.json")).unwrap();

    assert_eq!(text(&loaded, "theme"), "dark");
    assert_eq!(text(&loaded, "accent_color"), "#bfc3c9");
    assert_eq!(get(&loaded, "tg_proxy_port"), &Value::from(9050));
    assert_eq!(get(&loaded, "start_in_tray"), &Value::Bool(true));
    // The first-load migration still runs: the fixture has no init flag.
    assert_eq!(
        get(&loaded, "enabled_component_ids"),
        &serde_json::json!(["zapret", "tg-ws-proxy"])
    );
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn legacy_light_blue_becomes_light_and_keeps_accent() {
    let root = stage("legacy-light-blue.json", "light-blue");
    let loaded = analyze_settings(&root.join("settings.json")).unwrap();

    assert_eq!(text(&loaded, "theme"), "light");
    assert_eq!(text(&loaded, "accent_color"), "#ff8800");
    assert_eq!(text(&loaded, "language"), "ru");
    assert_eq!(text(&loaded, "zapret_ipset_mode"), "none");
    assert_eq!(text(&loaded, "zapret_game_filter_mode"), "tcp");
    assert_eq!(get(&loaded, "update_backup_keep_count"), &Value::from(4));
    assert_eq!(
        text(&loaded, "tg_proxy_dc_ip"),
        "1:1.2.3.4\n2:5.6.7.8\n4:9.9.9.9"
    );
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn broken_types_are_kept_but_migrations_still_apply() {
    let root = stage("broken-types.json", "broken");
    let loaded = analyze_settings(&root.join("settings.json")).unwrap();

    // Untouched wrong types survive, exactly like `AppSettings(**raw)`.
    assert_eq!(get(&loaded, "tg_proxy_port"), &Value::from("not-a-port"));
    assert_eq!(get(&loaded, "tg_proxy_buf_kb"), &Value::from("512"));
    assert_eq!(get(&loaded, "notifications_enabled"), &Value::from("yes"));
    assert_eq!(get(&loaded, "pending_mod_welcome"), &serde_json::json!([]));

    // Migrations and clamps run on top.
    assert_eq!(get(&loaded, "update_backup_keep_count"), &Value::from(5));
    assert_eq!(text(&loaded, "zapret_ipset_mode"), "loaded");
    assert_eq!(text(&loaded, "zapret_game_filter_mode"), "disabled");
    assert_eq!(text(&loaded, "selected_runtime_mode"), "zapret");
    assert_eq!(text(&loaded, "youtube_ws_mode"), DEFAULT_YOUTUBE_WS_MODE);
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn unknown_keys_are_dropped() {
    let root = stage("extra-keys.json", "extra");
    let loaded = analyze_settings(&root.join("settings.json")).unwrap();

    assert!(loaded.values.get("unknown_root_key").is_none());
    assert!(loaded.values.get("legacy_theme").is_none());
    assert_eq!(text(&loaded, "theme"), "dark");
    assert_eq!(text(&loaded, "zapret_ipset_mode"), "any");
    assert_eq!(text(&loaded, "zapret_game_filter_mode"), "tcpudp");
    // steam/twitch map to clouds/fortnite; extended catalog ids survive.
    assert_eq!(
        get(&loaded, "selected_service_ids"),
        &serde_json::json!(["youtube", "clouds", "fortnite", "bogus"])
    );
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn full_valid_file_is_returned_unchanged() {
    let root = stage("full-valid.json", "full");
    let path = root.join("settings.json");
    let original: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
    let loaded = analyze_settings(&path).unwrap();

    assert_eq!(Value::Object(loaded.values.clone()), original);
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn service_migration_keeps_order_and_duplicates() {
    let root = stage("service-migration.json", "services");
    let loaded = analyze_settings(&root.join("settings.json")).unwrap();

    assert_eq!(
        get(&loaded, "selected_service_ids"),
        &serde_json::json!(["clouds", "fortnite", "youtube", "discord"])
    );
    // fortnite is preserved now and forces the same modes as Python.
    assert_eq!(text(&loaded, "zapret_ipset_mode"), "any");
    assert_eq!(text(&loaded, "zapret_game_filter_mode"), "tcpudp");
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn load_writes_the_normalized_file() {
    for name in fixtures() {
        let root = stage(&name, "write");
        let path = root.join("settings.json");
        let loaded = load_settings(&path).unwrap();

        let written: Value =
            serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
        assert_eq!(
            written,
            Value::Object(loaded.values.clone()),
            "{name}: file differs from the returned settings"
        );
        // A second load must produce the same values.
        let again = load_settings(&path).unwrap();
        let first: Map<String, Value> = loaded.values;
        assert_eq!(again.values, first, "{name}: load is not stable");

        let _ = std::fs::remove_dir_all(&root);
    }
}
