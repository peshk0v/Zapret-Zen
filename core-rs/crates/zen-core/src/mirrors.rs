//! Dynamic update-mirror registry (`update_mirrors.json`).
//!
//! The registry only decides *where* release metadata and assets are fetched
//! from. It can never disable SHA-256 verification or replace a checksum: the
//! digest always comes from the release asset metadata or `SHA256SUMS.txt`
//! published next to the asset.
//!
//! This module is pure. Downloading and the on-disk cache stay in
//! `zen-platform`/`zen-supervisor`; here we only parse, validate, hash and
//! merge the list so unknown entries cannot break the known mirrors.

use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};

/// Version of the registry schema this build understands.
pub const SCHEMA_VERSION: u32 = 1;
/// Hard cap on the registry document (a few dozen mirrors at most).
pub const MAX_FILE_BYTES: usize = 256 * 1024;
/// Registry file name at the repository root.
pub const MIRRORS_FILE: &str = "update_mirrors.json";
/// Cache file name inside `cache/`.
pub const CACHE_FILE: &str = "update_mirrors_cache.json";
/// Primary download URL for the registry.
pub const PRIMARY_URL: &str =
    "https://raw.githubusercontent.com/peshk0v/Zapret-Zen/main/update_mirrors.json";
/// CDN fallback used when the primary host is unreachable.
pub const FALLBACK_URL: &str =
    "https://cdn.jsdelivr.net/gh/peshk0v/Zapret-Zen@main/update_mirrors.json";

/// A mirror family. Only these kinds are accepted; anything else is ignored.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MirrorKind {
    GitHub,
    SourceForge,
    Codeberg,
}

impl MirrorKind {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::GitHub => "github",
            Self::SourceForge => "sourceforge",
            Self::Codeberg => "codeberg",
        }
    }

    pub fn parse(value: &str) -> Option<Self> {
        match value.trim().to_ascii_lowercase().as_str() {
            "github" => Some(Self::GitHub),
            "sourceforge" => Some(Self::SourceForge),
            "codeberg" => Some(Self::Codeberg),
            _ => None,
        }
    }

    /// GitHub- and Codeberg-style APIs expose a release list endpoint.
    pub fn needs_api(self) -> bool {
        matches!(self, Self::GitHub | Self::Codeberg)
    }
}

/// One validated mirror entry.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Mirror {
    pub id: String,
    pub kind: MirrorKind,
    pub enabled: bool,
    /// `owner/repo` for GitHub/Codeberg; empty when not provided.
    pub project: String,
    /// Release-list API endpoint (`api.github.com/...`, `codeberg.org/api/...`).
    pub api: String,
    /// Human-facing project page used to build download URLs.
    pub project_url: String,
}

/// Parsed registry document.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MirrorConfig {
    pub schema: u32,
    pub updated_at: String,
    pub mirrors: Vec<Mirror>,
}

/// Result of parsing a registry document: the usable config plus non-fatal
/// messages (unknown kinds, rejected entries) that the caller logs at debug.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParsedMirrors {
    pub config: MirrorConfig,
    pub warnings: Vec<String>,
}

/// Why a whole registry document is unusable.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MirrorError {
    TooLarge { size: usize, limit: usize },
    InvalidJson(String),
    UnsupportedSchema(u32),
    NotAnObject,
}

impl std::fmt::Display for MirrorError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::TooLarge { size, limit } => {
                write!(
                    formatter,
                    "mirror registry is too large: {size} > {limit} bytes"
                )
            }
            Self::InvalidJson(error) => write!(formatter, "invalid mirror registry JSON: {error}"),
            Self::UnsupportedSchema(schema) => {
                write!(formatter, "unsupported mirror registry schema: {schema}")
            }
            Self::NotAnObject => write!(formatter, "mirror registry must be a JSON object"),
        }
    }
}

impl std::error::Error for MirrorError {}

/// Built-in fallback list, identical to the shipped `update_mirrors.json`.
pub fn default_mirrors() -> Vec<Mirror> {
    vec![
        Mirror {
            id: "github".into(),
            kind: MirrorKind::GitHub,
            enabled: true,
            project: "peshk0v/Zapret-Zen".into(),
            api: "https://api.github.com/repos/peshk0v/Zapret-Zen/releases".into(),
            project_url: "https://github.com/peshk0v/Zapret-Zen".into(),
        },
        Mirror {
            id: "sourceforge".into(),
            kind: MirrorKind::SourceForge,
            enabled: true,
            project: String::new(),
            api: String::new(),
            project_url: "https://sourceforge.net/projects/zapret-zen".into(),
        },
        Mirror {
            id: "codeberg".into(),
            kind: MirrorKind::Codeberg,
            enabled: true,
            project: String::new(),
            api: "https://codeberg.org/api/v1/repos/peshk0v/Zapret-Zen/releases".into(),
            project_url: "https://codeberg.org/peshk0v/Zapret-Zen".into(),
        },
    ]
}

/// Parse and validate a registry document.
pub fn parse(bytes: &[u8]) -> Result<ParsedMirrors, MirrorError> {
    if bytes.len() > MAX_FILE_BYTES {
        return Err(MirrorError::TooLarge {
            size: bytes.len(),
            limit: MAX_FILE_BYTES,
        });
    }
    let text = String::from_utf8_lossy(bytes);
    let value: Value = serde_json::from_str(text.trim_start_matches('\u{feff}'))
        .map_err(|error| MirrorError::InvalidJson(error.to_string()))?;
    let root = value.as_object().ok_or(MirrorError::NotAnObject)?;
    let schema = root.get("schema").and_then(Value::as_u64).unwrap_or(1) as u32;
    if schema != SCHEMA_VERSION {
        return Err(MirrorError::UnsupportedSchema(schema));
    }
    let updated_at = root
        .get("updated_at")
        .map(crate::jsonio::python_str)
        .unwrap_or_default();
    let mut warnings = Vec::new();
    let mut mirrors = Vec::new();
    let mut seen = Vec::new();
    if let Some(entries) = root.get("mirrors").and_then(Value::as_array) {
        for entry in entries {
            match parse_entry(entry, &mut warnings) {
                Some(mirror) => {
                    let key = endpoint_key(&mirror);
                    if seen.contains(&key) {
                        warnings.push(format!(
                            "mirror registry: duplicate endpoint for `{}`, keeping the first",
                            mirror.id
                        ));
                        continue;
                    }
                    seen.push(key);
                    mirrors.push(mirror);
                }
                None => continue,
            }
        }
    } else {
        warnings.push("mirror registry: `mirrors` is not an array".into());
    }
    Ok(ParsedMirrors {
        config: MirrorConfig {
            schema,
            updated_at,
            mirrors,
        },
        warnings,
    })
}

fn parse_entry(entry: &Value, warnings: &mut Vec<String>) -> Option<Mirror> {
    let object = entry.as_object()?;
    let kind_text = object
        .get("kind")
        .map(crate::jsonio::python_str)
        .unwrap_or_default();
    let Some(kind) = MirrorKind::parse(&kind_text) else {
        warnings.push(format!(
            "mirror registry: unknown mirror kind `{}`, ignored",
            kind_text.trim()
        ));
        return None;
    };
    let project_url = text_field(object, "project_url");
    if let Err(reason) = validate_url(&project_url) {
        warnings.push(format!(
            "mirror registry: rejected `project_url` ({reason}) for kind `{}`",
            kind.as_str()
        ));
        return None;
    }
    let api = text_field(object, "api");
    if !api.is_empty() {
        if let Err(reason) = validate_url(&api) {
            warnings.push(format!(
                "mirror registry: rejected `api` ({reason}) for kind `{}`",
                kind.as_str()
            ));
            return None;
        }
    } else if kind.needs_api() {
        warnings.push(format!(
            "mirror registry: `{}` mirror without `api` skipped",
            kind.as_str()
        ));
        return None;
    }
    let project = text_field(object, "project");
    let id = {
        let provided = text_field(object, "id");
        if provided.is_empty() {
            format!("{}-{}", kind.as_str(), project_url)
        } else {
            provided
        }
    };
    let enabled = object
        .get("enabled")
        .map(crate::jsonio::python_truthy)
        .unwrap_or(true);
    Some(Mirror {
        id,
        kind,
        enabled,
        project,
        api,
        project_url,
    })
}

fn text_field(object: &Map<String, Value>, key: &str) -> String {
    object
        .get(key)
        .map(crate::jsonio::python_str)
        .unwrap_or_default()
        .trim()
        .to_string()
}

/// Accept only absolute `https://` URLs and reject loopback hosts.
pub fn validate_url(url: &str) -> Result<(), &'static str> {
    let trimmed = url.trim();
    if trimmed.is_empty() {
        return Err("empty");
    }
    let lower = trimmed.to_ascii_lowercase();
    if lower.starts_with("file:") {
        return Err("file:// is not allowed");
    }
    let Some(rest) = lower.strip_prefix("https://") else {
        return Err("only https is allowed");
    };
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    if authority.is_empty() {
        return Err("missing host");
    }
    // Strip userinfo and the port before the loopback check; keep IPv6 brackets.
    let authority = authority.rsplit('@').next().unwrap_or(authority);
    let host = if let Some(stripped) = authority.strip_prefix('[') {
        let end = stripped.find(']').unwrap_or(stripped.len());
        format!("[{}]", &stripped[..end])
    } else {
        authority.split(':').next().unwrap_or(authority).to_string()
    };
    if host.is_empty() {
        return Err("missing host");
    }
    if host == "localhost"
        || host == "127.0.0.1"
        || host == "0.0.0.0"
        || host == "[::1]"
        || host.ends_with(".localhost")
    {
        return Err("loopback host is not allowed");
    }
    Ok(())
}

/// Stable key used to deduplicate mirrors that point at the same endpoint.
pub fn endpoint_key(mirror: &Mirror) -> String {
    if mirror.api.is_empty() {
        format!("{}:{}", mirror.kind.as_str(), mirror.project_url)
    } else {
        format!("{}:{}", mirror.kind.as_str(), mirror.api)
    }
}

/// Effective probe order: enabled mirrors from the document, then built-in
/// fallbacks whose `id` the document does not mention.
///
/// An explicit `"enabled": false` entry suppresses the built-in mirror of the
/// same id, so operators can disable a mirror without losing the rest.
pub fn merge_mirrors(file: Option<&MirrorConfig>, defaults: &[Mirror]) -> Vec<Mirror> {
    let mut result: Vec<Mirror> = Vec::new();
    let mut known_ids: Vec<String> = Vec::new();
    if let Some(config) = file {
        for mirror in &config.mirrors {
            known_ids.push(mirror.id.clone());
            if mirror.enabled {
                result.push(mirror.clone());
            }
        }
    }
    for mirror in defaults {
        if !mirror.enabled || known_ids.contains(&mirror.id) {
            continue;
        }
        if result
            .iter()
            .any(|item| endpoint_key(item) == endpoint_key(mirror))
        {
            continue;
        }
        result.push(mirror.clone());
    }
    result
}

/// The mirrors that should actually be queried for the current cache state.
pub fn effective_mirrors(cache: Option<&MirrorCache>) -> Vec<Mirror> {
    merge_mirrors(cache.map(|cache| &cache.config), &default_mirrors())
}

/// `sha256` of the raw registry document, lower-case hex.
pub fn content_hash(bytes: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    format!("{:x}", hasher.finalize())
}

/// On-disk cache describing the last accepted registry document.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MirrorCache {
    pub schema: u32,
    pub hash: String,
    pub updated_at: String,
    pub config: MirrorConfig,
}

impl MirrorCache {
    /// Build a cache entry from a parsed document and its raw bytes.
    pub fn from_parsed(parsed: &ParsedMirrors, bytes: &[u8]) -> Self {
        Self {
            schema: parsed.config.schema,
            hash: content_hash(bytes),
            updated_at: parsed.config.updated_at.clone(),
            config: parsed.config.clone(),
        }
    }

    pub fn to_json(&self) -> Value {
        json!({
            "schema": self.schema,
            "hash": self.hash,
            "updated_at": self.updated_at,
            "mirrors": mirrors_to_json(&self.config.mirrors),
        })
    }

    /// Tolerant load: a corrupt cache must never break startup.
    pub fn from_json(value: &Value) -> Option<Self> {
        let object = value.as_object()?;
        let hash = object.get("hash").map(crate::jsonio::python_str)?;
        if hash.is_empty() {
            return None;
        }
        let schema = object.get("schema").and_then(Value::as_u64).unwrap_or(1) as u32;
        let updated_at = object
            .get("updated_at")
            .map(crate::jsonio::python_str)
            .unwrap_or_default();
        let mirrors = object
            .get("mirrors")
            .and_then(Value::as_array)
            .map(|entries| {
                entries
                    .iter()
                    .filter_map(|entry| {
                        let mut warnings = Vec::new();
                        parse_entry(entry, &mut warnings)
                    })
                    .collect::<Vec<_>>()
            })
            .unwrap_or_default();
        Some(Self {
            schema,
            hash,
            updated_at: updated_at.clone(),
            config: MirrorConfig {
                schema,
                updated_at,
                mirrors,
            },
        })
    }

    /// Has the registry changed since this cache entry was written?
    pub fn matches(&self, bytes: &[u8]) -> bool {
        self.hash == content_hash(bytes)
    }
}

fn mirrors_to_json(mirrors: &[Mirror]) -> Value {
    Value::Array(
        mirrors
            .iter()
            .map(|mirror| {
                let mut object = Map::new();
                object.insert("id".into(), Value::String(mirror.id.clone()));
                object.insert(
                    "kind".into(),
                    Value::String(mirror.kind.as_str().to_string()),
                );
                object.insert("enabled".into(), Value::Bool(mirror.enabled));
                if !mirror.project.is_empty() {
                    object.insert("project".into(), Value::String(mirror.project.clone()));
                }
                if !mirror.api.is_empty() {
                    object.insert("api".into(), Value::String(mirror.api.clone()));
                }
                object.insert(
                    "project_url".into(),
                    Value::String(mirror.project_url.clone()),
                );
                Value::Object(object)
            })
            .collect(),
    )
}

/// Result of one registry refresh attempt.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RefreshStatus {
    /// A valid, different registry was fetched.
    Updated,
    /// The fetched registry is byte-identical to the cache.
    Unchanged,
    /// No URL returned a body (offline, timeouts, blocked).
    Unavailable,
    /// At least one body arrived but none was a valid registry.
    Invalid,
}

impl RefreshStatus {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Updated => "updated",
            Self::Unchanged => "unchanged",
            Self::Unavailable => "unavailable",
            Self::Invalid => "invalid",
        }
    }
}

/// Outcome of [`refresh_from`]. `error` is diagnostic only and is meant for the
/// debug log; callers must never show it to the user.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RefreshOutcome {
    pub status: RefreshStatus,
    /// URL that produced the accepted document.
    pub source: Option<String>,
    /// Cache entry to persist when [`Self::should_write`] is true.
    pub cache: Option<MirrorCache>,
    /// Non-fatal parse warnings (unknown kinds, rejected entries).
    pub warnings: Vec<String>,
    /// Diagnostic text for offline/invalid cases.
    pub error: String,
}

impl RefreshOutcome {
    pub fn should_write(&self) -> bool {
        self.status == RefreshStatus::Updated && self.cache.is_some()
    }

    /// Mirrors to use right now, falling back to the previous cache and then to
    /// the built-in list. Never fails.
    pub fn effective_mirrors(&self, previous: Option<&MirrorCache>) -> Vec<Mirror> {
        match &self.cache {
            Some(cache) => merge_mirrors(Some(&cache.config), &default_mirrors()),
            None => effective_mirrors(previous),
        }
    }
}

/// Try each URL in order until one yields a valid registry.
///
/// Network errors and invalid bodies are swallowed: an unavailable or broken
/// registry is a normal, silent condition, and the caller keeps using the
/// cache or the built-in list.
pub fn refresh_from<F>(
    urls: &[String],
    existing: Option<&MirrorCache>,
    mut fetch: F,
) -> RefreshOutcome
where
    F: FnMut(&str) -> Result<Vec<u8>, String>,
{
    let mut saw_body = false;
    let mut last_error = String::new();
    for url in urls {
        match fetch(url) {
            Ok(bytes) => {
                saw_body = true;
                match parse(&bytes) {
                    Ok(parsed) => {
                        let cache = MirrorCache::from_parsed(&parsed, &bytes);
                        let status = if existing.is_some_and(|existing| existing.matches(&bytes)) {
                            RefreshStatus::Unchanged
                        } else {
                            RefreshStatus::Updated
                        };
                        return RefreshOutcome {
                            status,
                            source: Some(url.clone()),
                            cache: Some(cache),
                            warnings: parsed.warnings,
                            error: String::new(),
                        };
                    }
                    Err(error) => {
                        last_error = format!("{url}: {error}");
                    }
                }
            }
            Err(error) => {
                last_error = format!("{url}: {error}");
            }
        }
    }
    RefreshOutcome {
        status: if saw_body {
            RefreshStatus::Invalid
        } else {
            RefreshStatus::Unavailable
        },
        source: None,
        cache: None,
        warnings: Vec::new(),
        error: last_error,
    }
}

/// Render the registry back to the exact schema the repository ships.
pub fn config_to_json(config: &MirrorConfig) -> Value {
    json!({
        "schema": config.schema,
        "updated_at": config.updated_at,
        "mirrors": mirrors_to_json(&config.mirrors),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_file() -> &'static str {
        r#"{
          "schema": 1,
          "updated_at": "2026-12-09T00:00:00Z",
          "mirrors": [
            {"id": "github", "kind": "github", "enabled": true, "project": "peshk0v/Zapret-Zen",
             "api": "https://api.github.com/repos/peshk0v/Zapret-Zen/releases",
             "project_url": "https://github.com/peshk0v/Zapret-Zen"},
            {"id": "sourceforge", "kind": "sourceforge", "enabled": true,
             "project_url": "https://sourceforge.net/projects/zapret-zen"},
            {"id": "codeberg", "kind": "codeberg", "enabled": true,
             "api": "https://codeberg.org/api/v1/repos/peshk0v/Zapret-Zen/releases",
             "project_url": "https://codeberg.org/peshk0v/Zapret-Zen"}
          ]
        }"#
    }

    #[test]
    fn parses_the_shipped_document() {
        let parsed = parse(sample_file().as_bytes()).unwrap();
        assert!(parsed.warnings.is_empty());
        assert_eq!(parsed.config.schema, 1);
        assert_eq!(parsed.config.mirrors.len(), 3);
        assert_eq!(parsed.config.mirrors[0].kind, MirrorKind::GitHub);
        assert_eq!(parsed.config.mirrors[1].kind, MirrorKind::SourceForge);
        assert_eq!(parsed.config.mirrors[2].kind, MirrorKind::Codeberg);
        assert_eq!(parsed.config.mirrors[1].api, "");
    }

    #[test]
    fn default_list_matches_the_repository_file() {
        let parsed = parse(sample_file().as_bytes()).unwrap();
        assert_eq!(parsed.config.mirrors, default_mirrors());
        assert_eq!(
            config_to_json(&parsed.config)["mirrors"]
                .as_array()
                .unwrap()
                .len(),
            3
        );
    }

    #[test]
    fn unchanged_document_keeps_the_cache() {
        let bytes = sample_file().as_bytes();
        let parsed = parse(bytes).unwrap();
        let cache = MirrorCache::from_parsed(&parsed, bytes);
        assert!(cache.matches(bytes));
        assert!(!cache.matches(b"{\"schema\":1,\"mirrors\":[]}"));
    }

    #[test]
    fn changed_document_produces_a_new_hash() {
        let first = parse(sample_file().as_bytes()).unwrap();
        let changed = sample_file().replace("2026-12-09", "2026-12-10");
        let second = parse(changed.as_bytes()).unwrap();
        let cache = MirrorCache::from_parsed(&first, sample_file().as_bytes());
        assert!(!cache.matches(changed.as_bytes()));
        assert_eq!(second.config.updated_at, "2026-12-10T00:00:00Z");
    }

    #[test]
    fn broken_json_is_rejected() {
        assert!(matches!(
            parse(b"{not json"),
            Err(MirrorError::InvalidJson(_))
        ));
        assert!(matches!(parse(b"[]"), Err(MirrorError::NotAnObject)));
    }

    #[test]
    fn oversized_document_is_rejected() {
        let big = vec![b' '; MAX_FILE_BYTES + 1];
        assert!(matches!(parse(&big), Err(MirrorError::TooLarge { .. })));
    }

    #[test]
    fn unsupported_schema_is_rejected() {
        let body = br#"{"schema": 2, "mirrors": []}"#;
        assert_eq!(parse(body), Err(MirrorError::UnsupportedSchema(2)));
    }

    #[test]
    fn unknown_kinds_are_ignored_but_others_survive() {
        let body = br#"{
          "schema": 1,
          "mirrors": [
            {"id": "weird", "kind": "ftp", "project_url": "https://example.com/x"},
            {"id": "github", "kind": "github",
             "api": "https://api.github.com/repos/peshk0v/Zapret-Zen/releases",
             "project_url": "https://github.com/peshk0v/Zapret-Zen"}
          ]
        }"#;
        let parsed = parse(body).unwrap();
        assert_eq!(parsed.config.mirrors.len(), 1);
        assert_eq!(parsed.config.mirrors[0].kind, MirrorKind::GitHub);
        assert!(parsed.warnings.iter().any(|line| line.contains("unknown")));
    }

    #[test]
    fn insecure_and_loopback_urls_are_rejected() {
        for url in [
            "http://example.com/x",
            "file:///etc/passwd",
            "https://localhost/x",
            "https://127.0.0.1:8080/x",
            "https://[::1]/x",
            "https://user@localhost/x",
            "",
        ] {
            assert!(validate_url(url).is_err(), "{url} should be rejected");
        }
        for url in [
            "https://example.com/x",
            "https://api.github.com/repos/a/b/releases",
        ] {
            assert!(validate_url(url).is_ok(), "{url} should be accepted");
        }
    }

    #[test]
    fn insecure_entries_are_dropped_with_a_warning() {
        let body = br#"{
          "schema": 1,
          "mirrors": [
            {"id": "local", "kind": "github", "api": "http://localhost:9/releases",
             "project_url": "https://github.com/x/y"}
          ]
        }"#;
        let parsed = parse(body).unwrap();
        assert!(parsed.config.mirrors.is_empty());
        assert!(parsed.warnings.iter().any(|line| line.contains("rejected")));
    }

    #[test]
    fn cache_from_json_roundtrips() {
        let parsed = parse(sample_file().as_bytes()).unwrap();
        let cache = MirrorCache::from_parsed(&parsed, sample_file().as_bytes());
        let restored = MirrorCache::from_json(&cache.to_json()).unwrap();
        assert_eq!(restored, cache);
        assert_eq!(restored.config.mirrors.len(), 3);
    }

    #[test]
    fn corrupt_cache_is_ignored() {
        assert!(MirrorCache::from_json(&json!({"schema": 1})).is_none());
        assert!(MirrorCache::from_json(&json!("nope")).is_none());
        assert!(MirrorCache::from_json(&json!({"hash": "abc", "mirrors": "x"})).is_some());
    }

    #[test]
    fn merge_puts_file_mirrors_first_then_builtins() {
        let body = br#"{
          "schema": 1,
          "mirrors": [
            {"id": "extra", "kind": "github", "api": "https://api.github.com/repos/a/b/releases",
             "project_url": "https://github.com/a/b"}
          ]
        }"#;
        let parsed = parse(body).unwrap();
        let merged = merge_mirrors(Some(&parsed.config), &default_mirrors());
        assert_eq!(merged[0].id, "extra");
        // github/sourceforge/codeberg are still appended because the file did
        // not mention them by id.
        assert_eq!(merged.len(), 4);
        assert!(merged.iter().any(|mirror| mirror.id == "github"));
    }

    #[test]
    fn explicit_disable_suppresses_the_builtin() {
        let body = br#"{
          "schema": 1,
          "mirrors": [
            {"id": "sourceforge", "kind": "sourceforge", "enabled": false,
             "project_url": "https://sourceforge.net/projects/zapret-zen"}
          ]
        }"#;
        let parsed = parse(body).unwrap();
        let merged = merge_mirrors(Some(&parsed.config), &default_mirrors());
        assert!(!merged.iter().any(|mirror| mirror.id == "sourceforge"));
        assert!(merged.iter().any(|mirror| mirror.id == "github"));
    }

    #[test]
    fn missing_cache_falls_back_to_builtins() {
        let merged = effective_mirrors(None);
        assert_eq!(merged, default_mirrors());
    }

    #[test]
    fn refresh_marks_an_unchanged_document() {
        let bytes = sample_file().as_bytes().to_vec();
        let parsed = parse(&bytes).unwrap();
        let cache = MirrorCache::from_parsed(&parsed, &bytes);
        let outcome = refresh_from(&[PRIMARY_URL.to_string()], Some(&cache), |_| {
            Ok(bytes.clone())
        });
        assert_eq!(outcome.status, RefreshStatus::Unchanged);
        assert!(!outcome.should_write());
        assert_eq!(outcome.source.as_deref(), Some(PRIMARY_URL));
    }

    #[test]
    fn refresh_accepts_a_changed_document() {
        let changed = sample_file().replace("2026-12-09", "2026-12-10");
        let outcome = refresh_from(&[PRIMARY_URL.to_string()], None, |_| {
            Ok(changed.as_bytes().to_vec())
        });
        assert_eq!(outcome.status, RefreshStatus::Updated);
        assert!(outcome.should_write());
        assert_eq!(
            outcome.cache.unwrap().config.updated_at,
            "2026-12-10T00:00:00Z"
        );
    }

    #[test]
    fn refresh_falls_through_to_the_fallback_url() {
        let mut calls = Vec::new();
        let outcome = refresh_from(
            &[PRIMARY_URL.to_string(), FALLBACK_URL.to_string()],
            None,
            |url| {
                calls.push(url.to_string());
                if url == PRIMARY_URL {
                    Err("blocked".into())
                } else {
                    Ok(sample_file().as_bytes().to_vec())
                }
            },
        );
        assert_eq!(outcome.status, RefreshStatus::Updated);
        assert_eq!(outcome.source.as_deref(), Some(FALLBACK_URL));
        assert_eq!(calls.len(), 2);
    }

    #[test]
    fn refresh_reports_invalid_json_without_touching_the_cache() {
        let outcome = refresh_from(&[PRIMARY_URL.to_string()], None, |_| Ok(b"{oops".to_vec()));
        assert_eq!(outcome.status, RefreshStatus::Invalid);
        assert!(!outcome.should_write());
        assert!(outcome.cache.is_none());
        assert!(!outcome.error.is_empty());
    }

    #[test]
    fn refresh_keeps_known_mirrors_when_kind_is_unknown() {
        let body = br#"{
          "schema": 1,
          "mirrors": [
            {"id": "weird", "kind": "ftp", "project_url": "https://example.com/x"},
            {"id": "github", "kind": "github",
             "api": "https://api.github.com/repos/peshk0v/Zapret-Zen/releases",
             "project_url": "https://github.com/peshk0v/Zapret-Zen"}
          ]
        }"#;
        let outcome = refresh_from(&[PRIMARY_URL.to_string()], None, |_| Ok(body.to_vec()));
        assert_eq!(outcome.status, RefreshStatus::Updated);
        assert!(outcome.warnings.iter().any(|line| line.contains("unknown")));
        let mirrors = outcome.effective_mirrors(None);
        assert!(mirrors.iter().any(|mirror| mirror.id == "github"));
    }

    #[test]
    fn offline_refresh_stays_silent_and_falls_back() {
        let outcome = refresh_from(
            &[PRIMARY_URL.to_string(), FALLBACK_URL.to_string()],
            None,
            |_| Err("network unreachable".into()),
        );
        assert_eq!(outcome.status, RefreshStatus::Unavailable);
        assert!(!outcome.should_write());
        assert!(outcome.cache.is_none());
        // No user-facing field exists on the outcome; only a debug `error`.
        let mirrors = outcome.effective_mirrors(None);
        assert_eq!(mirrors, default_mirrors());
    }

    #[test]
    fn offline_refresh_keeps_the_previous_cache() {
        let parsed = parse(sample_file().as_bytes()).unwrap();
        let cache = MirrorCache::from_parsed(&parsed, sample_file().as_bytes());
        let outcome = refresh_from(&[PRIMARY_URL.to_string()], Some(&cache), |_| {
            Err("offline".into())
        });
        assert_eq!(outcome.status, RefreshStatus::Unavailable);
        let mirrors = outcome.effective_mirrors(Some(&cache));
        assert_eq!(mirrors, default_mirrors());
    }

    #[test]
    fn duplicate_endpoints_keep_the_first_entry() {
        let body = br#"{
          "schema": 1,
          "mirrors": [
            {"id": "a", "kind": "github", "api": "https://api.github.com/repos/a/b/releases",
             "project_url": "https://github.com/a/b"},
            {"id": "b", "kind": "github", "api": "https://api.github.com/repos/a/b/releases",
             "project_url": "https://github.com/a/b"}
          ]
        }"#;
        let parsed = parse(body).unwrap();
        assert_eq!(parsed.config.mirrors.len(), 1);
        assert!(
            parsed
                .warnings
                .iter()
                .any(|line| line.contains("duplicate"))
        );
    }
}
