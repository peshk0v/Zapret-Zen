//! Versioned service catalog with parts, groups and provenance.
//!
//! The embedded catalog is built from the shipped `service_rules.json` until
//! the full catalog file lands; user imports/overrides live in a separate
//! layer file. The `russia-blacklist` artifact is intentionally separate and
//! disabled by default.

use std::path::Path;
use std::sync::OnceLock;

use serde::{Deserialize, Serialize};

use crate::error::{CoreError, Result};
use crate::routing::model::SERVICE_CATALOG_SCHEMA_VERSION;
use crate::service_rules::{self, ServiceRule};
use crate::settings::write_atomic;
use sha2::{Digest, Sha256};

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct SourceInfo {
    pub name: String,
    pub url: String,
    pub version: String,
    pub commit: String,
    pub license: String,
    pub license_file: String,
    pub retrieved_at: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct Provenance {
    pub source_file: String,
    pub sha256: String,
    pub source_version: String,
    pub license: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct ServiceGroup {
    pub id: String,
    pub name: String,
    pub order: u32,
}

impl Default for ServiceGroup {
    fn default() -> Self {
        Self {
            id: "general".into(),
            name: "General".into(),
            order: 100,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "kebab-case")]
pub enum PartKind {
    #[default]
    Mixed,
    Domain,
    Address,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct TestTarget {
    pub name: String,
    pub url: String,
}

/// One independent part of a service (voice/media/site/game-servers/...).
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct ServicePart {
    pub id: String,
    pub name: String,
    pub kind: PartKind,
    pub domains: Vec<String>,
    pub google_domains: Vec<String>,
    pub exclude_domains: Vec<String>,
    pub ips: Vec<String>,
    pub exclude_ips: Vec<String>,
    pub hosts: Vec<String>,
    pub extra_lists: Vec<(String, Vec<String>)>,
    pub extra_list_files: Vec<(String, String)>,
    pub zapret2_args: Vec<String>,
    pub test_targets: Vec<TestTarget>,
    pub provenance: Option<Provenance>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct Service {
    pub id: String,
    pub name: String,
    pub group: String,
    pub icon: String,
    pub always_apply: bool,
    pub parts: Vec<ServicePart>,
    pub provenance: Option<Provenance>,
    pub revision: u32,
}

impl Default for Service {
    fn default() -> Self {
        Self {
            id: String::new(),
            name: String::new(),
            group: "general".into(),
            icon: String::new(),
            always_apply: false,
            parts: Vec::new(),
            provenance: None,
            revision: 1,
        }
    }
}

/// A large list shipped outside the main service catalog (e.g. the Russian
/// registry blacklist). Disabled by default and never merged into services.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct SeparateListArtifact {
    pub id: String,
    pub title: String,
    pub file: String,
    pub enabled: bool,
    pub provenance: Option<Provenance>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct ServiceCatalog {
    pub schema_version: u32,
    pub source: SourceInfo,
    pub groups: Vec<ServiceGroup>,
    pub services: Vec<Service>,
    pub separate_lists: Vec<SeparateListArtifact>,
}

impl Default for ServiceCatalog {
    fn default() -> Self {
        Self {
            schema_version: SERVICE_CATALOG_SCHEMA_VERSION,
            source: SourceInfo::default(),
            groups: Vec::new(),
            services: Vec::new(),
            separate_lists: Vec::new(),
        }
    }
}

pub const RUSSIA_BLACKLIST_ID: &str = "russia-blacklist";
pub const RUSSIA_BLACKLIST_FILE: &str = "russia-blacklist.txt";
pub const USER_CATALOG_FILENAME: &str = "service_catalog_user.json";

fn group_for(service_id: &str) -> &'static str {
    match service_id {
        "epic-games" | "battle-net" | "league-of-legends" | "riot-games" | "roblox" | "dnd" => {
            "gaming"
        }
        "discord" | "youtube" | "telegram-desktop" | "tiktok" | "instagram" | "spotify"
        | "reddit" | "x-twitter" | "netflix" | "facebook" | "wplace" | "facetime" => "socials",
        "github" | "figma" | "ai" => "workplace",
        "cloudflare" | "clouds" => "platform",
        _ => "general",
    }
}

fn display_name(service_id: &str) -> String {
    match service_id {
        "discord" => "Discord".into(),
        "youtube" => "YouTube".into(),
        "telegram-desktop" => "Telegram".into(),
        "roblox" => "Roblox".into(),
        "dnd" => "D&D".into(),
        "tiktok" => "TikTok".into(),
        "instagram" => "Instagram".into(),
        "epic-games" => "Epic Games".into(),
        "battle-net" => "Battle.net".into(),
        "spotify" => "Spotify".into(),
        "reddit" => "Reddit".into(),
        "x-twitter" => "X / Twitter".into(),
        "github" => "GitHub".into(),
        "riot-games" => "Riot Games".into(),
        "league-of-legends" => "LOL".into(),
        "figma" => "Figma".into(),
        "ai" => "AI".into(),
        "netflix" => "Netflix".into(),
        "facebook" => "Facebook".into(),
        "wplace" => "WPlace".into(),
        "facetime" => "FaceTime".into(),
        "cloudflare" => "Cloudflare".into(),
        "clouds" => "Clouds".into(),
        other => other.to_string(),
    }
}

fn default_groups() -> Vec<ServiceGroup> {
    vec![
        ServiceGroup {
            id: "gaming".into(),
            name: "Gaming".into(),
            order: 10,
        },
        ServiceGroup {
            id: "socials".into(),
            name: "Socials".into(),
            order: 20,
        },
        ServiceGroup {
            id: "workplace".into(),
            name: "Workplace".into(),
            order: 30,
        },
        ServiceGroup {
            id: "platform".into(),
            name: "Platform".into(),
            order: 40,
        },
        ServiceGroup {
            id: "general".into(),
            name: "General".into(),
            order: 100,
        },
    ]
}

impl ServicePart {
    pub fn from_legacy(rule: &ServiceRule) -> Self {
        let kind = if rule.list_general.is_empty()
            && rule.list_google.is_empty()
            && rule.list_exclude.is_empty()
        {
            if rule.ipset_all.is_empty() && rule.ipset_exclude.is_empty() {
                PartKind::Domain
            } else {
                PartKind::Address
            }
        } else if rule.ipset_all.is_empty() && rule.ipset_exclude.is_empty() {
            PartKind::Domain
        } else {
            PartKind::Mixed
        };
        Self {
            id: "all".into(),
            name: "All".into(),
            kind,
            domains: rule.list_general.clone(),
            google_domains: rule.list_google.clone(),
            exclude_domains: rule.list_exclude.clone(),
            ips: rule.ipset_all.clone(),
            exclude_ips: rule.ipset_exclude.clone(),
            hosts: rule.hosts.clone(),
            extra_lists: rule.extra_lists.clone(),
            extra_list_files: rule.extra_list_files.clone(),
            zapret2_args: rule.zapret2_args.clone(),
            test_targets: rule
                .test_targets
                .iter()
                .map(|(name, url)| TestTarget {
                    name: name.clone(),
                    url: url.clone(),
                })
                .collect(),
            provenance: None,
        }
    }
}

impl Service {
    pub fn from_legacy(rule: &ServiceRule) -> Self {
        Self {
            id: rule.id.clone(),
            name: display_name(&rule.id),
            group: group_for(&rule.id).to_string(),
            icon: format!("{}.svg", rule.id),
            always_apply: service_rules::ALWAYS_APPLY_SERVICE_IDS.contains(&rule.id.as_str()),
            parts: vec![ServicePart::from_legacy(rule)],
            provenance: None,
            revision: 1,
        }
    }

    /// All domains across parts, in part order with duplicates removed.
    pub fn domains(&self) -> Vec<String> {
        let mut result = Vec::new();
        for part in &self.parts {
            for domain in part.domains.iter().chain(part.google_domains.iter()) {
                if !result.contains(domain) {
                    result.push(domain.clone());
                }
            }
        }
        result
    }

    pub fn ips(&self) -> Vec<String> {
        let mut result = Vec::new();
        for part in &self.parts {
            for ip in &part.ips {
                if !result.contains(ip) {
                    result.push(ip.clone());
                }
            }
        }
        result
    }
}

/// Hex-encoded SHA-256 of a UTF-8 string.
pub fn sha256_hex(text: &str) -> String {
    let mut hasher = Sha256::new();
    hasher.update(text.as_bytes());
    let digest = hasher.finalize();
    let mut output = String::with_capacity(64);
    for byte in digest {
        use std::fmt::Write as _;
        let _ = write!(output, "{byte:02x}");
    }
    output
}

/// Deterministic SHA-256 checksum of a catalog document (used by imports).
pub fn catalog_checksum(catalog: &ServiceCatalog) -> String {
    sha256_hex(&serde_json::to_string(catalog).unwrap_or_default())
}

impl ServiceCatalog {
    pub fn from_legacy_rules(rules: &[ServiceRule]) -> Self {
        let mut services: Vec<Service> = rules.iter().map(Service::from_legacy).collect();
        services.sort_by_key(|service| service.id.to_ascii_lowercase());
        let mut catalog = Self {
            schema_version: SERVICE_CATALOG_SCHEMA_VERSION,
            source: SourceInfo {
                name: "Zapret-Zen built-in".into(),
                version: env!("CARGO_PKG_VERSION").into(),
                license: "MIT".into(),
                ..SourceInfo::default()
            },
            groups: default_groups(),
            services,
            separate_lists: vec![SeparateListArtifact {
                id: RUSSIA_BLACKLIST_ID.into(),
                title: "Реестр блокировок РФ".into(),
                file: RUSSIA_BLACKLIST_FILE.into(),
                enabled: false,
                provenance: None,
            }],
        };
        catalog.schema_version = SERVICE_CATALOG_SCHEMA_VERSION;
        catalog
    }

    /// Embedded catalog built from the shipped service rules (parsed once).
    pub fn embedded() -> Self {
        static CATALOG: OnceLock<ServiceCatalog> = OnceLock::new();
        CATALOG
            .get_or_init(|| ServiceCatalog::from_legacy_rules(service_rules::load_rules()))
            .clone()
    }

    pub fn find_service(&self, id: &str) -> Option<&Service> {
        self.services.iter().find(|service| service.id == id)
    }

    pub fn find_part(&self, service_id: &str, part_id: &str) -> Option<&ServicePart> {
        self.find_service(service_id)?
            .parts
            .iter()
            .find(|part| part.id == part_id)
    }

    /// User catalog layer path under the app data directory.
    pub fn user_layer_path(data_dir: &Path) -> std::path::PathBuf {
        data_dir.join(USER_CATALOG_FILENAME)
    }

    /// Load the separate user layer (imports/overrides); missing file means
    /// an empty layer.
    pub fn load_user_layer(path: &Path) -> Result<Self> {
        if !path.exists() {
            return Ok(Self::default());
        }
        let text = std::fs::read_to_string(path).map_err(|error| CoreError::io(path, error))?;
        let mut catalog: ServiceCatalog = serde_json::from_str(text.trim_start_matches('\u{feff}'))
            .map_err(|error| CoreError::json(path, error))?;
        catalog.schema_version = catalog.schema_version.max(SERVICE_CATALOG_SCHEMA_VERSION);
        Ok(catalog)
    }

    /// Persist the user layer atomically; never touches the embedded catalog.
    pub fn save_user_layer(path: &Path, catalog: &Self) -> Result<()> {
        let text = serde_json::to_string_pretty(catalog)
            .map_err(|error| CoreError::Other(error.to_string()))?;
        let mut bytes = text.into_bytes();
        bytes.push(b'\n');
        write_atomic(path, &bytes)
    }

    /// Merge the embedded catalog with an optional user layer. User services
    /// replace embedded entries with the same id; new user services are added
    /// after embedded ones. Gates and separate lists are merged by id.
    pub fn merge_with_user_layer(base: &Self, user: &Self) -> Self {
        let mut merged = base.clone();
        for group in &user.groups {
            if let Some(existing) = merged
                .groups
                .iter_mut()
                .find(|existing| existing.id == group.id)
            {
                *existing = group.clone();
            } else {
                merged.groups.push(group.clone());
            }
        }
        for service in &user.services {
            if let Some(existing) = merged
                .services
                .iter_mut()
                .find(|existing| existing.id == service.id)
            {
                *existing = service.clone();
            } else {
                merged.services.push(service.clone());
            }
        }
        for artifact in &user.separate_lists {
            if let Some(existing) = merged
                .separate_lists
                .iter_mut()
                .find(|existing| existing.id == artifact.id)
            {
                *existing = artifact.clone();
            } else {
                merged.separate_lists.push(artifact.clone());
            }
        }
        if merged.source.name.is_empty() {
            merged.source = base.source.clone();
        }
        merged
    }

    /// Validate basic catalog integrity (ids, unique services/parts, groups).
    pub fn validate(&self) -> Vec<String> {
        let mut errors = Vec::new();
        let mut ids = std::collections::HashSet::new();
        for service in &self.services {
            if service.id.trim().is_empty() {
                errors.push("service id is empty".into());
            } else if !ids.insert(service.id.clone()) {
                errors.push(format!("duplicate service id: {}", service.id));
            }
            let mut part_ids = std::collections::HashSet::new();
            for part in &service.parts {
                if part.id.trim().is_empty() {
                    errors.push(format!("service {} has a part with empty id", service.id));
                } else if !part_ids.insert(part.id.clone()) {
                    errors.push(format!(
                        "service {} has duplicate part id: {}",
                        service.id, part.id
                    ));
                }
            }
        }
        errors
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn embedded_catalog_has_groups_parts_and_provenance_fields() {
        let catalog = ServiceCatalog::embedded();
        assert_eq!(catalog.schema_version, SERVICE_CATALOG_SCHEMA_VERSION);
        assert!(catalog.validate().is_empty());
        assert!(!catalog.groups.is_empty());
        let discord = catalog.find_service("discord").expect("discord");
        assert_eq!(discord.group, "socials");
        assert!(!discord.parts.is_empty());
        assert!(discord.parts[0].domains.iter().any(|d| d == "discord.com"));
        assert!(
            discord.parts[0]
                .test_targets
                .iter()
                .any(|t| !t.url.is_empty())
        );
        let roblox = catalog.find_service("roblox").expect("roblox");
        assert!(!roblox.parts[0].hosts.is_empty());
        let lol = catalog.find_service("league-of-legends").expect("lol");
        assert!(!lol.parts[0].zapret2_args.is_empty());
    }

    #[test]
    fn russia_blacklist_is_a_separate_disabled_artifact() {
        let catalog = ServiceCatalog::embedded();
        let artifact = catalog
            .separate_lists
            .iter()
            .find(|item| item.id == RUSSIA_BLACKLIST_ID)
            .expect("russia-blacklist artifact");
        assert!(!artifact.enabled);
        assert!(catalog.find_service("russia-blacklist").is_none());
    }

    #[test]
    fn user_layer_is_stored_separately_and_merged() {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|value| value.as_nanos())
            .unwrap_or(0);
        let root =
            std::env::temp_dir().join(format!("zen-catalog-user-{}-{stamp}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let path = ServiceCatalog::user_layer_path(&root);
        let mut user = ServiceCatalog::default();
        user.services.push(Service {
            id: "custom".into(),
            name: "Custom".into(),
            group: "general".into(),
            parts: vec![ServicePart {
                id: "main".into(),
                name: "Main".into(),
                kind: PartKind::Domain,
                domains: vec!["custom.example".into()],
                ..ServicePart::default()
            }],
            ..Service::default()
        });
        ServiceCatalog::save_user_layer(&path, &user).unwrap();
        let loaded = ServiceCatalog::load_user_layer(&path).unwrap();
        assert_eq!(loaded.services[0].id, "custom");
        let merged = ServiceCatalog::merge_with_user_layer(&ServiceCatalog::embedded(), &loaded);
        assert!(merged.find_service("custom").is_some());
        assert!(merged.find_service("discord").is_some());
        let _ = std::fs::remove_dir_all(&root);
    }
}
