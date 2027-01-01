//! Persistent journal of host networking changes.
//!
//! A crash or force-quit must not leave macOS with DNS servers, routes or PF
//! rules that nobody will restore. Before changing the host we write the
//! original state here; the next launch (or clean shutdown) replays the journal.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::traits::{PlatformError, Result};

use super::super::commands::write_file_atomic;
use super::dns::DnsSnapshot;
use super::routing::RouteSpec;

pub const JOURNAL_VERSION: u32 = 1;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct AppliedDns {
    pub snapshot: DnsSnapshot,
    pub ipv4: Vec<String>,
    pub ipv6: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct NetworkJournal {
    #[serde(default = "default_version")]
    pub version: u32,
    #[serde(default)]
    pub dns: Option<AppliedDns>,
    #[serde(default)]
    pub routes: Vec<RouteSpec>,
}

fn default_version() -> u32 {
    JOURNAL_VERSION
}

impl NetworkJournal {
    pub fn is_empty(&self) -> bool {
        self.dns.is_none() && self.routes.is_empty()
    }
}

pub fn state_root_for_home(home: &Path) -> PathBuf {
    home.join("Library")
        .join("Application Support")
        .join("Zapret-Zen")
}

pub fn state_file_for_home(home: &Path) -> PathBuf {
    state_root_for_home(home).join("networking-state.json")
}

pub fn load(path: &Path) -> Result<Option<NetworkJournal>> {
    let text = match std::fs::read_to_string(path) {
        Ok(text) => text,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(PlatformError::Io(error)),
    };
    let journal: NetworkJournal = serde_json::from_str(text.trim_start_matches('\u{feff}'))
        .map_err(|error| {
            PlatformError::Other(format!(
                "corrupt macOS networking state file {}: {error}",
                path.display()
            ))
        })?;
    if journal.version != JOURNAL_VERSION {
        return Err(PlatformError::Other(format!(
            "unsupported macOS networking state version {} in {}",
            journal.version,
            path.display()
        )));
    }
    Ok(Some(journal))
}

pub fn save(path: &Path, journal: &NetworkJournal) -> Result<()> {
    let mut journal = journal.clone();
    journal.version = JOURNAL_VERSION;
    let payload = serde_json::to_string_pretty(&journal)
        .map_err(|error| PlatformError::Other(format!("serialize networking state: {error}")))?;
    write_file_atomic(path, &payload, "save macOS networking state")
}

pub fn clear(path: &Path) -> Result<()> {
    match std::fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(PlatformError::Io(error)),
    }
}
