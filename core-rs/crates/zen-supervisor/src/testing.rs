//! Test doubles for the platform layer.
//!
//! `FakePlatform` records every call and lets a test decide whether the spawned
//! process is considered alive. It is compiled only for unit tests.

use std::collections::HashSet;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use zen_platform::probe::{CommandOutput, ProbeRunner};
use zen_platform::{
    Autostart, CaptureFirewall, ChildHandle, Firewall, FirewallRule, HostsFile,
    PlatformCapabilities, PlatformSystem, ProcessControl, Result, ServiceControl, SpawnSpec,
};

#[derive(Default)]
pub struct FakeState {
    pub ready_after_spawn: AtomicBool,
    pub image_running: AtomicBool,
    pub linux: AtomicBool,
    pub spawned: Mutex<Vec<SpawnSpec>>,
    pub terminated: Mutex<Vec<u32>>,
    pub killed_images: Mutex<Vec<String>>,
    pub services: Mutex<HashSet<String>>,
    pub rules: Mutex<HashSet<String>>,
    pub hosts: Mutex<String>,
    pub captures: Mutex<Vec<zen_platform::CaptureConfig>>,
    pub capture_teardowns: AtomicUsize,
    pub capture_pid: Mutex<Option<u32>>,
    pub used_queues: Mutex<HashSet<u16>>,
    /// Path and line appended when `spawn` is called (Linux readiness tests).
    pub spawn_log: Mutex<Option<(PathBuf, String)>>,
    /// VPN context returned by `PlatformSystem::vpn_priority_context`.
    pub vpn_context: Mutex<(Vec<i64>, Vec<String>)>,
    /// `(pid, engine path)` pairs requested through `reload_engine`.
    pub reloads: Mutex<Vec<(u32, PathBuf)>>,
}

#[derive(Clone, Default)]
pub struct FakePlatform {
    pub state: Arc<FakeState>,
}

impl FakePlatform {
    pub fn new() -> Self {
        Self::default()
    }

    /// A fake with the Linux engine contract (`nfqws2` + netfilter capture).
    pub fn linux() -> Self {
        let fake = Self::new();
        fake.state
            .linux
            .store(true, std::sync::atomic::Ordering::SeqCst);
        fake
    }
}

impl ProcessControl for FakePlatform {
    fn spawn(&self, spec: &SpawnSpec) -> Result<ChildHandle> {
        self.state.spawned.lock().unwrap().push(spec.clone());
        if let Some((path, line)) = self.state.spawn_log.lock().unwrap().as_ref() {
            if let Some(parent) = path.parent() {
                let _ = std::fs::create_dir_all(parent);
            }
            if let Ok(mut file) = std::fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(path)
            {
                use std::io::Write;
                let _ = writeln!(file, "{line}");
            }
        }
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

    fn reload_engine(&self, child: &ChildHandle, engine: &std::path::Path) -> Result<()> {
        self.state
            .reloads
            .lock()
            .unwrap()
            .push((child.pid, engine.to_path_buf()));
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

impl CaptureFirewall for FakePlatform {
    fn capture_backend(&self) -> &'static str {
        if self.state.linux.load(Ordering::SeqCst) {
            "nftables"
        } else {
            "none"
        }
    }

    fn apply_capture(&self, config: &zen_platform::CaptureConfig) -> Result<()> {
        self.state.captures.lock().unwrap().push(config.clone());
        Ok(())
    }

    fn teardown_capture(&self) -> Result<()> {
        self.state.capture_teardowns.fetch_add(1, Ordering::SeqCst);
        self.state.captures.lock().unwrap().clear();
        Ok(())
    }

    fn capture_active(&self) -> Result<bool> {
        Ok(!self.state.captures.lock().unwrap().is_empty())
    }

    fn queue_in_use(&self, qnum: u16) -> Result<bool> {
        Ok(self.state.used_queues.lock().unwrap().contains(&qnum))
    }

    fn check_capture_privileges(&self) -> Result<()> {
        Ok(())
    }

    fn set_capture_pid(&self, pid: u32) -> Result<()> {
        *self.state.capture_pid.lock().unwrap() = Some(pid);
        Ok(())
    }
}

impl PlatformSystem for FakePlatform {
    fn name(&self) -> &'static str {
        if self.state.linux.load(Ordering::SeqCst) {
            "linux"
        } else {
            "windows"
        }
    }

    fn is_elevated(&self) -> bool {
        true
    }

    fn capabilities(&self) -> PlatformCapabilities {
        if self.state.linux.load(Ordering::SeqCst) {
            PlatformCapabilities {
                runtime_pack: zen_core::paths::LINUX_RUNTIME_PACK,
                engine: zen_core::command::NFQWS2_EXE,
                capture: "netfilter",
                supports_system_service: true,
                supports_user_autostart: true,
            }
        } else {
            PlatformCapabilities {
                runtime_pack: zen_core::paths::WINDOWS_RUNTIME_PACK,
                engine: zen_core::command::WINWS2_EXE,
                capture: "windivert",
                supports_system_service: true,
                supports_user_autostart: true,
            }
        }
    }

    fn vpn_priority_context(&self) -> Result<(Vec<i64>, Vec<String>)> {
        Ok(self.state.vpn_context.lock().unwrap().clone())
    }
}

type ProbeResponder = dyn Fn(&std::path::Path, &[String]) -> Option<CommandOutput> + Send + Sync;

/// Probe runner backed by a closure: tests decide every `curl`/`ping` verdict.
#[derive(Clone)]
pub struct FakeProbeRunner {
    respond: Arc<ProbeResponder>,
}

impl FakeProbeRunner {
    pub fn new<F>(respond: F) -> Self
    where
        F: Fn(&std::path::Path, &[String]) -> Option<CommandOutput> + Send + Sync + 'static,
    {
        Self {
            respond: Arc::new(respond),
        }
    }

    /// Every URL reaches HTTP 200 with `latency_ms`, every ping replies.
    pub fn healthy(latency_ms: f64) -> Self {
        Self::new(move |program, args| {
            let name = program
                .file_name()
                .and_then(|name| name.to_str())
                .unwrap_or_default()
                .to_ascii_lowercase();
            let stdout = if name.contains("ping") {
                format!("Reply from 127.0.0.1: bytes=32 time={latency_ms}ms TTL=64")
            } else if args.iter().any(|arg| arg == "-r") {
                "200".to_string()
            } else {
                format!("200 {}", latency_ms / 1000.0)
            };
            Some(CommandOutput {
                success: true,
                stdout,
            })
        })
    }
}

impl ProbeRunner for FakeProbeRunner {
    fn run(&self, program: &std::path::Path, args: &[String]) -> Option<CommandOutput> {
        (self.respond)(program, args)
    }
}
