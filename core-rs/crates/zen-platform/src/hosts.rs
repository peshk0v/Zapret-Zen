//! Reading and writing the system hosts file through the [`HostsFile`] trait.

use std::path::PathBuf;

use zen_core::hosts;

use crate::traits::{HostsFile, PlatformError, Result};

/// Replace the managed block through any [`HostsFile`] implementation.
pub fn apply_entries(target: &dyn HostsFile, entries: &[String]) -> Result<()> {
    let current = target.read_hosts()?;
    let updated = hosts::apply_managed_block(&current, entries);
    target.write_hosts(&updated)
}

/// Remove the managed block, leaving the rest of the file intact.
pub fn revert(target: &dyn HostsFile) -> Result<()> {
    apply_entries(target, &[])
}

/// Read-only helper used by diagnostics.
pub fn read_entries(target: &dyn HostsFile) -> Result<Vec<String>> {
    let content = target.read_hosts()?;
    let mut inside = false;
    let mut entries = Vec::new();
    for line in content.lines() {
        let trimmed = line.trim();
        if trimmed == hosts::MARKER_START {
            inside = true;
            continue;
        }
        if trimmed == hosts::MARKER_END {
            inside = false;
            continue;
        }
        if inside && !trimmed.is_empty() {
            entries.push(trimmed.to_string());
        }
    }
    Ok(entries)
}

/// Convenience wrapper for callers that only know the path.
pub fn path_default() -> Result<PathBuf> {
    let path = hosts::system_hosts_path();
    if path.parent().is_some() {
        Ok(path)
    } else {
        Err(PlatformError::NotFound("system hosts file".into()))
    }
}
