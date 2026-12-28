"""Separate resizable Advanced Settings window with its own sidebar."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from zapret_zen.ui.theme import (
    DEFAULT_ACCENT,
    is_light_theme,
    resolve_design_tokens,
    resolve_theme,
)
from zapret_zen.ui.window_corners import linux_corner_radius


class _AdvancedResizeHandle(QWidget):
    """Invisible edge/corner grip for the frameless Advanced Settings window."""

    def __init__(self, parent: QWidget, edge: str, cursor) -> None:
        super().__init__(parent)
        self._edge = edge
        self.setCursor(cursor)
        self.setMouseTracking(True)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setStyleSheet("background: transparent; border: none;")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            owner = self.window()
            begin = getattr(owner, "_begin_window_resize", None)
            if callable(begin):
                begin(self._edge, event.globalPosition().toPoint())
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        owner = self.window()
        update = getattr(owner, "_update_window_resize", None)
        if (
            event.buttons() & Qt.MouseButton.LeftButton
            and callable(update)
            and bool(getattr(owner, "_manual_resize_active", False))
        ):
            update(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        owner = self.window()
        finish = getattr(owner, "_finish_window_resize", None)
        if callable(finish) and bool(getattr(owner, "_manual_resize_active", False)):
            finish()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _AdvancedSurfaceBorder(QWidget):
    """Transparent overlay that keeps the surface border above page widgets."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._border_color = QColor("#2f343c")
        self._top_left_radius = 18.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoFillBackground(False)
        self.setStyleSheet("background: transparent; border: none;")

    def set_border_color(self, color: object) -> None:
        value = QColor(color)
        if value.isValid():
            self._border_color = value
        self.update()

    def paintEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        width = float(max(0, self.width()))
        height = float(max(0, self.height()))
        if width <= 0.0 or height <= 0.0:
            return
        tl = max(0.0, min(self._top_left_radius, width / 2.0, height / 2.0))
        k = 0.5522847498
        inset = 0.5
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        border_path = QPainterPath()
        border_path.moveTo(width, inset)
        border_path.lineTo(inset + tl, inset)
        border_path.cubicTo(
            inset + tl - tl * k,
            inset,
            inset,
            inset + tl - tl * k,
            inset,
            inset + tl,
        )
        border_path.lineTo(inset, height)
        painter.setPen(QPen(self._border_color, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(border_path)
        # A crisp full-height sidebar/content separator matching main window.
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(QRectF(0.0, tl, 1.0, max(0.0, height - tl)), self._border_color)
        painter.end()


class _AdvancedContentSurface(QFrame):
    """Content pane with a rounded top-left corner and a continuous border."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fill_color = QColor("#15171a")
        self._border_color = QColor("#2f343c")
        self._top_left_radius = 18.0
        self._bottom_right_radius = 16.0
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self._border_overlay = _AdvancedSurfaceBorder(self)
        self._border_overlay.setGeometry(self.rect())

    def set_surface_colors(self, fill: object, border: object) -> None:
        fill_color = QColor(fill)
        border_color = QColor(border)
        if fill_color.isValid():
            self._fill_color = fill_color
        if border_color.isValid():
            self._border_color = border_color
        self._border_overlay.set_border_color(self._border_color)
        self.update()

    def raise_border(self) -> None:
        self._border_overlay.setGeometry(self.rect())
        self._border_overlay.raise_()

    def resizeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._border_overlay.setGeometry(self.rect())
        self._border_overlay.raise_()

    @staticmethod
    def _rounded_path(width: float, height: float, top_left: float, bottom_right: float) -> QPainterPath:
        tl = max(0.0, min(top_left, width / 2.0, height / 2.0))
        br = max(0.0, min(bottom_right, width / 2.0, height / 2.0))
        k = 0.5522847498
        path = QPainterPath()
        path.moveTo(tl, 0.0)
        path.lineTo(width, 0.0)
        path.lineTo(width, height - br)
        path.cubicTo(
            width,
            height - br + br * k,
            width - br + br * k,
            height,
            width - br,
            height,
        )
        path.lineTo(0.0, height)
        path.lineTo(0.0, tl)
        path.cubicTo(0.0, tl - tl * k, tl - tl * k, 0.0, tl, 0.0)
        path.closeSubpath()
        return path

    def paintEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        width = float(max(0, self.width()))
        height = float(max(0, self.height()))
        if width <= 0.0 or height <= 0.0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fill_path = self._rounded_path(width, height, self._top_left_radius, self._bottom_right_radius)
        painter.fillPath(fill_path, self._fill_color)
        painter.end()


class AdvancedSettingsWindow(QDialog):
    """Extension window of the main application (not a separate product)."""

    def __init__(
        self,
        parent: QWidget,
        title: str,
        pages: list[tuple[str, str, QWidget]],
        *,
        on_close: Callable[[], None] | None = None,
        on_page_changed: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("AdvancedSettingsWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowTitle(title)
        self.setModal(False)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumSize(860, 560)
        self.resize(1080, 720)
        self._on_close = on_close
        self._on_page_changed = on_page_changed
        self._keys: list[str] = []
        self._labels: dict[str, str] = {}
        self._pages: dict[str, QWidget] = {}
        self._current_key = ""
        self._dirty = False
        self._save_handler: Callable[[], bool | None] | None = None
        self._drag_pos: QPoint | None = None
        self._manual_resize_active = False
        self._resize_edge = ""
        self._resize_origin = QPoint()
        self._resize_rect: QRect | None = None
        self._resize_handles: dict[str, _AdvancedResizeHandle] = {}
        self._theme_light = False
        self._theme_background = "#181a1d"
        self._theme_text = "#d9e0f0"
        self._theme_border = "#2e333b"
        self._theme_accent = (191, 195, 201)
        self._heading_font = '"Space Grotesk", sans-serif'
        self._app_stylesheet = ""
        self._icon_dir = self._resolve_icon_dir(parent)
        self._corner_radius = (
            max(0, int(linux_corner_radius()))
            if sys.platform.startswith("linux")
            else (8 if sys.platform.startswith("win") else 0)
        )
        if self._corner_radius > 0:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        shell = QVBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        self.frame = QFrame(self)
        self.frame.setObjectName("AdvancedSettingsFrame")
        self.frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        frame_layout = QVBoxLayout(self.frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)
        frame_layout.setSpacing(0)
        shell.addWidget(self.frame)

        self.title_bar = QFrame(self.frame)
        self.title_bar.setObjectName("TitleBar")
        self.title_bar.setFixedHeight(52)
        title_row = QHBoxLayout(self.title_bar)
        title_row.setContentsMargins(12, 0, 12, 0)
        title_row.setSpacing(8)
        self.title_label = QLabel(title, self.title_bar)
        self.title_label.setProperty("class", "title")
        title_row.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        self.min_button = QToolButton(self.title_bar)
        self.min_button.setProperty("class", "window")
        self.min_button.setProperty("role", "min")
        self.min_button.setIconSize(QSize(15, 15))
        self.min_button.clicked.connect(self.showMinimized)
        self.close_button = QToolButton(self.title_bar)
        self.close_button.setProperty("class", "window")
        self.close_button.setProperty("role", "close")
        self.close_button.setIconSize(QSize(15, 15))
        self.close_button.clicked.connect(self.reject)
        title_row.addWidget(self.min_button, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.title_bar.installEventFilter(self)
        self.title_label.installEventFilter(self)
        frame_layout.addWidget(self.title_bar)

        body_layout = QHBoxLayout()
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)
        frame_layout.addLayout(body_layout, 1)

        self.sidebar_host = QWidget(self.frame)
        self.sidebar_host.setObjectName("AdvancedSettingsSidebarHost")
        self.sidebar_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        sidebar_host_layout = QVBoxLayout(self.sidebar_host)
        sidebar_host_layout.setContentsMargins(10, 10, 6, 12)
        sidebar_host_layout.setSpacing(0)
        self.sidebar = QListWidget(self.sidebar_host)
        self.sidebar.setObjectName("AdvancedSettingsSidebar")
        self.sidebar.setFixedWidth(210)
        self.sidebar.setFrameShape(QFrame.Shape.NoFrame)
        self.sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sidebar.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.sidebar.setUniformItemSizes(False)
        sidebar_host_layout.addWidget(self.sidebar, 1)
        body_layout.addWidget(self.sidebar_host)

        self.content_surface = _AdvancedContentSurface(self.frame)
        self.content_surface.setObjectName("AdvancedSettingsContentSurface")
        content_layout = QVBoxLayout(self.content_surface)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        body_layout.addWidget(self.content_surface, 1)

        self.stack = QStackedWidget(self.content_surface)
        self.stack.setObjectName("AdvancedSettingsStack")
        content_layout.addWidget(self.stack, 1)

        for key, label, widget in pages:
            self._keys.append(key)
            self._labels[key] = label
            self._pages[key] = widget
            self.sidebar.addItem(QListWidgetItem(label))
            self.stack.addWidget(widget)
        self._fit_sidebar_width()

        self.footer = QFrame(self.content_surface)
        self.footer.setObjectName("AdvancedSettingsFooter")
        self.footer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        footer_layout = QHBoxLayout(self.footer)
        footer_layout.setContentsMargins(28, 10, 28, 14)
        footer_layout.setSpacing(8)
        footer_layout.addStretch(1)
        content_layout.addWidget(self.footer, 0)

        self.save_button = QPushButton(self._t_save(), self.footer)
        self.save_button.setObjectName("AdvancedSettingsSaveButton")
        self.save_button.setProperty("class", "primary")
        self.save_button.setMinimumHeight(40)
        self.save_button.setMinimumWidth(160)
        self.save_button.setCursor(Qt.CursorShape.PointingHandCursor)
        save_font = self.save_button.font()
        save_font.setPointSize(11)
        save_font.setBold(True)
        self.save_button.setFont(save_font)
        self.save_button.setVisible(False)
        self.save_button.clicked.connect(self._on_save_clicked)
        footer_layout.addWidget(self.save_button, 0)
        self.content_surface.raise_border()
        self._save_opacity_effect = QGraphicsOpacityEffect(self.save_button)
        self._save_opacity_effect.setOpacity(1.0)
        self.save_button.setGraphicsEffect(self._save_opacity_effect)
        self._save_pulse_anim = QPropertyAnimation(self._save_opacity_effect, b"opacity", self)
        self._save_pulse_anim.setDuration(850)
        self._save_pulse_anim.setKeyValueAt(0.0, 1.0)
        self._save_pulse_anim.setKeyValueAt(0.5, 0.45)
        self._save_pulse_anim.setKeyValueAt(1.0, 1.0)
        self._save_pulse_anim.setLoopCount(-1)
        self._save_pulse_anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.footer.setVisible(False)

        self.sidebar.currentRowChanged.connect(self._on_row_changed)
        if self._keys:
            self.sidebar.setCurrentRow(0)
        self._setup_resize_handles()
        self._update_window_icons()
        self._rebuild_stylesheet()

    @staticmethod
    def _resolve_icon_dir(parent: QWidget | None):
        context = getattr(parent, "context", None)
        paths = getattr(context, "paths", None)
        ui_assets_dir = getattr(paths, "ui_assets_dir", None)
        if ui_assets_dir is None:
            return None
        icon_dir = ui_assets_dir / "icons"
        return icon_dir if icon_dir.is_dir() else None

    def _update_window_icons(self, light: bool | None = None) -> None:
        if light is None:
            light = self._theme_light
        suffix = "light" if light else "dark"
        icon_dir = self._icon_dir
        for button, name in (
            (self.min_button, f"window_min_{suffix}.svg"),
            (self.close_button, f"window_close_{suffix}.svg"),
        ):
            path = icon_dir / name if icon_dir is not None else None
            if path is not None and path.is_file():
                button.setIcon(QIcon(str(path)))
                button.setText("")
            else:
                button.setIcon(QIcon())
                button.setText("–" if button is self.min_button else "×")

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API
        if watched in (self.title_bar, self.title_label):
            event_type = event.type()
            if event_type == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.MouseButton.LeftButton:
                    handle = self.windowHandle()
                    if handle is not None:
                        try:
                            if handle.startSystemMove():
                                event.accept()
                                return True
                        except Exception:
                            pass
                    self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                    event.accept()
                    return True
            elif event_type == QEvent.Type.MouseMove:
                if (
                    self._drag_pos is not None
                    and event.buttons() & Qt.MouseButton.LeftButton
                    and not (self.isMaximized() or self.isFullScreen())
                ):
                    self.move(event.globalPosition().toPoint() - self._drag_pos)
                    event.accept()
                    return True
            elif event_type == QEvent.Type.MouseButtonRelease:
                if self._drag_pos is not None:
                    self._drag_pos = None
                    event.accept()
                    return True
            elif event_type == QEvent.Type.MouseButtonDblClick:
                if event.button() == Qt.MouseButton.LeftButton:
                    if self.isMaximized():
                        self.showNormal()
                    else:
                        self.showMaximized()
                    event.accept()
                    return True
        return super().eventFilter(watched, event)

    @staticmethod
    def _edge_cursor(edge: str):
        shapes = {
            "l": Qt.CursorShape.SizeHorCursor,
            "r": Qt.CursorShape.SizeHorCursor,
            "t": Qt.CursorShape.SizeVerCursor,
            "b": Qt.CursorShape.SizeVerCursor,
            "tl": Qt.CursorShape.SizeFDiagCursor,
            "br": Qt.CursorShape.SizeFDiagCursor,
            "tr": Qt.CursorShape.SizeBDiagCursor,
            "bl": Qt.CursorShape.SizeBDiagCursor,
        }
        return shapes.get(edge, Qt.CursorShape.ArrowCursor)

    def _setup_resize_handles(self) -> None:
        for edge in ("l", "r", "t", "b", "tl", "tr", "bl", "br"):
            handle = _AdvancedResizeHandle(self, edge, self._edge_cursor(edge))
            self._resize_handles[edge] = handle
        self._position_resize_handles()

    def _position_resize_handles(self) -> None:
        if not self._resize_handles:
            return
        width, height = self.width(), self.height()
        border = 6
        corner = 12
        rects = {
            "l": QRect(0, corner, border, max(0, height - 2 * corner)),
            "r": QRect(width - border, corner, border, max(0, height - 2 * corner)),
            "t": QRect(corner, 0, max(0, width - 2 * corner), border),
            "b": QRect(corner, height - border, max(0, width - 2 * corner), border),
            "tl": QRect(0, 0, corner, corner),
            "tr": QRect(width - corner, 0, corner, corner),
            "bl": QRect(0, height - corner, corner, corner),
            "br": QRect(width - corner, height - corner, corner, corner),
        }
        visible = not (self.isMaximized() or self.isFullScreen())
        for edge, handle in self._resize_handles.items():
            handle.setGeometry(rects.get(edge, QRect()))
            if visible:
                handle.show()
                handle.raise_()
            else:
                handle.hide()

    def _start_system_resize(self, edge: str) -> bool:
        if not sys.platform.startswith("linux") or not edge:
            return False
        handle = self.windowHandle()
        if handle is None:
            return False
        edges = None
        for letter, flag in (
            ("l", Qt.Edge.LeftEdge),
            ("r", Qt.Edge.RightEdge),
            ("t", Qt.Edge.TopEdge),
            ("b", Qt.Edge.BottomEdge),
        ):
            if letter in edge:
                edges = flag if edges is None else edges | flag
        if edges is None:
            return False
        try:
            return bool(handle.startSystemResize(edges))
        except Exception:
            return False

    def _begin_window_resize(self, edge: str, global_pos: QPoint) -> None:
        if self.isMaximized() or self.isFullScreen():
            return
        self._finish_window_resize()
        if self._start_system_resize(edge):
            return
        self._resize_edge = edge
        self._resize_origin = QPoint(global_pos)
        self._resize_rect = QRect(self.geometry())
        self._manual_resize_active = True

    def _update_window_resize(self, global_pos: QPoint) -> None:
        if not self._resize_edge or self._resize_rect is None:
            return
        delta = global_pos - self._resize_origin
        start = self._resize_rect
        edge = self._resize_edge
        left, top = start.x(), start.y()
        right = left + start.width()
        bottom = top + start.height()
        if "l" in edge:
            left += delta.x()
        if "r" in edge:
            right += delta.x()
        if "t" in edge:
            top += delta.y()
        if "b" in edge:
            bottom += delta.y()
        min_w, min_h = self.minimumWidth(), self.minimumHeight()
        if right - left < min_w:
            if "l" in edge:
                left = right - min_w
            else:
                right = left + min_w
        if bottom - top < min_h:
            if "t" in edge:
                top = bottom - min_h
            else:
                bottom = top + min_h
        self.setGeometry(left, top, right - left, bottom - top)

    def _finish_window_resize(self) -> None:
        self._resize_edge = ""
        self._resize_rect = None
        self._manual_resize_active = False

    def _on_row_changed(self, row: int) -> None:
        if row < 0 or row >= len(self._keys):
            return
        self._current_key = self._keys[row]
        self.stack.setCurrentIndex(row)
        callback = self._on_page_changed
        if callback is not None:
            try:
                callback(self._current_key)
            except Exception:
                pass

    @property
    def current_key(self) -> str:
        return self._current_key

    def page(self, key: str) -> QWidget | None:
        return self._pages.get(key)

    def show_page(self, key: str) -> None:
        if key in self._keys:
            self.sidebar.setCurrentRow(self._keys.index(key))

    def set_labels(self, labels: dict[str, str]) -> None:
        for index, key in enumerate(self._keys):
            label = labels.get(key)
            if label:
                self._labels[key] = label
                item = self.sidebar.item(index)
                if item is not None:
                    item.setText(label)
        self._fit_sidebar_width()

    def set_sidebar_title(self, text: str) -> None:
        # The window header already carries the Advanced Settings title; the
        # former sidebar caption is intentionally not shown.
        return None

    def _fit_sidebar_width(self) -> None:
        """Подгоняет ширину навигации под самую длинную подпись.

        sizeHintForColumn возвращает ширину пункта, а viewport списка уже
        внутреннего отступа/рамки; без их учёта обводка активного пункта
        выходит за пределы sidebar и обрезается.
        """
        try:
            needed = int(self.sidebar.sizeHintForColumn(0))
        except Exception:
            return
        try:
            inset = max(0, self.sidebar.width() - self.sidebar.viewport().width())
        except Exception:
            inset = 0
        if inset <= 0:
            inset = self.sidebar.frameWidth() * 2
        target = needed + inset + 10
        self.sidebar.setFixedWidth(max(176, min(252, target)))

    def apply_appearance(self, *, theme: str, accent_color: str, stylesheet: str = "") -> None:
        """Apply the main application's theme, accent and language-neutral styling."""
        theme_name = resolve_theme(str(theme or "system"))
        light = is_light_theme(theme_name)
        accent = QColor(str(accent_color or DEFAULT_ACCENT))
        if not accent.isValid():
            accent = QColor(DEFAULT_ACCENT)
        r, g, b = accent.red(), accent.green(), accent.blue()
        tokens = resolve_design_tokens(theme_name, accent.name())
        text = tokens.text
        self._theme_light = light
        self._theme_text = text
        self._theme_accent = (r, g, b)
        self._theme_background = tokens.bg
        self._theme_border = tokens.border
        self._heading_font = tokens.font_heading
        self._app_stylesheet = str(stylesheet or "")
        self.sidebar.setStyleSheet(
            "QListWidget#AdvancedSettingsSidebar {"
            " border: none; padding: 0px; background: transparent; outline: none; }"
            f"QListWidget#AdvancedSettingsSidebar::item {{"
            f" background: transparent; border: 1px solid transparent;"
            f" border-left: 3px solid transparent; color: {text};"
            " padding: 11px 12px; margin: 2px 0px; border-radius: 9px;"
            " font-size: 10pt; }"
            f"QListWidget#AdvancedSettingsSidebar::item:hover {{"
            f" background: rgba({r}, {g}, {b}, 0.10);"
            f" border: 1px solid rgba({r}, {g}, {b}, 0.35);"
            f" border-left: 3px solid rgba({r}, {g}, {b}, 0.60); }}"
            f"QListWidget#AdvancedSettingsSidebar::item:selected {{"
            f" background: rgba({r}, {g}, {b}, 0.22);"
            f" border: 1px solid rgba({r}, {g}, {b}, 0.60);"
            f" border-left: 3px solid {tokens.accent_text};"
            f" color: {text}; font-weight: 700; }}"
            f"QListWidget#AdvancedSettingsSidebar::item:selected:hover {{"
            f" background: rgba({r}, {g}, {b}, 0.28);"
            f" border: 1px solid rgba({r}, {g}, {b}, 0.72);"
            f" border-left: 3px solid {tokens.accent_text}; }}"
        )
        self._update_window_icons(light)
        self._rebuild_stylesheet()
        self._fit_sidebar_width()

    def _css_declarations(self, selector: str) -> dict[str, str]:
        """Последние объявления селектора из стиля main window (для совпадения тем)."""
        css = self._app_stylesheet
        if not css:
            return {}
        pattern = re.compile(
            r"(?m)^\s*" + re.escape(selector) + r"\s*\{([^}]*)\}"
        )
        declarations: dict[str, str] = {}
        for match in pattern.finditer(css):
            for chunk in match.group(1).split(";"):
                if ":" not in chunk:
                    continue
                key, value = chunk.split(":", 1)
                key = key.strip().lower()
                value = value.strip()
                if key and value:
                    declarations[key] = value
        return declarations

    def _main_css_value(self, selector: str, prop: str, fallback: str) -> str:
        return self._css_declarations(selector).get(prop, fallback)

    def _content_surface_colors(self) -> tuple[str, str]:
        declarations = self._css_declarations("#ContentSurface")
        fill = declarations.get("background", self._theme_background)
        border_decl = declarations.get("border-top") or declarations.get("border-left") or ""
        tokens = [part for part in border_decl.split() if part]
        border = tokens[-1] if tokens else self._theme_border
        return fill, border

    def _rebuild_stylesheet(self) -> None:
        radius = 0 if (self.isMaximized() or self.isFullScreen()) else self._corner_radius
        frame_background = self._main_css_value(
            "#RootFrame", "background", self._theme_background
        )
        title_background = self._main_css_value(
            "#TitleBar", "background", frame_background
        )
        sidebar_background = self._main_css_value(
            "#Sidebar", "background", frame_background
        )
        content_fill, content_border = self._content_surface_colors()
        self.content_surface.set_surface_colors(content_fill, content_border)
        self.content_surface.raise_border()
        css = (
            f"{self._app_stylesheet}\n"
            "QDialog#AdvancedSettingsWindow { background: transparent; border: none; }"
            f" QFrame#AdvancedSettingsFrame {{ background: {frame_background};"
            f" border: 1px solid {self._theme_border}; border-radius: {radius}px; }}"
            f" QFrame#TitleBar {{ background: {title_background}; border: none;"
            f" border-top-left-radius: {radius}px; border-top-right-radius: {radius}px; }}"
            f" QWidget#AdvancedSettingsSidebarHost {{ background: {frame_background};"
            " border: none; }"
            f" QListWidget#AdvancedSettingsSidebar {{ background: {sidebar_background};"
            " border: none; }"
            " QFrame#AdvancedSettingsContentSurface { background: transparent; border: none; }"
            " QStackedWidget#AdvancedSettingsStack { background: transparent; border: none; }"
            f" QFrame#AdvancedSettingsFooter {{ background: transparent; border: none;"
            f" border-top: 1px solid {self._theme_border}; }}"
        )
        self.setStyleSheet(css)

    def _t_save(self) -> str:
        return "Save"

    def _position_save_button(self) -> None:
        # The save button now lives in the content footer layout; keeping this
        # hook as a no-op preserves callers from the previous overlay design.
        pass

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._position_resize_handles()
        self._position_save_button()
        self.content_surface.raise_border()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._position_resize_handles()
        self._position_save_button()
        self.content_surface.raise_border()
        if self._dirty and self._save_pulse_anim is not None:
            if self._save_pulse_anim.state() != QPropertyAnimation.State.Running:
                self._save_pulse_anim.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self._save_pulse_anim is not None:
            self._save_pulse_anim.stop()
        if self._save_opacity_effect is not None:
            self._save_opacity_effect.setOpacity(1.0)
        super().hideEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._position_resize_handles()
            self._rebuild_stylesheet()

    def set_save_text(self, text: str) -> None:
        self.save_button.setText(str(text or "Save"))
        self._position_save_button()

    def set_save_handler(self, handler: Callable[[], bool | None] | None) -> None:
        self._save_handler = handler

    def mark_dirty(self) -> None:
        self._dirty = True
        self.footer.setVisible(True)
        self.save_button.setVisible(True)
        if self._save_pulse_anim is not None:
            self._save_pulse_anim.stop()
            if self._save_opacity_effect is not None:
                self._save_opacity_effect.setOpacity(1.0)
            self._save_pulse_anim.start()

    def clear_dirty(self) -> None:
        self._dirty = False
        if self._save_pulse_anim is not None:
            self._save_pulse_anim.stop()
        if self._save_opacity_effect is not None:
            self._save_opacity_effect.setOpacity(1.0)
        self.save_button.setVisible(False)
        self.footer.setVisible(False)

    def _on_save_clicked(self) -> None:
        handler = self._save_handler
        if callable(handler):
            try:
                result = handler()
            except Exception:
                return
            if result is False:
                return
        self.clear_dirty()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:
                pass
        event.ignore()
        self.hide()

    def reject(self) -> None:  # Esc hides the window instead of destroying it
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:
                pass
        self.hide()
