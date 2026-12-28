from __future__ import annotations

import json
import os
import re
from pathlib import Path

from PySide6.QtGui import QColor, QGuiApplication

from zapret_zen.domain.models import DEFAULT_ACCENT_COLOR, ThemeDefinition
from zapret_zen.ui import design_system as _ds

LIGHT_THEMES = {"light", "light blue"}

SYSTEM_THEME = "system"
THEME_MODES = ("system", "light", "dark")
LEGACY_DARK_ALIASES = {"oled", "night"}

DEFAULT_ACCENT = DEFAULT_ACCENT_COLOR

_THEME_REGISTRY: dict[str, ThemeDefinition] = {}

BUILTIN_THEME_VERSION = 7

_BASE_ACCENT_PLACEHOLDERS = {
    "__ACCENT__",
    "__ACCENT_FG__",
    "__ACCENT_HOVER__",
    "__ACCENT_PRESSED__",
    "__ACCENT_SOFT__",
    "__ACCENT_SOFT_HOVER__",
    "__ACCENT_BORDER__",
    "__ACCENT_GLOW__",
    "__ACCENT_TEXT__",
    "__CLOSE_HOVER__",
    "__CLOSE_PRESSED__",
}


def _compute_builtin_themes() -> dict[str, ThemeDefinition]:
    defs = {
        "light": ThemeDefinition(
            id="light",
            name={"ru": "Светлая", "en": "Light"},
            is_light=True,
            stylesheet=_ds.render_stylesheet_template("light"),
        ),
        "light blue": ThemeDefinition(
            id="light blue",
            name={"ru": "Светло-синяя", "en": "Light Blue"},
            is_light=True,
            stylesheet=_ds.render_stylesheet_template("light blue"),
        ),
        "night": ThemeDefinition(
            id="night",
            name={"ru": "Ночная", "en": "Night"},
            is_light=False,
            stylesheet=_ds.render_stylesheet_template("night"),
        ),
        "dark": ThemeDefinition(
            id="dark",
            name={"ru": "Тёмная", "en": "Dark"},
            is_light=False,
            stylesheet=_ds.render_stylesheet_template("dark"),
        ),
    }
    return defs


def _normalize_theme(css: str, is_light: bool) -> str:
    builtins = _compute_builtin_themes()
    base_id = "light" if is_light else "dark"
    base = builtins.get(base_id)
    if base is None:
        return css

    base_css = base.stylesheet
    base_blocks = _extract_blocks(base_css)
    theme_blocks = _extract_blocks(css)

    missing = {s for s in base_blocks if s not in theme_blocks}
    if not missing:
        return css

    color_map: dict[str, str] = {}
    for sel in sorted(set(theme_blocks) & set(base_blocks)):
        t_block = theme_blocks[sel]
        # Never remap the accent placeholders from the builtin template.
        t_block = _strip_accent_placeholders(t_block)
        b_block = _strip_accent_placeholders(base_blocks[sel])
        t_colors = re.findall(r'#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?', t_block)
        b_colors = re.findall(r'#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?', b_block)
        if len(t_colors) == len(b_colors):
            for tc, bc in zip(t_colors, b_colors):
                if bc not in color_map:
                    color_map[bc] = tc

    missing_parts: list[str] = []
    for sel in sorted(missing):
        block = base_blocks[sel]
        result = block
        for bc, tc in sorted(color_map.items(), key=lambda x: -len(x[0])):
            result = result.replace(bc, tc)
        missing_parts.append(result)

    return css.rstrip() + "\n" + "\n".join(missing_parts)


def _strip_accent_placeholders(text: str) -> str:
    for placeholder in _BASE_ACCENT_PLACEHOLDERS:
        text = text.replace(placeholder, "")
    return text


def _extract_blocks(css: str) -> dict[str, str]:
    lines = css.splitlines()
    i = 0
    result: dict[str, str] = {}
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped and not stripped.startswith("/*") and stripped.endswith("{"):
            sel = stripped.rstrip(" {").strip()
            depth = 1
            block = [lines[i]]
            i += 1
            while i < len(lines) and depth > 0:
                block.append(lines[i])
                depth += lines[i].count("{") - lines[i].count("}")
                i += 1
            result[sel] = "\n".join(block)
        else:
            i += 1
    return result


def _qt_color_scheme() -> str | None:
    """Preferred color scheme reported by the running Qt application."""
    try:
        app = QGuiApplication.instance()
        if app is None:
            return None
        hints = app.styleHints()
        if hints is None:
            return None
        scheme = hints.colorScheme()
    except Exception:
        return None
    if scheme is None:
        return None
    name = str(getattr(scheme, "name", scheme)).lower()
    if "dark" in name:
        return "dark"
    if "light" in name:
        return "light"
    return None


def detect_system_color_scheme() -> str:
    """Resolve the operating system color scheme for the ``system`` theme."""
    scheme = _qt_color_scheme()
    if scheme is not None:
        return scheme
    gtk_theme = os.environ.get("GTK_THEME", "").lower()
    if "dark" in gtk_theme:
        return "dark"
    if "light" in gtk_theme:
        return "light"
    return "dark"


def resolve_theme(theme: str) -> str:
    """Map a stored theme value (including ``system``/legacy ids) to a theme id."""
    name = str(theme or "").strip().lower()
    if name in {"", SYSTEM_THEME}:
        return detect_system_color_scheme()
    if name == "oled":
        return "dark"
    return name


def load_theme_registry(themes_dir: Path | str | None) -> None:
    global _THEME_REGISTRY
    _THEME_REGISTRY.clear()
    td = Path(themes_dir) if themes_dir else None
    builtins = _compute_builtin_themes()
    if td is not None and td.is_dir():
        for json_path in sorted(td.glob("*.json")):
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
                tid = str(data.get("id", "") or "")
                if not tid or tid == "oled":
                    continue
                version = data.get("_builtin_version")
                if tid in builtins and (not isinstance(version, int) or version < BUILTIN_THEME_VERSION):
                    # Stale generated builtin (or one saved before the design
                    # system rewrite): refresh from the centralized tokens.
                    _THEME_REGISTRY[tid] = builtins[tid]
                    continue
                is_light = bool(data.get("is_light", False))
                css = str(data.get("stylesheet", "") or "")
                _THEME_REGISTRY[tid] = ThemeDefinition(
                    id=tid,
                    name=data.get("name", {}),
                    is_light=is_light,
                    stylesheet=_normalize_theme(css, is_light),
                )
            except Exception:
                continue
    for tid, theme_def in builtins.items():
        _THEME_REGISTRY.setdefault(tid, theme_def)
    if not _THEME_REGISTRY:
        _THEME_REGISTRY.update(builtins)


def _get_theme(theme_id: str) -> ThemeDefinition | None:
    if not _THEME_REGISTRY:
        load_theme_registry(None)
    key = resolve_theme(theme_id)
    return _THEME_REGISTRY.get(key) or _THEME_REGISTRY.get("light")


def list_available_themes(themes_dir: Path | str | None, language: str = "en") -> list[tuple[str, str]]:
    if not _THEME_REGISTRY:
        load_theme_registry(themes_dir)
    result = []
    for tid, theme in _THEME_REGISTRY.items():
        name = theme.name.get(language, theme.name.get("en", tid))
        result.append((tid, name))
    return result


def _builtin_theme_file_is_stale(path: Path) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return True
    version = data.get("_builtin_version")
    return not isinstance(version, int) or version < BUILTIN_THEME_VERSION


def ensure_theme_files(themes_dir: Path | str) -> None:
    td = Path(themes_dir)
    td.mkdir(parents=True, exist_ok=True)
    for tid, theme_def in _compute_builtin_themes().items():
        path = td / f"{tid.replace(' ', '_')}.json"
        if not path.exists() or _builtin_theme_file_is_stale(path):
            path.write_text(
                json.dumps({
                    "_builtin_version": BUILTIN_THEME_VERSION,
                    "id": theme_def.id,
                    "name": theme_def.name,
                    "is_light": theme_def.is_light,
                    "stylesheet": theme_def.stylesheet,
                }, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )


# --- Accent-based theme API -------------------------------------------------

ACCENT_PALETTE: list[str] = [
    "#3b82f6",  # blue
    "#7380ff",  # indigo
    "#8b5cf6",  # violet
    "#ec4899",  # pink
    "#ef4444",  # red
    "#f97316",  # orange
    "#eab308",  # yellow
    "#22c55e",  # green
    "#06b6d4",  # cyan
    "#bfc3c9",  # light gray
]


def accent_foreground(accent_hex: str) -> str:
    """Readable text color on top of an accent-colored surface."""
    return _ds.accent_foreground(accent_hex)


def lighten(hex_color: str, factor: float) -> str:
    return _ds.lighten(hex_color, factor)


def darken(hex_color: str, factor: float) -> str:
    return _ds.darken(hex_color, factor)


def _to_rgba(color: QColor, alpha: int) -> str:
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha})"


def generate_palette(accent_hex: str, mode: str) -> dict[str, str]:
    is_light = is_light_theme(mode)
    accent = _ds.normalize_hex(accent_hex)
    if is_light:
        on_top = accent
        on_bottom = darken(accent, 0.20)
        on_border = accent
        glow = accent
    else:
        on_top = lighten(accent, 0.10)
        on_bottom = accent
        on_border = lighten(accent, 0.15)
        glow = accent
    return {
        "on_top": on_top,
        "on_bottom": on_bottom,
        "on_border": on_border,
        "glow": glow,
    }


def is_light_theme(theme: str) -> bool:
    resolved = resolve_theme(theme)
    if resolved == "light":
        return True
    if resolved == "dark":
        return False
    td = _get_theme(resolved)
    return td.is_light if td else False


def resolve_design_tokens(theme: str, accent: str | None = None) -> _ds.DesignTokens:
    """Resolve the complete design token set for a theme/accent pair."""
    resolved = resolve_theme(theme)
    return _ds.resolve_tokens(resolved, accent)


def build_stylesheet(
    theme: str,
    chevron_icon: str = "",
    check_icon: str = "",
    accent: str | None = None,
) -> str:
    resolved = resolve_theme(theme)
    td = _get_theme(resolved)
    css = td.stylesheet if td else ""
    if not css:
        return ""
    accent_hex = _ds.normalize_hex(accent)
    tokens = _ds.resolve_tokens(
        resolved,
        accent_hex,
        check_icon=check_icon,
        combo_arrow=chevron_icon,
    )
    for placeholder, value in _ds.tokens_to_dict(tokens).items():
        css = css.replace(placeholder, value)

    # Light themes tint the outer chrome slightly with the chosen accent.
    tint_strength = float(_ds.base_palette(resolved).get("tint_strength", 0.0) or 0.0)
    if accent_hex and tint_strength > 0.0 and is_light_theme(resolved):
        c = QColor(accent_hex)
        white = 255.0
        tint = QColor(
            int(white * (1.0 - tint_strength) + c.red() * tint_strength),
            int(white * (1.0 - tint_strength) + c.green() * tint_strength),
            int(white * (1.0 - tint_strength) + c.blue() * tint_strength),
        )
        tint_name = tint.name()
        css += f"""
    #WindowShell {{
        background: {tint_name};
    }}
    #RootFrame {{
        background: {tint_name};
    }}
    #TitleBar {{
        background: {tint_name};
    }}
    #Sidebar, #SidebarHost {{
        background: {tint_name};
    }}
    #ContentSurface {{
        background: {tint_name};
    }}
    """
    return css


def build_application_palette(theme: str, accent: str | None = None):
    """QPalette for the selected theme/accent (prevents system blue leakage)."""
    return _ds.build_application_palette(resolve_theme(theme), accent)


def apply_application_theme(app, theme: str, accent: str | None = None) -> None:
    """Apply palette and Fusion style to the QApplication."""
    _ds.apply_application_theme(app, resolve_theme(theme), accent)
