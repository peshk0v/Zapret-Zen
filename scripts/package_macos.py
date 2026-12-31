#!/usr/bin/env python3
"""macOS .app staging and distribution artifacts for Zapret-Zen.

This module is standard-library only. It renders Info.plist metadata from the
repository template, stages runtime resources into Contents/Resources, inspects
Mach-O headers without external tools, and builds ZIP/DMG release artifacts on
macOS with ditto/hdiutil. Signing and validation live in the sibling scripts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from zapret_zen import branding  # noqa: E402

PACKAGING_DIR = ROOT / "packaging" / "macos"
TEMPLATE_PATH = PACKAGING_DIR / "Info.plist.template"
ENTITLEMENTS_PATH = PACKAGING_DIR / "entitlements.plist"

APP_NAME = branding.BASE_APP_NAME
APP_BUNDLE_NAME = branding.STABLE_MACOS_APP_BUNDLE
EXECUTABLE_NAME = "zapret-zen"
SIDECAR_NAME = "zapret-zen-core"
BUNDLE_ID = branding.STABLE_BUNDLE_ID
MIN_MACOS_VERSION = "12.0"
SUPPORTED_ARCHES = ("arm64", "x86_64")
ARCH_ALIASES = {
    "arm64": "arm64",
    "aarch64": "arm64",
    "x86_64": "x86_64",
    "amd64": "x86_64",
}
CPU_TYPES = {
    "x86_64": 0x01000007,
    "arm64": 0x0100000C,
}
CPU_NAMES = {value: key for key, value in CPU_TYPES.items()}
# Additional architectures that may appear inside a universal2 binary.
KNOWN_CPU_NAMES = {
    **CPU_NAMES,
    0x0100000E: "arm64_32",
    0x0200000C: "arm64_32",
    0x00000007: "i386",
    0x0000000C: "arm",
    0x00000012: "ppc",
    0x01000012: "ppc64",
}
# Pinned tg-ws-proxy-rs v2.8.3 macOS assets. The SHA-256 is of the extracted
# `tg-ws-proxy` binary renamed to runtime/tg-ws-proxy-rs in the bundle.
TG_WS_PROXY_RS_VERSION = "v2.8.3"
TG_WS_PROXY_RS = {
    "arm64": {
        "asset": "tg-ws-proxy-aarch64-apple-darwin.tar.gz",
        "archive_sha256": "c17799380c52122b13674069202b61c07910f283472eb8ba5e9a77f54496e8cd",
        "binary_sha256": "4765dd9cf3481ff9ea5a50ba8288f72f0ca5cfabab02f5cb36cf41b676b952a6",
    },
    "x86_64": {
        "asset": "tg-ws-proxy-x86_64-apple-darwin.tar.gz",
        "archive_sha256": "a52ab00581cc9c7dbb671eeec4a3e7276bf886597799f4c202d9cf9991946559",
        "binary_sha256": "1c254903ca24854e650ccd069e5e7a47fb9df6f050efe8e7225f3060ceadba07",
    },
}

# Required resources inside Contents/Resources after staging.
REQUIRED_RESOURCES = (
    "INSTALL.txt",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "third-party-licenses/MIT.txt",
    "app.icns",
    "ui_assets/icons/app.icns",
    "ui_assets/icons/app.png",
    "ui_assets/fonts",
    "ui_assets/licenses/MIT.txt",
    "ui_assets/service_icons",
    "themes/dark.json",
    "sample_data/default_mods",
    "configs/README.txt",
    "configs/list-general-user.txt",
    "default_packs/base_config.json",
    "translations/ru.json",
    "runtime/dns_manager.py",
    "runtime/tg-ws-proxy-rs",
    "runtime/tg-ws-proxy/proxy/__init__.py",
    "runtime/tg-ws-proxy/.github/cfproxy-domains.txt",
    "runtime/zapret2-macos/lists/list-general.txt",
    "runtime/zapret2-macos/lua/blobs.lua",
    "runtime/zapret2-macos/utils/targets.txt",
    "strategies/zapret/general.bat",
    "strategies/netzapret/mod.json",
)
FORBIDDEN_BUNDLE_SUFFIXES = (
    ".appimage",
    ".deb",
    ".rpm",
    ".desktop",
    ".exe",
    ".dll",
)
FORBIDDEN_BUNDLE_NAMES = (
    "nfqws2",
    "winws2.exe",
    "WinDivert64.sys",
    "WinDivert.dll",
    "org.zapretzen.policy",
    "49-zapret-zen.rules",
    "zapret-zen-privileged",
)
FORBIDDEN_RUNTIME_DIRS = (
    "runtime/zapret2-linux",
    "runtime/zapret-discord-youtube",
)
SKIP_NAMES = {".git", ".DS_Store", "__pycache__", ".mypy_cache", ".pytest_cache"}


def normalize_arch(value: object) -> str:
    raw = str(value or "").strip().lower()
    arch = ARCH_ALIASES.get(raw, raw)
    if arch not in SUPPORTED_ARCHES:
        raise SystemExit(
            f"unsupported macOS architecture: {value!r} "
            f"(supported: {', '.join(SUPPORTED_ARCHES)})"
        )
    return arch


def arch_release_name(arch: str) -> str:
    return normalize_arch(arch)


def tg_ntriple_arch(arch: str) -> str:
    return "aarch64" if normalize_arch(arch) == "arm64" else "x86_64"


def read_version(root: Path = ROOT) -> str:
    init = Path(root) / "src" / "zapret_zen" / "__init__.py"
    try:
        match = re.search(
            r'__version__\s*=\s*"([^"]+)"',
            init.read_text(encoding="utf-8"),
        )
        if match:
            return match.group(1)
    except OSError:
        pass
    return "0.0.0"


def macos_build_version(version: str) -> str:
    """Numeric CFBundleVersion derived from a release version.

    Apple expects dot-separated integers. ``3.3b2`` -> ``3.3.2``; missing
    components are padded to three fields.
    """
    numbers = re.findall(r"[0-9]+", str(version or ""))
    if not numbers:
        return "0.0.0"
    parts = [str(int(part)) for part in numbers[:4]]
    while len(parts) < 3:
        parts.append("0")
    return ".".join(parts)


def normalize_build_channel(value: object) -> str:
    channel = branding.normalize_channel(value)
    if channel not in {
        branding.CHANNEL_STABLE,
        branding.CHANNEL_BETA,
        branding.CHANNEL_DEVELOPMENT,
    }:
        raise SystemExit(
            f"invalid macOS build channel: {value!r} "
            "(use stable, beta or development)"
        )
    return channel


def render_info_plist(
    version: str,
    *,
    executable: str = EXECUTABLE_NAME,
    bundle_id: str | None = None,
    min_macos_version: str = MIN_MACOS_VERSION,
    build_channel: str = "stable",
    template_path: Path = TEMPLATE_PATH,
) -> bytes:
    template = Path(template_path).read_text(encoding="utf-8")
    channel = normalize_build_channel(build_channel)
    bundle = bundle_id or branding.macos_bundle_id(channel)
    values = {
        "@EXECUTABLE@": executable,
        "@BUNDLE_ID@": bundle,
        "@APP_NAME@": branding.application_name(channel),
        "@APP_SHORT_NAME@": branding.short_application_name(channel),
        "@VERSION@": str(version),
        "@BUILD_VERSION@": macos_build_version(version),
        "@MIN_MACOS@": min_macos_version,
        "@BUILD_CHANNEL@": channel,
    }
    for key, value in values.items():
        template = template.replace(key, value)
    if re.search(r"@[A-Z_]+@", template):
        raise SystemExit("Info.plist template has unresolved placeholders")
    plistlib.loads(template.encode("utf-8"))
    return template.encode("utf-8")


def write_info_plist(
    app_dir: Path,
    version: str,
    *,
    executable: str = EXECUTABLE_NAME,
    min_macos_version: str = MIN_MACOS_VERSION,
    build_channel: str = "stable",
) -> Path:
    target = Path(app_dir) / "Contents" / "Info.plist"
    target.parent.mkdir(parents=True, exist_ok=True)
    channel = normalize_build_channel(build_channel)
    target.write_bytes(
        render_info_plist(
            version,
            executable=executable,
            bundle_id=branding.macos_bundle_id(channel),
            min_macos_version=min_macos_version,
            build_channel=channel,
        )
    )
    pkg_info = target.parent / "PkgInfo"
    pkg_info.write_text("APPL????", encoding="ascii")
    return target


# ---------------------------------------------------------------------------
# Mach-O inspection (pure Python, works on Linux unit tests too)
# ---------------------------------------------------------------------------


def _macho_cpu_name(cputype: int) -> str:
    return KNOWN_CPU_NAMES.get(cputype, f"cpu-0x{cputype:08x}")


def macho_architectures(path: str | Path) -> tuple[str, ...] | None:
    """Return architecture names in a Mach-O (thin or fat), or ``None``.

    A non-Mach-O file returns ``None``. Malformed fat headers also return
    ``None`` so a Java class or random data beginning with 0xcafebabe is not
    mistaken for a binary.
    """
    file_path = Path(path)
    try:
        if not file_path.is_file() or file_path.is_symlink():
            return None
        data = file_path.read_bytes()[:4096]
    except OSError:
        return None
    if len(data) < 8:
        return None
    head = data[:4]
    thin = {
        b"\xcf\xfa\xed\xfe": ("<", 4),
        b"\xce\xfa\xed\xfe": ("<", 4),
        b"\xfe\xed\xfa\xcf": (">", 4),
        b"\xfe\xed\xfa\xce": (">", 4),
    }
    if head in thin:
        endian, offset = thin[head]
        if len(data) < offset + 4:
            return None
        cputype = struct.unpack(endian + "I", data[offset : offset + 4])[0]
        return (_macho_cpu_name(cputype),)
    fat_specs = {
        b"\xca\xfe\xba\xbe": (">", 20, False),
        b"\xbe\xba\xfe\xca": ("<", 20, False),
        b"\xca\xfe\xba\xbf": (">", 32, True),
        b"\xbf\xba\xfe\xca": ("<", 32, True),
    }
    if head not in fat_specs:
        return None
    endian, entry_size, _is64 = fat_specs[head]
    nfat = struct.unpack(endian + "I", data[4:8])[0]
    if nfat == 0 or nfat > 64:
        return None
    if len(data) < 8 + nfat * entry_size:
        return None
    archs: list[str] = []
    for index in range(nfat):
        start = 8 + index * entry_size
        cputype = struct.unpack(endian + "I", data[start : start + 4])[0]
        archs.append(_macho_cpu_name(cputype))
    return tuple(archs)


def macho_contains_arch(architectures: Sequence[str] | None, target_arch: str) -> bool:
    if not architectures:
        return False
    target = normalize_arch(target_arch)
    return target in architectures


def _is_elf_or_pe(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            head = stream.read(4)
    except OSError:
        return ""
    if head.startswith(b"\x7fELF"):
        return "ELF"
    if head[:2] == b"MZ" and path.is_file():
        return "PE"
    return ""


def sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


# ---------------------------------------------------------------------------
# Staging
# ---------------------------------------------------------------------------


def _ignore_junk(_directory: str, names: Iterable[str]) -> set[str]:
    ignored: set[str] = set()
    for name in names:
        if name in SKIP_NAMES or name.endswith((".pyc", ".pyo")):
            ignored.add(name)
    return ignored


def _copy_dir(source: Path, target: Path) -> None:
    source = Path(source)
    target = Path(target)
    if not source.is_dir():
        raise SystemExit(f"required resource directory is missing: {source}")
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, symlinks=True, ignore=_ignore_junk)
    _clean_tree(target)


def _copy_file(source: Path, target: Path, mode: int | None = None) -> None:
    source = Path(source)
    if not source.is_file():
        raise SystemExit(f"required resource file is missing: {source}")
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.is_file():
        target.unlink()
    shutil.copy2(source, target)
    if mode is not None:
        target.chmod(mode)


def _clean_tree(root: Path) -> None:
    for path in sorted(Path(root).rglob("*"), reverse=True):
        if path.name in SKIP_NAMES and path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.is_file() and path.suffix.lower() in {".pyc", ".pyo"}:
            path.unlink(missing_ok=True)


def _ensure_config_and_pack_defaults(repo: Path, resources: Path) -> None:
    """Stage configs/default_packs, creating runtime defaults if absent.

    These directories are generated user data on a developer checkout and are
    intentionally gitignored. A clean CI/release checkout therefore has no
    ``configs/`` or ``default_packs/`` tree; the bundle still needs the
    documented defaults so first-run hydration works identically.
    """
    configs_source = repo / "configs"
    configs_target = resources / "configs"
    if configs_source.is_dir():
        _copy_dir(configs_source, configs_target)
    else:
        configs_target.mkdir(parents=True, exist_ok=True)
    for name, content in (
        (
            "README.txt",
            "This folder contains editable user configuration files for Zapret-Zen.\n",
        ),
        ("list-general-user.txt", ""),
        ("list-exclude-user.txt", ""),
        ("ipset-all-user.txt", ""),
        ("ipset-exclude-user.txt", ""),
    ):
        target = configs_target / name
        if not target.exists():
            target.write_text(content, encoding="utf-8")

    packs_source = repo / "default_packs"
    packs_target = resources / "default_packs"
    if packs_source.is_dir():
        _copy_dir(packs_source, packs_target)
    else:
        packs_target.mkdir(parents=True, exist_ok=True)
    base_config = packs_target / "base_config.json"
    if not base_config.exists():
        base_config.write_text(
            json.dumps(
                {
                    "rules": ["base-rule-1", "base-rule-2"],
                    "dns": {"primary": "1.1.1.1", "secondary": "8.8.8.8"},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )


def _stage_runtime_pack(source_root: Path, resources: Path) -> None:
    """Stage text-only config/lists/lua for the macOS runtime profile.

    No capture engine binary is shipped on macOS in 3.3. Only platform-neutral
    text resources (lists, Lua helper scripts, target lists) are copied so the
    UI and runtime layout stay complete without pretending nfqws2/winws2 exist.
    """
    pack = resources / "runtime" / "zapret2-macos"
    pack.mkdir(parents=True, exist_ok=True)
    linux_pack = source_root / "runtime" / "zapret2-linux"
    for name in ("lists", "lua", "utils"):
        source = linux_pack / name
        target = pack / name
        if not source.is_dir():
            raise SystemExit(f"required runtime resource directory is missing: {source}")
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target, symlinks=True, ignore=_ignore_junk)
    for path in list(pack.rglob("*")):
        if path.is_file() and path.name == ".gitkeep":
            path.unlink()
    readme = PACKAGING_DIR / "zapret2-macos-README.txt"
    if readme.is_file():
        _copy_file(readme, pack / "README.txt")


def stage_app(
    app_dir: str | Path,
    *,
    version: str,
    arch: str,
    sidecar: str | Path,
    native_module: str | Path,
    tg_ws_proxy_rs: str | Path,
    repo_root: str | Path = ROOT,
    executable_name: str = EXECUTABLE_NAME,
    min_macos_version: str = MIN_MACOS_VERSION,
    build_channel: str = "stable",
) -> dict[str, object]:
    app = Path(app_dir)
    repo = Path(repo_root)
    target_arch = normalize_arch(arch)
    channel = normalize_build_channel(build_channel)
    if app.suffix != ".app":
        raise SystemExit(f"not an .app bundle: {app}")
    macos_dir = app / "Contents" / "MacOS"
    resources = app / "Contents" / "Resources"
    executable = macos_dir / executable_name
    if not executable.is_file():
        raise SystemExit(f"application executable is missing: {executable}")
    macos_dir.mkdir(parents=True, exist_ok=True)
    resources.mkdir(parents=True, exist_ok=True)

    sidecar_path = Path(sidecar)
    sidecar_archs = macho_architectures(sidecar_path)
    if not macho_contains_arch(sidecar_archs, target_arch):
        raise SystemExit(
            f"sidecar {sidecar_path} is not a {target_arch} Mach-O: {sidecar_archs}"
        )
    _copy_file(sidecar_path, macos_dir / SIDECAR_NAME, 0o755)

    module_path = Path(native_module)
    module_archs = macho_architectures(module_path)
    if not macho_contains_arch(module_archs, target_arch):
        raise SystemExit(
            f"native module {module_path} is not a {target_arch} Mach-O: {module_archs}"
        )
    _copy_file(module_path, macos_dir / module_path.name, 0o755)

    proxy_path = Path(tg_ws_proxy_rs)
    proxy_archs = macho_architectures(proxy_path)
    if not macho_contains_arch(proxy_archs, target_arch):
        raise SystemExit(
            f"tg-ws-proxy-rs {proxy_path} is not a {target_arch} Mach-O: {proxy_archs}"
        )
    _copy_file(proxy_path, resources / "runtime" / "tg-ws-proxy-rs", 0o755)

    icon = repo / "ui_assets" / "icons" / "app.icns"
    if not icon.is_file():
        raise SystemExit(
            f"macOS icon is missing: {icon} (run scripts/sync_app_icon.py first)"
        )
    _copy_file(icon, resources / "app.icns", 0o644)

    _copy_dir(repo / "ui_assets", resources / "ui_assets")
    _copy_dir(repo / "themes", resources / "themes")
    _copy_dir(repo / "sample_data", resources / "sample_data")
    _ensure_config_and_pack_defaults(repo, resources)
    _copy_dir(repo / "src" / "zapret_zen" / "translations", resources / "translations")
    _copy_dir(repo / "strategies" / "zapret", resources / "strategies" / "zapret")
    _copy_dir(
        repo / "strategies" / "netzapret", resources / "strategies" / "netzapret"
    )

    runtime_resources = resources / "runtime"
    runtime_resources.mkdir(parents=True, exist_ok=True)
    _copy_file(repo / "runtime" / "dns_manager.py", runtime_resources / "dns_manager.py")
    _copy_dir(
        repo / "runtime" / "tg-ws-proxy", runtime_resources / "tg-ws-proxy"
    )
    _stage_runtime_pack(repo, resources)
    _copy_file(repo / "LICENSE", resources / "LICENSE")
    _copy_file(
        repo / "THIRD_PARTY_NOTICES.md", resources / "THIRD_PARTY_NOTICES.md"
    )
    _copy_dir(
        repo / "third-party-licenses", resources / "third-party-licenses"
    )
    install_note = PACKAGING_DIR / "INSTALL.txt"
    if install_note.is_file():
        _copy_file(install_note, resources / "INSTALL.txt", 0o644)

    write_info_plist(
        app,
        version,
        executable=executable_name,
        min_macos_version=min_macos_version,
        build_channel=channel,
    )
    _clean_tree(resources)
    executable.chmod(0o755)
    return {
        "app": str(app),
        "arch": target_arch,
        "version": str(version),
        "build_channel": channel,
        "application_name": branding.application_name(channel),
        "bundle_id": branding.macos_bundle_id(channel),
        "app_bundle_name": branding.macos_app_bundle_name(channel),
        "executable": str(executable),
        "resources": str(resources),
    }


# ---------------------------------------------------------------------------
# Packaging (ZIP/DMG)
# ---------------------------------------------------------------------------


def artifact_name(version: str, arch: str, extension: str) -> str:
    return f"zapret-zen-v{str(version).strip()}-macos-{arch_release_name(arch)}.{extension}"


def _run(command: Sequence[str], *, description: str) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [str(part) for part in command],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(
            f"{description} failed ({result.returncode}): {' '.join(map(str, command))}\n"
            f"{result.stdout}{result.stderr}"
        )
    return result


def create_zip_archive(
    app_dir: str | Path,
    target: str | Path,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ditto: str | None = None,
) -> Path:
    app = Path(app_dir)
    target_path = Path(target)
    if not app.is_dir():
        raise SystemExit(f"app bundle not found for zip: {app}")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.unlink(missing_ok=True)
    binary = ditto or shutil.which("ditto")
    if not binary:
        raise SystemExit("ditto is required to create a macOS zip archive")
    result = runner(
        [
            binary,
            "-c",
            "-k",
            "--sequesterRsrc",
            "--keepParent",
            str(app),
            str(target_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"ditto zip creation failed: {result.stderr or result.stdout}")
    if not target_path.is_file():
        raise SystemExit(f"zip archive was not created: {target_path}")
    return target_path


def create_dmg_archive(
    app_dir: str | Path,
    target: str | Path,
    *,
    version: str,
    build_channel: str = "stable",
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    hdiutil: str | None = None,
    ditto: str | None = None,
) -> Path:
    app = Path(app_dir)
    target_path = Path(target)
    if not app.is_dir():
        raise SystemExit(f"app bundle not found for dmg: {app}")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.unlink(missing_ok=True)
    hdiutil_bin = hdiutil or shutil.which("hdiutil")
    if not hdiutil_bin:
        raise SystemExit("hdiutil is required to create a macOS DMG")
    with tempfile.TemporaryDirectory(prefix="zapret-zen-dmg-") as temp:
        staging = Path(temp) / "staging"
        staging.mkdir()
        ditto_bin = ditto or shutil.which("ditto")
        copied_app = staging / app.name
        if ditto_bin:
            result = runner(
                [ditto_bin, str(app), str(copied_app)],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                raise SystemExit(
                    f"ditto app copy failed: {result.stderr or result.stdout}"
                )
        else:
            shutil.copytree(app, copied_app, symlinks=True)
        os.symlink("/Applications", staging / "Applications")
        install_src = app / "Contents" / "Resources" / "INSTALL.txt"
        if install_src.is_file():
            shutil.copy2(install_src, staging / "INSTALL.txt")
        result = runner(
            [
                hdiutil_bin,
                "create",
                "-volname",
                f"{branding.short_application_name(build_channel)} {version}",
                "-srcfolder",
                str(staging),
                "-ov",
                "-format",
                "UDZO",
                str(target_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise SystemExit(
                f"hdiutil create failed: {result.stderr or result.stdout}"
            )
    if not target_path.is_file():
        raise SystemExit(f"dmg was not created: {target_path}")
    return target_path


def package_artifacts(
    app_dir: str | Path,
    *,
    version: str,
    arch: str,
    out_dir: str | Path,
    formats: Sequence[str] = ("zip", "dmg"),
    build_channel: str = "stable",
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[Path]:
    app = Path(app_dir)
    target_arch = normalize_arch(arch)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    produced: list[Path] = []
    normalized_formats = [str(item).strip().lower() for item in formats if str(item).strip()]
    if "all" in normalized_formats:
        normalized_formats = ["zip", "dmg"]
    for fmt in normalized_formats:
        if fmt == "zip":
            produced.append(
                create_zip_archive(
                    app,
                    out / artifact_name(version, target_arch, "zip"),
                    runner=runner,
                )
            )
        elif fmt == "dmg":
            produced.append(
                create_dmg_archive(
                    app,
                    out / artifact_name(version, target_arch, "dmg"),
                    version=version,
                    build_channel=build_channel,
                    runner=runner,
                )
            )
        else:
            raise SystemExit(f"unsupported macOS package format: {fmt}")
    return produced


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    stage = sub.add_parser("stage", help="stage runtime resources and Info.plist into an .app")
    stage.add_argument("--app", required=True)
    stage.add_argument("--version", required=True)
    stage.add_argument("--arch", required=True)
    stage.add_argument("--sidecar", required=True)
    stage.add_argument("--native-module", required=True)
    stage.add_argument("--tg-ws-proxy-rs", required=True)
    stage.add_argument("--executable", default=EXECUTABLE_NAME)
    stage.add_argument("--min-macos-version", default=MIN_MACOS_VERSION)
    stage.add_argument("--channel", default="stable")
    stage.add_argument("--repo-root", default=str(ROOT))

    package = sub.add_parser("package", help="create ZIP/DMG distribution artifacts")
    package.add_argument("--app", required=True)
    package.add_argument("--version", required=True)
    package.add_argument("--arch", required=True)
    package.add_argument("--out", required=True)
    package.add_argument("--formats", default="zip,dmg")
    package.add_argument("--channel", default="stable")

    info = sub.add_parser("info", help="print release artifact names and metadata")
    info.add_argument("--version", required=True)
    info.add_argument("--arch", required=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    if args.command == "stage":
        result = stage_app(
            args.app,
            version=args.version,
            arch=args.arch,
            sidecar=args.sidecar,
            native_module=args.native_module,
            tg_ws_proxy_rs=args.tg_ws_proxy_rs,
            repo_root=args.repo_root,
            executable_name=args.executable,
            min_macos_version=args.min_macos_version,
            build_channel=args.channel,
        )
        import json

        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    if args.command == "package":
        formats = [item.strip() for item in args.formats.split(",") if item.strip()]
        produced = package_artifacts(
            args.app,
            version=args.version,
            arch=args.arch,
            out_dir=args.out,
            formats=formats,
            build_channel=args.channel,
        )
        for path in produced:
            print(path)
        return 0
    if args.command == "info":
        arch = normalize_arch(args.arch)
        print(artifact_name(args.version, arch, "zip"))
        print(artifact_name(args.version, arch, "dmg"))
        print(macos_build_version(args.version))
        print(TG_WS_PROXY_RS[arch]["asset"])
        return 0
    raise SystemExit(f"unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
