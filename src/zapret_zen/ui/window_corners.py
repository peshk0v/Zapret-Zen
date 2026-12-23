"""Desktop-environment aware window corner rules for Linux.

Qt windows are frameless and draw their own chrome.  On Windows the system
compositor (DWM) owns the corner shape; on Linux the shape depends on the
desktop environment or window manager, so the UI picks a radius that matches
the platform look instead of a single hard-coded value.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

GTK_CORNER_RADIUS = 12
QT_CORNER_RADIUS = 6
DEFAULT_CORNER_RADIUS = 7
TILING_CORNER_RADIUS = 0

_TILING_TOKENS = {
    "hyprland",
    "sway",
    "i3",
    "bspwm",
    "dwm",
    "awesome",
    "qtile",
    "xmonad",
    "herbstluftwm",
    "hlwm",
    "river",
    "wayfire",
    "niri",
}
_GTK_TOKENS = {"gnome", "budgie", "pantheon"}
_QT_TOKENS = {"kde", "plasma", "lxqt"}


@dataclass(frozen=True)
class LinuxDesktopProfile:
    """Resolved desktop/session information used for corner rounding."""

    desktop: str
    toolkit: str
    corner_radius: int
    outer_shadow_margin: int
    tiling: bool
    session_type: str


def _env_text(environ: Mapping[str, str], *names: str) -> str:
    parts: list[str] = []
    for name in names:
        value = str(environ.get(name, "") or "").strip()
        if value:
            parts.append(value)
    return ":".join(parts)


def _tokens(value: str) -> list[str]:
    return [token for token in re.split(r"[:\s;/,]+", value.lower()) if token]


def _session_type(environ: Mapping[str, str]) -> str:
    raw = str(environ.get("XDG_SESSION_TYPE", "") or "").strip().lower()
    if raw:
        return raw
    if str(environ.get("WAYLAND_DISPLAY", "") or "").strip():
        return "wayland"
    if str(environ.get("DISPLAY", "") or "").strip():
        return "x11"
    return "unknown"


def detect_linux_desktop(environ: Mapping[str, str] | None = None) -> LinuxDesktopProfile:
    """Detect the active Linux desktop/window manager from the environment.

    Detection prefers unambiguous WM environment markers (Hyprland, Sway, i3,
    bspwm) before the human-readable XDG desktop strings, because tiling WMs
    often run under a login session whose ``XDG_CURRENT_DESKTOP`` still names
    a desktop portal.  Unknown sessions fall back to subtle default rounding.
    """
    env = os.environ if environ is None else environ
    session_type = _session_type(env)

    if str(env.get("HYPRLAND_INSTANCE_SIGNATURE", "") or "").strip():
        return LinuxDesktopProfile("hyprland", "tiling", TILING_CORNER_RADIUS, 0, True, session_type)
    if str(env.get("SWAYSOCK", "") or "").strip():
        return LinuxDesktopProfile("sway", "tiling", TILING_CORNER_RADIUS, 0, True, session_type)
    if str(env.get("I3SOCK", "") or "").strip():
        return LinuxDesktopProfile("i3", "tiling", TILING_CORNER_RADIUS, 0, True, session_type)
    if str(env.get("BSPWM_SOCKET", "") or "").strip():
        return LinuxDesktopProfile("bspwm", "tiling", TILING_CORNER_RADIUS, 0, True, session_type)

    raw_desktop = _env_text(
        env,
        "XDG_CURRENT_DESKTOP",
        "XDG_SESSION_DESKTOP",
        "DESKTOP_SESSION",
        "XDG_CURRENT_SESSION",
    )
    tokens = _tokens(raw_desktop)
    desktop = next((token for token in tokens if token not in {"", "default"}), "unknown")

    if any(token in _TILING_TOKENS for token in tokens):
        return LinuxDesktopProfile(desktop, "tiling", TILING_CORNER_RADIUS, 0, True, session_type)

    # Ubuntu's GNOME session reports "ubuntu:GNOME"; token matching covers it.
    if any(token in _GTK_TOKENS for token in tokens) or any("gnome" in token for token in tokens):
        return LinuxDesktopProfile(desktop, "gtk", GTK_CORNER_RADIUS, 0, False, session_type)

    if any(token in _QT_TOKENS for token in tokens):
        return LinuxDesktopProfile(desktop, "qt", QT_CORNER_RADIUS, 0, False, session_type)

    return LinuxDesktopProfile(desktop, "default", DEFAULT_CORNER_RADIUS, 0, False, session_type)


def linux_corner_radius(environ: Mapping[str, str] | None = None) -> int:
    """Corner radius (px) for the active Linux DE/WM."""
    return detect_linux_desktop(environ).corner_radius


def linux_outer_shadow_margin(environ: Mapping[str, str] | None = None) -> int:
    """Outer shadow margin (px); tiling WMs must stay at zero."""
    return detect_linux_desktop(environ).outer_shadow_margin


def is_wayland_session(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return _session_type(env) == "wayland"
