//! Linux (and generic Unix) implementation.
//!
//! Linux is the second supported target, so this module is written to the same
//! contract as the Windows one. Service management (systemd units) and firewall
//! (nftables) are intentionally *not* faked: they report `Unsupported` until the
//! Linux port stage implements them, and callers degrade gracefully.
//!
//! Process groups stand in for WinDivert's job objects: children are started in
//! their own group and the whole group is signalled on stop.

use std::collections::HashMap;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use zen_core::hosts;

use crate::traits::{
    Autostart, ChildHandle, Firewall, FirewallRule, HostsFile, PlatformError, PlatformSystem,
    ProcessControl, Result, ServiceControl, SpawnSpec,
};

const AUTOSTART_FILE: &str = "zapret-zen.desktop";

pub struct UnixSystem {
    children: Mutex<HashMap<u32, Child>>,
}

impl UnixSystem {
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

    fn autostart_path() -> PathBuf {
        let base = std::env::var_os("XDG_CONFIG_HOME")
            .map(PathBuf::from)
            .or_else(|| std::env::var_os("HOME").map(|home| PathBuf::from(home).join(".config")))
            .unwrap_or_else(|| PathBuf::from(".config"));
        base.join("autostart").join(AUTOSTART_FILE)
    }
}

impl Default for UnixSystem {
    fn default() -> Self {
        Self::new()
    }
}

impl ProcessControl for UnixSystem {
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
}

impl UnixSystem {
    fn pid_running(&self, pid: u32) -> bool {
        let target = pid.to_string();
        matches!(self.run("kill", &["-0", &target]), Ok(output) if output.status.success())
    }
}

impl ServiceControl for UnixSystem {
    fn service_exists(&self, _name: &str) -> bool {
        false
    }

    fn service_state(&self, _name: &str) -> Result<String> {
        Err(PlatformError::unsupported("service state (systemd)"))
    }

    fn service_image_path(&self, _name: &str) -> Result<Option<String>> {
        Err(PlatformError::unsupported("service image path (systemd)"))
    }

    fn stop_service(&self, _name: &str) -> Result<()> {
        Err(PlatformError::unsupported("service stop (systemd)"))
    }

    fn delete_service(&self, _name: &str) -> Result<()> {
        Err(PlatformError::unsupported("service delete (systemd)"))
    }
}

impl Firewall for UnixSystem {
    fn rule_exists(&self, _name: &str) -> Result<bool> {
        Err(PlatformError::unsupported(
            "firewall rule lookup (nftables)",
        ))
    }

    fn add_rule(&self, _rule: &FirewallRule) -> Result<()> {
        Err(PlatformError::unsupported("firewall rules (nftables)"))
    }

    fn delete_rule(&self, _name: &str) -> Result<()> {
        Err(PlatformError::unsupported("firewall rules (nftables)"))
    }
}

impl HostsFile for UnixSystem {
    fn hosts_path(&self) -> PathBuf {
        hosts::system_hosts_path()
    }

    fn read_hosts(&self) -> Result<String> {
        let path = self.hosts_path();
        match std::fs::read_to_string(&path) {
            Ok(content) => Ok(content),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(String::new()),
            Err(error) => Err(PlatformError::Io(error)),
        }
    }

    fn write_hosts(&self, content: &str) -> Result<()> {
        std::fs::write(self.hosts_path(), content)?;
        Ok(())
    }
}

impl Autostart for UnixSystem {
    fn is_autostart_enabled(&self) -> Result<bool> {
        Ok(Self::autostart_path().is_file())
    }

    fn set_autostart(&self, enabled: bool, command: &str) -> Result<bool> {
        let path = Self::autostart_path();
        if enabled {
            if let Some(parent) = path.parent() {
                std::fs::create_dir_all(parent)?;
            }
            let desktop = format!(
                "[Desktop Entry]\nType=Application\nName=Zapret Zen\nExec={command}\nX-GNOME-Autostart-enabled=true\nTerminal=false\n"
            );
            std::fs::write(&path, desktop)?;
        } else if path.exists() {
            std::fs::remove_file(&path)?;
        }
        self.is_autostart_enabled()
    }
}

impl PlatformSystem for UnixSystem {
    fn name(&self) -> &'static str {
        "linux"
    }

    fn is_elevated(&self) -> bool {
        matches!(self.run("id", &["-u"]), Ok(output) if String::from_utf8_lossy(&output.stdout).trim() == "0")
    }
}

pub fn exists(path: impl AsRef<Path>) -> bool {
    path.as_ref().exists()
}
