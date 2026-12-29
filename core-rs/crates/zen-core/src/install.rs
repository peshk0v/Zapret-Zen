//! Installation method and release-asset rules for the built-in updater.
//!
//! The module is pure: it classifies a host from probes supplied by the
//! caller, picks the release asset that matches that method and the target
//! architecture, parses `SHA256SUMS.txt`, and renders the privileged install
//! commands. Filesystem access and `pacman`/`dpkg`/`rpm` lookups live in
//! `zen-platform`; network access stays in the Python update client.

use std::io::{self, Read};
use std::path::Path;

use serde_json::Value;
use sha2::{Digest, Sha256};

/// Marker written by the AUR packages (`/usr/share/zapret-zen/.aur-install`).
pub const AUR_MARKER_NAME: &str = ".aur-install";
/// Marker written by the `.deb` package (`/usr/share/zapret-zen/.deb-install`).
pub const DEB_MARKER_NAME: &str = ".deb-install";
/// Marker written by the `.rpm` package (`/usr/share/zapret-zen/.rpm-install`).
pub const RPM_MARKER_NAME: &str = ".rpm-install";
/// Shared marker directory installed by every Linux package.
pub const MARKER_DIR: &str = "/usr/share/zapret-zen";

/// Directories and files that an in-place update must never overwrite.
pub const PRESERVE_NAMES: [&str; 7] = [
    "data",
    "mods",
    "configs",
    "cache",
    "logs",
    "backups",
    "portable.flag",
];

/// How the running application was installed.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InstallMethod {
    Windows,
    LinuxDeb,
    LinuxRpm,
    LinuxTarGz,
    LinuxAppImage,
    LinuxAur,
}

impl InstallMethod {
    /// Stable identifier used by the Python layer and the check cache.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Windows => "windows",
            Self::LinuxDeb => "linux_deb",
            Self::LinuxRpm => "linux_rpm",
            Self::LinuxTarGz => "linux_tar_gz",
            Self::LinuxAppImage => "linux_appimage",
            Self::LinuxAur => "linux_aur",
        }
    }

    /// Parse an identifier, accepting the short aliases used in env vars.
    pub fn parse(value: &str) -> Option<Self> {
        match value.trim().to_ascii_lowercase().as_str() {
            "windows" | "win" | "win32" => Some(Self::Windows),
            "linux_deb" | "deb" | "debian" => Some(Self::LinuxDeb),
            "linux_rpm" | "rpm" | "fedora" => Some(Self::LinuxRpm),
            "linux_tar_gz" | "linux_targz" | "tar.gz" | "tar_gz" | "tar" | "portable" => {
                Some(Self::LinuxTarGz)
            }
            "linux_appimage" | "appimage" | "app-image" => Some(Self::LinuxAppImage),
            "linux_aur" | "aur" | "arch" => Some(Self::LinuxAur),
            _ => None,
        }
    }

    pub fn is_linux(self) -> bool {
        !matches!(self, Self::Windows)
    }

    /// AUR packages are upgraded by the AUR helper, never by the app itself.
    pub fn managed_by_package_manager(self) -> bool {
        matches!(self, Self::LinuxAur)
    }

    /// Whether the built-in download/install path may run at all.
    pub fn self_update_allowed(self) -> bool {
        !self.managed_by_package_manager()
    }

    /// Archive extension of the release asset for this method.
    pub fn asset_extension(self) -> &'static str {
        match self {
            Self::Windows => "zip",
            Self::LinuxDeb => "deb",
            Self::LinuxRpm => "rpm",
            Self::LinuxTarGz => "tar.gz",
            Self::LinuxAppImage => "AppImage",
            Self::LinuxAur => "",
        }
    }

    /// Coarse asset kind reported to the UI (`windows_zip`, `deb`, ...).
    pub fn asset_kind(self) -> &'static str {
        match self {
            Self::Windows => "windows_zip",
            Self::LinuxDeb => "deb",
            Self::LinuxRpm => "rpm",
            Self::LinuxTarGz => "tar_gz",
            Self::LinuxAppImage => "appimage",
            Self::LinuxAur => "aur_source",
        }
    }

    /// Package-manager work happens through polkit; tar.gz may not need it.
    pub fn requires_elevation(self) -> bool {
        matches!(self, Self::LinuxDeb | Self::LinuxRpm)
    }

    /// Short instruction shown next to an AUR installation.
    pub fn package_manager_hint(self) -> &'static str {
        match self {
            Self::LinuxAur => "yay -Syu  (or paru -Syu)",
            Self::LinuxDeb => "pkexec apt-get install -y <file>.deb",
            Self::LinuxRpm => "pkexec dnf install -y <file>.rpm",
            Self::LinuxTarGz => "replace the extracted application directory",
            Self::LinuxAppImage => "replace the current AppImage with the downloaded file",
            Self::Windows => "run the portable Windows update",
        }
    }
}

/// Target CPU architecture used in release asset names.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TargetArch {
    X86_64,
    Aarch64,
}

impl TargetArch {
    pub fn parse(value: &str) -> Option<Self> {
        match value.trim().to_ascii_lowercase().as_str() {
            "x86_64" | "x86-64" | "amd64" | "x64" => Some(Self::X86_64),
            "aarch64" | "arm64" => Some(Self::Aarch64),
            _ => None,
        }
    }

    /// Architecture this binary was compiled for.
    ///
    /// `std::env::consts::ARCH` is the Rust target architecture (`x86_64`,
    /// `aarch64`, ...), so a native build reports its own CPU without probing
    /// the host at runtime.
    pub fn host() -> Option<Self> {
        Self::parse(std::env::consts::ARCH)
    }

    /// [`Self::host`] with the historical x86_64 fallback for unknown CPUs.
    pub fn host_or_x86_64() -> Self {
        Self::host().unwrap_or(Self::X86_64)
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::X86_64 => "x86_64",
            Self::Aarch64 => "aarch64",
        }
    }

    /// Windows asset suffix (`x64`, `arm64`).
    pub fn windows(self) -> &'static str {
        match self {
            Self::X86_64 => "x64",
            Self::Aarch64 => "arm64",
        }
    }

    /// Linux asset suffix (`x86_64`, `aarch64`).
    pub fn linux(self) -> &'static str {
        match self {
            Self::X86_64 => "x86_64",
            Self::Aarch64 => "aarch64",
        }
    }
}

/// Facts collected on the host before classification.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct InstallProbe {
    pub os: String,
    pub install_root: String,
    pub executable: String,
    /// `ZAPRET_ZEN_PACKAGE_FORMAT` (deb/rpm/tar.gz/aur), empty when unset.
    pub env_format: String,
    /// `ZAPRET_ZEN_AUR_INSTALL` was set to a truthy value.
    pub env_aur: bool,
    pub aur_marker: bool,
    pub deb_marker: bool,
    pub rpm_marker: bool,
    /// `pacman -Qo <executable>` succeeded.
    pub pacman_owned: Option<bool>,
    /// `dpkg-query -S <executable>` succeeded.
    pub dpkg_owned: Option<bool>,
    /// `rpm -qf <executable>` succeeded.
    pub rpm_owned: Option<bool>,
}

/// Classify the host. AUR markers win over everything else on Linux, because
/// an AUR package also owns files under `/usr` and may look like a `.deb` or a
/// manual archive otherwise.
pub fn detect_install_method(probe: &InstallProbe) -> InstallMethod {
    if !probe.os.eq_ignore_ascii_case("linux") {
        return InstallMethod::Windows;
    }
    // The AppImage runtime sets `ZAPRET_ZEN_PACKAGE_FORMAT=appimage` for this
    // process; host package markers must not block its self-update path.
    if let Some(method) = InstallMethod::parse(&probe.env_format) {
        if method == InstallMethod::LinuxAppImage {
            return method;
        }
    }
    if probe.env_aur || probe.aur_marker || probe.pacman_owned == Some(true) {
        return InstallMethod::LinuxAur;
    }
    if let Some(method) = InstallMethod::parse(&probe.env_format) {
        if method.is_linux() && method != InstallMethod::LinuxAur {
            return method;
        }
    }
    if probe.deb_marker || probe.dpkg_owned == Some(true) {
        return InstallMethod::LinuxDeb;
    }
    if probe.rpm_marker || probe.rpm_owned == Some(true) {
        return InstallMethod::LinuxRpm;
    }
    InstallMethod::LinuxTarGz
}

/// Release asset expected for `method` and `arch`, or an empty string for AUR.
pub fn expected_asset_name(method: InstallMethod, arch: TargetArch, version: &str) -> String {
    let version = version.trim().trim_start_matches('v');
    match method {
        InstallMethod::Windows => {
            format!("zapret_zen_{version}_portable_win_{}.zip", arch.windows())
        }
        InstallMethod::LinuxDeb => format!("zapret-zen-v{version}-linux-{}.deb", arch.linux()),
        InstallMethod::LinuxRpm => format!("zapret-zen-v{version}-linux-{}.rpm", arch.linux()),
        InstallMethod::LinuxTarGz => format!("zapret-zen-v{version}-linux-{}.tar.gz", arch.linux()),
        InstallMethod::LinuxAppImage => format!("Zapret-Zen-{}.AppImage", arch.linux()),
        InstallMethod::LinuxAur => String::new(),
    }
}

/// Does a release asset name belong to `method` and `arch`?
pub fn asset_matches(name: &str, method: InstallMethod, arch: TargetArch) -> bool {
    let lower = name.trim().to_ascii_lowercase();
    if lower.is_empty() {
        return false;
    }
    match method {
        InstallMethod::Windows => {
            lower.contains("portable") && lower.ends_with(&format!("win_{}.zip", arch.windows()))
        }
        InstallMethod::LinuxDeb => linux_asset_matches(&lower, "deb", arch),
        InstallMethod::LinuxRpm => linux_asset_matches(&lower, "rpm", arch),
        InstallMethod::LinuxTarGz => linux_asset_matches(&lower, "tar.gz", arch),
        InstallMethod::LinuxAppImage => {
            lower.ends_with(&format!("zapret-zen-{}.appimage", arch.linux()))
                || lower.ends_with(&format!("-linux-{}.appimage", arch.linux()))
        }
        InstallMethod::LinuxAur => false,
    }
}

fn linux_asset_matches(lower: &str, extension: &str, arch: TargetArch) -> bool {
    if lower.ends_with(&format!("-linux-{}.{extension}", arch.linux())) {
        return true;
    }
    // Debian tooling calls x86_64 "amd64"; accept a hand-built asset too.
    matches!(arch, TargetArch::X86_64) && lower.ends_with(&format!("-linux-amd64.{extension}"))
}

/// First asset matching the method and architecture.
pub fn pick_asset(assets: &[Value], method: InstallMethod, arch: TargetArch) -> Option<&Value> {
    assets.iter().find(|asset| {
        asset
            .get("name")
            .map(crate::jsonio::python_str)
            .is_some_and(|name| asset_matches(&name, method, arch))
    })
}

/// `sha256` of a byte slice, lower-case hex.
pub fn sha256_hex(bytes: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    format!("{:x}", hasher.finalize())
}

/// `sha256` of a file, streamed so multi-hundred-megabyte bundles fit.
pub fn sha256_file(path: &Path) -> io::Result<String> {
    let mut file = std::fs::File::open(path)?;
    let mut hasher = Sha256::new();
    let mut buffer = [0_u8; 64 * 1024];
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

/// Extract the checksum for `asset_name` from a `SHA256SUMS.txt` payload.
///
/// Accepts the GNU coreutils form (`<hash>  <name>`), a binary marker
/// (`*name`), an optional `./` prefix and paths with directories.
pub fn parse_sha256sums(text: &str, asset_name: &str) -> Option<String> {
    let wanted = asset_name.trim();
    if wanted.is_empty() {
        return None;
    }
    for line in text.lines() {
        let mut fields = line.split_whitespace();
        let Some(hash) = fields.next() else {
            continue;
        };
        let Some(name) = fields.next() else {
            continue;
        };
        if !is_sha256_hex(hash) {
            continue;
        }
        let name = name.trim_start_matches('*').trim_start_matches("./");
        let base = name.rsplit('/').next().unwrap_or(name);
        if name == wanted || base == wanted {
            return Some(hash.to_ascii_lowercase());
        }
    }
    None
}

/// Whether `value` looks like a 64-character SHA-256 digest.
pub fn is_sha256_hex(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit())
}

/// Verify a downloaded asset against an expected digest.
pub fn verify_sha256_file(path: &Path, expected: &str) -> io::Result<bool> {
    let expected = expected
        .trim()
        .trim_start_matches("sha256:")
        .to_ascii_lowercase();
    if !is_sha256_hex(&expected) {
        return Ok(false);
    }
    Ok(sha256_file(path)? == expected)
}

/// Command candidates for a Linux package install, in the order to try.
///
/// `available` is the list of executables found on `PATH`; `elevated` adds
/// `pkexec` in front. Commands are argv vectors, never a shell string.
pub fn package_install_commands(
    method: InstallMethod,
    package_path: &str,
    available: &[String],
    elevated: bool,
) -> Vec<Vec<String>> {
    let has = |name: &str| available.iter().any(|item| item == name);
    let mut prefix: Vec<String> = Vec::new();
    if elevated {
        prefix.push("pkexec".to_string());
    }
    let path = package_path.to_string();
    let mut commands: Vec<Vec<String>> = Vec::new();
    let mut push = |program: &str, args: &[&str]| {
        if !has(program) {
            return;
        }
        let mut command = prefix.clone();
        command.push(program.to_string());
        command.extend(args.iter().map(|arg| arg.to_string()));
        command.push(path.clone());
        commands.push(command);
    };
    match method {
        InstallMethod::LinuxDeb => {
            push("apt-get", &["install", "-y"]);
            push("apt", &["install", "-y"]);
            push("dpkg", &["-i"]);
        }
        InstallMethod::LinuxRpm => {
            push("dnf", &["install", "-y"]);
            push(
                "zypper",
                &["--non-interactive", "install", "--allow-unsigned-rpm"],
            );
            push("rpm", &["-Uvh", "--replacepkgs"]);
        }
        _ => {}
    }
    commands
}

/// Host facts used to render `app_update_context` for the UI.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct UpdateContextInput<'a> {
    pub method: InstallMethod,
    pub arch: TargetArch,
    pub platform: &'a str,
    pub install_root: &'a str,
    pub executable: &'a str,
    pub aur_package: &'a str,
    /// Absolute path of `pkexec`, empty when not found.
    pub elevation_tool: &'a str,
    pub is_elevated: bool,
    pub install_root_writable: bool,
    /// Detection reason already known to the caller (AUR, missing polkit).
    pub reason: &'a str,
}

impl UpdateContextInput<'_> {
    /// Package-manager installs and non-writable archives need elevation.
    pub fn requires_elevation(&self) -> bool {
        match self.method {
            InstallMethod::LinuxDeb | InstallMethod::LinuxRpm => true,
            InstallMethod::LinuxTarGz => !self.install_root_writable && !self.is_elevated,
            InstallMethod::Windows | InstallMethod::LinuxAppImage | InstallMethod::LinuxAur => {
                false
            }
        }
    }

    pub fn self_update_allowed(&self) -> bool {
        if self.method.managed_by_package_manager() {
            return false;
        }
        if self.requires_elevation() {
            return !self.elevation_tool.is_empty() || self.is_elevated;
        }
        true
    }

    pub fn supports_silent_staging(&self) -> bool {
        (self.platform.eq_ignore_ascii_case("windows")
            || self.method == InstallMethod::LinuxAppImage)
            && !self.method.managed_by_package_manager()
    }

    pub fn block_reason(&self) -> String {
        if !self.reason.is_empty() {
            return self.reason.to_string();
        }
        if self.method.managed_by_package_manager() {
            let package = if self.aur_package.is_empty() {
                "the AUR package"
            } else {
                self.aur_package
            };
            return format!(
                "Zapret-Zen is installed from the AUR ({package}) and is upgraded by the system package manager. Run `yay -Syu` or `paru -Syu`."
            );
        }
        String::new()
    }
}

/// Render the `app_update_context` payload the UI consumes.
pub fn app_update_context(input: &UpdateContextInput<'_>) -> Value {
    serde_json::json!({
        "method": input.method.as_str(),
        "install_root": input.install_root,
        "executable": input.executable,
        "target_arch": input.arch.as_str(),
        "aur_package": input.aur_package,
        "elevation_tool": input.elevation_tool,
        "reason": input.reason,
        "managed_by_package_manager": input.method.managed_by_package_manager(),
        "requires_elevation": input.requires_elevation(),
        "self_update_allowed": input.self_update_allowed(),
        "install_root_writable": input.install_root_writable,
        "supports_silent_staging": input.supports_silent_staging(),
        "asset_kind": input.method.asset_kind(),
        "asset_extension": input.method.asset_extension(),
        "package_manager_hint": input.method.package_manager_hint(),
        "block_reason": input.block_reason(),
    })
}

/// Reason the in-app updater refuses to run, if any.
pub fn update_block_reason(method: InstallMethod) -> Option<&'static str> {
    if method.managed_by_package_manager() {
        Some(
            "This build is installed from the AUR and is upgraded by the system package manager. Run `yay -Syu` or `paru -Syu`.",
        )
    } else {
        None
    }
}

/// `true` for names an update must preserve in the installation directory.
pub fn is_preserved(name: &str) -> bool {
    PRESERVE_NAMES.contains(&name) || name.starts_with("unins000")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn linux_probe() -> InstallProbe {
        InstallProbe {
            os: "linux".into(),
            install_root: "/usr/lib/zapret-zen".into(),
            executable: "/usr/lib/zapret-zen/zapret-zen".into(),
            ..Default::default()
        }
    }

    #[test]
    fn windows_and_unknown_os_are_windows() {
        let mut probe = linux_probe();
        probe.os = "windows".into();
        assert_eq!(detect_install_method(&probe), InstallMethod::Windows);
        probe.os = "macos".into();
        assert_eq!(detect_install_method(&probe), InstallMethod::Windows);
    }

    #[test]
    fn aur_markers_win_over_package_ownership() {
        let mut probe = linux_probe();
        probe.deb_marker = true;
        probe.dpkg_owned = Some(true);
        probe.aur_marker = true;
        assert_eq!(detect_install_method(&probe), InstallMethod::LinuxAur);

        let mut probe = linux_probe();
        probe.pacman_owned = Some(true);
        assert_eq!(detect_install_method(&probe), InstallMethod::LinuxAur);

        let mut probe = linux_probe();
        probe.env_aur = true;
        assert_eq!(detect_install_method(&probe), InstallMethod::LinuxAur);
    }

    #[test]
    fn package_markers_select_deb_and_rpm() {
        let mut probe = linux_probe();
        probe.deb_marker = true;
        assert_eq!(detect_install_method(&probe), InstallMethod::LinuxDeb);

        let mut probe = linux_probe();
        probe.rpm_marker = true;
        assert_eq!(detect_install_method(&probe), InstallMethod::LinuxRpm);

        let mut probe = linux_probe();
        probe.dpkg_owned = Some(true);
        assert_eq!(detect_install_method(&probe), InstallMethod::LinuxDeb);

        let mut probe = linux_probe();
        probe.rpm_owned = Some(true);
        assert_eq!(detect_install_method(&probe), InstallMethod::LinuxRpm);
    }

    #[test]
    fn env_override_and_tar_fallback() {
        let mut probe = linux_probe();
        probe.env_format = "rpm".into();
        assert_eq!(detect_install_method(&probe), InstallMethod::LinuxRpm);

        let mut probe = linux_probe();
        probe.env_format = "appimage".into();
        probe.aur_marker = true;
        probe.deb_marker = true;
        assert_eq!(detect_install_method(&probe), InstallMethod::LinuxAppImage);

        let mut probe = linux_probe();
        probe.env_format = "tar.gz".into();
        assert_eq!(detect_install_method(&probe), InstallMethod::LinuxTarGz);

        assert_eq!(
            detect_install_method(&linux_probe()),
            InstallMethod::LinuxTarGz
        );
    }

    #[test]
    fn aur_is_managed_and_blocked() {
        assert!(InstallMethod::LinuxAur.managed_by_package_manager());
        assert!(!InstallMethod::LinuxAur.self_update_allowed());
        assert!(update_block_reason(InstallMethod::LinuxAur).is_some());
        assert!(update_block_reason(InstallMethod::LinuxDeb).is_none());
        assert!(InstallMethod::LinuxDeb.self_update_allowed());
    }

    #[test]
    fn asset_names_match_the_release_workflow() {
        let assets = [
            "zapret_zen_3.0_portable_win_x64.zip",
            "zapret_zen_3.0_portable_win_arm64.zip",
            "zapret-zen-v3.0-linux-x86_64.tar.gz",
            "zapret-zen-v3.0-linux-x86_64.deb",
            "zapret-zen-v3.0-linux-x86_64.rpm",
            "Zapret-Zen-x86_64.AppImage",
            "zapret-zen-v3.0-linux-aarch64.tar.gz",
            "zapret-zen-v3.0-linux-aarch64.deb",
            "zapret-zen-v3.0-linux-aarch64.rpm",
            "Zapret-Zen-aarch64.AppImage",
            "SHA256SUMS.txt",
        ];
        let names: Vec<Value> = assets
            .iter()
            .map(|name| serde_json::json!({ "name": name }))
            .collect();
        assert_eq!(
            pick_asset(&names, InstallMethod::Windows, TargetArch::X86_64).unwrap()["name"],
            "zapret_zen_3.0_portable_win_x64.zip"
        );
        assert_eq!(
            pick_asset(&names, InstallMethod::LinuxDeb, TargetArch::X86_64).unwrap()["name"],
            "zapret-zen-v3.0-linux-x86_64.deb"
        );
        assert_eq!(
            pick_asset(&names, InstallMethod::LinuxRpm, TargetArch::X86_64).unwrap()["name"],
            "zapret-zen-v3.0-linux-x86_64.rpm"
        );
        assert_eq!(
            pick_asset(&names, InstallMethod::LinuxTarGz, TargetArch::X86_64).unwrap()["name"],
            "zapret-zen-v3.0-linux-x86_64.tar.gz"
        );
        assert_eq!(
            pick_asset(&names, InstallMethod::LinuxAppImage, TargetArch::X86_64).unwrap()["name"],
            "Zapret-Zen-x86_64.AppImage"
        );
        assert_eq!(
            pick_asset(&names, InstallMethod::LinuxDeb, TargetArch::Aarch64).unwrap()["name"],
            "zapret-zen-v3.0-linux-aarch64.deb"
        );
        assert_eq!(
            pick_asset(&names, InstallMethod::LinuxRpm, TargetArch::Aarch64).unwrap()["name"],
            "zapret-zen-v3.0-linux-aarch64.rpm"
        );
        assert_eq!(
            pick_asset(&names, InstallMethod::LinuxTarGz, TargetArch::Aarch64).unwrap()["name"],
            "zapret-zen-v3.0-linux-aarch64.tar.gz"
        );
        assert_eq!(
            pick_asset(&names, InstallMethod::LinuxAppImage, TargetArch::Aarch64).unwrap()["name"],
            "Zapret-Zen-aarch64.AppImage"
        );
        assert!(pick_asset(&names, InstallMethod::LinuxAur, TargetArch::X86_64).is_none());
        assert!(asset_matches(
            "zapret-zen-v3.0-linux-aarch64.deb",
            InstallMethod::LinuxDeb,
            TargetArch::Aarch64
        ));
        assert!(!asset_matches(
            "zapret-zen-v3.0-linux-aarch64.deb",
            InstallMethod::LinuxDeb,
            TargetArch::X86_64
        ));
        assert!(asset_matches(
            "Zapret-Zen-aarch64.AppImage",
            InstallMethod::LinuxAppImage,
            TargetArch::Aarch64
        ));
        assert!(asset_matches(
            "zapret-zen-x86_64.appimage",
            InstallMethod::LinuxAppImage,
            TargetArch::X86_64
        ));
        assert!(!asset_matches(
            "Zapret-Zen-arm64.AppImage",
            InstallMethod::LinuxAppImage,
            TargetArch::X86_64
        ));
        assert!(!asset_matches(
            "zapret-zen-v3.0-linux-x86_64.deb.bak",
            InstallMethod::LinuxDeb,
            TargetArch::X86_64
        ));
        assert!(asset_matches(
            "ZAPRET-ZEN-V3.0-LINUX-X86_64.DEB",
            InstallMethod::LinuxDeb,
            TargetArch::X86_64
        ));
    }

    #[test]
    fn expected_asset_names_follow_the_workflow() {
        assert_eq!(
            expected_asset_name(InstallMethod::Windows, TargetArch::Aarch64, "v3.0"),
            "zapret_zen_3.0_portable_win_arm64.zip"
        );
        assert_eq!(
            expected_asset_name(InstallMethod::LinuxDeb, TargetArch::X86_64, "3.0"),
            "zapret-zen-v3.0-linux-x86_64.deb"
        );
        assert_eq!(
            expected_asset_name(InstallMethod::LinuxTarGz, TargetArch::X86_64, "3.0b1"),
            "zapret-zen-v3.0b1-linux-x86_64.tar.gz"
        );
        assert_eq!(
            expected_asset_name(InstallMethod::LinuxAppImage, TargetArch::X86_64, "3.0"),
            "Zapret-Zen-x86_64.AppImage"
        );
        assert_eq!(
            expected_asset_name(InstallMethod::LinuxDeb, TargetArch::Aarch64, "3.0"),
            "zapret-zen-v3.0-linux-aarch64.deb"
        );
        assert_eq!(
            expected_asset_name(InstallMethod::LinuxRpm, TargetArch::Aarch64, "3.0"),
            "zapret-zen-v3.0-linux-aarch64.rpm"
        );
        assert_eq!(
            expected_asset_name(InstallMethod::LinuxTarGz, TargetArch::Aarch64, "3.0"),
            "zapret-zen-v3.0-linux-aarch64.tar.gz"
        );
        assert_eq!(
            expected_asset_name(InstallMethod::LinuxAppImage, TargetArch::Aarch64, "3.0"),
            "Zapret-Zen-aarch64.AppImage"
        );
        assert_eq!(
            expected_asset_name(InstallMethod::LinuxAur, TargetArch::X86_64, "3.0"),
            ""
        );
    }

    #[test]
    fn sha256sums_parsing_accepts_release_and_aur_forms() {
        let a = "a".repeat(64);
        let b = "b".repeat(64);
        let c = "c".repeat(64);
        let d = "d".repeat(64);
        let text = format!(
            "{a}  zapret-zen-v3.0-linux-x86_64.deb\n{b} *zapret-zen-v3.0-linux-x86_64.rpm\n{c}  ./zapret_zen_3.0_portable_win_x64.zip\n{d}  dist/zapret-zen-v3.0-linux-x86_64.tar.gz\n"
        );
        assert_eq!(
            parse_sha256sums(&text, "zapret-zen-v3.0-linux-x86_64.deb").unwrap(),
            a
        );
        assert_eq!(
            parse_sha256sums(&text, "zapret-zen-v3.0-linux-x86_64.rpm").unwrap(),
            b
        );
        assert_eq!(
            parse_sha256sums(&text, "zapret_zen_3.0_portable_win_x64.zip").unwrap(),
            c
        );
        assert_eq!(
            parse_sha256sums(&text, "zapret-zen-v3.0-linux-x86_64.tar.gz").unwrap(),
            d
        );
        assert!(parse_sha256sums(&text, "missing.deb").is_none());
        assert!(parse_sha256sums("not-a-hash  file", "file").is_none());
    }

    #[test]
    fn sha256_helpers_roundtrip() {
        let digest = sha256_hex(b"abc");
        assert_eq!(
            digest,
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert!(is_sha256_hex(&digest));
        assert!(!is_sha256_hex("abc"));
    }

    #[test]
    fn install_commands_use_the_available_package_manager() {
        let available = vec![
            "pkexec".to_string(),
            "apt-get".to_string(),
            "dpkg".to_string(),
        ];
        let commands =
            package_install_commands(InstallMethod::LinuxDeb, "/tmp/update.deb", &available, true);
        assert_eq!(
            commands[0],
            vec!["pkexec", "apt-get", "install", "-y", "/tmp/update.deb"]
        );
        assert_eq!(commands[1], vec!["pkexec", "dpkg", "-i", "/tmp/update.deb"]);

        let available = vec!["dnf".to_string()];
        let commands =
            package_install_commands(InstallMethod::LinuxRpm, "/tmp/update.rpm", &available, true);
        assert_eq!(
            commands[0],
            vec!["pkexec", "dnf", "install", "-y", "/tmp/update.rpm"]
        );

        assert!(
            package_install_commands(
                InstallMethod::LinuxTarGz,
                "/tmp/update.tar.gz",
                &available,
                true
            )
            .is_empty()
        );
    }

    fn context_input<'a>(method: InstallMethod) -> UpdateContextInput<'a> {
        UpdateContextInput {
            method,
            arch: TargetArch::X86_64,
            platform: "linux",
            install_root: "/usr/lib/zapret-zen",
            executable: "/usr/lib/zapret-zen/zapret-zen",
            aur_package: "",
            elevation_tool: "/usr/bin/pkexec",
            is_elevated: false,
            install_root_writable: false,
            reason: "",
        }
    }

    #[test]
    fn update_context_windows_allows_silent_staging() {
        let mut input = context_input(InstallMethod::Windows);
        input.platform = "windows";
        let context = app_update_context(&input);
        assert_eq!(context["method"], "windows");
        assert_eq!(context["managed_by_package_manager"], false);
        assert_eq!(context["self_update_allowed"], true);
        assert_eq!(context["supports_silent_staging"], true);
        assert_eq!(context["requires_elevation"], false);
    }

    #[test]
    fn update_context_aur_is_managed_and_blocked() {
        let mut input = context_input(InstallMethod::LinuxAur);
        input.aur_package = "zapret-zen-git";
        let context = app_update_context(&input);
        assert_eq!(context["managed_by_package_manager"], true);
        assert_eq!(context["self_update_allowed"], false);
        assert_eq!(context["supports_silent_staging"], false);
        assert!(
            context["block_reason"]
                .as_str()
                .unwrap()
                .contains("zapret-zen-git")
        );
    }

    #[test]
    fn update_context_requires_polkit_for_packages() {
        let mut input = context_input(InstallMethod::LinuxDeb);
        input.elevation_tool = "";
        let context = app_update_context(&input);
        assert_eq!(context["requires_elevation"], true);
        assert_eq!(context["self_update_allowed"], false);

        input.elevation_tool = "/usr/bin/pkexec";
        assert_eq!(app_update_context(&input)["self_update_allowed"], true);
        // Root does not need pkexec.
        input.elevation_tool = "";
        input.is_elevated = true;
        assert_eq!(app_update_context(&input)["self_update_allowed"], true);
    }

    #[test]
    fn update_context_appimage_allows_self_update_and_staging() {
        let mut input = context_input(InstallMethod::LinuxAppImage);
        input.install_root_writable = false;
        input.elevation_tool = "";
        let context = app_update_context(&input);
        assert_eq!(context["method"], "linux_appimage");
        assert_eq!(context["managed_by_package_manager"], false);
        assert_eq!(context["requires_elevation"], false);
        assert_eq!(context["self_update_allowed"], true);
        assert_eq!(context["supports_silent_staging"], true);
        assert_eq!(context["asset_kind"], "appimage");
        assert_eq!(context["asset_extension"], "AppImage");
    }

    #[test]
    fn update_context_tar_needs_elevation_only_when_read_only() {
        let mut input = context_input(InstallMethod::LinuxTarGz);
        input.install_root_writable = true;
        let context = app_update_context(&input);
        assert_eq!(context["requires_elevation"], false);
        assert_eq!(context["self_update_allowed"], true);

        input.install_root_writable = false;
        input.elevation_tool = "";
        let context = app_update_context(&input);
        assert_eq!(context["requires_elevation"], true);
        assert_eq!(context["self_update_allowed"], false);
    }

    #[test]
    fn update_context_uses_an_explicit_reason() {
        let mut input = context_input(InstallMethod::LinuxDeb);
        input.reason = "polkit is missing";
        let context = app_update_context(&input);
        assert_eq!(context["block_reason"], "polkit is missing");
    }

    #[test]
    fn host_arch_parses_every_supported_spelling() {
        assert_eq!(TargetArch::parse("x86_64"), Some(TargetArch::X86_64));
        assert_eq!(TargetArch::parse("X86-64"), Some(TargetArch::X86_64));
        assert_eq!(TargetArch::parse("amd64"), Some(TargetArch::X86_64));
        assert_eq!(TargetArch::parse("x64"), Some(TargetArch::X86_64));
        assert_eq!(TargetArch::parse("aarch64"), Some(TargetArch::Aarch64));
        assert_eq!(TargetArch::parse("ARM64"), Some(TargetArch::Aarch64));
        assert_eq!(TargetArch::parse("riscv64"), None);
    }

    #[test]
    fn host_arch_matches_the_compile_target() {
        assert_eq!(
            TargetArch::host(),
            TargetArch::parse(std::env::consts::ARCH)
        );
        if cfg!(target_arch = "aarch64") {
            assert_eq!(TargetArch::host(), Some(TargetArch::Aarch64));
            assert_eq!(TargetArch::host_or_x86_64(), TargetArch::Aarch64);
        } else if cfg!(target_arch = "x86_64") {
            assert_eq!(TargetArch::host(), Some(TargetArch::X86_64));
            assert_eq!(TargetArch::host_or_x86_64(), TargetArch::X86_64);
        }
    }

    #[test]
    fn preserved_names_cover_user_data() {
        assert!(is_preserved("data"));
        assert!(is_preserved("portable.flag"));
        assert!(is_preserved("unins000.exe"));
        assert!(!is_preserved("runtime"));
    }
}
