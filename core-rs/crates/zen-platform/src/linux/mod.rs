//! Linux implementation of the platform traits.
//!
//! `nfqws2` receives packets from netfilter, so the platform owns three things
//! the Windows backend does not need: a firewall backend (`nftables` first,
//! `iptables` as fallback), a privilege check (`root`/`CAP_NET_ADMIN`), and a
//! cache directory the engine can still read after it drops privileges.

pub mod cache;
pub mod firewall;
pub mod install;
pub mod iptables;
pub mod nftables;
pub mod privileged;
pub mod privileges;
pub mod process;
pub mod service;

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use zen_core::hosts;

use crate::traits::{
    Autostart, CaptureConfig, CaptureFirewall, ChildHandle, Firewall, FirewallRule, HostsFile,
    PlatformCapabilities, PlatformError, PlatformSystem, ProcessControl, Result, ServiceControl,
    SpawnSpec,
};

pub use crate::unix::ProcessManager;
pub use firewall::{CommandOutput, CommandRunner, SystemCommandRunner};

pub struct LinuxSystem {
    processes: ProcessManager,
    firewall: firewall::FirewallController,
    service: service::SystemdService,
}

impl LinuxSystem {
    pub fn new() -> Self {
        Self::with_runner(Arc::new(SystemCommandRunner))
    }

    /// Inject a command runner. Production uses [`Self::new`]; tests use a
    /// recording fake so the generated `nft`/`iptables` commands can be checked
    /// without root.
    pub fn with_runner(runner: Arc<dyn CommandRunner>) -> Self {
        Self {
            processes: ProcessManager::new(),
            firewall: firewall::FirewallController::new(runner.clone()),
            service: service::SystemdService::with_runner(runner),
        }
    }

    /// [`Self::new`] plus a log of every `nft`/`iptables`/`sysctl` invocation,
    /// including the `stderr` of the ones that failed.
    pub fn with_command_log(log_path: PathBuf) -> Self {
        let runner: Arc<dyn CommandRunner> = Arc::new(firewall::LoggedCommandRunner::new(
            Arc::new(SystemCommandRunner),
            log_path,
        ));
        Self::with_runner(runner)
    }
}

impl Default for LinuxSystem {
    fn default() -> Self {
        Self::new()
    }
}

impl ProcessControl for LinuxSystem {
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

impl ServiceControl for LinuxSystem {
    fn service_exists(&self, name: &str) -> bool {
        self.service.service_exists(name)
    }

    fn service_state(&self, name: &str) -> Result<String> {
        self.service.service_state(name)
    }

    fn service_image_path(&self, name: &str) -> Result<Option<String>> {
        self.service.service_image_path(name)
    }

    fn stop_service(&self, name: &str) -> Result<()> {
        self.service.stop_service(name)
    }

    fn delete_service(&self, name: &str) -> Result<()> {
        self.service.delete_service(name)
    }

    fn install_service(&self, name: &str, definition: &str) -> Result<()> {
        self.service.install_service(name, definition)
    }
}

impl Firewall for LinuxSystem {
    fn rule_exists(&self, name: &str) -> Result<bool> {
        self.firewall.rule_exists(name)
    }

    fn add_rule(&self, rule: &FirewallRule) -> Result<()> {
        self.firewall.add_rule(rule)
    }

    fn delete_rule(&self, name: &str) -> Result<()> {
        self.firewall.delete_rule(name)
    }
}

impl CaptureFirewall for LinuxSystem {
    fn capture_backend(&self) -> &'static str {
        self.firewall.capture_backend()
    }

    fn apply_capture(&self, config: &CaptureConfig) -> Result<()> {
        self.firewall.apply_capture(config)
    }

    fn teardown_capture(&self) -> Result<()> {
        self.firewall.teardown_capture()
    }

    fn capture_active(&self) -> Result<bool> {
        self.firewall.capture_active()
    }

    fn queue_in_use(&self, qnum: u16) -> Result<bool> {
        self.firewall.queue_in_use(qnum)
    }

    fn check_capture_privileges(&self) -> Result<()> {
        self.firewall.check_capture_privileges()
    }

    fn set_capture_pid(&self, pid: u32) -> Result<()> {
        self.firewall.set_capture_pid(pid)
    }
}

impl HostsFile for LinuxSystem {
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
        write_hosts_at(&self.hosts_path(), content, privileged::write_hosts)
    }
}

fn write_hosts_at(
    path: &Path,
    content: &str,
    fallback: impl FnOnce(&str) -> std::result::Result<(), String>,
) -> Result<()> {
    match std::fs::write(path, content) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::PermissionDenied => {
            fallback(content).map_err(PlatformError::Other)
        }
        Err(error) => Err(PlatformError::Io(error)),
    }
}

impl Autostart for LinuxSystem {
    fn is_autostart_enabled(&self) -> Result<bool> {
        Ok(service::autostart_path().is_file())
    }

    fn set_autostart(&self, enabled: bool, command: &str) -> Result<bool> {
        service::set_user_autostart(enabled, command)
    }
}

impl PlatformSystem for LinuxSystem {
    fn name(&self) -> &'static str {
        "linux"
    }

    fn is_elevated(&self) -> bool {
        privileges::current().is_root()
    }

    fn capabilities(&self) -> PlatformCapabilities {
        PlatformCapabilities {
            runtime_pack: zen_core::paths::LINUX_RUNTIME_PACK,
            engine: zen_core::command::NFQWS2_EXE,
            capture: "netfilter",
            supports_system_service: true,
            supports_user_autostart: true,
        }
    }

    fn runtime_cache_root(&self) -> Result<Option<PathBuf>> {
        let layout = cache::CacheLayout::for_current()?;
        layout.ensure()?;
        Ok(Some(layout.path().to_path_buf()))
    }

    fn prepare_runtime_directory(&self, root: &Path) -> Result<()> {
        let layout = cache::CacheLayout::for_current()?;
        layout.prepare_tree(root)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn capabilities_match_the_rust_engine() {
        let system = LinuxSystem::new();
        let capabilities = system.capabilities();
        assert_eq!(system.name(), "linux");
        assert_eq!(capabilities.runtime_pack, "zapret2-linux");
        assert_eq!(capabilities.engine, "nfqws2");
        assert_eq!(capabilities.capture, "netfilter");
        assert!(capabilities.supports_system_service);
        assert!(capabilities.supports_user_autostart);
    }

    #[test]
    fn hosts_file_is_the_system_one() {
        let system = LinuxSystem::new();
        assert_eq!(system.hosts_path(), PathBuf::from("/etc/hosts"));
    }

    #[test]
    fn write_hosts_uses_direct_path_when_writable() {
        let root = std::env::temp_dir().join(format!("zen-hosts-direct-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let path = root.join("hosts");
        write_hosts_at(&path, "127.0.0.1 localhost\n", |_| {
            panic!("fallback must not be used for a writable path")
        })
        .unwrap();
        assert_eq!(
            std::fs::read_to_string(&path).unwrap(),
            "127.0.0.1 localhost\n"
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn write_hosts_does_not_fall_back_on_non_permission_error() {
        let root = std::env::temp_dir().join(format!("zen-hosts-not-dir-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let error = write_hosts_at(&root, "x", |_| {
            panic!("fallback must only handle permission errors")
        })
        .unwrap_err();
        assert!(matches!(error, PlatformError::Io(_)), "{error}");
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn write_hosts_falls_back_on_permission_denied() {
        use std::os::unix::fs::PermissionsExt;

        if privileges::current().is_root() {
            return;
        }
        let root = std::env::temp_dir().join(format!("zen-hosts-perm-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let path = root.join("hosts");
        std::fs::write(&path, "old\n").unwrap();
        let mut permissions = std::fs::metadata(&path).unwrap().permissions();
        permissions.set_mode(0o444);
        std::fs::set_permissions(&path, permissions).unwrap();
        let mut seen = String::new();
        write_hosts_at(&path, "1.2.3.4 example.com\n", |content| {
            seen.push_str(content);
            Ok(())
        })
        .unwrap();
        assert_eq!(seen, "1.2.3.4 example.com\n");
        let _ = std::fs::remove_dir_all(&root);
    }
}
