//! macOS networking backend.
//!
//! This module owns the host-level networking surface that does **not** require
//! Apple's Network Extension entitlements:
//!
//! * system DNS via `networksetup`/`scutil` ([`dns`]);
//! * explicit route management via `route` ([`routing`]);
//! * network service discovery and availability probes ([`network`]);
//! * Network Extension suitability/status assessment ([`extension`]);
//! * a persistent state journal with crash/cleanup restoration ([`state`]).
//!
//! Packet capture for the zapret engine is still gated off on macOS: there is
//! no `zapret2` build for macOS and Network Extension providers are flow/packet
//! tunnels that need a new signed extension and entitlement. [`MacosNetworking`]
//! reports that honestly in its status and never claims packet capture support.
//!
//! All host changes go through [`CommandRunner`] so tests exercise the full
//! lifecycle with a fake runner. The code never elevates itself: commands that
//! require administrator/root privileges fail with
//! [`PlatformError::PermissionDenied`] when macOS rejects them.

pub mod dns;
pub mod extension;
pub mod network;
pub mod routing;
pub mod state;

use std::path::PathBuf;
use std::sync::Arc;

use serde_json::{Value, json};

use crate::traits::{PlatformError, Result};

use super::commands::{CommandRunner, SystemCommandRunner};
use super::launchd::{LaunchdService, ServiceHealth};
use super::pfctl::PfctlFirewall;
use super::privileges;
use dns::DnsSnapshot;
use routing::{RouteFamily, RouteSpec};
use state::{AppliedDns, NetworkJournal};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MacosArch {
    Arm64,
    X86_64,
    Other,
}

impl MacosArch {
    pub fn parse(arch: &str) -> Self {
        match arch.trim().to_ascii_lowercase().as_str() {
            "aarch64" | "arm64" => Self::Arm64,
            "x86_64" | "x86-64" | "amd64" => Self::X86_64,
            _ => Self::Other,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Arm64 => "arm64",
            Self::X86_64 => "x86_64",
            Self::Other => "other",
        }
    }

    pub fn is_supported(self) -> bool {
        !matches!(self, Self::Other)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PlatformDetection {
    pub os: &'static str,
    pub arch: MacosArch,
    pub is_macos: bool,
}

/// Resolve the real macOS architecture, accounting for Rosetta 2.
///
/// An x86_64 process running under Rosetta on Apple Silicon reports
/// `x86_64` from the compiler target, but `sysctl.proc_translated=1` and/or
/// `hw.optional.arm64=1`. The OS environment is ARM64 in that case.
pub fn resolve_macos_arch(
    compile_arch: &str,
    proc_translated: bool,
    arm64_optional: bool,
) -> MacosArch {
    let parsed = MacosArch::parse(compile_arch);
    if parsed == MacosArch::X86_64 && (proc_translated || arm64_optional) {
        MacosArch::Arm64
    } else {
        parsed
    }
}

/// Compile-time/runtime platform detection (no host mutation).
pub fn detect_platform() -> PlatformDetection {
    #[cfg(target_os = "macos")]
    let arch = {
        let runner = crate::macos::commands::SystemCommandRunner;
        let sysctl = |name: &str| -> bool {
            runner
                .run("/usr/sbin/sysctl", &["-n".to_string(), name.to_string()])
                .map(|output| output.success && output.stdout.trim() == "1")
                .unwrap_or(false)
        };
        resolve_macos_arch(
            std::env::consts::ARCH,
            sysctl("sysctl.proc_translated"),
            sysctl("hw.optional.arm64"),
        )
    };
    #[cfg(not(target_os = "macos"))]
    let arch = MacosArch::parse(std::env::consts::ARCH);
    PlatformDetection {
        os: std::env::consts::OS,
        arch,
        is_macos: std::env::consts::OS == "macos",
    }
}

#[derive(Clone)]
pub struct MacosNetworking {
    runner: Arc<dyn CommandRunner>,
    state_file: PathBuf,
    firewall: Arc<PfctlFirewall>,
    daemon_service: LaunchdService,
}

impl MacosNetworking {
    pub fn new() -> Self {
        let runner: Arc<dyn CommandRunner> = Arc::new(SystemCommandRunner);
        let firewall = Arc::new(PfctlFirewall::with_runner(runner.clone()));
        let daemon_service = LaunchdService::new_system_with_runner(runner.clone());
        Self::with_parts(runner, Self::default_state_file(), firewall, daemon_service)
    }

    pub fn with_parts(
        runner: Arc<dyn CommandRunner>,
        state_file: PathBuf,
        firewall: Arc<PfctlFirewall>,
        daemon_service: LaunchdService,
    ) -> Self {
        Self {
            runner,
            state_file,
            firewall,
            daemon_service,
        }
    }

    pub fn default_state_file() -> PathBuf {
        super::cache::home_dir()
            .map(|home| state::state_file_for_home(&home))
            .unwrap_or_else(|| std::env::temp_dir().join("zapret-zen-networking-state.json"))
    }

    pub fn state_file(&self) -> &std::path::Path {
        &self.state_file
    }

    fn load_journal(&self) -> Result<Option<NetworkJournal>> {
        state::load(&self.state_file)
    }

    fn save_journal(&self, journal: &NetworkJournal) -> Result<()> {
        if journal.is_empty() {
            state::clear(&self.state_file)
        } else {
            state::save(&self.state_file, journal)
        }
    }

    fn set_journal(&self, journal: Option<NetworkJournal>) -> Result<()> {
        match journal {
            Some(journal) if !journal.is_empty() => state::save(&self.state_file, &journal),
            _ => state::clear(&self.state_file),
        }
    }

    /// Honest capability matrix: host DNS/routing/firewall and the utun/PF/BPF
    /// capture engine are implemented; a transparent Network Extension proxy is
    /// still a separate, unbuilt feature.
    pub fn capabilities_json(&self) -> Value {
        json!({
            "host_dns": true,
            "host_routing": true,
            "host_firewall": "pf",
            "packet_capture": "utun",
            "capture_engine": zen_core::command::UTUNWS2_EXE,
            "transparent_proxy": "network-extension-required",
            "network_extension_entitlement": extension::NETWORK_EXTENSION_ENTITLEMENT,
            "network_extension_extension_built": false,
        })
    }

    /// Full diagnostics snapshot. Best-effort probes report their errors in the
    /// `errors` array instead of failing the whole status call.
    pub fn status(&self) -> Value {
        let detection = detect_platform();
        let version = extension::macos_version(self.runner.as_ref());
        let extension_status = extension::probe_status(self.runner.as_ref());
        let requirements = extension::entitlement_requirements();
        let extension_kinds: Vec<Value> = extension::ExtensionKind::ALL
            .iter()
            .map(|kind| {
                serde_json::to_value(extension::ExtensionSuitability::from_kind(*kind))
                    .unwrap_or(Value::Null)
            })
            .collect();
        let mut errors: Vec<String> = Vec::new();
        let (pending_restore, journal_error) = match self.load_journal() {
            Ok(Some(journal)) if !journal.is_empty() => (true, None),
            Ok(_) => (false, None),
            Err(error) => {
                let message = error.to_string();
                errors.push(format!("journal: {message}"));
                (false, Some(message))
            }
        };
        let services = match network::list_services(self.runner.as_ref()) {
            Ok(services) => services,
            Err(error) => {
                errors.push(format!("network services: {error}"));
                Vec::new()
            }
        };
        let availability = network::service_availability_list(self.runner.as_ref(), &services);
        let default_v4 = match routing::default_route(self.runner.as_ref(), RouteFamily::Inet) {
            Ok(route) => route,
            Err(error) => {
                errors.push(format!("default route ipv4: {error}"));
                None
            }
        };
        let default_v6 = match routing::default_route(self.runner.as_ref(), RouteFamily::Inet6) {
            Ok(route) => route,
            Err(error) => {
                errors.push(format!("default route ipv6: {error}"));
                None
            }
        };
        let pf = match self.firewall.status() {
            Ok(status) => serde_json::to_value(status).unwrap_or(Value::Null),
            Err(error) => {
                errors.push(format!("pf: {error}"));
                Value::Null
            }
        };
        json!({
            "platform": "macos",
            "supported": true,
            "detection": {
                "os": detection.os,
                "arch": detection.arch.as_str(),
                "supported_arch": detection.arch.is_supported(),
                "is_macos": detection.is_macos,
            },
            "macos_version": version.map(|(major, minor)| format!("{major}.{minor}")),
            "elevated": privileges::is_elevated_with(self.runner.as_ref()),
            "admin_group": privileges::is_admin_with(self.runner.as_ref()),
            "capabilities": self.capabilities_json(),
            "network_extension": {
                "status": extension_status,
                "requirements": {
                    "paid_developer_program_membership": requirements.paid_developer_program_membership,
                    "network_extension_entitlement_key": requirements.network_extension_entitlement_key,
                    "system_extension_install_entitlement_key": requirements.system_extension_install_entitlement_key,
                    "developer_id_requires_provisioning_profile": requirements.developer_id_requires_provisioning_profile,
                    "developer_id_uses_system_extension": requirements.developer_id_uses_system_extension,
                    "app_store_uses_app_extension_and_sandbox": requirements.app_store_uses_app_extension_and_sandbox,
                    "user_approval_required": requirements.user_approval_required,
                    "hardened_runtime_and_notarization_required": requirements.hardened_runtime_and_notarization_required,
                    "notes": requirements.notes,
                },
                "kinds": extension_kinds,
                "supports_system_extensions": extension::supports_system_extensions(version),
                "supports_transparent_proxy": extension::supports_transparent_proxy(version),
            },
            "pending_restore": pending_restore,
            "journal_error": journal_error,
            "network_services": services,
            "service_availability": availability,
            "default_routes": {
                "ipv4": default_v4,
                "ipv6": default_v6,
            },
            "pf": pf,
            "errors": errors,
        })
    }

    pub fn snapshot_dns(&self) -> Result<DnsSnapshot> {
        dns::snapshot(self.runner.as_ref())
    }

    pub fn apply_dns(&self, ipv4: &[String], ipv6: &[String]) -> Result<()> {
        let snapshot = dns::snapshot(self.runner.as_ref())?;
        self.apply_dns_with_snapshot(&snapshot, ipv4, ipv6)
    }

    /// Apply DNS servers using an explicit snapshot (for example one returned to
    /// Python through the platform API). The first original snapshot stays in
    /// the journal so repeated applies never lose the pre-change state.
    pub fn apply_dns_with_snapshot(
        &self,
        snapshot: &DnsSnapshot,
        ipv4: &[String],
        ipv6: &[String],
    ) -> Result<()> {
        dns::validate_servers(ipv4, ipv6)?;
        if snapshot.services.is_empty() {
            return Err(PlatformError::Other(
                "macOS DNS snapshot has no services".to_string(),
            ));
        }
        let mut journal = self.load_journal()?.unwrap_or_default();
        let previous = journal.clone();
        let original = match &journal.dns {
            Some(applied) => applied.snapshot.clone(),
            None => snapshot.clone(),
        };
        journal.dns = Some(AppliedDns {
            snapshot: original.clone(),
            ipv4: ipv4.to_vec(),
            ipv6: ipv6.to_vec(),
        });
        self.save_journal(&journal)?;
        if let Err(error) = dns::apply(self.runner.as_ref(), &original, ipv4, ipv6) {
            let rollback = match &previous.dns {
                Some(previous_applied) => dns::apply(
                    self.runner.as_ref(),
                    &original,
                    &previous_applied.ipv4,
                    &previous_applied.ipv6,
                ),
                None => dns::restore(self.runner.as_ref(), &original),
            };
            match rollback {
                Ok(()) => {
                    let _ = self.set_journal(Some(previous));
                    return Err(error);
                }
                Err(rollback_error) => {
                    return Err(PlatformError::Other(format!(
                        "{error}; DNS rollback failed: {rollback_error}"
                    )));
                }
            }
        }
        Ok(())
    }

    /// Whether the journal currently records applied DNS settings.
    pub fn dns_applied(&self) -> Result<bool> {
        Ok(self
            .load_journal()?
            .and_then(|journal| journal.dns)
            .is_some())
    }

    pub fn restore_dns(&self) -> Result<()> {
        let mut journal = self.load_journal()?.unwrap_or_default();
        let Some(applied) = journal.dns.take() else {
            return Ok(());
        };
        if let Err(error) = dns::restore(self.runner.as_ref(), &applied.snapshot) {
            journal.dns = Some(applied);
            let _ = self.set_journal(if journal.is_empty() {
                None
            } else {
                Some(journal)
            });
            return Err(error);
        }
        self.set_journal(if journal.is_empty() {
            None
        } else {
            Some(journal)
        })
    }

    /// Restore the supplied snapshot when no Rust journal entry exists;
    /// otherwise restore the authoritative journal snapshot and clear it.
    pub fn restore_dns_snapshot(&self, snapshot: &DnsSnapshot) -> Result<()> {
        let has_journal_dns = self
            .load_journal()?
            .and_then(|journal| journal.dns)
            .is_some();
        if has_journal_dns {
            return self.restore_dns();
        }
        dns::restore(self.runner.as_ref(), snapshot)
    }

    pub fn reset_dns(&self) -> Result<()> {
        let mut journal = self.load_journal()?.unwrap_or_default();
        let snapshot = journal.dns.as_ref().map(|applied| applied.snapshot.clone());
        dns::reset(self.runner.as_ref(), snapshot.as_ref())?;
        journal.dns = None;
        self.set_journal(if journal.is_empty() {
            None
        } else {
            Some(journal)
        })
    }

    pub fn flush_dns_cache(&self) -> Result<()> {
        dns::flush_cache(self.runner.as_ref())
    }

    /// Add explicit host routes. Routes already managed by the journal are
    /// idempotent; conflicts with existing system/other routes are refused.
    pub fn apply_routes(&self, routes: &[RouteSpec]) -> Result<()> {
        if routes.is_empty() {
            return Ok(());
        }
        let mut journal = self.load_journal()?.unwrap_or_default();
        let previous = journal.clone();
        let mut to_add: Vec<RouteSpec> = Vec::new();
        for route in routes {
            routing::validate_route_spec(route)?;
            if let Some(existing) = journal.routes.iter().find(|item| {
                item.family == route.family && item.destination.trim() == route.destination.trim()
            }) {
                if existing == route {
                    continue;
                }
                return Err(PlatformError::Other(format!(
                    "refusing to replace managed route to {}",
                    route.destination
                )));
            }
            if to_add.iter().any(|item| {
                item.family == route.family && item.destination.trim() == route.destination.trim()
            }) {
                return Err(PlatformError::Other(format!(
                    "duplicate route destination: {}",
                    route.destination
                )));
            }
            to_add.push(route.clone());
        }
        if to_add.is_empty() {
            return Ok(());
        }
        journal.routes.extend(to_add.iter().cloned());
        self.save_journal(&journal)?;
        if let Err(error) = routing::apply(self.runner.as_ref(), &to_add) {
            let _ = self.set_journal(if previous.is_empty() {
                None
            } else {
                Some(previous)
            });
            return Err(error);
        }
        Ok(())
    }

    pub fn restore_routes(&self) -> Result<()> {
        let mut journal = self.load_journal()?.unwrap_or_default();
        if journal.routes.is_empty() {
            return Ok(());
        }
        routing::remove(self.runner.as_ref(), &journal.routes)?;
        journal.routes.clear();
        self.set_journal(if journal.is_empty() {
            None
        } else {
            Some(journal)
        })
    }

    /// Restore every host networking change recorded in the journal (DNS,
    /// routes and PF) and remove the journal on success. Partial failures keep
    /// the remaining records for the next attempt and are reported.
    pub fn restore_pending(&self) -> Result<bool> {
        let mut changed = false;
        let Some(mut journal) = self.load_journal()? else {
            let pf_restored = self.firewall.restore_pending_state()?;
            return Ok(pf_restored);
        };
        let mut errors: Vec<String> = Vec::new();
        if !journal.routes.is_empty() {
            match routing::remove(self.runner.as_ref(), &journal.routes) {
                Ok(()) => {
                    journal.routes.clear();
                    changed = true;
                }
                Err(error) => errors.push(format!("routes: {error}")),
            }
        }
        if let Some(applied) = journal.dns.take() {
            match dns::restore(self.runner.as_ref(), &applied.snapshot) {
                Ok(()) => changed = true,
                Err(error) => {
                    journal.dns = Some(applied);
                    errors.push(format!("dns: {error}"));
                }
            }
        }
        match self.firewall.restore_pending_state() {
            Ok(true) => changed = true,
            Ok(false) => {}
            Err(error) => errors.push(format!("pf: {error}")),
        }
        self.set_journal(if journal.is_empty() {
            None
        } else {
            Some(journal)
        })?;
        if errors.is_empty() {
            Ok(changed)
        } else {
            Err(PlatformError::Other(format!(
                "macOS networking state restoration failed: {}",
                errors.join("; ")
            )))
        }
    }

    pub fn cleanup(&self) -> Result<()> {
        self.restore_pending().map(|_| ())
    }

    pub fn component_health(&self, name: &str) -> Result<ServiceHealth> {
        self.daemon_service.service_health(name)
    }

    pub fn start_component(&self, name: &str) -> Result<ServiceHealth> {
        self.daemon_service.start_service(name)
    }

    pub fn stop_component(&self, name: &str) -> Result<ServiceHealth> {
        self.daemon_service.stop_service_checked(name)
    }

    pub fn service_availability(
        &self,
        services: &[network::NetworkService],
    ) -> Vec<network::ServiceAvailability> {
        network::service_availability_list(self.runner.as_ref(), services)
    }
}

impl Default for MacosNetworking {
    fn default() -> Self {
        Self::new()
    }
}

/// Serialise a service health result for the platform/action layer.
pub fn service_health_json(health: &ServiceHealth) -> Value {
    serde_json::to_value(health).unwrap_or(Value::Null)
}

#[cfg(test)]
mod tests;
