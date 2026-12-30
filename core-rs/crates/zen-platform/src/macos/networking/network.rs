//! macOS network service discovery and availability probes.
//!
//! All state comes from Apple's documented command-line tools:
//! `networksetup -listallnetworkservices`, `-listnetworkserviceorder`,
//! `-getinfo <service>` and `ifconfig <device>`.

use std::net::IpAddr;
use std::str::FromStr;

use serde::{Deserialize, Serialize};

use crate::traits::{PlatformError, Result};

use super::super::commands::{CommandRunner, classify_failure};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct NetworkService {
    pub name: String,
    #[serde(default)]
    pub device: Option<String>,
    #[serde(default)]
    pub enabled: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct ServiceAvailability {
    pub service: String,
    #[serde(default)]
    pub device: Option<String>,
    pub available: bool,
    #[serde(default)]
    pub ipv4: Option<String>,
    #[serde(default)]
    pub ipv6: Option<String>,
    #[serde(default)]
    pub error: Option<String>,
}

const IGNORED_SERVICE_KEYWORDS: &[&str] = &[
    "vpn",
    "wireguard",
    "tailscale",
    "zerotier",
    "ipsec",
    "l2tp",
    "pptp",
    "openvpn",
    "utun",
    "tun",
    "tap",
    "clash",
    "sing-box",
    "v2ray",
    "xray",
];

/// Services that belong to VPN/virtual tunnels are never managed by default so
/// we do not conflict with another networking service.
pub fn is_ignored_service(name: &str) -> bool {
    let lowered = name.to_ascii_lowercase();
    IGNORED_SERVICE_KEYWORDS
        .iter()
        .any(|keyword| lowered.contains(keyword))
}

/// Parse `networksetup -listallnetworkservices`.
pub fn parse_service_list(output: &str) -> Vec<NetworkService> {
    let mut services = Vec::new();
    for raw in output.lines() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with("An asterisk") {
            continue;
        }
        let (enabled, name) = match line.strip_prefix('*') {
            Some(rest) => (false, rest.trim()),
            None => (true, line),
        };
        if name.is_empty() {
            continue;
        }
        services.push(NetworkService {
            name: name.to_string(),
            device: None,
            enabled,
        });
    }
    services
}

/// Parse `networksetup -listnetworkserviceorder` into `(service, device)` rows.
pub fn parse_service_order(output: &str) -> Vec<(String, Option<String>)> {
    let mut result: Vec<(String, Option<String>)> = Vec::new();
    for raw in output.lines() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with("An asterisk") {
            continue;
        }
        if line.starts_with('(') {
            if line.contains("Hardware Port:") || line.contains("Device:") {
                if let Some(last) = result.last_mut() {
                    if let Some(index) = line.find("Device:") {
                        let value = line[index + "Device:".len()..]
                            .trim()
                            .trim_end_matches(')')
                            .trim();
                        if !value.is_empty() && !value.eq_ignore_ascii_case("none") {
                            last.1 = Some(value.to_string());
                        }
                    }
                }
                continue;
            }
            if let Some((_, rest)) = line.split_once(") ") {
                let rest = rest.trim();
                if rest.starts_with("Hardware Port:") || rest.starts_with("Device:") {
                    continue;
                }
                let name = rest.strip_prefix('*').unwrap_or(rest).trim();
                if !name.is_empty() {
                    result.push((name.to_string(), None));
                }
            }
            continue;
        }
        if let Some(last) = result.last_mut() {
            if let Some(index) = line.find("Device:") {
                let value = line[index + "Device:".len()..]
                    .trim()
                    .trim_end_matches(')')
                    .trim();
                if !value.is_empty() && !value.eq_ignore_ascii_case("none") {
                    last.1 = Some(value.to_string());
                }
            }
        }
    }
    result
}

/// List all network services. The service order command only enriches the list
/// with interface names; failure to map devices does not hide the services.
pub fn list_services(runner: &dyn CommandRunner) -> Result<Vec<NetworkService>> {
    let output = runner.run("networksetup", &["-listallnetworkservices".to_string()])?;
    if !output.success {
        return Err(classify_failure(
            "networksetup -listallnetworkservices",
            &output,
        ));
    }
    let mut services = parse_service_list(&output.stdout);
    if let Ok(order) = runner.run("networksetup", &["-listnetworkserviceorder".to_string()]) {
        if order.success {
            let devices = parse_service_order(&order.stdout);
            for service in &mut services {
                if let Some(device) = devices
                    .iter()
                    .find(|(name, _)| name == &service.name)
                    .and_then(|(_, device)| device.clone())
                {
                    service.device = Some(device);
                }
            }
        }
    }
    Ok(services)
}

/// `ifconfig` reports an active interface either via `status: active` or the
/// legacy `flags=...<UP,...>` flag set.
pub fn parse_ifconfig_active(output: &str) -> bool {
    let lowered = output.to_ascii_lowercase();
    if lowered.contains("status: active") {
        return true;
    }
    if lowered.contains("status: inactive")
        || lowered.contains("status: invalid")
        || lowered.contains("status: down")
    {
        return false;
    }
    for line in lowered.lines() {
        let Some(position) = line.find("flags=") else {
            continue;
        };
        let trimmed = &line[position..];
        if let Some(start) = trimmed.find('<') {
            if let Some(end) = trimmed[start + 1..].find('>') {
                let flags = &trimmed[start + 1..start + 1 + end];
                return flags.split(',').any(|flag| flag.trim() == "up");
            }
        }
    }
    false
}

/// Extract the first `inet`/`inet6` addresses from `ifconfig` output.
pub fn parse_ifconfig_addresses(output: &str) -> (Option<String>, Option<String>) {
    let mut ipv4 = None;
    let mut ipv6 = None;
    for raw in output.lines() {
        let line = raw.trim();
        if !line.starts_with("inet") {
            continue;
        }
        let mut parts = line.split_whitespace();
        let kind = parts.next().unwrap_or_default();
        let Some(value) = parts.next() else {
            continue;
        };
        // Link-local IPv6 addresses include a scope suffix (`fe80::1%en0`).
        let value = value.split('%').next().unwrap_or(value);
        let Ok(address) = IpAddr::from_str(value) else {
            continue;
        };
        match (kind, address) {
            ("inet", IpAddr::V4(_)) if ipv4.is_none() => ipv4 = Some(address.to_string()),
            ("inet6", IpAddr::V6(_)) if ipv6.is_none() => ipv6 = Some(address.to_string()),
            _ => {}
        }
    }
    (ipv4, ipv6)
}

/// Parse `networksetup -getinfo <service>` addresses.
pub fn parse_getinfo_addresses(output: &str) -> (Option<String>, Option<String>) {
    let mut ipv4 = None;
    let mut ipv6 = None;
    for raw in output.lines() {
        let line = raw.trim();
        let Some((key, value)) = line.split_once(':') else {
            continue;
        };
        let key = key.trim().to_ascii_lowercase();
        let value = value.trim();
        if value.is_empty() || value.eq_ignore_ascii_case("none") {
            continue;
        }
        let Ok(address) = IpAddr::from_str(value) else {
            continue;
        };
        match (key.as_str(), address) {
            ("ip address", IpAddr::V4(_)) if ipv4.is_none() => ipv4 = Some(address.to_string()),
            ("ipv6 ip address", IpAddr::V6(_)) if ipv6.is_none() => {
                ipv6 = Some(address.to_string())
            }
            _ => {}
        }
    }
    (ipv4, ipv6)
}

/// Check whether a network service currently has an active interface/address.
pub fn service_availability(
    runner: &dyn CommandRunner,
    service: &NetworkService,
) -> ServiceAvailability {
    let mut availability = ServiceAvailability {
        service: service.name.clone(),
        device: service.device.clone(),
        ..Default::default()
    };
    if let Some(device) = &service.device {
        match runner.run("ifconfig", std::slice::from_ref(device)) {
            Ok(output) if output.success => {
                availability.available = parse_ifconfig_active(&output.stdout);
                let (ipv4, ipv6) = parse_ifconfig_addresses(&output.stdout);
                availability.ipv4 = ipv4;
                availability.ipv6 = ipv6;
            }
            Ok(output) => {
                let detail = output.stderr.trim();
                availability.error = Some(if detail.is_empty() {
                    format!("ifconfig {device} failed")
                } else {
                    detail.to_string()
                });
            }
            Err(error) => availability.error = Some(error.to_string()),
        }
        return availability;
    }
    let args = vec!["-getinfo".to_string(), service.name.clone()];
    match runner.run("networksetup", &args) {
        Ok(output) if output.success => {
            let (ipv4, ipv6) = parse_getinfo_addresses(&output.stdout);
            availability.available = ipv4.is_some() || ipv6.is_some();
            availability.ipv4 = ipv4;
            availability.ipv6 = ipv6;
        }
        Ok(output) => {
            let detail = output.stderr.trim();
            availability.error = Some(if detail.is_empty() {
                format!("networksetup -getinfo {} failed", service.name)
            } else {
                detail.to_string()
            });
        }
        Err(error) => availability.error = Some(error.to_string()),
    }
    availability
}

/// Availability for a slice of services.
pub fn service_availability_list(
    runner: &dyn CommandRunner,
    services: &[NetworkService],
) -> Vec<ServiceAvailability> {
    services
        .iter()
        .map(|service| service_availability(runner, service))
        .collect()
}

/// Helper used by tests and status: reject empty service names before passing
/// them as a `networksetup` argument.
pub fn validate_service_name(name: &str) -> Result<()> {
    let trimmed = name.trim();
    if trimmed.is_empty() || trimmed.starts_with('-') || trimmed.contains('\n') {
        return Err(PlatformError::Other(format!(
            "invalid macOS network service name: {name:?}"
        )));
    }
    Ok(())
}
