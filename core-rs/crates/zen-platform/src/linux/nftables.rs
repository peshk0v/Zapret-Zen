//! nftables backend (the primary Linux capture path).
//!
//! The table layout follows the upstream zapret2 example: a `postrouting`
//! chain for outgoing packets (`ct original packets 1-12`), a `prerouting`
//! chain for incoming packets (`ct reply packets 1-12`), and an `output/raw`
//! chain that marks already-processed packets `notrack`. Every chain is guarded
//! by `meta mark and 0x40000000 == 0`, so a packet queued once is never queued
//! again.

use std::sync::Arc;

use crate::traits::{CaptureConfig, FirewallRule, PlatformError, Result};

use super::firewall::{CAPTURE_MARK, CommandOutput, CommandRunner, FirewallBackend};

pub const TABLE: &str = "zapret_zen";
pub const QUIC_TABLE: &str = "zapret_zen_quic";

const CHAIN_POST: &str = "post";
const CHAIN_PRE: &str = "pre";
const CHAIN_PREDEFRAG: &str = "predefrag";

/// Local destinations that must not be sent through userspace.
const LOCAL_V4: &str = "{10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,127.0.0.0/8}";
const LOCAL_V6: &str = "{::1,fe80::/10}";

pub struct NftablesBackend {
    runner: Arc<dyn CommandRunner>,
}

impl NftablesBackend {
    pub fn new(runner: Arc<dyn CommandRunner>) -> Self {
        Self { runner }
    }

    pub fn available(&self) -> bool {
        self.run(&["--version"])
            .map(|output| output.success)
            .unwrap_or(false)
    }

    fn run(&self, args: &[&str]) -> Result<CommandOutput> {
        let args: Vec<String> = args.iter().map(|value| value.to_string()).collect();
        self.runner.run("nft", &args)
    }

    fn run_ok(&self, args: &[&str]) -> Result<()> {
        let output = self.run(args)?;
        if output.success {
            return Ok(());
        }
        Err(PlatformError::Other(format!(
            "nft {} failed: {}",
            args.join(" "),
            output.stderr.trim()
        )))
    }

    fn run_ignore(&self, args: &[&str]) {
        let _ = self.run(args);
    }

    fn add_chain(&self, name: &str, hook: &str, priority: i32) -> Result<()> {
        let definition = format!("{{type filter hook {hook} priority {priority};}}");
        self.run_ok(&["add", "chain", "inet", TABLE, name, &definition])
    }

    fn add_chain_rule(&self, chain: &str, expression: &[&str]) -> Result<()> {
        let mut args = vec!["add", "rule", "inet", TABLE, chain];
        args.extend_from_slice(expression);
        self.run_ok(&args)
    }
}

impl FirewallBackend for NftablesBackend {
    fn name(&self) -> &'static str {
        "nftables"
    }

    fn apply(&self, config: &CaptureConfig) -> Result<()> {
        if !config.has_ports() {
            return Err(PlatformError::Other(
                "capture plan has no TCP/UDP ports; refusing to queue all traffic".to_string(),
            ));
        }
        if !config.plan.raw_parts.is_empty() {
            return Err(PlatformError::Other(format!(
                "WinDivert raw filters cannot be applied to nftables: {:?}",
                config.plan.raw_parts
            )));
        }

        // Idempotent apply: remove the previous table, then recreate it.
        self.run_ignore(&["delete", "table", "inet", TABLE]);
        self.run_ok(&["add", "table", "inet", TABLE])?;
        self.add_chain(CHAIN_POST, "postrouting", 101)?;
        self.add_chain(CHAIN_PRE, "prerouting", -101)?;
        self.add_chain(CHAIN_PREDEFRAG, "output", -401)?;
        self.add_chain_rule(
            CHAIN_PREDEFRAG,
            &["mark", "&", "0x40000000", "!=", "0x00000000", "notrack"],
        )?;

        let qnum = config.qnum.to_string();
        for (protocol, ports, direction) in [
            ("tcp", &config.plan.tcp_out, Direction::Out),
            ("udp", &config.plan.udp_out, Direction::Out),
            ("tcp", &config.plan.tcp_in, Direction::In),
            ("udp", &config.plan.udp_in, Direction::In),
        ] {
            if ports.is_empty() {
                continue;
            }
            let chain = match direction {
                Direction::Out => CHAIN_POST,
                Direction::In => CHAIN_PRE,
            };
            let port_set = port_set(ports);
            let (port_keyword, ct_direction, iface_keyword) = match direction {
                Direction::Out => ("dport", "original", "oifname"),
                Direction::In => ("sport", "reply", "iifname"),
            };
            for family in [Family::V4, Family::V6] {
                let local = family.local_expression(direction);
                self.add_chain_rule(
                    chain,
                    &[
                        "meta",
                        "mark",
                        "and",
                        "0x40000000",
                        "==",
                        "0",
                        iface_keyword,
                        "!=",
                        "\"lo\"",
                        "meta",
                        "nfproto",
                        local.0,
                        local.1,
                        "!=",
                        local.2,
                        protocol,
                        port_keyword,
                        &port_set,
                        "ct",
                        ct_direction,
                        "packets",
                        "1-12",
                        "queue",
                        "num",
                        &qnum,
                        "bypass",
                    ],
                )?;
            }
        }

        // Best effort: out-of-order retransmissions after desync confuse
        // conntrack. `nf_conntrack_tcp_be_liberal=1` is safe and idempotent.
        let sysctl_args = vec![
            "-w".to_string(),
            "net.netfilter.nf_conntrack_tcp_be_liberal=1".to_string(),
        ];
        let _ = self.runner.run("sysctl", &sysctl_args);
        Ok(())
    }

    fn teardown(&self) -> Result<()> {
        self.run_ignore(&["delete", "table", "inet", TABLE]);
        Ok(())
    }

    fn is_active(&self) -> Result<bool> {
        Ok(self.run(&["list", "table", "inet", TABLE])?.success)
    }

    fn watchdog_teardown_script(&self) -> String {
        format!(
            "nft delete table inet {TABLE} >/dev/null 2>&1 || true; \
             nft delete table inet {QUIC_TABLE} >/dev/null 2>&1 || true"
        )
    }

    fn rule_exists(&self, _name: &str) -> Result<bool> {
        Ok(self.run(&["list", "table", "inet", QUIC_TABLE])?.success)
    }

    fn add_rule(&self, rule: &FirewallRule) -> Result<()> {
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
            "drop"
        } else {
            "accept"
        };
        let ports = rule.remote_ports.trim();
        if ports.is_empty() {
            return Err(PlatformError::Other(
                "firewall rule has no remote ports".to_string(),
            ));
        }
        self.run_ignore(&["delete", "table", "inet", QUIC_TABLE]);
        self.run_ok(&["add", "table", "inet", QUIC_TABLE])?;
        let chain = "{type filter hook output priority filter;}";
        self.run_ok(&["add", "chain", "inet", QUIC_TABLE, "out", chain])?;
        let port_set = format!("{{{ports}}}");
        self.run_ok(&[
            "add",
            "rule",
            "inet",
            QUIC_TABLE,
            "out",
            protocol.as_str(),
            "dport",
            port_set.as_str(),
            action,
        ])
    }

    fn delete_rule(&self, _name: &str) -> Result<()> {
        self.run_ignore(&["delete", "table", "inet", QUIC_TABLE]);
        Ok(())
    }
}

#[derive(Clone, Copy)]
enum Direction {
    Out,
    In,
}

#[derive(Clone, Copy)]
enum Family {
    V4,
    V6,
}

impl Family {
    /// Returns the three tokens `meta nfproto`, `ip|ip6`, and the address set.
    fn local_expression(self, direction: Direction) -> (&'static str, &'static str, &'static str) {
        let (proto, field) = match (self, direction) {
            (Family::V4, Direction::Out) => ("ipv4", "ip daddr"),
            (Family::V4, Direction::In) => ("ipv4", "ip saddr"),
            (Family::V6, Direction::Out) => ("ipv6", "ip6 daddr"),
            (Family::V6, Direction::In) => ("ipv6", "ip6 saddr"),
        };
        let set = match self {
            Family::V4 => LOCAL_V4,
            Family::V6 => LOCAL_V6,
        };
        // nft treats an address set as one expression: `ip daddr != { ... }`.
        (proto, field, set)
    }
}

/// `{80,443}` / `{1000-2000,443}` for an nftables set literal.
pub fn port_set(ranges: &[(u16, u16)]) -> String {
    format!("{{{}}}", zen_core::ports::format_port_ranges(ranges))
}

/// Constant marker value used in the generated rules and in diagnostics.
pub fn capture_mark() -> u32 {
    CAPTURE_MARK
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;
    use std::sync::Mutex;

    use super::*;

    #[derive(Default)]
    struct FakeRunner {
        calls: Mutex<Vec<Vec<String>>>,
        responses: Mutex<HashMap<String, bool>>,
    }

    impl FakeRunner {
        fn calls(&self) -> Vec<Vec<String>> {
            self.calls.lock().unwrap().clone()
        }
    }

    impl CommandRunner for FakeRunner {
        fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
            if program != "nft" {
                return Ok(CommandOutput::ok(""));
            }
            self.calls.lock().unwrap().push(args.to_vec());
            let key = args.join(" ");
            let success = *self.responses.lock().unwrap().get(&key).unwrap_or(&true);
            Ok(if success {
                CommandOutput::ok("")
            } else {
                CommandOutput::failed("missing")
            })
        }
    }

    fn config(plan: zen_core::command::CapturePlan, qnum: u16) -> CaptureConfig {
        CaptureConfig::new(qnum, plan)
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
    fn apply_creates_the_upstream_table_and_queues_both_directions() {
        let runner = Arc::new(FakeRunner::default());
        let backend = NftablesBackend::new(runner.clone());
        backend.apply(&config(sample_plan(), 200)).unwrap();

        let calls = runner.calls();
        assert!(
            calls
                .iter()
                .any(|args| args.join(" ") == format!("delete table inet {TABLE}"))
        );
        assert!(
            calls
                .iter()
                .any(|args| args.join(" ") == format!("add table inet {TABLE}"))
        );
        assert!(calls.iter().any(|args| {
            let joined = args.join(" ");
            joined.contains("post") && joined.contains("postrouting")
        }));
        assert!(calls.iter().any(|args| {
            let joined = args.join(" ");
            joined.contains("pre") && joined.contains("prerouting")
        }));
        assert!(
            calls
                .iter()
                .any(|args| args.contains(&"predefrag".to_string())
                    && args.contains(&"notrack".to_string()))
        );

        let queue_rules: Vec<&Vec<String>> = calls
            .iter()
            .filter(|args| args.iter().any(|arg| arg == "queue"))
            .collect();
        assert!(!queue_rules.is_empty());
        for rule in &queue_rules {
            let joined = rule.join(" ");
            assert!(joined.contains("0x40000000"), "{joined}");
            assert!(joined.contains("queue num 200 bypass"), "{joined}");
            assert!(joined.contains("1-12"), "{joined}");
        }
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("dport {80,443}"))
        );
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("ct original packets"))
        );
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("ct reply packets"))
        );
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("ip daddr !="))
        );
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("ip6 daddr !="))
        );
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("oifname != \"lo\""))
        );
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("iifname != \"lo\""))
        );
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("nfproto ipv4"))
        );
        assert!(
            queue_rules
                .iter()
                .any(|rule| rule.join(" ").contains("nfproto ipv6"))
        );
    }

    #[test]
    fn applying_twice_deletes_the_table_before_recreating_it() {
        let runner = Arc::new(FakeRunner::default());
        let backend = NftablesBackend::new(runner.clone());
        backend.apply(&config(sample_plan(), 200)).unwrap();
        backend.apply(&config(sample_plan(), 201)).unwrap();
        let deletes = runner
            .calls()
            .iter()
            .filter(|args| args.join(" ") == format!("delete table inet {TABLE}"))
            .count();
        assert_eq!(deletes, 2);
    }

    #[test]
    fn teardown_deletes_the_table_and_is_idempotent() {
        let runner = Arc::new(FakeRunner::default());
        let backend = NftablesBackend::new(runner.clone());
        backend.teardown().unwrap();
        backend.teardown().unwrap();
        let deletes = runner
            .calls()
            .iter()
            .filter(|args| args.join(" ") == format!("delete table inet {TABLE}"))
            .count();
        assert_eq!(deletes, 2);
    }

    #[test]
    fn an_empty_plan_is_refused_instead_of_queuing_everything() {
        let runner = Arc::new(FakeRunner::default());
        let backend = NftablesBackend::new(runner);
        let error = backend
            .apply(&config(zen_core::command::CapturePlan::default(), 200))
            .unwrap_err();
        assert!(error.to_string().contains("no TCP/UDP ports"));
    }

    #[test]
    fn raw_windivert_filters_are_refused() {
        let runner = Arc::new(FakeRunner::default());
        let backend = NftablesBackend::new(runner);
        let plan = zen_core::command::CapturePlan {
            tcp_out: vec![(443, 443)],
            raw_parts: vec!["ifIdx != 3".to_string()],
            ..zen_core::command::CapturePlan::default()
        };
        let error = backend.apply(&config(plan, 200)).unwrap_err();
        assert!(error.to_string().contains("raw filters"));
    }

    #[test]
    fn quic_block_rule_uses_a_dedicated_table() {
        let runner = Arc::new(FakeRunner::default());
        let backend = NftablesBackend::new(runner.clone());
        backend
            .add_rule(&FirewallRule {
                name: "Zapret-Zen Block QUIC".into(),
                direction: "out".into(),
                action: "block".into(),
                protocol: "udp".into(),
                remote_ports: "443".into(),
            })
            .unwrap();
        let calls = runner.calls();
        assert!(
            calls
                .iter()
                .any(|args| args.join(" ") == format!("delete table inet {QUIC_TABLE}"))
        );
        assert!(calls.iter().any(|args| {
            let joined = args.join(" ");
            joined.contains("add rule inet zapret_zen_quic out udp dport {443} drop")
        }));
        backend.delete_rule("Zapret-Zen Block QUIC").unwrap();
    }

    #[test]
    fn port_set_renders_ranges() {
        assert_eq!(port_set(&[(80, 80), (443, 443)]), "{80,443}");
        assert_eq!(port_set(&[(1000, 2000)]), "{1000-2000}");
    }

    #[test]
    fn capture_mark_matches_the_upstream_value() {
        assert_eq!(capture_mark(), 0x4000_0000);
    }
}
