//! `load_files_payload` and the file browser contract (`FilesManager`).
//!
//! The list is a filtered recursive walk over the editable roots; the Rust side
//! owns it so the Python UI only renders `FileRecord`s. Paths are reported
//! relative to `install_root` exactly like the Python manager.

use std::collections::HashSet;
use std::path::{Path, PathBuf};

use serde_json::{Value, json};

use crate::protocol::ActionError;
use crate::supervisor::Supervisor;

const EDITABLE_SUFFIXES: [&str; 8] = [
    ".txt", ".bat", ".cmd", ".sh", ".conf", ".json", ".yaml", ".yml",
];
const MOD_SCRIPT_SUFFIXES: [&str; 4] = [".bat", ".cmd", ".sh", ".conf"];

impl Supervisor {
    /// `FilesManager.local_hosts_path`.
    pub fn local_hosts_path(&self) -> PathBuf {
        self.paths
            .runtime_dir
            .join(self.platform.capabilities().runtime_pack)
            .join(".service")
            .join("hosts")
    }

    /// `FilesManager.ensure_local_hosts_file`.
    pub fn ensure_local_hosts_file(&self) -> Result<PathBuf, ActionError> {
        let path = self.local_hosts_path();
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        if !path.exists() {
            std::fs::write(&path, "")?;
        }
        Ok(path)
    }

    fn relative_path(&self, path: &Path) -> String {
        path.strip_prefix(&self.paths.install_root)
            .map(|relative| relative.to_string_lossy().replace('\\', "/"))
            .unwrap_or_else(|_| path.to_string_lossy().into_owned())
    }

    fn file_record(&self, path: &Path, label: Option<String>) -> Value {
        let relative_path = label.unwrap_or_else(|| self.relative_path(path));
        let size = std::fs::metadata(path).map(|meta| meta.len()).unwrap_or(0);
        json!({
            "path": path.to_string_lossy(),
            "relative_path": relative_path,
            "size": size,
        })
    }

    /// `backend_worker._general_file_records`: one record per general script.
    fn general_file_records(&self) -> Vec<Value> {
        let mut records = Vec::new();
        let mut seen: HashSet<String> = HashSet::new();
        for option in self.general_options_payload() {
            let path = PathBuf::from(
                option
                    .get("path")
                    .and_then(Value::as_str)
                    .unwrap_or_default(),
            );
            if !path.is_file() {
                continue;
            }
            let resolved = std::fs::canonicalize(&path)
                .unwrap_or_else(|_| path.clone())
                .to_string_lossy()
                .to_lowercase();
            if !seen.insert(resolved) {
                continue;
            }
            let relative = self.relative_path(&path);
            let bundle = option
                .get("bundle")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            let label = if bundle.is_empty() {
                relative
            } else {
                let name = path
                    .file_name()
                    .map(|name| name.to_string_lossy().into_owned())
                    .unwrap_or_else(|| relative.clone());
                format!("{bundle}/{name}")
            };
            records.push(self.file_record(&path, Some(label)));
        }
        records.sort_by_key(|record| {
            record
                .get("relative_path")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_lowercase()
        });
        records
    }

    /// `backend_worker._host_file_records`.
    fn host_file_records(&self) -> Result<Vec<Value>, ActionError> {
        let path = self.ensure_local_hosts_file()?;
        Ok(vec![self.file_record(&path, None)])
    }

    /// `FilesManager._is_editable_file`.
    fn is_editable_file(&self, path: &Path) -> bool {
        let hosts = self.local_hosts_path();
        let suffix = path
            .extension()
            .and_then(|extension| extension.to_str())
            .map(|extension| format!(".{}", extension.to_lowercase()))
            .unwrap_or_default();
        if !EDITABLE_SUFFIXES.contains(&suffix.as_str()) {
            return path == hosts;
        }
        if path
            .file_name()
            .and_then(|name| name.to_str())
            .is_some_and(|name| name.to_lowercase().ends_with(".backup"))
        {
            return false;
        }
        if path == hosts {
            return true;
        }
        if path.starts_with(&self.paths.configs_dir) {
            return true;
        }
        if path.starts_with(&self.paths.mods_dir) {
            let parent = path
                .parent()
                .and_then(Path::file_name)
                .map(|name| name.to_string_lossy().to_lowercase())
                .unwrap_or_default();
            return parent == "lists"
                || parent == "utils"
                || MOD_SCRIPT_SUFFIXES.contains(&suffix.as_str());
        }
        if path.starts_with(&self.paths.default_packs_dir) {
            return path
                .parent()
                .and_then(Path::file_name)
                .map(|name| name.to_string_lossy().to_lowercase())
                .is_some_and(|name| name == "lists" || name == "utils");
        }
        let service_dir = self
            .paths
            .runtime_dir
            .join(self.platform.capabilities().runtime_pack)
            .join(".service");
        if path.starts_with(service_dir) {
            return path
                .file_name()
                .and_then(|name| name.to_str())
                .is_some_and(|name| name.eq_ignore_ascii_case("hosts"));
        }
        false
    }

    fn walk_files(&self, root: &Path, records: &mut Vec<Value>, depth: usize) {
        if depth > 32 {
            return;
        }
        let Ok(entries) = std::fs::read_dir(root) else {
            return;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            // Never follow symlinks/junctions: a link cycle inside mods or
            // merged_runtime would otherwise recurse until the sidecar aborts.
            let Ok(metadata) = std::fs::symlink_metadata(&path) else {
                continue;
            };
            let file_type = metadata.file_type();
            if file_type.is_symlink() {
                continue;
            }
            #[cfg(target_os = "windows")]
            {
                use std::os::windows::fs::MetadataExt;
                const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x0400;
                if metadata.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
                    continue;
                }
            }
            if file_type.is_dir() {
                self.walk_files(&path, records, depth + 1);
            } else if file_type.is_file() && self.is_editable_file(&path) {
                records.push(self.file_record(&path, None));
            }
        }
    }

    /// `FilesManager.list_files`.
    pub fn editable_file_records(&self) -> Vec<Value> {
        let roots = [
            &self.paths.configs_dir,
            &self.paths.default_packs_dir,
            &self.paths.mods_dir,
            &self.paths.runtime_dir,
            &self.paths.merged_runtime_dir,
            &self.paths.data_dir,
        ];
        let mut records = Vec::new();
        for root in roots {
            if root.exists() {
                self.walk_files(root, &mut records, 0);
            }
        }
        records.sort_by_key(|record| {
            record
                .get("relative_path")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_lowercase()
        });
        records
    }

    /// `_handle_load_files_payload`: records for the file browser and the
    /// collection values for the collection editor.
    pub fn files_payload(
        &self,
        mode_index: i64,
        collection_id: &str,
        file_filter: &str,
    ) -> Result<Value, ActionError> {
        let records = if mode_index == 2 {
            Some(match file_filter {
                "generals" => self.general_file_records(),
                "hosts" => self.host_file_records()?,
                _ => self.editable_file_records(),
            })
        } else {
            None
        };
        let collection_values = if mode_index == 1 {
            Some(self.collections().read_collection(collection_id)?)
        } else {
            None
        };
        Ok(json!({
            "mode_index": mode_index,
            "collection_id": collection_id,
            "file_filter": file_filter,
            "records": records,
            "collection_values": collection_values,
        }))
    }
}

#[cfg(test)]
mod tests {
    use serde_json::json;
    use zen_core::paths::AppPaths;

    use crate::testing::FakePlatform;

    use super::*;

    fn supervisor(tag: &str) -> Supervisor {
        let root = std::env::temp_dir().join(format!("zen-files-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let paths = AppPaths::portable(&root);
        for dir in [
            &paths.configs_dir,
            &paths.default_packs_dir,
            &paths.mods_dir,
            &paths.runtime_dir,
            &paths.merged_runtime_dir,
            &paths.data_dir,
        ] {
            std::fs::create_dir_all(dir).unwrap();
        }
        Supervisor::with_platform(paths, Box::new(FakePlatform::new())).expect("supervisor")
    }

    fn write(path: &Path, text: &str) {
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(path, text).unwrap();
    }

    #[test]
    fn editable_records_respect_the_allowed_roots() {
        let supervisor = supervisor("roots");
        let paths = &supervisor.paths;
        write(&paths.configs_dir.join("a.txt"), "a");
        write(&paths.configs_dir.join("b.txt.backup"), "b");
        write(
            &paths.mods_dir.join("m1").join("lists").join("list.txt"),
            "x",
        );
        write(&paths.mods_dir.join("m1").join("root.txt"), "y");
        write(&paths.mods_dir.join("m1").join("strategy.bat"), "z");
        let hosts = supervisor.ensure_local_hosts_file().unwrap();
        write(&hosts, "");

        let records = supervisor.editable_file_records();
        let relative: Vec<&str> = records
            .iter()
            .map(|record| record["relative_path"].as_str().unwrap())
            .collect();
        assert!(relative.contains(&"configs/a.txt"));
        assert!(relative.contains(&"mods/m1/lists/list.txt"));
        assert!(relative.contains(&"mods/m1/strategy.bat"));
        assert!(!relative.iter().any(|path| path.ends_with("b.txt.backup")));
        assert!(!relative.contains(&"mods/m1/root.txt"));
        assert!(relative.iter().any(|path| path.ends_with(".service/hosts")));
    }

    #[test]
    fn payload_switches_between_records_and_collections() {
        let supervisor = supervisor("payload");
        let payload = supervisor.files_payload(2, "", "hosts").unwrap();
        assert_eq!(payload["mode_index"], 2);
        assert_eq!(payload["records"].as_array().unwrap().len(), 1);
        assert_eq!(payload["collection_values"], Value::Null);

        let payload = supervisor.files_payload(1, "domains", "all").unwrap();
        assert!(payload["records"].is_null());
        assert!(payload["collection_values"].is_array());

        let payload = supervisor.files_payload(0, "", "all").unwrap();
        assert!(payload["records"].is_null());
        assert!(payload["collection_values"].is_null());
    }

    #[cfg(unix)]
    #[test]
    fn editable_records_do_not_follow_symlink_cycles() {
        let supervisor = supervisor("cycles");
        let paths = &supervisor.paths;
        write(&paths.configs_dir.join("a.txt"), "a");
        std::os::unix::fs::symlink(&paths.configs_dir, paths.configs_dir.join("loop")).unwrap();
        let records = supervisor.editable_file_records();
        let relative: Vec<&str> = records
            .iter()
            .filter_map(|record| record["relative_path"].as_str())
            .collect();
        assert!(relative.contains(&"configs/a.txt"));
        assert!(!relative.iter().any(|path| path.contains("loop")));
    }

    #[test]
    fn general_records_are_labelled_with_the_bundle() {
        let supervisor = supervisor("generals");
        let script = supervisor.paths.base_zapret_runtime().join("general.bat");
        write(&script, "");
        let records = supervisor.general_file_records();
        assert_eq!(records.len(), 1);
        assert_eq!(records[0]["path"], json!(script.to_string_lossy()));
        assert!(
            records[0]["relative_path"]
                .as_str()
                .unwrap()
                .ends_with("general.bat")
        );
    }
}
