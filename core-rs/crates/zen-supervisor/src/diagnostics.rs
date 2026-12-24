//! Diagnostic orchestration ported from `runtime_diagnostics.py` and the
//! diagnostic half of `components.py`.
//!
//! Probes execute through [`zen_platform::probe`] (curl/ping) on a small thread
//! pool, while verdicts and the result shape come from
//! [`zen_core::diagnostics`]. The supervisor owns the runtime lifecycle, so a
//! diagnostic run starts and stops the engine exactly like the Python path.

use std::collections::HashSet;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, mpsc};
use std::thread;
use std::time::Duration;

use serde_json::{Value, json};
use zen_core::components::ZAPRET;
use zen_core::diagnostics::{self, DiagnosticSettingsSnapshot, RawStatus};
use zen_core::jsonio::python_truthy;
use zen_core::routing;
use zen_core::routing::catalog::ServiceCatalog;
use zen_core::service_rules;
use zen_core::smart_select::{self, StrategyScan};
use zen_core::strategy;
use zen_platform::probe::{self, ProbeRunner};

use crate::protocol::ActionError;
use crate::supervisor::{ProbeTools, Supervisor};

/// Upper bound on concurrent probes (`ThreadPoolExecutor(max_workers=8)`).
const MAX_PROBE_THREADS: usize = 8;
/// How often a blocked receiver re-checks the cancellation file.
const CANCEL_POLL: Duration = Duration::from_millis(100);

/// The `(ipset, game filter)` pair of one diagnostic run.
#[derive(Debug, Clone, Copy)]
struct Modes<'a> {
    ipset: &'a str,
    game: &'a str,
}

/// Cancellation check (`stop_callback` in Python).
pub type StopCheck<'a> = &'a (dyn Fn() -> bool + Sync);

/// Progress/result events emitted by a diagnostic run.
#[derive(Debug, Clone)]
pub enum DiagnosticEvent {
    Progress {
        current: usize,
        total: usize,
        name: String,
    },
    GeneralResult(Value),
    ScanResult(Value),
    StageProgress {
        stage: String,
        current: usize,
        total: usize,
        name: String,
    },
}

fn emit(events: &mut Option<&mut dyn FnMut(DiagnosticEvent)>, event: DiagnosticEvent) {
    if let Some(callback) = events.as_deref_mut() {
        callback(event);
    }
}

fn cancelled(stop: Option<StopCheck<'_>>) -> bool {
    stop.is_some_and(|check| check())
}

fn round1(value: f64) -> f64 {
    format!("{value:.1}").parse().unwrap_or(value)
}

/// A strategy script can be scanned only when it exists, parses to an engine
/// launch line and carries at least one argument (one profile). Broken or
/// profileless scripts are skipped with a warning instead of being launched.
fn strategy_is_launchable(path: &std::path::Path) -> bool {
    let Ok(text) = std::fs::read_to_string(path) else {
        return false;
    };
    let dir = path.parent().unwrap_or_else(|| std::path::Path::new(""));
    let sep = std::path::MAIN_SEPARATOR;
    let mut variables = std::collections::HashMap::new();
    variables.insert("%~dp0".to_string(), format!("{}{sep}", dir.display()));
    variables.insert("%CD%".to_string(), dir.display().to_string());
    variables.insert(
        "%BIN%".to_string(),
        format!("{}{sep}", dir.join("bin").display()),
    );
    variables.insert(
        "%LISTS%".to_string(),
        format!("{}{sep}", dir.join("lists").display()),
    );
    variables.insert(
        "%LUA%".to_string(),
        format!("{}{sep}", dir.join("lua").display()),
    );
    strategy::parse_strategy_text(&text, &variables)
        .map(|command| !command.argv.is_empty())
        .unwrap_or(false)
}

fn probe_one(
    runner: &dyn ProbeRunner,
    tools: &ProbeTools,
    target: &Value,
    measure: bool,
) -> (RawStatus, Option<f64>) {
    if diagnostics::target_type(target) == "ws-probe" {
        let url = target
            .get("url")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|url| !url.is_empty())
            .unwrap_or(diagnostics::YOUTUBE_WS_PROBE_URL);
        return (
            probe::youtube_ws_status(
                runner,
                tools.curl.as_deref(),
                url,
                probe::YOUTUBE_WS_PROBE_RANGE,
            ),
            None,
        );
    }
    // Coverage scans (smart auto-select and the configuration batch) pass
    // `measure`; they need a verdict and latency, not a transport diagnosis,
    // and a single request per URL keeps the multi-strategy runs short.
    let (status, latency) = if measure {
        probe::check_target_fast(runner, target, tools.curl.as_deref(), tools.ping.as_deref())
    } else {
        probe::check_target_measured(runner, target, tools.curl.as_deref(), tools.ping.as_deref())
    };
    if measure {
        (status, latency)
    } else {
        (status, None)
    }
}

fn cancelled_result(targets: &[Value], ws_mode: &str, posix: bool) -> Value {
    json!({
        "status": "cancelled",
        "error": "cancelled",
        "passed_targets": 0,
        "total_targets": targets.len(),
        "failed_targets": targets
            .iter()
            .map(diagnostics::target_label)
            .collect::<Vec<_>>(),
        "blocked_targets": [],
        "skipped_targets": [],
        "informational_targets": [],
        "youtube_ws_mode": ws_mode,
        "youtube_ws_active": diagnostics::youtube_ws_effective(ws_mode, posix),
    })
}

fn start_error_result(error: &str, ws_mode: &str, posix: bool) -> Value {
    json!({
        "status": "error",
        "error": if error.is_empty() { "failed to start" } else { error },
        "passed_targets": 0,
        "total_targets": 0,
        "failed_targets": [],
        "blocked_targets": [],
        "skipped_targets": [],
        "informational_targets": [],
        "youtube_ws_mode": ws_mode,
        "youtube_ws_active": diagnostics::youtube_ws_effective(ws_mode, posix),
    })
}

fn empty_ok_result(ws_mode: &str, posix: bool) -> Value {
    json!({
        "status": "ok",
        "error": "",
        "passed_targets": 0,
        "total_targets": 0,
        "failed_targets": [],
        "blocked_targets": [],
        "skipped_targets": [],
        "informational_targets": [],
        "youtube_ws_mode": ws_mode,
        "youtube_ws_active": diagnostics::youtube_ws_effective(ws_mode, posix),
    })
}

/// Attach the last engine compilation warnings to a diagnostic outcome.
fn attach_engine_warnings(mut outcome: Value, warnings: &[String]) -> Value {
    if let Some(object) = outcome.as_object_mut() {
        object.insert("engine_warnings".into(), json!(warnings));
    }
    outcome
}

fn text_field(payload: &Value, key: &str, default: &str) -> String {
    payload
        .get(key)
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .unwrap_or(default)
        .to_string()
}

impl Supervisor {
    /// True when the engine is `nfqws2` (POSIX capture), not `winws2`.
    fn posix_engine(&self) -> bool {
        self.platform.capabilities().capture != "windivert"
    }

    /// `_resolve_test_targets_file` + `_load_standard_test_targets`: the active
    /// runtime's `utils/targets.txt`, then the pack, then the merged runtime.
    pub fn diagnostic_targets(&self) -> Vec<Value> {
        let mut candidates = Vec::new();
        if let Some(root) = self.current_runtime() {
            candidates.push(root.join("utils").join("targets.txt"));
        }
        let pack = self.platform.capabilities().runtime_pack;
        candidates.push(
            self.paths
                .zapret_runtime(pack)
                .join("utils")
                .join("targets.txt"),
        );
        candidates.push(
            self.paths
                .merged_runtime_dir
                .join("zapret")
                .join("utils")
                .join("targets.txt"),
        );
        let text = candidates
            .iter()
            .find_map(|path| std::fs::read(path).ok())
            .map(|bytes| String::from_utf8_lossy(bytes.as_slice()).into_owned());
        let selected = self.settings.get().selected_service_ids.clone();
        let mut targets = diagnostics::standard_test_targets(
            text.as_deref(),
            &selected,
            service_rules::load_rules(),
        );
        let base = ServiceCatalog::embedded();
        let user_path = ServiceCatalog::user_layer_path(&self.paths.data_dir);
        let mut catalog = match ServiceCatalog::load_user_layer(&user_path) {
            Ok(user) => ServiceCatalog::merge_with_user_layer(&base, &user),
            Err(_) => base,
        };
        zen_core::routing::catalog::merge_installed_mod_services(&mut catalog, &self.paths);
        diagnostics::append_catalog_test_targets(&mut targets, &catalog, &selected);
        targets
    }

    fn diagnostic_snapshot(&self) -> DiagnosticSettingsSnapshot {
        DiagnosticSettingsSnapshot::from_settings(&Value::Object(self.settings.values().clone()))
    }

    fn restore_snapshot(
        &mut self,
        snapshot: &DiagnosticSettingsSnapshot,
    ) -> Result<(), ActionError> {
        self.settings.update(|settings| {
            settings.selected_zapret_general = snapshot.selected_zapret_general.clone();
            settings.zapret_ipset_mode = snapshot.zapret_ipset_mode.clone();
            settings.zapret_game_filter_mode = snapshot.zapret_game_filter_mode.clone();
            settings.zapret_udp_exclude_ports = snapshot.zapret_udp_exclude_ports.clone();
        })?;
        Ok(())
    }

    fn update_modes(
        &mut self,
        general_id: Option<&str>,
        ipset_mode: Option<&str>,
        game_mode: Option<&str>,
    ) -> Result<(), ActionError> {
        self.settings.update(|settings| {
            if let Some(general_id) = general_id {
                settings.selected_zapret_general = general_id.to_string();
            }
            if let Some(ipset_mode) = ipset_mode {
                settings.zapret_ipset_mode = ipset_mode.to_string();
            }
            if let Some(game_mode) = game_mode {
                settings.zapret_game_filter_mode = game_mode.to_string();
            }
        })?;
        Ok(())
    }

    fn prepare_diagnostic_runtime(
        &mut self,
        general_id: &str,
        ipset_mode: &str,
        game_mode: &str,
    ) -> Result<bool, ActionError> {
        let original_running = self.state(ZAPRET).is_running();
        if original_running {
            let _ = self.stop(ZAPRET);
        }
        self.update_modes(Some(general_id), Some(ipset_mode), Some(game_mode))?;
        Ok(original_running)
    }

    fn restart_after_diagnostic(
        &mut self,
        original_running: bool,
        snapshot: &DiagnosticSettingsSnapshot,
    ) -> Result<(), ActionError> {
        if original_running && !snapshot.selected_zapret_general.is_empty() {
            self.start(ZAPRET)?;
        }
        Ok(())
    }

    /// `_evaluate_connectivity_targets`: probe every prepared target, fold the
    /// verdicts and return `None` when the run was cancelled.
    fn evaluate_connectivity_targets(
        &self,
        targets: &[Value],
        stop: Option<StopCheck<'_>>,
        mut progress: Option<&mut dyn FnMut(usize, usize, String)>,
        measure: bool,
    ) -> Option<Value> {
        let ws_mode = self.youtube_ws_mode();
        let posix = self.posix_engine();
        let prepared = diagnostics::apply_youtube_ws_signal_posix(targets, &ws_mode, posix);
        let total = prepared.len();
        if total == 0 {
            return Some(empty_ok_result(&ws_mode, posix));
        }

        let runner = self.probe_runner();
        let tools = self.probe_tools();
        let next = Arc::new(AtomicUsize::new(0));
        let aborted = Arc::new(AtomicBool::new(false));
        let (sender, receiver) = mpsc::channel::<(usize, RawStatus, Option<f64>)>();
        let workers = MAX_PROBE_THREADS.min(total);
        for _ in 0..workers {
            let sender = sender.clone();
            let next = Arc::clone(&next);
            let aborted = Arc::clone(&aborted);
            let runner = Arc::clone(&runner);
            let tools = tools.clone();
            let prepared = prepared.clone();
            thread::spawn(move || {
                loop {
                    if aborted.load(Ordering::Relaxed) {
                        break;
                    }
                    let index = next.fetch_add(1, Ordering::Relaxed);
                    if index >= prepared.len() {
                        break;
                    }
                    let (status, latency) =
                        probe_one(runner.as_ref(), &tools, &prepared[index], measure);
                    if sender.send((index, status, latency)).is_err() {
                        break;
                    }
                }
            });
        }
        drop(sender);

        let mut slots: Vec<Option<(RawStatus, Option<f64>)>> = vec![None; total];
        let mut completed = 0usize;
        while completed < total {
            if cancelled(stop) {
                aborted.store(true, Ordering::Relaxed);
                return None;
            }
            match receiver.recv_timeout(CANCEL_POLL) {
                Ok((index, status, latency)) => {
                    slots[index] = Some((status, latency));
                    completed += 1;
                    if let Some(callback) = progress.as_deref_mut() {
                        callback(
                            completed,
                            total,
                            diagnostics::target_label(&prepared[index]),
                        );
                    }
                }
                Err(mpsc::RecvTimeoutError::Timeout) => continue,
                Err(mpsc::RecvTimeoutError::Disconnected) => break,
            }
        }

        let entries: Vec<(Value, RawStatus, Option<f64>)> = prepared
            .iter()
            .enumerate()
            .map(|(index, target)| {
                let (status, latency) = slots[index].unwrap_or((RawStatus::Failed, None));
                (target.clone(), status, latency)
            })
            .collect();
        let aggregate = diagnostics::evaluate_target_results_measured(&entries);
        Some(diagnostics::build_result_posix(
            &aggregate,
            &prepared,
            &ws_mode,
            posix,
        ))
    }

    /// `_run_batch_connectivity_check`: apply ipset/game mode, start the engine
    /// and evaluate the targets.
    fn run_batch_connectivity_check(
        &mut self,
        general_id: &str,
        modes: Modes<'_>,
        targets: &[Value],
        stop: Option<StopCheck<'_>>,
        progress: Option<&mut dyn FnMut(usize, usize, String)>,
        measure: bool,
    ) -> Result<Value, ActionError> {
        let ws_mode = self.youtube_ws_mode();
        let posix = self.posix_engine();
        self.update_modes(Some(general_id), Some(modes.ipset), Some(modes.game))?;
        let state = self.start(ZAPRET)?;
        let engine_warnings = self.last_engine_warnings.clone();
        if !state.is_running() {
            return Ok(attach_engine_warnings(
                start_error_result(&state.last_error, &ws_mode, posix),
                &engine_warnings,
            ));
        }
        if targets.is_empty() {
            return Ok(attach_engine_warnings(
                empty_ok_result(&ws_mode, posix),
                &engine_warnings,
            ));
        }
        if cancelled(stop) {
            return Ok(attach_engine_warnings(
                cancelled_result(targets, &ws_mode, posix),
                &engine_warnings,
            ));
        }
        let outcome = self
            .evaluate_connectivity_targets(targets, stop, progress, measure)
            .unwrap_or_else(|| cancelled_result(targets, &ws_mode, posix));
        Ok(attach_engine_warnings(outcome, &engine_warnings))
    }

    /// `_run_general_connectivity_check`.
    fn run_general_connectivity_check(
        &mut self,
        general_id: &str,
        targets: &[Value],
        stop: Option<StopCheck<'_>>,
        progress: Option<&mut dyn FnMut(usize, usize, String)>,
    ) -> Result<Value, ActionError> {
        let ws_mode = self.youtube_ws_mode();
        let posix = self.posix_engine();
        self.update_modes(Some(general_id), None, None)?;
        let state = self.start(ZAPRET)?;
        let engine_warnings = self.last_engine_warnings.clone();
        if !state.is_running() {
            return Ok(attach_engine_warnings(
                start_error_result(&state.last_error, &ws_mode, posix),
                &engine_warnings,
            ));
        }
        if targets.is_empty() {
            return Ok(attach_engine_warnings(
                empty_ok_result(&ws_mode, posix),
                &engine_warnings,
            ));
        }
        if cancelled(stop) {
            return Ok(attach_engine_warnings(
                cancelled_result(targets, &ws_mode, posix),
                &engine_warnings,
            ));
        }
        let outcome = self
            .evaluate_connectivity_targets(targets, stop, progress, false)
            .unwrap_or_else(|| cancelled_result(targets, &ws_mode, posix));
        Ok(attach_engine_warnings(outcome, &engine_warnings))
    }

    fn option_by_id(&self, general_id: &str) -> Option<Value> {
        self.general_options_payload()
            .into_iter()
            .find(|option| option.get("id").and_then(Value::as_str) == Some(general_id))
    }

    /// Routing API check: probe one strategy (or the selected general) with
    /// optional custom targets. The engine/settings snapshot is restored and
    /// the previously running engine is restarted afterwards.
    pub fn run_routing_check(
        &mut self,
        general_id: Option<&str>,
        targets: Option<&[Value]>,
        ipset_mode: Option<&str>,
        game_mode: Option<&str>,
        stop: Option<StopCheck<'_>>,
        mut events: Option<&mut dyn FnMut(DiagnosticEvent)>,
    ) -> Result<Value, ActionError> {
        let selected = self.settings.get().selected_zapret_general.clone();
        let general_id = general_id
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .map(str::to_string)
            .or_else(|| (!selected.is_empty()).then_some(selected))
            .or_else(|| {
                self.general_options_payload()
                    .first()
                    .and_then(|option| option.get("id"))
                    .and_then(Value::as_str)
                    .map(str::to_string)
            })
            .unwrap_or_default();
        let Some(option) = self.option_by_id(&general_id) else {
            return Ok(diagnostics::general_not_found(
                &general_id,
                &self.youtube_ws_mode(),
            ));
        };
        let settings = self.settings.get();
        let ipset_mode = ipset_mode
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .map(str::to_string)
            .or_else(|| {
                let value = settings.zapret_ipset_mode.trim().to_string();
                (!value.is_empty()).then_some(value)
            })
            .unwrap_or_else(|| "loaded".to_string());
        let game_mode = game_mode
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .map(str::to_string)
            .or_else(|| {
                let value = settings.zapret_game_filter_mode.trim().to_string();
                (!value.is_empty()).then_some(value)
            })
            .unwrap_or_else(|| "tcpudp".to_string());

        let snapshot = self.diagnostic_snapshot();
        self.set_diagnostic_override(true);
        self.set_diagnostic_apply_routing(true);
        self.begin_youtube_ws_session(None)?;
        let original_running =
            self.prepare_diagnostic_runtime(&general_id, &ipset_mode, &game_mode)?;
        let targets = targets
            .map(<[Value]>::to_vec)
            .unwrap_or_else(|| self.diagnostic_targets());
        let outcome = {
            let mut progress = |current: usize, total: usize, name: String| {
                emit(
                    &mut events,
                    DiagnosticEvent::Progress {
                        current,
                        total,
                        name,
                    },
                );
            };
            self.run_general_connectivity_check(&general_id, &targets, stop, Some(&mut progress))
        };
        let cleanup = (|| -> Result<(), ActionError> {
            let _ = self.stop(ZAPRET);
            self.restore_snapshot(&snapshot)?;
            self.set_diagnostic_override(false);
            self.set_diagnostic_apply_routing(false);
            self.end_youtube_ws_session();
            self.restart_after_diagnostic(original_running, &snapshot)
        })();
        let outcome = outcome?;
        cleanup?;
        let mut result = diagnostics::general_result(
            &option,
            &outcome,
            &ipset_mode,
            &game_mode,
            &self.youtube_ws_mode(),
        );
        if let Some(object) = result.as_object_mut() {
            object.insert("effective_route".into(), Value::Bool(true));
        }
        Ok(result)
    }

    /// `run_single_general_diagnostic`.
    pub fn run_general_diagnostic_single(
        &mut self,
        general_id: &str,
        ipset_mode: &str,
        game_mode: &str,
        stop: Option<StopCheck<'_>>,
        mut events: Option<&mut dyn FnMut(DiagnosticEvent)>,
    ) -> Result<Value, ActionError> {
        let Some(option) = self.option_by_id(general_id) else {
            return Ok(json!({
                "status": "error",
                "error": "general not found",
                "passed_targets": 0,
                "total_targets": 0,
            }));
        };

        let snapshot = self.diagnostic_snapshot();
        self.set_diagnostic_override(true);
        self.begin_youtube_ws_session(None)?;
        let original_running =
            self.prepare_diagnostic_runtime(general_id, ipset_mode, game_mode)?;
        let targets = self.diagnostic_targets();
        let outcome = {
            let mut progress = |current: usize, total: usize, name: String| {
                emit(
                    &mut events,
                    DiagnosticEvent::Progress {
                        current,
                        total,
                        name,
                    },
                );
            };
            self.run_general_connectivity_check(general_id, &targets, stop, Some(&mut progress))
        };
        let cleanup = (|| -> Result<(), ActionError> {
            let _ = self.stop(ZAPRET);
            self.restore_snapshot(&snapshot)?;
            self.set_diagnostic_override(false);
            self.end_youtube_ws_session();
            self.restart_after_diagnostic(original_running, &snapshot)
        })();
        let outcome = outcome?;
        cleanup?;
        Ok(diagnostics::general_result(
            &option,
            &outcome,
            ipset_mode,
            game_mode,
            &self.youtube_ws_mode(),
        ))
    }

    /// `run_general_diagnostic_batch`.
    pub fn run_general_diagnostic_batch(
        &mut self,
        batch: &[Value],
        targets: Option<&[Value]>,
        stop: Option<StopCheck<'_>>,
        mut events: Option<&mut dyn FnMut(DiagnosticEvent)>,
    ) -> Result<Value, ActionError> {
        let snapshot = self.diagnostic_snapshot();
        let original_running = self.state(ZAPRET).is_running();
        let targets = targets
            .map(<[Value]>::to_vec)
            .unwrap_or_else(|| self.diagnostic_targets());
        let total = batch.len().max(1);
        let mut results: Vec<Value> = Vec::new();
        let mut failure: Option<ActionError> = None;

        self.begin_youtube_ws_session(None)?;
        self.set_diagnostic_override(true);
        if original_running {
            let _ = self.stop(ZAPRET);
        }
        for (offset, entry) in batch.iter().enumerate() {
            if cancelled(stop) {
                break;
            }
            let index = offset + 1;
            let general_id = text_field(entry, "general_id", "");
            let ipset_mode = text_field(entry, "ipset_mode", "loaded");
            let game_mode = text_field(entry, "game_mode", "tcpudp");
            let Some(option) = self.option_by_id(&general_id) else {
                let mut result =
                    diagnostics::general_not_found(&general_id, &self.youtube_ws_mode());
                result["ipset_mode"] = json!(ipset_mode);
                result["game_mode"] = json!(game_mode);
                emit(
                    &mut events,
                    DiagnosticEvent::Progress {
                        current: index,
                        total,
                        name: general_id.clone(),
                    },
                );
                emit(&mut events, DiagnosticEvent::GeneralResult(result.clone()));
                results.push(result);
                continue;
            };
            emit(
                &mut events,
                DiagnosticEvent::Progress {
                    current: index,
                    total,
                    name: option
                        .get("name")
                        .and_then(Value::as_str)
                        .unwrap_or(&general_id)
                        .to_string(),
                },
            );
            let outcome = self.run_batch_connectivity_check(
                &general_id,
                Modes {
                    ipset: &ipset_mode,
                    game: &game_mode,
                },
                &targets,
                stop,
                None,
                true,
            );
            let outcome = match outcome {
                Ok(outcome) => outcome,
                Err(error) => {
                    failure = Some(error);
                    break;
                }
            };
            let result = diagnostics::general_result(
                &option,
                &outcome,
                &ipset_mode,
                &game_mode,
                &self.youtube_ws_mode(),
            );
            results.push(result.clone());
            emit(&mut events, DiagnosticEvent::GeneralResult(result));
            if cancelled(stop) {
                break;
            }
        }

        let _ = self.stop(ZAPRET);
        self.restore_snapshot(&snapshot)?;
        self.set_diagnostic_override(false);
        self.end_youtube_ws_session();
        self.restart_after_diagnostic(original_running, &snapshot)?;
        if let Some(error) = failure {
            return Err(error);
        }
        Ok(json!({"results": results}))
    }

    /// `run_general_diagnostics`: every general, in list order, with a global
    /// progress counter (`max(2, targets + 1)` steps per strategy).
    pub fn run_general_diagnostics(
        &mut self,
        stop: Option<StopCheck<'_>>,
        mut events: Option<&mut dyn FnMut(DiagnosticEvent)>,
    ) -> Result<Value, ActionError> {
        let options = self.general_options_payload();
        if options.is_empty() {
            return Ok(json!({"results": []}));
        }
        let snapshot = self.diagnostic_snapshot();
        let original_running = self.state(ZAPRET).is_running();
        let targets = self.diagnostic_targets();
        let per_general_steps = targets.len().saturating_add(1).max(2);
        let total_steps = options.len() * per_general_steps;
        let mut results: Vec<Value> = Vec::new();

        self.begin_youtube_ws_session(None)?;
        self.set_diagnostic_override(true);
        if original_running {
            let _ = self.stop(ZAPRET);
        }
        let run = (|| -> Result<Vec<Value>, ActionError> {
            for (offset, option) in options.iter().enumerate() {
                if cancelled(stop) {
                    break;
                }
                let index = offset + 1;
                let general_id = option
                    .get("id")
                    .and_then(Value::as_str)
                    .unwrap_or_default()
                    .to_string();
                let name = option
                    .get("name")
                    .and_then(Value::as_str)
                    .unwrap_or(&general_id)
                    .to_string();
                let ipset_mode = text_field(option, "ipset_mode", "loaded");
                let game_mode = text_field(option, "game_mode", "tcpudp");
                self.update_modes(Some(&general_id), Some(&ipset_mode), Some(&game_mode))?;
                let base_step = (index - 1) * per_general_steps;
                emit(
                    &mut events,
                    DiagnosticEvent::Progress {
                        current: base_step + 1,
                        total: total_steps,
                        name: name.clone(),
                    },
                );
                let outcome = {
                    let mut progress = |completed: usize, total: usize, target: String| {
                        emit(
                            &mut events,
                            DiagnosticEvent::Progress {
                                current: (base_step + 1 + completed)
                                    .min(base_step + per_general_steps),
                                total: total_steps,
                                name: format!("{name} - {target} ({completed}/{total})"),
                            },
                        );
                    };
                    self.run_general_connectivity_check(
                        &general_id,
                        &targets,
                        stop,
                        Some(&mut progress),
                    )?
                };
                emit(
                    &mut events,
                    DiagnosticEvent::Progress {
                        current: base_step + per_general_steps,
                        total: total_steps,
                        name: name.clone(),
                    },
                );
                results.push(json!({
                "id": general_id,
                "name": name,
                "bundle": option.get("bundle").cloned().unwrap_or(Value::Null),
                "status": outcome.get("status").map(zen_core::jsonio::python_str).unwrap_or_default(),
                "error": outcome.get("error").map(zen_core::jsonio::python_str).unwrap_or_default(),
                "passed_targets": outcome.get("passed_targets").map(zen_core::jsonio::python_str).unwrap_or_else(|| "0".into()),
                "total_targets": outcome.get("total_targets").map(zen_core::jsonio::python_str).unwrap_or_else(|| "0".into()),
                "failed_targets": outcome.get("failed_targets").cloned().unwrap_or_else(|| json!([])),
                "skipped_targets": outcome.get("skipped_targets").cloned().unwrap_or_else(|| json!([])),
                "informational_targets": outcome.get("informational_targets").cloned().unwrap_or_else(|| json!([])),
                "youtube_ws_mode": outcome.get("youtube_ws_mode").cloned().unwrap_or_else(|| json!(self.youtube_ws_mode())),
                "youtube_ws_active": outcome.get("youtube_ws_active").cloned().unwrap_or(Value::Bool(diagnostics::youtube_ws_effective(&self.youtube_ws_mode(), self.posix_engine()))),
                "ipset_mode": ipset_mode,
                "game_mode": game_mode,
            }));
                let _ = self.stop(ZAPRET);
            }
            Ok(results)
        })();

        self.set_diagnostic_override(false);
        self.end_youtube_ws_session();
        self.restore_snapshot(&snapshot)?;
        self.restart_after_diagnostic(original_running, &snapshot)?;
        Ok(json!({"results": run?}))
    }

    /// `describe_routing_rules`: stored rules and their counters.
    fn routing_summary(&self) -> Value {
        let raw = serde_json::to_value(self.settings.get().routing_rules.clone())
            .unwrap_or_else(|_| json!([]));
        let rules = routing::normalize_rules(&raw);
        let enabled: Vec<&routing::RoutingRule> =
            rules.iter().filter(|rule| rule.enabled).collect();
        let strategies: HashSet<&str> = enabled
            .iter()
            .map(|rule| rule.strategy_id.as_str())
            .filter(|id| !id.is_empty())
            .collect();
        json!({
            "rules": routing::rules_to_mappings(&rules),
            "enabled": enabled.len(),
            "strategies": strategies.len(),
        })
    }

    /// `run_settings_diagnostics`: the ipset × game-filter grid for the
    /// selected general.
    pub fn run_settings_diagnostics(
        &mut self,
        stop: Option<StopCheck<'_>>,
        mut events: Option<&mut dyn FnMut(DiagnosticEvent)>,
    ) -> Result<Value, ActionError> {
        let general_id = self
            .settings
            .get()
            .selected_zapret_general
            .trim()
            .to_string();
        if general_id.is_empty() {
            return Ok(json!({
                "results": [],
                "status": "error",
                "error": "No selected general",
            }));
        }
        let combinations = diagnostics::settings_diagnostic_combinations();
        let total = combinations.len().max(1);
        let snapshot = self.diagnostic_snapshot();
        let original_running = self.state(ZAPRET).is_running();
        let targets = self.diagnostic_targets();
        let mut results: Vec<Value> = Vec::new();

        self.begin_youtube_ws_session(None)?;
        if original_running {
            let _ = self.stop(ZAPRET);
        }
        let run = (|| -> Result<Vec<Value>, ActionError> {
            for (offset, (ipset_mode, game_mode)) in combinations.iter().enumerate() {
                if cancelled(stop) {
                    break;
                }
                let index = offset + 1;
                self.update_modes(Some(&general_id), Some(ipset_mode), Some(game_mode))?;
                emit(
                    &mut events,
                    DiagnosticEvent::Progress {
                        current: index,
                        total,
                        name: format!("{ipset_mode} / {game_mode}"),
                    },
                );
                let outcome = {
                    let mut progress = |current: usize, total: usize, name: String| {
                        emit(
                            &mut events,
                            DiagnosticEvent::Progress {
                                current,
                                total,
                                name,
                            },
                        );
                    };
                    self.run_batch_connectivity_check(
                        &general_id,
                        Modes {
                            ipset: ipset_mode,
                            game: game_mode,
                        },
                        &targets,
                        stop,
                        Some(&mut progress),
                        false,
                    )?
                };
                results.push(json!({
                "ipset_mode": ipset_mode,
                "game_mode": game_mode,
                "status": outcome.get("status").map(zen_core::jsonio::python_str).unwrap_or_else(|| "error".into()),
                "passed_targets": outcome.get("passed_targets").map(zen_core::jsonio::python_str).unwrap_or_else(|| "0".into()),
                "total_targets": outcome.get("total_targets").map(zen_core::jsonio::python_str).unwrap_or_else(|| "0".into()),
                "failed_targets": outcome.get("failed_targets").cloned().unwrap_or_else(|| json!([])),
                "skipped_targets": outcome.get("skipped_targets").cloned().unwrap_or_else(|| json!([])),
                "informational_targets": outcome.get("informational_targets").cloned().unwrap_or_else(|| json!([])),
                "youtube_ws_mode": outcome.get("youtube_ws_mode").cloned().unwrap_or_else(|| json!(self.youtube_ws_mode())),
                "youtube_ws_active": outcome.get("youtube_ws_active").cloned().unwrap_or(Value::Bool(diagnostics::youtube_ws_effective(&self.youtube_ws_mode(), self.posix_engine()))),
            }));
                let _ = self.stop(ZAPRET);
            }
            Ok(results)
        })();

        let _ = self.stop(ZAPRET);
        self.end_youtube_ws_session();
        self.restore_snapshot(&snapshot)?;
        self.restart_after_diagnostic(original_running, &snapshot)?;
        let results = run?;

        let best = diagnostics::best_settings_combination(&results);
        let status = if results.is_empty() { "error" } else { "ok" };
        let ws_mode = self.youtube_ws_mode();
        Ok(json!({
            "results": results,
            "best": best,
            "status": status,
            "youtube_ws_mode": ws_mode,
            "youtube_ws_active": diagnostics::youtube_ws_effective(&ws_mode, self.posix_engine()),
            "skipped_targets": [],
            "informational_targets": [],
            "routing": self.routing_summary(),
        }))
    }

    /// `_smart_domain_targets`: one target per routable domain.
    ///
    /// Targets that are informational under the active YouTube WS mode (the
    /// `YouTubeVideoRedirect` host, which probing marks informational) are not
    /// required domains and must not end up in `uncovered`.
    fn smart_domain_targets(
        targets: &[Value],
        ws_mode: &str,
        posix: bool,
    ) -> (Vec<Value>, Vec<String>) {
        let ws_active = diagnostics::youtube_ws_effective(ws_mode, posix);
        let mut chosen: Vec<(String, Value)> = Vec::new();
        let mut index: std::collections::HashMap<String, usize> =
            std::collections::HashMap::new();
        let mut domains = Vec::new();
        for target in targets {
            if target.get("informational").is_some_and(python_truthy) {
                continue;
            }
            if diagnostics::is_informational_target(target, ws_active) {
                continue;
            }
            let host = target
                .get("host")
                .map(zen_core::jsonio::python_str)
                .or_else(|| target.get("url").map(zen_core::jsonio::python_str))
                .unwrap_or_default();
            let domain = smart_select::routing_domain(&host);
            if domain.is_empty() {
                continue;
            }
            let mut copy = target.clone();
            if let Some(object) = copy.as_object_mut() {
                object.insert("host".into(), json!(domain));
            }
            let is_probe = diagnostics::target_type(target) == "ws-probe";
            match index.get(&domain).copied() {
                None => {
                    index.insert(domain.clone(), chosen.len());
                    domains.push(domain.clone());
                    chosen.push((domain, copy));
                }
                Some(existing) => {
                    // Prefer the real video probe over a short HTTP target for
                    // the same routing domain.
                    let existing_is_probe =
                        diagnostics::target_type(&chosen[existing].1) == "ws-probe";
                    if is_probe && !existing_is_probe {
                        chosen[existing].1 = copy;
                    }
                }
            }
        }
        (
            chosen.into_iter().map(|(_, target)| target).collect(),
            domains,
        )
    }

    /// `_smart_scan_from_outcome`: matrix row + `StrategyScan` for one option.
    fn smart_scan_from_outcome(
        option: &Value,
        outcome: &Value,
        domains: &[String],
        order: i64,
    ) -> (StrategyScan, Value) {
        let domain_set: HashSet<&String> = domains.iter().collect();
        let mut covered: HashSet<String> = HashSet::new();
        let mut latencies: serde_json::Map<String, Value> = serde_json::Map::new();
        let target_results: Vec<Value> = outcome
            .get("target_results")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        for item in &target_results {
            if item.get("status").and_then(Value::as_str) != Some("ok") {
                continue;
            }
            let domain = smart_select::routing_domain(
                &item
                    .get("host")
                    .map(zen_core::jsonio::python_str)
                    .unwrap_or_default(),
            );
            if !domain_set.contains(&domain) {
                continue;
            }
            covered.insert(domain.clone());
            let latency = item.get("latency_ms").and_then(Value::as_f64);
            if let Some(latency) = latency.filter(|value| value.is_finite() && *value >= 0.0) {
                latencies.insert(domain, json!(latency));
            }
        }
        let engine_warnings: Vec<String> = outcome
            .get("engine_warnings")
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .map(zen_core::jsonio::python_str)
                    .collect::<Vec<_>>()
            })
            .unwrap_or_default();
        let window_losses = diagnostics::windows_only_losses(&engine_warnings);
        let status = if target_results.is_empty() {
            "error"
        } else if !window_losses.is_empty() {
            "degraded"
        } else {
            "ok"
        };
        let covered_ordered: Vec<String> = domains
            .iter()
            .filter(|domain| covered.contains(*domain))
            .cloned()
            .collect();
        let measured: Vec<f64> = covered_ordered
            .iter()
            .filter_map(|domain| latencies.get(domain).and_then(Value::as_f64))
            .collect();
        let average = if measured.is_empty() {
            Value::Null
        } else {
            json!(round1(measured.iter().sum::<f64>() / measured.len() as f64))
        };
        let ordered_latencies: serde_json::Map<String, Value> = covered_ordered
            .iter()
            .filter_map(|domain| {
                latencies
                    .get(domain)
                    .map(|value| (domain.clone(), value.clone()))
            })
            .collect();
        let row = json!({
            "id": option.get("id").cloned().unwrap_or(Value::Null),
            "name": option.get("name").map(zen_core::jsonio::python_str).unwrap_or_default(),
            "bundle": option.get("bundle").map(zen_core::jsonio::python_str).unwrap_or_default(),
            "status": if status == "degraded" {
                "degraded".to_string()
            } else {
                outcome.get("status").map(zen_core::jsonio::python_str).unwrap_or_default()
            },
            "degraded": status == "degraded",
            "warnings": window_losses,
            "error": outcome.get("error").map(zen_core::jsonio::python_str).unwrap_or_default(),
            "covered": covered_ordered,
            "covered_count": covered_ordered.len(),
            "average_latency_ms": average,
            "latency_ms": ordered_latencies,
        });
        let scan = StrategyScan {
            strategy_id: option
                .get("id")
                .map(zen_core::jsonio::python_str)
                .unwrap_or_default(),
            order,
            covered: covered_ordered,
            latencies,
            status: status.to_string(),
            error: outcome
                .get("error")
                .map(zen_core::jsonio::python_str)
                .unwrap_or_default(),
        };
        (scan, row)
    }

    /// `run_smart_autoselect`: scan every strategy over the target domains and
    /// build a route plan. Settings are restored afterwards.
    pub fn run_smart_autoselect(
        &mut self,
        ipset_mode: Option<&str>,
        game_mode: Option<&str>,
        stop: Option<StopCheck<'_>>,
        events: Option<&mut dyn FnMut(DiagnosticEvent)>,
    ) -> Result<Value, ActionError> {
        self.run_smart_autoselect_with_targets(ipset_mode, game_mode, None, stop, events)
    }

    /// Same as [`Self::run_smart_autoselect`] with optional custom targets.
    pub fn run_smart_autoselect_with_targets(
        &mut self,
        ipset_mode: Option<&str>,
        game_mode: Option<&str>,
        targets: Option<&[Value]>,
        stop: Option<StopCheck<'_>>,
        mut events: Option<&mut dyn FnMut(DiagnosticEvent)>,
    ) -> Result<Value, ActionError> {
        self.reload_settings()?;
        let options = self.general_options_payload();
        let settings = self.settings.get();
        let ipset_mode = ipset_mode
            .map(str::to_string)
            .filter(|value| !value.is_empty())
            .or_else(|| {
                let value = settings.zapret_ipset_mode.trim().to_string();
                (!value.is_empty()).then_some(value)
            })
            .unwrap_or_else(|| "loaded".to_string());
        let game_mode = game_mode
            .map(str::to_string)
            .filter(|value| !value.is_empty())
            .or_else(|| {
                let value = settings.zapret_game_filter_mode.trim().to_string();
                (!value.is_empty()).then_some(value)
            })
            .unwrap_or_else(|| "tcpudp".to_string());
        let targets = targets
            .map(<[Value]>::to_vec)
            .unwrap_or_else(|| self.diagnostic_targets());
        let ws_mode = self.youtube_ws_mode();
        let posix = self.posix_engine();
        // The real video probe is only relevant when YouTube targets are in
        // the set; otherwise staging under an active WS mode would add an
        // unrelated `googlevideo.com` domain to the matrix.
        let staged_targets = if targets
            .iter()
            .any(diagnostics::is_youtube_related_target)
        {
            diagnostics::apply_youtube_ws_signal_posix(&targets, &ws_mode, posix)
        } else {
            targets.clone()
        };
        let (domain_targets, domains) =
            Self::smart_domain_targets(&staged_targets, &ws_mode, posix);
        if options.is_empty() {
            return Ok(json!({
                "status": "error",
                "error": "No strategies available",
                "matrix": [],
                "rules": [],
                "uncovered": [],
                "domains": domains,
            }));
        }
        if domains.is_empty() {
            return Ok(json!({
                "status": "error",
                "error": "No routable domains in the test targets",
                "matrix": [],
                "rules": [],
                "uncovered": [],
                "domains": [],
            }));
        }

        let snapshot = self.diagnostic_snapshot();
        let original_running = self.state(ZAPRET).is_running();
        let mut scans: Vec<StrategyScan> = Vec::new();
        let mut matrix: Vec<Value> = Vec::new();
        let mut cancelled_run = false;

        self.begin_youtube_ws_session(None)?;
        self.set_diagnostic_override(true);
        if original_running {
            let _ = self.stop(ZAPRET);
        }
        let total = options.len();
        for (offset, option) in options.iter().enumerate() {
            if cancelled(stop) {
                cancelled_run = true;
                break;
            }
            let index = offset + 1;
            let general_id = option
                .get("id")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_string();
            let name = option
                .get("name")
                .and_then(Value::as_str)
                .unwrap_or(&general_id)
                .to_string();
            emit(
                &mut events,
                DiagnosticEvent::Progress {
                    current: index,
                    total,
                    name: name.clone(),
                },
            );
            let launchable = option
                .get("path")
                .and_then(Value::as_str)
                .map(PathBuf::from)
                .is_some_and(|path| strategy_is_launchable(&path));
            if !launchable {
                let error = "strategy script is missing, unparsable or has no profile";
                let scan = StrategyScan {
                    strategy_id: general_id.clone(),
                    order: index as i64 - 1,
                    covered: Vec::new(),
                    latencies: serde_json::Map::new(),
                    status: "error".into(),
                    error: error.into(),
                };
                let row = json!({
                    "id": general_id,
                    "name": name,
                    "bundle": option.get("bundle").map(zen_core::jsonio::python_str).unwrap_or_default(),
                    "status": "error",
                    "error": error,
                    "covered": [],
                    "latency_ms": {},
                });
                scans.push(scan);
                matrix.push(row.clone());
                emit(&mut events, DiagnosticEvent::ScanResult(row));
                continue;
            }
            let outcome = {
                match self.run_batch_connectivity_check(
                    &general_id,
                    Modes {
                        ipset: &ipset_mode,
                        game: &game_mode,
                    },
                    &domain_targets,
                    stop,
                    None,
                    true,
                ) {
                    Ok(outcome) => outcome,
                    Err(error) => json!({
                        "status": "error",
                        "error": error.to_string(),
                        "target_results": [],
                    }),
                }
            };
            if outcome.get("status").and_then(Value::as_str) == Some("cancelled") {
                cancelled_run = true;
                break;
            }
            let (scan, row) =
                Self::smart_scan_from_outcome(option, &outcome, &domains, index as i64 - 1);
            scans.push(scan);
            matrix.push(row.clone());
            emit(&mut events, DiagnosticEvent::ScanResult(row));
        }

        let _ = self.stop(ZAPRET);
        self.set_diagnostic_override(false);
        self.end_youtube_ws_session();
        self.restore_snapshot(&snapshot)?;
        self.restart_after_diagnostic(original_running, &snapshot)?;

        let selection = smart_select::select_smart(&scans, &domains, cancelled_run);
        let base_option = selection
            .base_strategy_id
            .as_deref()
            .and_then(|id| {
                options
                    .iter()
                    .find(|option| option.get("id").and_then(Value::as_str) == Some(id))
            })
            .cloned()
            .unwrap_or(Value::Null);
        let average_latency = selection.average_latency.map(round1);
        Ok(json!({
            "status": selection.status,
            "cancelled": selection.cancelled,
            "applied": false,
            "base_strategy_id": selection.base_strategy_id,
            "base_name": base_option.get("name").map(zen_core::jsonio::python_str).unwrap_or_default(),
            "base_bundle": base_option.get("bundle").map(zen_core::jsonio::python_str).unwrap_or_default(),
            "base_covered": selection.base_covered,
            "rules": selection.to_routing_rules(),
            "uncovered": selection.uncovered,
            "domains": domains,
            "scanned": selection.scanned,
            "strategies_total": total,
            "covered_count": selection.covered_count(),
            "domains_count": domains.len(),
            "average_latency_ms": average_latency,
            "ipset_mode": ipset_mode,
            "game_mode": game_mode,
            "matrix": matrix,
            "targets_total": domain_targets.len(),
        }))
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::Ordering;

    use serde_json::json;
    use zen_core::paths::AppPaths;

    use crate::actions::Registry;
    use crate::protocol::ActionRequest;
    use crate::testing::{FakePlatform, FakeProbeRunner};

    use super::*;

    fn supervisor_with_runtime(tag: &str) -> (Supervisor, FakePlatform) {
        let root = std::env::temp_dir().join(format!("zen-diag-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let paths = AppPaths::portable(&root);
        let base = paths.base_zapret_runtime();
        for folder in ["bin", "lists", "lua", "utils"] {
            std::fs::create_dir_all(base.join(folder)).unwrap();
        }
        std::fs::write(
            base.join("general.bat"),
            "\"%BIN%winws2.exe\" --wf-tcp-out=80 --new\n",
        )
        .unwrap();
        std::fs::write(base.join("bin").join("winws2.exe"), b"").unwrap();
        std::fs::write(
            base.join("utils").join("targets.txt"),
            "A = \"https://a.example/\"\nB = \"PING:8.8.8.8\"\n",
        )
        .unwrap();
        std::fs::create_dir_all(&paths.data_dir).unwrap();
        std::fs::write(
            paths.components_path(),
            r#"[{"id":"zapret","name":"Zapret","command":[]}]"#,
        )
        .unwrap();
        let fake = FakePlatform::new();
        let supervisor =
            Supervisor::with_platform(paths, Box::new(fake.clone())).expect("supervisor");
        (supervisor, fake)
    }

    fn diagnostic_supervisor(tag: &str) -> (Supervisor, FakePlatform) {
        let (mut supervisor, fake) = supervisor_with_runtime(tag);
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        supervisor.set_probe_runner(Arc::new(FakeProbeRunner::healthy(12.0)));
        supervisor.set_probe_tools(Some(ProbeTools {
            curl: Some("curl".into()),
            ping: Some("ping".into()),
        }));
        (supervisor, fake)
    }

    fn request(action: &str, payload: Value) -> ActionRequest {
        serde_json::from_value(json!({
            "id": "t1",
            "action": action,
            "payload": payload,
        }))
        .unwrap()
    }

    fn general_id(supervisor: &Supervisor) -> String {
        supervisor.general_options_payload()[0]["id"]
            .as_str()
            .unwrap()
            .to_string()
    }

    #[test]
    fn batch_diagnostic_reports_passed_targets_and_progress() {
        let (mut supervisor, _fake) = diagnostic_supervisor("batch");
        let id = general_id(&supervisor);
        let registry = Registry::new();
        let mut events: Vec<Value> = Vec::new();
        let reply = {
            let mut sink = |value: Value| events.push(value);
            registry.dispatch(
                &mut supervisor,
                &request(
                    "run_general_diagnostic_batch",
                    json!({
                        "batch": [{"general_id": id, "ipset_mode": "loaded", "game_mode": "tcpudp"}],
                        "targets": [
                            {"name": "A", "type": "url", "url": "https://a.example/", "host": "a.example"},
                            {"name": "P", "type": "ping", "host": "8.8.8.8"}
                        ],
                    }),
                ),
                &mut sink,
            )
        };
        assert!(reply.ok, "{reply:?}");
        let payload = reply.payload.unwrap();
        // Two explicit targets plus the YouTube WS probe the active default
        // WS mode appends.
        assert_eq!(payload["results"][0]["passed_targets"], 3);
        assert_eq!(payload["results"][0]["total_targets"], 3);
        assert_eq!(payload["results"][0]["status"], "ok");
        assert!(events.iter().any(|event| event["kind"] == "general_result"));
        let progress: Vec<&Value> = events
            .iter()
            .filter(|event| event["kind"] == "progress")
            .collect();
        assert_eq!(progress.len(), 1);
        let name = progress[0]["name"].as_str().unwrap_or_default();
        assert!(!name.contains("a.example"));
        assert!(!name.contains("8.8.8.8"));
        assert!(!supervisor.state(ZAPRET).is_running());
    }

    #[test]
    fn single_diagnostic_rejects_an_unknown_general() {
        let (mut supervisor, _fake) = diagnostic_supervisor("single_missing");
        let registry = Registry::new();
        let mut sink = |_: Value| {};
        let reply = registry.dispatch(
            &mut supervisor,
            &request(
                "run_general_diagnostic_single",
                json!({"general_id": "missing|general.bat"}),
            ),
            &mut sink,
        );
        let payload = reply.payload.unwrap();
        assert_eq!(payload["status"], "error");
        assert_eq!(payload["error"], "general not found");
    }

    #[test]
    fn general_diagnostics_covers_every_strategy() {
        let (mut supervisor, _fake) = diagnostic_supervisor("general");
        let registry = Registry::new();
        let mut events: Vec<Value> = Vec::new();
        let reply = {
            let mut sink = |value: Value| events.push(value);
            registry.dispatch(
                &mut supervisor,
                &request("run_general_diagnostics", json!({})),
                &mut sink,
            )
        };
        assert!(reply.ok, "{reply:?}");
        let payload = reply.payload.unwrap();
        let results = payload["results"].as_array().unwrap();
        assert_eq!(results.len(), 1);
        assert_eq!(results[0]["status"], "ok", "{payload}");
        assert!(
            results[0]["passed_targets"]
                .as_str()
                .unwrap()
                .parse::<u32>()
                .unwrap()
                > 0
        );
        assert!(events.len() >= 3);
    }

    #[test]
    fn settings_diagnostics_scans_the_mode_grid() {
        let (mut supervisor, _fake) = diagnostic_supervisor("settings");
        let id = general_id(&supervisor);
        supervisor
            .settings
            .update(|settings| settings.selected_zapret_general = id)
            .unwrap();
        let registry = Registry::new();
        let mut sink = |_: Value| {};
        let reply = registry.dispatch(
            &mut supervisor,
            &request("run_settings_diagnostics", json!({})),
            &mut sink,
        );
        assert!(reply.ok, "{reply:?}");
        let payload = reply.payload.unwrap();
        let results = payload["results"].as_array().unwrap();
        assert_eq!(results.len(), 12);
        assert!(payload["best"].is_object());
        assert_eq!(payload["status"], "ok");
        assert!(payload["routing"]["rules"].is_array());
    }

    #[test]
    fn smart_autoselect_ignores_youtube_redirect_when_ws_is_active() {
        let (mut supervisor, _fake) = diagnostic_supervisor("smart-ws");
        let targets_path = supervisor
            .paths
            .base_zapret_runtime()
            .join("utils")
            .join("targets.txt");
        std::fs::write(
            targets_path,
            "R = \"https://redirector.googlevideo.com/generate_204\"\nA = \"https://a.example/\"\n",
        )
        .unwrap();
        supervisor
            .settings
            .update(|settings| settings.youtube_ws_mode = "ws-disorder".into())
            .unwrap();
        let reply = Registry::new().dispatch(
            &mut supervisor,
            &request("run_smart_autoselect", json!({})),
            &mut |_| {},
        );
        assert!(reply.ok, "{reply:?}");
        let payload = reply.payload.unwrap();
        let domains = payload["domains"].as_array().unwrap();
        assert!(domains.contains(&json!("a.example")));
        assert!(
            !domains.contains(&json!("redirector.googlevideo.com")),
            "$domains should not require the informational redirect target: {payload}"
        );
        assert!(
            !payload["uncovered"]
                .as_array()
                .unwrap()
                .contains(&json!("redirector.googlevideo.com"))
        );
    }

    #[test]
    fn smart_autoselect_builds_a_route_plan() {
        let (mut supervisor, _fake) = diagnostic_supervisor("smart");
        let id = general_id(&supervisor);
        let registry = Registry::new();
        let mut events: Vec<Value> = Vec::new();
        let reply = {
            let mut sink = |value: Value| events.push(value);
            registry.dispatch(
                &mut supervisor,
                &request("run_smart_autoselect", json!({})),
                &mut sink,
            )
        };
        assert!(reply.ok, "{reply:?}");
        let payload = reply.payload.unwrap();
        assert_eq!(payload["status"], "ok");
        assert_eq!(payload["base_strategy_id"], json!(id));
        assert!(
            payload["domains"]
                .as_array()
                .unwrap()
                .contains(&json!("a.example"))
        );
        assert_eq!(payload["matrix"].as_array().unwrap().len(), 1);
        assert_eq!(
            payload["matrix"][0]["covered_count"],
            payload["domains_count"]
        );
        assert!(events.iter().any(|event| event["kind"] == "scan_result"));
        let progress: Vec<&Value> = events
            .iter()
            .filter(|event| event["kind"] == "progress")
            .collect();
        assert_eq!(progress.len(), 1);
        assert_eq!(progress[0]["name"], payload["matrix"][0]["name"]);
    }

    #[test]
    fn smart_autoselect_skips_broken_and_profileless_scripts() {
        let (mut supervisor, _fake) = diagnostic_supervisor("smart-broken");
        let good_id = general_id(&supervisor);
        let runtime = supervisor.paths.base_zapret_runtime();
        std::fs::write(runtime.join("broken.bat"), "@echo off\necho hello\n").unwrap();
        std::fs::write(runtime.join("empty.bat"), "\"%BIN%winws2.exe\"\n").unwrap();
        let reply = Registry::new().dispatch(
            &mut supervisor,
            &request("run_smart_autoselect", json!({})),
            &mut |_| {},
        );
        assert!(reply.ok, "{reply:?}");
        let payload = reply.payload.unwrap();
        // The scan continued past both bad scripts and still picked the good one.
        assert_eq!(payload["status"], "ok");
        assert_eq!(payload["base_strategy_id"], json!(good_id));
        let matrix = payload["matrix"].as_array().unwrap();
        assert_eq!(matrix.len(), 3);
        for name in ["broken.bat", "empty.bat"] {
            let row = matrix
                .iter()
                .find(|row| row["name"] == name)
                .unwrap_or_else(|| panic!("missing row for {name}"));
            assert_eq!(row["status"], "error");
            assert!(
                row["error"]
                    .as_str()
                    .unwrap()
                    .contains("missing, unparsable or has no profile")
            );
        }
    }

    #[test]
    fn smart_domain_targets_canonicalizes_and_keeps_posix_redirect() {
        let targets = vec![
            json!({
                "name": "YouTubeVideoRedirect",
                "type": "url",
                "host": "redirector.googlevideo.com",
                "url": "https://redirector.googlevideo.com/generate_204",
            }),
            json!({
                "name": "Discord",
                "type": "url",
                "host": "discord.com",
                "url": "https://discord.com",
            }),
        ];
        let (chosen_posix, domains_posix) =
            Supervisor::smart_domain_targets(&targets, "ws-disorder", true);
        assert_eq!(domains_posix, vec!["googlevideo.com", "discord.com"]);
        assert_eq!(chosen_posix[0]["host"], "googlevideo.com");
        // On Windows the active WS mode still skips the informational redirect.
        let (_, domains_win) =
            Supervisor::smart_domain_targets(&targets, "ws-disorder", false);
        assert_eq!(domains_win, vec!["discord.com"]);
    }

    #[test]
    fn smart_domain_targets_prefers_real_video_probe() {
        let targets = vec![
            json!({
                "name": "YouTubeVideoRedirect",
                "type": "url",
                "host": "redirector.googlevideo.com",
                "url": "https://redirector.googlevideo.com/generate_204",
            }),
            json!({
                "name": "YouTubeVideoLoad",
                "type": "ws-probe",
                "url": "https://redirector.googlevideo.com/report_mapping",
            }),
        ];
        let (chosen, domains) =
            Supervisor::smart_domain_targets(&targets, "disabled", true);
        assert_eq!(domains, vec!["googlevideo.com"]);
        assert_eq!(chosen.len(), 1);
        assert_eq!(chosen[0]["type"], "ws-probe");
        assert_eq!(chosen[0]["host"], "googlevideo.com");
    }

    #[test]
    fn smart_scan_from_outcome_marks_windows_only_loss_degraded() {
        let option = json!({"id": "s1|a.bat", "name": "a.bat", "bundle": ""});
        let outcome = json!({
            "status": "ok",
            "error": "",
            "target_results": [
                {"name": "A", "host": "a.example", "type": "url", "status": "ok", "latency_ms": 12.0},
                {"name": "B", "host": "b.example", "type": "url", "status": "failed", "latency_ms": null}
            ],
            "engine_warnings": [
                "Windows-only argument dropped for nfqws2: --wf-tcp-empty=1"
            ]
        });
        let domains = vec!["a.example".to_string(), "b.example".to_string()];
        let (scan, row) =
            Supervisor::smart_scan_from_outcome(&option, &outcome, &domains, 0);
        assert_eq!(scan.status, "degraded");
        assert_eq!(row["status"], "degraded");
        assert_eq!(row["degraded"], json!(true));
        assert_eq!(
            row["warnings"][0],
            json!("Windows-only argument dropped for nfqws2: --wf-tcp-empty=1")
        );
    }
}
