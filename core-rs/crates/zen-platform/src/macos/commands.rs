//! Command runner seam for `pfctl` and `launchctl`.
//!
//! Same shape as the Linux firewall runner: the caller supplies program name and
//! argument vector, the seam returns the captured `stdout`/`stderr` and the exit
//! status. Tests inject a recording fake so the generated `pfctl`/`launchctl`
//! invocations can be asserted without touching the host.

use std::path::Path;
use std::process::Command;

use crate::traits::{PlatformError, Result};

/// True when the command output looks like a macOS authorization/permission
/// rejection. Used so callers fail with [`PlatformError::PermissionDenied`]
/// instead of a generic command failure.
pub fn is_permission_failure(output: &CommandOutput) -> bool {
    let text = output.stderr.to_ascii_lowercase();
    permission_markers()
        .iter()
        .any(|marker| text.contains(marker))
        || output
            .stdout
            .to_ascii_lowercase()
            .contains("** error: you must be root")
}

fn permission_markers() -> &'static [&'static str] {
    &[
        "permission denied",
        "operation not permitted",
        "must be run as root",
        "must be root",
        "you must be root",
        "requires administrator",
        "requires root",
        "not authorized",
        "authorization denied",
        "authentication failed",
        "sudo",
    ]
}

/// Turn a failed command into a clear platform error. Permission failures get
/// their own variant so callers can surface an actionable message instead of
/// pretending the configuration succeeded or printing raw tool output.
pub fn classify_failure(operation: &str, output: &CommandOutput) -> PlatformError {
    let detail = output.stderr.trim();
    if is_permission_failure(output) {
        let detail = if detail.is_empty() {
            "administrator/root privileges are required".to_string()
        } else {
            detail.to_string()
        };
        return PlatformError::PermissionDenied {
            operation: operation.to_string(),
            detail,
        };
    }
    if detail.is_empty() {
        PlatformError::Other(format!("{operation} failed"))
    } else {
        PlatformError::Other(format!("{operation} failed: {detail}"))
    }
}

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

/// Map an IO error on a system path to a clear permission error when needed.
pub fn io_error(operation: &str, path: &Path, error: std::io::Error) -> PlatformError {
    if error.kind() == std::io::ErrorKind::PermissionDenied {
        PlatformError::PermissionDenied {
            operation: operation.to_string(),
            detail: format!("{}: {error}", path.display()),
        }
    } else {
        PlatformError::Io(error)
    }
}

/// Write `content` to `path` via a sibling temp file and rename so a crash or
/// short write never leaves a truncated system/state file behind.
pub fn write_file_atomic(path: &Path, content: &str, operation: &str) -> Result<()> {
    let parent = path.parent().ok_or_else(|| {
        PlatformError::Other(format!(
            "{operation}: path has no parent: {}",
            path.display()
        ))
    })?;
    std::fs::create_dir_all(parent).map_err(|error| io_error(operation, parent, error))?;
    let file_name = path
        .file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_else(|| "tmp".to_string());
    let temp = parent.join(format!(".{file_name}.tmp-{}", std::process::id()));
    if let Err(error) = std::fs::write(&temp, content) {
        let _ = std::fs::remove_file(&temp);
        return Err(io_error(operation, &temp, error));
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let permissions = std::fs::metadata(path)
            .map(|meta| meta.permissions())
            .unwrap_or_else(|_| std::fs::Permissions::from_mode(0o644));
        let _ = std::fs::set_permissions(&temp, permissions);
    }
    if let Err(error) = std::fs::rename(&temp, path) {
        let _ = std::fs::remove_file(&temp);
        return Err(io_error(operation, path, error));
    }
    Ok(())
}
