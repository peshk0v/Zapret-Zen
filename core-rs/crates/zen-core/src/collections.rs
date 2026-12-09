//! User list collections, ported from `FilesManager`.
//!
//! A collection (`domains`, `exclude_domains`, `all_ips`, `ips`) is the layered
//! base list (runtime + enabled mods, conflict-aware) with the user's
//! `file_overrides.json` on top. Writing a collection stores only the diff
//! against the base, so bundled updates keep flowing into the UI.

use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::time::SystemTime;

use serde_json::{Value, json};

use crate::error::{CoreError, Result};
use crate::jsonio::{
    python_str, python_truthy, read_json_value, read_text_lossy, string_array, write_json_pretty,
};
use crate::lists;
use crate::paths::AppPaths;

pub const COLLECTION_KINDS: [&str; 4] = ["domains", "exclude_domains", "all_ips", "ips"];

const PLACEHOLDER_VALUES: [&str; 2] = ["domain.example.abc", "203.0.113.113/32"];

/// `kind` -> `filename` inside `configs/`.
const COLLECTION_FILES: [(&str, &str); 4] = [
    ("domains", "list-general-user.txt"),
    ("exclude_domains", "list-exclude-user.txt"),
    ("all_ips", "ipset-all-user.txt"),
    ("ips", "ipset-exclude-user.txt"),
];

/// `kind` -> `filename` inside a `lists/` directory.
const COLLECTION_LIST_FILES: [(&str, &str); 4] = [
    ("domains", "list-general.txt"),
    ("exclude_domains", "list-exclude.txt"),
    ("all_ips", "ipset-all.txt"),
    ("ips", "ipset-exclude.txt"),
];

const CONFLICTING_KINDS: [(&str, &str); 4] = [
    ("domains", "exclude_domains"),
    ("exclude_domains", "domains"),
    ("all_ips", "ips"),
    ("ips", "all_ips"),
];

fn collection_filename(kind: &str) -> Option<&'static str> {
    COLLECTION_FILES
        .iter()
        .find(|(name, _)| *name == kind)
        .map(|(_, filename)| *filename)
}

fn list_filename(kind: &str) -> Option<&'static str> {
    COLLECTION_LIST_FILES
        .iter()
        .find(|(name, _)| *name == kind)
        .map(|(_, filename)| *filename)
}

fn opposite_kind(kind: &str) -> Option<&'static str> {
    CONFLICTING_KINDS
        .iter()
        .find(|(name, _)| *name == kind)
        .map(|(_, opposite)| *opposite)
}

fn is_domain_kind(kind: &str) -> bool {
    matches!(kind, "domains" | "exclude_domains")
}

fn is_ip_kind(kind: &str) -> bool {
    matches!(kind, "all_ips" | "ips")
}

fn is_placeholder(value: &str) -> bool {
    PLACEHOLDER_VALUES.contains(&value)
}

/// `FilesManager` collection logic bound to one paths object.
#[derive(Debug, Clone)]
pub struct Collections {
    paths: AppPaths,
    tg_proxy_host: String,
    /// Runtime pack directory under `runtime/` (`zapret-discord-youtube` on
    /// Windows, `zapret2-linux` on Linux). The Python `FilesManager` uses
    /// `platform.RUNTIME_PACK`, so the facade must pass the same value; the
    /// Windows pack stays the default for callers that only have paths.
    runtime_pack: String,
}

impl Collections {
    pub fn new(paths: AppPaths) -> Self {
        Self {
            paths,
            tg_proxy_host: String::new(),
            runtime_pack: crate::paths::WINDOWS_RUNTIME_PACK.to_string(),
        }
    }

    /// The TG proxy host is managed through the `ips` collection.
    pub fn with_tg_proxy_host(mut self, host: impl Into<String>) -> Self {
        self.tg_proxy_host = host.into();
        self
    }

    pub fn with_runtime_pack(mut self, pack: impl Into<String>) -> Self {
        let pack = pack.into();
        if !pack.trim().is_empty() {
            self.runtime_pack = pack;
        }
        self
    }

    fn runtime_lists_dir(&self) -> PathBuf {
        self.paths
            .runtime_dir
            .join(&self.runtime_pack)
            .join("lists")
    }

    /// Read the paths and the optional `settings` object from the facade's JSON.
    pub fn from_json(payload: &str) -> Result<Self> {
        let value: Value = serde_json::from_str(payload.trim_start_matches('\u{feff}'))
            .map_err(|error| CoreError::InvalidInput(format!("invalid paths JSON: {error}")))?;
        let paths: AppPaths = serde_json::from_value(value.clone())
            .map_err(|error| CoreError::InvalidInput(format!("invalid paths object: {error}")))?;
        let tg_proxy_host = value
            .get("settings")
            .and_then(|settings| settings.get("tg_proxy_host"))
            .map(python_str)
            .unwrap_or_default();
        let runtime_pack = value
            .get("runtime_pack")
            .or_else(|| {
                value
                    .get("settings")
                    .and_then(|settings| settings.get("runtime_pack"))
            })
            .map(python_str)
            .filter(|pack| !pack.trim().is_empty())
            .unwrap_or_else(|| crate::paths::WINDOWS_RUNTIME_PACK.to_string());
        Ok(Self {
            paths,
            tg_proxy_host,
            runtime_pack,
        })
    }

    pub fn paths(&self) -> &AppPaths {
        &self.paths
    }

    fn collection_path(&self, kind: &str) -> Result<PathBuf> {
        let filename = collection_filename(kind).ok_or_else(|| {
            CoreError::InvalidInput(format!("unsupported collection kind: {kind}"))
        })?;
        Ok(self.paths.configs_dir.join(filename))
    }

    fn ensure_collection_file(&self, kind: &str) -> Result<()> {
        let path = self.collection_path(kind)?;
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).map_err(|error| CoreError::io(parent, error))?;
        }
        if !path.exists() {
            std::fs::write(&path, "").map_err(|error| CoreError::io(&path, error))?;
        }
        Ok(())
    }

    fn merged_collection_path(kind: &str, lists_dir: &Path) -> PathBuf {
        lists_dir.join(list_filename(kind).unwrap_or("list-general.txt"))
    }

    fn enabled_mod_list_dirs(&self) -> Vec<PathBuf> {
        let installed =
            read_json_value(&self.paths.installed_mods_path(), Value::Array(Vec::new()));
        let mut result = Vec::new();
        for item in installed.as_array().map(Vec::as_slice).unwrap_or(&[]) {
            if item.get("source_type").and_then(Value::as_str) != Some("zapret_bundle") {
                continue;
            }
            if !item.get("enabled").is_some_and(python_truthy) {
                continue;
            }
            let raw = item.get("path").map(python_str).unwrap_or_default();
            let lists = PathBuf::from(raw).join("lists");
            if lists.exists() {
                result.push(lists);
            }
        }
        result
    }

    fn latest_merged_lists_dir(&self) -> Option<PathBuf> {
        let merged_root = &self.paths.merged_runtime_dir;
        if !merged_root.exists() {
            return None;
        }
        let visible = merged_root.join("zapret").join("lists");
        if visible.exists() {
            return Some(visible);
        }
        let mut candidates: Vec<(PathBuf, SystemTime)> = Vec::new();
        if let Ok(entries) = std::fs::read_dir(merged_root) {
            for entry in entries.flatten() {
                let name = entry.file_name().to_string_lossy().into_owned();
                let path = entry.path();
                let lists = path.join("lists");
                if name.starts_with("active_zapret") && path.is_dir() && lists.exists() {
                    let modified = path
                        .metadata()
                        .and_then(|metadata| metadata.modified())
                        .unwrap_or(SystemTime::UNIX_EPOCH);
                    candidates.push((lists, modified));
                }
            }
        }
        candidates.sort_by(|left, right| right.1.cmp(&left.1).then_with(|| right.0.cmp(&left.0)));
        if let Some((lists, _)) = candidates.into_iter().next() {
            return Some(lists);
        }
        let materialized = merged_root.join("_materialized_lists").join("lists");
        if materialized.exists() {
            return Some(materialized);
        }
        None
    }

    fn collection_source_paths(&self, kind: &str) -> Result<Vec<PathBuf>> {
        self.ensure_collection_file(kind)?;
        let mut sources = Vec::new();
        if let Some(merged_lists) = self.latest_merged_lists_dir() {
            let path = Self::merged_collection_path(kind, &merged_lists);
            if path.exists() {
                sources.push(path);
            }
        } else {
            let runtime_lists = self.runtime_lists_dir();
            let path = Self::merged_collection_path(kind, &runtime_lists);
            if path.exists() {
                sources.push(path);
            }
            for mod_lists in self.enabled_mod_list_dirs() {
                let path = Self::merged_collection_path(kind, &mod_lists);
                if path.exists() {
                    sources.push(path);
                }
            }
        }
        let user_path = self.collection_path(kind)?;
        if user_path.exists() {
            sources.push(user_path);
        }
        Ok(sources)
    }

    fn read_base_collection_values(&self, kind: &str) -> Result<Vec<String>> {
        if let Some(values) = self.read_layered_base_without_merged_runtime(kind)? {
            return Ok(values);
        }
        let user_path = self.collection_path(kind)?;
        let mut values = Vec::new();
        let mut seen = HashSet::new();
        for path in self.collection_source_paths(kind)? {
            if path == user_path {
                continue;
            }
            let text = read_text_lossy(&path)?;
            for raw in text.lines() {
                let value = raw.trim();
                if value.is_empty()
                    || value.starts_with('#')
                    || is_placeholder(value)
                    || seen.contains(value)
                {
                    continue;
                }
                seen.insert(value.to_string());
                values.push(value.to_string());
            }
        }
        Ok(values)
    }

    fn read_layered_base_without_merged_runtime(&self, kind: &str) -> Result<Option<Vec<String>>> {
        let Some(opposite) = opposite_kind(kind) else {
            return Ok(None);
        };
        let mut layers = Vec::new();
        let runtime_lists = self.runtime_lists_dir();
        if runtime_lists.exists() {
            layers.push(runtime_lists);
        }
        layers.extend(self.enabled_mod_list_dirs());

        let mut current_values = Vec::new();
        let mut opposite_values = Vec::new();
        let mut current_seen = HashSet::new();
        let mut opposite_seen = HashSet::new();
        for layer in layers {
            Self::apply_layered_collection_values(
                kind,
                &Self::merged_collection_path(kind, &layer),
                &mut current_values,
                &mut current_seen,
                &mut opposite_values,
                &mut opposite_seen,
            )?;
            Self::apply_layered_collection_values(
                opposite,
                &Self::merged_collection_path(opposite, &layer),
                &mut opposite_values,
                &mut opposite_seen,
                &mut current_values,
                &mut current_seen,
            )?;
        }
        Ok(Some(current_values))
    }

    fn apply_layered_collection_values(
        kind: &str,
        path: &Path,
        primary_values: &mut Vec<String>,
        primary_seen: &mut HashSet<String>,
        opposite_values: &mut Vec<String>,
        opposite_seen: &mut HashSet<String>,
    ) -> Result<()> {
        if !path.exists() {
            return Ok(());
        }
        let text = read_text_lossy(path)?;
        for raw in text.lines() {
            let value = raw.trim();
            if value.is_empty() || value.starts_with('#') || is_placeholder(value) {
                continue;
            }
            let normalized = Self::normalize_collection_values(kind, &[value.to_string()]);
            let Some(item) = normalized.into_iter().next() else {
                continue;
            };
            if opposite_seen.remove(&item) {
                opposite_values.retain(|entry| entry != &item);
            }
            if primary_seen.insert(item.clone()) {
                primary_values.push(item);
            }
        }
        Ok(())
    }

    fn read_overrides(&self) -> Value {
        let raw = read_json_value(
            &self.paths.overrides_path(),
            Value::Object(Default::default()),
        );
        let mut result = serde_json::Map::new();
        let Some(object) = raw.as_object() else {
            return Value::Object(result);
        };
        for (key, value) in object {
            if !value.is_object() {
                continue;
            }
            let added: Vec<String> = string_array(value.get("added"))
                .into_iter()
                .map(|item| item.trim().to_string())
                .filter(|item| !item.is_empty())
                .collect();
            let removed: Vec<String> = string_array(value.get("removed"))
                .into_iter()
                .map(|item| item.trim().to_string())
                .filter(|item| !item.is_empty())
                .collect();
            result.insert(key.clone(), json!({"added": added, "removed": removed}));
        }
        Value::Object(result)
    }

    fn write_overrides(&self, overrides: &Value) -> Result<()> {
        write_json_pretty(&self.paths.overrides_path(), overrides)
    }

    fn override_lists(&self, overrides: &Value, kind: &str) -> (Vec<String>, Vec<String>) {
        let value = overrides.get(kind).cloned().unwrap_or(Value::Null);
        let added: Vec<String> = string_array(value.get("added"))
            .into_iter()
            .map(|item| item.trim().to_string())
            .filter(|item| !item.is_empty())
            .collect();
        let removed: Vec<String> = string_array(value.get("removed"))
            .into_iter()
            .map(|item| item.trim().to_string())
            .filter(|item| !item.is_empty())
            .collect();
        (added, removed)
    }

    fn set_override(
        &self,
        overrides: &mut Value,
        kind: &str,
        added: Vec<String>,
        removed: Vec<String>,
    ) {
        let entry = json!({"added": added, "removed": removed});
        if let Some(object) = overrides.as_object_mut() {
            object.insert(kind.to_string(), entry);
        } else {
            *overrides = Value::Object(Default::default());
            if let Some(object) = overrides.as_object_mut() {
                object.insert(kind.to_string(), entry);
            }
        }
    }

    fn materialize_user_collection(&self, kind: &str) -> Result<()> {
        let path = self.collection_path(kind)?;
        self.ensure_collection_file(kind)?;
        let overrides = self.read_overrides();
        let (added, _) = self.override_lists(&overrides, kind);
        let content = Self::normalize_collection_values(kind, &added);
        lists::write_list_lines(&path, &content)
    }

    /// Normalize user input for `kind` (`FilesManager.normalize_collection_values`).
    pub fn normalize_collection_values(kind: &str, values: &[String]) -> Vec<String> {
        let mut normalized = Vec::new();
        let mut seen = HashSet::new();
        for raw in values {
            let mut value = raw.trim().to_string();
            if value.is_empty() {
                continue;
            }
            if is_domain_kind(kind) {
                value = lists::normalize_domain(&value);
            } else if is_ip_kind(kind) {
                value = lists::normalize_ip(&value);
            }
            if value.is_empty() || !seen.insert(value.clone()) {
                continue;
            }
            normalized.push(value);
        }
        normalized
    }

    fn split_raw_values(raw_text: &str) -> Vec<String> {
        raw_text
            .split(|character: char| {
                character.is_whitespace() || character == ',' || character == ';'
            })
            .filter(|part| !part.is_empty())
            .map(str::to_string)
            .collect()
    }

    fn managed_collection_values(&self, kind: &str) -> Vec<String> {
        if kind != "ips" || self.tg_proxy_host.trim().is_empty() {
            return Vec::new();
        }
        let normalized = lists::normalize_ip(self.tg_proxy_host.trim());
        if normalized.is_empty() {
            Vec::new()
        } else {
            vec![normalized]
        }
    }

    pub fn is_managed_collection_value(&self, kind: &str, value: &str) -> bool {
        let normalized = value.trim();
        self.managed_collection_values(kind)
            .iter()
            .any(|item| item == normalized)
    }

    /// Layered base + overrides; managed values (the tg-proxy host) come first.
    pub fn read_collection(&self, kind: &str) -> Result<Vec<String>> {
        let _ = collection_filename(kind).ok_or_else(|| {
            CoreError::InvalidInput(format!("unsupported collection kind: {kind}"))
        })?;
        let base = self.read_base_collection_values(kind)?;
        let overrides = self.read_overrides();
        let (added, removed) = self.override_lists(&overrides, kind);
        let removed = Self::normalize_collection_values(kind, &removed);
        let added = Self::normalize_collection_values(kind, &added);

        let mut values: Vec<String> = Vec::new();
        let mut seen = HashSet::new();
        for item in base {
            if removed.contains(&item) || !seen.insert(item.clone()) {
                continue;
            }
            values.push(item);
        }
        for item in added {
            if seen.insert(item.clone()) {
                values.push(item);
            }
        }
        for item in self.managed_collection_values(kind) {
            if seen.insert(item.clone()) {
                values.insert(0, item);
            }
        }
        Ok(values)
    }

    /// Persist a full collection as a diff against the base lists.
    pub fn write_collection(&self, kind: &str, values: &[String]) -> Result<Vec<String>> {
        let managed = self.managed_collection_values(kind);
        let normalized: Vec<String> = Self::normalize_collection_values(kind, values)
            .into_iter()
            .filter(|item| !managed.contains(item))
            .collect();
        let base = self.read_base_collection_values(kind)?;
        let normalized_set: HashSet<&String> = normalized.iter().collect();
        let base_set: HashSet<&String> = base.iter().collect();
        let added: Vec<String> = normalized
            .iter()
            .filter(|item| !base_set.contains(item))
            .cloned()
            .collect();
        let removed_candidates: Vec<String> = base
            .iter()
            .filter(|item| !normalized_set.contains(item))
            .cloned()
            .collect();
        let removed: Vec<String> = Self::normalize_collection_values(kind, &removed_candidates)
            .into_iter()
            .filter(|item| !managed.contains(item))
            .collect();

        let mut overrides = self.read_overrides();
        self.set_override(&mut overrides, kind, added, removed);
        self.write_overrides(&overrides)?;
        self.materialize_user_collection(kind)?;
        self.read_collection(kind)
    }

    pub fn add_collection_values(&self, kind: &str, raw_text: &str) -> Result<Vec<String>> {
        let incoming = Self::normalize_collection_values(kind, &Self::split_raw_values(raw_text));
        if incoming.is_empty() {
            return self.read_collection(kind);
        }
        let base_set: HashSet<String> = self
            .read_base_collection_values(kind)?
            .into_iter()
            .collect();
        let mut overrides = self.read_overrides();
        let (raw_added, raw_removed) = self.override_lists(&overrides, kind);
        let mut added = Self::normalize_collection_values(kind, &raw_added);
        let mut removed = Self::normalize_collection_values(kind, &raw_removed);
        let mut added_seen: HashSet<String> = added.iter().cloned().collect();
        let mut removed_seen: HashSet<String> = removed.iter().cloned().collect();
        for value in incoming {
            if removed_seen.remove(&value) {
                removed.retain(|item| item != &value);
            }
            if !base_set.contains(&value) && added_seen.insert(value.clone()) {
                added.push(value);
            }
        }
        self.set_override(&mut overrides, kind, added, removed);
        self.write_overrides(&overrides)?;
        self.materialize_user_collection(kind)?;
        self.read_collection(kind)
    }

    pub fn remove_collection_value(&self, kind: &str, value: &str) -> Result<Vec<String>> {
        if self.is_managed_collection_value(kind, value) {
            return self.read_collection(kind);
        }
        let normalized = Self::normalize_collection_values(kind, &[value.to_string()]);
        let Some(item) = normalized.into_iter().next() else {
            return self.read_collection(kind);
        };
        let base_set: HashSet<String> = self
            .read_base_collection_values(kind)?
            .into_iter()
            .collect();
        let mut overrides = self.read_overrides();
        let (raw_added, raw_removed) = self.override_lists(&overrides, kind);
        let mut added = Self::normalize_collection_values(kind, &raw_added);
        let mut removed = Self::normalize_collection_values(kind, &raw_removed);
        if added.contains(&item) {
            added.retain(|entry| entry != &item);
        } else if base_set.contains(&item) && !removed.contains(&item) {
            removed.push(item);
        }
        self.set_override(&mut overrides, kind, added, removed);
        self.write_overrides(&overrides)?;
        self.materialize_user_collection(kind)?;
        self.read_collection(kind)
    }

    /// Drop every override and re-materialize the empty user files.
    pub fn reset_user_overrides(&self) -> Result<()> {
        self.write_overrides(&Value::Object(Default::default()))?;
        for kind in COLLECTION_KINDS {
            self.materialize_user_collection(kind)?;
        }
        Ok(())
    }

    /// Rebuild `merged_runtime/_materialized_lists/lists` from runtime + mods.
    pub fn rebuild_materialized_collections(&self) -> Result<()> {
        let materialized_root = self.paths.merged_runtime_dir.join("_materialized_lists");
        let lists_dir = materialized_root.join("lists");
        std::fs::create_dir_all(&lists_dir).map_err(|error| CoreError::io(&lists_dir, error))?;
        for kind in COLLECTION_KINDS {
            let values = self
                .read_layered_base_without_merged_runtime(kind)?
                .unwrap_or_default();
            let target = Self::merged_collection_path(kind, &lists_dir);
            lists::write_list_lines(&target, &values)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn domain_and_ip_normalization_follow_files_manager() {
        assert_eq!(
            Collections::normalize_collection_values(
                "domains",
                &[" HTTPS://WWW.Example.COM/x ".into(), "example.com".into()]
            ),
            vec!["example.com"]
        );
        assert_eq!(
            Collections::normalize_collection_values(
                "ips",
                &["localhost".into(), " 10.0.0.0/8 ".into(), "bad!".into()]
            ),
            vec!["127.0.0.1", "10.0.0.0/8"]
        );
    }

    #[test]
    fn raw_values_split_on_whitespace_and_separators() {
        assert_eq!(
            Collections::split_raw_values("a.com, b.com;c.com\nd.com"),
            vec!["a.com", "b.com", "c.com", "d.com"]
        );
    }

    #[test]
    fn unknown_kind_is_rejected() {
        let collections = Collections::new(AppPaths::portable("/tmp/zen"));
        assert!(collections.read_collection("nope").is_err());
    }
}
