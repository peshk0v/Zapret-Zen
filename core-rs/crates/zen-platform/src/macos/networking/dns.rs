//! macOS system DNS configuration through `networksetup` and `scutil`.
//!
//! `networksetup -getdnsservers/-setdnsservers <service>` is the persistent,
//! documented interface used by macOS for per-service DNS settings. Unlike
//! Linux, `/etc/resolv.conf` is not authoritative (configd/Dynamic Store is).
//! Changes require administrator/root privileges; this module never elevates
//! itself and fails with [`PlatformError::PermissionDenied`] when macOS rejects
//! the command.
//!
//! Every apply is transactional: the previous per-service servers are captured
//! first, the new servers are verified by reading them back, cache flush is
//! performed, and any failure rolls the already-changed services back.

use std::net::IpAddr;
use std::str::FromStr;

use serde::{Deserialize, Serialize};

use crate::traits::{PlatformError, Result};

use super::super::commands::{CommandRunner, classify_failure};
use super::network::{self, NetworkService};

pub const BACKEND: &str = "networksetup";

fn default_backend() -> String {
    BACKEND.to_string()
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct DnsServiceState {
    pub service: String,
    #[serde(default)]
    pub device: Option<String>,
    #[serde(default)]
    pub ipv4: Vec<String>,
    #[serde(default)]
    pub ipv6: Vec<String>,
    #[serde(default)]
    pub manual: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct ResolverInfo {
    pub resolver: String,
    #[serde(default)]
    pub nameservers: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct DnsSnapshot {
    #[serde(default = "default_backend")]
    pub backend: String,
    #[serde(default)]
    pub services: Vec<DnsServiceState>,
    #[serde(default)]
    pub resolvers: Vec<ResolverInfo>,
}

fn push_unique(target: &mut Vec<String>, value: String) {
    if !target.iter().any(|item| item == &value) {
        target.push(value);
    }
}

fn parse_ip(raw: &str) -> Result<IpAddr> {
    let trimmed = raw.trim();
    IpAddr::from_str(trimmed)
        .map_err(|_| PlatformError::Other(format!("invalid DNS server address: {raw:?}")))
}

/// Validate and canonicalise the IPv4/IPv6 server lists. At least one server
/// is required and each entry must belong to the list it was passed in.
pub fn validate_servers(ipv4: &[String], ipv6: &[String]) -> Result<Vec<String>> {
    let mut servers = Vec::new();
    for raw in ipv4 {
        let address = parse_ip(raw)?;
        if !matches!(address, IpAddr::V4(_)) {
            return Err(PlatformError::Other(format!(
                "expected an IPv4 DNS server, got: {raw}"
            )));
        }
        push_unique(&mut servers, address.to_string());
    }
    for raw in ipv6 {
        let address = parse_ip(raw)?;
        if !matches!(address, IpAddr::V6(_)) {
            return Err(PlatformError::Other(format!(
                "expected an IPv6 DNS server, got: {raw}"
            )));
        }
        push_unique(&mut servers, address.to_string());
    }
    if servers.is_empty() {
        return Err(PlatformError::Other(
            "no DNS servers were provided".to_string(),
        ));
    }
    Ok(servers)
}

/// Parse `networksetup -getdnsservers` output. The "There aren't any DNS
/// Servers set" message means DHCP/default (an empty manual list).
pub fn parse_dns_servers(output: &str) -> Result<Vec<String>> {
    let lowered = output.to_ascii_lowercase();
    if lowered.contains("there aren't any dns servers")
        || lowered.contains("there are no dns servers")
    {
        return Ok(Vec::new());
    }
    if lowered.contains("** error") {
        let detail = output
            .lines()
            .find(|line| line.to_ascii_lowercase().contains("** error"))
            .unwrap_or(output)
            .trim();
        return Err(PlatformError::Other(format!(
            "networksetup rejected the DNS query: {detail}"
        )));
    }
    let mut servers = Vec::new();
    for token in output.split_whitespace() {
        let token = token.trim_matches(|ch| ch == ',' || ch == ';');
        if token.is_empty() {
            continue;
        }
        let address = IpAddr::from_str(token).map_err(|_| {
            PlatformError::Other(format!("unexpected networksetup DNS output: {token}"))
        })?;
        push_unique(&mut servers, address.to_string());
    }
    Ok(servers)
}

fn split_families(servers: &[String]) -> (Vec<String>, Vec<String>) {
    let mut ipv4 = Vec::new();
    let mut ipv6 = Vec::new();
    for server in servers {
        let Ok(address) = IpAddr::from_str(server) else {
            continue;
        };
        match address {
            IpAddr::V4(_) => push_unique(&mut ipv4, address.to_string()),
            IpAddr::V6(_) => push_unique(&mut ipv6, address.to_string()),
        }
    }
    (ipv4, ipv6)
}

fn combined_servers(ipv4: &[String], ipv6: &[String]) -> Vec<String> {
    let mut servers = Vec::new();
    for server in ipv4.iter().chain(ipv6.iter()) {
        push_unique(&mut servers, server.clone());
    }
    servers
}

pub fn get_service_servers(runner: &dyn CommandRunner, service: &str) -> Result<Vec<String>> {
    network::validate_service_name(service)?;
    let output = runner.run(
        "networksetup",
        &["-getdnsservers".to_string(), service.to_string()],
    )?;
    if !output.success {
        return Err(classify_failure(
            &format!("networksetup -getdnsservers {service}"),
            &output,
        ));
    }
    parse_dns_servers(&output.stdout)
}

fn set_service_servers(
    runner: &dyn CommandRunner,
    service: &str,
    servers: &[String],
) -> Result<()> {
    network::validate_service_name(service)?;
    let mut args = vec!["-setdnsservers".to_string(), service.to_string()];
    if servers.is_empty() {
        args.push("Empty".to_string());
    } else {
        args.extend(servers.iter().cloned());
    }
    let output = runner.run("networksetup", &args)?;
    if !output.success {
        return Err(classify_failure(
            &format!("networksetup -setdnsservers {service}"),
            &output,
        ));
    }
    // networksetup has historically returned exit status 0 with `** Error:` on
    // stdout for rejected settings; never treat that as success.
    let combined = format!("{}\n{}", output.stdout, output.stderr).to_ascii_lowercase();
    if combined.contains("** error") {
        let detail = format!("{}\n{}", output.stdout, output.stderr);
        let line = detail
            .lines()
            .find(|line| line.to_ascii_lowercase().contains("** error"))
            .unwrap_or(detail.trim());
        return Err(PlatformError::Other(format!(
            "networksetup -setdnsservers {service} rejected the configuration: {}",
            line.trim()
        )));
    }
    Ok(())
}

/// Parse `scutil --dns` resolver blocks for diagnostics.
pub fn parse_scutil_dns(output: &str) -> Vec<ResolverInfo> {
    let mut resolvers: Vec<ResolverInfo> = Vec::new();
    for raw in output.lines() {
        let line = raw.trim();
        if line.starts_with("resolver #") {
            resolvers.push(ResolverInfo {
                resolver: line.trim_end_matches(':').to_string(),
                nameservers: Vec::new(),
            });
            continue;
        }
        let Some(current) = resolvers.last_mut() else {
            continue;
        };
        let Some((key, value)) = line.split_once(':') else {
            continue;
        };
        if !key.trim().to_ascii_lowercase().starts_with("nameserver") {
            continue;
        }
        if let Ok(address) = IpAddr::from_str(value.trim()) {
            push_unique(&mut current.nameservers, address.to_string());
        }
    }
    resolvers
}

/// Snapshot the enabled, non-VPN network services and their manual DNS servers.
pub fn snapshot(runner: &dyn CommandRunner) -> Result<DnsSnapshot> {
    let services = network::list_services(runner)?;
    let targets: Vec<NetworkService> = services
        .into_iter()
        .filter(|service| service.enabled && !network::is_ignored_service(&service.name))
        .collect();
    if targets.is_empty() {
        return Err(PlatformError::Other(
            "macOS DNS: no enabled network services found".to_string(),
        ));
    }
    let mut entries = Vec::with_capacity(targets.len());
    for service in targets {
        let servers = get_service_servers(runner, &service.name)?;
        let (ipv4, ipv6) = split_families(&servers);
        entries.push(DnsServiceState {
            service: service.name,
            device: service.device,
            ipv4,
            ipv6,
            manual: !servers.is_empty(),
        });
    }
    let resolvers = runner
        .run("scutil", &["--dns".to_string()])
        .ok()
        .filter(|output| output.success)
        .map(|output| parse_scutil_dns(&output.stdout))
        .unwrap_or_default();
    Ok(DnsSnapshot {
        backend: BACKEND.to_string(),
        services: entries,
        resolvers,
    })
}

fn target_services(
    runner: &dyn CommandRunner,
    snapshot: &DnsSnapshot,
) -> Result<Vec<(String, Option<String>)>> {
    let mut targets: Vec<(String, Option<String>)> = snapshot
        .services
        .iter()
        .filter(|state| !state.service.trim().is_empty())
        .map(|state| (state.service.clone(), state.device.clone()))
        .collect();
    if targets.is_empty() {
        let services = network::list_services(runner)?;
        targets = services
            .into_iter()
            .filter(|service| service.enabled && !network::is_ignored_service(&service.name))
            .map(|service| (service.name, service.device))
            .collect();
    }
    if targets.is_empty() {
        return Err(PlatformError::Other(
            "macOS DNS: no enabled network services found".to_string(),
        ));
    }
    Ok(targets)
}

fn state_for(
    runner: &dyn CommandRunner,
    service: &str,
    device: Option<String>,
    fallback: Option<&DnsServiceState>,
) -> Result<DnsServiceState> {
    if let Some(state) = fallback {
        return Ok(state.clone());
    }
    let servers = get_service_servers(runner, service)?;
    let (ipv4, ipv6) = split_families(&servers);
    Ok(DnsServiceState {
        service: service.to_string(),
        device,
        ipv4,
        ipv6,
        manual: !servers.is_empty(),
    })
}

fn same_servers(current: &[String], expected: &[String]) -> bool {
    let mut current_sorted = current.to_vec();
    current_sorted.sort();
    let mut expected_sorted = expected.to_vec();
    expected_sorted.sort();
    current_sorted == expected_sorted
}

fn verify_service(runner: &dyn CommandRunner, service: &str, expected: &[String]) -> Result<()> {
    let current = get_service_servers(runner, service)?;
    if !same_servers(&current, expected) {
        return Err(PlatformError::Other(format!(
            "macOS DNS verification failed for {service}: expected [{}], got [{}]",
            expected.join(", "),
            current.join(", ")
        )));
    }
    Ok(())
}

/// Apply DNS servers to every service in the snapshot (or all enabled
/// non-VPN services when the snapshot has none). The operation is transactional:
/// mismatched readback or any command failure rolls back changed services.
pub fn apply(
    runner: &dyn CommandRunner,
    snapshot: &DnsSnapshot,
    ipv4: &[String],
    ipv6: &[String],
) -> Result<()> {
    if !snapshot.backend.trim().is_empty() && snapshot.backend != BACKEND {
        return Err(PlatformError::Other(format!(
            "unsupported macOS DNS backend in snapshot: {}",
            snapshot.backend
        )));
    }
    let servers = validate_servers(ipv4, ipv6)?;
    let targets = target_services(runner, snapshot)?;
    let mut originals = Vec::with_capacity(targets.len());
    for (service, device) in &targets {
        let fallback = snapshot
            .services
            .iter()
            .find(|state| state.service == *service);
        originals.push(state_for(runner, service, device.clone(), fallback)?);
    }

    let mut changed: Vec<usize> = Vec::new();
    let result = (|| -> Result<()> {
        for (index, (service, _)) in targets.iter().enumerate() {
            set_service_servers(runner, service, &servers)?;
            changed.push(index);
        }
        for (service, _) in &targets {
            verify_service(runner, service, &servers)?;
        }
        flush_cache(runner)?;
        Ok(())
    })();

    if let Err(error) = result {
        let mut rollback_errors = Vec::new();
        for index in changed.into_iter().rev() {
            let original = &originals[index];
            let original_servers = combined_servers(&original.ipv4, &original.ipv6);
            if let Err(rollback_error) =
                set_service_servers(runner, &original.service, &original_servers)
            {
                rollback_errors.push(format!("{}: {rollback_error}", original.service));
            }
        }
        let _ = flush_cache(runner);
        if rollback_errors.is_empty() {
            return Err(error);
        }
        return Err(PlatformError::Other(format!(
            "{error}; DNS rollback failed: {}",
            rollback_errors.join("; ")
        )));
    }
    Ok(())
}

/// Restore per-service DNS servers from a snapshot. Empty lists mean DHCP and
/// are restored with `networksetup -setdnsservers <service> Empty`.
pub fn restore(runner: &dyn CommandRunner, snapshot: &DnsSnapshot) -> Result<()> {
    if !snapshot.backend.trim().is_empty() && snapshot.backend != BACKEND {
        return Err(PlatformError::Other(format!(
            "unsupported macOS DNS backend in snapshot: {}",
            snapshot.backend
        )));
    }
    if snapshot.services.is_empty() {
        return Ok(());
    }
    let mut errors = Vec::new();
    let mut changed = false;
    for state in &snapshot.services {
        if state.service.trim().is_empty() {
            errors.push("empty service name in DNS snapshot".to_string());
            continue;
        }
        let servers = combined_servers(&state.ipv4, &state.ipv6);
        match set_service_servers(runner, &state.service, &servers) {
            Ok(()) => {
                changed = true;
                if let Err(error) = verify_service(runner, &state.service, &servers) {
                    errors.push(error.to_string());
                }
            }
            Err(error) => errors.push(format!("{}: {error}", state.service)),
        }
    }
    if changed {
        if let Err(error) = flush_cache(runner) {
            errors.push(error.to_string());
        }
    }
    if errors.is_empty() {
        Ok(())
    } else {
        Err(PlatformError::Other(format!(
            "macOS DNS restore failed: {}",
            errors.join("; ")
        )))
    }
}

/// Reset DNS servers to DHCP/default for the snapshot services (or all enabled
/// non-VPN services when no snapshot is provided).
pub fn reset(runner: &dyn CommandRunner, snapshot: Option<&DnsSnapshot>) -> Result<()> {
    let targets: Vec<String> = match snapshot {
        Some(snapshot) if !snapshot.services.is_empty() => snapshot
            .services
            .iter()
            .map(|state| state.service.trim().to_string())
            .filter(|name| !name.is_empty())
            .collect(),
        _ => {
            let services = network::list_services(runner)?;
            services
                .into_iter()
                .filter(|service| service.enabled && !network::is_ignored_service(&service.name))
                .map(|service| service.name)
                .collect()
        }
    };
    if targets.is_empty() {
        return Err(PlatformError::Other(
            "macOS DNS: no enabled network services found".to_string(),
        ));
    }
    let mut errors = Vec::new();
    let mut changed = false;
    for service in &targets {
        match set_service_servers(runner, service, &[]) {
            Ok(()) => {
                changed = true;
                if let Err(error) = verify_service(runner, service, &[]) {
                    errors.push(error.to_string());
                }
            }
            Err(error) => errors.push(format!("{service}: {error}")),
        }
    }
    if changed {
        if let Err(error) = flush_cache(runner) {
            errors.push(error.to_string());
        }
    }
    if errors.is_empty() {
        Ok(())
    } else {
        Err(PlatformError::Other(format!(
            "macOS DNS reset failed: {}",
            errors.join("; ")
        )))
    }
}

/// Flush the macOS DNS cache (`dscacheutil` and `mDNSResponder` HUP).
pub fn flush_cache(runner: &dyn CommandRunner) -> Result<()> {
    let commands: [(&str, &[&str]); 2] = [
        ("dscacheutil", &["-flushcache"]),
        ("killall", &["-HUP", "mDNSResponder"]),
    ];
    let mut errors: Vec<PlatformError> = Vec::new();
    for (program, args) in commands {
        let owned: Vec<String> = args.iter().map(|value| value.to_string()).collect();
        match runner.run(program, &owned) {
            Ok(output) if output.success => {}
            Ok(output) => errors.push(classify_failure(
                &format!("{program} {}", args.join(" ")),
                &output,
            )),
            Err(error) => errors.push(error),
        }
    }
    if errors.is_empty() {
        return Ok(());
    }
    if errors.len() == 1 {
        return Err(errors.remove(0));
    }
    let detail = errors
        .iter()
        .map(|error| error.to_string())
        .collect::<Vec<_>>()
        .join("; ");
    Err(PlatformError::Other(format!(
        "macOS DNS cache flush failed: {detail}"
    )))
}
