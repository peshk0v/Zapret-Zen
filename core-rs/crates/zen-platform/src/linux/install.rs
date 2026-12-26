//! Linux installation-method probes and the tar.gz update applier.
//!
//! Detection reads the markers the packages ship
//! (`/usr/share/zapret-zen/.{aur,deb,rpm}-install`) and falls back to the
//! package-owner databases (`pacman -Qo`, `dpkg-query -S`, `rpm -qf`). The
//! applier extracts a release archive with path-traversal and symlink-escape
//! checks, then swaps the installation directory while preserving user data.

use std::fs;
use std::io;
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use flate2::read::GzDecoder;
use tar::{Archive, EntryType};

use zen_core::install::{
    AUR_MARKER_NAME, DEB_MARKER_NAME, InstallMethod, MARKER_DIR, PRESERVE_NAMES, RPM_MARKER_NAME,
};

/// How long the detached helper waits for the old process to disappear.
pub const WAIT_FOR_EXIT: Duration = Duration::from_secs(180);

/// Detect how this Linux installation was packaged.
pub fn detect_install_method(
    install_root: &Path,
    executable: &Path,
    env_format: &str,
    env_aur: bool,
) -> InstallMethod {
    detect_install_method_in(
        install_root,
        executable,
        env_format,
        env_aur,
        Path::new(MARKER_DIR),
    )
}

/// [`detect_install_method`] with an explicit shared-marker directory, so tests
/// do not depend on the host having Zapret-Zen installed from a package.
pub(crate) fn detect_install_method_in(
    install_root: &Path,
    executable: &Path,
    env_format: &str,
    env_aur: bool,
    shared: &Path,
) -> InstallMethod {
    // The AppImage runtime sets `ZAPRET_ZEN_PACKAGE_FORMAT=appimage` for this
    // process; host package markers must not block its self-update path.
    if let Some(method) = InstallMethod::parse(env_format) {
        if method == InstallMethod::LinuxAppImage {
            return method;
        }
    }
    let aur_marker = env_aur
        || install_root.join(AUR_MARKER_NAME).is_file()
        || shared.join(AUR_MARKER_NAME).is_file();
    if aur_marker {
        return InstallMethod::LinuxAur;
    }
    if let Some(method) = InstallMethod::parse(env_format) {
        if method.is_linux() && method != InstallMethod::LinuxAur {
            return method;
        }
    }
    let deb_marker =
        install_root.join(DEB_MARKER_NAME).is_file() || shared.join(DEB_MARKER_NAME).is_file();
    let rpm_marker =
        install_root.join(RPM_MARKER_NAME).is_file() || shared.join(RPM_MARKER_NAME).is_file();
    if deb_marker {
        return InstallMethod::LinuxDeb;
    }
    if rpm_marker {
        return InstallMethod::LinuxRpm;
    }
    if command_succeeds("pacman", &["-Qo", &executable.to_string_lossy()]) {
        return InstallMethod::LinuxAur;
    }
    if command_succeeds("dpkg-query", &["-S", &executable.to_string_lossy()]) {
        return InstallMethod::LinuxDeb;
    }
    if command_succeeds("rpm", &["-qf", &executable.to_string_lossy()]) {
        return InstallMethod::LinuxRpm;
    }
    InstallMethod::LinuxTarGz
}

/// Package name recorded in the AUR marker, when present.
pub fn aur_package_name(install_root: &Path) -> Option<String> {
    let shared = Path::new(MARKER_DIR).join(AUR_MARKER_NAME);
    for path in [install_root.join(AUR_MARKER_NAME), shared] {
        let Ok(text) = fs::read_to_string(&path) else {
            continue;
        };
        for line in text.lines() {
            if let Some(value) = line.trim().strip_prefix("pkgname=") {
                let value = value.trim();
                if !value.is_empty() {
                    return Some(value.to_string());
                }
            }
        }
    }
    std::env::var("ZAPRET_ZEN_AUR_PACKAGE")
        .ok()
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty())
}

fn command_succeeds(program: &str, args: &[&str]) -> bool {
    Command::new(program)
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|status| status.success())
        .unwrap_or(false)
}

/// Extract `archive` into `destination`, rejecting entries that escape it.
///
/// Returns the payload root: the single top-level directory when the archive
/// wraps everything in one, otherwise `destination` itself.
pub fn extract_tar_gz(archive_path: &Path, destination: &Path) -> io::Result<PathBuf> {
    fs::create_dir_all(destination)?;
    let file = fs::File::open(archive_path)?;
    let decoder = GzDecoder::new(file);
    let mut archive = Archive::new(decoder);
    archive.set_preserve_permissions(true);

    for entry in archive.entries()? {
        let mut entry = entry?;
        let path = entry.path()?.into_owned();
        validate_relative(&path)?;
        let target = destination.join(&path);
        if !target.starts_with(destination) {
            return Err(invalid_data(&path, "path escapes the extraction root"));
        }
        match entry.header().entry_type() {
            EntryType::Directory => {
                fs::create_dir_all(&target)?;
            }
            EntryType::Symlink => {
                let link = entry
                    .link_name()?
                    .ok_or_else(|| invalid_data(&path, "symlink without a target"))?;
                validate_symlink(&path, &link)?;
                if let Some(parent) = target.parent() {
                    fs::create_dir_all(parent)?;
                }
                remove_existing(&target)?;
                std::os::unix::fs::symlink(link, &target)?;
            }
            EntryType::Link => {
                let link = entry
                    .link_name()?
                    .ok_or_else(|| invalid_data(&path, "hard link without a target"))?;
                validate_relative(&link)?;
                let source = destination.join(&link);
                if !source.starts_with(destination) {
                    return Err(invalid_data(&path, "hard link escapes the extraction root"));
                }
                if let Some(parent) = target.parent() {
                    fs::create_dir_all(parent)?;
                }
                remove_existing(&target)?;
                fs::hard_link(&source, &target)?;
            }
            _ => {
                entry.unpack_in(destination)?;
            }
        }
    }
    Ok(resolve_payload_root(destination))
}

/// The extracted directory that contains the `zapret-zen` executable.
pub fn resolve_payload_root(destination: &Path) -> PathBuf {
    let executable = "zapret-zen";
    if destination.join(executable).is_file() {
        return destination.to_path_buf();
    }
    let mut directories: Vec<PathBuf> = Vec::new();
    if let Ok(entries) = fs::read_dir(destination) {
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_dir() {
                if path.join(executable).is_file() {
                    return path;
                }
                directories.push(path);
            }
        }
    }
    directories
        .into_iter()
        .find(|path| path.join(executable).is_file())
        .unwrap_or_else(|| destination.to_path_buf())
}

fn validate_relative(path: &Path) -> io::Result<()> {
    if path.as_os_str().is_empty() || path.is_absolute() {
        return Err(invalid_data(path, "absolute or empty archive path"));
    }
    for component in path.components() {
        match component {
            Component::Normal(_) | Component::CurDir => {}
            _ => return Err(invalid_data(path, "archive path contains '..'")),
        }
    }
    Ok(())
}

fn validate_symlink(path: &Path, link: &Path) -> io::Result<()> {
    if link.is_absolute() {
        return Err(invalid_data(path, "absolute symlink target"));
    }
    let mut depth: i32 = 0;
    for component in link.components() {
        match component {
            Component::Normal(_) => depth += 1,
            Component::CurDir => {}
            Component::ParentDir => {
                depth -= 1;
                if depth < 0 {
                    return Err(invalid_data(path, "symlink target escapes the archive"));
                }
            }
            _ => return Err(invalid_data(path, "unsupported symlink target")),
        }
    }
    Ok(())
}

fn remove_existing(path: &Path) -> io::Result<()> {
    match fs::symlink_metadata(path) {
        Ok(metadata) if metadata.is_dir() => fs::remove_dir_all(path),
        Ok(_) => fs::remove_file(path),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error),
    }
}

fn invalid_data(path: &Path, message: &str) -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        format!("{message}: {}", path.display()),
    )
}

/// Wait until `pid` is gone or the timeout expires.
pub fn wait_for_process_exit(pid: u32) -> bool {
    if pid == 0 {
        return true;
    }
    let proc_root = PathBuf::from(format!("/proc/{pid}"));
    let deadline = Instant::now() + WAIT_FOR_EXIT;
    while proc_root.exists() {
        if Instant::now() >= deadline {
            return false;
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    true
}

/// Extract `archive` and atomically swap it into `install_root`.
///
/// The old directory is moved aside, the new payload is renamed into place,
/// preserved user directories are carried over and the old tree is removed.
/// On failure the original directory is restored.
pub fn apply_tar_update(archive_path: &Path, install_root: &Path) -> io::Result<PathBuf> {
    let parent = install_root.parent().ok_or_else(|| {
        io::Error::new(
            io::ErrorKind::InvalidInput,
            "install root has no parent directory",
        )
    })?;
    let name = install_root
        .file_name()
        .map(|value| value.to_string_lossy().into_owned())
        .unwrap_or_else(|| "zapret-zen".to_string());
    let stamp = format!("{}-{}", std::process::id(), epoch_millis());
    let staging = parent.join(format!(".{name}.update-{stamp}"));
    let old = parent.join(format!(".{name}.old-{stamp}"));
    if staging.exists() {
        let _ = fs::remove_dir_all(&staging);
    }
    fs::create_dir_all(&staging)?;

    let result = (|| -> io::Result<PathBuf> {
        let payload = extract_tar_gz(archive_path, &staging.join("extract"))?;
        if !payload.join("zapret-zen").is_file() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "the update archive does not contain a zapret-zen executable",
            ));
        }
        let had_old = install_root.exists();
        if had_old {
            if old.exists() {
                fs::remove_dir_all(&old)?;
            }
            fs::rename(install_root, &old)?;
        }
        if let Err(error) = fs::rename(&payload, install_root) {
            if had_old {
                let _ = fs::rename(&old, install_root);
            }
            return Err(error);
        }
        if had_old {
            for name in PRESERVE_NAMES {
                let source = old.join(name);
                let target = install_root.join(name);
                if source.exists() && !target.exists() && fs::rename(&source, &target).is_err() {
                    // Preserved data is best-effort; the update itself
                    // already succeeded.
                    let _ = copy_tree(&source, &target);
                }
            }
            let _ = fs::remove_dir_all(&old);
        }
        Ok(install_root.to_path_buf())
    })();

    let _ = fs::remove_dir_all(&staging);
    result
}

fn epoch_millis() -> u128 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_millis())
        .unwrap_or(0)
}

fn copy_tree(source: &Path, target: &Path) -> io::Result<()> {
    if source.is_dir() {
        fs::create_dir_all(target)?;
        for entry in fs::read_dir(source)? {
            let entry = entry?;
            copy_tree(&entry.path(), &target.join(entry.file_name()))?;
        }
        Ok(())
    } else if source.is_file() {
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent)?;
        }
        fs::copy(source, target).map(|_| ())
    } else {
        Ok(())
    }
}

/// Start `executable` in a new session after the old process is gone.
pub fn relaunch_detached(executable: &Path, log_path: Option<&Path>) -> io::Result<()> {
    let stdout = match log_path {
        Some(path) => {
            if let Some(parent) = path.parent() {
                fs::create_dir_all(parent)?;
            }
            Some(
                fs::OpenOptions::new()
                    .create(true)
                    .append(true)
                    .open(path)?,
            )
        }
        None => None,
    };
    let stderr = stdout.as_ref().and_then(|file| file.try_clone().ok());
    let mut command = Command::new("setsid");
    command.arg(executable);
    command.stdin(Stdio::null());
    if let Some(stdout) = stdout {
        command.stdout(Stdio::from(stdout));
    }
    if let Some(stderr) = stderr {
        command.stderr(Stdio::from(stderr));
    }
    if let Some(parent) = executable.parent() {
        command.current_dir(parent);
    }
    match command.spawn() {
        Ok(_) => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => {
            let mut fallback = Command::new(executable);
            fallback.stdin(Stdio::null());
            if let Some(parent) = executable.parent() {
                fallback.current_dir(parent);
            }
            fallback.spawn().map(|_| ())
        }
        Err(error) => Err(error),
    }
}

/// Append one line to the updater log.
pub fn append_log(path: &Path, message: &str) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let line = format!("[zapret-zen-core] {message}\n");
    let _ = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .and_then(|mut file| std::io::Write::write_all(&mut file, line.as_bytes()));
}

/// `PATH` lookup without spawning a shell.
pub fn find_in_path(program: &str) -> Option<PathBuf> {
    let path = std::env::var_os("PATH")?;
    for directory in std::env::split_paths(&path) {
        let candidate = directory.join(program);
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

/// All executables the installer may call, resolved once.
pub fn available_programs() -> Vec<String> {
    [
        "pkexec", "apt-get", "apt", "dpkg", "dnf", "zypper", "rpm", "tar", "setsid",
    ]
    .into_iter()
    .filter(|program| find_in_path(program).is_some())
    .map(str::to_string)
    .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn temp_dir(name: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!(
            "zapret-zen-install-{name}-{}-{}",
            std::process::id(),
            epoch_millis()
        ));
        fs::create_dir_all(&path).unwrap();
        path
    }

    #[test]
    fn detects_markers_and_falls_back_to_tar() {
        let root = temp_dir("markers");
        let shared = root.join("shared-markers");
        assert_eq!(
            detect_install_method_in(&root, &root.join("zapret-zen"), "", false, &shared),
            InstallMethod::LinuxTarGz
        );
        fs::write(root.join(AUR_MARKER_NAME), "pkgname=zapret-zen-bin\n").unwrap();
        assert_eq!(
            detect_install_method_in(&root, &root.join("zapret-zen"), "", false, &shared),
            InstallMethod::LinuxAur
        );
        assert_eq!(aur_package_name(&root).as_deref(), Some("zapret-zen-bin"));
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn rejects_path_traversal_and_absolute_symlinks() {
        assert!(validate_relative(Path::new("../etc/passwd")).is_err());
        assert!(validate_relative(Path::new("/etc/passwd")).is_err());
        assert!(validate_relative(Path::new("runtime/zapret2")).is_ok());
        assert!(validate_symlink(Path::new("bin/x"), Path::new("../../etc")).is_err());
        assert!(validate_symlink(Path::new("bin/x"), Path::new("lib/libx.so")).is_ok());
        assert!(validate_symlink(Path::new("bin/x"), Path::new("/etc/passwd")).is_err());
    }

    fn write_archive(root: &Path, payload_name: &str) -> PathBuf {
        let source = root.join("source").join(payload_name);
        fs::create_dir_all(source.join("runtime")).unwrap();
        let mut executable = fs::File::create(source.join("zapret-zen")).unwrap();
        executable.write_all(b"#!/bin/sh\n").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(source.join("zapret-zen"), fs::Permissions::from_mode(0o755))
                .unwrap();
        }
        fs::write(source.join("runtime/pack.bin"), b"payload").unwrap();

        let archive = root.join("update.tar.gz");
        let file = fs::File::create(&archive).unwrap();
        let encoder = flate2::write::GzEncoder::new(file, flate2::Compression::fast());
        let mut builder = tar::Builder::new(encoder);
        builder.append_dir_all(payload_name, &source).unwrap();
        builder.into_inner().unwrap().finish().unwrap();
        archive
    }

    #[test]
    fn applies_archive_and_preserves_user_data() {
        let root = temp_dir("apply");
        let archive = write_archive(&root, "zapret-zen-3.0-linux-x86_64");
        let install = root.join("install");
        fs::create_dir_all(install.join("data")).unwrap();
        fs::write(install.join("data/settings.json"), b"user").unwrap();
        fs::write(install.join("old-file"), b"old").unwrap();

        let applied = apply_tar_update(&archive, &install).unwrap();
        assert_eq!(applied, install);
        assert!(install.join("zapret-zen").is_file());
        assert!(install.join("runtime/pack.bin").is_file());
        assert_eq!(
            fs::read(install.join("data/settings.json")).unwrap(),
            b"user"
        );
        assert!(!install.join("old-file").exists());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn waits_for_missing_process_immediately() {
        assert!(wait_for_process_exit(0));
        assert!(wait_for_process_exit(999_999_999));
    }
}
