//! Action registry.
//!
//! Actions are addressed by the exact strings the Python UI sends today. A
//! missing action returns an empty payload, matching `backend_worker._run_action`.

use std::collections::HashMap;

use serde_json::{Value, json};

use crate::protocol::{ActionError, ActionReply, ActionRequest, action_error_source};
use crate::supervisor::Supervisor;

pub const LIST_ACTIONS: &str = "list_actions";

pub type ProgressSink<'a> = &'a mut dyn FnMut(Value);
pub type Handler = fn(&mut Supervisor, Value, ProgressSink<'_>) -> Result<Value, ActionError>;
pub struct Registry {
    handlers: HashMap<&'static str, Handler>,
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
            let mut snapshot = supervisor.snapshot();
            // Filled by the runtime-builder stage; the UI tolerates an empty list.
            snapshot["general_options"] = json!([]);
            snapshot["scaffold"] = json!(true);
            Ok(snapshot)
        });
        handlers.insert("load_components_payload", |supervisor, _, _| {
            let mut snapshot = supervisor.snapshot();
            snapshot["general_options"] = json!([]);
            Ok(snapshot)
        });
        handlers.insert("start_component", |supervisor, payload, progress| {
            let component_id = component_id(&payload)?;
            if component_id == zen_core::components::ZAPRET {
                if supervisor.state(&component_id).is_running() {
                    progress(json!({"zapret_restart": true}));
                }
                supervisor.set_zapret_enabled(true)?;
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
            if component_id == zen_core::components::ZAPRET {
                supervisor.set_zapret_enabled(false)?;
            }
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

    #[test]
    fn registry_exposes_known_actions() {
        let registry = Registry::new();
        assert!(registry.handles("ping"));
        assert!(registry.handles("load_startup_snapshot"));
        assert!(registry.handles("start_component"));
        assert!(registry.handles("stop_component"));
        assert!(registry.handles("apply_youtube_ws_mode"));
        assert!(registry.handles("ensure_quic_firewall_state"));
        assert!(!registry.handles("rebuild_merge_runtime"));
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
