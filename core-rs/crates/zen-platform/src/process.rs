//! Detached process launching for self-update helpers.
//!
//! The application cannot replace its own executable or libraries, so an
//! update or rollback is performed by an external helper that waits for the
//! current process to exit. These helpers must survive the parent and must not
//! inherit its console; that is what the platform-specific spawns below do.

use std::io;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

#[cfg(unix)]
fn shell_quote(value: &str) -> String {
    format!("'{}'", value.replace('\'', "'\\''"))
}

fn temp_dir() -> PathBuf {
    std::env::temp_dir().join("zapret_zen_updates")
}

#[cfg(unix)]
fn detached_command(
    program: &str,
    args: &[String],
    log: &Path,
    cwd: Option<&Path>,
) -> io::Result<Command> {
    use std::os::unix::fs::OpenOptionsExt;
    use std::os::unix::process::CommandExt;

    if let Some(parent) = log.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let out = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .mode(0o600)
        .open(log)?;
    let err = out.try_clone()?;
    let mut command = Command::new(program);
    command
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::from(out))
        .stderr(Stdio::from(err))
        .process_group(0);
    if let Some(dir) = cwd {
        command.current_dir(dir);
    }
    Ok(command)
}

/// Run `command` detached, appending output to `log`.
///
/// `elevated` prefixes the command with `pkexec` on Linux; when `pkexec` is
/// missing the call fails instead of silently running unprivileged.
pub fn spawn_detached(
    program: &Path,
    args: &[String],
    log: &Path,
    cwd: Option<&Path>,
    elevated: bool,
) -> io::Result<u32> {
    #[cfg(unix)]
    {
        let mut command = if elevated {
            if super::probe::find_program("pkexec").is_none() {
                return Err(io::Error::new(
                    io::ErrorKind::NotFound,
                    "pkexec is not available for the privileged update helper",
                ));
            }
            let mut all = Vec::with_capacity(args.len() + 1);
            all.push(program.to_string_lossy().into_owned());
            all.extend(args.iter().cloned());
            detached_command("pkexec", &all, log, cwd)?
        } else {
            detached_command(&program.to_string_lossy(), args, log, cwd)?
        };
        command.spawn().map(|child| child.id())
    }

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;

        let _ = elevated;
        let out = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(log)?;
        let err = out.try_clone()?;
        let mut command = Command::new(program);
        command
            .args(args)
            .stdin(Stdio::null())
            .stdout(Stdio::from(out))
            .stderr(Stdio::from(err))
            .creation_flags(0x0800_0000 | 0x0000_0008 | 0x0000_0200);
        if let Some(dir) = cwd {
            command.current_dir(dir);
        }
        command.spawn().map(|child| child.id())
    }
}

/// Start `app` after the calling process exits, logging to `log`.
#[cfg(unix)]
pub fn spawn_relaunch_after(app: &Path, log: &Path) -> io::Result<u32> {
    std::fs::create_dir_all(temp_dir())?;
    let script = temp_dir().join(format!("relaunch_{}.sh", std::process::id()));
    let body = format!(
        "#!/bin/sh\nset -eu\npid={}\napp={}\nlog={}\nwhile kill -0 \"$pid\" 2>/dev/null; do sleep 0.3; done\nsetsid \"$app\" >>\"$log\" 2>&1 &\n",
        std::process::id(),
        shell_quote(&app.to_string_lossy()),
        shell_quote(&log.to_string_lossy()),
    );
    std::fs::write(&script, body)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o700))?;
    }
    let args = vec![script.to_string_lossy().into_owned()];
    spawn_detached(Path::new("/bin/sh"), &args, log, None, false)
}

/// Write a POSIX shell helper and start it detached (tar.gz fallback).
#[cfg(unix)]
pub fn spawn_shell_script(name: &str, body: &str) -> io::Result<(u32, PathBuf)> {
    std::fs::create_dir_all(temp_dir())?;
    let script = temp_dir().join(name);
    std::fs::write(&script, body)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o700))?;
    }
    let log = temp_dir().join(format!(
        "{}.log",
        script.file_stem().unwrap_or_default().to_string_lossy()
    ));
    let args = vec![script.to_string_lossy().into_owned()];
    let pid = spawn_detached(Path::new("/bin/sh"), &args, &log, None, false)?;
    Ok((pid, log))
}

/// Launch a `.cmd` without a console window.
///
/// The command line is pre-quoted because `cmd.exe` treats `(` in `%TEMP%`
/// paths as a grouping character.
#[cfg(windows)]
pub fn spawn_detached_cmd(launcher: &Path, cwd: &Path) -> io::Result<u32> {
    use std::os::windows::process::CommandExt;

    let line = format!("cmd.exe /c \"\"{}\"\"", launcher.display());
    let mut command = Command::new(&line);
    command
        .current_dir(cwd)
        .stdin(Stdio::null())
        .creation_flags(0x0800_0000 | 0x0000_0008 | 0x0000_0200);
    command.spawn().map(|child| child.id())
}

/// Temporary directory shared by update helpers.
pub fn update_temp_dir() -> PathBuf {
    temp_dir()
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[cfg(unix)]
    #[test]
    fn shell_quote_escapes_single_quotes() {
        assert_eq!(shell_quote("a'b"), "'a'\\''b'");
    }

    #[cfg(unix)]
    #[test]
    fn detached_process_runs_and_logs() {
        let dir = std::env::temp_dir().join(format!("zen-proc-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let log = dir.join("out.log");
        let args = vec!["-c".to_string(), "echo hello".to_string()];
        let pid = spawn_detached(Path::new("/bin/sh"), &args, &log, None, false).unwrap();
        assert!(pid > 0);
        let mut text = String::new();
        for _ in 0..50 {
            text = std::fs::read_to_string(&log).unwrap_or_default();
            if text.contains("hello") {
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        assert!(text.contains("hello"), "log was {text:?}");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
