#!/usr/bin/env python3
"""Упаковка Linux-бандла Zapret-Zen в tar.gz, .deb, .rpm и AppImage.

Пример:

    python scripts/package_linux.py all \
        --bundle dist_linux/zapret-zen.dist \
        --version 3.0.1 --arch x86_64 --out release

Скрипт не требует Python-зависимостей проекта: только стандартную библиотеку,
``tar``, системные ``dpkg-deb``/``rpmbuild`` и ``mksquashfs``/``appimagetool``
для AppImage. ``appimagetool`` скачивается в ``.build/appimage-tools`` с
проверкой SHA-256, если его нет в ``PATH`` (переопределяется через
``APPIMAGETOOL``).
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import os
import platform
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from zapret_zen import branding  # noqa: E402

PACKAGING = ROOT / "packaging" / "linux"
HELPER_BINARY = ROOT / "core-rs" / "target" / "release" / "zapret-zen-privileged"
APP_NAME = "zapret-zen"
BUNDLE_EXECUTABLE = "zapret-zen"
HELPER_NAME = "zapret-zen-privileged"
_ACTIVE_CHANNEL = branding.CHANNEL_STABLE


def set_active_channel(value: object) -> str:
    """Select the release channel whose layout this packaging run produces."""
    global _ACTIVE_CHANNEL
    normalized = branding.normalize_channel(value)
    if normalized not in {
        branding.CHANNEL_STABLE,
        branding.CHANNEL_BETA,
        branding.CHANNEL_DEVELOPMENT,
    }:
        raise SystemExit(f"invalid Linux package channel: {value!r}")
    _ACTIVE_CHANNEL = normalized
    return normalized


def active_channel() -> str:
    return _ACTIVE_CHANNEL


def _identity_channel(channel: object | None = None) -> str:
    return branding.normalize_channel(channel or _ACTIVE_CHANNEL)


def package_name(channel: object | None = None) -> str:
    return branding.linux_package_name(_identity_channel(channel))


def install_dir_name(channel: object | None = None) -> str:
    return branding.linux_install_dir_name(_identity_channel(channel))


def desktop_id(channel: object | None = None) -> str:
    return branding.linux_desktop_id(_identity_channel(channel))


def application_name(channel: object | None = None) -> str:
    return branding.application_name(_identity_channel(channel))
ARCH_ALIASES = {
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "aarch64": "aarch64",
    "arm64": "aarch64",
}
SUPPORTED_ARCHES = ("x86_64", "aarch64")
# ELF e_machine values from the ELF specification.
ELF_MACHINES = {
    "x86_64": (62, "EM_X86_64"),
    "aarch64": (183, "EM_AARCH64"),
}
APPIMAGE_TOOL_VERSION = "1.9.1"
APPIMAGE_TOOL_CACHE = ROOT / ".build" / "appimage-tools"
# Statically linked type2-runtime (musl). Unlike the runtime bundled in
# appimagetool 1.9.1 it does not dlopen libfuse.so.2, so the AppImage mounts on
# Fedora Atomic/Bazzite and other immutable systems without installing
# fuse-libs or modifying /usr.
APPIMAGE_RUNTIME_VERSION = "20251108"
APPIMAGE_ARCH = {
    "x86_64": {
        "tool_url": (
            "https://github.com/AppImage/appimagetool/releases/download/"
            f"{APPIMAGE_TOOL_VERSION}/appimagetool-x86_64.AppImage"
        ),
        "tool_sha256": (
            "ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"
        ),
        "runtime_url": (
            "https://github.com/AppImage/type2-runtime/releases/download/"
            f"{APPIMAGE_RUNTIME_VERSION}/runtime-x86_64"
        ),
        "runtime_sha256": (
            "2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"
        ),
        # Oldest still-supported Ubuntu LTS baseline (22.04, glibc 2.35). The
        # AppImage catalog runs on that system and rejects artifacts that need
        # a newer glibc.
        "glibc_baseline": "2.35",
        "build_distro": "Ubuntu 22.04",
    },
    "aarch64": {
        "tool_url": (
            "https://github.com/AppImage/appimagetool/releases/download/"
            f"{APPIMAGE_TOOL_VERSION}/appimagetool-aarch64.AppImage"
        ),
        "tool_sha256": (
            "f0837e7448a0c1e4e650a93bb3e85802546e60654ef287576f46c71c126a9158"
        ),
        "runtime_url": (
            "https://github.com/AppImage/type2-runtime/releases/download/"
            f"{APPIMAGE_RUNTIME_VERSION}/runtime-aarch64"
        ),
        "runtime_sha256": (
            "00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444"
        ),
        # PySide6 6.12 publishes only manylinux_2_39 aarch64 wheels, so native
        # ARM64 builds use an Ubuntu 24.04 (glibc 2.39) baseline.
        "glibc_baseline": "2.39",
        "build_distro": "Ubuntu 24.04",
    },
}
# Kept for callers that read the x86_64 defaults directly.
APPIMAGE_TOOL_URL = APPIMAGE_ARCH["x86_64"]["tool_url"]
APPIMAGE_TOOL_SHA256 = APPIMAGE_ARCH["x86_64"]["tool_sha256"]
APPIMAGE_RUNTIME_URL = APPIMAGE_ARCH["x86_64"]["runtime_url"]
APPIMAGE_RUNTIME_SHA256 = APPIMAGE_ARCH["x86_64"]["runtime_sha256"]


def normalize_arch(arch: str) -> str:
    value = str(arch or "").strip().lower()
    return ARCH_ALIASES.get(value, value)


def _arch_config(arch: str) -> dict[str, str]:
    canonical = normalize_arch(arch)
    config = APPIMAGE_ARCH.get(canonical)
    if config is None:
        raise SystemExit(
            f"unsupported architecture: {arch} "
            f"(supported: {', '.join(SUPPORTED_ARCHES)})"
        )
    return config


def appimage_glibc_baseline(arch: str) -> str:
    override = os.environ.get("APPIMAGE_GLIBC_BASELINE", "").strip()
    if override:
        return override
    return _arch_config(arch)["glibc_baseline"]
# The AppImage helper is installed outside the FUSE mount because pkexec cannot
# execute files from the read-only AppImage mount. /opt is writable on Fedora
# Atomic (it points to /var/opt), unlike /usr/libexec on immutable systems.
APPIMAGE_HELPER_DIR = "/opt/zapret-zen-appimage/libexec"
APPIMAGE_HELPER_PATH = f"{APPIMAGE_HELPER_DIR}/zapret-zen-privileged"
APPIMAGE_POLICY_PATH = "/etc/polkit-1/actions/org.zapretzen.policy"
APPIMAGE_RULES_PATH = "/etc/polkit-1/rules.d/49-zapret-zen.rules"
MAINTAINER = os.environ.get(
    "MAINTAINER", "peshk0v <peshk0v@users.noreply.github.com>"
)
HOMEPAGE = "https://github.com/peshk0v/Zapret-Zen"
DESCRIPTION = (
    "Desktop manager for zapret2/nfqws2 DPI bypass strategies, "
    "Telegram WS proxy and runtime updates."
)

DEB_DEPENDS = ", ".join(
    [
        "python3",
        "procps",
        "libc6",
        "libstdc++6",
        "libgl1",
        "libegl1",
        "libxkbcommon0",
        "libxkbcommon-x11-0",
        "libfontconfig1",
        "libfreetype6",
        "libdbus-1-3",
        "libxcb-cursor0",
        "libxcb-icccm4",
        "libxcb-keysyms1",
        "libxcb-shape0",
        "libxcb-randr0",
        "libxcb-render-util0",
        "libxcb-xinerama0",
        "libxcb-xfixes0",
        "libsm6",
        "libice6",
        "libglib2.0-0",
        "nftables",
        "polkitd | policykit-1",
        "libluajit-5.1-2",
        "libnetfilter-queue1",
        "libnfnetlink0",
        "libmnl0",
        "libcap2",
        "zlib1g",
    ]
)

RPM_REQUIRES = " ".join(
    [
        "python3",
        "procps-ng",
        "glibc",
        "libstdc++",
        "mesa-libGL",
        "libxkbcommon",
        "libxkbcommon-x11",
        "fontconfig",
        "freetype",
        "dbus-libs",
        "nftables",
        "polkit",
        "luajit",
        "libnetfilter_queue",
        "libnfnetlink",
        "libmnl",
        "libcap",
        "zlib",
    ]
)


def artifact_name(version: str, arch: str, suffix: str) -> str:
    """Release asset name: version and architecture, so assets never collide."""
    if suffix == "appimage":
        return f"Zapret-Zen-{arch}.AppImage"
    return f"{APP_NAME}-v{version}-linux-{arch}.{suffix}"


def read_version() -> str:
    init = ROOT / "src" / "zapret_zen" / "__init__.py"
    try:
        match = re.search(r'__version__\s*=\s*"([^"]+)"', init.read_text(encoding="utf-8"))
        if match:
            return match.group(1)
    except OSError:
        pass
    return "0.0.0"


def normalize_deb_version(version: str) -> str:
    value = re.sub(r"[^0-9A-Za-z.+~]", ".", version).strip(".")
    return value or "0.0.0"


def normalize_rpm_version(version: str) -> str:
    value = re.sub(r"[^0-9A-Za-z.+~]", ".", version).strip(".")
    return value or "0.0.0"


def run(
    command: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and result.returncode != 0:
        raise SystemExit(
            f"command failed ({result.returncode}): {' '.join(command)}\n"
            f"{result.stdout}{result.stderr}"
        )
    return result


def _is_elf(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            return stream.read(4) == b"\x7fELF"
    except OSError:
        return False


def _elf_machine_bytes(header: bytes) -> int | None:
    """ELF e_machine value from a 20-byte ELF header, or None."""
    if len(header) < 20 or header[:4] != b"\x7fELF":
        return None
    byte_order = "little" if header[5] == 1 else "big"
    return int.from_bytes(header[18:20], byte_order)


def _elf_machine(path: Path) -> int | None:
    """ELF e_machine value from the file header, or None when unreadable."""
    try:
        with path.open("rb") as stream:
            header = stream.read(20)
    except OSError:
        return None
    return _elf_machine_bytes(header)


def host_arch() -> str:
    return normalize_arch(platform.machine())


def _require_native_host(arch: str, package_format: str) -> None:
    """Refuse to relabel packages built on a foreign-architecture host.

    The Linux release pipeline builds each architecture on its own runner;
    packaging an ARM64 bundle on an x86_64 host (or vice versa) would produce
    unverified or unusable artefacts, so fail loudly instead.
    """
    canonical = normalize_arch(arch)
    host = host_arch()
    if canonical in SUPPORTED_ARCHES and host in SUPPORTED_ARCHES and host != canonical:
        raise SystemExit(
            f"{package_format} for {canonical} must be built on a native "
            f"{canonical} host (current host: {platform.machine()}); "
            "cross-packaging is not supported"
        )


def _arch_mismatch(path: Path, arch: str, label: str = "") -> str | None:
    """Human-readable mismatch when ELF ``path`` is not built for ``arch``."""
    canonical = normalize_arch(arch)
    expected = ELF_MACHINES.get(canonical)
    if expected is None:
        return None
    machine = _elf_machine(path)
    if machine is None or machine == expected[0]:
        return None
    actual = next(
        (name for value, name in ELF_MACHINES.values() if value == machine),
        f"e_machine={machine}",
    )
    name = label or str(path)
    return f"{name} targets {actual}, expected {expected[1]} ({canonical}): {path}"


def _require_elf(
    path: Path,
    *,
    executable: bool = False,
    label: str = "",
    arch: str | None = None,
) -> None:
    name = label or str(path)
    if not path.is_file():
        raise SystemExit(f"missing {name}: {path}")
    if executable and not os.access(path, os.X_OK):
        raise SystemExit(f"{name} is not executable: {path}")
    if path.stat().st_size == 0 or not _is_elf(path):
        raise SystemExit(f"{name} is not a compiled ELF binary: {path}")
    if arch:
        mismatch = _arch_mismatch(path, arch, name)
        if mismatch:
            raise SystemExit(mismatch)


def _verify_elf_arch(root: Path, arch: str, label: str) -> None:
    """Reject bundles containing ELF files for a different CPU architecture."""
    canonical = normalize_arch(arch)
    if canonical not in ELF_MACHINES:
        raise SystemExit(
            f"unsupported architecture: {arch} "
            f"(supported: {', '.join(SUPPORTED_ARCHES)})"
        )
    offenders: list[str] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file() or not _is_elf(path):
            continue
        mismatch = _arch_mismatch(path, canonical, str(path.relative_to(root)))
        if mismatch:
            offenders.append(mismatch.split(": ", 1)[0])
    if offenders:
        raise SystemExit(
            f"{label} contains ELF files for the wrong architecture: "
            + "; ".join(offenders)
        )


def ensure_rust_core(bundle: Path, arch: str = "x86_64") -> None:
    """Fail fast unless the real compiled Rust core is inside the bundle.

    The UI cannot work without both the ``zapret-zen-core`` sidecar and the
    ``zapret_zen_core`` PyO3 extension, and nfqws2/nftables cannot be managed
    without the privileged Rust helper. Never package a bundle that only has
    the Nuitka interface.
    """
    _require_elf(
        bundle / "zapret-zen-core",
        executable=True,
        label="Rust core sidecar (zapret-zen-core)",
        arch=arch,
    )
    native_modules = [
        path
        for path in sorted(bundle.glob("zapret_zen_core*.so"))
        + sorted((bundle / "zapret_zen_core").glob("*.so"))
        if path.is_file()
    ]
    if not native_modules:
        raise SystemExit(
            f"bundle has no Rust PyO3 module (zapret_zen_core*.so): {bundle}"
        )
    for module in native_modules:
        _require_elf(module, label="Rust PyO3 module", arch=arch)
    _require_elf(
        bundle / "libexec" / f"{APP_NAME}-privileged",
        executable=True,
        label="Rust privileged helper (zapret-zen-privileged)",
        arch=arch,
    )
    nfqws2 = bundle / "runtime" / "zapret2-linux" / "bin" / "nfqws2"
    _require_elf(nfqws2, executable=True, label="nfqws2 engine", arch=arch)


def ensure_bundle(bundle: Path, arch: str = "x86_64") -> None:
    if not bundle.is_dir():
        raise SystemExit(f"bundle directory not found: {bundle}")
    arch = normalize_arch(arch)
    executable = bundle / APP_NAME
    if not executable.is_file():
        raise SystemExit(f"bundle has no {APP_NAME} executable: {bundle}")
    if not _is_elf(executable):
        raise SystemExit(f"{APP_NAME} is not a compiled ELF executable: {executable}")
    executable.chmod(0o755)
    mismatch = _arch_mismatch(executable, arch, APP_NAME)
    if mismatch:
        raise SystemExit(mismatch)
    ensure_rust_core(bundle, arch)
    _require_elf(
        bundle / "runtime" / "tg-ws-proxy-rs",
        executable=True,
        label="tg-ws-proxy-rs",
        arch=arch,
    )
    _verify_elf_arch(bundle, arch, "Linux bundle")
    for required in (
        bundle / "runtime" / "zapret2-linux" / "lib" / "libnetfilter_queue.so.1",
        bundle / "runtime" / "zapret2-linux" / "bin" / "stun.bin",
        bundle / "runtime" / "dns_manager.py",
        bundle / "runtime" / "tg-ws-proxy" / ".github" / "cfproxy-domains.txt",
        bundle / "runtime" / "tg-ws-proxy" / "proxy" / "__init__.py",
        bundle / "zapret_zen" / "translations" / "ru.json",
        bundle / "themes" / "dark.json",
        bundle / "ui_assets" / "icons" / "app.png",
        bundle / "strategies" / "zapret2-linux" / "general.bat",
        bundle / "strategies" / "netzapret-linux",
        bundle / "sample_data" / "default_mods",
    ):
        if not required.exists():
            raise SystemExit(f"bundle is missing required runtime resource: {required}")
    _verify_x86_isa_baseline(bundle, "Linux bundle", arch)


def copy_tree(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, symlinks=True, dirs_exist_ok=True)


def _copy_license_texts(target: Path) -> None:
    """Canonical licence texts travel with every artefact."""
    licenses = ROOT / "third-party-licenses"
    if not licenses.is_dir():
        return
    destination = target / "third-party-licenses"
    if destination.exists():
        shutil.rmtree(destination, ignore_errors=True)
    shutil.copytree(licenses, destination)


def stage_payload(
    bundle: Path,
    stage: Path,
    version: str,
    package_format: str = "",
    arch: str = "x86_64",
) -> Path:
    """Собрать FHS-раскладку пакета в ``stage`` и вернуть корень."""
    ensure_bundle(bundle, arch)
    pkg_name = package_name()
    install_dir = install_dir_name()
    launcher = desktop_id()
    appdir = stage / "usr" / "lib" / install_dir
    copy_tree(bundle, appdir)

    # Nuitka standalone: бинарник и lib/ лежат вместе. Запускаем его напрямую,
    # чтобы sys.executable указывал на каталог с runtime/ и lib/.
    wrapper = stage / "usr" / "bin" / launcher
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    env_lines = ""
    if package_format in {"deb", "rpm"}:
        env_lines = (
            f"export ZAPRET_ZEN_PACKAGE_FORMAT={package_format}\n"
        )
    wrapper.write_text(
        "#!/bin/sh\n"
        f"{env_lines}"
        f'exec /usr/lib/{install_dir}/{BUNDLE_EXECUTABLE} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)

    if package_format in {"deb", "rpm"}:
        marker_dir = stage / "usr" / "share" / pkg_name
        marker_dir.mkdir(parents=True, exist_ok=True)
        (marker_dir / f".{package_format}-install").write_text(
            f"format={package_format}\nversion={version}\n",
            encoding="utf-8",
        )

    desktop = stage / "usr" / "share" / "applications" / f"{launcher}.desktop"
    desktop.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PACKAGING / f"{launcher}.desktop", desktop)

    hicolor_source = bundle / "ui_assets" / "icons" / "hicolor"
    if not hicolor_source.is_dir():
        hicolor_source = ROOT / "ui_assets" / "icons" / "hicolor"
    hicolor_target = stage / "usr" / "share" / "icons" / "hicolor"
    if hicolor_source.is_dir():
        copy_tree(hicolor_source, hicolor_target)
    else:
        icon_source = bundle / "ui_assets" / "icons" / "app.png"
        if not icon_source.is_file():
            icon_source = ROOT / "ui_assets" / "icons" / "app.png"
        icon = hicolor_target / "256x256" / "apps" / f"{APP_NAME}.png"
        icon.parent.mkdir(parents=True, exist_ok=True)
        if icon_source.is_file():
            shutil.copy2(icon_source, icon)

    helper = stage / "usr" / "libexec" / APP_NAME / HELPER_NAME
    helper.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(_helper_binary(bundle), helper)
    helper.chmod(0o755)

    policy = stage / "usr" / "share" / "polkit-1" / "actions" / "org.zapretzen.policy"
    policy.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PACKAGING / "org.zapretzen.policy", policy)

    # Admin-group users start the helper without a repeated password prompt;
    # other users still authenticate through the policy above.
    rules = stage / "usr" / "share" / "polkit-1" / "rules.d" / "49-zapret-zen.rules"
    rules.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PACKAGING / "49-zapret-zen.rules", rules)

    cache = stage / "var" / "cache" / "zapret-zen"
    cache.mkdir(parents=True, exist_ok=True)
    cache.chmod(0o755)

    license_dir = stage / "usr" / "share" / "licenses" / pkg_name
    license_dir.mkdir(parents=True, exist_ok=True)
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        source = ROOT / name
        if source.is_file():
            shutil.copy2(source, license_dir / name)
    _copy_license_texts(license_dir)

    doc_dir = stage / "usr" / "share" / "doc" / pkg_name
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "README").write_text(
        f"{application_name()} {version}\n\n"
        f"{DESCRIPTION}\n\n"
        f"Run `{launcher}` from the application menu or terminal. The first start\n"
        "asks for polkit authentication to configure nftables and launch nfqws2.\n",
        encoding="utf-8",
    )
    return stage


def _helper_binary(bundle: Path) -> Path:
    """The Rust privileged helper, built by ``build_linux_bundle.sh``."""
    packaged = bundle / "libexec" / HELPER_NAME
    if packaged.is_file():
        return packaged
    if HELPER_BINARY.is_file():
        return HELPER_BINARY
    raise SystemExit(
        "zapret-zen-privileged is missing: run "
        "`cargo build --release -p zen-privileged --manifest-path core-rs/Cargo.toml` "
        "or build the bundle first"
    )


def _verify_listing_contains(
    label: str,
    listing: str,
    required_suffixes: tuple[str, ...],
) -> None:
    lines = [line.rstrip() for line in listing.splitlines() if line.strip()]
    missing = [
        suffix
        for suffix in required_suffixes
        if not any(line.endswith(suffix) for line in lines)
    ]
    if not any(re.search(r"zapret_zen_core[^/]*\.so$", line) for line in lines):
        missing.append("zapret_zen_core*.so")
    if missing:
        raise SystemExit(
            f"{label} is missing required Rust/runtime payload: {', '.join(missing)}"
        )


def _stage_files(stage: Path, ignore: tuple[str, ...] = ()) -> dict[str, Path]:
    """Files and symlinks in a staging tree keyed by POSIX relative path."""
    files: dict[str, Path] = {}
    for path in sorted(stage.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        relative = path.relative_to(stage).as_posix()
        if any(relative == prefix or relative.startswith(prefix.rstrip("/") + "/") for prefix in ignore):
            continue
        files[relative] = path
    return files


def _verify_stage_matches_tree(
    label: str,
    stage: Path,
    tree: Path,
    ignore: tuple[str, ...] = (),
) -> None:
    """Fail when a built package drops, adds or alters staged files."""
    expected = _stage_files(stage, ignore)
    actual: dict[str, Path] = {}
    if tree.is_dir():
        for path in sorted(tree.rglob("*")):
            if path.is_dir() and not path.is_symlink():
                continue
            actual[path.relative_to(tree).as_posix()] = path
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    if missing or extra:
        details: list[str] = []
        if missing:
            details.append("missing " + ", ".join(missing[:10]))
        if extra:
            details.append("unexpected " + ", ".join(extra[:10]))
        raise SystemExit(
            f"{label} payload does not match staged files: {'; '.join(details)}"
        )
    for relative, source in expected.items():
        packaged = actual[relative]
        if source.is_symlink():
            if not packaged.is_symlink() or os.readlink(source) != os.readlink(packaged):
                raise SystemExit(f"{label} symlink mismatch for {relative}")
            continue
        if packaged.is_symlink() or not packaged.is_file():
            raise SystemExit(f"{label} file type mismatch for {relative}")
        source_mode = source.stat().st_mode & 0o777
        packaged_mode = packaged.stat().st_mode & 0o777
        if source_mode != packaged_mode:
            raise SystemExit(
                f"{label} permissions mismatch for {relative}: "
                f"{packaged_mode:04o} != {source_mode:04o}"
            )
        if _sha256_file(source) != _sha256_file(packaged):
            raise SystemExit(f"{label} content mismatch for {relative}")


def _verify_payload_elf_arch(
    label: str,
    files: dict[str, tuple[int, bytes]],
    arch: str,
) -> None:
    canonical = normalize_arch(arch)
    expected = ELF_MACHINES.get(canonical)
    if expected is None:
        return
    offenders: list[str] = []
    for name, (_mode, content) in sorted(files.items()):
        machine = _elf_machine_bytes(content[:20])
        if machine is None or machine == expected[0]:
            continue
        actual = next(
            (label_name for value, label_name in ELF_MACHINES.values() if value == machine),
            f"e_machine={machine}",
        )
        offenders.append(f"{name} ({actual})")
    if offenders:
        raise SystemExit(
            f"{label} contains ELF files for the wrong architecture: "
            + "; ".join(offenders)
        )


_RPM_HEADER_MAGIC = b"\x8e\xad\xe8\x01\x00\x00\x00\x00"
_RPM_TAG_ARCH = 1022
_RPM_TAG_POSTIN = 1024
_RPM_TAG_PREUN = 1025
_RPM_TAG_PAYLOADFORMAT = 1124
_RPM_TAG_PAYLOADCOMPRESSOR = 1125


def _parse_rpm_header(data: bytes, offset: int) -> tuple[int, dict[int, bytes]]:
    if data[offset:offset + 8] != _RPM_HEADER_MAGIC:
        raise SystemExit(f"invalid RPM header at offset {offset}")
    index_count, store_size = struct.unpack(">II", data[offset + 8:offset + 16])
    index_start = offset + 16
    store_start = index_start + index_count * 16
    end = store_start + store_size
    if end > len(data):
        raise SystemExit("truncated RPM header")
    tags: dict[int, bytes] = {}
    for index in range(index_count):
        entry = data[index_start + index * 16:index_start + (index + 1) * 16]
        tag, tag_type, value_offset, count = struct.unpack(">IIII", entry)
        if tag_type in (6, 8, 9):
            start = store_start + value_offset
            stop = data.find(b"\x00", start, end)
            tags[tag] = data[start:end if stop < 0 else stop]
        elif tag_type == 7:
            start = store_start + value_offset
            tags[tag] = data[start:start + count]
    return end, tags


def _read_rpm_payload(
    target: Path,
) -> tuple[dict[int, bytes], dict[str, tuple[int, bytes]]]:
    """Parse the RPM v3 lead, headers and cpio+gzip payload directly.

    Validating the payload in-process catches packages whose file list looks
    correct in query metadata while the actual archive payload omitted files
    or was built for another architecture.
    """
    data = target.read_bytes()
    if len(data) < 96 or data[:4] != b"\xed\xab\xee\xdb" or data[4] != 3:
        raise SystemExit(
            f"RPM {target.name} does not use the legacy lead format (expected v3.0)"
        )
    signature_end, _ = _parse_rpm_header(data, 96)
    main_start = (signature_end + 7) & ~7
    main_end, tags = _parse_rpm_header(data, main_start)
    try:
        payload = gzip.decompress(data[main_end:])
    except (OSError, EOFError) as error:
        raise SystemExit(
            f"RPM {target.name} payload cannot be decompressed as gzip: {error}"
        ) from error
    entries: dict[str, tuple[int, bytes]] = {}
    position = 0
    trailer_found = False
    while position + 110 <= len(payload):
        if payload[position:position + 6] not in (b"070701", b"070702"):
            raise SystemExit(
                f"RPM {target.name} payload is not a newc cpio archive"
            )
        fields = [
            int(payload[position + 6 + index * 8:position + 6 + (index + 1) * 8], 16)
            for index in range(13)
        ]
        mode, file_size, name_size = fields[1], fields[6], fields[11]
        name_start = position + 110
        name_bytes = payload[name_start:name_start + name_size]
        if not name_bytes.endswith(b"\x00"):
            raise SystemExit(f"RPM {target.name} cpio entry has an invalid name")
        name = name_bytes[:-1].decode("utf-8", "surrogateescape")
        data_start = (name_start + name_size + 3) & ~3
        data_end = data_start + file_size
        if data_end > len(payload):
            raise SystemExit(f"RPM {target.name} cpio entry is truncated: {name}")
        content = payload[data_start:data_end]
        position = (data_end + 3) & ~3
        if name == "TRAILER!!!":
            trailer_found = True
            break
        if name.startswith("./"):
            name = name[2:]
        name = name.lstrip("/")
        entries[name] = (mode, content)
    if not trailer_found:
        raise SystemExit(f"RPM {target.name} cpio payload has no trailer")
    return tags, entries


def _verify_rpm_stage_payload(
    label: str,
    stage: Path,
    payload_files: dict[str, tuple[int, bytes]],
) -> None:
    expected = _stage_files(stage)
    missing = sorted(set(expected) - set(payload_files))
    extra = sorted(set(payload_files) - set(expected))
    if missing or extra:
        details: list[str] = []
        if missing:
            details.append("missing " + ", ".join(missing[:10]))
        if extra:
            details.append("unexpected " + ", ".join(extra[:10]))
        raise SystemExit(
            f"{label} payload does not match staged files: {'; '.join(details)}"
        )
    for relative, source in expected.items():
        mode, content = payload_files[relative]
        if source.is_symlink():
            if stat.S_IFMT(mode) != stat.S_IFLNK:
                raise SystemExit(f"{label} is missing symlink payload: {relative}")
            if content != os.fsencode(os.readlink(source)):
                raise SystemExit(f"{label} symlink mismatch for {relative}")
            continue
        if stat.S_IFMT(mode) != stat.S_IFREG:
            raise SystemExit(f"{label} has wrong file type for {relative}")
        source_mode = source.stat().st_mode & 0o777
        if (mode & 0o777) != source_mode:
            raise SystemExit(
                f"{label} permissions mismatch for {relative}: "
                f"{mode & 0o777:04o} != {source_mode:04o}"
            )
        if _sha256_file(source) != hashlib.sha256(content).hexdigest():
            raise SystemExit(f"{label} content mismatch for {relative}")


def _verify_rpm_package(
    target: Path,
    arch: str = "x86_64",
    stage: Path | None = None,
) -> None:
    canonical = normalize_arch(arch)
    label = f"RPM package {target.name}"
    install_dir = install_dir_name()
    listing = run(["rpm", "-qpl", str(target)]).stdout
    _verify_listing_contains(
        label,
        listing,
        (
            f"/usr/lib/{install_dir}/zapret-zen-core",
            f"/usr/libexec/{APP_NAME}/{HELPER_NAME}",
            f"/usr/lib/{install_dir}/runtime/zapret2-linux/bin/nfqws2",
        ),
    )
    metadata = run(
        [
            "rpm",
            "-qp",
            "--qf",
            "%{PAYLOADFORMAT}\n%{PAYLOADCOMPRESSOR}\n%{SIZE}\n%{ARCHIVESIZE}\n%{ARCH}\n",
            str(target),
        ]
    ).stdout.splitlines()
    if len(metadata) < 5:
        raise SystemExit(f"cannot read RPM metadata from {target}")
    payload_format, compressor, size, archive_size, package_arch = metadata[:5]
    if payload_format != "cpio" or compressor != "gzip":
        raise SystemExit(
            f"RPM payload is not legacy cpio+gzip: "
            f"format={payload_format!r} compressor={compressor!r}"
        )
    if size in {"", "(none)"} or archive_size in {"", "(none)"}:
        raise SystemExit(
            "RPM metadata has no SIZE/ARCHIVESIZE tags; "
            "rpm-ostree/libarchive may reject the package"
        )
    expected_rpm_arch = {"x86_64": "x86_64", "aarch64": "aarch64"}.get(canonical, canonical)
    if package_arch != expected_rpm_arch:
        raise SystemExit(
            f"{label} is built for {package_arch!r}, expected {expected_rpm_arch!r}"
        )
    scripts = run(["rpm", "-qp", "--scripts", str(target)]).stdout
    if "update-desktop-database" not in scripts or "nft delete table inet zapret_zen" not in scripts:
        raise SystemExit(f"{label} is missing desktop or engine maintainer scripts")
    tags, entries = _read_rpm_payload(target)
    if tags.get(_RPM_TAG_ARCH, b"").decode("ascii", "replace") != expected_rpm_arch:
        raise SystemExit(
            f"{label} header architecture {tags.get(_RPM_TAG_ARCH, b'')!r} "
            f"does not match {expected_rpm_arch!r}"
        )
    if tags.get(_RPM_TAG_PAYLOADFORMAT, b"") != b"cpio" or tags.get(
        _RPM_TAG_PAYLOADCOMPRESSOR, b""
    ) != b"gzip":
        raise SystemExit(f"{label} header payload format is not legacy cpio+gzip")
    if not tags.get(_RPM_TAG_POSTIN, b"").strip() or not tags.get(_RPM_TAG_PREUN, b"").strip():
        raise SystemExit(f"{label} is missing %post or %preun script in its header")
    payload_files = {
        name: entry
        for name, entry in entries.items()
        if not stat.S_ISDIR(entry[0])
    }
    required_payload = (
        f"usr/lib/{install_dir}/zapret-zen-core",
        f"usr/libexec/{APP_NAME}/{HELPER_NAME}",
        f"usr/lib/{install_dir}/runtime/zapret2-linux/bin/nfqws2",
        f"usr/lib/{install_dir}/runtime/tg-ws-proxy-rs",
    )
    missing_payload = [name for name in required_payload if name not in payload_files]
    if missing_payload:
        raise SystemExit(
            f"{label} payload is missing required Rust/runtime files: "
            + ", ".join(missing_payload)
        )
    if not any(
        re.search(r"(^|/)zapret_zen_core[^/]*\.so$", name)
        for name in payload_files
    ):
        raise SystemExit(f"{label} payload has no zapret_zen_core*.so module")
    for name in required_payload[:-1]:
        if not (payload_files[name][0] & 0o111):
            raise SystemExit(f"{label} payload lost the executable bit: {name}")
    _verify_payload_elf_arch(label, payload_files, canonical)
    if stage is not None:
        _verify_rpm_stage_payload(label, stage, payload_files)


def _verify_deb_package(
    target: Path,
    arch: str = "x86_64",
    stage: Path | None = None,
) -> None:
    canonical = normalize_arch(arch)
    label = f"DEB package {target.name}"
    install_dir = install_dir_name()
    listing = run(["dpkg-deb", "--contents", str(target)]).stdout
    _verify_listing_contains(
        label,
        listing,
        (
            f"/usr/lib/{install_dir}/zapret-zen-core",
            f"/usr/libexec/{APP_NAME}/{HELPER_NAME}",
            f"/usr/lib/{install_dir}/runtime/zapret2-linux/bin/nfqws2",
        ),
    )
    expected_deb_arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(canonical, canonical)
    package_arch = run(
        ["dpkg-deb", "-f", str(target), "Architecture"]
    ).stdout.strip()
    if package_arch != expected_deb_arch:
        raise SystemExit(
            f"{label} declares Architecture {package_arch!r}, "
            f"expected {expected_deb_arch!r}"
        )
    with tempfile.TemporaryDirectory(prefix="zapret-zen-deb-verify-") as temp:
        root = Path(temp)
        extracted = root / "root"
        extracted.mkdir()
        run(["dpkg-deb", "-x", str(target), str(extracted)])
        control = root / "control"
        run(["dpkg-deb", "-e", str(target), str(control)])
        for script, marker in (
            ("postinst", "update-desktop-database"),
            ("prerm", "nft delete table inet zapret_zen"),
            ("postrm", "update-desktop-database"),
        ):
            script_path = control / script
            if not script_path.is_file():
                raise SystemExit(f"{label} is missing maintainer script {script}")
            if marker not in script_path.read_text(encoding="utf-8"):
                raise SystemExit(f"{label} maintainer script {script} is incomplete")
        for relative in (
            f"usr/lib/{install_dir}/zapret-zen-core",
            f"usr/libexec/{APP_NAME}/{HELPER_NAME}",
            f"usr/lib/{install_dir}/runtime/zapret2-linux/bin/nfqws2",
            f"usr/lib/{install_dir}/runtime/tg-ws-proxy-rs",
        ):
            path = extracted / relative
            if not path.is_file() or not os.access(path, os.X_OK):
                raise SystemExit(
                    f"{label} is missing executable package payload: /{relative}"
                )
        _verify_elf_arch(extracted, canonical, label)
        if stage is not None:
            _verify_stage_matches_tree(label, stage, extracted, ignore=("DEBIAN",))


def build_tar(bundle: Path, version: str, arch: str, out: Path) -> Path:
    arch = normalize_arch(arch)
    _require_native_host(arch, "tar.gz")
    ensure_bundle(bundle, arch)
    out.mkdir(parents=True, exist_ok=True)
    folder = f"{APP_NAME}-{version}-linux-{arch}"
    with tempfile.TemporaryDirectory(prefix="zapret-zen-tar-") as temp:
        release_root = Path(temp) / folder
        copy_tree(bundle, release_root)
        # Портативный архив несёт helper рядом с приложением.
        helper_dir = release_root / "libexec"
        helper_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_helper_binary(bundle), helper_dir / HELPER_NAME)
        (helper_dir / HELPER_NAME).chmod(0o755)
        launcher = desktop_id()
        shutil.copy2(PACKAGING / f"{launcher}.desktop", release_root / f"{launcher}.desktop")
        shutil.copy2(PACKAGING / "org.zapretzen.policy", release_root / "org.zapretzen.policy")
        shutil.copy2(PACKAGING / "49-zapret-zen.rules", release_root / "49-zapret-zen.rules")
        # Архив — единственный источник для AUR (-bin) и для ручной установки,
        # поэтому документы лицензии должны ехать внутри.
        for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            source = ROOT / name
            if source.is_file():
                shutil.copy2(source, release_root / name)
        _copy_license_texts(release_root)
        target = out / artifact_name(version, arch, "tar.gz")
        run(["tar", "-czf", str(target), "-C", temp, folder])
    listing = run(["tar", "-tzf", str(target)]).stdout
    _verify_listing_contains(
        f"tar.gz archive {target.name}",
        listing,
        (
            "/zapret-zen-core",
            "/libexec/zapret-zen-privileged",
            "/runtime/zapret2-linux/bin/nfqws2",
        ),
    )
    return target


def build_deb(bundle: Path, version: str, arch: str, out: Path) -> Path:
    arch = normalize_arch(arch)
    _require_native_host(arch, "deb")
    if shutil.which("dpkg-deb") is None:
        raise SystemExit("dpkg-deb is not installed; skipping .deb (install dpkg)")
    out.mkdir(parents=True, exist_ok=True)
    deb_arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(arch, arch)
    with tempfile.TemporaryDirectory(prefix="zapret-zen-deb-") as temp:
        stage = Path(temp) / "stage"
        stage_payload(bundle, stage, version, package_format="deb", arch=arch)
        debian = stage / "DEBIAN"
        debian.mkdir(parents=True, exist_ok=True)
        installed_size = sum(
            item.stat().st_size for item in stage.rglob("*") if item.is_file()
        ) // 1024
        pkg_name = package_name()
        other_package = (
            branding.STABLE_PACKAGE_NAME
            if pkg_name == branding.BETA_PACKAGE_NAME
            else branding.BETA_PACKAGE_NAME
        )
        (debian / "control").write_text(
            "\n".join(
                [
                    f"Package: {pkg_name}",
                    f"Version: {normalize_deb_version(version)}",
                    "Section: net",
                    "Priority: optional",
                    f"Architecture: {deb_arch}",
                    f"Depends: {DEB_DEPENDS}",
                    f"Conflicts: {other_package}",
                    f"Maintainer: {MAINTAINER}",
                    f"Homepage: {HOMEPAGE}",
                    f"Installed-Size: {installed_size}",
                    f"Description: {DESCRIPTION}",
                    f" {application_name()} provides a PySide6 desktop UI for zapret2/nfqws2,",
                    " Telegram WS proxy and runtime updates. Privileged operations",
                    " (nftables and nfqws2) are performed through a polkit helper.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        (debian / "postinst").write_text(
            "#!/bin/sh\n"
            "set -e\n"
            "install -d -m 0755 /var/cache/zapret-zen\n"
            "if command -v update-desktop-database >/dev/null 2>&1; then\n"
            "  update-desktop-database -q /usr/share/applications || true\n"
            "fi\n"
            "if command -v gtk-update-icon-cache >/dev/null 2>&1; then\n"
            "  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true\n"
            "fi\n"
            "exit 0\n",
            encoding="utf-8",
        )
        (debian / "prerm").write_text(
            "#!/bin/sh\n"
            "set -e\n"
            "if command -v nft >/dev/null 2>&1; then\n"
            "  nft delete table inet zapret_zen 2>/dev/null || true\n"
            "fi\n"
            "exit 0\n",
            encoding="utf-8",
        )
        (debian / "postrm").write_text(
            "#!/bin/sh\n"
            "set -e\n"
            "if command -v update-desktop-database >/dev/null 2>&1; then\n"
            "  update-desktop-database -q /usr/share/applications || true\n"
            "fi\n"
            "exit 0\n",
            encoding="utf-8",
        )
        for script in ("postinst", "prerm", "postrm"):
            (debian / script).chmod(0o755)
        target = out / artifact_name(version, arch, "deb")
        run(["dpkg-deb", "--build", "--root-owner-group", str(stage), str(target)])
        _verify_deb_package(target, arch, stage)
    return target


def _rpm_quote(path: str) -> str:
    # rpmbuild 4.17 (Ubuntu 22.04) does not treat a backslash-space as one
    # path in %files, while newer rpmbuild does. Double quotes are understood
    # by both; escape quotes/backslashes and macros inside them.
    if any(character.isspace() for character in path) or '"' in path:
        escaped = (
            path.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("%", "%%")
        )
        return f'"{escaped}"'
    return path.replace("\\", "\\\\").replace("%", "%%")


def _rpm_owned_dirs() -> tuple[str, ...]:
    pkg_name = package_name()
    return (
        f"/usr/lib/{install_dir_name()}",
        f"/usr/share/{pkg_name}",
        "/usr/libexec/zapret-zen",
        f"/usr/share/doc/{pkg_name}",
        f"/usr/share/licenses/{pkg_name}",
        "/var/cache/zapret-zen",
    )


def _rpm_files(stage: Path) -> list[str]:
    owned_dirs = _rpm_owned_dirs()
    lines: list[str] = []
    for path in sorted(stage.rglob("*")):
        relative = "/" + str(path.relative_to(stage))
        if path.is_dir():
            # Стандартные /usr, /usr/bin, /usr/share принадлежат filesystem;
            # перечисляем только каталоги, которые реально создаёт пакет.
            if relative == "/var/cache/zapret-zen" or relative.startswith(owned_dirs):
                lines.append(f"%dir {_rpm_quote(relative)}")
        else:
            mode = oct(path.stat().st_mode & 0o777)[2:].zfill(4)
            lines.append(f"%attr({mode},root,root) {_rpm_quote(relative)}")
    return lines


def build_rpm(bundle: Path, version: str, arch: str, out: Path) -> Path:
    arch = normalize_arch(arch)
    _require_native_host(arch, "rpm")
    if shutil.which("rpmbuild") is None:
        raise SystemExit("rpmbuild is not installed; skipping .rpm (install rpm/rpm-build)")
    out.mkdir(parents=True, exist_ok=True)
    rpm_arch = {"x86_64": "x86_64", "aarch64": "aarch64"}.get(arch, arch)
    with tempfile.TemporaryDirectory(prefix="zapret-zen-rpm-") as temp:
        temp_root = Path(temp)
        stage = temp_root / "stage"
        stage_payload(bundle, stage, version, package_format="rpm", arch=arch)
        topdir = temp_root / "rpmbuild"
        for name in ("BUILD", "BUILDROOT", "RPMS", "SOURCES", "SPECS", "SRPMS"):
            (topdir / name).mkdir(parents=True, exist_ok=True)
        pkg_name = package_name()
        other_package = (
            branding.STABLE_PACKAGE_NAME
            if pkg_name == branding.BETA_PACKAGE_NAME
            else branding.BETA_PACKAGE_NAME
        )
        spec = topdir / "SPECS" / f"{pkg_name}.spec"
        files = "\n".join(_rpm_files(stage))
        spec.write_text(
            "\n".join(
                [
                    f"%global _topdir {topdir}",
                    f"%global __os_install_post %{{nil}}",
                    f"Name: {pkg_name}",
                    f"Version: {normalize_rpm_version(version)}",
                    "Release: 1",
                    "Summary: Desktop manager for zapret2/nfqws2 DPI bypass",
                    f"License: MIT",
                    f"URL: {HOMEPAGE}",
                    f"BuildArch: {rpm_arch}",
                    f"Requires: {RPM_REQUIRES}",
                    f"Conflicts: {other_package}",
                    "",
                    "%description",
                    DESCRIPTION,
                    "",
                    "%prep",
                    "",
                    "%build",
                    "",
                    "%install",
                    "rm -rf %{buildroot}",
                    "mkdir -p %{buildroot}",
                    f"cp -a {stage}/. %{{buildroot}}/",
                    "",
                    "%post",
                    "install -d -m 0755 /var/cache/zapret-zen",
                    "if command -v update-desktop-database >/dev/null 2>&1; then",
                    "  update-desktop-database -q /usr/share/applications || true",
                    "fi",
                    "if command -v gtk-update-icon-cache >/dev/null 2>&1; then",
                    "  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true",
                    "fi",
                    "",
                    "%preun",
                    "if command -v nft >/dev/null 2>&1; then",
                    "  nft delete table inet zapret_zen 2>/dev/null || true",
                    "fi",
                    "",
                    "%files",
                    files,
                    "",
                ]
            ),
            encoding="utf-8",
        )
        # RPM 6 (Ubuntu 26.04 runners) defaults to the new v6 format with a
        # zstd payload. rpm-ostree on Fedora Atomic (Bazzite) reads packages
        # through libarchive, which only understands the legacy v4 layout.
        # Pin the format explicitly so the result does not depend on the
        # rpmbuild version installed on the build host.
        run(
            [
                "rpmbuild",
                "-bb",
                "--define",
                f"_topdir {topdir}",
                "--define",
                "_build_id_links none",
                "--define",
                "_rpmformat 4",
                "--define",
                "_binary_payload w9.gzdio",
                str(spec),
            ]
        )
        produced = list((topdir / "RPMS" / rpm_arch).glob("*.rpm"))
        if not produced:
            raise SystemExit("rpmbuild produced no package")
        target = out / artifact_name(version, arch, "rpm")
        shutil.copy2(produced[0], target)
        _verify_rpm_package(target, arch, stage)
    return target


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _is_appimage_binary(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            head = stream.read(16)
    except OSError:
        return False
    return len(head) >= 11 and head[:4] == b"\x7fELF" and head[8:10] == b"AI"


def _appimage_exec_command(target: Path) -> list[str]:
    """Command prefix for executing an AppImage in verification steps.

    Native hosts execute the AppImage directly. ``APPIMAGE_RUNNER`` allows an
    emulated verification environment (for example qemu-aarch64-static in a
    container whose binfmt_misc does not match the AppImage EI_PAD bytes) to
    run the same AppImage runtime without changing the build artefacts.
    """
    runner = os.environ.get("APPIMAGE_RUNNER", "").strip()
    if runner:
        return [runner, str(target)]
    return [str(target)]


def _appimage_tool(arch: str) -> Path:
    config = _arch_config(arch)
    canonical = normalize_arch(arch)
    override = os.environ.get("APPIMAGETOOL", "").strip()
    if override:
        candidate = Path(override).expanduser()
        if not candidate.is_file():
            raise SystemExit(f"APPIMAGETOOL does not exist: {candidate}")
        return candidate
    found = shutil.which("appimagetool")
    if found:
        return Path(found)
    name = f"appimagetool-{APPIMAGE_TOOL_VERSION}-{canonical}.AppImage"
    cache = APPIMAGE_TOOL_CACHE / name
    expected_sha = config["tool_sha256"]
    url = config["tool_url"]
    if cache.is_file():
        if _sha256_file(cache) == expected_sha:
            cache.chmod(0o755)
            return cache
        cache.unlink()
    APPIMAGE_TOOL_CACHE.mkdir(parents=True, exist_ok=True)
    part = cache.with_suffix(cache.suffix + ".part")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Zapret-Zen-packager"},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response, part.open("wb") as stream:
            shutil.copyfileobj(response, stream)
    except Exception as error:  # noqa: BLE001 - report the exact download failure
        part.unlink(missing_ok=True)
        raise SystemExit(
            f"cannot download appimagetool {APPIMAGE_TOOL_VERSION} from "
            f"{url}: {error}"
        ) from error
    digest = _sha256_file(part)
    if digest != expected_sha:
        part.unlink(missing_ok=True)
        raise SystemExit(
            f"appimagetool checksum mismatch: expected {expected_sha}, got {digest}"
        )
    part.replace(cache)
    cache.chmod(0o755)
    return cache


def _appimage_runtime(arch: str) -> Path:
    config = _arch_config(arch)
    canonical = normalize_arch(arch)
    override = os.environ.get("APPIMAGE_RUNTIME", "").strip()
    if override:
        candidate = Path(override).expanduser()
        if not candidate.is_file():
            raise SystemExit(f"APPIMAGE_RUNTIME does not exist: {candidate}")
        return candidate
    name = f"runtime-{canonical}-{APPIMAGE_RUNTIME_VERSION}"
    cache = APPIMAGE_TOOL_CACHE / name
    expected_sha = config["runtime_sha256"]
    url = config["runtime_url"]
    if cache.is_file():
        if _sha256_file(cache) == expected_sha:
            cache.chmod(0o755)
            return cache
        cache.unlink()
    APPIMAGE_TOOL_CACHE.mkdir(parents=True, exist_ok=True)
    part = cache.with_suffix(cache.suffix + ".part")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Zapret-Zen-packager"},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response, part.open("wb") as stream:
            shutil.copyfileobj(response, stream)
    except Exception as error:  # noqa: BLE001
        part.unlink(missing_ok=True)
        raise SystemExit(
            f"cannot download type2-runtime {APPIMAGE_RUNTIME_VERSION} from "
            f"{url}: {error}"
        ) from error
    digest = _sha256_file(part)
    if digest != expected_sha:
        part.unlink(missing_ok=True)
        raise SystemExit(
            f"type2-runtime checksum mismatch: expected {expected_sha}, got {digest}"
        )
    part.replace(cache)
    cache.chmod(0o755)
    return cache


APP_RUN_SCRIPT = """#!/bin/sh
set -eu

HERE="${APPDIR:-}"
if command -v readlink >/dev/null 2>&1; then
  RESOLVED="$(readlink -f "$0" 2>/dev/null || true)"
  if [ -n "$RESOLVED" ]; then
    HERE="$(CDPATH= cd -- "$(dirname -- "$RESOLVED")" && pwd)"
  fi
fi
if [ -z "$HERE" ]; then
  HERE="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
fi
APPDIR="$HERE"
export APPDIR

BUNDLE="$APPDIR/usr/lib/@INSTALL_DIR@"
if [ ! -x "$BUNDLE/zapret-zen" ]; then
  echo "@APP_NAME@ AppImage: application binary is missing in $BUNDLE" >&2
  exit 1
fi

export ZAPRET_ZEN_APP_ROOT="$BUNDLE"
export ZAPRET_ZEN_INSTALLED=1
export ZAPRET_ZEN_PACKAGE_FORMAT=appimage
export ZAPRET_ZEN_APPIMAGE=1
export PATH="$BUNDLE${PATH:+:$PATH}:/usr/local/sbin:/usr/sbin:/sbin"

SYSTEM_HELPER="/usr/libexec/zapret-zen/zapret-zen-privileged"
LEGACY_SYSTEM_HELPER="/usr/lib/zapret-zen/zapret-zen-privileged"
APPIMAGE_HELPER="/opt/zapret-zen-appimage/libexec/zapret-zen-privileged"

# Never ask polkit for privileges while starting the GUI: the main window must
# open immediately, offline and without depending on authentication. If the
# AppImage helper is not installed yet, the application installs it lazily on
# the first privileged action (see zapret_zen.services.platform_compat) and
# reports errors there.
HELPER=""
if [ -x "$SYSTEM_HELPER" ]; then
  HELPER="$SYSTEM_HELPER"
elif [ -x "$LEGACY_SYSTEM_HELPER" ]; then
  HELPER="$LEGACY_SYSTEM_HELPER"
elif [ -x "$APPIMAGE_HELPER" ]; then
  HELPER="$APPIMAGE_HELPER"
fi
export ZAPRET_ZEN_HELPER="$HELPER"
export ZAPRET_ZEN_PRIVILEGED="$HELPER"

# AppDir/usr/lib carries the non-system Qt/GTK runtime libraries collected
# from the build host (freetype, fontconfig, dbus, xcb, wayland, ...).
if [ -d "$APPDIR/usr/lib" ]; then
  export LD_LIBRARY_PATH="$APPDIR/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi

if [ -d "$BUNDLE/PySide6/qt-plugins" ]; then
  export QT_PLUGIN_PATH="$BUNDLE/PySide6/qt-plugins${QT_PLUGIN_PATH:+:$QT_PLUGIN_PATH}"
fi

exec "$BUNDLE/zapret-zen" "$@"
"""


_APPIMAGE_SYSTEM_LIBRARY_RE = re.compile(
    r"^(?:"
    r"linux-vdso\.so|ld-linux[^/]*\.so|"
    r"libc\.so|libm\.so|libpthread\.so|libdl\.so|librt\.so|"
    r"libresolv\.so|libutil\.so|libnsl\.so|libanl\.so|libBrokenLocale\.so|"
    r"libgcc_s\.so|libstdc\+\+\.so|"
    r"libGL\.so|libEGL\.so|libGLX\.so|libGLdispatch\.so|libOpenGL\.so|"
    r"libGLU\.so|libdrm\.so|libgbm\.so|libvulkan\.so|"
    r"libnvidia|libcuda\.so"
    r")"
)


def _bundle_appimage_libraries(appdir: Path) -> Path:
    """Copy non-system runtime libraries required by the bundle into AppDir.

    Nuitka bundles Python, Qt and its own third-party modules, but system
    libraries found through ldd (freetype, fontconfig, dbus, xcb, wayland,
    X11) are left to the target machine. A desktop Linux normally has them,
    yet the AppImage contract is to carry its own runtime; collect those
    libraries recursively and exclude only glibc/the compiler runtime and
    GPU-driver libraries that must come from the host.
    """
    bundle_root = appdir / "usr" / "lib" / APP_NAME
    lib_dir = appdir / "usr" / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    processed_names: set[str] = set()
    missing: set[str] = set()
    queue: list[Path] = []

    def enqueue_elf_paths() -> None:
        for path in sorted(bundle_root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(bundle_root)
            if relative.parts and relative.parts[0] in {"runtime", "strategies", "ui_assets"}:
                continue
            try:
                with path.open("rb") as stream:
                    if stream.read(4) != b"\x7fELF":
                        continue
            except OSError:
                continue
            queue.append(path)

    enqueue_elf_paths()

    while queue:
        current = queue.pop(0)
        result = run(["ldd", str(current)], check=False)
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            if "=> not found" in line:
                name = line.split()[0]
                if not _APPIMAGE_SYSTEM_LIBRARY_RE.match(name):
                    missing.add(name)
                continue
            match = re.match(r"^(\S+)\s+=>\s+(/\S+)", line)
            if match:
                name, target_text = match.groups()
            else:
                match = re.match(r"^(/\S+\.so\S*)", line)
                if not match:
                    continue
                target_text = match.group(1)
                name = Path(target_text).name
            target = Path(target_text)
            if _APPIMAGE_SYSTEM_LIBRARY_RE.match(name):
                continue
            if not target.is_file():
                missing.add(name)
                continue
            try:
                target.resolve().relative_to(appdir.resolve())
                continue
            except ValueError:
                pass
            if (bundle_root / name).exists() or (lib_dir / name).exists():
                continue
            if name in processed_names:
                continue
            processed_names.add(name)
            destination = lib_dir / name
            try:
                shutil.copy2(target, destination, follow_symlinks=True)
                destination.chmod(target.stat().st_mode & 0o777)
            except OSError as error:
                raise SystemExit(
                    f"cannot bundle AppImage library {target}: {error}"
                ) from error
            queue.append(destination)

    if missing:
        raise SystemExit(
            "AppImage build host is missing runtime libraries: "
            + ", ".join(sorted(missing))
            + " (install the corresponding runtime packages before packaging)"
        )
    return lib_dir


def _stage_appdir(bundle: Path, appdir: Path, version: str) -> None:
    appdir.mkdir(parents=True, exist_ok=True)
    install_dir = install_dir_name()
    launcher = desktop_id()
    bundle_dest = appdir / "usr" / "lib" / install_dir
    copy_tree(bundle, bundle_dest)

    # Root desktop entry: inside an AppImage the entry point is AppRun.
    desktop_text = (PACKAGING / f"{launcher}.desktop").read_text(encoding="utf-8")
    desktop_text = re.sub(r"(?m)^Exec=.*$", "Exec=AppRun %F", desktop_text)
    desktop_text = re.sub(r"(?m)^TryExec=.*$", "TryExec=AppRun", desktop_text)
    if "X-AppImage-Version=" not in desktop_text:
        desktop_text = desktop_text.rstrip("\n") + f"\nX-AppImage-Version={version}\n"
    root_desktop = appdir / f"{launcher}.desktop"
    root_desktop.write_text(desktop_text, encoding="utf-8")
    share_applications = appdir / "usr" / "share" / "applications"
    share_applications.mkdir(parents=True, exist_ok=True)
    (share_applications / f"{launcher}.desktop").write_text(
        desktop_text, encoding="utf-8"
    )

    icon_candidates = [
        bundle / "ui_assets" / "icons" / "hicolor" / "256x256" / "apps" / f"{APP_NAME}.png",
        ROOT / "ui_assets" / "icons" / "hicolor" / "256x256" / "apps" / f"{APP_NAME}.png",
        bundle / "ui_assets" / "icons" / "app.png",
        ROOT / "ui_assets" / "icons" / "app.png",
    ]
    icon = next((item for item in icon_candidates if item.is_file()), None)
    if icon is None:
        raise SystemExit("AppImage requires an application icon (256x256 PNG)")
    shutil.copy2(icon, appdir / f"{APP_NAME}.png")
    dir_icon = appdir / ".DirIcon"
    if dir_icon.exists() or dir_icon.is_symlink():
        dir_icon.unlink()
    dir_icon.symlink_to(f"{APP_NAME}.png")

    hicolor_source = bundle / "ui_assets" / "icons" / "hicolor"
    if not hicolor_source.is_dir():
        hicolor_source = ROOT / "ui_assets" / "icons" / "hicolor"
    if hicolor_source.is_dir():
        copy_tree(hicolor_source, appdir / "usr" / "share" / "icons" / "hicolor")

    # AppImage installs its helper outside the FUSE mount; generate polkit
    # files whose path annotation/rules point at that installed location.
    system_helper = "/usr/libexec/zapret-zen/zapret-zen-privileged"
    policy_text = (PACKAGING / "org.zapretzen.policy").read_text(encoding="utf-8")
    rules_text = (PACKAGING / "49-zapret-zen.rules").read_text(encoding="utf-8")
    polkit_actions = appdir / "usr" / "share" / "polkit-1" / "actions"
    polkit_actions.mkdir(parents=True, exist_ok=True)
    policy_file = polkit_actions / "org.zapretzen.policy"
    policy_file.write_text(
        policy_text.replace(system_helper, APPIMAGE_HELPER_PATH),
        encoding="utf-8",
    )
    policy_file.chmod(0o644)
    polkit_rules = appdir / "usr" / "share" / "polkit-1" / "rules.d"
    polkit_rules.mkdir(parents=True, exist_ok=True)
    rules_file = polkit_rules / "49-zapret-zen.rules"
    appimage_rules_text = rules_text.replace(system_helper, APPIMAGE_HELPER_PATH)
    # On Fedora Atomic/Bazzite /opt is a symlink to /var/opt. pkexec may hand
    # polkit the canonical path even when invoked as /opt/..., so accept both.
    canonical_helper = APPIMAGE_HELPER_PATH.replace("/opt/", "/var/opt/", 1)
    appimage_rules_text = appimage_rules_text.replace(
        f'action.lookup("program") !== "{APPIMAGE_HELPER_PATH}"',
        f'(action.lookup("program") !== "{APPIMAGE_HELPER_PATH}" && '
        f'action.lookup("program") !== "{canonical_helper}")',
    )
    rules_file.write_text(appimage_rules_text, encoding="utf-8")
    rules_file.chmod(0o644)

    license_dir = appdir / "usr" / "share" / "licenses" / package_name()
    license_dir.mkdir(parents=True, exist_ok=True)
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        source = ROOT / name
        if source.is_file():
            shutil.copy2(source, license_dir / name)
    _copy_license_texts(license_dir)

    _bundle_appimage_libraries(appdir)

    apprun = appdir / "AppRun"
    apprun.write_text(
        APP_RUN_SCRIPT.replace("@INSTALL_DIR@", install_dir).replace(
            "@APP_NAME@", application_name()
        ),
        encoding="utf-8",
    )
    apprun.chmod(0o755)
    _normalize_tree_permissions(appdir)


def _normalize_tree_permissions(root: Path) -> None:
    """Make the AppDir readable/executable after extraction on any host.

    Immutable systems and AppImage tooling must not trip over files copied
    from a private build checkout (0600/0700) or over lost executable bits.
    """
    for path in [root, *sorted(root.rglob("*"))]:
        if path.is_symlink():
            continue
        try:
            mode = path.stat().st_mode
            if path.is_dir():
                path.chmod(0o755)
            elif path.is_file():
                path.chmod(0o755 if mode & 0o100 else 0o644)
        except OSError as error:
            raise SystemExit(f"cannot normalise AppDir permissions for {path}: {error}") from error


_GLIBC_VERSION_RE = re.compile(r"\bGLIBC_(\d+)\.(\d+)(?:\.(\d+))?\b")


def _parse_version_tuple(value: str) -> tuple[int, int, int]:
    parts = [int(part) for part in re.findall(r"\d+", value)[:3]]
    while len(parts) < 3:
        parts.append(0)
    return parts[0], parts[1], parts[2]


def _format_version_tuple(version: tuple[int, int, int]) -> str:
    return ".".join(str(part) for part in version)


def _elf_glibc_versions(path: Path) -> set[tuple[int, int, int]]:
    """GLIBC symbol versions referenced by one ELF file (empty if none)."""
    readelf = shutil.which("readelf")
    if readelf is not None:
        result = run([readelf, "-V", str(path)], check=False)
        text = result.stdout
        if result.returncode == 0 and text:
            versions: set[tuple[int, int, int]] = set()
            for match in re.finditer(r"\bGLIBC_(\d+)\.(\d+)(?:\.(\d+))?\b", text):
                major, minor, patch = match.groups()
                versions.add((int(major), int(minor), int(patch or 0)))
            return versions
    objdump = shutil.which("objdump")
    if objdump is None:
        raise SystemExit(
            "cannot verify AppImage GLIBC compatibility: neither readelf nor objdump is installed"
        )
    result = run([objdump, "-T", str(path)], check=False)
    versions = set()
    for match in _GLIBC_VERSION_RE.finditer(result.stdout):
        major, minor, patch = match.groups()
        versions.add((int(major), int(minor), int(patch or 0)))
    return versions


def _isa_needed_levels(readelf_output: str) -> set[str]:
    """x86 ISA levels from `readelf -n` output (English or localized)."""
    levels: set[str] = set()
    for line in readelf_output.splitlines():
        if "ISA needed:" not in line:
            continue
        tail = line.split("ISA needed:", 1)[1]
        for token in tail.split(","):
            token = token.strip()
            if token:
                levels.add(token)
    return levels


def _elf_isa_needed(path: Path) -> set[str]:
    readelf = shutil.which("readelf")
    if readelf is None:
        raise SystemExit(
            "cannot verify x86-64 ISA baseline: readelf is required (install binutils)"
        )
    result = run([readelf, "-n", str(path)], check=False)
    if result.returncode != 0:
        return set()
    return _isa_needed_levels(result.stdout)


def _verify_x86_isa_baseline(root: Path, label: str, arch: str = "x86_64") -> None:
    """Reject bundles whose ELF files need x86-64-v2/v3 (SSE4.2/AVX2)."""
    if normalize_arch(arch) != "x86_64":
        return
    offenders: list[str] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("rb") as stream:
                if stream.read(4) != b"\x7fELF":
                    continue
        except OSError:
            continue
        levels = _elf_isa_needed(path)
        newer = sorted(level for level in levels if level != "x86-64-baseline")
        if newer:
            offenders.append(f"{path.relative_to(root)} ({', '.join(newer)})")
    if offenders:
        raise SystemExit(
            f"{label} requires x86-64 ISA newer than baseline: "
            + "; ".join(offenders)
            + ". Build on Ubuntu 22.04 (x86-64 baseline) without -march=native "
            "or target-cpu=x86-64-v2/v3."
        )


def _verify_appimage_glibc(root: Path, arch: str = "x86_64") -> tuple[int, int, int]:
    """Fail when any bundled ELF requires glibc newer than the arch baseline."""
    canonical = normalize_arch(arch)
    config = _arch_config(canonical)
    baseline_text = appimage_glibc_baseline(canonical)
    baseline = _parse_version_tuple(baseline_text)
    maximum = (0, 0, 0)
    offenders: list[str] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("rb") as stream:
                if stream.read(4) != b"\x7fELF":
                    continue
        except OSError:
            continue
        versions = _elf_glibc_versions(path)
        if not versions:
            continue
        file_max = max(versions)
        if file_max > maximum:
            maximum = file_max
        newer = sorted(version for version in versions if version > baseline)
        if newer:
            offenders.append(
                f"{path.relative_to(root)} ({', '.join('GLIBC_' + _format_version_tuple(v) for v in newer)})"
            )
    if offenders:
        raise SystemExit(
            f"AppImage ({canonical}) requires GLIBC newer than baseline {baseline_text}: "
            + "; ".join(offenders)
            + f". Build the bundle on {config['build_distro']} "
            f"(glibc {config['glibc_baseline']}) or an older baseline."
        )
    return maximum


def _runtime_library_env(root: Path) -> dict[str, str]:
    bundle = root / "usr" / "lib" / install_dir_name()
    paths = [
        str(root / "usr" / "lib"),
        str(bundle),
        str(bundle / "runtime" / "zapret2-linux" / "lib"),
    ]
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = ":".join(paths)
    return env


def _verify_libraries_available(label: str, root: Path, arch: str) -> None:
    """Run ldd on the entry points with the AppDir library paths applied."""
    if shutil.which("ldd") is None:
        raise SystemExit(f"{label}: ldd is required to verify runtime libraries")
    bundle = root / "usr" / "lib" / install_dir_name()
    candidates = [
        bundle / BUNDLE_EXECUTABLE,
        bundle / "zapret-zen-core",
        bundle / "libexec" / HELPER_NAME,
        bundle / "runtime" / "zapret2-linux" / "bin" / "nfqws2",
        bundle / "runtime" / "tg-ws-proxy-rs",
        bundle / "PySide6" / "qt-plugins" / "platforms" / "libqxcb.so",
        bundle / "PySide6" / "qt-plugins" / "platforms" / "libqoffscreen.so",
    ]
    candidates.extend(sorted(bundle.glob("zapret_zen_core*.so")))
    candidates.extend(sorted((bundle / "zapret_zen_core").glob("*.so")))
    env = _runtime_library_env(root)
    missing: list[str] = []
    for path in candidates:
        if not path.is_file():
            continue
        result = run(["ldd", str(path)], env=env, check=False)
        output = f"{result.stdout}\n{result.stderr}"
        if "not found" in output:
            for line in output.splitlines():
                if "not found" in line:
                    missing.append(f"{path.relative_to(root)}: {line.strip()}")
            continue
        if (
            result.returncode != 0
            and "not a dynamic executable" not in output
            and "statically linked" not in output
        ):
            missing.append(
                f"{path.relative_to(root)}: ldd failed ({result.returncode}): "
                f"{output.strip()[:200]}"
            )
    if missing:
        raise SystemExit(
            f"{label} has unavailable runtime libraries: " + "; ".join(missing)
        )


def _verify_bundled_rust_core(label: str, root: Path) -> None:
    """Execute the bundled Rust sidecar and helper self-tests."""
    bundle = root / "usr" / "lib" / install_dir_name()
    sidecar = bundle / "zapret-zen-core"
    result = run([str(sidecar), "--self-test"], check=False)
    if result.returncode != 0 or '"ok":true' not in result.stdout:
        raise SystemExit(
            f"{label} Rust core self-test failed: {result.stdout}{result.stderr}"
        )
    helper = bundle / "libexec" / HELPER_NAME
    result = run([str(helper), "self-test"], check=False)
    if result.returncode != 0 or '"ok":true' not in result.stdout:
        raise SystemExit(
            f"{label} privileged helper self-test failed: {result.stdout}{result.stderr}"
        )


def _run_appimage_smoke(target: Path, arch: str, timeout: int = 240) -> None:
    """Launch the real AppImage headlessly and assert a completed startup."""
    canonical = normalize_arch(arch)
    target = target.resolve()
    with tempfile.TemporaryDirectory(prefix="zapret-zen-appimage-smoke-") as temp:
        root = Path(temp)
        home = root / "home"
        home.mkdir()
        runtime_dir = root / "run"
        runtime_dir.mkdir(mode=0o700)
        tmp = root / "tmp"
        tmp.mkdir()
        env = os.environ.copy()
        for variable in (
            "APPDIR",
            "APPIMAGE",
            "ZAPRET_ZEN_APP_ROOT",
            "ZAPRET_ZEN_APPIMAGE",
            "ZAPRET_ZEN_HELPER",
            "ZAPRET_ZEN_PRIVILEGED",
            "ZAPRET_ZEN_PACKAGE_FORMAT",
        ):
            env.pop(variable, None)
        env.update(
            {
                "HOME": str(home),
                "XDG_RUNTIME_DIR": str(runtime_dir),
                "TMPDIR": str(tmp),
                "QT_QPA_PLATFORM": "offscreen",
                "APPIMAGE_EXTRACT_AND_RUN": "1",
            }
        )
        try:
            result = subprocess.run(
                _appimage_exec_command(target) + ["--diagnose-window"],
                cwd=str(root),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise SystemExit(
                f"AppImage ({canonical}) startup smoke test timed out after {timeout}s"
            ) from error
        error_log = tmp / "zapret_zen_startup_error.log"
        if error_log.is_file() and error_log.read_text(encoding="utf-8", errors="replace").strip():
            raise SystemExit(
                f"AppImage ({canonical}) reported a startup error: "
                f"{error_log.read_text(encoding='utf-8', errors='replace').strip()}"
            )
        trace = tmp / "zapret_zen_startup_trace.log"
        trace_text = trace.read_text(encoding="utf-8", errors="replace") if trace.is_file() else ""
        if result.returncode != 0:
            raise SystemExit(
                f"AppImage ({canonical}) startup smoke test exited with {result.returncode}: "
                f"{result.stdout}{result.stderr}"
            )
        for marker in (
            "run: diagnose-window start",
            "MainWindow: __init__ complete",
            "diagnose-window wrote",
        ):
            if marker not in trace_text:
                raise SystemExit(
                    f"AppImage ({canonical}) startup smoke test did not reach {marker!r}"
                )
        if "code=0" not in trace_text:
            raise SystemExit(
                f"AppImage ({canonical}) window diagnostic reported a failure: "
                f"{trace_text[-500:]}"
            )
        diagnose = tmp / "zapret_zen_window_diagnose.txt"
        if not diagnose.is_file():
            raise SystemExit(
                f"AppImage ({canonical}) startup smoke test produced no window diagnostic"
            )
        diagnose_text = diagnose.read_text(encoding="utf-8", errors="replace")
        if "packaged (is_packaged_runtime): yes" not in diagnose_text:
            raise SystemExit(
                f"AppImage ({canonical}) smoke test did not run from packaged runtime"
            )


def _verify_appimage(target: Path, arch: str = "x86_64") -> None:
    arch = normalize_arch(arch)
    target = target.resolve()
    runtime_mismatch = _arch_mismatch(target, arch, f"AppImage runtime ({target.name})")
    if runtime_mismatch:
        raise SystemExit(runtime_mismatch)
    with tempfile.TemporaryDirectory(prefix="zapret-zen-appimage-check-") as temp:
        run(_appimage_exec_command(target) + ["--appimage-extract"], cwd=Path(temp))
        root = Path(temp) / "squashfs-root"
        install_dir = install_dir_name()
        launcher = desktop_id()
        for required in (
            "AppRun",
            f"{launcher}.desktop",
            f"{APP_NAME}.png",
            ".DirIcon",
            f"usr/lib/{install_dir}/zapret-zen",
            f"usr/lib/{install_dir}/zapret-zen-core",
            f"usr/lib/{install_dir}/libexec/{HELPER_NAME}",
            f"usr/lib/{install_dir}/runtime/zapret2-linux/bin/nfqws2",
            f"usr/lib/{install_dir}/runtime/tg-ws-proxy-rs",
            f"usr/lib/{install_dir}/runtime/dns_manager.py",
            f"usr/lib/{install_dir}/runtime/tg-ws-proxy/.github/cfproxy-domains.txt",
            f"usr/lib/{install_dir}/runtime/tg-ws-proxy/proxy/__init__.py",
            f"usr/lib/{install_dir}/zapret_zen/translations/ru.json",
            f"usr/lib/{install_dir}/themes/dark.json",
            f"usr/lib/{install_dir}/ui_assets/icons/app.png",
            f"usr/lib/{install_dir}/strategies/zapret2-linux/general.bat",
            f"usr/lib/{install_dir}/strategies/netzapret-linux",
            f"usr/lib/{install_dir}/sample_data/default_mods",
            "usr/share/polkit-1/actions/org.zapretzen.policy",
            "usr/share/polkit-1/rules.d/49-zapret-zen.rules",
        ):
            if not (root / required).exists():
                raise SystemExit(f"AppImage is missing required path: {required}")
        for executable in (
            "AppRun",
            f"usr/lib/{install_dir}/zapret-zen",
            f"usr/lib/{install_dir}/zapret-zen-core",
            f"usr/lib/{install_dir}/libexec/{HELPER_NAME}",
            f"usr/lib/{install_dir}/runtime/zapret2-linux/bin/nfqws2",
            f"usr/lib/{install_dir}/runtime/tg-ws-proxy-rs",
        ):
            if not os.access(root / executable, os.X_OK):
                raise SystemExit(f"AppImage lost the executable bit: {executable}")
        appimage_policy = (
            root / "usr/share/polkit-1/actions/org.zapretzen.policy"
        ).read_text(encoding="utf-8")
        appimage_rules = (
            root / "usr/share/polkit-1/rules.d/49-zapret-zen.rules"
        ).read_text(encoding="utf-8")
        if APPIMAGE_HELPER_PATH not in appimage_policy or APPIMAGE_HELPER_PATH not in appimage_rules:
            raise SystemExit(
                "AppImage polkit policy/rules do not point at the installed helper path"
            )
        apprun_text = (root / "AppRun").read_text(encoding="utf-8")
        if "ZAPRET_ZEN_APPIMAGE=1" not in apprun_text:
            raise SystemExit("AppImage AppRun does not mark the AppImage runtime")
        if "pkexec" in apprun_text:
            raise SystemExit(
                "AppImage AppRun must not invoke pkexec during startup; "
                "privileged helper installation is handled on demand by the application"
            )
        if not any(
            re.search(r"zapret_zen_core[^/]*\.so$", str(path.relative_to(root)))
            for path in (root / "usr" / "lib" / install_dir).rglob("zapret_zen_core*.so")
        ):
            raise SystemExit("AppImage has no Rust PyO3 module (zapret_zen_core*.so)")
        _verify_elf_arch(root, arch, "AppImage")
        _verify_x86_isa_baseline(root, "AppImage", arch)
        _verify_libraries_available("AppImage", root, arch)
        _verify_bundled_rust_core("AppImage", root)
        maximum_glibc = _verify_appimage_glibc(root, arch)
        print(
            f"AppImage ({arch}) GLIBC baseline: {appimage_glibc_baseline(arch)}; "
            f"maximum symbol version in bundle: GLIBC_{_format_version_tuple(maximum_glibc)}"
        )
    _run_appimage_smoke(target, arch)


def _ascii_temp_directory(prefix: str) -> tempfile.TemporaryDirectory[str]:
    """Temporary directory whose path is pure ASCII.

    appimagetool 1.9.1 converts option arguments through the process locale
    and fails with ``Option parsing failed: Invalid byte sequence in
    conversion input`` when a path contains non-ASCII characters (for example
    a Cyrillic checkout directory such as ``Проекты``). Keeping the scratch
    tree ASCII avoids the conversion even when ``TMPDIR`` itself is
    non-ASCII.
    """
    base: str | None = None
    if not str(Path(tempfile.gettempdir())).isascii():
        fallback = Path("/tmp")
        if fallback.is_dir() and str(fallback).isascii():
            base = str(fallback)
    return tempfile.TemporaryDirectory(prefix=prefix, dir=base)


def _stage_ascii_path(path: Path, directory: Path, name: str) -> Path:
    """Return ``path`` when ASCII, otherwise an ASCII copy in ``directory``."""
    if str(path).isascii():
        return path
    staged = directory / name
    if staged.exists():
        if staged.is_dir():
            shutil.rmtree(staged)
        else:
            staged.unlink()
    if path.is_dir():
        shutil.copytree(path, staged)
    else:
        shutil.copy2(path, staged)
        staged.chmod(path.stat().st_mode | stat.S_IXUSR)
    return staged


def build_appimage(bundle: Path, version: str, arch: str, out: Path) -> Path:
    arch = normalize_arch(arch)
    _require_native_host(arch, "AppImage")
    _arch_config(arch)
    if shutil.which("mksquashfs") is None:
        raise SystemExit(
            "mksquashfs is not installed; install squashfs-tools to build AppImage"
        )
    out.mkdir(parents=True, exist_ok=True)
    target = out / artifact_name(version, arch, "appimage")
    tool = _appimage_tool(arch)
    runtime = _appimage_runtime(arch)
    with _ascii_temp_directory("zapret-zen-appimage-") as temp:
        temp_root = Path(temp)
        # Stage non-ASCII tool/runtime/output paths into the ASCII scratch
        # tree so appimagetool never receives Cyrillic option values.
        staged_tool = _stage_ascii_path(tool, temp_root, "appimagetool")
        staged_runtime = _stage_ascii_path(runtime, temp_root, "runtime")
        appdir = temp_root / "Zapret-Zen.AppDir"
        _stage_appdir(bundle, appdir, version)
        target.unlink(missing_ok=True)
        output = target if str(target).isascii() else temp_root / target.name
        output.unlink(missing_ok=True)
        command = [str(staged_tool)]
        if _is_appimage_binary(tool):
            command.append("--appimage-extract-and-run")
        command.extend(
            [
                "--no-appstream",
                "--runtime-file",
                str(staged_runtime),
                str(appdir),
                str(output),
            ]
        )
        env = os.environ.copy()
        env["ARCH"] = arch
        env.setdefault("NO_STRIP", "1")
        result = subprocess.run(
            command,
            cwd=str(temp_root),
            env=env,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
        if result.returncode != 0 or not output.is_file():
            raise SystemExit(
                f"appimagetool failed ({result.returncode}): "
                f"{result.stdout}{result.stderr}"
            )
        if output != target:
            shutil.move(str(output), str(target))
    target.chmod(0o755)
    _verify_appimage(target, arch)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("format", choices=["tar", "deb", "rpm", "appimage", "all"])
    parser.add_argument("--bundle", type=Path, required=True, help="Nuitka .dist directory")
    parser.add_argument("--version", default="")
    parser.add_argument("--arch", default="x86_64")
    parser.add_argument("--channel", default="stable")
    parser.add_argument("--out", type=Path, default=ROOT / "release")
    args = parser.parse_args(argv)

    set_active_channel(args.channel)
    arch = normalize_arch(args.arch)
    if arch not in SUPPORTED_ARCHES:
        parser.error(
            f"unsupported architecture: {args.arch} "
            f"(supported: {', '.join(SUPPORTED_ARCHES)})"
        )
    bundle = args.bundle.resolve()
    version = args.version or read_version()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)

    builders = {
        "tar": build_tar,
        "deb": build_deb,
        "rpm": build_rpm,
        "appimage": build_appimage,
    }
    formats = list(builders) if args.format == "all" else [args.format]
    produced: list[Path] = []
    errors: list[str] = []
    for fmt in formats:
        try:
            produced.append(builders[fmt](bundle, version, arch, out))
        except SystemExit as error:
            errors.append(f"{fmt}: {error}")
    for path in produced:
        print(path)
    for error in errors:
        print(f"warning: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
