//! DNS preset listing: base presets exported from `runtime/dns_manager.py` plus
//! presets shipped by enabled mods (`utils/dns_manager.json`).

use std::collections::HashSet;

use serde_json::{Value, json};

use crate::jsonio::{python_str, python_truthy, read_json_value};
use crate::paths::AppPaths;

const BASE_PRESETS: &str = include_str!("../../../data/dns_presets.json");

fn join_ips(value: &Value) -> String {
    value
        .as_array()
        .map(|items| items.iter().map(python_str).collect::<Vec<_>>().join(", "))
        .unwrap_or_default()
}

fn preset(id: &str, name: &str, ipv4: &Value, ipv6: &Value, doh: &Value) -> Value {
    json!({
        "id": id,
        "name": name,
        "ipv4": join_ips(ipv4),
        "ipv6": join_ips(ipv6),
        "doh": doh.as_str().unwrap_or(""),
    })
}

/// Base presets in `PRESETS` order.
pub fn base_presets() -> Vec<Value> {
    let payload: Value = serde_json::from_str(BASE_PRESETS).unwrap_or(Value::Null);
    let mut result = Vec::new();
    if let Some(items) = payload.get("presets").and_then(Value::as_array) {
        for item in items {
            result.push(preset(
                item.get("id").map(python_str).unwrap_or_default().as_str(),
                item.get("name")
                    .map(python_str)
                    .unwrap_or_default()
                    .as_str(),
                item.get("ipv4").unwrap_or(&Value::Null),
                item.get("ipv6").unwrap_or(&Value::Null),
                item.get("doh").unwrap_or(&Value::Null),
            ));
        }
    }
    result
}

/// `ProcessManager._load_mod_dns_presets` + base presets.
pub fn presets(paths: &AppPaths) -> Vec<Value> {
    let mut result = base_presets();
    let mut seen: HashSet<String> = result
        .iter()
        .filter_map(|item| item.get("id").and_then(Value::as_str).map(str::to_string))
        .collect();
    let installed = read_json_value(&paths.installed_mods_path(), Value::Array(Vec::new()));
    let Some(items) = installed.as_array() else {
        return result;
    };
    for entry in items {
        if !entry.get("enabled").is_some_and(python_truthy) {
            continue;
        }
        let root = std::path::PathBuf::from(entry.get("path").map(python_str).unwrap_or_default());
        let file = root.join("utils").join("dns_manager.json");
        let raw = read_json_value(&file, Value::Array(Vec::new()));
        let Some(raw_items) = raw.as_array() else {
            continue;
        };
        for item in raw_items {
            let id = item
                .get("id")
                .map(python_str)
                .unwrap_or_default()
                .trim()
                .to_string();
            if id.is_empty() || !seen.insert(id.clone()) {
                continue;
            }
            result.push(preset(
                &id,
                item.get("name")
                    .map(python_str)
                    .filter(|name| !name.is_empty())
                    .unwrap_or_else(|| id.clone())
                    .as_str(),
                item.get("ipv4").unwrap_or(&Value::Null),
                item.get("ipv6").unwrap_or(&Value::Null),
                item.get("doh").unwrap_or(&Value::Null),
            ));
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn base_presets_are_exported() {
        let presets = base_presets();
        assert!(!presets.is_empty());
        assert!(presets.iter().any(|item| item["id"] == "cloudflare"));
        let cloudflare = presets
            .iter()
            .find(|item| item["id"] == "cloudflare")
            .unwrap();
        assert_eq!(cloudflare["ipv4"], "1.1.1.1, 1.0.0.1");
        assert_eq!(cloudflare["doh"], "https://cloudflare-dns.com/dns-query");
    }
}
