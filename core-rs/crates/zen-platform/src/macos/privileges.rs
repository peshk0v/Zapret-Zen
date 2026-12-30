//! Effective privileges for macOS.
//!
//! The core never elevates itself: the Python bootstrap owns `osascript`/
//! LaunchDaemon elevation. Here we only detect whether the current process is
//! already root, and keep the capture privilege check honest — packet capture
//! is gated on the engine, which has no macOS build.

use crate::traits::Result;

use super::commands::{CommandOutput, CommandRunner, SystemCommandRunner};

/// Parse the text printed by `id -u`. Any value other than `0` is "not root".
pub fn parse_uid(output: &CommandOutput) -> bool {
    output.success && output.stdout.trim() == "0"
}

/// Whether the current process runs as `root`.
///
/// `id -u` exists on every macOS install; a missing or failing `id` is treated
/// as "not root" so elevation is never assumed.
pub fn is_elevated_with(runner: &dyn CommandRunner) -> bool {
    runner
        .run("id", &["-u".to_string()])
        .map(|output| parse_uid(&output))
        .unwrap_or(false)
}

pub fn is_elevated() -> bool {
    is_elevated_with(&SystemCommandRunner)
}

/// Parse `id -Gn` output: macOS administrators are members of `admin`
/// (`wheel` is also accepted on some systems). Group membership is **not**
/// root and never grants Network Extension capabilities by itself.
pub fn parse_admin_groups(output: &CommandOutput) -> bool {
    output.success
        && output
            .stdout
            .split_whitespace()
            .any(|group| group == "admin" || group == "wheel")
}

/// Whether the current user is in the `admin` group (used only for honest
/// diagnostics, never as a substitute for root or entitlements).
pub fn is_admin_with(runner: &dyn CommandRunner) -> bool {
    runner
        .run("id", &["-Gn".to_string()])
        .map(|output| parse_admin_groups(&output))
        .unwrap_or(false)
}

/// Capture requires a packet engine, and macOS has none. Fail with a message the
/// UI can show verbatim instead of a mysterious `pfctl` permission error.
pub fn require_capture_privileges() -> Result<()> {
    Err(super::engine::capture_unsupported())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::traits::PlatformError;

    struct StubRunner {
        output: CommandOutput,
    }

    impl CommandRunner for StubRunner {
        fn run(&self, _program: &str, _args: &[String]) -> Result<CommandOutput> {
            Ok(self.output.clone())
        }
    }

    #[test]
    fn uid_zero_is_root() {
        assert!(parse_uid(&CommandOutput::ok("0\n")));
        assert!(!parse_uid(&CommandOutput::ok("501\n")));
        assert!(!parse_uid(&CommandOutput::failed("id: not found")));
    }

    #[test]
    fn is_elevated_reads_id_u() {
        assert!(is_elevated_with(&StubRunner {
            output: CommandOutput::ok("0")
        }));
        assert!(!is_elevated_with(&StubRunner {
            output: CommandOutput::ok("501")
        }));
    }

    #[test]
    fn capture_privileges_fail_with_the_engine_gate() {
        let error = require_capture_privileges().unwrap_err();
        assert!(matches!(error, PlatformError::Unsupported { .. }));
        assert!(error.to_string().contains("macOS"));
    }

    #[test]
    fn admin_group_detection_is_separate_from_root() {
        assert!(parse_admin_groups(&CommandOutput::ok(
            "staff admin wheel\n"
        )));
        assert!(parse_admin_groups(&CommandOutput::ok("admin\n")));
        assert!(!parse_admin_groups(&CommandOutput::ok("staff everyone\n")));
        assert!(!parse_admin_groups(&CommandOutput::failed("id failed")));
    }
}
