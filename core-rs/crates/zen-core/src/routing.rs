//! Routing rules: a domain list that gets its own strategy profile.
//!
//! Ported from `domain/routing.py` and `services/strategy_composer.py`. Pure
//! logic: argv in, argv out, plus the issues the UI/log shows. The engine is a
//! single process; extra strategies are profiles separated by `--new`, and the
//! first matching profile wins, so route profiles go before the base ones.

use std::collections::{HashMap, HashSet};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::jsonio::python_str;

pub mod catalog;
pub mod catalog_update;
pub mod history;
pub mod legacy;
pub mod model;
pub mod policy;
pub mod proposal;
pub mod resolve;

pub use model::*;

pub const DEFAULT_RULE_PREFIX: &str = "route";

pub const CAPTURE_PREFIXES: [&str; 4] = [
    "--wf-tcp-out=",
    "--wf-udp-out=",
    "--wf-tcp-in=",
    "--wf-udp-in=",
];

pub const MERGEABLE_GLOBAL_PREFIXES: [&str; 2] = ["--lua-init=", "--blob="];

pub const PROFILE_ARG_PREFIXES: [&str; 10] = [
    "--filter-",
    "--hostlist",
    "--ipset",
    "--name=",
    "--payload=",
    "--lua-desync",
    "--in-range=",
    "--out-range=",
    "--template=",
    "--import=",
];

pub const INCLUDE_FILTER_PREFIXES: [&str; 5] = [
    "--hostlist=",
    "--hostlist-domains=",
    "--hostlist-auto=",
    "--ipset=",
    "--ipset-ip=",
];

pub const FILTER_PREFIX_KINDS: [(&str, &str); 5] = [
    ("--filter-tcp=", "tcp"),
    ("--filter-udp=", "udp"),
    ("--filter-l7=", "l7"),
    ("--filter-ipp=", "ipp"),
    ("--filter-icmp=", "icmp"),
];

/// One "these domains go through that strategy" entry.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RoutingRule {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub hostlist: Vec<String>,
    #[serde(default)]
    pub ips: Vec<String>,
    #[serde(default)]
    pub strategy_id: String,
    #[serde(default)]
    pub sections: Vec<String>,
    #[serde(default = "default_enabled")]
    pub enabled: bool,
}

fn default_enabled() -> bool {
    true
}

impl RoutingRule {
    pub fn to_mapping(&self) -> Value {
        let mut mapping = json!({
            "id": self.id,
            "enabled": self.enabled,
            "hostlist": self.hostlist,
            "strategy_id": self.strategy_id,
            "sections": self.sections,
        });
        if !self.ips.is_empty() {
            if let Some(object) = mapping.as_object_mut() {
                object.insert("ips".into(), json!(self.ips));
            }
        }
        mapping
    }
}

/// One problem in the rule set: `level == "error"` skips the rule, a warning
/// applies it but is reported.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RoutingIssue {
    pub rule_id: String,
    pub code: String,
    pub message: String,
    pub level: String,
    pub index: i64,
}

impl RoutingIssue {
    pub(crate) fn error(rule_id: &str, code: &str, message: String) -> Self {
        Self {
            rule_id: rule_id.to_string(),
            code: code.to_string(),
            message,
            level: "error".to_string(),
            index: -1,
        }
    }

    pub(crate) fn warning(rule_id: &str, code: &str, message: String) -> Self {
        Self {
            rule_id: rule_id.to_string(),
            code: code.to_string(),
            message,
            level: "warning".to_string(),
            index: -1,
        }
    }

    pub(crate) fn with_index(mut self, index: usize) -> Self {
        self.index = index as i64;
        self
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct ComposeResult {
    pub argv: Vec<String>,
    pub applied: Vec<String>,
    pub skipped: Vec<RoutingIssue>,
    pub warnings: Vec<RoutingIssue>,
}

/// `normalize_hosts`: lowercase, de-duplicated host names.
pub fn normalize_hosts(values: &Value) -> Vec<String> {
    let chunks: Vec<String> = match values {
        Value::Null => return Vec::new(),
        Value::String(text) => text
            .replace(',', "\n")
            .split('\n')
            .map(str::to_string)
            .collect(),
        Value::Array(items) => {
            let mut chunks = Vec::new();
            for item in items {
                match item {
                    Value::String(text) => {
                        chunks.extend(text.replace(',', "\n").split('\n').map(str::to_string))
                    }
                    Value::Null => {}
                    other => chunks.push(python_str(other)),
                }
            }
            chunks
        }
        _ => return Vec::new(),
    };
    let mut hosts = Vec::new();
    let mut seen = HashSet::new();
    for raw in chunks {
        let mut host = raw.trim().to_ascii_lowercase();
        if host.is_empty() || host.starts_with('#') {
            continue;
        }
        if let Some(stripped) = host.strip_prefix('.') {
            host = stripped.to_string();
        }
        if seen.insert(host.clone()) {
            hosts.push(host);
        }
    }
    hosts
}

fn as_bool(value: Option<&Value>, default: bool) -> bool {
    match value {
        Some(Value::Bool(flag)) => *flag,
        Some(Value::String(text)) => {
            let lowered = text.trim().to_ascii_lowercase();
            !matches!(lowered.as_str(), "0" | "false" | "no" | "off" | "")
        }
        Some(Value::Null) | None => default,
        Some(other) => crate::jsonio::python_truthy(other),
    }
}

impl RoutingRule {
    pub fn from_mapping(raw: &Value, index: usize) -> Self {
        let rule_id = raw
            .get("id")
            .map(python_str)
            .unwrap_or_default()
            .trim()
            .to_string();
        let rule_id = if rule_id.is_empty() {
            format!("{DEFAULT_RULE_PREFIX}-{}", index + 1)
        } else {
            rule_id
        };
        let mut sections = Vec::new();
        if let Some(items) = raw.get("sections").and_then(Value::as_array) {
            for item in items {
                let token = python_str(item).trim().to_ascii_lowercase();
                if !token.is_empty() && !sections.contains(&token) {
                    sections.push(token);
                }
            }
        }
        Self {
            id: rule_id,
            hostlist: normalize_hosts(raw.get("hostlist").unwrap_or(&Value::Null)),
            ips: normalize_rule_ips(raw.get("ips").or_else(|| raw.get("ipset"))),
            strategy_id: raw
                .get("strategy_id")
                .map(python_str)
                .unwrap_or_default()
                .trim()
                .to_string(),
            sections,
            enabled: as_bool(raw.get("enabled"), true),
        }
    }
}

fn normalize_rule_ips(raw: Option<&Value>) -> Vec<String> {
    let chunks: Vec<String> = match raw {
        None | Some(Value::Null) => return Vec::new(),
        Some(Value::String(text)) => text
            .replace(',', "\n")
            .split('\n')
            .map(str::to_string)
            .collect(),
        Some(Value::Array(items)) => {
            let mut chunks = Vec::new();
            for item in items {
                match item {
                    Value::String(text) => {
                        chunks.extend(text.replace(',', "\n").split('\n').map(str::to_string))
                    }
                    Value::Null => {}
                    other => chunks.push(python_str(other)),
                }
            }
            chunks
        }
        Some(other) => vec![python_str(other)],
    };
    let mut seen = HashSet::new();
    let mut result = Vec::new();
    for chunk in chunks {
        let token = chunk.trim().to_ascii_lowercase();
        if !token.is_empty() && valid_route_ip(&token) && seen.insert(token.clone()) {
            result.push(token);
        }
    }
    result
}

pub(crate) fn valid_route_ip(token: &str) -> bool {
    let token = token.trim();
    if token.is_empty() {
        return false;
    }
    let (address, prefix) = match token.split_once('/') {
        Some((address, prefix)) => (address, Some(prefix)),
        None => (token, None),
    };
    let Ok(parsed) = address.parse::<std::net::IpAddr>() else {
        return false;
    };
    if let Some(prefix) = prefix {
        let Ok(length) = prefix.parse::<u8>() else {
            return false;
        };
        let maximum = if parsed.is_ipv4() { 32 } else { 128 };
        if length > maximum {
            return false;
        }
    }
    true
}

/// `normalize_rules`: any stored value as a list of rules.
pub fn normalize_rules(raw: &Value) -> Vec<RoutingRule> {
    let value = raw.get("rules").unwrap_or(raw);
    let Some(items) = value.as_array() else {
        return Vec::new();
    };
    items
        .iter()
        .enumerate()
        .filter(|(_, item)| item.is_object())
        .map(|(index, item)| RoutingRule::from_mapping(item, index))
        .collect()
}

pub fn rules_to_mappings(rules: &[RoutingRule]) -> Vec<Value> {
    rules.iter().map(RoutingRule::to_mapping).collect()
}

fn is_profile_arg(argument: &str) -> bool {
    let lowered = argument.to_ascii_lowercase();
    PROFILE_ARG_PREFIXES
        .iter()
        .any(|prefix| lowered.starts_with(prefix))
}

fn is_capture_arg(argument: &str) -> bool {
    let lowered = argument.to_ascii_lowercase();
    CAPTURE_PREFIXES
        .iter()
        .any(|prefix| lowered.starts_with(prefix))
}

fn prefix_len(argument: &str, prefix: &str) -> Option<usize> {
    if argument.len() >= prefix.len()
        && argument
            .get(..prefix.len())
            .is_some_and(|head| head.eq_ignore_ascii_case(prefix))
    {
        Some(prefix.len())
    } else {
        None
    }
}

fn value_after<'a>(argument: &'a str, prefix: &str) -> Option<&'a str> {
    prefix_len(argument, prefix).map(|length| &argument[length..])
}

fn split_chunks(argv: &[String]) -> Vec<Vec<String>> {
    let mut chunks = Vec::new();
    let mut current: Vec<String> = Vec::new();
    for argument in argv {
        if argument == "--new" {
            if !current.is_empty() {
                chunks.push(std::mem::take(&mut current));
            }
            continue;
        }
        current.push(argument.clone());
    }
    if !current.is_empty() {
        chunks.push(current);
    }
    chunks
}

/// Split argv into `(globals head, profile tail)`.
fn split_layout(argv: &[String]) -> (Vec<String>, Vec<String>) {
    let mut index = 0;
    while index < argv.len() {
        let argument = &argv[index];
        if argument == "--new" {
            index += 1;
            continue;
        }
        if is_profile_arg(argument) {
            break;
        }
        index += 1;
    }
    if index >= argv.len() {
        return (argv.to_vec(), Vec::new());
    }
    let mut head: Vec<String> = argv[..index].to_vec();
    if head.last().is_some_and(|argument| argument == "--new") {
        head.pop();
    }
    (head, argv[index..].to_vec())
}

fn is_template_chunk(chunk: &[String]) -> bool {
    chunk
        .iter()
        .any(|argument| argument.to_ascii_lowercase().starts_with("--template="))
}

fn profiles(tail: &[String]) -> Vec<Vec<String>> {
    split_chunks(tail)
        .into_iter()
        .filter(|chunk| !is_template_chunk(chunk))
        .collect()
}

fn template_table(argv: &[String]) -> HashMap<String, Vec<String>> {
    let (_, tail) = split_layout(argv);
    let mut table: HashMap<String, Vec<String>> = HashMap::new();
    for chunk in split_chunks(&tail) {
        let mut name = String::new();
        let mut body = Vec::new();
        for argument in chunk {
            if let Some(value) = value_after(&argument, "--template=") {
                name = value.trim().to_ascii_lowercase();
                continue;
            }
            body.push(argument);
        }
        if !name.is_empty() {
            table.entry(name).or_insert(body);
        }
    }
    table
}

fn expand_imports(
    args: &[String],
    tables: &HashMap<String, Vec<String>>,
    seen: &HashSet<String>,
) -> (Vec<String>, Vec<String>) {
    let mut result = Vec::new();
    let mut unresolved = Vec::new();
    for argument in args {
        let Some(name) = value_after(argument, "--import=") else {
            result.push(argument.clone());
            continue;
        };
        let name = name.trim().to_ascii_lowercase();
        let Some(body) = tables.get(&name) else {
            unresolved.push(name);
            continue;
        };
        if name.is_empty() || seen.contains(&name) {
            unresolved.push(name);
            continue;
        }
        let mut next_seen = seen.clone();
        next_seen.insert(name);
        let (expanded, missing) = expand_imports(body, tables, &next_seen);
        result.extend(expanded);
        unresolved.extend(missing);
    }
    (result, unresolved)
}

fn profile_filter_ids(profile: &[String]) -> HashSet<String> {
    let mut ids = HashSet::new();
    for argument in profile {
        let lowered = argument.to_ascii_lowercase();
        for (prefix, kind) in FILTER_PREFIX_KINDS {
            let Some(value) = value_after(&lowered, prefix) else {
                continue;
            };
            let value = value.trim().to_string();
            ids.insert(format!("{kind}:{value}"));
            if !matches!(kind, "l7" | "ipp" | "icmp") {
                for token in value.split(',') {
                    let token = token.trim();
                    if !token.is_empty() {
                        ids.insert(token.to_string());
                    }
                }
            }
        }
    }
    ids
}

fn profile_has_filter(profile: &[String]) -> bool {
    profile.iter().any(|argument| {
        let lowered = argument.to_ascii_lowercase();
        FILTER_PREFIX_KINDS
            .iter()
            .any(|(prefix, _)| lowered.starts_with(prefix))
    })
}

pub(crate) fn profile_matches_sections(profile: &[String], sections: &[String]) -> bool {
    if sections.is_empty() {
        return true;
    }
    if !profile_has_filter(profile) {
        return true;
    }
    let wanted: HashSet<String> = sections
        .iter()
        .map(|section| section.trim().to_ascii_lowercase())
        .filter(|section| !section.is_empty())
        .collect();
    !profile_filter_ids(profile).is_disjoint(&wanted)
}

pub(crate) fn valid_host(host: &str) -> bool {
    let bytes = host.as_bytes();
    if bytes.is_empty() {
        return false;
    }
    let edge = |byte: u8| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'*';
    if !edge(bytes[0]) || !edge(bytes[bytes.len() - 1]) {
        return false;
    }
    bytes.iter().all(|byte| {
        byte.is_ascii_lowercase()
            || byte.is_ascii_digit()
            || matches!(*byte, b'.' | b'_' | b'*' | b'-')
    })
}

pub(crate) fn valid_hosts(rule: &RoutingRule) -> (Vec<String>, Vec<String>) {
    let mut valid = Vec::new();
    let mut invalid = Vec::new();
    for host in &rule.hostlist {
        if valid_host(host) {
            valid.push(host.clone());
        } else {
            invalid.push(host.clone());
        }
    }
    (valid, invalid)
}

pub(crate) fn valid_ips(rule: &RoutingRule) -> (Vec<String>, Vec<String>) {
    let mut valid = Vec::new();
    let mut invalid = Vec::new();
    for ip in &rule.ips {
        if valid_route_ip(ip) {
            valid.push(ip.clone());
        } else {
            invalid.push(ip.clone());
        }
    }
    (valid, invalid)
}

pub(crate) fn strategy_profiles(argv: &[String]) -> Vec<Vec<String>> {
    let (_, tail) = split_layout(argv);
    profiles(&tail)
}

/// Every section id a strategy exposes, in profile order (for the UI).
pub fn strategy_sections(argv: &[String]) -> Vec<String> {
    let mut sections = Vec::new();
    for profile in strategy_profiles(argv) {
        let mut ids: Vec<String> = profile_filter_ids(&profile).into_iter().collect();
        ids.sort();
        for id in ids {
            if !sections.contains(&id) {
                sections.push(id);
            }
        }
    }
    sections
}

/// Errors and warnings for the current rule set.
pub fn validate_rules(
    rules: &[RoutingRule],
    strategies: &HashMap<String, Vec<String>>,
) -> Vec<RoutingIssue> {
    let mut issues = Vec::new();
    let mut seen_ids = HashSet::new();
    let mut seen_hosts: HashMap<String, String> = HashMap::new();
    for (index, rule) in rules.iter().enumerate() {
        if !rule.enabled {
            continue;
        }
        if rule.id.is_empty() {
            issues.push(
                RoutingIssue::error("", "empty-id", "rule id is empty".to_string())
                    .with_index(index),
            );
            continue;
        }
        if !seen_ids.insert(rule.id.clone()) {
            issues.push(
                RoutingIssue::error(
                    &rule.id,
                    "duplicate-id",
                    format!("rule id {:?} is repeated", rule.id),
                )
                .with_index(index),
            );
            continue;
        }
        let (valid, invalid) = valid_hosts(rule);
        let (_valid_ips, invalid_ips) = valid_ips(rule);
        if !invalid.is_empty() {
            issues.push(
                RoutingIssue::warning(
                    &rule.id,
                    "invalid-domain",
                    format!("ignored invalid domains: {}", invalid.join(", ")),
                )
                .with_index(index),
            );
        }
        if !invalid_ips.is_empty() {
            issues.push(
                RoutingIssue::warning(
                    &rule.id,
                    "invalid-ip",
                    format!("ignored invalid addresses: {}", invalid_ips.join(", ")),
                )
                .with_index(index),
            );
        }
        if valid.is_empty() && _valid_ips.is_empty() {
            issues.push(
                RoutingIssue::error(
                    &rule.id,
                    "empty-hostlist",
                    "rule has no usable domains or addresses".to_string(),
                )
                .with_index(index),
            );
            continue;
        }
        if rule.strategy_id.is_empty() {
            issues.push(
                RoutingIssue::error(
                    &rule.id,
                    "empty-strategy",
                    "rule has no strategy".to_string(),
                )
                .with_index(index),
            );
            continue;
        }
        let Some(strategy_argv) = strategies.get(&rule.strategy_id) else {
            issues.push(
                RoutingIssue::error(
                    &rule.id,
                    "unknown-strategy",
                    format!("strategy {:?} is not available", rule.strategy_id),
                )
                .with_index(index),
            );
            continue;
        };
        let profiles = strategy_profiles(strategy_argv);
        if profiles.is_empty() {
            issues.push(
                RoutingIssue::error(
                    &rule.id,
                    "strategy-has-no-profile",
                    format!("strategy {:?} has no parsable profile", rule.strategy_id),
                )
                .with_index(index),
            );
            continue;
        }
        if !rule.sections.is_empty()
            && !profiles
                .iter()
                .any(|profile| profile_matches_sections(profile, &rule.sections))
        {
            issues.push(
                RoutingIssue::error(
                    &rule.id,
                    "unknown-section",
                    format!(
                        "sections do not match any profile of {:?}: {}",
                        rule.strategy_id,
                        rule.sections.join(", ")
                    ),
                )
                .with_index(index),
            );
            continue;
        }
        for host in &valid {
            if let Some(owner) = seen_hosts.get(host) {
                issues.push(
                    RoutingIssue::warning(
                        &rule.id,
                        "duplicate-domain",
                        format!("{host} is already routed by {owner:?} and is ignored here"),
                    )
                    .with_index(index),
                );
            } else {
                seen_hosts.insert(host.clone(), rule.id.clone());
            }
        }
    }
    issues
}

fn port_tokens(value: &str) -> Vec<String> {
    value
        .split(',')
        .map(str::trim)
        .filter(|token| !token.is_empty())
        .map(str::to_string)
        .collect()
}

/// Ordered map of capture prefix -> values (Python dict insertion order).
fn capture_values(argv: &[String]) -> Vec<(String, Vec<String>)> {
    let mut values: Vec<(String, Vec<String>)> = Vec::new();
    for argument in argv {
        for prefix in CAPTURE_PREFIXES {
            if let Some(value) = value_after(argument, prefix) {
                let entry = values.iter_mut().find(|(key, _)| key == prefix);
                match entry {
                    Some((_, tokens)) => tokens.extend(port_tokens(value)),
                    None => values.push((prefix.to_string(), port_tokens(value))),
                }
                break;
            }
        }
    }
    values
}

fn dedupe(values: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut seen = HashSet::new();
    let mut result = Vec::new();
    for value in values {
        if seen.insert(value.clone()) {
            result.push(value);
        }
    }
    result
}

fn merge_capture(base_head: &[String], route_heads: &[Vec<String>]) -> Vec<String> {
    let mut merged = capture_values(base_head);
    for head in route_heads {
        for (prefix, values) in capture_values(head) {
            match merged.iter_mut().find(|(key, _)| key == &prefix) {
                Some((_, tokens)) => tokens.extend(values),
                None => merged.push((prefix, values)),
            }
        }
    }
    if merged.is_empty() {
        return base_head.to_vec();
    }
    let tokens: Vec<String> = merged
        .into_iter()
        .filter(|(_, values)| !values.is_empty())
        .map(|(prefix, values)| format!("{prefix}{}", dedupe(values).join(",")))
        .collect();
    let first = base_head
        .iter()
        .position(|argument| is_capture_arg(argument))
        .unwrap_or(base_head.len());
    let mut head: Vec<String> = base_head
        .iter()
        .filter(|argument| !is_capture_arg(argument))
        .cloned()
        .collect();
    for (offset, token) in tokens.into_iter().enumerate() {
        head.insert(first + offset, token);
    }
    head
}

fn global_identity(argument: &str) -> String {
    if let Some(value) = value_after(argument, "--blob=") {
        let head = value.split(':').next().unwrap_or_default();
        return format!("--blob:{}", head.to_ascii_lowercase());
    }
    argument.to_ascii_lowercase()
}

fn merge_globals(
    base_head: &[String],
    route_heads: &[Vec<String>],
    warnings: &mut Vec<RoutingIssue>,
    rule_id: &str,
) -> Vec<String> {
    let mut head = merge_capture(base_head, route_heads);

    let mut qnum = head
        .iter()
        .find(|argument| argument.to_ascii_lowercase().starts_with("--qnum="))
        .cloned()
        .unwrap_or_default();
    if qnum.is_empty() {
        for route_head in route_heads {
            if let Some(found) = route_head
                .iter()
                .find(|argument| argument.to_ascii_lowercase().starts_with("--qnum="))
            {
                qnum = found.clone();
                break;
            }
        }
    }
    head.retain(|argument| !argument.to_ascii_lowercase().starts_with("--qnum="));
    if !qnum.is_empty() {
        head.push(qnum);
    }

    let mut known: HashSet<String> = head
        .iter()
        .map(|argument| global_identity(argument))
        .collect();
    let mut seen_dropped: HashSet<String> = HashSet::new();
    for route_head in route_heads {
        for argument in route_head {
            let lowered = argument.to_ascii_lowercase();
            if argument == "--new" || lowered.starts_with("--qnum=") || is_capture_arg(argument) {
                continue;
            }
            if MERGEABLE_GLOBAL_PREFIXES
                .iter()
                .any(|prefix| lowered.starts_with(prefix))
            {
                let identity = global_identity(argument);
                if known.insert(identity) {
                    head.push(argument.clone());
                }
                continue;
            }
            if head.contains(argument) || seen_dropped.contains(argument) {
                continue;
            }
            seen_dropped.insert(argument.clone());
            warnings.push(RoutingIssue::warning(
                rule_id,
                "dropped-global",
                format!("global argument {argument:?} of the route strategy is not merged"),
            ));
        }
    }
    head
}

fn route_profiles(
    rule: &RoutingRule,
    strategy_argv: &[String],
    base_templates: &HashMap<String, Vec<String>>,
    domains: &[String],
    ips: &[String],
    warnings: &mut Vec<RoutingIssue>,
) -> Vec<Vec<String>> {
    let (_, tail) = split_layout(strategy_argv);
    let profiles = profiles(&tail);
    let mut tables = base_templates.clone();
    for (name, body) in template_table(strategy_argv) {
        tables.insert(name, body);
    }
    let mut include_args: Vec<String> = Vec::new();
    if !domains.is_empty() {
        include_args.push(format!("--hostlist-domains={}", domains.join(",")));
    }
    if !ips.is_empty() {
        include_args.push(format!("--ipset-ip={}", ips.join(",")));
    }
    let mut result: Vec<Vec<String>> = Vec::new();
    for profile in profiles {
        let (expanded, unresolved) = expand_imports(&profile, &tables, &HashSet::new());
        for name in dedupe(unresolved) {
            warnings.push(RoutingIssue::warning(
                &rule.id,
                "unresolved-import",
                format!("template {name:?} is not defined in either strategy"),
            ));
        }
        let expanded: Vec<String> = expanded
            .into_iter()
            .filter(|argument| argument != "--new")
            .collect();
        if expanded.is_empty() || !profile_matches_sections(&expanded, &rule.sections) {
            continue;
        }
        let body: Vec<String> = expanded
            .into_iter()
            .filter(|argument| {
                let lowered = argument.to_ascii_lowercase();
                !lowered.starts_with("--name=")
                    && !INCLUDE_FILTER_PREFIXES
                        .iter()
                        .any(|prefix| lowered.starts_with(prefix))
            })
            .collect();
        if body.is_empty() {
            continue;
        }
        let suffix = if result.is_empty() {
            String::new()
        } else {
            format!(":{}", result.len() + 1)
        };
        let mut profile = vec![format!("--name=routing:{}{suffix}", rule.id)];
        profile.extend(include_args.iter().cloned());
        profile.extend(body);
        result.push(profile);
    }
    result
}

/// Compose base argv and routing rules, explaining every skipped rule.
pub fn compose_with_report(
    base_argv: &[String],
    rules_value: &Value,
    strategies: &HashMap<String, Vec<String>>,
) -> ComposeResult {
    let base = base_argv.to_vec();
    let normalized = normalize_rules(rules_value);
    let issues = validate_rules(&normalized, strategies);
    let error_indexes: HashSet<i64> = issues
        .iter()
        .filter(|issue| issue.level == "error")
        .map(|issue| issue.index)
        .collect();
    let warnings: Vec<RoutingIssue> = issues
        .iter()
        .filter(|issue| issue.level != "error")
        .cloned()
        .collect();
    let skipped: Vec<RoutingIssue> = issues
        .iter()
        .filter(|issue| issue.level == "error")
        .cloned()
        .collect();
    let enabled: Vec<RoutingRule> = normalized
        .iter()
        .enumerate()
        .filter(|(index, rule)| rule.enabled && !error_indexes.contains(&(*index as i64)))
        .map(|(_, rule)| rule.clone())
        .collect();
    if enabled.is_empty() {
        return ComposeResult {
            argv: base,
            applied: Vec::new(),
            skipped,
            warnings,
        };
    }

    let (head, tail) = split_layout(&base);
    if tail.is_empty() {
        let mut warnings = warnings;
        warnings.push(RoutingIssue::warning(
            "",
            "base-has-no-profile",
            "base strategy has no parsable profile; routing rules are not applied".to_string(),
        ));
        return ComposeResult {
            argv: base,
            applied: Vec::new(),
            skipped,
            warnings,
        };
    }

    let base_templates = template_table(&base);
    let mut route_heads: Vec<Vec<String>> = Vec::new();
    let mut route_profiles_all: Vec<Vec<String>> = Vec::new();
    let mut applied: Vec<String> = Vec::new();
    let mut used_domains: HashSet<String> = HashSet::new();
    let mut used_ips: HashSet<String> = HashSet::new();
    let mut warnings = warnings;
    for rule in &enabled {
        let (valid, _) = valid_hosts(rule);
        let (valid_addresses, _) = valid_ips(rule);
        let hosts: Vec<String> = valid
            .into_iter()
            .filter(|host| !used_domains.contains(host))
            .collect();
        let ips: Vec<String> = valid_addresses
            .into_iter()
            .filter(|ip| !used_ips.contains(ip))
            .collect();
        if hosts.is_empty() && ips.is_empty() {
            warnings.push(RoutingIssue::warning(
                &rule.id,
                "no-domains-left",
                "all targets of this rule are already routed earlier".to_string(),
            ));
            continue;
        }
        let strategy_argv = strategies
            .get(&rule.strategy_id)
            .cloned()
            .unwrap_or_default();
        let profiles = route_profiles(
            rule,
            &strategy_argv,
            &base_templates,
            &hosts,
            &ips,
            &mut warnings,
        );
        if profiles.is_empty() {
            warnings.push(RoutingIssue::warning(
                &rule.id,
                "no-profiles",
                "strategy produced no profile for this rule; it is skipped".to_string(),
            ));
            continue;
        }
        for host in hosts {
            used_domains.insert(host);
        }
        for ip in ips {
            used_ips.insert(ip);
        }
        route_heads.push(split_layout(&strategy_argv).0);
        route_profiles_all.extend(profiles);
        applied.push(rule.id.clone());
    }

    if route_profiles_all.is_empty() {
        return ComposeResult {
            argv: base,
            applied: Vec::new(),
            skipped,
            warnings,
        };
    }

    let rule_id = applied.first().cloned().unwrap_or_default();
    let merged_head = merge_globals(&head, &route_heads, &mut warnings, &rule_id);
    let mut route_tokens: Vec<String> = Vec::new();
    for (index, profile) in route_profiles_all.into_iter().enumerate() {
        if index > 0 {
            route_tokens.push("--new".to_string());
        }
        route_tokens.extend(profile);
    }
    let mut argv = merged_head;
    argv.extend(route_tokens);
    argv.push("--new".to_string());
    argv.extend(tail);
    ComposeResult {
        argv,
        applied,
        skipped,
        warnings,
    }
}

/// `compose(...).argv` — the argv to launch.
pub fn compose(
    base_argv: &[String],
    rules_value: &Value,
    strategies: &HashMap<String, Vec<String>>,
) -> Vec<String> {
    compose_with_report(base_argv, rules_value, strategies).argv
}

/// JSON façade for the PyO3 bridge and parity tests.
pub fn compose_json(
    base_json: &str,
    rules_json: &str,
    strategies_json: &str,
) -> crate::error::Result<String> {
    let base: Vec<String> = serde_json::from_str(base_json.trim_start_matches('\u{feff}'))
        .map_err(|error| {
            crate::error::CoreError::InvalidInput(format!("invalid base argv: {error}"))
        })?;
    let rules: Value =
        serde_json::from_str(rules_json.trim_start_matches('\u{feff}')).map_err(|error| {
            crate::error::CoreError::InvalidInput(format!("invalid rules: {error}"))
        })?;
    let strategies: HashMap<String, Vec<String>> =
        serde_json::from_str(strategies_json.trim_start_matches('\u{feff}')).map_err(|error| {
            crate::error::CoreError::InvalidInput(format!("invalid strategies: {error}"))
        })?;
    let result = compose_with_report(&base, &rules, &strategies);
    serde_json::to_string(&result).map_err(|error| {
        crate::error::CoreError::InvalidInput(format!("cannot serialize: {error}"))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(values: &[&str]) -> Vec<String> {
        values.iter().map(|value| value.to_string()).collect()
    }

    fn strategy_map(entries: &[(&str, &[&str])]) -> HashMap<String, Vec<String>> {
        entries
            .iter()
            .map(|(id, argv)| (id.to_string(), args(argv)))
            .collect()
    }

    const BASE: &[&str] = &[
        "--wf-tcp-out=80,443",
        "--filter-tcp=443",
        "--hostlist=list-general.txt",
        "--name=base",
        "--new",
        "--filter-udp=443",
        "--name=base-udp",
    ];

    fn base() -> Vec<String> {
        args(BASE)
    }

    #[test]
    fn no_rules_returns_the_same_argv() {
        let result = compose_with_report(&base(), &json!([]), &HashMap::new());
        assert_eq!(result.argv, base());
        assert!(result.applied.is_empty());
    }

    #[test]
    fn route_profile_goes_before_base_profiles() {
        let rules = json!([{
            "id": "yt", "enabled": true, "hostlist": ["googlevideo.com"],
            "strategy_id": "b|yt.bat", "sections": [],
        }]);
        let strategies = strategy_map(&[(
            "b|yt.bat",
            &[
                "--filter-tcp=443",
                "--hostlist=list-google.txt",
                "--name=yt",
            ],
        )]);
        let result = compose_with_report(&base(), &rules, &strategies);
        let position = result
            .argv
            .iter()
            .position(|argument| argument == "--name=routing:yt")
            .expect("route profile");
        let base_position = result
            .argv
            .iter()
            .position(|argument| argument == "--name=base")
            .expect("base profile");
        assert!(position < base_position);
        assert!(
            result
                .argv
                .iter()
                .any(|argument| argument == "--hostlist-domains=googlevideo.com")
        );
        assert!(
            !result
                .argv
                .iter()
                .any(|argument| argument == "--hostlist=list-google.txt")
        );
        assert_eq!(result.applied, vec!["yt"]);
    }

    #[test]
    fn capture_ports_are_unioned_and_qnum_stays_unique() {
        let base = args(&[
            "--wf-tcp-out=80",
            "--qnum=200",
            "--filter-tcp=443",
            "--name=base",
        ]);
        let rules = json!([{
            "id": "r", "hostlist": ["a.example"], "strategy_id": "s", "sections": [],
        }]);
        let strategies = strategy_map(&[(
            "s",
            &[
                "--wf-tcp-out=443,8443",
                "--qnum=201",
                "--filter-tcp=443",
                "--name=route",
            ],
        )]);
        let result = compose_with_report(&base, &rules, &strategies);
        let capture = result
            .argv
            .iter()
            .find(|argument| argument.starts_with("--wf-tcp-out="))
            .unwrap();
        assert_eq!(capture, "--wf-tcp-out=80,443,8443");
        assert_eq!(
            result
                .argv
                .iter()
                .filter(|argument| argument.starts_with("--qnum="))
                .count(),
            1
        );
        assert!(result.argv.contains(&"--qnum=200".to_string()));
    }

    #[test]
    fn rejected_rule_does_not_claim_domains_or_emit_duplicate_warnings() {
        let rules = json!([
            {"id": "broken", "hostlist": ["a.example"], "strategy_id": "missing"},
            {"id": "valid", "hostlist": ["a.example"], "strategy_id": "s"},
        ]);
        let strategies = strategy_map(&[("s", &["--filter-tcp=443", "--name=r"])]);
        let result = compose_with_report(&base(), &rules, &strategies);
        assert_eq!(result.applied, vec!["valid"]);
        assert!(
            result
                .skipped
                .iter()
                .any(|issue| issue.rule_id == "broken" && issue.code == "unknown-strategy")
        );
        assert!(
            !result
                .warnings
                .iter()
                .any(|issue| issue.rule_id == "valid" && issue.code == "duplicate-domain"),
            "a rejected rule must not shadow a later valid rule: {:?}",
            result.warnings
        );
        assert!(
            result
                .argv
                .iter()
                .any(|argument| argument == "--hostlist-domains=a.example")
        );
    }

    #[test]
    fn duplicate_domains_are_routed_by_the_first_rule() {
        let rules = json!([
            {"id": "one", "hostlist": ["a.example", "b.example"], "strategy_id": "s"},
            {"id": "two", "hostlist": ["b.example", "c.example"], "strategy_id": "s"},
        ]);
        let strategies = strategy_map(&[("s", &["--filter-tcp=443", "--name=r"])]);
        let result = compose_with_report(&base(), &rules, &strategies);
        let hostlists: Vec<&String> = result
            .argv
            .iter()
            .filter(|argument| argument.starts_with("--hostlist-domains="))
            .collect();
        assert_eq!(
            hostlists,
            vec![
                "--hostlist-domains=a.example,b.example",
                "--hostlist-domains=c.example"
            ]
        );
    }

    #[test]
    fn invalid_domain_is_skipped_and_empty_hostlist_is_an_error() {
        let rules = json!([
            {"id": "bad", "hostlist": ["bad domain", "ok.example"], "strategy_id": "s"},
            {"id": "empty", "hostlist": ["bad domain"], "strategy_id": "s"},
        ]);
        let strategies = strategy_map(&[("s", &["--filter-tcp=443", "--name=r"])]);
        let result = compose_with_report(&base(), &rules, &strategies);
        assert_eq!(result.applied, vec!["bad"]);
        assert!(
            result
                .warnings
                .iter()
                .any(|issue| issue.code == "invalid-domain")
        );
        assert!(
            result
                .skipped
                .iter()
                .any(|issue| issue.code == "empty-hostlist")
        );
    }

    #[test]
    fn sections_pick_matching_profiles() {
        let rules = json!([{
            "id": "udp", "hostlist": ["a.example"], "strategy_id": "s", "sections": ["udp:443"],
        }]);
        let strategies = strategy_map(&[(
            "s",
            &[
                "--filter-tcp=443",
                "--name=tcp",
                "--new",
                "--filter-udp=443",
                "--name=udp",
            ],
        )]);
        let result = compose_with_report(&base(), &rules, &strategies);
        assert!(result.argv.contains(&"--name=routing:udp".to_string()));
        assert!(!result.argv.iter().any(|argument| argument == "--name=tcp"));
    }

    #[test]
    fn templates_are_expanded_and_missing_ones_warn() {
        let rules = json!([{
            "id": "r", "hostlist": ["a.example"], "strategy_id": "s",
        }]);
        let route_strategies = strategy_map(&[(
            "s",
            &[
                "--template=x",
                "--lua-desync=split",
                "--new",
                "--import=x",
                "--name=r",
            ],
        )]);
        let result = compose_with_report(&base(), &rules, &route_strategies);
        assert!(result.argv.contains(&"--lua-desync=split".to_string()));
        assert!(
            !result
                .argv
                .iter()
                .any(|argument| argument.starts_with("--import="))
        );
        assert!(
            !result
                .warnings
                .iter()
                .any(|issue| issue.code == "unresolved-import")
        );

        let missing = strategy_map(&[("s", &["--import=nope", "--name=r"])]);
        let result = compose_with_report(&base(), &rules, &missing);
        assert!(
            result
                .warnings
                .iter()
                .any(|issue| issue.code == "unresolved-import")
        );
    }

    #[test]
    fn base_without_profiles_is_left_alone() {
        let rules = json!([{"id": "r", "hostlist": ["a.example"], "strategy_id": "s"}]);
        let strategies = strategy_map(&[("s", &["--filter-tcp=443", "--name=r"])]);
        let base = args(&["--qnum=200"]);
        let result = compose_with_report(&base, &rules, &strategies);
        assert_eq!(result.argv, base);
        assert!(
            result
                .warnings
                .iter()
                .any(|issue| issue.code == "base-has-no-profile")
        );
    }

    #[test]
    fn ip_only_rule_emits_ipset_arguments() {
        let rules = json!([{
            "id": "voice", "enabled": true,
            "ips": ["10.0.0.0/24", "2001:db8::/32"],
            "strategy_id": "b|ip.bat", "sections": [],
        }]);
        let strategies = strategy_map(&[("b|ip.bat", &["--filter-udp=443", "--name=ip"])]);
        let result = compose_with_report(&base(), &rules, &strategies);
        assert!(result.applied.contains(&"voice".to_string()));
        assert!(
            result
                .argv
                .iter()
                .any(|argument| { argument == "--ipset-ip=10.0.0.0/24,2001:db8::/32" })
        );
        assert!(
            !result
                .argv
                .iter()
                .any(|argument| argument.starts_with("--hostlist-domains="))
        );
    }

    #[test]
    fn normalize_hosts_accepts_strings_and_lists() {
        assert_eq!(
            normalize_hosts(&json!(".A.example, b.example\n# c\nA.example")),
            vec!["a.example", "b.example"]
        );
        assert_eq!(
            normalize_hosts(&json!([
                "A.example",
                "b.example, c.example",
                ".D.example",
                1
            ])),
            vec!["a.example", "b.example", "c.example", "d.example", "1"]
        );
        assert!(normalize_hosts(&json!(null)).is_empty());
    }

    #[test]
    fn normalize_rules_generates_ids_and_drops_junk() {
        let rules = normalize_rules(&json!([
            {"hostlist": ["a.example"]},
            "junk",
            {"id": "x", "enabled": "off", "hostlist": "b.example", "strategy_id": " s "},
        ]));
        assert_eq!(rules.len(), 2);
        assert_eq!(rules[0].id, "route-1");
        assert!(!rules[1].enabled);
        assert_eq!(rules[1].strategy_id, "s");
        assert_eq!(rules[1].hostlist, vec!["b.example"]);
    }

    #[test]
    fn strategy_sections_lists_filter_ids() {
        let sections = strategy_sections(&args(&[
            "--filter-tcp=80,443",
            "--filter-l7=stun",
            "--name=x",
            "--new",
            "--filter-udp=443",
        ]));
        assert!(sections.contains(&"tcp:80,443".to_string()));
        assert!(sections.contains(&"80".to_string()));
        assert!(sections.contains(&"l7:stun".to_string()));
        assert!(sections.contains(&"udp:443".to_string()));
    }

    #[test]
    fn json_facade_round_trips() {
        let rules = json!([{"id": "r", "hostlist": ["a.example"], "strategy_id": "s"}]);
        let strategies = strategy_map(&[("s", &["--filter-tcp=443", "--name=r"])]);
        let output = compose_json(
            &json!(base()).to_string(),
            &rules.to_string(),
            &json!(strategies).to_string(),
        )
        .unwrap();
        let result: ComposeResult = serde_json::from_str(&output).unwrap();
        assert_eq!(result.applied, vec!["r"]);
        assert!(result.argv.contains(&"--name=routing:r".to_string()));
    }
}
