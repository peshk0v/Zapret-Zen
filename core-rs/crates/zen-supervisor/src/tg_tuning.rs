//! `tg_proxy_tuner`: bridge/direct latency probe and the tuning decision.
//!
//! The WebSocket probe goes through `curl --http1.1` with an upgrade request; it
//! only needs the 101 status and the TLS handshake time, which avoids a bundled
//! TLS stack. Direct probes use `TcpStream::connect_timeout`.

use std::net::{TcpStream, ToSocketAddrs};
use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use zen_platform::probe::find_program;

use crate::diagnostics::DiagnosticEvent;
use crate::protocol::ActionError;
use crate::supervisor::Supervisor;

const PROBE_TIMEOUT: Duration = Duration::from_millis(3500);
const MIN_FRESH_DOMAINS: usize = 3;
const WS_PATH: &str = "/apiws";
const DC_IPS_DEFAULT: [&str; 1] = ["149.154.167.220"];
const DC_IDS_DEFAULT: [i32; 2] = [2, 4];

fn emit(events: &mut Option<&mut dyn FnMut(DiagnosticEvent)>, event: DiagnosticEvent) {
    if let Some(callback) = events.as_deref_mut() {
        callback(event);
    }
}

fn progress(
    events: &mut Option<&mut dyn FnMut(DiagnosticEvent)>,
    stage: &str,
    current: usize,
    total: usize,
    name: &str,
) {
    emit(
        events,
        DiagnosticEvent::StageProgress {
            stage: stage.to_string(),
            current,
            total,
            name: name.to_string(),
        },
    );
}

fn round1(value: f64) -> f64 {
    format!("{value:.1}").parse().unwrap_or(value)
}

/// `decode_domain`: the obfuscated `.com` names from cfproxy-domains.txt.
pub fn decode_domain(value: &str) -> String {
    let name = value.trim().to_ascii_lowercase();
    let Some(prefix) = name.strip_suffix(".com") else {
        return name;
    };
    let letters = prefix.chars().filter(|ch| ch.is_ascii_alphabetic()).count() as i32;
    let decoded: String = prefix
        .chars()
        .map(|ch| {
            if !ch.is_ascii_alphabetic() {
                return ch;
            }
            let base = if ch.is_ascii_lowercase() {
                b'a' as i32
            } else {
                b'A' as i32
            };
            let shift = (ch as i32 - base - letters).rem_euclid(26);
            char::from_u32((base + shift) as u32).unwrap_or(ch)
        })
        .collect();
    format!("{decoded}.com")
}

fn split_domain_text(value: &str) -> Vec<String> {
    let mut items = Vec::new();
    for raw in value.replace(['\n', ',', ';'], " ").split_whitespace() {
        let item = raw.trim().to_ascii_lowercase();
        if !item.is_empty() && !items.contains(&item) {
            items.push(item);
        }
    }
    items
}

pub fn parse_dc_ips(value: &str) -> Vec<String> {
    let mut ips = Vec::new();
    for raw in value.lines() {
        let part = raw.split_once(':').map(|(_, ip)| ip).unwrap_or(raw).trim();
        if !part.is_empty() && !ips.iter().any(|item| item == part) {
            ips.push(part.to_string());
        }
    }
    if ips.is_empty() {
        DC_IPS_DEFAULT.iter().map(|ip| ip.to_string()).collect()
    } else {
        ips
    }
}

pub fn parse_dc_ids(value: &str) -> Vec<i32> {
    let mut ids = Vec::new();
    for raw in value.lines() {
        let Ok(id) = raw
            .split_once(':')
            .map(|(id, _)| id)
            .unwrap_or(raw)
            .trim()
            .parse::<i32>()
        else {
            continue;
        };
        if id != 0 && !ids.contains(&id) {
            ids.push(id);
        }
    }
    if ids.is_empty() {
        DC_IDS_DEFAULT.to_vec()
    } else {
        ids
    }
}

fn base64_16() -> String {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|value| value.as_nanos())
        .unwrap_or_default();
    let mut bytes = [0u8; 16];
    for (index, byte) in bytes.iter_mut().enumerate() {
        *byte = ((now >> ((index % 8) * 8)) as u8)
            ^ (std::process::id() as u8).wrapping_add(index as u8);
    }
    const ALPHABET: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::new();
    for chunk in bytes.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = chunk.get(1).copied().unwrap_or(0) as u32;
        let b2 = chunk.get(2).copied().unwrap_or(0) as u32;
        let triple = (b0 << 16) | (b1 << 8) | b2;
        out.push(ALPHABET[(triple >> 18) as usize & 63] as char);
        out.push(ALPHABET[(triple >> 12) as usize & 63] as char);
        out.push(if chunk.len() > 1 {
            ALPHABET[(triple >> 6) as usize & 63] as char
        } else {
            '='
        });
        out.push(if chunk.len() > 2 {
            ALPHABET[triple as usize & 63] as char
        } else {
            '='
        });
    }
    out
}

fn probe_ws_upgrade(curl: &Path, host: &str) -> Option<f64> {
    let mut command = Command::new(curl);
    let output = command
        .args([
            "-sS",
            "-k",
            "--http1.1",
            "--connect-timeout",
            "3.5",
            "-m",
            "3.5",
            "-o",
            if cfg!(windows) { "NUL" } else { "/dev/null" },
            "-w",
            "%{http_code} %{time_appconnect}",
            "-H",
            &format!("Host: {host}"),
            "-H",
            "Upgrade: websocket",
            "-H",
            "Connection: Upgrade",
            "-H",
            &format!("Sec-WebSocket-Key: {}", base64_16()),
            "-H",
            "Sec-WebSocket-Version: 13",
            "-H",
            "Sec-WebSocket-Protocol: binary",
            &format!("https://{host}{WS_PATH}"),
        ])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
        .ok()?;
    let text = String::from_utf8_lossy(&output.stdout);
    let mut parts = text.split_whitespace();
    let code = parts.next()?.parse::<u16>().ok()?;
    let elapsed: f64 = parts.next()?.parse().ok()?;
    if code == 101 {
        Some(round1(elapsed * 1000.0))
    } else {
        None
    }
}

fn probe_bridge(curl: &Path, domain: &str, dc_ids: &[i32]) -> Option<f64> {
    for dc_id in dc_ids {
        let host = format!("kws{dc_id}.{domain}");
        if let Some(latency) = probe_ws_upgrade(curl, &host) {
            return Some(latency);
        }
    }
    None
}

fn probe_tcp(ip: &str) -> Option<f64> {
    let started = Instant::now();
    let mut addresses = (ip, 443).to_socket_addrs().ok()?;
    let address = addresses.next()?;
    TcpStream::connect_timeout(&address, PROBE_TIMEOUT).ok()?;
    Some(round1(started.elapsed().as_secs_f64() * 1000.0))
}

fn parallel_map<T, R, F>(items: Vec<T>, worker: F) -> Vec<R>
where
    T: Send + 'static,
    R: Send + 'static,
    F: Fn(T) -> R + Send + Sync + 'static,
{
    let workers = items.len().clamp(1, 6);
    let (sender, receiver) = mpsc::channel();
    let items = std::sync::Arc::new(std::sync::Mutex::new(items.into_iter()));
    let worker = std::sync::Arc::new(worker);
    for _ in 0..workers {
        let sender = sender.clone();
        let items = std::sync::Arc::clone(&items);
        let worker = std::sync::Arc::clone(&worker);
        std::thread::spawn(move || {
            loop {
                let item = items.lock().unwrap().next();
                let Some(item) = item else {
                    break;
                };
                if sender.send((worker.as_ref())(item)).is_err() {
                    break;
                }
            }
        });
    }
    drop(sender);
    receiver.into_iter().collect()
}

impl Supervisor {
    fn fresh_bridge_domains(&self) -> Vec<String> {
        let Ok(client) = zen_platform::http::HttpClient::system() else {
            return Vec::new();
        };
        let Ok(text) = client.get_text(
            "https://raw.githubusercontent.com/Flowseal/tg-ws-proxy/main/.github/cfproxy-domains.txt",
        ) else {
            return Vec::new();
        };
        let mut domains = Vec::new();
        for line in text.lines() {
            let line = line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            let domain = decode_domain(line);
            if !domain.is_empty() && !domains.contains(&domain) {
                domains.push(domain);
            }
        }
        domains
    }

    fn collect_bridge_domains(&self, configured: &str) -> Vec<String> {
        let mut domains = Vec::new();
        let fresh = self.fresh_bridge_domains();
        if fresh.len() >= MIN_FRESH_DOMAINS {
            domains.extend(fresh);
        }
        let source = self
            .paths
            .runtime_dir
            .join("tg-ws-proxy")
            .join(".github")
            .join("cfproxy-domains.txt");
        if let Some(text) = std::fs::read(&source)
            .ok()
            .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
        {
            for line in text.lines() {
                let domain = decode_domain(line.trim());
                if !domain.is_empty() && !domains.contains(&domain) {
                    domains.push(domain);
                }
            }
        }
        for item in split_domain_text(configured) {
            if !domains.contains(&item) {
                domains.push(item);
            }
        }
        domains
    }

    fn probe_bridges(&self, domains: &[String], dc_ids: &[i32]) -> Vec<Value> {
        let Some(curl) = find_program("curl") else {
            return Vec::new();
        };
        let domain_list = domains.to_vec();
        let dc_list = dc_ids.to_vec();
        let results = parallel_map(domain_list, move |domain| {
            let latency = probe_bridge(&curl, &domain, &dc_list);
            (domain, latency)
        });
        let mut reachable: Vec<Value> = results
            .into_iter()
            .filter_map(|(domain, latency)| {
                latency.map(|latency| json!({"domain": domain, "latency": latency}))
            })
            .collect();
        reachable.sort_by(|left, right| {
            left["latency"]
                .as_f64()
                .partial_cmp(&right["latency"].as_f64())
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        reachable
    }

    fn probe_direct(&self, ips: &[String]) -> Vec<Value> {
        let ip_list = ips.to_vec();
        let results = parallel_map(ip_list, |ip| {
            let latency = probe_tcp(&ip);
            (ip, latency)
        });
        let mut reachable: Vec<Value> = results
            .into_iter()
            .filter_map(|(ip, latency)| {
                latency.map(|latency| json!({"ip": ip, "latency": latency}))
            })
            .collect();
        reachable.sort_by(|left, right| {
            left["latency"]
                .as_f64()
                .partial_cmp(&right["latency"].as_f64())
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        reachable
    }

    /// `decide_tuning`: bridge vs direct choice and the human summary.
    fn decide_tuning(bridge_results: &[Value], direct_results: &[Value]) -> Value {
        let best_bridge = bridge_results.first().cloned();
        let direct_best = direct_results
            .first()
            .and_then(|item| item.get("latency"))
            .and_then(Value::as_f64);
        let mut changes = serde_json::Map::new();
        changes.insert("tg_proxy_cfproxy_enabled".into(), json!(true));
        let (mode, summary) = match (&best_bridge, direct_best) {
            (Some(bridge), Some(direct)) => {
                let latency = bridge["latency"].as_f64().unwrap_or_default();
                let domain = bridge["domain"].as_str().unwrap_or("");
                if latency <= direct {
                    let domains: Vec<&str> = bridge_results
                        .iter()
                        .take(3)
                        .filter_map(|item| item["domain"].as_str())
                        .collect();
                    changes.insert("tg_proxy_cfproxy_domain".into(), json!(domains.join(" ")));
                    (
                        "bridge",
                        format!(
                            "Мост {domain} ({latency} мс) быстрее прямого соединения ({direct} мс)."
                        ),
                    )
                } else {
                    changes.insert("tg_proxy_cfproxy_domain".into(), json!(""));
                    (
                        "direct",
                        format!(
                            "Прямое соединение ({direct} мс) быстрее мостов, оставлен автоматический подбор доменов мостов."
                        ),
                    )
                }
            }
            (Some(bridge), None) => {
                let latency = bridge["latency"].as_f64().unwrap_or_default();
                let domain = bridge["domain"].as_str().unwrap_or("");
                let domains: Vec<&str> = bridge_results
                    .iter()
                    .take(3)
                    .filter_map(|item| item["domain"].as_str())
                    .collect();
                changes.insert("tg_proxy_cfproxy_domain".into(), json!(domains.join(" ")));
                (
                    "bridge",
                    format!("Прямое соединение недоступно, выбран мост {domain} ({latency} мс)."),
                )
            }
            (None, Some(_direct)) => {
                changes.insert("tg_proxy_cfproxy_domain".into(), json!(""));
                (
                    "direct",
                    "Мосты не обнаружены, используется прямое соединение и автоматический подбор доменов мостов.".to_string(),
                )
            }
            _ => {
                changes.insert("tg_proxy_cfproxy_domain".into(), json!(""));
                (
                    "auto",
                    "Рабочие мосты и прямое соединение не обнаружены. Ручной список доменов сброшен, оставлен автоматический подбор tg-ws-proxy.".to_string(),
                )
            }
        };
        json!({"changes": changes, "summary": summary, "mode": mode})
    }

    /// `run_tg_proxy_tuning`.
    pub fn run_tg_proxy_tuning(
        &mut self,
        mode: &str,
        mut events: Option<&mut dyn FnMut(DiagnosticEvent)>,
    ) -> Result<Value, ActionError> {
        let mode = if mode.trim().is_empty() {
            "full".to_string()
        } else {
            mode.trim().to_ascii_lowercase()
        };
        let settings = self.settings.get();
        let bridge_domains = self.collect_bridge_domains(&settings.tg_proxy_cfproxy_domain);
        let total = bridge_domains.len() + if mode == "fast" { 1 } else { 2 };
        let mut step = 0usize;
        step += 1;
        progress(&mut events, "bridges", step, total, "Проверка мостов");
        let dc_ids = parse_dc_ids(&settings.tg_proxy_dc_ip);
        let bridge_results = self.probe_bridges(&bridge_domains, &dc_ids);
        let mut report: Vec<Value> = bridge_results
            .iter()
            .map(|item| {
                json!({
                    "kind": "bridge",
                    "name": item["domain"],
                    "latency": item["latency"],
                })
            })
            .collect();
        let mut direct_results = Vec::new();
        if mode != "fast" {
            step += 1;
            progress(
                &mut events,
                "direct",
                step,
                total,
                "Проверка прямого соединения",
            );
            let dc_ips = parse_dc_ips(&settings.tg_proxy_dc_ip);
            direct_results = self.probe_direct(&dc_ips);
            report.extend(direct_results.iter().map(|item| {
                json!({
                    "kind": "direct",
                    "name": item["ip"],
                    "latency": item["latency"],
                })
            }));
        }
        step += 1;
        progress(&mut events, "decide", step, total, "Выбор настроек");
        let decision = Self::decide_tuning(&bridge_results, &direct_results);
        let mut changes = decision["changes"].as_object().cloned().unwrap_or_default();
        changes.insert("tg_proxy_tuning_done".into(), json!(true));
        step += 1;
        progress(&mut events, "apply", step, total, "Применение настроек");

        let changes_for_settings = changes.clone();
        self.settings.update(|settings| {
            if let Some(value) = changes_for_settings.get("tg_proxy_cfproxy_enabled") {
                settings.tg_proxy_cfproxy_enabled = value.as_bool().unwrap_or(false);
            }
            if let Some(value) = changes_for_settings.get("tg_proxy_cfproxy_domain") {
                settings.tg_proxy_cfproxy_domain = value.as_str().unwrap_or("").to_string();
            }
            settings.tg_proxy_tuning_done = true;
        })?;
        if self.state(zen_core::components::TG_WS_PROXY).is_running() {
            let _ = self.stop(zen_core::components::TG_WS_PROXY);
            let _ = self.start(zen_core::components::TG_WS_PROXY);
        }
        Ok(json!({
            "status": "ok",
            "mode": decision["mode"],
            "summary": decision["summary"],
            "applied": Value::Object(changes),
            "report": report,
            "counts": {
                "bridges_tested": bridge_domains.len(),
                "bridges_ok": bridge_results.len(),
                "direct_ok": direct_results.len(),
            },
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decodes_obfuscated_domains() {
        let encoded = "abcdef.com";
        let decoded = decode_domain(encoded);
        assert!(decoded.ends_with(".com"));
        assert_ne!(decoded, encoded);
        assert_eq!(decode_domain("example.ru"), "example.ru");
    }

    #[test]
    fn parses_dc_settings() {
        assert_eq!(
            parse_dc_ips("2:1.2.3.4\n4:5.6.7.8\n"),
            vec!["1.2.3.4", "5.6.7.8"]
        );
        assert_eq!(parse_dc_ids("2:1.2.3.4\nbad\n"), vec![2]);
        assert_eq!(parse_dc_ips(""), vec!["149.154.167.220"]);
        assert_eq!(parse_dc_ids(""), vec![2, 4]);
    }

    #[test]
    fn bridge_wins_over_a_slower_direct_connection() {
        let decision = Supervisor::decide_tuning(
            &[json!({"domain": "a.com", "latency": 10.0})],
            &[json!({"ip": "1.1.1.1", "latency": 50.0})],
        );
        assert_eq!(decision["mode"], "bridge");
        assert_eq!(decision["changes"]["tg_proxy_cfproxy_domain"], "a.com");
    }

    #[test]
    fn missing_probes_fall_back_to_auto() {
        let decision = Supervisor::decide_tuning(&[], &[]);
        assert_eq!(decision["mode"], "auto");
        assert_eq!(decision["changes"]["tg_proxy_cfproxy_domain"], "");
    }
}
