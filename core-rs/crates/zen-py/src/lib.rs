//! Native module `zapret_zen_core`.
//!
//! Scope of the first increment: pure, deterministic functions that the UI and
//! the Python backend worker can call today, with byte-identical behaviour to
//! their Python counterparts. Long-running work (component supervision) stays in
//! the `zapret-zen-core` sidecar, not in the UI process.

use std::collections::HashMap;
use std::path::{Path, PathBuf};

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use serde_json::{Value, json};

use zen_core::collections::Collections;
use zen_core::command as command_compiler;
use zen_core::install::{self, InstallMethod, TargetArch};
use zen_core::lists;
use zen_core::ports;
use zen_core::routing;
use zen_core::runtime;
use zen_core::settings;
use zen_core::smart_select;
use zen_core::strategy;
use zen_core::{autotune, diagnostics, mods, tg_proxy, updates};
use zen_platform::PlatformSystem;
use zen_platform::probe;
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

/// Build `tg-ws-proxy-rs` argv from a settings JSON object.
///
/// Returns `{secret, args, warnings}` as JSON. `log_file` is optional; when set
/// it is passed as `--log-file`.
#[pyfunction]
#[pyo3(signature = (settings_json, log_file = None))]
fn tg_proxy_argv_json(settings_json: &str, log_file: Option<String>) -> PyResult<String> {
    let settings: settings::AppSettings =
        serde_json::from_str(settings_json.trim_start_matches('\u{feff}'))
            .map_err(|error| PyValueError::new_err(format!("invalid settings JSON: {error}")))?;
    let options = tg_proxy::TgProxyOptions::from_settings(&settings, log_file.map(PathBuf::from));
    let invocation = tg_proxy::build_argv(&options);
    serde_json::to_string(&json!({
        "secret": invocation.secret,
        "args": invocation.args,
        "warnings": invocation.warnings,
    }))
    .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `tg://` and `https://t.me/` links with the `dd` Fake TLS secret prefix.
#[pyfunction]
fn tg_proxy_connect_links(host: &str, port: u16, secret: &str) -> Vec<String> {
    tg_proxy::connect_links(host, port, secret).to_vec()
}

/// Normalize a raw proxy secret (trim, lowercase, strip a leading `dd`).
#[pyfunction]
fn tg_proxy_normalize_secret(raw: &str) -> (String, Option<String>) {
    tg_proxy::normalize_secret(raw)
}

/// Normalize a user domain exactly like `smart_autoselect.normalize_domain`.
#[pyfunction]
fn smart_normalize_domain(value: &str) -> String {
    smart_select::normalize_domain(value)
}

/// Compose routing profiles into the base argv (`strategy_composer`).
#[pyfunction]
fn compose_routing_json(
    base_json: &str,
    rules_json: &str,
    strategies_json: &str,
) -> PyResult<String> {
    routing::compose_json(base_json, rules_json, strategies_json)
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Run the smart auto-select algorithm over the JSON scan matrix.
#[pyfunction]
fn smart_select_json(scans_json: &str, domains_json: &str, cancelled: bool) -> PyResult<String> {
    smart_select::select_smart_json(scans_json, domains_json, cancelled)
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Run one diagnostic target (`curl`/`ping`) and return `{status, latency_ms}`.
#[pyfunction]
fn probe_target_json(target_json: &str) -> PyResult<String> {
    let target: Value = serde_json::from_str(target_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid target JSON: {error}")))?;
    let (status, latency) = probe::check_target(&target);
    serde_json::to_string(&json!({
        "status": status.as_str(),
        "latency_ms": latency,
    }))
    .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `components._parse_ping_latency` in milliseconds.
#[pyfunction]
fn parse_ping_latency(output: &str) -> Option<f64> {
    probe::parse_ping_latency(output)
}

/// `zapret_probes.youtube_ws_probe_status` for the default probe URL.
#[pyfunction]
fn probe_youtube_ws(url: &str) -> String {
    probe::youtube_ws_status_system(url).as_str().to_string()
}

/// Fold `(target, raw_status)` pairs into the diagnostics aggregate JSON.
#[pyfunction]
fn diagnostics_aggregate_json(entries_json: &str) -> PyResult<String> {
    let entries: Vec<Value> = serde_json::from_str(entries_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid entries JSON: {error}")))?;
    let parsed: Vec<(Value, diagnostics::RawStatus, Option<f64>)> = entries
        .into_iter()
        .map(|entry| {
            let target = entry.get("target").cloned().unwrap_or(Value::Null);
            let status = entry.get("status").cloned().unwrap_or(Value::Null);
            let status: diagnostics::RawStatus = serde_json::from_value(status)
                .map_err(|error| PyValueError::new_err(format!("invalid status: {error}")))?;
            let latency = entry
                .get("latency_ms")
                .and_then(Value::as_f64)
                .filter(|value| value.is_finite() && *value >= 0.0);
            Ok((target, status, latency))
        })
        .collect::<PyResult<_>>()?;
    let aggregate = diagnostics::evaluate_target_results_measured(&parsed);
    serde_json::to_string(&aggregate).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `components._convert_test_target`: one `targets.txt` row to a target object.
#[pyfunction]
fn diagnostics_convert_target_json(name: &str, value: &str) -> String {
    serde_json::to_string(&diagnostics::convert_test_target(name, value)).unwrap_or_default()
}

/// `components._load_standard_test_targets` without touching the disk:
/// the caller passes the contents of `utils/targets.txt` (or `None`).
#[pyfunction]
fn diagnostics_standard_targets_json(
    targets_text: Option<&str>,
    selected_services_json: &str,
) -> PyResult<String> {
    let selected: Vec<String> =
        serde_json::from_str(selected_services_json.trim_start_matches('\u{feff}'))
            .map_err(|error| PyValueError::new_err(format!("invalid services JSON: {error}")))?;
    let targets = diagnostics::standard_test_targets(
        targets_text,
        &selected,
        zen_core::service_rules::load_rules(),
    );
    serde_json::to_string(&targets).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `ProcessManager.list_zapret_generals`: selectable `general.bat` files.
#[pyfunction]
fn general_options_json(paths_json: &str) -> PyResult<String> {
    let value: Value = serde_json::from_str(paths_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid paths JSON: {error}")))?;
    let paths: zen_core::paths::AppPaths = serde_json::from_value(value.clone())
        .map_err(|error| PyValueError::new_err(format!("invalid paths object: {error}")))?;
    let runtime_pack = value
        .get("runtime_pack")
        .and_then(Value::as_str)
        .filter(|pack| !pack.is_empty())
        .unwrap_or(zen_core::paths::WINDOWS_RUNTIME_PACK);
    let entries = zen_core::runtime::general_options(&paths, runtime_pack, true);
    serde_json::to_string(&entries).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `ProcessManager.list_dns_presets`: base + enabled-mod DNS presets.
#[pyfunction]
fn dns_presets_json(paths_json: &str) -> PyResult<String> {
    let value: Value = serde_json::from_str(paths_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid paths JSON: {error}")))?;
    let paths: zen_core::paths::AppPaths = serde_json::from_value(value)
        .map_err(|error| PyValueError::new_err(format!("invalid paths object: {error}")))?;
    serde_json::to_string(&zen_core::dns::presets(&paths))
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Host networking backend for the current platform.
#[cfg(target_os = "macos")]
fn platform_for_networking() -> PyResult<Box<dyn PlatformSystem>> {
    Ok(zen_platform::system())
}

/// The macOS networking backend only exists in a macOS build; other host
/// builds fail clearly instead of routing DNS commands through Linux code.
#[cfg(not(target_os = "macos"))]
fn platform_for_networking() -> PyResult<Box<dyn PlatformSystem>> {
    Err(PyValueError::new_err(
        "macOS networking backend is only available in a macOS build",
    ))
}

fn parse_network_json(label: &str, text: &str) -> PyResult<Value> {
    serde_json::from_str(text.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid {label} JSON: {error}")))
}

fn parse_network_string_list(label: &str, text: &str) -> PyResult<Vec<String>> {
    serde_json::from_str::<Vec<String>>(text.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid {label} JSON: {error}")))
}

/// macOS host networking status (services, privileges, Network Extension
/// requirements and honest capture-engine capability state).
#[pyfunction]
fn macos_network_status_json() -> PyResult<String> {
    let platform = platform_for_networking()?;
    let value = platform
        .network_status()
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    serde_json::to_string(&value).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Snapshot macOS per-service DNS settings via the Rust backend.
#[pyfunction]
fn macos_dns_snapshot_json() -> PyResult<String> {
    let platform = platform_for_networking()?;
    let value = platform
        .dns_snapshot()
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    serde_json::to_string(&value).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Apply macOS DNS servers using a snapshot from [`macos_dns_snapshot_json`].
#[pyfunction]
fn macos_dns_apply_json(snapshot_json: &str, ipv4_json: &str, ipv6_json: &str) -> PyResult<()> {
    let platform = platform_for_networking()?;
    let snapshot = parse_network_json("snapshot", snapshot_json)?;
    let ipv4 = parse_network_string_list("ipv4", ipv4_json)?;
    let ipv6 = parse_network_string_list("ipv6", ipv6_json)?;
    platform
        .dns_apply(&snapshot, &ipv4, &ipv6)
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Restore macOS DNS settings from a snapshot.
#[pyfunction]
fn macos_dns_restore_json(snapshot_json: &str) -> PyResult<()> {
    let platform = platform_for_networking()?;
    let snapshot = parse_network_json("snapshot", snapshot_json)?;
    platform
        .dns_restore(&snapshot)
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Reset macOS DNS settings to DHCP/default.
#[pyfunction]
fn macos_dns_reset() -> PyResult<()> {
    let platform = platform_for_networking()?;
    platform
        .dns_reset()
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Flush the macOS DNS resolver cache.
#[pyfunction]
fn macos_dns_flush_cache() -> PyResult<()> {
    let platform = platform_for_networking()?;
    platform
        .dns_flush_cache()
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Is this collection value managed by the app (not user-removable)?
#[pyfunction]
fn collections_is_managed(paths_json: &str, kind: &str, value: &str) -> PyResult<bool> {
    let collections = zen_core::collections::Collections::from_json(paths_json)
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    Ok(collections.is_managed_collection_value(kind, value))
}

/// Build the diagnostics result object for one strategy run.
#[pyfunction]
fn diagnostics_build_result(
    aggregate_json: &str,
    all_targets_json: &str,
    ws_mode: &str,
) -> PyResult<String> {
    let aggregate: diagnostics::TargetAggregate =
        serde_json::from_str(aggregate_json.trim_start_matches('\u{feff}'))
            .map_err(|error| PyValueError::new_err(format!("invalid aggregate JSON: {error}")))?;
    let targets: Vec<Value> = serde_json::from_str(all_targets_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid targets JSON: {error}")))?;
    serde_json::to_string(&diagnostics::build_result(&aggregate, &targets, ws_mode))
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Compare two version strings the same way `_version_key` does.
#[pyfunction]
fn compare_versions(left: &str, right: &str) -> i8 {
    match autotune::compare_versions(left, right) {
        std::cmp::Ordering::Less => -1,
        std::cmp::Ordering::Equal => 0,
        std::cmp::Ordering::Greater => 1,
    }
}

/// `autotune.decide_tuning` over JSON bridge/direct probe rows.
#[pyfunction]
fn autotune_decide_json(bridges_json: &str, direct_json: &str) -> PyResult<String> {
    let bridges: Vec<autotune::BridgeResult> =
        serde_json::from_str(bridges_json.trim_start_matches('\u{feff}'))
            .map_err(|error| PyValueError::new_err(format!("invalid bridges JSON: {error}")))?;
    let direct: Vec<autotune::DirectResult> =
        serde_json::from_str(direct_json.trim_start_matches('\u{feff}'))
            .map_err(|error| PyValueError::new_err(format!("invalid direct JSON: {error}")))?;
    serde_json::to_string(&autotune::decide_tuning(&bridges, &direct))
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Normalize a raw mods index payload and return the entries as JSON.
#[pyfunction]
fn mods_normalize_index_json(raw_json: &str) -> PyResult<String> {
    let raw: Value = serde_json::from_str(raw_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid mods index JSON: {error}")))?;
    serde_json::to_string(&mods::normalize_index_entries(&raw))
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Pinned Zapret-Mods catalog embedded in the core (JSON).
#[pyfunction]
fn mods_catalog_json() -> String {
    mods::EMBEDDED_CATALOG_JSON.to_string()
}

/// Validate a mod-relative path and return the Python-facing error text.
#[pyfunction]
fn mods_validate_relative_path(relative_path: &str) -> PyResult<()> {
    mods::validate_mod_relative_path(relative_path).map_err(PyValueError::new_err)
}

/// `_version_key(version)` for release ordering.
#[pyfunction]
fn update_version_key(version: &str) -> Vec<i64> {
    updates::version_key_of(version)
}

/// Normalize GitHub release entries (`_normalize_release_entries`) as JSON.
#[pyfunction]
#[pyo3(signature = (payload_json, include_prerelease = false))]
fn normalize_release_entries_json(
    payload_json: &str,
    include_prerelease: bool,
) -> PyResult<String> {
    let payload: Value = serde_json::from_str(payload_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid release JSON: {error}")))?;
    let entries: Vec<Value> = updates::normalize_release_entries(&payload, include_prerelease)
        .into_iter()
        .map(|entry| {
            json!({
                "version": entry.version,
                "body": entry.body,
                "html_url": entry.html_url,
                "published_at": entry.published_at,
                "updated_at": entry.updated_at,
            })
        })
        .collect();
    serde_json::to_string(&entries).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `check_updates` rows for the application plus component rows.
#[pyfunction]
fn check_updates_rows_json(current_version: &str, app_release_json: &str) -> PyResult<String> {
    let release: Value = serde_json::from_str(app_release_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid release JSON: {error}")))?;
    serde_json::to_string(&updates::check_updates_rows(current_version, &release))
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Current target architecture as used in release asset names.
fn current_target_arch() -> TargetArch {
    TargetArch::host_or_x86_64()
}

/// Linux classification when the native package-owner probes are unavailable
/// (cross-platform tests and non-Linux hosts building the Python module).
#[cfg_attr(target_os = "linux", allow(dead_code))]
fn classify_linux_without_host(env_format: &str, env_aur: bool) -> InstallMethod {
    if env_aur {
        return InstallMethod::LinuxAur;
    }
    if let Some(method) = InstallMethod::parse(env_format) {
        if method.is_linux() {
            return method;
        }
    }
    InstallMethod::LinuxTarGz
}

/// Installation method and self-update policy for this host, as JSON.
///
/// `os_name` lets the Python fallback ask for a non-host platform in tests.
#[pyfunction]
#[pyo3(signature = (install_root, executable, os_name = "linux", env_format = ""))]
fn detect_install_method_json(
    install_root: &str,
    executable: &str,
    os_name: &str,
    env_format: &str,
) -> String {
    let linux = os_name.eq_ignore_ascii_case("linux");
    let env_format = if env_format.trim().is_empty()
        && matches!(
            std::env::var("ZAPRET_ZEN_APPIMAGE")
                .unwrap_or_default()
                .trim()
                .to_ascii_lowercase()
                .as_str(),
            "1" | "true" | "yes" | "on"
        ) {
        "appimage"
    } else {
        env_format
    };
    let env_aur = matches!(
        std::env::var("ZAPRET_ZEN_AUR_INSTALL")
            .unwrap_or_default()
            .trim()
            .to_ascii_lowercase()
            .as_str(),
        "1" | "true" | "yes" | "on"
    );
    let method = if linux {
        #[cfg(target_os = "linux")]
        {
            zen_platform::linux::install::detect_install_method(
                std::path::Path::new(install_root),
                std::path::Path::new(executable),
                env_format,
                env_aur,
            )
        }
        #[cfg(not(target_os = "linux"))]
        {
            let _ = (install_root, executable);
            classify_linux_without_host(env_format, env_aur)
        }
    } else {
        InstallMethod::Windows
    };
    let aur_package = if method == InstallMethod::LinuxAur {
        #[cfg(target_os = "linux")]
        {
            zen_platform::linux::install::aur_package_name(std::path::Path::new(install_root))
        }
        #[cfg(not(target_os = "linux"))]
        {
            std::env::var("ZAPRET_ZEN_AUR_PACKAGE").ok()
        }
    } else {
        None
    };
    let arch = current_target_arch();
    serde_json::to_string(&json!({
        "method": method.as_str(),
        "managed_by_package_manager": method.managed_by_package_manager(),
        "self_update_allowed": method.self_update_allowed(),
        "requires_elevation": method.requires_elevation(),
        "package_manager_hint": method.package_manager_hint(),
        "asset_kind": method.asset_kind(),
        "asset_extension": method.asset_extension(),
        "aur_package": aur_package.unwrap_or_default(),
        "target_arch": arch.as_str(),
        "install_root": install_root,
        "executable": executable,
    }))
    .unwrap_or_default()
}

/// Select the release asset for a method and architecture; JSON or empty.
#[pyfunction]
fn select_release_asset_json(assets_json: &str, method: &str, arch: &str) -> String {
    let Ok(assets) = serde_json::from_str::<Value>(assets_json.trim_start_matches('\u{feff}'))
    else {
        return String::new();
    };
    let Some(method) = InstallMethod::parse(method) else {
        return String::new();
    };
    let Some(arch) = TargetArch::parse(arch) else {
        return String::new();
    };
    let assets = assets.as_array().cloned().unwrap_or_default();
    install::pick_asset(&assets, method, arch)
        .cloned()
        .map(|asset| serde_json::to_string(&asset).unwrap_or_default())
        .unwrap_or_default()
}

/// Release asset name expected for a version, method and architecture.
#[pyfunction]
fn expected_asset_name(method: &str, arch: &str, version: &str) -> String {
    match (InstallMethod::parse(method), TargetArch::parse(arch)) {
        (Some(method), Some(arch)) => install::expected_asset_name(method, arch, version),
        _ => String::new(),
    }
}

/// Parse `SHA256SUMS.txt` and return the digest for one asset.
#[pyfunction]
fn parse_sha256sums(text: &str, asset_name: &str) -> Option<String> {
    install::parse_sha256sums(text, asset_name)
}

/// SHA-256 of a file, lower-case hex.
#[pyfunction]
fn sha256_file(path: &str) -> PyResult<String> {
    install::sha256_file(std::path::Path::new(path))
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Whether the in-app updater may run for this installation method.
#[pyfunction]
fn update_action_allowed(method: &str) -> bool {
    InstallMethod::parse(method)
        .map(InstallMethod::self_update_allowed)
        .unwrap_or(false)
}

/// Why the in-app updater is blocked, or `None`.
#[pyfunction]
fn update_block_reason(method: &str) -> Option<String> {
    InstallMethod::parse(method)
        .and_then(install::update_block_reason)
        .map(str::to_string)
}

/// Normalize a settings channel to `stable` or `beta`.
#[pyfunction]
fn normalize_update_channel(value: &str) -> &'static str {
    updates::normalize_channel(value)
}

/// Package-manager programs present on `PATH`.
#[pyfunction]
fn available_install_programs() -> Vec<String> {
    #[cfg(target_os = "linux")]
    {
        zen_platform::linux::install::available_programs()
    }
    #[cfg(not(target_os = "linux"))]
    {
        Vec::new()
    }
}

/// Privileged install command candidates for a `.deb`/`.rpm`.
#[pyfunction]
#[pyo3(signature = (method, package_path, available, elevated = true))]
fn package_install_commands_json(
    method: &str,
    package_path: &str,
    available: Vec<String>,
    elevated: bool,
) -> PyResult<String> {
    let method = InstallMethod::parse(method)
        .ok_or_else(|| PyValueError::new_err(format!("unknown install method: {method}")))?;
    let commands = install::package_install_commands(method, package_path, &available, elevated);
    serde_json::to_string(&commands).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Extract a release tar.gz safely and return `{payload_root}` as JSON.
#[pyfunction]
fn extract_tar_update_json(archive: &str, destination: &str) -> PyResult<String> {
    #[cfg(target_os = "linux")]
    {
        let payload = zen_platform::linux::install::extract_tar_gz(
            std::path::Path::new(archive),
            std::path::Path::new(destination),
        )
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
        Ok(serde_json::to_string(&json!({
            "payload_root": payload.to_string_lossy(),
        }))
        .unwrap_or_default())
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = (archive, destination);
        Err(PyValueError::new_err("tar.gz updates are Linux-only"))
    }
}

/// Deserialize `AppPaths` from the JSON bridge used by the Python layer.
fn paths_from_json(paths_json: &str) -> PyResult<zen_core::paths::AppPaths> {
    serde_json::from_str(paths_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid paths JSON: {error}")))
}

fn parse_method(method: &str) -> InstallMethod {
    InstallMethod::parse(method).unwrap_or(InstallMethod::Windows)
}

/// `app_update_context`: install method, arch, elevation and block reason.
#[pyfunction]
#[pyo3(signature = (method, install_root, executable, platform, arch, aur_package, elevation_tool, reason, install_root_writable, is_elevated))]
#[allow(clippy::too_many_arguments)]
fn app_update_context_json(
    method: &str,
    install_root: &str,
    executable: &str,
    platform: &str,
    arch: &str,
    aur_package: &str,
    elevation_tool: &str,
    reason: &str,
    install_root_writable: bool,
    is_elevated: bool,
) -> PyResult<String> {
    let context = install::app_update_context(&install::UpdateContextInput {
        method: parse_method(method),
        install_root,
        executable,
        platform,
        arch: TargetArch::parse(arch).unwrap_or(TargetArch::X86_64),
        aur_package,
        elevation_tool,
        reason,
        install_root_writable,
        is_elevated,
    });
    serde_json::to_string(&context).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `check_app_update`: mirrors, cache and the Atom fallback.
#[pyfunction]
#[pyo3(signature = (paths_json, current_version, method, arch, update_branch="", force=false))]
fn check_app_update_json(
    py: Python<'_>,
    paths_json: &str,
    current_version: &str,
    method: &str,
    arch: &str,
    update_branch: &str,
    force: bool,
) -> PyResult<String> {
    let paths = paths_from_json(paths_json)?;
    let parsed_method = parse_method(method);
    let parsed_arch = TargetArch::parse(arch).unwrap_or(TargetArch::X86_64);
    let result = py.detach(|| {
        let request = zen_supervisor::app_update::CheckRequest {
            current_version,
            update_branch,
            force,
            method: parsed_method,
            arch: parsed_arch,
        };
        let mut emit = |_stage: &str, _detail: &str| {};
        zen_supervisor::app_update::check_app_update(&paths, &request, &mut emit)
    });
    serde_json::to_string(&result).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `prepare_update`: download, verify and unpack a release asset.
#[pyfunction]
#[pyo3(signature = (paths_json, release_json, method, arch, progress=None, is_cancelled=None))]
fn prepare_app_update_json(
    py: Python<'_>,
    paths_json: &str,
    release_json: &str,
    method: &str,
    arch: &str,
    progress: Option<Py<PyAny>>,
    is_cancelled: Option<Py<PyAny>>,
) -> PyResult<String> {
    let paths = paths_from_json(paths_json)?;
    let release: Value = serde_json::from_str(release_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid release JSON: {error}")))?;
    let parsed_method = parse_method(method);
    let parsed_arch = TargetArch::parse(arch).unwrap_or(TargetArch::X86_64);
    let prepared = py
        .detach(|| {
            let mut emit = |stage: &str,
                            detail: &str,
                            fraction: Option<f64>,
                            received: u64,
                            total: u64|
             -> bool {
                Python::attach(|py| {
                    if let Some(callback) = &is_cancelled {
                        if let Ok(value) = callback.bind(py).call0() {
                            if value.is_truthy().unwrap_or(false) {
                                return false;
                            }
                        }
                    }
                    if let Some(callback) = &progress {
                        let _ = callback
                            .bind(py)
                            .call1((stage, detail, fraction, received, total));
                    }
                    true
                })
            };
            zen_supervisor::app_update::prepare_app_update(
                &paths,
                &release,
                parsed_method,
                parsed_arch,
                &mut emit,
            )
        })
        .map_err(PyValueError::new_err)?;
    serde_json::to_string(&prepared).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `prepare_local_update`: validate a user-selected package.
#[pyfunction]
fn prepare_local_update_json(
    py: Python<'_>,
    paths_json: &str,
    update_path: &str,
    method: &str,
) -> PyResult<String> {
    let _paths = paths_from_json(paths_json)?;
    let update_path = PathBuf::from(update_path);
    let parsed_method = parse_method(method);
    let prepared = py
        .detach(|| zen_supervisor::app_update::prepare_local_update(&update_path, parsed_method))
        .map_err(PyValueError::new_err)?;
    serde_json::to_string(&prepared).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `stage_prepared_update`: keep the payload for the next launch.
#[pyfunction]
fn stage_prepared_update_json(paths_json: &str, prepared_json: &str) -> PyResult<String> {
    let paths = paths_from_json(paths_json)?;
    let prepared: Value = serde_json::from_str(prepared_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid prepared JSON: {error}")))?;
    let staged = zen_supervisor::app_update::stage_prepared_update(&paths, &prepared)
        .map_err(PyValueError::new_err)?;
    serde_json::to_string(&staged).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `staged_update_info`: manifest of a valid staged payload, else `None`.
#[pyfunction]
#[pyo3(signature = (paths_json, staging_supported=true))]
fn staged_update_info_json(paths_json: &str, staging_supported: bool) -> PyResult<Option<String>> {
    let paths = paths_from_json(paths_json)?;
    if !staging_supported {
        zen_supervisor::app_update::discard_staged_update(&paths);
        return Ok(None);
    }
    Ok(zen_supervisor::app_update::staged_update_info(&paths)
        .and_then(|value| serde_json::to_string(&value).ok()))
}

/// `consume_staged_update`: valid staged payload, otherwise clear the staging.
#[pyfunction]
#[pyo3(signature = (paths_json, staging_supported=true))]
fn consume_staged_update_json(
    paths_json: &str,
    staging_supported: bool,
) -> PyResult<Option<String>> {
    let paths = paths_from_json(paths_json)?;
    if !staging_supported {
        zen_supervisor::app_update::discard_staged_update(&paths);
        return Ok(None);
    }
    Ok(zen_supervisor::app_update::consume_staged_update(&paths)
        .and_then(|value| serde_json::to_string(&value).ok()))
}

/// `discard_staged_update`.
#[pyfunction]
fn discard_staged_update(paths_json: &str) -> PyResult<()> {
    zen_supervisor::app_update::discard_staged_update(&paths_from_json(paths_json)?);
    Ok(())
}

/// `launch_update`: run the platform updater.
#[pyfunction]
#[pyo3(signature = (paths_json, prepared_json, parent_pid, launch_exe, elevated))]
fn launch_app_update_json(
    py: Python<'_>,
    paths_json: &str,
    prepared_json: &str,
    parent_pid: u32,
    launch_exe: &str,
    elevated: bool,
) -> PyResult<String> {
    let paths = paths_from_json(paths_json)?;
    let prepared: Value = serde_json::from_str(prepared_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid prepared JSON: {error}")))?;
    let launch_exe = PathBuf::from(launch_exe);
    let result = py
        .detach(|| {
            zen_supervisor::app_update::launch_app_update(
                &paths,
                &prepared,
                parent_pid,
                &launch_exe,
                elevated,
            )
        })
        .map_err(PyValueError::new_err)?;
    serde_json::to_string(&result).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `evaluate_startup_update_state`.
#[pyfunction]
fn evaluate_startup_update_state(
    paths_json: &str,
    packaged: bool,
    parent_pid: u32,
) -> PyResult<String> {
    let paths = paths_from_json(paths_json)?;
    Ok(
        zen_supervisor::app_update::evaluate_startup_update_state(&paths, packaged, parent_pid)
            .to_string(),
    )
}

/// `confirm_launch_healthy`.
#[pyfunction]
fn confirm_launch_healthy(paths_json: &str) -> PyResult<()> {
    zen_supervisor::app_update::confirm_launch_healthy(&paths_from_json(paths_json)?);
    Ok(())
}

/// `start_manual_rollback`.
#[pyfunction]
fn start_manual_rollback(
    paths_json: &str,
    backup_id: &str,
    packaged: bool,
    parent_pid: u32,
) -> PyResult<bool> {
    let paths = paths_from_json(paths_json)?;
    Ok(zen_supervisor::app_update::start_manual_rollback(
        &paths, backup_id, packaged, parent_pid,
    ))
}

/// `read_update_state`.
#[pyfunction]
fn read_update_state_json(paths_json: &str) -> PyResult<String> {
    let paths = paths_from_json(paths_json)?;
    serde_json::to_string(&zen_supervisor::app_update::read_update_state(&paths))
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `write_update_state`: merge fields and stamp `updated_at`.
#[pyfunction]
fn write_update_state_json(paths_json: &str, fields_json: &str) -> PyResult<String> {
    let paths = paths_from_json(paths_json)?;
    let fields: Value = serde_json::from_str(fields_json.trim_start_matches('\u{feff}'))
        .map_err(|error| PyValueError::new_err(format!("invalid state JSON: {error}")))?;
    serde_json::to_string(&zen_supervisor::app_update::write_update_state(
        &paths, fields,
    ))
    .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `clear_update_state`.
#[pyfunction]
fn clear_update_state(paths_json: &str) -> PyResult<()> {
    zen_supervisor::app_update::clear_update_state(&paths_from_json(paths_json)?);
    Ok(())
}

/// `clear_failed_update_state`.
#[pyfunction]
fn clear_failed_update_state(paths_json: &str) -> PyResult<()> {
    zen_supervisor::app_update::clear_failed_update_state(&paths_from_json(paths_json)?);
    Ok(())
}

/// `record_installed_build_stamp`.
#[pyfunction]
fn record_installed_build_stamp(paths_json: &str, packaged: bool) -> PyResult<()> {
    zen_supervisor::app_update::record_installed_build_stamp(
        &paths_from_json(paths_json)?,
        packaged,
    );
    Ok(())
}

/// `create_update_backup`.
#[pyfunction]
fn create_update_backup_json(
    paths_json: &str,
    packaged: bool,
    version_from: &str,
) -> PyResult<Option<String>> {
    let paths = paths_from_json(paths_json)?;
    Ok(zen_supervisor::update_backups::create_update_backup(
        &paths,
        packaged,
        version_from,
        zen_supervisor::app_update::now_epoch(),
    )
    .and_then(|value| serde_json::to_string(&value).ok()))
}

/// `list_update_backups`.
#[pyfunction]
fn list_update_backups_json(paths_json: &str) -> PyResult<String> {
    let paths = paths_from_json(paths_json)?;
    serde_json::to_string(&zen_supervisor::update_backups::list_update_backups(&paths))
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

/// `get_update_backup`.
#[pyfunction]
fn get_update_backup_json(paths_json: &str, backup_id: &str) -> PyResult<Option<String>> {
    let paths = paths_from_json(paths_json)?;
    Ok(
        zen_supervisor::update_backups::get_backup(&paths, backup_id)
            .and_then(|value| serde_json::to_string(&value).ok()),
    )
}

/// `prune_update_backups`.
#[pyfunction]
fn prune_update_backups(paths_json: &str, keep_count: i64) -> PyResult<usize> {
    let paths = paths_from_json(paths_json)?;
    Ok(zen_supervisor::update_backups::prune(&paths, keep_count))
}

/// `estimate_update_backups_size`.
#[pyfunction]
fn estimate_update_backups_size(paths_json: &str, keep_count: i64) -> PyResult<u64> {
    let paths = paths_from_json(paths_json)?;
    Ok(zen_supervisor::update_backups::estimate_total_size(
        &paths, keep_count,
    ))
}

/// `restore_update_backup`.
#[pyfunction]
fn restore_update_backup(paths_json: &str, packaged: bool, backup_id: &str) -> PyResult<bool> {
    let paths = paths_from_json(paths_json)?;
    Ok(zen_supervisor::update_backups::restore_update_backup(
        &paths, packaged, backup_id,
    ))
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
    module.add_function(wrap_pyfunction!(smart_normalize_domain, module)?)?;
    module.add_function(wrap_pyfunction!(smart_select_json, module)?)?;
    module.add_function(wrap_pyfunction!(compose_routing_json, module)?)?;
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
    module.add_function(wrap_pyfunction!(tg_proxy_argv_json, module)?)?;
    module.add_function(wrap_pyfunction!(tg_proxy_connect_links, module)?)?;
    module.add_function(wrap_pyfunction!(tg_proxy_normalize_secret, module)?)?;
    module.add_function(wrap_pyfunction!(probe_target_json, module)?)?;
    module.add_function(wrap_pyfunction!(parse_ping_latency, module)?)?;
    module.add_function(wrap_pyfunction!(probe_youtube_ws, module)?)?;
    module.add_function(wrap_pyfunction!(diagnostics_aggregate_json, module)?)?;
    module.add_function(wrap_pyfunction!(diagnostics_build_result, module)?)?;
    module.add_function(wrap_pyfunction!(diagnostics_standard_targets_json, module)?)?;
    module.add_function(wrap_pyfunction!(diagnostics_convert_target_json, module)?)?;
    module.add_function(wrap_pyfunction!(collections_is_managed, module)?)?;
    module.add_function(wrap_pyfunction!(general_options_json, module)?)?;
    module.add_function(wrap_pyfunction!(dns_presets_json, module)?)?;
    module.add_function(wrap_pyfunction!(macos_network_status_json, module)?)?;
    module.add_function(wrap_pyfunction!(macos_dns_snapshot_json, module)?)?;
    module.add_function(wrap_pyfunction!(macos_dns_apply_json, module)?)?;
    module.add_function(wrap_pyfunction!(macos_dns_restore_json, module)?)?;
    module.add_function(wrap_pyfunction!(macos_dns_reset, module)?)?;
    module.add_function(wrap_pyfunction!(macos_dns_flush_cache, module)?)?;
    module.add_function(wrap_pyfunction!(compare_versions, module)?)?;
    module.add_function(wrap_pyfunction!(autotune_decide_json, module)?)?;
    module.add_function(wrap_pyfunction!(mods_normalize_index_json, module)?)?;
    module.add_function(wrap_pyfunction!(mods_catalog_json, module)?)?;
    module.add_function(wrap_pyfunction!(mods_validate_relative_path, module)?)?;
    module.add_function(wrap_pyfunction!(update_version_key, module)?)?;
    module.add_function(wrap_pyfunction!(normalize_release_entries_json, module)?)?;
    module.add_function(wrap_pyfunction!(check_updates_rows_json, module)?)?;
    module.add_function(wrap_pyfunction!(detect_install_method_json, module)?)?;
    module.add_function(wrap_pyfunction!(select_release_asset_json, module)?)?;
    module.add_function(wrap_pyfunction!(expected_asset_name, module)?)?;
    module.add_function(wrap_pyfunction!(parse_sha256sums, module)?)?;
    module.add_function(wrap_pyfunction!(sha256_file, module)?)?;
    module.add_function(wrap_pyfunction!(update_action_allowed, module)?)?;
    module.add_function(wrap_pyfunction!(update_block_reason, module)?)?;
    module.add_function(wrap_pyfunction!(normalize_update_channel, module)?)?;
    module.add_function(wrap_pyfunction!(available_install_programs, module)?)?;
    module.add_function(wrap_pyfunction!(package_install_commands_json, module)?)?;
    module.add_function(wrap_pyfunction!(extract_tar_update_json, module)?)?;
    module.add_function(wrap_pyfunction!(app_update_context_json, module)?)?;
    module.add_function(wrap_pyfunction!(check_app_update_json, module)?)?;
    module.add_function(wrap_pyfunction!(prepare_app_update_json, module)?)?;
    module.add_function(wrap_pyfunction!(prepare_local_update_json, module)?)?;
    module.add_function(wrap_pyfunction!(stage_prepared_update_json, module)?)?;
    module.add_function(wrap_pyfunction!(staged_update_info_json, module)?)?;
    module.add_function(wrap_pyfunction!(consume_staged_update_json, module)?)?;
    module.add_function(wrap_pyfunction!(discard_staged_update, module)?)?;
    module.add_function(wrap_pyfunction!(launch_app_update_json, module)?)?;
    module.add_function(wrap_pyfunction!(evaluate_startup_update_state, module)?)?;
    module.add_function(wrap_pyfunction!(confirm_launch_healthy, module)?)?;
    module.add_function(wrap_pyfunction!(start_manual_rollback, module)?)?;
    module.add_function(wrap_pyfunction!(read_update_state_json, module)?)?;
    module.add_function(wrap_pyfunction!(write_update_state_json, module)?)?;
    module.add_function(wrap_pyfunction!(clear_update_state, module)?)?;
    module.add_function(wrap_pyfunction!(clear_failed_update_state, module)?)?;
    module.add_function(wrap_pyfunction!(record_installed_build_stamp, module)?)?;
    module.add_function(wrap_pyfunction!(create_update_backup_json, module)?)?;
    module.add_function(wrap_pyfunction!(list_update_backups_json, module)?)?;
    module.add_function(wrap_pyfunction!(get_update_backup_json, module)?)?;
    module.add_function(wrap_pyfunction!(prune_update_backups, module)?)?;
    module.add_function(wrap_pyfunction!(estimate_update_backups_size, module)?)?;
    module.add_function(wrap_pyfunction!(restore_update_backup, module)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wrappers_expose_core_behaviour() {
        assert_eq!(core_version(), zen_core::CORE_VERSION);
        assert_eq!(
            smart_normalize_domain("HTTPS://A.Example.COM:443/x"),
            "a.example.com"
        );
        let scans = r#"[
            {"strategy_id":"base","order":0,"covered":["a.example","b.example"],"latencies":{},"status":"ok","error":""},
            {"strategy_id":"rest","order":1,"covered":["c.example"],"latencies":{},"status":"ok","error":""}
        ]"#;
        let selection: Value = serde_json::from_str(
            &smart_select_json(scans, r#"["a.example","b.example","c.example"]"#, false).unwrap(),
        )
        .unwrap();
        assert_eq!(selection["base_strategy_id"], "base");
        assert_eq!(selection["rules"][0]["strategy_id"], "rest");
        let routed = compose_routing_json(
            r#"["--filter-tcp=443","--name=base"]"#,
            r#"[{"id":"r","hostlist":["a.example"],"strategy_id":"s"}]"#,
            r#"{"s":["--filter-tcp=443","--name=s"]}"#,
        )
        .unwrap();
        let routed: Value = serde_json::from_str(&routed).unwrap();
        assert_eq!(routed["applied"], serde_json::json!(["r"]));
        assert_eq!(parse_ping_latency("time<1ms"), Some(0.5));
        let target: Value =
            serde_json::from_str(&probe_target_json(r#"{"type":"url","url":""}"#).unwrap())
                .unwrap();
        assert_eq!(target["status"], "failed");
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
        assert_eq!(value["accent_color"], "#bfc3c9");
        assert!(value.get("unknown_key").is_none());

        assert_eq!(settings_save_json(path, &loaded).unwrap(), "");
        assert!(settings_save_json(path, "{oops").is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn tg_proxy_and_diagnostics_wrappers_round_trip_json() {
        let settings = r#"{
            "tg_proxy_host":"127.0.0.1",
            "tg_proxy_port":1443,
            "tg_proxy_secret":"dd00112233445566778899aabbccddeeff",
            "tg_proxy_dc_ip":"2:149.154.167.51",
            "tg_proxy_cfproxy_enabled":false
        }"#;
        let argv: serde_json::Value =
            serde_json::from_str(&tg_proxy_argv_json(settings, None).unwrap()).unwrap();
        assert_eq!(argv["secret"], "00112233445566778899aabbccddeeff");
        let args: Vec<String> = serde_json::from_value(argv["args"].clone()).unwrap();
        assert!(args.contains(&"--host".to_string()));
        assert!(!args.iter().any(|arg| arg == "--cf-domain"));

        let links = tg_proxy_connect_links("127.0.0.1", 1443, "abc");
        assert!(links[0].starts_with("tg://proxy?"));
        assert!(links[0].contains("secret=ddabc"));

        let entries = r#"[
            {"target":{"name":"A","type":"url"},"status":"ok"},
            {"target":{"name":"B","type":"url"},"status":"failed"}
        ]"#;
        let aggregate: serde_json::Value =
            serde_json::from_str(&diagnostics_aggregate_json(entries).unwrap()).unwrap();
        assert_eq!(aggregate["passed_targets"], 1);

        let targets = diagnostics_standard_targets_json(
            Some("@echo off\nGoogle = \"https://www.google.com\"\n"),
            r#"["youtube"]"#,
        )
        .unwrap();
        let targets: Vec<serde_json::Value> = serde_json::from_str(&targets).unwrap();
        assert!(targets.iter().any(|target| target["name"] == "Google"));
        assert!(targets.iter().any(|target| target["name"] == "YouTube"));
    }

    #[test]
    fn mods_and_updates_wrappers_are_wired() {
        assert_eq!(compare_versions("1.2.3", "1.10.0"), -1);
        assert!(mods_validate_relative_path("general.bat").is_ok());
        assert!(mods_validate_relative_path("../escape.bat").is_err());
        assert_eq!(update_version_key("1.2.3"), vec![1, 2, 3, 0, 0, 0]);
        assert_eq!(update_version_key("2.2p1"), vec![2, 2, 0, 0, 1, 1]);
        assert!(update_action_allowed("linux_deb"));
        assert!(update_action_allowed("linux_appimage"));
        assert!(!update_action_allowed("linux_aur"));
        assert_eq!(
            expected_asset_name("linux_appimage", "x86_64", "3.0"),
            "Zapret-Zen-x86_64.AppImage"
        );
        assert_eq!(
            classify_linux_without_host("appimage", false),
            InstallMethod::LinuxAppImage
        );
        assert!(update_block_reason("linux_aur").is_some());
        assert_eq!(normalize_update_channel("prerelease"), "beta");
        assert_eq!(
            expected_asset_name("linux_deb", "x86_64", "3.0"),
            "zapret-zen-v3.0-linux-x86_64.deb"
        );
        assert_eq!(
            expected_asset_name("linux_deb", "aarch64", "3.0"),
            "zapret-zen-v3.0-linux-aarch64.deb"
        );
        assert_eq!(
            expected_asset_name("linux_appimage", "aarch64", "3.0"),
            "Zapret-Zen-aarch64.AppImage"
        );
        let sums = format!("{}  zapret-zen-v3.0-linux-x86_64.deb\n", "a".repeat(64));
        assert_eq!(
            parse_sha256sums(&sums, "zapret-zen-v3.0-linux-x86_64.deb").unwrap(),
            "a".repeat(64)
        );
        let asset = select_release_asset_json(
            r#"[{"name":"zapret-zen-v3.0-linux-x86_64.rpm","browser_download_url":"u"}]"#,
            "linux_rpm",
            "x86_64",
        );
        assert!(asset.contains("browser_download_url"));
        let detected: serde_json::Value = serde_json::from_str(&detect_install_method_json(
            "/tmp/x",
            "/tmp/x/zapret-zen",
            "linux",
            "deb",
        ))
        .unwrap();
        // The shared package markers take precedence over `env_format`, so a
        // host with Zapret-Zen installed from a package reports that package
        // instead of the synthetic `deb`. Keep the deterministic checks below
        // for the classification itself.
        let host_markers = ["linux_deb", "linux_rpm", "linux_aur"];
        let shared = std::path::Path::new(zen_core::install::MARKER_DIR);
        let host_packaged = shared.join(zen_core::install::AUR_MARKER_NAME).is_file()
            || shared.join(zen_core::install::DEB_MARKER_NAME).is_file()
            || shared.join(zen_core::install::RPM_MARKER_NAME).is_file();
        let detected_method = detected["method"].as_str().unwrap_or_default();
        if host_packaged {
            assert!(
                host_markers.contains(&detected_method),
                "unexpected packaged method: {detected_method}"
            );
        } else {
            assert_eq!(detected_method, "linux_deb");
        }
        // The same classification path is used on Windows/macOS hosts, where
        // package-owner probes are unavailable.
        assert_eq!(
            classify_linux_without_host("deb", false),
            InstallMethod::LinuxDeb
        );
        assert_eq!(
            classify_linux_without_host("rpm", false),
            InstallMethod::LinuxRpm
        );
        assert_eq!(
            classify_linux_without_host("tar.gz", false),
            InstallMethod::LinuxTarGz
        );
        assert_eq!(
            classify_linux_without_host("", true),
            InstallMethod::LinuxAur
        );
    }
}
