//! Client for `zapret-zen-privileged serve-privileged` on Linux.
//!
//! The sidecar may run unprivileged, so `nftables`, `nfqws2` and `/etc/hosts`
//! are managed by the root helper over its Unix socket. The wire format is the
//! same JSON-line protocol `privileged_daemon.py` used:
//! `{"action": "start"|"stop"|"status"|"write-hosts"|...}`.

use std::fs::OpenOptions;
use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};
use sha2::{Digest, Sha256};

const SOCKET_NAME: &str = "zapret-zen-priv.sock";
const HELPER_NAME: &str = "zapret-zen-privileged";
const START_TIMEOUT: Duration = Duration::from_secs(90);
const CALL_TIMEOUT: Duration = Duration::from_secs(90);
const INSTALL_TIMEOUT: Duration = Duration::from_secs(300);
const APPIMAGE_HELPER_DIR: &str = "/opt/zapret-zen-appimage/libexec";
const APPIMAGE_HELPER_PATH: &str = "/opt/zapret-zen-appimage/libexec/zapret-zen-privileged";
const APPIMAGE_MANIFEST_PATH: &str = "/opt/zapret-zen-appimage/manifest.sha256";
const APPIMAGE_POLICY_PATH: &str = "/etc/polkit-1/actions/org.zapretzen.policy";
const APPIMAGE_RULES_PATH: &str = "/etc/polkit-1/rules.d/49-zapret-zen.rules";
const PACKAGED_HELPER_DIR: &str = "/opt/zapret-zen-package/libexec";
const PACKAGED_HELPER_PATH: &str = "/opt/zapret-zen-package/libexec/zapret-zen-privileged";
const PACKAGED_MANIFEST_PATH: &str = "/opt/zapret-zen-package/manifest.sha256";
const PACKAGED_POLICY_PATH: &str = "/etc/polkit-1/actions/org.zapretzen.policy";
const PACKAGED_RULES_PATH: &str = "/etc/polkit-1/rules.d/49-zapret-zen.rules";
const SYSTEM_HELPER_PATH: &str = "/usr/libexec/zapret-zen/zapret-zen-privileged";
/// Same cap as the helper's socket handler.
pub const MAX_HOSTS_BYTES: usize = 2 * 1024 * 1024;

fn current_uid() -> u32 {
    std::fs::metadata("/proc/self")
        .map(|metadata| metadata.uid())
        .unwrap_or(0)
}

fn current_euid() -> u32 {
    let Ok(text) = std::fs::read_to_string("/proc/self/status") else {
        return current_uid();
    };
    for line in text.lines() {
        if let Some(rest) = line.strip_prefix("Uid:") {
            if let Some(effective) = rest.split_whitespace().nth(1) {
                if let Ok(uid) = effective.parse() {
                    return uid;
                }
            }
        }
    }
    current_uid()
}

/// `/run/user/<uid>/zapret-zen-priv.sock` with the `/tmp` fallback.
pub fn socket_path() -> PathBuf {
    let uid = current_uid();
    let runtime = PathBuf::from(format!("/run/user/{uid}"));
    if runtime.is_dir() {
        runtime.join(SOCKET_NAME)
    } else {
        PathBuf::from(format!("/tmp/zapret-zen-{uid}.sock"))
    }
}

/// Helper binaries in a `core-rs/target` tree for the current target.
///
/// A plain `cargo build` writes to `target/{release,debug}`; a build with an
/// explicit `--target` (including an aarch64 cross build) writes to
/// `target/<triple>/{release,debug}`. Both layouts are architecture-independent
/// lookups of the same helper name.
fn dev_build_helper_candidates(target_dir: &Path) -> Vec<PathBuf> {
    let triple = format!("{}-unknown-linux-gnu", std::env::consts::ARCH);
    let mut candidates = Vec::with_capacity(4);
    for profile in ["release", "debug"] {
        candidates.push(target_dir.join(&triple).join(profile).join(HELPER_NAME));
        candidates.push(target_dir.join(profile).join(HELPER_NAME));
    }
    candidates
}

/// Whether `path` is safe to execute as root through `pkexec`.
///
/// The helper must be root-owned and neither it nor any parent directory may
/// be writable by group/other users. A helper inside a Homebrew/Linuxbrew
/// Cellar, an extracted archive under `$HOME`, or `/tmp` is deliberately
/// rejected: `pkexec` on such a path is both a privilege-escalation risk and
/// the cause of an unexpected authentication dialog at desktop login.
fn helper_is_trusted(path: &Path) -> bool {
    let Ok(resolved) = std::fs::canonicalize(path) else {
        return false;
    };
    let Ok(metadata) = std::fs::metadata(&resolved) else {
        return false;
    };
    if !metadata.is_file() {
        return false;
    }
    // Homebrew/Linuxbrew kegs are user-managed and not covered by the system
    // polkit action/rule; never elevate a helper from a Cellar.
    if resolved
        .components()
        .any(|component| component.as_os_str() == "Cellar")
    {
        return false;
    }
    if metadata.uid() != 0 || metadata.mode() & 0o022 != 0 {
        return false;
    }
    let mut parent = resolved.parent();
    while let Some(directory) = parent {
        let Ok(info) = std::fs::metadata(directory) else {
            return false;
        };
        if !info.is_dir() {
            return false;
        }
        if info.uid() != 0 || info.mode() & 0o022 != 0 {
            return false;
        }
        parent = directory.parent();
    }
    true
}

/// Locate the helper: package paths, `PATH`, then the dev build tree.
pub fn find_helper() -> Option<PathBuf> {
    for env_name in ["ZAPRET_ZEN_PRIVILEGED", "ZAPRET_ZEN_HELPER"] {
        if let Ok(explicit) = std::env::var(env_name) {
            if !explicit.trim().is_empty() {
                let path = PathBuf::from(explicit);
                if path.is_file() && helper_is_trusted(&path) {
                    return Some(path);
                }
            }
        }
    }
    for candidate in [
        PathBuf::from(format!("/usr/libexec/zapret-zen/{HELPER_NAME}")),
        PathBuf::from(format!("/usr/libexec/{HELPER_NAME}")),
        PathBuf::from(format!("/usr/local/libexec/zapret-zen/{HELPER_NAME}")),
        PathBuf::from(format!("/usr/lib/zapret-zen/{HELPER_NAME}")),
        // Installed by the AppImage's one-time polkit integration outside
        // the read-only FUSE mount.
        PathBuf::from(APPIMAGE_HELPER_PATH),
        // Installed lazily from a packaged/Homebrew bundle with a matching rule.
        PathBuf::from(PACKAGED_HELPER_PATH),
    ] {
        if candidate.is_file() && helper_is_trusted(&candidate) {
            return Some(candidate);
        }
    }
    if let Ok(path) = std::env::var("PATH") {
        for directory in path.split(':') {
            let candidate = Path::new(directory).join(HELPER_NAME);
            if candidate.is_file() && helper_is_trusted(&candidate) {
                return Some(candidate);
            }
        }
    }
    let mut directory = std::env::current_exe().ok()?.parent()?.to_path_buf();
    for _ in 0..6 {
        let target_dir = directory.join("core-rs").join("target");
        for candidate in dev_build_helper_candidates(&target_dir) {
            if candidate.is_file() {
                return Some(candidate);
            }
        }
        if !directory.pop() {
            break;
        }
    }
    None
}

fn connect_to(path: &Path) -> Result<UnixStream, String> {
    let stream = UnixStream::connect(path)
        .map_err(|error| format!("привилегированный воркер не запущен: {error}"))?;
    stream
        .set_read_timeout(Some(CALL_TIMEOUT))
        .map_err(|error| error.to_string())?;
    stream
        .set_write_timeout(Some(CALL_TIMEOUT))
        .map_err(|error| error.to_string())?;
    Ok(stream)
}

fn call_at(path: &Path, payload: &Value, timeout: Option<Duration>) -> Result<Value, String> {
    let mut stream = connect_to(path)?;
    if let Some(timeout) = timeout {
        let _ = stream.set_read_timeout(Some(timeout));
        let _ = stream.set_write_timeout(Some(timeout));
    }
    let text = serde_json::to_string(payload).map_err(|error| error.to_string())?;
    stream
        .write_all(format!("{text}\n").as_bytes())
        .map_err(|error| format!("ошибка обмена с воркером: {error}"))?;
    stream
        .flush()
        .map_err(|error| format!("ошибка обмена с воркером: {error}"))?;
    let mut line = String::new();
    BufReader::new(stream)
        .read_line(&mut line)
        .map_err(|error| format!("ошибка обмена с воркером: {error}"))?;
    if line.trim().is_empty() {
        return Err("воркер закрыл соединение".to_string());
    }
    let reply: Value = serde_json::from_str(line.trim())
        .map_err(|error| format!("некорректный ответ воркера: {error}"))?;
    if !reply.get("ok").and_then(Value::as_bool).unwrap_or(false) {
        return Err(reply
            .get("error")
            .and_then(Value::as_str)
            .unwrap_or("воркер отклонил команду")
            .to_string());
    }
    Ok(reply)
}

/// `_call`: one JSON line in, one JSON line out; non-`ok` replies are errors.
pub fn call(payload: &Value, timeout: Option<Duration>) -> Result<Value, String> {
    call_at(&socket_path(), payload, timeout)
}

pub fn ping() -> bool {
    call(&json!({"action": "ping"}), Some(Duration::from_secs(2))).is_ok()
}

/// Idle lifetime of the worker in seconds (`0` = forever).
///
/// The GUI is expected to keep the engine running; an idle worker without an
/// engine retires after this period so a root process does not linger.
fn idle_timeout() -> u64 {
    std::env::var("ZAPRET_ZEN_PRIV_IDLE_TIMEOUT")
        .ok()
        .and_then(|value| value.trim().parse::<u64>().ok())
        .unwrap_or(7200)
}

fn is_appimage_runtime() -> bool {
    if let Ok(value) = std::env::var("ZAPRET_ZEN_APPIMAGE") {
        if matches!(
            value.trim().to_ascii_lowercase().as_str(),
            "1" | "true" | "yes" | "on"
        ) {
            return true;
        }
    }
    std::env::var("ZAPRET_ZEN_PACKAGE_FORMAT")
        .map(|value| value.trim().eq_ignore_ascii_case("appimage"))
        .unwrap_or(false)
}

/// Bundled helper, polkit policy and rules inside the AppImage mount.
fn appimage_bundled_files() -> Option<(PathBuf, PathBuf, PathBuf)> {
    let install_root = std::env::var("ZAPRET_ZEN_APP_ROOT")
        .ok()
        .filter(|value| !value.trim().is_empty())
        .map(PathBuf::from)
        .or_else(|| {
            std::env::current_exe()
                .ok()?
                .parent()
                .map(Path::to_path_buf)
        })?;
    let helper = install_root.join("libexec").join(HELPER_NAME);
    let appdir = std::env::var("APPDIR")
        .ok()
        .filter(|value| !value.trim().is_empty())
        .map(PathBuf::from)
        .or_else(|| {
            // /path/Zapret-Zen.AppDir/usr/lib/zapret-zen -> AppDir.
            install_root.ancestors().nth(3).map(Path::to_path_buf)
        })?;
    let policy = appdir
        .join("usr")
        .join("share")
        .join("polkit-1")
        .join("actions")
        .join("org.zapretzen.policy");
    let rules = appdir
        .join("usr")
        .join("share")
        .join("polkit-1")
        .join("rules.d")
        .join("49-zapret-zen.rules");
    if helper.is_file() && policy.is_file() && rules.is_file() {
        return Some((helper, policy, rules));
    }
    None
}

/// Bundled helper, polkit policy and rules inside a packaged (non-AppImage) bundle.
fn packaged_bundled_files() -> Option<(PathBuf, PathBuf, PathBuf)> {
    let install_root = std::env::var("ZAPRET_ZEN_APP_ROOT")
        .ok()
        .filter(|value| !value.trim().is_empty())
        .map(PathBuf::from)
        .or_else(|| {
            std::env::current_exe()
                .ok()?
                .parent()
                .map(Path::to_path_buf)
        })?;
    let helper = install_root.join("libexec").join(HELPER_NAME);
    let policy = install_root.join("org.zapretzen.policy");
    let rules = install_root.join("49-zapret-zen.rules");
    if helper.is_file() && policy.is_file() && rules.is_file() {
        Some((helper, policy, rules))
    } else {
        None
    }
}

fn replace_polkit_helper_path(text: &str, helper_path: &str) -> String {
    let mut replaced = text.replace(SYSTEM_HELPER_PATH, helper_path);
    if let Some(rest) = helper_path.strip_prefix("/opt/") {
        let canonical_helper = format!("/var/opt/{rest}");
        let needle = format!("action.lookup(\"program\") !== \"{helper_path}\"");
        let replacement = format!(
            "(action.lookup(\"program\") !== \"{helper_path}\" && \
             action.lookup(\"program\") !== \"{canonical_helper}\")"
        );
        replaced = replaced.replace(&needle, &replacement);
    }
    replaced
}

fn bundled_parts_sha256(parts: &[&[u8]]) -> String {
    let mut hasher = Sha256::new();
    for part in parts {
        hasher.update(part);
    }
    let digest = hasher.finalize();
    let mut output = String::with_capacity(64);
    for byte in digest {
        use std::fmt::Write as _;
        let _ = write!(output, "{byte:02x}");
    }
    output
}

struct PackagedHelperPayload {
    helper_bytes: Vec<u8>,
    policy_text: String,
    rules_text: String,
    expected_hash: String,
}

fn packaged_helper_payload() -> Option<PackagedHelperPayload> {
    let (helper, policy, rules) = packaged_bundled_files()?;
    let helper_bytes = std::fs::read(helper).ok()?;
    let policy_raw = std::fs::read_to_string(policy).ok()?;
    let rules_raw = std::fs::read_to_string(rules).ok()?;
    let policy_text = replace_polkit_helper_path(&policy_raw, PACKAGED_HELPER_PATH);
    let rules_text = replace_polkit_helper_path(&rules_raw, PACKAGED_HELPER_PATH);
    let expected_hash =
        bundled_parts_sha256(&[&helper_bytes, policy_text.as_bytes(), rules_text.as_bytes()]);
    Some(PackagedHelperPayload {
        helper_bytes,
        policy_text,
        rules_text,
        expected_hash,
    })
}

fn packaged_helper_installed() -> bool {
    let helper = Path::new(PACKAGED_HELPER_PATH);
    let Ok(metadata) = std::fs::metadata(helper) else {
        return false;
    };
    if !metadata.is_file() || metadata.permissions().mode() & 0o111 == 0 {
        return false;
    }
    if !helper_is_trusted(helper) {
        return false;
    }
    let Ok(manifest) = std::fs::read_to_string(PACKAGED_MANIFEST_PATH) else {
        return false;
    };
    let Some(expected) = manifest.split_whitespace().next() else {
        return false;
    };
    packaged_helper_payload()
        .is_none_or(|payload| payload.expected_hash.eq_ignore_ascii_case(expected))
}

fn bundled_files_sha256(helper: &Path, policy: &Path, rules: &Path) -> std::io::Result<String> {
    let mut hasher = Sha256::new();
    for path in [helper, policy, rules] {
        hasher.update(std::fs::read(path)?);
    }
    let digest = hasher.finalize();
    let mut output = String::with_capacity(64);
    for byte in digest {
        use std::fmt::Write as _;
        let _ = write!(output, "{byte:02x}");
    }
    Ok(output)
}

fn appimage_helper_installed() -> bool {
    let helper = Path::new(APPIMAGE_HELPER_PATH);
    let Ok(metadata) = std::fs::metadata(helper) else {
        return false;
    };
    if !metadata.is_file() || metadata.permissions().mode() & 0o111 == 0 {
        return false;
    }
    let Ok(manifest) = std::fs::read_to_string(APPIMAGE_MANIFEST_PATH) else {
        return false;
    };
    let Some(expected) = manifest.split_whitespace().next() else {
        return false;
    };
    let Some((bundled_helper, bundled_policy, bundled_rules)) = appimage_bundled_files() else {
        // Extracted/unknown AppDir: an executable helper with a manifest from
        // root is the best available contract.
        return true;
    };
    match bundled_files_sha256(&bundled_helper, &bundled_policy, &bundled_rules) {
        Ok(actual) => actual.eq_ignore_ascii_case(expected),
        Err(_) => false,
    }
}

fn run_with_timeout(
    mut command: Command,
    timeout: Duration,
) -> Result<std::process::Output, String> {
    let mut child = command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|error| error.to_string())?;
    let deadline = Instant::now() + timeout;
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                let mut stdout = Vec::new();
                if let Some(mut stream) = child.stdout.take() {
                    let _ = stream.read_to_end(&mut stdout);
                }
                let mut stderr = Vec::new();
                if let Some(mut stream) = child.stderr.take() {
                    let _ = stream.read_to_end(&mut stderr);
                }
                return Ok(std::process::Output {
                    status,
                    stdout,
                    stderr,
                });
            }
            Ok(None) if Instant::now() >= deadline => {
                let _ = child.kill();
                let _ = child.wait();
                return Err("timeout".to_string());
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(100)),
            Err(error) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(error.to_string());
            }
        }
    }
}

/// Install the AppImage's bundled helper and polkit files through `pkexec`.
///
/// Called lazily from [`ensure_started`] on the first privileged action; the
/// AppRun startup script never invokes pkexec.
fn install_appimage_helper() -> Result<(), String> {
    if appimage_helper_installed() {
        return Ok(());
    }
    let (bundled_helper, bundled_policy, bundled_rules) =
        appimage_bundled_files().ok_or_else(|| {
            "в образе AppImage не найден встроенный привилегированный помощник \
             zapret-zen-privileged или файлы polkit"
                .to_string()
        })?;
    let expected = bundled_files_sha256(&bundled_helper, &bundled_policy, &bundled_rules)
        .map_err(|error| format!("не удалось прочитать файлы помощника: {error}"))?;
    let pkexec = if current_euid() == 0 {
        None
    } else {
        let pkexec = find_pkexec().ok_or_else(|| {
            "pkexec не найден. Установите polkit (пакет polkit или policykit-1), \
             чтобы выполнять привилегированные действия."
                .to_string()
        })?;
        Some(pkexec)
    };
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_nanos())
        .unwrap_or(0);
    let stage = std::env::temp_dir().join(format!(
        "zapret-zen-appimage-{}-{nanos}",
        std::process::id()
    ));
    let _ = std::fs::remove_dir_all(&stage);
    let stage_result = (|| -> Result<(PathBuf, PathBuf, PathBuf), String> {
        std::fs::create_dir_all(&stage)
            .map_err(|error| format!("не удалось подготовить файлы помощника: {error}"))?;
        let _ = std::fs::set_permissions(&stage, std::fs::Permissions::from_mode(0o755));
        let helper = stage.join(HELPER_NAME);
        let policy = stage.join("org.zapretzen.policy");
        let rules = stage.join("49-zapret-zen.rules");
        std::fs::copy(&bundled_helper, &helper)
            .map_err(|error| format!("не удалось подготовить файлы помощника: {error}"))?;
        std::fs::copy(&bundled_policy, &policy)
            .map_err(|error| format!("не удалось подготовить файлы помощника: {error}"))?;
        std::fs::copy(&bundled_rules, &rules)
            .map_err(|error| format!("не удалось подготовить файлы помощника: {error}"))?;
        let _ = std::fs::set_permissions(&helper, std::fs::Permissions::from_mode(0o755));
        let _ = std::fs::set_permissions(&policy, std::fs::Permissions::from_mode(0o644));
        let _ = std::fs::set_permissions(&rules, std::fs::Permissions::from_mode(0o644));
        Ok((helper, policy, rules))
    })();
    let (helper, policy, rules) = match stage_result {
        Ok(paths) => paths,
        Err(error) => {
            let _ = std::fs::remove_dir_all(&stage);
            return Err(error);
        }
    };
    let script = format!(
        "set -eu\n\
         install -d -m 0755 {APPIMAGE_HELPER_DIR}\n\
         install -m 0755 \"$1\" {APPIMAGE_HELPER_PATH}\n\
         install -D -m 0644 \"$2\" {APPIMAGE_POLICY_PATH}\n\
         install -D -m 0644 \"$3\" {APPIMAGE_RULES_PATH}\n\
         cat \"$1\" \"$2\" \"$3\" | sha256sum > {APPIMAGE_MANIFEST_PATH}\n\
         chmod 0644 {APPIMAGE_MANIFEST_PATH}\n\
         chown -R root:root /opt/zapret-zen-appimage\n\
         if command -v restorecon >/dev/null 2>&1; then\n\
           restorecon -RF /opt/zapret-zen-appimage \\\n\
             {APPIMAGE_POLICY_PATH} \\\n\
             {APPIMAGE_RULES_PATH} >/dev/null 2>&1 || true\n\
         fi\n"
    );
    let mut command = if let Some(pkexec) = pkexec {
        let mut command = Command::new(pkexec);
        command.arg("/bin/sh");
        command
    } else {
        Command::new("/bin/sh")
    };
    command
        .arg("-c")
        .arg(&script)
        .arg("--")
        .arg(&helper)
        .arg(&policy)
        .arg(&rules);
    let result = run_with_timeout(command, INSTALL_TIMEOUT);
    let _ = std::fs::remove_dir_all(&stage);
    let output = match result {
        Ok(output) => output,
        Err(error) if error == "timeout" => {
            return Err(
                "установка привилегированного помощника Zapret-Zen прервана по таймауту: \
                 аутентификация polkit не завершена"
                    .to_string(),
            );
        }
        Err(error) => return Err(format!("не удалось запустить pkexec: {error}")),
    };
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
        let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
        let mut detail = if stderr.is_empty() { stdout } else { stderr };
        if detail.to_ascii_lowercase().contains("setuid") {
            detail = format!("pkexec установлен без setuid-бита ({detail})");
        }
        if detail.is_empty() {
            detail = format!("pkexec завершился с кодом {:?}", output.status.code());
        }
        return Err(format!(
            "не удалось установить привилегированный помощник Zapret-Zen через polkit: {detail}. \
             Проверьте, что установлен polkit и доступен агент аутентификации"
        ));
    }
    let manifest = std::fs::read_to_string(APPIMAGE_MANIFEST_PATH).map_err(|_| {
        format!(
            "после установки привилегированный помощник Zapret-Zen не найден по пути {APPIMAGE_HELPER_PATH}"
        )
    })?;
    let installed_hash = manifest.split_whitespace().next().unwrap_or_default();
    if !Path::new(APPIMAGE_HELPER_PATH).is_file() || !installed_hash.eq_ignore_ascii_case(&expected)
    {
        return Err(format!(
            "после установки привилегированный помощник Zapret-Zen не найден по пути {APPIMAGE_HELPER_PATH}"
        ));
    }
    Ok(())
}

/// Install the packaged bundle's helper and polkit files through `pkexec`.
fn install_packaged_helper() -> Result<(), String> {
    if packaged_helper_installed() {
        return Ok(());
    }
    let payload = packaged_helper_payload().ok_or_else(|| {
        "в пакете не найден встроенный привилегированный помощник \
         zapret-zen-privileged или файлы polkit"
            .to_string()
    })?;
    let pkexec = if current_euid() == 0 {
        None
    } else {
        let pkexec = find_pkexec().ok_or_else(|| {
            "pkexec не найден. Установите polkit (пакет polkit или policykit-1), \
             чтобы выполнять привилегированные действия."
                .to_string()
        })?;
        Some(pkexec)
    };
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_nanos())
        .unwrap_or(0);
    let stage =
        std::env::temp_dir().join(format!("zapret-zen-package-{}-{nanos}", std::process::id()));
    let _ = std::fs::remove_dir_all(&stage);
    let stage_result = (|| -> Result<(PathBuf, PathBuf, PathBuf), String> {
        std::fs::create_dir_all(&stage)
            .map_err(|error| format!("не удалось подготовить файлы помощника: {error}"))?;
        let _ = std::fs::set_permissions(&stage, std::fs::Permissions::from_mode(0o755));
        let helper = stage.join(HELPER_NAME);
        let policy = stage.join("org.zapretzen.policy");
        let rules = stage.join("49-zapret-zen.rules");
        std::fs::write(&helper, &payload.helper_bytes)
            .map_err(|error| format!("не удалось подготовить файлы помощника: {error}"))?;
        std::fs::write(&policy, payload.policy_text.as_bytes())
            .map_err(|error| format!("не удалось подготовить файлы помощника: {error}"))?;
        std::fs::write(&rules, payload.rules_text.as_bytes())
            .map_err(|error| format!("не удалось подготовить файлы помощника: {error}"))?;
        let _ = std::fs::set_permissions(&helper, std::fs::Permissions::from_mode(0o755));
        let _ = std::fs::set_permissions(&policy, std::fs::Permissions::from_mode(0o644));
        let _ = std::fs::set_permissions(&rules, std::fs::Permissions::from_mode(0o644));
        Ok((helper, policy, rules))
    })();
    let (helper, policy, rules) = match stage_result {
        Ok(paths) => paths,
        Err(error) => {
            let _ = std::fs::remove_dir_all(&stage);
            return Err(error);
        }
    };
    let script = format!(
        "set -eu\n\
         install -d -m 0755 {PACKAGED_HELPER_DIR}\n\
         install -m 0755 \"$1\" {PACKAGED_HELPER_PATH}\n\
         install -D -m 0644 \"$2\" {PACKAGED_POLICY_PATH}\n\
         install -D -m 0644 \"$3\" {PACKAGED_RULES_PATH}\n\
         cat \"$1\" \"$2\" \"$3\" | sha256sum > {PACKAGED_MANIFEST_PATH}\n\
         chmod 0644 {PACKAGED_MANIFEST_PATH}\n\
         chown -R root:root /opt/zapret-zen-package\n\
         if command -v restorecon >/dev/null 2>&1; then\n\
           restorecon -RF /opt/zapret-zen-package \\\n\
             {PACKAGED_POLICY_PATH} \\\n\
             {PACKAGED_RULES_PATH} >/dev/null 2>&1 || true\n\
         fi\n"
    );
    let mut command = if let Some(pkexec) = pkexec {
        let mut command = Command::new(pkexec);
        command.arg("/bin/sh");
        command
    } else {
        Command::new("/bin/sh")
    };
    command
        .arg("-c")
        .arg(&script)
        .arg("--")
        .arg(&helper)
        .arg(&policy)
        .arg(&rules);
    let result = run_with_timeout(command, INSTALL_TIMEOUT);
    let _ = std::fs::remove_dir_all(&stage);
    let output = match result {
        Ok(output) => output,
        Err(error) if error == "timeout" => {
            return Err(
                "установка привилегированного помощника Zapret-Zen прервана по таймауту: \
                 аутентификация polkit не завершена"
                    .to_string(),
            );
        }
        Err(error) => return Err(format!("не удалось запустить pkexec: {error}")),
    };
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
        let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
        let mut detail = if stderr.is_empty() { stdout } else { stderr };
        if detail.to_ascii_lowercase().contains("setuid") {
            detail = format!("pkexec установлен без setuid-бита ({detail})");
        }
        if detail.is_empty() {
            detail = format!("pkexec завершился с кодом {:?}", output.status.code());
        }
        return Err(format!(
            "не удалось установить привилегированный помощник Zapret-Zen через polkit: {detail}. \
             Проверьте, что установлен polkit и доступен агент аутентификации"
        ));
    }
    if !packaged_helper_installed() {
        return Err(format!(
            "после установки привилегированный помощник Zapret-Zen не найден по пути {PACKAGED_HELPER_PATH}"
        ));
    }
    Ok(())
}

fn current_user_in_admin_group() -> bool {
    let Ok(status) = std::fs::read_to_string("/proc/self/status") else {
        return false;
    };
    let mut gids = std::collections::HashSet::new();
    for line in status.lines() {
        if let Some(rest) = line.strip_prefix("Groups:") {
            for token in rest.split_whitespace() {
                if let Ok(gid) = token.parse::<u32>() {
                    gids.insert(gid);
                }
            }
        } else if let Some(rest) = line.strip_prefix("Gid:") {
            if let Some(gid) = rest
                .split_whitespace()
                .nth(1)
                .and_then(|value| value.parse::<u32>().ok())
            {
                gids.insert(gid);
            }
        }
    }
    let Ok(groups) = std::fs::read_to_string("/etc/group") else {
        return false;
    };
    for line in groups.lines() {
        let mut fields = line.split(':');
        let Some(name) = fields.next() else {
            continue;
        };
        if name != "wheel" && name != "sudo" {
            continue;
        }
        let _password = fields.next();
        let Some(gid_field) = fields.next() else {
            continue;
        };
        if gid_field
            .parse::<u32>()
            .ok()
            .is_some_and(|gid| gids.contains(&gid))
        {
            return true;
        }
        let members = fields.next().unwrap_or("");
        if std::env::var("USER").ok().is_some_and(|user| {
            !user.is_empty() && members.split(',').any(|member| member.trim() == user)
        }) {
            return true;
        }
    }
    false
}

fn helper_path_variants(helper: &Path) -> Vec<String> {
    let mut variants = vec![helper.to_string_lossy().into_owned()];
    if let Ok(resolved) = std::fs::canonicalize(helper) {
        let value = resolved.to_string_lossy().into_owned();
        if !variants.contains(&value) {
            variants.push(value);
        }
    }
    let existing = variants.clone();
    for value in existing {
        if let Some(rest) = value.strip_prefix("/opt/") {
            let canonical = format!("/var/opt/{rest}");
            if !variants.contains(&canonical) {
                variants.push(canonical);
            }
        }
    }
    variants
}

fn polkit_rule_allows_passwordless(helper: &Path) -> bool {
    if !current_user_in_admin_group() {
        return false;
    }
    let variants = helper_path_variants(helper);
    for directory in ["/etc/polkit-1/rules.d", "/usr/share/polkit-1/rules.d"] {
        let Ok(entries) = std::fs::read_dir(directory) else {
            continue;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if path.extension().and_then(|value| value.to_str()) != Some("rules") {
                continue;
            }
            let Ok(text) = std::fs::read_to_string(&path) else {
                continue;
            };
            if !text.contains("polkit.Result.YES") {
                continue;
            }
            if variants.iter().any(|variant| text.contains(variant)) {
                return true;
            }
        }
    }
    false
}

/// Whether starting the engine now requires no authentication prompt.
pub fn can_start_passwordless() -> bool {
    if current_euid() == 0 || ping() {
        return true;
    }
    let Some(helper) = find_helper() else {
        return false;
    };
    helper_is_trusted(&helper) && polkit_rule_allows_passwordless(&helper)
}

/// `ensure_started`: launch the helper through `pkexec` once and wait for the
/// socket. Repeated calls do not trigger extra polkit prompts.
pub fn ensure_started() -> Result<(), String> {
    if ping() {
        return Ok(());
    }
    let mut helper = find_helper();
    if helper.is_none() && is_appimage_runtime() {
        match install_appimage_helper() {
            Ok(()) => helper = find_helper(),
            Err(error) => {
                return Err(format!(
                    "привилегированный helper zapret-zen-privileged не найден: {error}"
                ));
            }
        }
    } else if helper.is_none() && packaged_bundled_files().is_some() {
        match install_packaged_helper() {
            Ok(()) => helper = find_helper(),
            Err(error) => {
                return Err(format!(
                    "привилегированный helper zapret-zen-privileged не найден: {error}"
                ));
            }
        }
    }
    let helper = helper
        .ok_or_else(|| "привилегированный helper zapret-zen-privileged не найден".to_string())?;
    let uid = current_uid();
    let socket = socket_path();
    let mut command = if current_euid() == 0 {
        Command::new(&helper)
    } else {
        let pkexec = find_pkexec()
            .ok_or_else(|| "pkexec не найден, а приложение запущено без root".to_string())?;
        let mut command = Command::new(pkexec);
        command.arg(&helper);
        command
    };
    command
        .arg("serve-privileged")
        .arg("--socket")
        .arg(&socket)
        .arg("--uid")
        .arg(uid.to_string())
        // The worker outlives this process so the next launch reuses the
        // socket, but it stops the engine once this process disappears.
        .arg("--parent-pid")
        .arg(std::process::id().to_string())
        .arg("--idle-timeout")
        .arg(idle_timeout().to_string())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .process_group(0);
    let mut child = command
        .spawn()
        .map_err(|error| format!("не удалось запустить привилегированный helper: {error}"))?;
    let deadline = Instant::now() + START_TIMEOUT;
    while Instant::now() < deadline {
        if ping() {
            std::thread::spawn(move || {
                let _ = child.wait();
            });
            return Ok(());
        }
        if let Ok(Some(status)) = child.try_wait() {
            return Err(format!(
                "привилегированный helper завершился с кодом {:?}",
                status.code()
            ));
        }
        std::thread::sleep(Duration::from_millis(250));
    }
    let _ = child.kill();
    Err("привилегированный helper не открыл сокет".to_string())
}

fn find_pkexec() -> Option<PathBuf> {
    if let Ok(path) = std::env::var("PATH") {
        for directory in path.split(':') {
            let candidate = Path::new(directory).join("pkexec");
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    let candidate = PathBuf::from("/usr/bin/pkexec");
    candidate.is_file().then_some(candidate)
}

/// Start `nfqws2` under root; returns its pid.
pub fn start_engine(
    argv: &[String],
    capture_tcp: &str,
    capture_udp: &str,
    cwd: &Path,
    log: &Path,
) -> Result<u32, String> {
    ensure_started()?;
    let reply = call(
        &json!({
            "action": "start",
            "argv": argv,
            "capture_tcp": capture_tcp,
            "capture_udp": capture_udp,
            "cwd": cwd.to_string_lossy(),
            "log": log.to_string_lossy(),
        }),
        None,
    )?;
    Ok(reply.get("pid").and_then(Value::as_u64).unwrap_or(0) as u32)
}

pub fn stop_engine() -> Result<(), String> {
    if !ping() {
        return Ok(());
    }
    call(&json!({"action": "stop"}), None).map(|_| ())
}

pub fn status() -> Result<Value, String> {
    call(&json!({"action": "status"}), None)
}

fn write_hosts_via_socket_at(path: &Path, content: &str) -> Result<(), String> {
    call_at(
        path,
        &json!({"action": "write-hosts", "text": content}),
        None,
    )
    .map(|_| ())
}

/// One-shot `pkexec` fallback when the persistent socket is unavailable.
fn write_hosts_one_shot(content: &str) -> Result<(), String> {
    let helper = find_helper()
        .ok_or_else(|| "привилегированный helper zapret-zen-privileged не найден".to_string())?;
    let mut command = if current_euid() == 0 {
        Command::new(&helper)
    } else {
        let pkexec = find_pkexec()
            .ok_or_else(|| "pkexec не найден, а приложение запущено без root".to_string())?;
        let mut command = Command::new(pkexec);
        command.arg(&helper);
        command
    };
    let timestamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_nanos())
        .unwrap_or(0);
    let source = std::env::temp_dir().join(format!(
        "zapret-zen-hosts-{}-{timestamp}.tmp",
        std::process::id()
    ));
    let mut options = OpenOptions::new();
    options.write(true).create_new(true).mode(0o600);
    let mut file = options
        .open(&source)
        .map_err(|error| format!("cannot prepare hosts temp file: {error}"))?;
    if let Err(error) = file.write_all(content.as_bytes()) {
        let _ = std::fs::remove_file(&source);
        return Err(format!("cannot write hosts temp file: {error}"));
    }
    drop(file);
    command.arg("write-hosts").arg("--source").arg(&source);
    let output = command.output();
    let _ = std::fs::remove_file(&source);
    let output = output.map_err(|error| format!("не удалось запустить helper: {error}"))?;
    if output.status.success() {
        return Ok(());
    }
    let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
    let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
    let detail = if !stderr.is_empty() { stderr } else { stdout };
    if detail.is_empty() {
        Err(format!(
            "helper write-hosts завершился с кодом {:?}",
            output.status.code()
        ))
    } else {
        Err(detail)
    }
}

/// Write `/etc/hosts` through the privileged helper.
///
/// Prefers the persistent `serve-privileged` socket so polkit is asked once;
/// falls back to a one-shot `pkexec write-hosts --source` if the socket cannot
/// be started or rejects the command.
pub fn write_hosts(content: &str) -> Result<(), String> {
    if content.len() > MAX_HOSTS_BYTES {
        return Err("write-hosts: content is too large".to_string());
    }
    let mut socket_error = ensure_started().err();
    if socket_error.is_none() {
        match write_hosts_via_socket_at(&socket_path(), content) {
            Ok(()) => return Ok(()),
            Err(error) => socket_error = Some(error),
        }
    }
    match write_hosts_one_shot(content) {
        Ok(()) => Ok(()),
        Err(fallback_error) => Err(socket_error.unwrap_or(fallback_error)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::net::UnixListener;
    use std::thread;

    fn temp_socket(tag: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!(
            "zen-priv-test-{tag}-{}-{}.sock",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|duration| duration.as_nanos())
                .unwrap_or(0)
        ));
        let _ = std::fs::remove_file(&path);
        path
    }

    #[test]
    fn socket_path_has_the_expected_name() {
        let path = socket_path();
        let name = path.file_name().and_then(|name| name.to_str()).unwrap();
        assert!(name == SOCKET_NAME || name.starts_with("zapret-zen-"));
    }

    #[test]
    fn write_hosts_over_socket_sends_the_payload() {
        let path = temp_socket("write");
        let listener = UnixListener::bind(&path).unwrap();
        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(stream.try_clone().unwrap());
            let mut line = String::new();
            reader.read_line(&mut line).unwrap();
            let request: Value = serde_json::from_str(line.trim()).unwrap();
            assert_eq!(request["action"], json!("write-hosts"));
            assert_eq!(request["text"], json!("1.2.3.4 example.com\n"));
            stream.write_all(b"{\"ok\":true}\n").unwrap();
        });
        write_hosts_via_socket_at(&path, "1.2.3.4 example.com\n").unwrap();
        server.join().unwrap();
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn socket_error_is_reported() {
        let path = temp_socket("error");
        let listener = UnixListener::bind(&path).unwrap();
        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(stream.try_clone().unwrap());
            let mut line = String::new();
            reader.read_line(&mut line).unwrap();
            stream
                .write_all(b"{\"ok\":false,\"error\":\"cannot replace hosts\"}\n")
                .unwrap();
        });
        let error = write_hosts_via_socket_at(&path, "x").unwrap_err();
        assert!(error.contains("cannot replace hosts"), "{error}");
        server.join().unwrap();
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn dev_build_helper_candidates_cover_native_and_target_triple_layouts() {
        let target = Path::new("/repo/core-rs/target");
        let triple = format!("{}-unknown-linux-gnu", std::env::consts::ARCH);
        let candidates = dev_build_helper_candidates(target);
        assert!(candidates.contains(&target.join(&triple).join("release").join(HELPER_NAME)));
        assert!(candidates.contains(&target.join(&triple).join("debug").join(HELPER_NAME)));
        assert!(candidates.contains(&target.join("release").join(HELPER_NAME)));
        assert!(candidates.contains(&target.join("debug").join(HELPER_NAME)));
        assert!(candidates.iter().all(|path| path.ends_with(HELPER_NAME)));
    }

    #[test]
    fn user_writable_helper_paths_are_not_trusted() {
        let root = std::env::temp_dir().join(format!(
            "zen-priv-trust-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|value| value.as_nanos())
                .unwrap_or(0)
        ));
        std::fs::create_dir_all(&root).unwrap();
        let helper = root.join(HELPER_NAME);
        std::fs::write(&helper, b"#!/bin/sh\n").unwrap();
        assert!(!helper_is_trusted(&helper));
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn oversized_hosts_content_is_rejected_before_the_helper() {
        let content = "x".repeat(MAX_HOSTS_BYTES + 1);
        let error = write_hosts(&content).unwrap_err();
        assert!(error.contains("too large"), "{error}");
    }

    #[test]
    fn bundled_helper_hash_concatenates_the_three_files() {
        let root = std::env::temp_dir().join(format!(
            "zen-priv-hash-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|value| value.as_nanos())
                .unwrap_or(0)
        ));
        std::fs::create_dir_all(&root).unwrap();
        let helper = root.join("helper");
        let policy = root.join("policy");
        let rules = root.join("rules");
        std::fs::write(&helper, b"helper").unwrap();
        std::fs::write(&policy, b"policy").unwrap();
        std::fs::write(&rules, b"rules").unwrap();
        let digest = bundled_files_sha256(&helper, &policy, &rules).unwrap();
        // sha256("helperpolicyrules")
        assert_eq!(
            digest,
            "044c4b74ec1c8b0a50becb64442c4bd1233c6b1e503a92a5141ed9818653ce80"
        );
        let _ = std::fs::remove_dir_all(&root);
    }
}
