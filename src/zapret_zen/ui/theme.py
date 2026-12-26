from __future__ import annotations

import json
import os
from pathlib import Path
from PySide6.QtGui import QColor, QGuiApplication

from zapret_zen.domain.models import DEFAULT_ACCENT_COLOR, ThemeDefinition


LIGHT_THEMES = {"light", "light blue"}

SYSTEM_THEME = "system"
THEME_MODES = ("system", "light", "dark")
LEGACY_DARK_ALIASES = {"oled", "night"}

DEFAULT_ACCENT = DEFAULT_ACCENT_COLOR

_THEME_REGISTRY: dict[str, ThemeDefinition] = {}

BUILTIN_THEME_VERSION = 4


def _compute_builtin_themes() -> dict[str, ThemeDefinition]:
    night_css, light_css = _build_base_css()
    dark_css = _compute_dark(night_css)
    light_blue_css = _compute_light_blue(light_css)
    return {
        "light": ThemeDefinition(id="light", name={"ru": "Светлая", "en": "Light"}, is_light=True, stylesheet=light_css),
        "light blue": ThemeDefinition(id="light blue", name={"ru": "Светло-синяя", "en": "Light Blue"}, is_light=True, stylesheet=light_blue_css),
        "night": ThemeDefinition(id="night", name={"ru": "Ночная", "en": "Night"}, is_light=False, stylesheet=night_css),
        "dark": ThemeDefinition(id="dark", name={"ru": "Тёмная", "en": "Dark"}, is_light=False, stylesheet=dark_css),
    }


def _normalize_theme(css: str, is_light: bool) -> str:
    import re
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
        t_colors = re.findall(r'#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?', theme_blocks[sel])
        b_colors = re.findall(r'#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?', base_blocks[sel])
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
    """Resolve the operating system color scheme for the ``system`` theme.

    Qt 6.5+ exposes the platform preference through ``QStyleHints.colorScheme``.
    When it is unavailable (offscreen tests, older Qt or a platform without a
    preference) fall back to the GTK theme hint and finally to the dark theme,
    which has always been the Linux default.
    """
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
    """Map a stored theme value (including ``system``/legacy ids) to light/dark."""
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
    if td is not None and td.is_dir():
        for json_path in sorted(td.glob("*.json")):
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
                tid = str(data.get("id", "") or "")
                if tid and tid != "oled":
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
    if not _THEME_REGISTRY:
        _THEME_REGISTRY.update(_compute_builtin_themes())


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


def _build_base_css() -> tuple[str, str]:
    night = """
    QWidget {
        color: #d9e0f0;
        font-family: "JetBrains Sans", "Segoe UI Variable", "Segoe UI", "Arial", "Noto Sans", sans-serif;
        font-size: 10pt;
    }
    #WindowShell {
        background: #101725;
    }
    QStackedWidget, QStackedWidget > QWidget, QWidget#PagesShell, QStackedWidget#PagesStack {
        background: transparent;
    }
    QWidget[class="pageRoot"], QWidget[class="pageCanvas"] {
        background: transparent;
    }
    QLabel {
        background: transparent;
    }
    #RootFrame {
        background: #101725;
        border: none;
        border-radius: 0px;
    }
    #TitleBar {
        background: #101726;
        border: none;
    }
    #Sidebar {
        background: #101726;
    }
    #Content {
        background: transparent;
        border: none;
    }
    #ContentSurface {
        background: qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #0d1320, stop:0.62 #101827, stop:1 #172339);
        border-top: 1px solid #24304a;
        border-left: 1px solid #24304a;
        border-top-left-radius: 18px;
        border-top-right-radius: 0px;
        border-bottom-left-radius: 0px;
        border-bottom-right-radius: 16px;
    }
    QDialog#AppDialogWindow {
        background: transparent;
        border: none;
    }
    #DialogRoot {
        background: #151f33;
        border: none;
        border-radius: 0px;
    }
    #DialogTitleBar {
        background: transparent;
        border: none;
    }
    #DialogBody {
        background: transparent;
    }
    #DialogPrimaryButton {
        background: qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #294152, stop:1 #3a6179);
        color: #d5e1f2;
        border: 1px solid #4e7ea9;
        border-radius: 10px;
        padding: 8px 18px;
        font-weight: 600;
    }
    #DialogPrimaryButton:hover {
        background: qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #345267, stop:1 #47718e);
        border: 1px solid #6a9bc9;
    }
    #DialogSecondaryButton {
        background: transparent;
        color: #b0cae6;
        border: 1px solid #294152;
        border-radius: 10px;
        padding: 8px 18px;
    }
    #DialogSecondaryButton:hover {
        background: rgba(255, 255, 255, 0.06);
        border: 1px solid #3a6179;
    }
    #SettingsScroll, #SettingsScroll QWidget#qt_scrollarea_viewport, #SettingsCanvas, #SettingsStack {
        background: transparent;
        border: none;
    }
    QFrame[class="settingsSection"] {
        background: transparent;
        border: none;
        border-radius: 14px;
    }
    #SettingsDivider {
        background: #2b3b58;
        border: none;
        max-height: 1px;
    }
    #LoadingOverlay {
        background: rgba(9, 13, 22, 0.42);
    }
    #LoadingCard {
        background: #141f32;
        border: 1px solid #2d456d;
        border-radius: 16px;
    }
    QFrame[class="card"] {
        background: qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #131d30, stop:0.68 #162238, stop:1 #1a2842);
        border: 1px solid #243550;
        border-radius: 16px;
    }
    QLabel[class="cardTitle"] {
        font-size: 11pt;
        font-weight: 700;
        color: #e8eefc;
    }
    QFrame[class="modBadge"] {
        background: qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #131d30, stop:0.68 #162238, stop:1 #1a2842);
        border: 1px solid #243550;
        border-radius: 14px;
    }
    QFrame[class="modHero"] {
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #17253d, stop:1 #131d30);
        border: 1px solid #2a436a;
        border-radius: 16px;
    }
    QFrame[class="modCard"] {
        background: #141f32;
        border: 1px solid #284061;
        border-radius: 16px;
    }
    QFrame[class="modIconWrap"] {
        background: #1b2b45;
        border: 1px solid #35527d;
        border-radius: 16px;
    }
    QLabel[class="title"] {
        font-size: 13pt;
        font-weight: 700;
        color: #f5f7fc;
    }
    #DashboardTitle {
        padding: 0px;
        margin: 0px;
    }
    #DashboardPowerBlock {
        background: transparent;
    }
    QLabel[class="muted"] {
        color: #90a1c2;
    }
    QLabel[class="modHint"] {
        color: #a9b8d8;
    }
    QLabel[class="modState"] {
        color: #f8fbff;
        background: #21324f;
        border: 1px solid #39547d;
        border-radius: 12px;
        padding: 6px 12px;
        font-weight: 600;
    }
    QLabel[class="modState"][state="enabled"] {
        background: rgba(44, 163, 93, 0.16);
        border: 1px solid #2f8f5d;
        color: #a8efc1;
    }
    QLabel[class="modState"][state="installed"] {
        background: rgba(104, 137, 186, 0.16);
        border: 1px solid #5070a4;
        color: #d6e4ff;
    }
    QLabel[class="modState"][state="not installed"] {
        background: rgba(150, 164, 192, 0.12);
        border: 1px solid #4b617f;
        color: #bcc9df;
    }
    QLabel[class="modMeta"] {
        color: #afbdd9;
        background: #18253d;
        border: 1px solid #2b446a;
        border-radius: 12px;
        padding: 6px 12px;
    }
    #ModsSummaryChip, #ModsEnabledChip {
        border-radius: 11px;
    }
    #ModStateBadge, #ModMetaChip {
        border-radius: 12px;
    }
    QLabel[class="modBody"] {
        color: #d7e1f2;
        line-height: 1.3em;
    }
    #ModsScroll, #ModsCanvas, #ComponentsScroll, #ComponentsCanvas {
        background: transparent;
        border: none;
    }
    #ComponentsScroll QScrollBar, #ComponentsCanvas QScrollBar, #ComponentsScroll QWidget#qt_scrollarea_viewport, #ComponentsCanvas QWidget#qt_scrollarea_viewport {
        background: transparent;
        border: none;
    }
    QToolButton[class="nav"] {
        min-width: 46px;
        min-height: 46px;
        max-width: 46px;
        max-height: 46px;
        border-radius: 12px;
        border: 1px solid transparent;
        background: transparent;
    }
    QToolButton[class="nav"]:hover {
        background: #1e2a43;
        border: 1px solid #35507a;
    }
    QToolButton[class="nav"]:checked {
        background: #2a3d61;
        border: 1px solid #4f73b3;
    }
    QToolButton[class="window"] {
        min-width: 26px;
        min-height: 26px;
        max-width: 26px;
        max-height: 26px;
        border-radius: 12px;
        border: none;
        background: transparent;
        padding: 0px;
        margin: 0px;
    }
    QToolButton[class="window"][role="min"],
    QToolButton[class="window"][role="close"] {
        padding: 0px 1px 2px 0px;
    }
    QToolButton[class="window"][role="close"] {
        padding: 0px 1px 1px 0px;
    }
    QToolButton[class="window"]:hover {
        background: transparent;
    }
    QToolButton[class="window"][role="close"]:hover {
        background: __CLOSE_HOVER__;
    }
    QToolButton[class="window"][role="close"]:pressed {
        background: __CLOSE_PRESSED__;
    }
    QPushButton {
        background: #243552;
        border: 1px solid #35517f;
        border-radius: 10px;
        padding: 8px 12px;
    }
    QPushButton:hover {
        background: #243552;
    }
    QToolButton[class="action"] {
        min-width: 26px;
        min-height: 26px;
        max-width: 26px;
        max-height: 26px;
        border: none;
        border-radius: 12px;
        background: transparent;
        padding: 0;
        margin: 0;
    }
    QToolButton[class="action"]:hover {
        background: transparent;
    }
    QToolButton[class="action"]::menu-indicator {
        image: none;
        width: 0px;
        height: 0px;
    }
    QFrame[class="fileModeCard"] {
        background: qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #141e31, stop:1 #1a2942);
        border: 1px solid #2e466d;
        border-radius: 14px;
    }
    QFrame[class="fileModeCard"][hovered="true"] {
        background: qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #1a2842, stop:1 #203252);
        border: 1px solid #4f73b3;
    }
    QPushButton[class="primary"] {
        background: __ACCENT__;
        border-color: __ACCENT__;
        color: __ACCENT_FG__;
        font-weight: 700;
    }
    QPushButton[class="primary"]:hover {
        background: __ACCENT__;
    }
    QPushButton[class="danger"] {
        background: #151f33;
        border-color: #fb5e5e;
        color: #ffd9dd;
        font-weight: 700;
    }
    QPushButton[class="danger"]:hover {
        background: #151f33;
    }
    QToolButton[class="power"] {
        min-width: 132px;
        min-height: 132px;
        max-width: 132px;
        max-height: 132px;
        border-radius: 66px;
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #7380ff, stop:0.48 #5f6cf7, stop:1 #4551cb);
        border: 2px solid #7b87ff;
        padding: 0px;
    }
    QToolButton[class="power"][state="off"] {
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #324a73, stop:0.55 #283b5c, stop:1 #1d2b44);
        border: 2px solid #35517f;
    }
    QToolButton[class="power"]:hover {
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #8591ff, stop:0.48 #6d79ff, stop:1 #505ce0);
    }
    QToolButton[class="power"][state="off"]:hover {
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #3a5685, stop:0.55 #30486f, stop:1 #223451);
    }
    QTabWidget::pane {
        background: transparent;
        border: none;
    }
    QTabBar::tab {
        background: #111a2b;
        border: 1px solid #2f4468;
        border-radius: 8px;
        padding: 6px 16px;
        margin-right: 4px;
        color: #b6c5e0;
    }
    QTabBar::tab:selected {
        background: #3b66b0;
        border-color: #4f73d9;
        color: #ffffff;
    }
    QTabBar::tab:hover:!selected {
        background: #1a2740;
    }
    QTabBar::scroller {
        background: transparent;
        border: none;
    }
    QTabBar::close-button {
        margin: 0px;
    }
    QTabBar::tear {
        background: none;
        border: none;
    }
    QTabBar::left-button {
        background: transparent;
        border: none;
        margin: 0px;
        padding: 0px;
    }
    QTabBar::right-button {
        background: transparent;
        border: none;
        margin: 0px;
        padding: 0px;
    }
    QPushButton[class="settingsSegment"] {
        background: #111a2b;
        border: 1px solid #2f4468;
        border-radius: 8px;
        color: #b6c5e0;
        font-size: 9pt;
        padding: 4px 12px;
        margin: 0px;
    }
    QPushButton[class="settingsSegment"]:hover {
        background: #1a2740;
    }
    QPushButton[class="settingsSegment"]:checked {
        background: __ACCENT__ !important;
        color: __ACCENT_FG__ !important;
        border-color: __ACCENT__ !important;
    }
    QFrame[class="autostartGroup"] {
        background: #111a2b;
        border: 1px solid #2f4468;
        border-radius: 12px;
    }
    QLabel[class="groupTitle"] {
        font-weight: 700;
        color: #d9e0f0;
    }
    QLineEdit, QComboBox, QSpinBox, QTextEdit, QTableWidget {
        background: #111a2b;
        color: #e6eefc;
        border: 1px solid #2f4468;
        border-radius: 10px;
        padding: 6px;
        selection-background-color: #37568a;
    }
    QCheckBox {
        background: transparent;
        spacing: 8px;
        padding: 2px 0;
    }
    QCheckBox::indicator {
        width: 16px;
        height: 16px;
        border-radius: 5px;
        border: 1px solid #4a628c;
        background: transparent;
    }
    QCheckBox::indicator:unchecked:hover {
        background: rgba(83, 108, 148, 0.18);
    }
    QCheckBox::indicator:checked {
        border: 1px solid __ACCENT__;
        background: __ACCENT__;
        __CHECK_ICON__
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
        background: #111a2b;
        border: 1px solid #2f4468;
        border-radius: 8px;
        padding: 4px;
        outline: none;
        selection-background-color: #37568a;
    }
    #DialogRoot QProgressBar {
        background: #111a2b;
        border: 1px solid #2f4468;
        border-radius: 9px;
        padding: 0px;
        color: #d9e0f0;
        text-align: center;
    }
    #DialogRoot QProgressBar::chunk {
        background: __ACCENT__;
        border-radius: 7px;
    }
    QListWidget {
        background: #111a2b;
        border: 1px solid #2f4468;
        border-radius: 12px;
        padding: 8px;
        outline: none;
    }
    QListWidget::item {
        background: #17233a;
        border: 1px solid #2e4269;
        border-radius: 10px;
        padding: 10px;
        margin: 2px 0;
    }
    QListWidget::item:selected {
        background: #253c62;
        border: 1px solid #5f80bc;
    }
    QListWidget::item:hover {
        background: #203352;
    }
    QHeaderView::section {
        background: #1d2940;
        color: #dbe4f5;
        border: none;
        padding: 6px;
    }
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
        border: 1px solid #2d456d;
        border-radius: 12px;
    }
    QListWidget#FilesList::item,
    QListWidget#ModFilesList::item {
        margin: 0px 0px 8px 0px;
    }
    QListWidget#FilesList::item:selected,
    QListWidget#ModFilesList::item:selected {
        color: #d9e0f0;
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
    QMenu {
        background: #141f32;
        border: 1px solid #304463;
        border-radius: 8px;
        padding: 6px;
    }
    QMenu::item {
        padding: 7px 10px;
        border-radius: 6px;
    }
    QMenu::item:selected {
        background: #2b3f63;
    }
    #ToggleStatusCard {
        border-radius: 14px;
    }
    #ToggleStatusDot {
        background: transparent;
        border-radius: 3px;
    }
    #ToggleStatusLabel {
        font-size: 11px;
        color: #90a1c2;
        background: transparent;
    }
    """

    light = """
    QWidget {
        color: #1f2a3d;
        font-family: "JetBrains Sans", "Segoe UI Variable", "Segoe UI", "Arial", "Noto Sans", sans-serif;
        font-size: 10pt;
    }
    #WindowShell {
        background: #f3f6fd;
    }
    QStackedWidget, QStackedWidget > QWidget, QWidget#PagesShell, QStackedWidget#PagesStack {
        background: transparent;
    }
    QWidget[class="pageRoot"], QWidget[class="pageCanvas"] {
        background: transparent;
    }
    QLabel {
        background: transparent;
    }
    #RootFrame {
        background: #f3f6fd;
        border: none;
        border-radius: 0px;
    }
    #TitleBar {
        background: #f3f6fd;
        border: none;
    }
    #Sidebar {
        background: #f3f6fd;
    }
    #Content {
        background: transparent;
        border: none;
    }
    #ContentSurface {
        background: #f4f7fc;
        border-top: 1px solid #d2ddeb;
        border-left: 1px solid #d2ddeb;
        border-top-left-radius: 18px;
        border-top-right-radius: 0px;
        border-bottom-left-radius: 0px;
        border-bottom-right-radius: 16px;
    }
    QDialog#AppDialogWindow {
        background: transparent;
        border: none;
    }
    #DialogRoot {
        background: #ffffff;
        border: none;
        border-radius: 0px;
    }
    #DialogTitleBar {
        background: transparent;
        border: none;
    }
    #DialogBody {
        background: transparent;
    }
    #DialogPrimaryButton {
        background: qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #d6e4f5, stop:1 #eaf0fa);
        color: #1e2a4a;
        border: 1px solid #b8cde8;
        border-radius: 10px;
        padding: 8px 18px;
        font-weight: 600;
    }
    #DialogPrimaryButton:hover {
        background: qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #e1edfb, stop:1 #f0f5fd);
        border: 1px solid #9bb9dd;
    }
    #DialogSecondaryButton {
        background: transparent;
        color: #4a5a7a;
        border: 1px solid #d2ddeb;
        border-radius: 10px;
        padding: 8px 18px;
    }
    #DialogSecondaryButton:hover {
        background: rgba(0, 0, 0, 0.04);
        border: 1px solid #b8cde8;
    }
    #SettingsScroll, #SettingsScroll QWidget#qt_scrollarea_viewport, #SettingsCanvas, #SettingsStack {
        background: transparent;
        border: none;
    }
    QFrame[class="settingsSection"] {
        background: transparent;
        border: none;
        border-radius: 14px;
    }
    #SettingsDivider {
        background: #d7e1f0;
        border: none;
        max-height: 1px;
    }
    #LoadingOverlay {
        background: rgba(228, 236, 248, 0.58);
    }
    #LoadingCard {
        background: #ffffff;
        border: 1px solid #d2ddeb;
        border-radius: 16px;
    }
    QFrame[class="card"] {
        background: #ffffff;
        border: 1px solid #d2ddeb;
        border-radius: 16px;
    }
    QLabel[class="cardTitle"] {
        font-size: 11pt;
        font-weight: 700;
        color: #26324b;
    }
    QFrame[class="modBadge"] {
        background: #ffffff;
        border: 1px solid #d2ddeb;
        border-radius: 14px;
    }
    QFrame[class="modHero"] {
        background: #ffffff;
        border: 1px solid #cad7ea;
        border-radius: 16px;
    }
    QFrame[class="modCard"] {
        background: #ffffff;
        border: 1px solid #d6e1f0;
        border-radius: 16px;
    }
    QFrame[class="modIconWrap"] {
        background: #edf3ff;
        border: 1px solid #c5d6ee;
        border-radius: 16px;
    }
    QLabel[class="title"] {
        font-size: 13pt;
        font-weight: 700;
        color: #111827;
    }
    #DashboardTitle {
        padding: 0px;
        margin: 0px;
    }
    #DashboardPowerBlock {
        background: transparent;
    }
    QLabel[class="muted"] {
        color: #64748b;
    }
    QLabel[class="modHint"] {
        color: #61708c;
    }
    QLabel[class="modState"] {
        color: #24324a;
        background: #edf3ff;
        border: 1px solid #cadaf2;
        border-radius: 12px;
        padding: 6px 12px;
        font-weight: 600;
    }
    QLabel[class="modState"][state="enabled"] {
        background: #e8f8ef;
        border: 1px solid #9ed1b3;
        color: #1f6b45;
    }
    QLabel[class="modState"][state="installed"] {
        background: #edf3ff;
        border: 1px solid #bfd2f0;
        color: #2d4b7b;
    }
    QLabel[class="modState"][state="not installed"] {
        background: #f6f8fc;
        border: 1px solid #d8e0eb;
        color: #66758d;
    }
    QLabel[class="modMeta"] {
        color: #5f708d;
        background: #f5f8ff;
        border: 1px solid #d4dff0;
        border-radius: 12px;
        padding: 6px 12px;
    }
    #ModsSummaryChip, #ModsEnabledChip {
        border-radius: 11px;
    }
    #ModStateBadge, #ModMetaChip {
        border-radius: 12px;
    }
    QLabel[class="modBody"] {
        color: #2a3648;
        line-height: 1.3em;
    }
    #ModsScroll, #ModsCanvas, #ComponentsScroll, #ComponentsCanvas {
        background: transparent;
        border: none;
    }
    #ComponentsScroll QScrollBar, #ComponentsCanvas QScrollBar, #ComponentsScroll QWidget#qt_scrollarea_viewport, #ComponentsCanvas QWidget#qt_scrollarea_viewport {
        background: transparent;
        border: none;
    }
    QToolButton[class="nav"] {
        min-width: 46px;
        min-height: 46px;
        max-width: 46px;
        max-height: 46px;
        border-radius: 12px;
        border: 1px solid transparent;
        background: transparent;
    }
    QToolButton[class="nav"]:hover {
        background: #e7efff;
        border: 1px solid #bfd2f0;
    }
    QToolButton[class="nav"]:checked {
        background: #dae7ff;
        border: 1px solid #9cb7ea;
    }
    QToolButton[class="window"] {
        min-width: 26px;
        min-height: 26px;
        max-width: 26px;
        max-height: 26px;
        border-radius: 12px;
        border: none;
        background: transparent;
        padding: 0px;
        margin: 0px;
    }
    QToolButton[class="window"][role="min"],
    QToolButton[class="window"][role="close"] {
        padding: 0px 1px 2px 0px;
    }
    QToolButton[class="window"][role="close"] {
        padding: 0px 1px 1px 0px;
    }
    QToolButton[class="window"]:hover {
        background: transparent;
    }
    QToolButton[class="window"][role="close"]:hover {
        background: __CLOSE_HOVER__;
    }
    QToolButton[class="window"][role="close"]:pressed {
        background: __CLOSE_PRESSED__;
    }
    QPushButton {
        background: #edf3ff;
        border: 1px solid #bfd2f0;
        border-radius: 10px;
        padding: 8px 12px;
    }
    QPushButton:hover {
        background: #edf3ff;
    }
    QTabWidget::pane {
        background: transparent;
        border: none;
    }
    QTabBar::tab {
        background: #f2f7ff;
        border: 1px solid #bfd2f0;
        border-radius: 8px;
        padding: 6px 16px;
        margin-right: 4px;
        color: #374151;
    }
    QTabBar::tab:selected {
        background: #4f73d9;
        border-color: #4f73d9;
        color: #ffffff;
    }
    QTabBar::tab:hover:!selected {
        background: #e6eef9;
    }
    QTabBar::scroller {
        background: transparent;
        border: none;
    }
    QTabBar::close-button {
        margin: 0px;
    }
    QTabBar::tear {
        background: none;
        border: none;
    }
    QTabBar::left-button {
        background: transparent;
        border: none;
        margin: 0px;
        padding: 0px;
    }
    QTabBar::right-button {
        background: transparent;
        border: none;
        margin: 0px;
        padding: 0px;
    }
    QPushButton[class="settingsSegment"] {
        background: #f2f7ff;
        border: 1px solid #bfd2f0;
        border-radius: 8px;
        color: #374151;
        font-size: 9pt;
        padding: 4px 12px;
        margin: 0px;
    }
    QPushButton[class="settingsSegment"]:hover {
        background: #e6eef9;
    }
    QPushButton[class="settingsSegment"]:checked {
        background: __ACCENT__ !important;
        color: __ACCENT_FG__ !important;
        border-color: __ACCENT__ !important;
    }
    QFrame[class="autostartGroup"] {
        background: #f8fbff;
        border: 1px solid #cedbea;
        border-radius: 12px;
    }
    QLabel[class="groupTitle"] {
        font-weight: 700;
        color: #1f2a3d;
    }
    QToolButton[class="action"] {
        min-width: 26px;
        min-height: 26px;
        max-width: 26px;
        max-height: 26px;
        border: none;
        border-radius: 12px;
        background: transparent;
        padding: 0;
        margin: 0;
    }
    QToolButton[class="action"]:hover {
        background: transparent;
    }
    QToolButton[class="action"]::menu-indicator {
        image: none;
        width: 0px;
        height: 0px;
    }
    QFrame[class="fileModeCard"] {
        background: #ffffff;
        border: 1px solid #cad8ee;
        border-radius: 14px;
    }
    QFrame[class="fileModeCard"][hovered="true"] {
        background: #f2f7ff;
        border: 1px solid #8ea9df;
    }
    QPushButton[class="primary"] {
        background: __ACCENT__;
        border-color: __ACCENT__;
        color: __ACCENT_FG__;
        font-weight: 700;
    }
    QPushButton[class="primary"]:hover {
        background: __ACCENT__;
    }
    QPushButton[class="danger"] {
        background: #ffffff;
        border-color: #fb5e5e;
        color: #bc4357;
        font-weight: 700;
    }
    QPushButton[class="danger"]:hover {
        background: #ffffff;
    }
    QToolButton[class="power"] {
        min-width: 132px;
        min-height: 132px;
        max-width: 132px;
        max-height: 132px;
        border-radius: 66px;
        background: #6471f8;
        border: 2px solid #7b87ff;
        padding: 0px;
    }
    QToolButton[class="power"][state="off"] {
        background: #e6eef9;
        border: 2px solid #bfd2f0;
    }
    QToolButton[class="power"]:hover {
        background: #7480ff;
    }
    QToolButton[class="power"][state="off"]:hover {
        background: #edf3fb;
    }
    QLineEdit, QComboBox, QSpinBox, QTextEdit, QTableWidget {
        background: #ffffff;
        color: #142033;
        border: 1px solid #cedbea;
        border-radius: 10px;
        padding: 6px;
        selection-background-color: #bfd2f0;
    }
    QCheckBox {
        background: transparent;
        spacing: 8px;
        padding: 2px 0;
    }
    QCheckBox::indicator {
        width: 16px;
        height: 16px;
        border-radius: 5px;
        border: 1px solid #9bb1d2;
        background: #ffffff;
    }
    QCheckBox::indicator:unchecked:hover {
        background: #eef4ff;
    }
    QCheckBox::indicator:checked {
        border: 1px solid __ACCENT__;
        background: __ACCENT__;
        __CHECK_ICON__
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
        background: #ffffff;
        border: 1px solid #cedbea;
        border-radius: 8px;
        padding: 4px;
        outline: none;
        selection-background-color: __ACCENT__;
        selection-color: __ACCENT_FG__;
    }
    #DialogRoot QProgressBar {
        background: #eef4ff;
        border: 1px solid #cedbea;
        border-radius: 9px;
        padding: 0px;
        color: #1f2a3d;
        text-align: center;
    }
    #DialogRoot QProgressBar::chunk {
        background: __ACCENT__;
        border-radius: 7px;
    }
    QListWidget {
        background: #ffffff;
        border: 1px solid #cedbea;
        border-radius: 12px;
        padding: 8px;
        outline: none;
    }
    QListWidget::item {
        background: #f8fbff;
        border: 1px solid #d3e0ef;
        border-radius: 10px;
        padding: 10px;
        margin: 2px 0;
    }
    QListWidget::item:selected {
        background: #deebff;
        border: 1px solid #9cb7ea;
    }
    QListWidget::item:hover {
        background: #edf4ff;
    }
    QHeaderView::section {
        background: #edf3ff;
        color: #1f2a3d;
        border: none;
        padding: 6px;
    }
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
        border: 1px solid #cedbea;
        border-radius: 12px;
    }
    QListWidget#FilesList::item,
    QListWidget#ModFilesList::item {
        margin: 0px 0px 8px 0px;
    }
    QListWidget#FilesList::item:selected,
    QListWidget#ModFilesList::item:selected {
        color: #1f2a3d;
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
    QMenu {
        background: #ffffff;
        border: 1px solid #c9d7eb;
        border-radius: 8px;
        padding: 6px;
    }
    QMenu::item {
        padding: 7px 10px;
        border-radius: 6px;
    }
    QMenu::item:selected {
        background: #e7efff;
    }
    #ToggleStatusCard {
        border-radius: 14px;
    }
    #ToggleStatusDot {
        background: transparent;
        border-radius: 3px;
    }
    #ToggleStatusLabel {
        font-size: 11px;
        color: #6a7b98;
        background: transparent;
    }
    """
    return night, light


def _compute_dark(night_css: str) -> str:
    return (
        night_css
        .replace("#0f1420", "#151618")
        .replace("#101725", "#181a1d")
        .replace("#101726", "#181a1d")
        .replace("qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #0d1320, stop:0.62 #101827, stop:1 #172339)", "#15171a")
        .replace("qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #131d30, stop:0.68 #162238, stop:1 #1a2842)", "#1a1c20")
        .replace("qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #17253d, stop:1 #131d30)", "#181a1e")
        .replace("#141f32", "#181b1f")
        .replace("#151f33", "#181b1f")
        .replace("#1b2b45", "#20242a")
        .replace("#24304a", "#2e333b")
        .replace("#243550", "#31363f")
        .replace("#2a436a", "#373d46")
        .replace("#284061", "#363c45")
        .replace("#35527d", "#474d57")
        .replace("#21324f", "#23272d")
        .replace("#39547d", "#474e58")
        .replace("#2f8f5d", "#4d8b67")
        .replace("#5070a4", "#5c6777")
        .replace("#4b617f", "#515865")
        .replace("#18253d", "#1e2126")
        .replace("#2b446a", "#353a42")
        .replace("#111a2b", "#131518")
        .replace("#2f4468", "#363b45")
        .replace("#304463", "#3a4048")
        .replace("#4a628c", "#565d69")
        .replace("#5865f2", "#6366f1")
        .replace("#6773ff", "#7c85ff")
        .replace("#243552", "#272b33")
        .replace("#35517f", "#424751")
        .replace("#2d4268", "#31363f")
        .replace("#1d2940", "#202329")
        .replace("#141f32", "#181b1f")
        .replace("#2b3f63", "#2b3038")
        .replace("#1e2a43", "rgba(255, 255, 255, 0.02)")
        .replace("#2a3d61", "rgba(255, 255, 255, 0.045)")
        .replace("#4f73b3", "#5d6572")
        .replace("rgba(83, 108, 148, 0.25)", "rgba(255, 255, 255, 0.06)")
        .replace("qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #141e31, stop:1 #1a2942)", "#191c20")
        .replace("qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #1a2842, stop:1 #203252)", "#20242a")
        .replace("#2e466d", "#363b45")
        .replace("#8ea9df", "#596171")
        .replace("qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #324a73, stop:0.55 #283b5c, stop:1 #1d2b44)", "qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #5a5f67, stop:0.55 #484d55, stop:1 #373c43)")
        .replace("qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #3a5685, stop:0.55 #30486f, stop:1 #223451)", "qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #676d76, stop:0.55 #525861, stop:1 #3e434a)")
        .replace("background: #6366f1;", "background: #1f2329;")
        .replace("border-color: #7c85ff;", "border-color: #6b7280;")
        .replace("background: #272b33;", "background: #171a1f;")
        .replace("border: 1px solid #424751;", "border: 1px solid #5f6e8a;")
        .replace("background: #31363f;", "background: #1d2127;")
    )


def _compute_light_blue(light_css: str) -> str:
    return (
        light_css
        .replace("#eef2f8", "#e7f2ff")
        .replace("#f3f6fd", "#edf6ff")
        .replace("#f5f7fb", "#eaf3ff")
        .replace("#ffffff", "#fbfdff", 1)
        .replace("#ffffff", "#f9fcff", 1)
        .replace("#ffffff", "#f7fbff", 1)
        .replace("#f0f4fb", "#e3f0ff")
        .replace("background: #f4f7fc;", "background: qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #e4f0ff, stop:0.64 #f0f8ff, stop:1 #fbfdff);", 1)
        .replace("background: #ffffff;\n        border: 1px solid #d2ddeb;\n        border-radius: 16px;", "background: qlineargradient(x1:0, y1:1, x2:1, y2:0, stop:0 #eaf3ff, stop:0.68 #f7fbff, stop:1 #ffffff);\n        border: 1px solid #bfd4f3;\n        border-radius: 16px;", 1)
        .replace("background: #ffffff;\n        border: 1px solid #cad7ea;\n        border-radius: 16px;", "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #fafdff, stop:1 #e9f4ff);\n        border: 1px solid #b9d2f4;\n        border-radius: 16px;", 1)
        .replace("background: #ffffff;\n        border: 1px solid #cad8ee;\n        border-radius: 14px;", "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #eef6ff, stop:1 #fbfdff);\n        border: 1px solid #bdd5f7;\n        border-radius: 14px;", 1)
        .replace("background: #f2f7ff;", "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #dcecff, stop:1 #fafdff);", 1)
        .replace("background: #ffffff;\n        border: 1px solid #cedbea;\n        border-radius: 10px;\n        padding: 6px;\n        selection-background-color: #bfd2f0;", "background: #f6fbff;\n        border: 1px solid #bfd6f6;\n        border-radius: 10px;\n        padding: 6px;\n        selection-background-color: #b8d6ff;")
        .replace("background: #5865f2;", "background: #5a95ff;")
        .replace("border-color: #6773ff;", "border-color: #7aaeff;")
        .replace("background: #6d79ff;", "background: #6fa7ff;")
        .replace("background: #dfe9f7;", "background: #dcecff;")
        .replace("background: #e6eef9;", "background: #dbeaff;")
        .replace("background: #edf3fb;", "background: #e7f2ff;")
        .replace("border: 2px solid #bfd2f0;", "border: 2px solid #b1ccf7;")
        .replace("#d2ddeb", "#bfd4f3")
        .replace("#bfd2f0", "#b1ccf7")
        .replace("#dae7ff", "#d3e7ff")
        .replace("#e7efff", "#e3f0ff")
        .replace("#edf3ff", "#eaf4ff")
        .replace("#f5f8ff", "#eef6ff")
        .replace("#5f6cf7", "#5a95ff")
        .replace("#7480ff", "#76a7ff")
        .replace("#6773ff", "#78aaff")
    )


# --- New accent-based theme system ---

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
    color = QColor(str(accent_hex or ""))
    if not color.isValid():
        return "#ffffff"
    channels = (color.redF(), color.greenF(), color.blueF())

    def _linear(channel: float) -> float:
        if channel <= 0.03928:
            return channel / 12.92
        return ((channel + 0.055) / 1.055) ** 2.4

    red, green, blue = (_linear(value) for value in channels)
    luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    return "#142033" if luminance > 0.45 else "#ffffff"



def lighten(hex_color: str, factor: float) -> str:
    c = QColor(hex_color)
    h = c.hueF()
    s = c.saturationF()
    l = min(1.0, c.lightnessF() + (1.0 - c.lightnessF()) * factor)
    result = QColor()
    result.setHslF(h, s, l)
    return result.name()


def darken(hex_color: str, factor: float) -> str:
    c = QColor(hex_color)
    h = c.hueF()
    s = c.saturationF()
    l = max(0.0, c.lightnessF() * (1.0 - factor))
    result = QColor()
    result.setHslF(h, s, l)
    return result.name()


def _to_rgba(color: QColor, alpha: int) -> str:
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha})"


def generate_palette(accent_hex: str, mode: str) -> dict[str, str]:
    is_light = is_light_theme(mode)
    if is_light:
        on_top = accent_hex
        on_bottom = darken(accent_hex, 0.35)
        on_border = accent_hex
        glow = accent_hex
    else:
        on_top = lighten(accent_hex, 0.25)
        on_bottom = accent_hex
        on_border = lighten(accent_hex, 0.15)
        glow = accent_hex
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


def build_stylesheet(theme: str, chevron_icon: str = "", check_icon: str = "", accent: str | None = None) -> str:
    resolved = resolve_theme(theme)
    td = _get_theme(resolved)
    css = td.stylesheet if td else ""
    if not css:
        return ""
    arrow_rule = "image: none;"
    if chevron_icon:
        normalized_icon = chevron_icon.replace("\\", "/")
        arrow_rule = f'image: url("{normalized_icon}");'
    check_rule = "image: none;"
    if check_icon:
        normalized_check = check_icon.replace("\\", "/")
        check_rule = f'image: url("{normalized_check}");'
    css = css.replace("__COMBO_ARROW__", arrow_rule)
    css = css.replace("__CHECK_ICON__", check_rule)
    accent_fg = accent_foreground(accent) if accent else "#ffffff"
    css = css.replace("__ACCENT_FG__", accent_fg)
    if accent:
        c = QColor(accent)
        if is_light_theme(resolved):
            effective = accent
            tint = QColor(
                int(255 * 0.92 + c.red() * 0.08),
                int(255 * 0.92 + c.green() * 0.08),
                int(255 * 0.92 + c.blue() * 0.08),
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
    #Sidebar {{
        background: {tint_name};
    }}
    #ContentSurface {{
        background: {tint_name};
    }}
    """
        elif resolved == "dark":
            effective = QColor(
                int(c.red() * 0.35),
                int(c.green() * 0.35),
                int(c.blue() * 0.35),
            ).name()
        else:
            effective = QColor(
                int(c.red() * 0.60),
                int(c.green() * 0.60),
                int(c.blue() * 0.60),
            ).name()
        css = css.replace("__ACCENT__", effective)
    close_c = QColor(accent) if accent else QColor(DEFAULT_ACCENT)
    _light_close = is_light_theme(resolved)
    css = css.replace("__CLOSE_HOVER__", _to_rgba(close_c, 55 if _light_close else 105))
    css = css.replace("__CLOSE_PRESSED__", _to_rgba(close_c, 90 if _light_close else 165))
    return css
