//! Routing change history and the last stable snapshot.
//!
//! Stored in a separate `data/routing_history.json` (atomic write). Entries
//! older than the retention window or beyond the entry limit are trimmed, but
//! `last_stable` is never removed with the history.

use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::error::{CoreError, Result};
use crate::routing::model::{HistoryRetention, ROUTING_HISTORY_SCHEMA_VERSION, RoutingConfig};
use crate::settings::write_atomic;

pub const ROUTING_HISTORY_FILENAME: &str = "routing_history.json";

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HistoryAction {
    RuleAdded,
    RuleUpdated,
    RuleRemoved,
    RuleEnabled,
    RuleDisabled,
    RulesReordered,
    BaseStrategyChanged,
    AutoselectApplied,
    #[default]
    SettingsChanged,
    SettingsImported,
    CatalogImported,
    Rollback,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct RoutingHistoryEntry {
    pub id: u64,
    pub at_unix_ms: u64,
    pub actor: String,
    pub action: HistoryAction,
    pub summary: String,
    pub before_revision: u64,
    pub after_revision: u64,
    pub details: Value,
}

impl Default for RoutingHistoryEntry {
    fn default() -> Self {
        Self {
            id: 0,
            at_unix_ms: 0,
            actor: "system".into(),
            action: HistoryAction::default(),
            summary: String::new(),
            before_revision: 0,
            after_revision: 0,
            details: Value::Null,
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct StableSnapshot {
    pub config: RoutingConfig,
    pub applied_at: u64,
    pub engine_config_hash: String,
    pub healthy_after_apply: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct RoutingHistory {
    pub schema_version: u32,
    pub entries: Vec<RoutingHistoryEntry>,
    /// Last successfully applied configuration. Never trimmed with history.
    pub last_stable: Option<StableSnapshot>,
    /// Snapshot before `last_stable`, used for explicit rollback.
    #[serde(default)]
    pub previous_stable: Option<StableSnapshot>,
}

impl Default for RoutingHistory {
    fn default() -> Self {
        Self {
            schema_version: ROUTING_HISTORY_SCHEMA_VERSION,
            entries: Vec::new(),
            last_stable: None,
            previous_stable: None,
        }
    }
}

impl RoutingHistory {
    /// Drop entries outside the retention window / limit while keeping
    /// `last_stable`. Returns the number of removed entries.
    pub fn trim(&mut self, retention: &HistoryRetention, now_unix_ms: u64) -> usize {
        let before = self.entries.len();
        let cutoff = now_unix_ms
            .saturating_sub(u64::from(retention.max_age_days).saturating_mul(24 * 60 * 60 * 1000));
        self.entries
            .retain(|entry| retention.max_age_days == 0 || entry.at_unix_ms >= cutoff);
        if retention.max_entries > 0 && self.entries.len() > retention.max_entries {
            let excess = self.entries.len() - retention.max_entries;
            self.entries.drain(0..excess);
        } else if retention.max_entries == 0 {
            self.entries.clear();
        }
        self.entries
            .sort_by_key(|entry| (entry.at_unix_ms, entry.id));
        before.saturating_sub(self.entries.len())
    }

    pub fn next_id(&self) -> u64 {
        self.entries
            .iter()
            .map(|entry| entry.id)
            .max()
            .unwrap_or(0)
            .saturating_add(1)
    }
}

/// File-backed history store.
#[derive(Debug, Clone)]
pub struct HistoryStore {
    path: PathBuf,
    history: RoutingHistory,
}

impl HistoryStore {
    /// Location under the app data directory.
    pub fn path_in(data_dir: &Path) -> PathBuf {
        data_dir.join(ROUTING_HISTORY_FILENAME)
    }

    /// Open a history file; a missing file yields an empty history.
    pub fn open(path: impl Into<PathBuf>) -> Result<Self> {
        let path = path.into();
        if !path.exists() {
            return Ok(Self {
                path,
                history: RoutingHistory::default(),
            });
        }
        let text = std::fs::read_to_string(&path).map_err(|error| CoreError::io(&path, error))?;
        let mut history: RoutingHistory = serde_json::from_str(text.trim_start_matches('\u{feff}'))
            .map_err(|error| CoreError::json(&path, error))?;
        if history.schema_version == 0 {
            history.schema_version = ROUTING_HISTORY_SCHEMA_VERSION;
        }
        Ok(Self { path, history })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn history(&self) -> &RoutingHistory {
        &self.history
    }

    pub fn history_mut(&mut self) -> &mut RoutingHistory {
        &mut self.history
    }

    /// Append an entry (assigning the id and timestamp when missing), trim
    /// according to retention and persist atomically.
    pub fn append(
        &mut self,
        mut entry: RoutingHistoryEntry,
        retention: &HistoryRetention,
        now_unix_ms: Option<u64>,
    ) -> Result<u64> {
        let now = now_unix_ms.unwrap_or_else(now_unix_ms_clock);
        if entry.at_unix_ms == 0 {
            entry.at_unix_ms = now;
        }
        if entry.id == 0 {
            entry.id = self.history.next_id();
        }
        let id = entry.id;
        self.history.entries.push(entry);
        self.history.trim(retention, now);
        self.save()?;
        Ok(id)
    }

    /// Store the last stable configuration and persist atomically. The
    /// previous snapshot is retained for explicit rollback.
    pub fn set_last_stable(&mut self, snapshot: StableSnapshot) -> Result<()> {
        if let Some(current) = self.history.last_stable.take() {
            if current.config != snapshot.config
                || current.engine_config_hash != snapshot.engine_config_hash
            {
                self.history.previous_stable = Some(current);
            }
        }
        self.history.last_stable = Some(snapshot);
        self.save()
    }

    pub fn clear_last_stable(&mut self) -> Result<()> {
        self.history.last_stable = None;
        self.history.previous_stable = None;
        self.save()
    }

    /// Atomically write the history JSON (pretty + trailing newline).
    pub fn save(&self) -> Result<()> {
        let text = serde_json::to_string_pretty(&self.history)
            .map_err(|error| CoreError::Other(error.to_string()))?;
        let mut bytes = text.into_bytes();
        bytes.push(b'\n');
        write_atomic(&self.path, &bytes)
    }
}

pub fn now_unix_ms_clock() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_millis() as u64)
        .unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::routing::model::{GlobalRoute, RouteStrategy, RoutingConfig};
    use serde_json::json;

    fn temp_path(tag: &str) -> PathBuf {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|value| value.as_nanos())
            .unwrap_or(0);
        let root = std::env::temp_dir().join(format!(
            "zen-routing-history-{tag}-{}-{stamp}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        HistoryStore::path_in(&root)
    }

    fn entry(id_suffix: &str, at: u64) -> RoutingHistoryEntry {
        RoutingHistoryEntry {
            at_unix_ms: at,
            actor: "user".into(),
            action: HistoryAction::RuleUpdated,
            summary: format!("change {id_suffix}"),
            before_revision: 1,
            after_revision: 2,
            details: json!({ "tag": id_suffix }),
            ..RoutingHistoryEntry::default()
        }
    }

    #[test]
    fn missing_file_loads_an_empty_history() {
        let path = temp_path("missing");
        let store = HistoryStore::open(&path).unwrap();
        assert!(store.history().entries.is_empty());
        assert!(store.history().last_stable.is_none());
    }

    #[test]
    fn append_persists_ids_timestamps_and_reloads() {
        let path = temp_path("append");
        let mut store = HistoryStore::open(&path).unwrap();
        let retention = HistoryRetention::default();
        let id1 = store
            .append(entry("one", 0), &retention, Some(1_000))
            .unwrap();
        let id2 = store
            .append(entry("two", 0), &retention, Some(2_000))
            .unwrap();
        assert_eq!((id1, id2), (1, 2));
        let reloaded = HistoryStore::open(&path).unwrap();
        assert_eq!(reloaded.history().entries.len(), 2);
        assert_eq!(reloaded.history().entries[0].at_unix_ms, 1_000);
        assert_eq!(reloaded.history().entries[1].id, 2);
    }

    #[test]
    fn retention_trims_by_age_and_count_but_keeps_last_stable() {
        let path = temp_path("trim");
        let mut store = HistoryStore::open(&path).unwrap();
        let day_ms = 24 * 60 * 60 * 1000u64;
        let now = 100 * day_ms;
        let retention = HistoryRetention {
            max_age_days: 30,
            max_entries: 2,
        };
        store.history_mut().entries = vec![
            entry("old", now - 40 * day_ms),
            entry("recent-1", now - 2 * day_ms),
            entry("recent-2", now - day_ms),
            entry("recent-3", now),
        ];
        let stable = StableSnapshot {
            config: RoutingConfig {
                revision: 9,
                global: GlobalRoute {
                    strategy: RouteStrategy::zapret("base|general.bat", Vec::new()),
                    ..GlobalRoute::default()
                },
                ..RoutingConfig::default()
            },
            applied_at: now - 50 * day_ms,
            engine_config_hash: "hash".into(),
            healthy_after_apply: true,
        };
        store.history_mut().last_stable = Some(stable.clone());
        let removed = store.history_mut().trim(&retention, now);
        assert_eq!(removed, 2);
        let summaries: Vec<&str> = store
            .history()
            .entries
            .iter()
            .map(|entry| entry.summary.as_str())
            .collect();
        assert_eq!(summaries, vec!["change recent-2", "change recent-3"]);
        assert_eq!(store.history().last_stable, Some(stable));
        store.save().unwrap();
        let reloaded = HistoryStore::open(&path).unwrap();
        assert_eq!(
            reloaded
                .history()
                .last_stable
                .as_ref()
                .unwrap()
                .config
                .revision,
            9
        );
    }

    #[test]
    fn history_path_is_under_the_data_directory() {
        let path = HistoryStore::path_in(Path::new("/tmp/zen-data"));
        assert_eq!(path, PathBuf::from("/tmp/zen-data/routing_history.json"));
    }
}
