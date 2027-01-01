//! Pure parts of `updates.py`: release parsing, asset picking, version and
//! hotfix rules, the check cache and update staging.
//!
//! HTTP and the app's own file system stay behind injected closures; this
//! module only turns fetched JSON/text into the result dict the UI reads, and
//! decides which cached result is still valid. Results keep Python's key order.

use std::collections::BTreeMap;

use serde_json::{Map, Value, json};

use crate::autotune::{cache_is_fresh, compare_versions, version_key};
use crate::install::{self, InstallMethod, TargetArch};
use crate::paths::AppPaths;

/// App repository URL (`UpdatesManager.REPO_URL`).
pub const REPO_URL: &str = "https://github.com/peshk0v/Zapret-Zen";
/// SourceForge project page (`SOURCEFORGE_PROJECT_URL`).
pub const SOURCEFORGE_PROJECT_URL: &str = "https://sourceforge.net/projects/zapret-zen";
/// Codeberg mirror (`CODEBERG_PROJECT_URL`).
pub const CODEBERG_PROJECT_URL: &str = "https://codeberg.org/peshk0v/Zapret-Zen";
/// Codeberg releases page (`CODEBERG_RELEASES_URL`).
pub const CODEBERG_RELEASES_URL: &str = "https://codeberg.org/peshk0v/Zapret-Zen/releases";
/// GitHub releases Atom feed (`ATOM_FEED`), used when the API is rate-limited.
pub const ATOM_FEED: &str = "https://github.com/peshk0v/Zapret-Zen/releases.atom";
/// Check-result cache file (`_CACHE_FILE`).
pub const CACHE_FILE: &str = "app_update_check.json";
/// Check-result cache TTL (`_CACHE_TTL_SECONDS`).
pub const CACHE_TTL_SECONDS: u64 = 3600;
/// Tolerance for a same-version hotfix (`+ 300` seconds).
pub const HOTFIX_TOLERANCE_SECONDS: f64 = 300.0;
/// Staged update directory inside `cache/`.
pub const PENDING_UPDATE_DIR: &str = "pending_update";
/// Staged update manifest file.
pub const PENDING_UPDATE_FILE: &str = "pending_update.json";

/// Parsed release entry (`_normalize_release_entries` / `_normalize_atom_entries`).
#[derive(Debug, Clone, PartialEq)]
pub struct ReleaseEntry {
    pub version: String,
    pub body: String,
    pub html_url: String,
    pub published_at: String,
    pub updated_at: String,
}

/// `_version_key(version)` (re-exported for parity tests).
pub fn version_key_of(version: &str) -> Vec<i64> {
    version_key(version)
}

/// A parsed release entry together with its raw `assets` array.
#[derive(Debug, Clone, PartialEq)]
pub struct ParsedRelease {
    pub entry: ReleaseEntry,
    pub assets: Vec<Value>,
}

/// `_normalize_release_entries` plus the assets of each release.
///
/// Drops non-objects, drafts and (unless `include_prerelease`) prereleases,
/// reads `tag_name` or `name` with a leading `v` stripped, then sorts by
/// version descending. Python's `sort(key=..., reverse=True)` is stable, so
/// equal versions keep their input order.
pub fn parse_release_payload(payload: &Value, include_prerelease: bool) -> Vec<ParsedRelease> {
    let Some(items) = payload.as_array() else {
        return Vec::new();
    };
    let mut releases = Vec::new();
    for item in items {
        if !item.is_object() {
            continue;
        }
        if item.get("draft").is_some_and(crate::jsonio::python_truthy) {
            continue;
        }
        if !include_prerelease
            && item
                .get("prerelease")
                .is_some_and(crate::jsonio::python_truthy)
        {
            continue;
        }
        let tag = item
            .get("tag_name")
            .map(crate::jsonio::python_str)
            .unwrap_or_default();
        let name = item
            .get("name")
            .map(crate::jsonio::python_str)
            .unwrap_or_default();
        let raw = if tag.is_empty() { name } else { tag };
        let version = raw.trim().trim_start_matches('v').to_string();
        if version.is_empty() {
            continue;
        }
        let html = item
            .get("html_url")
            .map(crate::jsonio::python_str)
            .unwrap_or_default();
        releases.push(ParsedRelease {
            entry: ReleaseEntry {
                version,
                body: item
                    .get("body")
                    .map(crate::jsonio::python_str)
                    .unwrap_or_default(),
                html_url: if html.is_empty() {
                    format!("{REPO_URL}/releases")
                } else {
                    html
                },
                published_at: item
                    .get("published_at")
                    .map(crate::jsonio::python_str)
                    .unwrap_or_default(),
                updated_at: item
                    .get("updated_at")
                    .map(crate::jsonio::python_str)
                    .unwrap_or_default(),
            },
            assets: item
                .get("assets")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default(),
        });
    }
    releases.sort_by(|left, right| compare_versions(&right.entry.version, &left.entry.version));
    releases
}

/// `_normalize_release_entries(payload, include_prerelease)`.
pub fn normalize_release_entries(payload: &Value, include_prerelease: bool) -> Vec<ReleaseEntry> {
    parse_release_payload(payload, include_prerelease)
        .into_iter()
        .map(|release| release.entry)
        .collect()
}

/// Build a check result from `parse_release_payload` output.
///
/// `source` tags the result (`codeberg`, `sourceforge`) and adjusts the release
/// URL for mirrors, exactly like the Python fallbacks.
pub fn compose_from_parsed(
    releases: &[ParsedRelease],
    current_version: &str,
    method: InstallMethod,
    arch: TargetArch,
    installed_stamp: Option<i64>,
    source: &str,
) -> Value {
    if releases.is_empty() {
        let label = match source {
            "codeberg" => "Codeberg",
            "sourceforge" => "SourceForge",
            _ => "GitHub",
        };
        return json!({
            "status": "error",
            "current_version": current_version,
            "latest_version": current_version,
            "error": format!("No {label} releases were found."),
            "html_url": release_page_url(source),
            "releases": [],
            "install_method": method.as_str(),
            "managed_by_package_manager": method.managed_by_package_manager(),
            "self_update_allowed": method.self_update_allowed(),
            "source": source,
        });
    }
    let entries: Vec<ReleaseEntry> = releases.iter().map(|item| item.entry.clone()).collect();
    let assets: Vec<Vec<Value>> = releases.iter().map(|item| item.assets.clone()).collect();
    let mut result = compose_release_result_for(
        &entries,
        &assets,
        current_version,
        method,
        arch,
        installed_stamp,
    );
    if !source.is_empty() {
        result["source"] = Value::String(source.to_string());
    }
    if source == "codeberg"
        && !result
            .get("html_url")
            .map(crate::jsonio::python_str)
            .unwrap_or_default()
            .contains("codeberg.org")
    {
        result["html_url"] = Value::String(CODEBERG_RELEASES_URL.to_string());
    }
    result
}

fn release_page_url(source: &str) -> String {
    match source {
        "codeberg" => CODEBERG_RELEASES_URL.to_string(),
        "sourceforge" => format!("{SOURCEFORGE_PROJECT_URL}/files/"),
        _ => format!("{REPO_URL}/releases"),
    }
}

/// `_is_prerelease_version`: a trailing `b<number>` (e.g. `3.0b1`).
pub fn is_prerelease_version(version: &str) -> bool {
    let lower = version.to_ascii_lowercase();
    match lower.rfind('b') {
        Some(index) => {
            let rest = &lower[index + 1..];
            !rest.is_empty() && rest.bytes().all(|byte| byte.is_ascii_digit())
        }
        None => false,
    }
}

/// `_detect_sourceforge_asset_name`: the first matching download filename.
pub fn sourceforge_asset_name(html: &str, method: InstallMethod, arch: TargetArch) -> String {
    let is_separator = |ch: char| {
        ch.is_whitespace() || matches!(ch, '"' | '\'' | '<' | '>' | '(' | ')' | '[' | ']')
    };
    for token in html.split(is_separator) {
        // A download URL is `…/<asset>` or `…/<asset>/download`; test every
        // path segment so the asset name wins over the trailing verb.
        for segment in token.split('/') {
            let clean = segment.split(['?', '&']).next().unwrap_or(segment);
            let lower = clean.to_ascii_lowercase();
            if method == InstallMethod::Windows {
                let wanted = format!("win_{}.zip", arch.windows());
                if lower.starts_with("zapret") && lower.ends_with(&wanted) {
                    return clean.to_string();
                }
            } else {
                if !lower.contains("zapret") {
                    continue;
                }
                if method == InstallMethod::LinuxAppImage {
                    if install::asset_matches(clean, method, arch) {
                        return clean.to_string();
                    }
                    continue;
                }
                let extension = method.asset_extension();
                let arch_suffix = format!("-linux-{}.{extension}", arch.linux());
                let amd_suffix = format!("-linux-amd64.{extension}");
                if lower.ends_with(&arch_suffix)
                    || (arch == TargetArch::X86_64 && lower.ends_with(&amd_suffix))
                {
                    return clean.to_string();
                }
            }
        }
    }
    String::new()
}

/// `_fetch_latest_via_sourceforge` result from the files page HTML.
pub fn compose_sourceforge_result(
    html: &str,
    current_version: &str,
    method: InstallMethod,
    arch: TargetArch,
    include_prerelease: bool,
) -> Option<Value> {
    let mut versions = extract_sourceforge_versions(html);
    versions.retain(|version| {
        let prerelease = is_prerelease_version(version);
        if include_prerelease {
            prerelease
        } else {
            !prerelease
        }
    });
    let latest = versions.first()?.clone();
    let mut asset_name = sourceforge_asset_name(html, method, arch);
    if asset_name.is_empty() {
        asset_name = install::expected_asset_name(method, arch, &latest);
    }
    let status = if compare_versions(&latest, current_version) == std::cmp::Ordering::Greater {
        "available"
    } else {
        "up-to-date"
    };
    Some(json!({
        "status": status,
        "current_version": current_version,
        "latest_version": latest,
        "html_url": format!("{SOURCEFORGE_PROJECT_URL}/files/"),
        "body": "SourceForge",
        "asset_name": asset_name,
        "asset_url": sourceforge_asset_url(&asset_name),
        "asset_kind": method.asset_kind(),
        "asset_digest": "",
        "install_method": method.as_str(),
        "managed_by_package_manager": method.managed_by_package_manager(),
        "self_update_allowed": method.self_update_allowed(),
        "requires_elevation": method.requires_elevation(),
        "package_manager_hint": method.package_manager_hint(),
        "target_arch": arch.as_str(),
        "is_hotfix": "",
        "source": "sourceforge",
    }))
}

/// `_normalize_atom_entries`: releases from the GitHub Atom feed.
///
/// The feed has no assets, so a same-version hotfix cannot be detected from it.
pub fn normalize_atom_entries(text: &str) -> Vec<ReleaseEntry> {
    let mut entries = Vec::new();
    for block in extract_blocks(text, "entry") {
        let title = html_unescape(&tag_text(block, "title"));
        let href = first_link_href(block);
        let updated = tag_text(block, "updated");
        let content = html_unescape(&tag_text(block, "content"));
        let body: String = strip_tags(&content).trim().chars().take(4000).collect();
        let mut version = extract_release_tag(&href);
        version = version.trim_start_matches('v').to_string();
        if version.is_empty() {
            version = release_title_version(&title);
        }
        if version.is_empty() {
            continue;
        }
        entries.push(ReleaseEntry {
            version,
            body,
            html_url: if href.is_empty() {
                format!("{REPO_URL}/releases")
            } else {
                href
            },
            published_at: updated.clone(),
            updated_at: updated,
        });
    }
    sort_by_version_desc(&mut entries);
    entries
}

/// Build a check result from Atom entries (assets are always empty).
pub fn compose_atom_result(
    entries: &[ReleaseEntry],
    current_version: &str,
    method: InstallMethod,
    arch: TargetArch,
    installed_stamp: Option<i64>,
) -> Value {
    let assets = vec![Vec::new(); entries.len()];
    compose_release_result_for(
        entries,
        &assets,
        current_version,
        method,
        arch,
        installed_stamp,
    )
}

fn extract_blocks<'a>(text: &'a str, name: &str) -> Vec<&'a str> {
    let open = format!("<{name}");
    let close = format!("</{name}>");
    let mut blocks = Vec::new();
    let mut cursor = 0;
    while let Some(relative) = text[cursor..].find(&open) {
        let start = cursor + relative;
        let after = start + open.len();
        let valid = text[after..]
            .chars()
            .next()
            .is_some_and(|ch| ch == '>' || ch == '/' || ch.is_whitespace());
        if !valid {
            cursor = after;
            continue;
        }
        let Some(end_relative) = text[start..].find(&close) else {
            break;
        };
        let end = start + end_relative + close.len();
        blocks.push(&text[start..end]);
        cursor = end;
    }
    blocks
}

fn tag_text(block: &str, tag: &str) -> String {
    let open = format!("<{tag}");
    let close = format!("</{tag}>");
    let Some(start) = block.find(&open) else {
        return String::new();
    };
    let Some(gt) = block[start..].find('>') else {
        return String::new();
    };
    let content_start = start + gt + 1;
    let Some(end) = block[content_start..].find(&close) else {
        return String::new();
    };
    block[content_start..content_start + end].trim().to_string()
}

fn first_link_href(block: &str) -> String {
    let Some(start) = block.find("<link") else {
        return String::new();
    };
    let rest = &block[start..];
    let Some(gt) = rest.find('>') else {
        return String::new();
    };
    attribute_value(&rest[..=gt], "href")
}

fn attribute_value(tag: &str, name: &str) -> String {
    for quote in ['"', '\''] {
        let pattern = format!("{name}={quote}");
        if let Some(start) = tag.find(&pattern) {
            let rest = &tag[start + pattern.len()..];
            if let Some(end) = rest.find(quote) {
                return html_unescape(&rest[..end]);
            }
        }
    }
    String::new()
}

fn strip_tags(text: &str) -> String {
    let mut output = String::with_capacity(text.len());
    let mut inside = false;
    for ch in text.chars() {
        match ch {
            '<' => inside = true,
            '>' => inside = false,
            _ if !inside => output.push(ch),
            _ => {}
        }
    }
    output
}

/// `\s*release\s+v?(.+?)\s*$`, case-insensitive.
fn release_title_version(title: &str) -> String {
    let trimmed = title.trim();
    let lower = trimmed.to_ascii_lowercase();
    let Some(rest) = lower
        .starts_with("release")
        .then(|| trimmed["release".len()..].trim())
    else {
        return String::new();
    };
    let rest = rest
        .strip_prefix('v')
        .or_else(|| rest.strip_prefix('V'))
        .unwrap_or(rest)
        .trim();
    rest.to_string()
}

/// Minimal Atom/XML entity decoder (`&amp;`, `&lt;`, `&gt;`, `&quot;`,
/// `&#39;`, `&apos;` and numeric character references).
pub fn html_unescape(text: &str) -> String {
    let mut output = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(start) = rest.find('&') {
        output.push_str(&rest[..start]);
        let tail = &rest[start..];
        let Some(end) = tail.find(';') else {
            output.push_str(tail);
            return output;
        };
        let entity = &tail[1..end];
        let decoded = match entity {
            "amp" => Some('&'),
            "lt" => Some('<'),
            "gt" => Some('>'),
            "quot" => Some('"'),
            "apos" | "#39" => Some('\''),
            _ => entity
                .strip_prefix('#')
                .and_then(|number| {
                    if let Some(hex) = number
                        .strip_prefix('x')
                        .or_else(|| number.strip_prefix('X'))
                    {
                        u32::from_str_radix(hex, 16).ok()
                    } else {
                        number.parse::<u32>().ok()
                    }
                })
                .and_then(char::from_u32),
        };
        match decoded {
            Some(ch) => {
                output.push(ch);
                rest = &tail[end + 1..];
            }
            None => {
                output.push('&');
                rest = &tail[1..];
            }
        }
    }
    output.push_str(rest);
    output
}

/// Stable descending sort, matching `sorted(..., key=version_key, reverse=True)`.
fn sort_by_version_desc(entries: &mut [ReleaseEntry]) {
    // `sort_by` is stable; reverse the comparator (not the list).
    entries.sort_by(|left, right| compare_versions(&right.version, &left.version));
}

/// `_pick_release_asset`: the asset for the installation method and CPU.
pub fn pick_release_asset(
    assets: &[Value],
    method: InstallMethod,
    arch: TargetArch,
) -> Option<&Value> {
    install::pick_asset(assets, method, arch)
}

/// Is this asset the right one for the method and architecture?
pub fn asset_matches_arch(name: &str, method: InstallMethod, arch: TargetArch) -> bool {
    install::asset_matches(name, method, arch)
}

/// Maps a settings channel (`release`/`prerelease`, plus `stable`/`beta`) to
/// the two channels the release workflow publishes.
pub fn normalize_channel(value: &str) -> &'static str {
    match value.trim().to_ascii_lowercase().as_str() {
        "beta" | "prerelease" | "pre-release" | "pre" => "beta",
        _ => "stable",
    }
}

/// Stable releases never include GitHub prereleases; the beta channel does.
pub fn channel_includes_prerelease(value: &str) -> bool {
    normalize_channel(value) == "beta"
}

/// `_build_sourceforge_asset_url`.
pub fn sourceforge_asset_url(asset_name: &str) -> String {
    let name = asset_name.trim();
    if name.is_empty() {
        return String::new();
    }
    format!("{SOURCEFORGE_PROJECT_URL}/files/{}/download", quote(name))
}

/// `_build_codeberg_asset_url`.
pub fn codeberg_asset_url(asset_name: &str, tag: &str) -> String {
    let name = asset_name.trim();
    let release_tag = tag.trim();
    if name.is_empty() || release_tag.is_empty() {
        return String::new();
    }
    format!(
        "{CODEBERG_PROJECT_URL}/releases/download/{}/{}",
        quote(release_tag),
        quote(name)
    )
}

/// `urllib.parse.quote` with its default safe set (`A-Z a-z 0-9 _ . - ~`).
pub fn quote(value: &str) -> String {
    let mut result = String::new();
    for byte in value.bytes() {
        match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-' | b'~' => {
                result.push(byte as char)
            }
            _ => result.push_str(&format!("%{byte:02X}")),
        }
    }
    result
}

/// `_extract_sourceforge_versions`: version numbers found on the files page.
///
/// The reference regexes accept three-part numbers after a `zapret[ _-]*zen`
/// prefix or inside `/files/(v)?…/`; both are matched here directly.
pub fn extract_sourceforge_versions(html: &str) -> Vec<String> {
    let mut candidates: Vec<String> = Vec::new();
    for version in scan_prefixed_versions(html) {
        if !candidates.contains(&version) {
            candidates.push(version);
        }
    }
    for version in scan_files_versions(html) {
        if !candidates.contains(&version) {
            candidates.push(version);
        }
    }
    let filtered: Vec<String> = candidates
        .into_iter()
        .filter(|item| compare_versions(item, "0.0.0") == std::cmp::Ordering::Greater)
        .collect();
    let mut sorted = filtered;
    sorted.sort_by(|left, right| compare_versions(right, left));
    sorted
}

/// `zapret[\s_-]*zen[^0-9A-Za-z<]{0,24}(?:v)?(\d+\.\d+\.\d+)`, case-insensitive.
fn scan_prefixed_versions(html: &str) -> Vec<String> {
    let lowered = html.to_ascii_lowercase();
    let bytes = lowered.as_bytes();
    let mut versions = Vec::new();
    let mut index = 0;
    while let Some(found) = find_from(&lowered, "zapret", index) {
        let mut cursor = found + "zapret".len();
        while cursor < bytes.len()
            && matches!(bytes[cursor], b' ' | b'\t' | b'\r' | b'\n' | b'_' | b'-')
        {
            cursor += 1;
        }
        if lowered[cursor..].starts_with("zen") {
            cursor += "zen".len();
            let mut skipped = 0;
            while cursor < bytes.len()
                && skipped < 24
                && !bytes[cursor].is_ascii_alphanumeric()
                && bytes[cursor] != b'<'
            {
                cursor += 1;
                skipped += 1;
            }
            if cursor < bytes.len() && bytes[cursor] == b'v' {
                cursor += 1;
            }
            if let Some((version, end)) = triple_version_at(&lowered, cursor) {
                versions.push(version);
                index = end;
                continue;
            }
        }
        index = found + "zapret".len();
    }
    versions
}

/// `/files/(?:v)?(\d+\.\d+\.\d+)/`, case-insensitive.
fn scan_files_versions(html: &str) -> Vec<String> {
    let lowered = html.to_ascii_lowercase();
    let bytes = lowered.as_bytes();
    let mut versions = Vec::new();
    let mut index = 0;
    while let Some(found) = find_from(&lowered, "/files/", index) {
        let mut cursor = found + "/files/".len();
        if cursor < bytes.len() && bytes[cursor] == b'v' {
            cursor += 1;
        }
        if let Some((version, end)) = triple_version_at(&lowered, cursor) {
            if end < bytes.len() && bytes[end] == b'/' {
                versions.push(version);
                index = end;
                continue;
            }
        }
        index = found + "/files/".len();
    }
    versions
}

fn find_from(haystack: &str, needle: &str, from: usize) -> Option<usize> {
    haystack
        .get(from..)?
        .find(needle)
        .map(|offset| from + offset)
}

/// Parse `\d+\.\d+\.\d+` at `start`, returning the text and the end index.
fn triple_version_at(text: &str, start: usize) -> Option<(String, usize)> {
    let bytes = text.as_bytes();
    let mut cursor = start;
    let mut version = String::new();
    for part in 0..3 {
        if part > 0 {
            if cursor < bytes.len() && bytes[cursor] == b'.' {
                version.push('.');
                cursor += 1;
            } else {
                return None;
            }
        }
        let digits_start = cursor;
        while cursor < bytes.len() && bytes[cursor].is_ascii_digit() {
            cursor += 1;
        }
        if cursor == digits_start {
            return None;
        }
        version.push_str(&text[digits_start..cursor]);
    }
    Some((version, cursor))
}

/// `_extract_release_tag`: the `tag` segment of a release URL, unquoted.
pub fn extract_release_tag(url: &str) -> String {
    let Some(rest) = url.split("/releases/tag/").nth(1) else {
        return String::new();
    };
    let tag: String = rest
        .chars()
        .take_while(|ch| *ch != '/' && *ch != '?' && *ch != '#')
        .collect();
    unquote(&tag)
}

/// `_codeberg_tag_candidates`: extracted tag, version, and `v{version}`.
pub fn codeberg_tag_candidates(html_url: &str, latest_version: &str) -> Vec<String> {
    let mut candidates = Vec::new();
    let extracted = extract_release_tag(html_url);
    if !extracted.is_empty() {
        candidates.push(extracted);
    }
    let version = latest_version.trim();
    for candidate in [
        version.to_string(),
        if version.is_empty() {
            String::new()
        } else {
            format!("v{version}")
        },
    ] {
        if !candidate.is_empty() && !candidates.contains(&candidate) {
            candidates.push(candidate);
        }
    }
    candidates
}

/// `urllib.parse.unquote` for percent-encoded UTF-8.
pub fn unquote(value: &str) -> String {
    let bytes = value.as_bytes();
    let mut out: Vec<u8> = Vec::with_capacity(bytes.len());
    let mut index = 0;
    while index < bytes.len() {
        if bytes[index] == b'%' && index + 2 < bytes.len() {
            let hex = &value[index + 1..index + 3];
            if let Ok(byte) = u8::from_str_radix(hex, 16) {
                out.push(byte);
                index += 3;
                continue;
            }
        }
        out.push(bytes[index]);
        index += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// `_friendly_network_error` applied to a status/description tag.
pub fn friendly_network_error(kind: &str) -> String {
    match kind {
        "winerror-10060" => "Connection timed out (WinError 10060). Please check your network connection and try again.".into(),
        "timeout" => "Connection timed out. Please check your network connection and try again.".into(),
        "certificate" => "Unable to verify the server certificate on this system. Please try again later.".into(),
        "not-found" => "The requested update was not found on the update server.".into(),
        _ => "Unable to reach the update server. Please check your network connection and try again.".into(),
    }
}

/// `_friendly_download_error` from the collected per-mirror messages.
pub fn friendly_download_error(errors: &[String]) -> String {
    let combined = errors.join("\n");
    let lower = combined.to_ascii_lowercase();
    if combined.contains("10060") || lower.contains("winerror 10060") {
        return "Connection timed out (WinError 10060) while downloading the update. Please check your network connection and try again.".into();
    }
    if lower.contains("timed out") || lower.contains("timeout") {
        return "Connection timed out while downloading the update. Please check your network connection and try again.".into();
    }
    if lower.contains("certificate_verify_failed") {
        return "Unable to verify the update server certificate. Please try again later.".into();
    }
    if combined.contains("404") {
        return "The requested update was not found on any mirror. Please try again later.".into();
    }
    "The update could not be downloaded from any mirror. Please try again later.".into()
}

/// `_parse_github_datetime` result (epoch seconds), tolerant of GitHub formats.
///
/// Only the ISO-8601 form `YYYY-MM-DDTHH:MM:SS[.fff][Z|±HH:MM]` is parsed; the
/// caller treats `None` as "unknown", matching Python's `date-parse` branch.
pub fn parse_github_datetime(value: &str) -> Option<i64> {
    let text = value.trim();
    if text.is_empty() {
        return None;
    }
    let (date_part, rest) = text.split_once('T')?;
    let mut date = date_part.split('-');
    let year: i64 = date.next()?.parse().ok()?;
    let month: i64 = date.next()?.parse().ok()?;
    let day: i64 = date.next()?.parse().ok()?;
    if date.next().is_some() {
        return None;
    }
    let (time_part, offset_seconds) = split_offset(rest)?;
    let mut time = time_part.split(':');
    let hour: i64 = time.next()?.parse().ok()?;
    let minute: i64 = time.next()?.parse().ok()?;
    let second_text = time.next()?;
    let second: i64 = second_text.split('.').next()?.parse().ok()?;
    let days = days_from_civil(year, month, day);
    Some(days * 86400 + hour * 3600 + minute * 60 + second - offset_seconds)
}

/// Split `HH:MM:SS[.fff][Z|±HH:MM]` into the time text and the offset in seconds.
fn split_offset(rest: &str) -> Option<(&str, i64)> {
    if let Some(stripped) = rest.strip_suffix('Z') {
        return Some((stripped, 0));
    }
    // An explicit `+HH:MM` / `-HH:MM` offset after the seconds.
    if rest.len() >= 6 {
        let (time_part, offset_part) = rest.split_at(rest.len() - 6);
        let sign = offset_part.as_bytes().first().copied();
        if matches!(sign, Some(b'+') | Some(b'-')) {
            let mut parts = offset_part[1..].split(':');
            let hours: i64 = parts.next()?.parse().ok()?;
            let minutes: i64 = parts.next()?.parse().ok()?;
            let total = hours * 3600 + minutes * 60;
            let offset = if sign == Some(b'+') { total } else { -total };
            return Some((time_part, offset));
        }
    }
    Some((rest, 0))
}

/// Days since 1970-01-01 for a proleptic Gregorian date (Howard Hinnant).
fn days_from_civil(year: i64, month: i64, day: i64) -> i64 {
    let year = if month <= 2 { year - 1 } else { year };
    let era = if year >= 0 { year } else { year - 399 } / 400;
    let year_of_era = year - era * 400;
    let month_prime = (month + 9) % 12;
    let day_of_year = (153 * month_prime + 2) / 5 + day - 1;
    let day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    era * 146097 + day_of_era - 719468
}

/// `_release_timestamp`: newest of asset/release timestamps (epoch seconds).
///
/// Assets contribute `created_at`/`updated_at` when present; releases otherwise
/// contribute `published_at`/`updated_at`.
pub fn release_timestamp(
    asset: Option<&Value>,
    published_at: &str,
    updated_at: &str,
) -> Option<i64> {
    if let Some(asset) = asset {
        let created = asset
            .get("created_at")
            .map(crate::jsonio::python_str)
            .and_then(|value| parse_github_datetime(&value));
        let updated = asset
            .get("updated_at")
            .map(crate::jsonio::python_str)
            .and_then(|value| parse_github_datetime(&value));
        let best = [created, updated].into_iter().flatten().max();
        if best.is_some() {
            return best;
        }
    }
    let published = parse_github_datetime(published_at);
    let updated = parse_github_datetime(updated_at);
    [published, updated].into_iter().flatten().max()
}

/// `is_same_version_hotfix`: same version, asset present, release newer by
/// more than the tolerance window.
pub fn is_same_version_hotfix(
    current_version: &str,
    latest_version: &str,
    has_asset: bool,
    release_stamp: Option<i64>,
    installed_stamp: Option<i64>,
) -> bool {
    has_asset
        && version_key_of(latest_version) == version_key_of(current_version)
        && release_stamp.is_some()
        && installed_stamp.is_some()
        && release_stamp.unwrap() as f64
            > installed_stamp.unwrap() as f64 + HOTFIX_TOLERANCE_SECONDS
}

/// Build the check result (`_compose_release_result`) from parsed releases.
///
/// `installed_stamp` is the installed build time (epoch seconds) or `None`.
/// The legacy signature is kept for the Windows-only tests and callers; the
/// real updater uses [`compose_release_result_for`].
pub fn compose_release_result(
    releases: &[ReleaseEntry],
    assets_by_index: &[Vec<Value>],
    current_version: &str,
    arm: bool,
    installed_stamp: Option<i64>,
) -> Value {
    compose_release_result_for(
        releases,
        assets_by_index,
        current_version,
        InstallMethod::Windows,
        if arm {
            TargetArch::Aarch64
        } else {
            TargetArch::X86_64
        },
        installed_stamp,
    )
}

/// Build the check result for a concrete installation method and CPU.
pub fn compose_release_result_for(
    releases: &[ReleaseEntry],
    assets_by_index: &[Vec<Value>],
    current_version: &str,
    method: InstallMethod,
    arch: TargetArch,
    installed_stamp: Option<i64>,
) -> Value {
    let Some(latest) = releases.first() else {
        return json!({
            "status": "error",
            "current_version": current_version,
            "latest_version": current_version,
            "error": "No GitHub releases were found.",
            "html_url": format!("{REPO_URL}/releases"),
            "releases": [],
            "install_method": method.as_str(),
            "managed_by_package_manager": method.managed_by_package_manager(),
            "self_update_allowed": method.self_update_allowed(),
        });
    };
    let latest_version = {
        let trimmed = latest.version.trim();
        if trimmed.is_empty() {
            current_version.to_string()
        } else {
            trimmed.to_string()
        }
    };
    let html_url = {
        let trimmed = latest.html_url.trim();
        if trimmed.is_empty() {
            format!("{REPO_URL}/releases")
        } else {
            trimmed.to_string()
        }
    };
    let assets = assets_by_index.first().cloned().unwrap_or_default();
    let asset = pick_release_asset(&assets, method, arch);
    let release_stamp = release_timestamp(asset, &latest.published_at, &latest.updated_at);
    let newer_version =
        compare_versions(&latest_version, current_version) == std::cmp::Ordering::Greater;
    let hotfix = is_same_version_hotfix(
        current_version,
        &latest_version,
        asset.is_some(),
        release_stamp,
        installed_stamp,
    );
    let status = if newer_version || hotfix {
        "available"
    } else {
        "up-to-date"
    };
    let hotfix_id = if hotfix {
        asset
            .and_then(|asset| {
                for key in ["digest", "id", "node_id"] {
                    if let Some(value) = asset.get(key) {
                        if crate::jsonio::python_truthy(value) {
                            return Some(crate::jsonio::python_str(value));
                        }
                    }
                }
                None
            })
            .unwrap_or_default()
    } else {
        String::new()
    };
    let asset_digest = asset
        .and_then(|asset| asset.get("digest").map(crate::jsonio::python_str))
        .map(|value| {
            value
                .trim()
                .trim_start_matches("sha256:")
                .to_ascii_lowercase()
        })
        .filter(|value| install::is_sha256_hex(value))
        .unwrap_or_default();
    let newer_releases: Vec<Value> = releases
        .iter()
        .enumerate()
        .filter(|(index, item)| {
            compare_versions(&item.version, current_version) == std::cmp::Ordering::Greater
                || (*index == 0 && hotfix)
        })
        .map(|(index, item)| {
            let release_assets = assets_by_index.get(index).cloned().unwrap_or_default();
            let release_asset = pick_release_asset(&release_assets, method, arch);
            let release_asset_name = release_asset
                .and_then(|asset| asset.get("name").map(crate::jsonio::python_str))
                .unwrap_or_default();
            let release_asset_url = release_asset
                .and_then(|asset| {
                    asset
                        .get("browser_download_url")
                        .map(crate::jsonio::python_str)
                })
                .unwrap_or_default();
            let release_asset_digest = release_asset
                .and_then(|asset| asset.get("digest").map(crate::jsonio::python_str))
                .map(|value| {
                    value
                        .trim()
                        .trim_start_matches("sha256:")
                        .to_ascii_lowercase()
                })
                .filter(|value| install::is_sha256_hex(value))
                .unwrap_or_default();
            let item_hotfix = index == 0 && hotfix;
            json!({
                "version": item.version,
                "body": item.body,
                "html_url": item.html_url,
                "is_latest": index == 0,
                "is_hotfix": item_hotfix,
                "hotfix_id": if item_hotfix { hotfix_id.clone() } else { String::new() },
                "asset_name": release_asset_name,
                "asset_url": release_asset_url,
                "asset_digest": release_asset_digest,
            })
        })
        .collect();
    let mut result = Map::new();
    result.insert("status".into(), Value::String(status.into()));
    result.insert(
        "current_version".into(),
        Value::String(current_version.into()),
    );
    result.insert("latest_version".into(), Value::String(latest_version));
    result.insert("html_url".into(), Value::String(html_url));
    result.insert("body".into(), Value::String(latest.body.trim().to_string()));
    result.insert(
        "asset_name".into(),
        Value::String(
            asset
                .and_then(|asset| asset.get("name").map(crate::jsonio::python_str))
                .unwrap_or_default(),
        ),
    );
    result.insert(
        "asset_url".into(),
        Value::String(
            asset
                .and_then(|asset| {
                    asset
                        .get("browser_download_url")
                        .map(crate::jsonio::python_str)
                })
                .unwrap_or_default(),
        ),
    );
    result.insert(
        "asset_kind".into(),
        Value::String(method.asset_kind().into()),
    );
    result.insert("asset_digest".into(), Value::String(asset_digest));
    result.insert(
        "install_method".into(),
        Value::String(method.as_str().into()),
    );
    result.insert(
        "managed_by_package_manager".into(),
        Value::Bool(method.managed_by_package_manager()),
    );
    result.insert(
        "self_update_allowed".into(),
        Value::Bool(method.self_update_allowed()),
    );
    result.insert(
        "requires_elevation".into(),
        Value::Bool(method.requires_elevation()),
    );
    result.insert(
        "package_manager_hint".into(),
        Value::String(method.package_manager_hint().into()),
    );
    result.insert("target_arch".into(), Value::String(arch.as_str().into()));
    result.insert("is_hotfix".into(), Value::Bool(hotfix));
    result.insert("hotfix_id".into(), Value::String(hotfix_id));
    result.insert(
        "release_updated_at".into(),
        Value::String(
            release_stamp
                .map(|stamp| format_epoch(stamp, true))
                .unwrap_or_default(),
        ),
    );
    result.insert(
        "installed_build_at".into(),
        Value::String(
            installed_stamp
                .map(|stamp| format_epoch(stamp, true))
                .unwrap_or_default(),
        ),
    );
    result.insert("releases".into(), Value::Array(newer_releases));
    Value::Object(result)
}

/// Minimal ISO-8601 UTC renderer for epoch seconds (`+00:00` suffix).
pub fn format_epoch(stamp: i64, with_offset: bool) -> String {
    let days = stamp.div_euclid(86400);
    let seconds = stamp.rem_euclid(86400);
    let (year, month, day) = civil_from_days(days);
    let text = format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}",
        seconds / 3600,
        (seconds % 3600) / 60,
        seconds % 60
    );
    if with_offset {
        format!("{text}+00:00")
    } else {
        text
    }
}

/// Inverse of `days_from_civil` (Howard Hinnant).
fn civil_from_days(days: i64) -> (i64, i64, i64) {
    let z = days + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let day_of_era = z - era * 146097;
    let year_of_era =
        (day_of_era - day_of_era / 1460 + day_of_era / 36524 - day_of_era / 146096) / 365;
    let year = year_of_era + era * 400;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_prime = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * month_prime + 2) / 5 + 1;
    let month = if month_prime < 10 {
        month_prime + 3
    } else {
        month_prime - 9
    };
    let year = if month <= 2 { year + 1 } else { year };
    (year, month, day)
}

/// `_cached_check_result` decision over a parsed cache file value.
///
/// Returns the cached `result` object when it is `available`/`up-to-date`, for
/// the same current version and branch, and either the TTL is ignored or has
/// not expired.
pub fn cached_check_result(
    cache: &Value,
    current_version: &str,
    update_branch: &str,
    ignore_ttl: bool,
    now_epoch: i64,
) -> Option<Value> {
    let result = cache.get("result")?;
    if !result.is_object() {
        return None;
    }
    let status = result
        .get("status")
        .map(crate::jsonio::python_str)
        .unwrap_or_default();
    if status != "available" && status != "up-to-date" {
        return None;
    }
    let cached_version = result
        .get("current_version")
        .map(crate::jsonio::python_str)
        .unwrap_or_default();
    if !cached_version.is_empty() && cached_version != current_version {
        return None;
    }
    let cached_branch = cache
        .get("branch")
        .map(crate::jsonio::python_str)
        .unwrap_or_default();
    if !update_branch.is_empty() && cached_branch != update_branch {
        return None;
    }
    if ignore_ttl {
        return Some(result.clone());
    }
    let checked_at = cache
        .get("checked_at")
        .map(crate::jsonio::python_str)
        .unwrap_or_default();
    let stamp = parse_github_datetime(&checked_at)?;
    let age = (now_epoch - stamp) as f64;
    if cache_is_fresh(age, CACHE_TTL_SECONDS) {
        Some(result.clone())
    } else {
        None
    }
}

/// The cache payload `_cache_check_result` writes (`checked_at`, `branch`, `result`).
pub fn cache_payload(result: &Value, update_branch: &str, now_epoch: i64) -> Option<Value> {
    let status = result
        .get("status")
        .map(crate::jsonio::python_str)
        .unwrap_or_default();
    if status != "available" && status != "up-to-date" {
        return None;
    }
    let mut object = Map::new();
    object.insert(
        "checked_at".into(),
        Value::String(format_epoch(now_epoch, true)),
    );
    object.insert("branch".into(), Value::String(update_branch.to_string()));
    object.insert("result".into(), result.clone());
    Some(Value::Object(object))
}

/// `check_updates`: the two-row status list (`application`, `mods-index`).
pub fn check_updates_rows(current_version: &str, app_release: &Value) -> Vec<Value> {
    let app = json!({
        "target": "application",
        "current_version": current_version,
        "latest_version": app_release.get("latest_version").map(crate::jsonio::python_str).unwrap_or_else(|| current_version.to_string()),
        "status": app_release.get("status").map(crate::jsonio::python_str).unwrap_or_else(|| "error".to_string()),
        "changelog": app_release.get("body").map(crate::jsonio::python_str).unwrap_or_default(),
    });
    let mods = json!({
        "target": "mods-index",
        "current_version": "pending",
        "latest_version": "pending",
        "status": "ready",
        "changelog": "Local sample index loaded",
    });
    vec![app, mods]
}

/// The path of the check cache inside `cache/`.
pub fn cache_path(paths: &AppPaths) -> std::path::PathBuf {
    paths.cache_dir.join(CACHE_FILE)
}

/// A staged update as recorded in `pending_update.json`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PreparedUpdate {
    pub temp_root: String,
    pub extract_root: String,
    pub launch_exe: String,
    pub version: String,
}

impl PreparedUpdate {
    /// `_extract_update_package` result: `launch_exe` under `extract_root`.
    pub fn new(temp_root: &str, extract_root: &str, version: &str) -> Self {
        Self {
            temp_root: temp_root.to_string(),
            extract_root: extract_root.to_string(),
            launch_exe: format!(
                "{extract_root}{sep}zapret_zen.exe",
                sep = path_sep(extract_root)
            ),
            version: version.to_string(),
        }
    }

    pub fn to_json(&self) -> Value {
        json!({
            "temp_root": self.temp_root,
            "extract_root": self.extract_root,
            "launch_exe": self.launch_exe,
            "version": self.version,
        })
    }

    /// Parse `pending_update.json`, keeping only string values.
    pub fn from_json(value: &Value) -> Option<Self> {
        let object = value.as_object()?;
        let text = |key: &str| {
            object
                .get(key)
                .map(crate::jsonio::python_str)
                .unwrap_or_default()
        };
        Some(Self {
            temp_root: text("temp_root"),
            extract_root: text("extract_root"),
            launch_exe: text("launch_exe"),
            version: text("version"),
        })
    }
}

fn path_sep(path: &str) -> char {
    if path.contains('/') || !path.contains('\\') {
        '/'
    } else {
        '\\'
    }
}

/// `staged_update_info`: the staged manifest when its `launch_exe` is a file.
pub fn staged_update_info(
    manifest: &Value,
    is_file: impl Fn(&str) -> bool,
) -> Option<PreparedUpdate> {
    let info = PreparedUpdate::from_json(manifest)?;
    if is_file(&info.launch_exe) {
        Some(info)
    } else {
        None
    }
}

/// `_resolve_payload_root`: where `zapret_zen.exe` lives inside the archive.
///
/// `children` are the direct subdirectories of the extraction root; the root
/// itself is checked first, then a same-named `zapret_zen` child, then any
/// child that contains the executable.
pub fn resolve_payload_root(
    extract_root: &str,
    children: &[String],
    has_exe: impl Fn(&str) -> bool,
) -> String {
    let sep = path_sep(extract_root);
    if has_exe(extract_root) {
        return extract_root.to_string();
    }
    let named_root = format!("{extract_root}{sep}zapret_zen");
    if has_exe(&named_root) {
        return named_root;
    }
    for child in children {
        if has_exe(child) {
            return child.clone();
        }
    }
    extract_root.to_string()
}

/// Records `record_installed_build_stamp`: only write when the exe changed.
pub fn build_stamp_payload(installed_at: &str, exe_mtime: &str) -> Value {
    let mut object = Map::new();
    object.insert("installed_at".into(), Value::String(installed_at.into()));
    object.insert("exe_mtime".into(), Value::String(exe_mtime.into()));
    Value::Object(object)
}

/// Does the stamp need updating for this executable mtime?
pub fn needs_build_stamp(existing: &Value, exe_mtime: &str) -> bool {
    let same_mtime = existing
        .get("exe_mtime")
        .map(crate::jsonio::python_str)
        .unwrap_or_default();
    let has_installed = existing.get("installed_at").is_some();
    !(same_mtime == exe_mtime && has_installed)
}

/// A map of `target -> latest_version` from `check_component_updates`.
///
/// `detected` is `component_id -> current version`; components whose latest
/// equals current (or is unknown) are omitted.
pub fn changed_components(
    releases: &BTreeMap<String, String>,
    detected: &BTreeMap<String, String>,
) -> Vec<Value> {
    let mut result = Vec::new();
    for (component_id, latest) in releases {
        let latest = latest.trim();
        let current = detected.get(component_id).map(String::as_str).unwrap_or("");
        if !latest.is_empty() && !current.is_empty() && current != "unknown" && latest != current {
            result.push(json!({
                "component_id": component_id,
                "latest_version": latest,
                "current_version": current,
            }));
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn release_entries_filter_and_sort() {
        let payload = json!([
            {"tag_name": "v1.0.0", "body": "b1", "html_url": "u1", "draft": false, "prerelease": false},
            {"tag_name": "v2.1.0", "body": "b2", "html_url": "u2"},
            {"tag_name": "v9.9.9", "draft": true},
            {"tag_name": "v3.0.0", "prerelease": true},
            {"name": "Plain 4.0.0"},
            {"tag_name": ""},
            "junk"
        ]);
        let entries = normalize_release_entries(&payload, false);
        let versions: Vec<&str> = entries.iter().map(|entry| entry.version.as_str()).collect();
        // `_version_key` pads the numeric base to four components, so
        // `2.1.0` -> (2, 1, 0, 0, 3, 0), `1.0.0` -> (1, 0, 0, 0, 3, 0), and a
        // name without a leading number sorts last.
        assert_eq!(versions, vec!["2.1.0", "1.0.0", "Plain 4.0.0"]);
        // With prereleases the `3.0.0` release joins the list.
        let entries = normalize_release_entries(&payload, true);
        assert!(entries.iter().any(|entry| entry.version == "3.0.0"));
        assert!(entries.iter().any(|entry| entry.version == "Plain 4.0.0"));
    }

    #[test]
    fn parsed_releases_keep_assets_and_sort() {
        let payload = json!([
            {"tag_name": "v1.0.0", "assets": [{"name": "old.zip"}]},
            {"tag_name": "v2.0.0", "assets": [{"name": "new.zip"}]}
        ]);
        let parsed = parse_release_payload(&payload, false);
        assert_eq!(parsed[0].entry.version, "2.0.0");
        assert_eq!(parsed[0].assets[0]["name"], "new.zip");
        assert_eq!(parsed[1].entry.version, "1.0.0");
    }

    #[test]
    fn compose_from_parsed_tags_the_source() {
        let payload = json!([
            {"tag_name": "v2.0.0", "assets": [{"name": "Zapret-Zen-portable-win_x64.zip", "browser_download_url": "dl"}]}
        ]);
        let parsed = parse_release_payload(&payload, false);
        let result = compose_from_parsed(
            &parsed,
            "1.0.0",
            InstallMethod::Windows,
            TargetArch::X86_64,
            None,
            "codeberg",
        );
        assert_eq!(result["status"], "available");
        assert_eq!(result["source"], "codeberg");
        assert_eq!(result["asset_name"], "Zapret-Zen-portable-win_x64.zip");

        let empty = compose_from_parsed(
            &[],
            "1.0.0",
            InstallMethod::Windows,
            TargetArch::X86_64,
            None,
            "codeberg",
        );
        assert_eq!(empty["status"], "error");
        assert!(empty["error"].as_str().unwrap().contains("Codeberg"));
    }

    #[test]
    fn prerelease_detection_matches_the_release_workflow() {
        assert!(is_prerelease_version("3.0b1"));
        assert!(is_prerelease_version("3.0B12"));
        assert!(!is_prerelease_version("3.0.1"));
        assert!(!is_prerelease_version("abc"));
        assert!(!is_prerelease_version("3.0b"));
    }

    #[test]
    fn sourceforge_result_uses_the_page_asset() {
        let html = r#"
            <a href="/files/v2.0.0/">Zapret Zen v2.0.0</a>
            <a href="/files/Zapret-Zen-2.0.0/zapret-zen-v2.0.0-linux-x86_64.deb/download">deb</a>
        "#;
        let name = sourceforge_asset_name(html, InstallMethod::LinuxDeb, TargetArch::X86_64);
        assert_eq!(name, "zapret-zen-v2.0.0-linux-x86_64.deb");
        let result = compose_sourceforge_result(
            html,
            "1.0.0",
            InstallMethod::LinuxDeb,
            TargetArch::X86_64,
            false,
        )
        .unwrap();
        assert_eq!(result["status"], "available");
        assert_eq!(result["latest_version"], "2.0.0");
        assert_eq!(result["source"], "sourceforge");
        assert_eq!(
            result["asset_url"],
            "https://sourceforge.net/projects/zapret-zen/files/zapret-zen-v2.0.0-linux-x86_64.deb/download"
        );
        assert!(
            compose_sourceforge_result(
                "nothing",
                "1.0.0",
                InstallMethod::Windows,
                TargetArch::X86_64,
                false
            )
            .is_none()
        );
    }

    #[test]
    fn sourceforge_result_picks_the_newest_listed_version() {
        let html = r#"<a href="/files/v1.4.0/">old</a><a href="/files/v1.5.0/">stable</a>"#;
        let result = compose_sourceforge_result(
            html,
            "1.0.0",
            InstallMethod::LinuxDeb,
            TargetArch::X86_64,
            false,
        )
        .unwrap();
        assert_eq!(result["latest_version"], "1.5.0");
        // Already newer than the running build -> up to date, no download.
        let current = compose_sourceforge_result(
            html,
            "2.0.0",
            InstallMethod::LinuxDeb,
            TargetArch::X86_64,
            false,
        )
        .unwrap();
        assert_eq!(current["status"], "up-to-date");
    }

    #[test]
    fn atom_entries_parse_title_link_and_body() {
        let feed = r#"<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>Release v2.0.0</title>
    <link href="https://github.com/peshk0v/Zapret-Zen/releases/tag/v2.0.0"/>
    <updated>2024-01-02T00:00:00Z</updated>
    <content type="html">&lt;p&gt;notes &amp; fixes&lt;/p&gt;</content>
  </entry>
  <entry>
    <title>Release v1.0.0</title>
    <link href="https://github.com/peshk0v/Zapret-Zen/releases/tag/v1.0.0"/>
    <updated>2023-01-01T00:00:00Z</updated>
    <content type="html">older</content>
  </entry>
</feed>"#;
        let entries = normalize_atom_entries(feed);
        assert_eq!(entries.len(), 2);
        assert_eq!(entries[0].version, "2.0.0");
        assert_eq!(entries[0].body, "notes & fixes");
        assert_eq!(
            entries[0].html_url,
            "https://github.com/peshk0v/Zapret-Zen/releases/tag/v2.0.0"
        );
        let result = compose_atom_result(
            &entries,
            "1.0.0",
            InstallMethod::Windows,
            TargetArch::X86_64,
            None,
        );
        assert_eq!(result["status"], "available");
        assert_eq!(result["latest_version"], "2.0.0");
        assert_eq!(result["releases"].as_array().unwrap().len(), 1);
    }

    #[test]
    fn atom_entries_fall_back_to_the_title() {
        let feed = r#"<feed><entry><title>Release v3.1.0</title><updated>2024-01-01T00:00:00Z</updated></entry></feed>"#;
        let entries = normalize_atom_entries(feed);
        assert_eq!(entries.len(), 1);
        assert_eq!(entries[0].version, "3.1.0");
        assert!(normalize_atom_entries("<feed></feed>").is_empty());
    }

    #[test]
    fn html_unescape_handles_entities() {
        assert_eq!(
            html_unescape("a &amp; b &lt;c&gt; &#39;d&#39; &#x41;"),
            "a & b <c> 'd' A"
        );
        assert_eq!(html_unescape("plain"), "plain");
        assert_eq!(html_unescape("broken &"), "broken &");
    }

    #[test]
    fn release_entries_default_html_url() {
        let payload = json!([{"tag_name": "1.0.0"}]);
        let entries = normalize_release_entries(&payload, false);
        assert_eq!(entries[0].html_url, format!("{REPO_URL}/releases"));
    }

    #[test]
    fn asset_pick_matches_method_and_arch() {
        let assets = vec![
            json!({"name": "zapret_zen_3.0_portable_win_arm64.zip"}),
            json!({"name": "zapret_zen_3.0_portable_win_x64.zip"}),
            json!({"name": "zapret-zen-v3.0-linux-x86_64.deb"}),
            json!({"name": "zapret-zen-v3.0-linux-x86_64.rpm"}),
            json!({"name": "zapret-zen-v3.0-linux-x86_64.tar.gz"}),
            json!({"name": "zapret-zen-v3.0-linux-aarch64.deb"}),
            json!({"name": "zapret-zen-v3.0-linux-aarch64.rpm"}),
            json!({"name": "zapret-zen-v3.0-linux-aarch64.tar.gz"}),
            json!({"name": "Zapret-Zen-aarch64.AppImage"}),
        ];
        assert_eq!(
            pick_release_asset(&assets, InstallMethod::Windows, TargetArch::X86_64).unwrap()["name"],
            "zapret_zen_3.0_portable_win_x64.zip"
        );
        assert_eq!(
            pick_release_asset(&assets, InstallMethod::Windows, TargetArch::Aarch64).unwrap()["name"],
            "zapret_zen_3.0_portable_win_arm64.zip"
        );
        assert_eq!(
            pick_release_asset(&assets, InstallMethod::LinuxDeb, TargetArch::X86_64).unwrap()["name"],
            "zapret-zen-v3.0-linux-x86_64.deb"
        );
        assert_eq!(
            pick_release_asset(&assets, InstallMethod::LinuxRpm, TargetArch::X86_64).unwrap()["name"],
            "zapret-zen-v3.0-linux-x86_64.rpm"
        );
        assert_eq!(
            pick_release_asset(&assets, InstallMethod::LinuxTarGz, TargetArch::X86_64).unwrap()["name"],
            "zapret-zen-v3.0-linux-x86_64.tar.gz"
        );
        assert_eq!(
            pick_release_asset(&assets, InstallMethod::LinuxDeb, TargetArch::Aarch64).unwrap()["name"],
            "zapret-zen-v3.0-linux-aarch64.deb"
        );
        assert_eq!(
            pick_release_asset(&assets, InstallMethod::LinuxRpm, TargetArch::Aarch64).unwrap()["name"],
            "zapret-zen-v3.0-linux-aarch64.rpm"
        );
        assert_eq!(
            pick_release_asset(&assets, InstallMethod::LinuxTarGz, TargetArch::Aarch64).unwrap()["name"],
            "zapret-zen-v3.0-linux-aarch64.tar.gz"
        );
        assert_eq!(
            pick_release_asset(&assets, InstallMethod::LinuxAppImage, TargetArch::Aarch64).unwrap()
                ["name"],
            "Zapret-Zen-aarch64.AppImage"
        );
        assert!(pick_release_asset(&assets, InstallMethod::LinuxAur, TargetArch::X86_64).is_none());
        assert!(pick_release_asset(&[], InstallMethod::Windows, TargetArch::X86_64).is_none());
        assert!(!asset_matches_arch(
            "win_x64.zip",
            InstallMethod::Windows,
            TargetArch::X86_64
        ));
        assert!(!asset_matches_arch(
            "zapret_zen_3.0_portable_win_x64.zip.bak",
            InstallMethod::Windows,
            TargetArch::X86_64
        ));
        assert!(asset_matches_arch(
            "ZAPRET_ZEN_3.0_PORTABLE_WIN_X64.ZIP",
            InstallMethod::Windows,
            TargetArch::X86_64
        ));
    }

    #[test]
    fn channel_aliases_match_the_settings_values() {
        assert_eq!(normalize_channel("release"), "stable");
        assert_eq!(normalize_channel("stable"), "stable");
        assert_eq!(normalize_channel("prerelease"), "beta");
        assert_eq!(normalize_channel("beta"), "beta");
        assert!(!channel_includes_prerelease("release"));
        assert!(channel_includes_prerelease("prerelease"));
    }

    #[test]
    fn asset_urls_and_quoting() {
        assert_eq!(
            sourceforge_asset_url("Zapret-Zen-portable-win-x64.zip"),
            "https://sourceforge.net/projects/zapret-zen/files/Zapret-Zen-portable-win-x64.zip/download"
        );
        assert_eq!(sourceforge_asset_url("  "), "");
        assert_eq!(
            codeberg_asset_url("a b.zip", "v1.0"),
            "https://codeberg.org/peshk0v/Zapret-Zen/releases/download/v1.0/a%20b.zip"
        );
        assert_eq!(codeberg_asset_url("", "v1"), "");
        assert_eq!(quote("a b/c~d"), "a%20b%2Fc~d");
    }

    #[test]
    fn sourceforge_versions_extracted_and_sorted() {
        let html = r#"
            <a href="/files/Zapret-Zen-1.2.0/">Zapret Zen v1.2.0</a>
            <a href="/files/v2.0.1/">new</a>
            <span>zapret-zen v1.10.0</span>
            <span>Zapret_Zen 3.0.0</span>
            <a href="/files/99/other">ignore</a>
        "#;
        assert_eq!(
            extract_sourceforge_versions(html),
            vec!["3.0.0", "2.0.1", "1.10.0", "1.2.0"]
        );
        assert!(extract_sourceforge_versions("nothing here").is_empty());
    }

    #[test]
    fn release_tag_and_codeberg_candidates() {
        assert_eq!(
            extract_release_tag("https://github.com/x/y/releases/tag/v1.2.3"),
            "v1.2.3"
        );
        assert_eq!(
            extract_release_tag("https://github.com/x/y/releases/tag/v1%2E2"),
            "v1.2"
        );
        assert_eq!(extract_release_tag("no tag"), "");
        assert_eq!(
            codeberg_tag_candidates("https://codeberg.org/x/y/releases/tag/v1.2.3", "1.2.3"),
            vec!["v1.2.3", "1.2.3"]
        );
        assert_eq!(
            codeberg_tag_candidates("", "1.2.3"),
            vec!["1.2.3", "v1.2.3"]
        );
    }

    #[test]
    fn friendly_errors_cover_each_case() {
        assert!(friendly_network_error("winerror-10060").contains("WinError 10060"));
        assert!(friendly_network_error("timeout").contains("timed out"));
        assert!(friendly_network_error("certificate").contains("certificate"));
        assert!(friendly_network_error("not-found").contains("not found"));
        assert!(friendly_network_error("other").contains("Unable to reach"));

        assert!(friendly_download_error(&["x 10060".into()]).contains("WinError 10060"));
        assert!(friendly_download_error(&["a TIMEOUT".into()]).contains("timed out"));
        assert!(
            friendly_download_error(&["CERTIFICATE_VERIFY_FAILED".into()]).contains("certificate")
        );
        assert!(friendly_download_error(&["github: 404".into()]).contains("not found"));
        assert!(friendly_download_error(&["odd".into()]).contains("any mirror"));
    }

    #[test]
    fn github_datetime_parsing() {
        assert_eq!(parse_github_datetime("1970-01-01T00:00:00Z"), Some(0));
        assert_eq!(
            parse_github_datetime("2024-01-01T00:00:00+03:00"),
            Some(1704056400)
        );
        assert_eq!(
            parse_github_datetime("2024-01-01T00:00:00"),
            Some(1704067200)
        );
        assert_eq!(
            parse_github_datetime("2023-07-14T12:30:45.123Z"),
            Some(1689337845)
        );
        assert_eq!(parse_github_datetime(""), None);
        assert_eq!(parse_github_datetime("not-a-date"), None);
    }

    #[test]
    fn epoch_formats_back_to_iso() {
        assert_eq!(format_epoch(0, true), "1970-01-01T00:00:00+00:00");
        assert_eq!(format_epoch(1704067200, true), "2024-01-01T00:00:00+00:00");
        assert_eq!(
            parse_github_datetime(&format_epoch(1704067200, true)),
            Some(1704067200)
        );
    }

    #[test]
    fn hotfix_requires_newer_release_beyond_tolerance() {
        assert!(is_same_version_hotfix(
            "2.0.0",
            "2.0.0",
            true,
            Some(1000),
            Some(600)
        ));
        // Within the 300s window -> not a hotfix.
        assert!(!is_same_version_hotfix(
            "2.0.0",
            "2.0.0",
            true,
            Some(900),
            Some(700)
        ));
        assert!(!is_same_version_hotfix(
            "2.0.0",
            "2.0.0",
            false,
            Some(1000),
            Some(600)
        ));
        assert!(!is_same_version_hotfix(
            "2.0.0",
            "2.1.0",
            true,
            Some(1000),
            Some(600)
        ));
        assert!(!is_same_version_hotfix(
            "2.0.0",
            "2.0.0",
            true,
            None,
            Some(600)
        ));
    }

    #[test]
    fn compose_release_result_available() {
        let releases = vec![
            ReleaseEntry {
                version: "3.0.0".into(),
                body: " notes ".into(),
                html_url: "u".into(),
                published_at: "2024-01-01T00:00:00Z".into(),
                updated_at: "2024-01-01T00:00:00Z".into(),
            },
            ReleaseEntry {
                version: "2.0.0".into(),
                body: "old".into(),
                html_url: "u0".into(),
                published_at: "2023-01-01T00:00:00Z".into(),
                updated_at: "".into(),
            },
        ];
        let assets = vec![vec![
            json!({"name": "Zapret-Zen-portable-win_x64.zip", "browser_download_url": "dl", "created_at": "2024-01-02T00:00:00Z"}),
        ]];
        let result = compose_release_result(&releases, &assets, "2.0.0", false, None);
        assert_eq!(result["status"], "available");
        assert_eq!(result["latest_version"], "3.0.0");
        assert_eq!(result["body"], "notes");
        assert_eq!(result["asset_name"], "Zapret-Zen-portable-win_x64.zip");
        assert_eq!(result["asset_url"], "dl");
        assert_eq!(result["install_method"], "windows");
        assert_eq!(result["managed_by_package_manager"], false);
        assert_eq!(result["self_update_allowed"], true);
        assert_eq!(result["is_hotfix"], false);
        assert_eq!(result["release_updated_at"], "2024-01-02T00:00:00+00:00");
        let newer = result["releases"].as_array().unwrap();
        assert_eq!(newer.len(), 1);
        assert_eq!(newer[0]["version"], "3.0.0");
        assert_eq!(newer[0]["is_latest"], true);
        let keys: Vec<&String> = result.as_object().unwrap().keys().collect();
        assert_eq!(keys[0], "status");
        assert_eq!(keys[1], "current_version");
    }

    #[test]
    fn compose_release_result_up_to_date_and_hotfix() {
        let releases = vec![ReleaseEntry {
            version: "2.0.0".into(),
            body: String::new(),
            html_url: String::new(),
            published_at: "2024-01-01T00:00:00Z".into(),
            updated_at: String::new(),
        }];
        let none = compose_release_result(&releases, &[vec![]], "2.0.0", false, None);
        assert_eq!(none["status"], "up-to-date");
        assert_eq!(none["html_url"], format!("{REPO_URL}/releases"));

        let assets = vec![vec![json!({
            "name": "Zapret-Zen-portable-win_x64.zip",
            "browser_download_url": "dl",
            "created_at": "2024-01-02T00:00:00Z",
            "digest": "sha256:abc"
        })]];
        let installed = parse_github_datetime("2024-01-01T00:00:00Z");
        let hotfix = compose_release_result(&releases, &assets, "2.0.0", false, installed);
        assert_eq!(hotfix["status"], "available");
        assert_eq!(hotfix["is_hotfix"], true);
        assert_eq!(hotfix["hotfix_id"], "sha256:abc");
        let newer = hotfix["releases"].as_array().unwrap();
        assert_eq!(newer.len(), 1);
        assert_eq!(newer[0]["is_hotfix"], true);
    }

    #[test]
    fn compose_release_result_empty() {
        let result = compose_release_result(&[], &[], "1.0.0", false, None);
        assert_eq!(result["status"], "error");
        assert_eq!(result["error"], "No GitHub releases were found.");
        assert_eq!(result["releases"], json!([]));
    }

    #[test]
    fn cache_result_respects_ttl_branch_and_version() {
        let cache = json!({
            "checked_at": "2024-01-01T00:00:00Z",
            "branch": "release",
            "result": {"status": "available", "current_version": "2.0.0", "latest_version": "2.1.0"}
        });
        let now = parse_github_datetime("2024-01-01T00:10:00Z").unwrap();
        assert!(cached_check_result(&cache, "2.0.0", "release", false, now).is_some());
        // Expired TTL -> None, but `ignore_ttl` returns it.
        let later = now + 4000;
        assert!(cached_check_result(&cache, "2.0.0", "release", false, later).is_none());
        assert!(cached_check_result(&cache, "2.0.0", "release", true, later).is_some());
        // Version and branch mismatches.
        assert!(cached_check_result(&cache, "1.9.0", "release", false, now).is_none());
        assert!(cached_check_result(&cache, "2.0.0", "prerelease", false, now).is_none());
        // Unknown status.
        let bad = json!({"result": {"status": "error"}});
        assert!(cached_check_result(&bad, "2.0.0", "", false, now).is_none());
    }

    #[test]
    fn cache_payload_only_for_terminal_status() {
        let now = 0;
        let payload = cache_payload(&json!({"status": "available"}), "release", now).unwrap();
        assert_eq!(payload["checked_at"], "1970-01-01T00:00:00+00:00");
        assert_eq!(payload["branch"], "release");
        assert!(cache_payload(&json!({"status": "error"}), "release", now).is_none());
    }

    #[test]
    fn check_updates_rows_shape() {
        let rows = check_updates_rows(
            "1.0.0",
            &json!({"latest_version": "1.1.0", "status": "available", "body": "c"}),
        );
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[0]["target"], "application");
        assert_eq!(rows[0]["latest_version"], "1.1.0");
        assert_eq!(rows[0]["changelog"], "c");
        assert_eq!(rows[1]["target"], "mods-index");
        assert_eq!(rows[1]["status"], "ready");
    }

    #[test]
    fn prepared_update_and_staging_paths() {
        let paths = AppPaths::portable("/app");
        assert_eq!(
            cache_path(&paths),
            std::path::Path::new("/app/cache/app_update_check.json")
        );
        let prepared = PreparedUpdate::new("/tmp/x", "/tmp/x/payload", "2.0.0");
        assert_eq!(prepared.launch_exe, "/tmp/x/payload/zapret_zen.exe");
        let json = prepared.to_json();
        assert_eq!(PreparedUpdate::from_json(&json).unwrap(), prepared);
        let staged = staged_update_info(&json, |path| path.ends_with("zapret_zen.exe"));
        assert!(staged.is_some());
        assert!(staged_update_info(&json, |_| false).is_none());
    }

    #[test]
    fn payload_root_resolution() {
        let children = vec!["/x/a".to_string(), "/x/b".to_string()];
        assert_eq!(resolve_payload_root("/x", &children, |p| p == "/x"), "/x");
        assert_eq!(
            resolve_payload_root("/x", &children, |p| p == "/x/zapret_zen"),
            "/x/zapret_zen"
        );
        assert_eq!(
            resolve_payload_root("/x", &children, |p| p == "/x/b"),
            "/x/b"
        );
        assert_eq!(resolve_payload_root("/x", &children, |_| false), "/x");
    }

    #[test]
    fn build_stamp_needs_update_only_on_change() {
        let existing = build_stamp_payload("2024-01-01T00:00:00+00:00", "m1");
        assert!(!needs_build_stamp(&existing, "m1"));
        assert!(needs_build_stamp(&existing, "m2"));
        assert!(needs_build_stamp(&json!({}), "m1"));
    }

    #[test]
    fn changed_components_skip_current_and_unknown() {
        let mut releases = BTreeMap::new();
        releases.insert("zapret".into(), "1.1.0".into());
        releases.insert("tg_ws_proxy".into(), "3.0.0".into());
        releases.insert("other".into(), "  ".into());
        let mut detected = BTreeMap::new();
        detected.insert("zapret".into(), "1.0.0".into());
        detected.insert("tg_ws_proxy".into(), "unknown".into());
        detected.insert("other".into(), "1.0".into());
        let changed = changed_components(&releases, &detected);
        assert_eq!(changed.len(), 1);
        assert_eq!(changed[0]["component_id"], "zapret");
    }
}
