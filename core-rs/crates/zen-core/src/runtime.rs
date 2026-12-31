//! Runtime assembly, ported from `ZapretRuntimeBuilder`.
//!
//! The build is deliberately byte-for-byte compatible with the Python path:
//! base runtime first, enabled `zapret_bundle` mods on top, list merging with
//! the conflict table, service rules, the user's `file_overrides.json`, and a
//! visible copy in `merged_runtime/zapret`.
//!
//! OS-specific work is out of scope here: zone identifiers (NTFS ADS) and the
//! system `hosts` file are handled by `zen-platform`. This module only
//! *collects* the hosts entries that belong in the managed block.

use std::path::{Path, PathBuf};

use serde::Serialize;
use serde_json::Value;

use crate::error::{CoreError, Result};
use crate::jsonio::{python_str, python_truthy, read_json_value, read_text_lossy, string_array};
use crate::lists;
use crate::paths::AppPaths;
use crate::routing::catalog::{self, ServiceCatalog};
use crate::service_rules::{self, ServiceRule};

/// Folders overlaid from an enabled bundle on top of the base runtime.
pub const RUNTIME_OVERLAY_FOLDERS: [&str; 4] = ["bin", "lua", "utils", "windivert.filter"];

const COPY_IGNORED_NAMES: [&str; 5] = [
    ".git",
    ".github",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
];
const COPY_IGNORED_SUFFIXES: [&str; 2] = [".pyc", ".pyo"];

const FILE_OVERRIDE_LISTS: [(&str, &str); 4] = [
    ("domains", "list-general.txt"),
    ("exclude_domains", "list-exclude.txt"),
    ("all_ips", "ipset-all.txt"),
    ("ips", "ipset-exclude.txt"),
];

const SERVICE_LIST_FILES: [(&str, &str); 5] = [
    ("list-general.txt", "list_general"),
    ("list-exclude.txt", "list_exclude"),
    ("list-google.txt", "list_google"),
    ("ipset-all.txt", "ipset_all"),
    ("ipset-exclude.txt", "ipset_exclude"),
];

/// One layer applied on top of the base runtime.
#[derive(Debug, Clone, Serialize)]
pub struct BundleLayer {
    pub id: String,
    pub title: String,
    pub path: PathBuf,
    /// `true` for `bin`/`lua`/`utils` + `*.bat` overlaid from a mod bundle.
    pub overlays_runtime: bool,
}

/// What was selected for this build. The `bundle_id` is informational: the
/// Python reference accepts it but never uses it in the merge.
#[derive(Debug, Clone)]
pub struct PrepareSelection {
    pub bundle_root: PathBuf,
    pub bundle_id: String,
    pub script_name: String,
    pub service_ids: Vec<String>,
}

impl PrepareSelection {
    /// Read the selection from the settings object passed by the Python facade.
    ///
    /// `selected_service_ids` is the normal `AppSettings` field; the three
    /// `selected_bundle_*` keys are extra hints added by the facade.
    pub fn from_settings_json(paths: &AppPaths, payload: &str) -> Result<Self> {
        let value: Value = serde_json::from_str(payload.trim_start_matches('\u{feff}'))
            .map_err(|error| CoreError::InvalidInput(format!("invalid settings JSON: {error}")))?;
        let bundle_root = value
            .get("selected_bundle_root")
            .and_then(Value::as_str)
            .filter(|path| !path.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| {
                let strategy = paths.strategy_pack(crate::paths::WINDOWS_RUNTIME_PACK);
                if strategy.is_dir() {
                    strategy
                } else {
                    paths.base_zapret_runtime()
                }
            });
        let script_name = value
            .get("selected_script_name")
            .and_then(Value::as_str)
            .filter(|name| !name.is_empty())
            .unwrap_or("general.bat")
            .to_string();
        let bundle_id = value
            .get("selected_bundle_id")
            .map(python_str)
            .unwrap_or_default();
        let service_ids = value
            .get("selected_service_ids")
            .and_then(Value::as_array)
            .map(|items| items.iter().map(python_str).collect())
            .unwrap_or_default();
        Ok(Self {
            bundle_root,
            bundle_id,
            script_name,
            service_ids,
        })
    }
}

/// Result of a runtime build, serialized for the Python facade.
#[derive(Debug, Clone, Serialize)]
pub struct RuntimePlan {
    pub active_root: PathBuf,
    pub merged_root: PathBuf,
    pub selected_bundle_root: PathBuf,
    pub selected_bundle_id: String,
    pub selected_script_name: String,
    pub selected_script: Option<PathBuf>,
    pub selected_script_copied: bool,
    pub bundles: Vec<BundleLayer>,
    pub service_ids: Vec<String>,
    /// Entries for the managed block of the system `hosts` file. Writing it is
    /// `zen-platform`'s job.
    pub hosts_entries: Vec<String>,
    /// Relative paths (with `/`) of every file in the active runtime.
    pub files: Vec<String>,
}

fn is_ignored_name(name: &str) -> bool {
    if COPY_IGNORED_NAMES.contains(&name) {
        return true;
    }
    let lowered = name.to_ascii_lowercase();
    COPY_IGNORED_SUFFIXES
        .iter()
        .any(|suffix| lowered.ends_with(suffix))
}

fn copy_file(source: &Path, target: &Path) -> Result<()> {
    if let Some(parent) = target.parent() {
        std::fs::create_dir_all(parent).map_err(|error| CoreError::io(parent, error))?;
    }
    std::fs::copy(source, target).map_err(|error| CoreError::io(source, error))?;
    Ok(())
}

/// Recursive copy with `ZapretRuntimeBuilder._runtime_copy_ignore` applied.
pub fn copy_tree_filtered(source: &Path, target: &Path) -> Result<()> {
    std::fs::create_dir_all(target).map_err(|error| CoreError::io(target, error))?;
    let entries = std::fs::read_dir(source).map_err(|error| CoreError::io(source, error))?;
    for entry in entries {
        let entry = entry.map_err(|error| CoreError::io(source, error))?;
        let name = entry.file_name().to_string_lossy().into_owned();
        if is_ignored_name(&name) {
            continue;
        }
        let source_path = entry.path();
        let target_path = target.join(&name);
        if source_path.is_dir() {
            copy_tree_filtered(&source_path, &target_path)?;
        } else if source_path.is_file() {
            copy_file(&source_path, &target_path)?;
        }
    }
    Ok(())
}

fn remove_tree(path: &Path) {
    if path.exists() {
        let _ = std::fs::remove_dir_all(path);
    }
}

fn list_dir_names(path: &Path) -> Result<Vec<String>> {
    if !path.exists() {
        return Ok(Vec::new());
    }
    let entries = std::fs::read_dir(path).map_err(|error| CoreError::io(path, error))?;
    let mut names = Vec::new();
    for entry in entries {
        let entry = entry.map_err(|error| CoreError::io(path, error))?;
        names.push(entry.file_name().to_string_lossy().into_owned());
    }
    names.sort();
    Ok(names)
}

/// Read the installed mods index, tolerating a missing or malformed file.
fn installed_mods(paths: &AppPaths) -> Vec<Value> {
    match read_json_value(&paths.installed_mods_path(), Value::Array(Vec::new())) {
        Value::Array(items) => items,
        _ => Vec::new(),
    }
}

/// One selectable `general.bat` (`ProcessManager.list_zapret_generals`).
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct GeneralEntry {
    pub id: String,
    pub name: String,
    pub bundle: String,
    pub bundle_id: String,
    pub path: PathBuf,
}

/// Every general script (`*.bat`, `*.sh`, `*.conf`) across the base pack and
/// enabled strategy/mod bundles, sorted like `_general_option_sort_key`
/// (favorites are applied by the caller).
pub fn general_options(
    paths: &AppPaths,
    runtime_pack: &str,
    enabled_only: bool,
) -> Vec<GeneralEntry> {
    let mut options = Vec::new();
    for bundle in get_zapret_bundles_for_pack(paths, runtime_pack, enabled_only) {
        let Ok(entries) = std::fs::read_dir(&bundle.path) else {
            continue;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if !path.is_file() {
                continue;
            }
            let Some(name) = path.file_name().and_then(|name| name.to_str()) else {
                continue;
            };
            let lowered = name.to_ascii_lowercase();
            let is_script =
                lowered.ends_with(".bat") || lowered.ends_with(".sh") || lowered.ends_with(".conf");
            if !is_script || lowered.starts_with("service") {
                continue;
            }
            options.push(GeneralEntry {
                id: format!("{}|{}", bundle.id, name),
                name: name.to_string(),
                bundle: bundle.title.clone(),
                bundle_id: bundle.id.clone(),
                path,
            });
        }
    }
    options.sort_by_key(|option| {
        let lowered = option.name.to_ascii_lowercase();
        let number = alt_number(&lowered)
            .or_else(|| (lowered == "general.bat").then_some(0))
            .unwrap_or(-1);
        let modified_rank = if option.bundle_id == "windows-strategies" {
            1
        } else {
            0
        };
        (modified_rank, -number, lowered)
    });
    options
}

fn alt_number(lowered: &str) -> Option<i32> {
    let index = lowered.find("alt")?;
    let digits: String = lowered[index + 3..]
        .trim_start()
        .chars()
        .take_while(|ch| ch.is_ascii_digit())
        .collect();
    if digits.is_empty() {
        None
    } else {
        digits.parse().ok()
    }
}

/// Title of a strategy folder: `mod.json` name, else the folder name
/// (`strategy_meta.read_bundle_title`).
pub fn read_bundle_title(root: &Path) -> String {
    let payload = read_json_value(&root.join(crate::mods::METADATA_FILENAME), Value::Null);
    if let Some(title) = payload
        .get("name")
        .map(python_str)
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty())
    {
        return title;
    }
    root.file_name()
        .and_then(|name| name.to_str())
        .unwrap_or_default()
        .to_string()
}

fn bundle_has_general(root: &Path) -> bool {
    let Ok(entries) = std::fs::read_dir(root) else {
        return false;
    };
    entries.flatten().any(|entry| {
        let path = entry.path();
        if !path.is_file() {
            return false;
        }
        let lowered = entry.file_name().to_string_lossy().to_ascii_lowercase();
        lowered.ends_with(".bat") || lowered.ends_with(".sh") || lowered.ends_with(".conf")
    })
}

/// `ZapretRuntimeBuilder.get_zapret_bundles` for the engine pack selected by
/// the platform (`zapret-discord-youtube` or `zapret2-linux`).
///
/// Layer order matches Python exactly: base first, then every strategy folder
/// under `strategies/` (sorted by name), then installed `zapret_bundle` mods
/// on top. `prepare_runtime_with_layout` copies the engine pack first and then
/// applies these layers in order.
pub fn get_zapret_bundles_for_pack(
    paths: &AppPaths,
    runtime_pack: &str,
    enabled_only: bool,
) -> Vec<BundleLayer> {
    let index = read_json_value(
        &paths.cache_dir.join("mods_index.json"),
        Value::Array(Vec::new()),
    );
    let index_map: Vec<(String, String)> = index
        .as_array()
        .map(|items| {
            items
                .iter()
                .filter_map(|item| {
                    let id = item.get("id").map(python_str)?;
                    let name = item
                        .get("name")
                        .map(python_str)
                        .unwrap_or_default()
                        .trim()
                        .to_string();
                    Some((id, name))
                })
                .collect()
        })
        .unwrap_or_default();

    let strategies_root = paths.strategies_dir();
    let native = paths.strategy_pack(runtime_pack);
    let base = if native.is_dir() {
        native.clone()
    } else {
        paths.zapret_runtime(runtime_pack)
    };
    let mut bundles = Vec::new();
    if base.exists() {
        bundles.push(BundleLayer {
            id: "base".into(),
            title: String::new(),
            path: base,
            overlays_runtime: false,
        });
    }
    if strategies_root.is_dir() {
        let mut roots: Vec<PathBuf> = std::fs::read_dir(&strategies_root)
            .map(|entries| entries.flatten().map(|entry| entry.path()).collect())
            .unwrap_or_default();
        roots.sort_by_key(|path| {
            path.file_name()
                .and_then(|name| name.to_str())
                .unwrap_or_default()
                .to_ascii_lowercase()
        });
        for root in roots {
            if !root.is_dir() {
                continue;
            }
            if root == native || root == strategies_root.join("zapret") {
                continue;
            }
            if !bundle_has_general(&root) {
                continue;
            }
            let id = root
                .file_name()
                .and_then(|name| name.to_str())
                .unwrap_or_default()
                .to_string();
            bundles.push(BundleLayer {
                title: read_bundle_title(&root),
                id,
                path: root,
                overlays_runtime: true,
            });
        }
    }
    for raw in installed_mods(paths) {
        if raw.get("source_type").and_then(Value::as_str) != Some("zapret_bundle") {
            continue;
        }
        if enabled_only && !raw.get("enabled").is_some_and(python_truthy) {
            continue;
        }
        let raw_path = raw.get("path").map(python_str).unwrap_or_default();
        let bundle_path = PathBuf::from(&raw_path);
        if !bundle_path.exists() {
            continue;
        }
        let id = raw
            .get("id")
            .map(python_str)
            .unwrap_or_else(|| "bundle".to_string());
        let title = raw
            .get("name")
            .map(python_str)
            .unwrap_or_default()
            .trim()
            .to_string();
        let title = if !title.is_empty() {
            title
        } else {
            index_map
                .iter()
                .find(|(index_id, _)| *index_id == id)
                .map(|(_, name)| name.clone())
                .filter(|name| !name.is_empty())
                .unwrap_or_else(|| id.clone())
        };
        bundles.push(BundleLayer {
            id,
            title,
            path: bundle_path,
            overlays_runtime: true,
        });
    }
    bundles
}

/// Windows pack variant, kept for the Python facade and golden fixtures.
pub fn get_zapret_bundles(paths: &AppPaths, enabled_only: bool) -> Vec<BundleLayer> {
    get_zapret_bundles_for_pack(paths, crate::paths::WINDOWS_RUNTIME_PACK, enabled_only)
}

fn overlay_bundle_runtime(active_root: &Path, bundle_root: &Path) -> Result<()> {
    for name in list_dir_names(bundle_root)? {
        let source = bundle_root.join(&name);
        let lowered = name.to_ascii_lowercase();
        let is_script =
            lowered.ends_with(".bat") || lowered.ends_with(".sh") || lowered.ends_with(".conf");
        if !is_script || lowered.starts_with("service") || !source.is_file() {
            continue;
        }
        copy_file(&source, &active_root.join(&name))?;
    }
    for folder in RUNTIME_OVERLAY_FOLDERS {
        let source_dir = bundle_root.join(folder);
        if !source_dir.exists() {
            continue;
        }
        let target_dir = active_root.join(folder);
        std::fs::create_dir_all(&target_dir).map_err(|error| CoreError::io(&target_dir, error))?;
        for name in list_dir_names(&source_dir)? {
            let source = source_dir.join(&name);
            if source.is_file() {
                copy_file(&source, &target_dir.join(&name))?;
            }
        }
    }
    Ok(())
}

fn merge_lists_into_target(target_lists: &Path, source_lists: &Path) -> Result<()> {
    for name in list_dir_names(source_lists)? {
        if !name.to_ascii_lowercase().ends_with(".txt") {
            continue;
        }
        let source = source_lists.join(&name);
        if !source.is_file() {
            continue;
        }
        let target = target_lists.join(&name);
        let existing = lists::read_list_lines(&target)?;
        let incoming = lists::read_list_lines(&source)?;
        let opposite = opposite_values(target_lists, &name)?;
        let merged = lists::merge_with_conflict_resolution(
            &name.to_ascii_lowercase(),
            &existing,
            &incoming,
            &opposite,
        );
        lists::write_list_lines(&target, &merged)?;
    }
    Ok(())
}

fn opposite_values(lists_dir: &Path, filename: &str) -> Result<Vec<String>> {
    let Some(opposite) = lists::opposite_list(filename) else {
        return Ok(Vec::new());
    };
    lists::read_list_lines(&lists_dir.join(opposite))
}

fn merge_list_file(lists_dir: &Path, filename: &str, incoming: &[String]) -> Result<()> {
    let target = lists_dir.join(filename);
    let existing = lists::read_list_lines(&target)?;
    let opposite = opposite_values(lists_dir, filename)?;
    let merged = lists::merge_with_conflict_resolution(filename, &existing, incoming, &opposite);
    lists::write_list_lines(&target, &merged)
}

fn read_hosts_lines(path: &Path) -> Result<Vec<String>> {
    if !path.exists() {
        return Ok(Vec::new());
    }
    let text = read_text_lossy(path)?;
    Ok(text.lines().map(str::to_string).collect())
}

fn hosts_key(line: &str) -> String {
    line.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase()
}

/// Effective service ids: the legacy always-apply list followed by the
/// selection, plus any catalog service marked `always_apply`.
fn effective_service_ids(selected: &[String], catalog: &ServiceCatalog) -> Vec<String> {
    let mut ids = service_rules::effective_service_ids(selected);
    for service in &catalog.services {
        if service.always_apply && !ids.contains(&service.id) {
            ids.push(service.id.clone());
        }
    }
    ids
}

/// Entries for one list file from all selected services. Legacy rules keep
/// their hand-maintained payload; extended catalog services (RuTracker etc.)
/// contribute first/all parts from the embedded catalog.
fn service_list_entries(
    catalog: &ServiceCatalog,
    service_ids: &[String],
    filename: &str,
    legacy_attribute: &str,
) -> Vec<String> {
    let mut incoming = Vec::new();
    for id in service_ids {
        if let Some(rule) = service_rules::find_rule(id) {
            incoming.extend(rule_list(rule, legacy_attribute).iter().cloned());
            continue;
        }
        let Some(service) = catalog.find_service(id) else {
            continue;
        };
        for part in &service.parts {
            for entry in part.list_for(filename) {
                if !incoming.contains(entry) {
                    incoming.push(entry.clone());
                }
            }
        }
    }
    incoming
}

fn service_hosts(catalog: &ServiceCatalog, service_ids: &[String]) -> Vec<String> {
    let mut incoming = Vec::new();
    for id in service_ids {
        if let Some(rule) = service_rules::find_rule(id) {
            incoming.extend(rule.hosts.iter().cloned());
            continue;
        }
        let Some(service) = catalog.find_service(id) else {
            continue;
        };
        for part in &service.parts {
            incoming.extend(part.hosts.iter().cloned());
        }
    }
    incoming
}

fn merge_service_hosts(active_root: &Path, incoming: &[String]) -> Result<()> {
    if incoming.is_empty() {
        return Ok(());
    }
    let service_dir = active_root.join(".service");
    std::fs::create_dir_all(&service_dir).map_err(|error| CoreError::io(&service_dir, error))?;
    let target = service_dir.join("hosts");
    let existing = read_hosts_lines(&target)?;
    let mut merged: Vec<String> = Vec::new();
    let mut seen: Vec<String> = Vec::new();
    for line in existing.iter().chain(incoming.iter()) {
        let trimmed = line.trim();
        if trimmed.is_empty() || line.trim_start().starts_with('#') {
            merged.push(line.clone());
            continue;
        }
        let key = hosts_key(line);
        if seen.contains(&key) {
            continue;
        }
        seen.push(key);
        merged.push(line.clone());
    }
    lists::write_list_lines(&target, &merged)
}

fn apply_service_list(
    lists_dir: &Path,
    filename: &str,
    attribute: &str,
    service_ids: &[String],
    catalog: &ServiceCatalog,
) -> Result<()> {
    let incoming = service_list_entries(catalog, service_ids, filename, attribute);
    if incoming.is_empty() {
        return Ok(());
    }
    merge_list_file(lists_dir, filename, &incoming)
}

fn rule_list<'a>(rule: &'a ServiceRule, attribute: &str) -> &'a [String] {
    match attribute {
        "list_general" => &rule.list_general,
        "list_exclude" => &rule.list_exclude,
        "list_google" => &rule.list_google,
        "ipset_all" => &rule.ipset_all,
        "ipset_exclude" => &rule.ipset_exclude,
        _ => &[],
    }
}

fn apply_selected_service_rules(
    paths: &AppPaths,
    active_root: &Path,
    selected: &[String],
) -> Result<()> {
    let catalog = catalog::load_catalog(paths);
    let service_ids = effective_service_ids(selected, &catalog);
    let lists_dir = active_root.join("lists");
    std::fs::create_dir_all(&lists_dir).map_err(|error| CoreError::io(&lists_dir, error))?;

    for (filename, attribute) in SERVICE_LIST_FILES {
        apply_service_list(&lists_dir, filename, attribute, &service_ids, &catalog)?;
    }

    let mut extra_lists: Vec<(String, Vec<String>)> = Vec::new();
    let mut extra_list_files: Vec<(String, String)> = Vec::new();
    for id in &service_ids {
        if let Some(rule) = service_rules::find_rule(id) {
            extra_lists.extend(rule.extra_lists.iter().cloned());
            extra_list_files.extend(rule.extra_list_files.iter().cloned());
            continue;
        }
        let Some(service) = catalog.find_service(id) else {
            continue;
        };
        for part in &service.parts {
            extra_lists.extend(part.extra_lists.iter().cloned());
            extra_list_files.extend(part.extra_list_files.iter().cloned());
        }
    }
    for (filename, lines) in extra_lists {
        let Some(safe_name) = Path::new(&filename).file_name() else {
            continue;
        };
        let safe_name = safe_name.to_string_lossy().into_owned();
        if !safe_name.ends_with(".txt") {
            continue;
        }
        merge_list_file(&lists_dir, &safe_name, &lines)?;
    }
    for (filename, relative_source) in extra_list_files {
        let Some(safe_name) = Path::new(&filename).file_name() else {
            continue;
        };
        let safe_name = safe_name.to_string_lossy().into_owned();
        if !safe_name.ends_with(".txt") {
            continue;
        }
        let source = paths.install_root.join(relative_source);
        if !source.is_file() {
            continue;
        }
        let incoming = lists::read_list_lines(&source)?;
        if incoming.is_empty() {
            continue;
        }
        merge_list_file(&lists_dir, &safe_name, &incoming)?;
    }

    let hosts = service_hosts(&catalog, &service_ids);
    merge_service_hosts(active_root, &hosts)
}

/// Selected-service hosts entries (legacy rules plus extended catalog).
pub fn collect_service_hosts(paths: &AppPaths, selected: &[String]) -> Vec<String> {
    let catalog = catalog::load_catalog(paths);
    let mut ids = effective_service_ids(selected, &catalog);
    ids.sort();
    ids.dedup();
    service_hosts(&catalog, &ids)
}

/// Merge the analyzed external blocked-address lists into the runtime ipset
/// files. The whitelist is merged first so `ipset-exclude.txt` wins over
/// `ipset-all.txt` when the two overlap.
fn apply_blocked_lists(paths: &AppPaths, lists_dir: &Path) -> Result<()> {
    let source_dir = paths.data_dir.join("blocked_lists").join("lists");
    if !source_dir.is_dir() {
        return Ok(());
    }
    for filename in ["ipset-exclude.txt", "ipset-all.txt"] {
        let source = source_dir.join(filename);
        if !source.is_file() {
            continue;
        }
        let incoming = lists::read_list_lines(&source)?;
        if incoming.is_empty() {
            continue;
        }
        merge_list_file(lists_dir, filename, &incoming)?;
    }
    Ok(())
}

fn apply_user_collection_overrides(paths: &AppPaths, lists_dir: &Path) -> Result<()> {
    let raw = read_json_value(
        &paths.overrides_path(),
        Value::Object(serde_json::Map::new()),
    );
    for (kind, filename) in FILE_OVERRIDE_LISTS {
        let target = lists_dir.join(filename);
        let existing = lists::read_list_lines(&target)?;
        let override_value = raw.get(kind).cloned().unwrap_or(Value::Null);
        let removed: Vec<String> = string_array(override_value.get("removed"))
            .into_iter()
            .map(|item| item.trim().to_string())
            .filter(|item| !item.is_empty())
            .collect();
        let added: Vec<String> = string_array(override_value.get("added"))
            .into_iter()
            .map(|item| item.trim().to_string())
            .filter(|item| !item.is_empty())
            .collect();
        let result = lists::apply_overrides(&existing, &added, &removed);
        lists::write_list_lines(&target, &result)?;
    }
    Ok(())
}

/// `_collect_mod_hosts_entries`: mod `hosts` files plus the selected services.
pub fn collect_mod_hosts_entries(paths: &AppPaths, selected: &[String]) -> Vec<String> {
    let mut entries: Vec<String> = Vec::new();
    let mut seen: Vec<String> = Vec::new();

    for raw in installed_mods(paths) {
        if !raw.get("enabled").is_some_and(python_truthy) {
            continue;
        }
        let mod_path = PathBuf::from(raw.get("path").map(python_str).unwrap_or_default());
        if !mod_path.exists() {
            continue;
        }
        for candidate in [
            mod_path.join("hosts"),
            mod_path.join("lists").join("hosts.txt"),
            mod_path.join("lists").join("hosts"),
        ] {
            if !candidate.is_file() {
                continue;
            }
            let Ok(text) = read_text_lossy(&candidate) else {
                continue;
            };
            for raw_line in text.lines() {
                let line = raw_line.trim();
                if line.is_empty() || line.starts_with('#') {
                    continue;
                }
                let key = hosts_key(line);
                if seen.contains(&key) {
                    continue;
                }
                seen.push(key);
                entries.push(line.to_string());
            }
        }
    }

    for entry in collect_service_hosts(paths, selected) {
        let key = hosts_key(&entry);
        if seen.contains(&key) {
            continue;
        }
        seen.push(key);
        entries.push(entry);
    }
    entries
}

fn same_runtime_path(left: &Path, right: &Path) -> bool {
    match (left.canonicalize(), right.canonicalize()) {
        (Ok(left), Ok(right)) => left == right,
        _ => left == right,
    }
}

fn cleanup_inactive_runtimes(runtime_root: &Path, protected: Option<&Path>) {
    if !runtime_root.exists() {
        return;
    }
    let Ok(entries) = std::fs::read_dir(runtime_root) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        let path = entry.path();
        if !path.is_dir() {
            continue;
        }
        let is_active = name.starts_with("_active_");
        let is_staging = name.starts_with("_staging_");
        if !is_active && !is_staging {
            continue;
        }
        // A running engine owns its active directory. Never remove it even
        // when a new configuration is generated in parallel.
        if let Some(protected) = protected {
            if same_runtime_path(&path, protected) {
                continue;
            }
        }
        // Keep the legacy `_active_0` when the caller did not name a protected
        // tree (runtime golden compatibility and a driver service may still
        // reference it).
        if protected.is_none() && is_active && name == "_active_0" {
            continue;
        }
        // A driver service (WinDivert) may hold a reference to the tree.
        if is_active && path.join(".driver_path_in_use").exists() {
            continue;
        }
        let _ = std::fs::remove_dir_all(&path);
    }
    // Stale staging trees are always safe to remove: no engine ever starts
    // from a staging directory.
    if let Ok(entries) = std::fs::read_dir(runtime_root) {
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            if name.starts_with("_staging_") && entry.path().is_dir() {
                let _ = std::fs::remove_dir_all(entry.path());
            }
        }
    }
}

fn next_active_runtime_dir(runtime_root: &Path) -> Result<PathBuf> {
    std::fs::create_dir_all(runtime_root).map_err(|error| CoreError::io(runtime_root, error))?;
    for index in 0..100 {
        let candidate = runtime_root.join(format!("_active_{index}"));
        if !candidate.exists() {
            return Ok(candidate);
        }
    }
    Ok(runtime_root.join("_active_fallback"))
}

fn materialize_visible_runtime(paths: &AppPaths, active_root: &Path) -> Result<()> {
    let target_root = paths.merged_runtime_dir.join("zapret");
    remove_tree(&target_root);
    copy_tree_filtered(active_root, &target_root)
}

fn collect_files(root: &Path) -> Result<Vec<String>> {
    fn walk(root: &Path, current: &Path, files: &mut Vec<String>) -> Result<()> {
        let entries = std::fs::read_dir(current).map_err(|error| CoreError::io(current, error))?;
        for entry in entries {
            let entry = entry.map_err(|error| CoreError::io(current, error))?;
            let path = entry.path();
            if path.is_dir() {
                walk(root, &path, files)?;
            } else if path.is_file() {
                let relative = path.strip_prefix(root).unwrap_or(&path);
                files.push(relative.to_string_lossy().replace('\\', "/"));
            }
        }
        Ok(())
    }
    let mut files = Vec::new();
    walk(root, root, &mut files)?;
    files.sort();
    Ok(files)
}

/// Build the active runtime for the Windows pack, mirroring the Python builder.
pub fn prepare_runtime(paths: &AppPaths, selection: &PrepareSelection) -> Result<RuntimePlan> {
    prepare_runtime_with_pack(paths, selection, crate::paths::WINDOWS_RUNTIME_PACK)
}

/// Build the active runtime for an explicit engine pack.
pub fn prepare_runtime_with_pack(
    paths: &AppPaths,
    selection: &PrepareSelection,
    runtime_pack: &str,
) -> Result<RuntimePlan> {
    prepare_runtime_with_layout(paths, selection, runtime_pack, None)
}

/// Build the active runtime.
///
/// `runtime_layout_root` moves the active tree (not the visible
/// `merged_runtime/zapret` copy) to a path the engine can still read after
/// dropping privileges. Linux passes `/var/cache/zapret` or the XDG cache here.
pub fn prepare_runtime_with_layout(
    paths: &AppPaths,
    selection: &PrepareSelection,
    runtime_pack: &str,
    runtime_layout_root: Option<&Path>,
) -> Result<RuntimePlan> {
    prepare_runtime_with_layout_protected(paths, selection, runtime_pack, runtime_layout_root, None)
}

/// Like [`prepare_runtime_with_layout`], additionally protecting the active
/// runtime directory of a running engine from cleanup and never leaving a
/// partially generated configuration directory behind on failure.
pub fn prepare_runtime_with_layout_protected(
    paths: &AppPaths,
    selection: &PrepareSelection,
    runtime_pack: &str,
    runtime_layout_root: Option<&Path>,
    protected_runtime: Option<&Path>,
) -> Result<RuntimePlan> {
    let layout_root = runtime_layout_root.unwrap_or(&paths.merged_runtime_dir);
    cleanup_inactive_runtimes(layout_root, protected_runtime);
    if layout_root != paths.merged_runtime_dir {
        cleanup_inactive_runtimes(&paths.merged_runtime_dir, protected_runtime);
    }
    let active_root = next_active_runtime_dir(layout_root)?;
    let result = build_runtime_into(paths, selection, runtime_pack, &active_root);
    match result {
        Ok(plan) => Ok(plan),
        Err(error) => {
            // A failed generation must not leave a half-written directory that
            // a later start could mistake for a valid active runtime.
            let _ = std::fs::remove_dir_all(&active_root);
            Err(error)
        }
    }
}

fn build_runtime_into(
    paths: &AppPaths,
    selection: &PrepareSelection,
    runtime_pack: &str,
    active_root: &Path,
) -> Result<RuntimePlan> {
    let base_root = paths.zapret_runtime(runtime_pack);

    if base_root.exists() {
        copy_tree_filtered(&base_root, active_root)?;
    } else {
        copy_tree_filtered(&selection.bundle_root, active_root)?;
    }

    let lists_target = active_root.join("lists");
    for folder in ["lists", "bin", "lua", "utils", "windivert.filter"] {
        let target = active_root.join(folder);
        std::fs::create_dir_all(&target).map_err(|error| CoreError::io(&target, error))?;
    }
    // Presets with `--writable=user/winws2` resolve the path against the
    // engine working directory (`bin/`). The engine validates the parent
    // directory during argument parsing (`bad file 'user/winws2'`) and only
    // then creates the final component, so materialize the parent (and the
    // expected writable directory) in the active runtime.
    let writable_dir = active_root.join("bin").join("user").join("winws2");
    std::fs::create_dir_all(&writable_dir).map_err(|error| CoreError::io(&writable_dir, error))?;

    let bundles = get_zapret_bundles_for_pack(paths, runtime_pack, true);
    for bundle in &bundles {
        if bundle.id != "base" {
            overlay_bundle_runtime(active_root, &bundle.path)?;
        }
        let lists_source = bundle.path.join("lists");
        if lists_source.exists() {
            merge_lists_into_target(&lists_target, &lists_source)?;
        }
    }

    apply_selected_service_rules(paths, active_root, &selection.service_ids)?;
    apply_blocked_lists(paths, &lists_target)?;

    let selected_script = selection.bundle_root.join(&selection.script_name);
    let selected_script_copied = if selected_script.is_file() {
        let Some(file_name) = selected_script.file_name() else {
            return Err(CoreError::InvalidInput(
                "selected script has no file name".into(),
            ));
        };
        copy_file(&selected_script, &active_root.join(file_name))?;
        true
    } else {
        false
    };

    apply_user_collection_overrides(paths, &lists_target)?;
    let hosts_entries = collect_mod_hosts_entries(paths, &selection.service_ids);
    materialize_visible_runtime(paths, active_root)?;

    let files = collect_files(active_root)?;
    Ok(RuntimePlan {
        active_root: active_root.to_path_buf(),
        merged_root: paths.merged_runtime_dir.join("zapret"),
        selected_bundle_root: selection.bundle_root.clone(),
        selected_bundle_id: selection.bundle_id.clone(),
        selected_script_name: selection.script_name.clone(),
        selected_script: Some(selected_script),
        selected_script_copied,
        bundles,
        service_ids: service_rules::effective_service_ids(&selection.service_ids),
        hosts_entries,
        files,
    })
}

/// Platform-aware bridge: the caller (the PyO3 wrapper or the sidecar) names
/// the engine pack and, on Linux, the cache root the engine must be able to
/// read after dropping privileges.
pub fn prepare_runtime_json_with_pack(
    paths_json: &str,
    settings_json: &str,
    runtime_pack: &str,
    runtime_layout_root: Option<&Path>,
) -> Result<String> {
    let paths: AppPaths = serde_json::from_str(paths_json.trim_start_matches('\u{feff}'))
        .map_err(|error| CoreError::InvalidInput(format!("invalid paths JSON: {error}")))?;
    let selection = PrepareSelection::from_settings_json(&paths, settings_json)?;
    let plan = prepare_runtime_with_layout(&paths, &selection, runtime_pack, runtime_layout_root)?;
    serde_json::to_string(&plan)
        .map_err(|error| CoreError::InvalidInput(format!("cannot serialize plan: {error}")))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cleanup_preserves_the_protected_active_runtime_and_removes_stale_ones() {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|value| value.as_nanos())
            .unwrap_or(0);
        let root = std::env::temp_dir().join(format!(
            "zen-runtime-cleanup-{}-{stamp}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        let active = root.join("_active_1");
        let stale = root.join("_active_2");
        let staging = root.join("_staging_dead");
        std::fs::create_dir_all(&active).unwrap();
        std::fs::create_dir_all(&stale).unwrap();
        std::fs::create_dir_all(&staging).unwrap();
        std::fs::write(active.join("command.args"), "--new\n").unwrap();

        cleanup_inactive_runtimes(&root, Some(&active));
        assert!(active.join("command.args").is_file());
        assert!(!stale.exists());
        assert!(!staging.exists());
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn ignored_names_match_the_python_filter() {
        assert!(is_ignored_name(".git"));
        assert!(is_ignored_name("__pycache__"));
        assert!(is_ignored_name("module.pyc"));
        assert!(is_ignored_name("module.PYO"));
        assert!(!is_ignored_name("general.bat"));
        assert!(!is_ignored_name("list-general.txt"));
    }

    #[test]
    fn linux_and_windows_include_the_builtin_netzapret_bundle() {
        let root = std::env::temp_dir().join(format!("zen-netza-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("strategies").join("netzapret-linux")).unwrap();
        std::fs::create_dir_all(root.join("strategies").join("netzapret")).unwrap();
        std::fs::write(
            root.join("strategies")
                .join("netzapret-linux")
                .join("general.bat"),
            "",
        )
        .unwrap();
        std::fs::write(
            root.join("strategies")
                .join("netzapret")
                .join("general.bat"),
            "",
        )
        .unwrap();
        let paths = AppPaths::portable(&root);
        let linux = get_zapret_bundles_for_pack(&paths, crate::paths::LINUX_RUNTIME_PACK, true);
        assert!(
            linux
                .iter()
                .any(|bundle| bundle.id == "netzapret" && bundle.overlays_runtime)
        );
        let windows = get_zapret_bundles_for_pack(&paths, crate::paths::WINDOWS_RUNTIME_PACK, true);
        assert!(
            windows
                .iter()
                .any(|bundle| bundle.id == "netzapret" && bundle.overlays_runtime)
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn bundle_layers_match_python_order_and_script_extensions() {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|value| value.as_nanos())
            .unwrap_or(0);
        let root =
            std::env::temp_dir().join(format!("zen-runtime-order-{}-{stamp}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let paths = AppPaths::portable(&root);
        std::fs::create_dir_all(paths.strategy_pack(crate::paths::WINDOWS_RUNTIME_PACK)).unwrap();
        std::fs::write(
            paths
                .strategy_pack(crate::paths::WINDOWS_RUNTIME_PACK)
                .join("general.bat"),
            "",
        )
        .unwrap();
        let netzapret = paths.strategies_dir().join("netzapret");
        std::fs::create_dir_all(&netzapret).unwrap();
        std::fs::write(netzapret.join("mod.json"), r#"{"name":"NetZapret"}"#).unwrap();
        std::fs::write(netzapret.join("general.bat"), "").unwrap();
        std::fs::write(netzapret.join("extra.sh"), "").unwrap();
        let other = paths.strategies_dir().join("alpha");
        std::fs::create_dir_all(&other).unwrap();
        std::fs::write(other.join("general.conf"), "").unwrap();
        let mod_root = paths.mods_dir.join("mod-one");
        std::fs::create_dir_all(&mod_root).unwrap();
        std::fs::write(mod_root.join("mod.json"), r#"{"name":"Mod One"}"#).unwrap();
        std::fs::write(mod_root.join("general.bat"), "").unwrap();
        std::fs::create_dir_all(&paths.data_dir).unwrap();
        std::fs::write(
            paths.installed_mods_path(),
            format!(
                r#"[{{"id":"mod-one","name":"Mod One","enabled":true,"source_type":"zapret_bundle","path":{}}}]"#,
                serde_json::to_string(&mod_root.to_string_lossy()).unwrap()
            ),
        )
        .unwrap();
        std::fs::create_dir_all(&paths.cache_dir).unwrap();
        std::fs::write(paths.cache_dir.join("mods_index.json"), "[]").unwrap();

        let bundles = get_zapret_bundles_for_pack(&paths, crate::paths::WINDOWS_RUNTIME_PACK, true);
        let ids: Vec<&str> = bundles.iter().map(|bundle| bundle.id.as_str()).collect();
        assert_eq!(ids, vec!["base", "alpha", "netzapret", "mod-one"]);
        assert_eq!(bundles[2].title, "NetZapret");
        let options = general_options(&paths, crate::paths::WINDOWS_RUNTIME_PACK, true);
        assert!(
            options
                .iter()
                .any(|option| option.id == "netzapret|extra.sh")
        );
        assert!(
            options
                .iter()
                .any(|option| option.id == "alpha|general.conf")
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn missing_settings_use_base_runtime_and_general_script() {
        let paths = AppPaths::portable("/tmp/zapret-zen");
        let selection =
            PrepareSelection::from_settings_json(&paths, r#"{"selected_service_ids":[]}"#)
                .expect("selection");
        assert_eq!(selection.bundle_root, paths.base_zapret_runtime());
        assert_eq!(selection.script_name, "general.bat");
        assert!(selection.service_ids.is_empty());
    }

    #[test]
    fn hosts_key_collapses_whitespace_and_case() {
        assert_eq!(hosts_key("  1.2.3.4\tExample.COM "), "1.2.3.4 example.com");
    }

    #[test]
    fn the_platform_pack_selects_the_base_runtime() {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|value| value.as_nanos())
            .unwrap_or(0);
        let root =
            std::env::temp_dir().join(format!("zen-runtime-pack-{}-{stamp}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let paths = AppPaths::portable(&root);
        for (pack, engine) in [
            (crate::paths::WINDOWS_RUNTIME_PACK, "winws2.exe"),
            (crate::paths::LINUX_RUNTIME_PACK, "nfqws2"),
        ] {
            let base = paths.zapret_runtime(pack);
            for folder in ["bin", "lists", "lua", "utils", "windivert.filter"] {
                std::fs::create_dir_all(base.join(folder)).unwrap();
            }
            std::fs::write(
                base.join("general.bat"),
                "\"%BIN%winws2.exe\" --wf-tcp-out=80 --new\n",
            )
            .unwrap();
            std::fs::write(base.join("bin").join(engine), b"").unwrap();
        }

        let selection = PrepareSelection {
            bundle_root: paths.zapret_runtime(crate::paths::LINUX_RUNTIME_PACK),
            bundle_id: "base".into(),
            script_name: "general.bat".into(),
            service_ids: Vec::new(),
        };
        let plan = prepare_runtime_with_pack(&paths, &selection, crate::paths::LINUX_RUNTIME_PACK)
            .expect("linux runtime");
        assert!(plan.active_root.join("bin").join("nfqws2").is_file());
        assert!(!plan.active_root.join("bin").join("winws2.exe").exists());
        assert_eq!(
            plan.bundles.last().map(|bundle| bundle.path.clone()),
            Some(paths.zapret_runtime(crate::paths::LINUX_RUNTIME_PACK))
        );
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn catalog_only_selected_service_is_applied_to_runtime_lists() {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|value| value.as_nanos())
            .unwrap_or(0);
        let root = std::env::temp_dir().join(format!(
            "zen-runtime-catalog-{}-{stamp}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        let paths = AppPaths::portable(&root);
        let base = paths.zapret_runtime(crate::paths::WINDOWS_RUNTIME_PACK);
        for folder in ["bin", "lists", "lua", "utils", "windivert.filter"] {
            std::fs::create_dir_all(base.join(folder)).unwrap();
        }
        std::fs::write(
            base.join("general.bat"),
            "\"%BIN%winws2.exe\" --wf-tcp-out=80 --new\n",
        )
        .unwrap();
        std::fs::write(base.join("bin").join("winws2.exe"), b"").unwrap();

        let selection = PrepareSelection {
            bundle_root: base.clone(),
            bundle_id: "base".into(),
            script_name: "general.bat".into(),
            // RuTracker exists only in the extended catalog, not in
            // service_rules.json; selecting it must still reach the runtime.
            service_ids: vec!["rutracker".into()],
        };
        let plan = prepare_runtime(&paths, &selection).expect("runtime");
        let general =
            std::fs::read_to_string(plan.active_root.join("lists").join("list-general.txt"))
                .unwrap();
        assert!(
            general.lines().any(|line| line == "rutracker.org"),
            "catalog service domain was not applied: {general}"
        );
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn blocked_lists_are_merged_into_ipset_runtime_lists() {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|value| value.as_nanos())
            .unwrap_or(0);
        let root = std::env::temp_dir().join(format!(
            "zen-runtime-blocked-{}-{stamp}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        let paths = AppPaths::portable(&root);
        let base = paths.zapret_runtime(crate::paths::WINDOWS_RUNTIME_PACK);
        for folder in ["bin", "lists", "lua", "utils", "windivert.filter"] {
            std::fs::create_dir_all(base.join(folder)).unwrap();
        }
        std::fs::write(
            base.join("general.bat"),
            "\"%BIN%winws2.exe\" --wf-tcp-out=80 --new\n",
        )
        .unwrap();
        std::fs::write(base.join("bin").join("winws2.exe"), b"").unwrap();
        std::fs::write(
            base.join("lists").join("ipset-all.txt"),
            "203.0.113.113/32\n",
        )
        .unwrap();
        std::fs::write(base.join("lists").join("ipset-exclude.txt"), "10.0.0.0/8\n").unwrap();

        let source = paths.data_dir.join("blocked_lists").join("lists");
        std::fs::create_dir_all(&source).unwrap();
        std::fs::write(source.join("ipset-all.txt"), "1.2.3.4/32\n5.6.7.8/32\n").unwrap();
        // Whitelist overlaps a blocked entry: the exclude list must win.
        std::fs::write(source.join("ipset-exclude.txt"), "5.6.7.8/32\n").unwrap();

        let selection = PrepareSelection {
            bundle_root: base,
            bundle_id: "base".into(),
            script_name: "general.bat".into(),
            service_ids: Vec::new(),
        };
        let plan = prepare_runtime(&paths, &selection).expect("runtime");
        let all =
            std::fs::read_to_string(plan.active_root.join("lists").join("ipset-all.txt")).unwrap();
        let all_lines: Vec<&str> = all.lines().collect();
        assert!(all_lines.contains(&"1.2.3.4/32"));
        assert!(
            !all_lines.contains(&"5.6.7.8/32"),
            "whitelist entry must win over blocked: {all}"
        );
        let exclude =
            std::fs::read_to_string(plan.active_root.join("lists").join("ipset-exclude.txt"))
                .unwrap();
        assert!(exclude.lines().any(|line| line == "5.6.7.8/32"));
        let _ = std::fs::remove_dir_all(root);
    }
}
