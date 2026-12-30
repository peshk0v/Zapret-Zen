//! Network Extension assessment for macOS.
//!
//! Apple's Network Extension framework is the only supported way to intercept
//! traffic without a kernel extension. It is **not** a drop-in replacement for
//! `nfqws2`: the extension type determines what the provider can see, and every
//! provider requires a paid Apple Developer Program membership, the Network
//! Extension entitlement, a provisioning profile for Developer ID builds,
//! signing/notarization, and explicit user approval of the VPN/proxy
//! configuration.
//!
//! Nothing in this module activates an extension or assumes that an entitlement
//! exists. It only reports the static requirements and probes the read-only
//! `systemextensionsctl list` status so the UI can show an honest state.

use serde::{Deserialize, Serialize};

use super::super::commands::CommandRunner;

pub const NETWORK_EXTENSION_ENTITLEMENT: &str = "com.apple.developer.networking.networkextension";
pub const SYSTEM_EXTENSION_INSTALL_ENTITLEMENT: &str =
    "com.apple.developer.system-extension.install";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ExtensionKind {
    PacketTunnel,
    TransparentProxy,
    DnsProxy,
    ContentFilter,
}

impl ExtensionKind {
    pub const ALL: [ExtensionKind; 4] = [
        ExtensionKind::PacketTunnel,
        ExtensionKind::TransparentProxy,
        ExtensionKind::DnsProxy,
        ExtensionKind::ContentFilter,
    ];

    /// Apple provider class name.
    pub fn provider_class(self) -> &'static str {
        match self {
            Self::PacketTunnel => "NEPacketTunnelProvider",
            Self::TransparentProxy => "NETransparentProxyProvider",
            Self::DnsProxy => "NEDNSProxyProvider",
            Self::ContentFilter => "NEFilterDataProvider",
        }
    }

    /// Value for `com.apple.developer.networking.networkextension` on an App
    /// Store app extension.
    pub fn entitlement_value(self) -> &'static str {
        match self {
            Self::PacketTunnel => "packet-tunnel-provider",
            Self::TransparentProxy => "app-proxy-provider",
            Self::DnsProxy => "dns-proxy",
            Self::ContentFilter => "content-filter-provider",
        }
    }

    /// Value reported in Apple Developer Forums for Developer ID system
    /// extensions (`*-systemextension`). Verify the current allowed values in
    /// the Developer portal before shipping an extension.
    pub fn system_extension_entitlement_value(self) -> &'static str {
        match self {
            Self::PacketTunnel => "packet-tunnel-provider-systemextension",
            Self::TransparentProxy => "app-proxy-provider-systemextension",
            Self::DnsProxy => "dns-proxy-systemextension",
            Self::ContentFilter => "content-filter-provider-systemextension",
        }
    }

    pub fn minimum_macos(self) -> &'static str {
        match self {
            Self::TransparentProxy => "11.0",
            Self::PacketTunnel | Self::DnsProxy | Self::ContentFilter => "10.15",
        }
    }

    pub fn is_packet_level(self) -> bool {
        matches!(self, Self::PacketTunnel)
    }

    pub fn is_flow_level(self) -> bool {
        matches!(self, Self::TransparentProxy)
    }

    /// Only a packet tunnel can approach `nfqws2` packet manipulation, and even
    /// then it needs a userspace TCP/IP stack and a new engine implementation.
    pub fn can_approach_packet_desync(self) -> bool {
        matches!(self, Self::PacketTunnel)
    }

    pub fn notes(self) -> &'static str {
        match self {
            Self::PacketTunnel => {
                "IP tunnel interface; gives the provider IP packets, but needs a userspace \
                 TCP/IP stack and a new engine inside the system extension. Requires \
                 packet-tunnel-provider entitlement, signing, provisioning profile and user approval."
            }
            Self::TransparentProxy => {
                "Flow-level proxy (handleNewFlow/handleNewUDPFlow); returning NO passes the \
                 flow through. Cannot reproduce packet-level desync, TTL/fragment/fake-packet \
                 tricks. Suitable for hostlist-based proxy routing, not a faithful zapret2 port."
            }
            Self::DnsProxy => {
                "Sanctioned app-level DNS interception path; requires dns-proxy entitlement \
                 and a system/app extension. Does not depend on networksetup."
            }
            Self::ContentFilter => {
                "Content filter provider; not a proxy or packet engine and not suitable for \
                 transparent TCP/UDP interception."
            }
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExtensionSuitability {
    pub kind_id: &'static str,
    pub provider_class: &'static str,
    pub entitlement_value: &'static str,
    pub system_extension_entitlement_value: &'static str,
    pub minimum_macos: &'static str,
    pub packet_level: bool,
    pub flow_level: bool,
    pub can_approach_packet_desync: bool,
    pub notes: &'static str,
}

impl ExtensionSuitability {
    pub fn from_kind(kind: ExtensionKind) -> Self {
        let kind_id = match kind {
            ExtensionKind::PacketTunnel => "packet-tunnel",
            ExtensionKind::TransparentProxy => "transparent-proxy",
            ExtensionKind::DnsProxy => "dns-proxy",
            ExtensionKind::ContentFilter => "content-filter",
        };
        Self {
            kind_id,
            provider_class: kind.provider_class(),
            entitlement_value: kind.entitlement_value(),
            system_extension_entitlement_value: kind.system_extension_entitlement_value(),
            minimum_macos: kind.minimum_macos(),
            packet_level: kind.is_packet_level(),
            flow_level: kind.is_flow_level(),
            can_approach_packet_desync: kind.can_approach_packet_desync(),
            notes: kind.notes(),
        }
    }
}

/// Pick the extension type matching a single requirement. When several
/// requirements are requested at once no single provider covers them, so the
/// result is `None` instead of silently picking a weaker type.
pub fn recommended_kind(
    needs_packet_desync: bool,
    needs_flow_proxy: bool,
    needs_dns_interception: bool,
) -> Option<ExtensionKind> {
    match (
        needs_packet_desync,
        needs_flow_proxy,
        needs_dns_interception,
    ) {
        (true, false, false) => Some(ExtensionKind::PacketTunnel),
        (false, true, false) => Some(ExtensionKind::TransparentProxy),
        (false, false, true) => Some(ExtensionKind::DnsProxy),
        _ => None,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct EntitlementRequirements {
    pub paid_developer_program_membership: bool,
    pub network_extension_entitlement_key: &'static str,
    pub system_extension_install_entitlement_key: &'static str,
    pub developer_id_requires_provisioning_profile: bool,
    pub developer_id_uses_system_extension: bool,
    pub app_store_uses_app_extension_and_sandbox: bool,
    pub user_approval_required: bool,
    pub hardened_runtime_and_notarization_required: bool,
    pub notes: &'static str,
}

pub fn entitlement_requirements() -> EntitlementRequirements {
    EntitlementRequirements {
        paid_developer_program_membership: true,
        network_extension_entitlement_key: NETWORK_EXTENSION_ENTITLEMENT,
        system_extension_install_entitlement_key: SYSTEM_EXTENSION_INSTALL_ENTITLEMENT,
        developer_id_requires_provisioning_profile: true,
        developer_id_uses_system_extension: true,
        app_store_uses_app_extension_and_sandbox: true,
        user_approval_required: true,
        hardened_runtime_and_notarization_required: true,
        notes: "Enable the Network Extension capability for the bundle id, download the \
                 Developer ID provisioning profile, add the entitlement values for the chosen \
                 provider(s), package a .systemextension under Contents/Library/SystemExtensions \
                 for Developer ID (or an .appex under Contents/PlugIns for the Mac App Store), \
                 activate it through SystemExtensions with user approval, and notarize the app. \
                 Administrator rights do not substitute for the entitlement or user approval.",
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct ExtensionEntry {
    pub team_id: String,
    pub bundle_id: String,
    pub version: String,
    pub state: String,
    pub enabled: bool,
    pub activated: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct ExtensionStatus {
    pub installed: bool,
    pub activated: bool,
    pub entries: Vec<ExtensionEntry>,
    #[serde(default)]
    pub query_error: Option<String>,
}

/// Parse read-only `systemextensionsctl list` output.
pub fn parse_systemextensionsctl(output: &str) -> Vec<ExtensionEntry> {
    let mut entries = Vec::new();
    for raw in output.lines() {
        let line = raw.trim_end();
        if line.trim().is_empty()
            || line.starts_with("---")
            || line.to_ascii_lowercase().contains("bundleid")
            || line.contains("extension(s)")
        {
            continue;
        }
        let Some(state_start) = line.rfind('[') else {
            continue;
        };
        let state = line[state_start..]
            .trim()
            .trim_start_matches('[')
            .trim_end_matches(']')
            .trim()
            .to_string();
        let head = line[..state_start].trim();
        let mut fields: Vec<&str> = head
            .split('\t')
            .map(str::trim)
            .filter(|field| !field.is_empty())
            .collect();
        if fields.len() < 4 {
            fields = head.split_whitespace().collect();
        }
        if fields.len() < 4 {
            continue;
        }
        let enabled = fields[0] == "*" || fields[0].eq_ignore_ascii_case("enabled");
        let active = fields[1] == "*" || fields[1].eq_ignore_ascii_case("active");
        let team_id = fields[2].to_string();
        let (bundle_id, version) = match fields[3].split_once('(') {
            Some((bundle, rest)) => (
                bundle.trim().to_string(),
                rest.trim_end_matches(')').trim().to_string(),
            ),
            None => (fields[3].to_string(), String::new()),
        };
        if !bundle_id.contains('.') {
            continue;
        }
        let lowered_state = state.to_ascii_lowercase();
        let activated = active || lowered_state.contains("activated") || lowered_state == "enabled";
        entries.push(ExtensionEntry {
            team_id,
            bundle_id,
            version,
            state,
            enabled,
            activated,
        });
    }
    entries
}

/// Read-only probe of installed/activated system extensions. Query failures are
/// reported in `query_error` instead of being mistaken for "not installed".
pub fn probe_status(runner: &dyn CommandRunner) -> ExtensionStatus {
    match runner.run("systemextensionsctl", &["list".to_string()]) {
        Ok(output) if output.success => {
            let entries = parse_systemextensionsctl(&output.stdout);
            ExtensionStatus {
                installed: !entries.is_empty(),
                activated: entries.iter().any(|entry| entry.enabled && entry.activated),
                entries,
                query_error: None,
            }
        }
        Ok(output) => ExtensionStatus {
            query_error: Some(format!(
                "systemextensionsctl list failed: {}",
                output.stderr.trim()
            )),
            ..Default::default()
        },
        Err(error) => ExtensionStatus {
            query_error: Some(error.to_string()),
            ..Default::default()
        },
    }
}

/// Parse `sw_vers -productVersion` (`15.1` or `15.1.2`).
pub fn parse_macos_version(output: &str) -> Option<(u32, u32)> {
    let mut parts = output.trim().split('.');
    let major = parts.next()?.parse::<u32>().ok()?;
    let minor = parts.next().unwrap_or("0").parse::<u32>().unwrap_or(0);
    Some((major, minor))
}

pub fn macos_version(runner: &dyn CommandRunner) -> Option<(u32, u32)> {
    runner
        .run("sw_vers", &["-productVersion".to_string()])
        .ok()
        .filter(|output| output.success)
        .and_then(|output| parse_macos_version(&output.stdout))
}

pub fn supports_system_extensions(version: Option<(u32, u32)>) -> bool {
    matches!(version, Some((major, minor)) if (major, minor) >= (10, 15))
}

pub fn supports_transparent_proxy(version: Option<(u32, u32)>) -> bool {
    matches!(version, Some((major, _)) if major >= 11)
}
