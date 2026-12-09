//! The repository `update_mirrors.json` must stay parseable and must match the
//! built-in fallback list, so a broken mirror file never changes the shipped
//! defaults.

use std::path::PathBuf;

use zen_core::mirrors::{self, MirrorKind};

fn repo_registry() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../update_mirrors.json")
}

#[test]
fn repository_registry_parses_and_matches_defaults() {
    let path = repo_registry();
    let bytes = std::fs::read(&path).unwrap_or_else(|error| {
        panic!("cannot read {}: {error}", path.display());
    });
    let parsed = mirrors::parse(&bytes).expect("repository update_mirrors.json must parse");
    assert!(
        parsed.warnings.is_empty(),
        "unexpected warnings: {:?}",
        parsed.warnings
    );
    assert_eq!(parsed.config.schema, mirrors::SCHEMA_VERSION);
    assert_eq!(parsed.config.mirrors, mirrors::default_mirrors());
    let kinds: Vec<MirrorKind> = parsed
        .config
        .mirrors
        .iter()
        .map(|mirror| mirror.kind)
        .collect();
    assert_eq!(
        kinds,
        vec![
            MirrorKind::GitHub,
            MirrorKind::SourceForge,
            MirrorKind::Codeberg
        ]
    );
}
