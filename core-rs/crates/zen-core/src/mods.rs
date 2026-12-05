//! Pure parts of `mods.py`: index parsing, manifest settings, id slugs,
//! bundle import candidates and the metadata file.
//!
//! Network and filesystem access stay behind injected closures/traits; this
//! module only decides *what* would be written or fetched, and in which order,
//! so the JSON shapes of `installed_mods.json`, `mods_index.json` and
//! `mod.json` stay byte-compatible with the Python implementation.

use std::collections::BTreeMap;

use serde_json::{Map, Value, json};

use crate::autotune::sorted_strings;
use crate::settings::{GAME_FILTER_MODES, YOUTUBE_WS_MODES};

/// Author shown when none is known (`ModsManager.UNKNOWN_AUTHOR`).
pub const UNKNOWN_AUTHOR: &str = "неизвестен";
/// Number of emoji choices used on auto-registration (`_EMOJI_CHOICES`).
pub const EMOJI_CHOICES: [&str; 12] = [
    "✨", "🪄", "🔥", "⚡", "🧩", "🎮", "🌐", "🛡️", "🚀", "💎", "📦", "🧪",
];
/// File suffixes a mod may contain (`ModsManager.ALLOWED_MOD_SUFFIXES`).
pub const ALLOWED_MOD_SUFFIXES: [&str; 5] = [".txt", ".ps1", ".bat", ".json", ".lua"];
/// Metadata file name inside a mod directory.
pub const METADATA_FILENAME: &str = "mod.json";
/// Mod cores that may run on the current engine (`SUPPORTED_MOD_CORES`).
pub const SUPPORTED_MOD_CORES: [&str; 1] = ["zapret2"];
/// Public mod repository root (`_MODS_REPO_URL`).
pub const MODS_REPO_URL: &str = "https://github.com/peshk0v/Zapret-Mods";
/// Stale ids dropped from a cached index (`_STALE_INDEX_IDS`).
pub const STALE_INDEX_IDS: [&str; 1] = ["unified-by-peshk0v"];
/// TTL of the repo catalog cache (`_REPO_CATALOG_TTL_SECONDS`).
pub const REPO_CATALOG_TTL_SECONDS: u64 = 6 * 3600;
/// Directories never scanned as mod folders (`_MODS_SKIP_DIRS`).
pub const MODS_SKIP_DIRS: [&str; 2] = [".github", ".git"];
/// File suffixes a repo mod may contain (`_MODS_REPO_FILE_SUFFIXES`).
pub const REPO_FILE_SUFFIXES: [&str; 6] = [".bat", ".txt", ".ps1", ".json", ".enabled", ".lua"];
/// Repos that never count as an independent update source.
pub const EXCLUDED_MOD_REPOS: [(&str, &str); 2] = [
    ("peshk0v", "zapret-mods"),
    ("flowseal", "zapret-discord-youtube"),
];

/// Enum settings and their accepted values (`_MOD_SETTING_ENUMS`).
pub fn mod_setting_enum(id: &str) -> Option<&'static [&'static str]> {
    match id {
        "zapret_ipset_mode" => Some(&["loaded", "none", "any"]),
        "zapret_game_filter_mode" => Some(&["disabled", "tcp", "udp", "tcpudp"]),
        "youtube_ws_mode" => Some(&YOUTUBE_WS_MODES[..]),
        "tg_proxy_media_mode" => Some(&["default", "media_fix", "empty"]),
        _ => None,
    }
}

/// Short manifest keys mapped to their internal names (`_MOD_SETTING_ALIASES`).
pub fn resolve_setting_alias(key: &str) -> &str {
    match key {
        "ipset_mode" => "zapret_ipset_mode",
        "game_mode" | "game_filter_mode" => "zapret_game_filter_mode",
        "udp_exclude_ports" => "zapret_udp_exclude_ports",
        other => other,
    }
}

/// Every setting key a manifest may declare (`MOD_SETTING_KEYS`).
pub fn is_mod_setting_key(key: &str) -> bool {
    mod_setting_enum(key).is_some()
        || matches!(
            key,
            "zapret_udp_exclude_ports"
                | "tg_proxy_host"
                | "tg_proxy_dc_ip"
                | "tg_proxy_cfproxy_domain"
                | "tg_proxy_fake_tls_domain"
                | "tg_proxy_cfproxy_enabled"
                | "tg_proxy_cfproxy_priority"
                | "tg_proxy_port"
                | "tg_proxy_buf_kb"
                | "tg_proxy_pool_size"
        )
}

fn is_setting_bool(key: &str) -> bool {
    matches!(
        key,
        "tg_proxy_cfproxy_enabled" | "tg_proxy_cfproxy_priority"
    )
}

fn is_setting_string(key: &str) -> bool {
    matches!(
        key,
        "zapret_udp_exclude_ports"
            | "tg_proxy_host"
            | "tg_proxy_dc_ip"
            | "tg_proxy_cfproxy_domain"
            | "tg_proxy_fake_tls_domain"
    )
}

/// Normalize one declared setting (`_normalize_mod_setting`).
///
/// Returns `None` when the value must be dropped (unknown key, out-of-range
/// port, unparseable integer, value outside an enum).
pub fn normalize_mod_setting(key: &str, value: &Value) -> Option<Value> {
    let as_text = |value: &Value| crate::jsonio::python_str(value);
    if let Some(allowed) = mod_setting_enum(key) {
        let text = as_text(value).trim().to_ascii_lowercase();
        if key == "zapret_game_filter_mode" {
            if !GAME_FILTER_MODES.contains(&text.as_str()) && text != "all" {
                return None;
            }
            // `settings_game_filter_mode`: core `all` becomes app-level `tcpudp`.
            let app_level = match text.as_str() {
                "all" | "tcpudp" => "tcpudp",
                "tcp" => "tcp",
                "udp" => "udp",
                _ => "disabled",
            };
            return Some(Value::String(app_level.to_string()));
        }
        if allowed.contains(&text.as_str()) {
            return Some(Value::String(text));
        }
        return None;
    }
    if is_setting_bool(key) {
        return match value {
            Value::Bool(flag) => Some(Value::Bool(*flag)),
            _ => {
                let text = as_text(value).trim().to_ascii_lowercase();
                Some(Value::Bool(matches!(
                    text.as_str(),
                    "1" | "true" | "yes" | "on"
                )))
            }
        };
    }
    if key == "tg_proxy_port" {
        let port = int_value(value)?;
        return if (1..=65535).contains(&port) {
            Some(Value::Number(port.into()))
        } else {
            None
        };
    }
    if matches!(key, "tg_proxy_buf_kb" | "tg_proxy_pool_size") {
        let number = int_value(value)?;
        return if number > 0 {
            Some(Value::Number(number.into()))
        } else {
            None
        };
    }
    if is_setting_string(key) {
        return Some(Value::String(as_text(value).trim().to_string()));
    }
    None
}

/// Python `int(value)`: integers, integral floats and numeric strings parse;
/// `true`/`false` are `1`/`0`; anything else is `None`.
fn int_value(value: &Value) -> Option<i64> {
    match value {
        Value::Number(number) => number.as_i64().or_else(|| {
            number
                .as_f64()
                .filter(|float| float.fract() == 0.0)
                .map(|float| float as i64)
        }),
        Value::Bool(flag) => Some(i64::from(*flag)),
        Value::String(text) => text.trim().parse::<i64>().ok(),
        _ => None,
    }
}

/// Read the `settings` object of a manifest (`read_declared_settings`).
///
/// The result keeps manifest order and logs nothing; unknown or rejected keys
/// are simply absent, which is what Python does after its warnings.
pub fn declared_settings(metadata: &Value) -> BTreeMap<String, Value> {
    let mut result = BTreeMap::new();
    let Some(raw) = metadata.get("settings").and_then(Value::as_object) else {
        return result;
    };
    for (raw_key, raw_value) in raw {
        let key = resolve_setting_alias(raw_key.trim()).to_string();
        if let Some(normalized) = normalize_mod_setting(&key, raw_value) {
            result.insert(key, normalized);
        }
    }
    result
}

/// `_github_repo_for_mod` source check: `(owner, repo)` of an independent
/// GitHub repository, or `None` for bundled/local sources and excluded repos.
pub fn independent_github_repo(source_url: &str) -> Option<(String, String)> {
    let url = source_url.trim();
    if url.is_empty() || url.starts_with("bundled://") {
        return None;
    }
    let (owner, repo) = parse_github_repo(url)?;
    if EXCLUDED_MOD_REPOS
        .iter()
        .any(|(excluded_owner, excluded_repo)| {
            owner.eq_ignore_ascii_case(excluded_owner) && repo.eq_ignore_ascii_case(excluded_repo)
        })
    {
        return None;
    }
    Some((owner, repo))
}

/// `_normalize_github_repo` (host + path only; the API URL is the caller's).
pub fn parse_github_repo(repo_url: &str) -> Option<(String, String)> {
    let mut raw = repo_url.trim();
    if raw.is_empty() {
        return None;
    }
    if let Some(stripped) = raw.strip_suffix(".git") {
        raw = stripped;
    }
    let without_scheme = raw
        .strip_prefix("https://")
        .or_else(|| raw.strip_prefix("http://"))
        .unwrap_or(raw);
    let (authority, path) = match without_scheme.split_once('/') {
        Some((authority, path)) => (authority, path),
        None => (without_scheme, ""),
    };
    let host = authority.to_ascii_lowercase();
    if host != "github.com" && host != "www.github.com" {
        return None;
    }
    let parts: Vec<&str> = path.split('/').filter(|part| !part.is_empty()).collect();
    if parts.len() < 2 {
        return None;
    }
    Some((parts[0].to_string(), parts[1].to_string()))
}

/// The GitHub API URL for a repository (`_normalize_github_repo` third value).
pub fn github_api_url(owner: &str, repo: &str) -> String {
    format!("https://api.github.com/repos/{owner}/{repo}")
}

/// `_is_repo_mod_item`: does this index entry come from the public mod repo?
pub fn is_repo_mod_source(source_url: &str) -> bool {
    let source = source_url.trim().trim_end_matches('/');
    let root = MODS_REPO_URL.trim_end_matches('/');
    !source.is_empty() && (source == root || source.starts_with(&format!("{root}/")))
}

/// Drop stale entries and non-objects from a cached index (`fetch_index`).
pub fn normalize_index_entries(raw: &Value) -> Vec<Value> {
    let Some(items) = raw.as_array() else {
        return Vec::new();
    };
    items
        .iter()
        .filter(|item| item.is_object())
        .filter(|item| {
            let id = item
                .get("id")
                .map(crate::jsonio::python_str)
                .unwrap_or_default();
            !STALE_INDEX_IDS.contains(&id.as_str())
        })
        .cloned()
        .collect()
}

/// One parsed index entry (`ModIndexItem`), with Java-style defaults applied.
pub fn index_item(entry: &Value) -> Value {
    let text = |key: &str| {
        entry
            .get(key)
            .map(crate::jsonio::python_str)
            .unwrap_or_default()
    };
    let list = |key: &str| {
        entry
            .get(key)
            .and_then(Value::as_array)
            .map(|items| {
                Value::Array(
                    items
                        .iter()
                        .map(crate::jsonio::python_str)
                        .map(Value::String)
                        .collect(),
                )
            })
            .unwrap_or_else(|| json!([]))
    };
    let category = entry
        .get("category")
        .map(crate::jsonio::python_str)
        .filter(|value| !value.is_empty())
        .unwrap_or_else(|| "general".to_string());
    let mut object = Map::new();
    object.insert("id".into(), Value::String(text("id")));
    object.insert("name".into(), Value::String(text("name")));
    object.insert("description".into(), Value::String(text("description")));
    object.insert("author".into(), Value::String(text("author")));
    object.insert("version".into(), Value::String(text("version")));
    object.insert("source_url".into(), Value::String(text("source_url")));
    object.insert("category".into(), Value::String(category));
    object.insert("tags".into(), list("tags"));
    object.insert("dependencies".into(), list("dependencies"));
    object.insert("conflicts".into(), list("conflicts"));
    object.insert("changelog".into(), Value::String(text("changelog")));
    Value::Object(object)
}

/// One catalog row built by `discover_repo_catalog` from a `mod.json`.
pub fn catalog_entry(metadata: &Value) -> Value {
    let text = |key: &str| {
        metadata
            .get(key)
            .map(crate::jsonio::python_str)
            .unwrap_or_default()
    };
    let id = text("id").trim().to_string();
    let name = text("name");
    let author = text("author");
    let source = text("source_url");
    let category = text("category").trim().to_ascii_lowercase();
    json!({
        "id": id,
        "name": if name.is_empty() { id } else { name },
        "description": text("description"),
        "author": if author.is_empty() { UNKNOWN_AUTHOR.to_string() } else { author },
        "version": text("version"),
        "source_url": if source.is_empty() { MODS_REPO_URL.to_string() } else { source },
        "category": if category.is_empty() { "general".to_string() } else { category },
        "changelog": text("changelog"),
    })
}

/// One `catalog_data` value: `{"dir": folder, "emoji": emoji}`.
pub fn catalog_data_entry(folder: &str, metadata: &Value) -> Value {
    let emoji = metadata
        .get("emoji")
        .map(crate::jsonio::python_str)
        .unwrap_or_default()
        .trim()
        .to_string();
    json!({"dir": folder, "emoji": emoji})
}

/// `_flatten_repo_tree`: flatten jsDelivr tree nodes into relative paths.
pub fn flatten_repo_tree(nodes: &Value) -> Vec<String> {
    let mut result = Vec::new();
    let Some(items) = nodes.as_array() else {
        return result;
    };
    for node in items {
        if !node.is_object() {
            continue;
        }
        let name = node
            .get("name")
            .map(crate::jsonio::python_str)
            .unwrap_or_default()
            .trim()
            .to_string();
        if name.is_empty() {
            continue;
        }
        let kind = node
            .get("type")
            .map(crate::jsonio::python_str)
            .unwrap_or_default()
            .to_ascii_lowercase();
        if kind == "dir" || kind == "directory" {
            let children = node.get("files").cloned().unwrap_or_else(|| json!([]));
            for sub in flatten_repo_tree(&children) {
                result.push(format!("{name}/{sub}"));
            }
        } else {
            result.push(name);
        }
    }
    result
}

/// `_filter_repo_mod_files`: supported suffixes, no VCS dirs, no docs.
pub fn filter_repo_mod_files(rels: &[String]) -> Vec<String> {
    let mut result: Vec<String> = Vec::new();
    for raw in rels {
        let rel = raw.replace('\\', "/");
        if rel.is_empty() {
            continue;
        }
        let suffix = path_suffix(&rel).to_ascii_lowercase();
        if !REPO_FILE_SUFFIXES.contains(&suffix.as_str()) {
            continue;
        }
        let parts: Vec<&str> = rel.split('/').collect();
        if parts
            .iter()
            .any(|part| *part == ".github" || *part == ".git")
        {
            continue;
        }
        if rel.starts_with('.') || rel.contains("/.") {
            continue;
        }
        if rel == METADATA_FILENAME {
            result.push(rel);
            continue;
        }
        let name = parts.last().copied().unwrap_or("").to_ascii_lowercase();
        if name.starts_with("readme")
            || name.starts_with("license")
            || name.starts_with("changelog")
        {
            continue;
        }
        result.push(rel);
    }
    sorted_unique(result)
}

fn sorted_unique(values: Vec<String>) -> Vec<String> {
    let mut result: Vec<String> = Vec::new();
    let mut sorted = sorted_strings(&values);
    sorted.dedup();
    result.append(&mut sorted);
    result
}

/// Lower-case suffix including the dot (`Path.suffix.lower()`).
pub fn path_suffix(path: &str) -> String {
    let name = path.rsplit('/').next().unwrap_or(path);
    match name.rfind('.') {
        Some(index) if index > 0 => name[index..].to_ascii_lowercase(),
        _ => String::new(),
    }
}

/// `_is_supported_mod_file`: the manifest is always supported.
pub fn is_supported_mod_file(name: &str) -> bool {
    name == METADATA_FILENAME || ALLOWED_MOD_SUFFIXES.contains(&path_suffix(name).as_str())
}

/// `_is_supported_mod_path`: not the manifest, supported suffix.
pub fn is_supported_mod_path(relative_path: &str) -> bool {
    let normalized = relative_path.trim().replace('\\', "/");
    let name = normalized.rsplit('/').next().unwrap_or("");
    name != METADATA_FILENAME && ALLOWED_MOD_SUFFIXES.contains(&path_suffix(name).as_str())
}

/// `_safe_mod_file` guard: relative, no `..`, supported suffix.
///
/// Returns `Ok(())` when the path may be used, `Err` with the Python message
/// otherwise. Absolute and escaping paths are both rejected.
pub fn validate_mod_relative_path(relative_path: &str) -> Result<(), String> {
    let rel = relative_path.trim().replace('\\', "/");
    if !is_supported_mod_path(&rel) {
        return Err("Modification files can only be .txt, .ps1, .bat, or .lua.".into());
    }
    if rel.is_empty() || rel.starts_with('/') {
        return Err("Invalid modification file path.".into());
    }
    if rel.split('/').any(|part| part == "..") {
        return Err("Invalid modification file path.".into());
    }
    Ok(())
}

/// `.bat` files at the bundle root that may satisfy the runtime
/// (`_scan_general_scripts` minus `service*.bat`, sorted, case-insensitive).
pub fn general_scripts(names: &[String]) -> Vec<String> {
    let mut scripts: Vec<String> = names
        .iter()
        .filter(|name| path_suffix(name) == ".bat")
        .filter(|name| !name.to_ascii_lowercase().starts_with("service"))
        .cloned()
        .collect();
    scripts.sort();
    scripts
}

/// `_dedupe_general_names`: case-insensitive dedupe keeping the first spelling.
pub fn dedupe_general_names(names: &[String]) -> Vec<String> {
    let mut seen = std::collections::HashSet::new();
    let mut result = Vec::new();
    for name in names {
        let lowered = name.to_ascii_lowercase();
        if seen.insert(lowered) {
            result.push(name.clone());
        }
    }
    result
}

/// One import candidate, separated into the buckets `_collect_import_candidates` uses.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ImportCandidates {
    /// Root-relative name -> source index (first wins).
    pub general: BTreeMap<String, usize>,
    /// Name -> source indexes (all copies of a list file).
    pub lists: BTreeMap<String, Vec<usize>>,
    /// Name -> source index.
    pub bins: BTreeMap<String, usize>,
    /// Name -> source index.
    pub utils: BTreeMap<String, usize>,
    /// Name -> source index.
    pub lua: BTreeMap<String, usize>,
}

/// A file considered during import, relative to the staged root.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StagedFile {
    /// Relative path with `/` separators.
    pub relative: String,
    /// Lower-case parent directory name (`""` at the root).
    pub parent_lower: String,
    /// `Some(true)` when the file looks like a runtime list (read by caller).
    pub looks_like_list: bool,
}

impl StagedFile {
    pub fn new(relative: &str, parent_lower: &str, looks_like_list: bool) -> Self {
        Self {
            relative: relative.replace('\\', "/"),
            parent_lower: parent_lower.to_string(),
            looks_like_list,
        }
    }

    fn name(&self) -> &str {
        self.relative.rsplit('/').next().unwrap_or(&self.relative)
    }
}

/// Classify staged files exactly like `_collect_import_candidates`.
///
/// `index` is the file's original position so the caller can map back to a
/// source path without this module touching the filesystem.
pub fn collect_import_candidates(files: &[StagedFile]) -> ImportCandidates {
    let mut candidates = ImportCandidates::default();
    for (index, file) in files.iter().enumerate() {
        if !is_supported_mod_file(file.name()) {
            continue;
        }
        let name = file.name().to_string();
        let lowered = name.to_ascii_lowercase();
        let suffix = path_suffix(&name);
        if suffix == ".bat" && !lowered.starts_with("service") {
            candidates.general.entry(name).or_insert(index);
            continue;
        }
        if suffix == ".lua" {
            candidates.lua.entry(name).or_insert(index);
            continue;
        }
        if suffix == ".txt" {
            if lowered.starts_with("readme")
                || lowered.starts_with("license")
                || lowered.starts_with("changelog")
            {
                continue;
            }
            if file.parent_lower == "lists"
                || lowered.starts_with("list-")
                || lowered.starts_with("ipset")
                || lowered.starts_with("hosts")
            {
                candidates.lists.entry(name).or_default().push(index);
                continue;
            }
            if file.looks_like_list {
                candidates.lists.entry(name).or_default().push(index);
                continue;
            }
        }
        if suffix == ".ps1" || file.parent_lower == "utils" {
            candidates.utils.entry(name).or_insert(index);
        }
    }
    candidates
}

/// `_looks_like_runtime_list`: non-empty sample containing a list marker.
pub fn looks_like_runtime_list(sample: &str) -> bool {
    let head: String = sample.chars().take(4096).collect();
    if head.trim().is_empty() {
        return false;
    }
    let lowered = head.to_ascii_lowercase();
    [".com", ".gg", ".ru", ".net", "/", ":"]
        .iter()
        .any(|marker| lowered.contains(marker))
}

/// `_build_bundle_description`: `General: N | Lists: M`.
pub fn build_bundle_description(general_scripts: usize, list_files: usize) -> String {
    let mut parts = Vec::new();
    if general_scripts > 0 {
        parts.push(format!("General: {general_scripts}"));
    }
    if list_files > 0 {
        parts.push(format!("Lists: {list_files}"));
    }
    parts.join(" | ")
}

/// `_unique_mod_id`: slugify the name, then append a UTC timestamp.
pub fn unique_mod_id(name: &str, stamp: &str) -> String {
    let slug = slugify(name);
    format!("{slug}-{stamp}")
}

/// `re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-").lower() or "mod"`.
pub fn slugify(name: &str) -> String {
    let mut result = String::new();
    let mut last_dash = false;
    for ch in name.chars() {
        if ch.is_ascii_alphanumeric() || ch == '_' || ch == '-' {
            result.push(ch);
            last_dash = ch == '-';
        } else if !last_dash {
            result.push('-');
            last_dash = true;
        }
    }
    let trimmed = result.trim_matches('-').to_ascii_lowercase();
    if trimmed.is_empty() {
        "mod".into()
    } else {
        trimmed
    }
}

/// The `mod.json` payload written next to a bundle (`_metadata_json`).
///
/// `extra` keys are merged unless they collide with a fixed key; `schema` and
/// `id` are never overridden, exactly like the Python loop.
pub fn metadata_payload(entry: &Value, extra: Option<&Value>) -> Value {
    let text = |key: &str| {
        entry
            .get(key)
            .map(crate::jsonio::python_str)
            .unwrap_or_default()
    };
    let id = text("id");
    let name = text("name");
    let author = text("author");
    let mut payload = Map::new();
    payload.insert("schema".into(), Value::String("zapret-zen-mod-v1".into()));
    payload.insert("id".into(), Value::String(id.clone()));
    payload.insert(
        "name".into(),
        Value::String(if name.is_empty() { id } else { name }),
    );
    payload.insert("description".into(), Value::String(text("description")));
    payload.insert(
        "author".into(),
        Value::String(if author.is_empty() {
            UNKNOWN_AUTHOR.into()
        } else {
            author
        }),
    );
    payload.insert("version".into(), Value::String(text("version")));
    payload.insert("source_url".into(), Value::String(text("source_url")));
    payload.insert("source_type".into(), Value::String(text("source_type")));
    payload.insert("emoji".into(), Value::String(text("emoji")));
    if let Some(extra) = extra.and_then(Value::as_object) {
        for (key, value) in extra {
            if payload.contains_key(key) || key == "schema" || key == "id" {
                continue;
            }
            payload.insert(key.clone(), value.clone());
        }
    }
    Value::Object(payload)
}

/// The core a manifest targets, defaulting to `zapret2` (`"core"` key).
pub fn manifest_core(metadata: &Value) -> String {
    metadata
        .get("core")
        .map(crate::jsonio::python_str)
        .map(|value| value.trim().to_ascii_lowercase())
        .filter(|value| !value.is_empty())
        .unwrap_or_else(|| "zapret2".into())
}

/// Is the manifest's core supported by the current engine?
pub fn manifest_core_supported(metadata: &Value) -> bool {
    SUPPORTED_MOD_CORES.contains(&manifest_core(metadata).as_str())
}

/// `enabled_mod_ids=sorted({...})` after enabling or disabling a mod.
pub fn sorted_enabled_ids(installed: &[Value]) -> Vec<String> {
    let mut ids: Vec<String> = installed
        .iter()
        .filter(|item| {
            item.get("enabled")
                .is_some_and(crate::jsonio::python_truthy)
        })
        .map(|item| {
            item.get("id")
                .map(crate::jsonio::python_str)
                .unwrap_or_default()
        })
        .filter(|id| !id.is_empty())
        .collect();
    ids.sort();
    ids
}

/// `move(mod_id, direction)`: the new index after moving, or `None`.
pub fn moved_index(len: usize, index: usize, direction: i32) -> Option<usize> {
    if index >= len {
        return None;
    }
    let last = len.saturating_sub(1);
    let target = (index as i64 + direction as i64).clamp(0, last as i64) as usize;
    if target == index { None } else { Some(target) }
}

/// Apply a move to an ordered id list (`move` without I/O).
pub fn move_entry(ids: &[String], mod_id: &str, direction: i32) -> Vec<String> {
    let mut items = ids.to_vec();
    let Some(index) = items.iter().position(|id| id == mod_id) else {
        return items;
    };
    let Some(target) = moved_index(items.len(), index, direction) else {
        return items;
    };
    let item = items.remove(index);
    items.insert(target, item);
    items
}

/// `_cleanup_orphaned_installed`: keep only entries whose path exists.
pub fn partition_orphans(
    installed: &[Value],
    exists: impl Fn(&str) -> bool,
) -> (Vec<Value>, Vec<String>) {
    let mut kept = Vec::new();
    let mut removed = Vec::new();
    for item in installed {
        let path = item
            .get("path")
            .map(crate::jsonio::python_str)
            .unwrap_or_default();
        if exists(&path) {
            kept.push(item.clone());
        } else {
            removed.push(
                item.get("id")
                    .map(crate::jsonio::python_str)
                    .unwrap_or_default(),
            );
        }
    }
    (kept, removed)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn setting_aliases_resolve_short_names() {
        assert_eq!(resolve_setting_alias("ipset_mode"), "zapret_ipset_mode");
        assert_eq!(
            resolve_setting_alias("game_mode"),
            "zapret_game_filter_mode"
        );
        assert_eq!(
            resolve_setting_alias("game_filter_mode"),
            "zapret_game_filter_mode"
        );
        assert_eq!(
            resolve_setting_alias("udp_exclude_ports"),
            "zapret_udp_exclude_ports"
        );
        assert_eq!(resolve_setting_alias("tg_proxy_port"), "tg_proxy_port");
    }

    #[test]
    fn normalize_enum_settings() {
        assert_eq!(
            normalize_mod_setting("zapret_ipset_mode", &json!("ANY")).unwrap(),
            json!("any")
        );
        assert!(normalize_mod_setting("zapret_ipset_mode", &json!("bogus")).is_none());
        assert_eq!(
            normalize_mod_setting("zapret_game_filter_mode", &json!("all")).unwrap(),
            json!("tcpudp")
        );
        assert_eq!(
            normalize_mod_setting("zapret_game_filter_mode", &json!("tcp")).unwrap(),
            json!("tcp")
        );
        assert!(normalize_mod_setting("zapret_game_filter_mode", &json!("nope")).is_none());
        assert_eq!(
            normalize_mod_setting("youtube_ws_mode", &json!("ws-disorder2")).unwrap(),
            json!("ws-disorder2")
        );
        assert_eq!(
            normalize_mod_setting("tg_proxy_media_mode", &json!("media_fix")).unwrap(),
            json!("media_fix")
        );
    }

    #[test]
    fn normalize_bool_port_and_int_settings() {
        assert_eq!(
            normalize_mod_setting("tg_proxy_cfproxy_enabled", &json!("yes")).unwrap(),
            json!(true)
        );
        assert_eq!(
            normalize_mod_setting("tg_proxy_cfproxy_enabled", &json!(false)).unwrap(),
            json!(false)
        );
        assert_eq!(
            normalize_mod_setting("tg_proxy_port", &json!("443")).unwrap(),
            json!(443)
        );
        assert!(normalize_mod_setting("tg_proxy_port", &json!(0)).is_none());
        assert!(normalize_mod_setting("tg_proxy_port", &json!(70000)).is_none());
        assert!(normalize_mod_setting("tg_proxy_port", &json!("abc")).is_none());
        assert_eq!(
            normalize_mod_setting("tg_proxy_buf_kb", &json!(64)).unwrap(),
            json!(64)
        );
        assert!(normalize_mod_setting("tg_proxy_buf_kb", &json!(-1)).is_none());
        assert_eq!(
            normalize_mod_setting("tg_proxy_host", &json!(" 1.2.3.4 ")).unwrap(),
            json!("1.2.3.4")
        );
    }

    #[test]
    fn declared_settings_apply_aliases_and_skip_rejected() {
        let metadata = json!({
            "settings": {
                "ipset_mode": "loaded",
                "game_mode": "all",
                "tg_proxy_port": 99999,
                "unknown_key": 1,
                "tg_proxy_host": "host.example"
            }
        });
        let settings = declared_settings(&metadata);
        assert_eq!(settings.get("zapret_ipset_mode"), Some(&json!("loaded")));
        assert_eq!(
            settings.get("zapret_game_filter_mode"),
            Some(&json!("tcpudp"))
        );
        assert_eq!(settings.get("tg_proxy_host"), Some(&json!("host.example")));
        assert!(!settings.contains_key("tg_proxy_port"));
        assert!(!settings.contains_key("unknown_key"));
        assert_eq!(settings.len(), 3);
    }

    #[test]
    fn github_repo_parsing_and_exclusions() {
        assert_eq!(
            parse_github_repo("https://github.com/Owner/Repo"),
            Some(("Owner".into(), "Repo".into()))
        );
        assert_eq!(
            parse_github_repo("https://github.com/Owner/Repo.git"),
            Some(("Owner".into(), "Repo".into()))
        );
        // A trailing slash means `.git` is not stripped: Python keeps `Repo.git`.
        assert_eq!(
            parse_github_repo("https://github.com/Owner/Repo.git/"),
            Some(("Owner".into(), "Repo.git".into()))
        );
        assert_eq!(
            parse_github_repo("https://www.github.com/o/r/tree/main"),
            Some(("o".into(), "r".into()))
        );
        assert_eq!(parse_github_repo("https://gitlab.com/o/r"), None);
        assert_eq!(parse_github_repo("https://github.com/onlyowner"), None);
        assert_eq!(
            independent_github_repo("https://github.com/peshk0v/Zapret-Mods"),
            None
        );
        assert_eq!(
            independent_github_repo("https://github.com/Flowseal/zapret-discord-youtube"),
            None
        );
        assert_eq!(
            independent_github_repo("https://github.com/Someone/Cool-Mod"),
            Some(("Someone".into(), "Cool-Mod".into()))
        );
        assert_eq!(independent_github_repo("bundled://x"), None);
        assert_eq!(github_api_url("a", "b"), "https://api.github.com/repos/a/b");
    }

    #[test]
    fn repo_mod_source_detection() {
        assert!(is_repo_mod_source(MODS_REPO_URL));
        assert!(is_repo_mod_source(
            "https://github.com/peshk0v/Zapret-Mods/"
        ));
        assert!(!is_repo_mod_source("https://github.com/other/repo"));
        assert!(!is_repo_mod_source(""));
    }

    #[test]
    fn index_normalization_drops_stale_and_non_objects() {
        let raw = json!([
            {"id": "keep-me", "name": "Keep"},
            {"id": "unified-by-peshk0v"},
            "string",
            {"name": "no-id"}
        ]);
        let entries = normalize_index_entries(&raw);
        assert_eq!(entries.len(), 2);
        assert_eq!(entries[0]["id"], "keep-me");
        assert_eq!(entries[1]["id"], Value::Null);
        assert!(normalize_index_entries(&json!({})).is_empty());
    }

    #[test]
    fn index_item_applies_defaults() {
        let item = index_item(&json!({"id": "x", "name": "X", "tags": ["a", 1]}));
        assert_eq!(item["category"], "general");
        assert_eq!(item["tags"], json!(["a", "1"]));
        assert_eq!(item["dependencies"], json!([]));
        assert_eq!(item["changelog"], "");
        let key_order: Vec<&String> = item.as_object().unwrap().keys().collect();
        assert_eq!(key_order[0], "id");
        assert_eq!(key_order[1], "name");
    }

    #[test]
    fn catalog_entry_defaults_author_and_source() {
        let entry = catalog_entry(&json!({"id": "m1", "description": "d"}));
        assert_eq!(entry["name"], "m1");
        assert_eq!(entry["author"], UNKNOWN_AUTHOR);
        assert_eq!(entry["source_url"], MODS_REPO_URL);
        assert_eq!(entry["category"], "general");
        let data = catalog_data_entry("folder", &json!({"emoji": " 🔥 "}));
        assert_eq!(data["dir"], "folder");
        assert_eq!(data["emoji"], "🔥");
    }

    #[test]
    fn flatten_repo_tree_walks_directories() {
        let tree = json!([
            {"name": "a", "type": "file"},
            {"name": "d", "type": "dir", "files": [
                {"name": "b.txt", "type": "file"},
                {"name": "e", "type": "directory", "files": [
                    {"name": "c.lua", "type": "file"}
                ]}
            ]}
        ]);
        assert_eq!(flatten_repo_tree(&tree), vec!["a", "d/b.txt", "d/e/c.lua"]);
    }

    #[test]
    fn repo_file_filtering_matches_python() {
        let rels = vec![
            "general.bat".to_string(),
            "README.md".to_string(),
            "readme.txt".to_string(),
            "LICENSE.txt".to_string(),
            "mod.json".to_string(),
            ".github/workflow.yml".to_string(),
            "lists/list-general.txt".to_string(),
            "photo.png".to_string(),
            "general.bat".to_string(),
        ];
        assert_eq!(
            filter_repo_mod_files(&rels),
            vec!["general.bat", "lists/list-general.txt", "mod.json"]
        );
    }

    #[test]
    fn mod_file_support_and_path_guard() {
        assert!(is_supported_mod_file("mod.json"));
        assert!(is_supported_mod_file("general.BAT"));
        assert!(!is_supported_mod_file("image.png"));
        assert!(is_supported_mod_path("lists/list-general.txt"));
        assert!(!is_supported_mod_path("mod.json"));
        assert!(validate_mod_relative_path("lists/list-general.txt").is_ok());
        assert!(validate_mod_relative_path("../escape.txt").is_err());
        assert!(validate_mod_relative_path("/abs.txt").is_err());
        assert!(validate_mod_relative_path("image.png").is_err());
    }

    #[test]
    fn general_scripts_sort_and_skip_service() {
        let names = vec![
            "Service.bat".to_string(),
            "b.bat".to_string(),
            "a.bat".to_string(),
            "readme.txt".to_string(),
        ];
        assert_eq!(general_scripts(&names), vec!["a.bat", "b.bat"]);
        assert_eq!(
            dedupe_general_names(&["A.bat".into(), "a.bat".into(), "B.bat".into()]),
            vec!["A.bat", "B.bat"]
        );
    }

    #[test]
    fn import_candidates_classify_files() {
        let files = vec![
            StagedFile::new("general.bat", "", false),
            StagedFile::new("alt/general.bat", "alt", false),
            StagedFile::new("service.bat", "", false),
            StagedFile::new("extra.lua", "", false),
            StagedFile::new("lists/list-general.txt", "lists", false),
            StagedFile::new("hosts.txt", "", true),
            StagedFile::new("readme.txt", "", true),
            StagedFile::new("run.ps1", "", false),
            StagedFile::new("utils/helper.txt", "utils", false),
            StagedFile::new("data.bin", "", false),
        ];
        let candidates = collect_import_candidates(&files);
        assert_eq!(candidates.general.get("general.bat"), Some(&0));
        assert_eq!(candidates.general.get("alt/general.bat"), None);
        assert_eq!(candidates.lua.len(), 1);
        assert_eq!(candidates.lists.get("list-general.txt"), Some(&vec![4]));
        assert_eq!(candidates.lists.get("hosts.txt"), Some(&vec![5]));
        assert!(!candidates.lists.contains_key("readme.txt"));
        assert!(candidates.utils.contains_key("run.ps1"));
        assert!(candidates.utils.contains_key("helper.txt"));
        assert!(candidates.bins.is_empty());
    }

    #[test]
    fn runtime_list_detection() {
        assert!(looks_like_runtime_list("example.com\n"));
        assert!(looks_like_runtime_list("1.2.3.4/32"));
        assert!(!looks_like_runtime_list("   "));
        assert!(!looks_like_runtime_list("just plain words"));
    }

    #[test]
    fn bundle_description_format() {
        assert_eq!(build_bundle_description(2, 3), "General: 2 | Lists: 3");
        assert_eq!(build_bundle_description(0, 1), "Lists: 1");
        assert_eq!(build_bundle_description(1, 0), "General: 1");
        assert_eq!(build_bundle_description(0, 0), "");
    }

    #[test]
    fn unique_mod_id_slugifies() {
        assert_eq!(slugify("My Cool Mod!"), "my-cool-mod");
        assert_eq!(slugify("---"), "mod");
        assert_eq!(slugify(""), "mod");
        assert_eq!(slugify("a__b"), "a__b");
        assert_eq!(
            unique_mod_id("Cool Mod", "20260101120000"),
            "cool-mod-20260101120000"
        );
    }

    #[test]
    fn metadata_payload_shape_and_extra_merge() {
        let entry = json!({
            "id": "m1",
            "name": "",
            "author": "",
            "version": "1.0",
            "source_type": "zapret_bundle",
            "emoji": "🔥"
        });
        let payload = metadata_payload(&entry, Some(&json!({"core": "zapret2", "id": "hijack"})));
        assert_eq!(payload["schema"], "zapret-zen-mod-v1");
        assert_eq!(payload["name"], "m1");
        assert_eq!(payload["author"], UNKNOWN_AUTHOR);
        assert_eq!(payload["core"], "zapret2");
        assert_eq!(payload["id"], "m1");
        let keys: Vec<&String> = payload.as_object().unwrap().keys().collect();
        assert_eq!(
            keys,
            vec![
                "schema",
                "id",
                "name",
                "description",
                "author",
                "version",
                "source_url",
                "source_type",
                "emoji",
                "core"
            ]
        );
    }

    #[test]
    fn manifest_core_defaults_to_zapret2() {
        assert_eq!(manifest_core(&json!({})), "zapret2");
        assert_eq!(manifest_core(&json!({"core": "zapret"})), "zapret");
        assert!(manifest_core_supported(&json!({})));
        assert!(manifest_core_supported(&json!({"core": "ZAPRET2"})));
        assert!(!manifest_core_supported(&json!({"core": "zapret"})));
    }

    #[test]
    fn sorted_enabled_ids_filters_and_sorts() {
        let installed = vec![
            json!({"id": "b", "enabled": true}),
            json!({"id": "a", "enabled": true}),
            json!({"id": "c", "enabled": false}),
        ];
        assert_eq!(sorted_enabled_ids(&installed), vec!["a", "b"]);
    }

    #[test]
    fn move_entry_clamps_and_reorders() {
        let ids = vec!["a".to_string(), "b".to_string(), "c".to_string()];
        assert_eq!(move_entry(&ids, "a", -1), ids);
        assert_eq!(move_entry(&ids, "a", 1), vec!["b", "a", "c"]);
        // `c` at the last index clamps back to itself: no move.
        assert_eq!(move_entry(&ids, "c", 5), ids);
        // `c` moving up swaps with `b`.
        assert_eq!(move_entry(&ids, "c", -1), vec!["a", "c", "b"]);
        assert_eq!(move_entry(&ids, "missing", 1), ids);
        assert_eq!(moved_index(3, 0, -1), None);
    }

    #[test]
    fn partition_orphans_keeps_existing() {
        let installed = vec![
            json!({"id": "keep", "path": "/m/keep"}),
            json!({"id": "gone", "path": "/m/gone"}),
        ];
        let (kept, removed) = partition_orphans(&installed, |path| path == "/m/keep");
        assert_eq!(kept.len(), 1);
        assert_eq!(removed, vec!["gone"]);
    }
}
