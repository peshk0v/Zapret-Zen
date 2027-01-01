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
                            let mut parsed =
                                updates::parse_release_payload(&payload, include_prerelease);
                            if include_prerelease {
                                // Beta channel receives beta releases only and
                                // never silently switches to a stable version.
                                parsed.retain(|release| {
                                    updates::is_prerelease_version(&release.entry.version)
                                });
                            }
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
            entries.retain(|entry: &ReleaseEntry| {
                let prerelease = updates::is_prerelease_version(&entry.version);
                if include_prerelease {
                    prerelease
                } else {
                    !prerelease
                }
            });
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

/// Check that a downloaded file is an AppImage (ELF with an AppImage magic).
fn validate_appimage_file(path: &Path) -> Result<(), String> {
    use std::io::Read;
    let mut header = [0_u8; 11];
    let mut file =
        std::fs::File::open(path).map_err(|error| format!("Cannot open the AppImage: {error}"))?;
    file.read_exact(&mut header)
        .map_err(|_| "The downloaded file is not a valid AppImage.".to_string())?;
    if &header[0..4] != b"\x7fELF" || &header[8..10] != b"AI" || !matches!(header[10], 1 | 2) {
        return Err("The downloaded file is not a valid AppImage.".to_string());
    }
    Ok(())
}

fn make_appimage_executable(path: &Path) -> Result<(), String> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o755))
            .map_err(|error| error.to_string())?;
    }
    #[cfg(not(unix))]
    let _ = path;
    Ok(())
}

/// Path of the running AppImage file (the AppImage runtime exports `APPIMAGE`).
fn current_appimage_path() -> String {
    std::env::var("APPIMAGE")
        .unwrap_or_default()
        .trim()
        .to_string()
}

/// Progress event for update preparation: stage, detail, optional fraction
/// (0..1), received bytes and total bytes. Returns `false` to cancel.
pub type PrepareProgress<'a> = &'a mut dyn FnMut(&str, &str, Option<f64>, u64, u64) -> bool;

const PREPARE_CANCELLED: &str = "The update download was cancelled.";

/// Download, verify and unpack a release asset (`prepare_update`).
///
/// `method` and `arch` come from [`supervisor::Supervisor::host_install_method`].
pub fn prepare_app_update(
    _paths: &AppPaths,
    release: &Value,
    method: InstallMethod,
    arch: TargetArch,
    progress: PrepareProgress<'_>,
) -> Result<Value, String> {
    if method.managed_by_package_manager() {
        return Err(
            "This build is installed from the AUR and is upgraded by the system package manager."
                .to_string(),
        );
    }
    let version = text_field(release, "latest_version");
    let is_hotfix = release
        .get("is_hotfix")
        .is_some_and(zen_core::jsonio::python_truthy);
    // Defensive guard against re-downloading/staging the build that is already
    // installed (or an older one): the mirror feeds can briefly disagree and a
    // stale "available" card can point at the same tag. A same-version hotfix
    // is the one exception: the release carries a rebuilt asset for the tag.
    let current = text_field(release, "current_version");
    let ordering = if version == current || current.is_empty() {
        std::cmp::Ordering::Equal
    } else {
        zen_core::autotune::compare_versions(&version, &current)
    };
    let same_version_hotfix = is_hotfix && version == current && !current.is_empty();
    if ordering != std::cmp::Ordering::Greater && !same_version_hotfix {
        return Err(format!(
            "{version} is not newer than the installed {current}; no update is required."
        ));
    }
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
        is_hotfix,
        &temp_root,
        progress,
    );
    if result.is_err() {
        remove_dir(&temp_root);
    }
    result
}

#[allow(clippy::too_many_arguments)]
fn prepare_downloaded(
    release: &Value,
    method: InstallMethod,
    asset_url: &str,
    asset_name: &str,
    version: &str,
    is_hotfix: bool,
    temp_root: &Path,
    progress: PrepareProgress<'_>,
) -> Result<Value, String> {
    let client = HttpClient::system().map_err(|error| error.to_string())?;
    let package_path = temp_root.join(asset_name);
    if !progress("download", asset_name, Some(0.0), 0, 0) {
        return Err(PREPARE_CANCELLED.to_string());
    }
    let mut download_progress = |received: u64, total: Option<u64>| {
        let fraction = total
            .filter(|value| *value > 0)
            .map(|value| (received as f64 / value as f64).clamp(0.0, 1.0));
        progress(
            "download",
            asset_name,
            fraction,
            received,
            total.unwrap_or(0),
        )
    };
    let download_result =
        client.download_with_progress(asset_url, &package_path, &mut download_progress);
    drop(download_progress);
    if let Err(error) = download_result {
        let message = error.to_string();
        if message.contains("download cancelled") {
            return Err(PREPARE_CANCELLED.to_string());
        }
        return Err(message);
    }
    let digest = release_checksum(&client, release, asset_url, asset_name, progress)?;
    if !digest.is_empty() {
        if !progress("verify", asset_name, None, 0, 0) {
            return Err(PREPARE_CANCELLED.to_string());
        }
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
            if !progress("extract", "", None, 0, 0) {
                return Err(PREPARE_CANCELLED.to_string());
            }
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
                "hotfix": is_hotfix,
            }))
        }
        InstallMethod::LinuxTarGz => {
            if !progress("verify", asset_name, None, 0, 0) {
                return Err(PREPARE_CANCELLED.to_string());
            }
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
                "hotfix": is_hotfix,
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
            "hotfix": is_hotfix,
        })),
        InstallMethod::LinuxAppImage => {
            if !progress("verify", asset_name, None, 0, 0) {
                return Err(PREPARE_CANCELLED.to_string());
            }
            validate_appimage_file(&package_path)?;
            make_appimage_executable(&package_path)?;
            Ok(json!({
                "kind": "appimage",
                "install_method": method.as_str(),
                "package_path": package_path.to_string_lossy(),
                "temp_root": temp_root.to_string_lossy(),
                "target_path": current_appimage_path(),
                "version": version,
                "asset_name": asset_name,
                "sha256": digest,
                "hotfix": is_hotfix,
            }))
        }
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
    progress: PrepareProgress<'_>,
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
    if !progress("checksums", "", None, 0, 0) {
        return Err(PREPARE_CANCELLED.to_string());
    }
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
    } else if name.ends_with(".appimage") {
        InstallMethod::LinuxAppImage
    } else if name.ends_with(".zip") {
        InstallMethod::Windows
    } else {
        return Err("Select a .deb, .rpm, .tar.gz, .AppImage or .zip update package.".to_string());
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
        InstallMethod::LinuxAppImage => {
            validate_appimage_file(update_path)?;
            make_appimage_executable(update_path)?;
            Ok(json!({
                "kind": "appimage",
                "install_method": file_method.as_str(),
                "package_path": update_path.to_string_lossy(),
                "temp_root": temp_root.to_string_lossy(),
                "target_path": current_appimage_path(),
                "version": "",
                "asset_name": update_path.file_name().map(|n| n.to_string_lossy()).unwrap_or_default(),
                "sha256": "",
                "hotfix": false,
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

/// Move a prepared Windows payload or AppImage into staging for the next launch.
pub fn stage_prepared_update(paths: &AppPaths, prepared: &Value) -> Result<Value, String> {
    let kind = text_field(prepared, "kind");
    let is_appimage = kind == "appimage";
    if !kind.is_empty() && kind != "windows_zip" && !is_appimage {
        return Err(
            "Only the Windows portable package or the AppImage can be staged for the next launch."
                .into(),
        );
    }
    let staging = staging_dir(paths);
    if staging.exists() {
        remove_dir(&staging);
    }
    std::fs::create_dir_all(&staging).map_err(|error| error.to_string())?;
    let staged_temp = staging.join("payload");
    let staged = if is_appimage {
        let package = PathBuf::from(text_field(prepared, "package_path"));
        if !package.is_file() {
            return Err("The prepared update payload is missing.".into());
        }
        let temp_root = PathBuf::from(text_field(prepared, "temp_root"));
        let staged_package = if temp_root.is_dir() && package.starts_with(&temp_root) {
            let relative = package
                .strip_prefix(&temp_root)
                .map_err(|_| "The prepared update payload is inconsistent.".to_string())?
                .to_path_buf();
            move_tree(&temp_root, &staged_temp)?;
            staged_temp.join(relative)
        } else {
            std::fs::create_dir_all(&staged_temp).map_err(|error| error.to_string())?;
            let name = package
                .file_name()
                .map(|name| name.to_os_string())
                .ok_or_else(|| "The prepared update payload is missing.".to_string())?;
            let destination = staged_temp.join(name);
            std::fs::copy(&package, &destination).map_err(|error| error.to_string())?;
            make_appimage_executable(&destination)?;
            if temp_root.is_dir() {
                remove_dir(&temp_root);
            }
            destination
        };
        json!({
            "kind": "appimage",
            "install_method": "linux_appimage",
            "temp_root": staged_temp.to_string_lossy(),
            "package_path": staged_package.to_string_lossy(),
            "target_path": text_field(prepared, "target_path"),
            "version": text_field(prepared, "version"),
            "asset_name": text_field(prepared, "asset_name"),
            "sha256": text_field(prepared, "sha256"),
            "hotfix": prepared
                .get("hotfix")
                .is_some_and(zen_core::jsonio::python_truthy),
        })
    } else {
        let temp_root = PathBuf::from(text_field(prepared, "temp_root"));
        let extract_root = PathBuf::from(text_field(prepared, "extract_root"));
        if !temp_root.is_dir() {
            return Err("The prepared update payload is missing.".into());
        }
        let relative = extract_root
            .strip_prefix(&temp_root)
            .map_err(|_| "The prepared update payload is inconsistent.".to_string())?
            .to_path_buf();
        move_tree(&temp_root, &staged_temp)?;
        let staged_extract = staged_temp.join(&relative);
        json!({
            "temp_root": staged_temp.to_string_lossy(),
            "extract_root": staged_extract.to_string_lossy(),
            "launch_exe": staged_extract.join("zapret_zen.exe").to_string_lossy(),
            "version": text_field(prepared, "version"),
            "hotfix": prepared
                .get("hotfix")
                .is_some_and(zen_core::jsonio::python_truthy),
        })
    };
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

/// Whether a staged manifest still points at an existing payload.
fn staged_manifest_is_valid(value: &Value) -> bool {
    if text_field(value, "kind") == "appimage" {
        let package = text_field(value, "package_path");
        return !package.is_empty() && Path::new(&package).is_file();
    }
    let launch = text_field(value, "launch_exe");
    !launch.is_empty() && Path::new(&launch).is_file()
}

/// `staged_update_info`: the manifest when its executable still exists.
pub fn staged_update_info(paths: &AppPaths) -> Option<Value> {
    let manifest = staging_dir(paths).join(updates::PENDING_UPDATE_FILE);
    let text = std::fs::read_to_string(manifest).ok()?;
    let value: Value = serde_json::from_str(text.trim_start_matches('\u{feff}')).ok()?;
    if !staged_manifest_is_valid(&value) {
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

/// Seconds after `launching` during which a second instance must not roll back.
pub const ROLLBACK_GRACE_SECONDS: i64 = 30;
/// Automatic rollbacks attempted for a single update.
pub const MAX_ROLLBACK_ATTEMPTS: i64 = 1;

fn recently_launching(state: &Value) -> bool {
    let raw = text_field(state, "updated_at");
    let Some(stamp) = updates::parse_github_datetime(&raw) else {
        return false;
    };
    now_epoch() - stamp < ROLLBACK_GRACE_SECONDS
}

#[cfg_attr(not(windows), allow(dead_code))]
fn backup_payload(paths: &AppPaths, backup_id: &str) -> Option<PathBuf> {
    [
        paths
            .install_root
            .join("backups")
            .join("update")
            .join(backup_id)
            .join("payload"),
        paths
            .backups_dir
            .join("update")
            .join(backup_id)
            .join("payload"),
    ]
    .into_iter()
    .find(|path| path.is_dir())
}

#[cfg(windows)]
fn spawn_rollback(paths: &AppPaths, backup_id: &str, parent_pid: u32) -> Result<u32, String> {
    let payload =
        backup_payload(paths, backup_id).ok_or_else(|| "backup payload is missing".to_string())?;
    super::win_update::spawn_rollback(
        parent_pid,
        &payload,
        &paths.install_root,
        &update_state_path(paths),
    )
}

#[cfg(not(windows))]
fn spawn_rollback(_paths: &AppPaths, _backup_id: &str, _parent_pid: u32) -> Result<u32, String> {
    Err("rollback is supported on Windows only".to_string())
}

/// Record when the running binary was applied (`record_installed_build_stamp`).
///
/// Written once per distinct executable build on its first start. The file
/// lives in the update-safe `cache/` directory, so a later release check can
/// tell whether a similarly-versioned asset is genuinely newer.
pub fn record_installed_build_stamp(paths: &AppPaths, packaged: bool) {
    if !packaged {
        return;
    }
    let Ok(executable) = std::env::current_exe() else {
        return;
    };
    let Ok(modified) = std::fs::metadata(executable).and_then(|meta| meta.modified()) else {
        return;
    };
    let Ok(age) = modified.duration_since(UNIX_EPOCH) else {
        return;
    };
    let exe_mtime = updates::format_epoch(age.as_secs() as i64, true);
    let stamp = paths.cache_dir.join(BUILD_STAMP_FILE);
    let existing = zen_core::jsonio::read_json_value(&stamp, json!({}));
    if existing
        .get("exe_mtime")
        .map(zen_core::jsonio::python_str)
        .as_deref()
        == Some(exe_mtime.as_str())
        && existing.get("installed_at").is_some()
    {
        return;
    }
    if !paths.cache_dir.is_dir() {
        return;
    }
    let payload = json!({
        "installed_at": timestamp(),
        "exe_mtime": exe_mtime,
    });
    let _ = zen_core::jsonio::write_json_pretty(&stamp, &payload);
}

/// Decide how this start proceeds: `continue` or `rollback`.
///
/// `phase == "launching"` means the previous attempt started but never reached
/// `healthy` (a crash during startup), so the backup is restored. A start
/// within [`ROLLBACK_GRACE_SECONDS`] is treated as a second instance and left
/// alone; a rollback that is exhausted or impossible marks the update
/// `unhealthy` and the staged package is discarded so it is not retried.
pub fn evaluate_startup_update_state(
    paths: &AppPaths,
    packaged: bool,
    parent_pid: u32,
) -> &'static str {
    evaluate_state(paths, packaged, parent_pid, cfg!(windows), spawn_rollback)
}

/// Testable core of [`evaluate_startup_update_state`].
fn evaluate_state<F>(
    paths: &AppPaths,
    packaged: bool,
    parent_pid: u32,
    windows: bool,
    spawn: F,
) -> &'static str
where
    F: Fn(&AppPaths, &str, u32) -> Result<u32, String>,
{
    if !packaged || !windows {
        return "continue";
    }
    let state = read_update_state(paths);
    let phase = text_field(&state, "phase");
    if phase == "installed" {
        let attempts = state.get("attempts").and_then(Value::as_i64).unwrap_or(0) + 1;
        write_update_state(paths, json!({ "phase": "launching", "attempts": attempts }));
        return "continue";
    }
    if phase == "launching" {
        let backup_id = text_field(&state, "backup_id");
        let attempts = state.get("attempts").and_then(Value::as_i64).unwrap_or(0);
        if attempts <= MAX_ROLLBACK_ATTEMPTS && recently_launching(&state) {
            return "continue";
        }
        if !backup_id.is_empty()
            && attempts <= MAX_ROLLBACK_ATTEMPTS
            && spawn(paths, &backup_id, parent_pid).is_ok()
        {
            discard_staged_update(paths);
            write_update_state(paths, json!({ "phase": "rolling_back" }));
            return "rollback";
        }
        discard_staged_update(paths);
        write_update_state(paths, json!({ "phase": "unhealthy" }));
    }
    "continue"
}

/// `confirm_launch_healthy`: the window is up, so the start succeeded.
pub fn confirm_launch_healthy(paths: &AppPaths) {
    let state = read_update_state(paths);
    if text_field(&state, "phase") == "launching" {
        write_update_state(paths, json!({ "phase": "healthy" }));
        return;
    }
    if text_field(&state, "phase") == "installed" {
        write_update_state(paths, json!({ "phase": "healthy" }));
    }
}

/// `start_manual_rollback`: restore the chosen backup and relaunch.
pub fn start_manual_rollback(
    paths: &AppPaths,
    backup_id: &str,
    packaged: bool,
    parent_pid: u32,
) -> bool {
    if !packaged || !cfg!(windows) || backup_id.is_empty() {
        return false;
    }
    if spawn_rollback(paths, backup_id, parent_pid).is_err() {
        return false;
    }
    write_update_state(
        paths,
        json!({ "phase": "rolling_back", "backup_id": backup_id, "manual": true }),
    );
    true
}

#[cfg(target_os = "linux")]
fn launch_linux_package(
    method: InstallMethod,
    package_path: &Path,
    elevated: bool,
    launch_exe: &Path,
) -> Result<Value, String> {
    if !package_path.is_file() {
        return Err(format!(
            "Update package not found: {}",
            package_path.display()
        ));
    }
    if elevated && zen_platform::probe::find_program("pkexec").is_none() {
        return Err("pkexec is required to install the update package.".to_string());
    }
    let candidates = ["apt-get", "apt", "dpkg", "dnf", "zypper", "rpm"];
    let available: Vec<String> = candidates
        .iter()
        .filter(|name| zen_platform::probe::find_program(name).is_some())
        .map(|name| name.to_string())
        .collect();
    let path = package_path.to_string_lossy().into_owned();
    let commands = zen_core::install::package_install_commands(method, &path, &available, elevated);
    if commands.is_empty() {
        return Err(
            "No supported package manager was found (tried apt-get, apt, dpkg, dnf, zypper, rpm)."
                .to_string(),
        );
    }
    let log = zen_platform::process::update_temp_dir().join("apply_update_package.log");
    let mut errors: Vec<String> = Vec::new();
    for command in &commands {
        let Some(program) = command.first() else {
            continue;
        };
        let output = std::process::Command::new(program)
            .args(&command[1..])
            .output();
        match output {
            Ok(output) if output.status.success() => {
                let relaunch = zen_platform::process::spawn_relaunch_after(launch_exe, &log)
                    .map_err(|error| format!("Cannot relaunch the application: {error}"))?;
                return Ok(json!({
                    "mode": "installed",
                    "method": method.as_str(),
                    "command": command,
                    "returncode": 0,
                    "relaunch_pid": relaunch,
                }));
            }
            Ok(output) => errors.push(format!(
                "{program} exited {}: {}",
                output.status.code().unwrap_or(-1),
                String::from_utf8_lossy(&output.stderr).trim()
            )),
            Err(error) => errors.push(format!("{program}: {error}")),
        }
    }
    Err(format!(
        "Package installation failed. {}",
        errors.join(" | ")
    ))
}

#[cfg(target_os = "linux")]
fn spawn_tar_helper(
    archive: &Path,
    install_root: &Path,
    launch_exe: &Path,
    parent_pid: u32,
    elevated: bool,
) -> Result<Value, String> {
    if !archive.is_file() {
        return Err(format!("Update archive not found: {}", archive.display()));
    }
    let log =
        zen_platform::process::update_temp_dir().join(format!("apply_update_{}.log", now_epoch()));
    // Called from the UI (PyO3) `current_exe` is the app, not the sidecar, so
    // look for `zapret-zen-core` next to the install tree/launcher or on PATH.
    let sidecar = [
        install_root.join("zapret-zen-core"),
        launch_exe
            .parent()
            .map(|parent| parent.join("zapret-zen-core"))
            .unwrap_or_default(),
        zen_platform::probe::find_program("zapret-zen-core").unwrap_or_default(),
    ]
    .into_iter()
    .find(|path| path.is_file());
    let Some(sidecar) = sidecar else {
        if elevated {
            return Err(
                "The update helper `zapret-zen-core` was not found next to the application."
                    .to_string(),
            );
        }
        return spawn_shell_tar_helper(archive, install_root, launch_exe, parent_pid, &log);
    };
    let args = vec![
        "apply-update".to_string(),
        "--archive".to_string(),
        archive.to_string_lossy().into_owned(),
        "--install-root".to_string(),
        install_root.to_string_lossy().into_owned(),
        "--parent-pid".to_string(),
        parent_pid.to_string(),
        "--relaunch".to_string(),
        launch_exe.to_string_lossy().into_owned(),
        "--log".to_string(),
        log.to_string_lossy().into_owned(),
    ];
    let pid = zen_platform::process::spawn_detached(&sidecar, &args, &log, None, elevated)
        .map_err(|error| format!("Cannot start the update helper: {error}"))?;
    Ok(json!({
        "mode": "detached",
        "helper": "sidecar",
        "pid": pid,
        "log": log.to_string_lossy(),
    }))
}

/// POSIX fallback when the sidecar is absent: wait for the UI, swap the tree.
#[cfg(target_os = "linux")]
fn spawn_shell_tar_helper(
    archive: &Path,
    install_root: &Path,
    launch_exe: &Path,
    parent_pid: u32,
    log: &Path,
) -> Result<Value, String> {
    let body = format!(
        "#!/bin/sh\nset -eu\npid={parent_pid}\nsrc={src}\ndst={dst}\napp={app}\nlog={log}\npreserve=\"data mods configs cache logs backups portable.flag\"\nwhile kill -0 \"$pid\" 2>/dev/null; do sleep 0.3; done\nstage=\"${{dst}}.update-$$\"\nold=\"${{dst}}.old-$$\"\nrm -rf \"$stage\" \"$old\"\nmkdir -p \"$stage\"\ntar -xzf \"$src\" -C \"$stage\"\npayload=\"$stage\"\nfor candidate in \"$stage\"/*; do\n  if [ -d \"$candidate\" ] && [ -x \"$candidate/zapret-zen\" ]; then payload=\"$candidate\"; break; fi\ndone\nif [ ! -x \"$payload/zapret-zen\" ]; then\n  echo \"update payload has no zapret-zen executable\" >>\"$log\"\n  rm -rf \"$stage\"\n  exit 1\nfi\nif [ -d \"$dst\" ]; then mv \"$dst\" \"$old\"; fi\nif ! mv \"$payload\" \"$dst\"; then\n  if [ -d \"$old\" ]; then mv \"$old\" \"$dst\"; fi\n  rm -rf \"$stage\"\n  exit 1\nfi\nfor name in $preserve; do\n  if [ -e \"$old/$name\" ] && [ ! -e \"$dst/$name\" ]; then mv \"$old/$name\" \"$dst/$name\"; fi\ndone\nrm -rf \"$old\" \"$stage\"\nsetsid \"$app\" >>\"$log\" 2>&1 &\n",
        src = sh_quote(&archive.to_string_lossy()),
        dst = sh_quote(&install_root.to_string_lossy()),
        app = sh_quote(&launch_exe.to_string_lossy()),
        log = sh_quote(&log.to_string_lossy()),
    );
    let (pid, _) =
        zen_platform::process::spawn_shell_script(&format!("apply_tar_{parent_pid}.sh"), &body)
            .map_err(|error| format!("Cannot start the update helper: {error}"))?;
    Ok(json!({
        "mode": "detached",
        "helper": "shell",
        "pid": pid,
        "log": log.to_string_lossy(),
    }))
}

#[cfg(target_os = "linux")]
fn sh_quote(value: &str) -> String {
    format!("'{}'", value.replace('\'', "'\\''"))
}

/// Wait for the app to exit, atomically replace its AppImage and relaunch it.
#[cfg(target_os = "linux")]
fn spawn_appimage_helper(
    package: &Path,
    target: &Path,
    temp_root: &str,
    parent_pid: u32,
) -> Result<Value, String> {
    let log =
        zen_platform::process::update_temp_dir().join(format!("apply_appimage_{parent_pid}.log"));
    let body = format!(
        "#!/bin/sh\nset -eu\npid={parent_pid}\nsrc={src}\ndst={dst}\ntmp_root={tmp_root}\nlog={log}\nwhile kill -0 \"$pid\" 2>/dev/null; do sleep 0.3; done\ndir=\"$(dirname \"$dst\")\"\nbase=\"$(basename \"$dst\")\"\nstaging=\"$dir/.${{base}}.update-$$\"\nrm -f \"$staging\"\ncp \"$src\" \"$staging\"\nchmod 0755 \"$staging\"\nbackup=\"$dir/.${{base}}.bak\"\nif [ -f \"$dst\" ]; then cp -p \"$dst\" \"$backup\" || true; fi\nif ! mv -f \"$staging\" \"$dst\"; then\n  rm -f \"$staging\"\n  echo \"AppImage replacement failed\" >>\"$log\"\n  exit 1\nfi\nif [ -n \"$tmp_root\" ] && [ -d \"$tmp_root\" ]; then rm -rf \"$tmp_root\" || true; fi\nsetsid \"$dst\" >>\"$log\" 2>&1 &\n",
        src = sh_quote(&package.to_string_lossy()),
        dst = sh_quote(&target.to_string_lossy()),
        tmp_root = sh_quote(temp_root),
        log = sh_quote(&log.to_string_lossy()),
    );
    let name = format!("apply_appimage_{parent_pid}.sh");
    let (pid, _) = zen_platform::process::spawn_shell_script(&name, &body)
        .map_err(|error| format!("Cannot start the update helper: {error}"))?;
    Ok(json!({
        "mode": "detached",
        "helper": "shell",
        "pid": pid,
        "log": log.to_string_lossy(),
        "target_path": target.to_string_lossy(),
    }))
}

/// Apply a prepared update (`launch_update`).
///
/// * Linux `.deb`/`.rpm` — run the package manager synchronously and relaunch.
/// * Linux `.tar.gz` — hand the archive to a detached sidecar that waits for
///   the UI (`parent_pid`) to exit, swaps the tree and relaunches.
/// * Windows — spawn the detached PowerShell updater.
#[cfg(target_os = "linux")]
pub fn launch_app_update(
    paths: &AppPaths,
    prepared: &Value,
    parent_pid: u32,
    launch_exe: &Path,
    elevated: bool,
) -> Result<Value, String> {
    let kind = text_field(prepared, "kind");
    let method = InstallMethod::parse(&text_field(prepared, "install_method"))
        .unwrap_or(InstallMethod::Windows);
    if let Some(reason) = zen_core::install::update_block_reason(method) {
        return Err(reason.to_string());
    }
    let launch = if launch_exe.as_os_str().is_empty() {
        paths.install_root.join("zapret-zen")
    } else {
        launch_exe.to_path_buf()
    };
    if kind == "package" && matches!(method, InstallMethod::LinuxDeb | InstallMethod::LinuxRpm) {
        let package = PathBuf::from(text_field(prepared, "package_path"));
        return launch_linux_package(method, &package, elevated, &launch);
    }
    if kind == "tar_gz" {
        let value = text_field(prepared, "archive_path");
        let archive = if value.is_empty() {
            PathBuf::from(text_field(prepared, "package_path"))
        } else {
            PathBuf::from(value)
        };
        return spawn_tar_helper(&archive, &paths.install_root, &launch, parent_pid, elevated);
    }
    if kind == "appimage" || method == InstallMethod::LinuxAppImage {
        let package = PathBuf::from(text_field(prepared, "package_path"));
        if !package.is_file() {
            return Err(format!("Update package not found: {}", package.display()));
        }
        let env_target = current_appimage_path();
        let target_value = if env_target.is_empty() {
            text_field(prepared, "target_path")
        } else {
            env_target
        };
        if target_value.is_empty() {
            return Err(
                "The path of the running AppImage is unknown; download the new AppImage from the release page."
                    .to_string(),
            );
        }
        let target = PathBuf::from(&target_value);
        if target == package {
            return Err("The update package is the currently running AppImage.".to_string());
        }
        if let Some(parent) = target.parent() {
            if !parent.is_dir() || !zen_platform::probe::dir_is_writable(parent) {
                return Err(format!(
                    "The AppImage directory is not writable: {}",
                    parent.display()
                ));
            }
        }
        return spawn_appimage_helper(
            &package,
            &target,
            &text_field(prepared, "temp_root"),
            parent_pid,
        );
    }
    let _ = (kind, parent_pid);
    Err("This update package is for Windows and cannot be applied on this system.".to_string())
}

/// Windows: unpacked portable payload applied by a detached PowerShell script.
#[cfg(windows)]
pub fn launch_app_update(
    paths: &AppPaths,
    prepared: &Value,
    parent_pid: u32,
    launch_exe: &Path,
    _elevated: bool,
) -> Result<Value, String> {
    let method = InstallMethod::parse(&text_field(prepared, "install_method"))
        .unwrap_or(InstallMethod::Windows);
    if let Some(reason) = zen_core::install::update_block_reason(method) {
        return Err(reason.to_string());
    }
    let extract_root = PathBuf::from(text_field(prepared, "extract_root"));
    let temp_root = PathBuf::from(text_field(prepared, "temp_root"));
    if !extract_root.is_dir() {
        return Err("The prepared update payload is missing.".to_string());
    }
    let value = text_field(prepared, "launch_exe");
    let launch = if !value.is_empty() {
        PathBuf::from(value)
    } else if !launch_exe.as_os_str().is_empty() {
        launch_exe.to_path_buf()
    } else {
        extract_root.join("zapret_zen.exe")
    };
    let pid = super::win_update::spawn_apply(
        parent_pid,
        &extract_root,
        &paths.install_root,
        &launch,
        &temp_root,
    )
    .inspect_err(|_| {
        let _ = std::fs::remove_dir_all(&temp_root);
    })?;
    Ok(json!({
        "mode": "detached",
        "helper": "powershell",
        "pid": pid,
    }))
}

#[cfg(not(any(target_os = "linux", windows)))]
pub fn launch_app_update(
    _paths: &AppPaths,
    _prepared: &Value,
    _parent_pid: u32,
    _launch_exe: &Path,
    _elevated: bool,
) -> Result<Value, String> {
    Err("Applying updates is not supported on this platform.".to_string())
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

    fn write_raw_state(paths: &AppPaths, state: Value) {
        std::fs::write(
            update_state_path(paths),
            serde_json::to_vec_pretty(&state).unwrap(),
        )
        .unwrap();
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
    fn prepare_refuses_same_or_older_version() {
        let paths = temp_paths("prepare-guard");
        let mut progress = |_stage: &str,
                            _detail: &str,
                            _fraction: Option<f64>,
                            _received: u64,
                            _total: u64|
         -> bool { true };
        let same = json!({
            "current_version": "3.1b10",
            "latest_version": "3.1b10",
            "asset_name": "zapret_zen_3.1b10_portable_win_x64.zip",
            "asset_url": "https://example.invalid/a.zip",
        });
        let error = prepare_app_update(
            &paths,
            &same,
            InstallMethod::Windows,
            TargetArch::X86_64,
            &mut progress,
        )
        .unwrap_err();
        assert!(error.contains("not newer"), "{error}");

        let older = json!({
            "current_version": "3.1b10",
            "latest_version": "3.1b9",
            "asset_name": "zapret_zen_3.1b9_portable_win_x64.zip",
            "asset_url": "https://example.invalid/a.zip",
        });
        let error = prepare_app_update(
            &paths,
            &older,
            InstallMethod::Windows,
            TargetArch::X86_64,
            &mut progress,
        )
        .unwrap_err();
        assert!(error.contains("not newer"), "{error}");
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    fn appimage_bytes() -> Vec<u8> {
        let mut bytes = vec![0_u8; 64];
        bytes[0..4].copy_from_slice(b"\x7fELF");
        bytes[8..11].copy_from_slice(b"AI\x02");
        bytes
    }

    #[test]
    fn appimage_validation_checks_the_magic() {
        let dir = std::env::temp_dir().join(format!("zen-appimage-check-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let good = dir.join("good.AppImage");
        std::fs::write(&good, appimage_bytes()).unwrap();
        assert!(validate_appimage_file(&good).is_ok());
        let bad = dir.join("bad.AppImage");
        std::fs::write(&bad, b"not an appimage").unwrap();
        assert!(validate_appimage_file(&bad).is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn local_appimage_prepare_and_stage_roundtrip() {
        let paths = temp_paths("appimage-stage");
        let image = paths.install_root.join("Zapret-Zen-x86_64.AppImage");
        std::fs::write(&image, appimage_bytes()).unwrap();

        let prepared = prepare_local_update(&image, InstallMethod::LinuxAppImage).unwrap();
        assert_eq!(prepared["kind"], "appimage");
        assert_eq!(prepared["install_method"], "linux_appimage");
        assert_eq!(prepared["package_path"], image.to_string_lossy().as_ref());
        assert!(
            prepare_local_update(&image, InstallMethod::Windows)
                .unwrap_err()
                .contains("selected package is linux_appimage")
        );

        let staged = stage_prepared_update(&paths, &prepared).unwrap();
        assert_eq!(staged["kind"], "appimage");
        assert_eq!(staged["install_method"], "linux_appimage");
        let staged_package = staged["package_path"].as_str().unwrap();
        assert!(Path::new(staged_package).is_file());
        let info = staged_update_info(&paths).unwrap();
        assert_eq!(info["kind"], "appimage");
        let consumed = consume_staged_update(&paths).unwrap();
        assert_eq!(consumed["package_path"], staged["package_path"]);
        discard_staged_update(&paths);
        assert!(staged_update_info(&paths).is_none());
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn appimage_helper_replaces_and_relaunches_after_parent_exit() {
        let dir = std::env::temp_dir().join(format!("zen-appimage-helper-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let package = dir.join("new.AppImage");
        let target = dir.join("Zapret-Zen-x86_64.AppImage");
        let marker = dir.join("relaunched.txt");
        let script = format!(
            "#!/bin/sh\nprintf launched > {}\n",
            sh_quote(&marker.to_string_lossy())
        );
        std::fs::write(&package, &script).unwrap();
        std::fs::write(&target, b"old image").unwrap();

        let mut parent = std::process::Command::new("sleep")
            .arg("0.2")
            .spawn()
            .unwrap();
        let parent_pid = parent.id();
        spawn_appimage_helper(&package, &target, "", parent_pid).unwrap();
        std::thread::sleep(std::time::Duration::from_millis(300));
        let _ = parent.wait();

        let mut launched = false;
        for _ in 0..100 {
            if marker.is_file() {
                launched = true;
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        assert!(launched, "helper did not relaunch the replacement");
        assert_eq!(std::fs::read_to_string(&target).unwrap(), script);
        let _ = std::fs::remove_dir_all(&dir);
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
        assert!(error.contains("AppImage"));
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
    fn guard_installed_phase_bumps_attempts() {
        let paths = temp_paths("guard-installed");
        write_update_state(&paths, json!({"phase": "installed", "backup_id": "b1"}));
        let spawn = |_: &AppPaths, _: &str, _: u32| Err("no spawn".to_string());
        assert_eq!(evaluate_state(&paths, true, 0, true, spawn), "continue");
        let state = read_update_state(&paths);
        assert_eq!(state["phase"], "launching");
        assert_eq!(state["attempts"], 1);
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn guard_recent_launching_is_left_alone() {
        let paths = temp_paths("guard-recent");
        write_update_state(
            &paths,
            json!({"phase": "launching", "backup_id": "b1", "attempts": 1}),
        );
        let spawn = |_: &AppPaths, _: &str, _: u32| -> Result<u32, String> {
            panic!("must not spawn a rollback during the grace window")
        };
        assert_eq!(evaluate_state(&paths, true, 0, true, spawn), "continue");
        assert_eq!(read_update_state(&paths)["phase"], "launching");
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn guard_stale_launching_rolls_back_and_discards_staging() {
        let paths = temp_paths("guard-stale");
        let staging = staging_dir(&paths);
        std::fs::create_dir_all(&staging).unwrap();
        std::fs::write(staging.join(updates::PENDING_UPDATE_FILE), b"{}").unwrap();
        let stale = updates::format_epoch(now_epoch() - 600, true);
        write_raw_state(
            &paths,
            json!({"phase": "launching", "backup_id": "b1", "attempts": 1, "updated_at": stale}),
        );
        let calls = std::cell::Cell::new(0);
        let spawn = |_: &AppPaths, id: &str, _: u32| {
            calls.set(calls.get() + 1);
            assert_eq!(id, "b1");
            Ok(42)
        };
        assert_eq!(evaluate_state(&paths, true, 7, true, spawn), "rollback");
        assert_eq!(calls.get(), 1);
        assert_eq!(read_update_state(&paths)["phase"], "rolling_back");
        assert!(!staging.exists());
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn guard_exhausted_rollback_marks_unhealthy() {
        let paths = temp_paths("guard-unhealthy");
        let staging = staging_dir(&paths);
        std::fs::create_dir_all(&staging).unwrap();
        let stale = updates::format_epoch(now_epoch() - 600, true);
        write_raw_state(
            &paths,
            json!({"phase": "launching", "backup_id": "b1", "attempts": 2, "updated_at": stale}),
        );
        let spawn = |_: &AppPaths, _: &str, _: u32| -> Result<u32, String> {
            panic!("attempts are exhausted")
        };
        assert_eq!(evaluate_state(&paths, true, 0, true, spawn), "continue");
        assert_eq!(read_update_state(&paths)["phase"], "unhealthy");
        assert!(!staging.exists());
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn guard_skips_when_not_packaged_or_not_windows() {
        let paths = temp_paths("guard-skip");
        write_update_state(&paths, json!({"phase": "installed"}));
        let spawn = |_: &AppPaths, _: &str, _: u32| Ok(1);
        assert_eq!(evaluate_state(&paths, false, 0, true, spawn), "continue");
        assert_eq!(evaluate_state(&paths, true, 0, false, spawn), "continue");
        assert_eq!(read_update_state(&paths)["phase"], "installed");
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn healthy_confirmation_is_recorded() {
        let paths = temp_paths("guard-healthy");
        write_update_state(&paths, json!({"phase": "launching"}));
        confirm_launch_healthy(&paths);
        assert_eq!(read_update_state(&paths)["phase"], "healthy");
        let _ = std::fs::remove_dir_all(paths.install_root);
    }

    #[test]
    fn build_stamp_is_written_for_packaged_builds() {
        let paths = temp_paths("stamp-write");
        assert!(!paths.cache_dir.join(BUILD_STAMP_FILE).exists());
        record_installed_build_stamp(&paths, false);
        assert!(!paths.cache_dir.join(BUILD_STAMP_FILE).exists());
        record_installed_build_stamp(&paths, true);
        let stamp = paths.cache_dir.join(BUILD_STAMP_FILE);
        let text = std::fs::read_to_string(&stamp).unwrap();
        let value: Value = serde_json::from_str(&text).unwrap();
        assert!(
            value["installed_at"]
                .as_str()
                .is_some_and(|text| text.contains('T'))
        );
        assert!(
            value["exe_mtime"]
                .as_str()
                .is_some_and(|text| text.contains('T'))
        );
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
