//! Connectivity diagnostics, ported from `zapret_probes.py`, `components._check_target`
//! and the pure planning parts of `RuntimeDiagnostics`.
//!
//! Nothing here opens a socket. A probe is split in two halves:
//!
//! * an *outcome* — what an injected connector observed (`connect`, HTTP status,
//!   TLS validity, latency);
//! * an *evaluation* — the pure verdict the Python side derives from it.
//!
//! The injected probe makes tests deterministic and offline, and keeps the
//! crate free of OS calls: a future `zen-platform` implementation performs the
//! real curl/`ping`, then hands the observed outcome back to `evaluate`.

use std::collections::BTreeSet;

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::routing::catalog::ServiceCatalog;
use crate::settings::{DEFAULT_YOUTUBE_WS_MODE, GAME_FILTER_MODES, YOUTUBE_WS_MODES};

/// Name of the v1 YouTube redirect test target (`zapret_v2_state`).
pub const YOUTUBE_REDIRECT_TARGET_NAME: &str = "YouTubeVideoRedirect";
/// Host of the same test target.
pub const YOUTUBE_REDIRECT_HOST: &str = "redirector.googlevideo.com";
/// Range-GET probe endpoint used while Youtube WS is active.
pub const YOUTUBE_WS_PROBE_URL: &str = "https://redirector.googlevideo.com/report_mapping";
/// HTTP auth/throttle status that counts as an explicit legal block.
pub const BLOCKED_HTTP_STATUS: i64 = 451;
/// A target name is shortened to this many entries in the `error` string.
pub const ERROR_TARGET_LIMIT: usize = 6;

/// `youtube_ws_active(mode)`: every known mode except `disabled` adds the
/// `GooglevideoWS` profile, thus changes the meaningful target set.
pub fn youtube_ws_active(mode: &str) -> bool {
    normalize_youtube_ws_mode(mode) != "disabled"
}

/// `youtube_ws_effective(mode, posix)`: whether the `GooglevideoWS` profile is
/// actually applied by the engine. `nfqws2` drops that Windows-only profile
/// (it would pre-empt the strategy's TLS-desync for `*.googlevideo.com`), so on
/// POSIX even an enabled mode leaves the meaningful target set unchanged — in
/// particular, `redirector.googlevideo.com` must not be excluded.
pub fn youtube_ws_effective(mode: &str, posix: bool) -> bool {
    youtube_ws_active(mode) && !posix
}

/// True when a command-plan warning means the strategy lost a Windows-only
/// part on translation. Benign POSIX WS-profile drops are not counted: otherwise
/// every strategy on Linux with a WS mode would be degraded.
pub fn is_windows_only_loss(warning: &str) -> bool {
    let lowered = warning.to_ascii_lowercase();
    if lowered.contains("youtube ws mode") {
        return false;
    }
    warning.contains("--wf-raw-part")
        || warning.contains("Windows-only argument dropped for nfqws2")
}

/// Filter command-plan warnings down to the significant Windows-only losses.
pub fn windows_only_losses(warnings: &[String]) -> Vec<String> {
    warnings
        .iter()
        .filter(|warning| is_windows_only_loss(warning))
        .cloned()
        .collect()
}

/// `normalize_youtube_ws_mode(mode)` from `zapret_v2_state`.
pub fn normalize_youtube_ws_mode(mode: &str) -> String {
    let normalized = mode.trim().to_ascii_lowercase();
    if YOUTUBE_WS_MODES.contains(&normalized.as_str()) {
        normalized
    } else {
        DEFAULT_YOUTUBE_WS_MODE.to_string()
    }
}

/// `is_youtube_redirect_target(name, host)` from `zapret_v2_state`.
pub fn is_youtube_redirect_target(name: &str, host: &str) -> bool {
    let target_name = name.trim().to_ascii_lowercase();
    let target_host = host
        .trim()
        .to_ascii_lowercase()
        .trim_start_matches('.')
        .to_string();
    if target_name == YOUTUBE_REDIRECT_TARGET_NAME.to_ascii_lowercase() {
        return true;
    }
    !target_host.is_empty() && target_host == YOUTUBE_REDIRECT_HOST
}

/// `target.get("name") or target.get("host") or target.get("url")`, stripped.
pub fn target_label(target: &Value) -> String {
    for key in ["name", "host", "url"] {
        let candidate = target.get(key).map(crate::jsonio::python_str);
        if let Some(text) = candidate {
            if !text.is_empty() {
                return text.trim().to_string();
            }
        }
    }
    String::new()
}

/// Python `str(target.get("type", ""))` for a JSON object.
pub fn target_type(target: &Value) -> String {
    target
        .get("type")
        .map(crate::jsonio::python_str)
        .unwrap_or_default()
}

fn target_truthy(target: &Value, key: &str) -> bool {
    target.get(key).is_some_and(crate::jsonio::python_truthy)
}

/// `is_informational_target(target, ws_active)`.
pub fn is_informational_target(target: &Value, ws_active: bool) -> bool {
    ws_active
        && is_youtube_redirect_target(
            &target
                .get("name")
                .map(crate::jsonio::python_str)
                .unwrap_or_default(),
            &target
                .get("host")
                .map(crate::jsonio::python_str)
                .unwrap_or_default(),
        )
}

/// Raw probe status of a single target, as produced by the connector.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum RawStatus {
    Ok,
    Failed,
    Blocked,
    Skipped,
}

impl RawStatus {
    pub fn as_str(self) -> &'static str {
        match self {
            RawStatus::Ok => "ok",
            RawStatus::Failed => "failed",
            RawStatus::Blocked => "blocked",
            RawStatus::Skipped => "skipped",
        }
    }

    /// Parse a raw status the way the Python side writes it; the empty string
    /// falls back to `unchecked` in informational entries, so an unknown value
    /// is preserved as `Failed` only when it is explicitly `failed`.
    pub fn parse(value: &str) -> Option<Self> {
        match value.trim().to_ascii_lowercase().as_str() {
            "ok" => Some(RawStatus::Ok),
            "failed" => Some(RawStatus::Failed),
            "blocked" => Some(RawStatus::Blocked),
            "skipped" => Some(RawStatus::Skipped),
            _ => None,
        }
    }
}

/// One observed outcome of a probe, independent of how it was collected.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ProbeOutcome {
    /// TCP (or DNS) connection succeeded.
    pub connected: bool,
    /// TLS handshake succeeded with a valid certificate.
    pub tls_valid: bool,
    /// HTTP status code of the response, if any.
    pub status: Option<u16>,
    /// Round-trip time in milliseconds, if measured.
    pub latency_ms: Option<f64>,
}

impl ProbeOutcome {
    pub fn connect_failed() -> Self {
        Self {
            connected: false,
            tls_valid: false,
            status: None,
            latency_ms: None,
        }
    }

    pub fn connected(latency_ms: f64) -> Self {
        Self {
            connected: true,
            tls_valid: true,
            status: None,
            latency_ms: Some(latency_ms),
        }
    }

    pub fn with_status(mut self, status: u16) -> Self {
        self.connected = true;
        self.status = Some(status);
        self
    }

    pub fn tls_invalid(mut self) -> Self {
        self.tls_valid = false;
        self
    }
}

/// A single step of a URL probe: a curl invocation with HTTP/TLS options.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProbeTransport {
    Http11,
    Tls12,
    Tls13,
}

impl ProbeTransport {
    /// The `--http1.1` / `--tlsv1.2` / `--tlsv1.3` option sets, in order.
    pub const ALL: [ProbeTransport; 3] = [
        ProbeTransport::Http11,
        ProbeTransport::Tls12,
        ProbeTransport::Tls13,
    ];

    pub fn args(self) -> &'static [&'static str] {
        match self {
            ProbeTransport::Http11 => &["--http1.1"],
            ProbeTransport::Tls12 => &["--tlsv1.2", "--tls-max", "1.2"],
            ProbeTransport::Tls13 => &["--tlsv1.3", "--tls-max", "1.3"],
        }
    }
}

/// A target type understood by the diagnostics.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TargetKind {
    Ping,
    Url,
    WsProbe,
}

impl TargetKind {
    pub fn parse(value: &str) -> TargetKind {
        match value.trim() {
            "ping" => TargetKind::Ping,
            "ws-probe" => TargetKind::WsProbe,
            _ => TargetKind::Url,
        }
    }
}

/// `components._check_target`: an ICMP ping target is `ok`/`failed`, a URL
/// target tries HTTP/1.1, TLS 1.2 and TLS 1.3 in that order and returns `ok`
/// at the first non-zero status; an explicit 451 anywhere downgrades the
/// verdict to `blocked` only if nothing ever answered.
pub fn evaluate_ping_outcome(round_trip_ok: bool) -> RawStatus {
    if round_trip_ok {
        RawStatus::Ok
    } else {
        RawStatus::Failed
    }
}

/// Evaluate one URL probe against the observed status codes and TLS result.
///
/// The transport-level data is modelled by the injected outcome; the caller
/// runs `ProbeTransport::ALL` in order and records them in `steps`.
pub fn evaluate_url_outcome(steps: &[(ProbeTransport, ProbeOutcome)]) -> RawStatus {
    let mut saw_451 = false;
    for (_, outcome) in steps {
        // curl exits non-zero when TCP/TLS fails: Python maps that to 0.
        if !outcome.connected || !outcome.tls_valid {
            continue;
        }
        let Some(status) = outcome.status else {
            continue;
        };
        if status as i64 == BLOCKED_HTTP_STATUS {
            saw_451 = true;
        } else if status > 0 {
            return RawStatus::Ok;
        }
    }
    if saw_451 {
        RawStatus::Blocked
    } else {
        RawStatus::Failed
    }
}

/// `youtube_ws_probe_status` verdict from an HTTP status code. `None` means
/// curl produced no numeric output (connection or TLS failure, no curl).
pub fn evaluate_ws_probe_status(status: Option<u16>) -> RawStatus {
    match status {
        None => RawStatus::Failed,
        Some(0) => RawStatus::Failed,
        Some(code) if code as i64 == BLOCKED_HTTP_STATUS => RawStatus::Blocked,
        Some(code) if (200..400).contains(&(code as i64)) => RawStatus::Ok,
        Some(_) => RawStatus::Failed,
    }
}

/// `probe_target`: ws-probe targets go to the WS probe, everything else to the
/// regular check. Kept as a pure dispatch so the caller injects both closures.
pub fn route_probe<C, W>(target: &Value, check: C, ws_probe: W) -> RawStatus
where
    C: FnOnce(&Value) -> RawStatus,
    W: FnOnce() -> RawStatus,
{
    if target_type(target) == "ws-probe" {
        ws_probe()
    } else {
        check(target)
    }
}

/// Aggregate structure produced by `evaluate_target_results`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TargetAggregate {
    pub passed_targets: usize,
    pub failed_targets: Vec<String>,
    pub blocked_targets: Vec<String>,
    pub skipped_targets: Vec<String>,
    pub informational_targets: Vec<InformationalTarget>,
    /// Per-target verdicts consumed by the smart auto-select matrix.
    #[serde(default)]
    pub target_results: Vec<TargetResult>,
}

/// One meaningful target verdict (`zapret_probes.evaluate_target_results`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TargetResult {
    pub name: String,
    pub host: String,
    #[serde(rename = "type")]
    pub target_type: String,
    pub status: String,
    pub latency_ms: Option<f64>,
}

/// One informational entry (`{name, status, informational: true}`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct InformationalTarget {
    pub name: String,
    pub status: String,
    #[serde(default)]
    pub informational: bool,
}

/// `zapret_probes.evaluate_target_results`: fold `(target, raw_status)` pairs
/// into the aggregate used by a strategy result. List order is preserved.
pub fn evaluate_target_results(entries: &[(Value, RawStatus)]) -> TargetAggregate {
    let measured: Vec<(Value, RawStatus, Option<f64>)> = entries
        .iter()
        .map(|(target, status)| (target.clone(), *status, None))
        .collect();
    evaluate_target_results_measured(&measured)
}

/// `evaluate_target_results` with latencies (diagnostics passes triples).
pub fn evaluate_target_results_measured(
    entries: &[(Value, RawStatus, Option<f64>)],
) -> TargetAggregate {
    let mut passed = 0usize;
    let mut failed = Vec::new();
    let mut blocked = Vec::new();
    let mut skipped = Vec::new();
    let mut info = Vec::new();
    let mut target_results = Vec::new();
    for (target, raw_status, latency) in entries {
        let label = target_label(target);
        if target_truthy(target, "informational") {
            info.push(InformationalTarget {
                name: label,
                status: raw_status.as_str().to_string(),
                informational: true,
            });
            continue;
        }
        target_results.push(TargetResult {
            name: label.clone(),
            host: target
                .get("host")
                .map(crate::jsonio::python_str)
                .unwrap_or_default(),
            target_type: target_type(target),
            status: raw_status.as_str().to_string(),
            latency_ms: *latency,
        });
        if target_type(target) == "ws-probe" && *raw_status == RawStatus::Skipped {
            skipped.push(label);
            continue;
        }
        match raw_status {
            RawStatus::Ok => passed += 1,
            RawStatus::Blocked => blocked.push(label),
            _ => failed.push(label),
        }
    }
    TargetAggregate {
        passed_targets: passed,
        failed_targets: failed,
        blocked_targets: blocked,
        skipped_targets: skipped,
        informational_targets: info,
        target_results,
    }
}

/// Second step of `build_result`: add the strategy status fields.
pub fn build_result(aggregated: &TargetAggregate, all_targets: &[Value], ws_mode: &str) -> Value {
    build_result_posix(aggregated, all_targets, ws_mode, false)
}

/// Same as [`build_result`], but marks `youtube_ws_active` as effective for the
/// platform: POSIX drops the Windows-only `GooglevideoWS` profile.
pub fn build_result_posix(
    aggregated: &TargetAggregate,
    all_targets: &[Value],
    ws_mode: &str,
    posix: bool,
) -> Value {
    let meaningful = all_targets
        .iter()
        .filter(|target| !target_truthy(target, "informational"))
        .count();
    let has_problem =
        !aggregated.failed_targets.is_empty() || !aggregated.blocked_targets.is_empty();
    let status = if has_problem { "error" } else { "ok" };
    let mut error_parts = Vec::new();
    if !aggregated.failed_targets.is_empty() {
        error_parts.push(format!(
            "failed targets: {}",
            join_first(&aggregated.failed_targets, ERROR_TARGET_LIMIT)
        ));
    }
    if !aggregated.blocked_targets.is_empty() {
        error_parts.push(format!(
            "explicitly blocked (HTTP 451): {}",
            join_first(&aggregated.blocked_targets, ERROR_TARGET_LIMIT)
        ));
    }
    json!({
        "status": status,
        "error": error_parts.join("; "),
        "passed_targets": aggregated.passed_targets,
        "total_targets": meaningful,
        "failed_targets": aggregated.failed_targets,
        "blocked_targets": aggregated.blocked_targets,
        "skipped_targets": aggregated.skipped_targets,
        "informational_targets": aggregated.informational_targets,
        "target_results": aggregated.target_results,
        "youtube_ws_mode": ws_mode,
        "youtube_ws_active": youtube_ws_effective(ws_mode, posix),
    })
}

fn join_first(values: &[String], limit: usize) -> String {
    values
        .iter()
        .take(limit)
        .cloned()
        .collect::<Vec<_>>()
        .join(", ")
}

/// The extra target appended when Youtube WS is active and the list has none.
pub fn default_ws_probe_target() -> Value {
    json!({
        "name": "YouTubeVideoLoad",
        "type": "ws-probe",
        "url": YOUTUBE_WS_PROBE_URL,
        "informational": false,
    })
}

/// `apply_youtube_ws_signal`: mark `YouTubeVideoRedirect` informational, force
/// ws-probe targets to be meaningful and append the video probe if missing.
pub fn apply_youtube_ws_signal(targets: &[Value], ws_mode: &str) -> Vec<Value> {
    apply_youtube_ws_signal_posix(targets, ws_mode, false)
}

const YOUTUBE_HINT_SUFFIXES: [&str; 4] =
    ["youtube.com", "youtu.be", "googlevideo.com", "ytimg.com"];

pub fn is_youtube_related_target(target: &Value) -> bool {
    let name = target
        .get("name")
        .map(crate::jsonio::python_str)
        .unwrap_or_default()
        .to_ascii_lowercase();
    let host = target
        .get("host")
        .map(crate::jsonio::python_str)
        .unwrap_or_default()
        .to_ascii_lowercase();
    let host = host.trim_start_matches('.');
    if name.contains("youtube") || name.contains("googlevideo") {
        return true;
    }
    if is_youtube_redirect_target(&name, host) {
        return true;
    }
    YOUTUBE_HINT_SUFFIXES
        .iter()
        .any(|suffix| host == *suffix || host.ends_with(&format!(".{suffix}")))
}

/// Platform-aware [`apply_youtube_ws_signal`]. `posix` means the engine is
/// `nfqws2`, which drops the Windows-only `GooglevideoWS` profile, so
/// `YouTubeVideoRedirect` stays meaningful. The video probe is appended for any
/// YouTube target regardless of mode: a short HTTP/204 on the page does not
/// prove that the video stream actually loads.
pub fn apply_youtube_ws_signal_posix(targets: &[Value], ws_mode: &str, posix: bool) -> Vec<Value> {
    let ws_active = youtube_ws_effective(ws_mode, posix);
    let mut prepared: Vec<Value> = Vec::with_capacity(targets.len() + 1);
    let mut has_probe_target = false;
    let mut has_youtube_target = false;
    for target in targets {
        let mut copy = target.clone();
        let is_redirect = is_youtube_redirect_target(
            &target
                .get("name")
                .map(crate::jsonio::python_str)
                .unwrap_or_default(),
            &target
                .get("host")
                .map(crate::jsonio::python_str)
                .unwrap_or_default(),
        );
        if is_youtube_related_target(target) {
            has_youtube_target = true;
        }
        if let Some(object) = copy.as_object_mut() {
            if ws_active && is_redirect {
                object.insert("informational".into(), Value::Bool(true));
            }
            if target_type(target) == "ws-probe" {
                has_probe_target = true;
                object.insert("informational".into(), Value::Bool(false));
            }
        }
        prepared.push(copy);
    }
    if !has_probe_target && (ws_active || has_youtube_target) {
        prepared.push(default_ws_probe_target());
    }
    prepared
}

/// Result shape of one general diagnostic (`run_single_general_diagnostic`).
pub fn general_result(
    option: &Value,
    outcome: &Value,
    ipset_mode: &str,
    game_mode: &str,
    current_ws_mode: &str,
) -> Value {
    let get = |key: &str| outcome.get(key).cloned().unwrap_or(Value::Null);
    json!({
        "id": option.get("id").cloned().unwrap_or(Value::Null),
        "name": option.get("name").cloned().unwrap_or(Value::Null),
        "bundle": option.get("bundle").cloned().unwrap_or(Value::Null),
        "status": outcome.get("status").map(crate::jsonio::python_str).unwrap_or_default(),
        "error": outcome.get("error").map(crate::jsonio::python_str).unwrap_or_default(),
        "passed_targets": int_or_zero(&get("passed_targets")),
        "total_targets": int_or_zero(&get("total_targets")),
        "failed_targets": string_list(&get("failed_targets")),
        "skipped_targets": string_list(&get("skipped_targets")),
        "informational_targets": outcome.get("informational_targets").cloned().filter(|value| value.is_array()).unwrap_or_else(|| json!([])),
        "youtube_ws_mode": outcome.get("youtube_ws_mode").map(crate::jsonio::python_str).unwrap_or_else(|| current_ws_mode.to_string()),
        "youtube_ws_active": outcome.get("youtube_ws_active").and_then(Value::as_bool).unwrap_or_else(|| youtube_ws_active(current_ws_mode)),
        "ipset_mode": ipset_mode,
        "game_mode": game_mode,
    })
}

fn int_or_zero(value: &Value) -> i64 {
    match value {
        Value::Number(number) => number
            .as_i64()
            .or_else(|| number.as_f64().map(|f| f as i64))
            .unwrap_or(0),
        Value::Bool(value) => i64::from(*value),
        Value::String(text) => text.trim().parse::<i64>().unwrap_or(0),
        _ => 0,
    }
}

fn string_list(value: &Value) -> Vec<String> {
    value
        .as_array()
        .map(|items| items.iter().map(crate::jsonio::python_str).collect())
        .unwrap_or_default()
}

/// Error result when the general id is unknown (`general not found`).
pub fn general_not_found(general_id: &str, current_ws_mode: &str) -> Value {
    json!({
        "id": general_id,
        "name": general_id,
        "bundle": "",
        "status": "error",
        "error": "general not found",
        "passed_targets": 0,
        "total_targets": 0,
        "failed_targets": [],
        "skipped_targets": [],
        "informational_targets": [],
        "youtube_ws_mode": current_ws_mode,
        "youtube_ws_active": youtube_ws_active(current_ws_mode),
        "ipset_mode": "",
        "game_mode": "",
    })
}

/// `run_settings_diagnostics`: the grid of `(ipset, game)` mode combinations,
/// in the order ipset-major then game-major.
pub fn settings_diagnostic_combinations() -> Vec<(String, String)> {
    let ipset_modes = ["loaded", "none", "any"];
    let game_modes: Vec<String> = GAME_FILTER_MODES
        .iter()
        .map(|mode| mode.to_string())
        .collect();
    let mut combos = Vec::with_capacity(ipset_modes.len() * game_modes.len());
    for ipset in ipset_modes {
        for game in &game_modes {
            combos.push((ipset.to_string(), game.clone()));
        }
    }
    combos
}

/// `auto_select_working_general` ranking: best passed count wins, the first
/// `ok` short-circuits. Returns the index of the chosen option and whether the
/// loop stopped early on `ok`. Ties keep the earlier option.
pub fn select_best_general(outcomes: &[(usize, bool)]) -> Option<(usize, bool)> {
    let mut best: Option<(usize, usize)> = None; // (index, passed)
    for (index, (passed, is_ok)) in outcomes.iter().enumerate() {
        if best
            .map(|(_, best_passed)| *passed > best_passed)
            .unwrap_or(true)
        {
            best = Some((index, *passed));
        }
        if *is_ok {
            return Some((index, true));
        }
    }
    best.map(|(index, _)| (index, false))
}

/// Result of `run_settings_diagnostics`: the best combination by passed count.
pub fn best_settings_combination(results: &[Value]) -> Option<Value> {
    let mut best: Option<(usize, i64)> = None;
    for (index, item) in results.iter().enumerate() {
        let passed = int_or_zero(&item.get("passed_targets").cloned().unwrap_or(Value::Null));
        if best.map(|(_, value)| passed > value).unwrap_or(true) {
            best = Some((index, passed));
        }
    }
    best.map(|(index, _)| results[index].clone())
}

/// Documented settings snapshot keys captured before a diagnostic run.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DiagnosticSettingsSnapshot {
    pub selected_zapret_general: String,
    pub zapret_ipset_mode: String,
    pub zapret_game_filter_mode: String,
    pub zapret_udp_exclude_ports: String,
}

impl DiagnosticSettingsSnapshot {
    /// `capture_diagnostic_settings` from a settings JSON object.
    pub fn from_settings(settings: &Value) -> Self {
        let text = |key: &str, default: &str| {
            settings
                .get(key)
                .map(crate::jsonio::python_str)
                .filter(|value| !value.is_empty())
                .unwrap_or_else(|| default.to_string())
        };
        Self {
            selected_zapret_general: settings
                .get("selected_zapret_general")
                .map(crate::jsonio::python_str)
                .unwrap_or_default(),
            zapret_ipset_mode: text("zapret_ipset_mode", "loaded"),
            zapret_game_filter_mode: text("zapret_game_filter_mode", "disabled"),
            zapret_udp_exclude_ports: text("zapret_udp_exclude_ports", "51820"),
        }
    }

    /// `restore_diagnostic_settings` payload (`settings.update(**...)`).
    pub fn to_update_json(&self) -> Value {
        json!({
            "selected_zapret_general": self.selected_zapret_general,
            "zapret_ipset_mode": self.zapret_ipset_mode,
            "zapret_game_filter_mode": self.zapret_game_filter_mode,
            "zapret_udp_exclude_ports": self.zapret_udp_exclude_ports,
        })
    }
}

/// `_convert_test_target`: `PING:host` or a URL target.
pub fn convert_test_target(name: &str, value: &str) -> Value {
    if value.to_ascii_uppercase().starts_with("PING:") {
        let host = value
            .split_once(':')
            .map(|(_, host)| host.trim())
            .unwrap_or_default();
        return json!({"name": name, "type": "ping", "host": host});
    }
    let mut host = value.replacen("https://", "", 1);
    host = host.replacen("http://", "", 1);
    let host = host
        .split('/')
        .next()
        .unwrap_or_default()
        .trim()
        .to_string();
    json!({"name": name, "type": "url", "url": value, "host": host})
}

/// `_load_standard_test_targets`: parse `Name = "value"` lines.
pub fn parse_targets_text(text: &str) -> Vec<Value> {
    let mut targets = Vec::new();
    for raw in text.lines() {
        let line = raw.trim();
        let Some((name, value)) = line.split_once('=') else {
            continue;
        };
        let name = name.trim();
        let value = value.trim();
        if !value.starts_with('"') || !value.ends_with('"') || value.len() < 2 {
            continue;
        }
        targets.push(convert_test_target(name, &value[1..value.len() - 1]));
    }
    targets
}

fn target_host(target: &Value) -> String {
    target
        .get("host")
        .map(crate::jsonio::python_str)
        .unwrap_or_default()
        .to_ascii_lowercase()
        .trim_start_matches('.')
        .to_string()
}

fn target_name(target: &Value) -> String {
    target
        .get("name")
        .map(crate::jsonio::python_str)
        .unwrap_or_default()
        .to_ascii_lowercase()
}

fn target_marker(target: &Value) -> (String, String) {
    let kind = target_type(target);
    for key in ["url", "host", "name"] {
        if let Some(value) = target.get(key) {
            let text = crate::jsonio::python_str(value);
            if !text.is_empty() {
                return (kind, text);
            }
        }
    }
    (kind, String::new())
}

/// `_filter_unselected_service_test_targets`.
pub fn filter_unselected_service_targets(
    targets: &[Value],
    selected: &[String],
    rules: &[crate::service_rules::ServiceRule],
) -> Vec<Value> {
    let selected: BTreeSet<&str> = selected.iter().map(String::as_str).collect();
    let mut service_domains: Vec<(String, BTreeSet<String>)> = Vec::new();
    for rule in rules {
        let mut domains = BTreeSet::new();
        for item in &rule.list_general {
            if !item.contains('/') && !item.contains('*') {
                domains.insert(
                    item.to_ascii_lowercase()
                        .trim_start_matches('.')
                        .to_string(),
                );
            }
        }
        for (_name, value) in &rule.test_targets {
            let converted = convert_test_target(_name, value);
            let host = target_host(&converted);
            if !host.is_empty() {
                domains.insert(host);
            }
        }
        service_domains.push((rule.id.clone(), domains));
    }
    let always: BTreeSet<&str> = crate::service_rules::ALWAYS_APPLY_SERVICE_IDS
        .iter()
        .copied()
        .collect();
    let mut filtered = Vec::new();
    for target in targets {
        let host = target_host(target);
        let name = target_name(target);
        let mut matched = String::new();
        if !host.is_empty() {
            for (service_id, domains) in &service_domains {
                if domains
                    .iter()
                    .any(|domain| host == *domain || host.ends_with(&format!(".{domain}")))
                {
                    matched = service_id.clone();
                    break;
                }
            }
        }
        if matched.is_empty() {
            for (service_id, domains) in &service_domains {
                let title = service_id.replace("-desktop", "").replace('-', " ");
                if !title.is_empty() && name.contains(&title) {
                    matched = service_id.clone();
                    break;
                }
                if domains
                    .iter()
                    .any(|domain| name.contains(domain.split('.').next().unwrap_or_default()))
                {
                    matched = service_id.clone();
                    break;
                }
            }
        }
        if !matched.is_empty()
            && !selected.contains(matched.as_str())
            && !always.contains(matched.as_str())
        {
            continue;
        }
        filtered.push(target.clone());
    }
    filtered
}

/// `_append_selected_service_test_targets`.
pub fn append_selected_service_targets(
    targets: &[Value],
    selected: &[String],
    rules: &[crate::service_rules::ServiceRule],
) -> Vec<Value> {
    let mut result = filter_unselected_service_targets(targets, selected, rules);
    let mut seen: BTreeSet<(String, String)> = result.iter().map(target_marker).collect();
    let mut ids: Vec<String> = crate::service_rules::ALWAYS_APPLY_SERVICE_IDS
        .iter()
        .map(|id| id.to_string())
        .collect();
    for id in selected {
        if !ids.contains(id) {
            ids.push(id.clone());
        }
    }
    for id in ids {
        let Some(rule) = rules.iter().find(|rule| rule.id == id) else {
            continue;
        };
        for (name, value) in &rule.test_targets {
            let converted = convert_test_target(name, value);
            let marker = target_marker(&converted);
            if seen.insert(marker) {
                result.push(converted);
            }
        }
    }
    result
}

/// `_load_standard_test_targets` without I/O: pass the `targets.txt` body.
pub fn standard_test_targets(
    targets_text: Option<&str>,
    selected: &[String],
    rules: &[crate::service_rules::ServiceRule],
) -> Vec<Value> {
    let parsed = targets_text.map(parse_targets_text).unwrap_or_default();
    if !parsed.is_empty() {
        return append_selected_service_targets(&parsed, selected, rules);
    }
    let defaults = [
        ("Google Main", "https://www.google.com"),
        ("Google DNS 8.8.8.8", "PING:8.8.8.8"),
    ];
    let targets: Vec<Value> = defaults
        .iter()
        .map(|(name, value)| convert_test_target(name, value))
        .collect();
    append_selected_service_targets(&targets, selected, rules)
}

/// Append real test targets from the extended service catalog for selected
/// services (deduplicated by target name and url/host).
pub fn append_catalog_test_targets(
    targets: &mut Vec<Value>,
    catalog: &ServiceCatalog,
    selected: &[String],
) {
    let mut seen: BTreeSet<String> = targets
        .iter()
        .map(|target| {
            format!(
                "{}|{}",
                target_label(target),
                target
                    .get("url")
                    .or_else(|| target.get("host"))
                    .map(crate::jsonio::python_str)
                    .unwrap_or_default()
            )
        })
        .collect();
    for service_id in crate::service_rules::effective_service_ids(selected) {
        let Some(service) = catalog.find_service(&service_id) else {
            continue;
        };
        for part in &service.parts {
            for target in &part.test_targets {
                let value = convert_test_target(&target.name, &target.url);
                let key = format!(
                    "{}|{}",
                    target_label(&value),
                    value
                        .get("url")
                        .or_else(|| value.get("host"))
                        .map(crate::jsonio::python_str)
                        .unwrap_or_default()
                );
                if seen.insert(key) {
                    targets.push(value);
                }
            }
        }
    }
}

/// `_check_components`: 0 components is a warning, otherwise ok.
pub fn components_check(count: usize) -> (String, String) {
    if count == 0 {
        ("warning".into(), "No components configured".into())
    } else {
        ("ok".into(), format!("{count} components configured"))
    }
}

/// `_check_mods`: enabled mod ids, preserving the installed order.
pub fn mods_check(installed: &[(String, bool)]) -> Value {
    let enabled: Vec<String> = installed
        .iter()
        .filter(|(_, is_enabled)| *is_enabled)
        .map(|(id, _)| id.clone())
        .collect();
    json!({
        "name": "Mods",
        "status": "ok",
        "message": format!("Installed: {}, enabled: {}", installed.len(), enabled.len()),
        "details": {"enabled": enabled},
    })
}

/// `_check_zapret_runtime_tree`: missing parts of a runtime tree.
pub fn runtime_tree_missing(has_engine: bool, has_lists: bool, has_general: bool) -> Vec<String> {
    let mut missing = Vec::new();
    if !has_engine {
        missing.push("bin/winws2.exe".to_string());
    }
    if !has_lists {
        missing.push("lists".to_string());
    }
    if !has_general {
        missing.push("general*.bat".to_string());
    }
    missing
}

/// The verdict of `_check_zapret_runtime_tree` for an existing tree.
pub fn runtime_tree_diagnostic(root: &str, visible: bool, missing: Vec<String>) -> Value {
    if !missing.is_empty() {
        return json!({
            "name": "Merged runtime",
            "status": "warning",
            "message": format!("Merged Zapret runtime is incomplete: {}", missing.join(", ")),
            "details": {"path": root, "missing": missing},
        });
    }
    let message = if visible {
        "Merged Zapret runtime is available"
    } else {
        "Active Zapret runtime is available"
    };
    json!({
        "name": "Merged runtime",
        "status": "ok",
        "message": message,
        "details": {"path": root},
    })
}

/// Distinct sorted mod ids (helper for `_dedupe_general_names` callers).
pub fn sorted_unique(values: &[String]) -> Vec<String> {
    let set: BTreeSet<&String> = values.iter().collect();
    set.into_iter().cloned().collect()
}

#[cfg(test)]
mod tests {
    use crate::service_rules::load_rules;

    use super::*;

    #[test]
    fn converts_url_and_ping_targets() {
        assert_eq!(
            convert_test_target("A", "https://a.example/path?q=1"),
            json!({"name": "A", "type": "url", "url": "https://a.example/path?q=1", "host": "a.example"})
        );
        assert_eq!(
            convert_test_target("P", "PING:1.1.1.1"),
            json!({"name": "P", "type": "ping", "host": "1.1.1.1"})
        );
        assert_eq!(
            convert_test_target("H", "http://b.example:8080/x"),
            json!({"name": "H", "type": "url", "url": "http://b.example:8080/x", "host": "b.example:8080"})
        );
    }

    #[test]
    fn parses_targets_file_lines() {
        let targets = parse_targets_text(
            "@echo off\nGoogle = \"https://www.google.com\"\nDNS = \"PING:8.8.8.8\"\nbroken\n",
        );
        assert_eq!(targets.len(), 2);
        assert_eq!(targets[0]["name"], "Google");
        assert_eq!(targets[1]["type"], "ping");
    }

    #[test]
    fn filters_targets_of_unselected_services() {
        let rules = load_rules();
        let targets = vec![
            convert_test_target("Discord", "https://discord.com"),
            convert_test_target("Google", "https://www.google.com"),
        ];
        let filtered = filter_unselected_service_targets(&targets, &[], rules);
        assert_eq!(filtered.len(), 1);
        assert_eq!(filtered[0]["name"], "Google");

        let selected = vec!["discord".to_string()];
        let filtered = filter_unselected_service_targets(&targets, &selected, rules);
        assert_eq!(filtered.len(), 2);
    }

    #[test]
    fn appends_selected_service_targets_once() {
        let rules = load_rules();
        let targets = vec![convert_test_target("Google", "https://www.google.com")];
        let appended = append_selected_service_targets(&targets, &["youtube".to_string()], rules);
        assert!(
            appended
                .iter()
                .any(|target| target["name"] == "YouTube 204")
        );
        let twice = append_selected_service_targets(&appended, &["youtube".to_string()], rules);
        assert_eq!(twice.len(), appended.len());
    }

    #[test]
    fn falls_back_to_the_builtin_targets() {
        let rules = load_rules();
        let targets = standard_test_targets(None, &[], rules);
        // `Google Main` is filtered by the same name heuristic Python uses
        // ("main" contains the first label of an `ai` domain); the ping target
        // and the always-applied services survive.
        assert!(
            targets
                .iter()
                .any(|target| target["name"] == "Google DNS 8.8.8.8")
        );
        assert!(targets.iter().any(|target| target["name"] == "Cloudflare"));
    }

    fn target(name: &str, target_type: &str, host: &str) -> Value {
        json!({"name": name, "type": target_type, "host": host, "url": format!("https://{host}/")})
    }

    #[test]
    fn ws_mode_normalization_matches_python() {
        assert_eq!(normalize_youtube_ws_mode("WS-DISORDER"), "ws-disorder");
        assert_eq!(normalize_youtube_ws_mode("bogus"), "ws-disorder");
        assert_eq!(normalize_youtube_ws_mode("disabled"), "disabled");
        assert!(youtube_ws_active("ws-fake"));
        assert!(!youtube_ws_active("disabled"));
        assert!(youtube_ws_active(""));
    }

    #[test]
    fn redirect_target_matches_name_or_host() {
        assert!(is_youtube_redirect_target("YouTubeVideoRedirect", ""));
        assert!(is_youtube_redirect_target(
            "",
            ".REDIRECTOR.googlevideo.com"
        ));
        assert!(!is_youtube_redirect_target("Google", "www.google.com"));
        assert!(!is_youtube_redirect_target("", ""));
    }

    #[test]
    fn target_label_prefers_name_then_host_then_url() {
        assert_eq!(
            target_label(&json!({"name": "N", "host": "h", "url": "u"})),
            "N"
        );
        assert_eq!(target_label(&json!({"host": "h", "url": "u"})), "h");
        assert_eq!(target_label(&json!({"url": "u"})), "u");
        assert_eq!(target_label(&json!({})), "");
    }

    #[test]
    fn url_probe_ok_on_first_nonzero_status() {
        let steps = [
            (
                ProbeTransport::Http11,
                ProbeOutcome::connected(50.0).with_status(200),
            ),
            (ProbeTransport::Tls12, ProbeOutcome::connect_failed()),
        ];
        assert_eq!(evaluate_url_outcome(&steps), RawStatus::Ok);
    }

    #[test]
    fn url_probe_falls_through_to_tls_when_http_fails() {
        let steps = [
            (ProbeTransport::Http11, ProbeOutcome::connect_failed()),
            (
                ProbeTransport::Tls12,
                ProbeOutcome::connected(60.0).with_status(204),
            ),
        ];
        assert_eq!(evaluate_url_outcome(&steps), RawStatus::Ok);
    }

    #[test]
    fn url_probe_maps_451_to_blocked_only_when_nothing_answers() {
        let steps = [(
            ProbeTransport::Http11,
            ProbeOutcome::connect_failed().with_status(451),
        )];
        // A failed connection ignores the status: curl never produced it.
        assert_eq!(evaluate_url_outcome(&steps), RawStatus::Failed);
        let steps = [
            (
                ProbeTransport::Http11,
                ProbeOutcome::connected(10.0).with_status(451),
            ),
            (ProbeTransport::Tls12, ProbeOutcome::connect_failed()),
        ];
        assert_eq!(evaluate_url_outcome(&steps), RawStatus::Blocked);
    }

    #[test]
    fn url_probe_tls_failure_without_status_is_failed() {
        let steps = [
            (
                ProbeTransport::Http11,
                ProbeOutcome::connected(5.0).tls_invalid(),
            ),
            (ProbeTransport::Tls12, ProbeOutcome::connect_failed()),
            (ProbeTransport::Tls13, ProbeOutcome::connect_failed()),
        ];
        assert_eq!(evaluate_url_outcome(&steps), RawStatus::Failed);
    }

    #[test]
    fn ping_directly_maps_to_ok_or_failed() {
        assert_eq!(evaluate_ping_outcome(true), RawStatus::Ok);
        assert_eq!(evaluate_ping_outcome(false), RawStatus::Failed);
    }

    #[test]
    fn ws_probe_status_verdicts() {
        assert_eq!(evaluate_ws_probe_status(None), RawStatus::Failed);
        assert_eq!(evaluate_ws_probe_status(Some(0)), RawStatus::Failed);
        assert_eq!(evaluate_ws_probe_status(Some(451)), RawStatus::Blocked);
        assert_eq!(evaluate_ws_probe_status(Some(206)), RawStatus::Ok);
        assert_eq!(evaluate_ws_probe_status(Some(302)), RawStatus::Ok);
        assert_eq!(evaluate_ws_probe_status(Some(200)), RawStatus::Ok);
        assert_eq!(evaluate_ws_probe_status(Some(404)), RawStatus::Failed);
        assert_eq!(evaluate_ws_probe_status(Some(500)), RawStatus::Failed);
    }

    #[test]
    fn route_probe_sends_ws_targets_to_ws_probe() {
        let ws = json!({"name": "Load", "type": "ws-probe"});
        let url = target("G", "url", "google.com");
        assert_eq!(
            route_probe(&ws, |_| RawStatus::Failed, || RawStatus::Ok),
            RawStatus::Ok
        );
        assert_eq!(
            route_probe(&url, |_| RawStatus::Blocked, || RawStatus::Ok),
            RawStatus::Blocked
        );
    }

    #[test]
    fn aggregate_counts_and_orders() {
        let entries = vec![
            (target("A", "url", "a.com"), RawStatus::Ok),
            (target("B", "url", "b.com"), RawStatus::Failed),
            (target("C", "url", "c.com"), RawStatus::Blocked),
            (
                json!({"name": "Info", "informational": true}),
                RawStatus::Failed,
            ),
            (
                json!({"name": "Load", "type": "ws-probe"}),
                RawStatus::Skipped,
            ),
        ];
        let aggregate = evaluate_target_results(&entries);
        assert_eq!(aggregate.passed_targets, 1);
        assert_eq!(aggregate.failed_targets, vec!["B"]);
        assert_eq!(aggregate.blocked_targets, vec!["C"]);
        assert_eq!(aggregate.skipped_targets, vec!["Load"]);
        assert_eq!(aggregate.informational_targets.len(), 1);
        assert_eq!(aggregate.informational_targets[0].status, "failed");
        assert!(aggregate.informational_targets[0].informational);
    }

    #[test]
    fn ws_probe_failure_counts_as_failed_not_skipped() {
        let entries = vec![(
            json!({"name": "Load", "type": "ws-probe"}),
            RawStatus::Failed,
        )];
        let aggregate = evaluate_target_results(&entries);
        assert_eq!(aggregate.failed_targets, vec!["Load"]);
        assert!(aggregate.skipped_targets.is_empty());
    }

    #[test]
    fn measured_results_keep_per_target_latency() {
        let target = json!({"name": "A", "type": "url", "host": "a.com"});
        let aggregate = evaluate_target_results_measured(&[
            (target.clone(), RawStatus::Ok, Some(12.5)),
            (target, RawStatus::Ok, None),
        ]);
        assert_eq!(aggregate.passed_targets, 2);
        let results = &aggregate.target_results;
        assert_eq!(results[0].latency_ms, Some(12.5));
        assert_eq!(results[1].latency_ms, None);
        assert_eq!(results[0].target_type, "url");
        let result = build_result(&aggregate, &[], "disabled");
        assert_eq!(result["target_results"][0]["latency_ms"], 12.5);
    }

    #[test]
    fn build_result_status_and_error_text() {
        let all = vec![
            target("A", "url", "a.com"),
            target("B", "url", "b.com"),
            json!({"name": "Info", "informational": true}),
        ];
        let aggregate = TargetAggregate {
            passed_targets: 1,
            failed_targets: vec!["B".into()],
            blocked_targets: vec!["C".into()],
            skipped_targets: vec![],
            informational_targets: vec![],
            target_results: vec![],
        };
        let result = build_result(&aggregate, &all, "ws-disorder");
        assert_eq!(result["status"], "error");
        assert_eq!(result["total_targets"], 2);
        assert_eq!(result["passed_targets"], 1);
        assert_eq!(
            result["error"],
            "failed targets: B; explicitly blocked (HTTP 451): C"
        );
        assert_eq!(result["youtube_ws_active"], true);
        assert_eq!(result["youtube_ws_mode"], "ws-disorder");

        let ok = build_result(
            &TargetAggregate {
                passed_targets: 2,
                failed_targets: vec![],
                blocked_targets: vec![],
                skipped_targets: vec![],
                informational_targets: vec![],
                target_results: vec![],
            },
            &all,
            "disabled",
        );
        assert_eq!(ok["status"], "ok");
        assert_eq!(ok["error"], "");
    }

    #[test]
    fn error_text_truncates_to_six_targets() {
        let all = vec![];
        let failed: Vec<String> = (0..8).map(|index| format!("t{index}")).collect();
        let aggregate = TargetAggregate {
            passed_targets: 0,
            failed_targets: failed,
            blocked_targets: vec![],
            skipped_targets: vec![],
            informational_targets: vec![],
            target_results: vec![],
        };
        let result = build_result(&aggregate, &all, "disabled");
        assert_eq!(result["error"], "failed targets: t0, t1, t2, t3, t4, t5");
    }

    #[test]
    fn ws_signal_marks_redirect_and_appends_probe() {
        let targets = vec![
            target("Google", "url", "www.google.com"),
            json!({"name": "YouTubeVideoRedirect", "type": "url", "host": "redirector.googlevideo.com"}),
        ];
        let prepared = apply_youtube_ws_signal(&targets, "ws-disorder");
        assert_eq!(prepared.len(), 3);
        assert_eq!(prepared[1]["informational"], true);
        assert_eq!(prepared[2]["type"], "ws-probe");
        assert_eq!(prepared[2]["informational"], false);
        // Without WS on Windows the redirect stays meaningful, but the video
        // probe is still appended: a short HTTP 204 does not prove the video
        // stream loads.
        let disabled = apply_youtube_ws_signal(&targets, "disabled");
        assert_eq!(disabled.len(), 3);
        assert!(disabled[1].get("informational").is_none());
        assert_eq!(disabled[2]["type"], "ws-probe");
    }

    #[test]
    fn ws_signal_posix_keeps_redirect_and_does_not_treat_ws_as_active() {
        let targets = vec![json!({
            "name": "YouTubeVideoRedirect",
            "type": "url",
            "host": "redirector.googlevideo.com"
        })];
        let prepared = apply_youtube_ws_signal_posix(&targets, "ws-disorder", true);
        assert_eq!(prepared.len(), 2);
        assert!(prepared[0].get("informational").is_none());
        assert_eq!(prepared[1]["type"], "ws-probe");
        assert_eq!(
            build_result_posix(
                &TargetAggregate {
                    passed_targets: 1,
                    failed_targets: vec![],
                    blocked_targets: vec![],
                    skipped_targets: vec![],
                    informational_targets: vec![],
                    target_results: vec![],
                },
                &prepared,
                "ws-disorder",
                true,
            )["youtube_ws_active"],
            Value::Bool(false)
        );
    }

    #[test]
    fn non_youtube_targets_are_untouched_when_ws_is_disabled() {
        let targets = vec![target("Google", "url", "www.google.com")];
        assert_eq!(apply_youtube_ws_signal(&targets, "disabled"), targets);
    }

    #[test]
    fn windows_only_warning_losses_ignore_benign_ws_drop() {
        let warnings = vec![
            "youtube ws mode 'ws-disorder' is Windows-only and is not applied to nfqws2"
                .to_string(),
            "--wf-raw-part is Windows-only and cannot be reduced to ports: --wf-raw-part=x"
                .to_string(),
            "Windows-only argument dropped for nfqws2: --wf-udp-empty=1".to_string(),
            "unknown argument kept as is: --dpi-desync=split2".to_string(),
        ];
        assert_eq!(
            windows_only_losses(&warnings),
            vec![
                "--wf-raw-part is Windows-only and cannot be reduced to ports: --wf-raw-part=x"
                    .to_string(),
                "Windows-only argument dropped for nfqws2: --wf-udp-empty=1".to_string(),
            ]
        );
    }

    #[test]
    fn ws_signal_does_not_duplicate_probe_and_forces_meaningful() {
        let targets = vec![json!({"name": "Load", "type": "ws-probe", "informational": true})];
        let prepared = apply_youtube_ws_signal(&targets, "ws-fake");
        assert_eq!(prepared.len(), 1);
        assert_eq!(prepared[0]["informational"], false);
    }

    #[test]
    fn general_result_shape_matches_python() {
        let option = json!({"id": "g1", "name": "General 1", "bundle": "b1"});
        let outcome = json!({
            "status": "ok",
            "error": "",
            "passed_targets": 3,
            "total_targets": 4,
            "failed_targets": [],
            "skipped_targets": [],
            "informational_targets": [],
            "youtube_ws_mode": "ws-disorder",
            "youtube_ws_active": true,
        });
        let result = general_result(&option, &outcome, "loaded", "tcpudp", "disabled");
        assert_eq!(result["id"], "g1");
        assert_eq!(result["name"], "General 1");
        assert_eq!(result["bundle"], "b1");
        assert_eq!(result["passed_targets"], 3);
        assert_eq!(result["youtube_ws_mode"], "ws-disorder");
        assert_eq!(result["youtube_ws_active"], true);
        assert_eq!(result["ipset_mode"], "loaded");
        assert_eq!(result["game_mode"], "tcpudp");
    }

    #[test]
    fn general_not_found_shape() {
        let result = general_not_found("missing", "ws-disorder");
        assert_eq!(result["status"], "error");
        assert_eq!(result["error"], "general not found");
        assert_eq!(result["id"], "missing");
        assert_eq!(result["name"], "missing");
        assert_eq!(result["bundle"], "");
    }

    #[test]
    fn settings_combinations_order() {
        let combos = settings_diagnostic_combinations();
        assert_eq!(combos.len(), 12);
        assert_eq!(combos[0], ("loaded".into(), "disabled".into()));
        assert_eq!(combos[1], ("loaded".into(), "tcp".into()));
        assert_eq!(combos[3], ("loaded".into(), "tcpudp".into()));
        assert_eq!(combos[4], ("none".into(), "disabled".into()));
        assert_eq!(combos[11], ("any".into(), "tcpudp".into()));
    }

    #[test]
    fn best_general_prefers_ok_then_passed_count() {
        // First ok wins even if later counts are equal/higher.
        assert_eq!(
            select_best_general(&[(1, false), (3, true), (5, false)]),
            Some((1, true))
        );
        // No ok: highest passed count wins; ties keep the earlier index.
        assert_eq!(
            select_best_general(&[(1, false), (3, false), (3, false)]),
            Some((1, false))
        );
        assert_eq!(select_best_general(&[]), None);
    }

    #[test]
    fn best_settings_combination_picks_max_passed() {
        let results = vec![
            json!({"ipset_mode": "loaded", "game_mode": "tcpudp", "passed_targets": "4"}),
            json!({"ipset_mode": "none", "game_mode": "tcpudp", "passed_targets": "6"}),
            json!({"ipset_mode": "any", "game_mode": "tcp", "passed_targets": "5"}),
        ];
        let best = best_settings_combination(&results).unwrap();
        assert_eq!(best["ipset_mode"], "none");
        assert!(best_settings_combination(&[]).is_none());
    }

    #[test]
    fn diagnostic_settings_snapshot_roundtrip() {
        let settings = json!({
            "selected_zapret_general": "g2",
            "zapret_ipset_mode": "",
            "zapret_game_filter_mode": "tcpudp",
        });
        let snapshot = DiagnosticSettingsSnapshot::from_settings(&settings);
        assert_eq!(snapshot.selected_zapret_general, "g2");
        assert_eq!(snapshot.zapret_ipset_mode, "loaded");
        assert_eq!(snapshot.zapret_game_filter_mode, "tcpudp");
        assert_eq!(snapshot.zapret_udp_exclude_ports, "51820");
        assert_eq!(
            snapshot.to_update_json()["zapret_udp_exclude_ports"],
            "51820"
        );
    }

    #[test]
    fn components_and_mods_checks() {
        assert_eq!(
            components_check(0),
            ("warning".into(), "No components configured".into())
        );
        assert_eq!(
            components_check(3),
            ("ok".into(), "3 components configured".into())
        );
        let mods = mods_check(&[("a".into(), true), ("b".into(), false), ("c".into(), true)]);
        assert_eq!(mods["message"], "Installed: 3, enabled: 2");
        assert_eq!(mods["details"]["enabled"], json!(["a", "c"]));
    }

    #[test]
    fn runtime_tree_reports_missing_parts() {
        assert_eq!(
            runtime_tree_missing(false, true, false),
            vec!["bin/winws2.exe", "general*.bat"]
        );
        let warning = runtime_tree_diagnostic("/r", true, vec!["lists".into()]);
        assert_eq!(warning["status"], "warning");
        assert_eq!(
            warning["message"],
            "Merged Zapret runtime is incomplete: lists"
        );
        let ok_visible = runtime_tree_diagnostic("/r", true, vec![]);
        assert_eq!(ok_visible["message"], "Merged Zapret runtime is available");
        let ok_active = runtime_tree_diagnostic("/r", false, vec![]);
        assert_eq!(ok_active["message"], "Active Zapret runtime is available");
    }

    #[test]
    fn raw_status_parse_roundtrip() {
        assert_eq!(RawStatus::parse("OK"), Some(RawStatus::Ok));
        assert_eq!(RawStatus::parse("blocked"), Some(RawStatus::Blocked));
        assert_eq!(RawStatus::parse("weird"), None);
        assert_eq!(RawStatus::Skipped.as_str(), "skipped");
    }

    #[test]
    fn sorted_unique_preserves_deterministic_order() {
        let values = vec!["b".to_string(), "a".to_string(), "b".to_string()];
        assert_eq!(sorted_unique(&values), vec!["a", "b"]);
    }

    #[test]
    fn catalog_targets_are_appended_once_for_selected_services() {
        let catalog = ServiceCatalog::embedded();
        let mut targets = Vec::new();
        append_catalog_test_targets(
            &mut targets,
            &catalog,
            &["discord".into(), "discord".into()],
        );
        assert!(!targets.is_empty());
        let before = targets.len();
        append_catalog_test_targets(&mut targets, &catalog, &["discord".into()]);
        assert_eq!(
            targets.len(),
            before,
            "duplicate append must not grow the list"
        );
    }
}
