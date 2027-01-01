//! macOS backend: host administration plus `utunws2` packet capture.
//!
//! The capture transport is [`capture`]: a one-shot administrator helper opens
//! `utun`, configures PF `route-to` and starts the zapret2-based `utunws2`
//! engine with BPF reinjection. Host administration remains split across:
//! * [`pfctl`] — deterministic `pfctl -a zapret-zen` anchor rules for the
//!   [`Firewall`] trait (`rule_exists`, `add_rule`, `delete_rule`), including a
//!   managed `/etc/pf.conf` reference, validation, PF enablement and rollback;
//! * [`launchd`] — LaunchAgent/LaunchDaemon install/delete/stop/state/start and
//!   health monitoring via `launchctl`;
//! * [`networking`] — macOS DNS (`networksetup`/`scutil`), routing (`route`),
//!   service availability, Network Extension assessment and a persistent state
//!   journal with restore-on-startup/cleanup;
//! * [`cache`] — `~/Library/Caches/Zapret-Zen`;
//! * [`privileges`] — elevation and admin-group detection from `id`.
//!
//! Shared POSIX process/hosts code comes from [`crate::unix`].

pub mod cache;
pub mod capture;
pub mod commands;
pub mod engine;
pub mod launchd;
pub mod networking;
pub mod pfctl;
pub mod privileges;

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use zen_core::hosts;

use crate::traits::{
    Autostart, CaptureConfig, CaptureFirewall, CaptureLaunchSpec, ChildHandle, Firewall,
    FirewallRule, HostsFile, PlatformCapabilities, PlatformError, PlatformSystem, ProcessControl,
    Result, ServiceControl, SpawnSpec,
};
use crate::unix::ProcessManager;

pub use commands::{CommandOutput, CommandRunner, SystemCommandRunner};
use networking::dns::DnsSnapshot;
use networking::{MacosNetworking, service_health_json};

pub struct MacosSystem {
    processes: ProcessManager,
    runner: Arc<dyn CommandRunner>,
    firewall: Arc<pfctl::PfctlFirewall>,
    service: launchd::LaunchdService,
    autostart: launchd::LaunchdService,
    networking: MacosNetworking,
}

impl MacosSystem {
    pub fn new() -> Self {
        Self::with_runner(Arc::new(SystemCommandRunner))
    }

    /// Inject a command runner. Production uses [`Self::new`]; tests use a
    /// recording fake so the generated `pfctl`/`launchctl`/`networksetup`
    /// commands can be checked without touching the host.
    pub fn with_runner(runner: Arc<dyn CommandRunner>) -> Self {
        let firewall = Arc::new(pfctl::PfctlFirewall::with_runner(runner.clone()));
        let service = if privileges::is_elevated_with(runner.as_ref()) {
            launchd::LaunchdService::with_runner_system(runner.clone())
        } else {
            launchd::LaunchdService::with_runner_user(runner.clone())
        };
        let autostart = launchd::LaunchdService::with_runner_user(runner.clone());
        let networking = MacosNetworking::with_parts(
            runner.clone(),
            MacosNetworking::default_state_file(),
            firewall.clone(),
            service.clone(),
        );
        Self {
            processes: ProcessManager::new(),
            runner,
            firewall,
            service,
            autostart,
            networking,
        }
    }

    /// Test constructor with fully isolated plist directories and networking
    /// state. The autostart agent is a user agent under `agents_dir`.
    #[cfg(test)]
    fn test_instance(
        runner: Arc<dyn CommandRunner>,
        agents_dir: &Path,
        daemons_dir: &Path,
    ) -> Self {
        let root = agents_dir.parent().unwrap_or(agents_dir);
        let anchors = daemons_dir.join("anchors");
        let pf_conf = daemons_dir.join("pf.conf");
        if !pf_conf.exists() {
            let _ = std::fs::write(&pf_conf, "anchor \"com.apple/*\"\n");
        }
        let firewall = Arc::new(pfctl::PfctlFirewall::with_paths(
            runner.clone(),
            &anchors,
            &pf_conf,
            Some(daemons_dir.join("zapret-zen.state.json")),
        ));
        let service = launchd::LaunchdService::with_base(runner.clone(), daemons_dir, "system");
        let autostart = launchd::LaunchdService::with_base(runner.clone(), agents_dir, "gui/501");
        let networking = MacosNetworking::with_parts(
            runner.clone(),
            root.join("networking-state.json"),
            firewall.clone(),
            service.clone(),
        );
        Self {
            processes: ProcessManager::new(),
            runner,
            firewall,
            service,
            autostart,
            networking,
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
        "utun"
    }

    fn apply_capture(&self, _config: &CaptureConfig) -> Result<()> {
        // PF route-to rules can only be installed once the utun engine exists.
        // The supervisor starts them atomically through `launch_capture_engine`.
        Err(PlatformError::Unsupported {
            platform: "macos",
            feature: "standalone PF capture without a running utunws2 engine",
        })
    }

    fn teardown_capture(&self) -> Result<()> {
        // The root watchdog flushes the capture anchor when utunws2 or the app
        // exits; teardown here is deliberately non-destructive because an
        // engine may still be running (e.g. during a failed preflight).
        Ok(())
    }

    fn capture_active(&self) -> Result<bool> {
        self.processes.image_running(zen_core::command::UTUNWS2_EXE)
    }

    fn queue_in_use(&self, _qnum: u16) -> Result<bool> {
        Ok(false)
    }

    fn check_capture_privileges(&self) -> Result<()> {
        privileges::require_capture_privileges()
    }

    fn launch_capture_engine(&self, spec: &CaptureLaunchSpec) -> Result<u32> {
        capture::launch(spec, self.runner.as_ref())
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
        let path = self.hosts_path();
        match std::fs::write(&path, content) {
            Ok(()) => Ok(()),
            Err(error) if error.kind() == std::io::ErrorKind::PermissionDenied => {
                Err(PlatformError::PermissionDenied {
                    operation: "write /etc/hosts".to_string(),
                    detail: format!(
                        "{}: administrator privileges and the macOS privileged helper are required",
                        path.display()
                    ),
                })
            }
            Err(error) => Err(PlatformError::Io(error)),
        }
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
            runtime_pack: zen_core::paths::MACOS_RUNTIME_PACK,
            engine: zen_core::command::UTUNWS2_EXE,
            capture: "utun",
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

    fn network_status(&self) -> Result<serde_json::Value> {
        Ok(self.networking.status())
    }

    fn dns_snapshot(&self) -> Result<serde_json::Value> {
        let snapshot = self.networking.snapshot_dns()?;
        serde_json::to_value(snapshot)
            .map_err(|error| PlatformError::Other(format!("serialize macOS DNS snapshot: {error}")))
    }

    fn dns_apply(
        &self,
        snapshot: &serde_json::Value,
        ipv4: &[String],
        ipv6: &[String],
    ) -> Result<()> {
        let parsed: DnsSnapshot = serde_json::from_value(snapshot.clone()).map_err(|error| {
            PlatformError::Other(format!("invalid macOS DNS snapshot: {error}"))
        })?;
        self.networking.apply_dns_with_snapshot(&parsed, ipv4, ipv6)
    }

    fn dns_restore(&self, snapshot: &serde_json::Value) -> Result<()> {
        let parsed: DnsSnapshot = serde_json::from_value(snapshot.clone()).map_err(|error| {
            PlatformError::Other(format!("invalid macOS DNS snapshot: {error}"))
        })?;
        self.networking.restore_dns_snapshot(&parsed)
    }

    fn dns_reset(&self) -> Result<()> {
        self.networking.reset_dns()
    }

    fn dns_flush_cache(&self) -> Result<()> {
        self.networking.flush_dns_cache()
    }

    fn dns_restore_pending(&self) -> Result<()> {
        self.networking.restore_dns()
    }

    fn dns_journal_active(&self) -> Result<bool> {
        self.networking.dns_applied()
    }

    fn restore_pending_network_state(&self) -> Result<bool> {
        self.networking.restore_pending()
    }

    fn cleanup_network_state(&self) -> Result<()> {
        self.networking.cleanup()
    }

    fn network_component_health(&self, name: &str) -> Result<serde_json::Value> {
        let health = self.networking.component_health(name)?;
        Ok(service_health_json(&health))
    }

    fn start_network_component(&self, name: &str) -> Result<serde_json::Value> {
        let health = self.networking.start_component(name)?;
        Ok(service_health_json(&health))
    }

    fn stop_network_component(&self, name: &str) -> Result<serde_json::Value> {
        let health = self.networking.stop_component(name)?;
        Ok(service_health_json(&health))
    }
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;
    use std::sync::Mutex;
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
        responses: Mutex<HashMap<String, CommandOutput>>,
    }

    impl FakeRunner {
        fn respond(&self, key: &str, output: CommandOutput) {
            self.responses
                .lock()
                .unwrap()
                .insert(key.to_string(), output);
        }
    }

    impl CommandRunner for FakeRunner {
        fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
            if program == "pfctl" || program == "launchctl" || program == "networksetup" {
                self.calls.lock().unwrap().push(args.to_vec());
            }
            let key = format!("{program} {}", args.join(" "));
            Ok(self
                .responses
                .lock()
                .unwrap()
                .get(&key)
                .cloned()
                .unwrap_or_else(|| CommandOutput::ok("")))
        }
    }

    #[test]
    fn capabilities_advertise_utun_capture_and_launchd_support() {
        let system = MacosSystem::new();
        let capabilities = system.capabilities();
        assert_eq!(system.name(), "macos");
        assert_eq!(system.capture_backend(), "utun");
        assert!(engine::engine_supported());
        assert_eq!(
            capabilities.runtime_pack,
            zen_core::paths::MACOS_RUNTIME_PACK
        );
        assert_eq!(capabilities.engine, zen_core::command::UTUNWS2_EXE);
        assert_eq!(capabilities.capture, "utun");
        assert!(capabilities.supports_system_service);
        assert!(capabilities.supports_user_autostart);
    }

    #[test]
    fn standalone_capture_waits_for_the_utun_engine_launch() {
        let system = MacosSystem::new();
        let error = system
            .apply_capture(&CaptureConfig::new(100, Default::default()))
            .unwrap_err();
        assert!(matches!(error, PlatformError::Unsupported { .. }));
        assert!(error.to_string().contains("utunws2"));
        assert!(system.check_capture_privileges().is_ok());
        assert_eq!(system.capture_backend(), "utun");
    }

    #[test]
    fn firewall_rules_use_the_pfctl_anchor() {
        let runner = Arc::new(FakeRunner::default());
        let root = temp_root("pf");
        let agents = root.join("agents");
        let daemons = root.join("daemons");
        std::fs::create_dir_all(&agents).unwrap();
        std::fs::create_dir_all(&daemons).unwrap();
        runner.respond("pfctl -s info", CommandOutput::ok("Status: Enabled\n"));
        runner.respond("pfctl -sr", CommandOutput::ok("anchor \"zapret-zen\"\n"));
        runner.respond(
            "pfctl -a zapret-zen -sr",
            CommandOutput::ok("label \"zapret-zen:block-quic\"\n"),
        );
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

    #[test]
    fn network_status_and_dns_trait_methods_are_wired_through_the_fake_runner() {
        let runner = Arc::new(FakeRunner::default());
        let root = temp_root("netstatus");
        let agents = root.join("agents");
        let daemons = root.join("daemons");
        std::fs::create_dir_all(&agents).unwrap();
        std::fs::create_dir_all(&daemons).unwrap();
        runner.respond("id -u", CommandOutput::ok("501\n"));
        runner.respond("id -Gn", CommandOutput::ok("staff admin\n"));
        runner.respond("sw_vers -productVersion", CommandOutput::ok("15.1\n"));
        runner.respond(
            "systemextensionsctl list",
            CommandOutput::ok("0 extension(s)\n"),
        );
        runner.respond(
            "networksetup -listallnetworkservices",
            CommandOutput::ok(
                "An asterisk (*) denotes that a network service is disabled.\nWi-Fi\n*Thunderbolt Bridge\n",
            ),
        );
        runner.respond(
            "networksetup -listnetworkserviceorder",
            CommandOutput::ok("(1) Wi-Fi\n(Hardware Port: Wi-Fi, Device: en0)\n"),
        );
        runner.respond(
            "networksetup -getdnsservers Wi-Fi",
            CommandOutput::ok("There aren't any DNS Servers set on Wi-Fi.\n"),
        );
        runner.respond(
            "scutil --dns",
            CommandOutput::ok("resolver #1\n  nameserver[0] : 192.168.1.1\n"),
        );
        runner.respond(
            "route -n get default",
            CommandOutput::ok(
                "route to: default\ndestination: default\ngateway: 192.168.1.1\ninterface: en0\n",
            ),
        );
        runner.respond(
            "route -n get -inet6 default",
            CommandOutput::failed("not in table"),
        );
        runner.respond(
            "ifconfig en0",
            CommandOutput::ok(
                "flags=8863<UP,BROADCAST> status: active\ninet 192.168.1.10 netmask 0xffffff00\n",
            ),
        );
        runner.respond("pfctl -s info", CommandOutput::ok("Status: Enabled\n"));
        runner.respond("pfctl -sr", CommandOutput::ok("anchor \"zapret-zen\"\n"));
        let system = MacosSystem::test_instance(runner, &agents, &daemons);

        let status = system.network_status().unwrap();
        assert_eq!(status["platform"], "macos");
        assert_eq!(status["supported"], true);
        assert_eq!(status["capabilities"]["packet_capture"], "utun");
        assert_eq!(
            status["capabilities"]["transparent_proxy"],
            "network-extension-required"
        );
        assert_eq!(
            status["detection"]["arch"],
            networking::MacosArch::parse(std::env::consts::ARCH).as_str()
        );
        assert_eq!(status["admin_group"], true);
        assert_eq!(
            status["network_extension"]["requirements"]["paid_developer_program_membership"],
            true
        );
        assert_eq!(status["service_availability"][0]["available"], true);

        let snapshot = system.dns_snapshot().unwrap();
        assert_eq!(snapshot["backend"], "networksetup");
        assert_eq!(snapshot["services"][0]["service"], "Wi-Fi");
        assert_eq!(snapshot["services"][0]["ipv4"], serde_json::json!([]));

        // No journal exists: restore is a clean no-op for the cleanup hook.
        assert!(!system.restore_pending_network_state().unwrap_or(false));
        system.cleanup_network_state().unwrap();
        let _ = std::fs::remove_dir_all(root);
    }
}
