#!/usr/bin/env python3
"""Validate a Zapret-Zen macOS .app bundle and its distribution archives.

Checks bundle structure, Info.plist metadata, executable permissions, required
resources, absence of foreign-platform payloads, Mach-O architecture slices,
external library dependencies (otool on macOS), and code signature state.
The Mach-O header parser is pure Python so the structural checks also run in
Linux unit tests; otool/codesign/hdiutil checks require macOS tools.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Callable, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
if str(ROOT_DIR / "src") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "src"))

from zapret_zen import branding  # noqa: E402

from package_macos import (  # noqa: E402
    APP_BUNDLE_NAME,
    BUNDLE_ID,
    EXECUTABLE_NAME,
    FORBIDDEN_BUNDLE_NAMES,
    FORBIDDEN_BUNDLE_SUFFIXES,
    FORBIDDEN_RUNTIME_DIRS,
    MIN_MACOS_VERSION,
    REQUIRED_RESOURCES,
    SIDECAR_NAME,
    macos_build_version,
    macho_architectures,
    normalize_arch,
    normalize_build_channel,
    sha256_file,
)

SYSTEM_DEPENDENCY_PREFIXES = (
    "/usr/lib/",
    "/System/Library/",
    "/Library/Apple/System/Library/",
    "/System/iOSSupport/",
)


class Report:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.checks: dict[str, str] = {}
        self.macho: list[dict[str, Any]] = []
        self.signature: dict[str, Any] = {}

    def ok(self, name: str, detail: str = "") -> None:
        self.checks[name] = detail or "ok"

    def error(self, name: str, message: str) -> None:
        self.checks[name] = "failed"
        self.errors.append(f"{name}: {message}")

    def warning(self, name: str, message: str) -> None:
        self.warnings.append(f"{name}: {message}")

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": not self.errors,
            "checks": dict(self.checks),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "macho": list(self.macho),
            "signature": dict(self.signature),
        }


def _check_permissions(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        # Windows does not model POSIX executable bits (chmod only toggles the
        # read-only flag), so cross-platform unit tests cannot prove macOS
        # permissions there. Real release validation runs on Linux/macOS.
        if os.name == "nt":
            return True
        return os.access(path, os.X_OK) and bool(path.stat().st_mode & 0o111)
    except OSError:
        return False


def _walk_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*") if path.is_file() and not path.is_symlink())


def validate_metadata(
    app: Path,
    version: str,
    report: Report,
    *,
    expected_channel: str | None = None,
) -> dict[str, Any]:
    info_path = app / "Contents" / "Info.plist"
    if not info_path.is_file():
        report.error("metadata", f"Info.plist is missing: {info_path}")
        return {}
    try:
        payload = plistlib.loads(info_path.read_bytes())
    except Exception as error:  # noqa: BLE001
        report.error("metadata", f"Info.plist is invalid: {error}")
        return {}
    if not isinstance(payload, dict):
        report.error("metadata", "Info.plist is not a dictionary")
        return {}
    required_strings = (
        "CFBundleIdentifier",
        "CFBundleName",
        "CFBundleDisplayName",
        "CFBundleExecutable",
        "CFBundlePackageType",
        "CFBundleShortVersionString",
        "CFBundleVersion",
        "CFBundleIconFile",
        "LSMinimumSystemVersion",
    )
    for key in required_strings:
        value = payload.get(key)
        if not isinstance(value, str) or not value.strip():
            report.error("metadata", f"Info.plist {key} is missing or empty")
    channel_value = payload.get("ZapretZenBuildChannel")
    channel = ""
    if not isinstance(channel_value, str) or not channel_value.strip():
        report.error("metadata", "Info.plist ZapretZenBuildChannel is missing or empty")
    else:
        try:
            channel = normalize_build_channel(channel_value)
        except SystemExit as error:
            report.error("metadata", str(error))
    identity_channel = channel or "stable"
    expected = {
        "CFBundleIdentifier": branding.macos_bundle_id(identity_channel),
        "CFBundleName": branding.short_application_name(identity_channel),
        "CFBundleDisplayName": branding.application_name(identity_channel),
        "CFBundleExecutable": EXECUTABLE_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": str(version),
        "CFBundleVersion": macos_build_version(version),
        "CFBundleIconFile": "app.icns",
    }
    for key, value in expected.items():
        actual = payload.get(key)
        if actual != value:
            report.error("metadata", f"Info.plist {key}={actual!r}, expected {value!r}")
    if payload.get("NSHighResolutionCapable") is not True:
        report.error("metadata", "Info.plist NSHighResolutionCapable is not true")
    if str(payload.get("NSPrincipalClass", "")) != "NSApplication":
        report.error("metadata", "Info.plist NSPrincipalClass is not NSApplication")
    if not str(payload.get("LSApplicationCategoryType", "")).startswith("public.app-category."):
        report.error("metadata", "Info.plist LSApplicationCategoryType is missing")
    min_version = str(payload.get("LSMinimumSystemVersion", ""))
    if min_version != MIN_MACOS_VERSION:
        report.error(
            "metadata",
            f"Info.plist LSMinimumSystemVersion={min_version!r}, expected {MIN_MACOS_VERSION!r}",
        )
    if not str(payload.get("NSAppleEventsUsageDescription", "")).strip():
        report.error("metadata", "NSAppleEventsUsageDescription is missing")
    if channel == "stable" and re.search(r"\d+(?:\.\d+)*b\d+", str(version), re.IGNORECASE):
        report.error(
            "metadata",
            f"beta version {version} must not be labelled with the stable build channel",
        )
    if expected_channel is not None:
        try:
            expected = normalize_build_channel(expected_channel)
        except SystemExit as error:
            report.error("metadata", str(error))
        else:
            if channel and channel != expected:
                report.error(
                    "metadata",
                    f"Info.plist ZapretZenBuildChannel={channel!r}, expected {expected!r}",
                )
    pkg_info = app / "Contents" / "PkgInfo"
    if not pkg_info.is_file() or pkg_info.read_text(encoding="ascii", errors="ignore").strip() != "APPL????":
        report.error("metadata", "Contents/PkgInfo is missing or invalid")
    report.ok(
        "metadata",
        f"bundle id {branding.macos_bundle_id(identity_channel)}, "
        f"name {branding.application_name(identity_channel)}, "
        f"version {version}, channel {channel or 'unknown'}",
    )
    return payload


def validate_structure(
    app: Path,
    version: str,
    report: Report,
    *,
    expected_channel: str | None = None,
) -> dict[str, Any]:
    if not app.is_dir() or app.suffix != ".app":
        report.error("structure", f"not an .app bundle: {app}")
        return {}
    macos_dir = app / "Contents" / "MacOS"
    resources = app / "Contents" / "Resources"
    if not macos_dir.is_dir():
        report.error("structure", "Contents/MacOS is missing")
    if not resources.is_dir():
        report.error("structure", "Contents/Resources is missing")
    metadata = validate_metadata(
        app,
        version,
        report,
        expected_channel=expected_channel,
    )

    executable = macos_dir / EXECUTABLE_NAME
    if not executable.is_file():
        report.error("executable", f"missing main executable {executable}")
    elif not _check_permissions(executable):
        report.error("permissions", f"main executable is not executable: {executable}")
    else:
        report.ok("executable", str(executable))

    sidecar = macos_dir / SIDECAR_NAME
    if not sidecar.is_file():
        report.error("sidecar", f"missing Rust sidecar {sidecar}")
    elif not _check_permissions(sidecar):
        report.error("permissions", f"Rust sidecar is not executable: {sidecar}")
    else:
        report.ok("sidecar", str(sidecar))

    native_modules = sorted(macos_dir.glob("zapret_zen_core*.so"))
    if not native_modules:
        report.error("native_module", "zapret_zen_core*.so is missing from Contents/MacOS")
    else:
        for module in native_modules:
            if not module.is_file():
                report.error("native_module", f"invalid native module: {module}")
        report.ok("native_module", ", ".join(path.name for path in native_modules))

    icon = resources / "app.icns"
    if not icon.is_file() or not icon.read_bytes()[:4] == b"icns":
        report.error("icon", f"Contents/Resources/app.icns is missing or not an ICNS file")
    else:
        report.ok("icon", str(icon))

    for relative in REQUIRED_RESOURCES:
        target = resources / relative
        if not target.exists():
            report.error("resources", f"missing required resource: Resources/{relative}")
    report.ok("required_resources", f"{len(REQUIRED_RESOURCES)} entries checked")

    proxy = resources / "runtime" / "tg-ws-proxy-rs"
    if proxy.is_file() and not _check_permissions(proxy):
        report.error("permissions", f"tg-ws-proxy-rs is not executable: {proxy}")

    for relative in FORBIDDEN_RUNTIME_DIRS:
        if (resources / relative).exists():
            report.error("foreign_platform", f"forbidden foreign platform directory present: Resources/{relative}")

    for path in _walk_files(app):
        relative = path.relative_to(app).as_posix()
        if path.name in FORBIDDEN_BUNDLE_NAMES:
            report.error("foreign_platform", f"forbidden file in bundle: {relative}")
        lowered = path.name.lower()
        if any(lowered.endswith(suffix) for suffix in FORBIDDEN_BUNDLE_SUFFIXES):
            report.error("foreign_platform", f"forbidden file type in bundle: {relative}")
        try:
            with path.open("rb") as stream:
                head = stream.read(4)
        except OSError:
            continue
        if head.startswith(b"\x7fELF"):
            report.error("foreign_platform", f"ELF binary leaked into macOS bundle: {relative}")
        if head[:2] == b"MZ" and lowered.endswith((".exe", ".dll", ".sys")):
            report.error("foreign_platform", f"PE binary leaked into macOS bundle: {relative}")
        if path.name in {"__pycache__"} or path.suffix in {".pyc", ".pyo"}:
            report.warning("junk", f"development cache file in bundle: {relative}")
        if ".git" in path.parts:
            report.error("junk", f"git metadata leaked into bundle: {relative}")

    report.ok("structure", f"{app.name} at {app}")
    return metadata


def validate_architectures(
    app: Path,
    expected_arch: str,
    report: Report,
    *,
    runner: Callable[..., Any] = subprocess.run,
    strict_native_tools: bool = False,
) -> None:
    arch = normalize_arch(expected_arch)
    macho_files: list[tuple[Path, tuple[str, ...]]] = []
    foreign: list[str] = []
    for path in _walk_files(app):
        archs = macho_architectures(path)
        if archs is None:
            continue
        macho_files.append((path, archs))
        if arch not in archs:
            foreign.append(
                f"{path.relative_to(app).as_posix()}: {', '.join(archs)}"
            )
    if not macho_files:
        report.error("architecture", "no Mach-O files found in bundle")
        return
    for path, archs in macho_files:
        report.macho.append(
            {
                "path": path.relative_to(app).as_posix(),
                "architectures": list(archs),
                "kind": "universal" if len(archs) > 1 else "thin",
            }
        )
    if foreign:
        report.error(
            "architecture",
            f"Mach-O files without a {arch} slice: " + "; ".join(foreign[:8]),
        )
    else:
        report.ok("architecture", f"{len(macho_files)} Mach-O files contain {arch}")

    required = [
        app / "Contents" / "MacOS" / EXECUTABLE_NAME,
        app / "Contents" / "MacOS" / SIDECAR_NAME,
        app / "Contents" / "Resources" / "runtime" / "tg-ws-proxy-rs",
        app / "Contents" / "Resources" / "runtime" / "zapret2-macos" / "bin" / "utunws2",
        *sorted((app / "Contents" / "MacOS").glob("zapret_zen_core*.so")),
    ]
    for path in required:
        archs = macho_architectures(path)
        if archs is None:
            report.error("required_binary", f"required binary is not Mach-O: {path.name}")
        elif arch not in archs:
            report.error(
                "required_binary",
                f"required binary {path.name} lacks {arch}: {', '.join(archs)}",
            )

    lipo = shutil.which("lipo")
    if lipo and strict_native_tools:
        for path, archs in macho_files:
            try:
                proc = runner(
                    [lipo, "-archs", str(path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            except OSError as error:
                report.warning("lipo", f"cannot run lipo on {path.name}: {error}")
                continue
            if proc.returncode != 0:
                report.error("lipo", f"lipo rejected {path.relative_to(app)}: {proc.stderr or proc.stdout}")
                continue
            reported = set((proc.stdout or "").split())
            if arch not in reported:
                report.error(
                    "lipo",
                    f"{path.relative_to(app)} reports architectures {sorted(reported)}, expected {arch}",
                )
        report.ok("lipo", f"verified {len(macho_files)} Mach-O files")
    else:
        report.warning("lipo", "lipo is unavailable; pure-Python Mach-O checks were used")


def _is_bundle_internal_dependency(
    app: Path,
    path: Path,
    dependency: str,
    *,
    executable_dir: Path,
) -> bool:
    """Whether an otool dependency points at code inside this bundle.

    Nuitka copies libraries into Contents/MacOS but may keep a bare sibling
    name (``QtCore``, ``libcrypto.3.dylib``) or the library's original
    absolute install name (``LC_ID_DYLIB`` reported by ``otool -L``). Accept
    those only when they refer to the current file itself or to a file that
    actually exists in the bundle. Genuine external paths (Homebrew, system
    Python framework, user paths) still fail validation.
    """
    dependency_name = Path(dependency).name
    if not dependency_name:
        return False
    # otool -L lists the library's own LC_ID_DYLIB as the first dependency
    # line for dylibs; it is a self-reference, not an external load.
    if dependency_name == path.name and path.is_file():
        return True
    if "/" not in dependency and "\\" not in dependency:
        for candidate in (
            path.parent / dependency,
            executable_dir / dependency,
            app / "Contents" / "Frameworks" / dependency,
        ):
            if candidate.exists():
                return True
        return False
    # An absolute path inside the bundle (rare but valid) is internal.
    try:
        Path(dependency).resolve().relative_to(app.resolve())
        return Path(dependency).exists()
    except (OSError, ValueError):
        return False


def _parse_otool_dependencies(output: str) -> list[str]:
    deps: list[str] = []
    lines = output.splitlines()[1:]
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("("):
            continue
        if not line.startswith(("\t", " ")):
            continue
        dependency = stripped.split(" (", 1)[0].strip()
        if dependency:
            deps.append(dependency)
    return deps


def _parse_otool_rpaths(output: str) -> list[str]:
    rpaths: list[str] = []
    lines = output.splitlines()
    for index, line in enumerate(lines):
        if line.strip().startswith("cmd LC_RPATH"):
            for candidate in lines[index + 1 : index + 5]:
                match = re.search(r"path\s+(\S+)", candidate)
                if match:
                    rpaths.append(match.group(1))
                    break
    return rpaths


def _is_system_dependency(value: str) -> bool:
    if value.startswith(SYSTEM_DEPENDENCY_PREFIXES):
        return True
    if value in {"/usr/lib/libSystem.B.dylib", "/usr/lib/libobjc.A.dylib"}:
        return True
    return False


def validate_dependencies(
    app: Path,
    report: Report,
    *,
    runner: Callable[..., Any] = subprocess.run,
    strict_native_tools: bool = False,
) -> None:
    if not strict_native_tools and runner is subprocess.run:
        # Structural-only mode (used by Linux unit tests and synthetic bundle
        # checks): local macOS tools may exist, but running otool on synthetic
        # Mach-O fixtures is meaningless. Real macOS builds pass strict mode.
        report.warning("dependencies", "native otool checks skipped (strict_native_tools=False)")
        return
    otool = shutil.which("otool")
    if not otool:
        default_otool = Path("/usr/bin/otool")
        if default_otool.is_file():
            otool = str(default_otool)
    if not otool:
        if strict_native_tools:
            report.error("dependencies", "otool is unavailable on a strict macOS validation run")
        else:
            report.warning("dependencies", "otool is unavailable; dependency checks skipped")
        return
    executable_dir = app / "Contents" / "MacOS"
    checked = 0
    for path in _walk_files(app):
        if macho_architectures(path) is None:
            continue
        checked += 1
        try:
            proc = runner(
                [otool, "-L", str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as error:
            report.error("dependencies", f"cannot run otool on {path.name}: {error}")
            continue
        if proc.returncode != 0:
            report.error("dependencies", f"otool -L failed for {path.relative_to(app)}: {proc.stderr or proc.stdout}")
            continue
        deps = _parse_otool_dependencies(proc.stdout or "")
        for dependency in deps:
            if dependency.startswith(("@executable_path/", "@loader_path/", "@rpath/")):
                continue
            if _is_system_dependency(dependency):
                continue
            if _is_bundle_internal_dependency(
                app, path, dependency, executable_dir=executable_dir
            ):
                continue
            report.error(
                "dependencies",
                f"{path.relative_to(app)} links an external library: {dependency}",
            )
        rpath_proc = runner(
            [otool, "-l", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if rpath_proc.returncode == 0:
            for rpath in _parse_otool_rpaths(rpath_proc.stdout or ""):
                if rpath.startswith("@"):
                    continue
                if rpath.startswith("/") and not reason_system_path(rpath):
                    report.error(
                        "dependencies",
                        f"{path.relative_to(app)} has an external LC_RPATH: {rpath}",
                    )
        # Verify @loader_path/@executable_path files that point at a concrete file.
        for dependency in deps:
            if dependency.startswith("@loader_path/"):
                resolved = (path.parent / dependency[len("@loader_path/"):]).resolve()
                if not resolved.exists():
                    report.warning(
                        "dependencies",
                        f"{path.relative_to(app)} references missing @loader_path dependency: {dependency}",
                    )
            elif dependency.startswith("@executable_path/"):
                resolved = (executable_dir / dependency[len("@executable_path/"):]).resolve()
                if not resolved.exists():
                    report.warning(
                        "dependencies",
                        f"{path.relative_to(app)} references missing @executable_path dependency: {dependency}",
                    )
    report.ok("dependencies", f"checked {checked} Mach-O files with otool")


def reason_system_path(value: str) -> bool:
    return _is_system_dependency(value.rstrip("/") + "/")


def validate_signature(
    app: Path,
    report: Report,
    *,
    runner: Callable[..., Any] = subprocess.run,
    strict_native_tools: bool = False,
    require_notarized: bool = False,
) -> None:
    if not strict_native_tools and runner is subprocess.run:
        report.warning("signature", "native codesign checks skipped (strict_native_tools=False)")
        return
    codesign = shutil.which("codesign") or ("/usr/bin/codesign" if Path("/usr/bin/codesign").is_file() else None)
    if not codesign:
        if strict_native_tools or require_notarized:
            report.error("signature", "codesign is unavailable on macOS validation")
        else:
            report.warning("signature", "codesign is unavailable; signature verification skipped")
        return
    verify = runner(
        [codesign, "--verify", "--deep", "--strict", "--verbose=2", str(app)],
        capture_output=True,
        text=True,
        check=False,
    )
    if verify.returncode != 0:
        report.error(
            "signature",
            f"codesign --verify failed: {(verify.stderr or verify.stdout).strip()}",
        )
        return
    details = runner(
        [codesign, "-dv", "--verbose=4", str(app)],
        capture_output=True,
        text=True,
        check=False,
    )
    text = (details.stderr or "") + "\n" + (details.stdout or "")
    authority = ""
    team_id = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Authority="):
            authority = authority or stripped.split("=", 1)[1].strip()
        elif stripped.startswith("TeamIdentifier="):
            team_id = stripped.split("=", 1)[1].strip()
    adhoc = "Signature=adhoc" in text or authority in {"-", "adhoc"}
    report.signature = {
        "verified": True,
        "mode": "adhoc" if adhoc else "developer-id",
        "authority": authority,
        "team_identifier": team_id,
        "notarized": False,
    }
    if adhoc:
        if require_notarized:
            report.error("signature", "bundle is ad-hoc signed, not Developer ID / notarized")
        else:
            report.warning("signature", "bundle is ad-hoc signed (not Developer ID / not notarized)")
        report.ok("codesign_verify", "ad-hoc signature valid")
        return

    report.ok("codesign_verify", f"signed by {authority or 'Developer ID'}")
    spctl = shutil.which("spctl") or ("/usr/sbin/spctl" if Path("/usr/sbin/spctl").is_file() else None)
    stapler = shutil.which("stapler")
    if spctl:
        assess = runner(
            [spctl, "--assess", "--type", "execute", "--verbose=4", str(app)],
            capture_output=True,
            text=True,
            check=False,
        )
        accepted = assess.returncode == 0
        report.signature["gatekeeper_accepted"] = accepted
        if accepted:
            report.signature["notarized"] = True
            report.ok("gatekeeper", "spctl accepted the bundle")
        else:
            detail = (assess.stderr or assess.stdout).strip()
            if require_notarized:
                report.error("gatekeeper", f"spctl rejected the bundle: {detail}")
            else:
                report.warning("gatekeeper", f"spctl did not accept the bundle: {detail}")
    else:
        report.warning("gatekeeper", "spctl is unavailable")
    if stapler and report.signature.get("notarized"):
        staple = runner(
            [stapler, "validate", str(app)],
            capture_output=True,
            text=True,
            check=False,
        )
        if staple.returncode != 0 and require_notarized:
            report.error(
                "notarization",
                f"stapler validate failed: {(staple.stderr or staple.stdout).strip()}",
            )
        elif staple.returncode == 0:
            report.ok("notarization", "stapler ticket present")
    elif require_notarized:
        report.error("notarization", "stapler is unavailable; cannot verify notarization ticket")


def validate_app_bundle(
    app_dir: str | Path,
    *,
    arch: str,
    version: str,
    expected_channel: str | None = None,
    strict_native_tools: bool | None = None,
    require_notarized: bool = False,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    app = Path(app_dir)
    report = Report()
    if strict_native_tools is None:
        strict_native_tools = sys.platform == "darwin"
    validate_structure(
        app,
        version,
        report,
        expected_channel=expected_channel,
    )
    validate_architectures(
        app,
        arch,
        report,
        runner=runner,
        strict_native_tools=bool(strict_native_tools),
    )
    validate_dependencies(
        app,
        report,
        runner=runner,
        strict_native_tools=bool(strict_native_tools),
    )
    validate_signature(
        app,
        report,
        runner=runner,
        strict_native_tools=bool(strict_native_tools),
        require_notarized=require_notarized,
    )
    payload = report.as_dict()
    payload.update(
        {
            "app": str(app),
            "arch": normalize_arch(arch),
            "version": str(version),
            "strict_native_tools": bool(strict_native_tools),
        }
    )
    return payload


def _candidate_bundle_names(expected_channel: str | None) -> tuple[str, ...]:
    if expected_channel is not None:
        try:
            channel = normalize_build_channel(expected_channel)
        except SystemExit:
            channel = None
        if channel is not None:
            return (branding.macos_app_bundle_name(channel),)
    names = [
        branding.macos_app_bundle_name(channel)
        for channel in (
            branding.CHANNEL_STABLE,
            branding.CHANNEL_BETA,
            branding.CHANNEL_DEVELOPMENT,
        )
    ]
    return tuple(dict.fromkeys(names))


def _bundle_from_zip_names(
    names: Sequence[str], expected_channel: str | None
) -> str:
    candidates = _candidate_bundle_names(expected_channel)
    for candidate in candidates:
        if f"{candidate}/Contents/Info.plist" in names:
            return candidate
    return candidates[0]


def validate_zip_archive(
    zip_path: str | Path,
    *,
    arch: str,
    version: str,
    expected_channel: str | None = None,
    strict_native_tools: bool | None = None,
    require_notarized: bool = False,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    archive = Path(zip_path)
    if not archive.is_file():
        return {"ok": False, "errors": [f"zip archive not found: {archive}"], "warnings": []}
    try:
        with zipfile.ZipFile(archive) as bundle:
            names = bundle.namelist()
            bundle_name = _bundle_from_zip_names(names, expected_channel)
            required = [
                f"{bundle_name}/Contents/Info.plist",
                f"{bundle_name}/Contents/MacOS/{EXECUTABLE_NAME}",
                f"{bundle_name}/Contents/MacOS/{SIDECAR_NAME}",
                f"{bundle_name}/Contents/Resources/runtime/tg-ws-proxy-rs",
            ]
            missing = [name for name in required if name not in names]
            if missing:
                return {
                    "ok": False,
                    "errors": [f"zip archive is missing: {', '.join(missing)}"],
                    "warnings": [],
                }
            bad_paths = [name for name in names if name.startswith("/") or ".." in Path(name).parts]
            if bad_paths:
                return {
                    "ok": False,
                    "errors": [f"unsafe path in zip archive: {bad_paths[0]}"],
                    "warnings": [],
                }
    except (OSError, zipfile.BadZipFile) as error:
        return {"ok": False, "errors": [f"invalid zip archive: {error}"], "warnings": []}

    ditto = shutil.which("ditto")
    if ditto and sys.platform == "darwin" and strict_native_tools is not False:
        with tempfile.TemporaryDirectory(prefix="zapret-zen-zipcheck-") as temp:
            proc = runner(
                [ditto, "-x", "-k", str(archive), temp],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                return {
                    "ok": False,
                    "errors": [f"ditto failed to extract zip: {proc.stderr or proc.stdout}"],
                    "warnings": [],
                }
            app = Path(temp) / bundle_name
            if not app.is_dir():
                return {
                    "ok": False,
                    "errors": [f"zip archive has no {bundle_name}"],
                    "warnings": [],
                }
            result = validate_app_bundle(
                app,
                arch=arch,
                version=version,
                expected_channel=expected_channel,
                strict_native_tools=strict_native_tools,
                require_notarized=require_notarized,
                runner=runner,
            )
            result["archive"] = str(archive)
            result["archive_sha256"] = sha256_file(archive)
            return result

    return {
        "ok": True,
        "checks": {"zip_structure": f"{len(names)} entries"},
        "errors": [],
        "warnings": ["zip contents were checked structurally only (ditto unavailable)"],
        "archive": str(archive),
        "archive_sha256": sha256_file(archive),
    }


def validate_dmg_archive(
    dmg_path: str | Path,
    *,
    arch: str,
    version: str,
    expected_channel: str | None = None,
    strict_native_tools: bool | None = None,
    require_notarized: bool = False,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    archive = Path(dmg_path)
    if not archive.is_file() or archive.stat().st_size == 0:
        return {"ok": False, "errors": [f"dmg archive is missing or empty: {archive}"], "warnings": []}
    if strict_native_tools is None:
        strict_native_tools = sys.platform == "darwin"
    hdiutil = shutil.which("hdiutil")
    if not hdiutil:
        if strict_native_tools:
            return {"ok": False, "errors": ["hdiutil is unavailable on macOS validation"], "warnings": []}
        return {
            "ok": True,
            "checks": {"dmg": f"{archive.stat().st_size} bytes"},
            "errors": [],
            "warnings": ["dmg integrity was not verified (hdiutil unavailable)"],
            "archive": str(archive),
            "archive_sha256": sha256_file(archive),
        }
    verify = runner(
        [hdiutil, "verify", str(archive)],
        capture_output=True,
        text=True,
        check=False,
    )
    if verify.returncode != 0:
        return {
            "ok": False,
            "errors": [f"hdiutil verify failed: {verify.stderr or verify.stdout}"],
            "warnings": [],
            "archive": str(archive),
        }
    if sys.platform == "darwin" and strict_native_tools is not False:
        with tempfile.TemporaryDirectory(prefix="zapret-zen-dmgcheck-") as temp:
            mount = Path(temp) / "mnt"
            mount.mkdir()
            attach = runner(
                [
                    hdiutil,
                    "attach",
                    "-nobrowse",
                    "-readonly",
                    "-mountpoint",
                    str(mount),
                    str(archive),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if attach.returncode != 0:
                return {
                    "ok": False,
                    "errors": [f"hdiutil attach failed: {attach.stderr or attach.stdout}"],
                    "warnings": [],
                    "archive": str(archive),
                }
            try:
                candidates = _candidate_bundle_names(expected_channel)
                app = next(
                    (mount / name for name in candidates if (mount / name).is_dir()),
                    mount / candidates[0],
                )
                if not app.is_dir():
                    return {
                        "ok": False,
                        "errors": [f"dmg contains no {candidates[0]}"],
                        "warnings": [],
                        "archive": str(archive),
                    }
                result = validate_app_bundle(
                    app,
                    arch=arch,
                    version=version,
                    expected_channel=expected_channel,
                    strict_native_tools=strict_native_tools,
                    require_notarized=require_notarized,
                    runner=runner,
                )
                result["archive"] = str(archive)
                result["archive_sha256"] = sha256_file(archive)
                return result
            finally:
                runner(
                    [hdiutil, "detach", str(mount), "-force"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
    return {
        "ok": True,
        "checks": {"dmg_verify": "ok"},
        "errors": [],
        "warnings": [],
        "archive": str(archive),
        "archive_sha256": sha256_file(archive),
    }


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--app", help="path to Zapret-Zen.app")
    target.add_argument("--zip", help="path to macOS zip artifact")
    target.add_argument("--dmg", help="path to macOS dmg artifact")
    parser.add_argument("--arch", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument(
        "--channel",
        default=None,
        help="expected ZapretZenBuildChannel value (stable, beta or development)",
    )
    parser.add_argument("--report", help="write the JSON validation report")
    parser.add_argument(
        "--strict-native-tools",
        action="store_true",
        help="require otool/codesign/lipo and fail when they are unavailable",
    )
    parser.add_argument(
        "--require-notarized",
        action="store_true",
        help="require Developer ID signature and Gatekeeper/notarization acceptance",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    strict = bool(args.strict_native_tools or sys.platform == "darwin")
    if args.app:
        result = validate_app_bundle(
            args.app,
            arch=args.arch,
            version=args.version,
            expected_channel=args.channel,
            strict_native_tools=strict,
            require_notarized=args.require_notarized,
        )
        result["target"] = args.app
    elif args.zip:
        result = validate_zip_archive(
            args.zip,
            arch=args.arch,
            version=args.version,
            expected_channel=args.channel,
            strict_native_tools=strict,
            require_notarized=args.require_notarized,
        )
    else:
        result = validate_dmg_archive(
            args.dmg,
            arch=args.arch,
            version=args.version,
            expected_channel=args.channel,
            strict_native_tools=strict,
            require_notarized=args.require_notarized,
        )
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
