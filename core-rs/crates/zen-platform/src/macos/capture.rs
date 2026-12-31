//! Privileged macOS capture bring-up.
//!
//! `utunws2` must be started as root so it can open the utun control socket,
//! configure PF `route-to` rules and open `/dev/bpf*` before dropping to the
//! desktop user. The application itself never runs as root: it writes a
//! private request file and invokes its own bundle executable through
//! `osascript ... with administrator privileges`, mirroring the existing
//! one-shot DNS/hosts elevation path.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};

use crate::traits::{CaptureLaunchSpec, PlatformError, Result};

use super::commands::{CommandOutput, CommandRunner};

/// Build the request JSON consumed by `macos_privileged.py` `capture_start`.
pub fn build_request(spec: &CaptureLaunchSpec, user: &str, parent_pid: u32) -> Value {
    let port_pairs = |ranges: &[(u16, u16)]| -> Vec<Value> {
        ranges
            .iter()
            .map(|(start, end)| json!([start, end]))
            .collect()
    };
    json!({
        "action": "capture_start",
        "home": std::env::var("HOME").unwrap_or_default(),
        "payload": {
            "program": spec.program.to_string_lossy(),
            "args": &spec.args,
            "cwd": spec.cwd.to_string_lossy(),
            "log_path": spec.log_path.to_string_lossy(),
            "user": user,
            "parent_pid": parent_pid,
            // The macOS transport routes outbound packets into utun with PF;
            // inbound reply ports are not routes and must not produce rules.
            "tcp_ports": port_pairs(&spec.plan.tcp_out),
            "udp_ports": port_pairs(&spec.plan.udp_out),
        }
    })
}

fn shell_quote(value: &str) -> String {
    format!("'{}'", value.replace('\'', "'\\''"))
}

fn applescript_string(value: &str) -> String {
    let mut escaped = String::with_capacity(value.len() + 8);
    for ch in value.chars() {
        match ch {
            '\\' => escaped.push_str("\\\\"),
            '"' => escaped.push_str("\\\""),
            '\n' => escaped.push_str("\\n"),
            '\r' => escaped.push_str("\\r"),
            _ => escaped.push(ch),
        }
    }
    escaped
}

/// Build the AppleScript passed to `osascript -e`.
pub fn build_osascript(command: &[String]) -> String {
    let shell = command
        .iter()
        .map(|part| shell_quote(part))
        .collect::<Vec<_>>()
        .join(" ");
    format!(
        "do shell script \"{}\" with administrator privileges",
        applescript_string(&shell)
    )
}

fn resolve_app_executable(runner: &dyn CommandRunner) -> Result<PathBuf> {
    if let Some(override_path) = std::env::var_os("ZAPRET_ZEN_PRIVILEGED_EXECUTABLE") {
        let path = PathBuf::from(override_path);
        if path.is_file() {
            return Ok(path);
        }
        return Err(PlatformError::NotFound(format!(
            "ZAPRET_ZEN_PRIVILEGED_EXECUTABLE does not exist: {}",
            path.display()
        )));
    }
    let current = std::env::current_exe()?;
    let name = current
        .file_name()
        .and_then(|value| value.to_str())
        .unwrap_or_default();
    if name == "zapret-zen" {
        return Ok(current);
    }
    if name == "zapret-zen-core" {
        if let Some(parent) = current.parent() {
            let candidate = parent.join("zapret-zen");
            if candidate.is_file() {
                return Ok(candidate);
            }
        }
    }
    // Development/test fallback: ask the shell where the launcher lives.
    let output = runner.run("which", &["zapret-zen".to_string()])?;
    if output.success {
        let path = PathBuf::from(output.stdout.trim());
        if path.is_file() {
            return Ok(path);
        }
    }
    Err(PlatformError::NotFound(
        "zapret-zen application executable for privileged capture launch".to_string(),
    ))
}

fn resolve_user(runner: &dyn CommandRunner) -> Result<String> {
    if let Ok(user) = std::env::var("USER") {
        if !user.trim().is_empty() && user.trim() != "root" {
            return Ok(user.trim().to_string());
        }
    }
    if let Ok(user) = std::env::var("LOGNAME") {
        if !user.trim().is_empty() && user.trim() != "root" {
            return Ok(user.trim().to_string());
        }
    }
    let output = runner.run("id", &["-un".to_string()])?;
    if output.success && !output.stdout.trim().is_empty() {
        return Ok(output.stdout.trim().to_string());
    }
    Err(PlatformError::Other(
        "cannot determine the desktop user for macOS capture privileges".to_string(),
    ))
}

fn unique_request_dir() -> PathBuf {
    let stamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_nanos())
        .unwrap_or(0);
    std::env::temp_dir().join(format!("zapret-zen-priv-{}-{stamp}", std::process::id()))
}

fn classify_osascript_failure(output: &CommandOutput) -> PlatformError {
    let combined = format!("{}\n{}", output.stdout, output.stderr);
    let lower = combined.to_ascii_lowercase();
    if lower.contains("user canceled")
        || lower.contains("user cancelled")
        || lower.contains("-128")
        || lower.contains("not authorized")
    {
        return PlatformError::PermissionDenied {
            operation: "start macOS packet capture".to_string(),
            detail: combined.trim().to_string(),
        };
    }
    PlatformError::Other(format!(
        "macOS administrator authorization failed: {}",
        combined.trim()
    ))
}

fn parse_response(text: &str) -> Result<u32> {
    let payload: Value = serde_json::from_str(text).map_err(|error| {
        PlatformError::Other(format!(
            "privileged capture helper returned invalid JSON: {error}"
        ))
    })?;
    if !payload.get("ok").and_then(Value::as_bool).unwrap_or(false) {
        let message = payload
            .get("message")
            .and_then(Value::as_str)
            .unwrap_or("privileged capture helper failed");
        let status = payload
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or("failed");
        if status == "permission_denied" {
            return Err(PlatformError::PermissionDenied {
                operation: "start macOS packet capture".to_string(),
                detail: message.to_string(),
            });
        }
        return Err(PlatformError::Other(format!(
            "macOS capture helper failed: {message}"
        )));
    }
    let pid = payload
        .get("result")
        .and_then(|result| result.get("pid"))
        .and_then(Value::as_u64)
        .ok_or_else(|| {
            PlatformError::Other(
                "macOS capture helper response did not include an engine pid".to_string(),
            )
        })?;
    u32::try_from(pid)
        .map_err(|_| PlatformError::Other(format!("invalid capture engine pid: {pid}")))
}

fn launch_with_paths(
    spec: &CaptureLaunchSpec,
    runner: &dyn CommandRunner,
    request_path: &Path,
    response_path: &Path,
) -> Result<u32> {
    let app_executable = resolve_app_executable(runner)?;
    let user = resolve_user(runner)?;
    let request = build_request(spec, &user, std::process::id());
    let text = serde_json::to_string_pretty(&request).map_err(|error| {
        PlatformError::Other(format!("serialize macOS capture request: {error}"))
    })?;
    fs::write(request_path, text)?;
    if let Ok(metadata) = fs::metadata(request_path) {
        let mut permissions = metadata.permissions();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            permissions.set_mode(0o600);
        }
        let _ = fs::set_permissions(request_path, permissions);
    }
    let command = vec![
        app_executable.to_string_lossy().into_owned(),
        "--macos-privileged-action".to_string(),
        request_path.to_string_lossy().into_owned(),
        response_path.to_string_lossy().into_owned(),
    ];
    let script = build_osascript(&command);
    let output = runner.run("osascript", &["-e".to_string(), script])?;
    if !output.success {
        return Err(classify_osascript_failure(&output));
    }
    let response_text = fs::read_to_string(response_path).map_err(|error| {
        PlatformError::Other(format!(
            "privileged capture helper did not return a response: {error}"
        ))
    })?;
    parse_response(&response_text)
}

/// Launch the macOS engine through the one-shot administrator helper.
pub fn launch(spec: &CaptureLaunchSpec, runner: &dyn CommandRunner) -> Result<u32> {
    if spec.program.as_os_str().is_empty() {
        return Err(PlatformError::Other(
            "capture engine path is empty".to_string(),
        ));
    }
    if spec.plan.tcp_out.is_empty() && spec.plan.udp_out.is_empty() {
        return Err(PlatformError::Other(
            "capture plan has no outbound ports for PF route-to".to_string(),
        ));
    }
    let request_dir = unique_request_dir();
    fs::create_dir_all(&request_dir)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&request_dir, fs::Permissions::from_mode(0o700));
    }
    let request_path = request_dir.join("request.json");
    let response_path = request_dir.join("response.json");
    let result = launch_with_paths(spec, runner, &request_path, &response_path);
    let _ = fs::remove_dir_all(&request_dir);
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use zen_core::command::CapturePlan;

    fn spec() -> CaptureLaunchSpec {
        CaptureLaunchSpec {
            program: PathBuf::from("/tmp/utunws2"),
            args: vec!["--filter-tcp=443".into()],
            cwd: PathBuf::from("/tmp/runtime/bin"),
            log_path: PathBuf::from("/tmp/logs/zapret.log"),
            plan: CapturePlan {
                tcp_out: vec![(80, 80), (443, 443)],
                udp_out: vec![(443, 443)],
                tcp_in: vec![(80, 80)],
                udp_in: vec![(443, 443)],
                raw_parts: Vec::new(),
            },
        }
    }

    #[test]
    fn request_uses_only_outbound_ports_and_engine_paths() {
        let request = build_request(&spec(), "alice", 4242);
        assert_eq!(request["action"], "capture_start");
        assert_eq!(request["payload"]["user"], "alice");
        assert_eq!(request["payload"]["parent_pid"], 4242);
        assert_eq!(request["payload"]["program"], "/tmp/utunws2");
        assert_eq!(request["payload"]["cwd"], "/tmp/runtime/bin");
        assert_eq!(
            request["payload"]["tcp_ports"],
            json!([[80, 80], [443, 443]])
        );
        assert_eq!(request["payload"]["udp_ports"], json!([[443, 443]]));
    }

    #[test]
    fn osascript_shell_quotes_paths_and_escapes_applescript() {
        let command = vec![
            "/Applications/Zapret-Zen.app/Contents/MacOS/zapret-zen".to_string(),
            "--macos-privileged-action".to_string(),
            "/tmp/it's \"quoted\"/request.json".to_string(),
            "/tmp/response.json".to_string(),
        ];
        let script = build_osascript(&command);
        assert!(script.starts_with("do shell script \""));
        assert!(script.ends_with("with administrator privileges"));
        assert!(script.contains("--macos-privileged-action"));
        assert!(script.contains("'\\\\''"));
        assert!(script.contains("\\\""));
    }

    #[test]
    fn response_requires_ok_and_pid() {
        assert_eq!(
            parse_response(r#"{"ok":true,"result":{"pid":123}}"#).unwrap(),
            123
        );
        assert!(parse_response(r#"{"ok":true,"result":{}}"#).is_err());
        let error =
            parse_response(r#"{"ok":false,"status":"permission_denied","message":"denied"}"#)
                .unwrap_err();
        assert!(matches!(error, PlatformError::PermissionDenied { .. }));
        assert!(parse_response("not json").is_err());
    }
}
