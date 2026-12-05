//! List-file merging, ported from `ZapretRuntimeBuilder` and `FilesManager`.
//!
//! The conflict table is the part that actually changes behaviour: a domain in
//! `list-general.txt` must win over the same domain in `list-exclude.txt`,
//! otherwise a mod can silently re-include an excluded host.

use std::path::Path;

use crate::error::{CoreError, Result};

/// Pairs that must never contain the same value.
pub const CONFLICT_PAIRS: [(&str, &str); 8] = [
    ("list-general.txt", "list-exclude.txt"),
    ("list-exclude.txt", "list-general.txt"),
    ("ipset-all.txt", "ipset-exclude.txt"),
    ("ipset-exclude.txt", "ipset-all.txt"),
    ("list-general-user.txt", "list-exclude-user.txt"),
    ("list-exclude-user.txt", "list-general-user.txt"),
    ("ipset-all-user.txt", "ipset-exclude-user.txt"),
    ("ipset-exclude-user.txt", "ipset-all-user.txt"),
];

pub fn opposite_list(filename: &str) -> Option<&'static str> {
    let lowered = filename.to_ascii_lowercase();
    CONFLICT_PAIRS
        .iter()
        .find(|(name, _)| *name == lowered)
        .map(|(_, opposite)| *opposite)
}

/// Read a list file, trimming blanks. Missing files yield an empty vector.
pub fn read_list_lines(path: &Path) -> Result<Vec<String>> {
    if !path.exists() {
        return Ok(Vec::new());
    }
    let bytes = std::fs::read(path).map_err(|error| CoreError::io(path, error))?;
    let text = String::from_utf8_lossy(&bytes);
    Ok(text
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .map(str::to_string)
        .collect())
}

/// Write a list file with a trailing newline when non-empty (byte-compatible
/// with the Python implementation, including the platform line ending).
pub fn write_list_lines(path: &Path, lines: &[String]) -> Result<()> {
    let mut text = lines.join("\n");
    if !lines.is_empty() {
        text.push('\n');
    }
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|error| CoreError::io(parent, error))?;
    }
    std::fs::write(path, crate::jsonio::with_platform_newlines(&text))
        .map_err(|error| CoreError::io(path, error))
}

/// De-duplicating merge preserving order: existing first, then incoming.
pub fn merge_lines(existing: &[String], incoming: &[String]) -> Vec<String> {
    let mut seen = std::collections::BTreeSet::new();
    let mut merged = Vec::with_capacity(existing.len() + incoming.len());
    for line in existing.iter().chain(incoming.iter()) {
        if line.is_empty() {
            continue;
        }
        if seen.insert(line.clone()) {
            merged.push(line.clone());
        }
    }
    merged
}

/// Merge and drop values that the opposite list already contains.
pub fn merge_with_conflict_resolution(
    filename: &str,
    existing: &[String],
    incoming: &[String],
    opposite: &[String],
) -> Vec<String> {
    let merged = merge_lines(existing, incoming);
    if opposite_list(filename).is_none() {
        return merged;
    }
    let blocked: std::collections::BTreeSet<&String> = opposite.iter().collect();
    merged
        .into_iter()
        .filter(|line| !blocked.contains(line))
        .collect()
}

/// Apply user overrides (`added` / `removed`) on top of a base list.
pub fn apply_overrides(base: &[String], added: &[String], removed: &[String]) -> Vec<String> {
    let removed: std::collections::BTreeSet<&String> = removed.iter().collect();
    let mut result: Vec<String> = base
        .iter()
        .filter(|line| !removed.contains(line))
        .cloned()
        .collect();
    let mut seen: std::collections::BTreeSet<String> = result.iter().cloned().collect();
    for line in added {
        if seen.insert(line.clone()) {
            result.push(line.clone());
        }
    }
    result
}

/// Normalize a user-entered domain exactly like `FilesManager._normalize_domain`.
pub fn normalize_domain(value: &str) -> String {
    let mut prepared = value.trim().to_ascii_lowercase();
    if prepared.is_empty() {
        return String::new();
    }
    for prefix in ["https://", "http://"] {
        if let Some(stripped) = prepared.strip_prefix(prefix) {
            prepared = stripped.to_string();
        }
    }
    prepared = prepared
        .split(['/', '?', '#'])
        .next()
        .unwrap_or("")
        .trim()
        .to_string();
    prepared = prepared.trim_start_matches('.').to_string();
    if let Some(stripped) = prepared.strip_prefix("www.") {
        prepared = stripped.to_string();
    }
    if prepared.is_empty() || prepared.contains(' ') {
        return String::new();
    }
    let allowed = prepared
        .chars()
        .all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '.' | '_' | ':' | '-'));
    if allowed { prepared } else { String::new() }
}

/// Normalize an IP / subnet entry like `FilesManager._normalize_ip`.
pub fn normalize_ip(value: &str) -> String {
    let prepared = value.trim();
    if prepared.is_empty() {
        return String::new();
    }
    if prepared.eq_ignore_ascii_case("localhost") {
        return "127.0.0.1".into();
    }
    let allowed = prepared
        .chars()
        .all(|ch| ch.is_ascii_hexdigit() || matches!(ch, '.' | ':' | '/'));
    if allowed {
        prepared.to_string()
    } else {
        String::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lines(values: &[&str]) -> Vec<String> {
        values.iter().map(|value| value.to_string()).collect()
    }

    #[test]
    fn merge_dedupes_and_keeps_order() {
        let merged = merge_lines(&lines(&["a", "b"]), &lines(&["b", "c"]));
        assert_eq!(merged, lines(&["a", "b", "c"]));
    }

    #[test]
    fn conflict_resolution_drops_opposite_values() {
        let merged = merge_with_conflict_resolution(
            "list-general.txt",
            &lines(&["keep.me", "shared.me"]),
            &lines(&["shared.me", "new.me"]),
            &lines(&["new.me"]),
        );
        assert_eq!(merged, lines(&["keep.me", "shared.me"]));
    }

    #[test]
    fn unknown_filename_skips_conflict_filtering() {
        let merged = merge_with_conflict_resolution(
            "list-google.txt",
            &[],
            &lines(&["google.com"]),
            &lines(&["google.com"]),
        );
        assert_eq!(merged, lines(&["google.com"]));
    }

    #[test]
    fn overrides_add_and_remove() {
        let result = apply_overrides(
            &lines(&["a", "b", "c"]),
            &lines(&["c", "d"]),
            &lines(&["b"]),
        );
        assert_eq!(result, lines(&["a", "c", "d"]));
    }

    #[test]
    fn domain_normalization_matches_python() {
        assert_eq!(
            normalize_domain(" HTTPS://WWW.Example.COM/path?q=1 "),
            "example.com"
        );
        assert_eq!(normalize_domain("...sub.example.org"), "sub.example.org");
        assert_eq!(normalize_domain("bad domain"), "");
        assert_eq!(normalize_domain("http://"), "");
    }

    #[test]
    fn ip_normalization() {
        assert_eq!(normalize_ip("localhost"), "127.0.0.1");
        assert_eq!(normalize_ip(" 10.0.0.0/8 "), "10.0.0.0/8");
        assert_eq!(normalize_ip("garbage!"), "");
    }

    #[test]
    fn write_roundtrip_has_trailing_newline() {
        let dir = std::env::temp_dir().join(format!("zen-lists-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("list-general.txt");
        write_list_lines(&path, &lines(&["a", "b"])).unwrap();
        let newline = crate::jsonio::platform_newline();
        assert_eq!(
            std::fs::read_to_string(&path).unwrap(),
            format!("a{newline}b{newline}")
        );
        assert_eq!(read_list_lines(&path).unwrap(), lines(&["a", "b"]));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
