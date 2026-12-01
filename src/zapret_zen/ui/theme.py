from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from PySide6.QtGui import QColor

from zapret_zen.domain.models import ThemeDefinition


LIGHT_THEMES = {"light", "light blue"}

_THEME_REGISTRY: dict[str, ThemeDefinition] = {}

BUILTIN_THEME_VERSION = 4


def _compute_builtin_themes() -> dict[str, ThemeDefinition]:
    night_css, light_css = _build_base_css()
    dark_css = _compute_dark(night_css)
    oled_css = _compute_oled(dark_css)
    light_blue_css = _compute_light_blue(light_css)
    return {
        "light": ThemeDefinition(id="light", name={"ru": "Светлая", "en": "Light"}, is_light=True, stylesheet=light_css),
        "light blue": ThemeDefinition(id="light blue", name={"ru": "Светло-синяя", "en": "Light Blue"}, is_light=True, stylesheet=light_blue_css),
        "night": ThemeDefinition(id="night", name={"ru": "Ночная", "en": "Night"}, is_light=False, stylesheet=night_css),
        "dark": ThemeDefinition(id="dark", name={"ru": "Тёмно-серая", "en": "Dark Gray"}, is_light=False, stylesheet=dark_css),
        "oled": ThemeDefinition(id="oled", name={"ru": "Тёмная", "en": "Dark"}, is_light=False, stylesheet=oled_css),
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


def load_theme_registry(themes_dir: Path | str | None) -> None:
    global _THEME_REGISTRY
    _THEME_REGISTRY.clear()
    td = Path(themes_dir) if themes_dir else None
    if td is not None and td.is_dir():
        for json_path in sorted(td.glob("*.json")):
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
                tid = str(data.get("id", "") or "")
                if tid:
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
    return _THEME_REGISTRY.get(theme_id) or _THEME_REGISTRY.get("light")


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
        color: #e4e7eb;
        font-family: "JetBrains Sans", "Segoe UI Variable", "Segoe UI", "Arial", "Noto Sans", sans-serif;
        font-size: 13px;
    }
    #WindowShell {
        background: #131518;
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
        background: #131518;
        border: none;
        border-radius: 0px;
    }
    #TitleBar {
        background: #131518;
        border: none;
    }
    #Sidebar {
        background: #131518;
    }
    #Content {
        background: transparent;
        border: none;
    }
    #ContentSurface {
        background: #1a1d21;
        border-top: 1px solid #2a2e34;
        border-left: 1px solid #2a2e34;
        border-top-left-radius: 16px;
        border-top-right-radius: 0px;
        border-bottom-left-radius: 0px;
        border-bottom-right-radius: 16px;
    }
    QDialog#AppDialogWindow {
        background: transparent;
        border: none;
    }
    #DialogRoot {
        background: #1a1d21;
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
        background: __ACCENT__;
        color: #e4e7eb;
        border: 1px solid #3f454e;
        border-radius: 10px;
        padding: 8px 18px;
        font-weight: 600;
    }
    #DialogPrimaryButton:hover {
        background: __ACCENT__;
        border: 1px solid #4b525c;
    }
    #DialogSecondaryButton {
        background: transparent;
        color: #9ba2ab;
        border: 1px solid #343941;
        border-radius: 10px;
        padding: 8px 18px;
    }
    #DialogSecondaryButton:hover {
        background: rgba(255, 255, 255, 0.06);
        border: 1px solid #3f454e;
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
        background: #2a2e34;
        border: none;
        max-height: 1px;
    }
    #LoadingOverlay {
        background: rgba(9, 13, 22, 0.42);
    }
    #LoadingCard {
        background: #1a1d21;
        border: 1px solid #343941;
        border-radius: 16px;
    }
    QFrame[class="card"] {
        background: #1e2126;
        border: 1px solid #2a2e34;
        border-radius: 16px;
    }
    QLabel[class="cardTitle"] {
        font-family: "Medeo Sans", "JetBrains Sans", "Segoe UI", sans-serif;
        font-size: 15px;
        font-weight: 500;
        color: #eef1f4;
    }
    QFrame[class="modBadge"] {
        background: #1e2126;
        border: 1px solid #2a2e34;
        border-radius: 14px;
    }
    QFrame[class="modHero"] {
        background: #202429;
        border: 1px solid #343941;
        border-radius: 16px;
    }
    QFrame[class="modCard"] {
        background: #1a1d21;
        border: 1px solid #2a2e34;
        border-radius: 16px;
    }
    QFrame[class="modIconWrap"] {
        background: #23272d;
        border: 1px solid #343941;
        border-radius: 16px;
    }
    QLabel[class="title"] {
        font-family: "Medeo Sans", "JetBrains Sans", "Segoe UI", sans-serif;
        font-size: 18px;
        font-weight: 500;
        color: #f2f4f6;
    }
    #DashboardTitle {
        font-family: "Medeo Sans", "JetBrains Sans", "Segoe UI", sans-serif;
        font-size: 20px;
        font-weight: 500;
        padding: 0px;
        margin: 0px;
    }
    #DashboardPowerBlock {
        background: transparent;
    }
    QLabel[class="muted"] {
        color: #8c939c;
    }
    QLabel[class="modHint"] {
        color: #9ba2ab;
    }
    QLabel[class="modState"] {
        color: #f5f7f9;
        background: #23272d;
        border: 1px solid #343941;
        border-radius: 12px;
        padding: 6px 12px;
        font-weight: 600;
    }
    QLabel[class="modState"][state="enabled"] {
        background: rgba(44, 163, 93, 0.16);
        border: 1px solid #3f6f4f;
        color: #9ed3ad;
    }
    QLabel[class="modState"][state="installed"] {
        background: rgba(104, 137, 186, 0.16);
        border: 1px solid #3a414b;
        color: #e4e7eb;
    }
    QLabel[class="modState"][state="not installed"] {
        background: rgba(150, 164, 192, 0.12);
        border: 1px solid #3a414b;
        color: #9ba2ab;
    }
    QLabel[class="modMeta"] {
        color: #9ba2ab;
        background: #1e2126;
        border: 1px solid #2a2e34;
        border-radius: 12px;
        padding: 6px 12px;
    }
    #ModsSummaryChip, #ModsEnabledChip {
        border-radius: 12px;
    }
    #ModStateBadge, #ModMetaChip {
        border-radius: 12px;
    }
    QLabel[class="modBody"] {
        color: #cfd4da;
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
        min-width: 40px;
        min-height: 40px;
        max-width: 40px;
        max-height: 40px;
        border-radius: 10px;
        border: 1px solid transparent;
        background: transparent;
    }
    QToolButton[class="nav"]:hover {
        background: rgba(255, 255, 255, 0.045);
        border: 1px solid #343941;
    }
    QToolButton[class="nav"]:checked {
        background: #272b31;
        border: 1px solid #3f454e;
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
        background: #1e2126;
        border: 1px solid #343941;
        border-radius: 10px;
        padding: 8px 12px;
    }
    QPushButton:hover {
        background: #1e2126;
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
        background: #1e2126;
        border: 1px solid #343941;
        border-radius: 14px;
    }
    QFrame[class="fileModeCard"][hovered="true"] {
        background: #252a31;
        border: 1px solid #3f454e;
    }
    QPushButton[class="primary"] {
        background: __ACCENT__;
        border-color: __ACCENT__;
        color: #ffffff;
        font-weight: 600;
    }
    QPushButton[class="primary"]:hover {
        background: __ACCENT__;
    }
    QPushButton[class="danger"] {
        background: #1a1d21;
        border-color: #b4464f;
        color: #f2b8bd;
        font-weight: 600;
    }
    QPushButton[class="danger"]:hover {
        background: #1a1d21;
    }
    QToolButton[class="power"] {
        min-width: 132px;
        min-height: 132px;
        max-width: 132px;
        max-height: 132px;
        border-radius: 66px;
        background: __ACCENT__;
        border: 2px solid __ACCENT__;
        padding: 0px;
    }
    QToolButton[class="power"][state="off"] {
        background: #23272d;
        border: 2px solid #343941;
    }
    QToolButton[class="power"]:hover {
        background: __ACCENT__;
    }
    QToolButton[class="power"][state="off"]:hover {
        background: #2a2e34;
    }
    QTabWidget::pane {
        background: transparent;
        border: none;
    }
    QTabBar::tab {
        background: #171a1d;
        border: 1px solid #2c3138;
        border-radius: 8px;
        padding: 6px 16px;
        margin-right: 4px;
        color: #9ba2ab;
    }
    QTabBar::tab:selected {
        background: __ACCENT__;
        border-color: __ACCENT__;
        color: #ffffff;
    }
    QTabBar::tab:hover:!selected {
        background: #202329;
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
        background: #171a1d;
        border: 1px solid #2c3138;
        border-radius: 8px;
        color: #9ba2ab;
        font-size: 12px;
        padding: 4px 12px;
        margin: 0px;
    }
    QPushButton[class="settingsSegment"]:hover {
        background: #202329;
    }
    QPushButton[class="settingsSegment"]:checked {
        background: __ACCENT__ !important;
        color: #ffffff;
        border-color: __ACCENT__ !important;
    }
    QLineEdit, QComboBox, QTextEdit, QTableWidget {
        background: #171a1d;
        border: 1px solid #2c3138;
        border-radius: 10px;
        padding: 6px;
        selection-background-color: #3a414b;
    }
    QCheckBox {
        background: transparent;
        spacing: 8px;
        padding: 2px 0;
    }
    QCheckBox::indicator {
        width: 16px;
        height: 16px;
        border-radius: 6px;
        border: 1px solid #4a515b;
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
        background: #171a1d;
        border: 1px solid #2c3138;
        border-radius: 8px;
        padding: 4px;
        outline: none;
        selection-background-color: #3a414b;
    }
    #DialogRoot QProgressBar {
        background: #171a1d;
        border: 1px solid #2c3138;
        border-radius: 10px;
        padding: 0px;
        color: #e4e7eb;
        text-align: center;
    }
    #DialogRoot QProgressBar::chunk {
        background: __ACCENT__;
        border-radius: 8px;
    }
    QListWidget {
        background: #171a1d;
        border: 1px solid #2c3138;
        border-radius: 12px;
        padding: 8px;
        outline: none;
    }
    QListWidget::item {
        background: #1e2126;
        border: 1px solid #2a2e34;
        border-radius: 10px;
        padding: 10px;
        margin: 2px 0;
    }
    QListWidget::item:selected {
        background: #3a414b;
        border: 1px solid #4b525c;
    }
    QListWidget::item:hover {
        background: #24282e;
    }
    QHeaderView::section {
        background: #202429;
        color: #e6e9ed;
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
        border: 1px solid #343941;
        border-radius: 12px;
    }
    QListWidget#FilesList::item,
    QListWidget#ModFilesList::item {
        margin: 0px 0px 8px 0px;
    }
    QListWidget#FilesList::item:selected,
    QListWidget#ModFilesList::item:selected {
        color: #e4e7eb;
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
        background: #1a1d21;
        border: 1px solid #2c3138;
        border-radius: 8px;
        padding: 6px;
    }
    QMenu::item {
        padding: 7px 10px;
        border-radius: 6px;
    }
    QMenu::item:selected {
        background: #2a2f36;
    }
    #ToggleStatusCard {
        border-radius: 14px;
    }
    #ToggleStatusDot {
        background: transparent;
        border-radius: 4px;
    }
    #ToggleStatusLabel {
        font-size: 11px;
        color: #8c939c;
        background: transparent;
    }
    """

    light = """
    QWidget {
        color: #1b1e23;
        font-family: "JetBrains Sans", "Segoe UI Variable", "Segoe UI", "Arial", "Noto Sans", sans-serif;
        font-size: 13px;
    }
    #WindowShell {
        background: #f4f5f7;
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
        background: #f4f5f7;
        border: none;
        border-radius: 0px;
    }
    #TitleBar {
        background: #f4f5f7;
        border: none;
    }
    #Sidebar {
        background: #f4f5f7;
    }
    #Content {
        background: transparent;
        border: none;
    }
    #ContentSurface {
        background: #ffffff;
        border-top: 1px solid #e2e4e8;
        border-left: 1px solid #e2e4e8;
        border-top-left-radius: 16px;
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
        background: __ACCENT__;
        color: #ffffff;
        border: 1px solid #d5d8de;
        border-radius: 10px;
        padding: 8px 18px;
        font-weight: 600;
    }
    #DialogPrimaryButton:hover {
        background: __ACCENT__;
        border: 1px solid #c9ced6;
    }
    #DialogSecondaryButton {
        background: transparent;
        color: #5a616b;
        border: 1px solid #e2e4e8;
        border-radius: 10px;
        padding: 8px 18px;
    }
    #DialogSecondaryButton:hover {
        background: rgba(0, 0, 0, 0.04);
        border: 1px solid #d5d8de;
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
        background: #e2e4e8;
        border: none;
        max-height: 1px;
    }
    #LoadingOverlay {
        background: rgba(228, 236, 248, 0.58);
    }
    #LoadingCard {
        background: #ffffff;
        border: 1px solid #e2e4e8;
        border-radius: 16px;
    }
    QFrame[class="card"] {
        background: #ffffff;
        border: 1px solid #e2e4e8;
        border-radius: 16px;
    }
    QLabel[class="cardTitle"] {
        font-family: "Medeo Sans", "JetBrains Sans", "Segoe UI", sans-serif;
        font-size: 15px;
        font-weight: 500;
        color: #23262b;
    }
    QFrame[class="modBadge"] {
        background: #ffffff;
        border: 1px solid #e2e4e8;
        border-radius: 14px;
    }
    QFrame[class="modHero"] {
        background: #ffffff;
        border: 1px solid #e2e4e8;
        border-radius: 16px;
    }
    QFrame[class="modCard"] {
        background: #ffffff;
        border: 1px solid #e2e4e8;
        border-radius: 16px;
    }
    QFrame[class="modIconWrap"] {
        background: #f4f5f7;
        border: 1px solid #e2e4e8;
        border-radius: 16px;
    }
    QLabel[class="title"] {
        font-family: "Medeo Sans", "JetBrains Sans", "Segoe UI", sans-serif;
        font-size: 18px;
        font-weight: 500;
        color: #16181c;
    }
    #DashboardTitle {
        font-family: "Medeo Sans", "JetBrains Sans", "Segoe UI", sans-serif;
        font-size: 20px;
        font-weight: 500;
        padding: 0px;
        margin: 0px;
    }
    #DashboardPowerBlock {
        background: transparent;
    }
    QLabel[class="muted"] {
        color: #6b7280;
    }
    QLabel[class="modHint"] {
        color: #6b7280;
    }
    QLabel[class="modState"] {
        color: #2a2d33;
        background: #f4f5f7;
        border: 1px solid #e2e4e8;
        border-radius: 12px;
        padding: 6px 12px;
        font-weight: 600;
    }
    QLabel[class="modState"][state="enabled"] {
        background: #eef7f1;
        border: 1px solid #b8dbc6;
        color: #24653f;
    }
    QLabel[class="modState"][state="installed"] {
        background: #f4f5f7;
        border: 1px solid #e2e4e8;
        color: #3c4658;
    }
    QLabel[class="modState"][state="not installed"] {
        background: #f7f8fa;
        border: 1px solid #e2e4e8;
        color: #767d87;
    }
    QLabel[class="modMeta"] {
        color: #6b7280;
        background: #f7f8fa;
        border: 1px solid #e2e4e8;
        border-radius: 12px;
        padding: 6px 12px;
    }
    #ModsSummaryChip, #ModsEnabledChip {
        border-radius: 12px;
    }
    #ModStateBadge, #ModMetaChip {
        border-radius: 12px;
    }
    QLabel[class="modBody"] {
        color: #3a3f47;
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
        min-width: 40px;
        min-height: 40px;
        max-width: 40px;
        max-height: 40px;
        border-radius: 10px;
        border: 1px solid transparent;
        background: transparent;
    }
    QToolButton[class="nav"]:hover {
        background: #eceef1;
        border: 1px solid #e2e4e8;
    }
    QToolButton[class="nav"]:checked {
        background: #e6e9ee;
        border: 1px solid #c9ced6;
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
        background: #f4f5f7;
        border: 1px solid #e2e4e8;
        border-radius: 10px;
        padding: 8px 12px;
    }
    QPushButton:hover {
        background: #f4f5f7;
    }
    QTabWidget::pane {
        background: transparent;
        border: none;
    }
    QTabBar::tab {
        background: #f7f8fa;
        border: 1px solid #e2e4e8;
        border-radius: 8px;
        padding: 6px 16px;
        margin-right: 4px;
        color: #3d424a;
    }
    QTabBar::tab:selected {
        background: __ACCENT__;
        border-color: __ACCENT__;
        color: #ffffff;
    }
    QTabBar::tab:hover:!selected {
        background: #eceef1;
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
        background: #f7f8fa;
        border: 1px solid #e2e4e8;
        border-radius: 8px;
        color: #3d424a;
        font-size: 12px;
        padding: 4px 12px;
        margin: 0px;
    }
    QPushButton[class="settingsSegment"]:hover {
        background: #eceef1;
    }
    QPushButton[class="settingsSegment"]:checked {
        background: __ACCENT__ !important;
        color: #ffffff;
        border-color: __ACCENT__ !important;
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
        border: 1px solid #e2e4e8;
        border-radius: 14px;
    }
    QFrame[class="fileModeCard"][hovered="true"] {
        background: #f7f8fa;
        border: 1px solid #b9bfc9;
    }
    QPushButton[class="primary"] {
        background: __ACCENT__;
        border-color: __ACCENT__;
        color: #ffffff;
        font-weight: 600;
    }
    QPushButton[class="primary"]:hover {
        background: __ACCENT__;
    }
    QPushButton[class="danger"] {
        background: #ffffff;
        border-color: #c25a63;
        color: #a3404c;
        font-weight: 600;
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
        background: __ACCENT__;
        border: 2px solid __ACCENT__;
        padding: 0px;
    }
    QToolButton[class="power"][state="off"] {
        background: #eceef1;
        border: 2px solid #e2e4e8;
    }
    QToolButton[class="power"]:hover {
        background: __ACCENT__;
    }
    QToolButton[class="power"][state="off"]:hover {
        background: #eceef1;
    }
    QLineEdit, QComboBox, QTextEdit, QTableWidget {
        background: #ffffff;
        border: 1px solid #e2e4e8;
        border-radius: 10px;
        padding: 6px;
        selection-background-color: #e2e4e8;
    }
    QCheckBox {
        background: transparent;
        spacing: 8px;
        padding: 2px 0;
    }
    QCheckBox::indicator {
        width: 16px;
        height: 16px;
        border-radius: 6px;
        border: 1px solid #b9bfc9;
        background: #ffffff;
    }
    QCheckBox::indicator:unchecked:hover {
        background: #f4f5f7;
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
        border: 1px solid #e2e4e8;
        border-radius: 8px;
        padding: 4px;
        outline: none;
        selection-background-color: __ACCENT__;
        selection-color: #ffffff;
    }
    #DialogRoot QProgressBar {
        background: #f4f5f7;
        border: 1px solid #e2e4e8;
        border-radius: 10px;
        padding: 0px;
        color: #1b1e23;
        text-align: center;
    }
    #DialogRoot QProgressBar::chunk {
        background: __ACCENT__;
        border-radius: 8px;
    }
    QListWidget {
        background: #ffffff;
        border: 1px solid #e2e4e8;
        border-radius: 12px;
        padding: 8px;
        outline: none;
    }
    QListWidget::item {
        background: #fbfbfc;
        border: 1px solid #e2e4e8;
        border-radius: 10px;
        padding: 10px;
        margin: 2px 0;
    }
    QListWidget::item:selected {
        background: #e6e9ee;
        border: 1px solid #c9ced6;
    }
    QListWidget::item:hover {
        background: #eef0f3;
    }
    QHeaderView::section {
        background: #f4f5f7;
        color: #1b1e23;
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
        border: 1px solid #e2e4e8;
        border-radius: 12px;
    }
    QListWidget#FilesList::item,
    QListWidget#ModFilesList::item {
        margin: 0px 0px 8px 0px;
    }
    QListWidget#FilesList::item:selected,
    QListWidget#ModFilesList::item:selected {
        color: #1b1e23;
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
        border: 1px solid #e2e4e8;
        border-radius: 8px;
        padding: 6px;
    }
    QMenu::item {
        padding: 7px 10px;
        border-radius: 6px;
    }
    QMenu::item:selected {
        background: #eceef1;
    }
    #ToggleStatusCard {
        border-radius: 14px;
    }
    #ToggleStatusDot {
        background: transparent;
        border-radius: 4px;
    }
    #ToggleStatusLabel {
        font-size: 11px;
        color: #767d87;
        background: transparent;
    }
    """
    return night, light


def _recolor(css: str, mapping: dict[str, str]) -> str:
    for old in sorted(mapping, key=len, reverse=True):
        css = re.sub(re.escape(old) + r"(?![0-9a-fA-F])", mapping[old], css)
    return css


# night -> dark: same structure, pure neutral gray, a step lighter.
_NIGHT_TO_DARK: dict[str, str] = {
    "#101215": "#131416",
    "#131518": "#17181a",
    "#171a1d": "#1b1d1f",
    "#1a1d21": "#1e2022",
    "#1e2126": "#242628",
    "#202429": "#26282a",
    "#23272d": "#2a2c2f",
    "#252a31": "#2c2e32",
    "#272b31": "#2e3034",
    "#2a2e34": "#33353a",
    "#2c3138": "#36383d",
    "#343941": "#3f4147",
    "#3a414b": "#454750",
    "#3f454e": "#484b51",
    "#4b525c": "#545860",
    "#4a515b": "#53575f",
    "#e4e7eb": "#e6e7e9",
    "#e6e9ed": "#e9eaec",
    "#eef1f4": "#f0f1f2",
    "#f2f4f6": "#f4f5f6",
    "#f5f7f9": "#f6f7f8",
    "#cfd4da": "#d3d5d8",
    "#9ba2ab": "#a0a4a9",
    "#8c939c": "#92979c",
    "#767d87": "#7d8288",
}

# dark -> oled: the same ramp pulled down to near black.
_DARK_TO_OLED: dict[str, str] = {
    "#131416": "#08090a",
    "#17181a": "#0b0c0d",
    "#1b1d1f": "#101113",
    "#1e2022": "#121316",
    "#242628": "#16181b",
    "#26282a": "#181a1d",
    "#2a2c2f": "#1c1e21",
    "#2c2e32": "#1e2024",
    "#2e3034": "#212327",
    "#33353a": "#232529",
    "#36383d": "#26282c",
    "#3f4147": "#2e3035",
    "#454750": "#333539",
    "#484b51": "#363940",
    "#545860": "#404449",
    "#e6e7e9": "#e4e6e8",
    "#e9eaec": "#e7e9eb",
}

# light -> light blue: the same light ramp with a cool cast.
_LIGHT_TO_LIGHT_BLUE: dict[str, str] = {
    "#f4f5f7": "#eff4fa",
    "#f7f8fa": "#f3f8fd",
    "#eceef1": "#e9f0f9",
    "#e6e9ee": "#e4eefb",
    "#eef0f3": "#edf3fb",
    "#fbfbfc": "#fcfdff",
    "#e2e4e8": "#dfe8f5",
    "#d5d8de": "#cfdcf0",
    "#c9ced6": "#c6d5ea",
    "#b9bfc9": "#b8c9e2",
    "#1b1e23": "#1a2130",
    "#16181c": "#151b28",
    "#23262b": "#212a3a",
    "#2a2d33": "#28313f",
    "#3a3f47": "#384252",
    "#3d424a": "#3b465b",
    "#5a616b": "#556077",
    "#6b7280": "#64708a",
    "#767d87": "#717d93",
}


def _compute_dark(night_css: str) -> str:
    return _recolor(night_css, _NIGHT_TO_DARK)


def _compute_oled(dark_css: str) -> str:
    return _recolor(dark_css, _DARK_TO_OLED)


def _compute_light_blue(light_css: str) -> str:
    return _recolor(light_css, _LIGHT_TO_LIGHT_BLUE)


# --- New accent-based theme system ---

ACCENT_PALETTE: list[str] = [
    "#3b82f6",  # blue
    "#2f6fd0",  # indigo
    "#8b5cf6",  # violet
    "#ec4899",  # pink
    "#ef4444",  # red
    "#f97316",  # orange
    "#eab308",  # yellow
    "#22c55e",  # green
    "#06b6d4",  # cyan
]


def _hex_to_qcolor(hex_color: str) -> QColor:
    return QColor(hex_color)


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
    is_light = mode == "light"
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
    if theme in ("light",):
        return True
    if theme in ("dark", "oled"):
        return False
    td = _get_theme(theme)
    return td.is_light if td else False


def _relative_luminance(color: QColor) -> float:
    def channel(value: int) -> float:
        v = value / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(color.red()) + 0.7152 * channel(color.green()) + 0.0722 * channel(color.blue())


def accent_ink(accent: str) -> str:
    """Accent dark enough for white label text to keep a 4.5:1 contrast."""
    color = QColor(accent)
    guard = 0
    while _relative_luminance(color) > 0.183 and color.lightness() > 12 and guard < 24:
        color = color.darker(108)
        guard += 1
    return color.name()


def build_stylesheet(theme: str, chevron_icon: str = "", check_icon: str = "", accent: str | None = None) -> str:
    td = _get_theme(theme)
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
    if accent:
        css = css.replace("__ACCENT__", accent_ink(accent))
    _light_close = is_light_theme(theme)
    css = css.replace("__CLOSE_HOVER__", "rgba(0, 0, 0, 0.06)" if _light_close else "rgba(255, 255, 255, 0.10)")
    css = css.replace("__CLOSE_PRESSED__", "rgba(0, 0, 0, 0.10)" if _light_close else "rgba(255, 255, 255, 0.16)")
    return css
