//! Smart auto-select: one base strategy plus greedy routing rules.
//!
//! Ported from `services/smart_autoselect.py`. The module is pure: it takes the
//! per-strategy scan matrix (`strategy × domain`) and decides which strategy
//! carries traffic by default and which domains need their own route, so every
//! routable domain is covered by the smallest number of strategies. No I/O, no
//! subprocesses, no OS calls.
//!
//! The Python wrapper (`services/smart_autoselect.py`) keeps the same public
//! dataclasses and delegates here through `zapret_zen_core.smart_select_json`.

use std::cmp::Ordering;
use std::collections::HashSet;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::error::{CoreError, Result};
use crate::jsonio::python_str;

/// Maximum accepted DNS name length (`_MAX_DOMAIN_LENGTH` in Python).
pub const MAX_DOMAIN_LENGTH: usize = 253;

/// A single scan row: what one strategy covered and how fast.
#[derive(Debug, Clone, PartialEq)]
pub struct StrategyScan {
    pub strategy_id: String,
    pub order: i64,
    pub covered: Vec<String>,
    pub latencies: Map<String, Value>,
    pub status: String,
    pub error: String,
}

/// One generated route: a strategy and the domains assigned to it.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SmartRoute {
    pub strategy_id: String,
    pub domains: Vec<String>,
    pub average_latency: Option<f64>,
}

/// Result of the selection, mirrored by `SmartSelection` in Python.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SmartSelection {
    pub status: String,
    pub cancelled: bool,
    pub base_strategy_id: Option<String>,
    pub base_covered: Vec<String>,
    pub rules: Vec<SmartRoute>,
    pub uncovered: Vec<String>,
    pub scanned: Vec<String>,
    pub average_latency: Option<f64>,
}

impl SmartSelection {
    pub fn covered_count(&self) -> usize {
        self.base_covered.len()
            + self
                .rules
                .iter()
                .map(|rule| rule.domains.len())
                .sum::<usize>()
    }

    pub fn all_domains_count(&self) -> usize {
        self.covered_count() + self.uncovered.len()
    }

    /// `SmartSelection.to_routing_rules`: the persisted `routing_rules` shape.
    pub fn to_routing_rules(&self) -> Vec<Value> {
        self.rules
            .iter()
            .enumerate()
            .map(|(index, rule)| {
                json!({
                    "id": format!("smart-{}", index + 1),
                    "enabled": true,
                    "hostlist": rule.domains,
                    "strategy_id": rule.strategy_id,
                    "sections": [],
                })
            })
            .collect()
    }
}

/// True when the label matches `^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$`.
fn is_valid_label(label: &str) -> bool {
    let bytes = label.as_bytes();
    if bytes.is_empty() || bytes.len() > 63 {
        return false;
    }
    let alnum = |byte: u8| byte.is_ascii_lowercase() || byte.is_ascii_digit();
    if !alnum(bytes[0]) || !alnum(bytes[bytes.len() - 1]) {
        return false;
    }
    bytes.iter().all(|byte| alnum(*byte) || *byte == b'-')
}

/// `^\d{1,3}(?:\.\d{1,3}){3}$`
fn is_ipv4_like(host: &str) -> bool {
    let parts: Vec<&str> = host.split('.').collect();
    parts.len() == 4
        && parts.iter().all(|part| {
            !part.is_empty() && part.len() <= 3 && part.bytes().all(|byte| byte.is_ascii_digit())
        })
}

/// Strip scheme, path, query, userinfo, port and trailing dot.
fn split_host(value: &str) -> String {
    let mut host = value.trim().to_ascii_lowercase();
    if host.is_empty() {
        return String::new();
    }
    if host.contains("://") || host.starts_with("//") {
        let candidate = if host.contains("://") {
            host.clone()
        } else {
            format!("//{host}")
        };
        host = url_hostname(&candidate).unwrap_or_default();
    } else {
        for separator in ['/', '?', '#'] {
            if let Some(index) = host.find(separator) {
                host.truncate(index);
            }
        }
        if let Some(index) = host.rfind('@') {
            host = host[index + 1..].to_string();
        }
        if host.starts_with('[') {
            return match host.find(']') {
                Some(end) => host[..=end].to_string(),
                None => host,
            };
        }
        if host.matches(':').count() == 1 {
            let (name, port) = host.split_once(':').unwrap_or((&host, ""));
            if port.is_empty() || port.bytes().all(|byte| byte.is_ascii_digit()) {
                host = name.to_string();
            }
        }
        host = host.trim().to_string();
    }
    host.trim_end_matches('.').to_string()
}

/// Minimal `urlsplit(...).hostname` for the shapes this module accepts.
fn url_hostname(url: &str) -> Option<String> {
    let (_, rest) = url.split_once("://")?;
    let authority = rest
        .split(['/', '?', '#'])
        .next()
        .unwrap_or_default()
        .rsplit('@')
        .next()
        .unwrap_or_default();
    if authority.is_empty() {
        return None;
    }
    if let Some(stripped) = authority.strip_prefix('[') {
        let end = stripped.find(']')?;
        return Some(stripped[..end].to_string());
    }
    Some(
        authority
            .split(':')
            .next()
            .unwrap_or_default()
            .to_ascii_lowercase(),
    )
}

fn idna_to_ascii(host: &str) -> Option<String> {
    idna::domain_to_ascii(host)
        .ok()
        .map(|value| value.to_ascii_lowercase())
}

/// Lowercase registrable-looking host name, or `""` when not routable.
///
/// Accepts URLs, `host:port`, trailing dots, uppercase and punycode (`xn--`)
/// labels. Returns `""` for empty input, IP literals (v4/v6), underscore labels
/// and anything that is not a syntactically valid DNS name.
pub fn normalize_domain(value: &str) -> String {
    let mut host = split_host(value);
    if host.is_empty() {
        return String::new();
    }
    if host.starts_with('[') && host.ends_with(']') {
        return String::new();
    }
    if !host.is_ascii() {
        match idna_to_ascii(&host) {
            Some(encoded) => host = encoded,
            None => return String::new(),
        }
    }
    if is_ipv4_like(&host) {
        return String::new();
    }
    if host.len() > MAX_DOMAIN_LENGTH || !host.contains('.') {
        return String::new();
    }
    let labels: Vec<&str> = host.split('.').collect();
    if labels.iter().any(|label| !is_valid_label(label)) {
        return String::new();
    }
    if labels
        .last()
        .is_some_and(|label| label.bytes().all(|byte| byte.is_ascii_digit()))
    {
        return String::new();
    }
    host
}

pub fn is_routable_domain(value: &str) -> bool {
    !normalize_domain(value).is_empty()
}

/// Canonical service domains that smart routing must be able to route
/// explicitly. Subdomains collapse to the service domain: a rule with
/// `--hostlist-domains=googlevideo.com` covers `redirector.` and all
/// `rrN---sn-*.googlevideo.com`, whereas an exact host rule does not.
const ROUTING_CANONICAL_DOMAINS: [(&str, &str); 4] = [
    ("googlevideo.com", "googlevideo.com"),
    ("youtube.com", "youtube.com"),
    ("discord.media", "discord.media"),
    ("discord.com", "discord.com"),
];

/// `routing_domain`: domain to store in a routing rule (canonical for services).
pub fn routing_domain(value: &str) -> String {
    let domain = normalize_domain(value);
    if domain.is_empty() {
        return domain;
    }
    for (suffix, canonical) in ROUTING_CANONICAL_DOMAINS {
        if domain == suffix || domain.ends_with(&format!(".{suffix}")) {
            return canonical.to_string();
        }
    }
    domain
}

/// Rank of a working scan: `ok` (0) beats `degraded` (1); anything else is not
/// usable. A degraded strategy started and covered some domains, but lost
/// Windows-only arguments when translated for the engine, so it is only a
/// fallback and never beats a clean strategy.
fn status_rank(status: &str) -> Option<u8> {
    match status {
        "ok" => Some(0),
        "degraded" => Some(1),
        _ => None,
    }
}

/// Python `_valid_latency`: bool, non-number, NaN, infinity and negatives are
/// ignored.
fn valid_latency(value: Option<&Value>) -> Option<f64> {
    match value {
        None | Some(Value::Null) => None,
        Some(Value::Bool(_)) => None,
        Some(Value::Number(number)) => {
            let number = number.as_f64()?;
            if number.is_nan() || number.is_infinite() || number < 0.0 {
                None
            } else {
                Some(number)
            }
        }
        Some(_) => None,
    }
}

/// Mean latency over domains that have a usable entry; `None` if none do.
fn average<'a, I>(domains: I, latencies: &Map<String, Value>) -> Option<f64>
where
    I: IntoIterator<Item = &'a String>,
{
    let mut sum = 0.0;
    let mut count = 0usize;
    for domain in domains {
        if let Some(latency) = valid_latency(latencies.get(domain)) {
            sum += latency;
            count += 1;
        }
    }
    if count == 0 {
        None
    } else {
        Some(sum / count as f64)
    }
}

/// `_latency_key`: unmeasured sorts after measured.
fn latency_key(value: Option<f64>) -> (u8, f64) {
    match value {
        None => (1, 0.0),
        Some(latency) => (0, latency),
    }
}

fn compare_f64(left: f64, right: f64) -> Ordering {
    left.partial_cmp(&right).unwrap_or(Ordering::Equal)
}

/// Stability proxy from already-measured latencies: spread across targets.
/// Lower variance is more stable; unmeasured candidates sort after measured.
fn stability_key(
    domains: &[String],
    latencies: &Map<String, Value>,
) -> (u8, f64) {
    let values: Vec<f64> = domains
        .iter()
        .filter_map(|domain| valid_latency(latencies.get(domain)))
        .collect();
    if values.is_empty() {
        return (1, 0.0);
    }
    let mean = values.iter().sum::<f64>() / values.len() as f64;
    let variance = values
        .iter()
        .map(|value| {
            let delta = value - mean;
            delta * delta
        })
        .sum::<f64>()
        / values.len() as f64;
    (0, variance)
}

fn compare_candidates(
    left: &(u8, usize, (u8, f64), (u8, f64), i64, String),
    right: &(u8, usize, (u8, f64), (u8, f64), i64, String),
) -> Ordering {
    // Clean strategies first, then coverage desc, then latency/order/id.
    left.0
        .cmp(&right.0)
        .then_with(|| right.1.cmp(&left.1))
        .then_with(|| left.2.0.cmp(&right.2.0))
        .then_with(|| compare_f64(left.2.1, right.2.1))
        .then_with(|| left.3.0.cmp(&right.3.0))
        .then_with(|| compare_f64(left.3.1, right.3.1))
        .then_with(|| left.4.cmp(&right.4))
        .then_with(|| left.5.cmp(&right.5))
}

/// Deduplicate the normalized domains, preserving input order.
fn dedupe_domains(values: &[String]) -> Vec<String> {
    let mut ordered = Vec::new();
    let mut seen = HashSet::new();
    for raw in values {
        let domain = normalize_domain(raw);
        if domain.is_empty() || !seen.insert(domain.clone()) {
            continue;
        }
        ordered.push(domain);
    }
    ordered
}

/// First scan per strategy id wins; covered sets get normalized.
fn normalize_scans(scans: &[StrategyScan]) -> Vec<StrategyScan> {
    let mut result = Vec::new();
    let mut seen = HashSet::new();
    for scan in scans {
        if !seen.insert(scan.strategy_id.clone()) {
            continue;
        }
        let mut covered = Vec::new();
        let mut covered_seen = HashSet::new();
        for item in &scan.covered {
            let domain = normalize_domain(item);
            if !domain.is_empty() && covered_seen.insert(domain.clone()) {
                covered.push(domain);
            }
        }
        result.push(StrategyScan {
            strategy_id: scan.strategy_id.clone(),
            order: scan.order,
            covered,
            latencies: scan.latencies.clone(),
            status: scan.status.clone(),
            error: scan.error.clone(),
        });
    }
    result
}

/// Pick the base strategy and cover the rest with greedy routing rules.
pub fn select_smart(
    scans: &[StrategyScan],
    all_domains: &[String],
    cancelled: bool,
) -> SmartSelection {
    let domains = dedupe_domains(all_domains);
    let domain_set: HashSet<&String> = domains.iter().collect();
    let normalized = normalize_scans(scans);
    let scanned: Vec<String> = normalized
        .iter()
        .map(|scan| scan.strategy_id.clone())
        .collect();

    // `(scan, hit)` pairs whose status is `ok` or `degraded` and that cover at
    // least one requested domain.
    let mut working: Vec<(&StrategyScan, Vec<String>)> = Vec::new();
    for scan in &normalized {
        if status_rank(&scan.status).is_none() {
            continue;
        }
        let hit: Vec<String> = scan
            .covered
            .iter()
            .filter(|domain| domain_set.contains(domain))
            .cloned()
            .collect();
        if !hit.is_empty() {
            working.push((scan, hit));
        }
    }

    let mut base: Option<(&StrategyScan, &Vec<String>)> = None;
    for entry in &working {
        match base {
            None => base = Some((entry.0, &entry.1)),
            Some((current_scan, current_hit)) => {
                let candidate = (
                    status_rank(&entry.0.status).unwrap_or(u8::MAX),
                    entry.1.len(),
                    stability_key(&entry.1, &entry.0.latencies),
                    latency_key(average(&entry.1, &entry.0.latencies)),
                    entry.0.order,
                    entry.0.strategy_id.clone(),
                );
                let incumbent = (
                    status_rank(&current_scan.status).unwrap_or(u8::MAX),
                    current_hit.len(),
                    stability_key(current_hit, &current_scan.latencies),
                    latency_key(average(current_hit, &current_scan.latencies)),
                    current_scan.order,
                    current_scan.strategy_id.clone(),
                );
                if compare_candidates(&candidate, &incumbent) == Ordering::Less {
                    base = Some((entry.0, &entry.1));
                }
            }
        }
    }

    let base_hit: HashSet<String> = base
        .map(|(_, hit)| hit.iter().cloned().collect())
        .unwrap_or_default();
    let base_covered: Vec<String> = domains
        .iter()
        .filter(|domain| base_hit.contains(*domain))
        .cloned()
        .collect();
    let base_average = base.and_then(|(scan, _)| average(&base_covered, &scan.latencies));

    let mut remaining: HashSet<String> = domains
        .iter()
        .filter(|domain| !base_hit.contains(*domain))
        .cloned()
        .collect();
    let base_id = base.map(|(scan, _)| scan.strategy_id.clone());
    let mut pool: Vec<(&StrategyScan, &Vec<String>)> = working
        .iter()
        .filter(|(scan, _)| Some(scan.strategy_id.clone()) != base_id)
        .map(|(scan, hit)| (*scan, hit))
        .collect();

    let mut rules: Vec<SmartRoute> = Vec::new();
    while !remaining.is_empty() {
        let mut chosen: Option<(&StrategyScan, Vec<String>)> = None;
        let mut chosen_key: Option<(u8, usize, (u8, f64), (u8, f64), i64, String)> = None;
        for (scan, hit) in &pool {
            let contributed: Vec<String> = hit
                .iter()
                .filter(|domain| remaining.contains(*domain))
                .cloned()
                .collect();
            if contributed.is_empty() {
                continue;
            }
            let key = (
                status_rank(&scan.status).unwrap_or(u8::MAX),
                contributed.len(),
                stability_key(&contributed, &scan.latencies),
                latency_key(average(&contributed, &scan.latencies)),
                scan.order,
                scan.strategy_id.clone(),
            );
            if chosen_key
                .as_ref()
                .is_none_or(|current| compare_candidates(&key, current) == Ordering::Less)
            {
                chosen_key = Some(key);
                chosen = Some((scan, contributed));
            }
        }
        let Some((scan, contributed)) = chosen else {
            break;
        };
        let assigned: Vec<String> = domains
            .iter()
            .filter(|domain| contributed.contains(*domain))
            .cloned()
            .collect();
        rules.push(SmartRoute {
            strategy_id: scan.strategy_id.clone(),
            average_latency: average(&assigned, &scan.latencies),
            domains: assigned,
        });
        for domain in &contributed {
            remaining.remove(domain);
        }
        pool.retain(|(candidate, _)| candidate.strategy_id != scan.strategy_id);
    }

    let uncovered: Vec<String> = domains
        .iter()
        .filter(|domain| remaining.contains(*domain))
        .cloned()
        .collect();

    let status = if cancelled {
        "cancelled"
    } else if base_id.is_none() {
        "no_working_strategy"
    } else {
        "ok"
    };

    SmartSelection {
        status: status.to_string(),
        cancelled,
        base_strategy_id: base_id,
        base_covered,
        rules,
        uncovered,
        scanned,
        average_latency: base_average,
    }
}

/// Parse the JSON payload sent by the Python facade.
///
/// Accepted shapes:
/// * scans: `[{"strategy_id": "...", "order": 0, "covered": [...],
///   "latencies": {...}, "status": "ok", "error": ""}]`
/// * domains: `["a.example", ...]`
pub fn select_smart_json(scans_json: &str, domains_json: &str, cancelled: bool) -> Result<String> {
    let scans_value: Value = serde_json::from_str(scans_json.trim_start_matches('\u{feff}'))
        .map_err(|error| CoreError::InvalidInput(format!("invalid scans JSON: {error}")))?;
    let domains_value: Value = serde_json::from_str(domains_json.trim_start_matches('\u{feff}'))
        .map_err(|error| CoreError::InvalidInput(format!("invalid domains JSON: {error}")))?;

    let scans_array = scans_value.as_array().cloned().unwrap_or_default();
    let mut scans = Vec::with_capacity(scans_array.len());
    for (index, item) in scans_array.iter().enumerate() {
        let object = item.as_object().cloned().unwrap_or_default();
        let strategy_id = object
            .get("strategy_id")
            .map(python_str)
            .unwrap_or_default();
        let order = object
            .get("order")
            .and_then(python_int)
            .unwrap_or(index as i64);
        let covered = object
            .get("covered")
            .and_then(Value::as_array)
            .map(|items| items.iter().map(python_str).collect())
            .unwrap_or_default();
        let latencies = object
            .get("latencies")
            .and_then(Value::as_object)
            .cloned()
            .unwrap_or_default();
        let status = object
            .get("status")
            .map(python_str)
            .unwrap_or_else(|| "ok".to_string());
        let error = object.get("error").map(python_str).unwrap_or_default();
        scans.push(StrategyScan {
            strategy_id,
            order,
            covered,
            latencies,
            status,
            error,
        });
    }

    let domains: Vec<String> = match domains_value {
        Value::Array(items) => items.iter().map(python_str).collect(),
        Value::Null => Vec::new(),
        other => vec![python_str(&other)],
    };

    let selection = select_smart(&scans, &domains, cancelled);
    let payload = json!({
        "status": selection.status,
        "cancelled": selection.cancelled,
        "base_strategy_id": selection.base_strategy_id,
        "base_covered": selection.base_covered,
        "rules": selection.rules,
        "uncovered": selection.uncovered,
        "scanned": selection.scanned,
        "average_latency": selection.average_latency,
        "covered_count": selection.covered_count(),
        "all_domains_count": selection.all_domains_count(),
        "routing_rules": selection.to_routing_rules(),
    });
    serde_json::to_string(&payload)
        .map_err(|error| CoreError::InvalidInput(format!("cannot serialize selection: {error}")))
}

/// Python `int(value)` for the `order` field: numbers and numeric strings.
fn python_int(value: &Value) -> Option<i64> {
    match value {
        Value::Number(number) => number.as_i64().or_else(|| {
            number
                .as_f64()
                .filter(|value| value.fract() == 0.0)
                .map(|value| value as i64)
        }),
        Value::String(text) => text.trim().parse::<i64>().ok(),
        Value::Bool(flag) => Some(i64::from(*flag)),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn scan(
        strategy_id: &str,
        order: i64,
        covered: &[&str],
        latencies: &[(&str, f64)],
    ) -> StrategyScan {
        StrategyScan {
            strategy_id: strategy_id.to_string(),
            order,
            covered: covered.iter().map(|value| value.to_string()).collect(),
            latencies: latencies
                .iter()
                .map(|(key, value)| (key.to_string(), json!(value)))
                .collect(),
            status: "ok".to_string(),
            error: String::new(),
        }
    }

    fn domains(values: &[&str]) -> Vec<String> {
        values.iter().map(|value| value.to_string()).collect()
    }

    const ALL: [&str; 4] = ["a.example", "b.example", "c.example", "d.example"];

    #[test]
    fn normalizes_urls_ports_and_case() {
        assert_eq!(
            normalize_domain("https://Example.COM/watch?v=1"),
            "example.com"
        );
        assert_eq!(normalize_domain("example.com:8443"), "example.com");
        assert_eq!(
            normalize_domain("http://cdn.example.org:443/path"),
            "cdn.example.org"
        );
        assert_eq!(normalize_domain("example.com."), "example.com");
        assert_eq!(normalize_domain("  Googlevideo.COM "), "googlevideo.com");
    }

    #[test]
    fn rejects_ip_literals_and_garbage() {
        for value in [
            "192.168.1.1",
            "10.0.0.1:443",
            "2001:db8::1",
            "[2001:db8::1]",
            "[2001:db8::1]:443",
            "http://[2001:db8::1]/",
            "",
            "   ",
            "localhost",
            "bad domain",
            "-leading.example",
            "double..dots",
            "example.c0m-",
            "_dmarc.example.com",
        ] {
            assert_eq!(normalize_domain(value), "", "value: {value}");
        }
    }

    #[test]
    fn accepts_punycode() {
        assert_eq!(normalize_domain("xn--80ak6aa92e.com"), "xn--80ak6aa92e.com");
        assert_eq!(normalize_domain("XN--P1AI.XN--P1ACF"), "xn--p1ai.xn--p1acf");
    }

    #[test]
    fn base_is_the_scan_with_max_coverage() {
        let result = select_smart(
            &[
                scan("small", 0, &["a.example"], &[]),
                scan("big", 1, &["a.example", "b.example", "c.example"], &[]),
            ],
            &domains(&ALL),
            false,
        );
        assert_eq!(result.base_strategy_id.as_deref(), Some("big"));
        assert_eq!(
            result.base_covered,
            vec!["a.example", "b.example", "c.example"]
        );
    }

    #[test]
    fn domains_outside_the_request_do_not_count() {
        let result = select_smart(
            &[
                scan("wide", 0, &["a.example", "x.example", "y.example"], &[]),
                scan("tight", 1, &["a.example", "b.example"], &[]),
            ],
            &domains(&["a.example", "b.example"]),
            false,
        );
        assert_eq!(result.base_strategy_id.as_deref(), Some("tight"));
    }

    #[test]
    fn stable_candidate_beats_unstable_with_same_average_latency() {
        let result = select_smart(
            &[
                scan(
                    "unstable",
                    0,
                    &["a.example", "b.example"],
                    &[("a.example", 10.0), ("b.example", 190.0)],
                ),
                scan(
                    "stable",
                    1,
                    &["a.example", "b.example"],
                    &[("a.example", 100.0), ("b.example", 100.0)],
                ),
            ],
            &domains(&ALL),
            false,
        );
        assert_eq!(result.base_strategy_id.as_deref(), Some("stable"));
    }

    #[test]
    fn ties_use_latency_then_order_then_id() {
        let slow_fast = select_smart(
            &[
                scan(
                    "slow",
                    0,
                    &["a.example", "b.example"],
                    &[("a.example", 300.0), ("b.example", 300.0)],
                ),
                scan(
                    "fast",
                    1,
                    &["a.example", "b.example"],
                    &[("a.example", 100.0), ("b.example", 100.0)],
                ),
            ],
            &domains(&ALL),
            false,
        );
        assert_eq!(slow_fast.base_strategy_id.as_deref(), Some("fast"));
        assert_eq!(slow_fast.average_latency, Some(100.0));

        let by_order = select_smart(
            &[
                scan("second", 1, &["a.example", "b.example"], &[]),
                scan("first", 0, &["a.example", "b.example"], &[]),
            ],
            &domains(&ALL),
            false,
        );
        assert_eq!(by_order.base_strategy_id.as_deref(), Some("first"));

        let by_id = select_smart(
            &[
                scan("zebra", 0, &["a.example"], &[]),
                scan("alpha", 0, &["a.example"], &[]),
            ],
            &domains(&ALL),
            false,
        );
        assert_eq!(by_id.base_strategy_id.as_deref(), Some("alpha"));
    }

    #[test]
    fn partial_latencies_and_invalid_values_are_ignored() {
        let partial = select_smart(
            &[
                scan(
                    "partial",
                    0,
                    &["a.example", "b.example"],
                    &[("a.example", 10.0)],
                ),
                scan(
                    "full",
                    1,
                    &["a.example", "b.example"],
                    &[("a.example", 40.0), ("b.example", 40.0)],
                ),
            ],
            &domains(&ALL),
            false,
        );
        assert_eq!(partial.base_strategy_id.as_deref(), Some("partial"));
        assert_eq!(partial.average_latency, Some(10.0));

        let noisy = select_smart(
            &[
                scan(
                    "noisy",
                    0,
                    &["a.example", "b.example"],
                    &[("a.example", f64::NAN), ("b.example", -5.0)],
                ),
                scan(
                    "clean",
                    1,
                    &["a.example", "b.example"],
                    &[("a.example", 20.0), ("b.example", 20.0)],
                ),
            ],
            &domains(&ALL),
            false,
        );
        assert_eq!(noisy.base_strategy_id.as_deref(), Some("clean"));
    }

    #[test]
    fn error_scans_are_not_a_base() {
        let mut broken = scan("broken", 0, &["a.example", "b.example", "c.example"], &[]);
        broken.status = "error".to_string();
        let result = select_smart(
            &[broken, scan("alive", 1, &["a.example"], &[])],
            &domains(&ALL),
            false,
        );
        assert_eq!(result.base_strategy_id.as_deref(), Some("alive"));
        assert!(!result.rules.iter().any(|rule| rule.strategy_id == "broken"));
    }

    #[test]
    fn greedy_cover_assigns_only_missing_domains() {
        let result = select_smart(
            &[
                scan("base", 0, &["a.example", "b.example"], &[]),
                scan("partial", 1, &["a.example", "c.example"], &[]),
                scan("wide", 2, &["c.example", "d.example"], &[]),
            ],
            &domains(&ALL),
            false,
        );
        assert_eq!(result.base_strategy_id.as_deref(), Some("base"));
        assert_eq!(result.rules.len(), 1);
        assert_eq!(result.rules[0].strategy_id, "wide");
        assert_eq!(result.rules[0].domains, vec!["c.example", "d.example"]);
    }

    #[test]
    fn multiple_rules_follow_greedy_order() {
        let result = select_smart(
            &[
                scan("base", 0, &["a.example", "b.example"], &[]),
                scan("two", 1, &["a.example", "c.example"], &[]),
                scan("one", 2, &["d.example"], &[]),
            ],
            &domains(&ALL),
            false,
        );
        assert_eq!(
            result
                .rules
                .iter()
                .map(|rule| rule.strategy_id.as_str())
                .collect::<Vec<_>>(),
            vec!["two", "one"]
        );
        assert_eq!(result.covered_count(), 4);
        assert!(result.uncovered.is_empty());
    }

    #[test]
    fn rule_ties_use_marginal_latency_then_order() {
        let result = select_smart(
            &[
                scan("base", 0, &["a.example", "b.example", "c.example"], &[]),
                scan(
                    "slow",
                    1,
                    &["c.example", "d.example"],
                    &[("d.example", 90.0)],
                ),
                scan(
                    "fast",
                    2,
                    &["c.example", "e.example"],
                    &[("e.example", 10.0)],
                ),
            ],
            &domains(&[
                "a.example",
                "b.example",
                "c.example",
                "d.example",
                "e.example",
            ]),
            false,
        );
        assert_eq!(
            result
                .rules
                .iter()
                .map(|rule| rule.strategy_id.as_str())
                .collect::<Vec<_>>(),
            vec!["fast", "slow"]
        );
        assert_eq!(result.rules[0].average_latency, Some(10.0));
        assert_eq!(result.rules[1].average_latency, Some(90.0));
    }

    #[test]
    fn uncovered_domains_are_reported() {
        let result = select_smart(
            &[
                scan("base", 0, &["a.example"], &[]),
                scan("other", 1, &["b.example"], &[]),
            ],
            &domains(&ALL),
            false,
        );
        assert_eq!(result.status, "ok");
        assert_eq!(result.uncovered, vec!["c.example", "d.example"]);
        assert_eq!(result.base_covered, vec!["a.example"]);
        assert_eq!(result.covered_count(), 2);
        assert_eq!(result.all_domains_count(), 4);
    }

    #[test]
    fn statuses_match_python() {
        let full = select_smart(&[scan("base", 0, &ALL, &[])], &domains(&ALL), false);
        assert_eq!(full.status, "ok");
        assert!(full.rules.is_empty());
        assert_eq!(full.to_routing_rules().len(), 0);

        let mut broken = scan("broken", 0, &["a.example"], &[]);
        broken.status = "error".to_string();
        let none = select_smart(&[broken, scan("empty", 1, &[], &[])], &domains(&ALL), false);
        assert_eq!(none.status, "no_working_strategy");
        assert_eq!(none.base_strategy_id, None);
        assert_eq!(none.uncovered, ALL.to_vec());

        let cancelled = select_smart(
            &[
                scan("base", 0, &["a.example", "b.example"], &[]),
                scan("other", 1, &["c.example"], &[]),
            ],
            &domains(&ALL),
            true,
        );
        assert_eq!(cancelled.status, "cancelled");
        assert!(cancelled.cancelled);
        assert_eq!(cancelled.uncovered, vec!["d.example"]);

        let empty = select_smart(&[], &[], false);
        assert_eq!(empty.status, "no_working_strategy");
        assert_eq!(empty.all_domains_count(), 0);
    }

    #[test]
    fn duplicate_ids_keep_the_first_and_domains_are_deduped() {
        let duplicate = select_smart(
            &[
                scan("same", 0, &["a.example"], &[]),
                scan("same", 1, &["a.example", "b.example", "c.example"], &[]),
            ],
            &domains(&ALL),
            false,
        );
        assert_eq!(duplicate.scanned, vec!["same"]);
        assert_eq!(duplicate.base_covered, vec!["a.example"]);
        assert_eq!(
            duplicate.uncovered,
            vec!["b.example", "c.example", "d.example"]
        );

        let deduped = select_smart(
            &[scan(
                "base",
                0,
                &["https://B.example/", "b.example", "c.example."],
                &[],
            )],
            &domains(&[
                "A.example",
                "b.example",
                "https://A.example/",
                "",
                "9.9.9.9",
                "C.example.",
            ]),
            false,
        );
        assert_eq!(deduped.base_covered, vec!["b.example", "c.example"]);
        assert_eq!(deduped.uncovered, vec!["a.example"]);
        assert_eq!(deduped.all_domains_count(), 3);
    }

    #[test]
    fn routing_rule_mappings_have_the_settings_shape() {
        let result = select_smart(
            &[
                scan("base", 0, &["a.example", "b.example"], &[]),
                scan("two", 1, &["a.example", "c.example"], &[]),
                scan("last", 2, &["d.example"], &[]),
            ],
            &domains(&ALL),
            false,
        );
        let rules = result.to_routing_rules();
        assert_eq!(
            rules[0],
            json!({
                "id": "smart-1",
                "enabled": true,
                "hostlist": ["c.example"],
                "strategy_id": "two",
                "sections": [],
            })
        );
        assert_eq!(rules[1]["id"], "smart-2");
        assert_eq!(rules[1]["strategy_id"], "last");
    }

    #[test]
    fn json_facade_accepts_the_python_payload() {
        let scans = json!([
            {"strategy_id": "base", "order": 0, "covered": ["a.example", "b.example"],
             "latencies": {"a.example": 20.0}, "status": "ok", "error": ""},
            {"strategy_id": "rest", "order": 1, "covered": ["c.example", "d.example"],
             "latencies": {}, "status": "ok", "error": ""}
        ]);
        let output = select_smart_json(&scans.to_string(), &json!(ALL).to_string(), false)
            .expect("selection");
        let value: Value = serde_json::from_str(&output).unwrap();
        assert_eq!(value["status"], "ok");
        assert_eq!(value["base_strategy_id"], "base");
        assert_eq!(value["rules"][0]["strategy_id"], "rest");
        assert_eq!(value["covered_count"], 4);
        assert_eq!(
            value["routing_rules"][0]["hostlist"],
            json!(["c.example", "d.example"])
        );
    }

    #[test]
    fn routing_domain_collapses_service_subdomains() {
        assert_eq!(routing_domain("www.youtube.com"), "youtube.com");
        assert_eq!(routing_domain("redirector.googlevideo.com"), "googlevideo.com");
        assert_eq!(routing_domain("updates.discord.com"), "discord.com");
        assert_eq!(routing_domain("gateway.discord.media"), "discord.media");
        assert_eq!(routing_domain("www.ovhcloud.com"), "www.ovhcloud.com");
        assert_eq!(routing_domain("1.1.1.1"), "");
    }

    #[test]
    fn clean_strategy_beats_degraded_even_with_less_coverage() {
        let mut degraded = scan("degraded", 0, &["a.example", "b.example"], &[]);
        degraded.status = "degraded".to_string();
        let result = select_smart(
            &[degraded, scan("clean", 1, &["a.example"], &[])],
            &domains(&["a.example", "b.example"]),
            false,
        );
        assert_eq!(result.base_strategy_id.as_deref(), Some("clean"));
        assert_eq!(result.rules.len(), 1);
        assert_eq!(result.rules[0].strategy_id, "degraded");
        assert_eq!(result.rules[0].domains, vec!["b.example"]);
    }

    #[test]
    fn large_matrix_selection_is_repeatable() {
        let domains: Vec<String> = (0..512).map(|i| format!("d{i}.example")).collect();
        let scans: Vec<StrategyScan> = (0..64)
            .map(|s| {
                let covered: Vec<String> = (0..64)
                    .map(|j| domains[(s * 7 + j) % domains.len()].clone())
                    .collect();
                let latencies = covered
                    .iter()
                    .enumerate()
                    .map(|(j, domain)| (domain.clone(), json!(10.0 + j as f64)))
                    .collect();
                StrategyScan {
                    strategy_id: format!("s{s}"),
                    order: s as i64,
                    covered,
                    latencies,
                    status: "ok".into(),
                    error: String::new(),
                }
            })
            .collect();
        let first = select_smart(&scans, &domains, false);
        let second = select_smart(&scans, &domains, false);
        assert_eq!(first, second);
        assert_eq!(first.status, "ok");
        assert!(!first.base_covered.is_empty());
        assert!(first.covered_count() <= domains.len());
    }
}
