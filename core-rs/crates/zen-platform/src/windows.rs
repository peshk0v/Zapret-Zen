//! Windows implementation.
//!
//! Deliberately command-line based (`tasklist`, `taskkill`, `sc`, `netsh`,
//! `schtasks`) to stay behaviour-compatible with the Python build during the
//! migration. A later stage can replace these with `windows-sys` calls one
//! implementation at a time, without touching the traits or callers.

use std::collections::HashMap;
use std::net::{Ipv4Addr, Ipv6Addr};
use std::os::windows::io::AsRawHandle;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::{
    CloseHandle, ERROR_BUFFER_OVERFLOW, ERROR_INSUFFICIENT_BUFFER, HANDLE, INVALID_HANDLE_VALUE,
    NO_ERROR,
};
use windows_sys::Win32::NetworkManagement::IpHelper::{
    GAA_FLAG_SKIP_ANYCAST, GAA_FLAG_SKIP_DNS_SERVER, GAA_FLAG_SKIP_MULTICAST, GetAdaptersAddresses,
    GetExtendedTcpTable, IP_ADAPTER_ADDRESSES_LH, MIB_TCP_STATE_ESTAB, MIB_TCP6ROW_OWNER_PID,
    MIB_TCP6TABLE_OWNER_PID, MIB_TCPROW_OWNER_PID, MIB_TCPTABLE_OWNER_PID, TCP_TABLE_OWNER_PID_ALL,
};
use windows_sys::Win32::Networking::WinSock::{AF_INET, AF_INET6, AF_UNSPEC};
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW, TH32CS_SNAPPROCESS,
};
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
    SetInformationJobObject,
};
use windows_sys::Win32::System::Threading::{
    OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION, QueryFullProcessImageNameW,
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
const VPN_PROCESS_PATTERNS: &[&str] = &[
    "nekobox",
    "nekoray",
    "v2rayn",
    "xray",
    "xrayw",
    "sing-box",
    "singbox",
    "clash",
    "mihomo",
    "hiddify",
    "outline",
    "wireguard",
    "openvpn",
    "amnezia",
    "warp",
];
const VPN_ADAPTER_PATTERNS: &[&str] = &[
    "wintun",
    "wireguard",
    "openvpn",
    "tap-",
    "tap_windows",
    "vpn",
    "v2ray",
    "xray",
    "nekobox",
    "nekoray",
    "sing-box",
    "clash",
    "mihomo",
    "tun",
];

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

    fn reload_engine(&self, child: &ChildHandle, engine: &Path) -> Result<()> {
        // winws2 signals the running engine through a named event; invoking the
        // binary again with `--wn-signal=hup:<pid>` is the documented IPC path.
        let output = Command::new(engine)
            .arg(format!("--wn-signal=hup:{}", child.pid))
            .creation_flags(CREATE_NO_WINDOW)
            .stdin(Stdio::null())
            .output()
            .map_err(|error| {
                if error.kind() == std::io::ErrorKind::NotFound {
                    PlatformError::NotFound(engine.display().to_string())
                } else {
                    PlatformError::Io(error)
                }
            })?;
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stderr = String::from_utf8_lossy(&output.stderr);
        let combined = format!("{stdout}{stderr}");
        if combined.contains("no running engine accepted the signal") {
            return Err(PlatformError::Other(format!(
                "winws2 rejected the reload signal for pid {}",
                child.pid
            )));
        }
        if output.status.success() {
            Ok(())
        } else {
            Err(PlatformError::CommandFailed {
                command: format!("{} --wn-signal=hup:{}", engine.display(), child.pid),
                code: output.status.code().unwrap_or(-1),
                stderr: stderr.trim().to_string(),
            })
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

    /// VPN adapters and established TCP remote IPs via WinAPI (no PowerShell).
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
        let value = detect_vpn_priority_context();
        let mut cache = self
            .vpn_cache
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        *cache = Some((Instant::now(), value.clone()));
        Ok(value)
    }
}

fn detect_vpn_priority_context() -> VpnContext {
    let process_ids = detect_vpn_process_ids();
    let adapter_indexes = detect_vpn_adapter_indexes();
    let mut remote_ips = Vec::new();
    if !process_ids.is_empty() {
        collect_tcp4_remote_ips(&process_ids, &mut remote_ips);
        collect_tcp6_remote_ips(&process_ids, &mut remote_ips);
        remote_ips.sort();
    }
    (adapter_indexes, remote_ips)
}

fn wide_slice_to_lowercase(buffer: &[u16]) -> String {
    let length = buffer
        .iter()
        .position(|&unit| unit == 0)
        .unwrap_or(buffer.len());
    String::from_utf16_lossy(&buffer[..length]).to_lowercase()
}

fn wide_ptr_to_lowercase(ptr: *const u16) -> String {
    if ptr.is_null() {
        return String::new();
    }
    let mut length = 0usize;
    unsafe {
        while length < 4096 && *ptr.add(length) != 0 {
            length += 1;
        }
        String::from_utf16_lossy(std::slice::from_raw_parts(ptr, length)).to_lowercase()
    }
}

fn process_image_path(pid: u32) -> Option<String> {
    let handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
    if handle.is_null() {
        return None;
    }
    let mut buffer = [0u16; 1024];
    let mut length = buffer.len() as u32;
    let ok = unsafe { QueryFullProcessImageNameW(handle, 0, buffer.as_mut_ptr(), &mut length) };
    unsafe {
        CloseHandle(handle);
    }
    if ok == 0 {
        return None;
    }
    Some(String::from_utf16_lossy(&buffer[..length as usize]).to_lowercase())
}

fn detect_vpn_process_ids() -> Vec<u32> {
    let snapshot = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) };
    if snapshot == INVALID_HANDLE_VALUE || snapshot.is_null() {
        return Vec::new();
    }
    let mut entry: PROCESSENTRY32W = unsafe { std::mem::zeroed() };
    entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
    let mut process_ids = Vec::new();
    let mut has_entry = unsafe { Process32FirstW(snapshot, &mut entry) } != 0;
    while has_entry {
        let pid = entry.th32ProcessID;
        let name = wide_slice_to_lowercase(&entry.szExeFile);
        let mut matched = VPN_PROCESS_PATTERNS
            .iter()
            .any(|pattern| name.contains(*pattern));
        if !matched {
            if let Some(path) = process_image_path(pid) {
                matched = VPN_PROCESS_PATTERNS
                    .iter()
                    .any(|pattern| path.contains(*pattern));
            }
        }
        if matched {
            process_ids.push(pid);
        }
        has_entry = unsafe { Process32NextW(snapshot, &mut entry) } != 0;
    }
    unsafe {
        CloseHandle(snapshot);
    }
    process_ids.sort_unstable();
    process_ids.dedup();
    process_ids
}

fn aligned_buffer(size: u32) -> Vec<u64> {
    vec![0u64; ((size as usize).saturating_add(7) / 8).max(1)]
}

fn detect_vpn_adapter_indexes() -> Vec<i64> {
    let flags = GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST | GAA_FLAG_SKIP_DNS_SERVER;
    let mut size: u32 = 16 * 1024;
    for _ in 0..4 {
        let mut buffer = aligned_buffer(size);
        let result = unsafe {
            GetAdaptersAddresses(
                AF_UNSPEC as u32,
                flags,
                std::ptr::null(),
                buffer.as_mut_ptr() as *mut IP_ADAPTER_ADDRESSES_LH,
                &mut size,
            )
        };
        if result == NO_ERROR {
            let mut indexes: Vec<i64> = Vec::new();
            let mut current = buffer.as_ptr() as *const IP_ADAPTER_ADDRESSES_LH;
            let mut guard = 0usize;
            while !current.is_null() && guard < 256 {
                guard += 1;
                let adapter = unsafe { &*current };
                let joined = format!(
                    "{} {}",
                    wide_ptr_to_lowercase(adapter.FriendlyName),
                    wide_ptr_to_lowercase(adapter.Description)
                );
                if VPN_ADAPTER_PATTERNS
                    .iter()
                    .any(|pattern| joined.contains(*pattern))
                {
                    let index = unsafe { adapter.Anonymous1.Anonymous.IfIndex } as i64;
                    if index > 0 && !indexes.contains(&index) {
                        indexes.push(index);
                    }
                }
                current = adapter.Next;
            }
            indexes.sort_unstable();
            return indexes;
        }
        if result == ERROR_BUFFER_OVERFLOW {
            if size == 0 || size > 4 * 1024 * 1024 {
                break;
            }
            continue;
        }
        break;
    }
    Vec::new()
}

fn tcp_table_buffer(family: u16) -> Option<Vec<u64>> {
    let mut size: u32 = 0;
    let result = unsafe {
        GetExtendedTcpTable(
            std::ptr::null_mut(),
            &mut size,
            0,
            family as u32,
            TCP_TABLE_OWNER_PID_ALL,
            0,
        )
    };
    if result != ERROR_INSUFFICIENT_BUFFER && result != NO_ERROR {
        return None;
    }
    if size == 0 {
        return None;
    }
    let mut buffer = aligned_buffer(size);
    let result = unsafe {
        GetExtendedTcpTable(
            buffer.as_mut_ptr() as *mut core::ffi::c_void,
            &mut size,
            0,
            family as u32,
            TCP_TABLE_OWNER_PID_ALL,
            0,
        )
    };
    if result != NO_ERROR {
        return None;
    }
    Some(buffer)
}

fn collect_tcp4_remote_ips(process_ids: &[u32], remote_ips: &mut Vec<String>) {
    let Some(buffer) = tcp_table_buffer(AF_INET) else {
        return;
    };
    let table = buffer.as_ptr() as *const MIB_TCPTABLE_OWNER_PID;
    let count = unsafe { (*table).dwNumEntries } as usize;
    let rows = unsafe { std::ptr::addr_of!((*table).table) } as *const MIB_TCPROW_OWNER_PID;
    for index in 0..count {
        let row = unsafe { *rows.add(index) };
        if row.dwState != MIB_TCP_STATE_ESTAB as u32 {
            continue;
        }
        if !process_ids.contains(&row.dwOwningPid) {
            continue;
        }
        let ip = Ipv4Addr::from(row.dwRemoteAddr.to_ne_bytes());
        if ip.is_unspecified() || ip.is_loopback() {
            continue;
        }
        let text = ip.to_string();
        if !remote_ips.contains(&text) {
            remote_ips.push(text);
        }
    }
}

fn collect_tcp6_remote_ips(process_ids: &[u32], remote_ips: &mut Vec<String>) {
    let Some(buffer) = tcp_table_buffer(AF_INET6) else {
        return;
    };
    let table = buffer.as_ptr() as *const MIB_TCP6TABLE_OWNER_PID;
    let count = unsafe { (*table).dwNumEntries } as usize;
    let rows = unsafe { std::ptr::addr_of!((*table).table) } as *const MIB_TCP6ROW_OWNER_PID;
    for index in 0..count {
        let row = unsafe { *rows.add(index) };
        if row.dwState != MIB_TCP_STATE_ESTAB as u32 {
            continue;
        }
        if !process_ids.contains(&row.dwOwningPid) {
            continue;
        }
        let ip = Ipv6Addr::from(row.ucRemoteAddr);
        if ip.is_unspecified() || ip.is_loopback() {
            continue;
        }
        let text = ip.to_string();
        if !remote_ips.contains(&text) {
            remote_ips.push(text);
        }
    }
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
