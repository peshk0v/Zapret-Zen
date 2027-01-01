//! Diagnostic probe execution: `curl` and `ping`.
//!
//! Ported from `components._curl_probe` / `_ping_target_measured` and
//! `zapret_probes.youtube_ws_probe_status`. The verdict itself lives in
//! [`zen_core::diagnostics`]; this module only runs the commands and parses
//! their output. A [`ProbeRunner`] is injected so tests never touch the network
//! or spawn a process.

use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::Value;
use zen_core::diagnostics::{
    ProbeOutcome, ProbeTransport, RawStatus, TargetKind, evaluate_ping_outcome,
    evaluate_url_outcome, evaluate_ws_probe_status,
};

/// Range requested by the YouTube WS probe.
pub const YOUTUBE_WS_PROBE_RANGE: &str = "0-65535";

/// Output of one external command.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CommandOutput {
    pub success: bool,
    pub stdout: String,
}

/// Runs one command. Implemented by [`SystemRunner`] in production and by fakes
/// in tests.
pub trait ProbeRunner: Send + Sync {
    fn run(&self, program: &Path, args: &[String]) -> Option<CommandOutput>;
}

/// Real process runner with Python-compatible timeouts.
#[derive(Debug, Default, Clone, Copy)]
pub struct SystemRunner;

impl ProbeRunner for SystemRunner {
    fn run(&self, program: &Path, args: &[String]) -> Option<CommandOutput> {
        let output = Command::new(program).args(args).output().ok()?;
        Some(CommandOutput {
            success: output.status.success(),
            stdout: String::from_utf8_lossy(&output.stdout).into_owned(),
        })
    }
}

/// Locate an executable on `PATH` (`shutil.which`).
pub fn find_program(name: &str) -> Option<PathBuf> {
    let candidates: Vec<String> = if cfg!(windows) && !name.ends_with(".exe") {
        vec![format!("{name}.exe"), name.to_string()]
    } else {
        vec![name.to_string()]
    };
    let path = std::env::var_os("PATH")?;
    for directory in std::env::split_paths(&path) {
        for candidate in &candidates {
            let full = directory.join(candidate);
            if full.is_file() {
                return Some(full);
            }
        }
    }
    None
}

/// Can we create a file in `dir`? Mirrors `os.access(dir, W_OK)` closely
/// enough for the update context without a Unix-only `libc` dependency.
pub fn dir_is_writable(dir: &Path) -> bool {
    if !dir.is_dir() {
        return false;
    }
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_nanos())
        .unwrap_or(0);
    let probe = dir.join(format!(".zen-write-probe-{}-{nanos}", std::process::id()));
    match std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&probe)
    {
        Ok(_) => {
            let _ = std::fs::remove_file(&probe);
            true
        }
        Err(_) => false,
    }
}

/// `_PING_TIME_RE` equivalent: `time=12ms`, `время=15мс`, `time<1ms`,
/// `tiempo=0,5 ms`, case-insensitive.
pub fn parse_ping_latency(output: &str) -> Option<f64> {
    let text = output.to_lowercase();
    for keyword in ["time", "время", "tiempo", "temps"] {
        let mut search_from = 0;
        while let Some(found) = text[search_from..].find(keyword) {
            let start = search_from + found + keyword.len();
            if let Some(value) = parse_latency_after_keyword(&text, start) {
                return Some(value);
            }
            search_from = search_from + found + keyword.len();
        }
    }
    None
}

fn parse_latency_after_keyword(text: &str, mut index: usize) -> Option<f64> {
    let bytes = text.as_bytes();
    while index < bytes.len() && bytes[index].is_ascii_whitespace() {
        index += 1;
    }
    let less_than = match bytes.get(index) {
        Some(b'=') => false,
        Some(b'<') => true,
        _ => return None,
    };
    index += 1;
    while index < bytes.len() && bytes[index].is_ascii_whitespace() {
        index += 1;
    }
    let number_start = index;
    let mut seen_dot = false;
    while index < bytes.len() {
        let byte = bytes[index];
        if byte.is_ascii_digit() {
            index += 1;
        } else if (byte == b'.' || byte == b',') && !seen_dot {
            seen_dot = true;
            index += 1;
        } else {
            break;
        }
    }
    if index == number_start {
        return None;
    }
    let raw = text[number_start..index].replace(',', ".");
    let value: f64 = raw.parse().ok()?;
    if value < 0.0 {
        return None;
    }
    while index < bytes.len() && bytes[index].is_ascii_whitespace() {
        index += 1;
    }
    let rest = &text[index..];
    let has_unit = ["ms", "мс", "milliseconds", "миллисекунд"]
        .iter()
        .any(|unit| rest.starts_with(unit));
    if !has_unit {
        return None;
    }
    let value = if less_than { value / 2.0 } else { value };
    Some(round2(value))
}

/// Python `round(value, 2)`: round the exact binary value to two decimal
/// places (so `0.045` becomes `0.04`, not `0.05`).
fn round2(value: f64) -> f64 {
    format!("{value:.2}").parse().unwrap_or(value)
}

fn null_device() -> &'static str {
    if cfg!(windows) { "NUL" } else { "/dev/null" }
}

fn curl_args(extra: &[&str], url: &str) -> Vec<String> {
    let mut args = vec![
        "-I".to_string(),
        "-s".to_string(),
        "--connect-timeout".to_string(),
        "2".to_string(),
        "-m".to_string(),
        "3".to_string(),
        "-o".to_string(),
        null_device().to_string(),
        "-w".to_string(),
        "%{http_code} %{time_total}".to_string(),
        "--show-error".to_string(),
    ];
    args.extend(extra.iter().map(|value| value.to_string()));
    args.push(url.to_string());
    args
}

/// `(http status, latency_ms)` from one `curl` run. `status == 0` means the
/// command did not produce a numeric status (connection/TLS failure).
pub fn curl_probe(
    runner: &dyn ProbeRunner,
    curl: &Path,
    url: &str,
    transport: ProbeTransport,
) -> (u16, Option<f64>) {
    let args = curl_args(transport.args(), url);
    let Some(output) = runner.run(curl, &args) else {
        return (0, None);
    };
    parse_curl_output(&output.stdout)
}

/// One request per URL for coverage scans. The transport ladder is skipped so a
/// blocked target costs a single timeout instead of three.
pub fn curl_probe_quick(runner: &dyn ProbeRunner, curl: &Path, url: &str) -> (u16, Option<f64>) {
    let args = vec![
        "-I".to_string(),
        "-s".to_string(),
        "--connect-timeout".to_string(),
        "2".to_string(),
        "-m".to_string(),
        "2".to_string(),
        "-o".to_string(),
        null_device().to_string(),
        "-w".to_string(),
        "%{http_code} %{time_total}".to_string(),
        "--show-error".to_string(),
        url.to_string(),
    ];
    let Some(output) = runner.run(curl, &args) else {
        return (0, None);
    };
    parse_curl_output(&output.stdout)
}

pub fn parse_curl_output(stdout: &str) -> (u16, Option<f64>) {
    let mut parts = stdout.split_whitespace();
    let Some(code_text) = parts.next() else {
        return (0, None);
    };
    let Ok(code) = code_text.parse::<u16>() else {
        return (0, None);
    };
    let latency = parts.next().and_then(|text| {
        let seconds: f64 = text.replace(',', ".").parse().ok()?;
        if seconds < 0.0 {
            None
        } else {
            Some(round2(seconds * 1000.0))
        }
    });
    (code, latency)
}

fn ping_args(host: &str) -> Vec<String> {
    if cfg!(windows) {
        vec![
            "-n".to_string(),
            "1".to_string(),
            "-w".to_string(),
            "1200".to_string(),
            host.to_string(),
        ]
    } else if cfg!(target_os = "macos") {
        // BSD/macOS ping -W takes milliseconds, not seconds.
        vec![
            "-c".to_string(),
            "1".to_string(),
            "-W".to_string(),
            "2000".to_string(),
            host.to_string(),
        ]
    } else {
        vec![
            "-c".to_string(),
            "1".to_string(),
            "-W".to_string(),
            "2".to_string(),
            host.to_string(),
        ]
    }
}

/// `_ping_target_measured`: success and latency from one ping run.
pub fn ping_probe(runner: &dyn ProbeRunner, ping: &Path, host: &str) -> (bool, Option<f64>) {
    if host.trim().is_empty() {
        return (false, None);
    }
    let args = ping_args(host);
    let Some(output) = runner.run(ping, &args) else {
        return (false, None);
    };
    if !output.success {
        return (false, None);
    }
    (true, parse_ping_latency(&output.stdout))
}

/// `_check_target_measured`: ping target or the HTTP/1.1 → TLS 1.2 → TLS 1.3
/// ladder for URLs. An explicit HTTP 451 is `blocked` only when nothing ever
/// answered.
pub fn check_target_measured(
    runner: &dyn ProbeRunner,
    target: &Value,
    curl: Option<&Path>,
    ping: Option<&Path>,
) -> (RawStatus, Option<f64>) {
    match TargetKind::parse(
        target
            .get("type")
            .and_then(Value::as_str)
            .unwrap_or_default(),
    ) {
        TargetKind::Ping => {
            let host = target
                .get("host")
                .and_then(Value::as_str)
                .unwrap_or_default();
            let (ok, latency) = match ping {
                Some(path) => ping_probe(runner, path, host),
                None => (false, None),
            };
            (evaluate_ping_outcome(ok), latency)
        }
        TargetKind::WsProbe => (RawStatus::Failed, None),
        TargetKind::Url => {
            let url = target
                .get("url")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .trim();
            if url.is_empty() {
                return (RawStatus::Failed, None);
            }
            let Some(curl) = curl else {
                return (RawStatus::Failed, None);
            };
            let mut steps = Vec::new();
            for transport in ProbeTransport::ALL {
                let (code, latency) = curl_probe(runner, curl, url, transport);
                let outcome = if code == 0 {
                    ProbeOutcome::connect_failed()
                } else {
                    ProbeOutcome::connected(latency.unwrap_or(0.0)).with_status(code)
                };
                steps.push((transport, outcome));
                if code != 0 && code as i64 != zen_core::diagnostics::BLOCKED_HTTP_STATUS {
                    return (RawStatus::Ok, latency);
                }
            }
            (evaluate_url_outcome(&steps), None)
        }
    }
}

/// Fast coverage verdict: one request per URL, no transport ladder. Used by
/// smart auto-select, which needs a "covered / not covered" answer for every
/// strategy-domain pair rather than a transport diagnosis.
pub fn check_target_fast(
    runner: &dyn ProbeRunner,
    target: &Value,
    curl: Option<&Path>,
    ping: Option<&Path>,
) -> (RawStatus, Option<f64>) {
    match TargetKind::parse(
        target
            .get("type")
            .and_then(Value::as_str)
            .unwrap_or_default(),
    ) {
        TargetKind::Ping => {
            let host = target
                .get("host")
                .and_then(Value::as_str)
                .unwrap_or_default();
            let (ok, latency) = match ping {
                Some(path) => ping_probe(runner, path, host),
                None => (false, None),
            };
            (evaluate_ping_outcome(ok), latency)
        }
        TargetKind::WsProbe => (RawStatus::Failed, None),
        TargetKind::Url => {
            let url = target
                .get("url")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .trim();
            if url.is_empty() {
                return (RawStatus::Failed, None);
            }
            let Some(curl) = curl else {
                return (RawStatus::Failed, None);
            };
            let (code, latency) = curl_probe_quick(runner, curl, url);
            let outcome = if code == 0 {
                ProbeOutcome::connect_failed()
            } else {
                ProbeOutcome::connected(latency.unwrap_or(0.0)).with_status(code)
            };
            (
                evaluate_url_outcome(&[(ProbeTransport::Http11, outcome)]),
                latency,
            )
        }
    }
}

/// `youtube_ws_probe_status`: range GET on googlevideo.
///
/// `Skipped` when curl is unavailable or the run failed to start, matching the
/// Python helper; `Blocked` for an explicit 451.
pub fn youtube_ws_status(
    runner: &dyn ProbeRunner,
    curl: Option<&Path>,
    url: &str,
    byte_range: &str,
) -> RawStatus {
    let Some(curl) = curl else {
        return RawStatus::Skipped;
    };
    let args = vec![
        "-sS".to_string(),
        "-L".to_string(),
        "-r".to_string(),
        byte_range.to_string(),
        "--connect-timeout".to_string(),
        "2".to_string(),
        "-m".to_string(),
        "5".to_string(),
        "-o".to_string(),
        null_device().to_string(),
        "-w".to_string(),
        "%{http_code}".to_string(),
        url.to_string(),
    ];
    let Some(output) = runner.run(curl, &args) else {
        return RawStatus::Skipped;
    };
    let code = output
        .stdout
        .trim()
        .parse::<u16>()
        .ok()
        .filter(|value| *value > 0);
    evaluate_ws_probe_status(code)
}

/// Run a probe with the real system runner.
pub fn check_target(target: &Value) -> (RawStatus, Option<f64>) {
    let runner = SystemRunner;
    let curl = find_program("curl");
    let ping = find_program("ping");
    check_target_measured(&runner, target, curl.as_deref(), ping.as_deref())
}

/// Real `youtube_ws_probe_status` with default URL and range.
pub fn youtube_ws_status_system(url: &str) -> RawStatus {
    let curl = find_program("curl");
    youtube_ws_status(&SystemRunner, curl.as_deref(), url, YOUTUBE_WS_PROBE_RANGE)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::VecDeque;
    use std::sync::Mutex;

    struct FakeRunner {
        outputs: Mutex<VecDeque<Option<CommandOutput>>>,
        calls: Mutex<Vec<Vec<String>>>,
    }

    #[test]
    fn writable_probe_accepts_temp_and_rejects_missing_dirs() {
        let root = std::env::temp_dir().join(format!("zen-writable-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        assert!(dir_is_writable(&root));
        assert!(!dir_is_writable(&root.join("missing")));
        let _ = std::fs::remove_dir_all(&root);
    }

    impl FakeRunner {
        fn new(outputs: Vec<Option<CommandOutput>>) -> Self {
            Self {
                outputs: Mutex::new(outputs.into()),
                calls: Mutex::new(Vec::new()),
            }
        }

        fn calls(&self) -> Vec<Vec<String>> {
            self.calls.lock().unwrap().clone()
        }
    }

    impl ProbeRunner for FakeRunner {
        fn run(&self, _program: &Path, args: &[String]) -> Option<CommandOutput> {
            self.calls.lock().unwrap().push(args.to_vec());
            self.outputs.lock().unwrap().pop_front().flatten()
        }
    }

    fn output(text: &str) -> Option<CommandOutput> {
        Some(CommandOutput {
            success: true,
            stdout: text.to_string(),
        })
    }

    #[test]
    fn parses_ping_latency_in_common_locales() {
        assert_eq!(parse_ping_latency("time=12ms"), Some(12.0));
        assert_eq!(parse_ping_latency("time=0.045 ms"), Some(0.04));
        assert_eq!(parse_ping_latency("время=15мс"), Some(15.0));
        assert_eq!(parse_ping_latency("time<1ms"), Some(0.5));
        assert_eq!(parse_ping_latency("tiempo=0,5 ms"), Some(0.5));
        assert_eq!(parse_ping_latency("Destination host unreachable"), None);
        assert_eq!(parse_ping_latency(""), None);
    }

    #[test]
    fn parses_curl_status_and_latency() {
        assert_eq!(parse_curl_output("200 0.123"), (200, Some(123.0)));
        assert_eq!(parse_curl_output("451 0.5"), (451, Some(500.0)));
        assert_eq!(parse_curl_output("000"), (0, None));
        assert_eq!(parse_curl_output(""), (0, None));
        assert_eq!(parse_curl_output("nope"), (0, None));
    }

    #[test]
    fn url_ladder_returns_the_first_answer() {
        let runner = FakeRunner::new(vec![output("000"), output("200 0.100")]);
        let target = serde_json::json!({"type": "url", "url": "https://x.example"});
        let (status, latency) =
            check_target_measured(&runner, &target, Some(Path::new("curl")), None);
        assert_eq!(status, RawStatus::Ok);
        assert_eq!(latency, Some(100.0));
        assert_eq!(runner.calls().len(), 2);
    }

    #[test]
    fn url_ladder_reports_451_only_when_nothing_answered() {
        let runner = FakeRunner::new(vec![
            output("451 0.2"),
            output("451 0.3"),
            output("451 0.4"),
        ]);
        let target = serde_json::json!({"type": "url", "url": "https://x.example"});
        let (status, latency) =
            check_target_measured(&runner, &target, Some(Path::new("curl")), None);
        assert_eq!(status, RawStatus::Blocked);
        assert_eq!(latency, None);
    }

    #[test]
    fn fast_url_probe_uses_one_request_and_maps_statuses() {
        let target = serde_json::json!({"type": "url", "url": "https://x.example"});
        let runner = FakeRunner::new(vec![output("200 0.100")]);
        assert_eq!(
            check_target_fast(&runner, &target, Some(Path::new("curl")), None),
            (RawStatus::Ok, Some(100.0))
        );
        assert_eq!(runner.calls().len(), 1);

        let runner = FakeRunner::new(vec![output("000")]);
        assert_eq!(
            check_target_fast(&runner, &target, Some(Path::new("curl")), None),
            (RawStatus::Failed, None)
        );

        let runner = FakeRunner::new(vec![output("451 0.2")]);
        assert_eq!(
            check_target_fast(&runner, &target, Some(Path::new("curl")), None),
            (RawStatus::Blocked, Some(200.0))
        );
    }

    #[test]
    fn fast_ping_probe_reuses_the_ping_path() {
        let runner = FakeRunner::new(vec![output("Reply from 1.1.1.1: time=7ms")]);
        let target = serde_json::json!({"type": "ping", "host": "1.1.1.1"});
        assert_eq!(
            check_target_fast(&runner, &target, None, Some(Path::new("ping"))),
            (RawStatus::Ok, Some(7.0))
        );
    }

    #[test]
    fn ping_target_uses_the_runner_result() {
        let runner = FakeRunner::new(vec![output("Reply from 1.1.1.1: time=7ms")]);
        let target = serde_json::json!({"type": "ping", "host": "1.1.1.1"});
        let (status, latency) =
            check_target_measured(&runner, &target, None, Some(Path::new("ping")));
        assert_eq!(status, RawStatus::Ok);
        assert_eq!(latency, Some(7.0));
        let count_flag = if cfg!(windows) { "-n" } else { "-c" };
        assert_eq!(runner.calls()[0][0], count_flag);
    }

    #[test]
    fn missing_tools_degrade_to_failure() {
        let runner = FakeRunner::new(Vec::new());
        let url = serde_json::json!({"type": "url", "url": "https://x.example"});
        assert_eq!(
            check_target_measured(&runner, &url, None, None).0,
            RawStatus::Failed
        );
        let ping = serde_json::json!({"type": "ping", "host": "1.1.1.1"});
        assert_eq!(
            check_target_measured(&runner, &ping, None, None).0,
            RawStatus::Failed
        );
    }

    #[test]
    fn ws_probe_maps_http_statuses() {
        let runner = FakeRunner::new(vec![output("206")]);
        assert_eq!(
            youtube_ws_status(&runner, Some(Path::new("curl")), "https://x.example", "0-1"),
            RawStatus::Ok
        );
        let runner = FakeRunner::new(vec![output("451")]);
        assert_eq!(
            youtube_ws_status(&runner, Some(Path::new("curl")), "https://x.example", "0-1"),
            RawStatus::Blocked
        );
        let runner = FakeRunner::new(vec![output("403")]);
        assert_eq!(
            youtube_ws_status(&runner, Some(Path::new("curl")), "https://x.example", "0-1"),
            RawStatus::Failed
        );
    }
}
