//! Windows implementation.
//!
//! Deliberately command-line based (`tasklist`, `taskkill`, `sc`, `netsh`,
//! `schtasks`) to stay behaviour-compatible with the Python build during the
//! migration. A later stage can replace these with `windows-sys` calls one
//! implementation at a time, without touching the traits or callers.

use std::collections::HashMap;
use std::io::Read;
use std::os::windows::io::AsRawHandle;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
    SetInformationJobObject,
};
use zen_core::hosts;

use crate::traits::{
    Autostart, CaptureFirewall, ChildHandle, Firewall, FirewallRule, HostsFile,
    PlatformCapabilities, PlatformError, PlatformSystem, ProcessControl, Result, ServiceControl,
    SpawnSpec,
};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const DETACHED_PROCESS: u32 = 0x0000_0008;

const ZAPRET_DRIVER_SERVICES: [&str; 3] = ["zapret", "WinDivert", "WinDivert14"];
const AUTOSTART_TASK: &str = "ZapretZen";
type VpnContext = (Vec<i64>, Vec<String>);
const VPN_CONTEXT_CACHE_TTL: Duration = Duration::from_secs(30);
const VPN_CONTEXT_TIMEOUT: Duration = Duration::from_secs(4);

/// Job Object that keeps every child process tied to this core process.
///
/// The handle is stored as an integer so [`WindowsSystem`] stays `Send + Sync`;
/// it is only touched through Win32 calls. `KILL_ON_JOB_CLOSE` makes the OS
/// terminate the whole tree when the sidecar exits or crashes, which is the
/// behaviour `_WindowsJob` provides in `services/components.py`.
struct JobObject {
    handle: isize,
}

impl JobObject {
    fn new() -> Self {
        let handle = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        if handle.is_null() {
            return Self { handle: 0 };
        }
        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        unsafe {
            SetInformationJobObject(
                handle,
                JobObjectExtendedLimitInformation,
                &info as *const _ as *const std::ffi::c_void,
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            );
        }
        Self {
            handle: handle as isize,
        }
    }

    fn is_valid(&self) -> bool {
        self.handle != 0
    }

    fn raw(&self) -> HANDLE {
        self.handle as HANDLE
    }

    fn assign(&self, process: HANDLE) {
        if !self.is_valid() {
            return;
        }
        unsafe {
            AssignProcessToJobObject(self.raw(), process);
        }
    }
}

impl Drop for JobObject {
    fn drop(&mut self) {
        if self.is_valid() {
            unsafe {
                CloseHandle(self.raw());
            }
        }
    }
}

pub struct WindowsSystem {
    children: Mutex<HashMap<u32, Child>>,
    job: JobObject,
    vpn_cache: Mutex<Option<(Instant, VpnContext)>>,
}

impl WindowsSystem {
    pub fn new() -> Self {
        Self {
            children: Mutex::new(HashMap::new()),
            job: JobObject::new(),
            vpn_cache: Mutex::new(None),
        }
    }

    fn children(&self) -> std::sync::MutexGuard<'_, HashMap<u32, Child>> {
        self.children
            .lock()
            .unwrap_or_else(|error| error.into_inner())
    }

    fn run(&self, program: &str, args: &[&str]) -> Result<Output> {
        let mut command = Command::new(program);
        command.args(args).creation_flags(CREATE_NO_WINDOW);
        command.output().map_err(|error| {
            if error.kind() == std::io::ErrorKind::NotFound {
                PlatformError::NotFound(program.to_string())
            } else {
                PlatformError::Io(error)
            }
        })
    }

    fn run_checked(&self, program: &str, args: &[&str]) -> Result<Output> {
        let output = self.run(program, args)?;
        if output.status.success() {
            Ok(output)
        } else {
            Err(PlatformError::CommandFailed {
                command: format!("{program} {}", args.join(" ")),
                code: output.status.code().unwrap_or(-1),
                stderr: String::from_utf8_lossy(&output.stderr).trim().to_string(),
            })
        }
    }

    fn run_text_with_timeout(
        &self,
        program: &str,
        args: &[&str],
        timeout: Duration,
    ) -> Option<String> {
        let mut command = Command::new(program);
        command
            .args(args)
            .creation_flags(CREATE_NO_WINDOW)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        let mut child = command.spawn().ok()?;
        let deadline = Instant::now() + timeout;
        loop {
            match child.try_wait() {
                Ok(Some(status)) => {
                    if !status.success() {
                        return None;
                    }
                    let mut text = String::new();
                    if let Some(mut pipe) = child.stdout.take() {
                        pipe.read_to_string(&mut text).ok()?;
                    }
                    return Some(text);
                }
                Ok(None) if Instant::now() >= deadline => {
                    let _ = child.kill();
                    let _ = child.wait();
                    return None;
                }
                Ok(None) => std::thread::sleep(Duration::from_millis(20)),
                Err(_) => return None,
            }
        }
    }

    fn pid_running(&self, pid: u32) -> bool {
        let filter = format!("PID eq {pid}");
        let Ok(output) = self.run("tasklist", &["/NH", "/FI", &filter]) else {
            return false;
        };
        let text = String::from_utf8_lossy(&output.stdout);
        text.split_whitespace()
            .any(|token| token == pid.to_string())
    }

    /// Driver services that WinDivert / zapret may leave behind.
    pub fn driver_service_names() -> &'static [&'static str] {
        &ZAPRET_DRIVER_SERVICES
    }
}

impl Default for WindowsSystem {
    fn default() -> Self {
        Self::new()
    }
}

impl ProcessControl for WindowsSystem {
    fn spawn(&self, spec: &SpawnSpec) -> Result<ChildHandle> {
        let mut command = Command::new(&spec.program);
        command.args(&spec.args);
        if let Some(cwd) = &spec.cwd {
            command.current_dir(cwd);
        }
        for (key, value) in &spec.env {
            command.env(key, value);
        }
        let mut flags = CREATE_NO_WINDOW;
        if spec.new_process_group {
            flags |= DETACHED_PROCESS;
        }
        command.creation_flags(flags);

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
                    // Daemon components must never inherit the sidecar's stdin:
                    // that is the JSON protocol pipe, and handing its read end
                    // to a child lets a child runtime close/invalidate it so
                    // the sidecar sees a spurious EOF after a toggle.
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
        self.job.assign(child.as_raw_handle());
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

    fn terminate(&self, child: &ChildHandle, _grace: Duration) -> Result<()> {
        if let Some(mut process) = self.children().remove(&child.pid) {
            let _ = process.kill();
            let _ = process.wait();
        }
        // Also kill descendants: winws2 may spawn helper processes.
        let pid = child.pid.to_string();
        match self.run("taskkill", &["/PID", &pid, "/F", "/T"]) {
            Ok(_) => Ok(()),
            Err(PlatformError::NotFound(_)) => Ok(()),
            Err(error) => {
                if self.pid_running(child.pid) {
                    Err(error)
                } else {
                    Ok(())
                }
            }
        }
    }

    fn image_running(&self, image: &str) -> Result<bool> {
        let filter = format!("IMAGENAME eq {image}");
        let Ok(output) = self.run("tasklist", &["/NH", "/FI", &filter]) else {
            return Ok(false);
        };
        let text = String::from_utf8_lossy(&output.stdout);
        let wanted = image.to_ascii_lowercase();
        for line in text.lines() {
            let mut fields = line.split_whitespace();
            let Some(name) = fields.next() else {
                continue;
            };
            let Some(pid) = fields.next() else {
                continue;
            };
            if name.eq_ignore_ascii_case(&wanted) && pid.parse::<u32>().is_ok() {
                return Ok(true);
            }
        }
        Ok(false)
    }

    fn kill_image(&self, image: &str) -> Result<()> {
        match self.run("taskkill", &["/IM", image, "/F", "/T"]) {
            Ok(_) => Ok(()),
            // "not found" is the normal case when nothing is running.
            Err(PlatformError::NotFound(_)) => Ok(()),
            Err(PlatformError::CommandFailed { .. }) => Ok(()),
            Err(error) => Err(error),
        }
    }
}

impl ServiceControl for WindowsSystem {
    fn service_exists(&self, name: &str) -> bool {
        matches!(self.run("sc", &["query", name]), Ok(output) if output.status.success())
    }

    fn service_state(&self, name: &str) -> Result<String> {
        let output = self.run("sc", &["query", name])?;
        if !output.status.success() {
            return Ok(String::new());
        }
        let text = String::from_utf8_lossy(&output.stdout);
        for line in text.lines() {
            if !line.contains("STATE") {
                continue;
            }
            let parts: Vec<&str> = line.split_whitespace().collect();
            if parts.len() >= 4 {
                return Ok(parts[3].to_string());
            }
        }
        Ok(String::new())
    }

    fn service_image_path(&self, name: &str) -> Result<Option<String>> {
        let output = self.run("sc", &["qc", name])?;
        if !output.status.success() {
            return Ok(None);
        }
        let text = String::from_utf8_lossy(&output.stdout);
        for line in text.lines() {
            if !line.contains("BINARY_PATH_NAME") {
                continue;
            }
            let value = line
                .split_once(':')
                .map(|(_, rest)| rest)
                .unwrap_or("")
                .trim();
            return Ok(Some(value.trim_matches('"').to_string()));
        }
        Ok(None)
    }

    fn stop_service(&self, name: &str) -> Result<()> {
        let output = self.run("sc", &["stop", name])?;
        if output.status.success() {
            return Ok(());
        }
        Err(PlatformError::CommandFailed {
            command: format!("sc stop {name}"),
            code: output.status.code().unwrap_or(-1),
            stderr: String::from_utf8_lossy(&output.stderr).trim().to_string(),
        })
    }

    fn delete_service(&self, name: &str) -> Result<()> {
        let output = self.run("sc", &["delete", name])?;
        if output.status.success() {
            return Ok(());
        }
        Err(PlatformError::CommandFailed {
            command: format!("sc delete {name}"),
            code: output.status.code().unwrap_or(-1),
            stderr: String::from_utf8_lossy(&output.stderr).trim().to_string(),
        })
    }
}

impl Firewall for WindowsSystem {
    fn rule_exists(&self, name: &str) -> Result<bool> {
        let filter = format!("name={name}");
        let output = self.run(
            "netsh",
            &["advfirewall", "firewall", "show", "rule", &filter],
        )?;
        Ok(output.status.success())
    }

    fn add_rule(&self, rule: &FirewallRule) -> Result<()> {
        let name = format!("name={}", rule.name);
        let direction = format!("dir={}", rule.direction);
        let action = format!("action={}", rule.action);
        let protocol = format!("protocol={}", rule.protocol);
        let ports = format!("remoteport={}", rule.remote_ports);
        self.run_checked(
            "netsh",
            &[
                "advfirewall",
                "firewall",
                "add",
                "rule",
                &name,
                &direction,
                &action,
                &protocol,
                &ports,
            ],
        )?;
        Ok(())
    }

    fn delete_rule(&self, name: &str) -> Result<()> {
        let name = format!("name={name}");
        self.run_checked(
            "netsh",
            &["advfirewall", "firewall", "delete", "rule", &name],
        )?;
        Ok(())
    }
}

impl HostsFile for WindowsSystem {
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

impl Autostart for WindowsSystem {
    fn is_autostart_enabled(&self) -> Result<bool> {
        let output = self.run("schtasks", &["/Query", "/TN", AUTOSTART_TASK])?;
        Ok(output.status.success())
    }

    fn set_autostart(&self, enabled: bool, command: &str) -> Result<bool> {
        if enabled {
            self.run_checked(
                "schtasks",
                &[
                    "/Create",
                    "/F",
                    "/SC",
                    "ONLOGON",
                    "/TN",
                    AUTOSTART_TASK,
                    "/TR",
                    command,
                    "/RL",
                    "HIGHEST",
                    "/IT",
                ],
            )?;
        } else {
            let _ = self.run("schtasks", &["/Delete", "/F", "/TN", AUTOSTART_TASK]);
        }
        self.is_autostart_enabled()
    }
}

/// Windows takes capture ports from `--wf-*` inside `argv`, so the netfilter
/// capture trait is a no-op here.
impl CaptureFirewall for WindowsSystem {}

impl PlatformSystem for WindowsSystem {
    fn name(&self) -> &'static str {
        "windows"
    }

    fn is_elevated(&self) -> bool {
        matches!(self.run("net", &["session"]), Ok(output) if output.status.success())
    }

    fn capabilities(&self) -> PlatformCapabilities {
        PlatformCapabilities {
            runtime_pack: zen_core::paths::WINDOWS_RUNTIME_PACK,
            engine: zen_core::command::WINWS2_EXE,
            capture: "windivert",
            supports_system_service: true,
            supports_user_autostart: true,
        }
    }

    /// `VpnDetector.detect_vpn_priority_context` over PowerShell.
    fn vpn_priority_context(&self) -> Result<VpnContext> {
        let cached = {
            let cache = self
                .vpn_cache
                .lock()
                .unwrap_or_else(|error| error.into_inner());
            cache.as_ref().and_then(|(at, value)| {
                (at.elapsed() < VPN_CONTEXT_CACHE_TTL).then(|| value.clone())
            })
        };
        if let Some(value) = cached {
            return Ok(value);
        }
        let stale = {
            let cache = self
                .vpn_cache
                .lock()
                .unwrap_or_else(|error| error.into_inner());
            cache.as_ref().map(|(_, value)| value.clone())
        };
        let value = match detect_vpn_priority_context(self) {
            Some(value) => value,
            None => stale.unwrap_or_default(),
        };
        let mut cache = self
            .vpn_cache
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        *cache = Some((Instant::now(), value.clone()));
        Ok(value)
    }
}

fn detect_vpn_priority_context(system: &WindowsSystem) -> Option<VpnContext> {
    const SCRIPT: &str = r#"
$patterns = @('nekobox','nekoray','v2rayn','xray','xrayw','sing-box','singbox','clash','mihomo','hiddify','outline','wireguard','openvpn','amnezia','warp')
$adapterPatterns = @('wintun','wireguard','openvpn','tap-','tap_windows','vpn','v2ray','xray','nekobox','nekoray','sing-box','clash','mihomo','tun')
$procIds = New-Object System.Collections.Generic.HashSet[int]
Get-Process -ErrorAction SilentlyContinue | ForEach-Object {
  $name = ([string]$_.ProcessName).ToLowerInvariant()
  $path = ''
  try { $path = ([string]$_.Path).ToLowerInvariant() } catch { }
  foreach ($pattern in $patterns) {
if ($name.Contains($pattern) -or $path.Contains($pattern)) {
  [void]$procIds.Add([int]$_.Id)
  break
}
  }
}
$adapterIndexes = New-Object System.Collections.Generic.HashSet[int]
Get-NetAdapter -ErrorAction SilentlyContinue | ForEach-Object {
  $joined = (([string]$_.Name) + ' ' + ([string]$_.InterfaceDescription)).ToLowerInvariant()
  foreach ($pattern in $adapterPatterns) {
if ($joined.Contains($pattern)) {
  [void]$adapterIndexes.Add([int]$_.ifIndex)
  break
}
  }
}
$remoteIps = New-Object System.Collections.Generic.HashSet[string]
if ($procIds.Count -gt 0) {
  Get-NetTCPConnection -State Established -ErrorAction SilentlyContinue | ForEach-Object {
$owningPid = [int]$_.OwningProcess
if (-not $procIds.Contains($owningPid)) { return }
$ip = ([string]$_.RemoteAddress).Trim()
if (-not $ip) { return }
if ($ip -in @('127.0.0.1','0.0.0.0','::','::1')) { return }
[void]$remoteIps.Add($ip)
  }
}
[pscustomobject]@{
  adapter_indexes = @($adapterIndexes | Sort-Object)
  remote_ips = @($remoteIps | Sort-Object)
} | ConvertTo-Json -Compress
"#;
    let text = system.run_text_with_timeout(
        "powershell",
        &[
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            SCRIPT,
        ],
        VPN_CONTEXT_TIMEOUT,
    )?;
    let payload = serde_json::from_str::<serde_json::Value>(text.trim()).ok()?;
    let mut adapter_indexes: Vec<i64> = Vec::new();
    if let Some(items) = payload.get("adapter_indexes") {
        match items {
            serde_json::Value::Array(values) => {
                for value in values {
                    let index = value
                        .as_i64()
                        .or_else(|| value.as_str().and_then(|text| text.trim().parse().ok()));
                    if let Some(index) = index {
                        if !adapter_indexes.contains(&index) {
                            adapter_indexes.push(index);
                        }
                    }
                }
            }
            other => {
                let index = other
                    .as_i64()
                    .or_else(|| other.as_str().and_then(|text| text.trim().parse().ok()));
                if let Some(index) = index {
                    adapter_indexes.push(index);
                }
            }
        }
    }
    adapter_indexes.sort_unstable();
    let mut remote_ips: Vec<String> = Vec::new();
    let mut push_ip = |raw: &str| {
        let candidate = raw.trim();
        if candidate.is_empty() {
            return;
        }
        if candidate.parse::<std::net::IpAddr>().is_ok()
            && !remote_ips.contains(&candidate.to_string())
        {
            remote_ips.push(candidate.to_string());
        }
    };
    if let Some(items) = payload.get("remote_ips") {
        match items {
            serde_json::Value::Array(values) => {
                for value in values {
                    if let Some(text) = value.as_str() {
                        push_ip(text);
                    }
                }
            }
            other => {
                if let Some(text) = other.as_str() {
                    push_ip(text);
                }
            }
        }
    }
    remote_ips.sort();
    Some((adapter_indexes, remote_ips))
}

/// Path helper used by diagnostics and tests.
pub fn exists(path: impl AsRef<Path>) -> bool {
    path.as_ref().exists()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn system_reports_windows() {
        let system = WindowsSystem::new();
        assert_eq!(system.name(), "windows");
    }

    #[test]
    fn hosts_path_points_into_system32() {
        let system = WindowsSystem::new();
        let path = system.hosts_path();
        assert!(path.to_string_lossy().to_lowercase().contains("system32"));
        assert!(path.ends_with("hosts"));
    }
}
