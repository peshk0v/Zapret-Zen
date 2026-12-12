//! Client for `zapret-zen-privileged serve-privileged` on Linux.
//!
//! The sidecar may run unprivileged, so `nftables` and `nfqws2` are started by
//! the root helper over its Unix socket. The wire format is the same JSON-line
//! protocol `privileged_daemon.py` used: `{"action": "start"|"stop"|"status"|...}`.

use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::MetadataExt;
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

const SOCKET_NAME: &str = "zapret-zen-priv.sock";
const HELPER_NAME: &str = "zapret-zen-privileged";
const START_TIMEOUT: Duration = Duration::from_secs(90);
const CALL_TIMEOUT: Duration = Duration::from_secs(90);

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

fn connect() -> Result<UnixStream, String> {
    let path = socket_path();
    let stream = UnixStream::connect(&path)
        .map_err(|error| format!("привилегированный воркер не запущен: {error}"))?;
    stream
        .set_read_timeout(Some(CALL_TIMEOUT))
        .map_err(|error| error.to_string())?;
    stream
        .set_write_timeout(Some(CALL_TIMEOUT))
        .map_err(|error| error.to_string())?;
    Ok(stream)
}

/// `_call`: one JSON line in, one JSON line out; non-`ok` replies are errors.
pub fn call(payload: &Value, timeout: Option<Duration>) -> Result<Value, String> {
    let mut stream = connect()?;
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn socket_path_has_the_expected_name() {
        let path = socket_path();
        let name = path.file_name().and_then(|name| name.to_str()).unwrap();
        assert!(name == SOCKET_NAME || name.starts_with("zapret-zen-"));
    }
}
