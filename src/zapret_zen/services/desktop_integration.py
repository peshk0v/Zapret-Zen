"""Per-user desktop integration for Homebrew/Linuxbrew installs.

Homebrew runs ``post_install`` with an isolated ``HOME`` and a sandbox, so a
formula cannot write the user's ``~/.local/share/applications`` or icon theme.
The packaged application registers its launcher and bundled icons in the
user's XDG data directory at startup instead.  This keeps the menu entry
pointing at an existing launcher (``bin/zapret-zen`` or ``bin/zapret-zen-beta``)
and lets GNOME resolve the icon by its standard theme name.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

from zapret_zen import branding
from zapret_zen.runtime_env import (
    homebrew_cellar_info,
    homebrew_stable_path,
    is_homebrew_path,
    packaged_install_root,
)
from zapret_zen.services import platform_compat as platform

HOMEBREW_DESKTOP_IDS = ("zapret-zen", "zapret-zen-beta")


def homebrew_formula(path: str | Path | None = None) -> str | None:
    info = homebrew_cellar_info(sys.executable if path is None else path)
    return info[1] if info is not None else None


def preferred_desktop_id(path: str | Path | None = None) -> str | None:
    formula = homebrew_formula(path)
    if formula in HOMEBREW_DESKTOP_IDS:
        return formula
    return None


def _desktop_template(install_root: Path, desktop_id: str = "zapret-zen") -> str:
    for candidate in (
        install_root / f"{desktop_id}.desktop",
        install_root / "zapret-zen.desktop",
        install_root / "ui_assets" / f"{desktop_id}.desktop",
        install_root / "ui_assets" / "zapret-zen.desktop",
    ):
        try:
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8")
        except OSError:
            continue
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={branding.application_name()}\n"
        f"Exec={desktop_id}\n"
        f"TryExec={desktop_id}\n"
        "Icon=zapret-zen\n"
        "Terminal=false\n"
        "Categories=Network;Utility;\n"
        "StartupNotify=true\n"
        f"StartupWMClass={desktop_id}\n"
    )


def _replace_key(text: str, key: str, value: str) -> str:
    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
    line = f"{key}={value}"
    if pattern.search(text):
        return pattern.sub(lambda _match: line, text, count=1)
    return text.rstrip("\n") + "\n" + line + "\n"


def _desktop_exec_target(text: str) -> str:
    for key in ("TryExec", "Exec"):
        for line in text.splitlines():
            if not line.startswith(f"{key}="):
                continue
            value = line.split("=", 1)[1].strip()
            if value.startswith('"') and value.endswith('"'):
                value = value[1:-1]
            target = value.split()[0] if value else ""
            if target:
                return target
    return ""


def _copy_user_icons(source: Path, destination: Path) -> None:
    if not source.is_dir():
        return
    destination.mkdir(parents=True, exist_ok=True)
    for item in source.rglob("*"):
        if item.is_dir():
            continue
        relative = item.relative_to(source)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            unchanged = (
                target.is_file()
                and target.stat().st_size == item.stat().st_size
            )
        except OSError:
            unchanged = False
        if not unchanged:
            shutil.copy2(item, target)


def sync_homebrew_desktop_entry(
    *,
    env: dict[str, str] | None = None,
    executable: str | Path | None = None,
    install_root: Path | None = None,
) -> bool:
    """Write/update the user's menu entry and icons for a Homebrew install."""
    if platform.IS_WINDOWS or platform.IS_MACOS:
        return False
    exe = Path(sys.executable if executable is None else executable)
    if not is_homebrew_path(exe):
        return False
    info = homebrew_cellar_info(exe)
    if info is None:
        return False
    prefix, formula, version, _relative = info
    desktop_id = (
        formula if formula in HOMEBREW_DESKTOP_IDS else branding.linux_desktop_id()
    )
    launcher = homebrew_stable_path(exe, prefer_bin=True)
    if launcher is None:
        launcher = prefix / "bin" / formula
    try:
        if not launcher.is_file():
            return False
    except OSError:
        return False

    root = install_root if install_root is not None else packaged_install_root()
    template = _desktop_template(root, desktop_id)
    text = _replace_key(template, "Name", branding.application_name())
    text = _replace_key(text, "Exec", platform.desktop_exec_quote(str(launcher)))
    text = _replace_key(text, "TryExec", str(launcher))
    text = _replace_key(text, "Icon", "zapret-zen")
    text = _replace_key(text, "StartupWMClass", desktop_id)

    environment = os.environ if env is None else env
    home = environment.get("HOME") or str(Path.home())
    data_home = environment.get("XDG_DATA_HOME") or str(Path(home) / ".local" / "share")
    data_root = Path(data_home)
    apps_dir = data_root / "applications"
    icons_dir = data_root / "icons" / "hicolor"
    entry_path = apps_dir / f"{desktop_id}.desktop"
    try:
        apps_dir.mkdir(parents=True, exist_ok=True)
        existing = (
            entry_path.read_text(encoding="utf-8")
            if entry_path.is_file()
            else None
        )
        if existing != text:
            entry_path.write_text(text, encoding="utf-8")
            entry_path.chmod(0o644)
    except OSError:
        return False

    keg_root = prefix / "Cellar" / formula / version
    icon_sources = (
        root / "ui_assets" / "icons" / "hicolor",
        # Homebrew `install` moves the icon tree out of libexec into the
        # formula keg's share directory.
        keg_root / "share" / "icons" / "hicolor",
        keg_root / "share" / f"{desktop_id}" / "icons" / "hicolor",
        prefix / "share" / "icons" / "hicolor",
        prefix / "share" / f"{desktop_id}" / "icons" / "hicolor",
    )
    for icon_source in icon_sources:
        try:
            if icon_source.is_dir():
                _copy_user_icons(icon_source, icons_dir)
                break
        except OSError:
            continue

    # Drop a stale sibling Homebrew shortcut whose launcher no longer exists
    # (for example after `brew uninstall zapret-zen` left zapret-zen.desktop).
    for other in HOMEBREW_DESKTOP_IDS:
        if other == desktop_id:
            continue
        stale = apps_dir / f"{other}.desktop"
        try:
            if not stale.is_file():
                continue
            target = _desktop_exec_target(
                stale.read_text(encoding="utf-8", errors="replace")
            )
            if not target:
                continue
            target_path = Path(target)
            if target_path.parent == prefix / "bin" and not target_path.exists():
                stale.unlink(missing_ok=True)
        except OSError:
            continue
    return True


def ensure_desktop_integration() -> bool:
    try:
        return sync_homebrew_desktop_entry()
    except Exception:
        return False
