//! `pfctl` anchor firewall rules for macOS.
//!
//! A dedicated anchor (`zapret-zen`) holds Zapret Zen's own rules, separate from
//! the host firewall policy. Rules are rendered deterministically from a
//! [`FirewallRule`] and loaded with `pfctl -a zapret-zen -f <file>`, flushed with
//! `pfctl -a zapret-zen -F all`, and probed with `pfctl -a zapret-zen -sr`.
//!
//! This is the host firewall surface only. Actual packet *capture* for the
//! engine stays behind the [`super::engine`] gate and returns `Unsupported` —
//! `pfctl` alone cannot reproduce the Linux NFQUEUE engine without a macOS
//! `zapret2` build.

use std::path::PathBuf;
use std::sync::Arc;

use crate::traits::{Firewall, FirewallRule, PlatformError, Result};

use super::commands::{CommandOutput, CommandRunner, SystemCommandRunner};

const ANCHOR: &str = "zapret-zen";

/// A `pfctl` firewall controller scoped to the `zapret-zen` anchor.
///
/// The base directory where the anchor rules file is written is injectable so
/// tests never touch `/etc/pf.conf` or a real anchor.
pub struct PfctlFirewall {
    runner: Arc<dyn CommandRunner>,
    base_dir: PathBuf,
}

impl PfctlFirewall {
    pub fn new() -> Self {
        Self::with_runner(Arc::new(SystemCommandRunner))
    }

    pub fn with_runner(runner: Arc<dyn CommandRunner>) -> Self {
        Self {
            runner,
            base_dir: super::cache::runtime_cache_root().unwrap_or_default(),
        }
    }

    /// Test/portable constructor: keep the anchor file under an explicit root.
    pub fn with_base_dir(runner: Arc<dyn CommandRunner>, base_dir: impl Into<PathBuf>) -> Self {
        Self {
            runner,
            base_dir: base_dir.into(),
        }
    }

    fn rules_file(&self) -> PathBuf {
        self.base_dir.join(format!("{ANCHOR}.rules"))
    }

    fn run(&self, program: &str, args: &[&str]) -> Result<CommandOutput> {
        let args: Vec<String> = args.iter().map(|value| value.to_string()).collect();
        self.runner.run(program, &args)
    }

    fn run_ok(&self, args: &[&str]) -> Result<()> {
        let output = self.run("pfctl", args)?;
        if output.success {
            return Ok(());
        }
        Err(PlatformError::Other(format!(
            "pfctl {} failed: {}",
            args.join(" "),
            output.stderr.trim()
        )))
    }

    fn run_ignore(&self, args: &[&str]) {
        let _ = self.run("pfctl", args);
    }

    /// Load the current anchor file into the `zapret-zen` anchor. The anchor is
    /// flushed first so the file is the full contents, not an append.
    fn load_rules_file(&self) -> Result<()> {
        std::fs::create_dir_all(&self.base_dir)?;
        self.run_ignore(&["-a", ANCHOR, "-F", "all"]);
        self.run_ok(&["-a", ANCHOR, "-f", &self.rules_file().to_string_lossy()])
    }
}

impl Default for PfctlFirewall {
    fn default() -> Self {
        Self::new()
    }
}

/// Render a host firewall rule as one deterministic pf line.
///
/// Example for `{name:"zapret-zen:block-quic", direction:"out", action:"block",
/// protocol:"udp", remote_ports:"443,8443"}`:
///
/// ```text
/// block drop out proto udp from any to any port { 443, 8443 } label "zapret-zen:block-quic"
/// ```
///
/// The trailing `label` is the identity used by [`rule_exists`]; it is unique
/// for the rule and survives the paren-free, deterministic rendering.
pub fn render_rule(rule: &FirewallRule) -> Result<String> {
    let direction = match rule.direction.trim().to_ascii_lowercase().as_str() {
        "in" => "in",
        "out" => "out",
        other => {
            return Err(PlatformError::Other(format!(
                "unsupported pf rule direction: {other}"
            )));
        }
    };
    let protocol = match rule.protocol.trim().to_ascii_lowercase().as_str() {
        "tcp" => "tcp",
        "udp" => "udp",
        other => {
            return Err(PlatformError::Other(format!(
                "unsupported pf rule protocol: {other}"
            )));
        }
    };
    let action =
        if rule.action.eq_ignore_ascii_case("block") || rule.action.eq_ignore_ascii_case("drop") {
            "block drop"
        } else {
            "pass"
        };
    let ports = normalize_ports(&rule.remote_ports)?;
    let label = sanitize_label(&rule.name);
    Ok(format!(
        "{action} {direction} proto {protocol} from any to any port {ports} label \"{label}\""
    ))
}

/// Normalise a comma-separated port list to a single pf `port` token.
///
/// A single port stays bare (`443`); several ports or ranges are wrapped in a
/// pf set (`{ 80, 443-8443 }`) so the reference is unambiguous.
fn normalize_ports(raw: &str) -> Result<String> {
    let items: Vec<&str> = raw
        .split(',')
        .map(str::trim)
        .filter(|item| !item.is_empty())
        .collect();
    if items.is_empty() {
        return Err(PlatformError::Other(
            "firewall rule has no remote ports".to_string(),
        ));
    }
    for item in &items {
        for part in item.split('-') {
            if part.is_empty() || !part.chars().all(|ch| ch.is_ascii_digit()) {
                return Err(PlatformError::Other(format!("invalid pf port: {item}")));
            }
        }
    }
    if items.len() == 1 {
        Ok(items[0].to_string())
    } else {
        Ok(format!("{{ {} }}", items.join(", ")))
    }
}

/// Visible label matching what `pfctl -sr` prints. A label may not contain a
/// quote; spaces are collapsed to dashes so the identifier stays copy-pasteable.
fn sanitize_label(rule_name: &str) -> String {
    const PREFIX: &str = "zapret-zen:";
    if rule_name.is_empty() {
        return PREFIX.trim_end_matches(':').to_string();
    }
    let cleaned: String = rule_name
        .trim()
        .chars()
        .map(|ch| if ch == '"' { '-' } else { ch })
        .collect::<String>()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join("-");
    if cleaned.to_ascii_lowercase().starts_with(PREFIX) {
        return cleaned;
    }
    format!("{PREFIX}{cleaned}")
}

impl Firewall for PfctlFirewall {
    fn rule_exists(&self, name: &str) -> Result<bool> {
        let label = sanitize_label(name);
        let output = self.run("pfctl", &["-a", ANCHOR, "-sr"])?;
        Ok(output.success && output.stdout.contains(&label))
    }

    fn add_rule(&self, rule: &FirewallRule) -> Result<()> {
        let line = render_rule(rule)?;
        std::fs::create_dir_all(&self.base_dir)?;
        std::fs::write(self.rules_file(), format!("{line}\n"))?;
        self.load_rules_file()
    }

    fn delete_rule(&self, _name: &str) -> Result<()> {
        // The anchor is single-purpose: flush every rule owned by Zapret Zen.
        let _ = std::fs::remove_file(self.rules_file());
        self.run_ignore(&["-a", ANCHOR, "-F", "all"]);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;
    use std::sync::Mutex;
    use std::sync::atomic::{AtomicU64, Ordering};

    use super::*;

    static COUNTER: AtomicU64 = AtomicU64::new(0);

    fn temp_base(tag: &str) -> PathBuf {
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let path =
            std::env::temp_dir().join(format!("zen-pfctl-{tag}-{}-{id}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(&path).unwrap();
        path
    }

    #[derive(Default)]
    struct FakeRunner {
        calls: Mutex<Vec<Vec<String>>>,
        responses: Mutex<HashMap<String, CommandOutput>>,
    }

    impl FakeRunner {
        fn calls(&self) -> Vec<Vec<String>> {
            self.calls.lock().unwrap().clone()
        }
    }

    impl CommandRunner for FakeRunner {
        fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
            if program != "pfctl" {
                return Ok(CommandOutput::ok(""));
            }
            self.calls.lock().unwrap().push(args.to_vec());
            let key = args.join(" ");
            Ok(self
                .responses
                .lock()
                .unwrap()
                .get(&key)
                .cloned()
                .unwrap_or_else(|| CommandOutput::ok("")))
        }
    }

    fn sample_rule() -> FirewallRule {
        FirewallRule {
            name: "zapret-zen:block-quic".into(),
            direction: "out".into(),
            action: "block".into(),
            protocol: "udp".into(),
            remote_ports: "443,8443".into(),
        }
    }

    #[test]
    fn rule_rendering_is_deterministic_and_identifiable() {
        let line = render_rule(&sample_rule()).unwrap();
        assert_eq!(
            line,
            "block drop out proto udp from any to any port { 443, 8443 } \
             label \"zapret-zen:block-quic\""
        );
    }

    #[test]
    fn single_port_and_allow_actions_render_without_a_set() {
        let line = render_rule(&FirewallRule {
            name: "allow-https".into(),
            direction: "in".into(),
            action: "allow".into(),
            protocol: "tcp".into(),
            remote_ports: "443".into(),
        })
        .unwrap();
        assert_eq!(
            line,
            "pass in proto tcp from any to any port 443 label \"zapret-zen:allow-https\""
        );
    }

    #[test]
    fn invalid_direction_and_protocol_are_refused() {
        let bad = FirewallRule {
            name: "bad".into(),
            direction: "sideways".into(),
            action: "pass".into(),
            protocol: "esp".into(),
            remote_ports: "443".into(),
        };
        assert!(matches!(render_rule(&bad), Err(PlatformError::Other(_))));
    }

    #[test]
    fn empty_ports_are_rejected() {
        let error = render_rule(&FirewallRule {
            name: "empty".into(),
            direction: "out".into(),
            action: "pass".into(),
            protocol: "tcp".into(),
            remote_ports: " , ".into(),
        })
        .unwrap_err();
        assert!(error.to_string().contains("no remote ports"));
    }

    #[test]
    fn rule_labels_resist_whitespace_and_quotes() {
        assert_eq!(
            sanitize_label(" Zapret Zen  Block "),
            "zapret-zen:Zapret-Zen-Block"
        );
        assert_eq!(sanitize_label("a\"b"), "zapret-zen:a-b");
        assert_eq!(sanitize_label(""), "zapret-zen");
    }

    #[test]
    fn add_rule_loads_the_anchor_and_rule_exists_probes_it() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_base("add");
        let firewall = PfctlFirewall::with_base_dir(runner.clone(), &dir);
        runner
            .responses
            .lock()
            .unwrap()
            .insert("-a zapret-zen -sr".to_string(), CommandOutput::ok(""));

        firewall.add_rule(&sample_rule()).unwrap();
        let calls = runner.calls();
        assert!(
            calls
                .iter()
                .any(|args| args.join(" ") == format!("-a {ANCHOR} -F all"))
        );
        assert!(calls.iter().any(|args| {
            args.iter()
                .any(|arg| arg == &dir.join("zapret-zen.rules").to_string_lossy().into_owned())
        }));

        // A rule present in the `-sr` output is found by its label.
        runner.responses.lock().unwrap().insert(
            "-a zapret-zen -sr".to_string(),
            CommandOutput::ok("label \"zapret-zen:block-quic\" counters..."),
        );
        assert!(firewall.rule_exists("zapret-zen:block-quic").unwrap());
        assert!(!firewall.rule_exists("zapret-zen:other").unwrap());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn delete_rule_flushes_the_anchor_and_removes_the_file() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_base("delete");
        let firewall = PfctlFirewall::with_base_dir(runner.clone(), &dir);
        let file = dir.join("zapret-zen.rules");
        std::fs::write(&file, "block drop out\n").unwrap();

        firewall.delete_rule("whatever").unwrap();
        assert!(!file.exists());
        let calls = runner.calls();
        assert!(
            calls
                .iter()
                .any(|args| args.join(" ") == format!("-a {ANCHOR} -F all"))
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    /// Anchor rules are scoped to a dedicated name that does not collide with
    /// the host policy.
    #[test]
    fn anchor_name_is_zapret_zen_scoped() {
        assert_eq!(ANCHOR, "zapret-zen");
    }
}
