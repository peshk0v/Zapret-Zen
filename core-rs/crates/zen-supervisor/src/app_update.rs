//! Application self-update orchestration.
//!
//! This module owns the pieces that are not pure domain logic:
//!
//! * the background refresh of the dynamic mirror registry
//!   (`update_mirrors.json`), and
//! * the cache fallback used when the registry is unreachable or invalid.
//!
//! The registry only selects *where* releases are fetched from. SHA-256
//! verification is always driven by the release metadata/`SHA256SUMS.txt`, so a
//! mirror entry can never disable it. A failed refresh is silent: the app keeps
//! running on the cache, then on the built-in list.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};
use zen_core::install::{InstallMethod, TargetArch};
use zen_core::mirrors::{self, MirrorCache, MirrorKind, RefreshStatus};
use zen_core::paths::AppPaths;
use zen_core::updates::{self, ReleaseEntry};
use zen_platform::http::HttpClient;

/// Short timeouts so a blocked registry host cannot linger in the background.
pub const MIRROR_CONNECT_TIMEOUT_SECS: u64 = 6;
pub const MIRROR_REQUEST_TIMEOUT_SECS: u64 = 12;
/// Diagnostic log of registry refreshes (never user-facing).
pub const MIRROR_LOG_FILE: &str = "update_mirrors.log";

/// `cache/update_mirrors_cache.json`.
pub fn mirror_cache_path(paths: &AppPaths) -> PathBuf {
    paths.cache_dir.join(mirrors::CACHE_FILE)
}

/// Load the accepted registry; a missing or corrupt cache is `None`.
pub fn load_mirror_cache(paths: &AppPaths) -> Option<MirrorCache> {
    let text = std::fs::read_to_string(mirror_cache_path(paths)).ok()?;
    let value: Value = serde_json::from_str(text.trim_start_matches('\u{feff}')).ok()?;
    MirrorCache::from_json(&value)
}

/// Persist the accepted registry atomically (`write` + `rename`).
pub fn write_mirror_cache(paths: &AppPaths, cache: &MirrorCache) -> std::io::Result<()> {
    let path = mirror_cache_path(paths);
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let mut bytes = serde_json::to_vec_pretty(&cache.to_json())
        .map_err(|error| std::io::Error::other(error.to_string()))?;
    bytes.push(b'\n');
    atomic_write(&path, &bytes)
}

/// `cache/installed_build_stamp.json` (`_INSTALL_BUILD_STAMP_FILE`).
pub const BUILD_STAMP_FILE: &str = "installed_build_stamp.json";
/// Timeouts and size caps for the release metadata requests.
const META_CONNECT_TIMEOUT_SECS: u64 = 6;
const META_REQUEST_TIMEOUT_SECS: u64 = 12;
const MAX_JSON_BYTES: usize = 8 * 1024 * 1024;
const MAX_HTML_BYTES: usize = 4 * 1024 * 1024;
const MAX_ATOM_BYTES: usize = 2 * 1024 * 1024;

/// Inputs for one application update check.
#[derive(Debug, Clone, Copy)]
pub struct CheckRequest<'a> {
    pub current_version: &'a str,
    pub update_branch: &'a str,
    pub force: bool,
    pub method: InstallMethod,
    pub arch: TargetArch,
}

/// Current time as epoch seconds.
pub fn now_epoch() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs() as i64)
        .unwrap_or(0)
}

/// Time the running build was installed (`_installed_build_timestamp`).
pub fn installed_build_timestamp(paths: &AppPaths) -> Option<i64> {
    let stamp = paths.cache_dir.join(BUILD_STAMP_FILE);
    if let Ok(text) = std::fs::read_to_string(stamp) {
        if let Ok(value) = serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')) {
            let installed_at = value
                .get("installed_at")
                .map(zen_core::jsonio::python_str)
                .unwrap_or_default();
            if let Some(parsed) = updates::parse_github_datetime(&installed_at) {
                return Some(parsed);
            }
        }
    }
    let executable = std::env::current_exe().ok()?;
    let modified = std::fs::metadata(executable).ok()?.modified().ok()?;
    modified
        .duration_since(UNIX_EPOCH)
        .ok()
        .map(|duration| duration.as_secs() as i64)
}

fn read_check_cache(paths: &AppPaths) -> Option<Value> {
    let text = std::fs::read_to_string(updates::cache_path(paths)).ok()?;
    serde_json::from_str(text.trim_start_matches('\u{feff}')).ok()
}

fn write_check_cache(paths: &AppPaths, payload: &Value) -> std::io::Result<()> {
    let path = updates::cache_path(paths);
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let mut bytes = serde_json::to_vec_pretty(payload)
        .map_err(|error| std::io::Error::other(error.to_string()))?;
    bytes.push(b'\n');
    atomic_write(&path, &bytes)
}

/// Remember a check result in `app_update_check.json` when the status is
/// terminal (`available`/`up-to-date`).
fn finish(paths: &AppPaths, result: Value, branch: &str, now: i64) -> Value {
    if let Some(payload) = updates::cache_payload(&result, branch, now) {
        let _ = write_check_cache(paths, &payload);
    }
    result
}

/// Check GitHub/SourceForge/Codeberg (and the Atom fallback) for a newer app.
///
/// The cache is consulted first unless `force`; on total failure a stale cache
/// result is returned, otherwise a normal `status=error` object. This never
/// panics and never shows UI: the caller decides whether to surface the result.
pub fn check_app_update(
    paths: &AppPaths,
    request: &CheckRequest<'_>,
    progress: &mut dyn FnMut(&str, &str),
) -> Value {
    let now = now_epoch();
    let cache = read_check_cache(paths);
    if !request.force {
        if let Some(cache) = cache.as_ref() {
            if let Some(result) = updates::cached_check_result(
                cache,
                request.current_version,
                request.update_branch,
                false,
                now,
            ) {
                return result;
            }
        }
    }

    let installed = installed_build_timestamp(paths);
    let include_prerelease = updates::channel_includes_prerelease(request.update_branch);
    let mut errors: Vec<String> = Vec::new();
    if let Ok(client) = HttpClient::system() {
        for mirror in effective_mirrors(paths) {
            progress(&format!("check-{}", mirror.kind.as_str()), &mirror.id);
            match mirror.kind {
                MirrorKind::GitHub | MirrorKind::Codeberg => {
                    let source = if mirror.kind == MirrorKind::Codeberg {
                        "codeberg"
                    } else {
                        ""
                    };
                    match fetch_release_json(&client, &mirror.api) {
                        Ok(payload) => {
                            let parsed =
                                updates::parse_release_payload(&payload, include_prerelease);
                            if parsed.is_empty() {
                                errors.push(format!("{}: no releases", mirror.id));
                                continue;
                            }
                            let result = updates::compose_from_parsed(
                                &parsed,
                                request.current_version,
                                request.method,
                                request.arch,
                                installed,
                                source,
                            );
                            return finish(paths, result, request.update_branch, now);
                        }
                        Err(error) => errors.push(format!("{}: {error}", mirror.id)),
                    }
                }
                MirrorKind::SourceForge => {
                    let page = format!("{}/files/", mirror.project_url.trim_end_matches('/'));
                    match client.get_text_limited(
                        &page,
                        META_CONNECT_TIMEOUT_SECS,
                        META_REQUEST_TIMEOUT_SECS,
                        MAX_HTML_BYTES,
                    ) {
                        Ok(html) => {
                            if let Some(result) = updates::compose_sourceforge_result(
                                &html,
                                request.current_version,
                                request.method,
                                request.arch,
                                include_prerelease,
                            ) {
                                return finish(paths, result, request.update_branch, now);
                            }
                            errors.push("sourceforge: no versions".to_string());
                        }
                        Err(error) => errors.push(format!("sourceforge: {error}")),
                    }
                }
            }
        }

        progress("check-github-fallback", "");
        if let Ok(text) = client.get_text_limited(
            updates::ATOM_FEED,
            META_CONNECT_TIMEOUT_SECS,
            META_REQUEST_TIMEOUT_SECS,
            MAX_ATOM_BYTES,
        ) {
            let mut entries = updates::normalize_atom_entries(&text);
            if !include_prerelease {
                entries
                    .retain(|entry: &ReleaseEntry| !updates::is_prerelease_version(&entry.version));
            }
            if !entries.is_empty() {
                let result = updates::compose_atom_result(
                    &entries,
                    request.current_version,
                    request.method,
                    request.arch,
                    installed,
                );
                return finish(paths, result, request.update_branch, now);
            }
        }
    } else {
        errors.push("curl is not available".to_string());
    }

    if let Some(cache) = cache.as_ref() {
        if let Some(result) = updates::cached_check_result(
            cache,
            request.current_version,
            request.update_branch,
            true,
            now,
        ) {
            return result;
        }
    }
    json!({
        "status": "error",
        "current_version": request.current_version,
        "latest_version": request.current_version,
        "error": updates::friendly_network_error("other"),
        "html_url": format!("{}/releases", updates::REPO_URL),
        "releases": [],
        "install_method": request.method.as_str(),
        "managed_by_package_manager": request.method.managed_by_package_manager(),
        "self_update_allowed": request.method.self_update_allowed(),
        "_debug": errors,
    })
}

fn fetch_release_json(client: &HttpClient, url: &str) -> Result<Value, String> {
    let text = client
        .get_text_limited(
            url,
            META_CONNECT_TIMEOUT_SECS,
            META_REQUEST_TIMEOUT_SECS,
            MAX_JSON_BYTES,
        )
        .map_err(|error| error.to_string())?;
    let text = text.trim_start_matches('\u{feff}');
    if text.trim().is_empty() {
        return Err("empty response".to_string());
    }
    serde_json::from_str(text).map_err(|error| format!("invalid JSON: {error}"))
}

/// `cache/update_state.json` (survives an in-place update).
pub const UPDATE_STATE_FILE: &str = "update_state.json";

pub fn update_state_path(paths: &AppPaths) -> PathBuf {
    paths.cache_dir.join(UPDATE_STATE_FILE)
}

/// Read `update_state.json`; missing/corrupt state is `{}`.
pub fn read_update_state(paths: &AppPaths) -> Value {
    let Ok(text) = std::fs::read_to_string(update_state_path(paths)) else {
        return json!({});
    };
    serde_json::from_str(text.trim_start_matches('\u{feff}')).unwrap_or_else(|_| json!({}))
}

/// Merge `fields` into the state and stamp `updated_at`.
pub fn write_update_state(paths: &AppPaths, fields: Value) -> Value {
    let mut state = read_update_state(paths);
    if !state.is_object() {
        state = json!({});
    }
    if let (Some(state), Some(fields)) = (state.as_object_mut(), fields.as_object()) {
        for (key, value) in fields {
            state.insert(key.clone(), value.clone());
        }
    }
    state["updated_at"] = Value::String(updates::format_epoch(now_epoch(), true));
    if let Ok(bytes) = serde_json::to_vec_pretty(&state) {
        let _ = atomic_write(&update_state_path(paths), &bytes);
    }
    state
}

pub fn clear_update_state(paths: &AppPaths) {
    let _ = std::fs::remove_file(update_state_path(paths));
}

/// `clear_failed_update_state`: drop only `rolled_back`/`unhealthy` phases.
pub fn clear_failed_update_state(paths: &AppPaths) {
    let phase = read_update_state(paths)
        .get("phase")
        .map(zen_core::jsonio::python_str)
        .unwrap_or_default();
    if phase == "rolled_back" || phase == "unhealthy" {
        clear_update_state(paths);
    }
}

/// Extract a tar.gz once to validate paths, then discard the result.
#[cfg(target_os = "linux")]
fn validate_tar_archive(archive: &Path, temp_root: &Path) -> Result<(), String> {
    let validation = temp_root.join("validate");
    zen_platform::linux::install::extract_tar_gz(archive, &validation)
        .map_err(|error| error.to_string())?;
    remove_dir(&validation);
    Ok(())
}

#[cfg(not(target_os = "linux"))]
fn validate_tar_archive(_archive: &Path, _temp_root: &Path) -> Result<(), String> {
    Err("tar.gz updates are supported on Linux only.".to_string())
}

fn unique_temp_root(prefix: &str) -> PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_nanos())
        .unwrap_or(0);
    std::env::temp_dir().join(format!("{prefix}{}-{nanos}", std::process::id()))
}

fn text_field(value: &Value, key: &str) -> String {
    value
        .get(key)
        .map(zen_core::jsonio::python_str)
        .unwrap_or_default()
        .trim()
        .to_string()
}

fn remove_dir(path: &Path) {
    let _ = std::fs::remove_dir_all(path);
}

/// Download, verify and unpack a release asset (`prepare_update`).
///
/// `method` and `arch` come from [`supervisor::Supervisor::host_install_method`].
pub fn prepare_app_update(
    _paths: &AppPaths,
    release: &Value,
    method: InstallMethod,
    arch: TargetArch,
    progress: &mut dyn FnMut(&str, &str),
) -> Result<Value, String> {
    if method.managed_by_package_manager() {
        return Err(
            "This build is installed from the AUR and is upgraded by the system package manager."
                .to_string(),
        );
    }
    let version = text_field(release, "latest_version");
    let mut asset_name = text_field(release, "asset_name");
    if asset_name.is_empty() {
        asset_name = zen_core::install::expected_asset_name(method, arch, &version);
    }
    asset_name = Path::new(&asset_name)
        .file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_default();
    if asset_name.is_empty() {
        return Err("No update asset is published for this installation method.".to_string());
    }
    let mut asset_url = text_field(release, "asset_url");
    if asset_url.is_empty() {
        asset_url = updates::sourceforge_asset_url(&asset_name);
    }
    if asset_url.is_empty() {
        return Err("No downloadable asset was found for this platform.".to_string());
    }

    let temp_root = unique_temp_root("zapret_zen_update_");
    std::fs::create_dir_all(&temp_root).map_err(|error| error.to_string())?;
    let result = prepare_downloaded(
        release,
        method,
        &asset_url,
        &asset_name,
        &version,
        &temp_root,
        progress,
    );
    if result.is_err() {
        remove_dir(&temp_root);
    }
    result
}

fn prepare_downloaded(
    release: &Value,
    method: InstallMethod,
    asset_url: &str,
    asset_name: &str,
    version: &str,
    temp_root: &Path,
    progress: &mut dyn FnMut(&str, &str),
) -> Result<Value, String> {
    let client = HttpClient::system().map_err(|error| error.to_string())?;
    let package_path = temp_root.join(asset_name);
    progress("download", asset_name);
    client
        .download(asset_url, &package_path)
        .map_err(|error| error.to_string())?;
    let digest = release_checksum(&client, release, asset_url, asset_name, progress)?;
    if !digest.is_empty() {
        progress("verify", asset_name);
        let valid = zen_core::install::verify_sha256_file(&package_path, &digest)
            .map_err(|error| error.to_string())?;
        if !valid {
            return Err(format!(
                "The downloaded update failed SHA-256 verification: {asset_name}"
            ));
        }
    }
    match method {
        InstallMethod::Windows => {
            let extract = temp_root.join("payload");
            std::fs::create_dir_all(&extract).map_err(|error| error.to_string())?;
            progress("extract", "");
            zen_platform::archive::extract_zip(&package_path, &extract)
                .map_err(|error| error.to_string())?;
            let children: Vec<String> = std::fs::read_dir(&extract)
                .map(|entries| {
                    entries
                        .flatten()
                        .filter(|entry| entry.path().is_dir())
                        .map(|entry| entry.path().to_string_lossy().into_owned())
                        .collect()
                })
                .unwrap_or_default();
            let root =
                updates::resolve_payload_root(&extract.to_string_lossy(), &children, |path| {
                    Path::new(path).join("zapret_zen.exe").is_file()
                });
            let launch_exe = Path::new(&root).join("zapret_zen.exe");
            if !launch_exe.is_file() {
                return Err("The update package does not contain zapret_zen.exe.".to_string());
            }
            Ok(json!({
                "kind": "windows_zip",
                "install_method": method.as_str(),
                "temp_root": temp_root.to_string_lossy(),
                "extract_root": root,
                "launch_exe": launch_exe.to_string_lossy(),
                "version": version,
                "asset_name": asset_name,
            }))
        }
        InstallMethod::LinuxTarGz => {
            progress("verify", asset_name);
            validate_tar_archive(&package_path, temp_root)?;
            Ok(json!({
                "kind": "tar_gz",
                "install_method": method.as_str(),
                "archive_path": package_path.to_string_lossy(),
                "package_path": package_path.to_string_lossy(),
                "temp_root": temp_root.to_string_lossy(),
                "version": version,
                "asset_name": asset_name,
                "sha256": digest,
            }))
        }
        InstallMethod::LinuxDeb | InstallMethod::LinuxRpm => Ok(json!({
            "kind": "package",
            "install_method": method.as_str(),
            "package_path": package_path.to_string_lossy(),
            "temp_root": temp_root.to_string_lossy(),
            "version": version,
            "asset_name": asset_name,
            "sha256": digest,
        })),
        InstallMethod::LinuxAur => Err(format!(
            "The in-app updater does not support {}.",
            method.as_str()
        )),
    }
}

fn release_checksum(
    client: &HttpClient,
    release: &Value,
    asset_url: &str,
    asset_name: &str,
    progress: &mut dyn FnMut(&str, &str),
) -> Result<String, String> {
    let digest = text_field(release, "asset_digest")
        .trim_start_matches("sha256:")
        .to_ascii_lowercase();
    if zen_core::install::is_sha256_hex(&digest) {
        return Ok(digest);
    }
    if asset_url.is_empty() {
        return Ok(String::new());
    }
    let Some((base, _)) = asset_url.rsplit_once('/') else {
        return Ok(String::new());
    };
    progress("checksums", "");
    match client.get_text_limited(
        &format!("{base}/SHA256SUMS.txt"),
        META_CONNECT_TIMEOUT_SECS,
        META_REQUEST_TIMEOUT_SECS,
        MAX_HTML_BYTES,
    ) {
        Ok(text) => Ok(zen_core::install::parse_sha256sums(&text, asset_name).unwrap_or_default()),
        Err(_) => Ok(String::new()),
    }
}

/// Prepare a user-selected package (`prepare_local_update`).
pub fn prepare_local_update(update_path: &Path, method: InstallMethod) -> Result<Value, String> {
    if !update_path.is_file() {
        return Err(format!("Update file not found: {}", update_path.display()));
    }
    let name = update_path
        .file_name()
        .map(|name| name.to_string_lossy().to_ascii_lowercase())
        .unwrap_or_default();
    let file_method = if name.ends_with(".deb") {
        InstallMethod::LinuxDeb
    } else if name.ends_with(".rpm") {
        InstallMethod::LinuxRpm
    } else if name.ends_with(".tar.gz") || name.ends_with(".tgz") {
        InstallMethod::LinuxTarGz
    } else if name.ends_with(".zip") {
        InstallMethod::Windows
    } else {
        return Err("Select a .deb, .rpm, .tar.gz or .zip update package.".to_string());
    };
    if file_method != method {
        return Err(format!(
            "This build is installed as {}; the selected package is {}.",
            method.as_str(),
            file_method.as_str()
        ));
    }
    let temp_root = unique_temp_root("zapret_zen_local_update_");
    std::fs::create_dir_all(&temp_root).map_err(|error| error.to_string())?;
    let result = (|| match file_method {
        InstallMethod::Windows => {
            let extract = temp_root.join("payload");
            std::fs::create_dir_all(&extract).map_err(|error| error.to_string())?;
            zen_platform::archive::extract_zip(update_path, &extract)
                .map_err(|error| error.to_string())?;
            let launch_exe = extract.join("zapret_zen.exe");
            let extract_root = if launch_exe.is_file() {
                extract.clone()
            } else {
                let children: Vec<String> = std::fs::read_dir(&extract)
                    .map(|entries| {
                        entries
                            .flatten()
                            .filter(|entry| entry.path().is_dir())
                            .map(|entry| entry.path().to_string_lossy().into_owned())
                            .collect()
                    })
                    .unwrap_or_default();
                PathBuf::from(updates::resolve_payload_root(
                    &extract.to_string_lossy(),
                    &children,
                    |path| Path::new(path).join("zapret_zen.exe").is_file(),
                ))
            };
            let launch = extract_root.join("zapret_zen.exe");
            if !launch.is_file() {
                return Err("The update package does not contain zapret_zen.exe.".to_string());
            }
            Ok(json!({
                "kind": "windows_zip",
                "install_method": file_method.as_str(),
                "temp_root": temp_root.to_string_lossy(),
                "extract_root": extract_root.to_string_lossy(),
                "launch_exe": launch.to_string_lossy(),
                "version": "",
                "asset_name": update_path.file_name().map(|n| n.to_string_lossy()).unwrap_or_default(),
            }))
        }
        InstallMethod::LinuxTarGz => {
            validate_tar_archive(update_path, &temp_root)?;
            Ok(json!({
                "kind": "tar_gz",
                "install_method": file_method.as_str(),
                "archive_path": update_path.to_string_lossy(),
                "package_path": update_path.to_string_lossy(),
                "temp_root": temp_root.to_string_lossy(),
                "version": "",
                "asset_name": update_path.file_name().map(|n| n.to_string_lossy()).unwrap_or_default(),
                "sha256": "",
            }))
        }
        _ => Ok(json!({
            "kind": "package",
            "install_method": file_method.as_str(),
            "package_path": update_path.to_string_lossy(),
            "temp_root": temp_root.to_string_lossy(),
            "version": "",
            "asset_name": update_path.file_name().map(|n| n.to_string_lossy()).unwrap_or_default(),
            "sha256": "",
        })),
    })();
    if result.is_err() {
        remove_dir(&temp_root);
    }
    result
}

/// `cache/pending_update` directory.
pub fn staging_dir(paths: &AppPaths) -> PathBuf {
    paths.cache_dir.join(updates::PENDING_UPDATE_DIR)
}

/// Move a prepared Windows payload into staging for the next launch.
pub fn stage_prepared_update(paths: &AppPaths, prepared: &Value) -> Result<Value, String> {
    let kind = text_field(prepared, "kind");
    if !kind.is_empty() && kind != "windows_zip" {
        return Err("Only the Windows portable package can be staged for the next launch.".into());
    }
    let staging = staging_dir(paths);
    if staging.exists() {
        remove_dir(&staging);
    }
    std::fs::create_dir_all(&staging).map_err(|error| error.to_string())?;
    let temp_root = PathBuf::from(text_field(prepared, "temp_root"));
    let extract_root = PathBuf::from(text_field(prepared, "extract_root"));
    if !temp_root.is_dir() {
        return Err("The prepared update payload is missing.".to_string());
    }
    let relative = extract_root
        .strip_prefix(&temp_root)
        .map_err(|_| "The prepared update payload is inconsistent.".to_string())?
        .to_path_buf();
    let staged_temp = staging.join("payload");
    move_tree(&temp_root, &staged_temp)?;
    let staged_extract = staged_temp.join(&relative);
    let staged = json!({
        "temp_root": staged_temp.to_string_lossy(),
        "extract_root": staged_extract.to_string_lossy(),
        "launch_exe": staged_extract.join("zapret_zen.exe").to_string_lossy(),
        "version": text_field(prepared, "version"),
    });
    let manifest = staging.join(updates::PENDING_UPDATE_FILE);
    let mut bytes = serde_json::to_vec_pretty(&staged).map_err(|error| error.to_string())?;
    bytes.push(b'\n');
    atomic_write(&manifest, &bytes).map_err(|error| error.to_string())?;
    clear_failed_update_state(paths);
    Ok(staged)
}

fn move_tree(source: &Path, destination: &Path) -> Result<(), String> {
    if let Some(parent) = destination.parent() {
        std::fs::create_dir_all(parent).map_err(|error| error.to_string())?;
    }
    match std::fs::rename(source, destination) {
        Ok(()) => Ok(()),
        Err(_) => {
            copy_tree(source, destination).map_err(|error| error.to_string())?;
            remove_dir(source);
            Ok(())
        }
    }
}

fn copy_tree(source: &Path, destination: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(destination)?;
    for entry in std::fs::read_dir(source)? {
        let entry = entry?;
        let target = destination.join(entry.file_name());
        if entry.path().is_dir() {
            copy_tree(&entry.path(), &target)?;
        } else {
            std::fs::copy(entry.path(), &target)?;
        }
    }
    Ok(())
}

/// `staged_update_info`: the manifest when its executable still exists.
pub fn staged_update_info(paths: &AppPaths) -> Option<Value> {
    let manifest = staging_dir(paths).join(updates::PENDING_UPDATE_FILE);
    let text = std::fs::read_to_string(manifest).ok()?;
    let value: Value = serde_json::from_str(text.trim_start_matches('\u{feff}')).ok()?;
    let launch = text_field(&value, "launch_exe");
    if launch.is_empty() || !Path::new(&launch).is_file() {
        return None;
    }
    Some(value)
}

/// `consume_staged_update`: valid staged payload, otherwise clear the staging.
pub fn consume_staged_update(paths: &AppPaths) -> Option<Value> {
    let info = staged_update_info(paths);
    if info.is_none() {
        discard_staged_update(paths);
    }
    info
}

/// Delete `cache/pending_update`.
pub fn discard_staged_update(paths: &AppPaths) {
    let staging = staging_dir(paths);
    if staging.exists() {
        remove_dir(&staging);
    }
}

fn atomic_write(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    let temporary = path.with_extension(format!("tmp-{}", std::process::id()));
    {
        let mut file = std::fs::File::create(&temporary)?;
        file.write_all(bytes)?;
        file.flush()?;
        file.sync_all()?;
    }
    std::fs::rename(&temporary, path)
}

/// Mirrors to query now: accepted cache first, then built-in fallbacks.
pub fn effective_mirrors(paths: &AppPaths) -> Vec<mirrors::Mirror> {
    let cache = load_mirror_cache(paths);
    mirrors::effective_mirrors(cache.as_ref())
}

/// Refresh the registry from the primary URL and the CDN fallback.
///
/// Never returns an error to the caller: offline, blocked and malformed
/// responses are recorded in the debug log and the previous state is kept.
pub fn refresh_update_mirrors(paths: &AppPaths) -> Value {
    let previous = load_mirror_cache(paths);
    let urls = vec![
        mirrors::PRIMARY_URL.to_string(),
        mirrors::FALLBACK_URL.to_string(),
    ];
    let client = HttpClient::system();
    let outcome = mirrors::refresh_from(&urls, previous.as_ref(), |url| {
        let client = client.as_ref().map_err(ToString::to_string)?;
        client
            .get_text_limited(
                url,
                MIRROR_CONNECT_TIMEOUT_SECS,
                MIRROR_REQUEST_TIMEOUT_SECS,
                mirrors::MAX_FILE_BYTES,
            )
            .map(String::into_bytes)
            .map_err(|error| error.to_string())
    });
    let write_error = if outcome.should_write() {
        match outcome.cache.as_ref() {
            Some(cache) => write_mirror_cache(paths, cache)
                .err()
                .map(|error| error.to_string()),
            None => None,
        }
    } else {
        None
    };
    let effective = outcome.effective_mirrors(previous.as_ref());
    append_log(paths, &outcome, &effective, write_error.as_deref());
    let error_text = write_error.or_else(|| {
        if outcome.error.is_empty() {
            None
        } else {
            Some(outcome.error.clone())
        }
    });
    json!({
        "status": outcome.status.as_str(),
        "changed": outcome.status == RefreshStatus::Updated,
        "source": outcome.source,
        "mirrors": effective
            .iter()
            .map(|mirror| json!({
                "id": mirror.id,
                "kind": mirror.kind.as_str(),
                "enabled": mirror.enabled,
            }))
            .collect::<Vec<_>>(),
        "warnings": outcome.warnings,
        "error": error_text,
    })
}

fn append_log(
    paths: &AppPaths,
    outcome: &mirrors::RefreshOutcome,
    effective: &[mirrors::Mirror],
    write_error: Option<&str>,
) {
    let line = format!(
        "[{}] mirrors refresh: status={} source={} enabled={} warnings={} error={} write_error={}",
        timestamp(),
        outcome.status.as_str(),
        outcome.source.as_deref().unwrap_or("-"),
        effective.len(),
        outcome.warnings.len(),
        if outcome.error.is_empty() {
            "-"
        } else {
            outcome.error.as_str()
        },
        write_error.unwrap_or("-"),
    );
    let path = paths.logs_dir.join(MIRROR_LOG_FILE);
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if let Ok(mut file) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
    {
        let _ = writeln!(file, "{line}");
    }
}

fn timestamp() -> String {
    let seconds = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs())
        .unwrap_or(0);
    zen_core::updates::format_epoch(seconds as i64, true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use zen_core::paths::AppPaths;

    fn temp_paths(tag: &str) -> AppPaths {
        let root = std::env::temp_dir().join(format!(
            "zen-mirrors-{tag}-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        let paths = AppPaths::portable(&root);
        paths.ensure_layout().unwrap();
        paths
    }

    fn sample_cache() -> MirrorCache {
        let bytes = include_str!("../../../../update_mirrors.json");
        let parsed = mirrors::parse(bytes.as_bytes()).unwrap();
        MirrorCache::from_parsed(&parsed, bytes.as_bytes())
    }

    #[test]
    fn cache_roundtrips_through_atomic_write() {
        let paths = temp_paths("roundtrip");
        let cache = sample_cache();
        write_mirror_cache(&paths, &cache).unwrap();
        assert_eq!(load_mirror_cache(&paths).unwrap(), cache);
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn missing_cache_falls_back_to_builtins() {
        let paths = temp_paths("missing");
        assert!(load_mirror_cache(&paths).is_none());
        assert_eq!(effective_mirrors(&paths), mirrors::default_mirrors());
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn installed_build_stamp_is_read_from_the_cache() {
        let paths = temp_paths("stamp");
        let stamp = paths.cache_dir.join(BUILD_STAMP_FILE);
        std::fs::write(
            &stamp,
            br#"{"installed_at":"2024-01-01T00:00:00+00:00","exe_mtime":"x"}"#,
        )
        .unwrap();
        assert_eq!(
            installed_build_timestamp(&paths),
            Some(zen_core::updates::parse_github_datetime("2024-01-01T00:00:00Z").unwrap())
        );
        std::fs::write(&stamp, b"{broken").unwrap();
        // Falls back to the executable mtime, which is always present here.
        assert!(installed_build_timestamp(&paths).is_some());
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn local_zip_prepare_and_stage_roundtrip() {
        let paths = temp_paths("stage");
        let zip = paths.install_root.join("update.zip");
        zen_platform::archive::write_zip(
            &zip,
            &[
                ("zapret_zen.exe".to_string(), b"exe".to_vec()),
                ("python3.dll".to_string(), b"dll".to_vec()),
            ],
        )
        .unwrap();
        let prepared = prepare_local_update(&zip, InstallMethod::Windows).unwrap();
        assert_eq!(prepared["kind"], "windows_zip");
        let launch = prepared["launch_exe"].as_str().unwrap();
        assert!(Path::new(launch).is_file(), "{launch}");

        let staged = stage_prepared_update(&paths, &prepared).unwrap();
        assert!(Path::new(staged["launch_exe"].as_str().unwrap()).is_file());
        let info = staged_update_info(&paths).unwrap();
        assert_eq!(info["extract_root"], staged["extract_root"]);
        assert_eq!(
            consume_staged_update(&paths).unwrap()["temp_root"],
            staged["temp_root"]
        );
        discard_staged_update(&paths);
        assert!(staged_update_info(&paths).is_none());
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn package_payload_cannot_be_staged() {
        let paths = temp_paths("stage-package");
        let error = stage_prepared_update(
            &paths,
            &json!({"kind": "package", "temp_root": "/tmp/x", "extract_root": "/tmp/x"}),
        )
        .unwrap_err();
        assert!(error.contains("Windows portable"));
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn update_state_roundtrip_and_failed_clear() {
        let paths = temp_paths("state");
        write_update_state(&paths, json!({"phase": "installed", "backup_id": "b1"}));
        let state = read_update_state(&paths);
        assert_eq!(state["phase"], "installed");
        assert!(state["updated_at"].is_string());
        // A non-failed phase survives.
        clear_failed_update_state(&paths);
        assert_eq!(read_update_state(&paths)["phase"], "installed");
        // A failed phase is cleared (but not an in-flight one).
        write_update_state(&paths, json!({"phase": "rolling_back"}));
        clear_failed_update_state(&paths);
        assert_eq!(read_update_state(&paths)["phase"], "rolling_back");
        write_update_state(&paths, json!({"phase": "rolled_back"}));
        clear_failed_update_state(&paths);
        assert_eq!(read_update_state(&paths), json!({}));
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn corrupt_cache_is_ignored() {
        let paths = temp_paths("corrupt");
        std::fs::write(mirror_cache_path(&paths), b"{not json").unwrap();
        assert!(load_mirror_cache(&paths).is_none());
        assert_eq!(effective_mirrors(&paths), mirrors::default_mirrors());
        let _ = std::fs::remove_dir_all(paths.install_root);
    }
}
