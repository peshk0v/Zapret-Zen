"""Centralized visual design system for Zapret-Zen.

Every colour, surface, border, accent variant, control state, shadow/glow
value, and typography rule comes from this module.  ``theme.py`` keeps the
public theme registry API used by the rest of the application and renders
``build_stylesheet`` from the tokens defined here.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from zapret_zen.domain.models import DEFAULT_ACCENT_COLOR
from zapret_zen.ui import typography

# ---------------------------------------------------------------------------
# Base theme palettes (accent-independent)
# ---------------------------------------------------------------------------

_BASE_PALETTES: dict[str, dict[str, str | bool]] = {
    "light": {
        "is_light": True,
        "bg": "#f3f6fd",
        "content_bg": "#f4f7fc",
        "surface": "#ffffff",
        "surface_alt": "#f8fbff",
        "surface_hover": "#eef3fb",
        "surface_pressed": "#e4ebf6",
        "inset": "#eef4ff",
        "input_bg": "#ffffff",
        "border": "#d2ddeb",
        "border_strong": "#b3c2d8",
        "border_subtle": "#e1e9f4",
        "text": "#18233a",
        "text_muted": "#5f6e86",
        "text_subtle": "#8593a8",
        "text_disabled": "#9aa7b8",
        "hover_bg": "rgba(15, 23, 42, 0.045)",
        "pressed_bg": "rgba(15, 23, 42, 0.085)",
        "selected_neutral": "rgba(15, 23, 42, 0.07)",
        "disabled_bg": "rgba(15, 23, 42, 0.035)",
        "danger": "#dc2626",
        "danger_text": "#b42318",
        "danger_bg": "#fff5f5",
        "danger_border": "#f0b4b4",
        "warning": "#b45309",
        "error": "#dc2626",
        "shadow": "rgba(15, 23, 42, 0.16)",
        "close_alpha": 55,
        "close_pressed_alpha": 90,
        "tint_strength": 0.08,
    },
    "light blue": {
        "is_light": True,
        "bg": "#edf6ff",
        "content_bg": "#e9f3ff",
        "surface": "#fbfdff",
        "surface_alt": "#f2f8ff",
        "surface_hover": "#e3f0ff",
        "surface_pressed": "#d6e8ff",
        "inset": "#e3f0ff",
        "input_bg": "#f7fbff",
        "border": "#bfd4f3",
        "border_strong": "#9dbbe6",
        "border_subtle": "#d4e3f6",
        "text": "#16243b",
        "text_muted": "#55688a",
        "text_subtle": "#7e8fae",
        "text_disabled": "#95a4bd",
        "hover_bg": "rgba(15, 23, 42, 0.045)",
        "pressed_bg": "rgba(15, 23, 42, 0.085)",
        "selected_neutral": "rgba(15, 23, 42, 0.07)",
        "disabled_bg": "rgba(15, 23, 42, 0.035)",
        "danger": "#dc2626",
        "danger_text": "#b42318",
        "danger_bg": "#fff5f5",
        "danger_border": "#f0b4b4",
        "warning": "#b45309",
        "error": "#dc2626",
        "shadow": "rgba(15, 23, 42, 0.16)",
        "close_alpha": 55,
        "close_pressed_alpha": 90,
        "tint_strength": 0.06,
    },
    "night": {
        "is_light": False,
        "bg": "#101726",
        "content_bg": "#0f1624",
        "surface": "#141f32",
        "surface_alt": "#172238",
        "surface_hover": "#1c2a44",
        "surface_pressed": "#223250",
        "inset": "#111a2b",
        "input_bg": "#111a2b",
        "border": "#26324a",
        "border_strong": "#3a4d73",
        "border_subtle": "#1c2740",
        "text": "#dbe3f2",
        "text_muted": "#93a4c4",
        "text_subtle": "#6f809f",
        "text_disabled": "#556582",
        "hover_bg": "rgba(148, 163, 184, 0.09)",
        "pressed_bg": "rgba(148, 163, 184, 0.15)",
        "selected_neutral": "rgba(148, 163, 184, 0.14)",
        "disabled_bg": "rgba(148, 163, 184, 0.05)",
        "danger": "#f87171",
        "danger_text": "#ffd9dd",
        "danger_bg": "#1b171d",
        "danger_border": "#7f3b43",
        "warning": "#fbbf24",
        "error": "#f87171",
        "shadow": "rgba(0, 0, 0, 0.45)",
        "close_alpha": 105,
        "close_pressed_alpha": 165,
        "tint_strength": 0.0,
    },
    "dark": {
        "is_light": False,
        "bg": "#181a1d",
        "content_bg": "#15171a",
        "surface": "#1a1c20",
        "surface_alt": "#1e2126",
        "surface_hover": "#252930",
        "surface_pressed": "#2d323a",
        "inset": "#131518",
        "input_bg": "#14161a",
        "border": "#2f343c",
        "border_strong": "#454c57",
        "border_subtle": "#23272d",
        "text": "#dde2ea",
        "text_muted": "#929cad",
        "text_subtle": "#727c8c",
        "text_disabled": "#59616e",
        "hover_bg": "rgba(255, 255, 255, 0.055)",
        "pressed_bg": "rgba(255, 255, 255, 0.10)",
        "selected_neutral": "rgba(255, 255, 255, 0.09)",
        "disabled_bg": "rgba(255, 255, 255, 0.025)",
        "danger": "#f87171",
        "danger_text": "#ffd9dd",
        "danger_bg": "#1b171b",
        "danger_border": "#7f3b43",
        "warning": "#fbbf24",
        "error": "#f87171",
        "shadow": "rgba(0, 0, 0, 0.50)",
        "close_alpha": 105,
        "close_pressed_alpha": 165,
        "tint_strength": 0.0,
    },
}


def base_palette(theme: str) -> dict[str, str | bool]:
    key = str(theme or "").strip().lower()
    if key in _BASE_PALETTES:
        return dict(_BASE_PALETTES[key])
    return dict(_BASE_PALETTES["dark"])


# ---------------------------------------------------------------------------
# Colour helpers
# ---------------------------------------------------------------------------


def normalize_hex(value: str | None, fallback: str = DEFAULT_ACCENT_COLOR) -> str:
    color = QColor(str(value or "").strip())
    if not color.isValid():
        color = QColor(fallback)
    if not color.isValid():
        color = QColor("#bfc3c9")
    return color.name(QColor.NameFormat.HexRgb)


def lighten(hex_color: str, factor: float) -> str:
    c = QColor(hex_color)
    if not c.isValid():
        return hex_color
    h = c.hueF()
    s = c.saturationF()
    l = min(1.0, c.lightnessF() + (1.0 - c.lightnessF()) * factor)
    result = QColor()
    result.setHslF(h, s, l)
    return result.name(QColor.NameFormat.HexRgb)


def darken(hex_color: str, factor: float) -> str:
    c = QColor(hex_color)
    if not c.isValid():
        return hex_color
    h = c.hueF()
    s = c.saturationF()
    l = max(0.0, c.lightnessF() * (1.0 - factor))
    result = QColor()
    result.setHslF(h, s, l)
    return result.name(QColor.NameFormat.HexRgb)


def _mix(first: str, second: str, amount: float) -> str:
    a = QColor(first)
    b = QColor(second)
    if not a.isValid():
        a = b
    if not b.isValid():
        b = a
    ratio = max(0.0, min(1.0, float(amount)))
    return QColor(
        int(round(a.red() * (1.0 - ratio) + b.red() * ratio)),
        int(round(a.green() * (1.0 - ratio) + b.green() * ratio)),
        int(round(a.blue() * (1.0 - ratio) + b.blue() * ratio)),
    ).name(QColor.NameFormat.HexRgb)


def _rgba(hex_or_color: str | QColor, alpha: int) -> str:
    c = QColor(hex_or_color) if not isinstance(hex_or_color, QColor) else QColor(hex_or_color)
    if not c.isValid():
        c = QColor(DEFAULT_ACCENT_COLOR)
    a = max(0, min(255, int(alpha)))
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {a})"


def _relative_luminance(color: QColor) -> float:
    channels = (color.redF(), color.greenF(), color.blueF())

    def _linear(channel: float) -> float:
        if channel <= 0.03928:
            return channel / 12.92
        return ((channel + 0.055) / 1.055) ** 2.4

    red, green, blue = (_linear(value) for value in channels)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def accent_foreground(accent_hex: str) -> str:
    """Readable text colour on top of an accent-coloured surface."""
    color = QColor(str(accent_hex or ""))
    if not color.isValid():
        color = QColor(DEFAULT_ACCENT_COLOR)
    luminance = _relative_luminance(color)
    # The threshold keeps white text on saturated blues/reds while switching
    # to dark text for light/gray/orange/yellow accents (all >= 3:1 contrast).
    return "#142033" if luminance > 0.32 else "#ffffff"


def _contrast_ratio(first: str, second: str) -> float:
    l1 = _relative_luminance(QColor(first))
    l2 = _relative_luminance(QColor(second))
    high = max(l1, l2)
    low = min(l1, l2)
    return (high + 0.05) / (low + 0.05)


def readable_accent_text(accent_hex: str, background_hex: str, is_light: bool) -> str:
    """Return an accent-tinted text colour readable on the theme background.

    Status text and accent-coloured labels need at least WCAG AA contrast;
    very light accents on light themes (gray, yellow, green) are blended
    toward the theme foreground until readable instead of becoming faint.
    """
    accent = normalize_hex(accent_hex)
    background = normalize_hex(background_hex, "#181a1d")
    if _contrast_ratio(accent, background) >= 4.5:
        return accent
    target = "#0f172a" if is_light else "#ffffff"
    for step in range(1, 11):
        candidate = _mix(accent, target, step * 0.1)
        if _contrast_ratio(candidate, background) >= 4.5:
            return candidate
    return target


# ---------------------------------------------------------------------------
# Resolved design tokens
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DesignTokens:
    theme_id: str
    is_light: bool
    accent: str
    accent_fg: str
    accent_hover: str
    accent_pressed: str
    accent_soft: str
    accent_soft_hover: str
    accent_border: str
    accent_glow: str
    accent_text: str
    bg: str
    content_bg: str
    surface: str
    surface_alt: str
    surface_hover: str
    surface_pressed: str
    inset: str
    input_bg: str
    border: str
    border_strong: str
    border_subtle: str
    text: str
    text_muted: str
    text_subtle: str
    text_disabled: str
    hover_bg: str
    pressed_bg: str
    selected_neutral: str
    disabled_bg: str
    danger: str
    danger_text: str
    danger_bg: str
    danger_border: str
    warning: str
    error: str
    shadow: str
    close_hover: str
    close_pressed: str
    check_icon: str
    combo_arrow: str
    font_body: str
    font_heading: str


def resolve_tokens(
    theme: str,
    accent: str | None = None,
    *,
    check_icon: str = "",
    combo_arrow: str = "",
) -> DesignTokens:
    base = base_palette(theme)
    is_light = bool(base["is_light"])
    accent_hex = normalize_hex(accent)
    accent_color = QColor(accent_hex)
    accent_fg = accent_foreground(accent_hex)

    # IMPORTANT: The accent colour is used as-is.  Previously dark themes
    # darkened the accent to 35% and still picked the foreground from the
    # original bright accent; with the gray palette that produced gray-on-gray
    # unreadable selected buttons.  Deriving all variants from the actual
    # accent keeps every palette consistent, including gray.
    if is_light:
        accent_hover = darken(accent_hex, 0.08)
        accent_pressed = darken(accent_hex, 0.16)
        accent_soft = _rgba(accent_color, 28)
        accent_soft_hover = _rgba(accent_color, 46)
        accent_border = _rgba(accent_color, 150)
        accent_glow = _rgba(accent_color, 70)
        accent_text = readable_accent_text(accent_hex, str(base["content_bg"]), True)
    else:
        accent_hover = lighten(accent_hex, 0.12)
        accent_pressed = darken(accent_hex, 0.14)
        accent_soft = _rgba(accent_color, 34)
        accent_soft_hover = _rgba(accent_color, 54)
        accent_border = _rgba(accent_color, 170)
        accent_glow = _rgba(accent_color, 95)
        accent_text = readable_accent_text(accent_hex, str(base["content_bg"]), False)

    close_alpha = int(base["close_alpha"])
    close_pressed_alpha = int(base["close_pressed_alpha"])

    arrow_rule = "image: none;"
    if combo_arrow:
        arrow_rule = f'image: url("{combo_arrow.replace(chr(92), "/")}");'
    check_rule = "image: none;"
    if check_icon:
        check_rule = f'image: url("{check_icon.replace(chr(92), "/")}");'

    return DesignTokens(
        theme_id=str(theme or "dark"),
        is_light=is_light,
        accent=accent_hex,
        accent_fg=accent_fg,
        accent_hover=accent_hover,
        accent_pressed=accent_pressed,
        accent_soft=accent_soft,
        accent_soft_hover=accent_soft_hover,
        accent_border=accent_border,
        accent_glow=accent_glow,
        accent_text=accent_text,
        bg=str(base["bg"]),
        content_bg=str(base["content_bg"]),
        surface=str(base["surface"]),
        surface_alt=str(base["surface_alt"]),
        surface_hover=str(base["surface_hover"]),
        surface_pressed=str(base["surface_pressed"]),
        inset=str(base["inset"]),
        input_bg=str(base["input_bg"]),
        border=str(base["border"]),
        border_strong=str(base["border_strong"]),
        border_subtle=str(base["border_subtle"]),
        text=str(base["text"]),
        text_muted=str(base["text_muted"]),
        text_subtle=str(base["text_subtle"]),
        text_disabled=str(base["text_disabled"]),
        hover_bg=str(base["hover_bg"]),
        pressed_bg=str(base["pressed_bg"]),
        selected_neutral=str(base["selected_neutral"]),
        disabled_bg=str(base["disabled_bg"]),
        danger=str(base["danger"]),
        danger_text=str(base["danger_text"]),
        danger_bg=str(base["danger_bg"]),
        danger_border=str(base["danger_border"]),
        warning=str(base["warning"]),
        error=str(base["error"]),
        shadow=str(base["shadow"]),
        close_hover=_rgba(accent_color, close_alpha),
        close_pressed=_rgba(accent_color, close_pressed_alpha),
        check_icon=check_rule,
        combo_arrow=arrow_rule,
        font_body=typography.BODY_FONT_STACK,
        font_heading=typography.HEADING_FONT_STACK,
    )


def tokens_to_dict(tokens: DesignTokens) -> dict[str, str]:
    result: dict[str, str] = {}
    for field_name in DesignTokens.__dataclass_fields__:
        value = getattr(tokens, field_name)
        if isinstance(value, bool):
            continue
        result[f"__{field_name.upper()}__"] = str(value)
    result["__TINT_STRENGTH__"] = str(base_palette(tokens.theme_id).get("tint_strength", 0.0))
    return result


# ---------------------------------------------------------------------------
# Stylesheet template.  All colours come from DesignTokens placeholders.
# ---------------------------------------------------------------------------

_STYLE_TEMPLATE = r"""
QWidget {
    color: __TEXT__;
    font-family: __FONT_BODY__;
    font-size: 10pt;
}
QWidget:disabled {
    color: __TEXT_DISABLED__;
}
QLabel {
    background: transparent;
}
#WindowShell {
    background: __BG__;
}
QStackedWidget, QStackedWidget > QWidget, QWidget#PagesShell, QStackedWidget#PagesStack {
    background: transparent;
}
QWidget[class="pageRoot"], QWidget[class="pageCanvas"], QWidget#PagesHost {
    background: transparent;
}
#RootFrame {
    background: __BG__;
    border: none;
    border-radius: 0px;
}
#TitleBar {
    background: __BG__;
    border: none;
}
#Sidebar, #SidebarHost {
    background: __BG__;
}
#Content {
    background: transparent;
    border: none;
}
#ContentSurface {
    background: __CONTENT_BG__;
    border-top: 1px solid __BORDER__;
    border-left: 1px solid __BORDER__;
    border-top-left-radius: 18px;
    border-top-right-radius: 0px;
    border-bottom-left-radius: 0px;
    border-bottom-right-radius: 16px;
}

QDialog#AppDialogWindow, QDialog#AdvancedSettingsWindow {
    background: transparent;
    border: none;
}
#DialogRoot {
    background: __SURFACE__;
    border: 1px solid __BORDER__;
    border-radius: 12px;
}
#DialogTitleBar {
    background: transparent;
    border: none;
}
#DialogBody {
    background: transparent;
}
#DialogPrimaryButton {
    background: __ACCENT__;
    color: __ACCENT_FG__;
    border: 1px solid __ACCENT__;
    border-radius: 8px;
    padding: 8px 18px;
    font-weight: 600;
}
#DialogPrimaryButton:hover {
    background: __ACCENT_HOVER__;
    border: 1px solid __ACCENT_HOVER__;
}
#DialogPrimaryButton:pressed {
    background: __ACCENT_PRESSED__;
    border: 1px solid __ACCENT_PRESSED__;
}
#DialogSecondaryButton {
    background: transparent;
    color: __TEXT__;
    border: 1px solid __BORDER__;
    border-radius: 8px;
    padding: 8px 18px;
}
#DialogSecondaryButton:hover {
    background: __HOVER_BG__;
    border: 1px solid __BORDER_STRONG__;
}

#SettingsScroll, #SettingsScroll QWidget#qt_scrollarea_viewport, #SettingsCanvas, #SettingsStack {
    background: transparent;
    border: none;
}
QFrame[class="settingsSection"] {
    background: transparent;
    border: none;
    border-radius: 12px;
}
QLabel[class="settingsPageTitle"] {
    font-family: __FONT_HEADING__;
    font-size: 16pt;
    font-weight: 700;
    color: __TEXT__;
    background: transparent;
}
QLabel[class="settingsPageSubtitle"] {
    color: __TEXT_MUTED__;
    font-size: 10pt;
    background: transparent;
}
QLabel[class="settingsSectionTitle"] {
    font-family: __FONT_HEADING__;
    font-size: 11pt;
    font-weight: 700;
    color: __TEXT__;
    background: transparent;
}
QLabel[class="settingsFieldLabel"] {
    color: __TEXT__;
    font-size: 9.5pt;
    font-weight: 600;
    background: transparent;
}
QLabel[class="settingsHint"] {
    color: __TEXT_MUTED__;
    font-size: 9pt;
    background: transparent;
}
QLabel[class="settingsMeta"] {
    color: __TEXT_SUBTLE__;
    font-size: 9pt;
    background: transparent;
}
QLabel[class="settingsComponentTitle"] {
    font-family: __FONT_HEADING__;
    font-size: 11pt;
    font-weight: 600;
    color: __TEXT__;
    background: transparent;
}
QLabel[class="fieldError"] {
    color: __ERROR__;
    font-size: 9pt;
    background: transparent;
}
QFrame[class="settingsComponentStatus"] {
    background: transparent;
    border: none;
}
QScrollArea#AdvancedSettingsScroll,
QScrollArea#AdvancedSettingsScroll > QWidget#qt_scrollarea_viewport,
QWidget#AdvancedSettingsCanvas,
QScrollArea#SettingsScroll,
QScrollArea#SettingsScroll > QWidget#qt_scrollarea_viewport,
QWidget#SettingsCanvas,
QStackedWidget#SettingsStack {
    background: transparent;
    border: none;
}
#SettingsDivider {
    background: __BORDER__;
    border: none;
    max-height: 1px;
}
#LoadingOverlay {
    background: __TINT_STRENGTH__;
}
#LoadingOverlay {
    background: rgba(9, 13, 22, 0.42);
}
#LoadingCard {
    background: __SURFACE__;
    border: 1px solid __BORDER_STRONG__;
    border-radius: 12px;
}

/* Cards and panels of the other application pages.  The Dashboard itself
   intentionally uses no cards. */
QFrame[class="card"], QFrame[class="modBadge"], QFrame[class="modHero"],
QFrame[class="modCard"], QFrame[class="modIconWrap"] {
    background: __SURFACE__;
    border: 1px solid __BORDER__;
    border-radius: 14px;
}
QLabel[class="title"], QLabel[class="cardTitle"], QLabel[class="groupTitle"],
QLabel[class="heading"] {
    font-family: __FONT_HEADING__;
    font-weight: 700;
    color: __TEXT__;
}
QLabel[class="title"] {
    font-size: 13pt;
}
QLabel[class="cardTitle"] {
    font-size: 11pt;
}
QLabel[class="groupTitle"] {
    font-size: 10pt;
}
#DashboardTitle {
    padding: 0px;
    margin: 0px;
}
#DashboardPowerBlock, #DashboardStatusPanel, #DashboardRoot {
    background: transparent;
    border: none;
}
QLabel[class="muted"] {
    color: __TEXT_MUTED__;
}
QLabel[class="betaBadge"] {
    background: __ACCENT_SOFT__;
    border: 1px solid __ACCENT_BORDER__;
    color: __ACCENT_TEXT__;
    border-radius: 8px;
    padding: 1px 7px;
    font-family: __FONT_HEADING__;
    font-size: 7.5pt;
    font-weight: 700;
}
QLabel[class="modHint"] {
    color: __TEXT_MUTED__;
}
QLabel[class="modBody"] {
    color: __TEXT__;
    line-height: 1.3em;
}
QLabel[class="modState"], QLabel[class="modMeta"] {
    color: __TEXT__;
    background: __INSET__;
    border: 1px solid __BORDER__;
    border-radius: 10px;
    padding: 6px 12px;
    font-weight: 600;
}
QLabel[class="modState"][state="enabled"] {
    background: __ACCENT_SOFT__;
    border: 1px solid __ACCENT_BORDER__;
    color: __ACCENT_TEXT__;
}
QLabel[class="modState"][state="installed"] {
    background: __ACCENT_SOFT__;
    border: 1px solid __ACCENT_BORDER__;
    color: __ACCENT_TEXT__;
}
QLabel[class="modState"][state="not installed"] {
    background: __INSET__;
    border: 1px solid __BORDER__;
    color: __TEXT_MUTED__;
}
#ModsScroll, #ModsCanvas, #ComponentsScroll, #ComponentsCanvas {
    background: transparent;
    border: none;
}
#ComponentsScroll QScrollBar, #ComponentsCanvas QScrollBar,
#ComponentsScroll QWidget#qt_scrollarea_viewport,
#ComponentsCanvas QWidget#qt_scrollarea_viewport {
    background: transparent;
    border: none;
}

/* Navigation and window controls */
QToolButton[class="nav"] {
    min-width: 48px;
    min-height: 48px;
    max-width: 48px;
    max-height: 48px;
    border-radius: 10px;
    border: 1px solid transparent;
    background: transparent;
    padding: 0px;
    margin: 0px;
}
QToolButton[class="nav"]:hover {
    background: __HOVER_BG__;
    border: 1px solid __BORDER__;
}
QToolButton[class="nav"]:checked {
    background: __ACCENT_SOFT__;
    border: 1px solid __ACCENT_BORDER__;
}
QToolButton[class="nav"]:focus {
    border: 1px solid __ACCENT__;
}
QToolButton[class="window"] {
    min-width: 34px;
    max-width: 34px;
    min-height: 34px;
    max-height: 34px;
    border-radius: 17px;
    border: none;
    background: transparent;
    padding: 0px;
    margin: 0px;
}
QToolButton[class="window"][role="min"],
QToolButton[class="window"][role="close"] {
    border: none;
    background: transparent;
    padding: 0px;
    margin: 0px;
}
QToolButton[class="window"][role="close"] {
    border: none;
    background: transparent;
    padding: 0px;
    margin: 0px;
}
QToolButton[class="window"]:hover,
QToolButton[class="window"][role="close"]:hover {
    border: none;
    background: transparent;
}
QToolButton[class="window"][role="close"]:pressed {
    border: none;
    background: transparent;
}
QToolButton[class="window"]:focus {
    border: none;
}
QToolButton[class="window"][role="close"],
QToolButton[class="window"][role="close"]:focus {
    border: none;
    background: transparent;
}
QToolButton[class="action"] {
    min-width: 26px;
    min-height: 26px;
    max-width: 26px;
    max-height: 26px;
    border: none;
    border-radius: 8px;
    background: transparent;
    padding: 0;
    margin: 0;
}
QToolButton[class="action"]:hover {
    background: __HOVER_BG__;
}
QToolButton[class="action"]::menu-indicator {
    image: none;
    width: 0px;
    height: 0px;
}

/* Buttons */
QPushButton, QToolButton {
    background: __SURFACE_ALT__;
    color: __TEXT__;
    border: 1px solid __BORDER__;
    border-radius: 8px;
    padding: 7px 12px;
}
QPushButton:hover, QToolButton:hover {
    background: __SURFACE_HOVER__;
    border: 1px solid __BORDER_STRONG__;
}
QPushButton:pressed, QToolButton:pressed {
    background: __SURFACE_PRESSED__;
}
QPushButton:focus, QToolButton:focus {
    border: 1px solid __ACCENT__;
}
QPushButton:disabled, QToolButton:disabled {
    background: __DISABLED_BG__;
    color: __TEXT_DISABLED__;
    border: 1px solid __BORDER_SUBTLE__;
}
QPushButton[class="primary"] {
    background: __ACCENT__;
    border: 1px solid __ACCENT__;
    color: __ACCENT_FG__;
    font-weight: 700;
}
QPushButton[class="primary"]:hover {
    background: __ACCENT_HOVER__;
    border: 1px solid __ACCENT_HOVER__;
    color: __ACCENT_FG__;
}
QPushButton[class="primary"]:pressed {
    background: __ACCENT_PRESSED__;
    border: 1px solid __ACCENT_PRESSED__;
    color: __ACCENT_FG__;
}
QPushButton[class="primary"]:focus {
    border: 2px solid __ACCENT_HOVER__;
}
QPushButton[class="primary"]:disabled {
    background: __DISABLED_BG__;
    color: __TEXT_DISABLED__;
    border: 1px solid __BORDER_SUBTLE__;
}
QPushButton[class="danger"] {
    background: __DANGER_BG__;
    border: 1px solid __DANGER_BORDER__;
    color: __DANGER_TEXT__;
    font-weight: 700;
}
QPushButton[class="danger"]:hover {
    background: __DANGER_BORDER__;
    color: __ACCENT_FG__;
}
QFrame[class="fileModeCard"] {
    background: __SURFACE_ALT__;
    border: 1px solid __BORDER__;
    border-radius: 12px;
}
QFrame[class="fileModeCard"][hovered="true"] {
    background: __SURFACE_HOVER__;
    border: 1px solid __ACCENT_BORDER__;
}

/* Power button (custom painted, QSS carries geometry only) */
QToolButton[class="power"] {
    min-width: 132px;
    min-height: 132px;
    max-width: 132px;
    max-height: 132px;
    border-radius: 66px;
    background: transparent;
    border: none;
    padding: 0px;
}

/* Tabs, segmented controls */
QTabWidget::pane {
    background: transparent;
    border: none;
}
QTabBar::tab {
    background: __INSET__;
    border: 1px solid __BORDER__;
    border-radius: 7px;
    padding: 6px 14px;
    margin-right: 4px;
    color: __TEXT_MUTED__;
    font-family: __FONT_BODY__;
}
QTabBar::tab:selected {
    background: __ACCENT__;
    border-color: __ACCENT__;
    color: __ACCENT_FG__;
}
QTabBar::tab:selected:hover {
    background: __ACCENT_HOVER__;
    border-color: __ACCENT_HOVER__;
    color: __ACCENT_FG__;
}
QTabBar::tab:hover:!selected {
    background: __HOVER_BG__;
    color: __TEXT__;
}
QTabBar::scroller, QTabBar::tear, QTabBar::left-button, QTabBar::right-button {
    background: transparent;
    border: none;
    margin: 0px;
    padding: 0px;
}
QTabBar::close-button {
    margin: 0px;
}
QPushButton[class="settingsSegment"] {
    background: __INSET__;
    border: 1px solid __BORDER__;
    border-radius: 7px;
    color: __TEXT_MUTED__;
    font-size: 9pt;
    padding: 4px 12px;
    margin: 0px;
}
QPushButton[class="settingsSegment"]:hover {
    background: __HOVER_BG__;
    color: __TEXT__;
}
QPushButton[class="settingsSegment"]:checked {
    background: __ACCENT__;
    color: __ACCENT_FG__;
    border: 1px solid __ACCENT__;
}
QPushButton[class="settingsSegment"]:checked:hover {
    background: __ACCENT_HOVER__;
    border: 1px solid __ACCENT_HOVER__;
    color: __ACCENT_FG__;
}
QPushButton[class="settingsSegment"]:focus {
    border: 1px solid __ACCENT__;
}
QPushButton[class="settingsSegment"]:disabled {
    background: __DISABLED_BG__;
    border: 1px solid __BORDER_SUBTLE__;
    color: __TEXT_DISABLED__;
}
QPushButton[class="settingsSegment"]:checked:disabled {
    background: __DISABLED_BG__;
    border: 1px solid __BORDER_STRONG__;
    color: __TEXT_DISABLED__;
}
QPushButton[class="accentSwatch"] {
    background: __SURFACE_ALT__;
    border-radius: 8px;
    border: 2px solid __BORDER__;
    padding: 0px;
}
QPushButton[class="accentSwatch"]:hover {
    border: 2px solid __ACCENT__;
}
QPushButton[class="accentSwatch"]:checked {
    border: 3px solid __TEXT__;
}
QPushButton[class="accentSwatch"]:focus {
    border: 2px solid __ACCENT__;
}

/* Inputs */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTextEdit, QPlainTextEdit,
QTableWidget, QDateTimeEdit {
    background: __INPUT_BG__;
    color: __TEXT__;
    border: 1px solid __BORDER__;
    border-radius: 8px;
    padding: 6px;
    selection-background-color: __ACCENT__;
    selection-color: __ACCENT_FG__;
}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover,
QTextEdit:hover, QPlainTextEdit:hover {
    border: 1px solid __BORDER_STRONG__;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QTextEdit:focus, QPlainTextEdit:focus, QTableWidget:focus {
    border: 1px solid __ACCENT__;
}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled,
QTextEdit:disabled, QPlainTextEdit:disabled {
    background: __DISABLED_BG__;
    color: __TEXT_DISABLED__;
    border: 1px solid __BORDER_SUBTLE__;
}
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 22px;
    border: none;
    background: transparent;
}
QComboBox::down-arrow {
    width: 12px;
    height: 12px;
    __COMBO_ARROW__
}
QComboBox QAbstractItemView {
    background: __SURFACE__;
    color: __TEXT__;
    border: 1px solid __BORDER__;
    border-radius: 8px;
    padding: 4px;
    outline: none;
    selection-background-color: __ACCENT__;
    selection-color: __ACCENT_FG__;
}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {
    background: transparent;
    border: none;
    width: 16px;
}
QAbstractSpinBox::up-arrow {
    __COMBO_ARROW__
}
QAbstractSpinBox::down-arrow {
    __COMBO_ARROW__
}

/* Checkboxes and radio buttons */
QCheckBox, QRadioButton {
    background: transparent;
    spacing: 8px;
    padding: 2px 0;
    color: __TEXT__;
}
QCheckBox:disabled, QRadioButton:disabled {
    color: __TEXT_DISABLED__;
}
QCheckBox::indicator, QRadioButton::indicator {
    width: 16px;
    height: 16px;
    border: 1px solid __BORDER_STRONG__;
    background: __INPUT_BG__;
}
QCheckBox::indicator {
    border-radius: 4px;
}
QRadioButton::indicator {
    border-radius: 8px;
}
QCheckBox::indicator:unchecked:hover, QRadioButton::indicator:unchecked:hover {
    background: __HOVER_BG__;
    border: 1px solid __ACCENT_BORDER__;
}
QCheckBox::indicator:checked {
    border: 1px solid __ACCENT__;
    background: __ACCENT__;
    __CHECK_ICON__
}
QRadioButton::indicator:checked {
    border: 5px solid __ACCENT__;
    background: __ACCENT_FG__;
}
QCheckBox::indicator:focus, QRadioButton::indicator:focus {
    border: 1px solid __ACCENT__;
}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {
    background: __DISABLED_BG__;
    border: 1px solid __BORDER_SUBTLE__;
}
QCheckBox::indicator:checked:disabled, QRadioButton::indicator:checked:disabled {
    border: 4px solid __TEXT_DISABLED__;
    background: __DISABLED_BG__;
}

/* Sliders -- styled centrally so Qt/Fusion default blue never leaks in. */
QSlider {
    background: transparent;
    min-height: 20px;
}
QSlider::groove:horizontal {
    height: 4px;
    background: __BORDER__;
    border: none;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: __ACCENT__;
    border-radius: 2px;
}
QSlider::add-page:horizontal {
    background: __BORDER__;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    width: 12px;
    height: 12px;
    margin: -5px 0px;
    background: __ACCENT__;
    border: 2px solid __INPUT_BG__;
    border-radius: 8px;
}
QSlider::handle:horizontal:hover {
    background: __ACCENT_HOVER__;
    border: 2px solid __ACCENT_GLOW__;
}
QSlider::handle:horizontal:pressed {
    background: __ACCENT_PRESSED__;
}
QSlider::handle:horizontal:focus {
    border: 2px solid __ACCENT__;
}
QSlider::groove:vertical {
    width: 4px;
    background: __BORDER__;
    border: none;
    border-radius: 2px;
}
QSlider::sub-page:vertical {
    background: __BORDER__;
    border-radius: 2px;
}
QSlider::add-page:vertical {
    background: __ACCENT__;
    border-radius: 2px;
}
QSlider::handle:vertical {
    width: 12px;
    height: 12px;
    margin: 0px -5px;
    background: __ACCENT__;
    border: 2px solid __INPUT_BG__;
    border-radius: 8px;
}
QSlider::handle:vertical:hover {
    background: __ACCENT_HOVER__;
}
QSlider::handle:disabled, QSlider::sub-page:disabled, QSlider::add-page:disabled {
    background: __TEXT_DISABLED__;
    border-color: __BORDER_SUBTLE__;
}

/* Progress bars */
QProgressBar {
    background: __INSET__;
    border: 1px solid __BORDER__;
    border-radius: 7px;
    padding: 0px;
    color: __TEXT__;
    text-align: center;
}
QProgressBar::chunk {
    background: __ACCENT__;
    border-radius: 6px;
}

/* Lists, tables, menus */
QListWidget {
    background: __SURFACE__;
    border: 1px solid __BORDER__;
    border-radius: 10px;
    padding: 6px;
    outline: none;
}
QListWidget::item {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 8px;
    margin: 2px 0;
    color: __TEXT__;
}
QListWidget::item:selected {
    background: __ACCENT_SOFT__;
    border: 1px solid __ACCENT_BORDER__;
    color: __TEXT__;
}
QListWidget::item:hover {
    background: __HOVER_BG__;
}
QListWidget::item:disabled {
    color: __TEXT_DISABLED__;
}
QHeaderView::section {
    background: __INSET__;
    color: __TEXT__;
    border: none;
    padding: 6px;
    font-family: __FONT_BODY__;
}
QTableWidget {
    gridline-color: __BORDER__;
}
QMenu {
    background: __SURFACE__;
    color: __TEXT__;
    border: 1px solid __BORDER__;
    border-radius: 8px;
    padding: 6px;
}
QMenu::item {
    padding: 7px 10px;
    border-radius: 5px;
    color: __TEXT__;
}
QMenu::item:selected {
    background: __ACCENT_SOFT__;
    color: __TEXT__;
}
QMenu::item:disabled {
    color: __TEXT_DISABLED__;
}
QMenu::separator {
    height: 1px;
    background: __BORDER__;
    margin: 4px 6px;
}
QToolTip {
    background: __SURFACE__;
    color: __TEXT__;
    border: 1px solid __BORDER_STRONG__;
    padding: 4px 6px;
    font-family: __FONT_BODY__;
}

/* Scrollbars (existing transparent overlay style) */
QScrollBar:vertical {
    background: transparent;
    border: none;
    width: 0px;
    margin: 0px;
}
QScrollBar::groove:vertical {
    background: transparent;
    border: none;
    margin: 0px;
}
QScrollBar::handle:vertical {
    background: transparent;
    min-height: 34px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: transparent;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QScrollBar:horizontal {
    background: transparent;
    border: none;
    height: 0px;
    margin: 0px;
}
QScrollBar::groove:horizontal {
    background: transparent;
    border: none;
    margin: 0px;
}
QScrollBar::handle:horizontal {
    background: transparent;
    min-width: 34px;
    border-radius: 4px;
}
QScrollBar::handle:horizontal:hover {
    background: transparent;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: transparent;
}
QListWidget#FilesList, QListWidget#FilesList::viewport,
QListWidget#ModFilesList, QListWidget#ModFilesList::viewport {
    background: transparent;
    border: none;
}
QListWidget#FilesList {
    padding: 0px;
}
QListWidget#ModFilesList {
    padding: 4px;
    border: 1px solid __BORDER__;
    border-radius: 10px;
}
QListWidget#FilesList::item,
QListWidget#ModFilesList::item {
    margin: 0px 0px 8px 0px;
}
QListWidget#FilesList::item:selected,
QListWidget#ModFilesList::item:selected {
    color: __TEXT__;
}
QListWidget#FilesList QScrollBar:vertical,
QListWidget#ModFilesList QScrollBar:vertical,
QTextEdit#FileEditor QScrollBar:vertical {
    background: transparent;
    border: none;
    width: 0px;
    margin: 0px;
}
QListWidget#FilesList QScrollBar::handle:vertical,
QListWidget#ModFilesList QScrollBar::handle:vertical,
QTextEdit#FileEditor QScrollBar::handle:vertical {
    background: transparent;
    min-height: 40px;
    border-radius: 4px;
}
QListWidget#FilesList QScrollBar:horizontal,
QListWidget#ModFilesList QScrollBar:horizontal,
QTextEdit#FileEditor QScrollBar:horizontal {
    background: transparent;
    border: none;
    height: 0px;
    margin: 0px;
}
QListWidget#FilesList QScrollBar::handle:horizontal,
QListWidget#ModFilesList QScrollBar::handle:horizontal,
QTextEdit#FileEditor QScrollBar::handle:horizontal {
    background: transparent;
    min-width: 40px;
    border-radius: 4px;
}
QListWidget#FilesList QScrollBar::add-page:vertical,
QListWidget#FilesList QScrollBar::sub-page:vertical,
QListWidget#ModFilesList QScrollBar::add-page:vertical,
QListWidget#ModFilesList QScrollBar::sub-page:vertical,
QTextEdit#FileEditor QScrollBar::add-page:vertical,
QTextEdit#FileEditor QScrollBar::sub-page:vertical,
QListWidget#FilesList QScrollBar::add-page:horizontal,
QListWidget#FilesList QScrollBar::sub-page:horizontal,
QListWidget#ModFilesList QScrollBar::add-page:horizontal,
QListWidget#ModFilesList QScrollBar::sub-page:horizontal,
QTextEdit#FileEditor QScrollBar::add-page:horizontal,
QTextEdit#FileEditor QScrollBar::sub-page:horizontal {
    background: transparent;
}
QListWidget#FilesList QScrollBar::groove:vertical,
QListWidget#FilesList QScrollBar::groove:horizontal,
QListWidget#ModFilesList QScrollBar::groove:vertical,
QListWidget#ModFilesList QScrollBar::groove:horizontal,
QTextEdit#FileEditor QScrollBar::groove:vertical,
QTextEdit#FileEditor QScrollBar::groove:horizontal,
QAbstractScrollArea::corner {
    background: transparent;
    border: none;
}

/* Small legacy inline helper classes */
QLabel[class="subtitle"] {
    color: __TEXT_MUTED__;
}
QLabel[class="infoBanner"] {
    background: __ACCENT_SOFT__;
    border: 1px solid __ACCENT_BORDER__;
    color: __TEXT__;
    border-radius: 8px;
    padding: 8px 10px;
}
#ToggleStatusCard {
    background: transparent;
    border: none;
    border-radius: 12px;
}
#ToggleStatusDot {
    background: transparent;
    border-radius: 3px;
}
#ToggleStatusLabel {
    font-size: 11px;
    color: __TEXT_MUTED__;
    background: transparent;
}

/* Dashboard: terminal-inspired, no service cards. */
QWidget#DashboardRoot {
    background: transparent;
}
QLabel[class="dashboardHeading"] {
    font-family: __FONT_HEADING__;
    font-size: 9pt;
    font-weight: 700;
    color: __TEXT_MUTED__;
    background: transparent;
}
QLabel[class="dashboardListTitle"] {
    font-family: __FONT_HEADING__;
    font-size: 8pt;
    font-weight: 700;
    color: __TEXT_SUBTLE__;
    background: transparent;
}
QLabel[class="dashboardRowName"] {
    font-family: __FONT_BODY__;
    font-size: 10pt;
    font-weight: 500;
    color: __TEXT__;
    background: transparent;
}
QLabel[class="dashboardRowState"] {
    font-family: __FONT_BODY__;
    font-size: 9pt;
    font-weight: 500;
    color: __TEXT_SUBTLE__;
    background: transparent;
}
QLabel[class="dashboardRowState"][status="active"] {
    color: __ACCENT_TEXT__;
}
QLabel[class="dashboardRowState"][status="loading"] {
    color: __ACCENT_TEXT__;
}
QLabel[class="dashboardRowState"][status="disabled"] {
    color: __TEXT_SUBTLE__;
}
QLabel[class="dashboardRowState"][status="error"] {
    color: __ERROR__;
}
QLabel[class="dashboardRowName"][status="disabled"] {
    color: __TEXT_MUTED__;
}
QLabel[class="dashboardRowName"][status="error"] {
    color: __ERROR__;
}
QLabel[class="dashboardRowName"][status="active"] {
    color: __TEXT__;
}
QFrame[class="dashboardSeparator"] {
    background: __BORDER__;
    border: none;
    max-height: 1px;
    min-height: 1px;
}
QLabel[class="dashboardPowerState"] {
    font-family: __FONT_BODY__;
    font-size: 9pt;
    font-weight: 500;
    color: __TEXT_MUTED__;
    background: transparent;
}
QLabel[class="dashboardPowerState"][state="on"] {
    color: __ACCENT_TEXT__;
}
QLabel[class="dashboardPowerState"][state="loading"] {
    color: __ACCENT_TEXT__;
}
QLabel[class="dashboardPowerState"][state="error"] {
    color: __ERROR__;
}
QPushButton[class="dashboardFavorite"] {
    background: transparent;
    border: none;
    color: __TEXT_MUTED__;
    padding: 2px 0px;
    text-align: left;
    font-family: __FONT_BODY__;
    font-size: 9pt;
}
QPushButton[class="dashboardFavorite"]:hover {
    color: __ACCENT_TEXT__;
    background: transparent;
    border: none;
}
QPushButton[class="dashboardFavorite"]:focus {
    border: 1px solid __ACCENT_BORDER__;
}

/* Services catalog (Stage 2): structured catalog, terminal-inspired chips. */
QLabel[class="servicesHeading"] {
    font-family: __FONT_HEADING__;
    font-size: 16pt;
    font-weight: 700;
    color: __TEXT__;
    background: transparent;
}
QLabel[class="servicesSubtitle"] {
    color: __TEXT_MUTED__;
    background: transparent;
}
QLabel[class="serviceSectionTitle"] {
    font-family: __FONT_HEADING__;
    font-size: 10pt;
    font-weight: 700;
    color: __TEXT_MUTED__;
    letter-spacing: 1px;
    background: transparent;
}
QLabel[class="serviceSectionCount"] {
    color: __TEXT_SUBTLE__;
    font-family: __FONT_BODY__;
    font-size: 9pt;
    background: transparent;
}
QLabel[class="serviceSectionDescription"] {
    color: __TEXT_SUBTLE__;
    font-size: 9pt;
    background: transparent;
}
QLabel[class="serviceTileName"] {
    font-family: __FONT_HEADING__;
    font-size: 10.5pt;
    font-weight: 600;
    color: __TEXT__;
    background: transparent;
}
QLabel[class="serviceTileDesc"] {
    color: __TEXT_MUTED__;
    font-size: 8.5pt;
    background: transparent;
}
QLabel[class="serviceChip"] {
    font-family: __FONT_BODY__;
    font-size: 8pt;
    font-weight: 600;
    color: __TEXT_SUBTLE__;
    background: __INSET__;
    border: 1px solid __BORDER__;
    border-radius: 6px;
    padding: 1px 6px;
}
QLabel[class="serviceChip"][state="active"],
QLabel[class="serviceChip"][state="available"],
QLabel[class="serviceChip"][state="checking"] {
    color: __ACCENT_TEXT__;
    background: __ACCENT_SOFT__;
    border: 1px solid __ACCENT_BORDER__;
}
QLabel[class="serviceChip"][state="inactive"],
QLabel[class="serviceChip"][state="disabled"],
QLabel[class="serviceChip"][state="unknown"],
QLabel[class="serviceChip"][state="mode"] {
    color: __TEXT_MUTED__;
    background: __INSET__;
    border: 1px solid __BORDER__;
}
QLabel[class="serviceChip"][state="unavailable"] {
    color: __WARNING__;
    background: __INSET__;
    border: 1px solid __BORDER_STRONG__;
}
QLabel[class="serviceChip"][state="error"] {
    color: __ERROR__;
    background: __DANGER_BG__;
    border: 1px solid __DANGER_BORDER__;
}
QLabel[class="serviceAvailability"] {
    font-family: __FONT_BODY__;
    font-size: 8pt;
    font-weight: 500;
    color: __TEXT_MUTED__;
    background: transparent;
    border: none;
    padding: 0px;
}
QLabel[class="serviceAvailability"][state="available"],
QLabel[class="serviceAvailability"][state="checking"] {
    color: __ACCENT_TEXT__;
}
QLabel[class="serviceAvailability"][state="unavailable"] {
    color: __WARNING__;
}
QLabel[class="serviceAvailability"][state="error"] {
    color: __ERROR__;
}
QLabel[class="serviceAvailabilityDot"] {
    background: __TEXT_SUBTLE__;
    border: none;
    border-radius: 3px;
}
QLabel[class="serviceAvailabilityDot"][state="available"],
QLabel[class="serviceAvailabilityDot"][state="checking"] {
    background: __ACCENT__;
}
QLabel[class="serviceAvailabilityDot"][state="unavailable"] {
    background: __WARNING__;
}
QLabel[class="serviceAvailabilityDot"][state="error"] {
    background: __ERROR__;
}
QToolButton[class="servicePin"] {
    border: none;
    background: transparent;
    color: __TEXT_SUBTLE__;
    font-size: 20pt;
    font-weight: 600;
    padding: 0px;
    margin: 0px;
}
QToolButton[class="servicePin"]:hover,
QToolButton[class="servicePin"]:checked {
    color: __ACCENT_TEXT__;
    background: transparent;
    border: none;
}
QLineEdit#ServicesSearchInput {
    background: __INPUT_BG__;
    border: 1px solid __BORDER__;
    border-radius: 8px;
    padding: 6px 10px;
    color: __TEXT__;
    font-family: __FONT_BODY__;
}
QLineEdit#ServicesSearchInput:focus {
    border: 1px solid __ACCENT_BORDER__;
}
QToolButton[class="serviceToggle"] {
    background: transparent;
    color: __TEXT_MUTED__;
    border: 1px solid __BORDER__;
    border-radius: 13px;
    font-family: __FONT_BODY__;
    font-size: 8pt;
    font-weight: 700;
    padding: 0px 4px;
}
QToolButton[class="serviceToggle"]:hover {
    border: 1px solid __ACCENT_BORDER__;
    color: __TEXT__;
}
QToolButton[class="serviceToggle"]:checked {
    background: __ACCENT__;
    border: 1px solid __ACCENT__;
    color: __ACCENT_FG__;
}
QToolButton[class="serviceToggle"]:checked:hover {
    background: __ACCENT_HOVER__;
    border: 1px solid __ACCENT_HOVER__;
    color: __ACCENT_FG__;
}
QToolButton[class="serviceToggle"]:disabled,
QToolButton[class="serviceToggle"]:checked:disabled {
    background: __DISABLED_BG__;
    border: 1px solid __BORDER_SUBTLE__;
    color: __TEXT_DISABLED__;
}
QLabel[class="serviceDetailValue"] {
    color: __TEXT__;
    font-family: __FONT_BODY__;
    background: transparent;
}
QLabel[class="serviceDetailValue"][state="active"],
QLabel[class="serviceDetailValue"][state="available"],
QLabel[class="serviceDetailValue"][state="checking"] {
    color: __ACCENT_TEXT__;
    font-weight: 600;
}
QLabel[class="serviceDetailValue"][state="inactive"],
QLabel[class="serviceDetailValue"][state="unknown"] {
    color: __TEXT_MUTED__;
}
QLabel[class="serviceDetailValue"][state="unavailable"] {
    color: __WARNING__;
}
QLabel[class="serviceDetailValue"][state="error"] {
    color: __ERROR__;
}
QLabel[class="serviceDetailKey"] {
    color: __TEXT_SUBTLE__;
    font-family: __FONT_BODY__;
    font-size: 9pt;
    background: transparent;
}
QFrame[class="routingSummary"] {
    background: __SURFACE__;
    border: 1px solid __BORDER__;
    border-radius: 12px;
}
QFrame[class="routingSection"] {
    background: __SURFACE__;
    border: 1px solid __BORDER__;
    border-radius: 12px;
}
QLabel[class="routingSummaryTitle"] {
    font-family: __FONT_HEADING__;
    font-size: 10pt;
    font-weight: 700;
    color: __TEXT__;
    background: transparent;
}
QLabel[class="routingSummaryValue"] {
    font-family: __FONT_BODY__;
    font-size: 9pt;
    color: __TEXT_MUTED__;
    background: transparent;
}
QLabel[class="routingSummaryValue"][state="active"] {
    color: __ACCENT_TEXT__;
}
QLabel[class="routingSummaryValue"][state="error"] {
    color: __ERROR__;
}
QLabel[class="routingSummaryValue"][state="inactive"] {
    color: __TEXT_SUBTLE__;
}
QPushButton[class="routingModeButton"] {
    background: __INSET__;
    border: 1px solid __BORDER__;
    border-radius: 7px;
    color: __TEXT_MUTED__;
    font-size: 9pt;
    padding: 5px 12px;
}
QPushButton[class="routingModeButton"]:hover {
    background: __HOVER_BG__;
    color: __TEXT__;
}
QPushButton[class="routingModeButton"]:checked {
    background: __ACCENT__;
    border: 1px solid __ACCENT__;
    color: __ACCENT_FG__;
}
QPushButton[class="routingModeButton"]:checked:hover {
    background: __ACCENT_HOVER__;
    border: 1px solid __ACCENT_HOVER__;
    color: __ACCENT_FG__;
}
QPushButton[class="routingModeButton"]:disabled {
    background: __DISABLED_BG__;
    border: 1px solid __BORDER_SUBTLE__;
    color: __TEXT_DISABLED__;
}
QPushButton[class="routingModeButton"]:checked:disabled {
    background: __DISABLED_BG__;
    border: 1px solid __BORDER_STRONG__;
    color: __TEXT_DISABLED__;
}

/* Mods Manager (Stage 3): flat grouped rows, mono terminal statuses. */
QLabel[class="modsHeading"] {
    font-family: __FONT_HEADING__;
    font-size: 16pt;
    font-weight: 700;
    color: __TEXT__;
    background: transparent;
}
QLabel[class="modsSubtitle"] {
    color: __TEXT_MUTED__;
    background: transparent;
}
QLabel[class="modSectionTitle"] {
    font-family: __FONT_HEADING__;
    font-size: 10pt;
    font-weight: 700;
    color: __TEXT_MUTED__;
    letter-spacing: 1px;
    background: transparent;
}
QLabel[class="modSectionCount"] {
    color: __TEXT_SUBTLE__;
    font-family: __FONT_BODY__;
    font-size: 9pt;
    background: transparent;
}
QLabel[class="modSectionDescription"] {
    color: __TEXT_SUBTLE__;
    font-size: 9pt;
    background: transparent;
}
QLabel[class="modRowName"] {
    font-family: __FONT_HEADING__;
    font-size: 10.5pt;
    font-weight: 600;
    color: __TEXT__;
    background: transparent;
}
QLabel[class="modRowDesc"] {
    color: __TEXT_MUTED__;
    font-size: 8.5pt;
    background: transparent;
}
QLabel[class="modRowMeta"] {
    color: __TEXT_SUBTLE__;
    font-family: __FONT_BODY__;
    font-size: 8pt;
    background: transparent;
}
QLabel[class="modStatus"] {
    font-family: __FONT_BODY__;
    font-size: 8pt;
    font-weight: 600;
    letter-spacing: 0.4px;
    color: __TEXT_SUBTLE__;
    background: __INSET__;
    border: 1px solid __BORDER__;
    border-radius: 6px;
    padding: 2px 7px;
}
QLabel[class="modStatus"][state="enabled"] {
    color: __ACCENT_TEXT__;
    background: __ACCENT_SOFT__;
    border: 1px solid __ACCENT_BORDER__;
}
QLabel[class="modStatus"][state="available"] {
    color: __TEXT_MUTED__;
    background: __INSET__;
    border: 1px solid __BORDER__;
}
QLabel[class="modStatus"][state="disabled"] {
    color: __TEXT_SUBTLE__;
    background: __INSET__;
    border: 1px solid __BORDER_SUBTLE__;
}
QLabel[class="modStatus"][state="loading"] {
    color: __ACCENT_TEXT__;
    background: __ACCENT_SOFT__;
    border: 1px solid __ACCENT_BORDER__;
}
QLabel[class="modStatus"][state="unavailable"],
QLabel[class="modStatus"][state="error"] {
    color: __ERROR__;
    background: __DANGER_BG__;
    border: 1px solid __DANGER_BORDER__;
}
QToolButton[class="modToggle"] {
    background: transparent;
    color: __TEXT_MUTED__;
    border: 1px solid __BORDER__;
    border-radius: 13px;
    font-family: __FONT_BODY__;
    font-size: 7.5pt;
    font-weight: 700;
    padding: 0px 4px;
}
QToolButton[class="modToggle"]:hover {
    border: 1px solid __ACCENT_BORDER__;
    color: __TEXT__;
}
QToolButton[class="modToggle"]:checked {
    background: __ACCENT__;
    border: 1px solid __ACCENT__;
    color: __ACCENT_FG__;
}
QToolButton[class="modToggle"]:checked:hover {
    background: __ACCENT_HOVER__;
    border: 1px solid __ACCENT_HOVER__;
    color: __ACCENT_FG__;
}
QToolButton[class="modToggle"][state="install"] {
    color: __ACCENT_TEXT__;
    border: 1px solid __ACCENT_BORDER__;
    background: __ACCENT_SOFT__;
}
QToolButton[class="modToggle"]:disabled,
QToolButton[class="modToggle"]:checked:disabled,
QToolButton[class="modToggle"][state="unavailable"],
QToolButton[class="modToggle"][state="loading"] {
    color: __TEXT_DISABLED__;
    border: 1px solid __BORDER_SUBTLE__;
    background: __DISABLED_BG__;
}
QLineEdit#ModsSearchInput {
    background: __INPUT_BG__;
    border: 1px solid __BORDER__;
    border-radius: 8px;
    padding: 6px 10px;
    color: __TEXT__;
    font-family: __FONT_BODY__;
}
QLineEdit#ModsSearchInput:focus {
    border: 1px solid __ACCENT_BORDER__;
}
#ModsScroll, #ModsCanvas {
    background: transparent;
    border: none;
}
#ModDetailsScroll, #ModDetailsScroll > QWidget#qt_scrollarea_viewport,
#ModDetailsContent {
    background: transparent;
    border: none;
}
QPlainTextEdit#ModDomainsInput {
    background: __INPUT_BG__;
    border: 1px solid __BORDER__;
    border-radius: 8px;
    padding: 6px 8px;
    color: __TEXT__;
    font-family: __FONT_BODY__;
    font-size: 9pt;
}
QPlainTextEdit#ModDomainsInput:focus {
    border: 1px solid __ACCENT_BORDER__;
}
"""


def _render_template(template: str, values: dict[str, str]) -> str:
    css = template
    for placeholder, value in values.items():
        css = css.replace(placeholder, value)
    return css


def render_stylesheet(tokens: DesignTokens) -> str:
    return _render_template(_STYLE_TEMPLATE, tokens_to_dict(tokens))


_ACCENT_PLACEHOLDER_NAMES = (
    "ACCENT",
    "ACCENT_FG",
    "ACCENT_HOVER",
    "ACCENT_PRESSED",
    "ACCENT_SOFT",
    "ACCENT_SOFT_HOVER",
    "ACCENT_BORDER",
    "ACCENT_GLOW",
    "ACCENT_TEXT",
    "CLOSE_HOVER",
    "CLOSE_PRESSED",
)


def render_stylesheet_template(theme_id: str) -> str:
    """Stylesheet template for a builtin theme with accent placeholders intact.

    Stored theme JSON files keep these placeholders so ``build_stylesheet`` can
    resolve any accent colour at runtime without hardcoding one palette.
    """
    tokens = resolve_tokens(theme_id, DEFAULT_ACCENT_COLOR)
    values = tokens_to_dict(tokens)
    for name in _ACCENT_PLACEHOLDER_NAMES:
        values[f"__{name}__"] = f"__{name}__"
    values["__CHECK_ICON__"] = "__CHECK_ICON__"
    values["__COMBO_ARROW__"] = "__COMBO_ARROW__"
    return _render_template(_STYLE_TEMPLATE, values)


# ---------------------------------------------------------------------------
# QPalette / Qt integration
# ---------------------------------------------------------------------------


def build_application_palette(theme: str, accent: str | None = None) -> QPalette:
    """Build a QPalette from design tokens.

    This is essential on platforms whose native style derives focus,
    selection, slider and checkbox colours from the QPalette (or from the
    system accent colour).  Setting it explicitly prevents Qt/Fusion default
    blue from appearing when the user picks the gray accent or another colour.
    """
    tokens = resolve_tokens(theme, accent)
    palette = QPalette()
    window = QColor(tokens.bg)
    surface = QColor(tokens.surface)
    input_bg = QColor(tokens.input_bg)
    text = QColor(tokens.text)
    muted = QColor(tokens.text_muted)
    disabled = QColor(tokens.text_disabled)
    accent_color = QColor(tokens.accent)
    accent_fg = QColor(tokens.accent_fg)
    accent_text = QColor(tokens.accent_text)

    palette.setColor(QPalette.ColorRole.Window, window)
    palette.setColor(QPalette.ColorRole.WindowText, text)
    palette.setColor(QPalette.ColorRole.Base, input_bg)
    palette.setColor(QPalette.ColorRole.AlternateBase, surface)
    palette.setColor(QPalette.ColorRole.ToolTipBase, surface)
    palette.setColor(QPalette.ColorRole.ToolTipText, text)
    palette.setColor(QPalette.ColorRole.Text, text)
    palette.setColor(QPalette.ColorRole.Button, surface)
    palette.setColor(QPalette.ColorRole.ButtonText, text)
    palette.setColor(QPalette.ColorRole.BrightText, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.Highlight, accent_color)
    palette.setColor(QPalette.ColorRole.HighlightedText, accent_fg)
    palette.setColor(QPalette.ColorRole.Link, accent_text)
    palette.setColor(QPalette.ColorRole.LinkVisited, accent_text)
    # Explicit 3D bevel roles: Fusion otherwise derives them from the system
    # palette and can leak platform accent/blue tints into native controls.
    palette.setColor(QPalette.ColorRole.Light, QColor(tokens.surface_hover))
    palette.setColor(QPalette.ColorRole.Midlight, QColor(tokens.border))
    palette.setColor(QPalette.ColorRole.Mid, QColor(tokens.border_strong))
    palette.setColor(QPalette.ColorRole.Dark, QColor(tokens.border_strong))
    palette.setColor(QPalette.ColorRole.Shadow, QColor(tokens.border_subtle))
    if hasattr(QPalette.ColorRole, "PlaceholderText"):
        palette.setColor(QPalette.ColorRole.PlaceholderText, muted)
    if hasattr(QPalette.ColorRole, "Accent"):
        try:
            palette.setColor(QPalette.ColorRole.Accent, accent_color)
        except Exception:
            pass

    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        palette.setColor(QPalette.ColorGroup.Disabled, role, disabled)
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, window)
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, surface)
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Highlight, surface)
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.HighlightedText, disabled)
    palette.setColor(QPalette.ColorGroup.Inactive, QPalette.ColorRole.Highlight, accent_color)
    palette.setColor(QPalette.ColorGroup.Inactive, QPalette.ColorRole.HighlightedText, accent_fg)
    return palette


def ensure_application_style(app) -> None:
    """Use Fusion so native theme accents cannot leak into custom widgets."""
    if app is None:
        return
    try:
        style_name = str(app.style().objectName() or "").lower()
    except Exception:
        style_name = ""
    if style_name != "fusion":
        try:
            app.setStyle("Fusion")
        except Exception:
            pass


def apply_application_theme(app, theme: str, accent: str | None = None) -> None:
    """Apply the palette and base font to the running QApplication."""
    ensure_application_style(app)
    if app is not None:
        try:
            app.setPalette(build_application_palette(theme, accent))
        except Exception:
            pass
