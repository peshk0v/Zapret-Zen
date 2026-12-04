//! Native module `zapret_zen_core`.
//!
//! Scope of the first increment: pure, deterministic functions that the UI and
//! the Python backend worker can call today, with byte-identical behaviour to
//! their Python counterparts. Long-running work (component supervision) stays in
//! the `zapret-zen-core` sidecar, not in the UI process.

use std::collections::HashMap;
use std::path::Path;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use zen_core::collections::Collections;
use zen_core::command as command_compiler;
use zen_core::lists;
use zen_core::ports;
use zen_core::runtime;
use zen_core::settings;
use zen_core::strategy;
use zen_supervisor::action_error_source;

/// Version of the native core.
#[pyfunction]
fn core_version() -> &'static str {
    zen_core::CORE_VERSION
}

/// `winws2.exe` arguments parsed out of a general `.bat` file, or `None`.
#[pyfunction]
fn parse_strategy(text: &str, variables: HashMap<String, String>) -> Option<Vec<String>> {
    strategy::parse_strategy_text(text, &variables).map(|command| command.argv)
}

/// Merge two list files with the conflict table applied.
#[pyfunction]
#[pyo3(signature = (filename, existing, incoming, opposite = Vec::new()))]
fn merge_lists(
    filename: &str,
    existing: Vec<String>,
    incoming: Vec<String>,
    opposite: Vec<String>,
) -> Vec<String> {
    lists::merge_with_conflict_resolution(filename, &existing, &incoming, &opposite)
}

/// `--wf-udp-out=` style ranges minus the excluded ports.
#[pyfunction]
fn subtract_port_ranges(value: &str, excluded: &str) -> String {
    let ranges = ports::parse_port_ranges(value);
    let excluded = ports::parse_port_ranges(excluded);
    ports::format_port_ranges(&ports::subtract_port_ranges(&ranges, &excluded))
}

/// Rewrite every UDP filter argument in a command line.
#[pyfunction]
fn exclude_udp_ports(args: Vec<String>, excluded: &str) -> Vec<String> {
    ports::exclude_udp_ports(&args, &ports::parse_port_ranges(excluded))
}

#[pyfunction]
fn normalize_domain(value: &str) -> String {
    lists::normalize_domain(value)
}

#[pyfunction]
fn normalize_ip(value: &str) -> String {
    lists::normalize_ip(value)
}

/// Keys the Rust settings model understands.
#[pyfunction]
fn known_settings_keys() -> Vec<String> {
    zen_core::settings::AppSettings::known_keys()
}

/// Default settings serialized as JSON (the Python side owns presentation).
#[pyfunction]
fn default_settings_json() -> String {
    serde_json::to_string(&zen_core::settings::AppSettings::default()).unwrap_or_default()
}

/// Run every `SettingsManager.load()` migration and return the settings object.
///
/// The file is rewritten when Python would rewrite it. OS-specific lookups
/// (UI language, Windows app theme) stay in Python: a missing key keeps the
/// default here.
#[pyfunction]
fn settings_load_json(path: &str) -> PyResult<String> {
    settings::load_settings_json(Path::new(path))
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Write a complete settings object, dropping unknown keys.
///
/// Returns newline-separated warnings (empty when the payload was already
/// canonical). Invalid JSON raises `ValueError`; nothing is written in that case.
#[pyfunction]
fn settings_save_json(path: &str, json: &str) -> PyResult<String> {
    let warnings = settings::save_settings_json(Path::new(path), json)
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    Ok(warnings.join("\n"))
}

/// Replace the managed block in a `hosts` file.
#[pyfunction]
fn apply_hosts_block(content: &str, entries: Vec<String>) -> String {
    zen_core::hosts::apply_managed_block(content, &entries)
}

/// Which subsystem an action error belongs to (`backend_worker._action_error_source`).
#[pyfunction]
fn action_source(action: &str) -> &'static str {
    action_error_source(action)
}

/// Compile a zapret2 strategy into `{executable, argv, capture, warnings}`.
///
/// `dialect` is `windows` or `linux`; `options_json` carries the active runtime
/// directories, VPN context and the Linux `--qnum`/`nfqws2` path.
#[pyfunction]
fn compose_command(
    paths_json: &str,
    settings_json: &str,
    script_name: &str,
    dialect: &str,
    options_json: &str,
) -> PyResult<String> {
    command_compiler::compose_command(
        paths_json,
        settings_json,
        script_name,
        dialect,
        options_json,
    )
    .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Build the active zapret runtime and return the JSON plan.
///
/// `settings_json` is the `AppSettings` object plus the selection hints
/// `selected_bundle_root`, `selected_bundle_id` and `selected_script_name`.
#[pyfunction]
fn prepare_runtime(paths_json: &str, settings_json: &str) -> PyResult<String> {
    // The platform decides which engine pack is the base runtime, and on Linux
    // where the active tree must live so nfqws2 can read it after dropping
    // privileges.
    let platform = zen_platform::system();
    let capabilities = platform.capabilities();
    let cache_root = platform.runtime_cache_root().ok().flatten();
    runtime::prepare_runtime_json_with_pack(
        paths_json,
        settings_json,
        capabilities.runtime_pack,
        cache_root.as_deref(),
    )
    .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Layered collection values (`FilesManager.read_collection`).
#[pyfunction]
fn read_collection(paths_json: &str, kind: &str) -> PyResult<Vec<String>> {
    let collections = Collections::from_json(paths_json)
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    collections
        .read_collection(kind)
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Replace a collection and return the resulting values.
#[pyfunction]
fn write_collection(paths_json: &str, kind: &str, values: Vec<String>) -> PyResult<Vec<String>> {
    let collections = Collections::from_json(paths_json)
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    collections
        .write_collection(kind, &values)
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Add raw text values to a collection and return the resulting values.
#[pyfunction]
fn add_collection_values(paths_json: &str, kind: &str, raw_text: &str) -> PyResult<Vec<String>> {
    let collections = Collections::from_json(paths_json)
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    collections
        .add_collection_values(kind, raw_text)
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Remove one value from a collection and return the resulting values.
#[pyfunction]
fn remove_collection_value(paths_json: &str, kind: &str, value: &str) -> PyResult<Vec<String>> {
    let collections = Collections::from_json(paths_json)
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    collections
        .remove_collection_value(kind, value)
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Rebuild `merged_runtime/_materialized_lists`; returns `true` on success.
#[pyfunction]
fn rebuild_materialized_collections(paths_json: &str) -> PyResult<bool> {
    let collections = Collections::from_json(paths_json)
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    collections
        .rebuild_materialized_collections()
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    Ok(true)
}

#[pymodule]
fn zapret_zen_core(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("__version__", zen_core::CORE_VERSION)?;
    module.add("PROTOCOL_VERSION", zen_supervisor::PROTOCOL_VERSION)?;
    module.add_function(wrap_pyfunction!(core_version, module)?)?;
    module.add_function(wrap_pyfunction!(parse_strategy, module)?)?;
    module.add_function(wrap_pyfunction!(merge_lists, module)?)?;
    module.add_function(wrap_pyfunction!(subtract_port_ranges, module)?)?;
    module.add_function(wrap_pyfunction!(exclude_udp_ports, module)?)?;
    module.add_function(wrap_pyfunction!(normalize_domain, module)?)?;
    module.add_function(wrap_pyfunction!(normalize_ip, module)?)?;
    module.add_function(wrap_pyfunction!(known_settings_keys, module)?)?;
    module.add_function(wrap_pyfunction!(default_settings_json, module)?)?;
    module.add_function(wrap_pyfunction!(settings_load_json, module)?)?;
    module.add_function(wrap_pyfunction!(settings_save_json, module)?)?;
    module.add_function(wrap_pyfunction!(apply_hosts_block, module)?)?;
    module.add_function(wrap_pyfunction!(action_source, module)?)?;
    module.add_function(wrap_pyfunction!(compose_command, module)?)?;
    module.add_function(wrap_pyfunction!(prepare_runtime, module)?)?;
    module.add_function(wrap_pyfunction!(read_collection, module)?)?;
    module.add_function(wrap_pyfunction!(write_collection, module)?)?;
    module.add_function(wrap_pyfunction!(add_collection_values, module)?)?;
    module.add_function(wrap_pyfunction!(remove_collection_value, module)?)?;
    module.add_function(wrap_pyfunction!(rebuild_materialized_collections, module)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wrappers_expose_core_behaviour() {
        assert_eq!(core_version(), zen_core::CORE_VERSION);
        assert_eq!(
            normalize_domain("HTTPS://WWW.Example.COM/x"),
            "example.com".to_string()
        );
        let merged = merge_lists(
            "list-general.txt",
            vec!["a".into()],
            vec!["b".into(), "a".into()],
            Vec::new(),
        );
        assert_eq!(merged, vec!["a".to_string(), "b".to_string()]);
        assert_eq!(
            subtract_port_ranges("100-200", "150-160"),
            "100-149,161-200"
        );
        assert_eq!(action_source("start_component"), "backend");
    }

    #[test]
    fn strategy_wrapper_returns_argv() {
        let mut variables = HashMap::new();
        variables.insert("%BIN%".to_string(), "C:\\bin\\".to_string());
        let argv = parse_strategy(
            "\"%BIN%winws2.exe\" --filter-tcp=443 --dpi-desync=split2\n",
            variables,
        )
        .expect("argv");
        assert_eq!(argv, vec!["--filter-tcp=443", "--dpi-desync=split2"]);
    }

    #[test]
    fn settings_bridge_loads_and_saves() {
        let dir = std::env::temp_dir().join(format!("zen-py-settings-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("settings.json");
        std::fs::write(&path, r#"{"theme":"midnight","unknown_key":1}"#).unwrap();
        let path = path.to_str().expect("utf-8 path");

        let loaded = settings_load_json(path).expect("load");
        let value: serde_json::Value = serde_json::from_str(&loaded).unwrap();
        assert_eq!(value["theme"], "dark");
        assert_eq!(value["accent_color"], "#7380ff");
        assert!(value.get("unknown_key").is_none());

        assert_eq!(settings_save_json(path, &loaded).unwrap(), "");
        assert!(settings_save_json(path, "{oops").is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
