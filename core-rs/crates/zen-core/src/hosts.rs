//! Managed block inside the system `hosts` file.
//!
//! Same markers as `FilesManager.apply_system_hosts`, so the Rust core and the
//! Python UI can hand the file back and forth without duplicating entries.

use std::path::PathBuf;

pub const MARKER_START: &str = "# === Zapret Zen START ===";
pub const MARKER_END: &str = "# === Zapret Zen END ===";

/// Default hosts path for the current platform.
pub fn system_hosts_path() -> PathBuf {
    #[cfg(target_os = "windows")]
    {
        let root = std::env::var_os("SystemRoot")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from(r"C:\Windows"));
        root.join("System32")
            .join("drivers")
            .join("etc")
            .join("hosts")
    }
    #[cfg(not(target_os = "windows"))]
    {
        PathBuf::from("/etc/hosts")
    }
}

/// Replace (or append) the managed block, preserving everything outside it.
///
/// An empty `entries` list removes the block and leaves the file otherwise
/// untouched. The result always ends with a newline.
pub fn apply_managed_block(content: &str, entries: &[String]) -> String {
    let lines: Vec<&str> = content.lines().collect();
    let start = lines.iter().position(|line| line.trim() == MARKER_START);
    let end = lines.iter().position(|line| line.trim() == MARKER_END);

    let (mut before, mut after) = match (start, end) {
        (Some(start), Some(end)) if end > start => {
            (lines[..start].to_vec(), lines[end + 1..].to_vec())
        }
        (Some(start), _) => (lines[..start].to_vec(), Vec::new()),
        _ => (lines, Vec::new()),
    };

    while before.last().is_some_and(|line| line.trim().is_empty()) {
        before.pop();
    }
    while after.first().is_some_and(|line| line.trim().is_empty()) {
        after.remove(0);
    }

    let mut result: Vec<String> = before.into_iter().map(str::to_string).collect();
    if !entries.is_empty() {
        if result.last().is_some_and(|line| !line.trim().is_empty()) {
            result.push(String::new());
        }
        result.push(MARKER_START.to_string());
        result.extend(entries.iter().cloned());
        result.push(MARKER_END.to_string());
    }
    if !after.is_empty() {
        if result.last().is_some_and(|line| !line.trim().is_empty()) {
            result.push(String::new());
        }
        result.extend(after.into_iter().map(str::to_string));
    }

    let mut text = result.join("\n");
    text.push('\n');
    text
}

/// De-duplicate hosts entries (`" ".join(line.split()).lower()` key in Python).
pub fn dedupe_hosts_entries<I: IntoIterator<Item = String>>(entries: I) -> Vec<String> {
    let mut seen = std::collections::BTreeSet::new();
    let mut result = Vec::new();
    for entry in entries {
        let line = entry.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let key = line
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .to_ascii_lowercase();
        if seen.insert(key) {
            result.push(line.to_string());
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entries(values: &[&str]) -> Vec<String> {
        values.iter().map(|value| value.to_string()).collect()
    }

    const ORIGINAL: &str = "# localhost\n127.0.0.1 localhost\n\n# tail\n";

    #[test]
    fn appends_block_and_keeps_original() {
        let result = apply_managed_block(ORIGINAL, &entries(&["1.2.3.4 example.com"]));
        assert!(result.contains("127.0.0.1 localhost"));
        assert!(result.contains(MARKER_START));
        assert!(result.contains("1.2.3.4 example.com"));
        assert!(result.contains(MARKER_END));
        assert!(result.ends_with('\n'));
    }

    #[test]
    fn replaces_existing_block_without_duplication() {
        let once = apply_managed_block(ORIGINAL, &entries(&["1.2.3.4 example.com"]));
        let twice = apply_managed_block(&once, &entries(&["5.6.7.8 other.example"]));
        assert_eq!(twice.matches(MARKER_START).count(), 1);
        assert!(!twice.contains("example.com"));
        assert!(twice.contains("other.example"));
    }

    #[test]
    fn empty_entries_remove_block_and_restore_tail() {
        let applied = apply_managed_block(ORIGINAL, &entries(&["1.2.3.4 example.com"]));
        let reverted = apply_managed_block(&applied, &[]);
        assert!(!reverted.contains(MARKER_START));
        assert!(reverted.contains("# tail"));
        assert!(reverted.contains("127.0.0.1 localhost"));
    }

    #[test]
    fn dedupe_is_case_and_space_insensitive() {
        let result = dedupe_hosts_entries(entries(&[
            "1.2.3.4  Example.COM",
            "1.2.3.4 example.com",
            "# comment",
            "",
        ]));
        assert_eq!(result, entries(&["1.2.3.4  Example.COM"]));
    }
}
