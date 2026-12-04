//! Platform traits. Implementations must never panic on missing tools: a missing
//! `netsh` or `sc` becomes an `Unsupported` / `CommandFailed` error instead.

use std::path::PathBuf;
use std::time::Duration;

use thiserror::Error;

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
}

pub trait ServiceControl: Send + Sync {
    fn service_exists(&self, name: &str) -> bool;
    /// Raw service state token (`RUNNING`, `STOPPED`, ...); empty when unknown.
    fn service_state(&self, name: &str) -> Result<String>;
    fn service_image_path(&self, name: &str) -> Result<Option<String>>;
    fn stop_service(&self, name: &str) -> Result<()>;
    fn delete_service(&self, name: &str) -> Result<()>;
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
    ProcessControl + ServiceControl + Firewall + HostsFile + Autostart + Send + Sync
{
    fn name(&self) -> &'static str;
    fn is_elevated(&self) -> bool;
}
