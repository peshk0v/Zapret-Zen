"""Stage 2 Services catalog widgets.

The catalog is a structured, theme-aware view built on the Stage 1 design
system.  It is intentionally separate from the Dashboard: the Dashboard keeps
its single power button and compact status list, while Services shows the full
service catalog grouped by category plus pinned/favorite services.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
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
    search_text: str = ""


@dataclass(frozen=True)
class ServiceCatalogCategory:
    id: str
    title: str
    description: str = ""
    entries: tuple[ServiceCatalogEntry, ...] = field(default_factory=tuple)


class ServiceIconFrame(QWidget):
    """Rounded, theme-aware frame for the bundled service PNG icon."""

    def __init__(self, size: int = 30, parent: QWidget | None = None) -> None:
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
        radius = max(7.0, size * 0.28)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        accent = QColor(tokens.accent)
        base = QColor(tokens.surface_alt)
        if self._selected:
            # Subtle accent glow around the selected frame.
            for spread, alpha in ((2.6, 20), (1.2, 32)):
                glow = QColor(accent)
                glow.setAlpha(alpha)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(glow)
                painter.drawRoundedRect(
                    rect.adjusted(-spread, -spread, spread, spread),
                    radius + spread,
                    radius + spread,
                )
            fill = QColor(
                int(base.red() * 0.86 + accent.red() * 0.14),
                int(base.green() * 0.86 + accent.green() * 0.14),
                int(base.blue() * 0.86 + accent.blue() * 0.14),
            )
            border = QColor(accent)
            border.setAlpha(170)
        elif self._muted:
            fill = QColor(tokens.surface_alt)
            border = QColor(tokens.border_subtle)
        else:
            fill = base
            border = QColor(tokens.border)
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, radius, radius)
        if not self._pixmap.isNull():
            painter.save()
            box = rect.adjusted(size * 0.22, size * 0.22, -size * 0.22, -size * 0.22)
            source = QRectF(0, 0, float(self._pixmap.width()), float(self._pixmap.height()))
            if source.width() > 0 and source.height() > 0:
                scale = min(box.width() / source.width(), box.height() / source.height())
                width = source.width() * scale
                height = source.height() * scale
                target = QRectF(
                    box.center().x() - width / 2.0,
                    box.center().y() - height / 2.0,
                    width,
                    height,
                )
                painter.drawPixmap(target, self._pixmap, source)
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


class ElidedLabel(QLabel):
    """Single-line label that elides text without hiding it from tooltips."""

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


class ServiceTile(QFrame):
    """One clickable compact service entry (name, description and statuses)."""

    details_requested = Signal(str)
    selection_toggled = Signal(str, bool)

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
        self.setMinimumSize(140, 120)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        self._icon_frame = ServiceIconFrame(30, self)
        header.addWidget(self._icon_frame, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._name_label = ElidedLabel(entry.name, self)
        self._name_label.setProperty("class", "serviceTileName")
        header.addWidget(self._name_label, 1, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(header)

        self._desc_label = ElidedLabel(entry.description, self)
        self._desc_label.setProperty("class", "serviceTileDesc")
        root.addWidget(self._desc_label)
        root.addStretch(1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(5)
        self._spinner = ServiceStatusSpinner(self)
        self._spinner.hide()
        footer.addWidget(self._spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        self._availability_dot = QLabel(self)
        self._availability_dot.setProperty("class", "serviceAvailabilityDot")
        self._availability_dot.setFixedSize(6, 6)
        footer.addWidget(self._availability_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self._availability_chip = QLabel(self)
        self._availability_chip.setProperty("class", "serviceAvailability")
        self._availability_chip.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        footer.addWidget(self._availability_chip, 1, Qt.AlignmentFlag.AlignVCenter)
        self._toggle_btn = QToolButton(self)
        self._toggle_btn.setObjectName(f"ServiceEnableButton_{entry.id}")
        self._toggle_btn.setProperty("class", "serviceToggle")
        self._toggle_btn.setCheckable(True)
        self._toggle_btn.setFixedSize(50, 26)
        self._toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle_btn.clicked.connect(self._on_toggle_clicked)
        footer.addWidget(self._toggle_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(footer)

        self.set_tokens(resolve_tokens("dark", DEFAULT_ACCENT_COLOR))
        self.set_entry(entry)

    def _t(self, ru: str, en: str = "") -> str:
        return self._translator(ru, en or ru)

    def set_tokens(self, tokens: DesignTokens) -> None:
        self._tokens = tokens
        self._spinner.set_accent_color(tokens.accent)
        self._icon_frame.set_tokens(tokens)
        selected = bool(self._entry.enabled or self._entry.always_apply)
        self._icon_frame.set_selected(selected)
        self._icon_frame.set_muted(not selected)
        self.update()

    def entry(self) -> ServiceCatalogEntry:
        return self._entry

    def set_entry(self, entry: ServiceCatalogEntry, icon_pixmap: QPixmap | None = None) -> None:
        self._entry = entry
        self.service_id = entry.id
        self.setObjectName(f"ServiceTile_{entry.id}")
        self._name_label.set_full_text(entry.name)
        self._desc_label.set_full_text(entry.description or self._t("Без описания", "No description"))

        enabled = bool(entry.enabled or entry.always_apply)
        self._icon_frame.set_selected(enabled)
        self._icon_frame.set_muted(not enabled)
        if icon_pixmap is not None:
            self._icon_frame.set_icon(icon_pixmap)
        availability_text, availability_key = self._availability_text(entry)
        self._availability_chip.setText(availability_text)
        self._availability_chip.setProperty("state", availability_key)
        self._availability_chip.setToolTip(
            self._t("Доступность: ", "Availability: ")
            + (entry.availability_text or availability_text)
        )
        _repolish(self._availability_chip)
        self._availability_dot.setProperty("state", availability_key)
        _repolish(self._availability_dot)

        checking = bool(
            entry.checking
            or entry.availability == "checking"
            or entry.route_state == "checking"
        )
        self._spinner.setVisible(checking)
        self._spinner.set_running(checking)
        self._availability_dot.setVisible(not checking)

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
            self._t("Доступность: ", "Availability: ")
            + (entry.availability_text or availability_text),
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
            return self._t("Проверка", "Checking"), "checking"
        if key == "error":
            return self._t("Ошибка", "Error"), "error"
        if key in {"available", "unavailable"}:
            return self._t(
                "Доступно" if key == "available" else "Недоступно",
                "Available" if key == "available" else "Unavailable",
            ), key
        custom = str(entry.availability_text or "").strip().casefold()
        if custom.startswith(("проверено", "checked")):
            return self._t("Проверено", "Checked"), "unknown"
        if custom in {"проверка", "checking"}:
            return self._t("Проверка", "Checking"), "checking"
        return self._t("Не проверено", "Not checked"), "unknown"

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
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        radius = 14.0
        selected = bool(self._entry.enabled or self._entry.always_apply)
        base = QColor(tokens.surface_alt)
        if selected:
            accent = QColor(tokens.accent)
            fill = QColor(
                int(base.red() * 0.86 + accent.red() * 0.14),
                int(base.green() * 0.86 + accent.green() * 0.14),
                int(base.blue() * 0.86 + accent.blue() * 0.14),
            )
            border = QColor(tokens.accent)
            border.setAlpha(190 if self._hovered else 150)
        elif self._hovered:
            fill = QColor(tokens.surface_hover)
            border = QColor(tokens.border_strong)
        else:
            fill = base
            border = QColor(tokens.border)
        painter.setPen(QPen(border, 1.2 if selected else 1.0))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, radius, radius)
        painter.end()


class AdaptiveServiceGrid(QWidget):
    """Responsive grid of square service tiles that reflows by width."""

    _SPACING = 12
    _TARGET_TILE = 188
    _MIN_TILE = 150
    _MAX_TILE = 236
    _HEIGHT_RATIO = 0.82

    def __init__(self, parent: QWidget | None = None, *, min_tile_width: int = _TARGET_TILE) -> None:
        super().__init__(parent)
        self._target_tile = max(120, int(min_tile_width))
        self._layout = QGridLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setHorizontalSpacing(self._SPACING)
        self._layout.setVerticalSpacing(self._SPACING)
        self._tiles: list[ServiceTile] = []
        self._columns = 0
        self._tile_side = 0
        self.setMinimumWidth(1)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def tiles(self) -> list[ServiceTile]:
        return list(self._tiles)

    def tile_side(self) -> int:
        return self._tile_side

    def column_count(self) -> int:
        return self._columns

    def set_tiles(self, tiles: list[ServiceTile]) -> None:
        next_tiles = list(tiles)
        if (
            len(next_tiles) == len(self._tiles)
            and all(a is b for a, b in zip(next_tiles, self._tiles))
            and self._layout.count() == len(next_tiles)
        ):
            return
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
        self._tiles = next_tiles
        for tile in self._tiles:
            tile.setParent(self)
        self._columns = 0
        self._tile_side = 0
        self._relayout(force=True)

    def clear_tiles(self) -> None:
        for tile in self._tiles:
            tile.setParent(None)
        self._tiles = []
        while self._layout.count():
            self._layout.takeAt(0)
        self._columns = 0
        self._tile_side = 0

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    def _grid_metrics(self, width: int) -> tuple[int, int]:
        spacing = self._SPACING
        columns = max(1, int(round((width + spacing) / (self._target_tile + spacing))))
        side = max(1, int((width - spacing * (columns - 1)) / columns))
        while columns > 1 and side < self._MIN_TILE:
            columns -= 1
            side = max(1, int((width - spacing * (columns - 1)) / columns))
        if columns == 1:
            side = max(self._MIN_TILE, min(side, self._MAX_TILE))
        return columns, side

    def _relayout(self, *, force: bool = False) -> None:
        count = len(self._tiles)
        if count == 0:
            if self._layout.count():
                while self._layout.count():
                    self._layout.takeAt(0)
            self._columns = 0
            self._tile_side = 0
            return
        width = max(1, self.width())
        grid_columns, side = self._grid_metrics(width)
        columns = max(1, min(grid_columns, count))
        if (
            not force
            and columns == self._columns
            and side == self._tile_side
            and self._layout.count() == count
        ):
            return
        while self._layout.count():
            self._layout.takeAt(0)
        for row in range(max(1, self._layout.rowCount()) + 1):
            self._layout.setRowStretch(row, 0)
        for col in range(max(1, self._layout.columnCount()) + 1):
            self._layout.setColumnStretch(col, 0)
        card_height = max(120, int(round(side * self._HEIGHT_RATIO)))
        for tile in self._tiles:
            tile.setFixedSize(side, card_height)
        for index, tile in enumerate(self._tiles):
            self._layout.addWidget(
                tile,
                index // columns,
                index % columns,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            )
        self._layout.setColumnStretch(columns, 1)
        self._layout.setRowStretch((count + columns - 1) // columns, 1)
        self._columns = columns
        self._tile_side = side
        self.updateGeometry()


class ServicesCatalogWidget(QWidget):
    """Structured services view: pinned section, categories and live filter."""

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
        self._icon_provider: Callable[[ServiceCatalogEntry], QPixmap] | None = None
        self._grids: list[AdaptiveServiceGrid] = []
        self._sections: list[QWidget] = []
        self._section_records: list[dict] = []
        self._empty_label: QLabel | None = None
        self._filter_text = ""
        self._signature: tuple | None = None
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(0, 4, 0, 4)
        self._root.setSpacing(16)
        self.setObjectName("ServicesCatalogWidget")

    def _t(self, ru: str, en: str = "") -> str:
        return self._translator(ru, en or ru)

    def set_tokens(self, tokens: DesignTokens) -> None:
        self._tokens = tokens
        for tiles in self._tiles.values():
            for tile in tiles:
                tile.set_tokens(tokens)

    def filter_text(self) -> str:
        return self._filter_text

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
        self._icon_provider = icon_provider
        if signature != self._signature:
            self._rebuild(favorites, categories, icon_provider=icon_provider)
            self._signature = signature
            self._apply_filter_to_sections()
            return
        for service_id, entry in entries.items():
            icon = icon_provider(entry) if icon_provider is not None else None
            for tile in self._tiles.get(service_id, []):
                tile.set_entry(entry, icon)
        self._apply_filter_to_sections()

    def set_filter(self, text: str) -> None:
        query = " ".join(str(text or "").strip().casefold().split())
        if query == self._filter_text:
            return
        self._filter_text = query
        self._apply_filter_to_sections()

    def _entry_matches(self, entry: ServiceCatalogEntry, query: str) -> bool:
        if not query:
            return True
        haystack = " ".join(
            item for item in (entry.id, entry.name, entry.description, entry.search_text) if item
        ).casefold()
        return all(token in haystack for token in query.split())

    def _apply_filter_to_sections(self) -> None:
        query = self._filter_text
        any_visible = False
        for record in self._section_records:
            section = record["section"]
            grid = record["grid"]
            all_tiles = record["tiles"]
            matches = [tile for tile in all_tiles if self._entry_matches(tile.entry(), query)]
            grid.set_tiles(matches)
            section.setVisible(bool(matches))
            count_label = record.get("count_label")
            if isinstance(count_label, QLabel):
                count_label.setText(str(len(matches) if query else len(all_tiles)))
            if matches:
                any_visible = True
        if isinstance(self._empty_label, QLabel):
            self._empty_label.setVisible(bool(query) and not any_visible)

    def _clear_sections(self) -> None:
        for tiles in self._tiles.values():
            for tile in tiles:
                tile.setParent(None)
                tile.deleteLater()
        for grid in self._grids:
            grid.clear_tiles()
        for section in self._sections:
            section.setParent(None)
            section.deleteLater()
        self._grids = []
        self._sections = []
        self._section_records = []
        self._tiles = {}
        self._empty_label = None

    def _make_tile(
        self,
        entry: ServiceCatalogEntry,
        icon_provider: Callable[[ServiceCatalogEntry], QPixmap] | None = None,
    ) -> ServiceTile:
        tile = ServiceTile(entry, translator=self._translator)
        if self._tokens is not None:
            tile.set_tokens(self._tokens)
        icon = icon_provider(entry) if icon_provider is not None else None
        tile.set_entry(entry, icon)
        tile.details_requested.connect(self.details_requested.emit)
        tile.selection_toggled.connect(self.selection_toggled.emit)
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
        icon_provider: Callable[[ServiceCatalogEntry], QPixmap] | None = None,
    ) -> QWidget:
        section = QWidget(self)
        section.setObjectName(object_name)
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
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
        self._section_records.append(
            {
                "section": section,
                "grid": grid,
                "tiles": tiles,
                "count_label": count_label,
            }
        )
        return section

    def _rebuild(
        self,
        favorites: list[ServiceCatalogEntry],
        categories: list[ServiceCatalogCategory],
        *,
        icon_provider: Callable[[ServiceCatalogEntry], QPixmap] | None = None,
    ) -> None:
        self._clear_sections()
        while self._root.count():
            item = self._root.takeAt(0)
            widget = item.widget()
            if widget is not None:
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
        self._empty_label = QLabel(
            self._t("Ничего не найдено", "No services found"), self
        )
        self._empty_label.setObjectName("ServicesEmptySearchLabel")
        self._empty_label.setProperty("class", "muted")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.hide()
        self._root.addWidget(self._empty_label)
        self._root.addStretch(1)

    def tile_for(self, service_id: str) -> ServiceTile | None:
        tiles = self._tiles.get(str(service_id)) or []
        return tiles[0] if tiles else None

    def section_for(self, object_name: str) -> QWidget | None:
        return self.findChild(QWidget, object_name)
