//! Platform traits. Implementations must never panic on missing tools: a missing
//! `netsh` or `sc` becomes an `Unsupported` / `CommandFailed` error instead.

use std::path::{Path, PathBuf};
use std::time::Duration;

use thiserror::Error;
use zen_core::command::CapturePlan;

pub type Result<T> = std::result::Result<T, PlatformError>;

#[derive(Debug, Error)]
pub enum PlatformError {
    #[error("not supported on {platform}: {feature}")]
    Unsupported {
        platform: &'static str,
        feature: &'static str,
    },
    #[error("io error: {0}")]
    Io(#[from] std::io::Error),
    #[error("command failed (exit {code}): {command}")]
    CommandFailed {
        command: String,
        code: i32,
        stderr: String,
    },
    #[error("permission denied for {operation}: {detail}")]
    PermissionDenied { operation: String, detail: String },
    #[error("not found: {0}")]
    NotFound(String),
    #[error("{0}")]
    Other(String),
}

impl PlatformError {
    pub fn unsupported(feature: &'static str) -> Self {
        Self::Unsupported {
            platform: std::env::consts::OS,
            feature,
        }
    }
}

/// Everything needed to start a child process.
#[derive(Debug, Clone, Default)]
pub struct SpawnSpec {
    pub program: PathBuf,
    pub args: Vec<String>,
    pub cwd: Option<PathBuf>,
    pub env: Vec<(String, String)>,
    /// Append the child's combined stdout/stderr to this file.
    pub stdout_log: Option<PathBuf>,
    /// Detach from the parent's console / process group where supported.
    pub new_process_group: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct ChildHandle {
    pub pid: u32,
}

pub trait ProcessControl: Send + Sync {
    fn spawn(&self, spec: &SpawnSpec) -> Result<ChildHandle>;
    fn is_alive(&self, child: &ChildHandle) -> bool;
    /// Graceful stop first, then a forced kill of the whole tree.
    fn terminate(&self, child: &ChildHandle, grace: Duration) -> Result<()>;
    /// True when a process with this image name exists anywhere on the host.
    fn image_running(&self, image: &str) -> Result<bool>;
    fn kill_image(&self, image: &str) -> Result<()>;

    /// Ask a running engine to reload its hostlists/ipsets in place.
    ///
    /// Unix sends `SIGHUP` to the engine process; Windows runs
    /// `<engine> --wn-signal=hup:<pid>` (the winws2 IPC signal).
    fn reload_engine(&self, child: &ChildHandle, engine: &Path) -> Result<()> {
        let _ = (child, engine);
        Err(PlatformError::unsupported("engine list reload"))
    }
}

pub trait ServiceControl: Send + Sync {
    fn service_exists(&self, name: &str) -> bool;
    /// Raw service state token (`RUNNING`, `STOPPED`, ...); empty when unknown.
    fn service_state(&self, name: &str) -> Result<String>;
    fn service_image_path(&self, name: &str) -> Result<Option<String>>;
    fn stop_service(&self, name: &str) -> Result<()>;
    fn delete_service(&self, name: &str) -> Result<()>;

    /// Install a platform service definition. Linux writes a systemd unit;
    /// Windows keeps its existing `sc.exe` path outside this trait.
    fn install_service(&self, name: &str, definition: &str) -> Result<()> {
        let _ = (name, definition);
        Err(PlatformError::unsupported("service install"))
    }
}

#[derive(Debug, Clone)]
pub struct FirewallRule {
    pub name: String,
    pub direction: String,
    pub action: String,
    pub protocol: String,
    pub remote_ports: String,
}

pub trait Firewall: Send + Sync {
    fn rule_exists(&self, name: &str) -> Result<bool>;
    fn add_rule(&self, rule: &FirewallRule) -> Result<()>;
    fn delete_rule(&self, name: &str) -> Result<()>;
}

/// Packet-capture configuration for the Linux engine.
///
/// `qnum` is the NFQUEUE number `nfqws2 --qnum=` listens on; the port lists come
/// straight from [`CapturePlan`] (migration stage 4). On Windows there is no
/// netfilter queue and this type is not used.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CaptureConfig {
    pub qnum: u16,
    pub plan: CapturePlan,
}

impl CaptureConfig {
    pub fn new(qnum: u16, plan: CapturePlan) -> Self {
        Self { qnum, plan }
    }

    /// True when the plan has at least one port to intercept.
    pub fn has_ports(&self) -> bool {
        !self.plan.tcp_out.is_empty()
            || !self.plan.udp_out.is_empty()
            || !self.plan.tcp_in.is_empty()
            || !self.plan.udp_in.is_empty()
    }
}

/// Everything a platform-owned privileged launcher needs to start an engine.
///
/// Linux uses its privileged helper for nftables/NFQUEUE; macOS uses this to
/// run the one-shot administrator helper that opens `utun`, configures PF and
/// starts `utunws2`. Windows keeps `--wf-*` in argv and never calls it.
#[derive(Debug, Clone)]
pub struct CaptureLaunchSpec {
    pub program: PathBuf,
    pub args: Vec<String>,
    pub cwd: PathBuf,
    pub log_path: PathBuf,
    pub plan: CapturePlan,
}

/// Capture firewall/transport used by the POSIX engines.
///
/// Windows keeps `--wf-*` inside `argv` and returns `Ok(())` from every method:
/// the trait exists so the supervisor stays platform-neutral.
pub trait CaptureFirewall: Send + Sync {
    /// `nftables`, `iptables`, or `none` when no backend was detected.
    fn capture_backend(&self) -> &'static str {
        "none"
    }

    fn apply_capture(&self, config: &CaptureConfig) -> Result<()> {
        let _ = config;
        Ok(())
    }

    fn teardown_capture(&self) -> Result<()> {
        Ok(())
    }

    fn capture_active(&self) -> Result<bool> {
        Ok(false)
    }

    /// Whether another process already owns this NFQUEUE number.
    fn queue_in_use(&self, qnum: u16) -> Result<bool> {
        let _ = qnum;
        Ok(false)
    }

    /// Fail early with a clear message instead of letting `nft`/`nfqws2` fail
    /// with a permission error. Never tries to elevate.
    fn check_capture_privileges(&self) -> Result<()> {
        Ok(())
    }

    /// Record the engine pid for the crash-cleanup watchdog.
    fn set_capture_pid(&self, pid: u32) -> Result<()> {
        let _ = pid;
        Ok(())
    }

    /// Start an engine that must be launched by a privileged platform helper
    /// (macOS `utunws2`). Returns the engine pid.
    fn launch_capture_engine(&self, spec: &CaptureLaunchSpec) -> Result<u32> {
        let _ = spec;
        Err(PlatformError::unsupported(
            "privileged packet-capture launch",
        ))
    }
}

/// What a platform can do, without exposing `cfg(target_os)` to the core.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PlatformCapabilities {
    /// Directory under `runtime/` that holds the engine and its assets.
    pub runtime_pack: &'static str,
    /// Engine executable name (`winws2.exe` or `nfqws2`).
    pub engine: &'static str,
    /// `windivert` or `netfilter`.
    pub capture: &'static str,
    pub supports_system_service: bool,
    pub supports_user_autostart: bool,
}

pub trait HostsFile: Send + Sync {
    fn hosts_path(&self) -> PathBuf;
    fn read_hosts(&self) -> Result<String>;
    fn write_hosts(&self, content: &str) -> Result<()>;
}

pub trait Autostart: Send + Sync {
    fn is_autostart_enabled(&self) -> Result<bool>;
    /// Returns the actual state after the change (may differ if the OS refused).
    fn set_autostart(&self, enabled: bool, command: &str) -> Result<bool>;
}

/// Bundle of every host capability the supervisor needs.
pub trait PlatformSystem:
    ProcessControl + ServiceControl + Firewall + CaptureFirewall + HostsFile + Autostart + Send + Sync
{
    fn name(&self) -> &'static str;
    fn is_elevated(&self) -> bool;
    fn capabilities(&self) -> PlatformCapabilities;

    /// Root for the active runtime when the engine reads files after dropping
    /// privileges. Linux returns `/var/cache/zapret` for root and the XDG cache
    /// for a user session; Windows returns `None` and uses `merged_runtime`.
    fn runtime_cache_root(&self) -> Result<Option<PathBuf>> {
        Ok(None)
    }

    /// Apply cache permissions and the `o+x` ancestor check to a built runtime.
    fn prepare_runtime_directory(&self, root: &Path) -> Result<()> {
        let _ = root;
        Ok(())
    }

    /// Detected VPN adapter indexes and remote IPs (`VpnDetector`).
    /// Platforms without the check return empty lists.
    fn vpn_priority_context(&self) -> Result<(Vec<i64>, Vec<String>)> {
        Ok((Vec::new(), Vec::new()))
    }

    /// Host networking status as JSON (services, privilege state, capabilities).
    /// Platforms without a native backend report `"supported": false`.
    fn network_status(&self) -> Result<serde_json::Value> {
        Ok(serde_json::json!({
            "platform": self.name(),
            "supported": false,
            "capture_engine": self.capabilities().capture,
        }))
    }

    /// Snapshot the system DNS configuration before changing it.
    fn dns_snapshot(&self) -> Result<serde_json::Value> {
        Err(PlatformError::unsupported("system DNS configuration"))
    }

    /// Apply DNS servers using a snapshot produced by [`Self::dns_snapshot`].
    fn dns_apply(
        &self,
        snapshot: &serde_json::Value,
        ipv4: &[String],
        ipv6: &[String],
    ) -> Result<()> {
        let _ = (snapshot, ipv4, ipv6);
        Err(PlatformError::unsupported("system DNS configuration"))
    }

    /// Restore DNS servers from a snapshot.
    fn dns_restore(&self, snapshot: &serde_json::Value) -> Result<()> {
        let _ = snapshot;
        Err(PlatformError::unsupported("system DNS configuration"))
    }

    /// Return the system DNS settings to DHCP/default.
    fn dns_reset(&self) -> Result<()> {
        Err(PlatformError::unsupported("system DNS configuration"))
    }

    /// Flush the system DNS resolver cache.
    fn dns_flush_cache(&self) -> Result<()> {
        Err(PlatformError::unsupported("system DNS cache flush"))
    }

    /// Restore DNS configuration recorded in the platform state journal.
    fn dns_restore_pending(&self) -> Result<()> {
        Err(PlatformError::unsupported("system DNS restore"))
    }

    /// Whether DNS changes are currently recorded as applied in the journal.
    fn dns_journal_active(&self) -> Result<bool> {
        Ok(false)
    }

    /// Restore any host networking state left behind by a previous run.
    /// Returns `true` when something was restored.
    fn restore_pending_network_state(&self) -> Result<bool> {
        Ok(false)
    }

    /// Best-effort cleanup of host networking configuration on shutdown.
    fn cleanup_network_state(&self) -> Result<()> {
        Ok(())
    }

    /// Health of a managed networking component/service as JSON.
    fn network_component_health(&self, name: &str) -> Result<serde_json::Value> {
        let _ = name;
        Err(PlatformError::unsupported(
            "networking component monitoring",
        ))
    }

    /// Start a managed networking component/service as JSON.
    fn start_network_component(&self, name: &str) -> Result<serde_json::Value> {
        let _ = name;
        Err(PlatformError::unsupported("networking component control"))
    }

    /// Stop a managed networking component/service as JSON.
    fn stop_network_component(&self, name: &str) -> Result<serde_json::Value> {
        let _ = name;
        Err(PlatformError::unsupported("networking component control"))
    }
}
