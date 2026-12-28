//! Netfilter capture controller.
//!
//! Picks `nftables` first and falls back to `iptables`, applies the port plan
//! from migration stage 4 to NFQUEUE, and guarantees teardown:
//!
//! * [`CaptureGuard`] removes the rules when the owner is dropped during
//!   unwinding or a normal error path;
//! * a small `sh` watchdog holds the read end of a pipe. When the sidecar dies
//!   for any reason (including `SIGINT`/`SIGKILL`, where Rust cannot run `Drop`),
//!   the pipe closes, the watchdog kills the engine process group and deletes the
//!   rules. This is what makes `kill -9` leave no table behind.

use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};

use crate::traits::{
    CaptureConfig, CaptureFirewall, Firewall, FirewallRule, PlatformError, Result,
};

use super::iptables::IptablesBackend;
use super::nftables::NftablesBackend;

pub const CAPTURE_MARK: u32 = 0x4000_0000;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CommandOutput {
    pub success: bool,
    pub stdout: String,
    pub stderr: String,
}

impl CommandOutput {
    pub fn ok(stdout: impl Into<String>) -> Self {
        Self {
            success: true,
            stdout: stdout.into(),
            stderr: String::new(),
        }
    }

    pub fn failed(stderr: impl Into<String>) -> Self {
        Self {
            success: false,
            stdout: String::new(),
            stderr: stderr.into(),
        }
    }
}

/// Every OS command goes through this seam so tests can record the generated
/// `nft`/`iptables` invocations without root.
pub trait CommandRunner: Send + Sync {
    fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput>;
}

pub struct SystemCommandRunner;

/// Resolve a bare program name against `PATH` and the standard sbin/bin
/// directories. AppImages launched from a desktop menu often inherit a `PATH`
/// without `/usr/sbin`, where Debian/Ubuntu keep `nft` and `iptables`.
fn resolve_system_program(program: &str) -> String {
    if program.contains('/') {
        return program.to_string();
    }
    let mut directories: Vec<std::path::PathBuf> = Vec::new();
    if let Ok(path) = std::env::var("PATH") {
        for entry in path.split(':') {
            if !entry.is_empty() {
                directories.push(std::path::PathBuf::from(entry));
            }
        }
    }
    for directory in [
        "/usr/sbin",
        "/sbin",
        "/usr/bin",
        "/bin",
        "/usr/local/sbin",
        "/usr/local/bin",
    ] {
        directories.push(std::path::PathBuf::from(directory));
    }
    for directory in directories {
        let candidate = directory.join(program);
        if candidate.is_file() {
            return candidate.to_string_lossy().into_owned();
        }
    }
    program.to_string()
}

impl CommandRunner for SystemCommandRunner {
    fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
        let resolved = resolve_system_program(program);
        let output = Command::new(&resolved)
            .args(args)
            .output()
            .map_err(|error| {
                if error.kind() == std::io::ErrorKind::NotFound {
                    PlatformError::NotFound(program.to_string())
                } else {
                    PlatformError::Io(error)
                }
            })?;
        Ok(CommandOutput {
            success: output.status.success(),
            stdout: String::from_utf8_lossy(&output.stdout).into_owned(),
            stderr: String::from_utf8_lossy(&output.stderr).into_owned(),
        })
    }
}

/// Wraps a runner and appends every command plus its outcome to a log file.
///
/// The capture rules live only inside nftables/iptables, so the exact command
/// sequence and its `stderr` are the only way to see why a queue rule was not
/// installed - which is invisible from the engine log, because `nfqws2` never
/// starts in that case.
pub struct LoggedCommandRunner {
    inner: Arc<dyn CommandRunner>,
    path: std::path::PathBuf,
}

impl LoggedCommandRunner {
    pub fn new(inner: Arc<dyn CommandRunner>, path: impl Into<std::path::PathBuf>) -> Self {
        Self {
            inner,
            path: path.into(),
        }
    }

    fn record(&self, line: &str) {
        use std::io::Write;
        if let Some(parent) = self.path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        if let Ok(mut file) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.path)
        {
            let _ = writeln!(file, "{line}");
        }
    }
}

impl CommandRunner for LoggedCommandRunner {
    fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
        if args.is_empty() {
            self.record(&format!("$ {program}"));
        } else {
            self.record(&format!("$ {program} {}", args.join(" ")));
        }
        let result = self.inner.run(program, args);
        match &result {
            Ok(output) if output.success => self.record("  -> ok"),
            Ok(output) => {
                let stderr = output.stderr.trim();
                let detail = if stderr.is_empty() {
                    output.stdout.trim()
                } else {
                    stderr
                };
                self.record(&format!("  -> failed: {detail}"));
            }
            Err(error) => self.record(&format!("  -> error: {error}")),
        }
        result
    }
}

/// A firewall implementation that owns one NFQUEUE table/chain set.
pub trait FirewallBackend: Send + Sync {
    fn name(&self) -> &'static str;
    fn apply(&self, config: &CaptureConfig) -> Result<()>;
    fn teardown(&self) -> Result<()>;
    fn is_active(&self) -> Result<bool>;
    /// Shell fragment run by the crash watchdog after the owner process dies.
    fn watchdog_teardown_script(&self) -> String;

    fn rule_exists(&self, name: &str) -> Result<bool>;
    fn add_rule(&self, rule: &FirewallRule) -> Result<()>;
    fn delete_rule(&self, name: &str) -> Result<()>;
}

/// Removes the capture rules when dropped.
pub struct CaptureGuard {
    backend: Option<Arc<dyn FirewallBackend>>,
    active: bool,
}

impl CaptureGuard {
    pub fn new(backend: Arc<dyn FirewallBackend>) -> Self {
        Self {
            backend: Some(backend),
            active: true,
        }
    }

    pub fn disarm(&mut self) {
        self.active = false;
        self.backend = None;
    }
}

impl Drop for CaptureGuard {
    fn drop(&mut self) {
        if !self.active {
            return;
        }
        if let Some(backend) = self.backend.take() {
            if let Err(error) = backend.teardown() {
                eprintln!("zapret-zen: capture teardown failed: {error}");
            }
        }
    }
}

struct CleanupWatchdog {
    child: Child,
    pidfile: std::path::PathBuf,
}

impl CleanupWatchdog {
    fn start(teardown: &str) -> Option<Self> {
        let pidfile =
            std::env::temp_dir().join(format!("zapret-zen-capture-{}.pid", std::process::id()));
        let _ = std::fs::remove_file(&pidfile);
        let script = format!(
            "pidfile=\"$1\"\n\
             cat >/dev/null\n\
             if [ -s \"$pidfile\" ]; then\n\
               pid=$(cat \"$pidfile\" 2>/dev/null || true)\n\
               if [ -n \"$pid\" ]; then\n\
                 kill -TERM -- \"-$pid\" 2>/dev/null || true\n\
                 sleep 1\n\
                 kill -KILL -- \"-$pid\" 2>/dev/null || true\n\
               fi\n\
             fi\n\
             rm -f \"$pidfile\"\n\
             {teardown}\n",
        );
        let child = Command::new("sh")
            .arg("-c")
            .arg(script)
            .arg("zapret-zen-watchdog")
            .arg(&pidfile)
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .ok()?;
        Some(Self { child, pidfile })
    }

    fn set_pid(&self, pid: u32) -> Result<()> {
        std::fs::write(&self.pidfile, format!("{pid}\n")).map_err(PlatformError::Io)
    }

    fn cancel(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
        let _ = std::fs::remove_file(&self.pidfile);
    }
}

/// Owns the selected backend and the guard/watchdog that keep the host clean.
pub struct FirewallController {
    runner: Arc<dyn CommandRunner>,
    backend: Mutex<Option<Arc<dyn FirewallBackend>>>,
    guard: Mutex<Option<CaptureGuard>>,
    watchdog: Mutex<Option<CleanupWatchdog>>,
    watchdog_enabled: bool,
}

impl FirewallController {
    pub fn new(runner: Arc<dyn CommandRunner>) -> Self {
        Self {
            runner,
            backend: Mutex::new(None),
            guard: Mutex::new(None),
            watchdog: Mutex::new(None),
            watchdog_enabled: true,
        }
    }

    pub fn new_without_watchdog(runner: Arc<dyn CommandRunner>) -> Self {
        Self {
            runner,
            backend: Mutex::new(None),
            guard: Mutex::new(None),
            watchdog: Mutex::new(None),
            watchdog_enabled: false,
        }
    }

    fn backend(&self) -> Result<Arc<dyn FirewallBackend>> {
        let mut slot = self
            .backend
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        if let Some(backend) = slot.as_ref() {
            return Ok(backend.clone());
        }
        let backend = detect_backend(self.runner.clone())?;
        *slot = Some(backend.clone());
        Ok(backend)
    }

    pub fn backend_name(&self) -> &'static str {
        self.backend()
            .map(|backend| backend.name())
            .unwrap_or("none")
    }

    pub fn apply_capture(&self, config: &CaptureConfig) -> Result<()> {
        let backend = self.backend()?;
        // An apply is always a full replace: drop the old guard without a
        // second teardown, then let the backend delete and recreate its table.
        {
            let mut guard = self
                .guard
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            if let Some(mut previous) = guard.take() {
                previous.disarm();
            }
        }
        // Start the crash watchdog before touching the host: even a partially
        // applied table is cleaned up if this process dies.
        if self.watchdog_enabled {
            let mut watchdog = self
                .watchdog
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            if let Some(mut previous) = watchdog.take() {
                previous.cancel();
            }
            *watchdog = CleanupWatchdog::start(&backend.watchdog_teardown_script());
        }
        backend.apply(config)?;
        let mut guard = self
            .guard
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        *guard = Some(CaptureGuard::new(backend));
        Ok(())
    }

    pub fn teardown_capture(&self) -> Result<()> {
        {
            let mut watchdog = self
                .watchdog
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            if let Some(mut active) = watchdog.take() {
                active.cancel();
            }
        }
        {
            let mut guard = self
                .guard
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            if let Some(mut active) = guard.take() {
                active.disarm();
            }
        }
        // Also clean leftovers from a previous sidecar that died without its
        // watchdog (for example after a package upgrade).
        self.backend()?.teardown()
    }

    pub fn set_capture_pid(&self, pid: u32) -> Result<()> {
        let watchdog = self
            .watchdog
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        match watchdog.as_ref() {
            Some(active) => active.set_pid(pid),
            None => Ok(()),
        }
    }

    pub fn capture_backend(&self) -> &'static str {
        self.backend_name()
    }

    pub fn capture_active(&self) -> Result<bool> {
        self.backend()?.is_active()
    }
}

impl Drop for FirewallController {
    fn drop(&mut self) {
        let _ = self.teardown_capture();
    }
}

pub fn detect_backend(runner: Arc<dyn CommandRunner>) -> Result<Arc<dyn FirewallBackend>> {
    let nftables = NftablesBackend::new(runner.clone());
    if nftables.available() {
        return Ok(Arc::new(nftables));
    }
    let iptables = IptablesBackend::new(runner);
    if iptables.available() {
        return Ok(Arc::new(iptables));
    }
    Err(PlatformError::Unsupported {
        platform: "linux",
        feature: "no capture backend: install nftables or iptables (nfqws2 cannot start without NFQUEUE)",
    })
}

impl Firewall for FirewallController {
    fn rule_exists(&self, name: &str) -> Result<bool> {
        self.backend()?.rule_exists(name)
    }

    fn add_rule(&self, rule: &FirewallRule) -> Result<()> {
        self.backend()?.add_rule(rule)
    }

    fn delete_rule(&self, name: &str) -> Result<()> {
        self.backend()?.delete_rule(name)
    }
}

impl CaptureFirewall for FirewallController {
    fn capture_backend(&self) -> &'static str {
        self.backend_name()
    }

    fn apply_capture(&self, config: &CaptureConfig) -> Result<()> {
        FirewallController::apply_capture(self, config)
    }

    fn teardown_capture(&self) -> Result<()> {
        FirewallController::teardown_capture(self)
    }

    fn capture_active(&self) -> Result<bool> {
        FirewallController::capture_active(self)
    }

    fn queue_in_use(&self, qnum: u16) -> Result<bool> {
        Ok(queue_table()
            .map(|table| queue_number_in_use(&table, qnum))
            .unwrap_or(false))
    }

    fn check_capture_privileges(&self) -> Result<()> {
        super::privileges::require_net_admin()
    }

    fn set_capture_pid(&self, pid: u32) -> Result<()> {
        self.set_capture_pid(pid)
    }
}

fn queue_table() -> Option<String> {
    std::fs::read_to_string("/proc/net/netfilter/nfnetlink_queue").ok()
}

/// `/proc/net/netfilter/nfnetlink_queue` starts each line with the queue number.
pub fn queue_number_in_use(table: &str, qnum: u16) -> bool {
    table.lines().any(|line| {
        line.split_whitespace()
            .next()
            .and_then(|value| value.parse::<u16>().ok())
            == Some(qnum)
    })
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;
    use std::sync::atomic::{AtomicUsize, Ordering};

    use super::*;
    use zen_core::command::CapturePlan;

    use crate::linux::nftables::TABLE;

    #[derive(Default)]
    struct FakeRunner {
        calls: Mutex<Vec<(String, Vec<String>)>>,
        responses: Mutex<HashMap<String, CommandOutput>>,
        active: Mutex<bool>,
    }

    impl FakeRunner {
        fn with_nft() -> Arc<Self> {
            let runner = Arc::new(Self::default());
            runner.respond("nft --version", CommandOutput::ok("nftables v1.0.9"));
            runner
        }

        fn respond(&self, key: &str, output: CommandOutput) {
            self.responses
                .lock()
                .unwrap()
                .insert(key.to_string(), output);
        }

        fn calls(&self) -> Vec<(String, Vec<String>)> {
            self.calls.lock().unwrap().clone()
        }
    }

    impl CommandRunner for FakeRunner {
        fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
            self.calls
                .lock()
                .unwrap()
                .push((program.to_string(), args.to_vec()));
            // Track the `zapret_zen` table lifecycle so `is_active` reflects
            // apply/teardown instead of a static canned reply.
            if program == "nft" {
                let joined = args.join(" ");
                if joined == format!("add table inet {TABLE}") {
                    *self.active.lock().unwrap() = true;
                } else if joined.starts_with(&format!("delete table inet {TABLE}")) {
                    *self.active.lock().unwrap() = false;
                } else if joined == format!("list table inet {TABLE}") {
                    let active = *self.active.lock().unwrap();
                    return Ok(if active {
                        CommandOutput::ok("")
                    } else {
                        CommandOutput::failed("missing")
                    });
                }
            }
            let key = format!("{} {}", program, args.join(" "));
            Ok(self
                .responses
                .lock()
                .unwrap()
                .get(&key)
                .cloned()
                .unwrap_or_else(|| CommandOutput::ok("")))
        }
    }

    fn config() -> CaptureConfig {
        CaptureConfig::new(
            200,
            CapturePlan {
                tcp_out: vec![(80, 80), (443, 443)],
                udp_out: vec![(443, 443)],
                tcp_in: vec![(443, 443)],
                udp_in: vec![],
                raw_parts: vec![],
            },
        )
    }

    #[test]
    fn queue_table_parsing_uses_the_first_column() {
        let table = "    0      0  0 2 65535     0     0        0   0  1\n  200  12345  0 2 65535     0     0        0   0  1\n";
        assert!(queue_number_in_use(table, 200));
        assert!(!queue_number_in_use(table, 201));
        assert!(!queue_number_in_use("", 200));
    }

    #[test]
    fn bare_programs_are_resolved_outside_path() {
        assert_eq!(resolve_system_program("/usr/sbin/nft"), "/usr/sbin/nft");
        let resolved = resolve_system_program("sh");
        assert!(
            std::path::Path::new(&resolved).is_file(),
            "sh must resolve to an existing file: {resolved}"
        );
    }

    #[test]
    fn nftables_is_preferred_and_fallback_is_explicit() {
        let runner = FakeRunner::with_nft();
        let backend = detect_backend(runner.clone()).expect("nft backend");
        assert_eq!(backend.name(), "nftables");

        let no_backend = Arc::new(FakeRunner::default());
        no_backend.respond("nft --version", CommandOutput::failed("missing"));
        no_backend.respond("iptables --version", CommandOutput::failed("missing"));
        let error = match detect_backend(no_backend) {
            Ok(_) => panic!("expected a missing-backend error"),
            Err(error) => error,
        };
        assert!(error.to_string().contains("nftables or iptables"));
    }

    #[test]
    fn iptables_is_used_when_nft_is_missing() {
        let runner = Arc::new(FakeRunner::default());
        runner.respond("nft --version", CommandOutput::failed("missing"));
        runner.respond("iptables --version", CommandOutput::ok("iptables v1.8.9"));
        let backend = detect_backend(runner.clone()).expect("iptables backend");
        assert_eq!(backend.name(), "iptables");
    }

    #[test]
    fn applying_twice_is_idempotent_and_teardown_removes_the_table() {
        let runner = FakeRunner::with_nft();
        let controller = FirewallController::new_without_watchdog(runner.clone());
        controller.apply_capture(&config()).expect("first apply");
        controller.apply_capture(&config()).expect("second apply");
        assert!(controller.capture_active().unwrap());
        controller.teardown_capture().expect("teardown");
        assert!(!controller.capture_active().unwrap());

        let calls = runner.calls();
        let deletes = calls
            .iter()
            .filter(|(program, args)| {
                program == "nft"
                    && args
                        .iter()
                        .map(String::as_str)
                        .collect::<Vec<_>>()
                        .starts_with(&["delete", "table", "inet", TABLE])
            })
            .count();
        // one delete per apply plus the final teardown
        assert_eq!(deletes, 3, "calls: {calls:?}");
        assert!(
            calls
                .iter()
                .any(|(program, args)| program == "nft" && args.iter().any(|arg| arg == "queue"))
        );
    }

    struct CountingBackend {
        teardowns: Arc<AtomicUsize>,
    }

    impl FirewallBackend for CountingBackend {
        fn name(&self) -> &'static str {
            "test"
        }
        fn apply(&self, _config: &CaptureConfig) -> Result<()> {
            Ok(())
        }
        fn teardown(&self) -> Result<()> {
            self.teardowns.fetch_add(1, Ordering::SeqCst);
            Ok(())
        }
        fn is_active(&self) -> Result<bool> {
            Ok(true)
        }
        fn watchdog_teardown_script(&self) -> String {
            "true".to_string()
        }
        fn rule_exists(&self, _name: &str) -> Result<bool> {
            Ok(false)
        }
        fn add_rule(&self, _rule: &FirewallRule) -> Result<()> {
            Ok(())
        }
        fn delete_rule(&self, _name: &str) -> Result<()> {
            Ok(())
        }
    }

    #[test]
    fn drop_guard_calls_teardown() {
        let counter = Arc::new(AtomicUsize::new(0));
        {
            let _guard = CaptureGuard::new(Arc::new(CountingBackend {
                teardowns: counter.clone(),
            }));
        }
        assert_eq!(counter.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn armed_guard_does_not_teardown_twice() {
        let counter = Arc::new(AtomicUsize::new(0));
        let mut guard = CaptureGuard::new(Arc::new(CountingBackend {
            teardowns: counter.clone(),
        }));
        guard.disarm();
        drop(guard);
        assert_eq!(counter.load(Ordering::SeqCst), 0);
    }

    #[test]
    fn ports_are_rendered_as_nft_sets() {
        let spec = config();
        let rendered = crate::linux::nftables::port_set(&spec.plan.tcp_out);
        assert_eq!(rendered, "{80,443}");
        assert_eq!(
            crate::linux::nftables::port_set(&[(1000, 2000)]),
            "{1000-2000}"
        );
    }

    #[test]
    fn logged_runner_records_the_command_and_its_stderr() {
        let log = std::env::temp_dir().join(format!(
            "zen-capture-log-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|value| value.as_nanos())
                .unwrap_or(0)
        ));
        let _ = std::fs::remove_file(&log);

        let mut responses = HashMap::new();
        responses.insert(
            "add rule".to_string(),
            CommandOutput::failed("Error: could not process rule"),
        );
        let runner = LoggedCommandRunner::new(Arc::new(StaticRunner { responses }), log.clone());
        let failed = runner
            .run("nft", &["add".to_string(), "rule".to_string()])
            .unwrap();
        assert!(!failed.success);
        runner.run("nft", &["--version".to_string()]).unwrap();

        let text = std::fs::read_to_string(&log).unwrap();
        assert!(text.contains("$ nft add rule"), "{text}");
        assert!(
            text.contains("-> failed: Error: could not process rule"),
            "{text}"
        );
        assert!(text.contains("$ nft --version\n  -> ok"), "{text}");
        let _ = std::fs::remove_file(log);
    }

    struct StaticRunner {
        responses: HashMap<String, CommandOutput>,
    }

    impl CommandRunner for StaticRunner {
        fn run(&self, _program: &str, args: &[String]) -> Result<CommandOutput> {
            Ok(self
                .responses
                .get(&args.join(" "))
                .cloned()
                .unwrap_or_else(|| CommandOutput::ok("")))
        }
    }
}
