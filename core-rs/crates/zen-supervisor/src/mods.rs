//! `ModsManager` editing operations: create/update/remove, the file editor,
//! ordering, emoji, enable/disable and declared-settings application.
//!
//! Network operations (installing Zapret-Mods bundles and GitHub imports) still
//! live in the Python runtime; this module deliberately keeps `installed_mods`
//! compatible with those paths by editing the same JSON file and `mod.json`.

use std::collections::{BTreeMap, HashSet};
use std::path::{Path, PathBuf};

use serde_json::{Value, json};
use zen_core::jsonio::{python_str, python_truthy, read_json_value, write_json_pretty};
use zen_core::mods;

use crate::protocol::ActionError;
use crate::supervisor::Supervisor;

const METADATA_FILENAME: &str = "mod.json";
const UNKNOWN_AUTHOR: &str = "неизвестен";
const ALLOWED_MOD_SUFFIXES: [&str; 5] = [".txt", ".ps1", ".bat", ".json", ".lua"];
const EMOJI_CHOICES: [&str; 12] = [
    "✨", "🪄", "🔥", "⚡", "🧩", "🎮", "🌐", "🛡️", "🚀", "💎", "📦", "🧪",
];

pub(crate) fn emoji_for(name: &str) -> String {
    let index = name
        .bytes()
        .fold(0usize, |acc, byte| acc.wrapping_add(byte as usize))
        % EMOJI_CHOICES.len();
    EMOJI_CHOICES[index].to_string()
}

pub(crate) fn string_field(value: &Value, key: &str) -> String {
    value.get(key).map(python_str).unwrap_or_default()
}

pub(crate) fn path_string(path: &Path) -> String {
    path.to_string_lossy().into_owned()
}

pub(crate) fn metadata_text(entry: &Value) -> String {
    serde_json::to_string_pretty(&mods::metadata_payload(entry, None)).unwrap_or_default()
}

impl Supervisor {
    pub(crate) fn installed_mods_raw(&self) -> Vec<Value> {
        // `installed_mods_payload` performs auto-registration as a side effect.
        let _ = self.installed_mods_payload();
        read_json_value(&self.paths.installed_mods_path(), Value::Array(Vec::new()))
            .as_array()
            .cloned()
            .unwrap_or_default()
            .into_iter()
            .filter(Value::is_object)
            .collect()
    }

    pub(crate) fn write_installed_mods(&self, items: &[Value]) -> Result<(), ActionError> {
        write_json_pretty(
            &self.paths.installed_mods_path(),
            &Value::Array(items.to_vec()),
        )
        .map_err(|error| ActionError::new(error.to_string()))
    }

    pub(crate) fn find_installed_mod(&self, mod_id: &str) -> Option<Value> {
        self.installed_mods_raw()
            .into_iter()
            .find(|item| string_field(item, "id") == mod_id)
    }

    pub(crate) fn mod_root(&self, mod_id: &str) -> Result<PathBuf, ActionError> {
        let entry = self
            .find_installed_mod(mod_id)
            .ok_or_else(|| ActionError::new(format!("Modification not found: {mod_id}")))?;
        let root = PathBuf::from(string_field(&entry, "path"));
        if !root.exists() {
            return Err(ActionError::new(format!(
                "Modification path not found: {}",
                root.display()
            )));
        }
        Ok(root)
    }

    /// `_safe_mod_file`: extension allowlist, no absolute/`..` paths, no escape
    /// from the mod directory.
    fn safe_mod_file(
        root: &Path,
        relative_path: &str,
        must_exist: bool,
    ) -> Result<PathBuf, ActionError> {
        let relative = relative_path.trim().replace('\\', "/");
        let candidate = Path::new(&relative);
        let supported = candidate
            .extension()
            .and_then(|extension| extension.to_str())
            .map(|extension| format!(".{}", extension.to_lowercase()))
            .is_some_and(|suffix| ALLOWED_MOD_SUFFIXES.contains(&suffix.as_str()));
        if !supported
            || candidate
                .file_name()
                .and_then(|name| name.to_str())
                .is_some_and(|name| name.eq_ignore_ascii_case(METADATA_FILENAME))
        {
            return Err(ActionError::new(
                "Modification files can only be .txt, .ps1, .bat, or .lua.",
            ));
        }
        if relative.is_empty()
            || relative.starts_with('/')
            || candidate
                .components()
                .any(|component| component == std::path::Component::ParentDir)
        {
            return Err(ActionError::new("Invalid modification file path."));
        }
        let resolved_root = std::fs::canonicalize(root).unwrap_or_else(|_| root.to_path_buf());
        let target = resolved_root.join(&relative);
        let resolved_target = if target.exists() {
            std::fs::canonicalize(&target).unwrap_or_else(|_| target.clone())
        } else {
            target.clone()
        };
        if !resolved_target.starts_with(&resolved_root) {
            return Err(ActionError::new(
                "Modification file path escapes the mod folder.",
            ));
        }
        if must_exist && !resolved_target.exists() {
            return Err(ActionError::new(format!(
                "Modification file not found: {relative}"
            )));
        }
        Ok(resolved_target)
    }

    /// `ModsManager.list_files`.
    pub fn list_mod_files(&self, mod_id: &str) -> Result<Vec<Value>, ActionError> {
        let root = self.mod_root(mod_id)?;
        let mut records = Vec::new();
        collect_mod_files(&root, &root, &mut records);
        records.sort_by_key(|record| {
            record
                .get("path")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_lowercase()
        });
        Ok(records)
    }

    /// `backend_worker._handle_load_mod_editor`.
    pub fn load_mod_editor(&self, mod_id: &str) -> Result<Value, ActionError> {
        let entry = self
            .find_installed_mod(mod_id)
            .ok_or_else(|| ActionError::new(format!("Modification not found: {mod_id}")))?;
        Ok(json!({
            "mod": entry,
            "files": self.list_mod_files(mod_id)?,
        }))
    }

    pub fn read_mod_file(&self, mod_id: &str, path: &str) -> Result<Value, ActionError> {
        let root = self.mod_root(mod_id)?;
        let target = Self::safe_mod_file(&root, path, true)?;
        let content = std::fs::read(&target)
            .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
            .unwrap_or_default();
        Ok(json!({"mod_id": mod_id, "path": path, "content": content}))
    }

    pub(crate) fn refresh_general_scripts(&self, mod_id: &str) -> Result<(), ActionError> {
        let root = self.mod_root(mod_id)?;
        let mut scripts: Vec<String> = std::fs::read_dir(&root)
            .map(|entries| {
                entries
                    .flatten()
                    .filter_map(|entry| {
                        let path = entry.path();
                        let name = path.file_name()?.to_str()?.to_string();
                        let lowered = name.to_ascii_lowercase();
                        (path.is_file()
                            && lowered.ends_with(".bat")
                            && !lowered.starts_with("service"))
                        .then_some(name)
                    })
                    .collect()
            })
            .unwrap_or_default();
        scripts.sort();
        let mut items = self.installed_mods_raw();
        for item in &mut items {
            if string_field(item, "id") == mod_id {
                if let Some(object) = item.as_object_mut() {
                    object.insert("general_scripts".into(), json!(scripts));
                }
            }
        }
        self.write_installed_mods(&items)
    }

    pub fn write_mod_file(
        &mut self,
        mod_id: &str,
        path: &str,
        content: &str,
    ) -> Result<Value, ActionError> {
        let root = self.mod_root(mod_id)?;
        let target = Self::safe_mod_file(&root, path, false)?;
        if let Some(parent) = target.parent() {
            std::fs::create_dir_all(parent)?;
        }
        std::fs::write(&target, content)?;
        self.refresh_general_scripts(mod_id)?;
        self.rebuild_merge()?;
        Ok(json!({"mod_id": mod_id, "path": path, "files": self.list_mod_files(mod_id)?}))
    }

    pub fn delete_mod_file(&mut self, mod_id: &str, path: &str) -> Result<Value, ActionError> {
        let root = self.mod_root(mod_id)?;
        let target = Self::safe_mod_file(&root, path, true)?;
        std::fs::remove_file(&target)?;
        self.refresh_general_scripts(mod_id)?;
        self.rebuild_merge()?;
        Ok(json!({"mod_id": mod_id, "files": self.list_mod_files(mod_id)?}))
    }

    pub fn create_mod(
        &mut self,
        name: &str,
        description: &str,
        author: &str,
    ) -> Result<Value, ActionError> {
        let name = name.trim();
        let name = if name.is_empty() { "Custom mod" } else { name };
        let id = mods::unique_mod_id(name, &zen_core::time::utc_now().compact_stamp());
        let root = self.paths.mods_dir.join(&id);
        std::fs::create_dir_all(root.join("lists"))?;
        std::fs::create_dir_all(root.join("utils"))?;
        std::fs::write(root.join("lists").join("list-general.txt"), "")?;
        let author = author.trim();
        let entry = json!({
            "id": id,
            "version": zen_core::time::utc_now().date(),
            "path": path_string(&root),
            "name": if name.is_empty() { id.clone() } else { name.to_string() },
            "author": if author.is_empty() { UNKNOWN_AUTHOR } else { author },
            "description": description.trim(),
            "source_url": "",
            "enabled": false,
            "source_type": "zapret_bundle",
            "general_scripts": [],
            "emoji": emoji_for(name),
            "installed_at": zen_core::time::utc_now().isoformat(),
        });
        let mut items = self.installed_mods_raw();
        items.insert(0, entry.clone());
        self.write_installed_mods(&items)?;
        std::fs::write(root.join(METADATA_FILENAME), metadata_text(&entry))?;
        Ok(entry)
    }

    pub fn update_mod_metadata(
        &mut self,
        mod_id: &str,
        name: &str,
        description: &str,
        author: &str,
        version: &str,
    ) -> Result<Value, ActionError> {
        let mut items = self.installed_mods_raw();
        let mut updated = None;
        for item in &mut items {
            if string_field(item, "id") != mod_id {
                continue;
            }
            let current_name = string_field(item, "name");
            let current_author = string_field(item, "author");
            let current_version = string_field(item, "version");
            let object = item
                .as_object_mut()
                .ok_or_else(|| ActionError::new("installed mod is not an object"))?;
            let name = name.trim();
            let author = author.trim();
            let version = version.trim();
            object.insert(
                "name".into(),
                json!(if !name.is_empty() {
                    name.to_string()
                } else if !current_name.is_empty() {
                    current_name
                } else {
                    mod_id.to_string()
                }),
            );
            object.insert("description".into(), json!(description.trim()));
            object.insert(
                "author".into(),
                json!(if !author.is_empty() {
                    author.to_string()
                } else if !current_author.is_empty() {
                    current_author
                } else {
                    UNKNOWN_AUTHOR.to_string()
                }),
            );
            object.insert(
                "version".into(),
                json!(if !version.is_empty() {
                    version.to_string()
                } else if !current_version.is_empty() {
                    current_version
                } else {
                    zen_core::time::utc_now().date()
                }),
            );
            updated = Some(item.clone());
            break;
        }
        let entry =
            updated.ok_or_else(|| ActionError::new(format!("Modification not found: {mod_id}")))?;
        self.write_installed_mods(&items)?;
        let root = PathBuf::from(string_field(&entry, "path"));
        if root.exists() {
            std::fs::write(root.join(METADATA_FILENAME), metadata_text(&entry))?;
        }
        Ok(entry)
    }

    pub fn move_mod(&mut self, mod_id: &str, direction: i32) -> Result<(), ActionError> {
        let mut items = self.installed_mods_raw();
        let index = items
            .iter()
            .position(|item| string_field(item, "id") == mod_id);
        let Some(index) = index else {
            return Ok(());
        };
        let target = (index as i32 + direction).clamp(0, items.len() as i32 - 1) as usize;
        if target != index {
            let item = items.remove(index);
            items.insert(target, item);
            self.write_installed_mods(&items)?;
            self.rebuild_merge()?;
        }
        Ok(())
    }

    pub fn set_mod_emoji(&mut self, mod_id: &str, emoji: &str) -> Result<(), ActionError> {
        let emoji = emoji.trim();
        if emoji.is_empty() {
            return Ok(());
        }
        let mut items = self.installed_mods_raw();
        for item in &mut items {
            if string_field(item, "id") == mod_id {
                if let Some(object) = item.as_object_mut() {
                    object.insert("emoji".into(), json!(emoji));
                }
            }
        }
        self.write_installed_mods(&items)
    }

    pub fn remove_mod(&mut self, mod_id: &str) -> Result<(), ActionError> {
        let items: Vec<Value> = self
            .installed_mods_raw()
            .into_iter()
            .filter(|item| string_field(item, "id") != mod_id)
            .collect();
        self.write_installed_mods(&items)?;
        let root = self.paths.mods_dir.join(mod_id);
        if root.exists() {
            self.backup_directory(&root, "pre-remove-mod")?;
            std::fs::remove_dir_all(&root)?;
        }
        self.rebuild_merge()?;
        Ok(())
    }

    /// `export_mod`: write a ZIP with the supported bundle files and `mod.json`.
    pub fn export_mod(&self, mod_id: &str, target: &str) -> Result<PathBuf, ActionError> {
        let entry = self
            .find_installed_mod(mod_id)
            .ok_or_else(|| ActionError::new(format!("Modification not found: {mod_id}")))?;
        let root = PathBuf::from(string_field(&entry, "path"));
        if !root.exists() {
            return Err(ActionError::new(format!(
                "Modification path not found: {}",
                root.display()
            )));
        }
        let mut destination = PathBuf::from(target);
        if destination
            .extension()
            .and_then(|extension| extension.to_str())
            .is_some_and(|extension| extension.eq_ignore_ascii_case("zip"))
        {
            if let Some(parent) = destination.parent() {
                std::fs::create_dir_all(parent)?;
            }
        } else {
            std::fs::create_dir_all(&destination)?;
            let version = {
                let value = string_field(&entry, "version");
                if value.is_empty() {
                    "0.1.0".to_string()
                } else {
                    value
                }
            };
            destination = destination.join(format!("{mod_id}-{version}.zip"));
        }
        let mut files: Vec<(String, Vec<u8>)> = Vec::new();
        collect_export_files(&root, &root, &mut files);
        files.push((
            METADATA_FILENAME.to_string(),
            metadata_text(&entry).into_bytes(),
        ));
        zen_platform::archive::write_zip(&destination, &files)
            .map_err(|error| ActionError::new(error.to_string()))?;
        Ok(destination)
    }

    fn write_mod_scoped_settings(
        &self,
        mod_id: &str,
        overrides: &BTreeMap<String, Value>,
    ) -> Result<(), ActionError> {
        let path = self.paths.data_dir.join("mod_settings.json");
        let mut root = match read_json_value(&path, Value::Null) {
            Value::Object(map) => map,
            _ => serde_json::Map::new(),
        };
        let mut values = serde_json::Map::new();
        for (key, value) in overrides {
            values.insert(key.clone(), value.clone());
        }
        root.insert(mod_id.to_string(), Value::Object(values));
        write_json_pretty(&path, &Value::Object(root))
            .map_err(|error| ActionError::new(error.to_string()))?;
        Ok(())
    }

    /// `apply_declared_settings`: store manifest settings in a mod-scoped
    /// container without touching the shared/default profile or live settings.
    pub(crate) fn apply_declared_settings(&mut self, mod_id: &str) -> Result<bool, ActionError> {
        let root = self.mod_root(mod_id)?;
        let metadata = std::fs::read(root.join(METADATA_FILENAME))
            .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
            .ok()
            .and_then(|text| {
                serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')).ok()
            })
            .unwrap_or(Value::Null);
        let overrides = mods::declared_settings(&metadata);
        if overrides.is_empty() {
            return Ok(false);
        }
        self.write_mod_scoped_settings(mod_id, &overrides)?;
        Ok(true)
    }

    /// `_check_mod_welcome`: stash the manifest welcome text for the UI.
    pub(crate) fn check_mod_welcome(&mut self, mod_id: &str) -> Result<(), ActionError> {
        let Ok(root) = self.mod_root(mod_id) else {
            return Ok(());
        };
        let metadata = std::fs::read(root.join(METADATA_FILENAME))
            .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
            .ok()
            .and_then(|text| {
                serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')).ok()
            })
            .unwrap_or(Value::Null);
        let welcome = metadata
            .get("welcome")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        if welcome.is_empty() {
            return Ok(());
        }
        let name = metadata
            .get("name")
            .map(python_str)
            .filter(|name| !name.is_empty())
            .unwrap_or_else(|| mod_id.to_string());
        self.settings.update(|settings| {
            settings
                .pending_mod_welcome
                .insert("mod_name".into(), name.clone());
            settings
                .pending_mod_welcome
                .insert("text".into(), welcome.clone());
        })?;
        Ok(())
    }

    /// `update_mod_config`: save mod-specific domains and declared settings
    /// into `mod.json` (and the mod-scoped settings container).  Domains are
    /// normalized with the same Rust validator used by the smart autoselect
    /// pipeline, so invalid entries are rejected instead of silently stored.
    pub fn update_mod_config(
        &mut self,
        mod_id: &str,
        domains: Option<Vec<String>>,
        settings: Option<&serde_json::Map<String, Value>>,
    ) -> Result<Value, ActionError> {
        let root = self.mod_root(mod_id)?;
        let metadata_path = root.join(METADATA_FILENAME);
        let mut metadata = std::fs::read(&metadata_path)
            .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
            .ok()
            .and_then(|text| {
                serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')).ok()
            })
            .filter(Value::is_object)
            .unwrap_or_else(|| json!({}));
        let object = metadata
            .as_object_mut()
            .ok_or_else(|| ActionError::new("Modification metadata is not an object."))?;

        if let Some(raw_domains) = domains {
            let mut normalized: Vec<String> = Vec::new();
            let mut seen: HashSet<String> = HashSet::new();
            let mut invalid: Vec<String> = Vec::new();
            for raw in raw_domains {
                let trimmed = raw.trim();
                if trimmed.is_empty() {
                    continue;
                }
                let host = zen_core::smart_select::normalize_domain(
                    trimmed.trim_start_matches("*.").trim_end_matches('.'),
                );
                if host.is_empty() {
                    if !invalid.iter().any(|item| item == trimmed) {
                        invalid.push(trimmed.to_string());
                    }
                    continue;
                }
                if seen.insert(host.clone()) {
                    normalized.push(host);
                }
            }
            if !invalid.is_empty() {
                return Err(ActionError::new(format!(
                    "Invalid domains: {}",
                    invalid.join(", ")
                )));
            }
            object.insert("domains".into(), json!(normalized));
        }

        if let Some(raw_settings) = settings {
            let mut existing = object
                .get("settings")
                .and_then(Value::as_object)
                .cloned()
                .unwrap_or_default();
            let mut applied: Vec<(String, Value)> = Vec::new();
            for (raw_key, raw_value) in raw_settings {
                let trimmed_key = raw_key.trim();
                if trimmed_key.is_empty() {
                    continue;
                }
                let canonical = mods::resolve_setting_alias(trimmed_key);
                let Some(normalized) = mods::normalize_mod_setting(canonical, raw_value) else {
                    return Err(ActionError::new(format!(
                        "Invalid or unsupported setting: {trimmed_key}"
                    )));
                };
                existing.retain(|key, _| mods::resolve_setting_alias(key.trim()) != canonical);
                existing.insert(canonical.to_string(), normalized.clone());
                applied.push((canonical.to_string(), normalized));
            }
            object.insert("settings".into(), Value::Object(existing));
            let _ = applied;
        }

        let metadata = Value::Object(object.clone());
        write_json_pretty(&metadata_path, &metadata)
            .map_err(|error| ActionError::new(error.to_string()))?;
        if settings.is_some() {
            self.apply_declared_settings(mod_id)?;
        }
        Ok(json!({
            "mod_id": mod_id,
            "domains": metadata.get("domains").cloned().unwrap_or_else(|| json!([])),
            "settings": metadata.get("settings").cloned().unwrap_or_else(|| json!({})),
        }))
    }

    /// `toggle_mod`: enable/disable an installed mod, installing it on first use.
    pub fn toggle_mod(&mut self, mod_id: &str) -> Result<(), ActionError> {
        let mut items = self.installed_mods_raw();
        let index = items
            .iter()
            .position(|item| string_field(item, "id") == mod_id);
        let Some(index) = index else {
            // Not installed yet: install (including a Zapret-Mods download) and
            // enable it, which is what toggling an absent mod means.
            self.install_mod(mod_id)?;
            return Ok(());
        };
        let was_enabled = items[index].get("enabled").is_some_and(python_truthy);
        if let Some(object) = items[index].as_object_mut() {
            object.insert("enabled".into(), json!(!was_enabled));
        }
        self.write_installed_mods(&items)?;
        let enabled_ids = mods::sorted_enabled_ids(&items);
        self.settings
            .update(|settings| settings.enabled_mod_ids = enabled_ids)?;
        self.rebuild_merge()?;
        if !was_enabled {
            self.apply_declared_settings(mod_id)?;
            self.check_mod_welcome(mod_id)?;
        }
        Ok(())
    }
}

fn collect_export_files(root: &Path, directory: &Path, files: &mut Vec<(String, Vec<u8>)>) {
    let Ok(entries) = std::fs::read_dir(directory) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            let name = path
                .file_name()
                .and_then(|name| name.to_str())
                .unwrap_or("");
            if name != ".git" && name != "__pycache__" {
                collect_export_files(root, &path, files);
            }
            continue;
        }
        if !path.is_file()
            || path
                .file_name()
                .and_then(|name| name.to_str())
                .is_some_and(|name| name.eq_ignore_ascii_case(METADATA_FILENAME))
        {
            continue;
        }
        let suffix = path
            .extension()
            .and_then(|extension| extension.to_str())
            .map(|extension| format!(".{}", extension.to_lowercase()))
            .unwrap_or_default();
        if !ALLOWED_MOD_SUFFIXES.contains(&suffix.as_str()) {
            continue;
        }
        let relative = path
            .strip_prefix(root)
            .map(|relative| relative.to_string_lossy().replace('\\', "/"))
            .unwrap_or_default();
        if let Ok(data) = std::fs::read(&path) {
            files.push((relative, data));
        }
    }
}

fn collect_mod_files(root: &Path, directory: &Path, records: &mut Vec<Value>) {
    let Ok(entries) = std::fs::read_dir(directory) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            let name = path
                .file_name()
                .and_then(|name| name.to_str())
                .unwrap_or("");
            if name != ".git" && name != "__pycache__" {
                collect_mod_files(root, &path, records);
            }
            continue;
        }
        if !path.is_file()
            || path
                .file_name()
                .and_then(|name| name.to_str())
                .is_some_and(|name| name.eq_ignore_ascii_case(METADATA_FILENAME))
        {
            continue;
        }
        let suffix = path
            .extension()
            .and_then(|extension| extension.to_str())
            .map(|extension| format!(".{}", extension.to_lowercase()))
            .unwrap_or_default();
        if !ALLOWED_MOD_SUFFIXES.contains(&suffix.as_str()) {
            continue;
        }
        let relative = path
            .strip_prefix(root)
            .map(|relative| relative.to_string_lossy().replace('\\', "/"))
            .unwrap_or_default();
        let size = std::fs::metadata(&path).map(|meta| meta.len()).unwrap_or(0);
        records.push(json!({"path": relative, "size": size}));
    }
}

#[cfg(test)]
mod tests {
    use crate::testing::FakePlatform;
    use zen_core::paths::AppPaths;

    use super::*;

    fn supervisor(tag: &str) -> Supervisor {
        let root = std::env::temp_dir().join(format!("zen-mods-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let paths = AppPaths::portable(&root);
        for dir in [
            &paths.mods_dir,
            &paths.data_dir,
            &paths.default_packs_dir,
            &paths.backups_dir,
            &paths.merged_runtime_dir,
        ] {
            std::fs::create_dir_all(dir).unwrap();
        }
        std::fs::write(
            paths.default_packs_dir.join("base_config.json"),
            r#"{"base":true}"#,
        )
        .unwrap();
        Supervisor::with_platform(paths, Box::new(FakePlatform::new())).expect("supervisor")
    }

    #[test]
    fn create_and_edit_a_mod_round_trip() {
        let mut supervisor = supervisor("create");
        let entry = supervisor.create_mod("My Mod", "desc", "author").unwrap();
        let id = string_field(&entry, "id");
        assert!(id.starts_with("my-mod-"));
        assert_eq!(entry["name"], "My Mod");
        assert_eq!(entry["author"], "author");

        let editor = supervisor.load_mod_editor(&id).unwrap();
        assert_eq!(editor["mod"]["id"], json!(id));
        assert_eq!(editor["files"].as_array().unwrap().len(), 1);
        assert_eq!(editor["files"][0]["path"], "lists/list-general.txt");

        supervisor
            .write_mod_file(&id, "lists/list-general.txt", "example.com\n")
            .unwrap();
        let read = supervisor
            .read_mod_file(&id, "lists/list-general.txt")
            .unwrap();
        assert_eq!(read["content"], "example.com\n");
        let files = supervisor.list_mod_files(&id).unwrap();
        assert_eq!(files.len(), 1);
        assert_eq!(files[0]["path"], "lists/list-general.txt");

        assert!(
            supervisor
                .write_mod_file(&id, "../escape.txt", "x")
                .is_err()
        );
        assert!(supervisor.write_mod_file(&id, "payload.bin", "x").is_err());

        supervisor
            .update_mod_metadata(&id, "Renamed", "new desc", "", "2.0")
            .unwrap();
        let updated = supervisor.find_installed_mod(&id).unwrap();
        assert_eq!(updated["name"], "Renamed");
        assert_eq!(updated["version"], "2.0");
        assert_eq!(updated["description"], "new desc");
        assert_eq!(updated["author"], "author");

        supervisor.set_mod_emoji(&id, "🔥").unwrap();
        assert_eq!(supervisor.find_installed_mod(&id).unwrap()["emoji"], "🔥");

        supervisor
            .delete_mod_file(&id, "lists/list-general.txt")
            .unwrap();
        assert!(supervisor.list_mod_files(&id).unwrap().is_empty());
        supervisor.remove_mod(&id).unwrap();
        assert!(supervisor.find_installed_mod(&id).is_none());
    }

    #[test]
    fn update_mod_config_validates_domains_and_persists_settings() {
        let mut supervisor = supervisor("config");
        let entry = supervisor.create_mod("Configurable", "", "").unwrap();
        let id = string_field(&entry, "id");
        let root = PathBuf::from(string_field(&entry, "path"));
        std::fs::write(
            root.join(METADATA_FILENAME),
            r#"{"name":"Configurable","settings":{"ipset_mode":"none"}}"#,
        )
        .unwrap();
        supervisor.toggle_mod(&id).unwrap();

        let too_invalid = supervisor.update_mod_config(
            &id,
            Some(vec!["bad domain".into(), "https://Example.COM/x".into()]),
            None,
        );
        assert!(too_invalid.is_err(), "invalid domains must be rejected");
        let metadata_before = std::fs::read_to_string(root.join(METADATA_FILENAME)).unwrap();
        assert!(!metadata_before.contains("Example.COM"));

        let mut settings = serde_json::Map::new();
        settings.insert("ipset_mode".into(), json!("any"));
        settings.insert("game_mode".into(), json!("disabled"));
        supervisor
            .update_mod_config(
                &id,
                Some(vec![
                    "Example.COM".into(),
                    "*.cdn.example.com.".into(),
                    "example.com".into(),
                ]),
                Some(&settings),
            )
            .unwrap();

        let metadata = read_json_value(&root.join(METADATA_FILENAME), Value::Null);
        assert_eq!(
            metadata["domains"],
            json!(["example.com", "cdn.example.com"])
        );
        assert_eq!(metadata["settings"]["zapret_ipset_mode"], "any");
        assert_eq!(metadata["settings"]["zapret_game_filter_mode"], "disabled");
        let mod_settings = read_json_value(
            &supervisor.paths.data_dir.join("mod_settings.json"),
            Value::Null,
        );
        assert_eq!(mod_settings[&id]["zapret_ipset_mode"], "any");
        assert_eq!(mod_settings[&id]["zapret_game_filter_mode"], "disabled");

        let mut bad_settings = serde_json::Map::new();
        bad_settings.insert("ipset_mode".into(), json!("not-a-mode"));
        assert!(
            supervisor
                .update_mod_config(&id, None, Some(&bad_settings))
                .is_err()
        );

        let catalog = zen_core::routing::catalog::load_catalog(&supervisor.paths);
        let service = catalog
            .find_service(&format!("mod:{id}"))
            .expect("mod service");
        assert!(service.parts[0].domains.iter().any(|d| d == "example.com"));
        assert!(
            service.parts[0]
                .domains
                .iter()
                .any(|d| d == "cdn.example.com")
        );
    }

    #[test]
    fn toggle_enables_the_mod_and_applies_manifest_settings() {
        let mut supervisor = supervisor("toggle");
        let entry = supervisor.create_mod("Toggle", "", "").unwrap();
        let id = string_field(&entry, "id");
        let root = PathBuf::from(string_field(&entry, "path"));
        std::fs::write(
            root.join(METADATA_FILENAME),
            r#"{"name":"Toggle","settings":{"ipset_mode":"none"}}"#,
        )
        .unwrap();
        std::fs::write(root.join("payload.json"), r#"{"rules":["toggle"]}"#).unwrap();

        supervisor.toggle_mod(&id).unwrap();
        let updated = supervisor.find_installed_mod(&id).unwrap();
        assert_eq!(updated["enabled"], true);
        // Mod-declared settings are isolated from global/live settings.
        assert_eq!(supervisor.settings.get().zapret_ipset_mode, "loaded");
        let mod_settings = read_json_value(
            &supervisor.paths.data_dir.join("mod_settings.json"),
            Value::Null,
        );
        assert_eq!(mod_settings[&id]["zapret_ipset_mode"], "none");
        assert_eq!(supervisor.settings.get().enabled_mod_ids, vec![id.clone()]);

        supervisor.toggle_mod(&id).unwrap();
        assert_eq!(
            supervisor.find_installed_mod(&id).unwrap()["enabled"],
            false
        );
        assert!(supervisor.settings.get().enabled_mod_ids.is_empty());
    }
}
