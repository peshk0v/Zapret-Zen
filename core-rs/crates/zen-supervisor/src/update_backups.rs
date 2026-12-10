//! Named backups of the installation directory before an app update.
//!
//! Separate from the generic storage backups: an update backup carries the
//! version and size, is capped by the `update_backup_keep_count` setting and
//! can be restored over the installation directory for auto- and manual
//! rollback.

use std::path::{Path, PathBuf};

use serde_json::{Value, json};
use zen_core::paths::AppPaths;
use zen_core::updates;

/// User data and caches that an update never replaces or deletes.
pub const PRESERVE_NAMES: &[&str] = &[
    "data",
    "mods",
    "configs",
    "cache",
    "logs",
    "backups",
    "portable.flag",
];
pub const PRESERVE_PREFIX: &str = "unins000";

const UPDATE_BACKUP_SUBDIR: &str = "update";
const META_FILE: &str = "backup.json";
const PAYLOAD_DIR: &str = "payload";

/// Fallback estimate when no update backup exists yet (typical portable payload).
const FALLBACK_BACKUP_SIZE: u64 = 400 * 1024 * 1024;

pub fn is_preserved(name: &str) -> bool {
    PRESERVE_NAMES.contains(&name) || name.starts_with(PRESERVE_PREFIX)
}

fn update_root(paths: &AppPaths) -> PathBuf {
    paths.backups_dir.join(UPDATE_BACKUP_SUBDIR)
}

fn backup_dir(paths: &AppPaths, backup_id: &str) -> PathBuf {
    update_root(paths).join(backup_id)
}

fn payload_dir(paths: &AppPaths, backup_id: &str) -> PathBuf {
    backup_dir(paths, backup_id).join(PAYLOAD_DIR)
}

fn compact_stamp(epoch: i64) -> String {
    let text = updates::format_epoch(epoch, false);
    let digits: String = text.chars().filter(|ch| ch.is_ascii_digit()).collect();
    let (date, time) = digits.split_at(8);
    format!("{date}-{time}")
}

pub fn backup_id(version_from: &str, epoch: i64) -> String {
    let safe: String = version_from
        .chars()
        .map(|ch| {
            if ch.is_ascii_alphanumeric() || matches!(ch, '.' | '-' | '_') {
                ch
            } else {
                '_'
            }
        })
        .collect();
    let version = if safe.is_empty() { "unknown" } else { &safe };
    format!("{}_{}", compact_stamp(epoch), version)
}

fn dir_size(path: &Path) -> u64 {
    let Ok(entries) = std::fs::read_dir(path) else {
        return 0;
    };
    let mut total = 0;
    for entry in entries.flatten() {
        let Ok(meta) = entry.metadata() else {
            continue;
        };
        if meta.is_dir() {
            total += dir_size(&entry.path());
        } else {
            total += meta.len();
        }
    }
    total
}

fn copy_replaceable(source: &Path, destination: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(destination)?;
    for entry in std::fs::read_dir(source)? {
        let entry = entry?;
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if is_preserved(&name) {
            continue;
        }
        let target = destination.join(entry.file_name());
        if entry.path().is_dir() {
            copy_replaceable(&entry.path(), &target)?;
        } else {
            std::fs::copy(entry.path(), &target)?;
        }
    }
    Ok(())
}

/// `create_update_backup`: copy replaceable files, returning backup metadata.
///
/// `packaged` guards development checkouts (nothing to replace over a repo).
pub fn create_update_backup(
    paths: &AppPaths,
    packaged: bool,
    version_from: &str,
    epoch: i64,
) -> Option<Value> {
    if !packaged || !paths.install_root.is_dir() {
        return None;
    }
    let version = if version_from.is_empty() {
        "unknown".to_string()
    } else {
        version_from.to_string()
    };
    let id = backup_id(&version, epoch);
    let payload = payload_dir(paths, &id);
    if std::fs::create_dir_all(&payload).is_err() {
        return None;
    }
    if copy_replaceable(&paths.install_root, &payload).is_err() {
        let _ = std::fs::remove_dir_all(&payload);
        return None;
    }
    let size = dir_size(&payload);
    let info = json!({
        "id": id,
        "version_from": version,
        "created_at": updates::format_epoch(epoch, true),
        "size_bytes": size,
        "path": backup_dir(paths, &id).to_string_lossy(),
    });
    let meta = json!({
        "id": id,
        "version_from": version,
        "created_at": updates::format_epoch(epoch, true),
        "size_bytes": size,
        "kind": "update",
    });
    let _ = zen_core::jsonio::write_json_pretty(&backup_dir(paths, &id).join(META_FILE), &meta);
    Some(info)
}

fn read_meta(dir: &Path) -> Option<Value> {
    let data = zen_core::jsonio::read_json_value(&dir.join(META_FILE), json!({}));
    let name = dir.file_name()?.to_string_lossy().into_owned();
    if data.as_object().is_some_and(|object| !object.is_empty()) {
        return Some(json!({
            "id": data.get("id").and_then(Value::as_str).unwrap_or(name.as_str()),
            "version_from": data.get("version_from").and_then(Value::as_str).unwrap_or("unknown"),
            "created_at": data.get("created_at").and_then(Value::as_str).unwrap_or(""),
            "size_bytes": data.get("size_bytes").and_then(Value::as_u64).unwrap_or(0),
            "path": dir.to_string_lossy(),
        }));
    }
    let payload = dir.join(PAYLOAD_DIR);
    if !payload.is_dir() {
        return None;
    }
    let size = dir_size(&payload);
    let version = name
        .split_once('_')
        .map(|(_, rest)| rest.to_string())
        .unwrap_or_else(|| "unknown".to_string());
    let created = dir
        .metadata()
        .and_then(|meta| meta.modified())
        .ok()
        .and_then(|time| time.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|duration| updates::format_epoch(duration.as_secs() as i64, true))
        .unwrap_or_default();
    Some(json!({
        "id": name,
        "version_from": version,
        "created_at": created,
        "size_bytes": size,
        "path": dir.to_string_lossy(),
    }))
}

/// `list_update_backups`: newest first.
pub fn list_update_backups(paths: &AppPaths) -> Vec<Value> {
    let root = update_root(paths);
    let Ok(entries) = std::fs::read_dir(&root) else {
        return Vec::new();
    };
    let mut items: Vec<Value> = entries
        .flatten()
        .filter(|entry| entry.path().is_dir())
        .filter_map(|entry| read_meta(&entry.path()))
        .collect();
    items.sort_by(|a, b| {
        let left = a.get("created_at").and_then(Value::as_str).unwrap_or("");
        let right = b.get("created_at").and_then(Value::as_str).unwrap_or("");
        right.cmp(left)
    });
    items
}

pub fn get_backup(paths: &AppPaths, id: &str) -> Option<Value> {
    let dir = backup_dir(paths, id);
    if dir.is_dir() { read_meta(&dir) } else { None }
}

/// `prune`: keep the newest `keep_count` (clamped to 1..=5), delete the rest.
pub fn prune(paths: &AppPaths, keep_count: i64) -> usize {
    let keep = keep_count.clamp(1, 5) as usize;
    let mut removed = 0;
    for info in list_update_backups(paths).iter().skip(keep) {
        if let Some(path) = info.get("path").and_then(Value::as_str) {
            if std::fs::remove_dir_all(path).is_ok() {
                removed += 1;
            }
        }
    }
    removed
}

/// Estimate the total size of `keep_count` backups.
pub fn estimate_total_size(paths: &AppPaths, keep_count: i64) -> u64 {
    let keep = keep_count.clamp(1, 5) as u64;
    let items = list_update_backups(paths);
    let average = if items.is_empty() {
        FALLBACK_BACKUP_SIZE
    } else {
        let total: u64 = items
            .iter()
            .map(|item| item.get("size_bytes").and_then(Value::as_u64).unwrap_or(0))
            .sum();
        total / items.len() as u64
    };
    average * keep
}

/// Copy the backup payload over the installation directory, preserving user data.
pub fn restore_update_backup(paths: &AppPaths, packaged: bool, id: &str) -> bool {
    if !packaged {
        return false;
    }
    let payload = payload_dir(paths, id);
    if !payload.is_dir() {
        return false;
    }
    let Ok(entries) = std::fs::read_dir(&payload) else {
        return false;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if is_preserved(&name) {
            continue;
        }
        let target = paths.install_root.join(entry.file_name());
        if entry.path().is_dir() {
            let _ = std::fs::remove_dir_all(&target);
            if copy_replaceable(&entry.path(), &target).is_err() {
                return false;
            }
        } else if std::fs::copy(entry.path(), &target).is_err() {
            return false;
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    fn paths(root: &Path) -> AppPaths {
        AppPaths::portable(root)
    }

    #[test]
    fn backup_id_is_safe_and_stamped() {
        let id = backup_id("3.0.1-beta/1", 0);
        assert_eq!(id, "19700101-000000_3.0.1-beta_1");
    }

    #[test]
    fn create_list_and_prune() {
        let root = std::env::temp_dir().join(format!("zen-bk-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("payload-src")).unwrap();
        std::fs::write(root.join("zapret_zen.exe"), b"bin").unwrap();
        std::fs::create_dir_all(root.join("data")).unwrap();
        std::fs::write(root.join("data/keep.txt"), b"user").unwrap();
        let paths = paths(&root);
        let first = create_update_backup(&paths, true, "1.0", 1_700_000_000).unwrap();
        let id = first["id"].as_str().unwrap().to_string();
        assert!(payload_dir(&paths, &id).join("zapret_zen.exe").is_file());
        assert!(!payload_dir(&paths, &id).join("data").exists());
        assert_eq!(list_update_backups(&paths).len(), 1);
        assert_eq!(get_backup(&paths, &id).unwrap()["version_from"], "1.0");
        assert!(restore_update_backup(&paths, true, &id));
        assert!(root.join("data/keep.txt").is_file());
        assert_eq!(prune(&paths, 1), 0);
        assert!(estimate_total_size(&paths, 2) >= dir_size(&payload_dir(&paths, &id)) * 2);
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn development_mode_creates_nothing() {
        let root = std::env::temp_dir().join(format!("zen-bk-dev-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let paths = paths(&root);
        assert!(create_update_backup(&paths, false, "1.0", 0).is_none());
    }
}
