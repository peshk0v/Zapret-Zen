"""Stage 3 Mods Manager widgets.

The Mods Manager is a dedicated surface, separate from the Services catalog:
mods are grouped into categories as flat terminal-like rows (no nested
cards), carry their own icon frame and status language, and open a dedicated
details/configuration dialog from the host window.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from zapret_zen.domain.models import DEFAULT_ACCENT_COLOR
from zapret_zen.services.smart_autoselect import normalize_domain
from zapret_zen.ui.design_system import DesignTokens, resolve_tokens

MOD_CATEGORY_ORDER: tuple[str, ...] = (
    "gaming",
    "streaming",
    "apps",
    "system",
    "other",
)

MOD_CATEGORY_LABELS: dict[str, tuple[str, str, str, str]] = {
    "gaming": (
        "Игры",
        "Gaming",
        "Игровые исправления, лаунчеры и игровые платформы",
        "Game fixes, launchers and gaming platforms",
    ),
    "streaming": (
        "Стриминг и медиа",
        "Streaming & media",
        "Видео, музыка и медиасервисы",
        "Video, music and media services",
    ),
    "apps": (
        "Приложения и сайты",
        "Apps & websites",
        "Приложения, сайты, работа и файлы",
        "Apps, websites, work and files",
    ),
    "system": (
        "Система и сеть",
        "System & network",
        "Системные, сетевые и сервисные инструменты",
        "System, network and platform tools",
    ),
    "other": (
        "Другое",
        "Other",
        "Прочие модификации",
        "Other modifications",
    ),
}

_MOD_CATEGORY_ALIASES: dict[str, str] = {
    "games": "gaming",
    "game": "gaming",
    "media": "streaming",
    "video": "streaming",
    "music": "streaming",
    "socials": "apps",
    "social": "apps",
    "workplace": "apps",
    "files": "apps",
    "office": "apps",
    "design": "apps",
    "messaging": "apps",
    "dev": "system",
    "platform": "system",
    "network": "system",
    "tools": "system",
    "utility": "system",
    "utilities": "system",
}

MOD_SETTING_ALIASES: dict[str, str] = {
    "ipset_mode": "zapret_ipset_mode",
    "game_mode": "zapret_game_filter_mode",
    "game_filter_mode": "zapret_game_filter_mode",
    "udp_exclude_ports": "zapret_udp_exclude_ports",
}

MOD_SETTING_ENUM_OPTIONS: dict[str, tuple[str, ...]] = {
    "zapret_ipset_mode": ("loaded", "none", "any"),
    "zapret_game_filter_mode": ("disabled", "tcp", "udp", "tcpudp"),
    "youtube_ws_mode": ("disabled", "ws-fake", "ws-disorder", "ws-disorder2"),
    "tg_proxy_media_mode": ("default", "media_fix", "empty"),
}

MOD_STATE_LABELS: dict[str, tuple[str, str]] = {
    "enabled": ("ВКЛЮЧЁН", "ENABLED"),
    "disabled": ("ВЫКЛЮЧЕН", "DISABLED"),
    "available": ("ДОСТУПЕН", "AVAILABLE"),
    "unavailable": ("НЕДОСТУПЕН", "UNAVAILABLE"),
    "error": ("ОШИБКА", "ERROR"),
    "loading": ("ЗАГРУЗКА", "LOADING..."),
}


def _translator_default(ru: str, en: str = "") -> str:
    return en or ru


def mod_category_id(value: object) -> str:
    """Map a manifest/catalog category to a Mods Manager group."""
    key = str(value or "").strip().lower()
    if key in MOD_CATEGORY_LABELS:
        return key
    return _MOD_CATEGORY_ALIASES.get(key, "other")


def split_mod_domains_text(raw: str) -> tuple[list[str], list[str]]:
    """Parse a user-entered domain list using the shared domain validator.

    Returns ``(valid, invalid)``.  Valid domains are normalized and
    deduplicated preserving input order; invalid tokens are returned verbatim
    so the UI can show exactly what needs fixing.
    """
    tokens = [token for token in re.split(r"[\s,;]+", str(raw or "")) if token.strip()]
    valid: list[str] = []
    invalid: list[str] = []
    for token in tokens:
        cleaned = token.strip()
        normalized = normalize_domain(cleaned.removeprefix("*.").rstrip("."))
        if normalized:
            if normalized not in valid:
                valid.append(normalized)
        else:
            invalid.append(cleaned)
    return valid, invalid


def normalize_mod_domain_list(values: object) -> tuple[list[str], list[str]]:
    """Normalize a list/iterable of domains, reporting invalid entries."""
    if isinstance(values, str):
        return split_mod_domains_text(values)
    valid: list[str] = []
    invalid: list[str] = []
    for item in values if isinstance(values, (list, tuple, set)) else []:
        text = str(item or "").strip()
        if not text:
            continue
        normalized = normalize_domain(text.removeprefix("*.").rstrip("."))
        if normalized:
            if normalized not in valid:
                valid.append(normalized)
        else:
            invalid.append(text)
    return valid, invalid


@dataclass
class ModCatalogEntry:
    id: str
    name: str
    description: str = ""
    category_id: str = "other"
    author: str = ""
    version: str = ""
    installed: bool = False
    enabled: bool = False
    available: bool = True
    state: str = "available"
    compatibility_error: str = ""
    load_error: str = ""
    source_url: str = ""
    changelog: str = ""
    icon_path: str = ""
    custom_domains: tuple[str, ...] = ()
    detected_domains: tuple[str, ...] = ()
    manifest: dict = field(default_factory=dict)
    path: str = ""
    settings: dict = field(default_factory=dict)
    search_text: str = ""


@dataclass
class ModCatalogCategory:
    id: str
    title: str
    description: str = ""
    entries: tuple[ModCatalogEntry, ...] = field(default_factory=tuple)


class ModElidedLabel(QLabel):
    """Single-line label that keeps full text in its tooltip."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__("", parent)
        self._full_text = ""
        self.setWordWrap(False)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.set_full_text(text)

    def full_text(self) -> str:
        return self._full_text

    def set_full_text(self, text: str) -> None:
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self.setAccessibleName(self._full_text)
        self._refresh_elision()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._refresh_elision()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._refresh_elision()

    def _refresh_elision(self) -> None:
        width = self.contentsRect().width()
        if width <= 0:
            super().setText(self._full_text)
            return
        metrics = QFontMetrics(self.font())
        super().setText(
            metrics.elidedText(self._full_text, Qt.TextElideMode.ElideRight, width)
        )


def _repolish(widget: QWidget) -> None:
    try:
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()
    except Exception:
        pass


class ModIconFrame(QWidget):
    """Theme-aware rounded icon frame for a mod SVG/PNG icon."""

    def __init__(self, size: int = 42, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = max(28, int(size))
        self.setFixedSize(self._size, self._size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._pixmap = QPixmap()
        self._icon_path = ""
        self._tokens: DesignTokens | None = None
        self._state = "available"
        self._hovered = False

    def set_tokens(self, tokens: DesignTokens) -> None:
        self._tokens = tokens
        self._rebuild_icon_pixmap()
        self.update()

    def set_state(self, state: str) -> None:
        state = str(state or "available")
        if self._state != state:
            self._state = state
            self._rebuild_icon_pixmap()
            self.update()

    def set_hovered(self, hovered: bool) -> None:
        hovered = bool(hovered)
        if self._hovered != hovered:
            self._hovered = hovered
            self.update()

    def set_icon_path(self, path: str) -> None:
        path = str(path or "")
        if path == self._icon_path and not self._pixmap.isNull():
            return
        self._icon_path = path
        self._rebuild_icon_pixmap()
        self.update()

    def set_icon(self, pixmap: QPixmap | None) -> None:
        self._pixmap = pixmap if isinstance(pixmap, QPixmap) else QPixmap()
        self.update()

    def _icon_color(self) -> QColor:
        tokens = self._tokens or resolve_tokens("dark", DEFAULT_ACCENT_COLOR)
        if self._state == "enabled":
            value = QColor(tokens.accent)
        elif self._state in {"unavailable", "error"}:
            value = QColor(tokens.danger)
        elif self._state == "disabled":
            value = QColor(tokens.text_muted)
        else:
            value = QColor(tokens.text)
        return value if value.isValid() else QColor(tokens.text)

    def _rebuild_icon_pixmap(self) -> None:
        path = self._icon_path
        if not path:
            self._pixmap = QPixmap()
            return
        if path.lower().endswith(".svg"):
            try:
                svg_markup = Path(path).read_text(encoding="utf-8")
            except Exception:
                svg_markup = ""
            if svg_markup:
                color = self._icon_color().name(QColor.NameFormat.HexRgb)
                renderer = QSvgRenderer(
                    QByteArray(svg_markup.replace("currentColor", color).encode("utf-8"))
                )
                if renderer.isValid():
                    physical = max(32, int(self._size * 2))
                    pixmap = QPixmap(physical, physical)
                    pixmap.fill(Qt.GlobalColor.transparent)
                    painter = QPainter(pixmap)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                    renderer.render(painter, QRectF(0, 0, physical, physical))
                    painter.end()
                    self._pixmap = pixmap
                    return
        self._pixmap = QPixmap(path)

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        tokens = self._tokens or resolve_tokens("dark", DEFAULT_ACCENT_COLOR)
        size = float(self._size)
        radius = max(9.0, size * 0.28)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        accent = QColor(tokens.accent)
        base_surface = QColor(tokens.surface_alt)
        state = self._state
        if state == "enabled":
            # Restrained accent glow around an active mod icon.
            for spread, alpha in ((2.6, 20), (1.3, 32)):
                glow = QColor(accent)
                glow.setAlpha(alpha)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(glow)
                painter.drawRoundedRect(
                    rect.adjusted(-spread, -spread, spread, spread),
                    radius + spread,
                    radius + spread,
                )
            # Blend the surface with the accent ourselves: tokens store CSS
            # rgba() strings that QColor does not parse reliably.
            fill = QColor(
                int(base_surface.red() * 0.86 + accent.red() * 0.14),
                int(base_surface.green() * 0.86 + accent.green() * 0.14),
                int(base_surface.blue() * 0.86 + accent.blue() * 0.14),
            )
            border = QColor(accent)
            border.setAlpha(180 if self._hovered else 150)
        elif state in {"unavailable", "error"}:
            fill = QColor(tokens.danger_bg)
            border = QColor(tokens.danger_border)
        elif state == "disabled":
            fill = QColor(tokens.surface_alt)
            border = QColor(tokens.border_subtle)
        elif self._hovered:
            fill = QColor(tokens.surface_hover)
            border = QColor(tokens.border_strong)
        else:
            fill = QColor(tokens.surface_alt)
            border = QColor(tokens.border)
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, radius, radius)
        if not self._pixmap.isNull():
            icon_side = max(16.0, size * 0.62)
            target = QRectF(
                (size - icon_side) / 2.0,
                (size - icon_side) / 2.0,
                icon_side,
                icon_side,
            )
            painter.setOpacity(0.62 if state in {"disabled", "unavailable", "error"} else 1.0)
            painter.drawPixmap(
                target,
                self._pixmap,
                QRectF(0, 0, self._pixmap.width(), self._pixmap.height()),
            )
        painter.end()


class ModStatusSpinner(QWidget):
    """Animated SVG spinner tinted with the current application accent."""

    def __init__(self, parent: QWidget | None = None, *, size: int = 16) -> None:
        super().__init__(parent)
        self._size = max(10, int(size))
        self.setFixedSize(self._size, self._size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._angle = 0.0
        self._accent = QColor(DEFAULT_ACCENT_COLOR)
        self._running = False
        self._tinted = QPixmap()
        self._svg_path = self._resolve_svg_path()
        self._renderer = self._build_renderer()
        self._timer = QTimer(self)
        self._timer.setInterval(70)
        self._timer.timeout.connect(self._advance)
        self._rerender()

    @staticmethod
    def _resolve_svg_path() -> Path:
        candidates = (
            Path(__file__).resolve().parents[3] / "ui_assets" / "icons" / "status_loading.svg",
            Path(__file__).resolve().parents[1] / "assets" / "icons" / "status_loading.svg",
        )
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return candidates[0]

    def _build_renderer(self) -> QSvgRenderer | None:
        if not self._svg_path.is_file():
            return None
        renderer = QSvgRenderer(str(self._svg_path))
        return renderer if renderer.isValid() else None

    def svg_path(self) -> str:
        return str(self._svg_path)

    def set_accent_color(self, color: QColor | str) -> None:
        value = QColor(color) if not isinstance(color, QColor) else QColor(color)
        if not value.isValid():
            value = QColor(DEFAULT_ACCENT_COLOR)
        if value != self._accent:
            self._accent = value
            self._rerender()

    def set_running(self, running: bool) -> None:
        running = bool(running)
        if self._running == running:
            return
        self._running = running
        if running:
            self._timer.start()
            self.setVisible(True)
        else:
            self._timer.stop()
            self._angle = 0.0
        self.update()

    def isRunning(self) -> bool:  # noqa: N802 - Qt naming parity
        return self._running

    def _advance(self) -> None:
        self._angle = (self._angle + 24.0) % 360.0
        self.update()

    def _rerender(self) -> None:
        dpr = 2.0
        physical = max(16, int(round(self._size * dpr)))
        pixmap = QPixmap(physical, physical)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._renderer is not None:
            self._renderer.render(painter, QRectF(0, 0, physical, physical))
        else:
            pen = QPen(QColor("#ffffff"), max(1.6, physical * 0.12))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawArc(
                QRectF(physical * 0.2, physical * 0.2, physical * 0.6, physical * 0.6),
                30 * 16,
                260 * 16,
            )
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(pixmap.rect(), self._accent)
        painter.end()
        pixmap.setDevicePixelRatio(dpr)
        self._tinted = pixmap
        self.update()

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        if not self._tinted.isNull():
            painter.translate(self.width() / 2.0, self.height() / 2.0)
            painter.rotate(self._angle)
            painter.translate(-self.width() / 2.0, -self.height() / 2.0)
            painter.drawPixmap(0, 0, self._tinted)
        painter.end()


class ModRow(QFrame):
    """One flat mod row: icon, text, status and a single action."""

    _TOGGLE_WIDTH = 64
    _TOGGLE_INSTALL_WIDTH = 88

    details_requested = Signal(str)
    toggle_requested = Signal(str, bool)
    install_requested = Signal(str)

    def __init__(
        self,
        entry: ModCatalogEntry,
        *,
        translator: Callable[[str, str], str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.mod_id = entry.id
        self._translator = translator or _translator_default
        self._tokens: DesignTokens | None = None
        self._entry = entry
        self._hovered = False
        self.setObjectName(f"ModRow_{entry.id}")
        self.setProperty("class", "modRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setMinimumHeight(66)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        root = QHBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(12)

        self._icon_frame = ModIconFrame(42, self)
        root.addWidget(self._icon_frame, 0, Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        self._name_label = ModElidedLabel(entry.name, self)
        self._name_label.setProperty("class", "modRowName")
        text_col.addWidget(self._name_label)
        self._desc_label = ModElidedLabel(
            entry.description or self._t("Без описания", "No description"), self
        )
        self._desc_label.setProperty("class", "modRowDesc")
        text_col.addWidget(self._desc_label)
        self._meta_label = ModElidedLabel("", self)
        self._meta_label.setProperty("class", "modRowMeta")
        text_col.addWidget(self._meta_label)
        root.addLayout(text_col, 1)

        status_col = QHBoxLayout()
        status_col.setContentsMargins(0, 0, 0, 0)
        status_col.setSpacing(6)
        self._spinner = ModStatusSpinner(self, size=14)
        self._spinner.hide()
        status_col.addWidget(self._spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        self._status_label = QLabel(self)
        self._status_label.setProperty("class", "modStatus")
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        status_col.addWidget(self._status_label, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(status_col)

        self._toggle_btn = QToolButton(self)
        self._toggle_btn.setObjectName(f"ModActionButton_{entry.id}")
        self._toggle_btn.setProperty("class", "modToggle")
        self._toggle_btn.setFixedSize(self._TOGGLE_WIDTH, 26)
        self._toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle_btn.clicked.connect(self._on_toggle_clicked)
        root.addWidget(self._toggle_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.set_tokens(resolve_tokens("dark", DEFAULT_ACCENT_COLOR))
        self.set_entry(entry)

    def _t(self, ru: str, en: str = "") -> str:
        return self._translator(ru, en or ru)

    def set_tokens(self, tokens: DesignTokens) -> None:
        self._tokens = tokens
        self._icon_frame.set_tokens(tokens)
        self._spinner.set_accent_color(tokens.accent)
        self.update()

    def entry(self) -> ModCatalogEntry:
        return self._entry

    def set_entry(self, entry: ModCatalogEntry) -> None:
        self._entry = entry
        self.mod_id = entry.id
        self.setObjectName(f"ModRow_{entry.id}")
        self._name_label.set_full_text(entry.name)
        self._desc_label.set_full_text(
            entry.description or self._t("Без описания", "No description")
        )
        meta_parts = []
        if entry.author:
            meta_parts.append(entry.author)
        if entry.version:
            meta_parts.append(f"v{entry.version}")
        meta_parts.append(
            self._t("установлен", "installed")
            if entry.installed
            else self._t("каталог", "catalog")
        )
        if entry.category_id:
            labels = MOD_CATEGORY_LABELS.get(entry.category_id, ("", "", "", ""))
            meta_parts.append(self._t(labels[0], labels[1]) if labels[0] else entry.category_id)
        self._meta_label.set_full_text(" · ".join(part for part in meta_parts if part))

        state = str(entry.state or ("available" if entry.available else "unavailable"))
        label_ru, label_en = MOD_STATE_LABELS.get(state, (state.upper(), state.upper()))
        self._status_label.setText(self._t(label_ru, label_en))
        self._status_label.setProperty("state", state)
        self._status_label.setToolTip(
            entry.compatibility_error
            or entry.load_error
            or self._t("Состояние модификации", "Modification state")
        )
        _repolish(self._status_label)

        loading = state == "loading"
        self._spinner.setVisible(loading)
        self._spinner.set_running(loading)
        self._icon_frame.set_state(state)

        self._toggle_btn.blockSignals(True)
        self._toggle_btn.setCheckable(bool(entry.installed and entry.available))
        toggle_width = self._TOGGLE_WIDTH
        if loading:
            self._toggle_btn.setEnabled(False)
            self._toggle_btn.setText(self._t("…", "..."))
            self._toggle_btn.setProperty("state", "loading")
        elif not entry.available:
            self._toggle_btn.setEnabled(False)
            self._toggle_btn.setChecked(False)
            self._toggle_btn.setText(self._t("Н/Д", "N/A"))
            self._toggle_btn.setProperty("state", "unavailable")
        elif entry.installed:
            self._toggle_btn.setEnabled(True)
            self._toggle_btn.setChecked(bool(entry.enabled))
            self._toggle_btn.setText("ON" if entry.enabled else "OFF")
            self._toggle_btn.setProperty("state", "on" if entry.enabled else "off")
        else:
            self._toggle_btn.setEnabled(True)
            self._toggle_btn.setChecked(False)
            self._toggle_btn.setText(self._t("УСТАНОВИТЬ", "INSTALL"))
            self._toggle_btn.setProperty("state", "install")
            toggle_width = self._TOGGLE_INSTALL_WIDTH
        self._toggle_btn.setFixedSize(toggle_width, 26)
        self._toggle_btn.setToolTip(
            self._t(
                "Включить или выключить мод" if entry.installed else "Установить мод",
                "Enable or disable this mod" if entry.installed else "Install this mod",
            )
        )
        self._toggle_btn.blockSignals(False)
        _repolish(self._toggle_btn)

        self._icon_frame.set_icon_path(entry.icon_path)
        self.setToolTip(
            "\n".join(
                item
                for item in (
                    entry.name,
                    entry.description,
                    entry.compatibility_error or entry.load_error,
                )
                if item
            )
        )
        self.updateGeometry()
        self.update()

    def _on_toggle_clicked(self) -> None:
        entry = self._entry
        if not entry.available or entry.state == "loading":
            return
        if entry.installed:
            self.toggle_requested.emit(entry.id, bool(self._toggle_btn.isChecked()))
        else:
            self.install_requested.emit(entry.id)

    def enterEvent(self, event: QEvent) -> None:
        self._hovered = True
        self._icon_frame.set_hovered(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hovered = False
        self._icon_frame.set_hovered(False)
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.details_requested.emit(self.mod_id)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        tokens = self._tokens or resolve_tokens("dark", DEFAULT_ACCENT_COLOR)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self._hovered:
            painter.setPen(QPen(QColor(tokens.border), 1.0))
            painter.setBrush(QColor(tokens.surface_hover))
            painter.drawRoundedRect(rect, 10.0, 10.0)
        else:
            painter.setPen(QPen(QColor(tokens.border_subtle), 1.0))
            painter.drawLine(rect.left() + 8, rect.bottom(), rect.right() - 8, rect.bottom())
        painter.end()


class ModsCatalogWidget(QWidget):
    """Grouped mods catalog: flat sections, live filter and loading state."""

    details_requested = Signal(str)
    toggle_requested = Signal(str, bool)
    install_requested = Signal(str)

    def __init__(
        self,
        *,
        translator: Callable[[str, str], str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._translator = translator or _translator_default
        self._tokens: DesignTokens | None = None
        self._entries: dict[str, ModCatalogEntry] = {}
        self._rows: dict[str, list[ModRow]] = {}
        self._sections: list[QWidget] = []
        self._section_records: list[dict] = []
        self._empty_label: QLabel | None = None
        self._loading_row: ModRow | None = None
        self._loading_host: QWidget | None = None
        self._loading = False
        self._filter_text = ""
        self._signature: tuple | None = None
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(0, 4, 0, 4)
        self._root.setSpacing(16)
        self.setObjectName("ModsCatalogWidget")

    def _t(self, ru: str, en: str = "") -> str:
        return self._translator(ru, en or ru)

    def set_tokens(self, tokens: DesignTokens) -> None:
        self._tokens = tokens
        for rows in self._rows.values():
            for row in rows:
                row.set_tokens(tokens)
        if self._loading_row is not None:
            self._loading_row.set_tokens(tokens)

    def filter_text(self) -> str:
        return self._filter_text

    def set_data(
        self,
        categories: list[ModCatalogCategory],
        *,
        loading: bool = False,
    ) -> None:
        signature = (
            bool(loading),
            tuple(
                (category.id, tuple(entry.id for entry in category.entries))
                for category in categories
            ),
        )
        entries: dict[str, ModCatalogEntry] = {}
        for category in categories:
            for entry in category.entries:
                entries[entry.id] = entry
        self._entries = entries
        self._loading = bool(loading)
        if signature != self._signature:
            if loading:
                self._rebuild_loading()
            else:
                self._rebuild(categories)
            self._signature = signature
            self._apply_filter_to_sections()
            return
        for mod_id, entry in entries.items():
            for row in self._rows.get(mod_id, []):
                row.set_entry(entry)
        self._apply_filter_to_sections()

    def set_filter(self, text: str) -> None:
        query = " ".join(str(text or "").strip().casefold().split())
        if query == self._filter_text:
            return
        self._filter_text = query
        self._apply_filter_to_sections()

    def _entry_matches(self, entry: ModCatalogEntry, query: str) -> bool:
        if not query:
            return True
        haystack = " ".join(
            item
            for item in (
                entry.id,
                entry.name,
                entry.description,
                entry.author,
                entry.category_id,
                entry.search_text,
            )
            if item
        ).casefold()
        return all(token in haystack for token in query.split())

    def _apply_filter_to_sections(self) -> None:
        query = self._filter_text
        any_visible = False
        for record in self._section_records:
            section = record["section"]
            rows = record["rows"]
            matches = [row for row in rows if self._entry_matches(row.entry(), query)]
            match_ids = {id(row) for row in matches}
            for row in rows:
                row.setVisible(id(row) in match_ids if query else True)
            section.setVisible(bool(matches))
            count_label = record.get("count_label")
            if isinstance(count_label, QLabel):
                count_label.setText(str(len(matches) if query else len(rows)))
            if matches:
                any_visible = True
        if isinstance(self._empty_label, QLabel):
            self._empty_label.setVisible(bool(query) and not any_visible and not self._loading)

    def _clear_sections(self) -> None:
        for rows in self._rows.values():
            for row in rows:
                row.setParent(None)
                row.deleteLater()
        for section in self._sections:
            section.setParent(None)
            section.deleteLater()
        if self._loading_host is not None:
            self._loading_host.setParent(None)
            self._loading_host.deleteLater()
        self._loading_host = None
        self._loading_row = None
        self._sections = []
        self._section_records = []
        self._rows = {}
        self._empty_label = None

    def _make_row(self, entry: ModCatalogEntry) -> ModRow:
        row = ModRow(entry, translator=self._translator)
        if self._tokens is not None:
            row.set_tokens(self._tokens)
        row.set_entry(entry)
        row.details_requested.connect(self.details_requested.emit)
        row.toggle_requested.connect(self.toggle_requested.emit)
        row.install_requested.connect(self.install_requested.emit)
        self._rows.setdefault(entry.id, []).append(row)
        return row

    def _section(
        self,
        *,
        object_name: str,
        title: str,
        count: int,
        description: str,
        entries: list[ModCatalogEntry],
    ) -> QWidget:
        section = QWidget(self)
        section.setObjectName(object_name)
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        title_label = QLabel(title, section)
        title_label.setProperty("class", "modSectionTitle")
        header.addWidget(title_label)
        count_label = QLabel(str(count), section)
        count_label.setProperty("class", "modSectionCount")
        header.addWidget(count_label)
        header.addStretch(1)
        layout.addLayout(header)
        if description:
            desc_label = QLabel(description, section)
            desc_label.setProperty("class", "modSectionDescription")
            desc_label.setWordWrap(True)
            layout.addWidget(desc_label)
        rows_layout = QVBoxLayout()
        rows_layout.setContentsMargins(0, 0, 0, 0)
        rows_layout.setSpacing(2)
        rows = [self._make_row(entry) for entry in entries]
        for row in rows:
            rows_layout.addWidget(row)
        layout.addLayout(rows_layout)
        self._sections.append(section)
        self._section_records.append(
            {
                "section": section,
                "rows": rows,
                "count_label": count_label,
            }
        )
        return section

    def _rebuild_loading(self) -> None:
        self._clear_sections()
        while self._root.count():
            item = self._root.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        host = QWidget(self)
        host.setObjectName("ModsLoadingSection")
        layout = QHBoxLayout(host)
        layout.setContentsMargins(10, 12, 10, 12)
        layout.setSpacing(10)
        spinner = ModStatusSpinner(host, size=18)
        if self._tokens is not None:
            spinner.set_accent_color(self._tokens.accent)
        spinner.set_running(True)
        spinner.show()
        layout.addWidget(spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        label = QLabel(self._t("Загружаем каталог модификаций…", "Loading the mod catalog…"), host)
        label.setProperty("class", "muted")
        layout.addWidget(label, 1)
        self._loading_host = host
        self._root.addWidget(host)
        self._root.addStretch(1)

    def _rebuild(self, categories: list[ModCatalogCategory]) -> None:
        self._clear_sections()
        while self._root.count():
            item = self._root.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        for category in categories:
            if not category.entries:
                continue
            section = self._section(
                object_name=f"ModsCategory_{category.id}",
                title=category.title.upper(),
                count=len(category.entries),
                description=category.description,
                entries=list(category.entries),
            )
            self._root.addWidget(section)
        self._empty_label = QLabel(self._t("Модификации не найдены", "No mods found"), self)
        self._empty_label.setObjectName("ModsEmptySearchLabel")
        self._empty_label.setProperty("class", "muted")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.hide()
        self._root.addWidget(self._empty_label)
        self._root.addStretch(1)

    def row_for(self, mod_id: str) -> ModRow | None:
        rows = self._rows.get(str(mod_id)) or []
        return rows[0] if rows else None

    def section_for(self, object_name: str) -> QWidget | None:
        return self.findChild(QWidget, object_name)

    def loading_row(self) -> ModRow | None:
        return self._loading_row
