//! Staged service-catalog updates: manifest, checksum, signature verification
//! seam, validation and rollback.
//!
//! No network code lives here. A future updater downloads a manifest and a
//! catalog document, then calls [`CatalogUpdateStore::apply`]. The signature
//! verifier is injected (fail-closed by default), SHA-256 is always checked
//! against the raw payload, and a previous update is kept as a backup so a
//! bad release can be rolled back atomically.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::error::{CoreError, Result};
use crate::routing::catalog::ServiceCatalog;
use crate::settings::write_atomic;

pub const CATALOG_UPDATE_SCHEMA_VERSION: u32 = 1;
pub const CATALOG_UPDATE_FILENAME: &str = "service_catalog_update.json";
pub const CATALOG_UPDATE_BACKUP_FILENAME: &str = "service_catalog_update.json.bak";
pub const SIGNATURE_ALGORITHM: &str = "ed25519";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct CatalogUpdateManifest {
    pub schema_version: u32,
    pub catalog_version: String,
    pub commit: String,
    pub url: String,
    pub sha256: String,
    pub signature: String,
    pub signature_algorithm: String,
    pub published_at: String,
    pub notes: String,
}

impl Default for CatalogUpdateManifest {
    fn default() -> Self {
        Self {
            schema_version: CATALOG_UPDATE_SCHEMA_VERSION,
            catalog_version: String::new(),
            commit: String::new(),
            url: String::new(),
            sha256: String::new(),
            signature: String::new(),
            signature_algorithm: SIGNATURE_ALGORITHM.into(),
            published_at: String::new(),
            notes: String::new(),
        }
    }
}

/// Signature verification remains pluggable so the future updater can provide
/// its embedded public key without adding crypto dependencies to the core now.
pub trait SignatureVerifier: Send + Sync {
    fn verify(&self, manifest: &CatalogUpdateManifest, payload: &[u8]) -> Result<()>;
}

/// Fail-closed default: rejects every update until a verifier is configured.
#[derive(Debug, Default, Clone, Copy)]
pub struct RejectAllVerifier;

impl SignatureVerifier for RejectAllVerifier {
    fn verify(&self, _manifest: &CatalogUpdateManifest, _payload: &[u8]) -> Result<()> {
        Err(CoreError::InvalidInput(
            "catalog update signature verification is not configured".into(),
        ))
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CatalogUpdateReceipt {
    pub previous_checksum: Option<String>,
    pub current_checksum: String,
    pub catalog_version: String,
    pub commit: String,
    pub backup_present: bool,
}

fn sha256_bytes(payload: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(payload);
    let digest = hasher.finalize();
    let mut output = String::with_capacity(64);
    for byte in digest {
        use std::fmt::Write as _;
        let _ = write!(output, "{byte:02x}");
    }
    output
}

fn validate_manifest(manifest: &CatalogUpdateManifest) -> Result<()> {
    if manifest.schema_version != CATALOG_UPDATE_SCHEMA_VERSION {
        return Err(CoreError::InvalidInput(format!(
            "unsupported catalog update manifest schema: {}",
            manifest.schema_version
        )));
    }
    if manifest.catalog_version.trim().is_empty() {
        return Err(CoreError::InvalidInput(
            "catalog update manifest has no catalog_version".into(),
        ));
    }
    if manifest.commit.trim().is_empty() {
        return Err(CoreError::InvalidInput(
            "catalog update manifest has no commit".into(),
        ));
    }
    if !manifest.url.starts_with("https://")
        || manifest.url.len() <= "https://".len()
        || manifest.url.chars().any(char::is_whitespace)
    {
        return Err(CoreError::InvalidInput(
            "catalog update manifest url must be https".into(),
        ));
    }
    if manifest.signature_algorithm != SIGNATURE_ALGORITHM {
        return Err(CoreError::InvalidInput(format!(
            "unsupported catalog update signature algorithm: {}",
            manifest.signature_algorithm
        )));
    }
    if manifest.signature.trim().is_empty() {
        return Err(CoreError::InvalidInput(
            "catalog update manifest has no signature".into(),
        ));
    }
    if manifest.sha256.len() != 64 || !manifest.sha256.chars().all(|ch| ch.is_ascii_hexdigit()) {
        return Err(CoreError::InvalidInput(
            "catalog update manifest has an invalid sha256".into(),
        ));
    }
    Ok(())
}

/// Verify a manifest and payload, then parse and validate the catalog.
pub fn verify_catalog_update(
    manifest: &CatalogUpdateManifest,
    payload: &[u8],
    verifier: &dyn SignatureVerifier,
) -> Result<ServiceCatalog> {
    validate_manifest(manifest)?;
    verifier.verify(manifest, payload)?;
    let actual = sha256_bytes(payload);
    if !actual.eq_ignore_ascii_case(&manifest.sha256) {
        return Err(CoreError::InvalidInput(format!(
            "catalog update sha256 mismatch: expected {}, got {actual}",
            manifest.sha256
        )));
    }
    let catalog: ServiceCatalog = serde_json::from_slice(payload).map_err(|error| {
        CoreError::InvalidInput(format!("invalid catalog update JSON: {error}"))
    })?;
    let errors = catalog.validate();
    if !errors.is_empty() {
        return Err(CoreError::InvalidInput(format!(
            "catalog update failed validation: {}",
            errors.join("; ")
        )));
    }
    Ok(catalog)
}

/// File-backed staged update with atomic writes and a single rollback slot.
#[derive(Debug, Clone)]
pub struct CatalogUpdateStore {
    path: PathBuf,
    backup_path: PathBuf,
}

impl CatalogUpdateStore {
    pub fn new(data_dir: impl AsRef<Path>) -> Self {
        let data_dir = data_dir.as_ref();
        Self {
            path: data_dir.join(CATALOG_UPDATE_FILENAME),
            backup_path: data_dir.join(CATALOG_UPDATE_BACKUP_FILENAME),
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn backup_path(&self) -> &Path {
        &self.backup_path
    }

    pub fn current_bytes(&self) -> Result<Option<Vec<u8>>> {
        if !self.path.exists() {
            return Ok(None);
        }
        std::fs::read(&self.path)
            .map(Some)
            .map_err(|error| CoreError::io(&self.path, error))
    }

    pub fn current(&self) -> Result<Option<ServiceCatalog>> {
        let Some(bytes) = self.current_bytes()? else {
            return Ok(None);
        };
        let catalog: ServiceCatalog =
            serde_json::from_slice(&bytes).map_err(|error| CoreError::json(&self.path, error))?;
        Ok(Some(catalog))
    }

    /// Verify and stage a new catalog update, preserving the previous one for
    /// rollback. On any error the current update and backup stay untouched.
    pub fn apply(
        &self,
        manifest: &CatalogUpdateManifest,
        payload: &[u8],
        verifier: &dyn SignatureVerifier,
    ) -> Result<CatalogUpdateReceipt> {
        let catalog = verify_catalog_update(manifest, payload, verifier)?;
        let previous_bytes = self.current_bytes()?;
        let previous_checksum = previous_bytes.as_ref().map(|bytes| sha256_bytes(bytes));
        if let Some(parent) = self.path.parent() {
            std::fs::create_dir_all(parent).map_err(|error| CoreError::io(parent, error))?;
        }
        if let Some(bytes) = &previous_bytes {
            write_atomic(&self.backup_path, bytes)?;
        } else if self.backup_path.exists() {
            let _ = std::fs::remove_file(&self.backup_path);
        }
        write_atomic(&self.path, payload)?;
        Ok(CatalogUpdateReceipt {
            previous_checksum,
            current_checksum: sha256_bytes(payload),
            catalog_version: catalog.source.version.clone(),
            commit: catalog.source.commit.clone(),
            backup_present: previous_bytes.is_some(),
        })
    }

    /// Restore the previous update from the backup slot.
    pub fn rollback(&self) -> Result<CatalogUpdateReceipt> {
        if !self.backup_path.exists() {
            return Err(CoreError::NotFound(
                "no catalog update backup to roll back to".into(),
            ));
        }
        let bytes = std::fs::read(&self.backup_path)
            .map_err(|error| CoreError::io(&self.backup_path, error))?;
        let catalog: ServiceCatalog = serde_json::from_slice(&bytes)
            .map_err(|error| CoreError::json(&self.backup_path, error))?;
        let errors = catalog.validate();
        if !errors.is_empty() {
            return Err(CoreError::InvalidInput(format!(
                "catalog update backup failed validation: {}",
                errors.join("; ")
            )));
        }
        let previous_bytes = self.current_bytes()?;
        let previous_checksum = previous_bytes.map(|bytes| sha256_bytes(&bytes));
        if let Some(parent) = self.path.parent() {
            std::fs::create_dir_all(parent).map_err(|error| CoreError::io(parent, error))?;
        }
        write_atomic(&self.path, &bytes)?;
        std::fs::remove_file(&self.backup_path)
            .map_err(|error| CoreError::io(&self.backup_path, error))?;
        Ok(CatalogUpdateReceipt {
            previous_checksum,
            current_checksum: sha256_bytes(&bytes),
            catalog_version: catalog.source.version.clone(),
            commit: catalog.source.commit.clone(),
            backup_present: false,
        })
    }

    /// The active update catalog, falling back to the embedded catalog when
    /// no valid update is staged.
    pub fn active_catalog(&self, embedded: &ServiceCatalog) -> ServiceCatalog {
        match self.current() {
            Ok(Some(catalog)) if catalog.validate().is_empty() => catalog,
            _ => embedded.clone(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::routing::catalog::{Service, ServicePart, SourceInfo};

    struct FakeVerifier;

    impl SignatureVerifier for FakeVerifier {
        fn verify(&self, manifest: &CatalogUpdateManifest, payload: &[u8]) -> Result<()> {
            if manifest.signature != "valid-signature" {
                return Err(CoreError::InvalidInput("bad signature".into()));
            }
            if payload.is_empty() {
                return Err(CoreError::InvalidInput("empty payload".into()));
            }
            Ok(())
        }
    }

    fn catalog(version: &str, domains: &[&str]) -> ServiceCatalog {
        ServiceCatalog {
            source: SourceInfo {
                name: "test".into(),
                url: "https://example.test/catalog".into(),
                version: version.into(),
                commit: "abc123".into(),
                license: "MIT".into(),
                ..SourceInfo::default()
            },
            services: vec![Service {
                id: "custom".into(),
                name: "Custom".into(),
                group: "general".into(),
                parts: vec![ServicePart {
                    id: "main".into(),
                    name: "Main".into(),
                    domains: domains.iter().map(|value| value.to_string()).collect(),
                    ..ServicePart::default()
                }],
                ..Service::default()
            }],
            ..ServiceCatalog::default()
        }
    }

    fn payload_block(catalog: &ServiceCatalog) -> Vec<u8> {
        let mut bytes = serde_json::to_vec_pretty(catalog).unwrap();
        bytes.push(b'\n');
        bytes
    }

    fn manifest_for(
        catalog: &ServiceCatalog,
        payload: &[u8],
        version: &str,
    ) -> CatalogUpdateManifest {
        CatalogUpdateManifest {
            catalog_version: version.into(),
            commit: catalog.source.commit.clone(),
            url: "https://example.test/catalog.json".into(),
            sha256: sha256_bytes(payload),
            signature: "valid-signature".into(),
            signature_algorithm: SIGNATURE_ALGORITHM.into(),
            ..CatalogUpdateManifest::default()
        }
    }

    fn temp_store(tag: &str) -> (CatalogUpdateStore, PathBuf) {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|value| value.as_nanos())
            .unwrap_or(0);
        let root = std::env::temp_dir().join(format!(
            "zen-catalog-update-{tag}-{}-{stamp}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        (CatalogUpdateStore::new(&root), root)
    }

    #[test]
    fn apply_verifies_and_rollback_restores_previous_update() {
        let (store, _root) = temp_store("rollback");
        let first = catalog("1.0.0", &["one.example"]);
        let first_payload = payload_block(&first);
        let first_manifest = manifest_for(&first, &first_payload, "1.0.0");
        let receipt = store
            .apply(&first_manifest, &first_payload, &FakeVerifier)
            .expect("first apply");
        assert!(!receipt.backup_present);
        assert_eq!(receipt.catalog_version, "1.0.0");
        assert_eq!(
            store.current().unwrap().unwrap().services[0].parts[0].domains,
            vec!["one.example"]
        );

        let second = catalog("2.0.0", &["two.example"]);
        let second_payload = payload_block(&second);
        let second_manifest = manifest_for(&second, &second_payload, "2.0.0");
        let receipt = store
            .apply(&second_manifest, &second_payload, &FakeVerifier)
            .expect("second apply");
        assert!(receipt.backup_present);
        assert_eq!(
            store.current().unwrap().unwrap().services[0].parts[0].domains,
            vec!["two.example"]
        );

        let rolled = store.rollback().expect("rollback");
        assert_eq!(rolled.catalog_version, "1.0.0");
        assert_eq!(
            store.current().unwrap().unwrap().services[0].parts[0].domains,
            vec!["one.example"]
        );
        assert!(store.rollback().is_err());
    }

    #[test]
    fn bad_signature_checksum_catalog_or_manifest_leave_current_untouched() {
        let (store, _root) = temp_store("reject");
        let baseline = catalog("1.0.0", &["one.example"]);
        let baseline_payload = payload_block(&baseline);
        store
            .apply(
                &manifest_for(&baseline, &baseline_payload, "1.0.0"),
                &baseline_payload,
                &FakeVerifier,
            )
            .unwrap();

        let candidate = catalog("2.0.0", &["two.example"]);
        let candidate_payload = payload_block(&candidate);

        let mut bad_signature = manifest_for(&candidate, &candidate_payload, "2.0.0");
        bad_signature.signature = "bad".into();
        assert!(
            store
                .apply(&bad_signature, &candidate_payload, &FakeVerifier)
                .is_err()
        );

        let mut bad_sha = manifest_for(&candidate, &candidate_payload, "2.0.0");
        bad_sha.sha256 = "0".repeat(64);
        assert!(
            store
                .apply(&bad_sha, &candidate_payload, &FakeVerifier)
                .is_err()
        );

        let mut bad_url = manifest_for(&candidate, &candidate_payload, "2.0.0");
        bad_url.url = "http://example.test/catalog.json".into();
        assert!(
            store
                .apply(&bad_url, &candidate_payload, &FakeVerifier)
                .is_err()
        );

        let mut bad_schema = manifest_for(&candidate, &candidate_payload, "2.0.0");
        bad_schema.schema_version = 99;
        assert!(
            store
                .apply(&bad_schema, &candidate_payload, &FakeVerifier)
                .is_err()
        );

        let mut invalid_catalog = catalog("2.0.0", &["bad domain!"]);
        invalid_catalog
            .services
            .push(invalid_catalog.services[0].clone());
        let invalid_payload = payload_block(&invalid_catalog);
        let invalid_manifest = manifest_for(&invalid_catalog, &invalid_payload, "2.0.0");
        assert!(
            store
                .apply(&invalid_manifest, &invalid_payload, &FakeVerifier)
                .is_err()
        );

        // Fail-closed default verifier also rejects a valid-looking update.
        let default_manifest = manifest_for(&candidate, &candidate_payload, "2.0.0");
        assert!(
            store
                .apply(&default_manifest, &candidate_payload, &RejectAllVerifier)
                .is_err()
        );

        assert_eq!(
            store.current().unwrap().unwrap().services[0].parts[0].domains,
            vec!["one.example"]
        );
    }

    #[test]
    fn active_catalog_falls_back_to_embedded_when_update_is_corrupt() {
        let (store, _root) = temp_store("fallback");
        let embedded = catalog("embedded", &["embedded.example"]);
        assert_eq!(
            store.active_catalog(&embedded).services[0].parts[0].domains,
            vec!["embedded.example"]
        );
        std::fs::write(store.path(), b"{not json").unwrap();
        assert_eq!(
            store.active_catalog(&embedded).services[0].parts[0].domains,
            vec!["embedded.example"]
        );
    }
}
