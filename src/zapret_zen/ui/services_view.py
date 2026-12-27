"""Stage 2 Services catalog widgets.

The catalog is a structured, theme-aware view built on the Stage 1 design
system.  It is intentionally separate from the Dashboard: the Dashboard keeps
its single power button and compact status list, while Services shows the full
service catalog grouped by category plus pinned/favorite services.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from zapret_zen.domain.models import DEFAULT_ACCENT_COLOR
from zapret_zen.ui.design_system import DesignTokens, resolve_tokens


def _translator_default(ru: str, en: str = "") -> str:
    return en or ru


def availability_state(record: dict | None, *, checking: bool = False, error: str = "") -> str:
    """Normalize a stored availability record into a UI status key.

    Returns one of ``checking``, ``error``, ``available``, ``unavailable`` or
    ``unknown``.  Only real check results are considered; no optimistic
    "available" state is invented when a service was never checked.
    """
    if checking:
        return "checking"
    if str(error or "").strip():
        return "error"
    if not isinstance(record, dict) or not record:
        return "unknown"
    status = str(record.get("status") or "").strip().lower()
    if status == "error" or str(record.get("error") or "").strip():
        return "error"
    if status in {"checking", "running", "pending"}:
        return "checking"
    try:
        passed = int(record.get("passed_targets", 0) or 0)
        total = int(record.get("total_targets", 0) or 0)
    except (TypeError, ValueError):
        passed = 0
        total = 0
    if total > 0:
        return "available" if passed >= total else "unavailable"
    if status in {"ok", "available", "passed", "success"}:
        return "available"
    if status in {"unavailable", "failed", "blocked", "degraded"}:
        return "unavailable"
    if record.get("passed_targets") is not None and record.get("total_targets") is not None:
        return "available" if passed >= total else "unavailable"
    return "unknown"


def route_state(
    *,
    mode: str,
    enabled: bool,
    always_apply: bool = False,
    own_route_enabled: bool = False,
    own_strategy_id: str = "",
    global_strategy_id: str = "",
) -> str:
    """Return ``active`` / ``inactive`` / ``error`` for a service route."""
    if not enabled and not always_apply:
        return "inactive"
    mode = str(mode or "auto").strip().lower()
    if mode == "own":
        if not str(own_strategy_id or "").strip():
            return "error"
        return "active" if own_route_enabled else "inactive"
    if mode == "general":
        return "active" if str(global_strategy_id or "").strip() else "inactive"
    # Auto mode: the engine chooses its route automatically.  A selected
    # service is active, an unselected one is not configured.
    return "active" if (enabled or always_apply) else "inactive"


@dataclass(frozen=True)
class ServiceCatalogEntry:
    id: str
    name: str
    description: str = ""
    category_id: str = ""
    icon: str = ""
    enabled: bool = False
    always_apply: bool = False
    favorite: bool = False
    mode: str = "auto"
    strategy_id: str = ""
    availability: str = "unknown"
    availability_text: str = ""
    last_check: str = ""
    route_state: str = "inactive"
    route_active: bool = False
    checking: bool = False
    error: str = ""
    supported: bool = True


@dataclass(frozen=True)
class ServiceCatalogCategory:
    id: str
    title: str
    description: str = ""
    entries: tuple[ServiceCatalogEntry, ...] = field(default_factory=tuple)


class ServiceIconFrame(QWidget):
    """Rounded icon frame adapting to the current theme and accent colour."""

    def __init__(self, size: int = 44, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = max(24, int(size))
        self.setFixedSize(self._size, self._size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._pixmap = QPixmap()
        self._tokens: DesignTokens | None = None
        self._selected = False
        self._muted = False

    def set_tokens(self, tokens: DesignTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_icon(self, pixmap: QPixmap | None) -> None:
        self._pixmap = pixmap if isinstance(pixmap, QPixmap) else QPixmap()
        self.update()

    def set_selected(self, selected: bool) -> None:
        selected = bool(selected)
        if self._selected != selected:
            self._selected = selected
            self.update()

    def set_muted(self, muted: bool) -> None:
        muted = bool(muted)
        if self._muted != muted:
            self._muted = muted
            self.update()

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        tokens = self._tokens or resolve_tokens("dark", DEFAULT_ACCENT_COLOR)
        size = float(self._size)
        radius = max(8.0, size * 0.26)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        accent = QColor(tokens.accent)
        if self._selected:
            # Subtle accent glow around the selected frame.
            for spread, alpha in ((3.0, 22), (1.5, 34)):
                glow = QColor(accent)
                glow.setAlpha(alpha)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(glow)
                painter.drawRoundedRect(
                    rect.adjusted(-spread, -spread, spread, spread),
                    radius + spread,
                    radius + spread,
                )
        if self._selected:
            fill = QColor(tokens.accent_soft)
            border = QColor(tokens.accent_border)
        elif self._muted:
            fill = QColor(tokens.surface_alt)
            border = QColor(tokens.border_subtle)
        else:
            fill = QColor(tokens.surface_alt)
            border = QColor(tokens.border)
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, radius, radius)
        if not self._pixmap.isNull():
            painter.save()
            box = rect.adjusted(size * 0.20, size * 0.20, -size * 0.20, -size * 0.20)
            source_rect = QRectF(0, 0, float(self._pixmap.width()), float(self._pixmap.height()))
            if source_rect.width() > 0 and source_rect.height() > 0:
                scale = min(box.width() / source_rect.width(), box.height() / source_rect.height())
                width = source_rect.width() * scale
                height = source_rect.height() * scale
                target = QRectF(
                    box.center().x() - width / 2.0,
                    box.center().y() - height / 2.0,
                    width,
                    height,
                )
                painter.drawPixmap(target, self._pixmap, source_rect)
            painter.restore()
        painter.end()


class ServiceStatusSpinner(QWidget):
    """Small animated status spinner using the current application accent."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(12, 12)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._angle = 0.0
        self._accent = QColor(DEFAULT_ACCENT_COLOR)
        self._running = False
        self._timer = QTimer(self)
        self._timer.setInterval(70)
        self._timer.timeout.connect(self._advance)

    def set_accent_color(self, color: QColor | str) -> None:
        value = QColor(color) if not isinstance(color, QColor) else QColor(color)
        if not value.isValid():
            value = QColor(DEFAULT_ACCENT_COLOR)
        if value != self._accent:
            self._accent = value
            self.update()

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

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(2.0, 2.0, -2.0, -2.0)
        pen = QPen(self._accent, 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        start = int((-self._angle) * 16)
        painter.drawArc(rect, start, 230 * 16)
        painter.end()


def _repolish(widget: QWidget) -> None:
    try:
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()
    except Exception:
        pass


class ServiceTile(QFrame):
    """One clickable service entry in the catalog or pinned section."""

    details_requested = Signal(str)
    selection_toggled = Signal(str, bool)
    pin_toggled = Signal(str, bool)

    def __init__(
        self,
        entry: ServiceCatalogEntry,
        *,
        translator: Callable[[str, str], str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.service_id = entry.id
        self._translator = translator or _translator_default
        self._tokens: DesignTokens | None = None
        self._entry = entry
        self._hovered = False
        self.setObjectName(f"ServiceTile_{entry.id}")
        self.setProperty("class", "serviceTile")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(118)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        root = QHBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(12)

        self._icon_frame = ServiceIconFrame(44, self)
        root.addWidget(self._icon_frame, 0, Qt.AlignmentFlag.AlignTop)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(3)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)
        self._name_label = QLabel(entry.name, self)
        self._name_label.setProperty("class", "serviceTileName")
        self._name_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top_row.addWidget(self._name_label, 1)
        self._mode_chip = QLabel(self)
        self._mode_chip.setProperty("class", "serviceChip")
        self._mode_chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top_row.addWidget(self._mode_chip, 0, Qt.AlignmentFlag.AlignRight)
        text_box.addLayout(top_row)

        self._desc_label = QLabel(entry.description, self)
        self._desc_label.setProperty("class", "serviceTileDesc")
        self._desc_label.setWordWrap(False)
        self._desc_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        text_box.addWidget(self._desc_label)

        status_row_one = QHBoxLayout()
        status_row_one.setContentsMargins(0, 1, 0, 0)
        status_row_one.setSpacing(5)
        self._state_chip = QLabel(self)
        self._state_chip.setProperty("class", "serviceChip")
        self._route_chip = QLabel(self)
        self._route_chip.setProperty("class", "serviceChip")
        status_row_one.addWidget(self._state_chip)
        status_row_one.addWidget(self._route_chip)
        status_row_one.addStretch(1)
        text_box.addLayout(status_row_one)

        status_row_two = QHBoxLayout()
        status_row_two.setContentsMargins(0, 0, 0, 0)
        status_row_two.setSpacing(5)
        self._spinner = ServiceStatusSpinner(self)
        self._spinner.hide()
        self._availability_chip = QLabel(self)
        self._availability_chip.setProperty("class", "serviceChip")
        status_row_two.addWidget(self._spinner)
        status_row_two.addWidget(self._availability_chip)
        status_row_two.addStretch(1)
        text_box.addLayout(status_row_two)

        root.addLayout(text_box, 1)

        actions = QVBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        self._pin_btn = QToolButton(self)
        self._pin_btn.setObjectName(f"ServicePinButton_{entry.id}")
        self._pin_btn.setProperty("class", "servicePin")
        self._pin_btn.setCheckable(True)
        self._pin_btn.setFixedSize(26, 26)
        self._pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pin_btn.clicked.connect(self._on_pin_clicked)
        actions.addWidget(self._pin_btn, 0, Qt.AlignmentFlag.AlignRight)

        self._toggle_btn = QToolButton(self)
        self._toggle_btn.setObjectName(f"ServiceEnableButton_{entry.id}")
        self._toggle_btn.setProperty("class", "serviceToggle")
        self._toggle_btn.setCheckable(True)
        self._toggle_btn.setFixedSize(58, 24)
        self._toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle_btn.clicked.connect(self._on_toggle_clicked)
        actions.addWidget(self._toggle_btn, 0, Qt.AlignmentFlag.AlignRight)
        actions.addStretch(1)
        root.addLayout(actions, 0)

        self.set_tokens(resolve_tokens("dark", DEFAULT_ACCENT_COLOR))
        self.set_entry(entry, None)

    def _t(self, ru: str, en: str = "") -> str:
        return self._translator(ru, en or ru)

    def set_tokens(self, tokens: DesignTokens) -> None:
        self._tokens = tokens
        self._icon_frame.set_tokens(tokens)
        self._spinner.set_accent_color(tokens.accent)
        self.update()

    def entry(self) -> ServiceCatalogEntry:
        return self._entry

    def set_entry(self, entry: ServiceCatalogEntry, icon_pixmap: QPixmap | None) -> None:
        self._entry = entry
        self.service_id = entry.id
        self.setObjectName(f"ServiceTile_{entry.id}")
        self._name_label.setText(entry.name)
        self._name_label.setToolTip(entry.name)
        self._desc_label.setText(entry.description)
        self._desc_label.setToolTip(entry.description)
        self._icon_frame.set_icon(icon_pixmap)
        self._icon_frame.set_selected(bool(entry.enabled or entry.always_apply))
        self._icon_frame.set_muted(not bool(entry.enabled or entry.always_apply))

        mode = str(entry.mode or "auto").lower()
        mode_text = {"own": "OWN", "general": "GENERAL", "auto": "AUTO"}.get(mode, mode.upper())
        self._mode_chip.setText(self._t(*{
            "own": ("СВОЙ", "OWN"),
            "general": ("ОБЩИЙ", "GENERAL"),
            "auto": ("АВТО", "AUTO"),
        }.get(mode, (mode_text, mode_text))))
        self._mode_chip.setProperty("state", "mode")
        _repolish(self._mode_chip)

        enabled = bool(entry.enabled or entry.always_apply)
        self._state_chip.setText(
            self._t("ВКЛЮЧЕН", "ENABLED") if enabled else self._t("ВЫКЛЮЧЕН", "DISABLED")
        )
        self._state_chip.setProperty("state", "active" if enabled else "disabled")
        _repolish(self._state_chip)

        route_text, route_key = self._route_text(entry)
        self._route_chip.setText(route_text)
        self._route_chip.setProperty("state", route_key)
        _repolish(self._route_chip)

        availability_text, availability_key = self._availability_text(entry)
        self._availability_chip.setText(availability_text)
        self._availability_chip.setProperty("state", availability_key)
        _repolish(self._availability_chip)

        checking = bool(entry.checking or entry.availability == "checking" or entry.route_state == "checking")
        self._spinner.setVisible(checking)
        self._spinner.set_running(checking)

        self._pin_btn.blockSignals(True)
        self._pin_btn.setChecked(bool(entry.favorite))
        self._pin_btn.setText("★" if entry.favorite else "☆")
        self._pin_btn.setToolTip(
            self._t("Убрать из избранного", "Unpin service")
            if entry.favorite
            else self._t("Закрепить сервис", "Pin service")
        )
        self._pin_btn.blockSignals(False)

        self._toggle_btn.blockSignals(True)
        if entry.always_apply:
            self._toggle_btn.setChecked(True)
            self._toggle_btn.setText("ALWAYS")
            self._toggle_btn.setEnabled(False)
            self._toggle_btn.setProperty("state", "always")
        else:
            self._toggle_btn.setEnabled(True)
            self._toggle_btn.setChecked(enabled)
            self._toggle_btn.setText("ON" if enabled else "OFF")
            self._toggle_btn.setProperty("state", "on" if enabled else "off")
        self._toggle_btn.setToolTip(
            self._t("Настроен для маршрутизации", "Configured for routing")
            if enabled
            else self._t("Не участвует в маршрутизации", "Not configured for routing")
        )
        self._toggle_btn.blockSignals(False)
        _repolish(self._toggle_btn)

        details_tooltip = [
            entry.name,
            entry.description,
            self._t("Режим: ", "Mode: ") + mode_text,
            self._t("Доступность: ", "Availability: ") + (entry.availability_text or availability_text),
        ]
        if entry.last_check:
            details_tooltip.append(self._t("Последняя проверка: ", "Last check: ") + entry.last_check)
        if entry.error:
            details_tooltip.append(entry.error)
        self.setToolTip("\n".join(item for item in details_tooltip if item))
        self.updateGeometry()
        self.update()

    def _availability_text(self, entry: ServiceCatalogEntry) -> tuple[str, str]:
        key = entry.availability or "unknown"
        if key == "checking":
            return self._t("ПРОВЕРКА", "CHECKING"), "checking"
        if key == "error":
            return self._t("ОШИБКА", "ERROR"), "error"
        if entry.availability_text:
            return entry.availability_text.upper(), key if key in {"available", "unavailable"} else "unknown"
        mapping = {
            "available": ("ДОСТУПНО", "AVAILABLE"),
            "unavailable": ("НЕДОСТУПНО", "UNAVAILABLE"),
            "unknown": ("НЕ ПРОВЕРЯЛОСЬ", "NOT CHECKED"),
        }
        ru, en = mapping.get(key, mapping["unknown"])
        return self._t(ru, en), key if key in mapping else "unknown"

    def _route_text(self, entry: ServiceCatalogEntry) -> tuple[str, str]:
        state = entry.route_state or ("active" if entry.route_active else "inactive")
        if state == "checking":
            return self._t("ПРОВЕРКА", "CHECKING"), "checking"
        if state == "error":
            return self._t("ОШИБКА МАРШРУТА", "ROUTE ERROR"), "error"
        if state == "active":
            return self._t("МАРШРУТ АКТИВЕН", "ROUTE ACTIVE"), "active"
        return self._t("МАРШРУТ НЕАКТИВЕН", "ROUTE INACTIVE"), "inactive"

    def _on_pin_clicked(self) -> None:
        self.pin_toggled.emit(self.service_id, not bool(self._entry.favorite))

    def _on_toggle_clicked(self) -> None:
        if self._entry.always_apply:
            return
        self.selection_toggled.emit(self.service_id, not bool(self._entry.enabled))

    def enterEvent(self, event: QEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.details_requested.emit(self.service_id)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        tokens = self._tokens or resolve_tokens("dark", DEFAULT_ACCENT_COLOR)
        rect = QRectF(self.rect()).adjusted(4.0, 4.0, -4.0, -4.0)
        radius = 12.0
        selected = bool(self._entry.enabled or self._entry.always_apply)
        accent = QColor(tokens.accent)
        if selected or self._hovered:
            # Subtle accent-coloured shadow/glow.
            for spread, alpha in ((4.0, 14 if selected else 8), (2.0, 22 if selected else 12)):
                glow = QColor(accent)
                glow.setAlpha(alpha)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(glow)
                painter.drawRoundedRect(
                    rect.adjusted(-spread, -spread, spread, spread),
                    radius + spread,
                    radius + spread,
                )
        if selected:
            fill = QColor(tokens.surface_hover)
            border = QColor(tokens.accent_border)
        elif self._hovered:
            fill = QColor(tokens.surface_alt)
            border = QColor(tokens.border_strong)
        else:
            fill = QColor(tokens.surface)
            border = QColor(tokens.border)
        painter.setPen(QPen(border, 1.3 if selected else 1.0))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, radius, radius)
        painter.end()


class AdaptiveServiceGrid(QWidget):
    """Responsive grid that reflows service tiles by available width."""

    def __init__(self, parent: QWidget | None = None, *, min_tile_width: int = 300) -> None:
        super().__init__(parent)
        self._min_tile_width = max(200, int(min_tile_width))
        self._layout = QGridLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setHorizontalSpacing(12)
        self._layout.setVerticalSpacing(12)
        self._tiles: list[ServiceTile] = []
        self._columns = 0
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def tiles(self) -> list[ServiceTile]:
        return list(self._tiles)

    def set_tiles(self, tiles: list[ServiceTile]) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
        self._tiles = list(tiles)
        for tile in self._tiles:
            tile.setParent(self)
        self._columns = 0
        self._relayout(force=True)

    def clear_tiles(self) -> None:
        for tile in self._tiles:
            tile.setParent(None)
            tile.deleteLater()
        self._tiles = []
        while self._layout.count():
            self._layout.takeAt(0)
        self._columns = 0

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self, *, force: bool = False) -> None:
        count = len(self._tiles)
        if count == 0:
            if self._layout.count():
                while self._layout.count():
                    self._layout.takeAt(0)
            self._columns = 0
            return
        width = max(1, self.width())
        columns = max(1, width // self._min_tile_width)
        columns = max(1, min(columns, 3, count))
        if (
            not force
            and columns == self._columns
            and self._layout.count() == count
        ):
            return
        while self._layout.count():
            self._layout.takeAt(0)
        for row in range(self._layout.rowCount() + 1):
            self._layout.setRowStretch(row, 0)
        for col in range(4):
            self._layout.setColumnStretch(col, 0)
        for index, tile in enumerate(self._tiles):
            self._layout.addWidget(tile, index // columns, index % columns)
        for col in range(columns):
            self._layout.setColumnStretch(col, 1)
        self._layout.setRowStretch((count + columns - 1) // columns, 0)
        self._columns = columns
        self.updateGeometry()


class ServicesCatalogWidget(QWidget):
    """Structured services view: pinned section + category sections."""

    details_requested = Signal(str)
    selection_toggled = Signal(str, bool)
    pin_toggled = Signal(str, bool)

    def __init__(
        self,
        *,
        translator: Callable[[str, str], str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._translator = translator or _translator_default
        self._tokens: DesignTokens | None = None
        self._entries: dict[str, ServiceCatalogEntry] = {}
        self._tiles: dict[str, list[ServiceTile]] = {}
        self._grids: list[AdaptiveServiceGrid] = []
        self._sections: list[QWidget] = []
        self._signature: tuple | None = None
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(0, 4, 0, 4)
        self._root.setSpacing(18)
        self.setObjectName("ServicesCatalogWidget")

    def _t(self, ru: str, en: str = "") -> str:
        return self._translator(ru, en or ru)

    def set_tokens(self, tokens: DesignTokens) -> None:
        self._tokens = tokens
        for tiles in self._tiles.values():
            for tile in tiles:
                tile.set_tokens(tokens)

    def set_data(
        self,
        favorites: list[ServiceCatalogEntry],
        categories: list[ServiceCatalogCategory],
        *,
        icon_provider: Callable[[ServiceCatalogEntry], QPixmap] | None = None,
    ) -> None:
        signature = (
            tuple(entry.id for entry in favorites),
            tuple(
                (category.id, tuple(entry.id for entry in category.entries))
                for category in categories
            ),
        )
        entries: dict[str, ServiceCatalogEntry] = {}
        for entry in list(favorites) + [
            entry for category in categories for entry in category.entries
        ]:
            entries[entry.id] = entry
        self._entries = entries
        if signature != self._signature:
            self._rebuild(favorites, categories, icon_provider=icon_provider)
            self._signature = signature
            return
        for service_id, entry in entries.items():
            icon = icon_provider(entry) if icon_provider is not None else None
            for tile in self._tiles.get(service_id, []):
                tile.set_entry(entry, icon)

    def _clear_sections(self) -> None:
        for grid in self._grids:
            grid.clear_tiles()
        for section in self._sections:
            section.setParent(None)
            section.deleteLater()
        self._grids = []
        self._sections = []
        self._tiles = {}

    def _make_tile(
        self,
        entry: ServiceCatalogEntry,
        icon_provider: Callable[[ServiceCatalogEntry], QPixmap] | None,
    ) -> ServiceTile:
        tile = ServiceTile(entry, translator=self._translator)
        if self._tokens is not None:
            tile.set_tokens(self._tokens)
        icon = icon_provider(entry) if icon_provider is not None else None
        tile.set_entry(entry, icon)
        tile.details_requested.connect(self.details_requested.emit)
        tile.selection_toggled.connect(self.selection_toggled.emit)
        tile.pin_toggled.connect(self.pin_toggled.emit)
        self._tiles.setdefault(entry.id, []).append(tile)
        return tile

    def _section(
        self,
        *,
        object_name: str,
        title: str,
        count: int,
        description: str,
        entries: list[ServiceCatalogEntry],
        icon_provider: Callable[[ServiceCatalogEntry], QPixmap] | None,
    ) -> QWidget:
        section = QWidget(self)
        section.setObjectName(object_name)
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        title_label = QLabel(title, section)
        title_label.setProperty("class", "serviceSectionTitle")
        header.addWidget(title_label)
        count_label = QLabel(str(count), section)
        count_label.setProperty("class", "serviceSectionCount")
        header.addWidget(count_label)
        header.addStretch(1)
        layout.addLayout(header)
        if description:
            desc_label = QLabel(description, section)
            desc_label.setProperty("class", "serviceSectionDescription")
            desc_label.setWordWrap(True)
            layout.addWidget(desc_label)
        grid = AdaptiveServiceGrid(section)
        grid.setObjectName(f"{object_name}_Grid")
        tiles = [self._make_tile(entry, icon_provider) for entry in entries]
        grid.set_tiles(tiles)
        layout.addWidget(grid)
        self._grids.append(grid)
        self._sections.append(section)
        return section

    def _rebuild(
        self,
        favorites: list[ServiceCatalogEntry],
        categories: list[ServiceCatalogCategory],
        *,
        icon_provider: Callable[[ServiceCatalogEntry], QPixmap] | None,
    ) -> None:
        self._clear_sections()
        while self._root.count():
            item = self._root.takeAt(0)
            widget = item.widget()
            if widget is not None and widget not in self._sections:
                widget.setParent(None)
                widget.deleteLater()
        if favorites:
            favorite_section = self._section(
                object_name="ServicesFavoritesSection",
                title=self._t("ЗАКРЕПЛЁННЫЕ СЕРВИСЫ", "PINNED SERVICES"),
                count=len(favorites),
                description=self._t(
                    "Быстрый доступ к выбранным сервисам.",
                    "Quick access to the services you pinned.",
                ),
                entries=favorites,
                icon_provider=icon_provider,
            )
            self._root.addWidget(favorite_section)
        for category in categories:
            if not category.entries:
                continue
            section = self._section(
                object_name=f"ServicesCategory_{category.id}",
                title=category.title.upper(),
                count=len(category.entries),
                description=category.description,
                entries=list(category.entries),
                icon_provider=icon_provider,
            )
            self._root.addWidget(section)
        self._root.addStretch(1)

    def tile_for(self, service_id: str) -> ServiceTile | None:
        tiles = self._tiles.get(str(service_id)) or []
        return tiles[0] if tiles else None

    def section_for(self, object_name: str) -> QWidget | None:
        return self.findChild(QWidget, object_name)
