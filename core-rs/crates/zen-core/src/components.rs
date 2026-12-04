//! Component definitions and runtime states, mirroring `domain.models`.

use serde::{Deserialize, Serialize};

pub const ZAPRET: &str = "zapret";
pub const TG_WS_PROXY: &str = "tg-ws-proxy";
pub const DNS_MANAGER: &str = "dns-manager";

pub const KNOWN_COMPONENT_IDS: [&str; 3] = [ZAPRET, TG_WS_PROXY, DNS_MANAGER];

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ComponentDefinition {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub command: Vec<String>,
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default = "default_true")]
    pub autostart: bool,
}

fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ComponentState {
    pub component_id: String,
    #[serde(default = "default_status")]
    pub status: String,
    #[serde(default)]
    pub pid: Option<u32>,
    #[serde(default)]
    pub last_error: String,
}

fn default_status() -> String {
    "stopped".into()
}

pub const STATUS_RUNNING: &str = "running";
pub const STATUS_STOPPED: &str = "stopped";
pub const STATUS_ERROR: &str = "error";

impl ComponentState {
    pub fn stopped(component_id: impl Into<String>) -> Self {
        Self {
            component_id: component_id.into(),
            status: STATUS_STOPPED.into(),
            pid: None,
            last_error: String::new(),
        }
    }

    pub fn running(component_id: impl Into<String>, pid: u32) -> Self {
        Self {
            component_id: component_id.into(),
            status: STATUS_RUNNING.into(),
            pid: Some(pid),
            last_error: String::new(),
        }
    }

    pub fn error(component_id: impl Into<String>, message: impl Into<String>) -> Self {
        Self {
            component_id: component_id.into(),
            status: STATUS_ERROR.into(),
            pid: None,
            last_error: message.into(),
        }
    }

    pub fn is_running(&self) -> bool {
        self.status == STATUS_RUNNING
    }
}

/// Read `data/components.json`, tolerating a missing or malformed file.
pub fn load_components(path: &std::path::Path) -> Vec<ComponentDefinition> {
    let Ok(text) = std::fs::read_to_string(path) else {
        return Vec::new();
    };
    serde_json::from_str::<Vec<ComponentDefinition>>(&text).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn state_helpers() {
        assert!(ComponentState::running("zapret", 42).is_running());
        assert!(!ComponentState::stopped("zapret").is_running());
        assert_eq!(ComponentState::error("zapret", "boom").status, STATUS_ERROR);
    }

    #[test]
    fn component_definition_defaults() {
        let json = r#"{"id":"zapret","name":"Zapret"}"#;
        let component: ComponentDefinition = serde_json::from_str(json).unwrap();
        assert!(component.enabled);
        assert!(component.autostart);
        assert!(component.command.is_empty());
    }
}
