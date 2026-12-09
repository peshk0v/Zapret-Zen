//! Pure helpers for the privileged helper.
//!
//! Ported from `packaging/linux/zapret-zen-privileged`: argument-file
//! expansion, port extraction, the nftables script and the `nz_first2`
//! full-flow switch. No OS calls live here, so the whole module is testable on
//! any host.

use std::path::{Path, PathBuf};

pub const TABLE: &str = "zapret_zen";
pub const QUIC_TABLE: &str = "zapret_zen_quic";
pub const DEFAULT_TCP: &str = "80,443";
pub const DEFAULT_UDP: &str = "443";
pub const DEFAULT_QNUM: &str = "200";
pub const CACHE_ROOT: &str = "/var/cache/zapret-zen";
pub const HOSTS_PATH: &str = "/etc/hosts";
pub const HOSTS_BACKUP: &str = "/etc/hosts.zapret-zen.bak";

/// Ports as the helper passes them to `nft` and the engine.
pub fn split_ports(value: &str) -> Vec<String> {
    let mut ports = Vec::new();
    for chunk in value.split(',') {
        let chunk = chunk.trim();
        if chunk.is_empty() {
            continue;
        }
        let valid = chunk.bytes().all(|byte| byte.is_ascii_digit())
            || chunk.split_once('-').is_some_and(|(left, right)| {
                !left.is_empty()
                    && !right.is_empty()
                    && left.bytes().all(|byte| byte.is_ascii_digit())
                    && right.bytes().all(|byte| byte.is_ascii_digit())
            });
        if valid {
            ports.push(chunk.to_string());
        }
    }
    ports
}

/// What the helper needs from `[nfqws2, "@command.args"]` or a plain argv.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EngineArgs {
    pub tcp: Vec<String>,
    pub udp: Vec<String>,
    pub qnum: String,
    pub bin_dir: Option<PathBuf>,
}

/// `_parse_engine_args`: ports, queue number and the bin directory.
pub fn parse_engine_args(command: &[String]) -> EngineArgs {
    let mut tcp = Vec::new();
    let mut udp = Vec::new();
    let mut qnum = DEFAULT_QNUM.to_string();
    for argument in command.iter().skip(1) {
        let lowered = argument.to_ascii_lowercase();
        if let Some(value) = lowered
            .strip_prefix("--filter-tcp=")
            .map(|_| &argument["--filter-tcp=".len()..])
        {
            tcp.extend(split_ports(value));
        } else if let Some(value) = lowered
            .strip_prefix("--filter-udp=")
            .map(|_| &argument["--filter-udp=".len()..])
        {
            udp.extend(split_ports(value));
        } else if let Some(value) = lowered
            .strip_prefix("--qnum=")
            .map(|_| argument["--qnum=".len()..].trim())
        {
            if !value.is_empty() && value.bytes().all(|byte| byte.is_ascii_digit()) {
                qnum = value.to_string();
            }
        }
    }
    let executable = command.first().map(PathBuf::from);
    let bin_dir = executable
        .as_ref()
        .and_then(|path| path.parent())
        .filter(|parent| parent.is_dir())
        .map(Path::to_path_buf);
    EngineArgs {
        tcp,
        udp,
        qnum,
        bin_dir,
    }
}

/// `_wants_full_flow`: the window trick needs every packet in the flow.
pub fn wants_full_flow(command: &[String]) -> bool {
    command
        .iter()
        .any(|argument| argument.contains("nz_first2"))
}

/// `_config_path`: `[exe, "@file"]`.
pub fn config_path(command: &[String]) -> Option<PathBuf> {
    command
        .get(1)
        .and_then(|argument| argument.strip_prefix('@'))
        .map(PathBuf::from)
}

fn port_set(ports: &[String], default: &str) -> String {
    let mut values: Vec<String> = ports.to_vec();
    values.sort();
    values.dedup();
    if values.is_empty() {
        values.push(default.to_string());
    }
    format!("{{{}}}", values.join(","))
}

/// `_nft_script`: the capture table, byte-compatible with the Python helper.
pub fn nft_script(tcp: &[String], udp: &[String], qnum: &str, full_flow: bool) -> String {
    let tcp_set = port_set(tcp, DEFAULT_TCP);
    let udp_set = port_set(udp, DEFAULT_UDP);
    let orig_cap = if full_flow {
        ""
    } else {
        " ct original packets 1-12"
    };
    let reply_cap = if full_flow {
        ""
    } else {
        " ct reply packets 1-12"
    };
    let local_v4 = "{10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,127.0.0.0/8}";
    let local_v6 = "{::1,fe80::/10}";
    let mut post_lines = Vec::new();
    let mut pre_lines = Vec::new();
    for (proto, dst, src, local_set) in [
        ("ipv4", "ip daddr", "ip saddr", local_v4),
        ("ipv6", "ip6 daddr", "ip6 saddr", local_v6),
    ] {
        for (port_set, key) in [(&tcp_set, "tcp"), (&udp_set, "udp")] {
            post_lines.push(format!(
                "        meta mark and 0x40000000 == 0 meta oifname != \"lo\" \
                 meta nfproto {proto} {dst} != {local_set} \
                 {key} dport {port_set}{orig_cap} counter queue num {qnum} bypass"
            ));
            pre_lines.push(format!(
                "        meta mark and 0x40000000 == 0 meta iifname != \"lo\" \
                 meta nfproto {proto} {src} != {local_set} \
                 {key} sport {port_set}{reply_cap} counter queue num {qnum} bypass"
            ));
        }
    }
    format!(
        "\ntable inet {TABLE} {{\n    chain predefrag {{\n        type filter hook output priority -401; policy accept;\n        mark & 0x40000000 != 0x00000000 notrack\n    }}\n    chain post {{\n        type filter hook postrouting priority 101; policy accept;\n{}\n    }}\n    chain pre {{\n        type filter hook prerouting priority -101; policy accept;\n{}\n    }}\n}}\n",
        post_lines.join("\n"),
        pre_lines.join("\n"),
    )
}

/// `shlex.split(..., posix=True)` subset used for `@command.args`.
pub fn shell_split(text: &str) -> Result<Vec<String>, String> {
    let mut tokens = Vec::new();
    let mut current = String::new();
    let mut has_current = false;
    let mut chars = text.chars().peekable();
    let mut quote: Option<char> = None;
    while let Some(ch) = chars.next() {
        match quote {
            Some(q) => {
                if ch == q {
                    quote = None;
                } else if ch == '\\' && q == '"' {
                    // POSIX shlex inside double quotes only escapes `"`, `\`,
                    // `$`, `` ` `` and newline; Windows paths keep their `\`.
                    match chars.peek().copied() {
                        Some(next @ ('"' | '\\' | '$' | '`')) => {
                            chars.next();
                            current.push(next);
                        }
                        Some('\n') => {
                            chars.next();
                        }
                        _ => current.push('\\'),
                    }
                } else {
                    current.push(ch);
                }
            }
            None => match ch {
                '\'' | '"' => {
                    quote = Some(ch);
                    has_current = true;
                }
                '\\' => {
                    if let Some(next) = chars.next() {
                        current.push(next);
                        has_current = true;
                    }
                }
                c if c.is_whitespace() => {
                    if has_current {
                        tokens.push(std::mem::take(&mut current));
                        has_current = false;
                    }
                }
                c => {
                    current.push(c);
                    has_current = true;
                }
            },
        }
    }
    if quote.is_some() {
        return Err("no closing quotation".to_string());
    }
    if has_current {
        tokens.push(current);
    }
    Ok(tokens)
}

/// `_expand_config`: read `@command.args` the way the engine does.
pub fn expand_config(command: &[String]) -> Result<Vec<String>, String> {
    let Some(path) = config_path(command) else {
        return Ok(command.to_vec());
    };
    let text = std::fs::read_to_string(&path)
        .map_err(|error| format!("cannot read argument file {}: {error}", path.display()))?;
    let text = text.replace(['\n', '\r', '\t'], " ");
    let args = shell_split(&text)?;
    let mut expanded = vec![command[0].clone()];
    expanded.extend(args);
    Ok(expanded)
}

/// Point the staged copy of the argument file at the staged runtime.
pub fn rewrite_staged_config(path: &Path, original_root: &Path, staged_root: &Path) {
    let Ok(text) = std::fs::read_to_string(path) else {
        return;
    };
    let original = original_root.to_string_lossy();
    let staged = staged_root.to_string_lossy();
    if !text.contains(original.as_ref()) {
        return;
    }
    let rewritten = text.replace(original.as_ref(), staged.as_ref());
    let _ = std::fs::write(path, rewritten);
}

/// `_engine_env`: bundled `lib/` next to the runtime pack.
pub fn engine_library_dir(command: &[String]) -> Option<PathBuf> {
    let executable = Path::new(command.first()?);
    let root = executable.parent()?.parent()?;
    let lib = root.join("lib");
    lib.is_dir().then_some(lib)
}

/// `_stage_runtime` target for the current process.
pub fn staged_root(pid: u32) -> PathBuf {
    Path::new(CACHE_ROOT).join(format!("active-{pid}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splits_valid_ports_only() {
        assert_eq!(
            split_ports("80,443, 1024-65535, abc, 70000-1,-5"),
            vec!["80", "443", "1024-65535", "70000-1"]
        );
        assert!(split_ports("").is_empty());
    }

    #[cfg(unix)]
    #[test]
    fn parses_engine_arguments() {
        let command = vec![
            "/opt/nfqws2".to_string(),
            "--filter-tcp=80,443".to_string(),
            "--filter-udp=443".to_string(),
            "--qnum=201".to_string(),
        ];
        let parsed = parse_engine_args(&command);
        assert_eq!(parsed.tcp, vec!["80", "443"]);
        assert_eq!(parsed.udp, vec!["443"]);
        assert_eq!(parsed.qnum, "201");
        assert_eq!(parsed.bin_dir, Some(PathBuf::from("/opt")));
    }

    #[test]
    fn detects_the_full_flow_switch() {
        assert!(wants_full_flow(&[
            "nfqws2".to_string(),
            "--lua-desync=nz_first2:syn".to_string()
        ]));
        assert!(!wants_full_flow(&["nfqws2".to_string()]));
    }

    #[test]
    fn renders_the_capture_table() {
        let script = nft_script(
            &["443".to_string(), "80".to_string()],
            &["443".to_string()],
            "200",
            false,
        );
        assert!(script.contains("table inet zapret_zen {"));
        assert!(script.contains("chain post {"));
        assert!(script.contains("chain pre {"));
        assert!(
            script.contains(
                "tcp dport {443,80} ct original packets 1-12 counter queue num 200 bypass"
            )
        );
        assert!(
            script.contains("udp sport {443} ct reply packets 1-12 counter queue num 200 bypass")
        );
        assert!(script.contains("meta nfproto ipv6"));
    }

    #[test]
    fn full_flow_drops_the_packet_limit() {
        let script = nft_script(&["443".to_string()], &[], "7", true);
        assert!(!script.contains("ct original packets 1-12"));
        assert!(!script.contains("ct reply packets 1-12"));
        assert!(script.contains("tcp dport {443} counter queue num 7 bypass"));
        // An empty UDP list keeps the default so the rule is not malformed.
        assert!(script.contains("udp dport {443}"));
    }

    #[test]
    fn splits_shell_quoting() {
        assert_eq!(
            shell_split(r#"--hostlist="C:\my lists\x.txt" --new"#).unwrap(),
            vec!["--hostlist=C:\\my lists\\x.txt", "--new"]
        );
        assert_eq!(shell_split("a 'b c' d").unwrap(), vec!["a", "b c", "d"]);
        assert!(shell_split("\"unterminated").is_err());
    }

    #[test]
    fn config_path_and_library_dir() {
        let command = vec!["/app/bin/nfqws2".to_string(), "@/tmp/args".to_string()];
        assert_eq!(config_path(&command), Some(PathBuf::from("/tmp/args")));
        assert_eq!(
            staged_root(42),
            PathBuf::from("/var/cache/zapret-zen/active-42")
        );
        // The temp tree has no lib/, so no override is returned.
        assert!(engine_library_dir(&command).is_none());
    }
}
