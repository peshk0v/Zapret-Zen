//! Auto-tuning of the Telegram WS bridge, ported from `tg_proxy_tuner.py`.
//!
//! Two halves, both pure:
//!
//! * *parsing and ordering* — decode masked CF domain names, de-duplicate the
//!   configured domain list, rank reachable bridges and direct DC connections
//!   by latency, and parse the `dc_ip` setting into DC ids and IPs;
//! * *deciding* — `decide_tuning` turns the ranked probe results into the two
//!   settings changes and the summary string the UI shows.
//!
//! Socket work (`probe_ws_upgrade` / `probe_tcp_connect`) is expressed as an
//! injected probe returning an optional latency in milliseconds, so tests stay
//! offline and the crate stays free of OS calls.

use std::collections::BTreeSet;

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

/// Default Telegram DC IPs (`DEFAULT_TG_DC_IPS`).
pub const DEFAULT_TG_DC_IPS: [&str; 1] = ["149.154.167.220"];
/// DC ids used when the setting does not name any (`_DEFAULT_DC_IDS`).
pub const DEFAULT_DC_IDS: [u32; 2] = [2, 4];
/// Minimum fresh domains before they replace the local list (`_MIN_FRESH_DOMAINS`).
pub const MIN_FRESH_DOMAINS: usize = 3;
/// Bridge domains kept in the manual list (`bridge_results[:3]`).
pub const BRIDGE_LIMIT: usize = 3;
/// Relative path of the CF domains file inside the runtime (`CF_DOMAINS_FILE_REL`).
pub const CF_DOMAINS_FILE_REL: [&str; 3] = ["tg-ws-proxy", ".github", "cfproxy-domains.txt"];

/// A ranked direct TCP connection to a Telegram DC.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DirectResult {
    pub ip: String,
    pub latency: Option<f64>,
}

/// A ranked WS bridge probe result.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BridgeResult {
    pub domain: String,
    pub latency: Option<f64>,
}

/// `decode_domain`: undo the per-letter shift used by `cfproxy-domains.txt`.
///
/// The Python reference lower-cases the name first, so every letter is
/// lowercase and the shift is `(ch - 'a' - letters) % 26` back onto `'a'`.
pub fn decode_domain(value: &str) -> String {
    let name = value.trim().to_ascii_lowercase();
    if !name.ends_with(".com") {
        return name;
    }
    let prefix = &name[..name.len() - 4];
    let letters = prefix.chars().filter(|ch| ch.is_ascii_alphabetic()).count() as u32;
    let decoded: String = prefix
        .chars()
        .map(|ch| {
            if ch.is_ascii_lowercase() {
                let zero_based = ch as u32 - 'a' as u32;
                let shifted = (zero_based + 26 - (letters % 26)) % 26;
                char::from(b'a' + shifted as u8)
            } else {
                ch
            }
        })
        .collect();
    format!("{decoded}.com")
}

/// `_split_domain_text`: split on whitespace, `,` and `;`, lower-case, dedupe.
pub fn split_domain_text(value: &str) -> Vec<String> {
    let mut items = Vec::new();
    for raw in value.replace(['\n', ',', ';'], " ").split_whitespace() {
        let item = raw.trim().to_ascii_lowercase();
        if !item.is_empty() && !items.contains(&item) {
            items.push(item);
        }
    }
    items
}

/// `collect_bridge_domains`: fresh domains first (only when enough), then the
/// file under `runtime_dir`, then the configured list; order preserved.
pub fn collect_bridge_domains(
    fresh: &[String],
    file_lines: &[String],
    configured: &str,
) -> Vec<String> {
    let mut domains: Vec<String> = Vec::new();
    if fresh.len() >= MIN_FRESH_DOMAINS {
        for item in fresh {
            if !item.is_empty() && !domains.contains(item) {
                domains.push(item.clone());
            }
        }
    }
    for raw in file_lines {
        let name = decode_domain(raw.trim());
        if !name.is_empty() && !domains.contains(&name) {
            domains.push(name);
        }
    }
    for item in split_domain_text(configured) {
        if !item.is_empty() && !domains.contains(&item) {
            domains.push(item);
        }
    }
    domains
}

/// `parse_dc_ips`: the part after the first `:`, de-duplicated, else defaults.
pub fn parse_dc_ips(dc_ip_setting: &str) -> Vec<String> {
    let mut ips: Vec<String> = Vec::new();
    for raw in dc_ip_setting.split('\n') {
        let part = raw
            .split_once(':')
            .map(|(_, rest)| rest)
            .unwrap_or(raw)
            .trim()
            .to_string();
        if !part.is_empty() && !ips.contains(&part) {
            ips.push(part);
        }
    }
    if ips.is_empty() {
        DEFAULT_TG_DC_IPS.iter().map(|ip| ip.to_string()).collect()
    } else {
        ips
    }
}

/// `parse_dc_ids`: the part before the first `:` parsed as a positive int.
pub fn parse_dc_ids(dc_ip_setting: &str) -> Vec<u32> {
    let mut ids: Vec<u32> = Vec::new();
    for raw in dc_ip_setting.split('\n') {
        let head = raw
            .split_once(':')
            .map(|(head, _)| head)
            .unwrap_or(raw)
            .trim();
        let Ok(dc_id) = head.parse::<u32>() else {
            continue;
        };
        if dc_id != 0 && !ids.contains(&dc_id) {
            ids.push(dc_id);
        }
    }
    if ids.is_empty() {
        DEFAULT_DC_IDS.to_vec()
    } else {
        ids
    }
}

/// `probe_bridges` ordering: keep reachable bridges, sort ascending by latency.
/// When the Python side ties, `as_completed` order decides; the stable sort
/// keeps the input order for equal latencies.
pub fn rank_bridges(results: &[BridgeResult]) -> Vec<BridgeResult> {
    let mut reachable: Vec<BridgeResult> = results
        .iter()
        .filter(|item| item.latency.is_some())
        .cloned()
        .collect();
    reachable.sort_by(|left, right| {
        left.latency
            .unwrap_or(f64::MAX)
            .partial_cmp(&right.latency.unwrap_or(f64::MAX))
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    reachable
}

/// `probe_direct` ordering: same rule as bridges, on IPs.
pub fn rank_direct(results: &[DirectResult]) -> Vec<DirectResult> {
    let mut reachable: Vec<DirectResult> = results
        .iter()
        .filter(|item| item.latency.is_some())
        .cloned()
        .collect();
    reachable.sort_by(|left, right| {
        left.latency
            .unwrap_or(f64::MAX)
            .partial_cmp(&right.latency.unwrap_or(f64::MAX))
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    reachable
}

/// The tuner verdict (`decide_tuning`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TuningDecision {
    pub changes: Value,
    pub summary: String,
    pub mode: String,
}

/// Python float formatting for the latency values embedded in summaries.
///
/// Latencies arrive from `round(..., 1)`, so they are either whole numbers
/// (`123.0`) or one decimal (`123.4`). `str(float)` renders a whole number
/// with a trailing `.0`, and one decimal as-is.
pub fn format_latency(value: f64) -> String {
    if !value.is_finite() {
        return format!("{value}");
    }
    format!("{value:.1}")
}

/// `decide_tuning(bridge_results, direct_results)`: both lists are expected to
/// be ranked (reachable only, ascending). Returns the settings changes, the
/// human summary and the mode (`bridge` / `direct` / `auto`).
pub fn decide_tuning(
    bridge_results: &[BridgeResult],
    direct_results: &[DirectResult],
) -> TuningDecision {
    let best_bridge = bridge_results.first();
    let direct_best = direct_results.first().and_then(|item| item.latency);

    let bridge_domains = || -> String {
        bridge_results
            .iter()
            .take(BRIDGE_LIMIT)
            .map(|item| item.domain.as_str())
            .collect::<Vec<_>>()
            .join(" ")
    };

    match (best_bridge.and_then(|item| item.latency.map(|latency| (item, latency))), direct_best) {
        (Some((bridge, bridge_latency)), Some(direct)) if bridge_latency <= direct => TuningDecision {
            changes: json!({
                "tg_proxy_cfproxy_enabled": true,
                "tg_proxy_cfproxy_domain": bridge_domains(),
            }),
            summary: format!(
                "Мост {} ({} мс) быстрее прямого соединения ({} мс).",
                bridge.domain,
                format_latency(bridge_latency),
                format_latency(direct)
            ),
            mode: "bridge".into(),
        },
        (Some(_bridge), Some(direct)) => TuningDecision {
            changes: json!({
                "tg_proxy_cfproxy_enabled": true,
                "tg_proxy_cfproxy_domain": "",
            }),
            summary: format!(
                "Прямое соединение ({} мс) быстрее мостов, оставлен автоматический подбор доменов мостов.",
                format_latency(direct)
            ),
            mode: "direct".into(),
        },
        (Some((bridge, bridge_latency)), None) => TuningDecision {
            changes: json!({
                "tg_proxy_cfproxy_enabled": true,
                "tg_proxy_cfproxy_domain": bridge_domains(),
            }),
            summary: format!(
                "Прямое соединение недоступно, выбран мост {} ({} мс).",
                bridge.domain,
                format_latency(bridge_latency)
            ),
            mode: "bridge".into(),
        },
        (None, Some(_direct)) => TuningDecision {
            changes: json!({
                "tg_proxy_cfproxy_enabled": true,
                "tg_proxy_cfproxy_domain": "",
            }),
            summary: "Мосты не обнаружены, используется прямое соединение и автоматический подбор доменов мостов.".into(),
            mode: "direct".into(),
        },
        (None, None) => TuningDecision {
            changes: json!({
                "tg_proxy_cfproxy_enabled": true,
                "tg_proxy_cfproxy_domain": "",
            }),
            summary: "Рабочие мосты и прямое соединение не обнаружены. Ручной список доменов сброшен, оставлен автоматический подбор tg-ws-proxy.".into(),
            mode: "auto".into(),
        },
    }
}

/// `probe_bridge`: first `kws{dc}.{domain}` that answers wins.
pub fn probe_bridge_domain<F>(domain: &str, dc_ids: &[u32], mut probe: F) -> Option<f64>
where
    F: FnMut(&str) -> Option<f64>,
{
    let domain = domain.trim().to_ascii_lowercase();
    if domain.is_empty() {
        return None;
    }
    for dc_id in dc_ids {
        let host = format!("kws{dc_id}.{domain}");
        if let Some(latency) = probe(&host) {
            return Some(latency);
        }
    }
    None
}

/// Probe one list of bridges through an injected probe, then rank them.
pub fn probe_bridges<F>(domains: &[String], dc_ids: &[u32], mut probe: F) -> Vec<BridgeResult>
where
    F: FnMut(&str) -> Option<f64>,
{
    let results: Vec<BridgeResult> = domains
        .iter()
        .map(|domain| BridgeResult {
            domain: domain.clone(),
            latency: probe_bridge_domain(domain, dc_ids, &mut probe),
        })
        .collect();
    rank_bridges(&results)
}

/// Probe one list of DC IPs through an injected probe, then rank them.
pub fn probe_direct<F>(dc_ips: &[String], mut probe: F) -> Vec<DirectResult>
where
    F: FnMut(&str) -> Option<f64>,
{
    let results: Vec<DirectResult> = dc_ips
        .iter()
        .map(|ip| DirectResult {
            ip: ip.clone(),
            latency: probe(ip),
        })
        .collect();
    rank_direct(&results)
}

// ── Platform-agnostic autotune state (matching the Python selection rules) ──

/// A cache entry is fresh when its age does not exceed the TTL
/// (`age <= ttl`, as `updates._cached_check_result` compares `age <= TTL`).
pub fn cache_is_fresh(age_seconds: f64, ttl_seconds: u64) -> bool {
    age_seconds <= ttl_seconds as f64
}

/// A catalog cache file is usable when it exists, is non-empty and fresh.
pub fn catalog_cache_usable(
    has_file: bool,
    non_empty: bool,
    age_seconds: Option<f64>,
    ttl_seconds: u64,
) -> bool {
    if !has_file || !non_empty {
        return false;
    }
    match age_seconds {
        Some(age) => cache_is_fresh(age, ttl_seconds),
        None => false,
    }
}

/// `_version_key` from `updates.py` used across the tuner and updates code.
///
/// Parses a leading dotted numeric run (anchored, so `"v1.0"` has no version),
/// pads the base to four components with zeros, then appends a suffix weight
/// (`""`=0, `p`=1, `b`=-1, `d`=-2, unknown=-3) and the suffix number.
///
/// The padded base keeps `3.0` equal to `3.0.0` while `3.1` and `3.0.1` sort
/// above `3.0`. The suffix weight places a patch release (`2.2p1`) *above*
/// its base (`2.2`) and a beta (`3.0b1`) *below* the final `3.0`, which is
/// what the release workflow's `X.YpN` / `X.YbN` tags mean.
pub fn version_key(version: &str) -> Vec<i64> {
    let Some(digits_len) = leading_numeric_run(version) else {
        return vec![0, 0, 0, 0, -1, 0];
    };
    let digits = &version[..digits_len];
    let mut base: Vec<i64> = digits
        .split('.')
        .map(|part| part.parse::<i64>().unwrap_or(0))
        .collect();
    base.truncate(4);
    while base.len() < 4 {
        base.push(0);
    }
    let remaining = &version[digits_len..];
    let (suffix_letter, suffix_num) = match remaining.chars().next() {
        Some(letter) if letter.is_ascii_alphabetic() => {
            let rest: String = remaining
                .chars()
                .skip(1)
                .take_while(|ch| ch.is_ascii_digit())
                .collect();
            let num = rest.parse::<i64>().unwrap_or(0);
            (letter.to_ascii_lowercase(), num)
        }
        _ => ('\0', 0),
    };
    let weight = match suffix_letter {
        '\0' => 0,
        'p' => 1,
        'b' => -1,
        'd' => -2,
        _ => -3,
    };
    let mut key = base;
    key.push(weight);
    key.push(suffix_num);
    key
}

/// Length of the leading `\d+(\.\d+)*` run (`re.match(r"(\d+(?:\.\d+)*)")`).
fn leading_numeric_run(version: &str) -> Option<usize> {
    let bytes = version.as_bytes();
    let mut index = 0;
    if index >= bytes.len() || !bytes[index].is_ascii_digit() {
        return None;
    }
    while index < bytes.len() && bytes[index].is_ascii_digit() {
        index += 1;
    }
    loop {
        if index + 1 < bytes.len() && bytes[index] == b'.' && bytes[index + 1].is_ascii_digit() {
            index += 1;
            while index < bytes.len() && bytes[index].is_ascii_digit() {
                index += 1;
            }
        } else {
            break;
        }
    }
    Some(index)
}

/// Compare two versions with `version_key`.
///
/// Python compares the tuples lexicographically. The base length varies
/// (`"1.2.0"` -> `(1, 2, 3, 0)` vs `"1.2"` -> `(1, 2, 3, 0)` are equal), so
/// a missing weight is treated as the default `3` and a missing number as `0`
/// to keep the comparison stable for realistic version strings.
/// Compare two versions the way Python compares the `_version_key` tuples:
/// lexicographically over the keys, and the shorter key sorts first when it is
/// a prefix of the longer one (`(1, 2) < (1, 2, 3)`, `(0,) < (0, 3, 0)`).
pub fn compare_versions(left: &str, right: &str) -> std::cmp::Ordering {
    let left_key = version_key(left);
    let right_key = version_key(right);
    let mut index = 0;
    while index < left_key.len() && index < right_key.len() {
        match left_key[index].cmp(&right_key[index]) {
            std::cmp::Ordering::Equal => index += 1,
            other => return other,
        }
    }
    left_key.len().cmp(&right_key.len())
}

/// Stable `sorted` of strings, matching Python list ordering.
pub fn sorted_strings(values: &[String]) -> Vec<String> {
    let mut result = values.to_vec();
    result.sort();
    result
}

/// Unique values in first-seen order (`dict.fromkeys` semantics).
pub fn unique_in_order(values: &[String]) -> Vec<String> {
    let mut seen = BTreeSet::new();
    let mut result = Vec::new();
    for value in values {
        if seen.insert(value.clone()) {
            result.push(value.clone());
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decode_domain_unshifts_letters() {
        // "abc" (3 letters) shifted by +3 -> "def" -> encoded "def.com" decodes "abc.com".
        assert_eq!(decode_domain("def.com"), "abc.com");
        // Non-.com names are returned lower-cased unchanged.
        assert_eq!(decode_domain("Example.NET"), "example.net");
        // Digits and hyphens are untouched.
        assert_eq!(decode_domain("  a1b.com "), "y1z.com");
    }

    #[test]
    fn decode_domain_handles_empty() {
        assert_eq!(decode_domain(""), "");
        assert_eq!(decode_domain(".com"), ".com");
    }

    #[test]
    fn split_domain_text_dedupes_and_normalizes() {
        assert_eq!(
            split_domain_text("A.com, b.com;A.com\nc.com"),
            vec!["a.com", "b.com", "c.com"]
        );
        assert!(split_domain_text("   ").is_empty());
    }

    #[test]
    fn collect_bridge_domains_respects_min_fresh() {
        // Two fresh domains is below the threshold: ignore them.
        let result = collect_bridge_domains(
            &["x.com".into(), "y.com".into()],
            &["def.com".into()],
            "cfg.com",
        );
        assert_eq!(result, vec!["abc.com", "cfg.com"]);
    }

    #[test]
    fn collect_bridge_domains_includes_fresh_when_enough() {
        let result = collect_bridge_domains(
            &["a.com".into(), "b.com".into(), "c.com".into()],
            &["a.com".into(), "def.com".into()],
            "a.com, d.com",
        );
        // Both file lines are masked: `a.com` -> `z.com`, `def.com` -> `abc.com`.
        assert_eq!(
            result,
            vec!["a.com", "b.com", "c.com", "z.com", "abc.com", "d.com"]
        );
    }

    #[test]
    fn parse_dc_ips_and_ids() {
        let setting = "2:149.154.167.51\n4:149.154.167.91\n2:149.154.167.51\nbad";
        assert_eq!(
            parse_dc_ips(setting),
            vec!["149.154.167.51", "149.154.167.91", "bad"]
        );
        assert_eq!(parse_dc_ids(setting), vec![2, 4]);
        assert_eq!(parse_dc_ips(""), DEFAULT_TG_DC_IPS.to_vec());
        assert_eq!(parse_dc_ids(""), DEFAULT_DC_IDS.to_vec());
        assert_eq!(parse_dc_ids("0:1.2.3.4"), DEFAULT_DC_IDS.to_vec());
    }

    #[test]
    fn rank_bridges_drops_unreachable_and_sorts() {
        let ranked = rank_bridges(&[
            BridgeResult {
                domain: "slow".into(),
                latency: Some(200.0),
            },
            BridgeResult {
                domain: "dead".into(),
                latency: None,
            },
            BridgeResult {
                domain: "fast".into(),
                latency: Some(50.0),
            },
            BridgeResult {
                domain: "tie".into(),
                latency: Some(200.0),
            },
        ]);
        assert_eq!(
            ranked
                .iter()
                .map(|item| item.domain.as_str())
                .collect::<Vec<_>>(),
            vec!["fast", "slow", "tie"]
        );
        assert!(rank_direct(&[]).is_empty());
    }

    #[test]
    fn decide_bridge_faster_than_direct() {
        let bridges = vec![
            BridgeResult {
                domain: "b1".into(),
                latency: Some(40.0),
            },
            BridgeResult {
                domain: "b2".into(),
                latency: Some(60.0),
            },
        ];
        let direct = vec![DirectResult {
            ip: "ip".into(),
            latency: Some(90.0),
        }];
        let decision = decide_tuning(&bridges, &direct);
        assert_eq!(decision.mode, "bridge");
        assert_eq!(decision.changes["tg_proxy_cfproxy_enabled"], true);
        assert_eq!(decision.changes["tg_proxy_cfproxy_domain"], "b1 b2");
        assert_eq!(
            decision.summary,
            "Мост b1 (40.0 мс) быстрее прямого соединения (90.0 мс)."
        );
    }

    #[test]
    fn decide_direct_faster_than_bridge() {
        let bridges = vec![BridgeResult {
            domain: "b1".into(),
            latency: Some(120.0),
        }];
        let direct = vec![DirectResult {
            ip: "ip".into(),
            latency: Some(90.0),
        }];
        let decision = decide_tuning(&bridges, &direct);
        assert_eq!(decision.mode, "direct");
        assert_eq!(decision.changes["tg_proxy_cfproxy_domain"], "");
        assert_eq!(
            decision.summary,
            "Прямое соединение (90.0 мс) быстрее мостов, оставлен автоматический подбор доменов мостов."
        );
    }

    #[test]
    fn decide_bridge_tie_prefers_bridge() {
        let bridges = vec![BridgeResult {
            domain: "b1".into(),
            latency: Some(90.0),
        }];
        let direct = vec![DirectResult {
            ip: "ip".into(),
            latency: Some(90.0),
        }];
        assert_eq!(decide_tuning(&bridges, &direct).mode, "bridge");
    }

    #[test]
    fn decide_bridge_only() {
        let bridges = vec![BridgeResult {
            domain: "b1".into(),
            latency: Some(77.5),
        }];
        let decision = decide_tuning(&bridges, &[]);
        assert_eq!(decision.mode, "bridge");
        assert_eq!(
            decision.summary,
            "Прямое соединение недоступно, выбран мост b1 (77.5 мс)."
        );
    }

    #[test]
    fn decide_direct_only_and_none() {
        let direct = vec![DirectResult {
            ip: "ip".into(),
            latency: Some(30.0),
        }];
        let decision = decide_tuning(&[], &direct);
        assert_eq!(decision.mode, "direct");
        assert_eq!(
            decision.summary,
            "Мосты не обнаружены, используется прямое соединение и автоматический подбор доменов мостов."
        );
        let none = decide_tuning(&[], &[]);
        assert_eq!(none.mode, "auto");
        assert_eq!(none.changes["tg_proxy_cfproxy_domain"], "");
    }

    #[test]
    fn decide_limits_bridge_list_to_three() {
        let bridges: Vec<BridgeResult> = (0..5)
            .map(|index| BridgeResult {
                domain: format!("b{index}"),
                latency: Some(index as f64 + 1.0),
            })
            .collect();
        let decision = decide_tuning(&bridges, &[]);
        assert_eq!(decision.changes["tg_proxy_cfproxy_domain"], "b0 b1 b2");
    }

    #[test]
    fn probe_bridge_tries_dcs_in_order() {
        let mut calls = Vec::new();
        let latency = probe_bridge_domain("example.com", &[2, 4], |host| {
            calls.push(host.to_string());
            if host == "kws4.example.com" {
                Some(12.0)
            } else {
                None
            }
        });
        assert_eq!(latency, Some(12.0));
        assert_eq!(calls, vec!["kws2.example.com", "kws4.example.com"]);
        assert_eq!(probe_bridge_domain("", &[2], |_| Some(1.0)), None);
    }

    #[test]
    fn probe_helpers_rank_through_injected_probe() {
        let bridges = probe_bridges(&["a.com".into(), "b.com".into()], &[2], |host| match host {
            "kws2.a.com" => Some(30.0),
            _ => None,
        });
        assert_eq!(bridges.len(), 1);
        assert_eq!(bridges[0].domain, "a.com");

        let direct = probe_direct(&["1.1.1.1".into(), "2.2.2.2".into()], |ip| {
            if ip == "2.2.2.2" { Some(5.0) } else { None }
        });
        assert_eq!(direct[0].ip, "2.2.2.2");
    }

    #[test]
    fn cache_freshness_and_usable() {
        assert!(cache_is_fresh(3599.0, 3600));
        assert!(cache_is_fresh(3600.0, 3600));
        assert!(!cache_is_fresh(3600.1, 3600));
        assert!(catalog_cache_usable(true, true, Some(10.0), 3600));
        assert!(!catalog_cache_usable(false, true, Some(10.0), 3600));
        assert!(!catalog_cache_usable(true, false, Some(10.0), 3600));
        assert!(!catalog_cache_usable(true, true, None, 3600));
    }

    #[test]
    fn version_key_matches_updates_reference() {
        assert_eq!(version_key("1.2.3"), vec![1, 2, 3, 0, 0, 0]);
        assert_eq!(version_key("1.2.0"), vec![1, 2, 0, 0, 0, 0]);
        assert_eq!(version_key("1.0.0"), vec![1, 0, 0, 0, 0, 0]);
        assert_eq!(version_key("2.1.0b3"), vec![2, 1, 0, 0, -1, 3]);
        assert_eq!(version_key("2.1.0p1"), vec![2, 1, 0, 0, 1, 1]);
        assert_eq!(version_key("2.1.0d"), vec![2, 1, 0, 0, -2, 0]);
        assert_eq!(version_key("3.0"), vec![3, 0, 0, 0, 0, 0]);
        assert_eq!(version_key(""), vec![0, 0, 0, 0, -1, 0]);
        assert_eq!(version_key("v1.0"), vec![0, 0, 0, 0, -1, 0]);
        assert_eq!(version_key("1.0.0x9"), vec![1, 0, 0, 0, -3, 9]);
        assert_eq!(version_key("1.2.beta"), vec![1, 2, 0, 0, 0, 0]);
    }

    #[test]
    fn version_key_orders_newer_releases_above_older_ones() {
        assert_eq!(compare_versions("3.1", "3.0"), std::cmp::Ordering::Greater);
        assert_eq!(
            compare_versions("3.0.1", "3.0"),
            std::cmp::Ordering::Greater
        );
        assert_eq!(compare_versions("3.0.0", "3.0"), std::cmp::Ordering::Equal);
        assert_eq!(compare_versions("3.0d", "3.0"), std::cmp::Ordering::Less);
        assert_eq!(compare_versions("3.1d", "3.0"), std::cmp::Ordering::Greater);
        assert_eq!(compare_versions("4.0", "3.0"), std::cmp::Ordering::Greater);
        assert_eq!(compare_versions("2.2", "2.1d"), std::cmp::Ordering::Greater);
        assert_eq!(
            compare_versions("2.2p1", "2.2"),
            std::cmp::Ordering::Greater
        );
        assert_eq!(
            compare_versions("2.2p2", "2.2p1"),
            std::cmp::Ordering::Greater
        );
        assert_eq!(
            compare_versions("3.0b2", "3.0b1"),
            std::cmp::Ordering::Greater
        );
        assert_eq!(compare_versions("3.0b2", "3.0"), std::cmp::Ordering::Less);
    }

    #[test]
    fn compare_versions_orders_correctly() {
        assert_eq!(compare_versions("1.2.3", "1.2.4"), std::cmp::Ordering::Less);
        assert_eq!(compare_versions("1.2.0", "1.2"), std::cmp::Ordering::Equal);
        assert_eq!(
            compare_versions("1.0.0b1", "1.0.0"),
            std::cmp::Ordering::Less
        );
        assert_eq!(
            compare_versions("1.0.0", "1.0.0b1"),
            std::cmp::Ordering::Greater
        );
        assert_eq!(
            compare_versions("2.0.0", "1.9.9"),
            std::cmp::Ordering::Greater
        );
        assert_eq!(compare_versions("", "0.0.1"), std::cmp::Ordering::Less);
    }

    #[test]
    fn format_latency_matches_python_float_repr() {
        assert_eq!(format_latency(40.0), "40.0");
        assert_eq!(format_latency(77.5), "77.5");
        assert_eq!(format_latency(0.0), "0.0");
        assert_eq!(format_latency(1234.0), "1234.0");
    }

    #[test]
    fn unique_in_order_and_sorted() {
        let values = vec!["b".to_string(), "a".to_string(), "b".to_string()];
        assert_eq!(unique_in_order(&values), vec!["b", "a"]);
        assert_eq!(sorted_strings(&values), vec!["a", "b", "b"]);
    }
}
