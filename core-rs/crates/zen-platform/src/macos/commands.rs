//! Command runner seam for `pfctl` and `launchctl`.
//!
//! Same shape as the Linux firewall runner: the caller supplies program name and
//! argument vector, the seam returns the captured `stdout`/`stderr` and the exit
//! status. Tests inject a recording fake so the generated `pfctl`/`launchctl`
//! invocations can be asserted without touching the host.

use std::process::Command;

use crate::traits::{PlatformError, Result};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CommandOutput {
    pub success: bool,
    pub stdout: String,
    pub stderr: String,
}

impl CommandOutput {
    pub fn ok(stdout: impl Into<String>) -> Self {
        Self {
            success: true,
            stdout: stdout.into(),
            stderr: String::new(),
        }
    }

    pub fn failed(stderr: impl Into<String>) -> Self {
        Self {
            success: false,
            stdout: String::new(),
            stderr: stderr.into(),
        }
    }
}

/// Every OS command goes through this seam so tests can record the generated
/// `pfctl`/`launchctl` invocations without root.
pub trait CommandRunner: Send + Sync {
    fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput>;
}

pub struct SystemCommandRunner;

impl CommandRunner for SystemCommandRunner {
    fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
        let output = Command::new(program).args(args).output().map_err(|error| {
            if error.kind() == std::io::ErrorKind::NotFound {
                PlatformError::NotFound(program.to_string())
            } else {
                PlatformError::Io(error)
            }
        })?;
        Ok(CommandOutput {
            success: output.status.success(),
            stdout: String::from_utf8_lossy(&output.stdout).into_owned(),
            stderr: String::from_utf8_lossy(&output.stderr).into_owned(),
        })
    }
}
