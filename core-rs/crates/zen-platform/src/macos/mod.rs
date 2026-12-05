//! macOS skeleton.
//!
//! Upstream `zapret2` does not support macOS, so there is no packet engine and
//! no honest way to install capture rules. This backend implements only what is
//! genuinely portable today — child-process control, the system hosts file and
//! `net` checks — through the shared [`crate::unix`] layer. `pfctl` capture,
//! firewall rules and `launchd` service/autostart control return
//! [`PlatformError::Unsupported`] with a clear message instead of pretending to
//! work. The full backend (`pfctl` anchors, LaunchAgent/LaunchDaemon, a cache
//! under `~/Library/Caches`) is migration stage 12 and stays behind an engine
//! feasibility gate.

use std::path::{Path, PathBuf};
use std::time::Duration;

use zen_core::hosts;

use crate::traits::{
    Autostart, CaptureConfig, CaptureFirewall, ChildHandle, Firewall, FirewallRule, HostsFile,
    PlatformCapabilities, PlatformError, PlatformSystem, ProcessControl, Result, ServiceControl,
    SpawnSpec,
};
use crate::unix::ProcessManager;

pub struct MacosSystem {
    processes: ProcessManager,
}

impl MacosSystem {
    pub fn new() -> Self {
        Self {
            processes: ProcessManager::new(),
        }
    }
}

impl Default for MacosSystem {
    fn default() -> Self {
        Self::new()
    }
}

fn unsupported(feature: &'static str) -> PlatformError {
    PlatformError::Unsupported {
        platform: "macos",
        feature,
    }
}

impl ProcessControl for MacosSystem {
    fn spawn(&self, spec: &SpawnSpec) -> Result<ChildHandle> {
        self.processes.spawn(spec)
    }

    fn is_alive(&self, child: &ChildHandle) -> bool {
        self.processes.is_alive(child)
    }

    fn terminate(&self, child: &ChildHandle, grace: Duration) -> Result<()> {
        self.processes.terminate(child, grace)
    }

    fn image_running(&self, image: &str) -> Result<bool> {
        self.processes.image_running(image)
    }

    fn kill_image(&self, image: &str) -> Result<()> {
        self.processes.kill_image(image)
    }
}

impl ServiceControl for MacosSystem {
    fn service_exists(&self, _name: &str) -> bool {
        false
    }

    fn service_state(&self, _name: &str) -> Result<String> {
        Err(unsupported("launchd service state"))
    }

    fn service_image_path(&self, _name: &str) -> Result<Option<String>> {
        Err(unsupported("launchd service image"))
    }

    fn stop_service(&self, _name: &str) -> Result<()> {
        Err(unsupported("launchd service stop"))
    }

    fn delete_service(&self, _name: &str) -> Result<()> {
        Err(unsupported("launchd service delete"))
    }

    fn install_service(&self, _name: &str, _definition: &str) -> Result<()> {
        Err(unsupported("launchd service install"))
    }
}

impl Firewall for MacosSystem {
    fn rule_exists(&self, _name: &str) -> Result<bool> {
        Err(unsupported("pfctl firewall rules"))
    }

    fn add_rule(&self, _rule: &FirewallRule) -> Result<()> {
        Err(unsupported("pfctl firewall rules"))
    }

    fn delete_rule(&self, _name: &str) -> Result<()> {
        Err(unsupported("pfctl firewall rules"))
    }
}

impl CaptureFirewall for MacosSystem {
    fn capture_backend(&self) -> &'static str {
        "none"
    }

    fn apply_capture(&self, _config: &CaptureConfig) -> Result<()> {
        Err(unsupported("pfctl capture"))
    }

    fn teardown_capture(&self) -> Result<()> {
        Ok(())
    }

    fn capture_active(&self) -> Result<bool> {
        Ok(false)
    }

    fn queue_in_use(&self, _qnum: u16) -> Result<bool> {
        Ok(false)
    }

    fn check_capture_privileges(&self) -> Result<()> {
        Err(unsupported("pfctl capture privileges"))
    }
}

impl HostsFile for MacosSystem {
    fn hosts_path(&self) -> PathBuf {
        hosts::system_hosts_path()
    }

    fn read_hosts(&self) -> Result<String> {
        let path = self.hosts_path();
        match std::fs::read_to_string(&path) {
            Ok(content) => Ok(content),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(String::new()),
            Err(error) => Err(PlatformError::Io(error)),
        }
    }

    fn write_hosts(&self, content: &str) -> Result<()> {
        std::fs::write(self.hosts_path(), content)?;
        Ok(())
    }
}

impl Autostart for MacosSystem {
    fn is_autostart_enabled(&self) -> Result<bool> {
        Err(unsupported("launchd autostart"))
    }

    fn set_autostart(&self, _enabled: bool, _command: &str) -> Result<bool> {
        Err(unsupported("launchd autostart"))
    }
}

impl PlatformSystem for MacosSystem {
    fn name(&self) -> &'static str {
        "macos"
    }

    fn is_elevated(&self) -> bool {
        crate::unix::is_root()
    }

    fn capabilities(&self) -> PlatformCapabilities {
        PlatformCapabilities {
            runtime_pack: zen_core::paths::LINUX_RUNTIME_PACK,
            engine: zen_core::command::NFQWS2_EXE,
            capture: "none",
            supports_system_service: false,
            supports_user_autostart: false,
        }
    }

    fn runtime_cache_root(&self) -> Result<Option<PathBuf>> {
        Ok(None)
    }

    fn prepare_runtime_directory(&self, _root: &Path) -> Result<()> {
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn capabilities_are_honest_about_the_skeleton() {
        let system = MacosSystem::new();
        let capabilities = system.capabilities();
        assert_eq!(system.name(), "macos");
        assert_eq!(capabilities.capture, "none");
        assert!(!capabilities.supports_system_service);
        assert!(!capabilities.supports_user_autostart);
    }

    #[test]
    fn pfctl_and_launchd_report_unsupported() {
        let system = MacosSystem::new();
        for error in [
            system.add_rule(&FirewallRule {
                name: "zapret".into(),
                direction: "out".into(),
                action: "allow".into(),
                protocol: "tcp".into(),
                remote_ports: "443".into(),
            }),
            system.stop_service("zapret-zen"),
            system
                .set_autostart(true, "/usr/local/bin/zapret-zen")
                .map(|_| ()),
            system.check_capture_privileges(),
        ] {
            assert!(matches!(error, Err(PlatformError::Unsupported { .. })));
        }
        assert_eq!(system.capture_backend(), "none");
    }

    #[test]
    fn hosts_file_is_the_system_one() {
        let system = MacosSystem::new();
        assert_eq!(system.hosts_path(), PathBuf::from("/etc/hosts"));
    }
}
