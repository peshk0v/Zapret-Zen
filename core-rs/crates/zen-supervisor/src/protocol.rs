//! JSON request/reply types for the stdin/stdout sidecar protocol.
//!
//! One request per line, one reply per line. Progress events reuse the Python
//! shape: `{"id": ..., "action": ..., "ok": true, "kind": "progress", "payload": {...}}`.

use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Debug, Clone, Deserialize)]
pub struct ActionRequest {
    #[serde(default)]
    pub id: String,
    pub action: String,
    #[serde(default = "empty_object")]
    pub payload: Value,
}

fn empty_object() -> Value {
    Value::Object(serde_json::Map::new())
}

impl ActionRequest {
    pub fn new(action: impl Into<String>) -> Self {
        Self {
            id: String::new(),
            action: action.into(),
            payload: Value::Object(Default::default()),
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct ActionReply {
    pub id: String,
    pub action: String,
    pub ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub payload: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub kind: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source: Option<String>,
}

impl ActionReply {
    pub fn ok(id: impl Into<String>, action: impl Into<String>, payload: Value) -> Self {
        Self {
            id: id.into(),
            action: action.into(),
            ok: true,
            payload: Some(payload),
            kind: None,
            error: None,
            source: None,
        }
    }

    pub fn progress(id: impl Into<String>, action: impl Into<String>, payload: Value) -> Self {
        Self {
            kind: Some("progress".into()),
            ..Self::ok(id, action, payload)
        }
    }

    pub fn failed(
        id: impl Into<String>,
        action: impl Into<String>,
        message: impl Into<String>,
        source: &str,
    ) -> Self {
        Self {
            id: id.into(),
            action: action.into(),
            ok: false,
            payload: None,
            kind: None,
            error: Some(message.into()),
            source: Some(source.to_string()),
        }
    }
}

#[derive(Debug, Clone)]
pub struct ActionError {
    pub message: String,
}

impl ActionError {
    pub fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
        }
    }

    pub fn unsupported(feature: impl Into<String>) -> Self {
        Self::new(format!(
            "not implemented in the Rust core yet: {}",
            feature.into()
        ))
    }
}

impl std::fmt::Display for ActionError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(&self.message)
    }
}

impl From<zen_core::error::CoreError> for ActionError {
    fn from(error: zen_core::error::CoreError) -> Self {
        Self::new(error.to_string())
    }
}

impl From<zen_platform::PlatformError> for ActionError {
    fn from(error: zen_platform::PlatformError) -> Self {
        Self::new(error.to_string())
    }
}

impl From<std::io::Error> for ActionError {
    fn from(error: std::io::Error) -> Self {
        Self::new(error.to_string())
    }
}

impl From<serde_json::Error> for ActionError {
    fn from(error: serde_json::Error) -> Self {
        Self::new(error.to_string())
    }
}

/// Which subsystem an action belongs to, used by the UI to attribute errors.
/// Port of `backend_worker._action_error_source`.
pub fn action_error_source(action: &str) -> &'static str {
    let normalized = action.trim().to_ascii_lowercase();
    if normalized.contains("tg_ws_proxy")
        || normalized.contains("tg-ws-proxy")
        || normalized.contains("tg_proxy")
        || normalized.contains("telegram")
    {
        return "tg-ws-proxy";
    }
    if normalized.contains("zapret")
        || normalized.contains("general")
        || normalized.contains("merge")
    {
        return "zapret";
    }
    if normalized.contains("mod") {
        return "mods";
    }
    if normalized.contains("settings") {
        return "settings";
    }
    if normalized.contains("file") {
        return "files";
    }
    "backend"
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reply_omits_empty_fields() {
        let reply = ActionReply::ok("1", "ping", serde_json::json!({"pong": true}));
        let text = serde_json::to_string(&reply).unwrap();
        assert!(!text.contains("error"));
        assert!(!text.contains("source"));
        assert!(text.contains("\"ok\":true"));
    }

    #[test]
    fn progress_reply_is_flagged() {
        let reply = ActionReply::progress("1", "start_component", serde_json::json!({}));
        assert_eq!(reply.kind.as_deref(), Some("progress"));
    }

    #[test]
    fn error_source_matches_python() {
        assert_eq!(action_error_source("start_tg_ws_proxy"), "tg-ws-proxy");
        assert_eq!(action_error_source("run_general_diagnostics"), "zapret");
        assert_eq!(action_error_source("toggle_mod"), "mods");
        assert_eq!(action_error_source("apply_settings"), "settings");
        assert_eq!(action_error_source("write_file_text"), "files");
        assert_eq!(action_error_source("ping"), "backend");
    }

    #[test]
    fn request_defaults_payload_to_object() {
        let request: ActionRequest = serde_json::from_str(r#"{"action":"ping"}"#).unwrap();
        assert!(request.payload.is_object());
        assert!(request.id.is_empty());
    }
}
