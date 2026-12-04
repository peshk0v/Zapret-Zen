//! Component supervisor: owns the settings store, the platform object and the
//! lifecycle of child processes.
//!
//! Stage 5 of the migration adds the zapret-specific start path (runtime build,
//! strategy parse, `winws2` launch, WinDivert service cleanup). Until then it
//! refuses with an explicit error rather than pretending to succeed.

use std::collections::HashMap;
use std::path::Path;
use std::time::Duration;

use serde_json::{Value, json};
use zen_core::components::{
    ComponentDefinition, ComponentState, DNS_MANAGER, TG_WS_PROXY, ZAPRET, load_components,
};
use zen_core::paths::AppPaths;
use zen_core::settings::SettingsStore;
use zen_platform::{ChildHandle, PlatformSystem, SpawnSpec};

use crate::protocol::ActionError;

pub const DEFAULT_STOP_GRACE: Duration = Duration::from_secs(4);

pub struct Supervisor {
    pub paths: AppPaths,
    pub settings: SettingsStore,
    pub platform: Box<dyn PlatformSystem>,
    states: HashMap<String, ComponentState>,
    children: HashMap<String, ChildHandle>,
}

impl Supervisor {
    pub fn new(paths: AppPaths) -> Result<Self, ActionError> {
        paths.ensure_layout()?;
        let settings = SettingsStore::open(paths.settings_path())?;
        Ok(Self {
            paths,
            settings,
            platform: zen_platform::system(),
            states: HashMap::new(),
            children: HashMap::new(),
        })
    }

    pub fn components(&self) -> Vec<ComponentDefinition> {
        let mut components = load_components(&self.paths.components_path());
        let settings = self.settings.get();
        for component in &mut components {
            component.enabled = settings
                .enabled_component_ids
                .iter()
                .any(|id| id == &component.id);
            component.autostart = settings
                .autostart_component_ids
                .iter()
                .any(|id| id == &component.id);
        }
        components
    }

    pub fn states(&self) -> Vec<ComponentState> {
        let mut states: Vec<ComponentState> = self
            .components()
            .into_iter()
            .map(|component| {
                self.states
                    .get(&component.id)
                    .cloned()
                    .unwrap_or_else(|| ComponentState::stopped(component.id))
            })
            .collect();
        // Reflect processes that died on their own.
        for state in &mut states {
            if !state.is_running() {
                continue;
            }
            let alive = self
                .children
                .get(&state.component_id)
                .map(|child| self.platform.is_alive(child))
                .unwrap_or(false);
            if !alive {
                state.status = zen_core::components::STATUS_STOPPED.into();
                state.pid = None;
            }
        }
        states
    }

    pub fn state(&self, component_id: &str) -> ComponentState {
        self.states()
            .into_iter()
            .find(|state| state.component_id == component_id)
            .unwrap_or_else(|| ComponentState::stopped(component_id))
    }

    /// Session snapshot consumed by the UI bridge (`backend_worker._snapshot`).
    pub fn snapshot(&self) -> Value {
        let settings = self.settings.get();
        json!({
            "components": self.components(),
            "states": self.states(),
            "settings": settings.ui_snapshot(),
            "core": {
                "version": zen_core::CORE_VERSION,
                "protocol": crate::PROTOCOL_VERSION,
                "platform": self.platform.name(),
                "elevated": self.platform.is_elevated(),
            },
        })
    }

    pub fn start(&mut self, component_id: &str) -> Result<ComponentState, ActionError> {
        if self.state(component_id).is_running() {
            return Ok(self.state(component_id));
        }
        match component_id {
            ZAPRET => {
                return Err(ActionError::unsupported(
                    "zapret runtime build and winws2 supervision (migration stage 5)",
                ));
            }
            TG_WS_PROXY => {
                return Err(ActionError::unsupported(
                    "tg-ws-proxy supervisor (migration stage 6)",
                ));
            }
            DNS_MANAGER => {
                return Err(ActionError::unsupported(
                    "DNS manager; still provided by the Python runtime",
                ));
            }
            _ => {}
        }

        let component = self
            .components()
            .into_iter()
            .find(|component| component.id == component_id)
            .ok_or_else(|| ActionError::new(format!("unknown component: {component_id}")))?;
        let (program, args) = component
            .command
            .split_first()
            .ok_or_else(|| ActionError::new(format!("component {component_id} has no command")))?;

        let spec = SpawnSpec {
            program: Path::new(program).to_path_buf(),
            args: args.to_vec(),
            cwd: Some(self.paths.install_root.clone()),
            env: Vec::new(),
            stdout_log: Some(self.paths.logs_dir.join(format!("{component_id}.log"))),
            new_process_group: true,
        };
        let handle = self.platform.spawn(&spec)?;
        let state = ComponentState::running(component_id, handle.pid);
        self.children.insert(component_id.to_string(), handle);
        self.states.insert(component_id.to_string(), state.clone());
        Ok(state)
    }

    pub fn stop(&mut self, component_id: &str) -> Result<ComponentState, ActionError> {
        if let Some(child) = self.children.remove(component_id) {
            self.platform.terminate(&child, DEFAULT_STOP_GRACE)?;
        }
        let state = ComponentState::stopped(component_id);
        self.states.insert(component_id.to_string(), state.clone());
        Ok(state)
    }

    pub fn stop_all(&mut self) {
        let ids: Vec<String> = self.children.keys().cloned().collect();
        for id in ids {
            let _ = self.stop(&id);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn temp_paths(tag: &str) -> AppPaths {
        let root =
            std::env::temp_dir().join(format!("zen-supervisor-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        AppPaths::portable(root)
    }

    fn write_components(paths: &AppPaths) {
        let path = paths.components_path();
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(
            path,
            r#"[{"id":"zapret","name":"Zapret","command":["cmd.exe","/c","general.bat"]}]"#,
        )
        .unwrap();
    }

    #[test]
    fn snapshot_has_the_python_shape() {
        let paths = temp_paths("snapshot");
        write_components(&paths);
        let supervisor = Supervisor::new(paths).unwrap();
        let snapshot = supervisor.snapshot();
        assert!(snapshot.get("components").unwrap().is_array());
        assert!(snapshot.get("states").unwrap().is_array());
        assert!(snapshot["settings"].get("youtube_ws_mode").is_some());
        assert_eq!(snapshot["core"]["protocol"], 1);
    }

    #[test]
    fn zapret_start_is_explicitly_unsupported_until_stage_5() {
        let paths = temp_paths("zapret");
        write_components(&paths);
        let mut supervisor = Supervisor::new(paths).unwrap();
        let error = supervisor.start("zapret").unwrap_err();
        assert!(error.message.contains("stage 5"));
    }

    #[test]
    fn unknown_component_is_reported() {
        let paths = temp_paths("unknown");
        write_components(&paths);
        let mut supervisor = Supervisor::new(paths).unwrap();
        let error = supervisor.start("nope").unwrap_err();
        assert!(error.message.contains("unknown component"));
    }

    #[test]
    fn stop_of_a_stopped_component_is_idempotent() {
        let paths = temp_paths("stop");
        write_components(&paths);
        let mut supervisor = Supervisor::new(paths).unwrap();
        let state = supervisor.stop("zapret").unwrap();
        assert_eq!(state.status, "stopped");
    }

    #[test]
    fn settings_file_is_not_written_on_open() {
        let paths = temp_paths("settings");
        let expected: PathBuf = paths.settings_path();
        let _ = Supervisor::new(paths).unwrap();
        assert!(!expected.exists(), "settings are written lazily");
    }
}
