//! `pfctl` anchor firewall rules for macOS.
//!
//! A dedicated anchor (`zapret-zen`) holds Zapret Zen's own rules, separate from
//! the host firewall policy. Loading rules into an anchor is only effective when
//! the active main ruleset references that anchor; the implementation therefore
//! manages a small marked block in `/etc/pf.conf` (with backup and rollback),
//! validates the candidate with `pfctl -n -f` before touching the real file,
//! reloads the ruleset, loads the anchor, enables PF only when it was disabled,
//! and verifies the result. Restoring removes the block, reloads the original
//! ruleset, disables PF again only when this module enabled it and flushes the
//! anchor.
//!
//! This is the host firewall surface only. Actual packet *capture* for the
//! engine stays behind the [`super::engine`] gate and returns `Unsupported` —
//! `pfctl` alone cannot reproduce the Linux NFQUEUE engine without a macOS
//! `zapret2` build.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use serde::{Deserialize, Serialize};

use crate::traits::{Firewall, FirewallRule, PlatformError, Result};

use super::commands::{
    CommandOutput, CommandRunner, SystemCommandRunner, classify_failure, io_error,
    write_file_atomic,
};

const ANCHOR: &str = "zapret-zen";
pub const DEFAULT_ANCHORS_DIR: &str = "/etc/pf.anchors";
pub const DEFAULT_PF_CONF: &str = "/etc/pf.conf";
const STATE_VERSION: u32 = 1;
const STATE_FILE_NAME: &str = "zapret-zen.state.json";
const PF_CONF_BEGIN: &str = "# BEGIN Zapret-Zen managed block";
const PF_CONF_END: &str = "# END Zapret-Zen managed block";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct PfStatus {
    pub enabled: bool,
    pub anchor_referenced: bool,
    pub managed_block_present: bool,
    pub rules_file_present: bool,
    pub pending_restore: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
struct PfManagedState {
    version: u32,
    pf_conf_modified: bool,
    pf_conf_path: String,
    pf_conf_original: String,
    pf_enabled_before: Option<bool>,
    pf_enabled_by_us: bool,
    anchor_referenced_by_us: bool,
}

/// A `pfctl` firewall controller scoped to the `zapret-zen` anchor.
///
/// The base directory, `/etc/pf.conf` path and state file are injectable so
/// tests never touch the real host firewall.
pub struct PfctlFirewall {
    runner: Arc<dyn CommandRunner>,
    base_dir: PathBuf,
    pf_conf_path: PathBuf,
    state_file: PathBuf,
}

impl PfctlFirewall {
    pub fn new() -> Self {
        Self::with_paths(
            Arc::new(SystemCommandRunner),
            PathBuf::from(DEFAULT_ANCHORS_DIR),
            PathBuf::from(DEFAULT_PF_CONF),
            None,
        )
    }

    pub fn with_runner(runner: Arc<dyn CommandRunner>) -> Self {
        Self::with_paths(
            runner,
            PathBuf::from(DEFAULT_ANCHORS_DIR),
            PathBuf::from(DEFAULT_PF_CONF),
            None,
        )
    }

    /// Test/portable constructor: keep rules, PF config copy and state under an
    /// explicit root (`<base_dir>/pf.conf`).
    pub fn with_base_dir(runner: Arc<dyn CommandRunner>, base_dir: impl Into<PathBuf>) -> Self {
        let base = base_dir.into();
        let pf_conf = base.join("pf.conf");
        let state = base.join(STATE_FILE_NAME);
        Self::with_paths(runner, base, pf_conf, Some(state))
    }

    pub fn with_paths(
        runner: Arc<dyn CommandRunner>,
        base_dir: impl Into<PathBuf>,
        pf_conf_path: impl Into<PathBuf>,
        state_file: Option<PathBuf>,
    ) -> Self {
        let base = base_dir.into();
        let state_file = state_file.unwrap_or_else(|| base.join(STATE_FILE_NAME));
        Self {
            runner,
            base_dir: base,
            pf_conf_path: pf_conf_path.into(),
            state_file,
        }
    }

    fn rules_file(&self) -> PathBuf {
        self.base_dir.join(format!("{ANCHOR}.rules"))
    }

    fn run(&self, program: &str, args: &[&str]) -> Result<CommandOutput> {
        let args: Vec<String> = args.iter().map(|value| value.to_string()).collect();
        self.runner.run(program, &args)
    }

    fn run_pfctl(&self, args: &[&str]) -> Result<CommandOutput> {
        self.run("pfctl", args)
    }

    fn query_enabled(&self) -> Result<bool> {
        let output = self.run_pfctl(&["-s", "info"])?;
        if !output.success {
            return Err(classify_failure("pfctl -s info", &output));
        }
        parse_pf_enabled(&output.stdout).ok_or_else(|| {
            PlatformError::Other(
                "cannot determine PF state from `pfctl -s info` output".to_string(),
            )
        })
    }

    fn query_anchor_referenced(&self) -> Result<bool> {
        let output = self.run_pfctl(&["-sr"])?;
        if !output.success {
            return Err(classify_failure("pfctl -sr", &output));
        }
        Ok(parse_anchor_referenced(&output.stdout))
    }

    fn read_pf_conf(&self) -> Result<String> {
        std::fs::read_to_string(&self.pf_conf_path)
            .map_err(|error| io_error("read /etc/pf.conf", &self.pf_conf_path, error))
    }

    fn validate_candidate(&self, content: &str) -> Result<()> {
        let candidate = self.base_dir.join("pf.conf.candidate");
        write_file_atomic(&candidate, content, "write PF candidate")?;
        let candidate_arg = candidate.to_string_lossy().into_owned();
        let output = self.run_pfctl(&["-n", "-f", candidate_arg.as_str()]);
        let _ = std::fs::remove_file(&candidate);
        let output = output?;
        if !output.success {
            return Err(classify_failure("pfctl -n -f <candidate>", &output));
        }
        let combined = format!("{}\n{}", output.stdout, output.stderr).to_ascii_lowercase();
        if combined.contains("syntax error") || combined.contains("error:") {
            return Err(PlatformError::Other(format!(
                "pfctl rejected the candidate /etc/pf.conf: {}",
                combined.trim()
            )));
        }
        Ok(())
    }

    fn load_state(&self) -> Result<Option<PfManagedState>> {
        let text = match std::fs::read_to_string(&self.state_file) {
            Ok(text) => text,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(io_error("read PF state", &self.state_file, error)),
        };
        let state: PfManagedState = serde_json::from_str(&text).map_err(|error| {
            PlatformError::Other(format!(
                "corrupt PF state file {}: {error}",
                self.state_file.display()
            ))
        })?;
        if state.version != STATE_VERSION {
            return Err(PlatformError::Other(format!(
                "unsupported PF state version {}",
                state.version
            )));
        }
        Ok(Some(state))
    }

    fn save_state(&self, state: &PfManagedState) -> Result<()> {
        let mut state = state.clone();
        state.version = STATE_VERSION;
        let payload = serde_json::to_string_pretty(&state)
            .map_err(|error| PlatformError::Other(format!("serialize PF state: {error}")))?;
        write_file_atomic(&self.state_file, &payload, "save PF state")
    }

    fn clear_state(&self) -> Result<()> {
        match std::fs::remove_file(&self.state_file) {
            Ok(()) => Ok(()),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
            Err(error) => Err(io_error("remove PF state", &self.state_file, error)),
        }
    }

    /// Current PF status (enabled, anchor reference, rules file, pending state).
    pub fn status(&self) -> Result<PfStatus> {
        let enabled = self.query_enabled()?;
        let anchor_referenced = self.query_anchor_referenced()?;
        let managed_block_present = self
            .pf_conf_path
            .is_file()
            .then(|| self.read_pf_conf().ok())
            .flatten()
            .and_then(|content| managed_block_range(&content).ok().flatten())
            .is_some();
        Ok(PfStatus {
            enabled,
            anchor_referenced,
            managed_block_present,
            rules_file_present: self.rules_file().is_file(),
            pending_restore: self.state_file.is_file(),
        })
    }

    /// Restore the managed PF state saved by an earlier run. Returns `true` when
    /// a state file existed and was restored.
    pub fn restore_pending_state(&self) -> Result<bool> {
        match self.load_state()? {
            Some(state) => {
                self.restore_managed_state(&state)?;
                Ok(true)
            }
            None => Ok(false),
        }
    }

    fn restore_managed_state(&self, state: &PfManagedState) -> Result<()> {
        let mut errors = Vec::new();
        match self.run_pfctl(&["-a", ANCHOR, "-F", "all"]) {
            Ok(output) if output.success => {}
            Ok(output) => errors
                .push(classify_failure(&format!("pfctl -a {ANCHOR} -F all"), &output).to_string()),
            Err(error) => errors.push(error.to_string()),
        }
        match std::fs::remove_file(self.rules_file()) {
            Ok(()) => {}
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => errors
                .push(io_error("remove PF anchor rules", &self.rules_file(), error).to_string()),
        }
        if state.pf_conf_modified {
            if let Err(error) = write_file_atomic(
                &self.pf_conf_path,
                &state.pf_conf_original,
                "restore /etc/pf.conf",
            ) {
                errors.push(error.to_string());
            } else {
                let pf_conf = self.pf_conf_path.to_string_lossy().into_owned();
                match self.run_pfctl(&["-f", pf_conf.as_str()]) {
                    Ok(output) if output.success => {}
                    Ok(output) => {
                        errors.push(classify_failure("pfctl -f /etc/pf.conf", &output).to_string())
                    }
                    Err(error) => errors.push(error.to_string()),
                }
            }
        }
        if state.pf_enabled_by_us {
            match self.run_pfctl(&["-d"]) {
                Ok(output) if output.success => {}
                Ok(output) => {
                    errors.push(classify_failure("pfctl -d", &output).to_string());
                }
                Err(error) => errors.push(error.to_string()),
            }
        }
        if errors.is_empty() {
            self.clear_state()?;
            Ok(())
        } else {
            Err(PlatformError::Other(format!(
                "PF restore failed: {}",
                errors.join("; ")
            )))
        }
    }
}

impl Default for PfctlFirewall {
    fn default() -> Self {
        Self::new()
    }
}

/// Parse the enabled/disabled line of `pfctl -s info`.
pub fn parse_pf_enabled(stdout: &str) -> Option<bool> {
    for raw in stdout.lines() {
        let line = raw.trim().to_ascii_lowercase();
        if let Some(rest) = line.strip_prefix("status:") {
            let value = rest.trim();
            if value.starts_with("enabled") {
                return Some(true);
            }
            if value.starts_with("disabled") {
                return Some(false);
            }
        }
    }
    None
}

/// True when the main ruleset has an `anchor "zapret-zen"` reference.
pub fn parse_anchor_referenced(stdout: &str) -> bool {
    let needle = format!("\"{ANCHOR}\"");
    stdout.lines().any(|line| {
        let trimmed = line.trim();
        trimmed
            .strip_prefix("anchor")
            .is_some_and(|rest| rest.contains(&needle))
    })
}

fn managed_block(rules_path: &Path) -> Result<String> {
    let path = rules_path.to_string_lossy();
    if path.contains('"') || path.contains('\n') || path.contains('\r') {
        return Err(PlatformError::Other(format!(
            "PF anchor rules path contains unsupported characters: {path}"
        )));
    }
    Ok(format!(
        "{PF_CONF_BEGIN}\nanchor \"{ANCHOR}\"\nload anchor \"{ANCHOR}\" from \"{path}\"\n{PF_CONF_END}"
    ))
}

fn managed_block_range(content: &str) -> Result<Option<(usize, usize)>> {
    let begin = content.find(PF_CONF_BEGIN);
    let end = content.find(PF_CONF_END);
    match (begin, end) {
        (None, None) => Ok(None),
        (Some(begin), Some(end)) if end > begin => Ok(Some((begin, end + PF_CONF_END.len()))),
        _ => Err(PlatformError::Other(
            "malformed Zapret-Zen managed block in /etc/pf.conf".to_string(),
        )),
    }
}

/// Insert or replace the managed anchor block without touching other rules.
pub fn updated_pf_conf(original: &str, rules_path: &Path) -> Result<String> {
    let block = managed_block(rules_path)?;
    if let Some((start, end)) = managed_block_range(original)? {
        let mut updated = String::with_capacity(original.len() + block.len());
        updated.push_str(&original[..start]);
        updated.push_str(&block);
        updated.push_str(&original[end..]);
        return Ok(updated);
    }
    let mut updated = original.to_string();
    if !updated.is_empty() && !updated.ends_with('\n') {
        updated.push('\n');
    }
    if !updated.is_empty() {
        updated.push('\n');
    }
    updated.push_str(&block);
    updated.push('\n');
    Ok(updated)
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
        let rules_path = self.rules_file();
        let enabled_before = self.query_enabled()?;
        let anchor_referenced = self.query_anchor_referenced()?;
        let mut state = self.load_state()?.unwrap_or_default();
        state.version = STATE_VERSION;
        if state.pf_enabled_before.is_none() {
            state.pf_enabled_before = Some(enabled_before);
        }
        let mut candidate: Option<String> = None;
        if !anchor_referenced {
            let current = self.read_pf_conf()?;
            let updated = updated_pf_conf(&current, &rules_path)?;
            self.validate_candidate(&updated)?;
            if !state.pf_conf_modified {
                state.pf_conf_modified = true;
                state.pf_conf_path = self.pf_conf_path.to_string_lossy().into_owned();
                state.pf_conf_original = current;
                state.anchor_referenced_by_us = true;
            }
            candidate = Some(updated);
        }

        write_file_atomic(&rules_path, &format!("{line}\n"), "write PF anchor rules")?;
        if let Err(error) = self.save_state(&state) {
            let _ = std::fs::remove_file(&rules_path);
            return Err(error);
        }

        let apply_result = (|| -> Result<()> {
            if let Some(updated) = candidate {
                write_file_atomic(&self.pf_conf_path, &updated, "write /etc/pf.conf")?;
                let pf_conf = self.pf_conf_path.to_string_lossy().into_owned();
                let output = self.run_pfctl(&["-f", pf_conf.as_str()])?;
                if !output.success {
                    return Err(classify_failure("pfctl -f /etc/pf.conf", &output));
                }
            }
            let output = self.run_pfctl(&["-a", ANCHOR, "-F", "all"])?;
            if !output.success {
                return Err(classify_failure(
                    &format!("pfctl -a {ANCHOR} -F all"),
                    &output,
                ));
            }
            let rules = rules_path.to_string_lossy().into_owned();
            let output = self.run_pfctl(&["-a", ANCHOR, "-f", rules.as_str()])?;
            if !output.success {
                return Err(classify_failure(
                    &format!("pfctl -a {ANCHOR} -f {rules}"),
                    &output,
                ));
            }
            if state.pf_enabled_before == Some(false) && !enabled_before && !state.pf_enabled_by_us
            {
                let output = self.run_pfctl(&["-e"])?;
                if !output.success {
                    return Err(classify_failure("pfctl -e", &output));
                }
                state.pf_enabled_by_us = true;
            }
            let output = self.run_pfctl(&["-a", ANCHOR, "-sr"])?;
            if !output.success {
                return Err(classify_failure(&format!("pfctl -a {ANCHOR} -sr"), &output));
            }
            let label = sanitize_label(&rule.name);
            if !output.stdout.contains(&label) {
                return Err(PlatformError::Other(format!(
                    "PF verification failed: anchor does not contain rule label {label}"
                )));
            }
            if state.pf_enabled_before == Some(false) {
                let now = self.query_enabled()?;
                if !now {
                    return Err(PlatformError::Other(
                        "PF was enabled but `pfctl -s info` still reports disabled".to_string(),
                    ));
                }
            }
            Ok(())
        })();

        if let Err(error) = apply_result {
            let rollback = self.restore_managed_state(&state);
            return match rollback {
                Ok(()) => Err(error),
                Err(rollback_error) => Err(PlatformError::Other(format!(
                    "{error}; PF rollback failed: {rollback_error}"
                ))),
            };
        }
        self.save_state(&state)?;
        Ok(())
    }

    fn delete_rule(&self, _name: &str) -> Result<()> {
        match self.load_state()? {
            Some(state) => self.restore_managed_state(&state),
            None => {
                let mut errors = Vec::new();
                match self.run_pfctl(&["-a", ANCHOR, "-F", "all"]) {
                    Ok(output) if output.success => {}
                    Ok(output) => errors.push(
                        classify_failure(&format!("pfctl -a {ANCHOR} -F all"), &output).to_string(),
                    ),
                    Err(error) => errors.push(error.to_string()),
                }
                match std::fs::remove_file(self.rules_file()) {
                    Ok(()) => {}
                    Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
                    Err(error) => errors.push(
                        io_error("remove PF anchor rules", &self.rules_file(), error).to_string(),
                    ),
                }
                if errors.is_empty() {
                    Ok(())
                } else {
                    Err(PlatformError::Other(errors.join("; ")))
                }
            }
        }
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

    const BASE_PF_CONF: &str = "scrub-anchor \"com.apple/*\"\nanchor \"com.apple/*\"\n";

    #[derive(Default)]
    struct FakeRunner {
        calls: Mutex<Vec<Vec<String>>>,
        responses: Mutex<HashMap<String, CommandOutput>>,
        pf_enabled: Mutex<Option<bool>>,
    }

    impl FakeRunner {
        fn calls(&self) -> Vec<Vec<String>> {
            self.calls.lock().unwrap().clone()
        }

        fn respond(&self, key: impl Into<String>, output: CommandOutput) {
            self.responses.lock().unwrap().insert(key.into(), output);
        }

        fn set_pf_enabled(&self, enabled: bool) {
            *self.pf_enabled.lock().unwrap() = Some(enabled);
        }
    }

    impl CommandRunner for FakeRunner {
        fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
            if program != "pfctl" {
                return Ok(CommandOutput::ok(""));
            }
            self.calls.lock().unwrap().push(args.to_vec());
            let key = args.join(" ");
            if key == "-s info" {
                if let Some(enabled) = *self.pf_enabled.lock().unwrap() {
                    return Ok(CommandOutput::ok(if enabled {
                        "Status: Enabled\n"
                    } else {
                        "Status: Disabled\n"
                    }));
                }
            }
            if key == "-e" {
                if let Some(state) = self.pf_enabled.lock().unwrap().as_mut() {
                    *state = true;
                    return Ok(CommandOutput::ok("pf enabled\n"));
                }
            }
            if key == "-d" {
                if let Some(state) = self.pf_enabled.lock().unwrap().as_mut() {
                    *state = false;
                    return Ok(CommandOutput::ok("pf disabled\n"));
                }
            }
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

    fn setup_fake_referenced() -> (Arc<FakeRunner>, PathBuf, PfctlFirewall) {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_base("add");
        let pf_conf = dir.join("pf.conf");
        std::fs::write(&pf_conf, BASE_PF_CONF).unwrap();
        runner.respond("-s info", CommandOutput::ok("Status: Enabled for 1 days\n"));
        runner.respond(
            "-sr",
            CommandOutput::ok("anchor \"com.apple/*\"\nanchor \"zapret-zen\"\n"),
        );
        runner.respond(
            "-a zapret-zen -sr",
            CommandOutput::ok("label \"zapret-zen:block-quic\" counters..."),
        );
        let firewall = PfctlFirewall::with_base_dir(runner.clone(), &dir);
        (runner, dir, firewall)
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
    fn pf_status_parsers_are_strict() {
        assert_eq!(parse_pf_enabled("Status: Enabled for 2 days\n"), Some(true));
        assert_eq!(parse_pf_enabled("Status: Disabled\n"), Some(false));
        assert_eq!(parse_pf_enabled("nonsense\n"), None);
        assert!(parse_anchor_referenced("anchor \"zapret-zen\" all\n"));
        assert!(parse_anchor_referenced("anchor \"zapret-zen\"\n"));
        assert!(!parse_anchor_referenced("anchor \"com.apple/*\"\n"));
        assert!(!parse_anchor_referenced("anchor \"zapret-zen-other\"\n"));
    }

    #[test]
    fn managed_block_is_inserted_replaced_and_preserves_other_rules() {
        let rules = PathBuf::from("/etc/pf.anchors/zapret-zen.rules");
        let updated = updated_pf_conf(BASE_PF_CONF, &rules).unwrap();
        assert!(updated.starts_with(BASE_PF_CONF));
        assert!(updated.contains(PF_CONF_BEGIN));
        assert!(updated.contains("anchor \"zapret-zen\""));
        assert!(
            updated
                .contains("load anchor \"zapret-zen\" from \"/etc/pf.anchors/zapret-zen.rules\"")
        );
        assert!(updated.ends_with(&format!("{PF_CONF_END}\n")));

        let again = updated_pf_conf(&updated, &rules).unwrap();
        assert_eq!(again, updated);
        assert_eq!(again.matches(PF_CONF_BEGIN).count(), 1);
    }

    #[test]
    fn malformed_managed_block_is_rejected() {
        let rules = PathBuf::from("/tmp/rules");
        let broken = format!("{PF_CONF_BEGIN}\nanchor \"zapret-zen\"\n");
        assert!(updated_pf_conf(&broken, &rules).is_err());
    }

    #[test]
    fn add_rule_loads_anchor_and_verifies_it_when_already_referenced() {
        let (runner, dir, firewall) = setup_fake_referenced();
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
        assert!(
            calls
                .iter()
                .any(|args| args.join(" ") == format!("-a {ANCHOR} -sr"))
        );
        // pf.conf already referenced the anchor: it must not be modified.
        assert_eq!(
            std::fs::read_to_string(dir.join("pf.conf")).unwrap(),
            BASE_PF_CONF
        );
        let state = std::fs::read_to_string(dir.join(STATE_FILE_NAME)).unwrap();
        assert!(state.contains("\"pf_conf_modified\": false"));
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn add_rule_installs_anchor_block_into_pf_conf_and_restores_it() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_base("install");
        let pf_conf = dir.join("pf.conf");
        std::fs::write(&pf_conf, BASE_PF_CONF).unwrap();
        runner.set_pf_enabled(false);
        runner.respond("-sr", CommandOutput::ok("anchor \"com.apple/*\"\n"));
        runner.respond(
            "-a zapret-zen -sr",
            CommandOutput::ok("label \"zapret-zen:block-quic\" counters..."),
        );
        let firewall = PfctlFirewall::with_base_dir(runner.clone(), &dir);

        firewall.add_rule(&sample_rule()).unwrap();
        let updated_conf = std::fs::read_to_string(&pf_conf).unwrap();
        assert!(updated_conf.contains(PF_CONF_BEGIN));
        assert!(updated_conf.contains("anchor \"zapret-zen\""));
        let calls = runner.calls();
        assert!(
            calls
                .iter()
                .any(|args| args.len() == 3 && args[0] == "-n" && args[1] == "-f")
        );
        assert!(calls.iter().any(|args| args.len() == 2
            && args[0] == "-f"
            && args[1] == pf_conf.to_string_lossy()));
        assert!(calls.iter().any(|args| args.join(" ") == "-e"));
        assert!(calls.iter().any(|args| args.join(" ")
            == "-a zapret-zen -f ".to_string() + &dir.join("zapret-zen.rules").to_string_lossy()));

        // Deleting the rule restores /etc/pf.conf, reloads it and disables PF.
        firewall.delete_rule("ignored").unwrap();
        assert_eq!(std::fs::read_to_string(&pf_conf).unwrap(), BASE_PF_CONF);
        assert!(!dir.join(STATE_FILE_NAME).exists());
        assert!(!dir.join("zapret-zen.rules").exists());
        let calls = runner.calls();
        assert!(calls.iter().any(|args| args.join(" ") == "-d"));
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn rejected_candidate_never_touches_pf_conf() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_base("candidate");
        let pf_conf = dir.join("pf.conf");
        std::fs::write(&pf_conf, BASE_PF_CONF).unwrap();
        runner.respond("-s info", CommandOutput::ok("Status: Enabled\n"));
        runner.respond("-sr", CommandOutput::ok(""));
        runner.respond(
            "-n -f ".to_string() + &dir.join("pf.conf.candidate").to_string_lossy(),
            CommandOutput::failed("syntax error"),
        );
        let firewall = PfctlFirewall::with_base_dir(runner, &dir);
        let error = firewall.add_rule(&sample_rule()).unwrap_err();
        assert!(error.to_string().contains("syntax error"));
        assert_eq!(std::fs::read_to_string(&pf_conf).unwrap(), BASE_PF_CONF);
        assert!(!dir.join(STATE_FILE_NAME).exists());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn failed_anchor_load_rolls_back_pf_conf_and_state() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_base("rollback");
        let pf_conf = dir.join("pf.conf");
        std::fs::write(&pf_conf, BASE_PF_CONF).unwrap();
        runner.set_pf_enabled(false);
        runner.respond("-sr", CommandOutput::ok(""));
        runner.respond(
            "-a zapret-zen -f ".to_string() + &dir.join("zapret-zen.rules").to_string_lossy(),
            CommandOutput::failed("pfctl: permission denied"),
        );
        let firewall = PfctlFirewall::with_base_dir(runner.clone(), &dir);
        let error = firewall.add_rule(&sample_rule()).unwrap_err();
        assert!(error.to_string().contains("permission"));
        assert_eq!(std::fs::read_to_string(&pf_conf).unwrap(), BASE_PF_CONF);
        assert!(!dir.join(STATE_FILE_NAME).exists());
        let calls = runner.calls();
        assert!(
            calls
                .iter()
                .any(|args| args.join(" ") == "-f ".to_string() + &pf_conf.to_string_lossy())
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn permission_errors_are_classified() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_base("perm");
        let pf_conf = dir.join("pf.conf");
        std::fs::write(&pf_conf, BASE_PF_CONF).unwrap();
        runner.respond(
            "-s info",
            CommandOutput::failed("pfctl: /dev/pf: Permission denied"),
        );
        let firewall = PfctlFirewall::with_base_dir(runner, &dir);
        let error = firewall.add_rule(&sample_rule()).unwrap_err();
        assert!(
            matches!(error, PlatformError::PermissionDenied { .. }),
            "{error}"
        );
        assert_eq!(std::fs::read_to_string(&pf_conf).unwrap(), BASE_PF_CONF);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn rule_exists_probes_the_anchor() {
        let (runner, dir, firewall) = setup_fake_referenced();
        assert!(firewall.rule_exists("zapret-zen:block-quic").unwrap());
        runner.respond(
            "-a zapret-zen -sr",
            CommandOutput::ok("label \"zapret-zen:other\""),
        );
        assert!(!firewall.rule_exists("zapret-zen:block-quic").unwrap());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn restore_pending_state_replays_the_saved_backup() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_base("pending");
        let pf_conf = dir.join("pf.conf");
        std::fs::write(&pf_conf, BASE_PF_CONF).unwrap();
        runner.set_pf_enabled(false);
        runner.respond("-sr", CommandOutput::ok(""));
        runner.respond(
            "-a zapret-zen -sr",
            CommandOutput::ok("label \"zapret-zen:block-quic\""),
        );
        let firewall = PfctlFirewall::with_base_dir(runner.clone(), &dir);
        firewall.add_rule(&sample_rule()).unwrap();
        // Simulate a fresh process reading the persisted state.
        let restarted = PfctlFirewall::with_base_dir(runner.clone(), &dir);
        assert!(restarted.restore_pending_state().unwrap());
        assert_eq!(std::fs::read_to_string(&pf_conf).unwrap(), BASE_PF_CONF);
        assert!(!dir.join(STATE_FILE_NAME).exists());
        assert!(!restarted.restore_pending_state().unwrap());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn anchor_name_is_zapret_zen_scoped() {
        assert_eq!(ANCHOR, "zapret-zen");
    }
}
