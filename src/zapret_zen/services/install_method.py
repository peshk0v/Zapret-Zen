"""Installation-method detection and release-asset rules for the updater.

The Rust core owns the same rules (:mod:`zen_core::install`); this module is
the Python fallback used when the native module is not built, plus the
filesystem/`PATH` probes passed to it. Keeping both paths identical matters:
a wrong method means the updater downloads the Windows zip on Linux again.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterable, Mapping

from zapret_zen import branding
from zapret_zen.runtime_env import build_channel as detect_build_channel
from zapret_zen.runtime_env import homebrew_cellar_info, is_appimage, is_homebrew_path
from zapret_zen.services import core_bridge

AUR_MARKER_NAME = ".aur-install"
DEB_MARKER_NAME = ".deb-install"
RPM_MARKER_NAME = ".rpm-install"
MARKER_DIR = Path("/usr/share/zapret-zen")
BETA_MARKER_DIR = Path("/usr/share/zapret-zen-beta")

#: Directories an in-place update must carry over from the old tree.
PRESERVE_NAMES = ("data", "mods", "configs", "cache", "logs", "backups", "portable.flag")

_TRUTHY = {"1", "true", "yes", "on"}


class InstallMethod(str, Enum):
    WINDOWS = "windows"
    MACOS = "macos"
    LINUX_DEB = "linux_deb"
    LINUX_RPM = "linux_rpm"
    LINUX_TAR_GZ = "linux_tar_gz"
    LINUX_APPIMAGE = "linux_appimage"
    LINUX_AUR = "linux_aur"

    @classmethod
    def parse(cls, value: object) -> "InstallMethod | None":
        text = str(value or "").strip().lower()
        aliases = {
            "windows": cls.WINDOWS,
            "win": cls.WINDOWS,
            "win32": cls.WINDOWS,
            "macos": cls.MACOS,
            "macos_bundle": cls.MACOS,
            "macos-app": cls.MACOS,
            "darwin": cls.MACOS,
            "osx": cls.MACOS,
            "linux_deb": cls.LINUX_DEB,
            "deb": cls.LINUX_DEB,
            "debian": cls.LINUX_DEB,
            "linux_rpm": cls.LINUX_RPM,
            "rpm": cls.LINUX_RPM,
            "fedora": cls.LINUX_RPM,
            "linux_tar_gz": cls.LINUX_TAR_GZ,
            "linux_targz": cls.LINUX_TAR_GZ,
            "tar.gz": cls.LINUX_TAR_GZ,
            "tar_gz": cls.LINUX_TAR_GZ,
            "tar": cls.LINUX_TAR_GZ,
            "portable": cls.LINUX_TAR_GZ,
            "linux_appimage": cls.LINUX_APPIMAGE,
            "appimage": cls.LINUX_APPIMAGE,
            "app-image": cls.LINUX_APPIMAGE,
            "linux_aur": cls.LINUX_AUR,
            "aur": cls.LINUX_AUR,
            "arch": cls.LINUX_AUR,
        }
        return aliases.get(text)

    @property
    def is_linux(self) -> bool:
        return self in {
            InstallMethod.LINUX_DEB,
            InstallMethod.LINUX_RPM,
            InstallMethod.LINUX_TAR_GZ,
            InstallMethod.LINUX_APPIMAGE,
            InstallMethod.LINUX_AUR,
        }

    @property
    def managed_by_package_manager(self) -> bool:
        return self is InstallMethod.LINUX_AUR

    @property
    def asset_extension(self) -> str:
        return {
            InstallMethod.WINDOWS: "zip",
            InstallMethod.MACOS: "zip",
            InstallMethod.LINUX_DEB: "deb",
            InstallMethod.LINUX_RPM: "rpm",
            InstallMethod.LINUX_TAR_GZ: "tar.gz",
            InstallMethod.LINUX_APPIMAGE: "AppImage",
            InstallMethod.LINUX_AUR: "",
        }[self]

    @property
    def asset_kind(self) -> str:
        return {
            InstallMethod.WINDOWS: "windows_zip",
            InstallMethod.MACOS: "macos_zip",
            InstallMethod.LINUX_DEB: "deb",
            InstallMethod.LINUX_RPM: "rpm",
            InstallMethod.LINUX_TAR_GZ: "tar_gz",
            InstallMethod.LINUX_APPIMAGE: "appimage",
            InstallMethod.LINUX_AUR: "aur_source",
        }[self]


@dataclass(frozen=True)
class InstallContext:
    method: InstallMethod
    install_root: Path
    executable: Path
    target_arch: str = "x86_64"
    aur_package: str = ""
    elevation_tool: str = ""
    reason: str = ""
    build_channel: str = ""

    @property
    def manual_update_only(self) -> bool:
        """macOS app bundles are replaced manually and never self-update."""
        return self.method is InstallMethod.MACOS

    @property
    def beta_build(self) -> bool:
        return branding.is_beta_channel(self.build_channel)

    @property
    def update_branch(self) -> str:
        """GitHub release selector dictated by the embedded channel."""
        return branding.update_branch(self.build_channel)

    @property
    def channel_locked(self) -> bool:
        return True

    @property
    def homebrew_managed(self) -> bool:
        """True for a Homebrew/Linuxbrew keg installation.

        The generic install method for a keg is ``linux_tar_gz`` (the payload
        has the same layout as the tar.gz release), but Homebrew owns the
        Cellar tree and replaces it on ``brew upgrade``. In-place self-update
        would break the keg and bypass the package manager, so treat it like
        the AUR installation.
        """
        return self.method is InstallMethod.LINUX_TAR_GZ and (
            is_homebrew_path(self.executable) or is_homebrew_path(self.install_root)
        )

    @property
    def managed_by_package_manager(self) -> bool:
        return self.method.managed_by_package_manager or self.homebrew_managed

    @property
    def install_root_writable(self) -> bool:
        root = self.install_root
        try:
            parent = root.parent
            return root.is_dir() and os.access(root, os.W_OK) and os.access(parent, os.W_OK)
        except OSError:
            return False

    @property
    def requires_elevation(self) -> bool:
        if self.method in (InstallMethod.LINUX_DEB, InstallMethod.LINUX_RPM):
            return True
        if self.method is InstallMethod.LINUX_TAR_GZ:
            return not self.install_root_writable and _effective_uid() != 0
        return False

    @property
    def self_update_allowed(self) -> bool:
        if self.manual_update_only or self.managed_by_package_manager:
            return False
        native = core_bridge.update_action_allowed(self.method.value)
        if native is False:
            return False
        if self.requires_elevation:
            return bool(self.elevation_tool) or _effective_uid() == 0
        return True

    @property
    def _homebrew_package_name(self) -> str:
        info = homebrew_cellar_info(self.executable) or homebrew_cellar_info(
            self.install_root
        )
        if info is not None:
            return info[1]
        return branding.homebrew_formula_name(self.build_channel)

    @property
    def package_manager_hint(self) -> str:
        if self.manual_update_only:
            bundle = branding.macos_app_bundle_name(self.build_channel)
            return (
                "download the matching macOS DMG/ZIP from GitHub Releases and "
                f"replace {bundle}"
            )
        if self.homebrew_managed:
            return f"brew upgrade {self._homebrew_package_name}"
        if self.managed_by_package_manager:
            return "yay -Syu  (or paru -Syu)"
        return {
            InstallMethod.LINUX_DEB: "pkexec apt-get install -y <file>.deb",
            InstallMethod.LINUX_RPM: "pkexec dnf install -y <file>.rpm",
            InstallMethod.LINUX_TAR_GZ: "replace the extracted application directory",
            InstallMethod.LINUX_APPIMAGE: "replace the current AppImage with the downloaded file",
            InstallMethod.WINDOWS: "run the portable Windows update",
        }.get(self.method, "")

    @property
    def block_reason(self) -> str:
        if self.reason:
            return self.reason
        app_name = branding.application_name(self.build_channel)
        if self.manual_update_only:
            bundle = branding.macos_app_bundle_name(self.build_channel)
            return (
                f"{app_name} for macOS does not use the in-app updater. Download the "
                f"matching macOS build from GitHub Releases and replace {bundle}."
            )
        if self.homebrew_managed:
            package = self._homebrew_package_name
            return (
                f"{app_name} is installed with Homebrew/Linuxbrew and is upgraded by "
                f"Homebrew. Run `brew upgrade {package}`."
            )
        if self.managed_by_package_manager:
            package = self.aur_package or "the AUR package"
            return (
                f"{app_name} is installed from the AUR ({package}) and is upgraded by the "
                "system package manager. Run `yay -Syu` or `paru -Syu`."
            )
        return ""


def _effective_uid() -> int:
    return os.geteuid() if hasattr(os, "geteuid") else 0


def normalize_channel(value: object) -> str:
    text = str(value or "").strip().lower()
    if text in {"beta", "prerelease", "pre-release", "pre"}:
        return "beta"
    return "stable"


def target_arch(machine: str | None = None) -> str:
    if machine is None:
        try:
            from zapret_zen.services import platform_compat

            value = platform_compat.platform_arch()
        except Exception:
            value = platform.machine().lower()
    else:
        value = str(machine).lower()
    value = value.lower()
    if "arm" in value or "aarch64" in value:
        return "aarch64"
    return "x86_64"


def windows_arch(machine: str | None = None) -> str:
    return "arm64" if target_arch(machine) == "aarch64" else "x64"


def _linux_asset_matches(lower: str, extension: str, arch: str) -> bool:
    if lower.endswith(f"-linux-{arch}.{extension}"):
        return True
    return arch == "x86_64" and lower.endswith(f"-linux-amd64.{extension}")


def asset_matches(name: str, method: InstallMethod, arch: str) -> bool:
    lower = str(name or "").strip().lower()
    if not lower:
        return False
    if method is InstallMethod.WINDOWS:
        suffix = "win_arm64.zip" if arch == "aarch64" else "win_x64.zip"
        return "portable" in lower and lower.endswith(suffix)
    if method is InstallMethod.MACOS:
        # Manual replacement only: never let the in-app updater select an asset.
        return False
    if method is InstallMethod.LINUX_DEB:
        return _linux_asset_matches(lower, "deb", arch)
    if method is InstallMethod.LINUX_RPM:
        return _linux_asset_matches(lower, "rpm", arch)
    if method is InstallMethod.LINUX_TAR_GZ:
        return _linux_asset_matches(lower, "tar.gz", arch)
    if method is InstallMethod.LINUX_APPIMAGE:
        return lower.endswith(f"zapret-zen-{arch}.appimage") or lower.endswith(
            f"-linux-{arch}.appimage"
        )
    return False


def select_release_asset(
    assets: Iterable[Mapping[str, object]],
    method: InstallMethod,
    arch: str,
) -> dict[str, object] | None:
    items = [dict(item) for item in assets if isinstance(item, Mapping)]
    native = core_bridge.select_release_asset_json(
        json.dumps(items),
        method.value,
        arch,
    )
    if native:
        try:
            payload = json.loads(native)
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, dict):
            return payload
    for asset in items:
        if asset_matches(str(asset.get("name") or ""), method, arch):
            return asset
    return None


def expected_asset_name(method: InstallMethod, arch: str, version: str) -> str:
    version = str(version or "").strip().lstrip("v")
    native = core_bridge.expected_asset_name(method.value, arch, version)
    if native:
        return str(native)
    if method is InstallMethod.WINDOWS:
        suffix = "arm64" if arch == "aarch64" else "x64"
        return f"zapret_zen_{version}_portable_win_{suffix}.zip"
    if method is InstallMethod.MACOS:
        return ""
    if method is InstallMethod.LINUX_DEB:
        return f"zapret-zen-v{version}-linux-{arch}.deb"
    if method is InstallMethod.LINUX_RPM:
        return f"zapret-zen-v{version}-linux-{arch}.rpm"
    if method is InstallMethod.LINUX_TAR_GZ:
        return f"zapret-zen-v{version}-linux-{arch}.tar.gz"
    if method is InstallMethod.LINUX_APPIMAGE:
        return f"Zapret-Zen-{arch}.AppImage"
    return ""


def parse_sha256sums(text: str, asset_name: str) -> str:
    native = core_bridge.parse_sha256sums(text, asset_name)
    if native:
        return str(native)
    wanted = str(asset_name or "").strip()
    if not wanted:
        return ""
    for line in str(text or "").splitlines():
        fields = line.split()
        if len(fields) < 2:
            continue
        digest, name = fields[0], fields[1]
        if len(digest) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in digest):
            continue
        name = name.lstrip("*")
        if name.startswith("./"):
            name = name[2:]
        if name == wanted or name.rsplit("/", 1)[-1] == wanted:
            return digest.lower()
    return ""


def sha256_file(path: str | Path) -> str:
    native = core_bridge.sha256_file(str(path))
    if native:
        return str(native)
    hasher = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def verify_sha256_file(path: str | Path, expected: str) -> bool:
    value = str(expected or "").strip().lower()
    if value.startswith("sha256:"):
        value = value[7:]
    if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
        return False
    try:
        return sha256_file(path) == value
    except OSError:
        return False


def available_install_programs() -> list[str]:
    native = core_bridge.available_install_programs()
    if native is not None:
        return list(native)
    return [
        name
        for name in ("pkexec", "apt-get", "apt", "dpkg", "dnf", "zypper", "rpm", "tar", "setsid")
        if shutil.which(name)
    ]


def package_install_commands(
    method: InstallMethod,
    package_path: str | Path,
    *,
    elevated: bool = True,
    available: Iterable[str] | None = None,
) -> list[list[str]]:
    programs = list(available) if available is not None else available_install_programs()
    native = core_bridge.package_install_commands_json(
        method.value, str(package_path), programs, elevated
    )
    if native:
        try:
            payload = json.loads(native)
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, list):
            return [[str(part) for part in command] for command in payload if isinstance(command, list)]
    prefix = ["pkexec"] if elevated else []
    path = str(package_path)
    commands: list[list[str]] = []

    def add(program: str, args: list[str]) -> None:
        if program in programs:
            commands.append([*prefix, program, *args, path])

    if method is InstallMethod.LINUX_DEB:
        add("apt-get", ["install", "-y"])
        add("apt", ["install", "-y"])
        add("dpkg", ["-i"])
    elif method is InstallMethod.LINUX_RPM:
        add("dnf", ["install", "-y"])
        add("zypper", ["--non-interactive", "install", "--allow-unsigned-rpm"])
        add("rpm", ["-Uvh", "--replacepkgs"])
    return commands


def _marker_exists(install_root: Path, name: str) -> bool:
    return (
        (install_root / name).is_file()
        or (MARKER_DIR / name).is_file()
        or (BETA_MARKER_DIR / name).is_file()
    )


def _read_aur_package(install_root: Path) -> str:
    for path in (
        install_root / AUR_MARKER_NAME,
        MARKER_DIR / AUR_MARKER_NAME,
        BETA_MARKER_DIR / AUR_MARKER_NAME,
    ):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            if line.strip().startswith("pkgname="):
                value = line.split("=", 1)[1].strip()
                if value:
                    return value
    return os.environ.get("ZAPRET_ZEN_AUR_PACKAGE", "").strip()


def _command_succeeds(command: list[str]) -> bool:
    try:
        return (
            subprocess.run(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
                check=False,
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


def _owner_method(executable: Path) -> InstallMethod | None:
    if not executable.exists():
        return None
    text = str(executable)
    if shutil.which("pacman") and _command_succeeds(["pacman", "-Qo", text]):
        return InstallMethod.LINUX_AUR
    if shutil.which("dpkg-query") and _command_succeeds(["dpkg-query", "-S", text]):
        return InstallMethod.LINUX_DEB
    if shutil.which("rpm") and _command_succeeds(["rpm", "-qf", text]):
        return InstallMethod.LINUX_RPM
    return None


def detect_install_context(
    *,
    install_root: str | Path | None = None,
    executable: str | Path | None = None,
    os_name: str | None = None,
    env: Mapping[str, str] | None = None,
    machine: str | None = None,
    use_native: bool = True,
) -> InstallContext:
    """Classify the current installation once per process."""
    environment = os.environ if env is None else env
    if os_name is not None:
        platform_name = str(os_name).strip().lower()
    elif sys.platform.startswith("linux"):
        platform_name = "linux"
    elif sys.platform == "darwin":
        platform_name = "macos"
    else:
        platform_name = "windows"
    root = Path(install_root) if install_root is not None else Path(sys.executable).resolve().parent
    exe = Path(executable) if executable is not None else Path(sys.executable)
    arch = target_arch(machine)
    channel = detect_build_channel(exe, environment=environment)

    if platform_name in {"macos", "darwin", "osx"}:
        app_name = branding.application_name(channel)
        bundle_name = branding.macos_app_bundle_name(channel)
        reason = (
            f"{app_name} for macOS uses manual updates: the in-app updater is "
            "disabled so the signed/notarized app bundle is never replaced by "
            "an incompatible channel or asset. Download the matching macOS "
            f"DMG/ZIP from GitHub Releases and replace {bundle_name}."
        )
        if branding.is_beta_channel(channel):
            reason += (
                f" This is a macOS beta build ({channel}); the stable update "
                "channel is intentionally not used."
            )
        return InstallContext(
            method=InstallMethod.MACOS,
            install_root=root,
            executable=exe,
            target_arch=arch,
            reason=reason,
            build_channel=channel,
        )

    if platform_name != "linux":
        return InstallContext(
            method=InstallMethod.WINDOWS,
            install_root=root,
            executable=exe,
            target_arch=arch,
            reason="",
            build_channel=channel,
        )

    env_format = str(environment.get("ZAPRET_ZEN_PACKAGE_FORMAT", "")).strip()
    appimage_runtime = (
        str(environment.get("ZAPRET_ZEN_APPIMAGE", "")).strip().lower() in _TRUTHY
        or env_format.lower() == "appimage"
        or (env is None and is_appimage())
    )
    if appimage_runtime and not env_format:
        env_format = "appimage"
    native_method: InstallMethod | None = None
    native_package = ""
    if use_native:
        native = core_bridge.detect_install_method_json(
            str(root), str(exe), platform_name, env_format
        )
        if native:
            try:
                payload = json.loads(native)
            except (TypeError, ValueError):
                payload = None
            if isinstance(payload, dict):
                native_method = InstallMethod.parse(payload.get("method"))
                native_package = str(payload.get("aur_package") or "")
                arch = str(payload.get("target_arch") or arch)

    if native_method is not None:
        method = native_method
    else:
        method = _detect_fallback(root, exe, environment, env_format)
    if appimage_runtime:
        method = InstallMethod.LINUX_APPIMAGE

    aur_package = ""
    if method is InstallMethod.LINUX_AUR:
        aur_package = native_package or _read_aur_package(root)
    elevation_tool = shutil.which("pkexec") or ""
    reason = ""
    if method is InstallMethod.LINUX_AUR:
        reason = (
            f"{branding.application_name(channel)} is installed from the AUR "
            f"({aur_package or 'AUR package'}) and is upgraded by the system "
            "package manager. Run `yay -Syu` or `paru -Syu`."
        )
    elif method in (InstallMethod.LINUX_DEB, InstallMethod.LINUX_RPM) and not elevation_tool and _effective_uid() != 0:
        reason = (
            "Installing the downloaded package requires polkit (`pkexec`), which was not found. "
            "Install polkit or update through the system package manager."
        )
    return InstallContext(
        method=method,
        install_root=root,
        executable=exe,
        target_arch=arch,
        aur_package=aur_package,
        elevation_tool=elevation_tool,
        reason=reason,
        build_channel=channel,
    )


def _detect_fallback(
    root: Path,
    executable: Path,
    environment: Mapping[str, str],
    env_format: str,
) -> InstallMethod:
    if str(environment.get("ZAPRET_ZEN_AUR_INSTALL", "")).strip().lower() in _TRUTHY:
        return InstallMethod.LINUX_AUR
    if _marker_exists(root, AUR_MARKER_NAME):
        return InstallMethod.LINUX_AUR
    parsed = InstallMethod.parse(env_format)
    if parsed is not None and parsed.is_linux and parsed is not InstallMethod.LINUX_AUR:
        return parsed
    if _marker_exists(root, DEB_MARKER_NAME):
        return InstallMethod.LINUX_DEB
    if _marker_exists(root, RPM_MARKER_NAME):
        return InstallMethod.LINUX_RPM
    owner = _owner_method(executable)
    return owner or InstallMethod.LINUX_TAR_GZ


def install_root_is_writable(context: InstallContext) -> bool:
    return context.install_root_writable
