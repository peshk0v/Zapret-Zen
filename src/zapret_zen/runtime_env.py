from __future__ import annotations

import functools
import os
import plistlib
import re
import sys
from pathlib import Path
from typing import Mapping


_PYTHON_EXECUTABLE_NAMES = {
    "python",
    "python3",
    "python.exe",
    "pythonw.exe",
    "py.exe",
    "pypy",
    "pypy3",
    "pypy.exe",
    "pypy3.exe",
}


def is_appimage() -> bool:
    """True when this process runs from a Zapret-Zen AppImage mount.

    ``APPIMAGE``/``APPDIR`` are also inherited from any parent AppImage
    (e.g. a terminal opened from another AppImage), so rely on AppRun's own
    markers first and only trust APPIMAGE when the current packaged executable
    is inside APPDIR.
    """
    if os.environ.get("ZAPRET_ZEN_APPIMAGE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return True
    if os.environ.get("ZAPRET_ZEN_PACKAGE_FORMAT", "").strip().lower() == "appimage":
        return True
    appimage = os.environ.get("APPIMAGE", "").strip()
    appdir = os.environ.get("APPDIR", "").strip()
    if not appimage or not appdir or not is_packaged_runtime():
        return False
    try:
        executable = Path(sys.executable).resolve()
        root = Path(appdir).resolve()
        return executable == root or root in executable.parents
    except OSError:
        return False


@functools.lru_cache(maxsize=1)
def is_packaged_runtime() -> bool:
    # AUR/системная установка из исходников: launcher выставляет флаг, иначе
    # приложение приняло бы /usr/lib/zapret-zen за portable-каталог.
    if os.environ.get("ZAPRET_ZEN_INSTALLED") == "1":
        return True
    if getattr(sys, "frozen", False):
        return True
    if "__compiled__" in globals():
        return True
    if getattr(sys, "nuitka_version", None):
        return True
    main_module = sys.modules.get("__main__")
    if getattr(main_module, "__compiled__", None):
        return True
    exe_path = Path(sys.executable)
    exe_name = exe_path.name.lower()
    if exe_path.suffix.lower() == ".exe" and exe_name not in _PYTHON_EXECUTABLE_NAMES:
        return True
    if not sys.platform.startswith("win") and not exe_name.startswith("python"):
        # Linux/macOS: Nuitka standalone даёт ELF без .exe. Отличаем его от
        # интерпретатора по имени и наличию каталога lib/ рядом.
        if exe_name not in _PYTHON_EXECUTABLE_NAMES:
            return True
    return False


def _resolved_path(path: str | Path) -> Path:
    try:
        return Path(path).expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return Path(path).expanduser()


def homebrew_cellar_info(
    path: str | Path,
) -> tuple[Path, str, str, str] | None:
    """Return ``(prefix, formula, version, relative)`` for a Homebrew keg path.

    Homebrew and Linuxbrew install formulae under
    ``<prefix>/Cellar/<formula>/<version>/...``. The prefix is derived from the
    path itself so any Homebrew prefix (including a per-user one) works without
    hardcoding a home directory or ``/home/linuxbrew/.linuxbrew``.
    """
    resolved = _resolved_path(path)
    parts = resolved.parts
    for index, part in enumerate(parts):
        if part != "Cellar" or index == 0 or index + 2 >= len(parts):
            continue
        prefix = Path(*parts[:index])
        formula = parts[index + 1]
        version = parts[index + 2]
        relative = "/".join(parts[index + 3 :])
        return prefix, formula, version, relative
    return None


def is_homebrew_path(path: str | Path) -> bool:
    return homebrew_cellar_info(path) is not None


def _same_homebrew_formula(
    candidate: Path, prefix: Path, formula: str
) -> bool:
    try:
        resolved = candidate.resolve(strict=False)
    except OSError:
        return False
    prefix_parts = prefix.parts
    resolved_parts = resolved.parts
    if len(resolved_parts) <= len(prefix_parts):
        return False
    if resolved_parts[: len(prefix_parts)] != prefix_parts:
        return False
    tail = resolved_parts[len(prefix_parts) :]
    return len(tail) >= 3 and tail[0] == "Cellar" and tail[1] == formula


def homebrew_stable_path(
    path: str | Path, *, prefer_bin: bool = True
) -> Path | None:
    """Map a versioned Cellar path to Homebrew's stable launcher.

    ``Cellar/<formula>/<version>/...`` changes after every ``brew upgrade``.
    ``opt/<formula>/...`` and ``bin/<name>`` stay stable, so autostart entries
    should point at one of them. Returns ``None`` when the path is not inside a
    Homebrew Cellar or no stable file exists.
    """
    info = homebrew_cellar_info(path)
    if info is None:
        return None
    prefix, formula, _version, relative = info
    relative_path = Path(relative) if relative else Path()
    opt_candidate = (
        prefix / "opt" / formula / relative_path
        if relative_path.parts
        else prefix / "opt" / formula
    )
    bin_candidates: list[Path] = []
    if prefer_bin:
        # Homebrew links the formula's own executable names into prefix/bin.
        # Prefer the entry named after the formula (zapret-zen or
        # zapret-zen-beta); a keg binary called ``zapret-zen`` must never map a
        # beta install to the stable formula's launcher.
        bin_candidates.append(prefix / "bin" / formula)
        if relative_path.name and relative_path.name != formula:
            bin_candidates.append(prefix / "bin" / relative_path.name)
    candidates = [*bin_candidates, opt_candidate]
    for candidate in candidates:
        try:
            if not candidate.is_file():
                continue
        except OSError:
            continue
        resolved = _resolved_path(candidate)
        # Accept a real symlink into the same formula keg (opt/bin layout),
        # or a wrapper script Homebrew generated directly in prefix/bin.
        if _same_homebrew_formula(resolved, prefix, formula):
            return candidate
        if candidate == opt_candidate:
            return candidate
        if (
            candidate.parent == prefix / "bin"
            and candidate.name == formula
            and not candidate.is_symlink()
        ):
            # A Homebrew wrapper script generated in prefix/bin (not a
            # symlink to another formula's keg).
            return candidate
    return None


def development_install_root(anchor: str | Path) -> Path:
    return Path(anchor).resolve().parents[2]


def packaged_install_root() -> Path:
    override = os.environ.get("ZAPRET_ZEN_APP_ROOT", "").strip()
    if override:
        return Path(override).resolve()
    return Path(sys.executable).resolve().parent


def is_macos_app_bundle(path: str | Path | None = None) -> bool:
    """True when ``path`` (or ``sys.executable``) lives inside a macOS .app."""
    if sys.platform != "darwin" and path is None:
        return False
    value = Path(sys.executable) if path is None else Path(path)
    try:
        resolved = value.resolve(strict=False)
    except (OSError, RuntimeError):
        resolved = value
    parts = resolved.parts
    if "Contents" in parts:
        index = parts.index("Contents")
        if index > 0 and parts[index - 1].endswith(".app"):
            if index + 1 < len(parts) and parts[index + 1] in {"MacOS", "Resources", "Frameworks"}:
                return True
    if resolved.is_dir() and resolved.name in {"MacOS", "Resources"}:
        return resolved.parent.name == "Contents" and resolved.parent.parent.suffix == ".app"
    return False


def macos_bundle_path(path: str | Path | None = None) -> Path | None:
    """Path to the enclosing ``.app`` bundle, if any."""
    value = Path(sys.executable) if path is None else Path(path)
    try:
        resolved = value.resolve(strict=False)
    except (OSError, RuntimeError):
        resolved = value
    for candidate in resolved.parents:
        if candidate.suffix == ".app":
            return candidate
    return None


def packaged_resource_root() -> Path:
    install_root = packaged_install_root()
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    # Nuitka macOS .app: executables/sidecars live in Contents/MacOS while
    # bundled data (runtime/, ui_assets/, themes/) lives in Contents/Resources.
    if sys.platform == "darwin":
        if install_root.name == "MacOS" and install_root.parent.name == "Contents":
            resources = install_root.parent / "Resources"
            if resources.is_dir():
                return resources
        if is_macos_app_bundle(install_root):
            resources = install_root / "Resources"
            if resources.is_dir():
                return resources
    return install_root


def macos_info_plist_path(path: str | Path | None = None) -> Path | None:
    """Locate the Info.plist of the running (or supplied) macOS app bundle."""
    if path is None:
        bundle = macos_bundle_path()
        if bundle is None:
            return None
        candidate = bundle / "Contents" / "Info.plist"
        return candidate if candidate.is_file() else None
    raw = Path(path)
    try:
        resolved = raw.resolve(strict=False)
    except (OSError, RuntimeError):
        resolved = raw
    if resolved.name == "Info.plist":
        return resolved if resolved.is_file() else None
    if resolved.suffix == ".app":
        candidate = resolved / "Contents" / "Info.plist"
        return candidate if candidate.is_file() else None
    for parent in (resolved, *resolved.parents):
        if parent.suffix == ".app":
            candidate = parent / "Contents" / "Info.plist"
            return candidate if candidate.is_file() else None
    candidate = resolved / "Contents" / "Info.plist"
    return candidate if candidate.is_file() else None


def read_macos_info_plist(path: str | Path | None = None) -> dict[str, object]:
    """Read the app bundle's Info.plist; returns ``{}`` outside a bundle."""
    plist_path = macos_info_plist_path(path)
    if plist_path is None:
        return {}
    try:
        payload = plistlib.loads(plist_path.read_bytes())
    except Exception:  # noqa: BLE001 - metadata is best-effort
        return {}
    return payload if isinstance(payload, dict) else {}


def _embedded_build_channel() -> object | None:
    try:
        from zapret_zen import build_info

        return getattr(build_info, "BUILD_CHANNEL", None)
    except Exception:  # noqa: BLE001 - partial imports during early startup
        return None


def build_channel(
    path: str | Path | None = None,
    *,
    environment: Mapping[str, str] | None = None,
) -> str:
    """Release channel embedded in this build (never inferred from install type).

    Precedence:
    1. Embedded build metadata (``zapret_zen.build_info.BUILD_CHANNEL``) when it
       names a real release channel (``stable``/``beta``). Packaged builds
       always embed this value, so environment/plist/download method can never
       flip a stable or beta release.
    2. Explicit ``ZAPRET_ZEN_BUILD_CHANNEL`` override for source/dev builds.
    3. macOS bundle ``ZapretZenBuildChannel`` ``Info.plist`` key (covers legacy
       bundles and validates staged bundles).
    4. A beta-looking source version (``3.3b3``) is treated as beta.
    5. Missing/invalid/empty metadata resolves to ``unknown`` in packaged builds
       and explicit ``development`` for source trees. Neither is ever treated
       as stable.
    """
    from zapret_zen import branding

    env = os.environ if environment is None else environment
    embedded_raw = _embedded_build_channel()
    embedded = branding.parse_channel(embedded_raw)
    if embedded in (branding.CHANNEL_STABLE, branding.CHANNEL_BETA):
        return embedded

    raw = str(env.get("ZAPRET_ZEN_BUILD_CHANNEL", "") or "").strip().lower()
    if raw:
        parsed = branding.parse_channel(raw)
        if parsed is not None:
            return parsed

    payload = read_macos_info_plist(path)
    value = payload.get("ZapretZenBuildChannel", "")
    if value:
        parsed = branding.parse_channel(value)
        if parsed is not None:
            return parsed
        return branding.CHANNEL_UNKNOWN

    try:
        from zapret_zen import __version__ as version
    except Exception:  # noqa: BLE001 - partial imports during early startup
        version = ""
    if re.search(r"\d+(?:\.\d+)*b\d+", str(version or ""), re.IGNORECASE):
        return branding.CHANNEL_BETA

    if embedded_raw is not None and str(embedded_raw).strip():
        if embedded == branding.CHANNEL_DEVELOPMENT:
            return branding.CHANNEL_DEVELOPMENT
        return branding.CHANNEL_UNKNOWN
    if is_packaged_runtime() or path is not None:
        return branding.CHANNEL_UNKNOWN
    return branding.CHANNEL_DEVELOPMENT


def is_beta_build(channel: str | None = None) -> bool:
    from zapret_zen import branding

    value = build_channel() if channel is None else channel
    return branding.is_beta_channel(value)

