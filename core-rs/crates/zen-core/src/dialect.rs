//! Dialect translation: one `CommandPlan`, three engines.
//!
//! `winws2` (Windows) takes the capture ports in `--wf-*` arguments. `nfqws2`
//! (Linux) gets packets from netfilter, so the same ports must be returned as a
//! `CapturePlan` for the firewall layer, `--wf-*` must leave `argv`, and the
//! engine needs a `--qnum` queue number. macOS `utunws2` shares the POSIX
//! argument translation but receives routed packets through `utun`/PF and has
//! no netfilter queue.
//!
//! The translation itself is a data table (`TRANSLATION_RULES`); adding an
//! argument means adding a rule, not another `if`.

use std::path::PathBuf;

use crate::command::{CaptureField, CapturePlan, CommandPlan};
use crate::error::{CoreError, Result};
use crate::ports::{self, PortRange};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Dialect {
    Windows,
    Linux,
    /// macOS `utunws2` (zapret2 with the utun/BPF transport). Arguments are
    /// translated as POSIX, without `--qnum` (capture is PF route-to).
    Macos,
}

impl Dialect {
    pub fn parse(value: &str) -> Result<Self> {
        match value.trim().to_ascii_lowercase().as_str() {
            "windows" | "win" => Ok(Self::Windows),
            "linux" | "unix" => Ok(Self::Linux),
            "macos" | "darwin" | "osx" => Ok(Self::Macos),
            other => Err(CoreError::InvalidInput(format!(
                "unsupported dialect: {other}"
            ))),
        }
    }

    /// Separator used when expanding `%~dp0`-style variables in a `.bat`.
    pub fn separator(self) -> char {
        match self {
            Self::Windows => '\\',
            Self::Linux | Self::Macos => '/',
        }
    }

    /// True for dialects that feed the `nfqws2` engine (POSIX capture).
    pub fn is_posix_engine(self) -> bool {
        matches!(self, Self::Linux | Self::Macos)
    }
}

#[derive(Debug, Clone, Default)]
pub struct DialectOptions {
    pub qnum: Option<u16>,
    pub nfqws2_path: Option<PathBuf>,
    pub base_dir: Option<PathBuf>,
    pub check_paths: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Action {
    Capture(CaptureField),
    RawPart,
    PathValue,
    Keep,
    DropWindowsOnly,
    Unknown,
}

#[derive(Debug, Clone, Copy)]
enum Matcher {
    Prefix(&'static str),
    Exact(&'static str),
}

#[derive(Debug, Clone, Copy)]
struct TranslationRule {
    matcher: Matcher,
    action: Action,
}

/// How every argument class is treated for `nfqws2`.
///
/// Order matters: the `--wf-` catch-all comes after the four directions and
/// the raw-part rule, so it only catches Windows-only leftovers such as
/// `--wf-tcp-empty`.
const TRANSLATION_RULES: &[TranslationRule] = &[
    rule_prefix("--wf-tcp-out=", Action::Capture(CaptureField::TcpOut)),
    rule_prefix("--wf-udp-out=", Action::Capture(CaptureField::UdpOut)),
    rule_prefix("--wf-tcp-in=", Action::Capture(CaptureField::TcpIn)),
    rule_prefix("--wf-udp-in=", Action::Capture(CaptureField::UdpIn)),
    rule_prefix("--wf-raw-part=", Action::RawPart),
    rule_prefix("--wf-", Action::DropWindowsOnly),
    rule_prefix("--lua-init=", Action::PathValue),
    rule_prefix("--hostlist=", Action::PathValue),
    rule_prefix("--hostlist-exclude=", Action::PathValue),
    rule_prefix("--ipset=", Action::PathValue),
    rule_prefix("--ipset-exclude=", Action::PathValue),
    rule_prefix("--ipset-ip=", Action::Keep),
    rule_prefix("--ipset-exclude-ip=", Action::Keep),
    rule_prefix("--filter-tcp=", Action::Keep),
    rule_prefix("--filter-udp=", Action::Keep),
    rule_prefix("--filter-l7=", Action::Keep),
    rule_prefix("--payload=", Action::Keep),
    rule_prefix("--template=", Action::Keep),
    rule_prefix("--import=", Action::Keep),
    rule_prefix("--lua-desync=", Action::Keep),
    rule_prefix("--blob=", Action::Keep),
    rule_prefix("--in-range=", Action::Keep),
    rule_prefix("--out-range=", Action::Keep),
    rule_prefix("--ctrack-disable=", Action::Keep),
    rule_prefix("--ctrack-timeouts=", Action::Keep),
    rule_prefix("--ipcache-lifetime=", Action::Keep),
    rule_prefix("--hostlist-domains=", Action::Keep),
    rule_prefix("--ipcache-hostname=", Action::Keep),
    rule_exact("--ipcache-hostname", Action::Keep),
    rule_prefix("--name=", Action::Keep),
    rule_prefix("--qnum=", Action::Keep),
    rule_exact("--new", Action::Keep),
];

const fn rule_prefix(prefix: &'static str, action: Action) -> TranslationRule {
    TranslationRule {
        matcher: Matcher::Prefix(prefix),
        action,
    }
}

const fn rule_exact(value: &'static str, action: Action) -> TranslationRule {
    TranslationRule {
        matcher: Matcher::Exact(value),
        action,
    }
}

fn classify(argument: &str) -> Action {
    for rule in TRANSLATION_RULES {
        let matched = match rule.matcher {
            Matcher::Prefix(prefix) => argument.starts_with(prefix),
            Matcher::Exact(value) => argument == value,
        };
        if matched {
            return rule.action;
        }
    }
    Action::Unknown
}

fn split_value(argument: &str) -> (&str, &str) {
    argument.split_once('=').unwrap_or((argument, ""))
}

fn capture_port_value(capture: &mut CapturePlan, field: CaptureField, argument: &str) {
    let (_, value) = split_value(argument);
    capture.add(field, ports::parse_port_ranges(value));
}

fn strip_outer_parens(mut value: &str) -> &str {
    loop {
        let trimmed = value.trim();
        if !trimmed.starts_with('(') || !trimmed.ends_with(')') {
            return trimmed;
        }
        let mut depth = 0_i32;
        let mut closes_outer = false;
        for (index, ch) in trimmed.char_indices() {
            match ch {
                '(' => depth += 1,
                ')' => {
                    depth -= 1;
                    if depth == 0 && index + ch.len_utf8() == trimmed.len() {
                        closes_outer = true;
                    }
                }
                _ => {}
            }
        }
        if !closes_outer {
            return trimmed;
        }
        value = &trimmed[1..trimmed.len() - 1];
    }
}

/// Best-effort conversion of a WinDivert expression to a port direction.
///
/// Only the simple `tcp.DstPort == 443` / `tcp.DstPort in {80, 443}` forms are
/// reduced. Everything else stays a warning: guessing would silently create
/// firewall rules for the wrong traffic.
fn reduce_raw_part(value: &str) -> Option<(CaptureField, Vec<PortRange>)> {
    let expression = strip_outer_parens(value);
    let lowered = expression.to_ascii_lowercase();
    let (lhs, rhs) = if let Some((left, right)) = expression.split_once("==") {
        (left.trim().to_ascii_lowercase(), right.trim().to_string())
    } else {
        let index = lowered.find(" in ")?;
        let left = expression[..index].trim().to_ascii_lowercase();
        let right = expression[index + 4..]
            .trim()
            .trim_start_matches('{')
            .trim_end_matches('}')
            .to_string();
        (left, right)
    };
    let field = match lhs.as_str() {
        "tcp.dstport" => CaptureField::TcpOut,
        "udp.dstport" => CaptureField::UdpOut,
        "tcp.srcport" => CaptureField::TcpIn,
        "udp.srcport" => CaptureField::UdpIn,
        _ => return None,
    };
    let ranges = ports::parse_port_ranges(&rhs);
    if ranges.is_empty() {
        None
    } else {
        Some((field, ranges))
    }
}

fn is_absolute_path(value: &str) -> bool {
    value.starts_with('/')
        || (value.len() >= 3
            && value.as_bytes()[0].is_ascii_alphabetic()
            && value.as_bytes()[1] == b':'
            && value.as_bytes()[2] == b'/')
}

fn normalize_path_argument(
    argument: &str,
    options: &DialectOptions,
    warnings: &mut Vec<String>,
) -> String {
    let (key, value) = split_value(argument);
    let (at, raw_path) = match value.strip_prefix('@') {
        Some(rest) => (true, rest),
        None => (false, value),
    };
    let raw_path = raw_path.trim_matches('"');
    let normalized = raw_path.replace('\\', "/");
    if options.check_paths {
        let candidate = PathBuf::from(&normalized);
        let resolved = if is_absolute_path(&normalized) {
            candidate
        } else if let Some(base_dir) = &options.base_dir {
            base_dir.join(&normalized)
        } else {
            candidate
        };
        if !resolved.exists() {
            warnings.push(format!("path argument does not exist: {normalized}"));
        }
    }
    let at = if at { "@" } else { "" };
    format!("{key}={at}{normalized}")
}

fn has_qnum(argv: &[String]) -> bool {
    argv.iter().any(|argument| argument.starts_with("--qnum="))
}

/// Conntrack timeouts ported from NetZapret v1.11.0 (`WinwsOptimizer`,
/// `DefaultConntrackTimeouts = "60:43200:60:300"`): SYN, ESTABLISHED, FIN, UDP
/// in seconds. The engine-side entry for a long-lived TCP flow (Chrome YouTube,
/// Discord call, WebSocket) otherwise expires after the default 300 s, leaving
/// the flow without a dispatch record and stalling it on the next packet.
pub const DEFAULT_CTRACK_TIMEOUTS: &str = "--ctrack-timeouts=60:43200:60:300";

/// Apply the NetZapret 1.11.0 conntrack optimization on the Linux engine.
///
/// The optimizer only tunes engines that keep conntrack enabled (`--ctrack-disable=0`,
/// the default), and never overrides an explicit `--ctrack-timeouts=` the preset
/// already chose.
fn apply_ctrack_timeouts(argv: &mut Vec<String>) {
    let head_end = argv
        .iter()
        .position(|argument| argument == "--new")
        .unwrap_or(argv.len());

    let mut disable_index = None;
    let mut qnum_index = None;
    for (index, argument) in argv.iter().take(head_end).enumerate() {
        if argument.starts_with("--ctrack-timeouts=") {
            return;
        }
        if argument == "--ctrack-disable=0" {
            disable_index = Some(index);
        } else if argument == "--ctrack-disable" || argument.starts_with("--ctrack-disable=") {
            // Conntrack is disabled: an explicit timeout would be pointless.
            return;
        }
        if argument.starts_with("--qnum=") {
            qnum_index = Some(index);
        }
    }

    // Conntrack is enabled (explicitly or by engine default): place the flag in
    // the globals region, never inside a `--new` profile.
    let insert_at = disable_index
        .or(qnum_index)
        .map(|index| index + 1)
        .unwrap_or(0);
    argv.insert(insert_at, DEFAULT_CTRACK_TIMEOUTS.to_string());
}

/// Queue the reply direction for every intercepted outgoing port.
///
/// The WinDivert constructor on Windows adds inbound `SYN+ACK`, `FIN` and `RST`
/// packets by itself, so `--wf-tcp-in` is only needed when the server speaks
/// first. `nfqws2` receives whatever netfilter queues and nothing more, so
/// upstream zapret2 always intercepts the reply direction too
/// (`NFQWS2_TCP_PKT_IN`/`NFQWS2_UDP_PKT_IN` in `config.default`).
///
/// Without it the `prerouting` chain stays empty, and everything that depends
/// on a reply packet silently degrades: `--in-range` markers counting server
/// bytes, `wssize_first_retry` (needs the captured SYN+ACK sequence) and
/// `wssize_compensate` (only acts on `not desync.outgoing`).
fn capture_reply_direction(capture: &mut CapturePlan) {
    for range in capture.tcp_out.clone() {
        capture.add(CaptureField::TcpIn, vec![range]);
    }
    for range in capture.udp_out.clone() {
        capture.add(CaptureField::UdpIn, vec![range]);
    }
}

fn translate_posix(
    mut plan: CommandPlan,
    dialect: Dialect,
    options: &DialectOptions,
) -> CommandPlan {
    let macos = dialect == Dialect::Macos;
    let engine_name = if macos {
        crate::command::UTUNWS2_EXE
    } else {
        crate::command::NFQWS2_EXE
    };
    let mut warnings = plan.warnings.clone();
    let mut capture = plan.capture.clone();
    capture.raw_parts.clear();
    let mut argv = Vec::with_capacity(plan.argv.len() + 1);

    for argument in &plan.argv {
        if macos && argument.starts_with("--qnum=") {
            warnings.push(format!(
                "Windows/netfilter queue argument dropped for {engine_name}: {argument}"
            ));
            continue;
        }
        match classify(argument) {
            Action::Capture(field) => capture_port_value(&mut capture, field, argument),
            Action::RawPart => {
                let (_, value) = split_value(argument);
                match reduce_raw_part(value) {
                    Some((field, ranges)) => capture.add(field, ranges),
                    None => warnings.push(format!(
                        "--wf-raw-part is Windows-only and cannot be reduced to ports: {argument}"
                    )),
                }
            }
            Action::PathValue => {
                argv.push(normalize_path_argument(argument, options, &mut warnings));
            }
            Action::Keep => argv.push(argument.clone()),
            Action::DropWindowsOnly => warn_dropped(&mut warnings, argument, engine_name),
            Action::Unknown => {
                warnings.push(format!("unknown argument kept as is: {argument}"));
                argv.push(argument.clone());
            }
        }
    }

    if macos {
        // utunws2 receives packets through PF route-to/utun, not NFQUEUE.
        // Reply-direction ports are not routed to utun, so do not fabricate a
        // second firewall rule set from them.
    } else {
        if !has_qnum(&argv) {
            match options.qnum {
                Some(qnum) => argv.insert(0, format!("--qnum={qnum}")),
                None => warnings.push(
                    "--qnum was not provided; nfqws2 will not receive a queue number".to_string(),
                ),
            }
        }
        apply_ctrack_timeouts(&mut argv);
        capture_reply_direction(&mut capture);
    }

    plan.executable = options
        .nfqws2_path
        .clone()
        .unwrap_or_else(|| PathBuf::from(engine_name));
    if let Some(path) = &options.nfqws2_path {
        if !path.exists() {
            warnings.push(format!(
                "{engine_name} executable does not exist: {}",
                path.display()
            ));
        }
    }
    plan.argv = argv;
    plan.capture = capture;
    plan.warnings = warnings;
    plan
}

fn warn_dropped(warnings: &mut Vec<String>, argument: &str, engine_name: &str) {
    warnings.push(format!(
        "Windows-only argument dropped for {engine_name}: {argument}"
    ));
}

/// Translate a completed command plan for the requested engine.
pub fn translate(plan: CommandPlan, dialect: Dialect, options: &DialectOptions) -> CommandPlan {
    match dialect {
        Dialect::Windows => plan,
        Dialect::Linux | Dialect::Macos => translate_posix(plan, dialect, options),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static COUNTER: AtomicU64 = AtomicU64::new(0);

    fn plan(argv: &[&str]) -> CommandPlan {
        let argv: Vec<String> = argv.iter().map(|value| value.to_string()).collect();
        CommandPlan {
            executable: PathBuf::from("winws2.exe"),
            capture: CapturePlan::from_argv(&argv),
            argv,
            warnings: Vec::new(),
        }
    }

    fn options() -> DialectOptions {
        DialectOptions {
            qnum: Some(200),
            nfqws2_path: None,
            base_dir: None,
            check_paths: false,
        }
    }

    #[test]
    fn dialect_names_are_parsed() {
        assert_eq!(Dialect::parse("Windows").unwrap(), Dialect::Windows);
        assert_eq!(Dialect::parse("LINUX").unwrap(), Dialect::Linux);
        assert_eq!(Dialect::parse("macos").unwrap(), Dialect::Macos);
        assert_eq!(Dialect::parse("Darwin").unwrap(), Dialect::Macos);
        assert_eq!(Dialect::parse("osx").unwrap(), Dialect::Macos);
        assert!(Dialect::parse("bsd").is_err());
        assert_eq!(Dialect::Windows.separator(), '\\');
        assert_eq!(Dialect::Linux.separator(), '/');
        assert_eq!(Dialect::Macos.separator(), '/');
    }

    #[test]
    fn posix_engine_flag_covers_linux_and_macos() {
        assert!(Dialect::Linux.is_posix_engine());
        assert!(Dialect::Macos.is_posix_engine());
        assert!(!Dialect::Windows.is_posix_engine());
    }

    #[test]
    fn nz_first2_survives_linux_translation_and_wf_empty_is_dropped() {
        let input = plan(&[
            "--wf-tcp-out=80,443",
            "--wf-udp-out=443",
            "--wf-tcp-empty=1",
            "--lua-init=@lua\\nz-video.lua",
            "--ipset-ip=74.125.0.0/16,173.194.0.0/16",
            "--lua-desync=nz_first2:syn:far=35:scale=1",
            "--payload=all",
            "--new",
        ]);
        let linux = translate(input, Dialect::Linux, &options());
        assert_eq!(linux.argv[0], "--qnum=200");
        assert!(!linux.argv.iter().any(|arg| arg.starts_with("--wf-")));
        assert!(
            linux
                .argv
                .iter()
                .any(|arg| arg == "--lua-desync=nz_first2:syn:far=35:scale=1")
        );
        assert!(
            linux
                .argv
                .iter()
                .any(|arg| arg == "--ipset-ip=74.125.0.0/16,173.194.0.0/16")
        );
        assert!(linux.argv.iter().any(|arg| arg == "--payload=all"));
    }

    // Host-independent: macOS uses utunws2 with POSIX argument translation,
    // but without --qnum and without fabricating inbound PF ports.
    #[test]
    fn macos_uses_utunws2_without_qnum_or_reply_ports() {
        let input = plan(&[
            "--wf-tcp-out=80,443",
            "--wf-udp-out=443-500",
            "--wf-tcp-empty=1",
            "--lua-init=@lua\\blobs.lua",
            "--filter-tcp=443",
            "--new",
        ]);
        let macos = translate(input.clone(), Dialect::Macos, &options());
        let linux = translate(input, Dialect::Linux, &options());

        assert_eq!(macos.executable, PathBuf::from("utunws2"));
        assert!(!macos.argv.iter().any(|arg| arg.starts_with("--qnum=")));
        assert!(!macos.argv.iter().any(|arg| arg.starts_with("--wf-")));
        assert!(
            macos
                .argv
                .contains(&"--lua-init=@lua/blobs.lua".to_string())
        );
        assert_eq!(macos.capture.tcp_out, vec![(80, 80), (443, 443)]);
        assert_eq!(macos.capture.udp_out, vec![(443, 500)]);
        assert!(macos.capture.tcp_in.is_empty());
        assert!(macos.capture.udp_in.is_empty());
        assert_eq!(linux.argv[0], "--qnum=200");
        assert!(!linux.capture.tcp_in.is_empty());
    }

    #[test]
    fn windows_keeps_every_argument_untouched() {
        let input = plan(&["--wf-tcp-out=80,443", "--filter-tcp=443", "--new"]);
        let translated = translate(input.clone(), Dialect::Windows, &options());
        assert_eq!(translated, input);
    }

    #[test]
    fn every_translation_rule_matches_a_sample() {
        for rule in TRANSLATION_RULES {
            let sample = match rule.matcher {
                Matcher::Exact(value) => value.to_string(),
                Matcher::Prefix(prefix) => format!("{prefix}1"),
            };
            assert_eq!(classify(&sample), rule.action, "rule for {sample}");
        }
        assert_eq!(classify("--dpi-desync=split2"), Action::Unknown);
    }

    #[test]
    fn linux_moves_capture_ports_out_of_argv_and_adds_qnum() {
        let input = plan(&[
            "--wf-tcp-out=80,443",
            "--wf-udp-out=443-500",
            "--wf-tcp-in=8080",
            "--wf-udp-in=9000-9001",
            "--filter-tcp=443",
            "--lua-desync=multisplit:pos=1",
            "--new",
        ]);
        let translated = translate(input, Dialect::Linux, &options());
        assert_eq!(translated.argv[0], "--qnum=200");
        assert!(!translated.argv.iter().any(|arg| arg.starts_with("--wf-")));
        assert!(translated.argv.contains(&"--filter-tcp=443".to_string()));
        assert!(
            translated
                .argv
                .contains(&"--lua-desync=multisplit:pos=1".to_string())
        );
        assert_eq!(translated.executable, PathBuf::from("nfqws2"));
        assert_eq!(translated.capture.tcp_out, vec![(80, 80), (443, 443)]);
        assert_eq!(translated.capture.udp_out, vec![(443, 500)]);
        assert_eq!(
            translated.capture.tcp_in,
            vec![(8080, 8080), (80, 80), (443, 443)]
        );
        assert_eq!(translated.capture.udp_in, vec![(9000, 9001), (443, 500)]);
        assert!(translated.warnings.is_empty());
    }

    // Windows relies on the WinDivert constructor to add inbound SYN+ACK/FIN/RST.
    // nfqws2 gets only what netfilter queues, so every intercepted outgoing port
    // must also be queued in the reply direction.
    #[test]
    fn linux_queues_the_reply_direction_for_every_outgoing_port() {
        let input = plan(&[
            "--wf-tcp-out=80,443,2053",
            "--wf-udp-out=443,19294-19344",
            "--filter-tcp=443",
            "--new",
        ]);
        let translated = translate(input, Dialect::Linux, &options());
        assert_eq!(
            translated.capture.tcp_in,
            vec![(80, 80), (443, 443), (2053, 2053)]
        );
        assert_eq!(translated.capture.udp_in, vec![(443, 443), (19294, 19344)]);
    }

    #[test]
    fn windows_does_not_gain_a_reply_direction() {
        let input = plan(&["--wf-tcp-out=443", "--new"]);
        let translated = translate(input, Dialect::Windows, &options());
        assert!(translated.capture.tcp_in.is_empty());
        assert!(translated.capture.udp_in.is_empty());
    }

    // NetZapret 1.11.0 conntrack optimizer: a preset with conntrack enabled gets
    // the extended timeouts, so long-lived TCP/UDP flows (YouTube, Discord)
    // keep their engine-side dispatch entry after the default 300 s.
    #[test]
    fn linux_adds_ctrack_timeouts_when_conntrack_is_enabled() {
        let input = plan(&["--ctrack-disable=0", "--filter-tcp=443", "--new"]);
        let translated = translate(input, Dialect::Linux, &options());
        let position = translated
            .argv
            .iter()
            .position(|arg| arg == DEFAULT_CTRACK_TIMEOUTS)
            .expect("ctrack timeouts are added");
        let first_profile = translated
            .argv
            .iter()
            .position(|arg| arg == "--new")
            .expect("profile separator");
        assert!(
            position < first_profile,
            "timeouts must stay in the globals"
        );
        assert_eq!(
            translated.argv[position - 1],
            "--ctrack-disable=0",
            "the optimizer inserts right after the switch it tunes"
        );
    }

    #[test]
    fn linux_adds_ctrack_timeouts_when_conntrack_is_the_engine_default() {
        let input = plan(&["--qnum=200", "--filter-tcp=443", "--new"]);
        let translated = translate(input, Dialect::Linux, &options());
        let position = translated
            .argv
            .iter()
            .position(|arg| arg == DEFAULT_CTRACK_TIMEOUTS)
            .expect("ctrack timeouts are added");
        let first_profile = translated
            .argv
            .iter()
            .position(|arg| arg == "--new")
            .expect("profile separator");
        assert!(position < first_profile);
    }

    #[test]
    fn linux_respects_an_explicit_ctrack_timeouts_argument() {
        let input = plan(&[
            "--ctrack-disable=0",
            "--ctrack-timeouts=60:999:60:60",
            "--filter-tcp=443",
            "--new",
        ]);
        let translated = translate(input, Dialect::Linux, &options());
        let timeouts: Vec<_> = translated
            .argv
            .iter()
            .filter(|arg| arg.starts_with("--ctrack-timeouts="))
            .collect();
        assert_eq!(timeouts, vec!["--ctrack-timeouts=60:999:60:60"]);
    }

    #[test]
    fn linux_does_not_force_ctrack_timeouts_when_conntrack_is_disabled() {
        let input = plan(&["--ctrack-disable=1", "--filter-tcp=443", "--new"]);
        let translated = translate(input, Dialect::Linux, &options());
        assert!(
            !translated
                .argv
                .iter()
                .any(|arg| arg.starts_with("--ctrack-timeouts="))
        );

        let bare = plan(&["--ctrack-disable", "--filter-tcp=443", "--new"]);
        let translated = translate(bare, Dialect::Linux, &options());
        assert!(
            !translated
                .argv
                .iter()
                .any(|arg| arg.starts_with("--ctrack-timeouts="))
        );
    }

    #[test]
    fn ctrack_timeouts_survive_translation_as_kept_arguments() {
        let input = plan(&[
            "--ctrack-disable=0",
            "--ctrack-timeouts=60:43200:60:300",
            "--new",
        ]);
        let translated = translate(input, Dialect::Linux, &options());
        assert_eq!(translated.argv.iter().filter(|a| **a == "--new").count(), 1);
        assert!(
            !translated
                .warnings
                .iter()
                .any(|w| w.contains("--ctrack-timeouts"))
        );
    }

    #[test]
    fn linux_uses_the_externally_provided_nfqws2_path() {
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let path = std::env::temp_dir().join(format!("zen-nfqws2-{}-{id}", std::process::id()));
        std::fs::write(&path, b"").unwrap();
        let mut dialect_options = options();
        dialect_options.nfqws2_path = Some(path.clone());
        let translated = translate(plan(&["--new"]), Dialect::Linux, &dialect_options);
        assert_eq!(translated.executable, path);
        assert!(
            !translated
                .warnings
                .iter()
                .any(|line| line.contains("does not exist"))
        );
        let _ = std::fs::remove_file(path);
    }

    #[test]
    fn linux_drops_windows_only_switches_with_a_warning() {
        let input = plan(&["--wf-tcp-empty=1", "--new"]);
        let translated = translate(input, Dialect::Linux, &options());
        assert_eq!(
            translated.argv,
            vec!["--qnum=200", DEFAULT_CTRACK_TIMEOUTS, "--new"]
        );
        assert!(translated.warnings[0].contains("--wf-tcp-empty=1"));
    }

    #[test]
    fn raw_part_is_reduced_to_ports_when_possible() {
        let input = plan(&[
            "--wf-raw-part=((tcp.DstPort == 443))",
            "--wf-raw-part=udp.SrcPort in {9000 9001}",
            "--new",
        ]);
        let translated = translate(input, Dialect::Linux, &options());
        assert_eq!(translated.capture.tcp_out, vec![(443, 443)]);
        assert_eq!(translated.capture.udp_in, vec![(9000, 9000), (9001, 9001)]);
        assert!(translated.capture.raw_parts.is_empty());
        assert!(translated.warnings.is_empty());
    }

    #[test]
    fn vpn_raw_part_is_dropped_with_a_warning() {
        let input = plan(&["--wf-raw-part=((ifIdx != 3 and subIfIdx != 3))", "--new"]);
        let translated = translate(input, Dialect::Linux, &options());
        assert!(
            !translated
                .argv
                .iter()
                .any(|arg| arg.contains("--wf-raw-part"))
        );
        assert!(translated.capture.raw_parts.is_empty());
        assert!(translated.warnings[0].contains("cannot be reduced to ports"));
    }

    #[test]
    fn unknown_arguments_survive_with_a_warning() {
        let input = plan(&["--dpi-desync=split2", "--new"]);
        let translated = translate(input, Dialect::Linux, &options());
        assert!(translated.argv.contains(&"--dpi-desync=split2".to_string()));
        assert!(translated.warnings[0].contains("unknown argument"));
    }

    #[test]
    fn path_arguments_use_forward_slashes_and_are_checked() {
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let base = std::env::temp_dir().join(format!("zen-dialect-{}-{id}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        std::fs::create_dir_all(base.join("lua")).unwrap();
        std::fs::write(base.join("lua").join("blobs.lua"), b"").unwrap();

        let input = plan(&[
            "--lua-init=@lua\\blobs.lua",
            "--hostlist=missing\\list.txt",
            "--hostlist-domains=example.com",
            "--new",
        ]);
        let dialect_options = DialectOptions {
            qnum: Some(200),
            nfqws2_path: None,
            base_dir: Some(base.clone()),
            check_paths: true,
        };
        let translated = translate(input, Dialect::Linux, &dialect_options);
        assert!(
            translated
                .argv
                .contains(&"--lua-init=@lua/blobs.lua".to_string())
        );
        assert!(
            translated
                .argv
                .contains(&"--hostlist=missing/list.txt".to_string())
        );
        assert!(
            translated
                .argv
                .contains(&"--hostlist-domains=example.com".to_string())
        );
        assert!(
            translated
                .warnings
                .iter()
                .any(|line| line.contains("missing/list.txt"))
        );
        assert!(
            !translated
                .warnings
                .iter()
                .any(|line| line.contains("blobs.lua"))
        );
        let _ = std::fs::remove_dir_all(base);
    }

    #[test]
    fn lua_desync_and_regex_arguments_are_never_path_normalized() {
        let input = plan(&[
            "--lua-desync=fake:blob=0xdeadbeef:tcp_seq=-10000",
            "--lua-desync=multidisorder:pos=1,midsld:ip_id=zero",
            r"--hostlist-domains=^([a-z0-9]+\.)+example\.com$",
            "--new",
        ]);
        let translated = translate(input.clone(), Dialect::Linux, &options());
        for argument in &input.argv {
            assert!(
                translated.argv.contains(argument),
                "argument must survive untouched: {argument}"
            );
        }
        assert!(
            !translated
                .argv
                .iter()
                .any(|arg| arg.contains("\\/") || arg.contains("/.")),
            "path normalization leaked into a regex argument"
        );
    }

    #[test]
    fn qnum_is_not_duplicated_and_missing_qnum_warns() {
        let input = plan(&["--qnum=7", "--new"]);
        let translated = translate(input, Dialect::Linux, &options());
        assert_eq!(translated.argv[0], "--qnum=7");
        assert_eq!(
            translated
                .argv
                .iter()
                .filter(|arg| *arg == "--qnum=7")
                .count(),
            1
        );

        let input = plan(&["--new"]);
        let mut no_qnum = options();
        no_qnum.qnum = None;
        let translated = translate(input, Dialect::Linux, &no_qnum);
        assert!(
            translated
                .warnings
                .iter()
                .any(|line| line.contains("--qnum"))
        );
    }
}
