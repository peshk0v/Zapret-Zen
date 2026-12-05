//! macOS backend: host administration behind an engine gate.
//!
//! Upstream `zapret2` does not support macOS, so there is no packet engine and
//! no honest way to install **capture** rules. Everything that needs an engine —
//! [`CaptureFirewall::apply_capture`] and the capture privilege check — is gated
//! behind the [`engine`] feasibility gate and returns
//! [`PlatformError::Unsupported`]. The engine binary name in
//! [`PlatformCapabilities`] is *not* advertised as usable.
//!
//! What is implemented (and tested with a fake command runner):
//! * [`pfctl`] — deterministic `pfctl -a zapret-zen` anchor rules for the
//!   [`Firewall`] trait (`rule_exists`, `add_rule`, `delete_rule`);
//! * [`launchd`] — LaunchAgent/LaunchDaemon install/delete/stop/state and user
//!   autostart via `launchctl bootstrap/bootout/kickstart` with a `load/unload`
//!   fallback, writing to `~/Library/LaunchAgents` (user) or
//!   `/Library/LaunchDaemons` (root);
//! * [`cache`] — `~/Library/Caches/Zapret-Zen`;
//! * [`privileges`] — elevation detection from `id -u`.
//!
//! Shared POSIX process/hosts code comes from [`crate::unix`].

pub mod cache;
pub mod commands;
pub mod engine;
pub mod launchd;
pub mod pfctl;
pub mod privileges;

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use zen_core::hosts;

use crate::traits::{
    Autostart, CaptureConfig, CaptureFirewall, ChildHandle, Firewall, FirewallRule, HostsFile,
    PlatformCapabilities, PlatformError, PlatformSystem, ProcessControl, Result, ServiceControl,
    SpawnSpec,
};
use crate::unix::ProcessManager;

pub use commands::{CommandOutput, CommandRunner, SystemCommandRunner};

pub struct MacosSystem {
    processes: ProcessManager,
    firewall: pfctl::PfctlFirewall,
    service: launchd::LaunchdService,
    autostart: launchd::LaunchdService,
}

impl MacosSystem {
    pub fn new() -> Self {
        Self::with_runner(Arc::new(SystemCommandRunner))
    }

    /// Inject a command runner. Production uses [`Self::new`]; tests use a
    /// recording fake so the generated `pfctl`/`launchctl` commands can be
    /// checked without touching the host. The plist directories still follow the
    /// current HOME.
    pub fn with_runner(runner: Arc<dyn CommandRunner>) -> Self {
        Self {
            processes: ProcessManager::new(),
            firewall: pfctl::PfctlFirewall::with_runner(runner.clone()),
            service: launchd::LaunchdService::new(),
            autostart: launchd::LaunchdService::new_user(),
        }
    }

    /// Test constructor with fully isolated plist directories. The autostart
    /// agent is a user agent under `agents_dir`.
    #[cfg(test)]
    fn test_instance(
        runner: Arc<dyn CommandRunner>,
        agents_dir: &Path,
        daemons_dir: &Path,
    ) -> Self {
        Self {
            processes: ProcessManager::new(),
            firewall: pfctl::PfctlFirewall::with_base_dir(runner.clone(), daemons_dir),
            service: launchd::LaunchdService::with_base(runner.clone(), daemons_dir, "system"),
            autostart: launchd::LaunchdService::with_base(runner, agents_dir, "gui/501"),
        }
    }
}

impl Default for MacosSystem {
    fn default() -> Self {
        Self::new()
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

impl Firewall for MacosSystem {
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

impl CaptureFirewall for MacosSystem {
    fn capture_backend(&self) -> &'static str {
        "none"
    }

    fn apply_capture(&self, _config: &CaptureConfig) -> Result<()> {
        Err(engine::capture_unsupported())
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
        privileges::require_capture_privileges()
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
        // A user agent plist exists once autostart was enabled.
        Ok(self.autostart.plist_path(launchd::AGENT_LABEL).is_file())
    }

    /// Enable by writing a RunAtLoad LaunchAgent, disable by removing it.
    fn set_autostart(&self, enabled: bool, command: &str) -> Result<bool> {
        let path = self.autostart.plist_path(launchd::AGENT_LABEL);
        if enabled {
            let plist = launchd::render_plist(
                launchd::AGENT_LABEL,
                Path::new(command.trim()),
                &[],
                true,
                false,
            );
            if let Some(parent) = path.parent() {
                std::fs::create_dir_all(parent)?;
            }
            std::fs::write(&path, plist)?;
        } else if path.exists() {
            std::fs::remove_file(&path)?;
        }
        Ok(path.is_file())
    }
}

impl PlatformSystem for MacosSystem {
    fn name(&self) -> &'static str {
        "macos"
    }

    fn is_elevated(&self) -> bool {
        privileges::is_elevated()
    }

    fn capabilities(&self) -> PlatformCapabilities {
        PlatformCapabilities {
            runtime_pack: zen_core::paths::LINUX_RUNTIME_PACK,
            engine: zen_core::command::NFQWS2_EXE,
            // No macOS zapret2 build: capture stays off and the engine name is
            // not advertised as usable.
            capture: "none",
            supports_system_service: true,
            supports_user_autostart: true,
        }
    }

    fn runtime_cache_root(&self) -> Result<Option<PathBuf>> {
        let root = cache::ensure_cache_root()?;
        Ok(Some(root))
    }

    fn prepare_runtime_directory(&self, root: &Path) -> Result<()> {
        cache::prepare_runtime_directory(root)
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicU64, Ordering};

    use super::*;

    static COUNTER: AtomicU64 = AtomicU64::new(0);

    fn temp_root(tag: &str) -> PathBuf {
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let root =
            std::env::temp_dir().join(format!("zen-macos-{tag}-{}-{id}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        root
    }

    #[derive(Default)]
    struct FakeRunner {
        calls: std::sync::Mutex<Vec<Vec<String>>>,
    }

    impl CommandRunner for FakeRunner {
        fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
            if program == "pfctl" || program == "launchctl" {
                self.calls.lock().unwrap().push(args.to_vec());
            }
            Ok(CommandOutput::ok(""))
        }
    }

    #[test]
    fn capabilities_reflect_the_engine_gate_and_launchd_support() {
        let system = MacosSystem::new();
        let capabilities = system.capabilities();
        assert_eq!(system.name(), "macos");
        assert_eq!(system.capture_backend(), "none");
        assert!(!engine::engine_supported());
        assert!(capabilities.supports_system_service);
        assert!(capabilities.supports_user_autostart);
    }

    #[test]
    fn driven_capture_stays_unsupported_below_the_gate() {
        let system = MacosSystem::new();
        let error = system
            .apply_capture(&CaptureConfig::new(100, Default::default()))
            .unwrap_err();
        assert!(matches!(error, PlatformError::Unsupported { .. }));
        assert!(error.to_string().contains("macOS"));
        assert!(system.check_capture_privileges().is_err());
        assert_eq!(system.capture_backend(), "none");
    }

    #[test]
    fn firewall_rules_use_the_pfctl_anchor() {
        let runner = Arc::new(FakeRunner::default());
        let root = temp_root("pf");
        let agents = root.join("agents");
        let daemons = root.join("daemons");
        std::fs::create_dir_all(&agents).unwrap();
        std::fs::create_dir_all(&daemons).unwrap();
        let system = MacosSystem::test_instance(runner.clone(), &agents, &daemons);
        system
            .add_rule(&FirewallRule {
                name: "block-quic".into(),
                direction: "out".into(),
                action: "block".into(),
                protocol: "udp".into(),
                remote_ports: "443".into(),
            })
            .unwrap();
        let calls = runner.calls.lock().unwrap().clone();
        assert!(
            calls
                .iter()
                .any(|args| args.windows(2).any(|pair| pair == ["-a", "zapret-zen"]))
        );
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn autostart_writes_and_removes_a_run_at_load_agent() {
        let runner = Arc::new(FakeRunner::default());
        let root = temp_root("autostart");
        let agents = root.join("agents");
        let daemons = root.join("daemons");
        std::fs::create_dir_all(&agents).unwrap();
        std::fs::create_dir_all(&daemons).unwrap();
        let system = MacosSystem::test_instance(runner, &agents, &daemons);

        assert!(!system.is_autostart_enabled().unwrap());
        system
            .set_autostart(true, "/usr/local/bin/zapret-zen-core")
            .unwrap();
        assert!(system.is_autostart_enabled().unwrap());
        let plist = std::fs::read_to_string(agents.join("zapret-zen.plist")).unwrap();
        assert!(plist.contains("<key>RunAtLoad</key>"));
        assert!(plist.contains("<string>/usr/local/bin/zapret-zen-core</string>"));

        system.set_autostart(false, "").unwrap();
        assert!(!system.is_autostart_enabled().unwrap());
        assert!(!agents.join("zapret-zen.plist").exists());
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn cache_root_resolves_under_the_injected_home() {
        // The pure resolver is also covered in `cache::tests`; this asserts the
        // shape the platform reports.
        let home = Path::new("/Users/alice");
        assert_eq!(
            cache::cache_root_for_home(home),
            Path::new("/Users/alice/Library/Caches/Zapret-Zen")
        );
    }

    #[test]
    fn hosts_file_is_the_system_one() {
        let system = MacosSystem::new();
        assert_eq!(system.hosts_path(), PathBuf::from("/etc/hosts"));
    }
}
