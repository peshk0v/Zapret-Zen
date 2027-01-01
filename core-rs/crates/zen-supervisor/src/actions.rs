//! Action registry.
//!
//! Actions are addressed by the exact strings the Python UI sends today. A
//! missing action returns an empty payload, matching `backend_worker._run_action`.

use std::collections::HashMap;

use serde_json::{Value, json};

use crate::diagnostics::DiagnosticEvent;
use crate::protocol::{ActionError, ActionReply, ActionRequest, action_error_source};
use crate::supervisor::Supervisor;

pub const LIST_ACTIONS: &str = "list_actions";

pub type ProgressSink<'a> = &'a mut dyn FnMut(Value);
pub type Handler = fn(&mut Supervisor, Value, ProgressSink<'_>) -> Result<Value, ActionError>;
pub struct Registry {
    handlers: HashMap<&'static str, Handler>,
}

/// `_reconfigure_zapret`: stop the engine, run the edit, rebuild the runtime and
/// restart when it was running. Errors leave the engine stopped, like Python.
fn reconfigure<T>(
    supervisor: &mut Supervisor,
    edit: impl FnOnce(&mut Supervisor) -> Result<T, ActionError>,
) -> Result<T, ActionError> {
    let was_running = supervisor.state(zen_core::components::ZAPRET).is_running();
    if was_running {
        let _ = supervisor.stop(zen_core::components::ZAPRET);
    }
    let value = edit(supervisor)?;
    supervisor.rebuild_runtime()?;
    if was_running {
        supervisor.start(zen_core::components::ZAPRET)?;
    }
    Ok(value)
}

fn staging_supported(supervisor: &Supervisor) -> bool {
    supervisor
        .app_update_context()
        .get("supports_silent_staging")
        .is_some_and(zen_core::jsonio::python_truthy)
}

#[cfg(target_os = "linux")]
fn running_as_root() -> bool {
    zen_platform::linux::privileges::current().is_root()
}

#[cfg(not(target_os = "linux"))]
fn running_as_root() -> bool {
    false
}

fn snapshot_with_mods(supervisor: &Supervisor) -> Value {
    let mut snapshot = supervisor.snapshot();
    if let Some(mods) = supervisor.mods_payload().as_object() {
        for (key, value) in mods {
            snapshot[key.as_str()] = value.clone();
        }
    }
    snapshot
}

impl Default for Registry {
    fn default() -> Self {
        Self::new()
    }
}

impl Registry {
    pub fn new() -> Self {
        let mut handlers: HashMap<&'static str, Handler> = HashMap::new();
        handlers.insert("ping", |_, _, _| Ok(json!({"pong": true})));
        handlers.insert("core_version", |_, _, _| {
            Ok(json!({
                "version": zen_core::CORE_VERSION,
                "protocol": crate::PROTOCOL_VERSION,
            }))
        });
        handlers.insert("load_startup_snapshot", |supervisor, _, _| {
            supervisor.sync_telegram_component()?;
            let options = supervisor.general_options_payload();
            if supervisor
                .settings
                .get()
                .selected_zapret_general
                .trim()
                .is_empty()
            {
                if let Some(first) = options.first().and_then(|option| option.get("id")) {
                    let selected = first.as_str().unwrap_or_default().to_string();
                    supervisor
                        .settings
                        .update(|settings| settings.selected_zapret_general = selected)?;
                }
            }
            let mut snapshot = supervisor.snapshot();
            if let Some(mods) = supervisor.mods_payload().as_object() {
                for (key, value) in mods {
                    snapshot[key.as_str()] = value.clone();
                }
            }
            snapshot["general_options"] = json!(options);
            Ok(snapshot)
        });
        handlers.insert("load_components_payload", |supervisor, _, _| {
            supervisor.sync_telegram_component()?;
            let options = supervisor.general_options_payload();
            if supervisor
                .settings
                .get()
                .selected_zapret_general
                .trim()
                .is_empty()
            {
                if let Some(first) = options.first().and_then(|option| option.get("id")) {
                    let selected = first.as_str().unwrap_or_default().to_string();
                    supervisor
                        .settings
                        .update(|settings| settings.selected_zapret_general = selected)?;
                }
            }
            let mut snapshot = supervisor.snapshot();
            snapshot["general_options"] = json!(options);
            Ok(snapshot)
        });
        handlers.insert("load_mods_payload", |supervisor, _, _| {
            Ok(supervisor.mods_payload())
        });
        handlers.insert("select_general", |supervisor, payload, _| {
            let selected = payload
                .get("selected")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            if selected.is_empty() {
                return Ok(json!({}));
            }
            let was_running = supervisor.state(zen_core::components::ZAPRET).is_running();
            if was_running {
                supervisor.stop(zen_core::components::ZAPRET)?;
            }
            supervisor
                .settings
                .update(|settings| settings.selected_zapret_general = selected.clone())?;
            let restarted = if was_running {
                supervisor.start(zen_core::components::ZAPRET)?.is_running()
            } else {
                false
            };
            let mut snapshot = supervisor.snapshot();
            snapshot["selected"] = json!(selected);
            snapshot["zapret_restarted"] = json!(restarted);
            Ok(snapshot)
        });
        handlers.insert("toggle_component_autostart", |supervisor, payload, _| {
            let id = component_id(&payload)?;
            let currently = supervisor
                .settings
                .get()
                .autostart_component_ids
                .iter()
                .any(|item| item == &id);
            let mut ids = supervisor.settings.get().autostart_component_ids.clone();
            if currently {
                ids.retain(|item| item != &id);
            } else {
                ids.push(id.clone());
                ids.sort();
            }
            supervisor
                .settings
                .update(|settings| settings.autostart_component_ids = ids)?;
            let component = supervisor
                .components()
                .into_iter()
                .find(|component| component.id == id);
            let mut snapshot = supervisor.snapshot();
            snapshot["component"] = component
                .as_ref()
                .and_then(|component| serde_json::to_value(component).ok())
                .unwrap_or(Value::Null);
            Ok(snapshot)
        });
        handlers.insert("add_collection_values", |supervisor, payload, _| {
            let collection_id = payload
                .get("collection_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let raw = payload.get("raw").and_then(Value::as_str).unwrap_or("");
            let was_running = supervisor.state(zen_core::components::ZAPRET).is_running();
            if was_running {
                supervisor.stop(zen_core::components::ZAPRET)?;
            }
            let values = supervisor
                .collections()
                .add_collection_values(&collection_id, raw)
                .map_err(|error| ActionError::new(error.to_string()))?;
            if was_running {
                supervisor.start(zen_core::components::ZAPRET)?;
            }
            let mut snapshot = supervisor.snapshot();
            snapshot["files_payload"] = json!({
                "mode_index": 1,
                "collection_id": collection_id,
                "collection_values": values,
            });
            Ok(snapshot)
        });
        handlers.insert("remove_collection_value", |supervisor, payload, _| {
            let collection_id = payload
                .get("collection_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let value = payload.get("value").and_then(Value::as_str).unwrap_or("");
            let was_running = supervisor.state(zen_core::components::ZAPRET).is_running();
            if was_running {
                supervisor.stop(zen_core::components::ZAPRET)?;
            }
            let values = supervisor
                .collections()
                .remove_collection_value(&collection_id, value)
                .map_err(|error| ActionError::new(error.to_string()))?;
            if was_running {
                supervisor.start(zen_core::components::ZAPRET)?;
            }
            let mut snapshot = supervisor.snapshot();
            snapshot["files_payload"] = json!({
                "mode_index": 1,
                "collection_id": collection_id,
                "collection_values": values,
            });
            Ok(snapshot)
        });
        handlers.insert("reset_user_overrides", |supervisor, payload, _| {
            let collection_id = payload
                .get("collection_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let was_running = supervisor.state(zen_core::components::ZAPRET).is_running();
            if was_running {
                supervisor.stop(zen_core::components::ZAPRET)?;
            }
            let collections = supervisor.collections();
            collections
                .reset_user_overrides()
                .map_err(|error| ActionError::new(error.to_string()))?;
            let values = if collection_id.is_empty() {
                Vec::new()
            } else {
                collections
                    .read_collection(&collection_id)
                    .map_err(|error| ActionError::new(error.to_string()))?
            };
            if was_running {
                supervisor.start(zen_core::components::ZAPRET)?;
            }
            let mut snapshot = supervisor.snapshot();
            snapshot["files_payload"] = json!({
                "mode_index": 1,
                "collection_id": collection_id,
                "collection_values": values,
            });
            Ok(snapshot)
        });
        handlers.insert("rebuild_merge_runtime", |supervisor, _, _| {
            let was_running = supervisor.state(zen_core::components::ZAPRET).is_running();
            if was_running {
                supervisor.stop(zen_core::components::ZAPRET)?;
            }
            supervisor.rebuild_merge()?;
            supervisor.rebuild_runtime()?;
            if was_running {
                supervisor.start(zen_core::components::ZAPRET)?;
            }
            let mut snapshot = supervisor.snapshot();
            if let Some(mods) = supervisor.mods_payload().as_object() {
                for (key, value) in mods {
                    snapshot[key.as_str()] = value.clone();
                }
            }
            Ok(snapshot)
        });
        handlers.insert("open_telegram_proxy", |supervisor, _, _| {
            supervisor.open_telegram_proxy()
        });
        handlers.insert("run_self_check", |supervisor, _, _| {
            Ok(json!({"results": supervisor.run_self_check()}))
        });
        handlers.insert("read_file_text", |supervisor, payload, _| {
            let path = payload
                .get("path")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            let target = std::path::PathBuf::from(path)
                .canonicalize()
                .map_err(|error| ActionError::new(format!("cannot read file: {error}")))?;
            let allowed = [
                &supervisor.paths.configs_dir,
                &supervisor.paths.default_packs_dir,
                &supervisor.paths.mods_dir,
                &supervisor.paths.runtime_dir,
                &supervisor.paths.merged_runtime_dir,
                &supervisor.paths.data_dir,
            ]
            .iter()
            .any(|root| {
                root.canonicalize()
                    .map(|root| target.starts_with(root))
                    .unwrap_or(false)
            });
            if !allowed {
                return Err(ActionError::new(format!(
                    "Path is outside allowed roots: {}",
                    target.display()
                )));
            }
            let content = std::fs::read(&target)
                .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
                .map_err(|error| ActionError::new(format!("cannot read file: {error}")))?;
            Ok(json!({"path": path, "content": content}))
        });
        handlers.insert("write_file_text", |supervisor, payload, _| {
            let path = payload
                .get("path")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            let content = payload.get("content").and_then(Value::as_str).unwrap_or("");
            if !path.is_empty() {
                let target = std::path::PathBuf::from(path);
                let parent = target
                    .parent()
                    .ok_or_else(|| ActionError::new("path has no parent directory"))?;
                let parent = parent
                    .canonicalize()
                    .map_err(|error| ActionError::new(format!("path is not writable: {error}")))?;
                let name = target
                    .file_name()
                    .ok_or_else(|| ActionError::new("path has no file name"))?;
                let resolved = parent.join(name);
                let allowed = [
                    &supervisor.paths.configs_dir,
                    &supervisor.paths.default_packs_dir,
                    &supervisor.paths.mods_dir,
                    &supervisor.paths.runtime_dir,
                    &supervisor.paths.merged_runtime_dir,
                    &supervisor.paths.data_dir,
                ]
                .iter()
                .any(|root| {
                    root.canonicalize()
                        .map(|root| resolved.starts_with(root))
                        .unwrap_or(false)
                });
                if !allowed {
                    return Err(ActionError::new(format!(
                        "Path is outside allowed roots: {}",
                        resolved.display()
                    )));
                }
                let was_running = supervisor.state(zen_core::components::ZAPRET).is_running();
                if was_running {
                    supervisor.stop(zen_core::components::ZAPRET)?;
                }
                std::fs::write(&resolved, content)
                    .map_err(|error| ActionError::new(format!("cannot write file: {error}")))?;
                if was_running {
                    supervisor.start(zen_core::components::ZAPRET)?;
                }
            }
            let mut snapshot = supervisor.snapshot();
            snapshot["path"] = json!(path);
            Ok(snapshot)
        });
        handlers.insert("apply_system_hosts", |supervisor, payload, _| {
            let action = payload
                .get("action")
                .and_then(Value::as_str)
                .unwrap_or("apply");
            let entries = if action == "revert" {
                Vec::new()
            } else {
                supervisor.collect_mod_hosts_entries()
            };
            let current = supervisor.platform.read_hosts().unwrap_or_default();
            let updated = zen_core::hosts::apply_managed_block(&current, &entries);
            match supervisor.platform.write_hosts(&updated) {
                Ok(()) => Ok(json!({"ok": true, "message": ""})),
                Err(error) => Ok(json!({"ok": false, "message": error.to_string()})),
            }
        });
        handlers.insert("load_system_hosts", |supervisor, _, _| {
            let content = supervisor.platform.read_hosts().unwrap_or_default();
            Ok(json!({
                "content": content,
                "mod_entries": supervisor.collect_mod_hosts_entries(),
            }))
        });
        handlers.insert("set_favorite_generals", |supervisor, payload, _| {
            let favorites: Vec<String> = payload
                .get("favorites")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .filter_map(Value::as_str)
                        .map(str::trim)
                        .filter(|item| !item.is_empty())
                        .map(str::to_string)
                        .collect()
                })
                .unwrap_or_default();
            supervisor
                .settings
                .update(|settings| settings.favorite_zapret_generals = favorites)?;
            Ok(supervisor.snapshot())
        });
        handlers.insert("set_general_autotest_done", |supervisor, payload, _| {
            let done = payload.get("done").and_then(Value::as_bool).unwrap_or(true);
            supervisor
                .settings
                .update(|settings| settings.general_autotest_done = done)?;
            Ok(supervisor.snapshot())
        });
        handlers.insert("restart_zapret_if_running", |supervisor, _, _| {
            let restarted = supervisor.restart_zapret_if_running()?;
            let mut snapshot = supervisor.snapshot();
            snapshot["zapret_restarted"] = json!(restarted);
            Ok(snapshot)
        });
        handlers.insert("apply_settings", |supervisor, payload, _| {
            supervisor.apply_settings(&payload)
        });
        handlers.insert("set_youtube_ws_mode", |supervisor, payload, _| {
            let requested = payload
                .get("mode")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_ascii_lowercase();
            if !zen_core::settings::YOUTUBE_WS_MODES.contains(&requested.as_str()) {
                return Ok(json!({
                    "status": "error",
                    "error": format!("Unsupported youtube ws mode: {requested:?}"),
                    "allowed_modes": zen_core::settings::YOUTUBE_WS_MODES,
                }));
            }
            let current = supervisor.settings.get().youtube_ws_mode.clone();
            let was_running = supervisor.state(zen_core::components::ZAPRET).is_running();
            let restarted = if requested == current {
                false
            } else {
                if was_running {
                    supervisor.stop(zen_core::components::ZAPRET)?;
                }
                supervisor
                    .settings
                    .update(|settings| settings.youtube_ws_mode = requested.clone())?;
                supervisor.apply_youtube_ws_mode();
                if was_running {
                    supervisor.start(zen_core::components::ZAPRET)?.is_running()
                } else {
                    false
                }
            };
            let mode = supervisor.apply_youtube_ws_mode();
            let mut snapshot = supervisor.snapshot();
            snapshot["status"] = json!("ok");
            snapshot["youtube_ws_mode"] = json!(mode);
            snapshot["zapret_restarted"] = json!(restarted);
            Ok(snapshot)
        });
        handlers.insert("toggle_master_runtime", |supervisor, _, progress| {
            supervisor.sync_telegram_component()?;
            let components = supervisor.components();
            let active: Vec<String> = components
                .iter()
                .filter(|component| {
                    component.enabled && component.id != zen_core::components::DNS_MANAGER
                })
                .map(|component| component.id.clone())
                .collect();
            let running: Vec<String> = supervisor
                .states()
                .into_iter()
                .filter(|state| {
                    state.is_running() && state.component_id != zen_core::components::DNS_MANAGER
                })
                .map(|state| state.component_id)
                .collect();
            let mode = if !running.is_empty() {
                for component_id in &running {
                    progress(json!({
                        "action": "toggle_master_runtime",
                        "status": format!("stop_{component_id}"),
                    }));
                    supervisor.stop(component_id)?;
                }
                "disconnect"
            } else {
                for component_id in &active {
                    progress(json!({
                        "action": "toggle_master_runtime",
                        "status": format!("start_{component_id}"),
                    }));
                    supervisor.start(component_id)?;
                }
                "connect"
            };
            progress(json!({"action": "toggle_master_runtime", "mode": mode}));
            let mut snapshot = supervisor.snapshot();
            snapshot["mode"] = json!(mode);
            Ok(snapshot)
        });
        handlers.insert("start_enabled_components", |supervisor, payload, _| {
            supervisor.sync_telegram_component()?;
            let autostart_only = payload
                .get("autostart_only")
                .and_then(Value::as_bool)
                .unwrap_or(false);
            for component in supervisor.components() {
                if component.id == zen_core::components::DNS_MANAGER || !component.enabled {
                    continue;
                }
                if autostart_only && !component.autostart {
                    continue;
                }
                if supervisor.state(&component.id).is_running() {
                    continue;
                }
                #[cfg(target_os = "linux")]
                if autostart_only
                    && component.id == zen_core::components::ZAPRET
                    && !crate::privileged::can_start_passwordless()
                {
                    // Never trigger a polkit password prompt during login.
                    // The engine can be started manually (which installs the
                    // helper once); later logins start it passwordlessly.
                    continue;
                }
                if let Err(error) = supervisor.start(&component.id) {
                    if !autostart_only {
                        return Err(error);
                    }
                }
            }
            Ok(supervisor.snapshot())
        });
        handlers.insert("start_component", |supervisor, payload, progress| {
            let component_id = component_id(&payload)?;
            if component_id == zen_core::components::ZAPRET
                && supervisor.state(&component_id).is_running()
            {
                progress(json!({"zapret_restart": true}));
            }
            let state = supervisor.start(&component_id)?;
            let mut snapshot = supervisor.snapshot();
            snapshot["state"] =
                serde_json::to_value(state).map_err(|error| ActionError::new(error.to_string()))?;
            Ok(snapshot)
        });
        handlers.insert("stop_component", |supervisor, payload, _| {
            let component_id = component_id(&payload)?;
            let state = supervisor.stop(&component_id)?;
            let mut snapshot = supervisor.snapshot();
            snapshot["state"] =
                serde_json::to_value(state).map_err(|error| ActionError::new(error.to_string()))?;
            Ok(snapshot)
        });
        handlers.insert("apply_youtube_ws_mode", |supervisor, payload, _| {
            let requested = payload
                .get("mode")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_ascii_lowercase();
            if !requested.is_empty() {
                if !zen_core::settings::YOUTUBE_WS_MODES.contains(&requested.as_str()) {
                    return Err(ActionError::new(format!(
                        "Unsupported youtube ws mode: {requested}"
                    )));
                }
                if supervisor.settings.get().youtube_ws_mode != requested {
                    supervisor
                        .settings
                        .update(|settings| settings.youtube_ws_mode = requested.clone())?;
                }
            }
            let mode = supervisor.apply_youtube_ws_mode();
            let mut snapshot = supervisor.snapshot();
            snapshot["status"] = json!("ok");
            snapshot["youtube_ws_mode"] = json!(mode);
            snapshot["zapret_restarted"] = json!(false);
            Ok(snapshot)
        });
        handlers.insert("ensure_quic_firewall_state", |supervisor, _, _| {
            let blocked = supervisor.settings.get().zapret_block_quic;
            let applied = supervisor.set_quic_blocked(blocked);
            let mut snapshot = supervisor.snapshot();
            snapshot["blocked"] = json!(blocked);
            snapshot["applied"] = json!(applied);
            Ok(snapshot)
        });
        handlers.insert(
            "run_general_diagnostic_single",
            |supervisor, payload, progress| {
                let general_id = payload
                    .get("general_id")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim()
                    .to_string();
                let ipset_mode = payload
                    .get("ipset_mode")
                    .and_then(Value::as_str)
                    .unwrap_or("loaded")
                    .trim()
                    .to_string();
                let game_mode = payload
                    .get("game_mode")
                    .and_then(Value::as_str)
                    .unwrap_or("tcpudp")
                    .trim()
                    .to_string();
                let cancel_path = payload
                    .get("cancel_path")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let stop =
                    || !cancel_path.is_empty() && std::path::Path::new(&cancel_path).exists();
                let mut events = |event: DiagnosticEvent| {
                    if let DiagnosticEvent::Progress {
                        current,
                        total,
                        name,
                    } = event
                    {
                        progress(json!({"current": current, "total": total, "name": name}));
                    }
                };
                supervisor.run_general_diagnostic_single(
                    &general_id,
                    &ipset_mode,
                    &game_mode,
                    Some(&stop),
                    Some(&mut events),
                )
            },
        );
        handlers.insert(
            "run_general_diagnostic_batch",
            |supervisor, payload, progress| {
                let batch = payload
                    .get("batch")
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default();
                let targets = payload.get("targets").and_then(Value::as_array).cloned();
                let cancel_path = payload
                    .get("cancel_path")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let stop =
                    || !cancel_path.is_empty() && std::path::Path::new(&cancel_path).exists();
                let mut events = |event: DiagnosticEvent| match event {
                    DiagnosticEvent::Progress {
                        current,
                        total,
                        name,
                    } => progress(json!({
                        "kind": "progress",
                        "current": current,
                        "total": total,
                        "name": name,
                    })),
                    DiagnosticEvent::GeneralResult(result) => progress(json!({
                        "kind": "general_result",
                        "result": result,
                    })),
                    DiagnosticEvent::ScanResult(result) => progress(json!({
                        "kind": "scan_result",
                        "result": result,
                    })),
                    DiagnosticEvent::StageProgress {
                        stage,
                        current,
                        total,
                        name,
                    } => progress(json!({
                        "stage": stage,
                        "current": current,
                        "total": total,
                        "name": name,
                    })),
                };
                supervisor.run_general_diagnostic_batch(
                    &batch,
                    targets.as_deref(),
                    Some(&stop),
                    Some(&mut events),
                )
            },
        );
        handlers.insert(
            "run_general_diagnostics",
            |supervisor, payload, progress| {
                let cancel_path = payload
                    .get("cancel_path")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let stop =
                    || !cancel_path.is_empty() && std::path::Path::new(&cancel_path).exists();
                let mut events = |event: DiagnosticEvent| {
                    if let DiagnosticEvent::Progress {
                        current,
                        total,
                        name,
                    } = event
                    {
                        progress(json!({"current": current, "total": total, "name": name}));
                    }
                };
                supervisor.run_general_diagnostics(Some(&stop), Some(&mut events))
            },
        );
        handlers.insert(
            "run_settings_diagnostics",
            |supervisor, payload, progress| {
                let cancel_path = payload
                    .get("cancel_path")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let stop =
                    || !cancel_path.is_empty() && std::path::Path::new(&cancel_path).exists();
                let mut events = |event: DiagnosticEvent| {
                    if let DiagnosticEvent::Progress {
                        current,
                        total,
                        name,
                    } = event
                    {
                        progress(json!({"current": current, "total": total, "name": name}));
                    }
                };
                supervisor.run_settings_diagnostics(Some(&stop), Some(&mut events))
            },
        );
        handlers.insert("run_smart_autoselect", |supervisor, payload, progress| {
            let ipset_mode = payload
                .get("ipset_mode")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|value| !value.is_empty())
                .map(str::to_string);
            let game_mode = payload
                .get("game_mode")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|value| !value.is_empty())
                .map(str::to_string);
            let cancel_path = payload
                .get("cancel_path")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let stop = || !cancel_path.is_empty() && std::path::Path::new(&cancel_path).exists();
            let mut events = |event: DiagnosticEvent| match event {
                DiagnosticEvent::Progress {
                    current,
                    total,
                    name,
                } => progress(json!({
                    "kind": "progress",
                    "current": current,
                    "total": total,
                    "name": name,
                })),
                DiagnosticEvent::ScanResult(result) => progress(json!({
                    "kind": "scan_result",
                    "result": result,
                })),
                DiagnosticEvent::GeneralResult(result) => progress(json!({
                    "kind": "general_result",
                    "result": result,
                })),
                DiagnosticEvent::StageProgress {
                    stage,
                    current,
                    total,
                    name,
                } => progress(json!({
                    "stage": stage,
                    "current": current,
                    "total": total,
                    "name": name,
                })),
            };
            supervisor.run_smart_autoselect(
                ipset_mode.as_deref(),
                game_mode.as_deref(),
                Some(&stop),
                Some(&mut events),
            )
        });
        handlers.insert("check_mod_updates", |supervisor, _, _| {
            Ok(json!({"mods": supervisor.check_mod_updates()}))
        });
        handlers.insert("silent_update_mods", |supervisor, _, _| {
            let mods = supervisor.silent_update_mods();
            let mut result = snapshot_with_mods(supervisor);
            result["mods"] = json!(mods);
            Ok(result)
        });
        handlers.insert("refresh_blocked_lists", |supervisor, payload, _| {
            let force = payload
                .get("force")
                .and_then(Value::as_bool)
                .unwrap_or(false);
            supervisor.refresh_blocked_lists(force)
        });
        handlers.insert("set_selected_services", |supervisor, payload, _| {
            let service_ids: Vec<String> = payload
                .get("service_ids")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .filter_map(Value::as_str)
                        .map(str::trim)
                        .filter(|id| !id.is_empty())
                        .map(str::to_string)
                        .collect()
                })
                .unwrap_or_default();
            let client_revision = payload
                .get("client_revision")
                .and_then(Value::as_i64)
                .unwrap_or(0);
            let selected = supervisor.set_selected_services(&service_ids)?;
            let mut result = snapshot_with_mods(supervisor);
            result["selected_service_ids"] = selected["selected_service_ids"].clone();
            result["zapret_restarted"] = selected["zapret_restarted"].clone();
            result["client_revision"] = json!(client_revision);
            result["general_options"] = json!(supervisor.general_options_payload());
            Ok(result)
        });
        handlers.insert("toggle_component_enabled", |supervisor, payload, _| {
            let component_id = payload
                .get("component_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            if component_id.is_empty() {
                return Ok(Value::Object(Default::default()));
            }
            let component = supervisor.toggle_component_enabled(&component_id)?;
            let mut result = supervisor.snapshot();
            result["component"] = component;
            Ok(result)
        });
        handlers.insert("prepare_general_autotest_runtime", |supervisor, _, _| {
            let restore = supervisor.prepare_general_autotest_runtime()?;
            let mut result = supervisor.snapshot();
            result["restore_runtime"] = restore;
            Ok(result)
        });
        handlers.insert(
            "restore_general_autotest_runtime",
            |supervisor, payload, _| {
                let restore = payload
                    .get("restore_runtime")
                    .cloned()
                    .unwrap_or(Value::Null);
                let restored = supervisor.restore_general_autotest_runtime(&restore)?;
                let mut result = supervisor.snapshot();
                result["runtime_restored"] = json!(restored);
                Ok(result)
            },
        );
        handlers.insert("export_mod", |supervisor, payload, _| {
            let mod_id = payload
                .get("mod_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let target = payload
                .get("target_path")
                .and_then(Value::as_str)
                .unwrap_or("");
            let path = supervisor.export_mod(&mod_id, target)?;
            Ok(json!({"mod_id": mod_id, "archive_path": path.to_string_lossy()}))
        });
        handlers.insert("install_mod", |supervisor, payload, _| {
            let mod_id = payload
                .get("mod_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            if !mod_id.is_empty() {
                reconfigure(supervisor, |supervisor| supervisor.install_mod(&mod_id))?;
            }
            let mut result = snapshot_with_mods(supervisor);
            result["mod_id"] = json!(mod_id);
            Ok(result)
        });
        handlers.insert("import_mod_from_paths", |supervisor, payload, _| {
            let paths: Vec<String> = payload
                .get("paths")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .filter_map(Value::as_str)
                        .map(str::trim)
                        .filter(|path| !path.is_empty())
                        .map(str::to_string)
                        .collect()
                })
                .unwrap_or_default();
            let previous = payload
                .get("previous_selected_general")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let entry = reconfigure(supervisor, |supervisor| {
                supervisor.import_mod_from_paths(&paths)
            })?;
            if !previous.is_empty() {
                supervisor.settings.update(|settings| {
                    settings.selected_zapret_general = previous.clone();
                })?;
            }
            let mut result = snapshot_with_mods(supervisor);
            result["paths"] = json!(paths);
            result["mod_id"] = entry.get("id").cloned().unwrap_or(Value::Null);
            result["general_options"] = json!(supervisor.general_options_payload());
            Ok(result)
        });
        handlers.insert("import_mod_from_path", |supervisor, payload, _| {
            let path = payload
                .get("path")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let previous = payload
                .get("previous_selected_general")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let entry = reconfigure(supervisor, |supervisor| {
                supervisor.import_mod_from_paths(std::slice::from_ref(&path))
            })?;
            if !previous.is_empty() {
                supervisor.settings.update(|settings| {
                    settings.selected_zapret_general = previous.clone();
                })?;
            }
            let mut result = snapshot_with_mods(supervisor);
            result["path"] = json!(path);
            result["mod_id"] = entry.get("id").cloned().unwrap_or(Value::Null);
            result["general_options"] = json!(supervisor.general_options_payload());
            Ok(result)
        });
        handlers.insert("import_mod_from_github", |supervisor, payload, _| {
            let repo_url = payload
                .get("repo_url")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let previous = payload
                .get("previous_selected_general")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let entry = reconfigure(supervisor, |supervisor| {
                supervisor.import_mod_from_github(&repo_url)
            })?;
            if !previous.is_empty() {
                supervisor.settings.update(|settings| {
                    settings.selected_zapret_general = previous.clone();
                })?;
            }
            let mut result = snapshot_with_mods(supervisor);
            result["repo_url"] = json!(repo_url);
            result["mod_id"] = entry.get("id").cloned().unwrap_or(Value::Null);
            result["general_options"] = json!(supervisor.general_options_payload());
            Ok(result)
        });
        handlers.insert("create_mod", |supervisor, payload, _| {
            let entry = supervisor.create_mod(
                payload.get("name").and_then(Value::as_str).unwrap_or(""),
                payload
                    .get("description")
                    .and_then(Value::as_str)
                    .unwrap_or(""),
                payload.get("author").and_then(Value::as_str).unwrap_or(""),
            )?;
            let mut result = snapshot_with_mods(supervisor);
            result["mod_id"] = entry.get("id").cloned().unwrap_or(Value::Null);
            Ok(result)
        });
        handlers.insert("update_mod_metadata", |supervisor, payload, _| {
            let mod_id = payload
                .get("mod_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            supervisor.update_mod_metadata(
                &mod_id,
                payload.get("name").and_then(Value::as_str).unwrap_or(""),
                payload
                    .get("description")
                    .and_then(Value::as_str)
                    .unwrap_or(""),
                payload.get("author").and_then(Value::as_str).unwrap_or(""),
                payload.get("version").and_then(Value::as_str).unwrap_or(""),
            )?;
            let mut result = snapshot_with_mods(supervisor);
            result["mod_id"] = json!(mod_id);
            result["files"] = json!(supervisor.list_mod_files(&mod_id)?);
            Ok(result)
        });
        handlers.insert("load_mod_editor", |supervisor, payload, _| {
            let mod_id = payload
                .get("mod_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            supervisor.load_mod_editor(&mod_id)
        });
        handlers.insert("read_mod_file", |supervisor, payload, _| {
            let mod_id = payload
                .get("mod_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let path = payload.get("path").and_then(Value::as_str).unwrap_or("");
            supervisor.read_mod_file(&mod_id, path)
        });
        handlers.insert("write_mod_file", |supervisor, payload, _| {
            let mod_id = payload
                .get("mod_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let path = payload.get("path").and_then(Value::as_str).unwrap_or("");
            let content = payload.get("content").and_then(Value::as_str).unwrap_or("");
            let edited = reconfigure(supervisor, |supervisor| {
                supervisor.write_mod_file(&mod_id, path, content)
            })?;
            let mut result = snapshot_with_mods(supervisor);
            result["mod_id"] = edited["mod_id"].clone();
            result["path"] = edited["path"].clone();
            result["files"] = edited["files"].clone();
            result["general_options"] = json!(supervisor.general_options_payload());
            Ok(result)
        });
        handlers.insert("delete_mod_file", |supervisor, payload, _| {
            let mod_id = payload
                .get("mod_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let path = payload.get("path").and_then(Value::as_str).unwrap_or("");
            let deleted = reconfigure(supervisor, |supervisor| {
                supervisor.delete_mod_file(&mod_id, path)
            })?;
            let mut result = snapshot_with_mods(supervisor);
            result["mod_id"] = deleted["mod_id"].clone();
            result["files"] = deleted["files"].clone();
            result["general_options"] = json!(supervisor.general_options_payload());
            Ok(result)
        });
        handlers.insert("move_mod", |supervisor, payload, _| {
            let mod_id = payload
                .get("mod_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let direction = payload
                .get("direction")
                .and_then(Value::as_i64)
                .unwrap_or(0) as i32;
            if !mod_id.is_empty() && direction != 0 {
                reconfigure(supervisor, |supervisor| {
                    supervisor.move_mod(&mod_id, direction)
                })?;
            }
            Ok(snapshot_with_mods(supervisor))
        });
        handlers.insert("set_mod_emoji", |supervisor, payload, _| {
            let mod_id = payload
                .get("mod_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let emoji = payload
                .get("emoji")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            if !mod_id.is_empty() && !emoji.is_empty() {
                supervisor.set_mod_emoji(&mod_id, &emoji)?;
            }
            Ok(snapshot_with_mods(supervisor))
        });
        handlers.insert("remove_mod", |supervisor, payload, _| {
            let mod_id = payload
                .get("mod_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            if !mod_id.is_empty() {
                reconfigure(supervisor, |supervisor| supervisor.remove_mod(&mod_id))?;
            }
            let mut result = snapshot_with_mods(supervisor);
            result["mod_id"] = json!(mod_id);
            Ok(result)
        });
        handlers.insert("toggle_mod", |supervisor, payload, _| {
            let mod_id = payload
                .get("mod_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            if mod_id.is_empty() {
                return Ok(Value::Object(Default::default()));
            }
            // Python logs a failed toggle and still returns the snapshot.
            let _ = reconfigure(supervisor, |supervisor| supervisor.toggle_mod(&mod_id));
            let mut result = snapshot_with_mods(supervisor);
            result["mod_id"] = json!(mod_id);
            Ok(result)
        });
        handlers.insert("update_mod_config", |supervisor, payload, _| {
            let mod_id = payload
                .get("mod_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            if mod_id.is_empty() {
                return Ok(Value::Object(Default::default()));
            }
            let domains = payload
                .get("domains")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .filter_map(Value::as_str)
                        .map(str::to_string)
                        .collect::<Vec<String>>()
                });
            let settings = payload.get("settings").and_then(Value::as_object).cloned();
            let updated = reconfigure(supervisor, |supervisor| {
                supervisor.update_mod_config(&mod_id, domains, settings.as_ref())
            })?;
            let mut result = snapshot_with_mods(supervisor);
            result["mod_id"] = json!(mod_id);
            result["mod_config"] = updated;
            Ok(result)
        });
        handlers.insert("load_files_payload", |supervisor, payload, _| {
            let mode_index = payload
                .get("mode_index")
                .and_then(Value::as_i64)
                .unwrap_or(0);
            let collection_id = payload
                .get("collection_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let file_filter = payload
                .get("file_filter")
                .and_then(Value::as_str)
                .unwrap_or("all")
                .trim()
                .to_string();
            let files_payload =
                supervisor.files_payload(mode_index, &collection_id, &file_filter)?;
            Ok(json!({"files_payload": files_payload}))
        });
        handlers.insert("refresh_update_mirrors", |supervisor, _, _| {
            Ok(crate::app_update::refresh_update_mirrors(&supervisor.paths))
        });
        handlers.insert("app_update_context", |supervisor, _, _| {
            Ok(supervisor.app_update_context())
        });
        handlers.insert("check_app_update", |supervisor, payload, progress| {
            let current_version = payload
                .get("current_version")
                .map(zen_core::jsonio::python_str)
                .filter(|value| !value.trim().is_empty())
                .unwrap_or_else(|| zen_core::CORE_VERSION.to_string());
            let update_branch = payload
                .get("update_branch")
                .map(zen_core::jsonio::python_str)
                .unwrap_or_default();
            let force = payload
                .get("force")
                .is_some_and(zen_core::jsonio::python_truthy);
            let arch = zen_core::install::TargetArch::host_or_x86_64();
            let request = crate::app_update::CheckRequest {
                current_version: &current_version,
                update_branch: &update_branch,
                force,
                method: supervisor.host_install_method(),
                arch,
            };
            let mut emit = |stage: &str, detail: &str| {
                progress(json!({"stage": stage, "detail": detail}));
            };
            Ok(crate::app_update::check_app_update(
                &supervisor.paths,
                &request,
                &mut emit,
            ))
        });
        handlers.insert("run_tg_proxy_tuning", |supervisor, payload, progress| {
            let mode = payload
                .get("mode")
                .and_then(Value::as_str)
                .unwrap_or("full")
                .trim()
                .to_ascii_lowercase();
            let mut events = |event: DiagnosticEvent| {
                if let DiagnosticEvent::StageProgress {
                    stage,
                    current,
                    total,
                    name,
                } = event
                {
                    progress(json!({
                        "stage": stage,
                        "current": current,
                        "total": total,
                        "name": name,
                    }));
                }
            };
            let mut result = supervisor.run_tg_proxy_tuning(&mode, Some(&mut events))?;
            let snapshot = supervisor.snapshot();
            if let (Some(result), Some(snapshot)) = (result.as_object_mut(), snapshot.as_object()) {
                for (key, value) in snapshot {
                    result.insert(key.clone(), value.clone());
                }
            }
            Ok(result)
        });
        handlers.insert("set_tg_proxy_tuning_done", |supervisor, payload, _| {
            let done = payload
                .get("done")
                .is_some_and(zen_core::jsonio::python_truthy);
            supervisor
                .settings
                .update(|settings| settings.tg_proxy_tuning_done = done)?;
            Ok(supervisor.snapshot())
        });
        handlers.insert("prepare_app_update", |supervisor, payload, progress| {
            let release = payload.get("release").cloned().unwrap_or(payload);
            let method = supervisor.host_install_method();
            let arch = zen_core::install::TargetArch::host_or_x86_64();
            let mut emit = |stage: &str,
                            detail: &str,
                            fraction: Option<f64>,
                            received: u64,
                            total: u64|
             -> bool {
                progress(json!({
                    "stage": stage,
                    "detail": detail,
                    "fraction": fraction,
                    "received": received,
                    "total": total,
                }));
                true
            };
            crate::app_update::prepare_app_update(
                &supervisor.paths,
                &release,
                method,
                arch,
                &mut emit,
            )
            .map_err(ActionError::new)
        });
        handlers.insert("prepare_local_update", |supervisor, payload, _| {
            let path = payload
                .get("path")
                .map(zen_core::jsonio::python_str)
                .unwrap_or_default();
            let method = supervisor.host_install_method();
            crate::app_update::prepare_local_update(std::path::Path::new(&path), method)
                .map_err(ActionError::new)
        });
        handlers.insert("stage_prepared_update", |supervisor, payload, _| {
            if !staging_supported(supervisor) {
                return Err(ActionError::new(
                    "Background update staging is only supported for the Windows portable build and the AppImage.",
                ));
            }
            let prepared = payload
                .get("prepared")
                .cloned()
                .unwrap_or_else(|| payload.clone());
            crate::app_update::stage_prepared_update(&supervisor.paths, &prepared)
                .map_err(ActionError::new)
        });
        handlers.insert("staged_update_info", |supervisor, _, _| {
            if !staging_supported(supervisor) {
                crate::app_update::discard_staged_update(&supervisor.paths);
                return Ok(Value::Null);
            }
            Ok(crate::app_update::staged_update_info(&supervisor.paths).unwrap_or(Value::Null))
        });
        handlers.insert("consume_staged_update", |supervisor, _, _| {
            if !staging_supported(supervisor) {
                crate::app_update::discard_staged_update(&supervisor.paths);
                return Ok(Value::Null);
            }
            Ok(crate::app_update::consume_staged_update(&supervisor.paths).unwrap_or(Value::Null))
        });
        handlers.insert("discard_staged_update", |supervisor, _, _| {
            crate::app_update::discard_staged_update(&supervisor.paths);
            Ok(json!({}))
        });
        handlers.insert("launch_app_update", |supervisor, payload, _| {
            let prepared = payload
                .get("prepared")
                .cloned()
                .unwrap_or_else(|| payload.clone());
            let context = supervisor.app_update_context();
            let requires = context
                .get("requires_elevation")
                .is_some_and(zen_core::jsonio::python_truthy);
            let elevated = requires && !running_as_root();
            let parent_pid = payload
                .get("parent_pid")
                .and_then(Value::as_u64)
                .unwrap_or(0) as u32;
            let launch_exe = payload
                .get("launch_exe")
                .map(zen_core::jsonio::python_str)
                .filter(|value| !value.trim().is_empty())
                .or_else(|| {
                    context
                        .get("executable")
                        .map(zen_core::jsonio::python_str)
                        .filter(|value| !value.trim().is_empty())
                })
                .unwrap_or_default();
            crate::app_update::launch_app_update(
                &supervisor.paths,
                &prepared,
                parent_pid,
                std::path::Path::new(&launch_exe),
                elevated,
            )
            .map_err(ActionError::new)
        });
        handlers.insert("record_installed_build_stamp", |supervisor, payload, _| {
            let packaged = payload
                .get("packaged")
                .is_some_and(zen_core::jsonio::python_truthy);
            crate::app_update::record_installed_build_stamp(&supervisor.paths, packaged);
            Ok(json!({}))
        });
        handlers.insert("evaluate_startup_update_state", |supervisor, payload, _| {
            let packaged = payload
                .get("packaged")
                .is_some_and(zen_core::jsonio::python_truthy);
            let parent_pid = payload
                .get("parent_pid")
                .and_then(Value::as_u64)
                .unwrap_or(0) as u32;
            Ok(Value::String(
                crate::app_update::evaluate_startup_update_state(
                    &supervisor.paths,
                    packaged,
                    parent_pid,
                )
                .to_string(),
            ))
        });
        handlers.insert("confirm_launch_healthy", |supervisor, _, _| {
            crate::app_update::confirm_launch_healthy(&supervisor.paths);
            Ok(json!({}))
        });
        handlers.insert("start_manual_rollback", |supervisor, payload, _| {
            let backup_id = payload
                .get("backup_id")
                .map(zen_core::jsonio::python_str)
                .unwrap_or_default();
            let packaged = payload
                .get("packaged")
                .is_some_and(zen_core::jsonio::python_truthy);
            let parent_pid = payload
                .get("parent_pid")
                .and_then(Value::as_u64)
                .unwrap_or(0) as u32;
            Ok(json!(crate::app_update::start_manual_rollback(
                &supervisor.paths,
                &backup_id,
                packaged,
                parent_pid,
            )))
        });
        handlers.insert("create_update_backup", |supervisor, payload, _| {
            let packaged = payload
                .get("packaged")
                .is_some_and(zen_core::jsonio::python_truthy);
            let version_from = payload
                .get("version_from")
                .map(zen_core::jsonio::python_str)
                .unwrap_or_default();
            Ok(crate::update_backups::create_update_backup(
                &supervisor.paths,
                packaged,
                &version_from,
                crate::app_update::now_epoch(),
            )
            .unwrap_or(Value::Null))
        });
        handlers.insert("list_update_backups", |supervisor, _, _| {
            Ok(Value::Array(crate::update_backups::list_update_backups(
                &supervisor.paths,
            )))
        });
        handlers.insert("get_update_backup", |supervisor, payload, _| {
            let backup_id = payload
                .get("backup_id")
                .map(zen_core::jsonio::python_str)
                .unwrap_or_default();
            Ok(
                crate::update_backups::get_backup(&supervisor.paths, &backup_id)
                    .unwrap_or(Value::Null),
            )
        });
        handlers.insert("prune_update_backups", |supervisor, payload, _| {
            let keep = payload
                .get("keep_count")
                .and_then(Value::as_i64)
                .unwrap_or(1);
            Ok(json!({
                "removed": crate::update_backups::prune(&supervisor.paths, keep),
            }))
        });
        handlers.insert("estimate_update_backups_size", |supervisor, payload, _| {
            let keep = payload
                .get("keep_count")
                .and_then(Value::as_i64)
                .unwrap_or(1);
            Ok(json!(crate::update_backups::estimate_total_size(
                &supervisor.paths,
                keep
            )))
        });
        handlers.insert("restore_update_backup", |supervisor, payload, _| {
            let backup_id = payload
                .get("backup_id")
                .map(zen_core::jsonio::python_str)
                .unwrap_or_default();
            let packaged = payload
                .get("packaged")
                .is_some_and(zen_core::jsonio::python_truthy);
            Ok(json!(crate::update_backups::restore_update_backup(
                &supervisor.paths,
                packaged,
                &backup_id,
            )))
        });
        handlers.insert("network_status", |supervisor, _, _| {
            let mut payload = match supervisor.platform.network_status() {
                Ok(payload) => payload,
                Err(error) => json!({
                    "platform": supervisor.platform.name(),
                    "supported": false,
                    "error": error.to_string(),
                }),
            };
            if let Some(error) = supervisor.startup_network_error() {
                if let Some(object) = payload.as_object_mut() {
                    object.insert("startup_restore_error".to_string(), json!(error));
                }
            }
            Ok(payload)
        });
        handlers.insert("dns_snapshot", |supervisor, _, _| {
            supervisor
                .platform
                .dns_snapshot()
                .map_err(|error| ActionError::new(error.to_string()))
        });
        handlers.insert("dns_apply", |supervisor, payload, _| {
            let snapshot = network_snapshot_payload(&payload)?;
            let ipv4 = string_list_payload(&payload, "ipv4");
            let ipv6 = string_list_payload(&payload, "ipv6");
            supervisor
                .platform
                .dns_apply(&snapshot, &ipv4, &ipv6)
                .map_err(|error| ActionError::new(error.to_string()))?;
            Ok(json!({"ok": true}))
        });
        handlers.insert("dns_restore", |supervisor, payload, _| {
            let snapshot = network_snapshot_payload(&payload)?;
            supervisor
                .platform
                .dns_restore(&snapshot)
                .map_err(|error| ActionError::new(error.to_string()))?;
            Ok(json!({"ok": true}))
        });
        handlers.insert("dns_reset", |supervisor, _, _| {
            supervisor
                .platform
                .dns_reset()
                .map_err(|error| ActionError::new(error.to_string()))?;
            Ok(json!({"ok": true}))
        });
        handlers.insert("dns_flush_cache", |supervisor, _, _| {
            supervisor
                .platform
                .dns_flush_cache()
                .map_err(|error| ActionError::new(error.to_string()))?;
            Ok(json!({"ok": true}))
        });
        handlers.insert("restore_pending_network_state", |supervisor, _, _| {
            let restored = supervisor
                .platform
                .restore_pending_network_state()
                .map_err(|error| ActionError::new(error.to_string()))?;
            Ok(json!({"restored": restored}))
        });
        handlers.insert("cleanup_network_state", |supervisor, _, _| {
            supervisor
                .platform
                .cleanup_network_state()
                .map_err(|error| ActionError::new(error.to_string()))?;
            Ok(json!({"ok": true}))
        });
        handlers.insert("network_component_health", |supervisor, payload, _| {
            let name = component_name(&payload)?;
            supervisor
                .platform
                .network_component_health(&name)
                .map_err(|error| ActionError::new(error.to_string()))
        });
        handlers.insert("start_network_component", |supervisor, payload, _| {
            let name = component_name(&payload)?;
            supervisor
                .platform
                .start_network_component(&name)
                .map_err(|error| ActionError::new(error.to_string()))
        });
        handlers.insert("stop_network_component", |supervisor, payload, _| {
            let name = component_name(&payload)?;
            supervisor
                .platform
                .stop_network_component(&name)
                .map_err(|error| ActionError::new(error.to_string()))
        });
        handlers.insert("list_components", |supervisor, _, _| {
            Ok(json!({
                "components": supervisor.components(),
                "states": supervisor.states(),
            }))
        });
        handlers.insert("settings_get", |supervisor, _, _| {
            serde_json::to_value(supervisor.settings.get())
                .map_err(|error| ActionError::new(error.to_string()))
        });
        Self { handlers }
    }

    pub fn handles(&self, action: &str) -> bool {
        action == LIST_ACTIONS || self.handlers.contains_key(action)
    }

    pub fn names(&self) -> Vec<&'static str> {
        let mut names: Vec<&'static str> = self.handlers.keys().copied().collect();
        names.push(LIST_ACTIONS);
        names.sort_unstable();
        names
    }

    pub fn dispatch(
        &self,
        supervisor: &mut Supervisor,
        request: &ActionRequest,
        progress: ProgressSink<'_>,
    ) -> ActionReply {
        if request.action == LIST_ACTIONS {
            return ActionReply::ok(
                request.id.clone(),
                request.action.clone(),
                json!({
                    "actions": self.names(),
                    "protocol": crate::PROTOCOL_VERSION,
                    "core": zen_core::CORE_VERSION,
                    "api_versions": [zen_api::API_VERSION],
                    "methods": zen_api::METHODS,
                }),
            );
        }
        let Some(handler) = self.handlers.get(request.action.as_str()) else {
            // Unknown action: empty success, exactly like the Python worker.
            return ActionReply::ok(request.id.clone(), request.action.clone(), json!({}));
        };
        match handler(supervisor, request.payload.clone(), progress) {
            Ok(payload) => ActionReply::ok(request.id.clone(), request.action.clone(), payload),
            Err(error) => ActionReply::failed(
                request.id.clone(),
                request.action.clone(),
                error.message,
                action_error_source(&request.action),
            ),
        }
    }
}

fn component_id(payload: &Value) -> Result<String, ActionError> {
    let id = payload
        .get("component_id")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim();
    if id.is_empty() {
        return Err(ActionError::new("component_id is required"));
    }
    Ok(id.to_string())
}

fn network_snapshot_payload(payload: &Value) -> Result<Value, ActionError> {
    payload
        .get("snapshot")
        .or_else(|| payload.get("adapters"))
        .cloned()
        .filter(|value| !value.is_null())
        .ok_or_else(|| ActionError::new("snapshot/adapters is required"))
}

fn string_list_payload(payload: &Value, key: &str) -> Vec<String> {
    payload
        .get(key)
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::trim)
                .filter(|item| !item.is_empty())
                .map(str::to_string)
                .collect()
        })
        .unwrap_or_default()
}

fn component_name(payload: &Value) -> Result<String, ActionError> {
    let name = payload
        .get("name")
        .or_else(|| payload.get("label"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim();
    if name.is_empty() {
        return Err(ActionError::new("network component name is required"));
    }
    Ok(name.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use zen_core::paths::AppPaths;

    use crate::testing::FakePlatform;

    #[test]
    fn list_actions_reports_the_registry() {
        let mut supervisor = supervisor("list-actions");
        let registry = Registry::new();
        let request = ActionRequest::new(LIST_ACTIONS);
        let mut sink = |_value: Value| {};
        let reply = registry.dispatch(&mut supervisor, &request, &mut sink);
        assert!(reply.ok, "list_actions must succeed");
        let payload = reply.payload.expect("payload");
        let actions: Vec<String> = serde_json::from_value(payload["actions"].clone()).unwrap();
        assert!(actions.iter().any(|action| action == "ping"));
        assert!(actions.iter().any(|action| action == LIST_ACTIONS));
        assert!(registry.handles(LIST_ACTIONS));
    }

    fn supervisor(tag: &str) -> Supervisor {
        let root = std::env::temp_dir().join(format!("zen-actions-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let paths = AppPaths::portable(&root);
        std::fs::create_dir_all(&paths.data_dir).unwrap();
        std::fs::write(
            paths.components_path(),
            r#"[{"id":"zapret","name":"Zapret","command":[]}]"#,
        )
        .unwrap();
        Supervisor::with_platform(paths, Box::new(FakePlatform::new())).unwrap()
    }

    fn supervisor_with_runtime(tag: &str) -> (Supervisor, FakePlatform) {
        let root = std::env::temp_dir().join(format!("zen-actions-{tag}-{}", std::process::id()));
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

    fn noop(_: Value) {}

    #[test]
    fn ping_roundtrip() {
        let registry = Registry::new();
        let mut supervisor = supervisor("ping");
        let mut progress = noop;
        let reply = registry.dispatch(&mut supervisor, &ActionRequest::new("ping"), &mut progress);
        assert!(reply.ok);
        assert_eq!(reply.payload.unwrap()["pong"], true);
    }

    #[test]
    fn unknown_action_returns_empty_success() {
        let registry = Registry::new();
        let mut supervisor = supervisor("unknown");
        let mut progress = noop;
        let reply = registry.dispatch(
            &mut supervisor,
            &ActionRequest::new("does_not_exist"),
            &mut progress,
        );
        assert!(reply.ok);
        assert_eq!(reply.payload.unwrap(), json!({}));
    }

    #[test]
    fn start_component_without_a_runtime_returns_an_error_state() {
        let registry = Registry::new();
        let mut supervisor = supervisor("start");
        let mut progress = noop;
        let request: ActionRequest = serde_json::from_str(
            r#"{"id":"t1","action":"start_component","payload":{"component_id":"zapret"}}"#,
        )
        .unwrap();
        let reply = registry.dispatch(&mut supervisor, &request, &mut progress);
        assert!(reply.ok);
        let payload = reply.payload.unwrap();
        assert_eq!(payload["state"]["status"], "error");
        assert!(
            payload["state"]["last_error"]
                .as_str()
                .unwrap()
                .contains("No general script found")
        );
    }

    #[test]
    fn missing_component_id_is_an_error() {
        let registry = Registry::new();
        let mut supervisor = supervisor("missing");
        let mut progress = noop;
        let reply = registry.dispatch(
            &mut supervisor,
            &ActionRequest::new("start_component"),
            &mut progress,
        );
        assert!(!reply.ok);
        assert!(reply.error.unwrap().contains("component_id"));
    }

    #[test]
    fn start_component_emits_restart_progress_when_running() {
        let registry = Registry::new();
        let (mut supervisor, fake) = supervisor_with_runtime("restart-progress");
        fake.state
            .ready_after_spawn
            .store(true, std::sync::atomic::Ordering::SeqCst);
        let request: ActionRequest = serde_json::from_str(
            r#"{"id":"t1","action":"start_component","payload":{"component_id":"zapret"}}"#,
        )
        .unwrap();
        let mut events = Vec::new();
        {
            let mut progress = |value: Value| events.push(value);
            let first = registry.dispatch(&mut supervisor, &request, &mut progress);
            assert!(first.ok);
            let second = registry.dispatch(&mut supervisor, &request, &mut progress);
            assert!(second.ok);
        }
        assert_eq!(events, vec![json!({"zapret_restart": true})]);
        assert_eq!(fake.state.spawned.lock().unwrap().len(), 2);
    }

    #[test]
    fn apply_youtube_ws_mode_updates_settings_without_restarting() {
        let registry = Registry::new();
        let (mut supervisor, _) = supervisor_with_runtime("youtube-action");
        let request: ActionRequest = serde_json::from_str(
            r#"{"id":"t2","action":"apply_youtube_ws_mode","payload":{"mode":"disabled"}}"#,
        )
        .unwrap();
        let mut progress = noop;
        let reply = registry.dispatch(&mut supervisor, &request, &mut progress);
        assert!(reply.ok);
        let payload = reply.payload.unwrap();
        assert_eq!(payload["youtube_ws_mode"], "disabled");
        assert_eq!(payload["zapret_restarted"], false);
        assert_eq!(supervisor.settings.get().youtube_ws_mode, "disabled");
    }

    fn dispatch_reply(
        supervisor: &mut Supervisor,
        action: &str,
        payload: Value,
    ) -> crate::protocol::ActionReply {
        let registry = Registry::new();
        let mut request = ActionRequest::new(action);
        request.payload = payload;
        let mut sink = |_value: Value| {};
        registry.dispatch(supervisor, &request, &mut sink)
    }

    fn dispatch_action(supervisor: &mut Supervisor, action: &str, payload: Value) -> Value {
        let registry = Registry::new();
        let mut request = ActionRequest::new(action);
        request.payload = payload;
        let mut sink = |_value: Value| {};
        let reply = registry.dispatch(supervisor, &request, &mut sink);
        assert!(reply.ok, "{action}: {:?}", reply.error);
        reply.payload.expect("payload")
    }

    #[test]
    fn select_general_persists_without_restarting_a_stopped_engine() {
        let mut supervisor = supervisor("select-general");
        let payload = dispatch_action(
            &mut supervisor,
            "select_general",
            json!({"selected": "base|general.bat"}),
        );
        assert_eq!(payload["selected"], "base|general.bat");
        assert_eq!(payload["zapret_restarted"], false);
        assert_eq!(
            supervisor.settings.get().selected_zapret_general,
            "base|general.bat"
        );
    }

    #[test]
    fn favourite_and_autotest_flags_persist() {
        let mut supervisor = supervisor("flags");
        let payload = dispatch_action(
            &mut supervisor,
            "set_favorite_generals",
            json!({"favorites": ["a|one.bat", " b|two.bat ", ""]}),
        );
        assert_eq!(
            payload["settings"]["favorite_zapret_generals"]
                .as_array()
                .unwrap()
                .len(),
            2
        );
        assert_eq!(
            supervisor.settings.get().favorite_zapret_generals,
            vec!["a|one.bat".to_string(), "b|two.bat".to_string()]
        );
        dispatch_action(
            &mut supervisor,
            "set_general_autotest_done",
            json!({"done": true}),
        );
        assert!(supervisor.settings.get().general_autotest_done);
    }

    #[test]
    fn youtube_ws_mode_validates_the_mode() {
        let mut supervisor = supervisor("ws-mode-invalid");
        let payload = dispatch_action(
            &mut supervisor,
            "set_youtube_ws_mode",
            json!({"mode": "nope"}),
        );
        assert_eq!(payload["status"], "error");
        assert!(payload["error"].as_str().unwrap().contains("Unsupported"));
        assert_eq!(
            payload["allowed_modes"].as_array().unwrap().len(),
            zen_core::settings::YOUTUBE_WS_MODES.len()
        );
    }

    #[test]
    fn load_components_payload_returns_options_and_a_default_selection() {
        let (mut supervisor, _fake) = supervisor_with_runtime("components-payload");
        let payload = dispatch_action(&mut supervisor, "load_components_payload", json!({}));
        let options = payload["general_options"].as_array().expect("options");
        assert!(
            options
                .iter()
                .any(|option| option["id"] == "base|general.bat"),
            "options: {options:?}"
        );
        let option = options
            .iter()
            .find(|option| option["id"] == "base|general.bat")
            .unwrap();
        assert_eq!(option["name"], "general.bat");
        assert_eq!(option["bundle_id"], "base");
        assert_eq!(
            supervisor.settings.get().selected_zapret_general,
            "base|general.bat"
        );
    }

    #[test]
    fn apply_settings_updates_flags_and_ignores_unknown_keys() {
        let mut supervisor = supervisor("apply-settings");
        let payload = dispatch_action(
            &mut supervisor,
            "apply_settings",
            json!({
                "theme": "dark",
                "language": "ru",
                "autostart_windows": true,
                "client_revision": 7,
                "unknown_key": "ignored",
            }),
        );
        assert_eq!(payload["theme_changed"], true);
        assert_eq!(payload["language_changed"], true);
        assert_eq!(payload["autostart_changed"], true);
        assert_eq!(payload["client_revision"], 7);
        assert_eq!(payload["zapret_restarted"], false);
        assert_eq!(supervisor.settings.get().theme, "dark");
        assert_eq!(supervisor.settings.get().language, "ru");
        assert!(supervisor.settings.get().autostart_windows);
        assert!(!supervisor.settings.values().contains_key("unknown_key"));
    }

    #[test]
    fn apply_settings_rebuilds_after_a_zapret_change() {
        let (mut supervisor, _fake) = supervisor_with_runtime("apply-zapret");
        let payload = dispatch_action(
            &mut supervisor,
            "apply_settings",
            json!({"zapret_ipset_mode": "any", "client_revision": 2}),
        );
        assert_eq!(payload["zapret_restarted"], false);
        assert_eq!(supervisor.settings.get().zapret_ipset_mode, "any");
        assert_eq!(payload["client_revision"], 2);
        assert!(
            supervisor.paths.merged_runtime_dir.join("zapret").is_dir(),
            "apply_settings must rebuild the visible runtime"
        );
    }

    #[test]
    fn write_file_text_guards_allowed_roots() {
        let (mut supervisor, _fake) = supervisor_with_runtime("write-file");
        let target = supervisor.paths.configs_dir.join("note.txt");
        let payload = dispatch_action(
            &mut supervisor,
            "write_file_text",
            json!({"path": target.to_string_lossy(), "content": "hello"}),
        );
        assert_eq!(payload["path"], json!(target.to_string_lossy().to_string()));
        assert_eq!(std::fs::read_to_string(&target).unwrap(), "hello");

        let outside = std::env::temp_dir().join(format!(
            "zen-outside-{}-{}.txt",
            std::process::id(),
            "guard"
        ));
        let reply = dispatch_reply(
            &mut supervisor,
            "write_file_text",
            json!({"path": outside.to_string_lossy(), "content": "nope"}),
        );
        assert!(!reply.ok);
        assert!(
            reply
                .error
                .unwrap_or_default()
                .contains("outside allowed roots")
        );
        assert!(!outside.exists());
    }

    #[test]
    fn rebuild_merge_runtime_materializes_the_visible_tree() {
        let (mut supervisor, _fake) = supervisor_with_runtime("rebuild");
        let payload = dispatch_action(&mut supervisor, "rebuild_merge_runtime", json!({}));
        assert!(payload.get("installed").is_some());
        let visible = supervisor.paths.merged_runtime_dir.join("zapret");
        assert!(visible.is_dir(), "visible runtime: {}", visible.display());
    }

    #[test]
    fn load_mods_payload_returns_the_installed_mods_and_index() {
        let (mut supervisor, _fake) = supervisor_with_runtime("mods-payload");
        let mod_dir = supervisor.paths.mods_dir.join("bundle-one");
        std::fs::create_dir_all(mod_dir.join("lists")).unwrap();
        std::fs::write(
            mod_dir.join("mod.json"),
            r#"{"name":"Bundle One","author":"tester","version":"1.2"}"#,
        )
        .unwrap();
        std::fs::write(mod_dir.join("general.bat"), "").unwrap();
        std::fs::write(mod_dir.join("lists").join("list-general.txt"), "a.example").unwrap();
        std::fs::create_dir_all(&supervisor.paths.cache_dir).unwrap();
        std::fs::write(
            supervisor.paths.cache_dir.join("mods_index.json"),
            r#"[{"id":"bundle-one","name":"Bundle One"}]"#,
        )
        .unwrap();
        let payload = dispatch_action(&mut supervisor, "load_mods_payload", json!({}));
        assert_eq!(payload["index"][0]["id"], "bundle-one");
        let installed = payload["installed"].as_array().expect("installed");
        assert!(
            installed.iter().any(|item| item["id"] == "bundle-one"),
            "installed: {installed:?}"
        );
    }

    #[test]
    fn startup_snapshot_includes_mods_and_options() {
        let (mut supervisor, _fake) = supervisor_with_runtime("startup-snapshot");
        let mod_dir = supervisor.paths.mods_dir.join("bundle-one");
        std::fs::create_dir_all(mod_dir.join("lists")).unwrap();
        std::fs::write(
            mod_dir.join("mod.json"),
            r#"{"name":"Bundle One","author":"tester","version":"1.2"}"#,
        )
        .unwrap();
        std::fs::write(mod_dir.join("general.bat"), "").unwrap();
        std::fs::write(mod_dir.join("lists").join("list-general.txt"), "a.example").unwrap();
        std::fs::create_dir_all(&supervisor.paths.cache_dir).unwrap();
        std::fs::write(
            supervisor.paths.cache_dir.join("mods_index.json"),
            r#"[{"id":"bundle-one","name":"Bundle One","extra":"dropped"}]"#,
        )
        .unwrap();
        let payload = dispatch_action(&mut supervisor, "load_startup_snapshot", json!({}));
        let installed = payload["installed"].as_array().expect("installed");
        assert!(
            installed.iter().any(|item| item["id"] == "bundle-one"),
            "installed: {installed:?}"
        );
        let entry = installed
            .iter()
            .find(|item| item["id"] == "bundle-one")
            .unwrap();
        assert_eq!(entry["source_type"], "zapret_bundle");
        assert_eq!(entry["general_scripts"], json!(["general.bat"]));
        assert_eq!(payload["index"][0]["id"], "bundle-one");
        assert!(payload["index"][0].get("extra").is_none());
        assert!(!payload["general_options"].as_array().unwrap().is_empty());
        assert!(!payload["pending_mod_welcome"].is_null());
        // Auto-registration is persisted for the next action.
        let stored = std::fs::read_to_string(supervisor.paths.installed_mods_path()).unwrap();
        assert!(stored.contains("bundle-one"));
    }

    #[test]
    fn component_autostart_toggles_and_reports_the_definition() {
        let (mut supervisor, _fake) = supervisor_with_runtime("autostart");
        let payload = dispatch_action(
            &mut supervisor,
            "toggle_component_autostart",
            json!({"component_id": "zapret"}),
        );
        assert_eq!(payload["component"]["id"], "zapret");
        assert!(
            supervisor
                .settings
                .get()
                .autostart_component_ids
                .iter()
                .any(|id| id == "zapret")
        );
        dispatch_action(
            &mut supervisor,
            "toggle_component_autostart",
            json!({"component_id": "zapret"}),
        );
        assert!(
            !supervisor
                .settings
                .get()
                .autostart_component_ids
                .iter()
                .any(|id| id == "zapret")
        );
    }

    #[test]
    fn collection_actions_round_trip() {
        let mut supervisor = supervisor("collection-actions");
        let payload = dispatch_action(
            &mut supervisor,
            "add_collection_values",
            json!({"collection_id": "domains", "raw": "a.example.com, b.example.com"}),
        );
        assert_eq!(
            payload["files_payload"]["collection_values"],
            json!(["a.example.com", "b.example.com"])
        );
        let payload = dispatch_action(
            &mut supervisor,
            "remove_collection_value",
            json!({"collection_id": "domains", "value": "a.example.com"}),
        );
        assert_eq!(
            payload["files_payload"]["collection_values"],
            json!(["b.example.com"])
        );
        let payload = dispatch_action(
            &mut supervisor,
            "reset_user_overrides",
            json!({"collection_id": "domains"}),
        );
        assert_eq!(payload["files_payload"]["collection_values"], json!([]));
    }

    #[test]
    fn hosts_actions_apply_and_revert_the_managed_block() {
        let (mut supervisor, fake) = supervisor_with_runtime("hosts-actions");
        let mod_root = supervisor.paths.mods_dir.join("bundle-one");
        std::fs::create_dir_all(&mod_root).unwrap();
        std::fs::write(mod_root.join("hosts"), "1.2.3.4 bundle-one.example\n").unwrap();
        std::fs::write(
            supervisor.paths.installed_mods_path(),
            serde_json::to_string(&json!([{
                "id": "bundle-one",
                "enabled": true,
                "path": mod_root.to_string_lossy(),
            }]))
            .unwrap(),
        )
        .unwrap();
        *fake.state.hosts.lock().unwrap() = "127.0.0.1 localhost\n".to_string();
        let payload = dispatch_action(&mut supervisor, "load_system_hosts", json!({}));
        assert_eq!(payload["content"], "127.0.0.1 localhost\n");
        let payload = dispatch_action(
            &mut supervisor,
            "apply_system_hosts",
            json!({"action": "apply"}),
        );
        assert_eq!(payload["ok"], true);
        let applied = fake.state.hosts.lock().unwrap().clone();
        assert!(applied.contains("# === Zapret Zen START ==="));
        assert!(applied.contains("1.2.3.4 bundle-one.example"));
        assert!(applied.contains("127.0.0.1 localhost"));
        let payload = dispatch_action(
            &mut supervisor,
            "apply_system_hosts",
            json!({"action": "revert"}),
        );
        assert_eq!(payload["ok"], true);
        assert!(
            !fake
                .state
                .hosts
                .lock()
                .unwrap()
                .contains("Zapret Zen START")
        );
    }

    #[test]
    fn registry_exposes_known_actions() {
        let registry = Registry::new();
        assert!(registry.handles("ping"));
        assert!(registry.handles("load_startup_snapshot"));
        assert!(registry.handles("load_components_payload"));
        assert!(registry.handles("select_general"));
        assert!(registry.handles("start_component"));
        assert!(registry.handles("stop_component"));
        assert!(registry.handles("apply_youtube_ws_mode"));
        assert!(registry.handles("ensure_quic_firewall_state"));
        assert!(registry.handles("rebuild_merge_runtime"));
        assert!(registry.handles("update_mod_config"));
        assert!(registry.handles("network_status"));
        assert!(registry.handles("dns_snapshot"));
        assert!(registry.handles("dns_apply"));
        assert!(registry.handles("dns_restore"));
        assert!(registry.handles("dns_reset"));
        assert!(registry.handles("dns_flush_cache"));
        assert!(registry.handles("restore_pending_network_state"));
        assert!(registry.handles("cleanup_network_state"));
        assert!(registry.handles("network_component_health"));
        assert!(registry.handles("start_network_component"));
        assert!(registry.handles("stop_network_component"));
    }

    #[test]
    fn network_actions_report_unsupported_platforms_without_pretending() {
        let registry = Registry::new();
        let mut supervisor = supervisor("network-actions");
        let mut progress = noop;
        let reply = registry.dispatch(
            &mut supervisor,
            &ActionRequest::new("network_status"),
            &mut progress,
        );
        assert!(reply.ok);
        let payload = reply.payload.unwrap();
        assert_eq!(payload["supported"], false);
        assert_eq!(payload["platform"], "windows");

        let reply = registry.dispatch(
            &mut supervisor,
            &ActionRequest::new("dns_snapshot"),
            &mut progress,
        );
        assert!(!reply.ok);
        let reply = registry.dispatch(
            &mut supervisor,
            &ActionRequest::new("dns_apply"),
            &mut progress,
        );
        assert!(!reply.ok);
        assert!(reply.error.unwrap().contains("snapshot/adapters"));

        let reply = registry.dispatch(
            &mut supervisor,
            &ActionRequest::new("restore_pending_network_state"),
            &mut progress,
        );
        assert!(reply.ok);
        assert_eq!(reply.payload.unwrap()["restored"], false);

        let reply = registry.dispatch(
            &mut supervisor,
            &ActionRequest::new("network_component_health"),
            &mut progress,
        );
        assert!(!reply.ok);
        assert!(reply.error.unwrap().contains("component name"));
    }

    #[test]
    fn start_and_stop_component_drive_tg_ws_proxy() {
        use std::net::TcpListener;
        use std::sync::Arc;
        use std::sync::atomic::{AtomicBool, Ordering};

        let root = std::env::temp_dir().join(format!("zen-actions-tg-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let paths = AppPaths::portable(&root);
        std::fs::create_dir_all(&paths.data_dir).unwrap();
        std::fs::write(
            paths.components_path(),
            r#"[
                {"id":"zapret","name":"Zapret","command":[]},
                {"id":"tg-ws-proxy","name":"TG WS Proxy","command":["tg-ws-proxy-rs"]}
            ]"#,
        )
        .unwrap();

        let listener = TcpListener::bind("127.0.0.1:0").expect("bind loopback");
        listener.set_nonblocking(true).expect("nonblocking");
        let port = listener.local_addr().expect("local addr").port();
        let stop = Arc::new(AtomicBool::new(false));
        let thread_stop = stop.clone();
        let thread = std::thread::spawn(move || {
            while !thread_stop.load(Ordering::SeqCst) {
                match listener.accept() {
                    Ok(_) => {}
                    Err(_) => std::thread::sleep(std::time::Duration::from_millis(5)),
                }
            }
        });

        let fake = FakePlatform::new();
        fake.state
            .ready_after_spawn
            .store(true, std::sync::atomic::Ordering::SeqCst);
        let mut supervisor =
            Supervisor::with_platform(paths, Box::new(fake.clone())).expect("supervisor");
        supervisor
            .settings
            .update(|settings| settings.tg_proxy_port = port)
            .unwrap();

        let registry = Registry::new();
        let mut progress = noop;
        let start: ActionRequest = serde_json::from_str(
            r#"{"id":"t1","action":"start_component","payload":{"component_id":"tg-ws-proxy"}}"#,
        )
        .unwrap();
        let reply = registry.dispatch(&mut supervisor, &start, &mut progress);
        assert!(reply.ok);
        assert_eq!(reply.payload.unwrap()["state"]["status"], "running");

        let stop_request: ActionRequest = serde_json::from_str(
            r#"{"id":"t2","action":"stop_component","payload":{"component_id":"tg-ws-proxy"}}"#,
        )
        .unwrap();
        let reply = registry.dispatch(&mut supervisor, &stop_request, &mut progress);
        assert!(reply.ok);
        let payload = reply.payload.unwrap();
        assert_eq!(payload["state"]["status"], "stopped");
        assert!(fake.state.terminated.lock().unwrap().contains(&4242));

        stop.store(true, Ordering::SeqCst);
        let _ = thread.join();
    }
}
