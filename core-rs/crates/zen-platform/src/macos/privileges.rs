//! Effective privileges for macOS.
//!
//! The core never elevates itself: the Python bootstrap owns `osascript`/
//! LaunchDaemon elevation. Capture launch goes through the one-shot
//! `--macos-privileged-action` helper in [`super::capture`].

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

/// Capture requires the `utunws2` runtime pack and an administrator helper;
/// root elevation is requested when the engine is launched, never assumed from
/// the current process. Keep this check a success when the engine exists so a
/// non-elevated desktop session is not rejected before the helper runs.
pub fn require_capture_privileges() -> Result<()> {
    if super::engine::engine_supported() {
        Ok(())
    } else {
        Err(super::engine::capture_unsupported())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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
    fn capture_privileges_are_delegated_to_the_admin_helper() {
        // The engine runs as a non-root user; elevation is requested by the
        // one-shot macOS helper only when launch_capture_engine is called.
        require_capture_privileges().unwrap();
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
