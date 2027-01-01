//! Child processes on POSIX hosts (Linux and macOS).
//!
//! A child is started in its own process group (`process_group(0)`), standing in
//! for WinDivert's job object: stopping a component signals the whole group, so
//! helper processes (`nfqws2`, or any Lua-side children) die with it.
//!
//! The code is identical on every Unix: `kill`, `pgrep` and `pkill` exist on
//! both Linux and macOS. Nothing here depends on `/proc` or netfilter.

use std::collections::HashMap;
use std::os::unix::process::CommandExt;
use std::path::Path;
use std::process::{Child, Command, Output, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use crate::traits::{ChildHandle, PlatformError, ProcessControl, Result, SpawnSpec};

/// Best-effort check for an effective uid of 0, without `libc` or `/proc`.
///
/// `id -u` is present on every POSIX host. A missing or failing `id` is treated
/// as "not root": elevation is never assumed.
pub fn is_root() -> bool {
    Command::new("id")
        .arg("-u")
        .output()
        .map(|output| output.status.success() && output.stdout.trim_ascii() == b"0")
        .unwrap_or(false)
}

pub struct ProcessManager {
    children: Mutex<HashMap<u32, Child>>,
}

impl ProcessManager {
    pub fn new() -> Self {
        Self {
            children: Mutex::new(HashMap::new()),
        }
    }

    fn children(&self) -> std::sync::MutexGuard<'_, HashMap<u32, Child>> {
        self.children
            .lock()
            .unwrap_or_else(|error| error.into_inner())
    }

    fn run(&self, program: &str, args: &[&str]) -> Result<Output> {
        Command::new(program).args(args).output().map_err(|error| {
            if error.kind() == std::io::ErrorKind::NotFound {
                PlatformError::NotFound(program.to_string())
            } else {
                PlatformError::Io(error)
            }
        })
    }

    fn signal_group(&self, pid: u32, signal: &str) {
        let target = format!("-{pid}");
        let _ = self.run("kill", &[signal, "--", &target]);
    }

    fn pid_running(&self, pid: u32) -> bool {
        let target = pid.to_string();
        matches!(self.run("kill", &["-0", &target]), Ok(output) if output.status.success())
    }
}

impl Default for ProcessManager {
    fn default() -> Self {
        Self::new()
    }
}

impl Drop for ProcessManager {
    fn drop(&mut self) {
        let children = std::mem::take(&mut *self.children());
        for (pid, mut child) in children {
            let target = format!("-{pid}");
            let _ = self.run("kill", &["-KILL", "--", &target]);
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

impl ProcessControl for ProcessManager {
    fn spawn(&self, spec: &SpawnSpec) -> Result<ChildHandle> {
        let mut command = Command::new(&spec.program);
        command.args(&spec.args);
        if let Some(cwd) = &spec.cwd {
            command.current_dir(cwd);
        }
        for (key, value) in &spec.env {
            command.env(key, value);
        }
        // Own process group: stopping the component stops its helpers too.
        command.process_group(0);

        match &spec.stdout_log {
            Some(path) => {
                if let Some(parent) = path.parent() {
                    std::fs::create_dir_all(parent)?;
                }
                let file = std::fs::OpenOptions::new()
                    .create(true)
                    .append(true)
                    .open(path)?;
                let stderr = file.try_clone()?;
                command
                    // Daemon components must never inherit the sidecar's stdin.
                    .stdin(Stdio::null())
                    .stdout(Stdio::from(file))
                    .stderr(Stdio::from(stderr));
            }
            None => {
                command
                    .stdin(Stdio::null())
                    .stdout(Stdio::null())
                    .stderr(Stdio::null());
            }
        }

        let child = command.spawn().map_err(|error| {
            if error.kind() == std::io::ErrorKind::NotFound {
                PlatformError::NotFound(spec.program.display().to_string())
            } else {
                PlatformError::Io(error)
            }
        })?;
        let pid = child.id();
        self.children().insert(pid, child);
        Ok(ChildHandle { pid })
    }

    fn is_alive(&self, child: &ChildHandle) -> bool {
        let mut children = self.children();
        let exited = match children.get_mut(&child.pid) {
            Some(process) => matches!(process.try_wait(), Ok(Some(_))),
            None => return self.pid_running(child.pid),
        };
        if exited {
            children.remove(&child.pid);
            false
        } else {
            true
        }
    }

    fn terminate(&self, child: &ChildHandle, grace: Duration) -> Result<()> {
        let mut process = self.children().remove(&child.pid);
        if let Some(process) = process.as_mut() {
            self.signal_group(child.pid, "-TERM");
            let deadline = Instant::now() + grace;
            loop {
                if matches!(process.try_wait(), Ok(Some(_))) {
                    return Ok(());
                }
                if Instant::now() >= deadline {
                    break;
                }
                std::thread::sleep(Duration::from_millis(50));
            }
            let _ = process.kill();
            let _ = process.wait();
        }
        self.signal_group(child.pid, "-KILL");
        Ok(())
    }

    fn image_running(&self, image: &str) -> Result<bool> {
        let Ok(output) = self.run("pgrep", &["-x", image]) else {
            return Ok(false);
        };
        Ok(output.status.success())
    }

    fn kill_image(&self, image: &str) -> Result<()> {
        let _ = self.run("pkill", &["-x", image]);
        Ok(())
    }

    fn reload_engine(&self, child: &ChildHandle, _engine: &Path) -> Result<()> {
        let pid = child.pid.to_string();
        let output = self.run("kill", &["-HUP", "--", &pid])?;
        if output.status.success() {
            Ok(())
        } else {
            Err(PlatformError::CommandFailed {
                command: format!("kill -HUP {pid}"),
                code: output.status.code().unwrap_or(-1),
                stderr: String::from_utf8_lossy(&output.stderr).into_owned(),
            })
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_missing_image_is_not_running() {
        let manager = ProcessManager::new();
        assert!(
            !manager
                .image_running("zapret-zen-definitely-not-running")
                .unwrap()
        );
    }

    #[test]
    fn spawn_uses_the_configured_program_and_terminates_it() {
        let manager = ProcessManager::new();
        let spec = SpawnSpec {
            program: std::path::PathBuf::from("sleep"),
            args: vec!["30".to_string()],
            cwd: None,
            env: Vec::new(),
            stdout_log: None,
            new_process_group: true,
        };
        let handle = manager.spawn(&spec).expect("spawn sleep");
        assert!(manager.is_alive(&handle));
        manager
            .terminate(&handle, Duration::from_millis(200))
            .expect("terminate");
        // The pid may be reused, so only check that it does not report alive
        // through the manager's tracking after termination.
        assert!(!manager.is_alive(&handle));
    }
}
