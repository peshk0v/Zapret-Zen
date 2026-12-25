//! Client for `zapret-zen-privileged serve-privileged` on Linux.
//!
//! The sidecar may run unprivileged, so `nftables`, `nfqws2` and `/etc/hosts`
//! are managed by the root helper over its Unix socket. The wire format is the
//! same JSON-line protocol `privileged_daemon.py` used:
//! `{"action": "start"|"stop"|"status"|"write-hosts"|...}`.

use std::fs::OpenOptions;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};

const SOCKET_NAME: &str = "zapret-zen-priv.sock";
const HELPER_NAME: &str = "zapret-zen-privileged";
const START_TIMEOUT: Duration = Duration::from_secs(90);
const CALL_TIMEOUT: Duration = Duration::from_secs(90);
/// Same cap as the helper's socket handler.
pub const MAX_HOSTS_BYTES: usize = 2 * 1024 * 1024;

fn current_uid() -> u32 {
    std::fs::metadata("/proc/self")
        .map(|metadata| metadata.uid())
        .unwrap_or(0)
}

fn current_euid() -> u32 {
    let Ok(text) = std::fs::read_to_string("/proc/self/status") else {
        return current_uid();
    };
    for line in text.lines() {
        if let Some(rest) = line.strip_prefix("Uid:") {
            if let Some(effective) = rest.split_whitespace().nth(1) {
                if let Ok(uid) = effective.parse() {
                    return uid;
                }
            }
        }
    }
    current_uid()
}

/// `/run/user/<uid>/zapret-zen-priv.sock` with the `/tmp` fallback.
pub fn socket_path() -> PathBuf {
    let uid = current_uid();
    let runtime = PathBuf::from(format!("/run/user/{uid}"));
    if runtime.is_dir() {
        runtime.join(SOCKET_NAME)
    } else {
        PathBuf::from(format!("/tmp/zapret-zen-{uid}.sock"))
    }
}

/// Locate the helper: package paths, `PATH`, then the dev build tree.
pub fn find_helper() -> Option<PathBuf> {
    if let Ok(explicit) = std::env::var("ZAPRET_ZEN_PRIVILEGED") {
        let path = PathBuf::from(explicit);
        if path.is_file() {
            return Some(path);
        }
    }
    for candidate in [
        PathBuf::from(format!("/usr/libexec/zapret-zen/{HELPER_NAME}")),
        PathBuf::from(format!("/usr/libexec/{HELPER_NAME}")),
        PathBuf::from(format!("/usr/local/libexec/zapret-zen/{HELPER_NAME}")),
        // Installed by the AppImage's one-time polkit integration outside
        // the read-only FUSE mount.
        PathBuf::from(format!("/opt/zapret-zen-appimage/libexec/{HELPER_NAME}")),
    ] {
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    if let Ok(path) = std::env::var("PATH") {
        for directory in path.split(':') {
            let candidate = Path::new(directory).join(HELPER_NAME);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    let mut directory = std::env::current_exe().ok()?.parent()?.to_path_buf();
    for _ in 0..6 {
        for profile in ["release", "debug"] {
            let candidate = directory
                .join("core-rs")
                .join("target")
                .join(profile)
                .join(HELPER_NAME);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
        if !directory.pop() {
            break;
        }
    }
    None
}

fn connect_to(path: &Path) -> Result<UnixStream, String> {
    let stream = UnixStream::connect(path)
        .map_err(|error| format!("привилегированный воркер не запущен: {error}"))?;
    stream
        .set_read_timeout(Some(CALL_TIMEOUT))
        .map_err(|error| error.to_string())?;
    stream
        .set_write_timeout(Some(CALL_TIMEOUT))
        .map_err(|error| error.to_string())?;
    Ok(stream)
}

fn call_at(path: &Path, payload: &Value, timeout: Option<Duration>) -> Result<Value, String> {
    let mut stream = connect_to(path)?;
    if let Some(timeout) = timeout {
        let _ = stream.set_read_timeout(Some(timeout));
        let _ = stream.set_write_timeout(Some(timeout));
    }
    let text = serde_json::to_string(payload).map_err(|error| error.to_string())?;
    stream
        .write_all(format!("{text}\n").as_bytes())
        .map_err(|error| format!("ошибка обмена с воркером: {error}"))?;
    stream
        .flush()
        .map_err(|error| format!("ошибка обмена с воркером: {error}"))?;
    let mut line = String::new();
    BufReader::new(stream)
        .read_line(&mut line)
        .map_err(|error| format!("ошибка обмена с воркером: {error}"))?;
    if line.trim().is_empty() {
        return Err("воркер закрыл соединение".to_string());
    }
    let reply: Value = serde_json::from_str(line.trim())
        .map_err(|error| format!("некорректный ответ воркера: {error}"))?;
    if !reply.get("ok").and_then(Value::as_bool).unwrap_or(false) {
        return Err(reply
            .get("error")
            .and_then(Value::as_str)
            .unwrap_or("воркер отклонил команду")
            .to_string());
    }
    Ok(reply)
}

/// `_call`: one JSON line in, one JSON line out; non-`ok` replies are errors.
pub fn call(payload: &Value, timeout: Option<Duration>) -> Result<Value, String> {
    call_at(&socket_path(), payload, timeout)
}

pub fn ping() -> bool {
    call(&json!({"action": "ping"}), Some(Duration::from_secs(2))).is_ok()
}

/// Idle lifetime of the worker in seconds (`0` = forever).
///
/// The GUI is expected to keep the engine running; an idle worker without an
/// engine retires after this period so a root process does not linger.
fn idle_timeout() -> u64 {
    std::env::var("ZAPRET_ZEN_PRIV_IDLE_TIMEOUT")
        .ok()
        .and_then(|value| value.trim().parse::<u64>().ok())
        .unwrap_or(7200)
}

/// `ensure_started`: launch the helper through `pkexec` once and wait for the
/// socket. Repeated calls do not trigger extra polkit prompts.
pub fn ensure_started() -> Result<(), String> {
    if ping() {
        return Ok(());
    }
    let helper = find_helper()
        .ok_or_else(|| "привилегированный helper zapret-zen-privileged не найден".to_string())?;
    let uid = current_uid();
    let socket = socket_path();
    let mut command = if current_euid() == 0 {
        Command::new(&helper)
    } else {
        let pkexec = find_pkexec()
            .ok_or_else(|| "pkexec не найден, а приложение запущено без root".to_string())?;
        let mut command = Command::new(pkexec);
        command.arg(&helper);
        command
    };
    command
        .arg("serve-privileged")
        .arg("--socket")
        .arg(&socket)
        .arg("--uid")
        .arg(uid.to_string())
        // The worker outlives this process so the next launch reuses the
        // socket, but it stops the engine once this process disappears.
        .arg("--parent-pid")
        .arg(std::process::id().to_string())
        .arg("--idle-timeout")
        .arg(idle_timeout().to_string())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .process_group(0);
    let mut child = command
        .spawn()
        .map_err(|error| format!("не удалось запустить привилегированный helper: {error}"))?;
    let deadline = Instant::now() + START_TIMEOUT;
    while Instant::now() < deadline {
        if ping() {
            std::thread::spawn(move || {
                let _ = child.wait();
            });
            return Ok(());
        }
        if let Ok(Some(status)) = child.try_wait() {
            return Err(format!(
                "привилегированный helper завершился с кодом {:?}",
                status.code()
            ));
        }
        std::thread::sleep(Duration::from_millis(250));
    }
    let _ = child.kill();
    Err("привилегированный helper не открыл сокет".to_string())
}

fn find_pkexec() -> Option<PathBuf> {
    if let Ok(path) = std::env::var("PATH") {
        for directory in path.split(':') {
            let candidate = Path::new(directory).join("pkexec");
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    let candidate = PathBuf::from("/usr/bin/pkexec");
    candidate.is_file().then_some(candidate)
}

/// Start `nfqws2` under root; returns its pid.
pub fn start_engine(
    argv: &[String],
    capture_tcp: &str,
    capture_udp: &str,
    cwd: &Path,
    log: &Path,
) -> Result<u32, String> {
    ensure_started()?;
    let reply = call(
        &json!({
            "action": "start",
            "argv": argv,
            "capture_tcp": capture_tcp,
            "capture_udp": capture_udp,
            "cwd": cwd.to_string_lossy(),
            "log": log.to_string_lossy(),
        }),
        None,
    )?;
    Ok(reply.get("pid").and_then(Value::as_u64).unwrap_or(0) as u32)
}

pub fn stop_engine() -> Result<(), String> {
    if !ping() {
        return Ok(());
    }
    call(&json!({"action": "stop"}), None).map(|_| ())
}

pub fn status() -> Result<Value, String> {
    call(&json!({"action": "status"}), None)
}

fn write_hosts_via_socket_at(path: &Path, content: &str) -> Result<(), String> {
    call_at(
        path,
        &json!({"action": "write-hosts", "text": content}),
        None,
    )
    .map(|_| ())
}

/// One-shot `pkexec` fallback when the persistent socket is unavailable.
fn write_hosts_one_shot(content: &str) -> Result<(), String> {
    let helper = find_helper()
        .ok_or_else(|| "привилегированный helper zapret-zen-privileged не найден".to_string())?;
    let mut command = if current_euid() == 0 {
        Command::new(&helper)
    } else {
        let pkexec = find_pkexec()
            .ok_or_else(|| "pkexec не найден, а приложение запущено без root".to_string())?;
        let mut command = Command::new(pkexec);
        command.arg(&helper);
        command
    };
    let timestamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_nanos())
        .unwrap_or(0);
    let source = std::env::temp_dir().join(format!(
        "zapret-zen-hosts-{}-{timestamp}.tmp",
        std::process::id()
    ));
    let mut options = OpenOptions::new();
    options.write(true).create_new(true).mode(0o600);
    let mut file = options
        .open(&source)
        .map_err(|error| format!("cannot prepare hosts temp file: {error}"))?;
    if let Err(error) = file.write_all(content.as_bytes()) {
        let _ = std::fs::remove_file(&source);
        return Err(format!("cannot write hosts temp file: {error}"));
    }
    drop(file);
    command.arg("write-hosts").arg("--source").arg(&source);
    let output = command.output();
    let _ = std::fs::remove_file(&source);
    let output = output.map_err(|error| format!("не удалось запустить helper: {error}"))?;
    if output.status.success() {
        return Ok(());
    }
    let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
    let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
    let detail = if !stderr.is_empty() { stderr } else { stdout };
    if detail.is_empty() {
        Err(format!(
            "helper write-hosts завершился с кодом {:?}",
            output.status.code()
        ))
    } else {
        Err(detail)
    }
}

/// Write `/etc/hosts` through the privileged helper.
///
/// Prefers the persistent `serve-privileged` socket so polkit is asked once;
/// falls back to a one-shot `pkexec write-hosts --source` if the socket cannot
/// be started or rejects the command.
pub fn write_hosts(content: &str) -> Result<(), String> {
    if content.len() > MAX_HOSTS_BYTES {
        return Err("write-hosts: content is too large".to_string());
    }
    let mut socket_error = ensure_started().err();
    if socket_error.is_none() {
        match write_hosts_via_socket_at(&socket_path(), content) {
            Ok(()) => return Ok(()),
            Err(error) => socket_error = Some(error),
        }
    }
    match write_hosts_one_shot(content) {
        Ok(()) => Ok(()),
        Err(fallback_error) => Err(socket_error.unwrap_or(fallback_error)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::net::UnixListener;
    use std::thread;

    fn temp_socket(tag: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!(
            "zen-priv-test-{tag}-{}-{}.sock",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|duration| duration.as_nanos())
                .unwrap_or(0)
        ));
        let _ = std::fs::remove_file(&path);
        path
    }

    #[test]
    fn socket_path_has_the_expected_name() {
        let path = socket_path();
        let name = path.file_name().and_then(|name| name.to_str()).unwrap();
        assert!(name == SOCKET_NAME || name.starts_with("zapret-zen-"));
    }

    #[test]
    fn write_hosts_over_socket_sends_the_payload() {
        let path = temp_socket("write");
        let listener = UnixListener::bind(&path).unwrap();
        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(stream.try_clone().unwrap());
            let mut line = String::new();
            reader.read_line(&mut line).unwrap();
            let request: Value = serde_json::from_str(line.trim()).unwrap();
            assert_eq!(request["action"], json!("write-hosts"));
            assert_eq!(request["text"], json!("1.2.3.4 example.com\n"));
            stream.write_all(b"{\"ok\":true}\n").unwrap();
        });
        write_hosts_via_socket_at(&path, "1.2.3.4 example.com\n").unwrap();
        server.join().unwrap();
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn socket_error_is_reported() {
        let path = temp_socket("error");
        let listener = UnixListener::bind(&path).unwrap();
        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(stream.try_clone().unwrap());
            let mut line = String::new();
            reader.read_line(&mut line).unwrap();
            stream
                .write_all(b"{\"ok\":false,\"error\":\"cannot replace hosts\"}\n")
                .unwrap();
        });
        let error = write_hosts_via_socket_at(&path, "x").unwrap_err();
        assert!(error.contains("cannot replace hosts"), "{error}");
        server.join().unwrap();
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn oversized_hosts_content_is_rejected_before_the_helper() {
        let content = "x".repeat(MAX_HOSTS_BYTES + 1);
        let error = write_hosts(&content).unwrap_err();
        assert!(error.contains("too large"), "{error}");
    }
}
