//! iptables fallback for hosts where nftables is unavailable.
//!
//! The same plan is expressed with `mangle` chains and `NFQUEUE`. Packet-count
//! limiting uses `connbytes` (`ct original/reply packets` in nftables), and the
//! raw table marks already-processed packets `CT --notrack`.

use std::sync::Arc;

use crate::traits::{CaptureConfig, FirewallRule, PlatformError, Result};

use super::firewall::{CommandOutput, CommandRunner, FirewallBackend};

pub const OUT_CHAIN: &str = "ZAPRET_ZEN_OUT";
pub const IN_CHAIN: &str = "ZAPRET_ZEN_PRE";
pub const RAW_CHAIN: &str = "ZAPRET_ZEN_RAW";
pub const QUIC_CHAIN: &str = "ZAPRET_ZEN_QUIC";

const LOCAL_V4: [&str; 5] = [
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "127.0.0.0/8",
];
const LOCAL_V6: [&str; 2] = ["::1", "fe80::/10"];
const MULTIPORT_LIMIT: usize = 15;

pub struct IptablesBackend {
    runner: Arc<dyn CommandRunner>,
}

impl IptablesBackend {
    pub fn new(runner: Arc<dyn CommandRunner>) -> Self {
        Self { runner }
    }

    pub fn available(&self) -> bool {
        self.run("iptables", &["--version"])
            .map(|output| output.success)
            .unwrap_or(false)
    }

    fn ip6tables_available(&self) -> bool {
        self.run("ip6tables", &["--version"])
            .map(|output| output.success)
            .unwrap_or(false)
    }

    fn run(&self, program: &str, args: &[&str]) -> Result<CommandOutput> {
        let args: Vec<String> = args.iter().map(|value| value.to_string()).collect();
        self.runner.run(program, &args)
    }

    fn run_ok(&self, program: &str, args: &[&str]) -> Result<()> {
        let output = self.run(program, args)?;
        if output.success {
            return Ok(());
        }
        Err(PlatformError::Other(format!(
            "{program} {} failed: {}",
            args.join(" "),
            output.stderr.trim()
        )))
    }

    fn run_ignore(&self, program: &str, args: &[&str]) {
        let _ = self.run(program, args);
    }

    fn cleanup_capture(&self, program: &str) {
        for (table, chain, parent) in [
            ("mangle", OUT_CHAIN, "OUTPUT"),
            ("mangle", IN_CHAIN, "PREROUTING"),
            ("raw", RAW_CHAIN, "PREROUTING"),
            ("raw", RAW_CHAIN, "OUTPUT"),
        ] {
            self.run_ignore(program, &["-t", table, "-D", parent, "-j", chain]);
            self.run_ignore(program, &["-t", table, "-F", chain]);
            self.run_ignore(program, &["-t", table, "-X", chain]);
        }
    }

    fn apply_family(&self, program: &str, config: &CaptureConfig, ipv6: bool) -> Result<()> {
        self.cleanup_capture(program);

        for (table, chain, parent) in [
            ("mangle", OUT_CHAIN, "OUTPUT"),
            ("mangle", IN_CHAIN, "PREROUTING"),
            ("raw", RAW_CHAIN, "PREROUTING"),
        ] {
            self.run_ok(program, &["-t", table, "-N", chain])?;
            self.run_ok(program, &["-t", table, "-A", parent, "-j", chain])?;
        }
        self.run_ok(program, &["-t", "raw", "-A", "OUTPUT", "-j", RAW_CHAIN])?;
        self.run_ok(
            program,
            &[
                "-t",
                "raw",
                "-A",
                RAW_CHAIN,
                "-m",
                "mark",
                "--mark",
                "0x40000000/0x40000000",
                "-j",
                "CT",
                "--notrack",
            ],
        )?;

        let qnum = config.qnum.to_string();
        for (protocol, ranges, direction) in [
            ("tcp", &config.plan.tcp_out, Direction::Out),
            ("udp", &config.plan.udp_out, Direction::Out),
            ("tcp", &config.plan.tcp_in, Direction::In),
            ("udp", &config.plan.udp_in, Direction::In),
        ] {
            if ranges.is_empty() {
                continue;
            }
            for chunk in chunk_ranges(ranges) {
                let ports = zen_core::ports::format_port_ranges(&chunk);
                let (chain, iface_flag, port_flag, address_flag, addresses, ct_direction) =
                    match direction {
                        Direction::Out => {
                            ("mangle", "-o", "--dports", "-d", &LOCAL_V4[..], "original")
                        }
                        Direction::In => ("mangle", "-i", "--sports", "-s", &LOCAL_V4[..], "reply"),
                    };
                let chain_name = match direction {
                    Direction::Out => OUT_CHAIN,
                    Direction::In => IN_CHAIN,
                };
                let addresses: &[&str] = if ipv6 {
                    match direction {
                        Direction::Out | Direction::In => &LOCAL_V6[..],
                    }
                } else {
                    addresses
                };
                let mut args: Vec<String> = vec![
                    "-t".into(),
                    chain.into(),
                    "-A".into(),
                    chain_name.into(),
                    "-m".into(),
                    "mark".into(),
                    "!".into(),
                    "--mark".into(),
                    "0x40000000/0x40000000".into(),
                    "!".into(),
                    iface_flag.into(),
                    "lo".into(),
                ];
                for address in addresses {
                    args.push("!".into());
                    args.push(address_flag.into());
                    args.push((*address).to_string());
                }
                args.extend([
                    "-p".into(),
                    protocol.into(),
                    "-m".into(),
                    "multiport".into(),
                    port_flag.into(),
                    ports,
                    "-m".into(),
                    "connbytes".into(),
                    "--connbytes".into(),
                    "1:12".into(),
                    "--connbytes-dir".into(),
                    ct_direction.into(),
                    "--connbytes-mode".into(),
                    "packets".into(),
                    "-j".into(),
                    "NFQUEUE".into(),
                    "--queue-num".into(),
                    qnum.clone(),
                    "--queue-bypass".into(),
                ]);
                let refs: Vec<&str> = args.iter().map(String::as_str).collect();
                self.run_ok(program, &refs)?;
            }
        }
        Ok(())
    }
}

#[derive(Clone, Copy)]
enum Direction {
    Out,
    In,
}

impl FirewallBackend for IptablesBackend {
    fn name(&self) -> &'static str {
        "iptables"
    }

    fn apply(&self, config: &CaptureConfig) -> Result<()> {
        if !config.has_ports() {
            return Err(PlatformError::Other(
                "capture plan has no TCP/UDP ports; refusing to queue all traffic".to_string(),
            ));
        }
        if !config.plan.raw_parts.is_empty() {
            return Err(PlatformError::Other(format!(
                "WinDivert raw filters cannot be applied to iptables: {:?}",
                config.plan.raw_parts
            )));
        }
        self.apply_family("iptables", config, false)?;
        if self.ip6tables_available() {
            self.apply_family("ip6tables", config, true)?;
        }
        Ok(())
    }

    fn teardown(&self) -> Result<()> {
        self.cleanup_capture("iptables");
        if self.ip6tables_available() {
            self.cleanup_capture("ip6tables");
        }
        Ok(())
    }

    fn is_active(&self) -> Result<bool> {
        Ok(self
            .run(
                "iptables",
                &["-t", "mangle", "-C", "OUTPUT", "-j", OUT_CHAIN],
            )?
            .success)
    }

    fn watchdog_teardown_script(&self) -> String {
        let mut commands = Vec::new();
        for program in ["iptables", "ip6tables"] {
            for (table, chain, parent) in [
                ("mangle", OUT_CHAIN, "OUTPUT"),
                ("mangle", IN_CHAIN, "PREROUTING"),
                ("raw", RAW_CHAIN, "PREROUTING"),
                ("raw", RAW_CHAIN, "OUTPUT"),
            ] {
                commands.push(format!(
                    "{program} -t {table} -D {parent} -j {chain} >/dev/null 2>&1 || true"
                ));
                commands.push(format!(
                    "{program} -t {table} -F {chain} >/dev/null 2>&1 || true"
                ));
                commands.push(format!(
                    "{program} -t {table} -X {chain} >/dev/null 2>&1 || true"
                ));
            }
            commands.push(format!(
                "{program} -D OUTPUT -j {QUIC_CHAIN} >/dev/null 2>&1 || true"
            ));
            commands.push(format!("{program} -F {QUIC_CHAIN} >/dev/null 2>&1 || true"));
            commands.push(format!("{program} -X {QUIC_CHAIN} >/dev/null 2>&1 || true"));
        }
        commands.join("; ")
    }

    fn rule_exists(&self, _name: &str) -> Result<bool> {
        Ok(self
            .run("iptables", &["-C", "OUTPUT", "-j", QUIC_CHAIN])?
            .success)
    }

    fn add_rule(&self, rule: &FirewallRule) -> Result<()> {
        if self.rule_exists(&rule.name)? {
            return Ok(());
        }
        self.run_ignore("iptables", &["-N", QUIC_CHAIN]);
        self.run_ignore("iptables", &["-F", QUIC_CHAIN]);
        self.run_ok("iptables", &["-I", "OUTPUT", "1", "-j", QUIC_CHAIN])?;
        let protocol = match rule.protocol.to_ascii_lowercase().as_str() {
            "tcp" | "udp" => rule.protocol.to_ascii_lowercase(),
            other => {
                return Err(PlatformError::Other(format!(
                    "unsupported firewall protocol: {other}"
                )));
            }
        };
        let action = if rule.action.eq_ignore_ascii_case("block")
            || rule.action.eq_ignore_ascii_case("drop")
        {
            "DROP"
        } else {
            "ACCEPT"
        };
        let ports = rule.remote_ports.trim();
        if ports.is_empty() {
            return Err(PlatformError::Other(
                "firewall rule has no remote ports".to_string(),
            ));
        }
        self.run_ok(
            "iptables",
            &[
                "-A",
                QUIC_CHAIN,
                "-p",
                protocol.as_str(),
                "--dport",
                ports,
                "-j",
                action,
            ],
        )
    }

    fn delete_rule(&self, _name: &str) -> Result<()> {
        self.run_ignore("iptables", &["-D", "OUTPUT", "-j", QUIC_CHAIN]);
        self.run_ignore("iptables", &["-F", QUIC_CHAIN]);
        self.run_ignore("iptables", &["-X", QUIC_CHAIN]);
        Ok(())
    }
}

/// `multiport` accepts at most 15 ranges per rule.
pub fn chunk_ranges(ranges: &[(u16, u16)]) -> Vec<Vec<(u16, u16)>> {
    ranges
        .chunks(MULTIPORT_LIMIT)
        .map(|chunk| chunk.to_vec())
        .collect()
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;
    use std::sync::Mutex;

    use super::*;

    #[derive(Default)]
    struct FakeRunner {
        calls: Mutex<Vec<(String, Vec<String>)>>,
        responses: Mutex<HashMap<String, bool>>,
    }

    impl FakeRunner {
        fn calls(&self) -> Vec<(String, Vec<String>)> {
            self.calls.lock().unwrap().clone()
        }

        fn with_ipv4_only() -> Arc<Self> {
            let runner = Arc::new(Self::default());
            runner
                .responses
                .lock()
                .unwrap()
                .insert("ip6tables --version".into(), false);
            runner
        }
    }

    impl CommandRunner for FakeRunner {
        fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
            self.calls
                .lock()
                .unwrap()
                .push((program.to_string(), args.to_vec()));
            let key = format!("{program} {}", args.join(" "));
            let success = *self.responses.lock().unwrap().get(&key).unwrap_or(&true);
            Ok(if success {
                CommandOutput::ok("")
            } else {
                CommandOutput::failed("missing")
            })
        }
    }

    fn sample_plan() -> zen_core::command::CapturePlan {
        zen_core::command::CapturePlan {
            tcp_out: vec![(80, 80), (443, 443)],
            udp_out: vec![(443, 443)],
            tcp_in: vec![(443, 443)],
            udp_in: vec![],
            raw_parts: vec![],
        }
    }

    #[test]
    fn apply_creates_mangle_chains_and_connbytes_limits() {
        let runner = FakeRunner::with_ipv4_only();
        let backend = IptablesBackend::new(runner.clone());
        backend
            .apply(&CaptureConfig::new(200, sample_plan()))
            .unwrap();
        let calls = runner.calls();
        assert!(calls.iter().any(|(program, args)| {
            program == "iptables" && args.join(" ") == "-t mangle -N ZAPRET_ZEN_OUT"
        }));
        assert!(calls.iter().any(|(program, args)| {
            program == "iptables" && args.join(" ") == "-t mangle -A OUTPUT -j ZAPRET_ZEN_OUT"
        }));
        assert!(calls.iter().any(|(program, args)| {
            program == "iptables" && args.join(" ") == "-t raw -A PREROUTING -j ZAPRET_ZEN_RAW"
        }));

        let queue_rules: Vec<&Vec<String>> = calls
            .iter()
            .filter(|(_, args)| args.iter().any(|arg| arg == "NFQUEUE"))
            .map(|(_, args)| args)
            .collect();
        assert!(!queue_rules.is_empty());
        for rule in &queue_rules {
            let joined = rule.join(" ");
            assert!(joined.contains("--mark 0x40000000/0x40000000"), "{joined}");
            assert!(joined.contains("--queue-num 200"), "{joined}");
            assert!(joined.contains("--queue-bypass"), "{joined}");
            assert!(joined.contains("--connbytes 1:12"), "{joined}");
            assert!(joined.contains("--connbytes-mode packets"), "{joined}");
            assert!(
                joined.contains("! -o lo") || joined.contains("! -i lo"),
                "{joined}"
            );
            assert!(
                joined.contains("! -d 10.0.0.0/8") || joined.contains("! -s 10.0.0.0/8"),
                "{joined}"
            );
        }
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("--dports 80,443"))
        );
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("--sports 443"))
        );
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("--connbytes-dir original"))
        );
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("--connbytes-dir reply"))
        );
    }

    #[test]
    fn ipv6_uses_ip6tables_when_present() {
        let runner = Arc::new(FakeRunner::default());
        let backend = IptablesBackend::new(runner.clone());
        backend
            .apply(&CaptureConfig::new(200, sample_plan()))
            .unwrap();
        let calls = runner.calls();
        assert!(calls.iter().any(|(program, args)| {
            program == "ip6tables" && args.iter().any(|arg| arg == "ZAPRET_ZEN_OUT")
        }));
        assert!(calls.iter().any(|(program, args)| {
            program == "ip6tables" && args.iter().any(|arg| arg == "::1")
        }));
    }

    #[test]
    fn apply_is_idempotent_by_deleting_old_chains_first() {
        let runner = FakeRunner::with_ipv4_only();
        let backend = IptablesBackend::new(runner.clone());
        backend
            .apply(&CaptureConfig::new(200, sample_plan()))
            .unwrap();
        backend
            .apply(&CaptureConfig::new(200, sample_plan()))
            .unwrap();
        let deletes = runner
            .calls()
            .iter()
            .filter(|(program, args)| {
                program == "iptables" && args.join(" ") == "-t mangle -D OUTPUT -j ZAPRET_ZEN_OUT"
            })
            .count();
        assert_eq!(deletes, 2);
    }

    #[test]
    fn teardown_removes_chains() {
        let runner = FakeRunner::with_ipv4_only();
        let backend = IptablesBackend::new(runner.clone());
        backend.teardown().unwrap();
        let calls = runner.calls();
        assert!(
            calls
                .iter()
                .any(|(_, args)| { args.join(" ") == "-t mangle -F ZAPRET_ZEN_OUT" })
        );
        assert!(
            calls
                .iter()
                .any(|(_, args)| { args.join(" ") == "-t mangle -X ZAPRET_ZEN_PRE" })
        );
    }

    #[test]
    fn multiport_rules_are_chunked() {
        let ranges: Vec<(u16, u16)> = (1..=31).map(|port| (1000 + port, 1000 + port)).collect();
        let chunks = chunk_ranges(&ranges);
        assert_eq!(chunks.len(), 3);
        assert!(chunks.iter().all(|chunk| chunk.len() <= MULTIPORT_LIMIT));
    }

    #[test]
    fn quic_rule_is_added_once() {
        let runner = Arc::new(FakeRunner::default());
        runner
            .responses
            .lock()
            .unwrap()
            .insert("iptables -C OUTPUT -j ZAPRET_ZEN_QUIC".into(), false);
        let backend = IptablesBackend::new(runner.clone());
        let rule = FirewallRule {
            name: "Zapret-Zen Block QUIC".into(),
            direction: "out".into(),
            action: "block".into(),
            protocol: "udp".into(),
            remote_ports: "443".into(),
        };
        backend.add_rule(&rule).unwrap();
        let calls = runner.calls();
        assert!(calls.iter().any(|(program, args)| {
            program == "iptables"
                && args.join(" ") == "-A ZAPRET_ZEN_QUIC -p udp --dport 443 -j DROP"
        }));
    }
}
