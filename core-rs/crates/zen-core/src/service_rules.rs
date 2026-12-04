//! Service presets and their list/hosts contributions.
//!
//! Only the data *shape* and the merge algorithm live here. The catalogue itself
//! (30+ presets with Russian/English copy) stays in Python until stage 4, where
//! it is exported to `core-rs/data/service_rules.json` and loaded by the core.

use serde::{Deserialize, Serialize};

pub const ALWAYS_APPLY_SERVICE_IDS: [&str; 2] = ["cloudflare", "clouds"];

/// One preset's contribution to the merged zapret runtime.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct ServiceRule {
    pub id: String,
    #[serde(default)]
    pub list_general: Vec<String>,
    #[serde(default)]
    pub list_exclude: Vec<String>,
    #[serde(default)]
    pub list_google: Vec<String>,
    #[serde(default)]
    pub ipset_all: Vec<String>,
    #[serde(default)]
    pub ipset_exclude: Vec<String>,
    #[serde(default)]
    pub hosts: Vec<String>,
    /// Extra `--key=value` arguments appended to the winws2 command line.
    #[serde(default)]
    pub zapret2_args: Vec<String>,
    /// Extra list files: `(filename, lines)`.
    #[serde(default)]
    pub extra_lists: Vec<(String, Vec<String>)>,
}

impl ServiceRule {
    pub fn list_for(&self, filename: &str) -> &[String] {
        match filename {
            "list-general.txt" => &self.list_general,
            "list-exclude.txt" => &self.list_exclude,
            "list-google.txt" => &self.list_google,
            "ipset-all.txt" => &self.ipset_all,
            "ipset-exclude.txt" => &self.ipset_exclude,
            _ => &[],
        }
    }
}

/// Ids that must always be applied, in insertion order, without duplicates.
pub fn effective_service_ids(selected: &[String]) -> Vec<String> {
    let mut result: Vec<String> = ALWAYS_APPLY_SERVICE_IDS
        .iter()
        .map(|id| id.to_string())
        .collect();
    for id in selected {
        let trimmed = id.trim();
        if !trimmed.is_empty() && !result.iter().any(|item| item == trimmed) {
            result.push(trimmed.to_string());
        }
    }
    result
}

/// Collect list entries for `filename` from the effective selection.
pub fn collect_list_entries(
    selected: &[String],
    rules: &[ServiceRule],
    filename: &str,
) -> Vec<String> {
    let mut entries = Vec::new();
    for id in effective_service_ids(selected) {
        let Some(rule) = rules.iter().find(|rule| rule.id == id) else {
            continue;
        };
        for entry in rule.list_for(filename) {
            if !entries.contains(entry) {
                entries.push(entry.clone());
            }
        }
    }
    entries
}

/// Collect `zapret2_args` extensions, keeping each distinct segment once and
/// substituting `{lists}` with the runtime lists directory.
pub fn collect_command_extensions(
    selected: &[String],
    rules: &[ServiceRule],
    lists_dir: &str,
) -> Vec<String> {
    let mut segments: Vec<Vec<String>> = Vec::new();
    for id in selected {
        let Some(rule) = rules.iter().find(|rule| &rule.id == id) else {
            continue;
        };
        if rule.zapret2_args.is_empty() || segments.contains(&rule.zapret2_args) {
            continue;
        }
        segments.push(rule.zapret2_args.clone());
    }
    segments
        .into_iter()
        .flatten()
        .map(|arg| arg.replace("{lists}", lists_dir))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rule(id: &str, general: &[&str], args: &[&str]) -> ServiceRule {
        ServiceRule {
            id: id.into(),
            list_general: general.iter().map(|item| item.to_string()).collect(),
            zapret2_args: args.iter().map(|item| item.to_string()).collect(),
            ..Default::default()
        }
    }

    #[test]
    fn always_apply_ids_are_prepended_once() {
        let ids = effective_service_ids(&["youtube".into(), "clouds".into()]);
        assert_eq!(ids, vec!["cloudflare", "clouds", "youtube"]);
    }

    #[test]
    fn collects_entries_in_selection_order() {
        let rules = vec![
            rule("cloudflare", &["cf.example"], &[]),
            rule("youtube", &["yt.example"], &[]),
        ];
        let entries = collect_list_entries(&["youtube".into()], &rules, "list-general.txt");
        assert_eq!(entries, vec!["cf.example", "yt.example"]);
    }

    #[test]
    fn command_extensions_are_deduped_and_expanded() {
        let rules = vec![
            rule("a", &[], &["--hostlist={lists}a.txt"]),
            rule("b", &[], &["--hostlist={lists}a.txt"]),
        ];
        let args = collect_command_extensions(&["a".into(), "b".into()], &rules, r"C:\lists");
        assert_eq!(args, vec![r"--hostlist=C:\listsa.txt"]);
    }
}
