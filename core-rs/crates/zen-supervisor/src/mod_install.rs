//! Mod installation and import: Zapret-Mods bundles, GitHub repositories and
//! local files/folders/zips.
//!
//! Everything writes the same `installed_mods.json`/`mods/<id>` layout as the
//! Python manager, so the editor and the Python fallback stay compatible.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde_json::{Value, json};
use zen_core::jsonio::{python_str, python_truthy, read_json_value, write_json_pretty};
use zen_core::mods;
use zen_core::updates;
use zen_platform::archive::extract_zip;
use zen_platform::http::HttpClient;

use crate::protocol::ActionError;
use crate::supervisor::Supervisor;

const METADATA_FILENAME: &str = "mod.json";
const UNKNOWN_AUTHOR: &str = "неизвестен";
const RAW_BASE: &str = "https://raw.githubusercontent.com/peshk0v/Zapret-Mods/main";
const MIRROR_BASE: &str = "https://cdn.jsdelivr.net/gh/peshk0v/Zapret-Mods@main";
const CONTENTS_API: &str = "https://api.github.com/repos/peshk0v/Zapret-Mods/contents";
const TREE_API: &str = "https://data.jsdelivr.com/v1/packages/gh/peshk0v/Zapret-Mods@main";
const CATALOG_FILE: &str = "mods_catalog.json";

#[derive(Default)]
struct Candidates {
    general: BTreeMap<String, PathBuf>,
    lists: BTreeMap<String, Vec<PathBuf>>,
    utils: BTreeMap<String, PathBuf>,
    lua: BTreeMap<String, PathBuf>,
}

fn string_field(value: &Value, key: &str) -> String {
    value.get(key).map(python_str).unwrap_or_default()
}

fn path_string(path: &Path) -> String {
    path.to_string_lossy().into_owned()
}

fn read_text(path: &Path) -> Option<String> {
    std::fs::read(path)
        .ok()
        .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
}

fn supported_file(path: &Path) -> bool {
    path.extension()
        .and_then(|extension| extension.to_str())
        .map(|extension| {
            matches!(
                extension.to_ascii_lowercase().as_str(),
                "txt" | "ps1" | "bat" | "json" | "lua"
            )
        })
        .unwrap_or(false)
}

fn metadata_text(entry: &Value, extra: Option<&Value>) -> String {
    serde_json::to_string_pretty(&mods::metadata_payload(entry, extra)).unwrap_or_default()
}

fn scan_candidates(root: &Path) -> Candidates {
    let mut candidates = Candidates::default();
    collect_candidates(root, &mut candidates);
    candidates
}

fn collect_candidates(directory: &Path, candidates: &mut Candidates) {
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
                collect_candidates(&path, candidates);
            }
            continue;
        }
        if !path.is_file() || !supported_file(&path) {
            continue;
        }
        let name = path
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("")
            .to_string();
        let lowered = name.to_ascii_lowercase();
        let extension = path
            .extension()
            .and_then(|extension| extension.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        let parent = path
            .parent()
            .and_then(Path::file_name)
            .map(|name| name.to_string_lossy().to_ascii_lowercase())
            .unwrap_or_default();
        if extension == "bat" {
            if !lowered.starts_with("service") {
                candidates.general.entry(name).or_insert(path);
            }
            continue;
        }
        if extension == "lua" {
            candidates.lua.entry(name).or_insert(path);
            continue;
        }
        if extension == "txt" {
            if lowered.starts_with("readme")
                || lowered.starts_with("license")
                || lowered.starts_with("changelog")
            {
                continue;
            }
            let list_named = parent == "lists"
                || lowered.starts_with("list-")
                || lowered.starts_with("ipset")
                || lowered.starts_with("hosts");
            let sample = read_text(&path).unwrap_or_default();
            if list_named || mods::looks_like_runtime_list(&sample) {
                candidates.lists.entry(name).or_default().push(path);
                continue;
            }
        }
        if extension == "ps1" || parent == "utils" {
            candidates.utils.entry(name).or_insert(path);
        }
    }
}

fn staged_metadata(root: &Path) -> Option<Value> {
    let mut stack = vec![root.to_path_buf()];
    while let Some(directory) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(&directory) else {
            continue;
        };
        let mut children: Vec<PathBuf> = Vec::new();
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_dir() {
                children.push(path);
            } else if path.file_name().and_then(|name| name.to_str()) == Some(METADATA_FILENAME) {
                if let Some(text) = read_text(&path) {
                    if let Ok(value) =
                        serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}'))
                    {
                        if value.is_object() {
                            return Some(value);
                        }
                    }
                }
            }
        }
        children.sort();
        children.reverse();
        stack.extend(children);
    }
    None
}

fn merged_list(paths: &[PathBuf]) -> String {
    let mut merged: Vec<String> = Vec::new();
    for path in paths {
        let text = read_text(path).unwrap_or_default();
        for raw in text.lines() {
            let line = raw.trim();
            if line.is_empty() || merged.iter().any(|item| item == line) {
                continue;
            }
            merged.push(line.to_string());
        }
    }
    if merged.is_empty() {
        String::new()
    } else {
        format!("{}\n", merged.join("\n"))
    }
}

fn materialize_candidates(target: &Path, candidates: &Candidates) -> Result<(), ActionError> {
    if target.exists() {
        let _ = std::fs::remove_dir_all(target);
    }
    for folder in ["lists", "utils", "lua"] {
        std::fs::create_dir_all(target.join(folder))?;
    }
    for (name, source) in &candidates.general {
        std::fs::copy(source, target.join(name))?;
    }
    for (name, source) in &candidates.lua {
        std::fs::copy(source, target.join("lua").join(name))?;
    }
    for (name, source) in &candidates.utils {
        std::fs::copy(source, target.join("utils").join(name))?;
    }
    for (name, sources) in &candidates.lists {
        std::fs::write(target.join("lists").join(name), merged_list(sources))?;
    }
    Ok(())
}

impl Supervisor {
    fn enable_installed_mod(&mut self, mod_id: &str) -> Result<(), ActionError> {
        let mut items = self.installed_mods_raw();
        for item in &mut items {
            if string_field(item, "id") == mod_id {
                if let Some(object) = item.as_object_mut() {
                    object.insert("enabled".into(), json!(true));
                }
            }
        }
        self.write_installed_mods(&items)?;
        let enabled = mods::sorted_enabled_ids(&items);
        self.settings
            .update(|settings| settings.enabled_mod_ids = enabled)?;
        self.rebuild_merge()?;
        self.apply_declared_settings(mod_id)?;
        self.check_mod_welcome(mod_id)?;
        Ok(())
    }

    /// `_import_staged_bundle`: validate a staged tree and register it.
    fn import_staged_bundle(
        &mut self,
        staged_root: &Path,
        suggested_name: &str,
        display_name: Option<&str>,
        author: &str,
        description: &str,
        source_url: &str,
    ) -> Result<Value, ActionError> {
        let metadata = staged_metadata(staged_root).unwrap_or(Value::Null);
        let mut suggested_name = suggested_name.to_string();
        let mut display_name = display_name.unwrap_or("").to_string();
        let mut author = author.to_string();
        let mut description = description.to_string();
        let mut source_url = source_url.to_string();
        if metadata.is_object() {
            if !mods::manifest_core_supported(&metadata) {
                let core = mods::manifest_core(&metadata);
                return Err(ActionError::new(format!(
                    "Модификация собрана для ядра {core:?}, а приложение работает на zapret2 (winws2.exe). Нужен манифест с \"core\": \"zapret2\" и стратегии без --dpi-desync."
                )));
            }
            let meta_name = string_field(&metadata, "name");
            if !meta_name.is_empty() {
                suggested_name = meta_name.clone();
                if display_name.is_empty() {
                    display_name = meta_name;
                }
            }
            let meta_author = string_field(&metadata, "author");
            if !meta_author.is_empty() {
                author = meta_author;
            }
            let meta_description = string_field(&metadata, "description");
            if !meta_description.is_empty() {
                description = meta_description;
            }
            let meta_source = string_field(&metadata, "source_url");
            if !meta_source.is_empty() {
                source_url = meta_source;
            }
        }

        let candidates = scan_candidates(staged_root);
        let general_scripts: Vec<String> = candidates.general.keys().cloned().collect();
        if general_scripts.is_empty() && candidates.lists.is_empty() {
            return Err(ActionError::new(
                "Не найдено ни одного совместимого general-файла или списка. Добавьте .bat-конфиг или .txt-листы Zapret.",
            ));
        }

        let mod_id =
            mods::unique_mod_id(&suggested_name, &zen_core::time::utc_now().compact_stamp());
        let target = self.paths.mods_dir.join(&mod_id);
        materialize_candidates(&target, &candidates)?;

        let now = zen_core::time::utc_now();
        let display = if !display_name.is_empty() {
            display_name
        } else {
            suggested_name
        };
        let description = if description.is_empty() {
            mods::build_bundle_description(general_scripts.len(), candidates.lists.len())
        } else {
            description
        };
        let entry = json!({
            "id": mod_id,
            "version": if metadata.is_object() {
                let version = string_field(&metadata, "version");
                if version.is_empty() { now.date() } else { version }
            } else {
                now.date()
            },
            "path": path_string(&target),
            "name": display,
            "author": if author.is_empty() { UNKNOWN_AUTHOR } else { author.as_str() },
            "description": description,
            "source_url": source_url,
            "enabled": true,
            "source_type": "zapret_bundle",
            "general_scripts": general_scripts,
            "emoji": crate::mods::emoji_for(&mod_id),
            "installed_at": now.isoformat(),
        });
        let mut items = self.installed_mods_raw();
        items.insert(0, entry.clone());
        self.write_installed_mods(&items)?;
        let extra = metadata.is_object().then_some(&metadata);
        std::fs::write(target.join(METADATA_FILENAME), metadata_text(&entry, extra))?;
        let enabled = mods::sorted_enabled_ids(&items);
        self.settings
            .update(|settings| settings.enabled_mod_ids = enabled)?;
        self.rebuild_merge()?;
        self.apply_declared_settings(&mod_id)?;
        self.check_mod_welcome(&mod_id)?;
        Ok(entry)
    }

    fn stage_source(&self, source: &Path, staged_root: &Path) -> Result<(), ActionError> {
        if source.is_dir() {
            let mut target = staged_root.join(
                source
                    .file_name()
                    .map(|name| name.to_string_lossy().into_owned())
                    .unwrap_or_else(|| "mod".to_string()),
            );
            if target.exists() {
                target = staged_root.join(format!(
                    "{}_{}",
                    source
                        .file_name()
                        .map(|name| name.to_string_lossy().into_owned())
                        .unwrap_or_else(|| "mod".to_string()),
                    zen_core::time::utc_now().compact_stamp()
                ));
            }
            copy_filtered(source, &target)?;
            return Ok(());
        }
        if source
            .extension()
            .and_then(|extension| extension.to_str())
            .is_some_and(|extension| extension.eq_ignore_ascii_case("zip"))
        {
            let unpack = staged_root.join(format!(
                "{}_{}",
                source
                    .file_stem()
                    .map(|name| name.to_string_lossy().into_owned())
                    .unwrap_or_else(|| "mod".to_string()),
                zen_core::time::utc_now().compact_stamp()
            ));
            std::fs::create_dir_all(&unpack)?;
            extract_zip(source, &unpack).map_err(|error| ActionError::new(error.to_string()))?;
            return Ok(());
        }
        if supported_file(source) {
            let name = source
                .file_name()
                .map(|name| name.to_string_lossy().into_owned())
                .unwrap_or_else(|| "mod.txt".to_string());
            std::fs::copy(source, staged_root.join(name))?;
        }
        Ok(())
    }

    /// `ModsManager.import_from_paths`.
    pub fn import_mod_from_paths(&mut self, paths: &[String]) -> Result<Value, ActionError> {
        let sources: Vec<PathBuf> = paths
            .iter()
            .map(|path| path.trim())
            .filter(|path| !path.is_empty())
            .map(PathBuf::from)
            .collect();
        if sources.is_empty() {
            return Err(ActionError::new("Nothing was selected for import."));
        }
        for source in &sources {
            if !source.exists() {
                return Err(ActionError::new(format!(
                    "Path not found: {}",
                    source.display()
                )));
            }
        }
        let temp_root = self
            .paths
            .cache_dir
            .join(format!("mod-import-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&temp_root);
        let staged = temp_root.join("staged");
        std::fs::create_dir_all(&staged)?;
        let result = (|| -> Result<Value, ActionError> {
            for source in &sources {
                self.stage_source(source, &staged)?;
            }
            let fallback = sources
                .first()
                .map(|source| {
                    if source.is_file() {
                        source
                            .file_stem()
                            .map(|name| name.to_string_lossy().into_owned())
                            .unwrap_or_else(|| "mod".to_string())
                    } else {
                        source
                            .file_name()
                            .map(|name| name.to_string_lossy().into_owned())
                            .unwrap_or_else(|| "mod".to_string())
                    }
                })
                .unwrap_or_else(|| "mod".to_string());
            self.import_staged_bundle(&staged, &fallback, None, "", "", "")
        })();
        let _ = std::fs::remove_dir_all(&temp_root);
        result
    }

    /// `ModsManager.import_from_github`.
    pub fn import_mod_from_github(&mut self, repo_url: &str) -> Result<Value, ActionError> {
        let (owner, repo) = mods::parse_github_repo(repo_url)
            .ok_or_else(|| ActionError::new("Invalid GitHub repository URL."))?;
        if owner.eq_ignore_ascii_case("flowseal")
            && repo.eq_ignore_ascii_case("zapret-discord-youtube")
        {
            return Err(ActionError::new(
                "Оригинальный репозиторий Flowseal уже встроен в приложение и не может быть добавлен как модификация.",
            ));
        }
        let client = HttpClient::system().map_err(|error| ActionError::new(error.to_string()))?;
        let metadata = client
            .get_json(&mods::github_api_url(&owner, &repo))
            .map_err(|error| ActionError::new(error.to_string()))?;
        let zip_url = string_field(&metadata, "zipball_url");
        if zip_url.trim().is_empty() {
            return Err(ActionError::new(
                "GitHub repository metadata does not contain a zipball URL.",
            ));
        }
        let repo_name = {
            let name = string_field(&metadata, "name").trim().to_string();
            if name.is_empty() { repo.clone() } else { name }
        };
        let description = string_field(&metadata, "description");
        let author = metadata
            .get("owner")
            .and_then(|owner| owner.get("login"))
            .map(python_str)
            .filter(|login| !login.trim().is_empty())
            .unwrap_or_else(|| owner.clone());

        let temp_root = self
            .paths
            .cache_dir
            .join(format!("mod-github-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&temp_root);
        std::fs::create_dir_all(&temp_root)?;
        let result = (|| -> Result<Value, ActionError> {
            let archive = temp_root.join(format!("{repo_name}.zip"));
            client
                .download(&zip_url, &archive)
                .map_err(|error| ActionError::new(error.to_string()))?;
            let staged = temp_root.join("unzipped");
            extract_zip(&archive, &staged).map_err(|error| ActionError::new(error.to_string()))?;
            self.import_staged_bundle(
                &staged,
                &repo_name,
                Some(&repo_name),
                &author,
                &description,
                repo_url,
            )
        })();
        let _ = std::fs::remove_dir_all(&temp_root);
        result
    }

    fn repo_catalog_entry(&self, mod_id: &str) -> Value {
        let entry = read_json_value(
            &self.paths.cache_dir.join(CATALOG_FILE),
            Value::Object(Default::default()),
        )
        .get(mod_id)
        .cloned()
        .unwrap_or(Value::Null);
        if entry.is_null() {
            mods::embedded_catalog_entry(mod_id)
        } else {
            entry
        }
    }

    fn repo_file_base(client: &HttpClient, commit: &str) -> Option<String> {
        let bases: Vec<String> = if commit.trim().is_empty() {
            vec![RAW_BASE.to_string(), MIRROR_BASE.to_string()]
        } else {
            let commit = commit.trim();
            vec![
                format!("https://raw.githubusercontent.com/peshk0v/Zapret-Mods/{commit}"),
                format!("https://cdn.jsdelivr.net/gh/peshk0v/Zapret-Mods@{commit}"),
            ]
        };
        for base in bases {
            if client.get_text(&format!("{base}/README.md")).is_ok() {
                return Some(base);
            }
        }
        None
    }

    fn repo_folder_files(client: &HttpClient, folder: &str) -> Vec<String> {
        let mut files = Vec::new();
        collect_repo_folder(client, folder, &mut files);
        if !files.is_empty() {
            return mods::filter_repo_mod_files(&files);
        }
        let Ok(tree) = client.get_json(TREE_API) else {
            return Vec::new();
        };
        let nodes = tree
            .get("files")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let flat = mods::flatten_repo_tree(&Value::Array(nodes));
        let prefix = format!("{folder}/");
        let relative: Vec<String> = flat
            .into_iter()
            .filter_map(|path| path.strip_prefix(&prefix).map(str::to_string))
            .collect();
        mods::filter_repo_mod_files(&relative)
    }

    /// `_install_repo_mod`: download the folder's files from Zapret-Mods.
    fn install_repo_mod(&mut self, item: &Value) -> Result<Value, ActionError> {
        let mod_id = string_field(item, "id");
        let embedded = mods::embedded_mod_entry(&mod_id);
        let catalog = if embedded.is_null() {
            self.repo_catalog_entry(&mod_id)
        } else {
            embedded.clone()
        };
        if mods::is_excluded_mod(
            &string_field(&catalog, "dir"),
            &mod_id,
            &string_field(item, "name"),
        ) {
            return Err(ActionError::new("Shizapret is not supported"));
        }
        let folder = {
            let from_embedded = string_field(&catalog, "folder");
            let from_catalog = string_field(&catalog, "dir");
            let dir = if !from_embedded.trim().is_empty() {
                from_embedded.trim().to_string()
            } else {
                from_catalog.trim().to_string()
            };
            if dir.is_empty() { mod_id.clone() } else { dir }
        };
        let expected_hashes = mods::embedded_file_hashes(&catalog);
        let commit = if embedded.is_null() {
            String::new()
        } else {
            mods::embedded_source_commit()
        };
        let client = HttpClient::system().map_err(|error| ActionError::new(error.to_string()))?;
        let base = Self::repo_file_base(&client, &commit).ok_or_else(|| {
            ActionError::new(format!("Zapret-Mods sources are unreachable ({mod_id})"))
        })?;
        let files: Vec<String> = if let Some(items) = catalog.get("files").and_then(Value::as_array)
        {
            let mut pinned: Vec<String> = items
                .iter()
                .filter_map(|file| file.get("path").and_then(Value::as_str))
                .map(str::to_string)
                .filter(|path| mods::is_supported_mod_path(path) && path != METADATA_FILENAME)
                .collect();
            pinned.sort();
            pinned.dedup();
            pinned
        } else {
            Self::repo_folder_files(&client, &folder)
                .into_iter()
                .filter(|file| file != METADATA_FILENAME)
                .collect()
        };
        let target = self.paths.mods_dir.join(&mod_id);
        if target.exists() {
            let _ = std::fs::remove_dir_all(&target);
        }
        std::fs::create_dir_all(&target)?;
        let mut downloaded = 0usize;
        for relative in &files {
            let destination = target.join(relative.replace('/', std::path::MAIN_SEPARATOR_STR));
            if let Some(parent) = destination.parent() {
                let _ = std::fs::create_dir_all(parent);
            }
            match client.download(&format!("{base}/{folder}/{relative}"), &destination) {
                Ok(()) => {
                    if let Some(expected) = expected_hashes.get(relative) {
                        let verified =
                            zen_core::install::verify_sha256_file(&destination, expected)
                                .unwrap_or(false);
                        if !verified {
                            let _ = std::fs::remove_file(&destination);
                            let _ = std::fs::remove_dir_all(&target);
                            return Err(ActionError::new(format!(
                                "SHA-256 mismatch for mod file {relative}"
                            )));
                        }
                    }
                    downloaded += 1;
                }
                Err(_) => {
                    let _ = std::fs::remove_file(&destination);
                }
            }
        }
        if downloaded == 0 {
            let _ = std::fs::remove_dir_all(&target);
            return Err(ActionError::new("No mod files could be downloaded"));
        }
        let meta_path = target.join(METADATA_FILENAME);
        if !meta_path.is_file() {
            if let Ok(metadata) = client.get_json(&format!("{base}/{folder}/{METADATA_FILENAME}")) {
                if metadata.is_object() {
                    let _ = std::fs::write(
                        &meta_path,
                        serde_json::to_string_pretty(&metadata).unwrap_or_default(),
                    );
                }
            }
        }
        let mut general_scripts: Vec<String> = Vec::new();
        if let Ok(entries) = std::fs::read_dir(&target) {
            for entry in entries.flatten() {
                let path = entry.path();
                let name = path
                    .file_name()
                    .and_then(|name| name.to_str())
                    .unwrap_or("");
                if path.is_file()
                    && name.to_ascii_lowercase().ends_with(".bat")
                    && !name.to_ascii_lowercase().starts_with("service")
                {
                    general_scripts.push(name.to_string());
                }
            }
        }
        general_scripts.sort();
        let lists_present = std::fs::read_dir(target.join("lists"))
            .map(|mut entries| entries.next().is_some())
            .unwrap_or(false);
        if general_scripts.is_empty() && !lists_present {
            return Err(ActionError::new(
                "Downloaded mod bundle has no compatible files",
            ));
        }

        let now = zen_core::time::utc_now();
        let mut items = self.installed_mods_raw();
        let existing = items
            .iter()
            .position(|entry| string_field(entry, "id") == mod_id);
        let emoji = {
            let value = string_field(&catalog, "emoji").trim().to_string();
            if value.is_empty() {
                crate::mods::emoji_for(&mod_id)
            } else {
                value
            }
        };
        let version = {
            let value = string_field(item, "version");
            if value.is_empty() { now.date() } else { value }
        };
        let name = {
            let value = string_field(item, "name");
            if value.is_empty() {
                mod_id.clone()
            } else {
                value
            }
        };
        let author = {
            let value = string_field(item, "author");
            if value.is_empty() {
                UNKNOWN_AUTHOR.to_string()
            } else {
                value
            }
        };
        let entry = json!({
            "id": mod_id,
            "version": version,
            "path": path_string(&target),
            "name": name,
            "author": author,
            "description": string_field(item, "description"),
            "source_url": if string_field(item, "source_url").is_empty() { mods::MODS_REPO_URL.to_string() } else { string_field(item, "source_url") },
            "enabled": false,
            "source_type": "zapret_bundle",
            "general_scripts": general_scripts,
            "emoji": emoji,
            "installed_at": now.isoformat(),
        });
        if let Some(index) = existing {
            items[index] = entry.clone();
        } else {
            items.push(entry.clone());
        }
        self.write_installed_mods(&items)?;
        Ok(entry)
    }

    /// `install_mod`: install (downloading repo bundles) and enable the mod.
    pub fn install_mod(&mut self, mod_id: &str) -> Result<(), ActionError> {
        let item = self
            .mods_index_payload()
            .into_iter()
            .find(|item| string_field(item, "id") == mod_id)
            .ok_or_else(|| ActionError::new(format!("Modification not found: {mod_id}")))?;
        if mods::is_repo_mod_source(&string_field(&item, "source_url")) {
            self.install_repo_mod(&item)?;
        } else {
            let target = self.paths.mods_dir.join(mod_id);
            std::fs::create_dir_all(&target)?;
            let payload = target.join("payload.json");
            if !payload.exists() {
                write_json_pretty(
                    &payload,
                    &json!({
                        "rules": [format!("{mod_id}-rule")],
                        "metadata": {"installed_from": string_field(&item, "source_url")},
                    }),
                )
                .map_err(|error| ActionError::new(error.to_string()))?;
            }
            let mut items = self.installed_mods_raw();
            if !items
                .iter()
                .any(|entry| string_field(entry, "id") == mod_id)
            {
                items.push(json!({
                    "id": mod_id,
                    "version": string_field(&item, "version"),
                    "path": path_string(&target),
                    "enabled": false,
                    "source_type": "generic",
                }));
                self.write_installed_mods(&items)?;
            }
        }
        self.enable_installed_mod(mod_id)
    }

    fn latest_mod_release(owner: &str, repo: &str) -> Result<Option<Value>, String> {
        let client = HttpClient::system().map_err(|error| error.to_string())?;
        let payload = client
            .get_json(&format!(
                "https://api.github.com/repos/{owner}/{repo}/releases"
            ))
            .map_err(|error| error.to_string())?;
        let Some(items) = payload.as_array() else {
            return Ok(None);
        };
        Ok(items.first().filter(|item| item.is_object()).cloned())
    }

    /// `check_mod_updates`: compare each mod's `installed_at` with the newest
    /// GitHub release of its independent repository.
    pub fn check_mod_updates(&self) -> Vec<Value> {
        let mut results = Vec::new();
        for item in self.installed_mods_raw() {
            let id = string_field(&item, "id");
            let source_url = string_field(&item, "source_url");
            let installed_at = string_field(&item, "installed_at");
            let mut entry = json!({
                "id": id,
                "source_url": source_url,
                "installed_at": installed_at,
                "latest_published_at": Value::Null,
                "has_update": false,
            });
            let Some((owner, repo)) = mods::independent_github_repo(&source_url) else {
                entry["skip_reason"] = json!("no-independent-github-source");
                results.push(entry);
                continue;
            };
            let release = match Self::latest_mod_release(&owner, &repo) {
                Ok(release) => release,
                Err(_) => {
                    entry["skip_reason"] = json!("release-fetch-failed:Error");
                    results.push(entry);
                    continue;
                }
            };
            let Some(release) = release else {
                entry["skip_reason"] = json!("no-releases");
                results.push(entry);
                continue;
            };
            let published_raw = string_field(&release, "published_at");
            let published = updates::parse_github_datetime(&published_raw);
            let installed = updates::parse_github_datetime(&installed_at);
            if published.is_none() || installed.is_none() {
                entry["skip_reason"] = json!("date-parse");
                if let Some(published) = published {
                    entry["latest_published_at"] =
                        json!(zen_core::time::from_epoch_seconds(published).isoformat() + "+00:00");
                }
                results.push(entry);
                continue;
            }
            let published = published.unwrap();
            entry["latest_published_at"] =
                json!(zen_core::time::from_epoch_seconds(published).isoformat() + "+00:00");
            entry["has_update"] = json!(published > installed.unwrap());
            results.push(entry);
        }
        results
    }

    /// `_reimport_bundle_in_place`: replace a mod's files while keeping its id,
    /// enable state, emoji and source type.
    fn reimport_bundle_in_place(
        &mut self,
        existing: &Value,
        staged_root: &Path,
        repo_name: &str,
        repo_url: &str,
    ) -> Result<Value, ActionError> {
        let metadata = staged_metadata(staged_root).unwrap_or(Value::Null);
        if metadata.is_object() && !mods::manifest_core_supported(&metadata) {
            let core = mods::manifest_core(&metadata);
            return Err(ActionError::new(format!(
                "Модификация собрана для ядра {core:?}, а приложение работает на zapret2 (winws2.exe)."
            )));
        }
        let candidates = scan_candidates(staged_root);
        let general_scripts: Vec<String> = candidates.general.keys().cloned().collect();
        if general_scripts.is_empty() && candidates.lists.is_empty() {
            return Err(ActionError::new(
                "Не найдено ни одного совместимого general-файла или списка. Добавьте .bat-конфиг или .txt-листы Zapret.",
            ));
        }
        let target = PathBuf::from(string_field(existing, "path"));
        if target.exists() {
            self.backup_directory(&target, "pre-update-mod")?;
        }
        materialize_candidates(&target, &candidates)?;

        let now = zen_core::time::utc_now();
        let meta_name = string_field(&metadata, "name");
        let name = if !meta_name.is_empty() {
            meta_name
        } else {
            let current = string_field(existing, "name");
            if current.is_empty() {
                repo_name.to_string()
            } else {
                current
            }
        };
        let meta_author = string_field(&metadata, "author");
        let author = if !meta_author.is_empty() {
            meta_author
        } else {
            let current = string_field(existing, "author");
            if current.is_empty() {
                UNKNOWN_AUTHOR.to_string()
            } else {
                current
            }
        };
        let meta_description = string_field(&metadata, "description");
        let description = if !meta_description.is_empty() {
            meta_description
        } else {
            let current = string_field(existing, "description");
            if current.is_empty() {
                mods::build_bundle_description(general_scripts.len(), candidates.lists.len())
            } else {
                current
            }
        };
        let meta_source = string_field(&metadata, "source_url");
        let source_url = if !meta_source.is_empty() {
            meta_source
        } else {
            let current = string_field(existing, "source_url");
            if current.is_empty() {
                repo_url.to_string()
            } else {
                current
            }
        };
        let meta_version = string_field(&metadata, "version");
        let version = if !meta_version.is_empty() {
            meta_version
        } else {
            now.date()
        };
        let source_type = {
            let current = string_field(existing, "source_type");
            if current.is_empty() {
                "zapret_bundle".to_string()
            } else {
                current
            }
        };
        let updated = json!({
            "id": string_field(existing, "id"),
            "version": version,
            "path": path_string(&target),
            "name": name,
            "author": author,
            "description": description,
            "source_url": source_url,
            "enabled": existing.get("enabled").is_some_and(python_truthy),
            "source_type": source_type,
            "general_scripts": general_scripts,
            "emoji": string_field(existing, "emoji"),
            "installed_at": now.isoformat(),
        });
        let mut items = self.installed_mods_raw();
        let mut replaced = false;
        for item in &mut items {
            if string_field(item, "id") == string_field(&updated, "id") {
                *item = updated.clone();
                replaced = true;
            }
        }
        if !replaced {
            items.insert(0, updated.clone());
        }
        self.write_installed_mods(&items)?;
        let extra = metadata.is_object().then_some(&metadata);
        std::fs::write(
            target.join(METADATA_FILENAME),
            metadata_text(&updated, extra),
        )?;
        let enabled = mods::sorted_enabled_ids(&items);
        self.settings
            .update(|settings| settings.enabled_mod_ids = enabled)?;
        self.rebuild_merge()?;
        self.apply_declared_settings(&string_field(&updated, "id"))?;
        Ok(updated)
    }

    /// `update_mod`: update one installed mod from its GitHub repository.
    pub fn update_mod(&mut self, mod_id: &str) -> Result<Value, ActionError> {
        let Some(entry) = self.find_installed_mod(mod_id) else {
            return Ok(json!({
                "id": mod_id, "old_version": "", "new_version": "",
                "updated": false, "error": "mod-not-found",
            }));
        };
        let old_version = string_field(&entry, "version");
        let Some((owner, repo)) =
            mods::independent_github_repo(&string_field(&entry, "source_url"))
        else {
            return Ok(json!({
                "id": mod_id, "old_version": old_version, "new_version": "",
                "updated": false, "error": "no-independent-github-source",
            }));
        };
        let release = match Self::latest_mod_release(&owner, &repo) {
            Ok(Some(release)) => release,
            _ => {
                return Ok(json!({
                    "id": mod_id, "old_version": old_version, "new_version": "",
                    "updated": false, "error": "no-release",
                }));
            }
        };
        let published = updates::parse_github_datetime(&string_field(&release, "published_at"));
        let installed = updates::parse_github_datetime(&string_field(&entry, "installed_at"));
        let (Some(published), Some(installed)) = (published, installed) else {
            return Ok(json!({
                "id": mod_id, "old_version": old_version, "new_version": "",
                "updated": false, "error": "date-parse",
            }));
        };
        let new_version = {
            let tag = string_field(&release, "tag_name");
            if tag.is_empty() {
                let name = string_field(&release, "name");
                if name.is_empty() {
                    old_version.clone()
                } else {
                    name
                }
            } else {
                tag
            }
        };
        if published <= installed {
            return Ok(json!({
                "id": mod_id, "old_version": old_version, "new_version": new_version,
                "updated": false, "error": "already-current",
            }));
        }

        let client = HttpClient::system().map_err(|error| ActionError::new(error.to_string()))?;
        let metadata = client
            .get_json(&mods::github_api_url(&owner, &repo))
            .map_err(|_| ActionError::new("update-failed"))?;
        let zip_url = string_field(&metadata, "zipball_url");
        if zip_url.is_empty() {
            return Ok(json!({
                "id": mod_id, "old_version": old_version, "new_version": new_version,
                "updated": false, "error": "update-failed",
            }));
        }
        let temp_root = self
            .paths
            .cache_dir
            .join(format!("mod-update-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&temp_root);
        std::fs::create_dir_all(&temp_root)?;
        let result = (|| -> Result<Value, ActionError> {
            let archive = temp_root.join(format!("{repo}.zip"));
            client
                .download(&zip_url, &archive)
                .map_err(|error| ActionError::new(error.to_string()))?;
            let staged = temp_root.join("unzipped");
            extract_zip(&archive, &staged).map_err(|error| ActionError::new(error.to_string()))?;
            let repo_name = {
                let name = string_field(&metadata, "name");
                if name.is_empty() { repo.clone() } else { name }
            };
            let repo_url = format!("https://github.com/{owner}/{repo}");
            self.reimport_bundle_in_place(&entry, &staged, &repo_name, &repo_url)
        })();
        let _ = std::fs::remove_dir_all(&temp_root);
        match result {
            Ok(_) => Ok(json!({
                "id": mod_id, "old_version": old_version, "new_version": new_version,
                "updated": true,
            })),
            Err(_) => Ok(json!({
                "id": mod_id, "old_version": old_version, "new_version": new_version,
                "updated": false, "error": "update-failed",
            })),
        }
    }

    /// `apply_silent_mod_updates`: check every mod and apply available updates.
    pub fn silent_update_mods(&mut self) -> Vec<Value> {
        let mut outcomes = Vec::new();
        for check in self.check_mod_updates() {
            let has_update = check.get("has_update").is_some_and(python_truthy);
            let mut outcome = check.clone();
            outcome["update"] = if has_update {
                self.update_mod(&string_field(&check, "id"))
                    .unwrap_or(Value::Null)
            } else {
                Value::Null
            };
            outcomes.push(outcome);
        }
        outcomes
    }
}

fn copy_filtered(source: &Path, target: &Path) -> Result<(), ActionError> {
    std::fs::create_dir_all(target)?;
    for entry in std::fs::read_dir(source)?.flatten() {
        let path = entry.path();
        if path.is_dir() {
            let name = path
                .file_name()
                .and_then(|name| name.to_str())
                .unwrap_or("");
            if name != ".git" && name != "__pycache__" {
                copy_filtered(&path, &target.join(name))?;
            }
            continue;
        }
        if path.is_file() && supported_file(&path) {
            if let Some(name) = path.file_name() {
                std::fs::copy(&path, target.join(name))?;
            }
        }
    }
    Ok(())
}

fn collect_repo_folder(client: &HttpClient, folder: &str, files: &mut Vec<String>) {
    let url = format!("{CONTENTS_API}/{}", folder.replace(' ', "%20"));
    let Ok(entries) = client.get_json(&url) else {
        return;
    };
    let Some(entries) = entries.as_array() else {
        return;
    };
    for entry in entries {
        let name = string_field(entry, "name").trim().to_string();
        if name.is_empty() {
            continue;
        }
        let kind = string_field(entry, "type").to_ascii_lowercase();
        let relative = format!("{folder}/{name}");
        if kind == "dir" || kind == "directory" {
            collect_repo_folder(client, &relative, files);
        } else {
            files.push(relative);
        }
    }
}

#[cfg(test)]
mod tests {
    use crate::testing::FakePlatform;
    use zen_core::paths::AppPaths;

    use super::*;

    fn supervisor(tag: &str) -> Supervisor {
        let root =
            std::env::temp_dir().join(format!("zen-mod-import-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let paths = AppPaths::portable(&root);
        for dir in [
            &paths.mods_dir,
            &paths.data_dir,
            &paths.default_packs_dir,
            &paths.backups_dir,
            &paths.merged_runtime_dir,
            &paths.cache_dir,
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
    fn imports_a_folder_with_generals_and_lists() {
        let mut supervisor = supervisor("folder");
        let source = std::env::temp_dir().join(format!("zen-mod-src-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&source);
        std::fs::create_dir_all(source.join("lists")).unwrap();
        std::fs::write(source.join("custom.bat"), "winws2 --wf-tcp-out=80\n").unwrap();
        std::fs::write(
            source.join("lists").join("list-general.txt"),
            "a.com\nb.com\na.com\n",
        )
        .unwrap();
        std::fs::write(source.join("readme.txt"), "ignored").unwrap();

        let entry = supervisor
            .import_mod_from_paths(&[source.to_string_lossy().into_owned()])
            .unwrap();
        let id = string_field(&entry, "id");
        assert!(!id.is_empty(), "{id}");
        assert_eq!(entry["enabled"], true);
        assert_eq!(entry["general_scripts"], json!(["custom.bat"]));
        let target = PathBuf::from(string_field(&entry, "path"));
        assert_eq!(
            std::fs::read_to_string(target.join("lists/list-general.txt")).unwrap(),
            "a.com\nb.com\n"
        );
        assert!(!target.join("readme.txt").exists());
        assert!(supervisor.settings.get().enabled_mod_ids.contains(&id));
        let _ = std::fs::remove_dir_all(&source);
    }

    #[test]
    fn update_checks_skip_mods_without_an_independent_source() {
        let mut supervisor = supervisor("checks");
        let entry = supervisor.create_mod("Local", "", "").unwrap();
        let id = string_field(&entry, "id");
        let checks = supervisor.check_mod_updates();
        let check = checks
            .iter()
            .find(|item| string_field(item, "id") == id)
            .unwrap();
        assert_eq!(check["skip_reason"], "no-independent-github-source");
        assert_eq!(check["has_update"], false);

        let outcomes = supervisor.silent_update_mods();
        let outcome = outcomes
            .iter()
            .find(|item| string_field(item, "id") == id)
            .unwrap();
        assert!(outcome["update"].is_null());
    }

    #[test]
    fn imports_a_zip_with_a_manifest() {
        let mut supervisor = supervisor("zip");
        let source = std::env::temp_dir().join(format!("zen-mod-zip-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&source);
        std::fs::create_dir_all(&source).unwrap();
        std::fs::write(source.join("strategy.bat"), "winws2\n").unwrap();
        std::fs::write(
            source.join("mod.json"),
            r#"{"core":"zapret2","name":"Zipped","author":"me"}"#,
        )
        .unwrap();
        let zip_path = source.join("bundle.zip");
        // Reuse the archive test builder is not public; build a stored zip here.
        let mut zip = Vec::new();
        let mut central = Vec::new();
        let files = [
            ("strategy.bat", b"winws2\n".as_slice()),
            (
                "mod.json",
                br#"{"core":"zapret2","name":"Zipped","author":"me"}"#.as_slice(),
            ),
        ];
        for (name, data) in files {
            let offset = zip.len() as u32;
            zip.extend_from_slice(&0x0403_4b50u32.to_le_bytes());
            zip.extend_from_slice(&20u16.to_le_bytes());
            zip.extend_from_slice(&0u16.to_le_bytes());
            zip.extend_from_slice(&0u16.to_le_bytes());
            zip.extend_from_slice(&[0u8; 8]);
            zip.extend_from_slice(&(data.len() as u32).to_le_bytes());
            zip.extend_from_slice(&(data.len() as u32).to_le_bytes());
            zip.extend_from_slice(&(name.len() as u16).to_le_bytes());
            zip.extend_from_slice(&0u16.to_le_bytes());
            zip.extend_from_slice(name.as_bytes());
            zip.extend_from_slice(data);

            central.extend_from_slice(&0x0201_4b50u32.to_le_bytes());
            central.extend_from_slice(&20u16.to_le_bytes());
            central.extend_from_slice(&20u16.to_le_bytes());
            central.extend_from_slice(&[0u8; 8]);
            central.extend_from_slice(&[0u8; 4]);
            central.extend_from_slice(&(data.len() as u32).to_le_bytes());
            central.extend_from_slice(&(data.len() as u32).to_le_bytes());
            central.extend_from_slice(&(name.len() as u16).to_le_bytes());
            central.extend_from_slice(&[0u8; 12]);
            central.extend_from_slice(&offset.to_le_bytes());
            central.extend_from_slice(name.as_bytes());
        }
        let central_offset = zip.len() as u32;
        zip.extend_from_slice(&central);
        zip.extend_from_slice(&0x0605_4b50u32.to_le_bytes());
        zip.extend_from_slice(&[0u8; 4]);
        zip.extend_from_slice(&(files.len() as u16).to_le_bytes());
        zip.extend_from_slice(&(files.len() as u16).to_le_bytes());
        zip.extend_from_slice(&(central.len() as u32).to_le_bytes());
        zip.extend_from_slice(&central_offset.to_le_bytes());
        zip.extend_from_slice(&[0u8; 2]);
        std::fs::write(&zip_path, zip).unwrap();

        let entry = supervisor
            .import_mod_from_paths(&[zip_path.to_string_lossy().into_owned()])
            .unwrap();
        assert_eq!(entry["name"], "Zipped");
        assert_eq!(entry["author"], "me");
        assert_eq!(entry["general_scripts"], json!(["strategy.bat"]));
        let _ = std::fs::remove_dir_all(&source);
    }
}
