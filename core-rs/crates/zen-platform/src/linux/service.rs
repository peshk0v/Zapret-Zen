//! systemd unit and XDG autostart for Linux.
//!
//! A system session installs `zapret-zen.service` under `/etc/systemd/system`;
//! a user session writes `~/.config/autostart/zapret-zen.desktop`. Both go
//! through the existing [`ServiceControl`] / [`Autostart`] traits.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use crate::traits::{PlatformError, Result, ServiceControl};

use super::firewall::{CommandOutput, CommandRunner, SystemCommandRunner};

pub const UNIT_NAME: &str = "zapret-zen.service";
pub const AUTOSTART_FILE: &str = "zapret-zen.desktop";

pub struct SystemdService {
    runner: Arc<dyn CommandRunner>,
    unit_dir: PathBuf,
}

impl SystemdService {
    pub fn new() -> Self {
        Self::with_runner(Arc::new(SystemCommandRunner))
    }

    pub fn with_runner(runner: Arc<dyn CommandRunner>) -> Self {
        Self {
            runner,
            unit_dir: PathBuf::from("/etc/systemd/system"),
        }
    }

    /// Test/portable constructor: keep the unit file under an explicit root.
    pub fn with_unit_dir(runner: Arc<dyn CommandRunner>, unit_dir: impl Into<PathBuf>) -> Self {
        Self {
            runner,
            unit_dir: unit_dir.into(),
        }
    }

    pub fn unit_path(&self, name: &str) -> PathBuf {
        let name = if name.ends_with(".service") {
            name.to_string()
        } else {
            format!("{name}.service")
        };
        self.unit_dir.join(name)
    }

    fn run(&self, program: &str, args: &[&str]) -> Result<CommandOutput> {
        let args: Vec<String> = args.iter().map(|value| value.to_string()).collect();
        self.runner.run(program, &args)
    }

    fn run_ok(&self, args: &[&str]) -> Result<()> {
        let output = self.run("systemctl", args)?;
        if output.success {
            return Ok(());
        }
        Err(PlatformError::Other(format!(
            "systemctl {} failed: {}",
            args.join(" "),
            output.stderr.trim()
        )))
    }

    fn run_ignore(&self, args: &[&str]) {
        let _ = self.run("systemctl", args);
    }
}

impl Default for SystemdService {
    fn default() -> Self {
        Self::new()
    }
}

impl ServiceControl for SystemdService {
    fn service_exists(&self, name: &str) -> bool {
        self.unit_path(name).is_file()
            || self
                .run("systemctl", &["cat", name])
                .map(|output| output.success)
                .unwrap_or(false)
    }

    fn service_state(&self, name: &str) -> Result<String> {
        let output = self.run("systemctl", &["is-active", name])?;
        let state = output.stdout.trim().to_ascii_lowercase();
        Ok(match state.as_str() {
            "active" | "reloading" => "RUNNING".to_string(),
            "inactive" | "failed" | "unknown" | "" => "STOPPED".to_string(),
            other => other.to_ascii_uppercase(),
        })
    }

    fn service_image_path(&self, name: &str) -> Result<Option<String>> {
        let output = self.run("systemctl", &["show", "-p", "ExecStart", "--value", name])?;
        Ok(parse_exec_start(&output.stdout))
    }

    fn stop_service(&self, name: &str) -> Result<()> {
        self.run_ok(&["stop", name])
    }

    fn delete_service(&self, name: &str) -> Result<()> {
        self.run_ignore(&["disable", "--now", name]);
        let path = self.unit_path(name);
        if path.exists() {
            std::fs::remove_file(&path).map_err(PlatformError::Io)?;
        }
        self.run_ignore(&["daemon-reload"]);
        Ok(())
    }

    fn install_service(&self, name: &str, definition: &str) -> Result<()> {
        std::fs::create_dir_all(&self.unit_dir).map_err(PlatformError::Io)?;
        let path = self.unit_path(name);
        std::fs::write(&path, definition).map_err(PlatformError::Io)?;
        set_unit_mode(&path)?;
        self.run_ok(&["daemon-reload"])?;
        self.run_ok(&["enable", name])?;
        Ok(())
    }
}

fn set_unit_mode(path: &Path) -> Result<()> {
    use std::os::unix::fs::PermissionsExt;
    let mut permissions = std::fs::metadata(path)
        .map_err(PlatformError::Io)?
        .permissions();
    permissions.set_mode(0o644);
    std::fs::set_permissions(path, permissions).map_err(PlatformError::Io)
}

/// `systemctl show -p ExecStart --value` prints `{ path=/usr/bin/x ; argv[]=... }`.
pub fn parse_exec_start(value: &str) -> Option<String> {
    let start = value.find("path=")? + "path=".len();
    let tail = &value[start..];
    let end = tail
        .find(|ch: char| ch == ';' || ch.is_whitespace())
        .unwrap_or(tail.len());
    let path = tail[..end].trim_matches('"');
    (!path.is_empty()).then(|| path.to_string())
}

/// Unit template for a system install. The Python bootstrap/installer passes
/// this to `ServiceControl::install_service`.
pub fn render_unit(install_root: &Path, core_binary: &Path) -> String {
    format!(
        "[Unit]\n\
         Description=Zapret Zen core\n\
         After=network-online.target\n\
         Wants=network-online.target\n\
         \n\
         [Service]\n\
         Type=simple\n\
         ExecStart=\"{}\" --install-root \"{}\" --service\n\
         Restart=on-failure\n\
         RestartSec=2\n\
         User=root\n\
         AmbientCapabilities=CAP_NET_ADMIN CAP_NET_RAW\n\
         CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_RAW\n\
         NoNewPrivileges=true\n\
         \n\
         [Install]\n\
         WantedBy=multi-user.target\n",
        core_binary.display(),
        install_root.display(),
    )
}

pub fn autostart_path() -> PathBuf {
    let base = std::env::var_os("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .or_else(|| crate::linux::cache::home_dir().map(|home| home.join(".config")))
        .unwrap_or_else(|| PathBuf::from(".config"));
    base.join("autostart").join(AUTOSTART_FILE)
}

pub fn render_desktop_entry(command: &str) -> String {
    format!(
        "[Desktop Entry]\n\
         Type=Application\n\
         Name=Zapret Zen\n\
         Exec={command}\n\
         X-GNOME-Autostart-enabled=true\n\
         Terminal=false\n"
    )
}

pub fn set_user_autostart(enabled: bool, command: &str) -> Result<bool> {
    let path = autostart_path();
    if enabled {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        std::fs::write(&path, render_desktop_entry(command))?;
    } else if path.exists() {
        std::fs::remove_file(&path)?;
    }
    Ok(path.is_file())
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;
    use std::sync::Mutex;
    use std::sync::atomic::{AtomicU64, Ordering};

    use super::*;

    #[derive(Default)]
    struct FakeRunner {
        calls: Mutex<Vec<Vec<String>>>,
        responses: Mutex<HashMap<String, bool>>,
    }

    impl FakeRunner {
        fn calls(&self) -> Vec<Vec<String>> {
            self.calls.lock().unwrap().clone()
        }
    }

    impl CommandRunner for FakeRunner {
        fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
            assert_eq!(program, "systemctl");
            self.calls.lock().unwrap().push(args.to_vec());
            let key = args.join(" ");
            let success = *self.responses.lock().unwrap().get(&key).unwrap_or(&true);
            Ok(if success {
                CommandOutput::ok("active\n")
            } else {
                CommandOutput::failed("not found")
            })
        }
    }

    static COUNTER: AtomicU64 = AtomicU64::new(0);

    fn temp_unit_dir(tag: &str) -> PathBuf {
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let path =
            std::env::temp_dir().join(format!("zen-systemd-{tag}-{}-{id}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(&path).unwrap();
        path
    }

    #[test]
    fn unit_rendering_names_the_engine_and_capabilities() {
        let unit = render_unit(
            Path::new("/opt/zapret-zen"),
            Path::new("/usr/bin/zapret-zen-core"),
        );
        assert!(unit.contains(
            "ExecStart=\"/usr/bin/zapret-zen-core\" --install-root \"/opt/zapret-zen\" --service"
        ));
        assert!(unit.contains("AmbientCapabilities=CAP_NET_ADMIN CAP_NET_RAW"));
        assert!(unit.contains("WantedBy=multi-user.target"));
    }

    #[test]
    fn install_writes_the_unit_and_enables_it() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_unit_dir("install");
        let service = SystemdService::with_unit_dir(runner.clone(), &dir);
        service
            .install_service(
                UNIT_NAME,
                &render_unit(Path::new("/opt/z"), Path::new("/bin/core")),
            )
            .unwrap();
        let path = dir.join(UNIT_NAME);
        assert!(path.is_file());
        let calls = runner.calls();
        assert!(calls.iter().any(|args| args.join(" ") == "daemon-reload"));
        assert!(
            calls
                .iter()
                .any(|args| args.join(" ") == format!("enable {UNIT_NAME}"))
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn delete_removes_the_unit_file() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_unit_dir("delete");
        let service = SystemdService::with_unit_dir(runner.clone(), &dir);
        service.install_service(UNIT_NAME, "[Unit]\n").unwrap();
        service.delete_service(UNIT_NAME).unwrap();
        assert!(!dir.join(UNIT_NAME).exists());
        let calls = runner.calls();
        assert!(
            calls
                .iter()
                .any(|args| args.join(" ") == format!("disable --now {UNIT_NAME}"))
        );
    }

    #[test]
    fn state_is_mapped_to_the_windows_tokens() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_unit_dir("state");
        let service = SystemdService::with_unit_dir(runner.clone(), &dir);
        assert_eq!(service.service_state(UNIT_NAME).unwrap(), "RUNNING");
        runner
            .responses
            .lock()
            .unwrap()
            .insert(format!("is-active {UNIT_NAME}"), false);
        assert_eq!(service.service_state(UNIT_NAME).unwrap(), "STOPPED");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn exec_start_path_is_parsed() {
        assert_eq!(
            parse_exec_start(
                "{ path=/usr/bin/zapret-zen-core ; argv[]=/usr/bin/zapret-zen-core ; ignore_errors=no ; }"
            ),
            Some("/usr/bin/zapret-zen-core".to_string())
        );
        assert_eq!(parse_exec_start(""), None);
    }

    #[test]
    fn desktop_entry_is_a_valid_xdg_autostart_file() {
        let entry = render_desktop_entry("/opt/zapret-zen/zapret-zen");
        assert!(entry.starts_with("[Desktop Entry]"));
        assert!(entry.contains("Exec=/opt/zapret-zen/zapret-zen"));
        assert!(entry.contains("X-GNOME-Autostart-enabled=true"));
    }
}
