//! Test doubles for the platform layer.
//!
//! `FakePlatform` records every call and lets a test decide whether the spawned
//! process is considered alive. It is compiled only for unit tests.

use std::collections::HashSet;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use zen_platform::{
    Autostart, ChildHandle, Firewall, FirewallRule, HostsFile, PlatformSystem, ProcessControl,
    Result, ServiceControl, SpawnSpec,
};

#[derive(Default)]
pub struct FakeState {
    pub ready_after_spawn: AtomicBool,
    pub image_running: AtomicBool,
    pub spawned: Mutex<Vec<SpawnSpec>>,
    pub terminated: Mutex<Vec<u32>>,
    pub killed_images: Mutex<Vec<String>>,
    pub services: Mutex<HashSet<String>>,
    pub rules: Mutex<HashSet<String>>,
    pub hosts: Mutex<String>,
}

#[derive(Clone, Default)]
pub struct FakePlatform {
    pub state: Arc<FakeState>,
}

impl FakePlatform {
    pub fn new() -> Self {
        Self::default()
    }
}

impl ProcessControl for FakePlatform {
    fn spawn(&self, spec: &SpawnSpec) -> Result<ChildHandle> {
        self.state.spawned.lock().unwrap().push(spec.clone());
        self.state.image_running.store(
            self.state.ready_after_spawn.load(Ordering::SeqCst),
            Ordering::SeqCst,
        );
        Ok(ChildHandle { pid: 4242 })
    }

    fn is_alive(&self, _child: &ChildHandle) -> bool {
        self.state.image_running.load(Ordering::SeqCst)
    }

    fn terminate(&self, child: &ChildHandle, _grace: Duration) -> Result<()> {
        self.state.terminated.lock().unwrap().push(child.pid);
        self.state.image_running.store(false, Ordering::SeqCst);
        Ok(())
    }

    fn image_running(&self, _image: &str) -> Result<bool> {
        Ok(self.state.image_running.load(Ordering::SeqCst))
    }

    fn kill_image(&self, image: &str) -> Result<()> {
        self.state
            .killed_images
            .lock()
            .unwrap()
            .push(image.to_string());
        self.state.image_running.store(false, Ordering::SeqCst);
        Ok(())
    }
}

impl ServiceControl for FakePlatform {
    fn service_exists(&self, name: &str) -> bool {
        self.state.services.lock().unwrap().contains(name)
    }

    fn service_state(&self, name: &str) -> Result<String> {
        if self.service_exists(name) {
            Ok("RUNNING".to_string())
        } else {
            Ok(String::new())
        }
    }

    fn service_image_path(&self, _name: &str) -> Result<Option<String>> {
        Ok(None)
    }

    fn stop_service(&self, name: &str) -> Result<()> {
        self.state.services.lock().unwrap().remove(name);
        Ok(())
    }

    fn delete_service(&self, name: &str) -> Result<()> {
        self.state.services.lock().unwrap().remove(name);
        Ok(())
    }
}

impl Firewall for FakePlatform {
    fn rule_exists(&self, name: &str) -> Result<bool> {
        Ok(self.state.rules.lock().unwrap().contains(name))
    }

    fn add_rule(&self, rule: &FirewallRule) -> Result<()> {
        self.state.rules.lock().unwrap().insert(rule.name.clone());
        Ok(())
    }

    fn delete_rule(&self, name: &str) -> Result<()> {
        self.state.rules.lock().unwrap().remove(name);
        Ok(())
    }
}

impl HostsFile for FakePlatform {
    fn hosts_path(&self) -> PathBuf {
        PathBuf::from("hosts")
    }

    fn read_hosts(&self) -> Result<String> {
        Ok(self.state.hosts.lock().unwrap().clone())
    }

    fn write_hosts(&self, content: &str) -> Result<()> {
        *self.state.hosts.lock().unwrap() = content.to_string();
        Ok(())
    }
}

impl Autostart for FakePlatform {
    fn is_autostart_enabled(&self) -> Result<bool> {
        Ok(false)
    }

    fn set_autostart(&self, enabled: bool, _command: &str) -> Result<bool> {
        Ok(enabled)
    }
}

impl PlatformSystem for FakePlatform {
    fn name(&self) -> &'static str {
        "windows"
    }

    fn is_elevated(&self) -> bool {
        true
    }
}
