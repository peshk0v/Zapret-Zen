//! Golden test for the Rust runtime builder.
//!
//! The fixture is a synthetic install tree: a base runtime, two enabled mod
//! bundles, one disabled bundle, conflicting list values, mod `hosts` files and
//! a log of user overrides. `golden/` was produced by the Python reference
//! (`scripts/generate_runtime_golden.py`); this test requires the Rust builder
//! to produce exactly the same file set and bytes.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

use serde_json::Value;
use zen_core::paths::AppPaths;
use zen_core::runtime::{PrepareSelection, prepare_runtime};

/// Per-process counter so parallel tests never share a temp root.
///
/// `SystemTime::now().as_nanos()` is not unique on hosts with a coarse clock
/// (macOS CI): two tests can take the same timestamp and clobber each other's
/// `merged_runtime/zapret`, which looks like a partial visible runtime.
static TEMP_COUNTER: AtomicU64 = AtomicU64::new(0);

fn fixture_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("fixtures")
        .join("runtime")
}

fn unique_temp_root() -> PathBuf {
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|value| value.as_nanos())
        .unwrap_or(0);
    let id = TEMP_COUNTER.fetch_add(1, Ordering::Relaxed);
    std::env::temp_dir().join(format!("zen-runtime-{}-{stamp}-{id}", std::process::id()))
}

fn copy_dir(source: &Path, target: &Path) {
    std::fs::create_dir_all(target).expect("create target dir");
    for entry in std::fs::read_dir(source).expect("read fixture dir") {
        let entry = entry.expect("fixture entry");
        let name = entry.file_name();
        let source_path = entry.path();
        let target_path = target.join(&name);
        if source_path.is_dir() {
            copy_dir(&source_path, &target_path);
        } else {
            std::fs::copy(&source_path, &target_path).expect("copy fixture file");
        }
    }
}

const REQUIRED_FIXTURE_FILES: &[&str] = &[
    "data/installed_mods.json",
    "data/settings.json",
    "cache/mods_index.json",
    "mods/bundle-one/general.bat",
    "mods/bundle-two/general2.bat",
];

fn assert_fixtures_present() {
    let root = fixture_root();
    let missing: Vec<String> = REQUIRED_FIXTURE_FILES
        .iter()
        .map(|relative| root.join(relative))
        .filter(|path| !path.is_file())
        .map(|path| path.display().to_string())
        .collect();
    assert!(
        missing.is_empty(),
        "runtime fixture files are missing (are data/, mods/, cache/ ignored by git?): {}",
        missing.join(", ")
    );
}

fn stage_fixture(root: &Path) {
    assert_fixtures_present();
    let source = fixture_root();
    std::fs::create_dir_all(root).expect("create temp root");
    for entry in std::fs::read_dir(&source).expect("read fixture root") {
        let entry = entry.expect("fixture entry");
        let name = entry.file_name();
        if name == "golden" {
            continue;
        }
        let source_path = entry.path();
        let target_path = root.join(&name);
        if source_path.is_dir() {
            copy_dir(&source_path, &target_path);
        } else {
            std::fs::copy(&source_path, &target_path).expect("copy fixture file");
        }
    }

    let installed_path = root.join("data").join("installed_mods.json");
    let mut installed: Value = {
        let text = std::fs::read_to_string(&installed_path).unwrap_or_else(|error| {
            panic!(
                "missing fixture {} ({error}); regenerate with \
                 `scripts/generate_runtime_golden.py` and commit data/ mods/ cache/",
                installed_path.display()
            )
        });
        serde_json::from_str(&text).expect("installed mods JSON")
    };
    if let Some(items) = installed.as_array_mut() {
        for item in items {
            let Some(relative) = item.get("path").and_then(Value::as_str) else {
                continue;
            };
            let absolute = root.join(relative);
            item["path"] = Value::String(absolute.to_string_lossy().into_owned());
        }
    }
    std::fs::write(
        &installed_path,
        serde_json::to_string_pretty(&installed).expect("serialize installed mods"),
    )
    .expect("write installed mods");
}

fn collect_files(root: &Path) -> Vec<String> {
    fn walk(root: &Path, current: &Path, files: &mut Vec<String>) {
        for entry in std::fs::read_dir(current).expect("read dir") {
            let entry = entry.expect("dir entry");
            let path = entry.path();
            if path.is_dir() {
                walk(root, &path, files);
            } else if path.is_file() {
                let relative = path.strip_prefix(root).expect("relative path");
                files.push(relative.to_string_lossy().replace('\\', "/"));
            }
        }
    }
    let mut files = Vec::new();
    walk(root, root, &mut files);
    files.sort();
    files
}

fn selection(root: &Path) -> PrepareSelection {
    PrepareSelection {
        bundle_root: root.join("mods").join("bundle-one"),
        bundle_id: "bundle-one".into(),
        script_name: "selected/selected-general.bat".into(),
        service_ids: vec![
            "roblox".into(),
            "league-of-legends".into(),
            "youtube".into(),
        ],
    }
}

#[test]
fn rust_runtime_matches_the_python_golden_snapshot() {
    let root = unique_temp_root();
    let _ = std::fs::remove_dir_all(&root);
    stage_fixture(&root);
    let paths = AppPaths::portable(&root);

    let plan = prepare_runtime(&paths, &selection(&root)).expect("prepare runtime");
    assert_eq!(
        plan.active_root,
        root.join("merged_runtime").join("_active_0")
    );
    assert!(
        plan.active_root
            .join("bin")
            .join("user")
            .join("winws2")
            .is_dir(),
        "presets with --writable=user/winws2 need the writable directory"
    );
    assert!(plan.selected_script_copied);
    assert_eq!(plan.merged_root, root.join("merged_runtime").join("zapret"));

    let golden = fixture_root().join("golden");
    let expected_files = collect_files(&golden);
    let actual_files = collect_files(&plan.active_root);
    assert_eq!(actual_files, expected_files, "file set differs from golden");
    assert_eq!(plan.files, expected_files, "plan file list differs");

    for relative in &expected_files {
        let expected = std::fs::read(golden.join(relative)).expect("golden file");
        let actual = std::fs::read(plan.active_root.join(relative)).expect("actual file");
        assert_eq!(
            actual, expected,
            "content differs from golden for {relative}"
        );
    }

    assert_eq!(
        collect_files(&plan.merged_root),
        expected_files,
        "visible runtime differs from the active one"
    );

    let disabled = root
        .join("mods")
        .join("bundle-disabled")
        .join("general-disabled.bat");
    assert!(disabled.exists(), "fixture sanity");
    assert!(!plan.files.iter().any(|file| file.contains("disabled")));

    assert_eq!(
        plan.hosts_entries,
        vec![
            "1.2.3.4 bundle-one.example",
            "2.3.4.5 bundle-two.example",
            "23.47.124.101 tr.rbxcdn.com",
            "23.47.124.78 tr.rbxcdn.com",
        ]
    );
    assert_eq!(
        plan.service_ids,
        vec![
            "cloudflare",
            "clouds",
            "roblox",
            "league-of-legends",
            "youtube"
        ]
    );
    assert!(
        plan.bundles
            .iter()
            .any(|bundle| bundle.id == "bundle-two" && bundle.title == "Bundle Two From Index")
    );

    // The next build preserves `_active_0`, cleans stale `_active_*` dirs and
    // materializes the new tree in `_active_1`.
    let stale = paths.merged_runtime_dir.join("_active_7");
    std::fs::create_dir_all(&stale).expect("stale dir");
    std::fs::write(stale.join("stale.txt"), "stale").expect("stale file");

    let second = prepare_runtime(&paths, &selection(&root)).expect("second prepare");
    assert_eq!(
        second.active_root,
        root.join("merged_runtime").join("_active_1")
    );
    assert!(paths.merged_runtime_dir.join("_active_0").exists());
    assert!(!stale.exists(), "stale active runtime was not cleaned up");
    assert_eq!(collect_files(&second.active_root), expected_files);

    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn conflicting_values_end_up_only_in_the_winning_list() {
    let root = unique_temp_root();
    let _ = std::fs::remove_dir_all(&root);
    stage_fixture(&root);
    let paths = AppPaths::portable(&root);

    let plan = prepare_runtime(&paths, &selection(&root)).expect("prepare runtime");
    let general = std::fs::read_to_string(plan.active_root.join("lists").join("list-general.txt"))
        .expect("general list");
    let exclude = std::fs::read_to_string(plan.active_root.join("lists").join("list-exclude.txt"))
        .expect("exclude list");

    assert!(general.lines().any(|line| line == "shared.com"));
    assert!(!exclude.lines().any(|line| line == "shared.com"));
    assert!(!general.lines().any(|line| line == "base-one.com"));
    assert!(general.lines().any(|line| line == "base-excluded.com"));
    assert!(exclude.lines().any(|line| line == "base-excluded.com"));
    assert!(general.lines().any(|line| line == "user-added.com"));
    assert!(!general.lines().any(|line| line == "disabled.com"));

    let _ = std::fs::remove_dir_all(&root);
}
