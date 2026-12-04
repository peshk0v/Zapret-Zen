//! Small filesystem/JSON helpers shared by the runtime builder and collections.
//!
//! They intentionally mirror the tolerant readers of `StorageManager`:
//! a missing, empty or malformed JSON file yields the caller's default instead
//! of an error, and text files are decoded with replacement characters where
//! Python uses `errors="ignore"`.

use std::path::Path;

use serde_json::Value;

use crate::error::{CoreError, Result};

/// Read a JSON value, tolerating a missing file, a UTF-8 BOM and invalid JSON.
pub fn read_json_value(path: &Path, default: Value) -> Value {
    let Ok(bytes) = std::fs::read(path) else {
        return default;
    };
    let text = String::from_utf8_lossy(&bytes);
    let text = text.trim_start_matches('\u{feff}');
    if text.trim().is_empty() {
        return default;
    }
    serde_json::from_str(text).unwrap_or(default)
}

/// Read a text file as lossy UTF-8 (the Python readers use `errors="ignore"`).
pub fn read_text_lossy(path: &Path) -> Result<String> {
    let bytes = std::fs::read(path).map_err(|error| CoreError::io(path, error))?;
    Ok(String::from_utf8_lossy(&bytes).into_owned())
}

/// Line ending Python's text mode uses on this host (`os.linesep`).
///
/// The reference writes lists and JSON through `Path.write_text` / `open(..., "w")`
/// with `newline=None`, which turns every `\n` into `os.linesep`. Matching it
/// keeps the files byte-compatible on Windows while staying `\n` on Linux.
pub fn platform_newline() -> &'static str {
    if std::env::consts::OS == "windows" {
        "\r\n"
    } else {
        "\n"
    }
}

/// Apply the platform line ending to text that was built with `\n`.
pub fn with_platform_newlines(text: &str) -> String {
    if platform_newline() == "\r\n" {
        text.replace('\n', "\r\n")
    } else {
        text.to_string()
    }
}

/// Write pretty JSON with a trailing newline, like `StorageManager.write_json`.
pub fn write_json_pretty(path: &Path, value: &Value) -> Result<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|error| CoreError::io(parent, error))?;
    }
    let mut text = serde_json::to_string_pretty(value)
        .map_err(|error| CoreError::InvalidInput(error.to_string()))?;
    text.push('\n');
    std::fs::write(path, with_platform_newlines(&text)).map_err(|error| CoreError::io(path, error))
}

/// Python truthiness for a JSON value (`bool(value)` in the reference code).
pub fn python_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(number) => number.as_f64().is_some_and(|value| value != 0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
    }
}

/// `str(value)` as Python renders the JSON primitives used in the data files.
pub fn python_str(value: &Value) -> String {
    match value {
        Value::String(value) => value.clone(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::Null => "None".into(),
        other => other.to_string(),
    }
}

/// Strings from a JSON array, skipping non-array input.
pub fn string_array(value: Option<&Value>) -> Vec<String> {
    value
        .and_then(Value::as_array)
        .map(|items| items.iter().map(python_str).collect())
        .unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn truthiness_matches_python() {
        assert!(python_truthy(&Value::Bool(true)));
        assert!(!python_truthy(&Value::Bool(false)));
        assert!(!python_truthy(&Value::Number(0.into())));
        assert!(!python_truthy(&Value::String(String::new())));
        assert!(python_truthy(&serde_json::json!([1])));
    }

    #[test]
    fn string_array_accepts_scalars_like_python_str() {
        let value = serde_json::json!([1, true, "x", null]);
        assert_eq!(string_array(Some(&value)), vec!["1", "True", "x", "None"]);
    }
}
