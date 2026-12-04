//! Action registry.
//!
//! Actions are addressed by the exact strings the Python UI sends today. A
//! missing action returns an empty payload, matching `backend_worker._run_action`.

use std::collections::HashMap;

use serde_json::{Value, json};

use crate::protocol::{ActionError, ActionReply, ActionRequest, action_error_source};
use crate::supervisor::Supervisor;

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
        handlers.insert("start_component", |supervisor, payload, _| {
            let component_id = component_id(&payload)?;
            let state = supervisor.start(&component_id)?;
            let mut snapshot = supervisor.snapshot();
            snapshot["state"] =
                serde_json::to_value(state).map_err(|error| ActionError::new(error.to_string()))?;
            Ok(snapshot)
        });
        handlers.insert("stop_component", |supervisor, payload, _| {
            let component_id = component_id(&payload)?;
            supervisor.stop(&component_id)?;
            Ok(supervisor.snapshot())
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
        self.handlers.contains_key(action)
    }

    pub fn names(&self) -> Vec<&'static str> {
        let mut names: Vec<&'static str> = self.handlers.keys().copied().collect();
        names.sort_unstable();
        names
    }

    pub fn dispatch(
        &self,
        supervisor: &mut Supervisor,
        request: &ActionRequest,
        progress: ProgressSink<'_>,
    ) -> ActionReply {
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
        Supervisor::new(paths).unwrap()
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
    fn start_component_failure_is_attributed_to_backend() {
        let registry = Registry::new();
        let mut supervisor = supervisor("start");
        let mut progress = noop;
        let request: ActionRequest = serde_json::from_str(
            r#"{"id":"t1","action":"start_component","payload":{"component_id":"zapret"}}"#,
        )
        .unwrap();
        let reply = registry.dispatch(&mut supervisor, &request, &mut progress);
        assert!(!reply.ok);
        assert_eq!(reply.source.as_deref(), Some("backend"));
        assert_eq!(reply.id, "t1");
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
    fn registry_exposes_known_actions() {
        let registry = Registry::new();
        assert!(registry.handles("ping"));
        assert!(registry.handles("load_startup_snapshot"));
        assert!(!registry.handles("rebuild_merge_runtime"));
    }
}
