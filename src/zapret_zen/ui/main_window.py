from __future__ import annotations

import sys
import ctypes
if sys.platform.startswith("win"):
    import ctypes.wintypes  # noqa: F401 — регистрирует ctypes.wintypes для nativeEvent
import tempfile
import json
import uuid
import math
import os
import platform
import random
import re
import shutil
import subprocess
import time
import threading
import webbrowser
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from zapret_zen import __version__
from zapret_zen.domain import ComponentDefinition, ComponentState, ConfigProfile
from zapret_zen.domain.routing import (
    RoutingRule,
    merge_smart_rules,
    normalize_hosts,
    normalize_rules,
    reorder_items,
)
from zapret_zen.ui.advanced_settings import AdvancedSettingsWindow
from zapret_zen.ui.smart_autoselect_chart import SmartAutoselectChart
from zapret_zen.services.service_catalog import (
    SERVICE_CATEGORIES,
    SERVICE_PRESETS,
    ServiceCategory,
    ServicePreset,
)
from PySide6.QtCore import QAbstractAnimation, QCoreApplication, QEasingCurve, QEvent, QEventLoop, QObject, QPoint, QPointF, QRect, QRectF, QSize, QSizeF, Qt, QTimer, Signal, QPropertyAnimation, QParallelAnimationGroup, Property, QByteArray, QVariantAnimation
from PySide6.QtGui import QAction, QActionGroup, QColor, QCloseEvent, QFont, QFontDatabase, QFontMetrics, QIcon, QImage, QKeyEvent, QKeySequence, QLinearGradient, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QShortcut, QTextCharFormat, QTextCursor, QTextDocument
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractScrollArea,
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsBlurEffect,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPushButton,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedLayout,
    QStackedWidget,
    QStyle,
    QStyleOptionButton,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QInputDialog,
    QLayout,
    QProgressBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetItem,
)

from zapret_zen.bootstrap import ApplicationContext
from zapret_zen.services import core_bridge, platform_compat
from zapret_zen.services.routing_api import ApiError, RoutingApiClient
from zapret_zen.ui.theme import (
    ACCENT_PALETTE,
    DEFAULT_ACCENT,
    THEME_MODES,
    accent_foreground,
    build_stylesheet,
    generate_palette,
    is_light_theme,
    load_theme_registry,
    resolve_theme,
)
from zapret_zen.ui.window_corners import linux_corner_radius, linux_outer_shadow_margin
from zapret_zen.ui.service_card_base import BaseServiceCard
from zapret_zen.ui.pages import ComponentsPage, LogsPage

from zapret_zen.services import translation as _tr
from zapret_zen.services.strategy_meta import general_option_label
from zapret_zen.services.zapret_v2_state import youtube_ws_effective


def _startup_trace(message: str) -> None:
    try:
        path = Path(tempfile.gettempdir()) / "zapret_zen_startup_trace.log"
        with path.open("a", encoding="utf-8", errors="replace") as stream:
            stream.write(f"[{datetime.now().isoformat(timespec='seconds')}] {message}\n")
    except Exception:
        pass


_HOME_PROFILE_WIDTH = 140
_HOME_PROFILE_HEIGHT = 32


class WindowsTaskbarIntegration:
    TBPF_NOPROGRESS = 0
    TBPF_INDETERMINATE = 1
    TBPF_NORMAL = 2
    TBPF_ERROR = 4
    TBPF_PAUSED = 8

    FLASHW_STOP = 0
    FLASHW_TRAY = 0x00000002
    FLASHW_TIMERNOFG = 0x0000000C

    def __init__(self) -> None:
        self._available = platform.system().lower() == "windows"
        self._taskbar: ctypes.c_void_p | None = None
        if not self._available:
            return
        try:
            self._init_taskbar()
        except Exception:
            self._available = False
            self._taskbar = None

    def _init_taskbar(self) -> None:
        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", ctypes.c_ulong),
                ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8),
            ]

            def __init__(self, value: str) -> None:
                import uuid

                item = uuid.UUID(str(value).strip("{}"))
                bytes_le = item.bytes_le
                self.Data1 = int.from_bytes(bytes_le[0:4], "little")
                self.Data2 = int.from_bytes(bytes_le[4:6], "little")
                self.Data3 = int.from_bytes(bytes_le[6:8], "little")
                self.Data4 = (ctypes.c_ubyte * 8).from_buffer_copy(bytes_le[8:16])

        ole32 = ctypes.windll.ole32
        ole32.CoInitialize(None)
        clsid_taskbar = GUID("{56FDF344-FD6D-11D0-958A-006097C9A090}")
        iid_taskbar = GUID("{602D4995-B13A-429B-A66E-1935E44F4317}")
        taskbar = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(
            ctypes.byref(clsid_taskbar),
            None,
            0x1,
            ctypes.byref(iid_taskbar),
            ctypes.byref(taskbar),
        )
        if hr != 0 or not taskbar.value:
            raise OSError(f"ITaskbarList3 unavailable: HRESULT {hr}")
        self._taskbar = taskbar
        self._call_taskbar(3, ctypes.c_long)

    def _call_taskbar(self, index: int, restype: object, *args: object) -> int:
        if self._taskbar is None:
            return -1
        vtable = ctypes.cast(self._taskbar, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        argtypes = [ctypes.c_void_p]
        for arg in args:
            if isinstance(arg, int):
                argtypes.append(ctypes.c_void_p if arg > 0xFFFFFFFF else ctypes.c_uint)
            else:
                argtypes.append(type(arg))
        prototype = ctypes.WINFUNCTYPE(restype, *argtypes)
        method = prototype(vtable[index])
        return int(method(self._taskbar, *args))

    def set_progress_state(self, hwnd: int, state: int) -> None:
        if not self._available or not hwnd:
            return
        try:
            prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)
            vtable = ctypes.cast(self._taskbar, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents if self._taskbar else None
            if vtable is None:
                return
            method = prototype(vtable[10])
            method(self._taskbar, ctypes.c_void_p(hwnd), int(state))
        except Exception:
            self._available = False

    def set_progress_value(self, hwnd: int, value: int, maximum: int = 100) -> None:
        if not self._available or not hwnd:
            return
        try:
            prototype = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_ulonglong,
                ctypes.c_ulonglong,
            )
            vtable = ctypes.cast(self._taskbar, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents if self._taskbar else None
            if vtable is None:
                return
            method = prototype(vtable[9])
            method(self._taskbar, ctypes.c_void_p(hwnd), max(0, int(value)), max(1, int(maximum)))
        except Exception:
            self._available = False

    def flash_attention(self, hwnd: int) -> None:
        if not self._available or not hwnd:
            return

        class FLASHWINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_uint),
                ("hwnd", ctypes.c_void_p),
                ("dwFlags", ctypes.c_uint),
                ("uCount", ctypes.c_uint),
                ("dwTimeout", ctypes.c_uint),
            ]

        try:
            info = FLASHWINFO(
                ctypes.sizeof(FLASHWINFO),
                ctypes.c_void_p(hwnd),
                self.FLASHW_TRAY | self.FLASHW_TIMERNOFG,
                0,
                0,
            )
            ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
        except Exception:
            pass


@dataclass(slots=True)
class NavItem:
    key: str
    icon_file: str
    tooltip: str


@dataclass(slots=True)
class StatusBadge:
    key: str
    icon_file: str
    title: str
    title_label: QLabel
    icon_label: QLabel
    value_label: QLabel


class _UiSignals(QObject):
    toggle_done = Signal()
    component_action_done = Signal(str)
    general_test_progress = Signal(object)
    general_test_done = Signal(object)
    update_check_done = Signal(object, bool)
    update_check_progress = Signal(object)
    update_prepare_done = Signal(object)
    update_prepare_progress = Signal(object)
    update_install_done = Signal(object)
    update_install_progress = Signal(object)
    update_stage_done = Signal(object)
    page_payload_ready = Signal(str, object)


class SidebarPanel(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._border_color = QColor("#24304a")
        self._cut_size = 18
        self._highlight_rect = QRect(0, 0, 0, 0)
        self._highlight_fill = QColor(69, 81, 109, 72)
        self._highlight_border = QColor("#4f73b3")
        self._highlight_animation: QPropertyAnimation | None = None
        self._accent_color = QColor(DEFAULT_ACCENT)

    def set_accent_color(self, color: QColor) -> None:
        self._accent_color = QColor(color)
        self._recalc_highlight_colors()

    def _recalc_highlight_colors(self) -> None:
        accent = self._accent_color
        light = is_light_theme(self._theme_name) if hasattr(self, '_theme_name') else False
        if light:
            self._highlight_fill = QColor(accent.red(), accent.green(), accent.blue(), 118)
            self._highlight_border = QColor(accent.red(), accent.green(), accent.blue(), 200)
        else:
            self._highlight_fill = QColor(accent.red(), accent.green(), accent.blue(), 68)
            self._highlight_border = QColor(accent.red(), accent.green(), accent.blue(), 180)
        self.update()

    def set_theme(self, theme: str) -> None:
        theme = resolve_theme(theme)
        self._theme_name = theme
        light = is_light_theme(theme)
        if light:
            self._border_color = QColor("#d2ddeb")
        elif theme == "night":
            self._border_color = QColor("#24304a")
        else:
            self._border_color = QColor("#2f333a")
        self._recalc_highlight_colors()

    def paintEvent(self, event: QEvent) -> None:
        super().paintEvent(event)
        if not self._highlight_rect.isNull():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(self._highlight_border, 1))
            painter.setBrush(self._highlight_fill)
            painter.drawRoundedRect(QRectF(self._highlight_rect), 12, 12)

    def _get_highlight_rect(self) -> QRect:
        return QRect(self._highlight_rect)

    def _set_highlight_rect(self, rect: QRect) -> None:
        self._highlight_rect = QRect(rect)
        self.update()

    highlightRect = Property(QRect, _get_highlight_rect, _set_highlight_rect)

    def move_highlight(self, rect: QRect, *, animated: bool = True) -> None:
        target = QRect(rect)
        if target.isNull():
            return
        if self._highlight_animation is not None:
            self._highlight_animation.stop()
        if not animated or self._highlight_rect.isNull():
            self._highlight_rect = target
            self.update()
            return
        animation = QPropertyAnimation(self, b"highlightRect", self)
        animation.setDuration(260)
        animation.setStartValue(self._highlight_rect)
        animation.setEndValue(target)
        animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        animation.start()
        self._highlight_animation = animation

    def clear_highlight(self) -> None:
        if self._highlight_animation is not None:
            self._highlight_animation.stop()
            self._highlight_animation = None
        self._highlight_rect = QRect()
        self.update()



class AnimatedNavButton(QToolButton):
    _BASE_ICON_SIZE = 26.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hover_progress = 0.0
        self._icon_scale = 1.0
        self._light_theme = False
        self._theme_name = "night"
        self._accent_color = QColor(DEFAULT_ACCENT)
        self._anims: list[QPropertyAnimation] = []
        self._tilt_x = 0.0
        self._tilt_y = 0.0

    def set_nav_theme(self, theme: str) -> None:
        theme = resolve_theme(theme)
        self._theme_name = theme
        self._light_theme = is_light_theme(theme)
        self.update()

    def setChecked(self, checked: bool) -> None:
        super().setChecked(checked)
        self._animate_property(b"iconScale", self._icon_scale, 1.12 if checked else 1.0, 300)

    def set_accent_color(self, color: QColor | str) -> None:
        if isinstance(color, str):
            color = QColor(color)
        self._accent_color = color
        self.update()

    def _animate_property(self, name: bytes, start: float, end: float, duration: int) -> None:
        animation = QPropertyAnimation(self, name, self)
        animation.setStartValue(start)
        animation.setEndValue(end)
        animation.setDuration(duration)
        animation.setEasingCurve(QEasingCurve.Type.OutBack)
        animation.finished.connect(lambda: self._anims.remove(animation) if animation in self._anims else None)
        self._anims.append(animation)
        animation.start()

    def _hover_scale_target(self) -> float:
        return 1.12 if self.isChecked() else 1.035

    def enterEvent(self, event: QEvent) -> None:
        self._animate_property(b"hoverProgress", self._hover_progress, 1.0, 280)
        self._animate_property(b"iconScale", self._icon_scale, self._hover_scale_target(), 300)
        self._animate_property(b"tiltX", self._tilt_x, random.uniform(-1.0, 1.0), 350)
        self._animate_property(b"tiltY", self._tilt_y, random.uniform(-1.0, 1.0), 350)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._animate_property(b"hoverProgress", self._hover_progress, 0.0, 260)
        self._animate_property(b"iconScale", self._icon_scale, 1.0, 260)
        self._animate_property(b"tiltX", self._tilt_x, 0.0, 260)
        self._animate_property(b"tiltY", self._tilt_y, 0.0, 260)
        super().leaveEvent(event)

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = 12.0
        checked = self.isChecked()

        base_icon_dx = float(self.property("baseIconDx") or 0.0)
        if self._light_theme:
            checked_fill = QColor(self._accent_color)
            checked_fill.setAlpha(22)
        elif self._theme_name == "night":
            checked_fill = QColor(self._accent_color)
            checked_fill.setAlpha(22)
        else:
            checked_fill = QColor(self._accent_color)
            checked_fill.setAlpha(18)

        fill = checked_fill if checked else QColor(0, 0, 0, 0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, radius, radius)

        icon_size = round(self._BASE_ICON_SIZE)
        pixmap = self.icon().pixmap(icon_size, icon_size)
        if not pixmap.isNull():
            tinted = QPixmap(pixmap.size())
            tinted.fill(Qt.GlobalColor.transparent)
            tinted.setDevicePixelRatio(1.0)
            tint_painter = QPainter(tinted)
            tint_painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            tint_painter.drawPixmap(0, 0, pixmap)
            tint_painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
            accent = QColor(self._accent_color)
            if self._light_theme:
                accent.setAlphaF(0.22)
                tint_painter.fillRect(tinted.rect(), accent)
            else:
                light = QColor(
                    int(255 - (255 - accent.red()) * 0.18),
                    int(255 - (255 - accent.green()) * 0.18),
                    int(255 - (255 - accent.blue()) * 0.18),
                    200,
                )
                tint_painter.fillRect(tinted.rect(), light)
            tint_painter.end()
            pixmap = tinted

            cx = self.width() / 2.0 + base_icon_dx
            cy = self.height() / 2.0
            half = icon_size / 2.0
            painter.save()
            painter.translate(cx, cy)
            painter.scale(self._icon_scale, self._icon_scale)
            painter.rotate(self._tilt_x * 8.0)
            painter.rotate(self._tilt_y * 6.0)
            ir = QRect(round(-half), round(-half), icon_size, icon_size)
            painter.drawPixmap(ir, pixmap)
            painter.restore()

    def _get_hover_progress(self) -> float:
        return self._hover_progress

    def _set_hover_progress(self, value: float) -> None:
        self._hover_progress = float(value)
        self.update()

    def _get_icon_scale(self) -> float:
        return self._icon_scale

    def _set_icon_scale(self, value: float) -> None:
        self._icon_scale = float(value)
        self.update()

    def _get_tilt_x(self) -> float:
        return self._tilt_x

    def _set_tilt_x(self, value: float) -> None:
        self._tilt_x = float(value)
        self.update()

    def _get_tilt_y(self) -> float:
        return self._tilt_y

    def _set_tilt_y(self, value: float) -> None:
        self._tilt_y = float(value)
        self.update()

    hoverProgress = Property(float, _get_hover_progress, _set_hover_progress)
    iconScale = Property(float, _get_icon_scale, _set_icon_scale)
    tiltX = Property(float, _get_tilt_x, _set_tilt_x)
    tiltY = Property(float, _get_tilt_y, _set_tilt_y)


class ClickSelectComboBox(QComboBox):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        view = self.view()
        if view is not None:
            view.viewport().installEventFilter(self)

    def wheelEvent(self, event) -> None:  # type: ignore[override]
        event.ignore()

    def showPopup(self) -> None:
        super().showPopup()
        view = self.view()
        if view is not None:
            view.viewport().installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:
        view = self.view()
        if view is not None and watched is view.viewport() and event.type() == QEvent.Type.MouseButtonRelease:
            index = view.indexAt(event.pos())
            if index.isValid():
                self.setCurrentIndex(index.row())
                self.hidePopup()
                self.activated.emit(index.row())
                return True
        return super().eventFilter(watched, event)


class GitHubSidebarButton(QToolButton):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hover_progress = 0.0
        self._theme_name = "dark"
        self._accent_color = QColor(DEFAULT_ACCENT)
        self._hover_anim: QPropertyAnimation | None = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

    def set_button_theme(self, theme: str) -> None:
        self._theme_name = resolve_theme(theme)
        self.update()

    def set_accent_color(self, color: QColor | str) -> None:
        if isinstance(color, str):
            color = QColor(color)
        self._accent_color = color
        self.update()

    def enterEvent(self, event: QEvent) -> None:
        self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def _animate_hover(self, target: float) -> None:
        if self._hover_anim is not None:
            self._hover_anim.stop()
        anim = QPropertyAnimation(self, b"hoverProgress", self)
        anim.setDuration(170)
        anim.setStartValue(self._hover_progress)
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._hover_anim = anim
        anim.start()

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        opacity = 0.30 + 0.40 * self._hover_progress
        if is_light_theme(self._theme_name):
            opacity = 0.12 + 0.40 * self._hover_progress
        scale = 1.0 + 0.08 * self._hover_progress
        icon_size = int(22 * scale)
        pixmap = self.icon().pixmap(icon_size, icon_size)
        target = QRectF(
            (self.width() - icon_size) / 2.0,
            (self.height() - icon_size) / 2.0,
            icon_size,
            icon_size,
        )
        if not pixmap.isNull():
            pixmap.setDevicePixelRatio(1.0)
            tinted = QPixmap(pixmap.size())
            tinted.fill(Qt.GlobalColor.transparent)
            tinted.setDevicePixelRatio(1.0)
            tint_painter = QPainter(tinted)
            tint_painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            tint_painter.drawPixmap(0, 0, pixmap)
            tint_painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            tint_painter.fillRect(tinted.rect(), self._accent_color)
            tint_painter.end()
            pixmap = tinted
        painter.setOpacity(opacity)
        source = QRectF(0.0, 0.0, float(pixmap.width()), float(pixmap.height()))
        painter.drawPixmap(target, pixmap, source)
        painter.setOpacity(1.0)

    def _get_hover_progress(self) -> float:
        return self._hover_progress

    def _set_hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, float(value)))
        self.update()

    hoverProgress = Property(float, _get_hover_progress, _set_hover_progress)


class ModCardFrame(QFrame):
    clicked = Signal(str)

    def __init__(self, mod_id: str, editable: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._mod_id = mod_id
        self._editable = editable
        if editable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        if self._editable and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._mod_id)


class SpinnerBadge(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._angle = 0.0
        self._color = QColor(DEFAULT_ACCENT)
        self._light = None
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._advance)
        self.setFixedSize(44, 44)

    def set_accent_color(self, color: object) -> None:
        try:
            self._color = QColor(color)
        except Exception:
            self._color = QColor(DEFAULT_ACCENT)
        self.update()

    def set_theme(self, light: bool) -> None:
        self._light = bool(light)
        self.update()

    def start(self) -> None:
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def _advance(self) -> None:
        self._angle = (self._angle + 14.0) % 360.0
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(5.0, 5.0, self.width() - 10.0, self.height() - 10.0)
        if self._light is not None:
            arc_color = QColor("#262c3a") if self._light else QColor("#e6e9f2")
        else:
            base = QColor(self._color)
            arc_color = base if base.lightnessF() > 0.3 else QColor("#e5e7eb")
        pen = QPen(arc_color)
        pen.setWidthF(3.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(rect, int(-self._angle * 16.0), 110 * 16)


class LoadingActionButton(QPushButton):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._loading = False
        self._angle = 0.0
        self._color = QColor(DEFAULT_ACCENT)
        self._light = None
        self._restore_text = ""
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._advance)

    def set_accent_color(self, color: object) -> None:
        try:
            self._color = QColor(color)
        except Exception:
            self._color = QColor(DEFAULT_ACCENT)
        self.update()

    def set_theme(self, light: bool) -> None:
        self._light = bool(light)
        self.update()

    def set_loading(self, loading: bool) -> None:
        loading = bool(loading)
        if loading == self._loading:
            return
        self._loading = loading
        if loading:
            self._angle = 0.0
            self.setText("")
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self._angle = 0.0
            if not self.text():
                self.setText(self._restore_text)
            self.update()
        self.update()

    def _advance(self) -> None:
        self._angle = (self._angle + 16.0) % 360.0
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if not self._loading:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(
            (self.width() - 22.0) / 2.0,
            (self.height() - 22.0) / 2.0,
            22.0,
            22.0,
        )
        base = QColor(self._color)
        if self._light is not None:
            arc_color = QColor("#262c3a") if self._light else QColor("#e6e9f2")
        else:
            arc_color = QColor("#ffffff") if base.lightnessF() <= 0.5 else QColor("#1b1a21")
        pen = QPen(arc_color)
        pen.setWidthF(3.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(rect, int(-self._angle * 16.0), 110 * 16)

    def set_text_for_loading(self, text: str) -> None:
        self._restore_text = text


class PulsingButton(QPushButton):
    """Кнопка с пульсацией прозрачности без QGraphicsEffect.

    Вложенный QGraphicsOpacityEffect внутри эффекта родительской страницы
    ломает отрисовку (QPainter: paint device can only be painted by one
    painter at a time), поэтому прозрачность применяется напрямую в paintEvent.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pulse_opacity = 1.0
        self._pulse_animation: QPropertyAnimation | None = None

    def _get_pulse_opacity(self) -> float:
        return self._pulse_opacity

    def _set_pulse_opacity(self, value: float) -> None:
        self._pulse_opacity = max(0.0, min(1.0, float(value)))
        self.update()

    pulseOpacity = Property(float, _get_pulse_opacity, _set_pulse_opacity)

    def start_pulse(self) -> None:
        if self._pulse_animation is None:
            animation = QPropertyAnimation(self, b"pulseOpacity", self)
            animation.setDuration(850)
            animation.setKeyValueAt(0.0, 1.0)
            animation.setKeyValueAt(0.5, 0.45)
            animation.setKeyValueAt(1.0, 1.0)
            animation.setLoopCount(-1)
            animation.setEasingCurve(QEasingCurve.Type.InOutSine)
            self._pulse_animation = animation
        self._pulse_animation.stop()
        self._set_pulse_opacity(1.0)
        self._pulse_animation.start()

    def stop_pulse(self) -> None:
        if self._pulse_animation is not None:
            self._pulse_animation.stop()
        self._set_pulse_opacity(1.0)

    def paintEvent(self, event) -> None:
        if self._pulse_opacity >= 0.999:
            super().paintEvent(event)
            return
        option = QStyleOptionButton()
        self.initStyleOption(option)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setOpacity(self._pulse_opacity)
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, self)
        painter.end()



class ProfileCardFrame(BaseServiceCard):
    selected = Signal(str)
    rename_requested = Signal(str)
    delete_requested = Signal(str)

    def __init__(self, profile, is_active: bool, translator=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.profile = profile
        self._selected = is_active
        self._theme = "dark"
        self._hover_progress = 0.0
        self._hover_anim: QPropertyAnimation | None = None
        self._translator = translator
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(110)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._accent_hex = str((profile.settings_snapshot or {}).get("accent_color") or DEFAULT_ACCENT)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(0)

        self._name_label = QLabel(profile.name)
        self._name_label.setProperty("class", "title")
        self._name_label.setWordWrap(True)
        top_row.addWidget(self._name_label, 1)

        self._active_badge = QLabel()
        self._active_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._active_badge.setStyleSheet("background: transparent;")
        top_row.addWidget(self._active_badge, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        root.addLayout(top_row)

        self._strategy_label = QLabel()
        self._strategy_label.setWordWrap(True)
        self._strategy_label.setProperty("class", "muted")
        self._strategy_label.setMaximumHeight(32)
        root.addWidget(self._strategy_label)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(4)
        btn_row.addStretch(1)

        self._rename_btn = QPushButton(self._t("Переименовать", "Rename"))
        self._rename_btn.setFixedHeight(24)
        self._rename_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rename_btn.setStyleSheet(
            "QPushButton { border: none; font-size: 11px; padding: 0 6px; border-radius: 4px; }"
        )
        self._rename_btn.clicked.connect(lambda: self.rename_requested.emit(profile.id))
        btn_row.addWidget(self._rename_btn)

        self._delete_btn = QPushButton(self._t("Удалить", "Delete"))
        self._delete_btn.setFixedHeight(24)
        self._delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._delete_btn.setStyleSheet(
            "QPushButton { border: none; font-size: 11px; padding: 0 6px; border-radius: 4px; }"
        )
        self._delete_btn.clicked.connect(lambda: self.delete_requested.emit(profile.id))
        btn_row.addWidget(self._delete_btn)

        root.addLayout(btn_row)
        self._sync_style()

    def set_card_width(self, width: int) -> None:
        self.setFixedWidth(max(132, width))

    def set_theme(self, theme: str) -> None:
        self._theme = resolve_theme(theme)
        self._sync_style()
        self.update()

    def set_app_accent(self, hex_color: str) -> None:
        hex_color = str(hex_color or DEFAULT_ACCENT)
        if hex_color == self._accent_hex:
            return
        self._accent_hex = hex_color
        self._sync_style()
        self.update()

    def _card_accent(self) -> QColor:
        return QColor(self._accent_hex)

    def _burst_origin_widget(self) -> QFrame:
        return self

    def set_selected_state(self, active: bool) -> None:
        if self._selected == active:
            return
        self._selected = active
        self._sync_style()
        self.update()

    def _t(self, ru: str, en: str = "") -> str:
        if self._translator is not None:
            return self._translator(ru, en)
        return ru

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._selected:
                self._play_select_feedback()
            self.selected.emit(self.profile.id)

    def enterEvent(self, event: QEvent) -> None:
        super().enterEvent(event)
        self._animate_hover(1.0)

    def leaveEvent(self, event: QEvent) -> None:
        super().leaveEvent(event)
        self._animate_hover(0.0)

    def _animate_hover(self, target: float) -> None:
        if self._hover_anim is not None:
            self._hover_anim.stop()
        self._hover_anim = QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_anim.setDuration(180)
        self._hover_anim.setEndValue(target)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.start()

    def _get_hover(self) -> float:
        return self._hover_progress

    def _set_hover(self, v: float) -> None:
        self._hover_progress = float(v)
        self.update()

    hoverProgress = Property(float, _get_hover, _set_hover)

    def _sync_style(self) -> None:
        accent = QColor(self._accent_hex)
        selected = self._selected
        theme = self._theme
        light = is_light_theme(theme)
        text_color = "#142033" if light else ("#f2f6ff" if selected else "#d2d9e5")
        muted_color = "#5f6f86" if light else ("#c0ccdc" if selected else "#8d99aa")
        if selected:
            muted_color = "#334154" if light else "#d5def0"
        btn_color = accent.name(QColor.NameFormat.HexArgb) if selected else muted_color
        self._name_label.setStyleSheet(f"color: {text_color}; background: transparent; font-size: 15px; font-weight: 700;")
        self._strategy_label.setStyleSheet(f"color: {muted_color}; background: transparent; font-size: 12px;")
        self._rename_btn.setStyleSheet(
            f"QPushButton {{ color: {btn_color}; border: none; font-size: 11px; padding: 0 6px; border-radius: 4px; background: transparent; }}"
            f"QPushButton:hover {{ background: rgba({accent.red()}, {accent.green()}, {accent.blue()}, 25); }}"
        )
        self._delete_btn.setStyleSheet(
            f"QPushButton {{ color: {muted_color}; border: none; font-size: 11px; padding: 0 6px; border-radius: 4px; background: transparent; }}"
            f"QPushButton:hover {{ background: rgba(255, 80, 80, 25); color: #ff5050; }}"
        )
        if selected:
            self._active_badge.setText(self._t("Активный", "Active"))
            ac = accent
            self._active_badge.setStyleSheet(
                f"color: {accent.name(QColor.NameFormat.HexRgb)};"
                f"background: rgba({ac.red()}, {ac.green()}, {ac.blue()}, 26);"
                f"border: 1px solid rgba({ac.red()}, {ac.green()}, {ac.blue()}, 62);"
                "border-radius: 10px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
            )
        else:
            self._active_badge.setText("")
            self._active_badge.setStyleSheet("background: transparent;")


class ServiceToggleCard(QFrame):
    toggled = Signal(str, bool)
    details_requested = Signal(str)

    def __init__(self, preset: ServicePreset, display_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._preset = preset
        self._display_name = display_name
        self._selected = False
        self._pixmap = QPixmap()
        self._hovered = False
        self._accent_color = QColor(DEFAULT_ACCENT)
        self._theme_name = "night"

        self.setFixedHeight(42)
        self.setMinimumWidth(0)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 10, 0)
        layout.setSpacing(10)

        self._icon_label = QLabel()
        self._icon_label.setFixedSize(28, 28)
        self._icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._icon_label)

        self._name_label = QLabel(display_name)
        self._name_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._name_label.setMinimumWidth(0)
        self._name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._name_label.setToolTip(display_name)
        layout.addWidget(self._name_label, 1)

        self._details_btn = QToolButton()
        self._details_btn.setObjectName("ServiceDetailsButton")
        self._details_btn.setText("⋯")
        self._details_btn.setToolTip(_tr.t("Details"))
        self._details_btn.setFixedSize(22, 22)
        self._details_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._details_btn.setStyleSheet(
            "QToolButton { border: none; background: transparent; color: #90a1c2; font-size: 16px; }"
            "QToolButton:hover { color: #b8c7e0; }"
        )
        self._details_btn.clicked.connect(lambda: self.details_requested.emit(self._preset.id))
        layout.addWidget(self._details_btn)

        self._toggle_switch = QLabel()
        self._toggle_switch.setFixedSize(38, 20)
        self._toggle_switch.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._toggle_switch)

    def set_selected(self, selected: bool) -> None:
        selected = bool(selected)
        if self._selected == selected:
            return
        self._selected = selected
        self._sync_style()
        self.update()

    def set_pixmap(self, pixmap: QPixmap) -> None:
        if self._pixmap is pixmap:
            return
        self._pixmap = pixmap
        if not pixmap.isNull():
            scaled = pixmap.scaled(28, 28, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self._icon_label.setPixmap(scaled)
        self.update()

    def set_accent_color(self, color: QColor | str) -> None:
        if isinstance(color, str):
            color = QColor(color)
        if color == self._accent_color:
            return
        self._accent_color = color
        self._sync_style()
        self.update()

    def set_theme(self, theme: str) -> None:
        theme = resolve_theme(theme)
        if theme == self._theme_name:
            return
        self._theme_name = theme
        self._sync_style()
        self.update()

    def enterEvent(self, event: QEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggled.emit(self._preset.id, not self._selected)

    def _sync_style(self) -> None:
        light = is_light_theme(self._theme_name)
        accent = self._accent_color.name(QColor.NameFormat.HexRgb)

        if self._selected:
            text_color = accent
        else:
            text_color = "#3a4a62" if light else "#a0b0c8"

        self._name_label.setStyleSheet(
            f"color: {text_color}; background: transparent; font-size: 13px; font-weight: 500;"
        )

        if self._selected:
            off_bg = "#c0c0c0"
            off_fg = "#ffffff"
            on_bg = accent
            on_fg = "#ffffff"
        else:
            off_bg = "#3a3f48" if not light else "#d0d4dc"
            off_fg = "#7a7f88" if not light else "#9a9ea8"
            on_bg = off_bg
            on_fg = off_fg

        self._toggle_switch.setText("ON" if self._selected else "OFF")
        self._toggle_switch.setStyleSheet(
            f"background: {on_bg}; border-radius: 10px; border: none;"
            f"color: {on_fg}; font-size: 12px; font-weight: bold;"
        )

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        light = is_light_theme(self._theme_name)

        rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        radius = 8.0

        base_fill = QColor("#ffffff" if light else "#1e232e")
        if self._theme_name == "night":
            base_fill = QColor("#1a1f2a")
        if self._selected:
            base_fill = QColor(base_fill.lighter(104))
            border_color = QColor(self._accent_color)
            border_color.setAlpha(80 if light else 60)
        else:
            border_color = QColor("#d9e3f1" if light else "#2a3340")

        painter.setPen(QPen(border_color, 1.0))
        painter.setBrush(base_fill)
        painter.drawRoundedRect(rect, radius, radius)

        if self._hovered:
            highlight = QColor(self._accent_color)
            highlight.setAlphaF(0.06 if light else 0.10)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(highlight)
            painter.drawRoundedRect(rect, radius, radius)
            border_color.setAlpha(180)
            fill_color = QColor(self._accent_color)
            fill_color.setAlpha(18 if light else 24)
        elif self._hovered:
            border_color = QColor(self._accent_color)
            border_color.setAlpha(80)
            fill_color = QColor(self._accent_color)
            fill_color.setAlpha(8 if light else 12)
        else:
            if light:
                border_color = QColor("#d9e3f1")
                fill_color = QColor("#ffffff")
            else:
                border_color = QColor("#2a3342")
                fill_color = QColor("#1a2028")

        painter.setPen(QPen(border_color, 1.5 if self._selected else 1.0))
        painter.setBrush(fill_color)
        painter.drawRoundedRect(rect, radius, radius)

        if self._selected:
            glow = QRadialGradient(rect.center(), max(rect.width(), rect.height()) * 0.6)
            glow_color = QColor(self._accent_color)
            glow_color.setAlpha(12)
            glow.setColorAt(0.0, glow_color)
            glow_color.setAlpha(0)
            glow.setColorAt(1.0, glow_color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawRoundedRect(rect, radius, radius)

        super().paintEvent(event)


class ExpandToggleButton(QPushButton):

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(44)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFlat(True)
        self._expanded = False
        self._light = False
        self._hover_progress = 0.0
        self._pulse_progress = 0.0
        self._hover_anim: QPropertyAnimation | None = None
        self._pulse_anim: QPropertyAnimation | None = None
        self._chevron_rotation = 0.0
        self._rot_anim: QPropertyAnimation | None = None
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFlat(True)

    def set_accent(self, color: QColor) -> None:
        self._accent = QColor(color)
        self.update()

    def set_expanded_state(self, expanded: bool) -> None:
        self._expanded = expanded
        target = 0.0 if expanded else 180.0
        if self._rot_anim is not None:
            self._rot_anim.stop()
        self._rot_anim = QPropertyAnimation(self, b"chevronRotation", self)
        self._rot_anim.setDuration(250)
        self._rot_anim.setEndValue(target)
        self._rot_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._rot_anim.start()

    def set_light_theme(self, light: bool) -> None:
        self._light = light
        self.update()

    def play_press_pulse(self) -> None:
        if self._pulse_anim is not None:
            self._pulse_anim.stop()
        self._pulse_anim = QPropertyAnimation(self, b"pulseProgress", self)
        self._pulse_anim.setDuration(350)
        self._pulse_anim.setStartValue(1.0)
        self._pulse_anim.setKeyValueAt(0.15, 1.0)
        self._pulse_anim.setEndValue(0.0)
        self._pulse_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pulse_anim.start()

    def _get_pulse(self) -> float:
        return self._pulse_progress
    def _set_pulse(self, v: float) -> None:
        self._pulse_progress = float(v)
        self.update()
    pulseProgress = Property(float, _get_pulse, _set_pulse)

    def _get_chevron_rotation(self) -> float:
        return self._chevron_rotation
    def _set_chevron_rotation(self, v: float) -> None:
        self._chevron_rotation = float(v)
        self.update()
    chevronRotation = Property(float, _get_chevron_rotation, _set_chevron_rotation)

    def _get_hover(self) -> float:
        return self._hover_progress
    def _set_hover(self, v: float) -> None:
        self._hover_progress = float(v)
        self.update()
    hoverProgress = Property(float, _get_hover, _set_hover)

    def _animate_hover(self, target: float) -> None:
        if self._hover_anim is not None:
            self._hover_anim.stop()
        self._hover_anim = QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_anim.setDuration(180)
        self._hover_anim.setEndValue(target)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.start()

    def enterEvent(self, event: QEvent) -> None:
        super().enterEvent(event)
        self._animate_hover(1.0)

    def leaveEvent(self, event: QEvent) -> None:
        super().leaveEvent(event)
        self._animate_hover(0.0)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self.play_press_pulse()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        accent = QColor(self._accent)

        chevron_color = QColor(accent)
        if self._hover_progress > 0.01:
            chevron_color = chevron_color.lighter(100 + int(15 * self._hover_progress))

        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        pulse = self._pulse_progress
        if pulse > 0.01:
            flash = QColor(accent)
            flash.setAlpha(int(35 * pulse))
            painter.setBrush(flash)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(r, 14.0, 14.0)

        cx = r.center().x()
        cy = r.center().y()

        painter.save()
        painter.translate(cx, cy)
        painter.rotate(self._chevron_rotation)

        pen = QPen(chevron_color, 2.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)

        size = 8.0
        path = QPainterPath()
        path.moveTo(-size, size * 0.5)
        path.lineTo(0, -size * 0.5)
        path.lineTo(size, size * 0.5)
        painter.drawPath(path)

        painter.restore()
        painter.end()


class ServiceCategoryCard(BaseServiceCard):
    toggled = Signal(str, bool)
    service_toggled = Signal(str, bool)
    service_details_requested = Signal(str)
    expand_changed = Signal(bool)

    _current_accent: str = DEFAULT_ACCENT

    @staticmethod
    def get_category_accents(accent: str) -> dict[str, str]:
        return {
            "gaming": accent, "socials": accent, "media": accent, "ai": accent,
            "dev": accent, "workplace": accent, "files": accent, "platform": accent,
        }

    def __init__(self, category: ServiceCategory, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.category = category
        self._icon_pixmap = QPixmap()
        self._check_pixmap = QPixmap()
        # Невысокий минимум: 3 карточки категорий должны помещаться в один
        # ряд даже в узком окне (min 720px), иначе крайняя обрезалась бы и
        # пришлось бы листать. Равномерно ширину раздаёт QHBoxLayout stretch.
        self.setMinimumSize(180, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

        self._expanded = False
        self._expand_anim: QPropertyAnimation | None = None
        self._headers_font_family = "Headers"

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(6)

        # Container inside the scroll area: header + services
        self._services_container = QWidget()
        self._services_container.setStyleSheet("background: transparent;")
        container_layout = QVBoxLayout(self._services_container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(4)

        # Clickable header (icon + title + desc) inside the scroll area
        self._clickable_area = QWidget(self._services_container)
        self._clickable_area.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clickable_area.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self._clickable_area.setStyleSheet("background: transparent;")
        clickable_layout = QVBoxLayout(self._clickable_area)
        clickable_layout.setContentsMargins(0, 0, 0, 0)
        clickable_layout.setSpacing(6)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self._icon_label = QLabel()
        self._icon_label.setFixedSize(28, 28)
        top.addWidget(self._icon_label, 0, Qt.AlignmentFlag.AlignLeft)
        top.addStretch(1)
        self._selected_label = QLabel()
        self._selected_label.setFixedSize(18, 18)
        top.addWidget(self._selected_label, 0, Qt.AlignmentFlag.AlignRight)
        clickable_layout.addLayout(top)

        self._title_label = QLabel()
        self._title_label.setWordWrap(True)
        clickable_layout.addWidget(self._title_label)

        self._desc_label = QLabel()
        self._desc_label.setWordWrap(True)
        clickable_layout.addWidget(self._desc_label)

        container_layout.addWidget(self._clickable_area)

        # Separator between description and services list
        self._separator = QFrame(self._services_container)
        self._separator.setFrameShape(QFrame.Shape.HLine)
        self._separator.setFixedHeight(1)
        self._separator.setVisible(False)
        container_layout.addWidget(self._separator)

        # Services toggle container (hidden when collapsed)
        self._services_toggle_widget = QWidget(self._services_container)
        self._services_toggle_widget.setStyleSheet("background: transparent;")
        self._services_toggle_widget.setVisible(False)
        self._services_grid = QVBoxLayout(self._services_toggle_widget)
        self._services_grid.setContentsMargins(0, 4, 0, 4)
        self._services_grid.setSpacing(2)
        container_layout.addWidget(self._services_toggle_widget)
        container_layout.addStretch(1)

        self._expand_btn = ExpandToggleButton()
        self._expand_btn.clicked.connect(self._toggle_expand)
        container_layout.addWidget(self._expand_btn)

        # Scroll area (always visible, fills card)
        self._services_scroll = QScrollArea()
        self._services_scroll.setWidget(self._services_container)
        self._services_scroll.setWidgetResizable(True)
        self._services_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._services_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._services_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        root.addWidget(self._services_scroll, 1)

    def set_card_width(self, width: int) -> None:
        self.setMinimumWidth(max(160, min(width, 320)))

    def set_visual_scope(self, scope: str) -> None:
        self._visual_scope = "onboarding" if scope == "onboarding" else "main"
        root = self.layout()
        if isinstance(root, QVBoxLayout):
            pad = 20 if self._visual_scope == "onboarding" else 16
            root.setContentsMargins(pad, pad, pad, pad)
            root.setSpacing(9 if self._visual_scope == "onboarding" else 8)
        self._sync_style()
        self.updateGeometry()
        self.update()

    def set_theme(self, theme: str) -> None:
        theme = resolve_theme(theme)
        if theme == self._theme:
            return
        self._theme = theme
        self._sync_style()
        self.update()

    def set_accent_color(self, accent_hex: str) -> None:
        if accent_hex == self._current_accent:
            return
        self._current_accent = accent_hex
        self._sync_style()
        self.update()

    def set_icon_pixmap(self, pixmap: QPixmap) -> None:
        if pixmap is self._icon_pixmap:
            return
        self._icon_pixmap = pixmap
        self._icon_label.setPixmap(self._compose_slot_pixmap(pixmap, self._icon_label.size(), 1.0))

    def set_check_pixmap(self, pixmap: QPixmap) -> None:
        if pixmap is self._check_pixmap:
            return
        self._check_pixmap = pixmap
        if self._selected:
            self._selected_label.setPixmap(self._compose_slot_pixmap(pixmap, self._selected_label.size(), 0.56))

    def set_selected(self, selected: bool) -> None:
        if self._selected == bool(selected):
            return
        self._selected = bool(selected)
        self._sync_style()
        self.update()

    def set_texts(self, title: str, description: str) -> None:
        if self._title_label.text() == title and self._desc_label.text() == description:
            return
        self._title_label.setText(title)
        self._desc_label.setText(description)

    def set_headers_font(self, family: str) -> None:
        self._headers_font_family = family
        self._sync_style()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            local = self._clickable_area.mapFrom(self, event.pos())
            if self._clickable_area.rect().contains(local):
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            local = self._clickable_area.mapFrom(self, event.pos())
            if self._clickable_area.rect().contains(local):
                self._play_select_feedback()
                self.toggled.emit(self.category.id, not self._selected)
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def _card_accent(self) -> QColor:
        return QColor(self._current_accent)

    def _burst_origin_widget(self) -> QFrame:
        return self._icon_label

    def _toggle_expand(self) -> None:
        self._expanded = not self._expanded

        if self._expand_anim is not None:
            self._expand_anim.stop()
            self._expand_anim = None

        toggle = self._services_toggle_widget
        sep = self._separator

        if self._expanded:
            count = self._services_grid.count()
            target = count * 44 + 6
            target = max(target, 1)
            toggle.show()
            sep.show()
            toggle.setMaximumHeight(0)
            self._expand_anim = QPropertyAnimation(toggle, b"maximumHeight", self)
            self._expand_anim.setDuration(300)
            self._expand_anim.setStartValue(0)
            self._expand_anim.setEndValue(target)
            self._expand_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        else:
            toggle.setMaximumHeight(toggle.height())
            self._expand_anim = QPropertyAnimation(toggle, b"maximumHeight", self)
            self._expand_anim.setDuration(250)
            self._expand_anim.setStartValue(toggle.height())
            self._expand_anim.setEndValue(0)
            self._expand_anim.setEasingCurve(QEasingCurve.Type.InCubic)
            self._expand_anim.finished.connect(self._finish_collapse)

        self._expand_anim.start()
        self._sync_expand_button_style()
        self.expand_changed.emit(self._expanded)

    def _finish_collapse(self) -> None:
        if not self._expanded:
            self._services_toggle_widget.hide()
            self._separator.hide()
            self._services_toggle_widget.setMaximumHeight(16777215)

    def set_service_toggles(self, presets: list[ServicePreset], pixmaps: dict[str, QPixmap], selected_ids: set[str]) -> None:
        for preset in presets:
            toggle = ServiceToggleCard(preset, preset.title_en, self._services_container)
            toggle.set_pixmap(pixmaps.get(preset.id, QPixmap()))
            toggle.set_selected(preset.id in selected_ids)
            toggle.set_accent_color(self._current_accent)
            toggle.set_theme(self._theme)
            toggle.toggled.connect(self._on_service_toggle_clicked)
            toggle.details_requested.connect(self.service_details_requested.emit)
            self._services_grid.addWidget(toggle)
        self._apply_toggle_count_limits()
        # Card height is set later to fill viewport (see _fit_category_cards)

    def _apply_toggle_count_limits(self) -> None:
        count = self._services_grid.count()
        target = max(1, count * 44 + 6)
        toggle = self._services_toggle_widget
        anim = self._expand_anim
        if anim is not None and anim.state() == QAbstractAnimation.State.Running and self._expanded:
            anim.setEndValue(target)
            return
        if self._expanded:
            toggle.setMaximumHeight(target)
            toggle.show()
            self._separator.show()

    def refresh_service_toggles(self, pixmaps: dict[str, QPixmap], selected_ids: set[str]) -> None:
        for i in range(self._services_grid.count()):
            item = self._services_grid.itemAt(i)
            w = item.widget()
            if isinstance(w, ServiceToggleCard):
                pix = pixmaps.get(w._preset.id)
                if pix is not None:
                    w.set_pixmap(pix)
                    w.set_selected(w._preset.id in selected_ids)
                    w.set_accent_color(self._current_accent)
                    w.set_theme(self._theme)

    def _on_service_toggle_clicked(self, service_id: str, selected: bool) -> None:
        self.service_toggled.emit(service_id, selected)

    def _sync_expand_button_style(self) -> None:
        light = self._visual_scope == "onboarding" or is_light_theme(self._theme)
        self._expand_btn.set_accent(self._card_accent())
        self._expand_btn.set_expanded_state(self._expanded)
        self._expand_btn.set_light_theme(light)

    def _sync_separator_style(self) -> None:
        accent = self._card_accent()
        light = self._visual_scope == "onboarding" or is_light_theme(self._theme)
        color = QColor(accent)
        color.setAlpha(40 if light else 50)
        self._separator.setStyleSheet(
            "QFrame { background: transparent; border: none; border-top: 1px solid "
            f"{color.name(QColor.NameFormat.HexArgb)};"
            " margin: 2px 0; }"
        )

    def _sync_style(self) -> None:
        accent = self._card_accent()
        selected = bool(self._selected)
        light = is_light_theme(self._theme)
        text_color = "#142033" if light else ("#f2f6ff" if selected else "#d2d9e5")
        muted_color = "#5f6f86" if light else ("#c0ccdc" if selected else "#8d99aa")
        desc_color = "#3a4a62" if light else ("#a0b0c8" if selected else "#6f7f95")
        if self._selected:
            muted_color = "#334154" if light else "#d5def0"
        self._title_label.setStyleSheet(f"color: {text_color}; background: transparent; font-family: '{self._headers_font_family}'; font-size: 22px; font-weight: 400;")
        self._desc_label.setStyleSheet(f"color: {desc_color}; background: transparent; font-size: 14px; font-weight: 500;")
        if self._selected:
            self._selected_label.setText("")
            if not self._check_pixmap.isNull():
                self._selected_label.setPixmap(
                    self._compose_slot_pixmap(self._check_pixmap, self._selected_label.size(), 0.56)
                )
            self._selected_label.setStyleSheet(
                f"background: {accent.name(QColor.NameFormat.HexArgb)};"
                "border-radius: 9px;"
                "padding: 0px;"
                "margin: 0px;"
            )
        else:
            self._selected_label.setText("")
            self._selected_label.setPixmap(QPixmap())
            self._selected_label.setStyleSheet("background: transparent;")
        self._sync_expand_button_style()
        self._sync_separator_style()


class AnimatedPowerButton(QToolButton):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._light_theme = False
        self._theme_name = "night"
        self._active = False
        self._visual_mode = "off"
        self._diagnostic_inactive = False
        self._visual_scale = 1.0
        self._hover_progress = 0.0
        self._glow_pos = QPointF(100.0, 100.0)
        self._wave_progress = 0.0
        self._wave_strength = 0.0
        self._wave_outward = True
        self._glint_progress = 0.0
        self._burst_progress = 0.0
        self._on_top = QColor(DEFAULT_ACCENT)
        self._on_bottom = QColor("#4551cb")
        self._on_border = QColor("#7b87ff")
        self._scale_anim: QPropertyAnimation | None = None
        self._hover_anim: QPropertyAnimation | None = None
        self._wave_progress_anim: QPropertyAnimation | None = None
        self._wave_strength_anim: QPropertyAnimation | None = None
        self._glint_anim: QPropertyAnimation | None = None
        self._burst_anim: QPropertyAnimation | None = None
        self._rotation_angle = 0.0
        self._partial_phase = 0.0
        self._spinner_timer = QTimer(self)
        self._spinner_timer.setInterval(32)
        self._spinner_timer.timeout.connect(self._advance_spinner)
        self._partial_timer = QTimer(self)
        self._partial_timer.setInterval(42)
        self._partial_timer.timeout.connect(self._advance_partial_pulse)

    def set_power_theme(self, mode: str, accent_color: str = DEFAULT_ACCENT) -> None:
        mode = resolve_theme(mode)
        self._theme_name = mode
        self._light_theme = is_light_theme(mode)
        palette = generate_palette(accent_color, mode)
        self._on_top = QColor(palette["on_top"])
        self._on_bottom = QColor(palette["on_bottom"])
        self._on_border = QColor(palette["on_border"])
        self.update()

    def set_active_state(self, active: bool, *, animate: bool = True) -> None:
        transitioning_on = active and not self._active
        self._active = active
        self._visual_mode = "on" if active else "off"
        target = 1.14 if active else 1.0
        if self._scale_anim is not None:
            self._scale_anim.stop()
        if not animate:
            self._visual_scale = target
            self.update()
            if transitioning_on:
                self.play_burst()
            return
        anim = QPropertyAnimation(self, b"visualScale", self)
        anim.setDuration(220)
        anim.setStartValue(self._visual_scale)
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        anim.start()
        self._scale_anim = anim
        if transitioning_on:
            self.play_burst()

    def set_loading_state(self, loading: bool, *, animate: bool = True) -> None:
        self._visual_mode = "loading" if loading else ("on" if self._active else "off")
        target = 1.06 if loading else (1.14 if self._active else 1.0)
        if self._scale_anim is not None:
            self._scale_anim.stop()
        if not animate:
            self._visual_scale = target
            self.update()
            return
        anim = QPropertyAnimation(self, b"visualScale", self)
        anim.setDuration(190)
        anim.setStartValue(self._visual_scale)
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        anim.start()
        self._scale_anim = anim

    def set_spinner_active(self, active: bool) -> None:
        if active:
            if not self._spinner_timer.isActive():
                self._spinner_timer.start()
        else:
            self._spinner_timer.stop()
            self._rotation_angle = 0.0
            if self._visual_mode == "loading" and not self._active:
                self._visual_mode = "off"
            self.update()

    def set_partial_state(self, partial: bool) -> None:
        self._visual_mode = "partial" if partial else ("on" if self._active else "off")
        if partial:
            if not self._partial_timer.isActive():
                self._partial_timer.start()
        else:
            self._partial_timer.stop()
            self._partial_phase = 0.0
        self.update()

    def set_diagnostic_inactive(self, active: bool) -> None:
        self._diagnostic_inactive = bool(active)
        if active:
            self._spinner_timer.start()
            self.setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self._spinner_timer.stop()
            self._rotation_angle = 0.0
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update()

    def _advance_spinner(self) -> None:
        self._rotation_angle = (self._rotation_angle + 18.0) % 360.0
        self.update()

    def _advance_partial_pulse(self) -> None:
        self._partial_phase = (self._partial_phase + 0.0105) % 1.0
        self.update()

    def enterEvent(self, event: QEvent) -> None:
        self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._glow_pos = event.position()
        self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled() and not self.isChecked():
            self.play_glint()

    def _animate_hover(self, target: float) -> None:
        if self._hover_anim is not None:
            self._hover_anim.stop()
        anim = QPropertyAnimation(self, b"hoverProgress", self)
        anim.setDuration(240)
        anim.setStartValue(self._hover_progress)
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        anim.start()
        self._hover_anim = anim

    def play_wave(self, outward: bool) -> None:
        self._wave_outward = outward
        if self._wave_progress_anim is not None:
            self._wave_progress_anim.stop()
        if self._wave_strength_anim is not None:
            self._wave_strength_anim.stop()
        self._wave_progress = 0.0
        self._wave_strength = 0.22
        prog = QPropertyAnimation(self, b"waveProgress", self)
        prog.setDuration(560)
        prog.setStartValue(0.0)
        prog.setEndValue(1.0)
        prog.setEasingCurve(QEasingCurve.Type.OutCubic)
        strength = QPropertyAnimation(self, b"waveStrength", self)
        strength.setDuration(560)
        strength.setStartValue(0.24)
        strength.setEndValue(0.0)
        strength.setEasingCurve(QEasingCurve.Type.OutCubic)
        prog.start()
        strength.start()
        self._wave_progress_anim = prog
        self._wave_strength_anim = strength

    def play_glint(self) -> None:
        if self._glint_anim is not None:
            self._glint_anim.stop()
        self._glint_progress = 0.0
        anim = QPropertyAnimation(self, b"glintProgress", self)
        anim.setDuration(350)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.start()
        self._glint_anim = anim

    def play_burst(self) -> None:
        if self._burst_anim is not None:
            self._burst_anim.stop()
        self._burst_progress = 0.0
        anim = QPropertyAnimation(self, b"burstProgress", self)
        anim.setDuration(500)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda: self._reset_burst())
        anim.start()
        self._burst_anim = anim

    def _reset_burst(self) -> None:
        self._burst_progress = 0.0
        self.update()

    def _paint_glint(self, painter: QPainter, center: QPointF, radius: float) -> None:
        progress = max(0.0, min(1.0, self._glint_progress))
        if progress <= 0.001:
            return
        painter.save()
        path = QPainterPath()
        path.addEllipse(center, radius, radius)
        painter.setClipPath(path)
        sweep = -0.4 + 1.8 * progress
        grad = QLinearGradient(
            center.x() - radius + sweep * radius * 2.0,
            center.y() - radius * 0.7,
            center.x() - radius + sweep * radius * 2.0 + radius * 0.6,
            center.y() + radius * 0.7,
        )
        alpha = int(160 * (1.0 - abs(progress - 0.5) * 1.2))
        grad.setColorAt(0.0, QColor(255, 255, 255, 0))
        grad.setColorAt(0.4, QColor(255, 255, 255, alpha))
        grad.setColorAt(0.6, QColor(255, 255, 255, alpha))
        grad.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawEllipse(center, radius, radius)
        painter.restore()

    def _paint_burst(self, painter: QPainter, center: QPointF, accent: QColor) -> None:
        progress = max(0.0, min(1.0, self._burst_progress))
        if progress <= 0.001:
            return
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        for i in range(14):
            angle = (i * 25.7 + 12.0) * math.pi / 180.0
            distance = 6.0 + 42.0 * progress
            dot_radius = 2.8 - 1.2 * progress + (0.4 if i % 2 else 0.0)
            color = QColor(accent)
            color.setAlpha(max(0, int(180 * (1.0 - progress) - i * 3)))
            point = QPointF(
                center.x() + math.cos(angle) * distance,
                center.y() + math.sin(angle) * distance,
            )
            painter.setBrush(color)
            painter.drawEllipse(point, max(1.0, dot_radius), max(1.0, dot_radius))
        painter.restore()

    def _paint_spinner_arc(self, painter: QPainter, center: QPointF, radius: float) -> None:
        pen_width = 4.5
        ring_radius = max(6.0, radius - pen_width / 2)
        rect = QRectF(
            center.x() - ring_radius,
            center.y() - ring_radius,
            ring_radius * 2,
            ring_radius * 2,
        )
        arc_len = 110.0
        path = QPainterPath()
        path.arcMoveTo(rect, self._rotation_angle)
        path.arcTo(rect, self._rotation_angle, arc_len)
        color = QColor(self._on_border)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fade = QColor(color)
        fade.setAlpha(50)
        pen = QPen(fade, pen_width + 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.strokePath(path, pen)
        pen.setWidthF(pen_width)
        pen.setColor(color)
        painter.strokePath(path, pen)
        painter.restore()

    def _paint_partial_segments(self, painter: QPainter, center: QPointF, radius: float) -> None:
        pen_width = 5.0
        ring_radius = max(8.0, radius - pen_width / 2)
        rect = QRectF(
            center.x() - ring_radius,
            center.y() - ring_radius,
            ring_radius * 2,
            ring_radius * 2,
        )
        n = 8
        span = 360.0 / n
        if self._light_theme:
            lit_color = QColor("#c77908")
            dim_color = QColor("#c77908")
        else:
            lit_color = QColor("#f0a020")
            dim_color = QColor("#f0a020")
        dim_color.setAlpha(30)
        phase_deg = self._partial_phase * 360.0
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for i in range(n):
            seg_center = i * span
            diff = abs((seg_center - phase_deg) % 360)
            diff = min(diff, 360 - diff)
            lit = diff < span * 2
            if lit:
                brightness = max(0.0, 1.0 - diff / (span * 2))
                c = QColor(lit_color)
                c.setAlpha(int(200 * brightness))
            else:
                c = dim_color
            path = QPainterPath()
            path.arcMoveTo(rect, seg_center - span / 2)
            path.arcTo(rect, seg_center - span / 2, span)
            pen = QPen(c, pen_width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap)
            painter.strokePath(path, pen)
        painter.restore()

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRectF(self.rect())
        center = rect.center()
        base_radius = min(rect.width(), rect.height()) * 0.39
        radius = base_radius * self._visual_scale

        if self._light_theme:
            off_top = QColor("#f7f9ff")
            off_bottom = QColor("#dfe8f7")
            off_border = QColor("#bfd2f0")
            loading_top = QColor("#c7d3e6")
            loading_bottom = QColor("#9ba8bd")
            loading_border = QColor("#b9c6db")
        else:
            off_top = QColor("#5a5f67")
            off_bottom = QColor("#3c4148")
            off_border = QColor("#70757d")
            loading_top = QColor("#707785")
            loading_bottom = QColor("#565d69")
            loading_border = QColor("#8b94a3")
            if self._theme_name == "night":
                off_top = QColor("#45506a")
                off_bottom = QColor("#313a4d")
                off_border = QColor("#56627d")

        gradient = QRadialGradient(center.x(), center.y() - radius * 0.36, radius * 1.3)
        if self._visual_mode == "loading":
            gradient.setColorAt(0.0, loading_top)
            gradient.setColorAt(1.0, loading_bottom)
            border = loading_border
        elif self._active:
            gradient.setColorAt(0.0, self._on_top)
            gradient.setColorAt(1.0, self._on_bottom)
            border = self._on_border
        else:
            gradient.setColorAt(0.0, off_top)
            gradient.setColorAt(1.0, off_bottom)
            border = off_border
        if self._diagnostic_inactive:
            dim_top = QColor(off_top)
            dim_top.setAlpha(120)
            dim_bottom = QColor(off_bottom)
            dim_bottom.setAlpha(120)
            dim_border = QColor(off_border)
            dim_border.setAlpha(90)
            dim_gradient = QRadialGradient(center.x(), center.y() - radius * 0.36, radius * 1.3)
            dim_gradient.setColorAt(0.0, dim_top)
            dim_gradient.setColorAt(1.0, dim_bottom)
            painter.setPen(QPen(dim_border, 2))
            painter.setBrush(dim_gradient)
            painter.drawEllipse(center, radius, radius)
            icon_size = 50
            pixmap = self.icon().pixmap(icon_size, icon_size)
            icon_rect = QRectF(center.x() - icon_size / 2.0, center.y() - icon_size / 2.0, icon_size, icon_size)
            painter.save()
            painter.setOpacity(0.5)
            painter.drawPixmap(icon_rect, pixmap, QRectF(0, 0, pixmap.width(), pixmap.height()))
            painter.restore()
            self._paint_spinner_arc(painter, center, radius)
            self._paint_glint(painter, center, radius)
            self._paint_burst(painter, center, dim_border)
            return

        painter.setPen(QPen(border, 2))
        painter.setBrush(gradient)
        painter.drawEllipse(center, radius, radius)

        if self._hover_progress > 0.001:
            if self._light_theme:
                if self._active or self._visual_mode in ("loading", "partial"):
                    glow_color = QColor(232, 243, 255, int(62 * self._hover_progress))
                else:
                    glow_color = QColor(109, 154, 255, int(34 * self._hover_progress))
            else:
                glow_color = QColor(148, 206, 255, int(34 * self._hover_progress))
            dx = self._glow_pos.x() - center.x()
            dy = self._glow_pos.y() - center.y()
            distance = max(1.0, (dx * dx + dy * dy) ** 0.5)
            max_offset = radius * 0.34
            focus = QPointF(
                center.x() + dx / distance * min(distance, max_offset),
                center.y() + dy / distance * min(distance, max_offset),
            )
            button_path = QPainterPath()
            button_path.addEllipse(center, radius, radius)
            painter.save()
            painter.setClipPath(button_path)
            glow = QRadialGradient(focus, radius * (1.08 if self._light_theme else 0.98))
            glow.setColorAt(0.0, glow_color)
            glow.setColorAt(0.65, QColor(glow_color.red(), glow_color.green(), glow_color.blue(), max(0, glow_color.alpha() // 2)))
            glow.setColorAt(1.0, QColor(glow_color.red(), glow_color.green(), glow_color.blue(), 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(center, radius, radius)
            painter.restore()

        icon_size = 54 if self._active else 50
        if self._visual_mode == "loading":
            icon_size = 52
        elif self._visual_mode == "partial":
            icon_size = 52
        pixmap = self.icon().pixmap(icon_size, icon_size)
        target = QRectF(center.x() - icon_size / 2.0, center.y() - icon_size / 2.0, icon_size, icon_size)
        painter.drawPixmap(target, pixmap, QRectF(0, 0, pixmap.width(), pixmap.height()))

        on_color = self._on_top if self._active else off_top
        self._paint_glint(painter, center, radius)
        self._paint_burst(painter, center, on_color)
        if self._visual_mode == "loading":
            self._paint_spinner_arc(painter, center, radius)
        elif self._visual_mode == "partial":
            self._paint_partial_segments(painter, center, radius)

    def _get_visual_scale(self) -> float:
        return self._visual_scale

    def _set_visual_scale(self, value: float) -> None:
        self._visual_scale = float(value)
        self.update()

    def _get_wave_progress(self) -> float:
        return self._wave_progress

    def _set_wave_progress(self, value: float) -> None:
        self._wave_progress = float(value)
        self.update()

    def _get_wave_strength(self) -> float:
        return self._wave_strength

    def _set_wave_strength(self, value: float) -> None:
        self._wave_strength = float(value)
        self.update()

    def _get_hover_progress(self) -> float:
        return self._hover_progress

    def _set_hover_progress(self, value: float) -> None:
        self._hover_progress = float(value)
        self.update()

    visualScale = Property(float, _get_visual_scale, _set_visual_scale)
    waveProgress = Property(float, _get_wave_progress, _set_wave_progress)
    waveStrength = Property(float, _get_wave_strength, _set_wave_strength)
    hoverProgress = Property(float, _get_hover_progress, _set_hover_progress)

    def _get_glint_progress(self) -> float:
        return self._glint_progress

    def _set_glint_progress(self, value: float) -> None:
        self._glint_progress = float(value)
        self.update()

    def _get_burst_progress(self) -> float:
        return self._burst_progress

    def _set_burst_progress(self, value: float) -> None:
        self._burst_progress = float(value)
        self.update()

    glintProgress = Property(float, _get_glint_progress, _set_glint_progress)
    burstProgress = Property(float, _get_burst_progress, _set_burst_progress)


class PowerAuraWidget(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._light_theme = False
        self._theme_name = "night"
        self._wave_progress = 0.0
        self._wave_strength = 0.0
        self._wave_outward = True
        self._center_point = QPointF()
        self._wave_base_radius = 112.0
        self._wave_travel_radius = 186.0
        self._idle_enabled = False
        self._status_glow_enabled = False
        self._status_glow_breath = 0.0
        self._status_glow_phase = 0.0
        self._status_glow_presence = 0.0
        self._idle_pulse_timer = QTimer(self)
        self._idle_pulse_timer.setInterval(1480)
        self._idle_pulse_timer.timeout.connect(self._play_idle_pulse)
        self._status_glow_timer = QTimer(self)
        self._status_glow_timer.setInterval(60)
        self._status_glow_timer.timeout.connect(self._advance_status_glow_breath)
        self._wave_timer = QTimer(self)
        self._wave_timer.setInterval(50)
        self._wave_timer.timeout.connect(self._advance_wave)
        self._wave_started_at = 0.0
        self._wave_duration = 0.0
        self._wave_target_strength = 0.0
        self._status_glow_presence_anim: QPropertyAnimation | None = None
        self._accent_color = DEFAULT_ACCENT

    def set_power_theme(self, mode: str, accent_color: str = DEFAULT_ACCENT) -> None:
        mode = resolve_theme(mode)
        self._theme_name = mode
        self._light_theme = is_light_theme(mode)
        self._accent_color = accent_color
        self.update()

    def set_center_point(self, point: QPointF) -> None:
        self._center_point = QPointF(point)
        self.update()

    def _invalidate_aura(self, radius: float) -> None:
        if radius <= 0.0 or self.width() <= 0 or self.height() <= 0:
            return
        center = self._center_point if not self._center_point.isNull() else QRectF(self.rect()).center()
        region = QRectF(
            center.x() - radius,
            center.y() - radius,
            radius * 2.0,
            radius * 2.0,
        ).toAlignedRect().intersected(self.rect())
        if not region.isNull():
            self.update(region)

    def _invalidate_status_aura(self) -> None:
        self._invalidate_aura(164.0)

    def _invalidate_wave_aura(self) -> None:
        radius = self._wave_base_radius + self._wave_travel_radius + 20.0
        self._invalidate_aura(radius)

    def set_idle_pulse_enabled(self, enabled: bool) -> None:
        self._idle_enabled = enabled
        if enabled:
            if not self._idle_pulse_timer.isActive():
                self._idle_pulse_timer.start()
            if self._wave_strength <= 0.02:
                self._play_idle_pulse()
        else:
            self._idle_pulse_timer.stop()

    def set_status_glow_enabled(self, enabled: bool) -> None:
        if self._status_glow_enabled == bool(enabled):
            return
        self._status_glow_enabled = bool(enabled)
        if self._status_glow_enabled:
            if not self._status_glow_timer.isActive():
                self._status_glow_timer.start()
        else:
            self._status_glow_timer.stop()
        if self._status_glow_presence_anim is not None:
            self._status_glow_presence_anim.stop()
        anim = QPropertyAnimation(self, b"statusGlowPresence", self)
        anim.setDuration(360 if enabled else 520)
        anim.setStartValue(self._status_glow_presence)
        anim.setEndValue(1.0 if enabled else 0.0)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        if not enabled:
            def _finish_off() -> None:
                if not self._status_glow_enabled:
                    self._status_glow_timer.stop()
                    self._status_glow_breath = 0.0
                    self._invalidate_status_aura()
            anim.finished.connect(_finish_off)
        self._status_glow_presence_anim = anim
        anim.start()
        self._invalidate_status_aura()

    def _advance_status_glow_breath(self) -> None:
        if not self._status_glow_enabled:
            return
        if not self.isVisible():
            return
        # Irregular "campfire" breathing: slow overall motion with small phase drift.
        wobble = 0.5 + 0.5 * math.sin(self._status_glow_phase * 0.71 + 0.8)
        self._status_glow_phase = (self._status_glow_phase + 0.038 + 0.026 * wobble) % (math.pi * 2.0)
        wave = math.sin(self._status_glow_phase + 0.28 * math.sin(self._status_glow_phase * 1.9))
        self._status_glow_breath = 0.5 + 0.5 * wave
        self._invalidate_status_aura()

    def _play_idle_pulse(self) -> None:
        if not self._idle_enabled or self._wave_strength > 0.08:
            return
        self._play_wave_internal(outward=True, strength=0.30, duration=1450, base_radius=96.0, travel_radius=96.0)

    def _play_wave_internal(self, *, outward: bool, strength: float, duration: int, base_radius: float, travel_radius: float) -> None:
        self._wave_outward = outward
        self._wave_timer.stop()
        self._wave_progress = 0.0
        self._wave_strength = strength
        self._wave_base_radius = base_radius
        self._wave_travel_radius = travel_radius
        self._wave_target_strength = strength
        self._wave_duration = max(1.0, float(duration))
        self._wave_started_at = time.monotonic()
        self._wave_timer.start()
        self._invalidate_wave_aura()

    def _advance_wave(self) -> None:
        elapsed_ms = (time.monotonic() - self._wave_started_at) * 1000.0
        progress = max(0.0, min(1.0, elapsed_ms / max(1.0, self._wave_duration)))
        eased = 1.0 - (1.0 - progress) ** 3
        self._wave_progress = eased
        self._wave_strength = self._wave_target_strength * (1.0 - eased)
        self._invalidate_wave_aura()
        if progress >= 1.0:
            self._wave_timer.stop()
            self._wave_strength = 0.0
            self._invalidate_wave_aura()

    def play_wave(self, outward: bool) -> None:
        self._play_wave_internal(outward=outward, strength=0.48, duration=820, base_radius=112.0, travel_radius=176.0)

    def paintEvent(self, event: QEvent) -> None:
        if self._wave_strength <= 0.001 and self._status_glow_presence <= 0.001:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()).adjusted(2.0, 2.0, -2.0, -2.0), 18.0, 18.0)
        painter.setClipPath(clip)
        center = self._center_point if not self._center_point.isNull() else QRectF(self.rect()).center()
        if self.width() <= 0 or self.height() <= 0 or center.x() <= 1.0 or center.y() <= 1.0:
            return
        if self._status_glow_presence > 0.001:
            accent = QColor(self._accent_color)
            if self._light_theme:
                aura_color = QColor(accent.red(), accent.green(), accent.blue(), 66)
            else:
                aura_color = QColor(accent.red(), accent.green(), accent.blue(), 74)
            breath = 0.36 + 0.64 * self._status_glow_breath
            presence = max(0.0, min(1.0, self._status_glow_presence))
            radius = 98.0 + 48.0 * breath
            aura_color.setAlpha(int(aura_color.alpha() * presence * (0.44 + 0.56 * breath)))
            aura = QRadialGradient(center, radius)
            aura.setColorAt(0.0, aura_color)
            aura.setColorAt(0.42, QColor(aura_color.red(), aura_color.green(), aura_color.blue(), max(12, aura_color.alpha() // 2)))
            aura.setColorAt(1.0, QColor(aura_color.red(), aura_color.green(), aura_color.blue(), 0))
            painter.setBrush(aura)
            painter.drawEllipse(center, radius, radius)
        accent = QColor(self._accent_color)
        alpha = int(176 * self._wave_strength) if self._light_theme else int(168 * self._wave_strength)
        color = QColor(accent.red(), accent.green(), accent.blue(), alpha)
        base = self._wave_base_radius
        travel = self._wave_travel_radius * (self._wave_progress if self._wave_outward else (1.0 - self._wave_progress))
        for factor, width, alpha_factor in ((1.0, 14.0, 1.0), (0.8, 9.0, 0.78), (0.62, 5.5, 0.52)):
            radius = base * factor + travel
            ring = QColor(color)
            ring.setAlpha(int(color.alpha() * alpha_factor))
            pen = QPen(ring, max(1.4, width * self._wave_strength))
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(center, radius, radius)

    def _get_wave_progress(self) -> float:
        return self._wave_progress

    def _set_wave_progress(self, value: float) -> None:
        self._wave_progress = float(value)
        self._invalidate_wave_aura()

    def _get_wave_strength(self) -> float:
        return self._wave_strength

    def _set_wave_strength(self, value: float) -> None:
        self._wave_strength = float(value)
        self._invalidate_wave_aura()

    waveProgress = Property(float, _get_wave_progress, _set_wave_progress)
    waveStrength = Property(float, _get_wave_strength, _set_wave_strength)

    def _get_status_glow_presence(self) -> float:
        return self._status_glow_presence

    def _set_status_glow_presence(self, value: float) -> None:
        self._status_glow_presence = max(0.0, min(1.0, float(value)))
        self._invalidate_status_aura()

    statusGlowPresence = Property(float, _get_status_glow_presence, _set_status_glow_presence)


class FlowLayout(QLayout):
    def __init__(self, parent: QWidget | None = None, margin: int = 0, spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list[QWidgetItem] = []
        self.setContentsMargins(margin, margin, margin, margin)
        self.setSpacing(spacing)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientations:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self.spacing()
            if line_height > 0 and next_x - self.spacing() > effective.right() + 1:
                x = effective.x()
                y += line_height + self.spacing()
                next_x = x + hint.width() + self.spacing()
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()


class ClickableCard(QFrame):
    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("class", "fileModeCard")
        self.setProperty("hovered", False)
        self._hover_progress = 0.0
        self._hover_anim: QPropertyAnimation | None = None

    def enterEvent(self, event: QEvent) -> None:
        self.setProperty("hovered", True)
        self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self.setProperty("hovered", False)
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _animate_hover(self, target: float) -> None:
        if self._hover_anim is not None:
            self._hover_anim.stop()
        anim = QPropertyAnimation(self, b"hoverProgress", self)
        anim.setDuration(170)
        anim.setStartValue(self._hover_progress)
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        anim.start()
        self._hover_anim = anim

    def paintEvent(self, event: QEvent) -> None:
        super().paintEvent(event)
        if self._hover_progress <= 0.001:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        light = self.palette().window().color().lightnessF() > 0.72
        if light:
            fill = QColor(142, 169, 223, int(26 * self._hover_progress))
            border = QColor(111, 145, 210, int(74 * self._hover_progress))
        else:
            fill = QColor(92, 122, 183, int(24 * self._hover_progress))
            border = QColor(109, 145, 221, int(82 * self._hover_progress))
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, 14.0, 14.0)

    def _get_hover_progress(self) -> float:
        return self._hover_progress

    def _set_hover_progress(self, value: float) -> None:
        self._hover_progress = float(value)
        self.update()

    hoverProgress = Property(float, _get_hover_progress, _set_hover_progress)


class ExpandableDescriptionLabel(QLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = text
        self._expanded = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("class", "modBody")
        self._sync_text()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._expanded = not self._expanded
            self._sync_text()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event: QEvent) -> None:
        super().resizeEvent(event)
        if not self._expanded:
            self._sync_text()

    def _sync_text(self) -> None:
        if self._expanded:
            self.setWordWrap(True)
            self.setText(self._full_text)
            self.setToolTip(self._full_text)
            return
        self.setWordWrap(False)
        available = max(100, self.width() - 6)
        metrics = QFontMetrics(self.font())
        elided = metrics.elidedText(self._full_text, Qt.TextElideMode.ElideRight, available)
        self.setText(elided)
        self.setToolTip(self._full_text if elided != self._full_text else "")


class ButtonInteractionOverlay(QWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._progress = 0.0
        self._pressed = False
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.hide()

    def _get_progress(self) -> float:
        return self._progress

    def _set_progress(self, value: float) -> None:
        self._progress = max(0.0, min(1.0, float(value)))
        self.setVisible(self._progress > 0.001)
        self.update()

    progress = Property(float, _get_progress, _set_progress)

    def set_pressed(self, pressed: bool) -> None:
        self._pressed = bool(pressed)
        self.update()

    def paintEvent(self, event: QEvent) -> None:
        if self._progress <= 0.001:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        base = self.parentWidget().palette().button().color() if self.parentWidget() is not None else QColor('#1f2430')
        lightness = base.lightness()
        if lightness < 128:
            overlay = QColor(255, 255, 255)
            max_alpha = 28 if not self._pressed else 42
        else:
            overlay = QColor(31, 41, 55)
            max_alpha = 14 if not self._pressed else 22
        overlay.setAlpha(int(max_alpha * self._progress))
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = self._resolve_radius(rect)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(overlay)
        painter.drawRoundedRect(rect, radius, radius)

    def _resolve_radius(self, rect: QRectF) -> float:
        parent = self.parentWidget()
        if parent is None:
            return min(18.0, max(8.0, min(rect.width(), rect.height()) / 2.0))
        explicit = parent.property("hoverRadius")
        if explicit is not None:
            try:
                return float(explicit)
            except Exception:
                pass
        if isinstance(parent, QPushButton):
            return 10.0
        button_class = str(parent.property("class") or "")
        if button_class in {"nav", "window", "action"}:
            return 12.0
        return min(18.0, max(8.0, min(rect.width(), rect.height()) / 2.0))


class ButtonInteractionFilter(QObject):
    def __init__(self, widget: QWidget) -> None:
        super().__init__(widget)
        self._widget = widget
        self._overlay = ButtonInteractionOverlay(widget)
        self._overlay.setGeometry(widget.rect())
        self._animation: QPropertyAnimation | None = None
        widget.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._widget:
            if event.type() in {QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Move}:
                self._overlay.setGeometry(self._widget.rect())
                self._overlay.raise_()
            elif event.type() == QEvent.Type.Enter:
                self._overlay.raise_()
                self._overlay.set_pressed(False)
                self._animate_to(1.0, 180)
            elif event.type() == QEvent.Type.Leave:
                self._overlay.set_pressed(False)
                self._animate_to(0.0, 180)
            elif event.type() == QEvent.Type.MouseButtonPress:
                self._overlay.raise_()
                self._overlay.set_pressed(True)
                self._animate_to(1.0, 90)
            elif event.type() == QEvent.Type.MouseButtonRelease:
                self._overlay.set_pressed(False)
                target = 1.0 if self._widget.underMouse() else 0.0
                self._animate_to(target, 150)
        return super().eventFilter(watched, event)

    def _animate_to(self, value: float, duration: int) -> None:
        if self._animation is not None:
            self._animation.stop()
        animation = QPropertyAnimation(self._overlay, b"progress", self)
        animation.setDuration(duration)
        animation.setStartValue(self._overlay.progress)
        animation.setEndValue(value)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.start()
        self._animation = animation


class ScrollFadeOverlay(QWidget):
    def __init__(self, scrollable: QAbstractScrollArea) -> None:
        super().__init__(scrollable.viewport())
        self._scrollable = scrollable
        self._theme_name = "night"
        self._surface_override: QColor | None = None
        self._onboarding_background_frame: QWidget | None = None
        self._connected_onboarding_frame: QWidget | None = None
        self._top_visible = False
        self._bottom_visible = False
        self._fade_height = 18
        self._paint_top = True
        self._paint_bottom = True
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()
        scrollable.viewport().installEventFilter(self)
        scrollable.verticalScrollBar().valueChanged.connect(self._sync_state)
        scrollable.verticalScrollBar().rangeChanged.connect(lambda *_: self._sync_state())
        self._sync_geometry()
        self._sync_state()

    def set_theme(self, theme: str) -> None:
        self._theme_name = resolve_theme(theme)
        self.update()

    def set_surface_color(self, color: QColor | None) -> None:
        self._surface_override = QColor(color) if isinstance(color, QColor) else None
        self.update()

    def set_onboarding_background_frame(self, frame: QWidget | None) -> None:
        if self._connected_onboarding_frame is not None:
            signal = getattr(self._connected_onboarding_frame, "glowChanged", None)
            if signal is not None:
                try:
                    signal.disconnect(self.update)
                except Exception:
                    pass
        self._connected_onboarding_frame = frame
        self._onboarding_background_frame = frame
        signal = getattr(frame, "glowChanged", None) if frame is not None else None
        if signal is not None:
            try:
                signal.connect(self.update)
            except Exception:
                pass
        self.update()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._scrollable.viewport() and event.type() in {QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Paint}:
            self._sync_geometry()
            if event.type() != QEvent.Type.Paint:
                QTimer.singleShot(0, self._sync_state)
        return super().eventFilter(watched, event)

    def _surface_color(self) -> QColor:
        if self._surface_override is not None:
            return QColor(self._surface_override)
        if self._theme_name == "light":
            return QColor("#f4f7fc")
        if self._theme_name == "light blue":
            return QColor("#e4f0ff")
        if self._theme_name == "dark":
            return QColor("#15171a")
        if is_light_theme(self._theme_name):
            return QColor("#f4f7fc")
        return QColor("#0d1320")

    def _sync_geometry(self) -> None:
        viewport = self._scrollable.viewport()
        self.setGeometry(viewport.rect())
        self.raise_()

    def _sync_state(self) -> None:
        bar = self._scrollable.verticalScrollBar()
        maximum = max(0, int(bar.maximum()))
        value = max(0, int(bar.value()))
        self._top_visible = value > 0
        self._bottom_visible = maximum > 0 and value < maximum
        visible = (self._top_visible and self._paint_top) or (self._bottom_visible and self._paint_bottom)
        self.setVisible(visible)
        if visible:
            self.raise_()
            self.update()

    def paintEvent(self, event: QEvent) -> None:
        if not (self._top_visible or self._bottom_visible):
            return
        if self._onboarding_background_frame is not None and self._paint_onboarding_background_fade():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = self._surface_color()
        width = self.width()
        fade_height = min(self._fade_height, max(10, self.height() // 5))
        if self._top_visible and self._paint_top:
            top = QLinearGradient(0, 0, 0, fade_height)
            top.setColorAt(0.0, color)
            top.setColorAt(1.0, QColor(color.red(), color.green(), color.blue(), 0))
            painter.fillRect(QRectF(0, -1, width, fade_height + 2), top)
        if self._bottom_visible and self._paint_bottom:
            bottom = QLinearGradient(0, self.height() - fade_height, 0, self.height())
            bottom.setColorAt(0.0, QColor(color.red(), color.green(), color.blue(), 0))
            bottom.setColorAt(1.0, color)
            painter.fillRect(QRectF(0, self.height() - fade_height - 1, width, fade_height + 2), bottom)

    def _paint_onboarding_background_fade(self) -> bool:
        frame = self._onboarding_background_frame
        if frame is None or self.width() <= 0 or self.height() <= 0:
            return False
        background = getattr(frame, "_background_color", None)
        if not isinstance(background, QColor) or background.alpha() <= 0:
            return False

        pixmap = QPixmap(self.size())
        pixmap.fill(Qt.GlobalColor.transparent)
        top_left = self.mapTo(frame, QPoint(0, 0))
        frame_rect = QRectF(frame.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.translate(-top_left)
        painter.fillRect(frame_rect, background)
        light = background.lightnessF() > 0.6
        glow_x = float(getattr(frame, "_glow_x", 0.5) or 0.5)
        glow_y = float(getattr(frame, "_glow_y", 1.18) or 1.18)
        glow = QRadialGradient(
            frame_rect.left() + frame_rect.width() * glow_x,
            frame_rect.top() + frame_rect.height() * glow_y,
            max(frame_rect.width() * 0.96, frame_rect.height() * 1.2),
        )
        if light:
            center = QColor(92, 140, 255, 60)
            middle = QColor(92, 140, 255, 35)
            far = QColor(92, 140, 255, 12)
            edge = QColor(93, 139, 255, 0)
        else:
            center = QColor(76, 128, 235, 48)
            middle = QColor(76, 128, 235, 25)
            far = QColor(76, 128, 235, 7)
            edge = QColor(88, 146, 255, 0)
        glow.setColorAt(0.0, center)
        glow.setColorAt(0.24, QColor(center.red(), center.green(), center.blue(), max(0, center.alpha() - 5)))
        glow.setColorAt(0.48, middle)
        glow.setColorAt(0.72, far)
        glow.setColorAt(1.0, edge)
        painter.fillRect(frame_rect, glow)
        side = QLinearGradient(frame_rect.left(), 0, frame_rect.right(), 0)
        side_color = QColor(70, 118, 210, 10 if not light else 8)
        side.setColorAt(0.0, side_color)
        side.setColorAt(0.34, QColor(side_color.red(), side_color.green(), side_color.blue(), 0))
        side.setColorAt(0.66, QColor(side_color.red(), side_color.green(), side_color.blue(), 0))
        side.setColorAt(1.0, side_color)
        painter.fillRect(frame_rect, side)
        painter.end()

        mask = QPixmap(self.size())
        mask.fill(Qt.GlobalColor.transparent)
        fade_height = min(self._fade_height, max(10, self.height() // 3))
        mask_painter = QPainter(mask)
        if self._top_visible and self._paint_top:
            top = QLinearGradient(0, 0, 0, fade_height)
            top.setColorAt(0.0, QColor(255, 255, 255, 255))
            top.setColorAt(1.0, QColor(255, 255, 255, 0))
            mask_painter.fillRect(QRectF(0, 0, self.width(), fade_height), top)
        if self._bottom_visible and self._paint_bottom:
            bottom = QLinearGradient(0, self.height() - fade_height, 0, self.height())
            bottom.setColorAt(0.0, QColor(255, 255, 255, 0))
            bottom.setColorAt(1.0, QColor(255, 255, 255, 255))
            mask_painter.fillRect(QRectF(0, self.height() - fade_height, self.width(), fade_height), bottom)
        mask_painter.end()

        clip = QPainter(pixmap)
        clip.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        clip.drawPixmap(0, 0, mask)
        clip.end()

        out = QPainter(self)
        out.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        out.drawPixmap(0, 0, pixmap)
        return True


class ScrollArrowOverlay(QWidget):
    def __init__(self, scrollable: QAbstractScrollArea) -> None:
        super().__init__(scrollable.viewport())
        self._scrollable = scrollable
        self._visible = False
        self._arrow_opacity = 0.5
        self._anim = QPropertyAnimation(self, b"arrow_opacity")
        self._anim.setStartValue(0.2)
        self._anim.setKeyValueAt(0.5, 0.85)
        self._anim.setEndValue(0.2)
        self._anim.setDuration(1600)
        self._anim.setLoopCount(-1)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.hide()
        scrollable.viewport().installEventFilter(self)
        scrollable.horizontalScrollBar().valueChanged.connect(self._sync_state)
        scrollable.horizontalScrollBar().rangeChanged.connect(lambda *_: self._sync_state())
        self._sync_geometry()
        self._sync_state()

    def _get_arrow_opacity(self) -> float:
        return self._arrow_opacity

    def _set_arrow_opacity(self, val: float) -> None:
        self._arrow_opacity = val
        self.update()

    arrow_opacity = Property(float, _get_arrow_opacity, _set_arrow_opacity)

    def _sync_geometry(self) -> None:
        vp = self.parentWidget()
        if vp is None:
            return
        self.setGeometry(vp.rect().adjusted(0, 0, 0, 0))
        self.setFixedWidth(48)

    def _sync_state(self) -> None:
        hbar = self._scrollable.horizontalScrollBar()
        max_val = max(0, int(hbar.maximum()))
        val = max(0, int(hbar.value()))
        page = max(1, int(hbar.pageStep()))
        visible = max_val > 0 and val < max_val - page + 5
        if visible != self._visible:
            self._visible = visible
            if visible:
                self.show()
                self.raise_()
                self._anim.start()
            else:
                self._anim.stop()
                self.hide()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self._sync_geometry()
            QTimer.singleShot(0, self._sync_state)
        return super().eventFilter(watched, event)

    def paintEvent(self, event: QEvent) -> None:
        if not self._visible:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()
        cx = rect.width() - 16
        cy = rect.height() / 2.0
        s = 12
        alpha = int(self._arrow_opacity * 200)
        gap = 6

        pen = QPen(QColor(255, 255, 255, alpha), 2.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)

        path = QPainterPath()
        path.moveTo(cx - s * 0.4 - gap, cy - s * 0.55)
        path.lineTo(cx + s * 0.4 - gap, cy)
        path.lineTo(cx - s * 0.4 - gap, cy + s * 0.55)
        painter.drawPath(path)

        path2 = QPainterPath()
        path2.moveTo(cx - s * 0.4, cy - s * 0.55)
        path2.lineTo(cx + s * 0.4, cy)
        path2.lineTo(cx - s * 0.4, cy + s * 0.55)
        painter.drawPath(path2)


def _content_surface_color(theme: str) -> QColor:
    theme = resolve_theme(theme)
    if theme == "light":
        return QColor("#f4f7fc")
    if theme == "light blue":
        return QColor("#e4f0ff")
    if theme == "dark":
        return QColor("#15171a")
    if is_light_theme(theme):
        return QColor("#f4f7fc")
    return QColor("#0d1320")


def _files_inner_surface_color(theme: str) -> QColor:
    theme = resolve_theme(theme)
    if theme == "light":
        return QColor("#ffffff")
    if theme == "light blue":
        return QColor("#f7fbff")
    if theme == "night":
        return QColor("#19263f")
    if theme == "dark":
        return QColor("#1a1c20")
    if is_light_theme(theme):
        return QColor("#ffffff")
    return QColor("#1a1c20")


def _files_inner_surface_css(theme: str) -> str:
    return _files_inner_surface_color(theme).name()


def _dialog_surface_color(theme: str) -> QColor:
    theme = resolve_theme(theme)
    if theme == "light blue":
        return QColor("#ffffff")
    if theme == "light":
        return QColor("#ffffff")
    if theme == "dark":
        return QColor("#181b1f")
    if is_light_theme(theme):
        return QColor("#ffffff")
    return QColor("#151f33")


def _chrome_surface_color(theme: str) -> QColor:
    theme = resolve_theme(theme)
    if theme == "dark":
        return QColor("#181a1d")
    if theme == "light blue":
        return QColor("#eef4ff")
    if is_light_theme(theme):
        return QColor("#f3f6fd")
    return QColor("#101726")


def _window_surface_color(theme: str, accent: str = "") -> QColor:
    """Root window surface colour, including the light-theme accent tint."""
    base = _chrome_surface_color(theme)
    if accent and is_light_theme(theme):
        c = QColor(accent)
        return QColor(
            int(255 * 0.92 + c.red() * 0.08),
            int(255 * 0.92 + c.green() * 0.08),
            int(255 * 0.92 + c.blue() * 0.08),
        )
    return base


def _load_ui_font_family(ui_assets_dir: Path) -> str:
    font_path = ui_assets_dir / "fonts" / "JetBrainsSans[wght]-VF.ttf"
    family = "JetBrains Sans"
    if font_path.exists():
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
        if families:
            family = str(families[0])
    return family


def _load_headers_font_family(ui_assets_dir: Path) -> str:
    font_path = ui_assets_dir / "fonts" / "Headers.otf"
    family = "Headers"
    if font_path.exists():
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
        if families:
            family = str(families[0])
    return family


def _onboarding_text_color(theme: str) -> str:
    return "#16202f" if is_light_theme(theme) else "#f6f8fc"


def _onboarding_muted_color(theme: str) -> str:
    return "#4b5d78" if is_light_theme(theme) else "#9db2d8"



def _language_display_name(language: str, ui_language: str = "en") -> str:
    if language == "ru":
        return "Russian" if ui_language == "en" else "Русский"
    if language == "en":
        return "English"
    return language



class PageTransitionOverlay(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._background_color = QColor(0, 0, 0, 0)
        self._old_pixmap = QPixmap()
        self._new_pixmap = QPixmap()
        self._old_opacity = 0.0
        self._new_opacity = 0.0
        self._content_rect = QRect()
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAutoFillBackground(False)
        self.hide()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def set_background_color(self, color: QColor) -> None:
        self._background_color = QColor(color)
        self.update()

    def clear_transition(self) -> None:
        self._old_pixmap = QPixmap()
        self._new_pixmap = QPixmap()
        self._old_opacity = 0.0
        self._new_opacity = 0.0
        self._content_rect = QRect()
        self.update()

    def set_content_rect(self, rect: QRect) -> None:
        self._content_rect = QRect(rect)
        self.update()

    def _get_old_opacity(self) -> float:
        return self._old_opacity

    def _set_old_opacity(self, value: float) -> None:
        self._old_opacity = float(value)
        self.update()

    def _get_new_opacity(self) -> float:
        return self._new_opacity

    def _set_new_opacity(self, value: float) -> None:
        self._new_opacity = float(value)
        self.update()

    oldOpacity = Property(float, _get_old_opacity, _set_old_opacity)
    newOpacity = Property(float, _get_new_opacity, _set_new_opacity)

    def paintEvent(self, event: QEvent) -> None:
        if self._old_opacity <= 0.0 and self._new_opacity <= 0.0 and self._background_color.alpha() == 0:
            return
        painter = QPainter(self)
        target_rect = self._content_rect if not self._content_rect.isNull() else self.rect()
        if self._background_color.alpha() > 0:
            painter.fillRect(target_rect, self._background_color)
        if not self._old_pixmap.isNull() and self._old_opacity > 0.0:
            painter.save()
            painter.setOpacity(self._old_opacity)
            painter.drawPixmap(target_rect.topLeft(), self._old_pixmap)
            painter.restore()
        if not self._new_pixmap.isNull() and self._new_opacity > 0.0:
            painter.save()
            painter.setOpacity(self._new_opacity)
            painter.drawPixmap(target_rect.topLeft(), self._new_pixmap)
            painter.restore()


class OnboardingPageWidget(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._background_color = QColor(0, 0, 0, 0)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

    def set_background_color(self, color: QColor) -> None:
        self._background_color = QColor(color)
        self.update()

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.0, 0.0, -1.0, -1.0)
        if rect.width() <= 0 or rect.height() <= 0:
            return
        if self._background_color.alpha() <= 0:
            return
        radius = 16.0
        path = QPainterPath()
        path.moveTo(rect.left(), rect.top())
        path.lineTo(rect.right(), rect.top())
        path.lineTo(rect.right(), rect.bottom() - radius)
        path.quadTo(rect.right(), rect.bottom(), rect.right() - radius, rect.bottom())
        path.lineTo(rect.left() + radius, rect.bottom())
        path.quadTo(rect.left(), rect.bottom(), rect.left(), rect.bottom() - radius)
        path.lineTo(rect.left(), rect.top())
        path.closeSubpath()
        painter.fillPath(path, self._background_color)
        painter.save()
        painter.setClipPath(path)
        light = self._background_color.lightnessF() > 0.6
        glow = QRadialGradient(
            rect.center().x(),
            rect.bottom() + rect.height() * 0.18,
            max(rect.width() * 0.96, rect.height() * 1.2),
        )
        if light:
            center = QColor(92, 140, 255, 60)
            middle = QColor(92, 140, 255, 35)
            far = QColor(92, 140, 255, 12)
            edge = QColor(93, 139, 255, 0)
        else:
            center = QColor(76, 128, 235, 48)
            middle = QColor(76, 128, 235, 25)
            far = QColor(76, 128, 235, 7)
            edge = QColor(88, 146, 255, 0)
        glow.setColorAt(0.0, center)
        glow.setColorAt(0.24, QColor(center.red(), center.green(), center.blue(), max(0, center.alpha() - 5)))
        glow.setColorAt(0.48, middle)
        glow.setColorAt(0.72, far)
        glow.setColorAt(1.0, edge)
        painter.fillRect(rect, glow)
        side = QLinearGradient(rect.left(), 0, rect.right(), 0)
        side_color = QColor(70, 118, 210, 10 if not light else 8)
        side.setColorAt(0.0, side_color)
        side.setColorAt(0.34, QColor(side_color.red(), side_color.green(), side_color.blue(), 0))
        side.setColorAt(0.66, QColor(side_color.red(), side_color.green(), side_color.blue(), 0))
        side.setColorAt(1.0, side_color)
        painter.fillRect(rect, side)
        painter.restore()


class SidebarHost(QWidget):
    """Контейнер сайдбара для плавной анимации выезда.

    Панель сайдбара остаётся фиксированной ширины, а её позиция привязана
    к правому краю контейнера: при сужении контейнера панель уезжает влево
    и обрезается краем окна — получается эффект выезда/задвижки, а не
    сжатия иконок. Анимируется максимальная ширина контейнера
    (полоска 14..ширина панели), layout родителя отдаёт контейнеру ровно
    эту ширину. В свёрнутом состоянии у края окна остаётся узкая видимая
    кромка панели — по наведению на неё сайдбар выезжает. Кромка всегда
    чистая: у панели 78px с отступами 12px и кнопками 46px правое поле
    (58..78) шире полоски 14px, туда иконки не попадают.
    """

    SIDEBAR_WIDTH = 78

    def __init__(self, panel: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._panel = panel
        panel.setParent(self)
        # Фактическая ширина панели задаётся сайдбаром (setFixedWidth) —
        # берём её, чтобы позиция панели и максимум контейнера совпадали.
        self._panel_width = max(int(panel.minimumWidth()), 0) or self.SIDEBAR_WIDTH
        self.setMinimumWidth(0)
        self.setMaximumWidth(self._panel_width)

    def sizeHint(self) -> QSize:
        return QSize(self._panel_width, 180)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 180)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        width = self.width()
        self._panel.setGeometry(width - self._panel_width, 0, self._panel_width, max(0, self.height()))


class ContentGlowWidget(QWidget):
    """Background glow behind all pages — diffused radial gradient from accent color."""

    glowChanged = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._accent_color = QColor(DEFAULT_ACCENT)
        self._theme = "dark"
        self._glow_x = 0.5
        self._glow_y = 0.5
        self._glow_intensity = 1.0
        self._pulse_anim: QPropertyAnimation | None = None
        self._opaque_mode = False
        self._corner_radius = 8.0
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

    def set_opaque_mode(self, enabled: bool) -> None:
        """Switch glow painting to the fully-opaque window fallback variant."""
        self._opaque_mode = bool(enabled)
        self.update()

    def set_corner_radius(self, radius: float) -> None:
        """Clip radius должен совпадать с углами окна: 8px у DWM (Win11),
        0 при прямых углах (Windows 10)."""
        value = max(0.0, float(radius))
        if abs(value - self._corner_radius) < 0.01:
            return
        self._corner_radius = value
        self.update()

    def set_accent_color(self, hex_color: str) -> None:
        self._accent_color = QColor(hex_color)
        self.update()

    def set_theme(self, theme: str) -> None:
        self._theme = resolve_theme(theme)
        self.update()

    def set_glow_position(self, x: float, y: float, *, animated: bool = True, duration: int = 400) -> None:
        x = max(-0.35, min(1.35, float(x)))
        y = max(-0.35, min(1.45, float(y)))
        if not animated:
            self._glow_x = x
            self._glow_y = y
            self.update()
            self.glowChanged.emit()
            return
        if self._pulse_anim is not None:
            self._pulse_anim.stop()
            self._pulse_anim = None
        group = QParallelAnimationGroup(self)
        for prop, start, end in ((b"glowX", self._glow_x, x), (b"glowY", self._glow_y, y)):
            anim = QPropertyAnimation(self, prop, group)
            anim.setDuration(duration)
            anim.setStartValue(start)
            anim.setEndValue(end)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            group.addAnimation(anim)
        group.start()

    def animate_pulse(self) -> None:
        if self._pulse_anim is not None:
            self._pulse_anim.stop()
        anim = QPropertyAnimation(self, b"glowIntensity")
        anim.setDuration(1200)
        kf1 = 0.0
        kf2 = 0.3
        kf3 = 0.6
        kf4 = 0.85
        anim.setKeyValueAt(kf1, self._glow_intensity)
        anim.setKeyValueAt(kf2, 1.45)
        anim.setKeyValueAt(kf3, 0.85)
        anim.setKeyValueAt(kf4, 1.35)
        anim.setKeyValueAt(1.0, 1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda: setattr(self, "_pulse_anim", None))
        self._pulse_anim = anim
        anim.start()

    def _get_glow_x(self) -> float:
        return self._glow_x

    def _set_glow_x(self, value: float) -> None:
        self._glow_x = float(value)
        self.update()
        self.glowChanged.emit()

    def _get_glow_y(self) -> float:
        return self._glow_y

    def _set_glow_y(self, value: float) -> None:
        self._glow_y = float(value)
        self.update()
        self.glowChanged.emit()

    def _get_glow_intensity(self) -> float:
        return self._glow_intensity

    def _set_glow_intensity(self, value: float) -> None:
        self._glow_intensity = float(value)
        self.update()

    glowX = Property(float, _get_glow_x, _set_glow_x)
    glowY = Property(float, _get_glow_y, _set_glow_y)
    glowIntensity = Property(float, _get_glow_intensity, _set_glow_intensity)

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())
        if rect.width() <= 0 or rect.height() <= 0:
            return
        intensity = max(0.0, min(2.0, self._glow_intensity))
        c = self._accent_color
        light = c.lightnessF() > 0.5
        base_alpha = 0.06 if light else 0.10
        center_x = rect.left() + rect.width() * self._glow_x
        center_y = rect.top() + rect.height() * self._glow_y

        # Clip to the full window shape: the clip radius must match the
        # native corner style (8px DWM rounding on Win11, 0 on Win10).
        window_path = QPainterPath()
        window_path.addRoundedRect(rect, self._corner_radius, self._corner_radius)

        # Accent glow in content area
        painter.setClipPath(window_path)
        glow = QRadialGradient(center_x, center_y, max(rect.width() * 0.85, rect.height() * 1.0))
        a = lambda factor: max(0, min(255, int(base_alpha * intensity * factor * 255)))
        glow.setColorAt(0.0, QColor(c.red(), c.green(), c.blue(), a(3.0)))
        glow.setColorAt(0.3, QColor(c.red(), c.green(), c.blue(), a(1.8)))
        glow.setColorAt(0.6, QColor(c.red(), c.green(), c.blue(), a(0.8)))
        glow.setColorAt(1.0, QColor(c.red(), c.green(), c.blue(), 0))
        painter.fillRect(rect, glow)
        painter.setClipping(False)

class OnboardingFrame(QFrame):
    glowChanged = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._background_color = QColor(0, 0, 0, 0)
        self._onboarding_active = False
        self._glow_x = 0.5
        self._glow_y = 1.18
        self._glow_target = (self._glow_x, self._glow_y)
        self._glow_animation: QParallelAnimationGroup | None = None
        self._corner_radius = 16.0
        self._base_background_color = QColor(0, 0, 0, 0)
        self._custom_rounded_background = False
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

    def set_onboarding_background(self, color: QColor, active: bool) -> None:
        self._background_color = QColor(color)
        self._onboarding_active = bool(active)
        self.update()

    def set_corner_radius(self, radius: float) -> None:
        value = max(0.0, float(radius))
        if abs(value - self._corner_radius) < 0.01:
            return
        self._corner_radius = value
        self.update()

    def set_rounded_surface(self, enabled: bool, base_color: QColor | None = None) -> None:
        """Draw the root surface with client-side rounded corners (Linux)."""
        changed = self._custom_rounded_background != bool(enabled)
        self._custom_rounded_background = bool(enabled)
        if base_color is not None:
            color = QColor(base_color)
            if color != self._base_background_color:
                self._base_background_color = color
                changed = True
        if changed:
            self.update()

    def set_glow_position(self, x: float, y: float, *, animated: bool = True) -> None:
        x = max(-0.35, min(1.35, float(x)))
        y = max(-0.35, min(1.45, float(y)))
        if abs(self._glow_target[0] - x) < 0.001 and abs(self._glow_target[1] - y) < 0.001:
            return
        self._glow_target = (x, y)
        if self._glow_animation is not None:
            self._glow_animation.stop()
            self._glow_animation.deleteLater()
            self._glow_animation = None
        if not animated:
            self._glow_x = x
            self._glow_y = y
            self.update()
            self.glowChanged.emit()
            return
        group = QParallelAnimationGroup(self)
        for prop, start, end in ((b"glowX", self._glow_x, x), (b"glowY", self._glow_y, y)):
            anim = QPropertyAnimation(self, prop, group)
            anim.setDuration(720)
            anim.setStartValue(start)
            anim.setEndValue(end)
            anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
            group.addAnimation(anim)
        group.finished.connect(lambda: setattr(self, "_glow_animation", None))
        self._glow_animation = group
        group.start()

    def _get_glow_x(self) -> float:
        return self._glow_x

    def _set_glow_x(self, value: float) -> None:
        self._glow_x = float(value)
        self.update()
        self.glowChanged.emit()

    def _get_glow_y(self) -> float:
        return self._glow_y

    def _set_glow_y(self, value: float) -> None:
        self._glow_y = float(value)
        self.update()
        self.glowChanged.emit()

    glowX = Property(float, _get_glow_x, _set_glow_x)
    glowY = Property(float, _get_glow_y, _set_glow_y)

    def paintEvent(self, event: QEvent) -> None:
        if not self._custom_rounded_background:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if rect.width() <= 0 or rect.height() <= 0:
            return
        radius = max(0.0, float(self._corner_radius))
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        surface = self._background_color if self._onboarding_active else self._base_background_color
        if surface.alpha() > 0:
            painter.fillPath(path, surface)
        light = surface.lightnessF() > 0.6
        # В обычном режиме окно уже получает свечение от ContentGlowWidget
        # поверх всей иерархии. Дополнительный радиальный градиент здесь
        # оставался видимым только в вырезе скруглённого ContentSurface и
        # выглядел как чужеродный прямоугольный угол у стыка с сайдбаром.
        if self._onboarding_active:
            painter.save()
            painter.setClipPath(path)
            glow = QRadialGradient(
                rect.left() + rect.width() * self._glow_x,
                rect.top() + rect.height() * self._glow_y,
                max(rect.width() * 0.96, rect.height() * 1.2),
            )
            if light:
                center = QColor(92, 140, 255, 60)
                middle = QColor(92, 140, 255, 35)
                far = QColor(92, 140, 255, 12)
            else:
                center = QColor(76, 128, 235, 48)
                middle = QColor(76, 128, 235, 25)
                far = QColor(76, 128, 235, 7)
            glow.setColorAt(0.0, center)
            glow.setColorAt(0.24, QColor(center.red(), center.green(), center.blue(), max(0, center.alpha() - 5)))
            glow.setColorAt(0.48, middle)
            glow.setColorAt(0.72, far)
            glow.setColorAt(1.0, QColor(88, 146, 255, 0))
            painter.fillRect(rect, glow)
            side = QLinearGradient(rect.left(), 0, rect.right(), 0)
            side_color = QColor(70, 118, 210, 10 if not light else 8)
            side.setColorAt(0.0, side_color)
            side.setColorAt(0.34, QColor(side_color.red(), side_color.green(), side_color.blue(), 0))
            side.setColorAt(0.66, QColor(side_color.red(), side_color.green(), side_color.blue(), 0))
            side.setColorAt(1.0, side_color)
            painter.fillRect(rect, side)
            painter.restore()
        border = QColor("#24304a" if not light else "#d2ddeb")
        painter.setPen(QPen(border, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if radius > 0.0:
            painter.drawRoundedRect(rect, radius, radius)
        else:
            painter.drawRect(rect)


class RoundedProgressBar(QProgressBar):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._track_color = QColor(0, 0, 0, 0)
        self._border_color = QColor(0, 0, 0, 0)
        self._chunk_start = QColor("#59c9ff")
        self._chunk_end = QColor("#46f4ff")
        self.setTextVisible(False)

    def set_theme_colors(
        self,
        *,
        track: QColor,
        border: QColor,
        chunk_start: QColor,
        chunk_end: QColor,
    ) -> None:
        self._track_color = QColor(track)
        self._border_color = QColor(border)
        self._chunk_start = QColor(chunk_start)
        self._chunk_end = QColor(chunk_end)
        self.update()

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if rect.width() <= 0 or rect.height() <= 0:
            return
        radius = rect.height() / 2.0
        track_path = QPainterPath()
        track_path.addRoundedRect(rect, radius, radius)
        painter.fillPath(track_path, self._track_color)
        if self._border_color.alpha() > 0:
            painter.strokePath(track_path, QPen(self._border_color, 1))

        span = max(0, self.maximum() - self.minimum())
        if span <= 0:
            progress = 0.0
        else:
            progress = max(0.0, min(1.0, (self.value() - self.minimum()) / span))
        if progress <= 0.0:
            return

        fill_width = max(rect.height(), rect.width() * progress)
        fill_rect = QRectF(rect.left(), rect.top(), min(rect.width(), fill_width), rect.height())
        fill_path = QPainterPath()
        fill_path.addRoundedRect(fill_rect, radius, radius)
        gradient = QLinearGradient(fill_rect.left(), fill_rect.top(), fill_rect.right(), fill_rect.top())
        gradient.setColorAt(0.0, self._chunk_start)
        gradient.setColorAt(1.0, self._chunk_end)
        painter.save()
        painter.setClipPath(track_path)
        painter.fillPath(fill_path, gradient)
        painter.restore()


class OnboardingServiceProgressButton(QPushButton):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme_name = "night"
        self._count = 0
        self._required = 3
        self._fill_progress = 0.0
        self._morph_progress = 0.0
        self._hover_progress = 0.0
        self._target_fill_progress = 0.0
        self._target_morph_progress = 0.0
        self._fill_anim: QPropertyAnimation | None = None
        self._morph_anim: QPropertyAnimation | None = None
        self._hover_anim: QPropertyAnimation | None = None
        self._force_light = False
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setFlat(True)
        self.setFixedSize(224, 44)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setStyleSheet("background: transparent; border: none;")

    def set_theme(self, theme: str) -> None:
        self._theme_name = resolve_theme(theme)
        self.update()

    def set_force_light(self, force: bool) -> None:
        self._force_light = force
        self.update()

    def set_selection_state(self, count: int, required: int, *, text: str) -> None:
        next_count = max(0, int(count))
        next_required = max(1, int(required))
        ready = next_count >= next_required
        self.setCursor(Qt.CursorShape.PointingHandCursor if ready else Qt.CursorShape.ArrowCursor)
        target_fill = max(0.0, min(1.0, next_count / next_required))
        target_morph = 1.0 if ready else 0.0
        if (
            self._count == next_count
            and self._required == next_required
            and self.text() == text
            and abs(self._target_fill_progress - target_fill) < 0.0005
            and abs(self._target_morph_progress - target_morph) < 0.0005
        ):
            return
        self._count = next_count
        self._required = next_required
        if self.text() != text:
            self.setText(text)
        self._target_fill_progress = target_fill
        self._target_morph_progress = target_morph
        self._animate_to(b"fillProgress", self._fill_progress, target_fill, 220)
        self._animate_to(b"morphProgress", self._morph_progress, target_morph, 260)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._count < self._required:
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def enterEvent(self, event: QEvent) -> None:
        self._animate_to(b"hoverProgress", self._hover_progress, 1.0 if self._count >= self._required else 0.0, 160)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._animate_to(b"hoverProgress", self._hover_progress, 0.0, 180)
        super().leaveEvent(event)

    def paintEvent(self, event: QEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = self._force_light or is_light_theme(self._theme_name)
        morph = max(0.0, min(1.0, self._morph_progress))
        fill_progress = max(0.0, min(1.0, self._fill_progress))

        width = 150.0 + (196.0 - 150.0) * morph
        height = 26.0 + (34.0 - 26.0) * morph
        rect = QRectF((self.width() - width) / 2.0, (self.height() - height) / 2.0, width, height)
        radius = height / 2.0

        shadow = QColor(17, 24, 39, 70 if not light else 30)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shadow)
        painter.drawRoundedRect(rect.translated(0, 5), radius, radius)

        track = QColor("#e5edf8" if light else "#202838")
        border = QColor("#c9d6eb" if light else "#33415a")
        painter.setBrush(track)
        painter.setPen(QPen(border, 1))
        painter.drawRoundedRect(rect, radius, radius)

        if fill_progress > 0.0:
            fill_rect = QRectF(rect.left(), rect.top(), rect.width() * fill_progress, rect.height())
            track_path = QPainterPath()
            track_path.addRoundedRect(rect, radius, radius)
            gradient = QLinearGradient(fill_rect.left(), fill_rect.top(), fill_rect.right(), fill_rect.bottom())
            gradient.setColorAt(0.0, QColor("#4f73d9" if light else "#5f8cff"))
            gradient.setColorAt(1.0, QColor("#2f65d8" if light else "#55d7ff"))
            painter.save()
            painter.setClipPath(track_path)
            painter.fillRect(fill_rect, gradient)
            painter.restore()

        if self._hover_progress > 0.0 and self._count >= self._required:
            hover = QColor("#ffffff")
            hover.setAlpha(int(34 * self._hover_progress))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(hover)
            painter.drawRoundedRect(rect, radius, radius)

        font = painter.font()
        font.setBold(True)
        font.setPointSizeF(9.4 + 0.8 * morph)
        painter.setFont(font)
        progress_text = f"{min(self._count, self._required)} / {self._required}"
        continue_text = self.text()
        progress_opacity = max(0.0, min(1.0, 1.0 - (morph - 0.52) / 0.24))
        continue_opacity = max(0.0, min(1.0, (morph - 0.68) / 0.26))
        progress_color = QColor("#ffffff") if fill_progress > 0.45 else QColor("#667389" if light else "#b4bfd0")
        continue_color = QColor("#ffffff")
        if progress_opacity > 0.0:
            painter.save()
            painter.setOpacity(progress_opacity)
            painter.setPen(progress_color)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, progress_text)
            painter.restore()
        if continue_opacity > 0.0:
            painter.save()
            painter.setOpacity(continue_opacity)
            painter.setPen(continue_color)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, continue_text)
            painter.restore()

    def _animate_to(self, name: bytes, start: float, end: float, duration: int) -> None:
        attr = "_fill_anim" if name == b"fillProgress" else "_morph_anim" if name == b"morphProgress" else "_hover_anim"
        current = getattr(self, attr, None)
        if isinstance(current, QPropertyAnimation):
            current.stop()
        if abs(float(start) - float(end)) < 0.0005:
            setter = self._set_fill_progress if name == b"fillProgress" else self._set_morph_progress if name == b"morphProgress" else self._set_hover_progress
            setter(float(end))
            setattr(self, attr, None)
            return
        animation = QPropertyAnimation(self, name, self)
        animation.setDuration(duration)
        animation.setStartValue(start)
        animation.setEndValue(end)
        animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        animation.start()
        setattr(self, attr, animation)

    def _get_fill_progress(self) -> float:
        return self._fill_progress

    def _set_fill_progress(self, value: float) -> None:
        self._fill_progress = float(value)
        self.update()

    def _get_morph_progress(self) -> float:
        return self._morph_progress

    def _set_morph_progress(self, value: float) -> None:
        self._morph_progress = float(value)
        self.update()

    def _get_hover_progress(self) -> float:
        return self._hover_progress

    def _set_hover_progress(self, value: float) -> None:
        self._hover_progress = float(value)
        self.update()

    fillProgress = Property(float, _get_fill_progress, _set_fill_progress)
    morphProgress = Property(float, _get_morph_progress, _set_morph_progress)
    hoverProgress = Property(float, _get_hover_progress, _set_hover_progress)


class EmojiBadgeButton(QToolButton):
    def __init__(self, emoji: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._emoji = emoji
        self._emoji_color = QColor("#ffffff")
        self._offset = QPoint(0, 0)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAutoRaise(True)

    def setEmoji(self, emoji: str) -> None:
        self._emoji = emoji
        self.update()

    def setEmojiColor(self, color: str | QColor) -> None:
        self._emoji_color = QColor(color)
        self.update()

    def setEmojiOffset(self, dx: float, dy: float) -> None:
        self._offset = QPoint(int(round(dx)), int(round(dy)))
        self.update()

    def paintEvent(self, event: QEvent) -> None:
        if not self._emoji:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        font = painter.font()
        font.setPointSize(15)
        painter.setFont(font)
        painter.setPen(self._emoji_color)
        draw_rect = self.rect().adjusted(1, 1, -1, -1).translated(self._offset)
        painter.drawText(draw_rect, int(Qt.AlignmentFlag.AlignCenter), self._emoji)


class SmoothScrollController(QObject):
    def __init__(self, scrollable: QAbstractScrollArea, *, duration: int = 170, angle_divisor: float = 2.0) -> None:
        super().__init__(scrollable)
        self._scrollable = scrollable
        self._angle_divisor = max(1.0, float(angle_divisor))
        self._v_target = scrollable.verticalScrollBar().value()
        self._h_target = scrollable.horizontalScrollBar().value()
        self._v_anim = QPropertyAnimation(scrollable.verticalScrollBar(), b"value", self)
        self._v_anim.setDuration(max(80, int(duration)))
        self._v_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._h_anim = QPropertyAnimation(scrollable.horizontalScrollBar(), b"value", self)
        self._h_anim.setDuration(max(80, int(duration)))
        self._h_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        scrollable.viewport().installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        try:
            vp = self._scrollable.viewport()
        except RuntimeError:
            return False
        if watched is vp and event.type() == QEvent.Type.Wheel:
            wheel = event  # type: ignore[assignment]
            dy = 0
            px = getattr(wheel, "pixelDelta", None)
            if px is not None and px().y() != 0:
                # Touchpads emit pixel deltas every frame; keep them responsive
                # but slightly normalized.
                dy = int(px().y() * 0.85)
            elif hasattr(wheel, "angleDelta"):
                angle_y = int(wheel.angleDelta().y())  # type: ignore[attr-defined]
                if angle_y:
                    # A classic mouse wheel notch is 120 units. Use a larger
                    # step so the wheel feels comparable to touchpad scrolling.
                    dy = int(round(angle_y / 120.0 * 140.0))
            if dy != 0:
                vbar = self._scrollable.verticalScrollBar()
                if vbar.maximum() > 0:
                    self._v_target = max(vbar.minimum(), min(vbar.maximum(), self._v_target - dy))
                    self._v_anim.stop()
                    self._v_anim.setStartValue(vbar.value())
                    self._v_anim.setEndValue(self._v_target)
                    self._v_anim.start()
                    event.accept()
                    return True
                hbar = self._scrollable.horizontalScrollBar()
                if hbar.maximum() > 0:
                    self._h_target = max(hbar.minimum(), min(hbar.maximum(), self._h_target - dy))
                    self._h_anim.stop()
                    self._h_anim.setStartValue(hbar.value())
                    self._h_anim.setEndValue(self._h_target)
                    self._h_anim.start()
                    event.accept()
                    return True
        return super().eventFilter(watched, event)


def _apply_native_dwm_rounding(widget: QWidget) -> None:
    """Force Windows DWM-native rounded corners on a top-level window.

    Removes WS_EX_LAYERED if present (so DWM rounding applies reliably) and
    sets DWMWA_WINDOW_CORNER_PREFERENCE to DWMWCP_ROUND.
    """
    if not sys.platform == "win32":
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        hwnd = int(widget.winId())
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            ex_style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
            if ex_style & WS_EX_LAYERED:
                user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex_style & ~WS_EX_LAYERED)
                widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        else:
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if ex_style & WS_EX_LAYERED:
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style & ~WS_EX_LAYERED)
                widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        value = ctypes.c_int(2)  # DWMWCP_ROUND
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(33),
            ctypes.byref(value),
            ctypes.sizeof(value),
        )
    except Exception:
        return


def _bring_widget_to_front(widget: QWidget) -> None:
    widget.raise_()
    widget.activateWindow()
    if not sys.platform.startswith("win"):
        return
    try:
        hwnd = int(widget.winId())
        SW_RESTORE = 9
        HWND_TOPMOST = -1
        HWND_NOTOPMOST = -2
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_SHOWWINDOW = 0x0040
        ctypes.windll.user32.ShowWindow(hwnd, SW_RESTORE)  # type: ignore[attr-defined]
        ctypes.windll.user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)  # type: ignore[attr-defined]
        ctypes.windll.user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)  # type: ignore[attr-defined]
        ctypes.windll.user32.SetForegroundWindow(hwnd)  # type: ignore[attr-defined]
    except Exception:
        return


class FramelessResizeHandle(QWidget):
    """Invisible edge/corner grip for client-side frameless resize."""

    def __init__(self, parent: QWidget, edge: str, cursor: Qt.CursorShape) -> None:
        super().__init__(parent)
        self._edge = edge
        self.setCursor(cursor)
        self.setMouseTracking(True)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setStyleSheet("background: transparent; border: none;")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        parent = self.parentWidget()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and parent is not None
            and hasattr(parent, "_begin_resize_from_edge")
        ):
            parent._begin_resize_from_edge(self._edge, event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        parent = self.parentWidget()
        if (
            event.buttons() & Qt.MouseButton.LeftButton
            and parent is not None
            and bool(getattr(parent, "_manual_resize_active", False))
            and hasattr(parent, "_update_manual_resize")
        ):
            parent._update_manual_resize(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        parent = self.parentWidget()
        if parent is not None and bool(getattr(parent, "_manual_resize_active", False)):
            finish = getattr(parent, "_finish_manual_resize", None)
            if finish is not None:
                finish()
                event.accept()
                return
        super().mouseReleaseEvent(event)



def _maybe_finish_onboarding_smart(host, *, success: bool, chosen_id: str = "", failed_targets=None) -> None:
    """Finish onboarding smart selection only when it is actually active."""
    if not getattr(host, "_smart_autoselect_embedded", False):
        return
    finish = getattr(host, "_finish_onboarding_smart_autoselect", None)
    if callable(finish):
        finish(success=success, chosen_id=chosen_id, failed_targets=failed_targets)


def _window_opacity_supported() -> bool:
    """Wayland/offscreen QPA plugins do not implement window opacity."""
    try:
        platform_name = str(QApplication.platformName() or "").lower()
    except Exception:
        return True
    return not platform_name.startswith(("wayland", "offscreen", "minimal", "vnc"))


def _set_window_opacity(widget: QWidget, opacity: float) -> None:
    if not _window_opacity_supported():
        return
    try:
        widget.setWindowOpacity(float(opacity))
    except Exception:
        pass


class AppDialog(QDialog):
    def __init__(self, parent: QWidget, context: ApplicationContext, title: str) -> None:
        super().__init__(parent)
        self.context = context
        self._drag_pos: QPoint | None = None
        self._fade_animation: QPropertyAnimation | None = None
        self._fade_closing = False
        self._force_done = False
        self._exec_loop: QEventLoop | None = None
        self._exec_result = QDialog.DialogCode.Rejected
        self.setObjectName("AppDialogWindow")
        self.setWindowFlag(Qt.WindowType.Dialog, True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setModal(False)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowTitle(title)
        self.setMinimumWidth(420)

        shell = QVBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        root = QFrame()
        root.setObjectName("DialogRoot")
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        title_bar = QFrame()
        title_bar.setObjectName("DialogTitleBar")
        title_bar.setFixedHeight(42)
        title_row = QHBoxLayout(title_bar)
        title_row.setContentsMargins(10, 8, 10, 8)
        title_row.setSpacing(8)

        title_label = QLabel(title)
        title_label.setProperty("class", "title")
        title_row.addWidget(title_label)
        title_row.addStretch(1)

        close_btn = QToolButton()
        close_btn.setProperty("class", "window")
        close_btn.setProperty("role", "close")
        suffix = "light" if is_light_theme(context.settings.get().theme) else "dark"
        close_btn.setIcon(QIcon(str(context.paths.ui_assets_dir / "icons" / f"window_close_{suffix}.svg")))
        close_btn.setIconSize(QSize(14, 14))
        close_btn.clicked.connect(self.reject)
        title_row.addWidget(close_btn)

        root_layout.addWidget(title_bar)
        self.body = QWidget()
        self.body.setObjectName("DialogBody")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(14, 12, 14, 12)
        self.body_layout.setSpacing(10)
        root_layout.addWidget(self.body)
        shell.addWidget(root)
        self._linux_dialog_root = root
        self._linux_dialog_corner_radius = (
            linux_corner_radius() if sys.platform.startswith("linux") else 0
        )
        if sys.platform.startswith("linux") and self._linux_dialog_corner_radius > 0:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._apply_linux_dialog_rounding()
        _apply_native_dwm_rounding(self)

    def _apply_linux_dialog_rounding(self) -> None:
        if not sys.platform.startswith("linux"):
            return
        base = int(getattr(self, "_linux_dialog_corner_radius", 0))
        root = getattr(self, "_linux_dialog_root", None)
        if root is None:
            return
        if base <= 0:
            root.setStyleSheet("")
            return
        radius = 0 if (self.isMaximized() or self.isFullScreen()) else base
        root.setStyleSheet(f"QFrame#DialogRoot {{ border-radius: {radius}px; }}")

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and sys.platform.startswith("linux"):
            self._apply_linux_dialog_rounding()

    def prepare_and_center(self) -> None:
        self.adjustSize()
        if self.parentWidget() is not None:
            parent_rect = self.parentWidget().frameGeometry()
            target = parent_rect.center() - self.rect().center()
            self.move(target)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 42:
            if sys.platform.startswith("linux"):
                handle = self.windowHandle()
                if handle is not None:
                    try:
                        if handle.startSystemMove():
                            event.accept()
                            return
                    except Exception:
                        pass
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Print:
            super().keyPressEvent(event)
            return
        super().keyPressEvent(event)

    def showEvent(self, event: QEvent) -> None:
        self._apply_linux_dialog_rounding()
        _apply_native_dwm_rounding(self)
        super().showEvent(event)
        self._fade_closing = False
        if self._fade_animation is not None:
            self._fade_animation.stop()
        if _window_opacity_supported():
            self.setWindowOpacity(0.0)
            animation = QPropertyAnimation(self, QByteArray(b"windowOpacity"), self)
            animation.setDuration(160)
            animation.setStartValue(0.0)
            animation.setEndValue(1.0)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            animation.start()
            self._fade_animation = animation
        QTimer.singleShot(0, lambda: _bring_widget_to_front(self))

    def _start_close_fade(self, result: int) -> None:
        if self._force_done:
            super().done(result)
            return
        if self._fade_closing:
            return
        if not _window_opacity_supported():
            self._force_done = True
            try:
                super(AppDialog, self).done(result)
            finally:
                self._force_done = False
                self._fade_closing = False
            return
        self._fade_closing = True
        if self._fade_animation is not None:
            self._fade_animation.stop()
        animation = QPropertyAnimation(self, QByteArray(b"windowOpacity"), self)
        animation.setDuration(120)
        animation.setStartValue(float(self.windowOpacity()))
        animation.setEndValue(0.0)
        animation.setEasingCurve(QEasingCurve.Type.InCubic)

        def _finish() -> None:
            self._force_done = True
            try:
                super(AppDialog, self).done(result)
            finally:
                self._force_done = False
                self._fade_closing = False
                _set_window_opacity(self, 1.0)

        animation.finished.connect(_finish)
        animation.start()
        self._fade_animation = animation

    def done(self, result: int) -> None:
        if self._force_done:
            super().done(result)
            return
        self._start_close_fade(result)

    def exec(self) -> int:
        self._exec_result = QDialog.DialogCode.Rejected
        loop = QEventLoop(self)
        self._exec_loop = loop

        def _finish(code: int) -> None:
            self._exec_result = QDialog.DialogCode(code)
            if loop.isRunning():
                loop.quit()

        self.finished.connect(_finish)
        self.prepare_and_center()
        self.show()
        loop.exec()
        try:
            self.finished.disconnect(_finish)
        except Exception:
            pass
        self._exec_loop = None
        return int(self._exec_result)


# ── SettingsTabBar ──────────────────────────────────────────────────────────

class _SettingsTabButton(QWidget):
    clicked = Signal()

    def __init__(self, text: str, light_theme: bool = False, accent: QColor | None = None, parent=None):
        super().__init__(parent)
        self._text = text
        self._light_theme = light_theme
        self._accent = accent or QColor(DEFAULT_ACCENT)
        self._checked = False
        self._hover_progress = 0.0
        self._hover_anim = QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_anim.setDuration(200)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.setStartValue(0.0)
        self._hover_anim.setEndValue(1.0)
        self._active_progress = 0.0
        self._active_anim = QPropertyAnimation(self, b"activeProgress", self)
        self._active_anim.setDuration(250)
        self._active_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._active_anim.setStartValue(0.0)
        self._active_anim.setEndValue(1.0)
        self.setFixedHeight(34)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _get_hover_progress(self) -> float:
        return self._hover_progress
    def _set_hover_progress(self, v: float) -> None:
        self._hover_progress = v
        self.update()
    hoverProgress = Property(float, _get_hover_progress, _set_hover_progress)

    def _get_active_progress(self) -> float:
        return self._active_progress
    def _set_active_progress(self, v: float) -> None:
        self._active_progress = v
        self.update()
    activeProgress = Property(float, _get_active_progress, _set_active_progress)

    def set_checked(self, checked: bool):
        self._checked = checked
        self._active_anim.stop()
        self._active_anim.setDirection(
            QAbstractAnimation.Direction.Forward if checked
            else QAbstractAnimation.Direction.Backward
        )
        self._active_anim.start()

    def set_text(self, text: str) -> None:
        self._text = text
        self.update()

    def enterEvent(self, event):
        self._hover_anim.stop()
        self._hover_anim.setDirection(QAbstractAnimation.Direction.Forward)
        self._hover_anim.start()
        return super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover_anim.stop()
        self._hover_anim.setDirection(QAbstractAnimation.Direction.Backward)
        self._hover_anim.start()
        return super().leaveEvent(event)

    def mousePressEvent(self, event):
        self.clicked.emit()
        return super().mousePressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect().adjusted(0, 0, -1, -1)

        if self._light_theme:
            text_unchecked = QColor(70, 70, 70)
            text_checked = QColor(20, 20, 20)
        else:
            text_unchecked = QColor(160, 160, 160)
            text_checked = QColor(210, 210, 210)

        if self._active_progress > 0:
            fill = QColor(self._accent)
            fill.setAlpha(int(30 * self._active_progress))
            p.setBrush(fill)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(r, 8, 8)

        if self._hover_progress > 0:
            hl = QColor(255, 255, 255)
            hl.setAlpha(int(8 * self._hover_progress))
            p.setBrush(hl)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(r, 8, 8)

        border = QColor(self._accent)
        border.setAlpha(30)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(border, 1))
        p.drawRoundedRect(r, 8, 8)

        if self._active_progress > 0:
            lr = QRect(r.left() + 6, r.bottom() - 3, r.width() - 12, 3)
            lc = QColor(self._accent)
            lc.setAlpha(int(255 * self._active_progress))
            p.setBrush(lc)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(lr, 2, 2)

        p.setPen(text_checked if self._checked else text_unchecked)
        f = self.font()
        f.setPointSize(9)
        f.setWeight(QFont.Weight.Bold if self._checked else QFont.Weight.Medium)
        p.setFont(f)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._text)
        p.end()

    def set_accent(self, c):
        self._accent = c
        self.update()


class _SettingsTabBar(QWidget):
    tab_changed = Signal(int)

    def __init__(self, tabs: list[str], light_theme: bool = False, accent_color: QColor | None = None, parent=None):
        super().__init__(parent)
        self._current = 0
        self._btns: list[_SettingsTabButton] = []
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        for i, text in enumerate(tabs):
            btn = _SettingsTabButton(text, light_theme=light_theme, accent=accent_color)
            self._btns.append(btn)
            root.addWidget(btn, 1)
            if i == 0:
                btn._checked = True
                btn._active_progress = 1.0
                btn.update()
            btn.clicked.connect(lambda i=i: self._on_click(i))

    def _on_click(self, idx: int):
        if idx == self._current:
            return
        self._btns[self._current].set_checked(False)
        self._current = idx
        self._btns[idx].set_checked(True)
        self.tab_changed.emit(idx)

    def set_accent(self, c: QColor):
        for btn in self._btns:
            btn.set_accent(c)

    def set_texts(self, tabs: list[str]) -> None:
        for btn, text in zip(self._btns, tabs):
            btn.set_text(text)

    def set_light_theme(self, light: bool) -> None:
        for btn in self._btns:
            btn._light_theme = light
            btn.update()

    def select(self, index: int) -> None:
        self._on_click(int(index))

    def current_index(self) -> int:
        return self._current


class _RoutingTable(QTableWidget):
    """Settings table that reports a manual row reorder.

    Qt's internal move does not carry cell widgets (the strategy combo box), so
    the drop is intercepted: the owner rebuilds the table from the reordered
    data instead of letting Qt shuffle half of the row.
    """

    rows_dropped = Signal(list, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setAlternatingRowColors(False)

    def dropEvent(self, event) -> None:
        rows = sorted({index.row() for index in self.selectedIndexes()})
        if not rows:
            event.ignore()
            return
        position = event.position().toPoint()
        target = self.rowAt(position.y())
        indicator = self.dropIndicatorPosition()
        if target < 0:
            target = self.rowCount()
        elif indicator == QAbstractItemView.DropIndicatorPosition.BelowItem:
            target += 1
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()
        self.rows_dropped.emit(rows, target)


class _RoutingSettingsMixin:
    """Settings page for domain → strategy routes (no QObject state of its own)."""

    # ── Routing settings ──────────────────────────────────────────────────────

    def _build_routing_settings_page(self) -> tuple[QWidget, dict]:
        page = QWidget()
        scroll = QScrollArea()
        scroll.setObjectName("SettingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        canvas = QWidget()
        canvas.setObjectName("SettingsCanvas")
        layout = QVBoxLayout(canvas)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        scroll.setWidget(canvas)
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(scroll, 1)

        self._routing_strategy_options = [
            dict(option)
            for option in (getattr(self, "_general_options_cache", None) or [])
        ]
        self._routing_sections: dict[str, list[str]] = {}
        self._routing_loading = False

        section = QFrame()
        section.setProperty("class", "settingsSection")
        section_layout = QVBoxLayout(section)
        section_layout.setContentsMargins(16, 14, 16, 14)
        section_layout.setSpacing(10)

        title = QLabel(self._t("Routing"))
        title.setProperty("class", "title")
        section_layout.addWidget(title)

        hint = QLabel(
            self._t(
                "Routing hint"
            )
        )
        hint.setProperty("class", "muted")
        hint.setWordWrap(True)
        section_layout.addWidget(hint)

        global_row = QHBoxLayout()
        global_row.setSpacing(8)
        global_label = QLabel(self._t("Общая стратегия:", "General strategy:"))
        global_label.setProperty("class", "muted")
        global_row.addWidget(global_label)
        self._routing_global_combo = QComboBox()
        self._routing_global_combo.setMinimumWidth(260)
        self._routing_global_combo.currentIndexChanged.connect(
            lambda _index=0: self._on_routing_global_strategy_changed()
        )
        self._populate_routing_global_combo()
        global_row.addWidget(self._routing_global_combo, 1)
        section_layout.addLayout(global_row)

        checks_section = QFrame()
        checks_section.setProperty("class", "settingsSection")
        checks_layout = QVBoxLayout(checks_section)
        checks_layout.setContentsMargins(16, 14, 16, 14)
        checks_layout.setSpacing(10)
        checks_title = QLabel(self._t("Проверки и оптимизация", "Checks & optimization"))
        checks_title.setProperty("class", "title")
        checks_layout.addWidget(checks_title)

        self._routing_controls_loading = False
        self._routing_check_on_startup = QCheckBox(
            self._t("Проверять при запуске", "Check on startup")
        )
        checks_layout.addWidget(self._routing_check_on_startup)
        self._routing_periodic_checks = QCheckBox(
            self._t("Периодические проверки", "Periodic checks")
        )
        checks_layout.addWidget(self._routing_periodic_checks)

        interval_row = QHBoxLayout()
        interval_label = QLabel(self._t("Интервал проверок, минут:", "Check interval, minutes:"))
        interval_label.setProperty("class", "muted")
        interval_row.addWidget(interval_label)
        self._routing_interval_spin = QSpinBox()
        self._routing_interval_spin.setRange(5, 1440)
        self._routing_interval_spin.setSuffix(" min")
        self._routing_interval_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self._routing_interval_spin.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self._routing_interval_spin.setValue(60)
        interval_row.addWidget(self._routing_interval_spin)
        interval_row.addStretch(1)
        checks_layout.addLayout(interval_row)

        self._routing_periodic_optimization = QCheckBox(
            self._t("Периодическая оптимизация", "Periodic optimization")
        )
        checks_layout.addWidget(self._routing_periodic_optimization)
        self._routing_auto_apply = QCheckBox(
            self._t(
                "Автоматически применять безопасные улучшения",
                "Automatically apply safe improvements",
            )
        )
        checks_layout.addWidget(self._routing_auto_apply)

        actions_row = QHBoxLayout()
        actions_row.setSpacing(8)
        self._routing_check_now_btn = QPushButton(self._t("Проверить сейчас", "Check now"))
        self._routing_check_now_btn.clicked.connect(self._routing_manual_check)
        actions_row.addWidget(self._routing_check_now_btn)
        self._routing_optimize_now_btn = QPushButton(
            self._t("Оптимизировать сейчас", "Optimize now")
        )
        self._routing_optimize_now_btn.clicked.connect(self._routing_manual_optimize)
        actions_row.addWidget(self._routing_optimize_now_btn)
        self._routing_rollback_btn = QPushButton(
            self._t("Откатить к последней стабильной", "Roll back to last stable")
        )
        self._routing_rollback_btn.clicked.connect(self._routing_rollback)
        actions_row.addWidget(self._routing_rollback_btn)
        actions_row.addStretch(1)
        checks_layout.addLayout(actions_row)

        self._routing_controls_status = QLabel("")
        self._routing_controls_status.setProperty("class", "muted")
        self._routing_controls_status.setWordWrap(True)
        checks_layout.addWidget(self._routing_controls_status)

        self._routing_availability_label = QLabel("")
        self._routing_availability_label.setProperty("class", "muted")
        self._routing_availability_label.setWordWrap(True)
        checks_layout.addWidget(self._routing_availability_label)
        self._update_routing_availability_from_state(
            getattr(self, "_routing_api_state", None)
        )

        for box in (
            self._routing_check_on_startup,
            self._routing_periodic_checks,
            self._routing_periodic_optimization,
            self._routing_auto_apply,
        ):
            box.toggled.connect(lambda _checked=False: self._save_routing_controls())
        self._routing_interval_spin.valueChanged.connect(
            lambda _value=60: self._save_routing_controls()
        )
        layout.addWidget(checks_section)

        table = _RoutingTable()
        table.setObjectName("RoutingTable")
        table.setColumnCount(3)
        table.setHorizontalHeaderLabels(
            [self._t("Rule"), self._t("Domains (comma separated)"), self._t("Strategy")]
        )
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setVisible(False)
        table.setMinimumHeight(260)
        table.itemChanged.connect(self._on_routing_item_changed)
        table.rows_dropped.connect(self._on_routing_rows_dropped)
        self._routing_table = table
        section_layout.addWidget(table, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        add_btn = QPushButton(self._t("Add rule"))
        add_btn.clicked.connect(self._add_routing_rule)
        remove_btn = QPushButton(self._t("Remove"))
        remove_btn.clicked.connect(self._remove_routing_rule)
        buttons.addWidget(add_btn)
        buttons.addWidget(remove_btn)
        export_btn = QPushButton(self._t("Экспорт", "Export"))
        export_btn.clicked.connect(self._routing_export_config_dialog)
        buttons.addWidget(export_btn)
        import_btn = QPushButton(self._t("Импорт", "Import"))
        import_btn.clicked.connect(self._routing_import_config_dialog)
        buttons.addWidget(import_btn)
        buttons.addStretch(1)
        section_layout.addLayout(buttons)

        status = QLabel("")
        status.setProperty("class", "muted")
        status.setWordWrap(True)
        self._routing_status = status
        section_layout.addWidget(status)

        note = QLabel(
            self._t(
                "Изменения маршрутизации применяются сразу; запущенный движок Zapret может кратковременно перезапуститься.",
                "Routing changes are applied immediately; a running Zapret engine may restart briefly.",
            )
        )
        note.setProperty("class", "muted")
        note.setWordWrap(True)
        section_layout.addWidget(note)

        layout.addWidget(section)
        layout.addStretch(1)

        save_timer = QTimer(page)
        save_timer.setSingleShot(True)
        save_timer.setInterval(400)
        save_timer.timeout.connect(self._save_routing_rules)
        self._routing_save_timer = save_timer

        self._refresh_routing_page()
        self._load_routing_controls()
        return page, {}

    def _populate_routing_global_combo(self) -> None:
        combo = getattr(self, "_routing_global_combo", None)
        if not isinstance(combo, QComboBox):
            return
        options = list(getattr(self, "_routing_strategy_options", None) or [])
        if not options:
            options = list(getattr(self, "_general_options_cache", None) or [])
        loading = getattr(self, "_routing_global_loading", False)
        self._routing_global_loading = True
        try:
            current = combo.currentData()
            combo.clear()
            for option in options:
                if not isinstance(option, dict):
                    continue
                sid = str(option.get("id", "") or "")
                if not sid:
                    continue
                combo.addItem(str(option.get("name") or sid), sid)
            if current:
                index = combo.findData(current)
                if index >= 0:
                    combo.setCurrentIndex(index)
        finally:
            self._routing_global_loading = loading

    def _on_routing_global_strategy_changed(self) -> None:
        if getattr(self, "_routing_global_loading", False):
            return
        marker = getattr(self, "_mark_advanced_settings_dirty", None)
        if callable(marker):
            marker()
        combo = getattr(self, "_routing_global_combo", None)
        if not isinstance(combo, QComboBox):
            return
        strategy_id = str(combo.currentData() or "")
        if not strategy_id:
            return
        client = self._get_routing_api()
        setter = getattr(client, "set_global", None) if client is not None else None
        if not callable(setter):
            container = getattr(self.context, "settings", None)
            if container is not None and hasattr(container, "update"):
                try:
                    container.update(selected_zapret_general=strategy_id)
                except Exception:
                    pass
            return
        revision = getattr(self, "_routing_api_revision", None)
        kwargs = {}
        if isinstance(revision, int):
            kwargs["expected_revision"] = revision
        def _done(result) -> None:
            state = result.get("state") if isinstance(result, dict) else None
            config = state.get("config") if isinstance(state, dict) else None
            if isinstance(config, dict):
                self._apply_api_routing_config(config)
            self._set_routing_controls_status(self._t("Сохранено", "Saved"))
        def _error(error) -> None:
            self._set_routing_controls_status(str(error))
        try:
            setter(
                {"kind": "zapret", "strategy_id": strategy_id, "sections": []},
                True,
                on_done=_done,
                on_error=_error,
                **kwargs,
            )
        except Exception as error:  # noqa: BLE001
            self._set_routing_controls_status(str(error))

    def _load_routing_controls(self, settings=None) -> None:
        spin = getattr(self, "_routing_interval_spin", None)
        if spin is None:
            return
        data = None
        config = getattr(self, "_routing_api_config", None)
        if isinstance(config, dict) and isinstance(config.get("settings"), dict):
            data = config["settings"]
        if not isinstance(data, dict):
            container = settings if settings is not None else getattr(self.context, "settings", None)
            current = container.get() if container is not None and hasattr(container, "get") else None
            raw = getattr(current, "routing_settings", None) if current is not None else None
            data = dict(raw) if isinstance(raw, dict) else {}
        schedule = data.get("schedule") if isinstance(data.get("schedule"), dict) else {}
        self._routing_controls_loading = True
        try:
            self._routing_check_on_startup.setChecked(bool(schedule.get("run_on_startup", True)))
            self._routing_periodic_checks.setChecked(bool(schedule.get("periodic_enabled", True)))
            try:
                interval = int(schedule.get("interval_minutes", 60) or 60)
            except (TypeError, ValueError):
                interval = 60
            spin.setValue(max(5, min(1440, interval)))
            self._routing_periodic_optimization.setChecked(
                bool(data.get("periodic_optimization_enabled", True))
            )
            self._routing_auto_apply.setChecked(bool(data.get("auto_apply", True)))
            combo = getattr(self, "_routing_global_combo", None)
            if isinstance(combo, QComboBox):
                prefix = ""
                if isinstance(config, dict):
                    global_cfg = config.get("global") if isinstance(config.get("global"), dict) else {}
                    global_strategy = global_cfg.get("strategy") if isinstance(global_cfg.get("strategy"), dict) else {}
                    if str(global_strategy.get("kind", "") or "") == "zapret":
                        prefix = str(global_strategy.get("strategy_id", "") or "")
                if not prefix and settings is not None:
                    current_value = settings.get() if hasattr(settings, "get") else None
                    prefix = str(getattr(current_value, "selected_zapret_general", "") or "")
                if prefix:
                    index = combo.findData(prefix)
                    if index >= 0:
                        was_loading = getattr(self, "_routing_global_loading", False)
                        self._routing_global_loading = True
                        try:
                            combo.setCurrentIndex(index)
                        finally:
                            self._routing_global_loading = was_loading
        finally:
            self._routing_controls_loading = False

    def _routing_controls_payload(self) -> dict:
        return {
            "auto_apply": bool(getattr(self._routing_auto_apply, "isChecked", lambda: True)()),
            "periodic_optimization_enabled": bool(
                getattr(self._routing_periodic_optimization, "isChecked", lambda: True)()
            ),
            "schedule": {
                "run_on_startup": bool(
                    getattr(self._routing_check_on_startup, "isChecked", lambda: True)()
                ),
                "periodic_enabled": bool(
                    getattr(self._routing_periodic_checks, "isChecked", lambda: True)()
                ),
                "interval_minutes": int(getattr(self._routing_interval_spin, "value", lambda: 60)()),
            },
        }

    def _save_routing_controls(self, *_args) -> None:
        if getattr(self, "_routing_controls_loading", False):
            return
        marker = getattr(self, "_mark_advanced_settings_dirty", None)
        if callable(marker):
            marker()
        payload = self._routing_controls_payload()
        container = getattr(self.context, "settings", None)
        merged: dict | None = None
        try:
            current_settings = container.get() if container is not None else None
            raw = getattr(current_settings, "routing_settings", None) if current_settings is not None else None
            merged = dict(raw) if isinstance(raw, dict) else {}
            merged["auto_apply"] = payload["auto_apply"]
            merged["periodic_optimization_enabled"] = payload["periodic_optimization_enabled"]
            schedule = dict(merged.get("schedule") or {}) if isinstance(merged.get("schedule"), dict) else {}
            schedule.update(payload["schedule"])
            merged["schedule"] = schedule
        except Exception:
            merged = None
        client = self._get_routing_api()
        setter = getattr(client, "set_settings", None) if client is not None else None
        if not callable(setter):
            # No routing API: preserve the legacy Python persistence path.
            if merged is not None and container is not None and hasattr(container, "update"):
                try:
                    container.update(routing_settings=merged)
                except Exception:
                    pass
            self._set_routing_controls_status(self._t("Сохранено", "Saved"))
            return
        params = dict(payload)
        revision = getattr(self, "_routing_api_revision", None)
        if isinstance(revision, int):
            params["expected_revision"] = revision

        def _done(result) -> None:
            config = getattr(self, "_routing_api_config", None)
            if isinstance(config, dict) and isinstance(result, dict):
                updated = dict(config)
                updated["settings"] = result
                self._routing_api_config = updated
            # Keep the in-memory copy aligned without writing settings.json
            # a second time: the Rust sidecar owns this persistence path.
            if merged is not None and container is not None:
                try:
                    current = container.get()
                    if current is not None and hasattr(current, "routing_settings"):
                        current.routing_settings = dict(merged)
                except Exception:
                    pass
            self._set_routing_controls_status(self._t("Сохранено", "Saved"))

        def _error(error) -> None:
            self._set_routing_controls_status(str(error))

        try:
            setter(params, on_done=_done, on_error=_error)
        except Exception as error:  # noqa: BLE001
            self._set_routing_controls_status(str(error))

    def _set_routing_controls_status(self, text: str) -> None:
        label = getattr(self, "_routing_controls_status", None)
        if isinstance(label, QLabel):
            label.setText(str(text))

    def _routing_manual_check(self) -> None:
        client = self._get_routing_api()
        starter = getattr(client, "check_start", None) if client is not None else None
        if not callable(starter):
            self._set_routing_controls_status(
                self._t("API маршрутизации недоступен", "Routing API is unavailable")
            )
            return

        def _done(handle) -> None:
            op_id = str((handle or {}).get("operation_id", "")) if isinstance(handle, dict) else ""
            self._set_routing_controls_status(
                self._t(f"Проверка запущена: {op_id}", f"Check started: {op_id}")
            )

        try:
            starter({}, on_done=_done, on_error=lambda error: self._set_routing_controls_status(str(error)))
        except Exception as error:  # noqa: BLE001
            self._set_routing_controls_status(str(error))

    def _routing_manual_optimize(self) -> None:
        client = self._get_routing_api()
        starter = getattr(client, "autoselect_start", None) if client is not None else None
        if not callable(starter):
            self._set_routing_controls_status(
                self._t("API маршрутизации недоступен", "Routing API is unavailable")
            )
            return

        def _done(handle) -> None:
            op_id = str((handle or {}).get("operation_id", "")) if isinstance(handle, dict) else ""
            self._set_routing_controls_status(
                self._t(f"Оптимизация запущена: {op_id}", f"Optimization started: {op_id}")
            )

        try:
            starter({}, on_done=_done, on_error=lambda error: self._set_routing_controls_status(str(error)))
        except Exception as error:  # noqa: BLE001
            self._set_routing_controls_status(str(error))

    def _routing_rollback(self) -> None:
        client = self._get_routing_api()
        rollback = getattr(client, "rollback_last_stable", None) if client is not None else None
        if not callable(rollback):
            self._set_routing_controls_status(
                self._t("API маршрутизации недоступен", "Routing API is unavailable")
            )
            return
        kwargs = {}
        revision = getattr(self, "_routing_api_revision", None)
        if isinstance(revision, int):
            kwargs["expected_revision"] = revision

        def _done(result) -> None:
            state = result.get("state") if isinstance(result, dict) else None
            config = state.get("config") if isinstance(state, dict) else None
            if isinstance(config, dict):
                self._apply_api_routing_config(config)
            self._set_routing_controls_status(self._t("Откат выполнен", "Rolled back"))

        try:
            rollback(on_done=_done, on_error=lambda error: self._set_routing_controls_status(str(error)), **kwargs)
        except Exception as error:  # noqa: BLE001
            self._set_routing_controls_status(str(error))

    # ── Routing API v1 client ────────────────────────────────────────────────

    def _get_routing_api(self):
        client = getattr(self, "_routing_api", None)
        if client is None:
            context = getattr(self, "context", None)
            backend = getattr(context, "backend", None) if context is not None else None
            if backend is not None:
                client = RoutingApiClient(backend)
                self._routing_api = client
                try:
                    client.add_event_listener(self._on_routing_api_event)
                except Exception:
                    pass
        if client is None:
            return None
        try:
            if not bool(getattr(client, "available", False)):
                return None
            supports = getattr(client, "supports", None)
            if callable(supports):
                try:
                    if not supports("routing.get_config"):
                        return None
                except Exception:
                    return None
        except Exception:
            return None
        return client

    def _on_routing_api_error(self, error) -> None:
        text = str(getattr(error, "message", error) or error)
        logging = getattr(getattr(self, "context", None), "logging", None)
        if logging is not None:
            try:
                logging.log("warning", "routing_api_error", error=text)
            except Exception:
                pass
        status = getattr(self, "_routing_status", None)
        if isinstance(status, QLabel):
            status.setText(self._t(f"Ошибка API маршрутизации: {text}", f"Routing API error: {text}"))

    @staticmethod
    def _api_rule_to_legacy_row(rule: dict) -> dict:
        strategy = rule.get("strategy") if isinstance(rule.get("strategy"), dict) else {}
        kind = str(strategy.get("kind", "") or "")
        strategy_id = str(strategy.get("strategy_id", "") or "") if kind == "zapret" else ""
        sections = list(strategy.get("sections") or []) if kind == "zapret" else []
        return {
            "id": str(rule.get("id", "") or ""),
            "enabled": bool(rule.get("enabled", True)),
            "hostlist": list(rule.get("hostlist") or []),
            "strategy_id": strategy_id,
            "sections": sections,
            "_pinned": bool(rule.get("pinned", False)),
            "_source": str(rule.get("source", "user") or "user"),
            "_priority": int(rule.get("priority", 100) or 100),
            "_strategy_kind": kind,
        }

    @staticmethod
    def _api_rule_from_row(row: dict, previous: dict | None) -> dict:
        strategy_id = str(row.get("strategy_id", "") or "")
        if strategy_id:
            strategy = {
                "kind": "zapret",
                "strategy_id": strategy_id,
                "sections": list(row.get("sections") or []),
            }
        elif isinstance(previous, dict) and isinstance(previous.get("strategy"), dict):
            strategy = dict(previous["strategy"])
        else:
            strategy = {"kind": "zapret", "strategy_id": "", "sections": []}
        return {
            "id": str(row.get("id", "") or ""),
            "enabled": bool(row.get("enabled", True)),
            "hostlist": list(row.get("hostlist") or []),
            "strategy": strategy,
            "priority": int(previous.get("priority", 100)) if isinstance(previous, dict) else 100,
            "pinned": bool(previous.get("pinned", False)) if isinstance(previous, dict) else False,
            "source": str(previous.get("source", "user")) if isinstance(previous, dict) else "user",
        }

    def _apply_api_routing_config(self, config) -> None:
        if not isinstance(config, dict):
            return
        self._routing_api_config = dict(config)
        rules = config.get("rules") if isinstance(config.get("rules"), list) else []
        api_rules = [dict(item) for item in rules if isinstance(item, dict)]
        self._routing_api_rules = api_rules
        try:
            self._routing_api_revision = int(config.get("revision", 0) or 0)
        except (TypeError, ValueError):
            self._routing_api_revision = 0
        legacy_rows = [self._api_rule_to_legacy_row(rule) for rule in api_rules]
        self._routing_sections = {
            row["id"]: list(row.get("sections") or []) for row in legacy_rows
        }
        table = getattr(self, "_routing_table", None)
        if table is not None and hasattr(table, "setRowCount") and hasattr(table, "rowCount"):
            self._routing_loading = True
            try:
                table.setRowCount(0)
                for index, row in enumerate(legacy_rows):
                    self._append_routing_row(row, index)
            finally:
                self._routing_loading = False
        combo = getattr(self, "_routing_global_combo", None)
        if isinstance(combo, QComboBox):
            global_cfg = config.get("global") if isinstance(config.get("global"), dict) else {}
            global_strategy = global_cfg.get("strategy") if isinstance(global_cfg.get("strategy"), dict) else {}
            chosen = str(global_strategy.get("strategy_id", "") or "") if str(global_strategy.get("kind", "") or "") == "zapret" else ""
            if chosen:
                if combo.findData(chosen) < 0:
                    combo.addItem(chosen, chosen)
                index = combo.findData(chosen)
                if index >= 0:
                    was_loading = getattr(self, "_routing_global_loading", False)
                    self._routing_global_loading = True
                    try:
                        combo.setCurrentIndex(index)
                    finally:
                        self._routing_global_loading = was_loading
        self._update_routing_status()
        context = getattr(self, "context", None)
        settings = getattr(context, "settings", None) if context is not None else None
        if settings is not None:
            mappings = [
                {
                    "id": row["id"],
                    "enabled": row["enabled"],
                    "hostlist": row["hostlist"],
                    "strategy_id": row["strategy_id"],
                    "sections": row["sections"],
                }
                for row in legacy_rows
            ]
            changes: dict[str, object] = {}
            current = [
                rule.to_mapping()
                for rule in normalize_rules(getattr(settings.get(), "routing_rules", []))
            ]
            if current != mappings:
                changes["routing_rules"] = mappings
            global_config = config.get("global") if isinstance(config.get("global"), dict) else {}
            global_strategy = global_config.get("strategy") if isinstance(global_config.get("strategy"), dict) else {}
            selected_general = ""
            if str(global_strategy.get("kind", "") or "") == "zapret":
                selected_general = str(global_strategy.get("strategy_id", "") or "")
            if selected_general and selected_general != str(getattr(settings.get(), "selected_zapret_general", "") or ""):
                changes["selected_zapret_general"] = selected_general
            selected_services = config.get("selected_service_ids")
            if isinstance(selected_services, list):
                normalized_services = [str(item) for item in selected_services if str(item)]
                if normalized_services != list(getattr(settings.get(), "selected_service_ids", []) or []):
                    changes["selected_service_ids"] = normalized_services
            if changes:
                settings.update(**changes)
        refresh_favorites = getattr(self, "_refresh_dashboard_favorites", None)
        if callable(refresh_favorites):
            refresh_favorites()
        load_controls = getattr(self, "_load_routing_controls", None)
        if callable(load_controls):
            load_controls()

    def _on_routing_api_config(self, config) -> None:
        self._apply_api_routing_config(config)

    def _on_routing_api_config_for_sync(self, config) -> None:
        self._apply_api_routing_config(config)
        rows = getattr(self, "_pending_routing_rows_for_api", None)
        self._pending_routing_rows_for_api = None
        if rows is not None:
            self._sync_routing_rules_api(rows)

    def _on_routing_api_strategies(self, strategies) -> None:
        if not isinstance(strategies, list):
            return
        self._routing_api_strategies = list(strategies)
        existing_by_id = {
            str(option.get("id", "")): option
            for option in (getattr(self, "_routing_strategy_options", None) or [])
            if isinstance(option, dict)
        }
        options = []
        for item in strategies:
            if not isinstance(item, dict):
                continue
            strategy_id = str(item.get("id", "") or "")
            if not strategy_id:
                continue
            previous = existing_by_id.get(strategy_id, {})
            bundle = str(item.get("bundle", "") or "")
            options.append(
                {
                    "id": strategy_id,
                    "name": str(item.get("name", "") or ""),
                    "bundle": bundle,
                    "bundle_id": str(previous.get("bundle_id", "") or bundle),
                    "path": str(previous.get("path", "") or ""),
                }
            )
        if options:
            self._routing_strategy_options = options
            self._populate_routing_global_combo()
            config = getattr(self, "_routing_api_config", None)
            if isinstance(config, dict) and isinstance(getattr(self, "_routing_table", None), object) and getattr(self, "_routing_table", None) is not None:
                if hasattr(self._routing_table, "setRowCount"):
                    self._apply_api_routing_config(config)

    def _on_routing_api_services(self, services) -> None:
        if isinstance(services, list):
            self._routing_api_services = list(services)
            self._rebuild_service_catalog(services)

    def _on_routing_api_history(self, page) -> None:
        if isinstance(page, dict):
            self._routing_history_page = page

    def _on_routing_api_info(self, info) -> None:
        if isinstance(info, dict):
            self._routing_api_info = info

    def _on_routing_api_routes(self, routes) -> None:
        if isinstance(routes, list):
            self._routing_api_routes = [dict(item) for item in routes if isinstance(item, dict)]

    def load_routing_routes_via_api(self, *, on_done=None, on_error=None):
        client = self._get_routing_api()
        if client is None:
            error = ApiError("engine_unavailable", "Routing API is unavailable")
            if on_error is not None:
                on_error(error)
            return None
        def _done(routes) -> None:
            self._on_routing_api_routes(routes)
            if on_done is not None:
                on_done(routes)
        return client.list_routes(on_done=_done, on_error=on_error or self._on_routing_api_error)

    def replace_routing_rules_via_api(
        self,
        rules: list[dict],
        *,
        overwrite_user_rules: bool = False,
        expected_revision: int | None = None,
        on_done=None,
        on_error=None,
    ):
        client = self._get_routing_api()
        if client is None:
            error = ApiError("engine_unavailable", "Routing API is unavailable")
            if on_error is not None:
                on_error(error)
            return None
        revision = expected_revision if expected_revision is not None else getattr(self, "_routing_api_revision", None)
        def _done(result) -> None:
            state = result.get("state") if isinstance(result, dict) else None
            config = state.get("config") if isinstance(state, dict) else None
            if isinstance(config, dict):
                self._apply_api_routing_config(config)
            if on_done is not None:
                on_done(result)
        return client.replace_rules(
            rules,
            overwrite_user_rules=bool(overwrite_user_rules),
            expected_revision=revision,
            on_done=_done,
            on_error=on_error or self._on_routing_api_error,
        )

    def resume_routing_operation_via_api(self, operation_id: str, *, on_done=None, on_error=None):
        client = self._get_routing_api()
        operation_id = str(operation_id or "").strip()
        if client is None or not operation_id:
            return None
        def _done(snapshot) -> None:
            if isinstance(snapshot, dict):
                state = str(snapshot.get("state", "") or "").lower()
                if state == "running":
                    self._resumed_operation_id = operation_id
            if on_done is not None:
                on_done(snapshot)
        return client.operation_get(operation_id, on_done=_done, on_error=on_error or self._on_routing_api_error)

    def _resume_active_operation_from_state(self, state: dict) -> None:
        active = state.get("active_operation") if isinstance(state.get("active_operation"), dict) else None
        operation_id = str(active.get("operation_id", "") or "") if active else ""
        if not operation_id or operation_id == getattr(self, "_resumed_operation_id", None):
            return
        self._resumed_operation_id = operation_id
        try:
            self.resume_routing_operation_via_api(operation_id)
        except Exception:
            pass

    def _on_routing_api_state(self, state) -> None:
        if not isinstance(state, dict):
            return
        self._routing_api_state = state
        self._update_routing_availability_from_state(state)
        self._resume_active_operation_from_state(state)
        config = state.get("config")
        if isinstance(config, dict):
            self._apply_api_routing_config(config)

    def _format_check_timestamp(self, value) -> str:
        try:
            millis = float(value)
        except (TypeError, ValueError):
            return ""
        try:
            return datetime.fromtimestamp(millis / 1000.0).astimezone().strftime("%H:%M:%S")
        except Exception:
            return ""

    def _update_routing_availability_from_state(self, state) -> None:
        label = getattr(self, "_routing_availability_label", None)
        if not isinstance(label, QLabel):
            return
        parts: list[str] = []
        if isinstance(state, dict):
            last_ms = state.get("last_check_at_unix_ms")
            timestamp = self._format_check_timestamp(last_ms)
            if timestamp:
                parts.append(
                    self._t(
                        f"Последняя проверка: {timestamp}",
                        f"Last check: {timestamp}",
                    )
                )
            else:
                parts.append(self._t("Проверка ещё не выполнялась", "Not checked yet"))
            if bool(state.get("degraded")):
                parts.append(self._t("Обнаружена деградация", "Degradation detected"))
        else:
            parts.append(self._t("Проверка ещё не выполнялась", "Not checked yet"))
        label.setText(" · ".join(parts))

    def _handle_routing_problems_event(self, data) -> None:
        if not isinstance(data, dict):
            return
        issues = data.get("issues")
        if isinstance(issues, list):
            summary = ", ".join(str(item) for item in issues[:4] if str(item).strip())
        else:
            summary = str(issues or "")
        prefix = self._t("Обнаружены проблемы маршрутизации", "Routing problems detected")
        self._set_routing_controls_status(f"{prefix}: {summary}" if summary else prefix)
        label = getattr(self, "_routing_availability_label", None)
        if isinstance(label, QLabel):
            timestamp = self._format_check_timestamp(data.get("checked_at"))
            parts: list[str] = []
            if timestamp:
                parts.append(self._t(f"Последняя проверка: {timestamp}", f"Last check: {timestamp}"))
            if bool(data.get("degraded")):
                parts.append(self._t("Обнаружена деградация", "Degradation detected"))
            if parts:
                label.setText(" · ".join(parts))

    def _handle_routing_proposal_event(self, data) -> None:
        if not isinstance(data, dict):
            return
        ready = bool(data.get("ready"))
        text = (
            self._t("Предложение маршрутизации готово", "Routing proposal ready")
            if ready
            else self._t("Предложение маршрутизации ещё не готово", "Routing proposal is not ready yet")
        )
        self._set_routing_controls_status(text)

    def _load_routing_api_snapshot(self) -> None:
        client = self._get_routing_api()
        if client is None:
            return
        calls = (
            ("api_info", {}, self._on_routing_api_info),
            ("get_state", {}, self._on_routing_api_state),
            ("list_routes", {}, self._on_routing_api_routes),
            ("list_services", {}, self._on_routing_api_services),
            ("list_strategies", {}, self._on_routing_api_strategies),
            ("history", {"limit": 50}, self._on_routing_api_history),
        )
        for method_name, kwargs, callback in calls:
            method = getattr(client, method_name, None)
            if not callable(method):
                continue
            try:
                method(on_done=callback, on_error=self._on_routing_api_error, **kwargs)
            except Exception:
                continue

    def _sync_routing_rules_api(self, rows: list[dict]) -> None:
        client = self._get_routing_api()
        if client is None:
            return
        if getattr(self, "_routing_api_rules", None) is None:
            self._pending_routing_rows_for_api = list(rows)
            try:
                client.get_config(
                    on_done=self._on_routing_api_config_for_sync,
                    on_error=self._on_routing_api_error,
                )
            except Exception:
                self._pending_routing_rows_for_api = None
            return
        previous = [
            dict(item)
            for item in getattr(self, "_routing_api_rules", [])
            if isinstance(item, dict)
        ]
        previous_by_id = {str(item.get("id", "")): item for item in previous}
        desired: list[dict] = []
        for row in rows:
            if not row.get("hostlist"):
                continue
            previous_rule = previous_by_id.get(str(row.get("id", "")))
            desired.append(self._api_rule_from_row(row, previous_rule))
        desired_by_id = {str(item["id"]): item for item in desired}
        previous_ids = [str(item.get("id", "")) for item in previous]
        desired_ids = [str(item.get("id", "")) for item in desired]
        operations: list[tuple[str, object, object]] = []
        for rule_id in previous_ids:
            if rule_id not in desired_by_id:
                operations.append(("remove", rule_id, None))
        for item in desired:
            rule_id = str(item["id"])
            prev = previous_by_id.get(rule_id)
            if prev is None:
                operations.append(("upsert", rule_id, item))
                continue
            fields = ("enabled", "hostlist", "strategy", "priority", "pinned", "source")
            if all(prev.get(field) == item.get(field) for field in fields):
                continue
            only_enabled = (
                prev.get("enabled") != item.get("enabled")
                and all(
                    prev.get(field) == item.get(field)
                    for field in fields
                    if field != "enabled"
                )
            )
            if only_enabled:
                operations.append(("enable", rule_id, bool(item.get("enabled"))))
            else:
                operations.append(("upsert", rule_id, item))
        simulated = [rule_id for rule_id in previous_ids if rule_id in desired_by_id]
        for rule_id in desired_ids:
            if rule_id not in simulated:
                simulated.append(rule_id)
        if simulated != desired_ids:
            operations.append(("reorder", list(desired_ids), None))
        if not operations:
            self._routing_api_rules = desired
            return
        self._run_routing_api_mutations(client, operations, desired)

    def _run_routing_api_mutations(self, client, operations, desired: list[dict]) -> None:
        state = {
            "index": 0,
            "revision": int(getattr(self, "_routing_api_revision", 0) or 0),
            "desired": list(desired),
        }

        def step() -> None:
            if state["index"] >= len(operations):
                self._routing_api_rules = state["desired"]
                self._update_routing_status()
                return
            kind, payload, item = operations[state["index"]]
            state["index"] += 1

            def done(result) -> None:
                if isinstance(result, dict):
                    mutation_state = result.get("state")
                    if isinstance(mutation_state, dict):
                        revision = mutation_state.get("revision")
                        if isinstance(revision, int):
                            state["revision"] = revision
                        config = mutation_state.get("config")
                        if isinstance(config, dict) and isinstance(config.get("rules"), list):
                            state["desired"] = [
                                dict(rule) for rule in config["rules"] if isinstance(rule, dict)
                            ]
                    elif isinstance(result.get("revision"), int):
                        state["revision"] = int(result["revision"])
                else:
                    state["revision"] += 1
                self._routing_api_revision = state["revision"]
                step()

            def failed(error) -> None:
                self._on_routing_api_error(error)

            try:
                expected = state["revision"]
                if kind == "remove":
                    client.remove_rule(str(payload), expected_revision=expected, on_done=done, on_error=failed)
                elif kind == "upsert":
                    client.upsert_rule(dict(item), expected_revision=expected, on_done=done, on_error=failed)
                elif kind == "enable":
                    client.set_rule_enabled(str(payload), bool(item), expected_revision=expected, on_done=done, on_error=failed)
                elif kind == "reorder":
                    client.reorder_rules(list(payload), expected_revision=expected, on_done=done, on_error=failed)
                else:
                    step()
            except Exception as error:  # noqa: BLE001
                failed(error)

        step()

    # ── API import / export ──────────────────────────────────────────────────

    @staticmethod
    def _write_json_document(path, document) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def export_routing_config_to_file(self, path, on_done=None, on_error=None):
        client = self._get_routing_api()
        if client is None:
            error = ApiError("engine_unavailable", "Routing API is unavailable")
            if on_error is not None:
                on_error(error)
            return None
        def done(document) -> None:
            try:
                self._write_json_document(path, document)
                if on_done is not None:
                    on_done(str(path))
            except Exception as error:  # noqa: BLE001
                if on_error is not None:
                    on_error(ApiError("io", str(error)))
        return client.export_config(on_done=done, on_error=on_error or self._on_routing_api_error)

    def preview_routing_import_from_file(self, path, on_preview=None, on_error=None):
        client = self._get_routing_api()
        if client is None:
            error = ApiError("engine_unavailable", "Routing API is unavailable")
            if on_error is not None:
                on_error(error)
            return None
        try:
            document = json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception as error:  # noqa: BLE001
            if on_error is not None:
                on_error(ApiError("invalid_params", f"Cannot read import file: {error}"))
            return None
        def done(preview) -> None:
            self._show_import_preview("routing", preview)
            self._pending_routing_import_document = document
            if on_preview is not None:
                on_preview(preview)
        return client.import_preview(document, on_done=done, on_error=on_error or self._on_routing_api_error)

    def apply_routing_import(
        self,
        document: dict,
        expected_revision: int,
        *,
        overwrite_user_rules: bool = False,
        on_done=None,
        on_error=None,
    ):
        client = self._get_routing_api()
        if client is None:
            error = ApiError("engine_unavailable", "Routing API is unavailable")
            if on_error is not None:
                on_error(error)
            return None
        def done(mutation) -> None:
            if isinstance(mutation, dict) and isinstance(mutation.get("state"), dict):
                self._on_routing_api_state(mutation["state"])
            if on_done is not None:
                on_done(mutation)
        return client.import_apply(
            document,
            expected_revision=int(expected_revision),
            overwrite_user_rules=bool(overwrite_user_rules),
            on_done=done,
            on_error=on_error or self._on_routing_api_error,
        )

    def export_service_catalog_to_file(self, path, on_done=None, on_error=None):
        client = self._get_routing_api()
        if client is None:
            error = ApiError("engine_unavailable", "Routing API is unavailable")
            if on_error is not None:
                on_error(error)
            return None
        def done(catalog) -> None:
            try:
                self._write_json_document(path, catalog)
                if on_done is not None:
                    on_done(str(path))
            except Exception as error:  # noqa: BLE001
                if on_error is not None:
                    on_error(ApiError("io", str(error)))
        return client.catalog_export(on_done=done, on_error=on_error or self._on_routing_api_error)

    def preview_catalog_import_from_file(self, path, on_preview=None, on_error=None):
        client = self._get_routing_api()
        if client is None:
            error = ApiError("engine_unavailable", "Routing API is unavailable")
            if on_error is not None:
                on_error(error)
            return None
        try:
            document = json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception as error:  # noqa: BLE001
            if on_error is not None:
                on_error(ApiError("invalid_params", f"Cannot read catalog file: {error}"))
            return None
        def done(preview) -> None:
            self._show_import_preview("catalog", preview)
            if on_preview is not None:
                on_preview(preview)
        return client.catalog_import_preview(document, on_done=done, on_error=on_error or self._on_routing_api_error)

    def apply_catalog_import(self, document: dict, *, on_done=None, on_error=None):
        client = self._get_routing_api()
        if client is None:
            error = ApiError("engine_unavailable", "Routing API is unavailable")
            if on_error is not None:
                on_error(error)
            return None
        return client.catalog_import_apply(
            document, on_done=on_done, on_error=on_error or self._on_routing_api_error
        )

    def _routing_export_config_dialog(self) -> None:
        path, _selected = QFileDialog.getSaveFileName(
            self,
            self._t("Экспорт конфигурации маршрутизации", "Export routing configuration"),
            str(Path.home() / "routing-export.json"),
            self._t("JSON (*.json)", "JSON (*.json)"),
        )
        if not path:
            return
        self.export_routing_config_to_file(
            path,
            on_done=lambda target: self._set_routing_controls_status(
                self._t(f"Экспортировано: {target}", f"Exported: {target}")
            ),
            on_error=lambda error: self._set_routing_controls_status(str(error)),
        )

    def _routing_import_config_dialog(self) -> None:
        path, _selected = QFileDialog.getOpenFileName(
            self,
            self._t("Импорт конфигурации маршрутизации", "Import routing configuration"),
            str(Path.home()),
            self._t("JSON (*.json)", "JSON (*.json)"),
        )
        if not path:
            return
        self.preview_routing_import_from_file(
            path,
            on_preview=self._on_routing_import_preview,
            on_error=lambda error: self._set_routing_controls_status(str(error)),
        )

    def _on_routing_import_preview(self, preview) -> None:
        if not isinstance(preview, dict):
            return
        document = getattr(self, "_pending_routing_import_document", None)
        revision = int(preview.get("base_revision", 0) or 0)
        if not isinstance(document, dict) or not bool(preview.get("valid", False)):
            return
        answer = QMessageBox.question(
            self,
            self._t("Импорт маршрутизации", "Routing import"),
            self._t(
                "Применить импортированную конфигурацию?",
                "Apply the imported routing configuration?",
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.apply_routing_import(
            document,
            revision,
            on_done=lambda _result: self._set_routing_controls_status(
                self._t("Импорт применён", "Import applied")
            ),
            on_error=lambda error: self._set_routing_controls_status(str(error)),
        )

    def _show_import_preview(self, kind: str, preview) -> None:
        status = getattr(self, "_routing_status", None)
        if not isinstance(status, QLabel) or not isinstance(preview, dict):
            return
        diff = preview.get("diff") if isinstance(preview.get("diff"), dict) else {}
        if kind == "catalog":
            added = len(diff.get("added") or [])
            removed = len(diff.get("removed") or [])
            changed = len(diff.get("changed") or [])
            text = self._t(
                f"Каталог: +{added} / ~{changed} / -{removed} сервисов.",
                f"Catalog preview: +{added} / ~{changed} / -{removed} services.",
            )
        else:
            added = len(diff.get("added") or [])
            removed = len(diff.get("removed") or [])
            changed = len(diff.get("changed") or [])
            warnings = len(preview.get("warnings") or [])
            valid = bool(preview.get("valid", False))
            text = self._t(
                f"Импорт маршрутов: {'валиден' if valid else 'есть ошибки'}, +{added} / ~{changed} / -{removed} правил, предупреждений: {warnings}.",
                f"Routing import preview: {'valid' if valid else 'has errors'}, +{added} / ~{changed} / -{removed} rules, warnings: {warnings}.",
            )
        status.setText(text)

    # ── Smart auto-select via API operations ─────────────────────────────────

    def start_routing_check_via_api(
        self,
        params: dict | None = None,
        *,
        on_progress=None,
        on_done=None,
        on_error=None,
        on_cancelled=None,
    ):
        client = self._get_routing_api()
        if client is None:
            error = ApiError("engine_unavailable", "Routing API is unavailable")
            if on_error is not None:
                on_error(error)
            return None
        self._routing_check_callbacks = {
            "on_progress": on_progress,
            "on_done": on_done,
            "on_error": on_error,
            "on_cancelled": on_cancelled,
        }
        self._routing_check_operation_id = None
        return client.check_start(
            dict(params or {}),
            on_done=self._on_routing_check_api_handle,
            on_error=self._on_routing_check_api_error,
        )

    def cancel_routing_check_via_api(self) -> None:
        operation_id = getattr(self, "_routing_check_operation_id", None)
        client = self._get_routing_api()
        if client is not None and operation_id:
            try:
                client.operation_cancel(str(operation_id))
            except Exception:
                pass

    def _on_routing_check_api_handle(self, handle) -> None:
        if isinstance(handle, dict) and handle.get("operation_id"):
            self._routing_check_operation_id = str(handle["operation_id"])

    def _on_routing_check_api_error(self, error) -> None:
        callbacks = getattr(self, "_routing_check_callbacks", None) or {}
        callback = callbacks.get("on_error")
        if callable(callback):
            try:
                callback(error)
            except Exception:
                pass
        self._routing_check_operation_id = None

    def _on_routing_api_event(self, message: dict) -> None:
        if not isinstance(message, dict):
            return
        event = str(message.get("event", "") or "")
        operation_id = message.get("operation_id")
        data = message.get("data")
        if event == "routing.problems_detected":
            self._handle_routing_problems_event(data)
            return
        if event == "routing.proposal_ready":
            self._handle_routing_proposal_event(data)
            return
        if event == "routing.changed":
            try:
                self._load_routing_api_snapshot()
            except Exception:
                pass
            return
        if event in {"history.appended", "catalog.changed"}:
            return
        if event == "operation.started" and isinstance(data, dict):
            kind = str(data.get("kind", "") or "")
            if kind in {"autoselect", "Autoselect"}:
                self._smart_autoselect_operation_id = str(operation_id or "") or None
            elif kind in {"connectivity_check", "ConnectivityCheck"}:
                self._routing_check_operation_id = str(operation_id or "") or None
            return
        check_active = getattr(self, "_routing_check_operation_id", None)
        if (
            event.startswith("operation.")
            and check_active
            and str(operation_id or "") == str(check_active)
        ):
            callbacks = getattr(self, "_routing_check_callbacks", None) or {}
            payload = (
                data.get("data")
                if isinstance(data, dict) and data.get("op") == "check"
                else data
            )
            if event == "operation.progress":
                progress = payload if isinstance(payload, dict) else {}
                callback = callbacks.get("on_progress")
                if callable(callback):
                    try:
                        callback(progress)
                    except Exception:
                        pass
            elif event == "operation.completed":
                callback = callbacks.get("on_done")
                if callable(callback):
                    try:
                        callback(payload if isinstance(payload, dict) else {})
                    except Exception:
                        pass
                self._routing_check_operation_id = None
                try:
                    self._load_routing_api_snapshot()
                except Exception:
                    pass
            elif event == "operation.failed":
                error_payload = (
                    data.get("error")
                    if isinstance(data, dict) and isinstance(data.get("error"), dict)
                    else data
                )
                callback = callbacks.get("on_error")
                if callable(callback):
                    try:
                        callback(ApiError.from_payload(error_payload))
                    except Exception:
                        pass
                self._routing_check_operation_id = None
            elif event == "operation.cancelled":
                callback = callbacks.get("on_cancelled")
                if callable(callback):
                    try:
                        callback(payload if isinstance(payload, dict) else {})
                    except Exception:
                        pass
                self._routing_check_operation_id = None
            return
        active_id = getattr(self, "_smart_autoselect_operation_id", None)
        if event.startswith("operation.") and active_id and str(operation_id or "") != str(active_id):
            return
        if event == "operation.progress":
            if not isinstance(data, dict) or str(data.get("op", "")) != "autoselect":
                return
            progress = data.get("data") if isinstance(data.get("data"), dict) else {}
            scan = progress.get("scan")
            if str(progress.get("stage", "")) == "scan_result" and isinstance(scan, dict):
                self._on_smart_autoselect_progress({"kind": "scan_result", "result": scan})
            else:
                self._on_smart_autoselect_progress(
                    {
                        "kind": "progress",
                        "current": int(progress.get("strategy_index", 0) or 0),
                        "total": int(progress.get("strategy_total", 0) or 0),
                        "name": str(progress.get("strategy_name", "") or ""),
                    }
                )
            return
        if event in {"operation.completed", "operation.failed", "operation.cancelled"}:
            if not active_id:
                return
            payload = data.get("data") if isinstance(data, dict) and data.get("op") == "autoselect" else data
            if event == "operation.completed":
                self._on_smart_autoselect_api_proposal(payload if isinstance(payload, dict) else {})
            elif event == "operation.failed":
                error = data.get("error") if isinstance(data, dict) and isinstance(data.get("error"), dict) else data
                self._on_smart_autoselect_api_error(ApiError.from_payload(error))
            else:
                self._on_smart_autoselect_api_cancelled(payload if isinstance(payload, dict) else {})
            self._smart_autoselect_operation_id = None

    def _smart_autoselect_apply_button(self, applying: bool) -> None:
        button = getattr(self, "_smart_autoselect_start", None)
        if isinstance(button, QPushButton):
            button.setText(
                self._t("Применить предложение", "Apply proposal")
                if applying
                else self._t("Начать сканирование", "Start scan")
            )

    def _smart_autoselect_finish(self, *, enable_button: bool, clear_pending: bool = False) -> None:
        self._smart_autoselect_task_id = None
        self._smart_autoselect_operation_id = None
        self._smart_autoselect_cancelled = False
        if clear_pending:
            self._smart_autoselect_pending_proposal = None
        progress = getattr(self, "_smart_autoselect_progress", None)
        if isinstance(progress, QProgressBar):
            progress.setRange(0, 1)
            progress.setValue(1)
        button = getattr(self, "_smart_autoselect_start", None)
        if isinstance(button, QPushButton):
            button.setEnabled(enable_button)
        self._smart_autoselect_apply_button(
            isinstance(getattr(self, "_smart_autoselect_pending_proposal", None), dict)
        )
        self._smart_autoselect_use_api = False

    def _on_smart_autoselect_api_handle(self, handle) -> None:
        if isinstance(handle, dict):
            operation_id = str(handle.get("operation_id", "") or "")
            if operation_id:
                self._smart_autoselect_operation_id = operation_id

    def _on_smart_autoselect_api_error(self, error) -> None:
        text = str(getattr(error, "message", error) or error)
        status = getattr(self, "_smart_autoselect_status", None)
        if isinstance(status, QLabel):
            status.setText(text)
        self._pending_smart_autoselect_apply = None
        self._smart_autoselect_finish(enable_button=True, clear_pending=False)
        _maybe_finish_onboarding_smart(self, success=False)

    def _on_smart_autoselect_api_cancelled(self, result: dict | None = None) -> None:
        status = getattr(self, "_smart_autoselect_status", None)
        if isinstance(status, QLabel):
            status.setText(
                self._t(
                    "Сканирование отменено. Настройки не изменены.",
                    "Scan cancelled. Settings were left unchanged.",
                )
            )
        self._smart_autoselect_finish(enable_button=True, clear_pending=True)
        _maybe_finish_onboarding_smart(self, success=False)

    def _on_smart_autoselect_api_proposal(self, result: dict) -> None:
        state = str(result.get("status", "") or "error")
        status = getattr(self, "_smart_autoselect_status", None)
        result_label = getattr(self, "_smart_autoselect_result", None)
        if bool(getattr(self, "_smart_autoselect_cancelled", False)) or state == "cancelled":
            self._on_smart_autoselect_api_cancelled(result)
            return
        if state == "no_working_strategy":
            if isinstance(status, QLabel):
                status.setText(
                    self._t(
                        "Ни одна стратегия не покрывает целевые домены. Настройки не изменены.",
                        "No strategy covers the target domains. Settings were left unchanged.",
                    )
                )
            self._smart_autoselect_finish(enable_button=True, clear_pending=True)
            _maybe_finish_onboarding_smart(self, success=False)
            return
        if state != "ok":
            if isinstance(status, QLabel):
                status.setText(str(result.get("error", "") or self._t("Не удалось выполнить сканирование.", "The scan failed.")))
            self._smart_autoselect_finish(enable_button=True, clear_pending=True)
            _maybe_finish_onboarding_smart(self, success=False)
            return
        proposal = result.get("proposal") if isinstance(result.get("proposal"), dict) else None
        if proposal is None:
            proposal = {
                "base_strategy_id": result.get("base_strategy_id"),
                "proposed_rules": result.get("rules") or [],
                "preserved_rules": [],
                "diff": {"added": result.get("rules") or [], "changed": [], "removed": [], "global_changed": bool(result.get("base_strategy_id"))},
                "uncovered": [],
                "reasons": result.get("reasons") or [],
                "ready": False,
                "degraded": False,
            }
        operation_id = getattr(self, "_smart_autoselect_operation_id", None) or ""
        self._smart_autoselect_pending_proposal = {
            "operation_id": operation_id,
            "result": dict(result),
            "proposal": dict(proposal),
        }
        self._smart_autoselect_task_id = None
        self._smart_autoselect_use_api = True
        progress = getattr(self, "_smart_autoselect_progress", None)
        if isinstance(progress, QProgressBar):
            progress.setRange(0, 1)
            progress.setValue(1)
        button = getattr(self, "_smart_autoselect_start", None)
        if isinstance(button, QPushButton):
            button.setEnabled(bool(operation_id))
        self._smart_autoselect_apply_button(True)
        if isinstance(status, QLabel):
            status.setText(
                self._t(
                    "Предложение готово. Проверьте изменения и подтвердите применение.",
                    "Proposal ready. Review the changes and confirm applying.",
                )
            )
        if isinstance(result_label, QLabel):
            result_label.setText(self._format_api_proposal_summary(result, proposal))
        chart = getattr(self, "_smart_autoselect_chart", None)
        if chart is not None and getattr(chart, "scans_count", 0) == 0:
            for scan in result.get("scans") or result.get("matrix") or []:
                try:
                    chart.add_scan(scan)
                except Exception:
                    pass
        if getattr(self, "_smart_autoselect_embedded", False):
            self._apply_smart_autoselect_via_api()
            return

    def _format_api_proposal_summary(self, result: dict, proposal: dict) -> str:
        base = proposal.get("base_strategy_id") or result.get("base_strategy_id") or ""
        base_name = str(result.get("base_name", "") or base)
        base_bundle = str(result.get("base_bundle", "") or "")
        base_label = " ".join(part for part in (f"({base_bundle})" if base_bundle else "", base_name) if part)
        diff = proposal.get("diff") if isinstance(proposal.get("diff"), dict) else {}
        added = diff.get("added") if isinstance(diff.get("added"), list) else []
        changed = diff.get("changed") if isinstance(diff.get("changed"), list) else []
        removed = diff.get("removed") if isinstance(diff.get("removed"), list) else []
        uncovered = proposal.get("uncovered") if isinstance(proposal.get("uncovered"), list) else []
        uncovered_domains: list[str] = []
        if uncovered and isinstance(uncovered[0], dict):
            for item in uncovered:
                if isinstance(item, dict):
                    uncovered_domains.extend(str(d) for d in (item.get("domains") or []))
        else:
            uncovered_domains = [str(item) for item in (result.get("uncovered") or [])]
        lines = [
            self._t(
                f"Базовая стратегия: {base_label}. Изменение базовой: {'да' if diff.get('global_changed') else 'нет'}.",
                f"Base strategy: {base_label}. Base change: {'yes' if diff.get('global_changed') else 'no'}.",
            ),
            self._t(
                f"Smart-правила: +{len(added)} / ~{len(changed)} / -{len(removed)}.",
                f"Smart rules: +{len(added)} / ~{len(changed)} / -{len(removed)}.",
            ),
        ]
        readiness = self._t(
            f"Готовность: {'да' if proposal.get('ready') else 'нет'} (наблюдений {proposal.get('candidate_observations', 0)}/{proposal.get('required_stable_observations', 0)})",
            f"Ready: {'yes' if proposal.get('ready') else 'no'} (observations {proposal.get('candidate_observations', 0)}/{proposal.get('required_stable_observations', 0)})",
        )
        if proposal.get("degraded"):
            readiness += " · " + self._t("деградация", "degraded")
        lines.append(readiness)
        reasons = proposal.get("reasons") if isinstance(proposal.get("reasons"), list) else result.get("reasons") or []
        if reasons:
            lines.append(self._t("Причины: ", "Reasons: ") + "; ".join(str(item) for item in reasons[:6]))
        if uncovered_domains:
            lines.append(self._t("Не покрыто: ", "Uncovered: ") + ", ".join(uncovered_domains[:12]))
        lines.append(
            self._t(
                "Настройки не изменены до подтверждения.",
                "Settings are unchanged until you confirm.",
            )
        )
        return "\n".join(lines)

    def _apply_smart_autoselect_via_api(self) -> None:
        pending = getattr(self, "_smart_autoselect_pending_proposal", None)
        if not isinstance(pending, dict):
            return
        client = self._get_routing_api()
        if client is None:
            self._on_smart_autoselect_api_error(ApiError("engine_unavailable", "Routing API is unavailable"))
            return
        operation_id = str(pending.get("operation_id", "") or "")
        if not operation_id:
            self._on_smart_autoselect_api_error(ApiError("invalid_params", "Auto-select operation id is missing"))
            return
        button = getattr(self, "_smart_autoselect_start", None)
        if isinstance(button, QPushButton):
            button.setEnabled(False)
        status = getattr(self, "_smart_autoselect_status", None)
        if isinstance(status, QLabel):
            status.setText(self._t("Применение предложения…", "Applying proposal…"))
        params: dict[str, object] = {
            "operation_id": operation_id,
            "apply_base_strategy": True,
            "restart_engine": True,
            "overwrite_user_rules": False,
        }
        revision = getattr(self, "_routing_api_revision", None)
        if isinstance(revision, int):
            params["expected_revision"] = revision
        def failed(error) -> None:
            self._on_smart_autoselect_api_error(error)
        def done(mutation) -> None:
            if isinstance(mutation, dict) and isinstance(mutation.get("state"), dict):
                self._on_routing_api_state(mutation["state"])
            self._on_smart_autoselect_api_applied(mutation, pending)
        try:
            client.autoselect_apply(params, on_done=done, on_error=failed)
        except Exception as error:  # noqa: BLE001
            failed(error)

    def _on_smart_autoselect_api_applied(self, mutation, pending: dict) -> None:
        status = getattr(self, "_smart_autoselect_status", None)
        result_label = getattr(self, "_smart_autoselect_result", None)
        result = pending.get("result") if isinstance(pending, dict) else {}
        result = result if isinstance(result, dict) else {}
        base_label = " ".join(
            part
            for part in (
                f"({result.get('base_bundle')})" if result.get("base_bundle") else "",
                str(result.get("base_name", "") or result.get("base_strategy_id", "") or ""),
            )
            if part
        )
        if isinstance(status, QLabel):
            status.setText(self._t("Готово.", "Done."))
        if isinstance(result_label, QLabel):
            result_label.setText(
                self._t(
                    f"Применено. Базовая стратегия: {base_label}. Настройки сохранены через API.",
                    f"Applied. Base strategy: {base_label}. Settings were saved through the API.",
                )
            )
        self._smart_autoselect_pending_proposal = None
        self._smart_autoselect_finish(enable_button=True, clear_pending=True)
        self._mark_dirty("dashboard", "components", "tray")
        self.refresh_all()
        if getattr(self, "_routing_table", None) is not None:
            self._refresh_routing_page()
        base_id = str(result.get("base_strategy_id", "") or "")
        _maybe_finish_onboarding_smart(self, success=True, chosen_id=base_id)

    def _routing_default_strategy(self) -> str:
        options = getattr(self, "_routing_strategy_options", [])
        if not options:
            return ""
        selected = str(self.context.settings.get().selected_zapret_general or "")
        for option in options:
            if str(option.get("id", "")) == selected:
                return selected
        return str(options[0].get("id", ""))

    def _routing_next_id(self, rows: list[dict]) -> str:
        used = {str(row.get("id", "")) for row in rows}
        index = 1
        while f"route-{index}" in used:
            index += 1
        return f"route-{index}"

    def _append_routing_row(self, rule: dict, index: int) -> None:
        table = getattr(self, "_routing_table", None)
        if table is None:
            return
        row = table.rowCount()
        table.insertRow(row)
        flags = (
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsUserCheckable
            | Qt.ItemFlag.ItemIsDragEnabled
            | Qt.ItemFlag.ItemIsDropEnabled
        )
        rule_id = str(rule.get("id") or f"route-{index + 1}")
        name_item = QTableWidgetItem(rule_id)
        name_item.setFlags(flags)
        meta: dict[str, object] = {"id": rule_id}
        for key in ("_pinned", "_source", "_priority", "_strategy_kind"):
            if key in rule:
                meta[key.lstrip("_")] = rule[key]
        name_item.setData(Qt.ItemDataRole.UserRole, meta)
        name_item.setCheckState(
            Qt.CheckState.Checked if bool(rule.get("enabled", True)) else Qt.CheckState.Unchecked
        )
        name_item.setToolTip(rule_id)
        table.setItem(row, 0, name_item)

        domains = rule.get("hostlist") or []
        domains_item = QTableWidgetItem(", ".join(str(item) for item in domains))
        domains_item.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsEditable
            | Qt.ItemFlag.ItemIsDragEnabled
            | Qt.ItemFlag.ItemIsDropEnabled
        )
        table.setItem(row, 1, domains_item)

        combo = QComboBox()
        for option in getattr(self, "_routing_strategy_options", []):
            combo.addItem(general_option_label(option), str(option.get("id", "")))
        strategy_id = str(rule.get("strategy_id") or "")
        strategy_kind = str(rule.get("_strategy_kind", "") or "")
        combo_index = combo.findData(strategy_id) if strategy_id else -1
        if combo_index < 0 and not strategy_id and strategy_kind in {"direct", "vpn"}:
            label = self._t("(напрямую)", "(direct)") if strategy_kind == "direct" else "(VPN)"
            combo.addItem(label, "")
            combo_index = combo.count() - 1
        if combo_index < 0 and strategy_id:
            combo.addItem(
                self._t(f"(отсутствует) {strategy_id}", f"(missing) {strategy_id}"),
                strategy_id,
            )
            combo_index = combo.count() - 1
        if combo_index < 0:
            combo_index = combo.findData(self._routing_default_strategy())
        if combo_index >= 0:
            combo.setCurrentIndex(combo_index)
        combo.setToolTip(strategy_id)
        combo.currentIndexChanged.connect(
            lambda _index=0, box=combo: self._on_routing_strategy_changed(box)
        )
        table.setCellWidget(row, 2, combo)

    def _flush_routing_save(self) -> None:
        """Persist a pending debounced edit (tab switch, rebuild, exit)."""
        timer = getattr(self, "_routing_save_timer", None)
        if not isinstance(timer, QTimer):
            return
        try:
            if not timer.isActive():
                return
            timer.stop()
            self._save_routing_rules()
        except RuntimeError:
            # The page (and its timer) was already deleted by Qt.
            return

    def _refresh_routing_page(self) -> None:
        table = getattr(self, "_routing_table", None)
        if table is None:
            return
        self._flush_routing_save()
        settings = self.context.settings.get()
        rules = normalize_rules(getattr(settings, "routing_rules", []))
        self._routing_sections = {rule.id: list(rule.sections) for rule in rules}
        self._routing_loading = True
        try:
            table.setRowCount(0)
            for index, rule in enumerate(rules):
                self._append_routing_row(rule.to_mapping(), index)
        finally:
            self._routing_loading = False
        self._update_routing_status()
        client = self._get_routing_api()
        if client is not None:
            try:
                client.get_config(
                    on_done=self._on_routing_api_config,
                    on_error=self._on_routing_api_error,
                )
                list_strategies = getattr(client, "list_strategies", None)
                if callable(list_strategies):
                    list_strategies(
                        on_done=self._on_routing_api_strategies,
                        on_error=self._on_routing_api_error,
                    )
                history = getattr(client, "history", None)
                if callable(history):
                    history(
                        limit=50,
                        on_done=self._on_routing_api_history,
                        on_error=self._on_routing_api_error,
                    )
            except Exception:
                pass

    def _routing_rows(self) -> list[dict]:
        table = getattr(self, "_routing_table", None)
        if table is None:
            return []
        rows: list[dict] = []
        for row in range(table.rowCount()):
            name_item = table.item(row, 0)
            domains_item = table.item(row, 1)
            combo = table.cellWidget(row, 2)
            if name_item is None:
                continue
            data = name_item.data(Qt.ItemDataRole.UserRole)
            rule_id = str((data or {}).get("id") or name_item.text() or f"route-{row + 1}")
            rows.append(
                {
                    "id": rule_id,
                    "enabled": name_item.checkState() == Qt.CheckState.Checked,
                    "hostlist": list(normalize_hosts(domains_item.text() if domains_item else "")),
                    "strategy_id": str(combo.currentData() or "") if isinstance(combo, QComboBox) else "",
                    "sections": list(self._routing_sections.get(rule_id, [])),
                }
            )
        return rows

    def _on_routing_item_changed(self, _item: QTableWidgetItem) -> None:
        if getattr(self, "_routing_loading", False):
            return
        self._schedule_routing_save()

    def _on_routing_strategy_changed(self, combo: QComboBox) -> None:
        table = getattr(self, "_routing_table", None)
        if table is None or getattr(self, "_routing_loading", False):
            return
        for row in range(table.rowCount()):
            if table.cellWidget(row, 2) is combo:
                name_item = table.item(row, 0)
                if name_item is not None:
                    data = name_item.data(Qt.ItemDataRole.UserRole) or {}
                    rule_id = str(data.get("id") or name_item.text())
                    self._routing_sections.pop(rule_id, None)
                break
        combo.setToolTip(str(combo.currentData() or ""))
        self._schedule_routing_save()

    def _schedule_routing_save(self) -> None:
        marker = getattr(self, "_mark_advanced_settings_dirty", None)
        if callable(marker):
            marker()
        timer = getattr(self, "_routing_save_timer", None)
        if isinstance(timer, QTimer):
            timer.start()

    def _save_routing_rules(self) -> None:
        if getattr(self, "_routing_loading", False):
            return
        rows = self._routing_rows()
        mappings = [
            RoutingRule.from_mapping(row).to_mapping() for row in rows
        ]
        self.context.settings.update(routing_rules=mappings)
        self._update_routing_status()
        if self._get_routing_api() is not None:
            try:
                self._sync_routing_rules_api(rows)
            except Exception as error:  # noqa: BLE001
                self._on_routing_api_error(error)

    def _update_routing_status(self) -> None:
        label = getattr(self, "_routing_status", None)
        if label is None:
            return
        rows = self._routing_rows()
        if not rows:
            label.setText(self._t("No routing rules yet."))
            return
        available = {
            str(option.get("id", "")) for option in getattr(self, "_routing_strategy_options", [])
        }
        active = [row for row in rows if row["enabled"] and row["hostlist"]]
        text = self._t("Routing: {n} active rule(s)").format(n=len(active))
        missing = sorted(
            {
                row["strategy_id"]
                for row in rows
                if row["strategy_id"] and row["strategy_id"] not in available
            }
        )
        if missing:
            text += " · " + self._t("Missing strategies: {ids}").format(ids=", ".join(missing))
        label.setText(text)

    def _add_routing_rule(self) -> None:
        rows = self._routing_rows()
        rule = {
            "id": self._routing_next_id(rows),
            "enabled": True,
            "hostlist": [],
            "strategy_id": self._routing_default_strategy(),
            "sections": [],
        }
        self._routing_sections[rule["id"]] = []
        self._routing_loading = True
        try:
            self._append_routing_row(rule, len(rows))
        finally:
            self._routing_loading = False
        self._save_routing_rules()

    def _remove_routing_rule(self) -> None:
        table = getattr(self, "_routing_table", None)
        if table is None:
            return
        row = table.currentRow()
        if row < 0:
            return
        name_item = table.item(row, 0)
        if name_item is not None:
            data = name_item.data(Qt.ItemDataRole.UserRole) or {}
            self._routing_sections.pop(str(data.get("id") or name_item.text()), None)
        table.removeRow(row)
        self._save_routing_rules()

    def _on_routing_rows_dropped(self, rows: list[int], target: int) -> None:
        table = getattr(self, "_routing_table", None)
        if table is None:
            return
        current = self._routing_rows()
        remaining = reorder_items(current, rows, target)
        insert_at = target - sum(1 for row in rows if row < target)
        insert_at = max(0, min(len(remaining) - 1, insert_at))
        self._routing_loading = True
        try:
            table.setRowCount(0)
            for index, rule in enumerate(remaining):
                self._append_routing_row(rule, index)
            if remaining:
                table.selectRow(insert_at)
        finally:
            self._routing_loading = False
        self._save_routing_rules()


class MainWindow(_RoutingSettingsMixin, QMainWindow):
    # Логическая ширина сайдбара, ширина видимой полоски в свёрнутом
    # состоянии и порог ширины окна, ниже которого сайдбар скрывается.
    # Порог намеренно вплотную к минимуму (720): сайдбар исчезает только
    # когда окно реально поджимают к минимальному размеру.
    _SIDEBAR_WIDTH = 78
    _SIDEBAR_STRIP_WIDTH = 14
    _SIDEBAR_AUTO_COLLAPSE_WIDTH = 760
    # Высота панели заголовка в обычном и «плотном» (низкое окно) виде.
    _TITLE_BAR_HEIGHT = 52
    _TITLE_BAR_HEIGHT_COMPACT = 40
    # Пороги высоты окна с гистерезисом: панель сжимается только вплотную
    # к минимуму (440), а не при любом уменьшении, и не мерцает на границе.
    _TITLE_BAR_COMPACT_BELOW = 500
    _TITLE_BAR_FULL_AT = 520
    # Стандартный размер окна — цель кнопки «Вернуть стандартный размер окна».
    _DEFAULT_WINDOW_SIZE = (860, 520)
    # Резервная (Qt-уровневая) зона ресайза у краёв, если нативный
    # WM_NCHITTEST не отработал. Логические пиксели.
    _FRAMELESS_RESIZE_BORDER = 8

    def __init__(
        self,
        context: ApplicationContext,
        launch_hidden: bool = False,
        startup_show_onboarding: bool = False,
        startup_snapshot: dict[str, object] | None = None,
        skip_autosettings: bool = False,
    ) -> None:
        super().__init__()
        _startup_trace("MainWindow: __init__ start")
        base_font = QFont(_load_ui_font_family(context.paths.ui_assets_dir), 10)
        base_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
        base_font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        self._headers_font_family = _load_headers_font_family(context.paths.ui_assets_dir)
        app = QApplication.instance()
        if app is not None:
            app.setFont(base_font)
        self.setFont(base_font)
        self.context = context
        self._launch_hidden = launch_hidden
        self._startup_show_onboarding = startup_show_onboarding
        self._skip_autosettings = skip_autosettings
        self._skip_next_show_focus = launch_hidden
        self._drag_pos: QPoint | None = None
        self._taskbar_created_message = 0
        self._force_exit = False
        self._shutdown_started = False
        self._nav_buttons: list[QToolButton] = []
        self._github_sidebar_btn: GitHubSidebarButton | None = None
        self._status_badges: dict[str, StatusBadge] = {}
        self._min_btn: QToolButton | None = None
        self._close_btn: QToolButton | None = None
        self._toggle_in_progress = False
        self._autostart_in_progress = False
        self._toggle_pulse_anim: QVariantAnimation | None = None
        self._loading_frame = 0
        self._loading_timer = QTimer(self)
        self._loading_timer.setInterval(220)
        self._loading_timer.timeout.connect(self._advance_loading_caption)
        self._component_loading_timer = QTimer(self)
        self._component_loading_timer.setInterval(200)
        self._component_loading_timer.timeout.connect(self._advance_component_loading)
        self._ui_signals = _UiSignals()
        self._ui_signals.toggle_done.connect(self._on_master_toggle_finished)
        self._ui_signals.component_action_done.connect(self._on_component_action_done)
        self._ui_signals.general_test_progress.connect(self._on_general_test_progress)
        self._ui_signals.general_test_done.connect(self._on_general_test_done)
        self._ui_signals.update_check_done.connect(self._on_update_check_done)
        self._ui_signals.update_check_progress.connect(self._on_update_check_progress)
        self._ui_signals.update_prepare_done.connect(self._on_update_prepare_done)
        self._ui_signals.update_prepare_progress.connect(self._on_update_prepare_progress)
        self._ui_signals.update_install_done.connect(self._on_update_install_done)
        self._ui_signals.update_install_progress.connect(self._on_update_install_progress)
        self._ui_signals.update_stage_done.connect(self._on_update_stage_done)
        self._ui_signals.page_payload_ready.connect(self._on_page_payload_ready)
        self._updating_general_combo = False
        self._pending_info_message: tuple[str, str] | None = None
        self._components_cards_root: QWidget | None = None
        self._components_cards_layout: QHBoxLayout | None = None
        self._components_scroll: QScrollArea | None = None
        self._components_card_by_id: dict[str, QFrame] = {}
        self._component_group_layouts: dict[str, QVBoxLayout] = {}
        self._component_group_pages: dict[str, object] = {}
        self._component_group_scrolls: dict[str, object] = {}
        self._components_settings_ctrl_dict: dict = {}
        self._components_scroll_target_component_id = ""
        self._component_loading_buttons: dict[str, QPushButton] = {}
        self._component_loading_base_text: dict[str, str] = {}
        self._component_loading_frame = 0
        self._general_loading_combo: QComboBox | None = None
        self._general_loading_label: QLabel | None = None
        self._general_test_dialog: AppDialog | None = None
        self._general_test_status_label: QLabel | None = None
        self._general_test_eta_label: QLabel | None = None
        self._general_test_counter_label: QLabel | None = None
        self._general_test_progress_bar: QProgressBar | None = None
        self._general_test_started_at = 0.0
        self._general_test_current_index = 0
        self._general_test_total = 0
        self._general_test_last_progress_at = 0.0
        self._general_test_options: list[dict[str, str]] = []
        self._general_test_results: list[dict[str, object]] = []
        self._general_test_next_option_index = 0
        self._general_test_target_budget_seconds = 0
        self._general_test_remaining_budget_seconds = 0
        self._general_test_found_working_id = ""
        self._general_test_running = False
        self._general_test_cancelled = False
        self._general_test_show_results = True
        self._general_test_auto_apply = False
        self._general_test_embedded = False
        self._general_test_eta_timer = QTimer(self)
        self._general_test_eta_timer.setInterval(1000)
        self._general_test_eta_timer.timeout.connect(self._update_general_test_eta)
        self._general_test_task_id: str | None = None
        self._general_test_original_general = ""
        self._general_test_waiting_runtime_prepare = False
        self._general_test_runtime_restore_payload: dict[str, object] | None = None
        self._mod_welcome_shown = False
        self._strategy_selection_active = False
        self._zapret_restart_active = False
        self._zapret_restart_task_ids: set[str] = set()
        self._zapret_restart_badge: QFrame | None = None
        self._zapret_restart_dot: QLabel | None = None
        self._zapret_restart_badge_label: QLabel | None = None
        self._zapret_restart_pulse: QVariantAnimation | None = None
        self._title_bar_row: QHBoxLayout | None = None
        self._dash_restart_layout: QHBoxLayout | None = None
        self._mod_welcome_shown_signatures: set[tuple[str, str]] = set()
        self._first_general_prompt: AppDialog | None = None
        self._onboarding_active = False
        self._onboarding_running = False
        self._onboarding_widget: QWidget | None = None
        self._onboarding_stage_host: QWidget | None = None
        self._onboarding_stage_layout: QStackedLayout | None = None
        self._onboarding_intro_panel: QWidget | None = None
        self._onboarding_intro_icon: QLabel | None = None
        self._onboarding_intro_title_label: QLabel | None = None
        self._onboarding_intro_desc_label: QLabel | None = None
        self._onboarding_actions_widget: QWidget | None = None
        self._onboarding_services_stage_panel: QWidget | None = None
        self._onboarding_title_label: QLabel | None = None
        self._onboarding_desc_label: QLabel | None = None
        self._onboarding_running_stage_panel: QWidget | None = None
        self._onboarding_running_title_label: QLabel | None = None
        self._onboarding_running_desc_label: QLabel | None = None
        self._onboarding_result_stage_panel: QWidget | None = None
        self._onboarding_result_title_label: QLabel | None = None
        self._onboarding_result_desc_label: QLabel | None = None
        self._onboarding_primary_btn: QPushButton | None = None
        self._onboarding_secondary_btn: QPushButton | None = None
        self._onboarding_service_action_btn: OnboardingServiceProgressButton | None = None
        self._onboarding_result_actions_widget: QWidget | None = None
        self._onboarding_result_primary_btn: QPushButton | None = None
        self._onboarding_progress_label: QLabel | None = None
        self._onboarding_progress_counter_label: QLabel | None = None
        self._onboarding_progress_bar: QProgressBar | None = None
        self._onboarding_smart_chart: QWidget | None = None
        self._smart_autoselect_chart: QWidget | None = None
        self._smart_autoselect_embedded = False
        self._onboarding_result_card: QFrame | None = None
        self._onboarding_result_label: QLabel | None = None
        self._onboarding_found_label: QLabel | None = None
        self._onboarding_wrap_widget: QWidget | None = None
        self._onboarding_intro_transition_overlay: QLabel | None = None
        self._onboarding_entry_overlay: QLabel | None = None
        self._quick_onboarding_entry_pixmap: QPixmap | None = None
        self._quick_onboarding_entry_pixmap_size = QSize()
        self._onboarding_stage = "intro"
        self._onboarding_quick_restart = False
        self._onboarding_back_btn: QToolButton | None = None
        self._onboarding_services_panel: QWidget | None = None
        self._onboarding_services_title_label: QLabel | None = None
        self._onboarding_services_hint_label: QLabel | None = None
        self._onboarding_services_count_label: QLabel | None = None
        self._onboarding_services_scroll: QScrollArea | None = None
        self._onboarding_services_fade: ScrollFadeOverlay | None = None
        self._onboarding_services_minimum = 1
        self._onboarding_transition_busy = False
        self._onboarding_transition_token = 0
        self._onboarding_manual_restart = False
        self._onboarding_services_prewarm_scheduled = False
        self._onboarding_services_prewarm_done = False
        self._onboarding_services_surface_ready = False
        self._onboarding_services_search: QLineEdit | None = None
        self._onboarding_services_prewarm_queue: list[tuple[str, str, int, bool] | tuple[str, int]] = []
        self._onboarding_quick_prewarm_done = False
        self._onboarding_prewarming = False
        self._onboarding_glow_orbit_timer = QTimer(self)
        self._onboarding_glow_orbit_timer.setInterval(16)
        self._onboarding_glow_orbit_timer.timeout.connect(self._advance_onboarding_glow_orbit)
        self._onboarding_glow_orbit_points: list[tuple[float, float]] = [(0.84, 0.16), (0.16, 0.16), (0.16, 0.86), (0.84, 0.86)]
        self._onboarding_glow_orbit_index = 0
        self._onboarding_glow_orbit_phase = -0.88
        self._services_sync_timer = QTimer(self)
        self._services_sync_timer.setSingleShot(True)
        self._services_sync_timer.timeout.connect(self._flush_selected_services_backend_sync)
        self._pending_selected_service_ids: list[str] | None = None
        self._pending_selected_services_revision = 0
        self._optimistic_selected_service_ids: list[str] | None = None
        self._services_selection_revision = 0
        self._services_selection_acked_revision = 0
        # Выбор сервисов в главном окне применяется пакетно по кнопке
        # «Сохранить», чтобы не перезапускать движок на каждый клик.
        self._services_draft_service_ids: list[str] | None = None
        self._services_save_btn: QPushButton | None = None
        self._sidebar_widget: QWidget | None = None
        self._settings_diag_dialog: AppDialog | None = None
        self._settings_diag_status_label: QLabel | None = None
        self._settings_diag_progress_bar: QProgressBar | None = None
        self._settings_diag_task_id: str | None = None
        self._settings_diag_cancelled = False
        self._tg_tuning_dialog: AppDialog | None = None
        self._tg_tuning_status_label: QLabel | None = None
        self._tg_tuning_progress_bar: QProgressBar | None = None
        self._tg_tuning_task_id: str | None = None
        self._loading_action = "connect"
        self._windows_taskbar = WindowsTaskbarIntegration()
        self._taskbar_progress_active = False
        self._taskbar_important_attention = False

        self._dashboard_title_label: QLabel | None = None
        self._services_title_label: QLabel | None = None
        self._services_subtitle_label: QLabel | None = None
        self._services_hint_label: QLabel | None = None
        self._services_count_label: QLabel | None = None
        self._services_scroll: QScrollArea | None = None
        self._mods_title_label: QLabel | None = None
        self._mods_subtitle_label: QLabel | None = None
        self._mods_add_btn: QPushButton | None = None
        self.power_aura: PowerAuraWidget | None = None
        self._editor_title_label: QLabel | None = None
        self._logs_page: QWidget | None = None
        self.logs_text: QTextEdit | None = None
        self._logs_title_label: QLabel | None = None
        self._logs_refresh_btn: QPushButton | None = None
        self._logs_source_combo: QComboBox | None = None
        self._logs_stack: QStackedWidget | None = None
        self._logs_loading_label: QLabel | None = None
        self._current_log_source = "all"
        self._pending_logs_payload: dict[str, object] | None = None
        self._logs_force_scroll_top = True
        self._logs_live_timer = QTimer(self)
        self._logs_live_timer.setInterval(1000)
        self._logs_live_timer.timeout.connect(self._refresh_logs_live)
        self._tray_show_action: QAction | None = None
        self._tray_quit_action: QAction | None = None
        self._tray_toggle_action: QAction | None = None
        self._tray_general_menu: QMenu | None = None
        self._tray_general_action_group: QActionGroup | None = None
        self._update_check_in_progress = False
        self._update_stage_in_progress = False
        self._update_prepare_dialog: AppDialog | None = None
        self._update_prepare_cancelled = False
        self._update_prepare_status_label: QLabel | None = None
        self._update_prepare_detail_label: QLabel | None = None
        self._update_prepare_bar: QProgressBar | None = None
        self._update_install_dialog: AppDialog | None = None
        self._update_install_label: QLabel | None = None
        self._update_install_bar: QProgressBar | None = None
        self._update_check_dialog: AppDialog | None = None
        self._update_check_label: QLabel | None = None
        self._last_prompted_update_version = ""
        self._compositor_fallback_applied = True
        self._native_corner_rounding = True
        self._dwm_corner_failure_traced = False
        self._corner_style_rounded: bool | None = None
        self._corner_style_radius: int | None = None
        self._theme_base_css: str = ""
        self._linux_de_corner_radius: int = 0
        self._linux_outer_shadow_margin: int = 0
        self._resize_handles: dict[str, QWidget] = {}
        self._title_bar_drag_targets: list[QWidget] = []
        self._manual_resize_active = False
        if sys.platform.startswith("linux"):
            self._linux_de_corner_radius = linux_corner_radius()
            self._linux_outer_shadow_margin = linux_outer_shadow_margin()
        self._sidebar_host = None
        self._sidebar_panel = None
        self._sidebar_stored_visible = True   # состояние по настройке/ширине окна
        self._sidebar_hover_peek = False      # временный выезд по наведению на полоску
        self._sidebar_small = False
        self._sidebar_visible = True
        self._sidebar_width_anim: QPropertyAnimation | None = None
        self._title_bar: QFrame | None = None
        self._title_bar_height_anim: QVariantAnimation | None = None
        self._title_bar_compact = False
        self._resize_edge = ""
        self._resize_origin = QPoint()
        self._resize_rect: QRect | None = None
        self._in_native_resize = False            # идёт нативный цикл WM_SIZING
        self._pending_resize_refreshes: list = []  # отложенные обновления страниц
        self._resize_refresh_flush_scheduled = False
        self._resume_component_ids: list[str] = []
        self._resume_restart_pending = False
        self._partial_restart_count = 0
        self._partial_restart_timer = QTimer(self)
        self._partial_restart_timer.setSingleShot(True)
        self._partial_restart_timer.setInterval(3000)
        self._partial_restart_timer.timeout.connect(self._auto_restart_partial)
        self._file_mode_stack: QStackedWidget | None = None
        self._file_home_page: QWidget | None = None
        self._files_home_scroll: QScrollArea | None = None
        self._files_home_host: QWidget | None = None
        self._files_home_card: QFrame | None = None
        self._file_tags_page: QWidget | None = None
        self._file_advanced_page: QWidget | None = None
        self._file_tag_title: QLabel | None = None
        self._file_tag_subtitle: QLabel | None = None
        self._file_tag_input: QLineEdit | None = None
        self._file_tag_canvas: QWidget | None = None
        self._file_tag_flow: FlowLayout | None = None
        self._file_tag_scroll: QScrollArea | None = None
        self._files_intro_label: QLabel | None = None
        self._file_mode_cards: list[dict[str, object]] = []
        self._current_file_collection = "domains"
        self._current_file_list_filter = "all"
        self._favorite_general_buttons: dict[str, QToolButton] = {}
        self._general_options_cache: list[dict[str, str]] | None = None
        self._general_options_refresh_in_progress = False
        self._dns_presets_cache: list[dict[str, str]] = []
        self._refresh_dirty_sections = {"dashboard", "services", "components", "mods", "files", "logs", "tray"}
        self._refresh_scheduled = False
        self._initial_refresh_pending = False
        self._merge_ensure_in_progress = False
        self._page_refresh_in_progress: set[str] = set()
        self._page_payload_cache: dict[str, object] = {}
        self._state_generation = 0
        self._task_generation: dict[str, int] = {}
        self._pending_settings_payload: dict[str, object] | None = None
        self._settings_save_revision = 0
        self._settings_save_acked_revision = 0
        self._theme_last_commit: tuple[str, str] | None = None
        self._loading_overlay_fade: QPropertyAnimation | None = None
        self._loading_overlay_context = ""
        self._profile_restart_pending = False
        self._current_file_values_cache: list[str] = []
        self._file_tag_render_values: list[str] = []
        self._file_tag_render_index = 0
        self._file_tag_render_finish_loading = False
        self._file_tag_render_generation = 0
        self._file_tag_render_summary = ""
        self._file_tag_display_signature: tuple[str, int, str] | None = None
        self._file_tag_display_limit = 900
        self._file_tag_render_timer = QTimer(self)
        self._file_tag_render_timer.setSingleShot(True)
        self._file_tag_render_timer.timeout.connect(self._render_file_tags_chunk)
        self._backend_tasks: dict[str, str] = {}
        self._backend_callbacks: dict[
            str, tuple[Callable[[dict], None], Callable[[str], None] | None]
        ] = {}
        self._backend_attached = False
        self._tg_proxy_connect_dlg: QDialog | None = None
        self._autostart_watchdog = QTimer(self)
        self._autostart_watchdog.setSingleShot(True)
        self._autostart_watchdog.setInterval(120000)
        self._autostart_watchdog.timeout.connect(self._on_autostart_watchdog_timeout)
        self._component_defs_cache: dict[str, ComponentDefinition] = {}
        self._component_states_cache: dict[str, ComponentState] = {}
        self._mods_index_cache: list[object] = []
        self._mods_installed_cache: dict[str, object] = {}
        self._mods_catalog_loading = True
        self._pending_mod_add_ids: set[str] = set()
        self._startup_snapshot_ready = False
        self._page_blur_effect: QGraphicsBlurEffect | None = None
        self._page_opacity_effect: QGraphicsOpacityEffect | None = None
        self._page_transition_overlay: QWidget | None = None
        self._page_transition_overlay_label: QLabel | None = None
        self._page_transition_overlay_next_label: QLabel | None = None
        self._page_transition_overlay_blur_effect: QGraphicsBlurEffect | None = None
        self._page_transition_overlay_opacity_effect: QGraphicsOpacityEffect | None = None
        self._page_transition_overlay_next_opacity_effect: QGraphicsOpacityEffect | None = None
        self._pages_shell: QWidget | None = None
        self._pages_host: ContentGlowWidget | None = None
        self._content_surface: QWidget | None = None
        self._content_surface_layout: QVBoxLayout | None = None
        self._page_transition_out: QPropertyAnimation | None = None
        self._page_transition_in: QPropertyAnimation | None = None
        self._page_transition_target = -1
        self._page_transition_running = False
        self._page_transition_started_at = 0.0
        self._window_opacity_animation: QPropertyAnimation | None = None
        self._window_fade_pending_action: str | None = None
        self._background_notice_shown = False
        self._nav_highlight_initialized = False
        self._skip_next_show_fade = False
        self._initial_show_completed = False
        self._startup_deferred_refresh_scheduled = False
        self._files_refresh_token = 0
        self._files_loading_timer = QTimer(self)
        self._files_loading_timer.setInterval(170)
        self._files_loading_timer.timeout.connect(self._advance_files_loading_frame)
        self._files_loading_frame = 0
        self._files_tags_loading_label: QLabel | None = None
        self._files_list_loading_label: QLabel | None = None
        self._files_editor_loading_label: QLabel | None = None
        self._files_tags_stack: QStackedWidget | None = None
        self._files_list_stack: QStackedWidget | None = None
        self._files_editor_stack: QStackedWidget | None = None
        self._files_save_btn: QPushButton | None = None
        self._files_system_hosts_apply_btn: QPushButton | None = None
        self._files_system_hosts_revert_btn: QPushButton | None = None
        self._file_content_refresh_token = 0
        self._pending_file_content_path = ""
        self._preferred_file_path = ""
        self._file_search_shell: QWidget | None = None
        self._file_search_panel: QWidget | None = None
        self._file_search_toggle: QToolButton | None = None
        self._file_search_input: QLineEdit | None = None
        self._file_search_prev_btn: QToolButton | None = None
        self._file_search_next_btn: QToolButton | None = None
        self._file_search_matches: list[tuple[int, int]] = []
        self._file_search_index = -1
        self._file_search_expanded = False
        self._file_search_anim: QPropertyAnimation | None = None
        self._file_search_variants: dict[str, dict[str, QWidget]] = {}
        self._file_search_mode = "document"
        self._file_tag_search_matches: list[QFrame] = []
        self._file_tag_search_index = -1
        self._files_mode_opacity_effect: QGraphicsOpacityEffect | None = None
        self._files_mode_transition_out: QPropertyAnimation | None = None
        self._files_mode_transition_in: QPropertyAnimation | None = None
        self._files_mode_transition_running = False
        self._files_loading_mode_index = 0
        self._button_interactions: list[ButtonInteractionFilter] = []
        self._scroll_fade_overlays: list[ScrollFadeOverlay] = []
        self._smooth_scroll_helpers: list[SmoothScrollController] = []
        self._active_emoji_popup: QWidget | None = None

        self._light_theme = False

        self.context.profiles.ensure_default_exists(self.context.settings)
        self.context.settings.add_on_save_callback(self._save_active_profile_snapshot)

        self._icons_dir = self.context.paths.ui_assets_dir / "icons"
        self._service_icons_dir = self.context.paths.ui_assets_dir / "service_icons"
        self._icon_cache: dict[str, QIcon] = {}
        self._tray_icon_cache_key: tuple[str, int] | None = None
        self._tray_icon_cache: QIcon | None = None
        self._tray_icon_signature: tuple[int, int] | None = None
        self._tray_theme_timer: QTimer | None = None
        self._service_icon_cache: dict[str, QPixmap] = {}
        self._service_check_cache: dict[str, QPixmap] = {}
        self._catalog_services: list[dict] = []
        self._catalog_presets: dict[str, ServicePreset] = {}
        self._category_cards: list[ServiceCategoryCard] = []
        self._category_layout_signature: tuple[object, ...] | None = None
        self._services_refresh_signature: tuple[object, ...] | None = None
        self._service_catalog_revision = 0
        self._profile_carousel_card = None
        self._profile_carousel_label = None
        self._dashboard_favorites_panel = None
        self._dashboard_favorites_layout = None
        self._onboarding_category_cards: list[ServiceCategoryCard] = []
        self._nav_items = [
            NavItem("home", "home.svg", self._t("Dashboard")),
            NavItem("services", "services.svg", self._t("Services")),
            NavItem("settings", "settings.svg", self._t("Settings")),
        ]

        if isinstance(startup_snapshot, dict):
            self._seed_startup_snapshot(startup_snapshot)
            self._component_states_cache = {}
            self._component_defs_cache = {}

        # Окно изменяемого размера: минимальный размер берётся с учётом
        # вложенных layout'ов (строка оформления ~638px + поля страниц),
        # сайдбар в узких окнах скрывается автоматически, поэтому минимум
        # получается компактным.
        self.setMinimumSize(720, 440)
        self.resize(*self._DEFAULT_WINDOW_SIZE)
        self.setWindowTitle("Zapret-Zen")
        self.setWindowIcon(self._runtime_window_icon())
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)
        if sys.platform.startswith("linux") and self._linux_de_corner_radius > 0:
            # Client-side rounded corners need an alpha-capable top-level
            # surface on both X11 (compositor) and Wayland.  Tiling WMs keep
            # sharp corners and stay fully opaque.
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._load_general_options_native()
        self._build_ui()
        # Окно Advanced Settings собирается лениво при первом открытии:
        # его девять страниц заметно удлиняли холодный старт MainWindow.
        self._advanced_settings_window = None
        self._restore_window_geometry()
        self._setup_frameless_resize_handles()
        self._install_linux_titlebar_drag_filter()
        self._attach_button_animations_recursive(self.centralWidget())
        self._setup_tray()
        self._quit_shortcut = QShortcut(QKeySequence.StandardKey.Quit, self)
        self._quit_shortcut.activated.connect(self._exit_application)
        self._prepare_onboarding_services_stage()
        QTimer.singleShot(0, self._prepare_onboarding_services_surface)
        self._ensure_local_runtime_snapshot()
        QTimer.singleShot(0, self.refresh_dashboard)
        QTimer.singleShot(0, self._sync_power_aura_geometry)
        QTimer.singleShot(0, self._prepare_onboarding_services_surface)
        if self._startup_show_onboarding:
            self._set_onboarding_visible(True)
        self._apply_theme()
        if not self._launch_hidden and not self._startup_show_onboarding:
            QTimer.singleShot(0, self._prewarm_quick_onboarding_surface)
            QTimer.singleShot(650, self._cache_quick_onboarding_entry_snapshot)
        self._sync_window_icon()
        if self.context.backend is not None:
            self._connect_backend_signals(self.context.backend)
            self._load_routing_api_snapshot()
        if not self._launch_hidden:
            QTimer.singleShot(0, lambda: _bring_widget_to_front(self))
        self._sidebar_small = self.width() < self._SIDEBAR_AUTO_COLLAPSE_WIDTH
        self._sync_sidebar_state(animated=False)
        _startup_trace("MainWindow: __init__ complete")

    def _t(self, first: str, second: str | None = None) -> str:
        if second is not None:
            return first if self.context.settings.get().language == "ru" else second
        return _tr.t(first)

    def _connect_backend_signals(self, backend) -> None:
        try:
            backend.task_finished.connect(self._on_backend_task_finished)
            backend.task_failed.connect(self._on_backend_task_failed)
            backend.task_progress.connect(self._on_backend_task_progress)
        except Exception:
            pass
        api = getattr(self, "_routing_api", None)
        if api is None:
            api = RoutingApiClient()
            self._routing_api = api
        try:
            api.attach(backend)
            api.add_event_listener(self._on_routing_api_event)
        except Exception:
            pass

    def attach_backend_client(self, backend) -> None:
        self.context.backend = backend
        self._backend_attached = True
        self._connect_backend_signals(backend)
        self._ensure_local_runtime_snapshot()
        self.refresh_dashboard()
        self._sync_power_aura_geometry()
        if not self._startup_snapshot_ready:
            QTimer.singleShot(0, lambda: self._submit_backend_task("load_startup_snapshot", action_id="__startup_snapshot__"))
        self._load_routing_api_snapshot()

    def _themed_icon_color(self, filename: str) -> QColor | None:
        if filename not in {"power.svg", "share.svg", "trash.svg", "search.svg"}:
            return None
        theme = self.context.settings.get().theme
        if is_light_theme(theme):
            return QColor("#2d3c57")
        return QColor("#f3f7ff")

    def _compose_icon_slot_pixmap(
        self,
        pixmap: QPixmap,
        slot_size: QSize,
        fill_ratio: float = 1.0,
        offset_x: float = 0.0,
        offset_y: float = 0.0,
        device_ratio: float | None = None,
    ) -> QPixmap:
        if pixmap.isNull() or not slot_size.isValid():
            return pixmap
        dpr = max(1.0, float(device_ratio if device_ratio is not None else pixmap.devicePixelRatio()))
        logical_width = float(slot_size.width())
        logical_height = float(slot_size.height())
        physical_width = max(1, int(round(logical_width * dpr)))
        physical_height = max(1, int(round(logical_height * dpr)))
        canvas = QPixmap(physical_width, physical_height)
        canvas.fill(Qt.GlobalColor.transparent)
        canvas.setDevicePixelRatio(dpr)
        source_size = pixmap.deviceIndependentSize() if hasattr(pixmap, "deviceIndependentSize") else QSizeF(
            float(pixmap.width()) / max(1.0, float(pixmap.devicePixelRatio())),
            float(pixmap.height()) / max(1.0, float(pixmap.devicePixelRatio())),
        )
        target_width = float(source_size.width())
        target_height = float(source_size.height())
        max_box_width = logical_width * max(0.0, fill_ratio)
        max_box_height = logical_height * max(0.0, fill_ratio)
        if target_width > 0.0 and target_height > 0.0 and max_box_width > 0.0 and max_box_height > 0.0:
            scale = min(max_box_width / target_width, max_box_height / target_height, 1.0)
            target_width *= scale
            target_height *= scale
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        if hasattr(QPainter.RenderHint, "LosslessImageRendering"):
            painter.setRenderHint(QPainter.RenderHint.LosslessImageRendering, True)
        painter.drawPixmap(
            QRectF(
                (logical_width - target_width) / 2.0 + offset_x,
                (logical_height - target_height) / 2.0 + offset_y,
                target_width,
                target_height,
            ),
            pixmap,
            QRectF(0, 0, pixmap.width(), pixmap.height()),
        )
        painter.end()
        return canvas

    def _load_trimmed_icon_pixmap(self, icon_path: Path, size: int) -> QPixmap:
        pixmap = QPixmap()
        physical_px = max(64, int(round(size * 3)))
        if icon_path.exists():
            if icon_path.suffix.lower() == ".svg":
                renderer = QSvgRenderer(str(icon_path))
                if renderer.isValid():
                    image = QImage(physical_px, physical_px, QImage.Format.Format_ARGB32_Premultiplied)
                    image.fill(Qt.GlobalColor.transparent)
                    painter = QPainter(image)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                    if hasattr(QPainter.RenderHint, "LosslessImageRendering"):
                        painter.setRenderHint(QPainter.RenderHint.LosslessImageRendering, True)
                    renderer.render(painter, QRectF(0, 0, physical_px, physical_px))
                    painter.end()
                    image = self._trim_transparent_bounds(image, padding=max(2, physical_px // 12))
                    pixmap = QPixmap.fromImage(image)
            if pixmap.isNull():
                image = QImage(str(icon_path))
                if not image.isNull():
                    image = self._trim_transparent_bounds(image, padding=max(2, physical_px // 12))
                    pixmap = QPixmap.fromImage(image)
        if pixmap.isNull():
            pixmap = QIcon(str(icon_path)).pixmap(size, size)
        return pixmap

    def _build_tinted_icon(
        self,
        icon_path: Path,
        color: QColor,
        *,
        fill_ratio: float = 1.0,
        offset_x: float = 0.0,
        offset_y: float = 0.0,
    ) -> QIcon:
        base = QIcon(str(icon_path))
        icon = QIcon()
        for size in (14, 16, 18, 20, 24, 26, 32):
            source = self._load_trimmed_icon_pixmap(icon_path, size)
            if source.isNull():
                continue
            pixmap = self._compose_icon_slot_pixmap(
                source,
                QSize(size, size),
                fill_ratio,
                offset_x,
                offset_y,
                device_ratio=self._service_icon_device_ratio(),
            )
            painter = QPainter(pixmap)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            painter.fillRect(pixmap.rect(), color)
            painter.end()
            icon.addPixmap(pixmap)
        return icon if not icon.isNull() else base

    def _icon(self, filename: str) -> QIcon:
        tint = self._themed_icon_color(filename)
        cache_key = filename if tint is None else f"{filename}|{tint.name(QColor.NameFormat.HexArgb)}"
        cached = self._icon_cache.get(cache_key)
        if cached is not None:
            return cached
        icon_path = self._icons_dir / filename
        icon = self._build_tinted_icon(icon_path, tint) if tint is not None else QIcon(str(icon_path))
        self._icon_cache[cache_key] = icon
        return icon

    def _component_defs(self) -> dict[str, ComponentDefinition]:
        if self._component_defs_cache:
            return dict(self._component_defs_cache)
        return {}

    def _seed_startup_snapshot(self, payload: dict[str, object]) -> None:
        self._update_runtime_snapshot_from_payload(payload)
        self._update_mods_cache_from_payload(payload)
        self._update_general_options_from_payload(payload)
        self._page_payload_cache["components"] = {
            "components": payload.get("components", []),
            "states": payload.get("states", []),
            "general_options": payload.get("general_options", []),
            "dns_presets": payload.get("dns_presets", []),
        }
        if "index" in payload or "installed" in payload:
            self._page_payload_cache["mods"] = {
                "index": payload.get("index", []),
                "installed": payload.get("installed", []),
            }
        self._startup_snapshot_ready = "components" in payload or "states" in payload

    def _should_show_onboarding(self) -> bool:
        if self._launch_hidden:
            return False
        return (not self._onboarding_seen()) and bool(self._sorted_general_options())

    def _ensure_widget_opacity_ready(self, widget: QWidget | None) -> None:
        if widget is None:
            return
        effect = getattr(widget, "_opacity_effect", None)
        if not isinstance(effect, QGraphicsOpacityEffect):
            effect = QGraphicsOpacityEffect(widget)
            effect.setOpacity(1.0)
            widget.setGraphicsEffect(effect)
            widget._opacity_effect = effect  # type: ignore[attr-defined]

    def _schedule_onboarding_services_prewarm(self) -> None:
        if self._onboarding_services_prewarm_done or self._onboarding_services_prewarm_scheduled:
            return
        self._onboarding_services_prewarm_scheduled = True
        self._onboarding_services_prewarm_done = True

    def _prewarm_quick_onboarding_surface(self) -> None:
        if self._onboarding_quick_prewarm_done or self._launch_hidden or self._startup_show_onboarding:
            return
        if self._onboarding_widget is None:
            return
        self._onboarding_quick_prewarm_done = True
        previous_updates = self.updatesEnabled()
        self._onboarding_prewarming = True
        try:
            self.setUpdatesEnabled(False)
            self._onboarding_quick_restart = True
            self._set_onboarding_visible(True)
            self._jump_onboarding_to_services_stage(lightweight=True)
            self._set_onboarding_visible(False)
        finally:
            self._onboarding_prewarming = False
            self._onboarding_quick_restart = False
            self.setUpdatesEnabled(previous_updates)

    def _prepare_onboarding_services_surface(self) -> bool:
        if self._onboarding_services_panel is None:
            return False
        self._prepare_onboarding_services_stage()
        self.refresh_services()
        self._update_service_selection_summary()
        self._onboarding_services_panel.ensurePolished()
        layout = self._onboarding_services_panel.layout()
        if layout is not None:
            try:
                layout.activate()
            except Exception:
                pass
        self._onboarding_services_panel.updateGeometry()
        self._relayout_onboarding_content()
        self._onboarding_services_surface_ready = bool(self._onboarding_category_cards)
        return self._onboarding_services_surface_ready

    def _prepare_onboarding_services_stage(self) -> None:
        for widget in (
            self._onboarding_intro_panel,
            self._onboarding_services_stage_panel,
            self._onboarding_running_stage_panel,
            self._onboarding_result_stage_panel,
        ):
            self._ensure_widget_opacity_ready(widget)
        if self._onboarding_services_panel is not None:
            self._onboarding_services_panel.ensurePolished()
        if self._onboarding_service_action_btn is not None:
            self._onboarding_service_action_btn.set_theme(self.context.settings.get().theme)
            self._onboarding_service_action_btn.set_force_light(True)
            self._onboarding_service_action_btn.set_selection_state(
                len(self._selected_service_ids()),
                self._onboarding_services_minimum,
                text=self._t("Continue"),
            )

    def _onboarding_seen_marker_path(self) -> Path:
        return self.context.paths.data_dir / ".services_onboarding_seen_v2"

    def _legacy_onboarding_seen_marker_path(self) -> Path:
        return self.context.paths.data_dir / ".onboarding_seen"

    def _onboarding_seen(self) -> bool:
        try:
            return self._onboarding_seen_marker_path().exists()
        except Exception:
            return False

    def _legacy_onboarding_seen(self) -> bool:
        try:
            if self._legacy_onboarding_seen_marker_path().exists():
                return True
        except Exception:
            pass
        return False

    def _mark_onboarding_seen(self) -> None:
        try:
            self._onboarding_seen_marker_path().write_text("1\n", encoding="utf-8")
        except Exception:
            pass
        self._onboarding_manual_restart = False

    def _restart_onboarding_from_settings(self) -> None:
        self._onboarding_manual_restart = True
        self._set_onboarding_visible(True)
        self._apply_onboarding_style()
        self._relayout_onboarding_content()
        QTimer.singleShot(0, lambda: self._sync_onboarding_back_button_visibility(force=True))

    def _cache_quick_onboarding_entry_snapshot(self) -> None:
        if self._launch_hidden or self._onboarding_active or self._onboarding_entry_overlay is not None:
            return
        if self.isMinimized() or not self.isVisible() or self.width() <= 0 or self.height() <= 0:
            return
        pixmap = self.grab()
        if pixmap.isNull():
            return
        self._quick_onboarding_entry_pixmap = pixmap
        self._quick_onboarding_entry_pixmap_size = QSize(self.size())

    def _restart_onboarding_from_dashboard(self) -> None:
        if (
            self._onboarding_widget is None
            or self._onboarding_transition_busy
            or self._onboarding_entry_overlay is not None
        ):
            return
        self._onboarding_manual_restart = True
        self._onboarding_quick_restart = True
        self._prepare_onboarding_services_surface()
        overlay = QLabel(self)
        overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        cached = self._quick_onboarding_entry_pixmap
        if cached is not None and not cached.isNull() and self._quick_onboarding_entry_pixmap_size == self.size():
            overlay.setPixmap(cached)
        else:
            overlay.setPixmap(self.grab())
        overlay.setGeometry(self.rect())
        overlay.show()
        overlay.raise_()
        self._onboarding_entry_overlay = overlay
        QTimer.singleShot(0, lambda: self._prepare_quick_onboarding_entry(overlay))
        QTimer.singleShot(0, lambda: self._sync_onboarding_back_button_visibility(force=True))

    def _show_quick_onboarding_surface(self) -> None:
        self._onboarding_active = True
        self._onboarding_transition_busy = False
        self._onboarding_transition_token += 1
        self._clear_onboarding_intro_transition_overlay()
        self._apply_onboarding_quick_chrome(self.context.settings.get().theme, True)
        if self._onboarding_widget is not None:
            self._onboarding_widget.setVisible(True)
        if self._pages_shell is not None:
            self._pages_shell.setVisible(False)
        if self._page_transition_overlay is not None:
            self._page_transition_overlay.hide()
            self._page_transition_overlay.clear_transition()
        self._page_transition_running = False
        self._page_transition_started_at = 0.0
        self._page_transition_target = self.pages.currentIndex() if hasattr(self, "pages") else -1
        if self._content_surface_layout is not None:
            self._content_surface_layout.setContentsMargins(0, 0, 0, 0)
            self._content_surface_layout.setSpacing(0)
        if self._sidebar_widget is not None:
            self._sidebar_widget.setVisible(False)
        if self._onboarding_service_action_btn is not None:
            self._position_onboarding_service_action()
            self._onboarding_service_action_btn.raise_()
        if getattr(self, "_onboarding_back_btn", None) is not None:
            self._onboarding_back_btn.move(18, 16)
            self._onboarding_back_btn.raise_()

    def _prepare_quick_onboarding_entry(self, overlay: QLabel) -> None:
        if overlay is not self._onboarding_entry_overlay:
            return
        if not self._prepare_onboarding_services_surface():
            QTimer.singleShot(16, lambda: self._prepare_quick_onboarding_entry(overlay))
            return
        self._show_quick_onboarding_surface()
        if self._onboarding_stage == "services" and self._onboarding_services_stage_panel is not None:
            self._onboarding_services_stage_panel.show()
            self._finish_show_onboarding_services_stage()
        else:
            self._jump_onboarding_to_services_stage(lightweight=True)
        self._prepare_onboarding_services_surface()
        effect = QGraphicsOpacityEffect(overlay)
        overlay.setGraphicsEffect(effect)
        effect.setOpacity(1.0)
        animation = QPropertyAnimation(effect, b"opacity", overlay)
        animation.setDuration(280)
        animation.setStartValue(1.0)
        animation.setEndValue(0.0)
        animation.setEasingCurve(QEasingCurve.Type.InOutCubic)

        def _finish() -> None:
            if overlay is self._onboarding_entry_overlay:
                self._onboarding_entry_overlay = None
            overlay.hide()
            overlay.deleteLater()

        animation.finished.connect(_finish)
        overlay._onboarding_entry_animation = animation  # type: ignore[attr-defined]
        animation.start()

    def _cancel_quick_onboarding(self) -> None:
        if not (self._onboarding_quick_restart or self._onboarding_manual_restart) or self._onboarding_running:
            return
        self._onboarding_quick_restart = False
        self._onboarding_manual_restart = False
        if getattr(self, "_onboarding_back_btn", None) is not None:
            self._onboarding_back_btn.hide()
        self._fade_out_onboarding_to_app()

    def _jump_onboarding_to_services_stage(self, *, lightweight: bool = False) -> None:
        self._onboarding_transition_busy = False
        self._onboarding_transition_token += 1
        self._onboarding_stage = "services"
        self._sync_onboarding_background_stage(animated=not lightweight)
        self._prepare_onboarding_services_stage()
        if self._onboarding_stage_layout is not None and self._onboarding_services_stage_panel is not None:
            self._onboarding_stage_layout.setCurrentWidget(self._onboarding_services_stage_panel)
        for panel in (
            self._onboarding_intro_panel,
            self._onboarding_running_stage_panel,
            self._onboarding_result_stage_panel,
        ):
            if panel is not None:
                panel.hide()
        if self._onboarding_services_stage_panel is not None:
            self._reset_widget_opacity(self._onboarding_services_stage_panel)
            self._onboarding_services_stage_panel.show()
        if getattr(self, "_onboarding_back_btn", None) is not None:
            show_back = self._onboarding_quick_restart or self._onboarding_manual_restart
            self._onboarding_back_btn.setVisible(show_back)
            if show_back:
                self._onboarding_back_btn.raise_()
        self._finish_show_onboarding_services_stage()
        self._prepare_onboarding_services_surface()
        if not lightweight:
            self._apply_onboarding_style()
            self._relayout_onboarding_content()

    def _component_states(self) -> dict[str, ComponentState]:
        if self._component_states_cache:
            return dict(self._component_states_cache)
        return {}

    def _ensure_local_runtime_snapshot(self) -> None:
        self._component_defs_cache = dict(self._component_defs_cache)
        self._component_states_cache = dict(self._component_states_cache)
        if self._component_defs_cache or self._component_states_cache:
            self._startup_snapshot_ready = True

    def _prime_runtime_snapshot_cache(self) -> None:
        self._component_defs_cache = {}
        self._component_states_cache = {}

    def _update_runtime_snapshot_from_payload(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        component_items = payload.get("components")
        if isinstance(component_items, list):
            snapshot: dict[str, ComponentDefinition] = {}
            for item in component_items:
                if isinstance(item, dict) and item.get("id"):
                    try:
                        snapshot[str(item["id"])] = ComponentDefinition(**item)
                    except Exception:
                        continue
            if snapshot:
                self._component_defs_cache = snapshot
        state_items = payload.get("states")
        if isinstance(state_items, list):
            snapshot_states: dict[str, ComponentState] = {}
            for item in state_items:
                if isinstance(item, dict) and item.get("component_id"):
                    try:
                        snapshot_states[str(item["component_id"])] = ComponentState(**item)
                    except Exception:
                        continue
            if snapshot_states:
                self._component_states_cache = snapshot_states

    def _update_mods_cache_from_payload(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        raw_index = payload.get("index")
        raw_installed = payload.get("installed")
        if "index" in payload:
            self._mods_catalog_loading = False
        if isinstance(raw_index, list):
            self._mods_index_cache = list(raw_index)
        if isinstance(raw_installed, dict):
            self._mods_installed_cache = {str(key): value for key, value in raw_installed.items()}
        elif isinstance(raw_installed, list):
            snapshot: dict[str, object] = {}
            for item in raw_installed:
                item_id = str(getattr(item, "id", "") or (item.get("id", "") if isinstance(item, dict) else ""))
                if item_id:
                    snapshot[item_id] = item
            self._mods_installed_cache = snapshot
        try:
            self._sync_mod_services_from_mods()
        except Exception:
            pass

    def _update_general_options_from_payload(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        raw_options = payload.get("general_options")
        if isinstance(raw_options, list):
            normalized = [item for item in raw_options if isinstance(item, dict) and item.get("id")]
            self._general_options_cache = normalized
        raw_dns = payload.get("dns_presets")
        if isinstance(raw_dns, list):
            self._dns_presets_cache = [item for item in raw_dns if isinstance(item, dict) and item.get("id")]

    def showEvent(self, event: QEvent) -> None:
        super().showEvent(event)
        _startup_trace("MainWindow: showEvent")
        self._sync_window_icon()
        if sys.platform.startswith("win"):
            # Windows may drop the DWM corner-preference attribute (and, in
            # some cases, re-add WS_EX_LAYERED) once the window is hidden.
            # Re-request rounding on every re-show so restoring from the tray
            # does not leave square 90-degree corners.
            self._apply_opaque_window_mask()
            _startup_trace("MainWindow: DWM rounded corners re-applied on show")
        elif sys.platform.startswith("linux"):
            self._apply_opaque_window_mask()
        if self.isMinimized():
            # The window is being shown in a minimized state (custom minimize
            # button / OS minimize). Never run the fade-in animation, the
            # post-show page sync or the bring-to-front logic here:
            # raise_() + activateWindow() would instantly restore the window.
            self._skip_next_show_fade = False
            self._skip_next_show_focus = False
            _set_window_opacity(self, 1.0)
            return
        self._sync_nav_highlight(animated=self._nav_highlight_initialized)
        if not self._nav_highlight_initialized:
            self._nav_highlight_initialized = True
        if self._skip_next_show_fade:
            self._skip_next_show_fade = False
            _set_window_opacity(self, 1.0)
        else:
            self._animate_window_fade(showing=True)
        self._schedule_post_show_sync()
        if not self._initial_show_completed:
            self._initial_show_completed = True
            self._schedule_startup_refresh()
        if self._skip_next_show_focus:
            self._skip_next_show_focus = False
            return
        QTimer.singleShot(0, lambda: _bring_widget_to_front(self))

    def _apply_opaque_frame_style(self) -> None:
        """Keep the card frame seamless in the opaque fallback.

        На Win11 DWM сам рисует контур окна, поэтому рамка RootFrame не
        нужна. На Windows 10 рамка наоборот нужна (1px по периметру) — её
        цвет зависит от темы, поэтому стиль пересобирается здесь, при
        каждой смене темы.
        """
        self._corner_style_rounded = None
        self._corner_style_radius = None
        self._sync_window_corner_style()

    def _restore_window_geometry(self) -> None:
        """Восстанавливает сохранённый размер/позицию либо подгоняет под экран."""
        raw = str(self.context.settings.get().window_geometry or "")
        restored = False
        if raw:
            try:
                data = QByteArray.fromBase64(raw.encode("ascii"))
                if not data.isEmpty():
                    restored = bool(self.restoreGeometry(data))
            except Exception:
                restored = False
        if restored:
            w = max(self.minimumWidth(), self.width())
            h = max(self.minimumHeight(), self.height())
            if (w, h) != (self.width(), self.height()):
                self.resize(w, h)
            return
        self._fit_window_to_screen()

    def _fit_window_to_screen(self) -> None:
        """Ужимает стартовый размер под доступную область экрана.

        На маленьких ноутбуках (низкое разрешение или HiDPI) окно 860×520
        могло не помещаться целиком — подгоняем вниз, не опускаясь ниже
        минимального размера.
        """
        try:
            screen = self.screen()
            if screen is None:
                screen = QApplication.primaryScreen()
            if screen is None:
                return
            avail = screen.availableGeometry()
            width = self.width()
            height = self.height()
            max_w = max(self.minimumWidth(), avail.width() - 12)
            max_h = max(self.minimumHeight(), avail.height() - 12)
            if width <= max_w and height <= max_h:
                return
            scale = min(max_w / max(1, width), max_h / max(1, height), 1.0)
            self.resize(
                max(self.minimumWidth(), int(width * scale)),
                max(self.minimumHeight(), int(height * scale)),
            )
            _startup_trace(f"MainWindow: initial size fitted to screen -> {self.width()}x{self.height()}")
        except Exception:
            pass

    def _reset_window_size(self) -> None:
        """Возвращает окно к стандартному размеру, центрирует и сохраняет.

        Кнопка «Вернуть стандартный размер окна» на странице «Инструменты».
        """
        self.resize(*self._DEFAULT_WINDOW_SIZE)
        # На маленьких экранах стандарт всё же подгоняем под доступную область.
        self._fit_window_to_screen()
        try:
            screen = self.screen()
            if screen is None:
                screen = QApplication.primaryScreen()
            if screen is not None:
                frame = self.frameGeometry()
                frame.moveCenter(screen.availableGeometry().center())
                self.move(frame.topLeft())
        except Exception:
            pass
        self._save_window_geometry()
        self._toast_notification(
            "success",
            self._t("Размер окна сброшен", "Window size reset"),
            self._t(
                "Окно вернулось к стандартному размеру и отцентрировано.",
                "The window has been reset to the default size and centered.",
            ),
        )

    def hideEvent(self, event) -> None:
        if not self.isMinimized():
            # Запоминаем размер/позицию при сворачивании в трей и закрытии —
            # для изменяемого окна это основной момент, когда геометрия
            # пользователя действительно «ушла» в настройки.
            self._save_window_geometry()
        super().hideEvent(event)

    def _save_window_geometry(self) -> None:
        try:
            data = bytes(self.saveGeometry().toBase64()).decode("ascii")
        except Exception:
            return
        try:
            current = str(self.context.settings.get().window_geometry or "")
        except Exception:
            return
        if data == current:
            return
        try:
            self.context.settings.update(window_geometry=data)
        except Exception:
            pass

    def _schedule_post_show_sync(self) -> None:
        def _sync() -> None:
            _startup_trace("MainWindow: post-show sync")
            self._sync_power_aura_geometry()
            self._sync_nav_highlight(animated=self._nav_highlight_initialized)
            if hasattr(self, "pages") and self.pages.currentIndex() == 1:
                self.refresh_services()
            elif hasattr(self, "pages") and self.pages.currentIndex() == 2:
                self._sync_settings_components_if_visible()

        QTimer.singleShot(0, _sync)
        QTimer.singleShot(120, _sync)

    def _schedule_startup_refresh(self) -> None:
        if self._startup_deferred_refresh_scheduled or self._launch_hidden:
            return
        self._startup_deferred_refresh_scheduled = True
        _startup_trace("MainWindow: startup refresh scheduled (900/1800/3600/4800ms)")

        def _refresh_current() -> None:
            _startup_trace("MainWindow: startup refresh current")
            if not self._backend_attached:
                QTimer.singleShot(250, _refresh_current)
                return
            current_index = self.pages.currentIndex() if hasattr(self, "pages") else 0
            section_map = {0: "dashboard", 1: "services", 2: "settings"}
            current = section_map.get(current_index, "dashboard")
            self._mark_dirty(current, "tray")

        def _refresh_rest() -> None:
            _startup_trace("MainWindow: startup refresh rest")
            if not self._backend_attached:
                QTimer.singleShot(300, _refresh_rest)
                return
            self._mark_dirty("dashboard", "services", "components", "mods", "files", "logs", "tray")

        QTimer.singleShot(900, _refresh_current)
        QTimer.singleShot(1800, _refresh_rest)
        if not self._onboarding_active:
            QTimer.singleShot(3600, self._maybe_run_first_general_autotest)
        QTimer.singleShot(4800, self._check_updates_on_start)
        # tg-ws-proxy включён, Telegram не найден -> окно с копируемой ссылкой (однократно).
        QTimer.singleShot(6500, self._maybe_show_tg_proxy_connect_dialog)

    def _runtime_window_icon(self) -> QIcon:
        sizes = (16, 20, 22, 24, 32, 40, 48, 64, 96, 128, 256)
        if sys.platform.startswith("linux"):
            svg_path = self._icons_dir / "app.svg"
            if svg_path.exists():
                renderer = QSvgRenderer(str(svg_path))
                if renderer.isValid():
                    icon = QIcon()
                    for size in sizes:
                        image = QImage(
                            size, size, QImage.Format.Format_ARGB32_Premultiplied
                        )
                        image.fill(Qt.GlobalColor.transparent)
                        painter = QPainter(image)
                        try:
                            renderer.render(
                                painter,
                                QRectF(0.0, 0.0, float(size), float(size)),
                            )
                        finally:
                            painter.end()
                        icon.addPixmap(QPixmap.fromImage(image))
                    if not icon.isNull():
                        return icon
        png_path = self._icons_dir / "app.png"
        if png_path.exists():
            image = QImage(str(png_path))
            if not image.isNull():
                source = QPixmap.fromImage(image)
                if not source.isNull():
                    icon = QIcon()
                    for size in sizes:
                        icon.addPixmap(
                            source.scaled(
                                size,
                                size,
                                Qt.AspectRatioMode.KeepAspectRatio,
                                Qt.TransformationMode.SmoothTransformation,
                            )
                        )
                    if not icon.isNull():
                        return icon
        return self._icon("app.ico")

    def _system_theme_is_dark(self) -> bool:
        """Detect the system color scheme (independent of the app theme)."""
        app = QApplication.instance()
        if app is not None:
            try:
                scheme = app.styleHints().colorScheme()
                if scheme == Qt.ColorScheme.Dark:
                    return True
                if scheme == Qt.ColorScheme.Light:
                    return False
            except Exception:
                pass
        if sys.platform.startswith("linux"):
            try:
                result = subprocess.run(
                    ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                value = (result.stdout or "").strip().lower()
                if "prefer-dark" in value:
                    return True
                if "prefer-light" in value:
                    return False
                result = subprocess.run(
                    ["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                theme = (result.stdout or "").strip().lower()
                if theme:
                    return "dark" in theme
            except Exception:
                pass
        if app is not None:
            try:
                return app.palette().window().color().lightnessF() < 0.5
            except Exception:
                pass
        return True

    def _tray_bypass_enabled(self) -> bool:
        try:
            states = self._component_states()
            active_ids = self._master_active_components()
            if not active_ids:
                return False
            running_ids = {
                cid
                for cid in active_ids
                if states.get(cid) and str(states[cid].status).lower() == "running"
            }
            return running_ids == set(active_ids)
        except Exception:
            return False

    def _tray_icon_color(self) -> QColor:
        if self._tray_bypass_enabled():
            raw = str(getattr(self.context.settings.get(), "accent_color", "") or "").strip()
            accent = QColor(raw) if raw else QColor()
            if accent.isValid():
                return accent
        # Светлая иконка на тёмной системной панели и наоборот.
        return QColor("#f3f7ff") if self._system_theme_is_dark() else QColor("#2d3c57")

    def _runtime_tray_icon(self, color: QColor | None = None) -> QIcon:
        svg_path = self._icons_dir / "services.svg"
        tint = QColor(color) if color is not None else self._tray_icon_color()
        if not tint.isValid():
            tint = QColor("#f3f7ff")
        cache_key = (str(svg_path), int(tint.rgba()))
        if cache_key == self._tray_icon_cache_key and self._tray_icon_cache is not None:
            return self._tray_icon_cache
        if not svg_path.exists():
            return self._runtime_window_icon()
        renderer = QSvgRenderer(str(svg_path))
        if not renderer.isValid():
            return self._runtime_window_icon()
        icon = QIcon()
        for size in (16, 20, 22, 24, 32, 40, 48, 64, 96, 128, 256):
            image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            try:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                renderer.render(painter, QRectF(0.0, 0.0, float(size), float(size)))
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
                painter.fillRect(0, 0, size, size, tint)
            finally:
                painter.end()
            icon.addPixmap(QPixmap.fromImage(image))
        if icon.isNull():
            return self._runtime_window_icon()
        self._tray_icon_cache_key = cache_key
        self._tray_icon_cache = icon
        return icon

    def _tray_icon_signature_for(self, color: QColor) -> tuple[int, int]:
        return (int(color.rgba()), 1 if self._tray_bypass_enabled() else 0)

    def _on_system_color_scheme_changed(self, *_args: object) -> None:
        self._refresh_tray_icon()
        try:
            if str(self.context.settings.get().theme).strip().lower() == "system":
                self._apply_theme()
                self._force_repolish_widget_tree()
                self._refresh_ui_after_locale_theme_change()
        except Exception:
            pass

    def _install_tray_theme_watcher(self) -> None:
        app = QApplication.instance()
        if app is not None:
            try:
                signal = getattr(app.styleHints(), "colorSchemeChanged", None)
                if signal is not None:
                    signal.connect(self._on_system_color_scheme_changed)
            except Exception:
                pass
        if self._tray_theme_timer is None:
            timer = QTimer(self)
            timer.setInterval(4000)
            timer.timeout.connect(self._refresh_tray_icon)
            timer.start()
            self._tray_theme_timer = timer

    def _sync_window_icon(self) -> None:
        icon = self._runtime_window_icon()
        self.setWindowIcon(icon)
        app = QCoreApplication.instance()
        if app is not None and hasattr(app, "setWindowIcon"):
            try:
                app.setWindowIcon(icon)  # type: ignore[attr-defined]
            except Exception:
                pass

    def _app_title_pixmap(self, size: int) -> QPixmap:
        png_path = self._icons_dir / "app.png"
        if png_path.exists():
            image = QImage(str(png_path))
            if not image.isNull():
                pixmap = QPixmap.fromImage(image)
                if not pixmap.isNull():
                    app = QApplication.instance()
                    dpr = 1.0
                    try:
                        if app is not None and app.primaryScreen() is not None:
                            dpr = max(1.0, float(app.primaryScreen().devicePixelRatio()))
                    except Exception:
                        dpr = 1.0
                    target_px = max(size, int(round(size * dpr)))
                    scaled = pixmap.scaled(
                        target_px,
                        target_px,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    scaled.setDevicePixelRatio(dpr)
                    return scaled
        ico_path = self._icons_dir / "app.ico"
        if ico_path.exists():
            pixmap = QPixmap(str(ico_path))
            if not pixmap.isNull():
                return pixmap.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        return self._runtime_window_icon().pixmap(size, size)

    def _prepare_page_geometry_for_index(self, index: int) -> None:
        if not hasattr(self, "pages"):
            return
        page = self.pages.widget(index)
        if isinstance(page, QWidget):
            page.resize(self.pages.size())
            if page.layout() is not None:
                page.layout().activate()
        if index == 0:
            self._sync_power_aura_geometry()
        elif index == 1:
            self.refresh_services()
            self._fit_category_cards()
        elif index == 2:
            self._sync_component_card_layout()
        elif index == 3:
            self._sync_settings_components_if_visible()
            self._schedule_files_page_geometry()


    def _build_ui(self) -> None:
        shell = QWidget()
        shell.setObjectName("WindowShell")
        shell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        root = QVBoxLayout(shell)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        frame = OnboardingFrame()
        frame.setObjectName("RootFrame")
        self._frame = frame

        root_frame = QVBoxLayout(frame)
        root_frame.setContentsMargins(0, 0, 0, 0)
        root_frame.setSpacing(0)

        title_bar = self._build_title_bar()
        root_frame.addWidget(title_bar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        root_frame.addLayout(body)

        sidebar = self._build_sidebar()
        self._sidebar_panel = sidebar
        sidebar_host = SidebarHost(sidebar)
        self._sidebar_host = sidebar_host
        sidebar_host.setObjectName("SidebarHost")
        # Наведение на видимую полоску свёрнутого сайдбара выдвигает его:
        # ловим Enter/Leave и на контейнере, и на самой панели.
        sidebar_host.installEventFilter(self)
        sidebar.installEventFilter(self)
        # Онбординг скрывает/показывает сайдбар через _sidebar_widget:
        # им владеет контейнер, чтобы вместе с панелью исчезала и полоса.
        self._sidebar_widget = sidebar_host
        body.addWidget(sidebar_host)
        body.addWidget(self._build_content(), 1)

        root.addWidget(frame)

        glow = ContentGlowWidget(shell)
        glow.setObjectName("FullWindowGlow")
        glow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._pages_host = glow
        glow.raise_()

        class _GlowResizer(QObject):
            def __init__(self, g, f):
                super().__init__(f)
                self._g = g
                f.installEventFilter(self)
            def eventFilter(self, obj, event):
                if event.type() == QEvent.Type.Resize:
                    self._g.setGeometry(obj.rect())
                return super().eventFilter(obj, event)
        _GlowResizer(glow, shell)
        self.setCentralWidget(shell)
        self._build_loading_overlay(shell)

    def _build_loading_overlay(self, parent: QWidget) -> None:
        overlay = QFrame(parent)
        overlay.setObjectName("LoadingOverlay")
        overlay.hide()
        layout = QVBoxLayout(overlay)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addStretch(1)
        card = QFrame()
        card.setObjectName("LoadingCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(26, 24, 26, 24)
        card_layout.setSpacing(10)
        icon = QLabel()
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setPixmap(self._app_title_pixmap(58))
        self._loading_overlay_title = QLabel(self._t("Launching Zapret-Zen"))
        self._loading_overlay_title.setProperty("class", "title")
        self._loading_overlay_label = QLabel(self._t("Loading..."))
        self._loading_overlay_label.setProperty("class", "muted")
        self._loading_overlay_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._loading_overlay_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setProperty("class", "loadingLogo")
        card_layout.addWidget(icon)
        card_layout.addWidget(self._loading_overlay_title)
        card_layout.addWidget(self._loading_overlay_label)
        layout.addWidget(card, 0, Qt.AlignmentFlag.AlignCenter)
        layout.addStretch(1)
        self._loading_overlay = overlay
        self._reposition_loading_overlay()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if sys.platform.startswith(("win", "linux")):
            self._apply_opaque_window_mask()
        self._sync_title_bar_for_height()
        self._sync_sidebar_for_width()
        self._reposition_loading_overlay()
        self._reposition_page_transition_overlay()
        self._position_onboarding_service_action()
        self._position_services_save_button()
        self._apply_content_surface_mask()
        self._position_resize_handles()
        self._relayout_onboarding_content()
        self._sync_power_aura_geometry()
        # Отложенные обновления страниц идут через _defer_resize_refresh:
        # во время нативного ресайза они копятся и выполняются один раз
        # после WM_EXITSIZEMOVE, а не по разу на каждое WM_SIZING.
        if hasattr(self, "pages") and self.pages.currentIndex() == 1:
            self._defer_resize_refresh(self._fit_category_cards)
        elif hasattr(self, "pages") and self.pages.currentIndex() == 2:
            self._defer_resize_refresh(self._sync_settings_components_if_visible)
        if self._file_mode_stack is not None:
            if self._file_mode_stack.currentIndex() == 0:
                self._defer_resize_refresh(self._sync_files_home_layout)
            elif self._file_mode_stack.currentIndex() == 1:
                self._defer_resize_refresh(self._sync_file_tag_canvas_geometry)

    def _defer_resize_refresh(self, refresh) -> None:
        """Копит отложенные обновления страницы во время ресайза.

        refresh_services стоит 20-25 мс, а resizeEvent за время
        перетаскивания вызывается десятки раз: выполнение сразу давало
        серию долгих вызовов внутри WM_SIZING и рывки окна. Пока идёт
        нативный цикл ресайза (WM_ENTERSIZEMOVE...WM_EXITSIZEMOVE),
        вызовы только накапливаются; вне цикла выполняются одним
        отложенным проходом (дубликаты не плодятся).
        """
        pending = self._pending_resize_refreshes
        # Дедупликация: у bound-метода каждый доступ (self.refresh_services)
        # даёт НОВЫЙ объект, поэтому сравнивать через is нельзя — берём
        # __func__ исходной функции.
        key = getattr(refresh, "__func__", refresh)
        if not any(getattr(item, "__func__", item) is key for item in pending):
            pending.append(refresh)
        if self._in_native_resize:
            return
        self._schedule_resize_refresh_flush()

    def _schedule_resize_refresh_flush(self) -> None:
        if self._resize_refresh_flush_scheduled:
            return
        self._resize_refresh_flush_scheduled = True
        QTimer.singleShot(0, self._flush_resize_refreshes)

    def _flush_resize_refreshes(self) -> None:
        self._resize_refresh_flush_scheduled = False
        pending = self._pending_resize_refreshes
        self._pending_resize_refreshes = []
        for refresh in pending:
            try:
                refresh()
            except Exception as error:
                _startup_trace(f"MainWindow: deferred resize refresh failed: {error!r}")

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() != QEvent.Type.WindowStateChange:
            return
        if sys.platform.startswith("win"):
            if self.isMinimized() or not self.isVisible():
                return
            # Re-affirm DWM corner rounding after minimize/restore cycles, where
            # Windows can drop the corner-preference attribute.
            QTimer.singleShot(60, self._apply_opaque_window_mask)
        elif sys.platform.startswith("linux"):
            if not self.isVisible():
                return
            # Maximized/fullscreen windows must use square corners.
            QTimer.singleShot(0, self._apply_opaque_window_mask)

    def _relayout_onboarding_content(self) -> None:
        if self._onboarding_widget is None:
            return
        page_width = max(1, self._onboarding_widget.width())
        page_height = max(1, self._onboarding_widget.height())
        content_width = max(620, min(930, page_width - 38))
        if self._onboarding_intro_desc_label is not None:
            intro_desc_width = max(420, min(720, content_width - 150))
            self._onboarding_intro_desc_label.setFixedWidth(intro_desc_width)
            intro_fm = self._onboarding_intro_desc_label.fontMetrics()
            intro_rect = intro_fm.boundingRect(0, 0, intro_desc_width, 0, int(Qt.TextFlag.TextWordWrap), self._onboarding_intro_desc_label.text())
            self._onboarding_intro_desc_label.setMinimumHeight(max(34, intro_rect.height() + 4))
        if self._onboarding_desc_label is not None:
            desc_width = max(420, min(720, content_width - 150))
            self._onboarding_desc_label.setFixedWidth(desc_width)
            fm = self._onboarding_desc_label.fontMetrics()
            rect = fm.boundingRect(0, 0, desc_width, 0, int(Qt.TextFlag.TextWordWrap), self._onboarding_desc_label.text())
            self._onboarding_desc_label.setMinimumHeight(max(34, rect.height() + 4))
        if self._onboarding_running_desc_label is not None:
            running_desc_width = max(420, min(720, content_width - 150))
            self._onboarding_running_desc_label.setFixedWidth(running_desc_width)
            running_fm = self._onboarding_running_desc_label.fontMetrics()
            running_rect = running_fm.boundingRect(0, 0, running_desc_width, 0, int(Qt.TextFlag.TextWordWrap), self._onboarding_running_desc_label.text())
            self._onboarding_running_desc_label.setMinimumHeight(max(34, running_rect.height() + 4))
        if self._onboarding_result_desc_label is not None:
            result_desc_width = max(420, min(720, content_width - 150))
            self._onboarding_result_desc_label.setFixedWidth(result_desc_width)
            result_fm = self._onboarding_result_desc_label.fontMetrics()
            result_rect = result_fm.boundingRect(0, 0, result_desc_width, 0, int(Qt.TextFlag.TextWordWrap), self._onboarding_result_desc_label.text())
            self._onboarding_result_desc_label.setMinimumHeight(max(34, result_rect.height() + 4))
        if self._onboarding_result_card is not None:
            self._onboarding_result_card.setFixedWidth(content_width)
        if self._onboarding_result_actions_widget is not None:
            self._onboarding_result_actions_widget.setFixedWidth(content_width)
        if self._onboarding_progress_bar is not None:
            progress_width = max(360, min(560, content_width - 80))
            self._onboarding_progress_bar.setFixedWidth(progress_width)
        if self._onboarding_services_panel is not None:
            btn_reserved = 62
            if self._onboarding_service_action_btn is not None:
                btn_reserved = self._onboarding_service_action_btn.height() + 18
            chrome_h = 20
            if self._onboarding_title_label is not None:
                title_fm = self._onboarding_title_label.fontMetrics()
                title_rect = title_fm.boundingRect(0, 0, content_width, 0, int(Qt.TextFlag.TextWordWrap), self._onboarding_title_label.text())
                chrome_h += max(26, title_rect.height() + 2)
            if self._onboarding_desc_label is not None:
                desc_fm = self._onboarding_desc_label.fontMetrics()
                desc_rect = desc_fm.boundingRect(0, 0, max(420, min(720, content_width - 150)), 0, int(Qt.TextFlag.TextWordWrap), self._onboarding_desc_label.text())
                chrome_h += max(34, desc_rect.height() + 2)
            available = max(0, page_height - btn_reserved - chrome_h - 6)
            scroll_height = max(240, min(400, available))
            self._layout_onboarding_category_cards(content_width)
            self._onboarding_services_panel.setFixedSize(content_width, scroll_height)
        if getattr(self, "_onboarding_back_btn", None) is not None:
            self._onboarding_back_btn.move(18, 16)
            if self._onboarding_back_btn.isVisible():
                self._onboarding_back_btn.raise_()
        self._position_onboarding_service_action()

    def _position_onboarding_service_action(self) -> None:
        button = self._onboarding_service_action_btn
        host = self._onboarding_services_stage_panel
        if button is None or host is None:
            return
        x = max(0, int((host.width() - button.width()) / 2))
        y = max(0, host.height() - button.height() - 18)
        button.move(x, y)
        if button.isVisible():
            button.raise_()

    def _format_onboarding_general_line(self, text: str) -> str:
        if self._onboarding_found_label is None:
            return text
        fm = self._onboarding_found_label.fontMetrics()
        max_width = max(340, self._onboarding_found_label.width() - 8)
        if max_width <= 0:
            max_width = 620
        return fm.elidedText(text, Qt.TextElideMode.ElideRight, max_width)

    def _apply_content_surface_mask(self) -> None:
        if self._content_surface is None:
            return
        self._content_surface.clearMask()

    def _try_dwm_rounded_corners(self) -> bool:
        """Ask the Windows 11 DWM to round the window corners natively.

        Produces smooth antialiased corners instead of the pixel-stepped
        silhouette produced by a hard QRegion mask. Returns True when the
        attribute call succeeded AND the window is not a layered window
        (layered windows are exempt from DWM corner rounding). When the
        window is still layered, removes WS_EX_LAYERED first, since the
        opaque fallback renders fully opaque content anyway.
        """
        if sys.platform != "win32":
            return False
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            dwmapi = ctypes.windll.dwmapi
            hwnd = int(self.winId())
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            if ctypes.sizeof(ctypes.c_void_p) == 8:
                ex_style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
                if ex_style & WS_EX_LAYERED:
                    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex_style & ~WS_EX_LAYERED)
                    self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
                    _startup_trace("MainWindow: removed WS_EX_LAYERED for DWM rounding")
            else:
                ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                if ex_style & WS_EX_LAYERED:
                    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style & ~WS_EX_LAYERED)
                    self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
                    _startup_trace("MainWindow: removed WS_EX_LAYERED for DWM rounding")
            value = ctypes.c_int(2)  # DWMWCP_ROUND
            result = dwmapi.DwmSetWindowAttribute(
                hwnd, 33, ctypes.byref(value), ctypes.sizeof(value)
            )
            if result != 0:
                # На Windows 10 атрибута скругления нет и вызов «падает»
                # на каждом resizeEvent — логируем только первое падение,
                # иначе запись в файл идёт каждый кадр ресайза.
                if not getattr(self, "_dwm_corner_failure_traced", False):
                    _startup_trace(f"MainWindow: DwmSetWindowAttribute rc={result}")
                    self._dwm_corner_failure_traced = True
                return False
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            is_layered = bool(ex_style & WS_EX_LAYERED)
            recovered = getattr(self, "_dwm_corner_failure_traced", False) or not bool(
                getattr(self, "_native_corner_rounding", True)
            )
            if recovered:
                # Логируем только выход из состояния «скругление
                # недоступно», а не каждый resizeEvent.
                _startup_trace(
                    f"MainWindow: DWM corner rounding requested, WS_EX_LAYERED={is_layered}"
                )
            self._dwm_corner_failure_traced = False
            return not is_layered
        except Exception as error:
            if not getattr(self, "_dwm_corner_failure_traced", False):
                _startup_trace(f"MainWindow: DWM corners unavailable: {error!r}")
                self._dwm_corner_failure_traced = True
            return False

    def _effective_linux_corner_radius(self) -> int:
        if not sys.platform.startswith("linux"):
            return 0
        if self.isMaximized() or self.isFullScreen():
            return 0
        return max(0, int(getattr(self, "_linux_de_corner_radius", 0)))

    def _window_corner_radius(self) -> int:
        if sys.platform.startswith("linux"):
            return self._effective_linux_corner_radius()
        if sys.platform.startswith("win"):
            if self.isMaximized() or self.isFullScreen():
                return 0
            return 8 if bool(getattr(self, "_native_corner_rounding", True)) else 0
        return 0

    def _apply_linux_window_corners(self) -> None:
        radius = self._effective_linux_corner_radius()
        self._native_corner_rounding = radius > 0
        # Wayland/X11 client-side rounding is drawn by the translucent
        # top-level surface; no stepped QRegion mask is required.
        self.clearMask()
        self._sync_window_corner_style()
        self._position_resize_handles()

    def _apply_opaque_window_mask(self) -> None:
        if self.isMinimized():
            # Leave the mask as-is while minimized: SetWindowRgn / DWM calls
            # made during a minimize cycle can interfere with the minimized
            # state (a resizeEvent with the minimized geometry would otherwise
            # re-apply the region mask mid-transition). Re-applied on next show.
            return
        if sys.platform.startswith("linux"):
            self._apply_linux_window_corners()
            return
        if self.isMaximized() or self.isFullScreen():
            # Maximized/fullscreen windows are square on every platform.
            self._native_corner_rounding = False
            self.clearMask()
            self._sync_window_corner_style()
            self._ensure_frameless_resize_style()
            return
        # Трассировка — только при смене состояния углов: раньше эти
        # _startup_trace (запись в файл) выполнялись на каждый resizeEvent
        # и давали ~1 мс накладных расходов на кадр ресайза.
        prev_rounded = bool(getattr(self, "_native_corner_rounding", True))
        if self._try_dwm_rounded_corners():
            self._native_corner_rounding = True
            self.clearMask()
            if not prev_rounded:
                _startup_trace("MainWindow: using DWM rounded corners, mask cleared")
        else:
            # Windows 10 и старше (или DWM-скругление недоступно): системного
            # скругления нет. Оставляем прямые углы — родной вид окна Windows 10.
            # QRegion-маску намеренно НЕ ставим: её ступенчатый контур
            # выглядит грубо и даёт «лесенку» по краям.
            self._native_corner_rounding = False
            self.clearMask()
            if prev_rounded:
                _startup_trace("MainWindow: square window corners (native Win10, no mask)")
        self._sync_window_corner_style()
        self._ensure_frameless_resize_style()

    def _apply_window_corner_css(self) -> None:
        """Rebuild the app stylesheet with the current window corner radius."""
        base = getattr(self, "_theme_base_css", "")
        if not base:
            return
        if sys.platform.startswith("linux"):
            radius = self._window_corner_radius()
            css = base + (
                f"\n#RootFrame {{ border: none; border-radius: {radius}px; }}"
                f"\n#TitleBar {{ border: none; border-top-left-radius: {radius}px; border-top-right-radius: {radius}px; }}"
                f"\n#Sidebar {{ border: none; border-bottom-left-radius: {radius}px; }}"
                f"\n#DialogRoot {{ border: none; border-radius: {radius}px; }}"
                f"\n#DialogTitleBar {{ border: none; border-top-left-radius: {radius}px; border-top-right-radius: {radius}px; }}"
            )
            if getattr(self, "_linux_de_corner_radius", 0) > 0:
                css += (
                    "\n#WindowShell { background: transparent; }"
                    "\n#RootFrame { background: transparent; }"
                    f"\n#ContentSurface {{ border-bottom-right-radius: {radius}px; }}"
                )
            self.setStyleSheet(css)
            return
        css = base + (
            "\n#RootFrame { border: none; border-radius: 0px; }"
            "\n#TitleBar { border: none; border-top-left-radius: 0px; border-top-right-radius: 0px; }"
            "\n#Sidebar { border: none; border-bottom-left-radius: 0px; }"
            "\n#DialogRoot { border: none; border-radius: 0px; }"
            "\n#DialogTitleBar { border: none; border-top-left-radius: 0px; border-top-right-radius: 0px; }"
        )
        self.setStyleSheet(css)

    def _sync_window_corner_style(self) -> None:
        """Согласует оформление краёв окна с фактическим стилем углов.

        Win11 (DWM): углы скругляет система, рамка RootFrame не нужна,
        свечение обрезается по 8px. Win10: прямые углы + тонкая рамка 1px
        по периметру, чтобы край окна читался как у родного окна, а свечение
        обрезается строго по прямоугольнику. На Linux окно рисует
        собственные скруглённые углы по правилам активного DE/WM.
        """
        radius = self._window_corner_radius()
        rounded = radius > 0
        glow = getattr(self, "_pages_host", None)
        if glow is not None:
            try:
                glow.set_corner_radius(float(radius))
            except Exception:
                pass
        if sys.platform.startswith("linux"):
            if getattr(self, "_corner_style_radius", None) == radius:
                return
            self._corner_style_radius = radius
            self._corner_style_rounded = rounded
            root_frame = self.findChild(OnboardingFrame, "RootFrame")
            if root_frame is not None:
                root_frame.set_corner_radius(float(radius))
                if getattr(self, "_linux_de_corner_radius", 0) > 0:
                    settings = self.context.settings.get()
                    root_frame.set_rounded_surface(
                        True,
                        _window_surface_color(settings.theme, settings.accent_color),
                    )
                else:
                    root_frame.setStyleSheet("")
                    root_frame.set_rounded_surface(False)
            self._apply_window_corner_css()
            return
        if getattr(self, "_corner_style_rounded", None) == rounded:
            return
        self._corner_style_rounded = rounded
        root_frame = self.findChild(OnboardingFrame, "RootFrame")
        if root_frame is None:
            return
        if rounded:
            root_frame.setStyleSheet("QFrame#RootFrame { border: none; }")
            _startup_trace("MainWindow: RootFrame border cleared for DWM corners")
        else:
            theme = self.context.settings.get().theme
            edge = "#b9c4d6" if is_light_theme(theme) else "#3a4763"
            root_frame.setStyleSheet(
                f"QFrame#RootFrame {{ border: 1px solid {edge}; border-radius: 0px; }}"
            )
            _startup_trace("MainWindow: RootFrame 1px border for native Win10 edges")

    def _sync_power_aura_geometry(self) -> None:
        if self.power_aura is None or not hasattr(self, "_power_aura_host") or not hasattr(self, "power_button"):
            return
        aura_host = getattr(self, "_power_aura_host", None)
        power_button = getattr(self, "power_button", None)
        if aura_host is None or power_button is None:
            return
        self.power_aura.setGeometry(aura_host.rect())
        button_top_left = power_button.mapTo(aura_host, QPoint(0, 0))
        button_center = QPointF(
            float(button_top_left.x()) + power_button.width() / 2.0,
            float(button_top_left.y()) + power_button.height() / 2.0,
        )
        self.power_aura.set_center_point(button_center)
        self._position_dashboard_badges()

    def _position_dashboard_badges(self) -> None:
        host = getattr(self, "_power_aura_host", None)
        badges = getattr(self, "_dashboard_badges_host", None)
        if host is None or badges is None:
            return
        try:
            content = host.contentsRect()
            margin = 14
            height = 28
            width = max(0, content.width() - margin * 2)
            y = content.top() + content.height() - margin - height
            badges.setGeometry(content.left() + margin, y, width, height)
            badges.raise_()
        except RuntimeError:
            pass

    def _reposition_loading_overlay(self) -> None:
        overlay = getattr(self, "_loading_overlay", None)
        central = self.centralWidget()
        if overlay is None or central is None:
            return
        overlay.setGeometry(0, 0, central.width(), central.height())

    def _reposition_page_transition_overlay(self) -> None:
        overlay = self._page_transition_overlay
        surface = self._content_surface
        pages_shell = self._pages_shell
        if overlay is None or surface is None:
            return
        if pages_shell is not None:
            overlay.setGeometry(pages_shell.geometry())
            overlay.set_content_rect(overlay.rect())
        else:
            overlay.setGeometry(surface.rect())
            overlay.set_content_rect(overlay.rect())

    def _show_loading_overlay(self, text: str | None = None, *, title: str | None = None, context: str = "general") -> None:
        self._loading_overlay_context = context

    def _hide_loading_overlay(self) -> None:
        self._loading_overlay_context = ""

    def _build_title_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("TitleBar")
        # Высота панели адаптивная: при низком окне панель плавно сужается.
        self._title_bar = bar
        self._title_bar_compact = self.height() < self._TITLE_BAR_COMPACT_BELOW
        bar.setFixedHeight(
            self._TITLE_BAR_HEIGHT_COMPACT if self._title_bar_compact else self._TITLE_BAR_HEIGHT
        )
        row = QHBoxLayout(bar)
        # Вертикальные отступы нулевые: элементы центрируются по высоте панели,
        # поэтому одинаково хорошо смотрятся и на 52px, и на 40px.
        row.setContentsMargins(12, 0, 12, 0)
        row.setSpacing(8)

        title = QLabel("Zapret-Zen")
        title.setProperty("class", "title")
        row.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)

        author = QLabel("by peshk0v")
        author.setProperty("class", "muted")
        author.setContentsMargins(0, 2, 0, 0)
        row.addWidget(author, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)

        # Капсула «Перезапуск Zapret…» — стилизована под капсулу статуса на
        # дашборде (ToggleStatusCard: modBadge + пульсирующая точка + подпись).
        # Вне дашборда она lives в титлбаре (видна на всех страницах), а на
        # дашборде переезжает на место статусной капсулы — см.
        # _place_zapret_restart_capsule(). Показывается, пока backend реально
        # перезапускает zapret (событие task_progress zapret_restart).
        self._title_bar_row = row
        zapret_badge = QFrame()
        zapret_badge.setProperty("class", "modBadge")
        zapret_badge.setObjectName("ToggleStatusCard")
        zapret_badge.setFixedHeight(28)
        zapret_badge_layout = QHBoxLayout(zapret_badge)
        zapret_badge_layout.setContentsMargins(10, 3, 10, 3)
        zapret_dot = QLabel()
        zapret_dot.setFixedSize(6, 6)
        zapret_dot.setObjectName("ToggleStatusDot")
        zapret_badge_label = QLabel(self._t("Перезапуск Zapret…", "Restarting Zapret…"))
        zapret_badge_label.setProperty("class", "muted")
        zapret_badge_label.setObjectName("ToggleStatusLabel")
        zapret_badge_layout.addWidget(zapret_dot)
        zapret_badge_layout.addSpacing(4)
        zapret_badge_layout.addWidget(zapret_badge_label)
        zapret_badge.hide()
        self._zapret_restart_badge = zapret_badge
        self._zapret_restart_dot = zapret_dot
        self._zapret_restart_badge_label = zapret_badge_label
        row.addWidget(zapret_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        min_btn = self._window_btn("", "min")
        self._min_btn = min_btn
        min_btn.setIconSize(QSize(15, 15))
        min_btn.clicked.connect(self._minimize_window_native)
        self._attach_button_animations(min_btn)
        close_btn = self._window_btn("", "close")
        self._close_btn = close_btn
        close_btn.setIconSize(QSize(15, 15))
        close_btn.clicked.connect(self.close)
        self._attach_button_animations(close_btn)
        row.addWidget(min_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return bar

    def _title_bar_height_for_drag(self) -> int:
        """Фактическая высота заголовка — зона перетаскивания окна."""
        bar = self._title_bar
        if bar is None:
            return self._TITLE_BAR_HEIGHT
        return max(bar.height(), self._TITLE_BAR_HEIGHT_COMPACT)

    def _sync_title_bar_for_height(self) -> None:
        """Вызывается из resizeEvent: адаптивная высота панели заголовка."""
        bar = self._title_bar
        if bar is None:
            return
        height = self.height()
        compact = self._title_bar_compact
        if height < self._TITLE_BAR_COMPACT_BELOW:
            compact = True
        elif height >= self._TITLE_BAR_FULL_AT:
            # Гистерезис: между порогами сохраняем текущее состояние,
            # чтобы панель не мерцала при ресайзе вокруг границы.
            compact = False
        target = self._TITLE_BAR_HEIGHT_COMPACT if compact else self._TITLE_BAR_HEIGHT
        if compact != self._title_bar_compact:
            self._title_bar_compact = compact
            self._animate_title_bar_height(target, animated=self.isVisible())
        elif bar.height() != target:
            self._animate_title_bar_height(target, animated=self.isVisible())

    def _animate_title_bar_height(self, target: int, *, animated: bool) -> None:
        bar = self._title_bar
        if bar is None:
            return
        anim = self._title_bar_height_anim
        if anim is not None:
            try:
                if anim.state() == QAbstractAnimation.State.Running:
                    anim.stop()
            except RuntimeError:
                anim = None
                self._title_bar_height_anim = None
        if not animated or bar.height() == target:
            bar.setFixedHeight(target)
            return
        if anim is None:
            anim = QVariantAnimation(self)
            anim.setDuration(200)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(lambda value: self._set_title_bar_height(int(round(value))))
            self._title_bar_height_anim = anim
        anim.setStartValue(bar.height())
        anim.setEndValue(target)
        anim.start()

    def _set_title_bar_height(self, height: int) -> None:
        bar = self._title_bar
        if bar is None:
            return
        bar.setFixedHeight(max(self._TITLE_BAR_HEIGHT_COMPACT, int(height)))

    def _window_btn(self, text: str, role: str) -> QToolButton:
        btn = QToolButton()
        btn.setText(text)
        btn.setProperty("class", "window")
        btn.setProperty("role", role)
        return btn

    def _window_hwnd(self) -> int:
        try:
            return int(self.winId())
        except Exception:
            return 0

    def _set_windows_taskbar_progress(self, value: int, *, state: int | None = None) -> None:
        hwnd = self._window_hwnd()
        if not hwnd:
            return
        self._taskbar_progress_active = True
        progress_state = WindowsTaskbarIntegration.TBPF_NORMAL if state is None else int(state)
        value = max(0, min(100, int(value)))
        self._windows_taskbar.set_progress_value(hwnd, value, 100)
        self._windows_taskbar.set_progress_state(hwnd, progress_state)

    def _clear_windows_taskbar_progress(self) -> None:
        self._taskbar_progress_active = False
        hwnd = self._window_hwnd()
        if not hwnd:
            return
        if self._taskbar_important_attention:
            self._windows_taskbar.set_progress_value(hwnd, 100, 100)
            self._windows_taskbar.set_progress_state(hwnd, WindowsTaskbarIntegration.TBPF_PAUSED)
        else:
            self._windows_taskbar.set_progress_state(hwnd, WindowsTaskbarIntegration.TBPF_NOPROGRESS)

    def _toast_notification(self, level: str, title: str, message: str) -> None:
        try:
            settings = self.context.settings.get()
        except Exception:
            settings = None
        if settings is not None and not settings.tray_notifications_enabled:
            return
        if getattr(self, "_window_fade_pending_action", None) is not None:
            # Window is fading out / hiding (close-to-tray, minimize, exit).
            # Sending a shell notification synchronously during the lose-focus
            # transition can pull Windows into a transient Focus Assist / DND
            # state, so drop toasts raised mid-transition.
            return
        icon_map = {
            "error": QSystemTrayIcon.MessageIcon.Critical,
            "warning": QSystemTrayIcon.MessageIcon.Warning,
            "success": QSystemTrayIcon.MessageIcon.Information,
            "info": QSystemTrayIcon.MessageIcon.Information,
        }
        self.tray_icon.showMessage(title, message, icon_map.get(level, QSystemTrayIcon.MessageIcon.Information), 5000)

    def _notify_component_errors_from_payload(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        if "strategy_warning" in payload:
            warning = payload.get("strategy_warning")
            if isinstance(warning, str) and warning.strip():
                if getattr(self, "_last_strategy_warning_shown", None) != warning:
                    self._last_strategy_warning_shown = warning
                    try:
                        self.context.logging.log(
                            "warning",
                            "Degraded strategy skipped",
                            message=warning,
                        )
                    except Exception:
                        pass
                    self._toast_notification(
                        "warning",
                        self._t("Стратегия пропущена на Linux", "Strategy skipped on Linux"),
                        warning,
                    )
            else:
                self._last_strategy_warning_shown = None
        raw_states = payload.get("states", [])
        items = raw_states.values() if isinstance(raw_states, dict) else raw_states
        if not isinstance(items, list) and not hasattr(items, "__iter__"):
            return
        for raw in items:
            if isinstance(raw, ComponentState):
                state = raw
            elif isinstance(raw, dict):
                try:
                    state = ComponentState(**raw)
                except Exception:
                    continue
            else:
                continue
            if state.status != "error" or not state.last_error:
                continue
            translated_error = self._translate_component_error(state.last_error)
            try:
                self.context.logging.log(
                    "warning",
                    "Component failed to start",
                    component=state.component_id,
                    error=state.last_error,
                )
            except Exception:
                pass
            self._toast_notification(
                "error",
                self._t("Component failed to start"),
                f"{self._component_display_name(state.component_id)}: {translated_error}",
            )

    def _notify_telegram_proxy_status_from_payload(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        info = payload.get("telegram_proxy")
        if not isinstance(info, dict) or not bool(info.get("missing")):
            return
        self._toast_notification(
            "warning",
            self._t("Telegram Desktop was not found"),
            self._t(
                "Telegram Desktop не найден на компьютере. Откройте раздел компонентов, скачайте Telegram Desktop и после установки нажмите «Подключить к Telegram».",
                "Telegram Desktop was not found on this PC. Open Components, download Telegram Desktop, and after installation press 'Connect to Telegram'.",
            ),
        )

    def _maybe_show_tg_proxy_connect_dialog(self) -> None:
        """Однократно при старте: tg-ws-proxy включён, а Telegram не найден.

        Окно даёт ссылку подключения для ручного копирования — детект
        не знает части клиентов (Unigram, Telegram X, Telegram Web и т.п.).
        """
        try:
            settings = self.context.settings.get()
            if bool(settings.tg_proxy_link_dialog_shown):
                return
            if self._launch_hidden:
                return
            if "tg-ws-proxy" not in {str(x) for x in (settings.enabled_component_ids or [])}:
                return
            processes = getattr(self.context, "processes", None)
            if processes is None:
                return
            if processes.is_telegram_installed():
                # Telegram виден — ссылку откроем как раньше, окно не нужно.
                return
            links = processes.tg_proxy_connect_links()
            if not links:
                return
        except Exception:
            return
        self.context.settings.update(tg_proxy_link_dialog_shown=True)
        try:
            self._show_tg_proxy_connect_dialog(links)
        except Exception:
            pass

    def _show_tg_proxy_connect_dialog(self, links: list[str]) -> None:
        from PySide6.QtWidgets import (
            QHBoxLayout,
            QLineEdit,
            QPushButton,
        )

        dlg = AppDialog(self, self.context, self._t("Подключение к Telegram", "Connect to Telegram"))
        dlg.setMinimumWidth(540)

        info = QLabel(
            self._t(
                "Telegram не распознан на этом компьютере, но tg-ws-proxy включён. "
                "Скопируйте ссылку ниже и откройте её в своём Telegram-клиенте — "
                "прокси добавится автоматически.",
                "Telegram was not detected on this PC, but tg-ws-proxy is enabled. "
                "Copy the link below and open it in your Telegram client — "
                "the proxy will be added automatically.",
            )
        )
        info.setWordWrap(True)
        dlg.body_layout.addWidget(info)

        def _copy(row_edit: QLineEdit, btn: QPushButton) -> None:
            btn.setText(self._t("Скопировано", "Copied"))
            QTimer.singleShot(1500, lambda: btn.setText(self._t("Копировать", "Copy")))

        for link in links:
            row = QHBoxLayout()
            edit = QLineEdit(link)
            edit.setReadOnly(True)
            edit.setCursorPosition(0)
            row.addWidget(edit, 1)
            btn = QPushButton(self._t("Копировать", "Copy"))
            btn.clicked.connect(lambda _c=False, e=edit, b=btn: (
                e.selectAll(),
                QApplication.clipboard().setText(e.text()),
                _copy(e, b),
            ))
            row.addWidget(btn)
            dlg.body_layout.addLayout(row)

        close_btn = QPushButton(self._t("Закрыть", "Close"))
        close_btn.clicked.connect(dlg.accept)
        dlg.body_layout.addWidget(close_btn)

        # Немодальное окно в теме приложения: не блокирует интерфейс.
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._tg_proxy_connect_dlg = dlg
        dlg.finished.connect(lambda _r, d=dlg: self._clear_tg_proxy_connect_dlg(d))
        dlg.prepare_and_center()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _clear_tg_proxy_connect_dlg(self, dlg: QDialog) -> None:
        if self._tg_proxy_connect_dlg is dlg:
            self._tg_proxy_connect_dlg = None

    def _notify_zapret_restart_from_payload(self, payload: object) -> None:
        if not isinstance(payload, dict) or not bool(payload.get("zapret_restarted")):
            return
        self._toast_notification(
            "success",
            self._t("Zapret restarted"),
            self._t(
                "Zapret пересобран и запущен заново с вашими текущими настройками.",
                "Zapret was rebuilt and started again with your current settings.",
            ),
        )

    def _component_display_name(self, component_id: str) -> str:
        return {"zapret": "Zapret", "dns-manager": "DNS Manager", "tg-ws-proxy": "TG Proxy"}.get(component_id, component_id)

    def _translate_component_error(self, error: str) -> str:
        text = str(error or "").strip()
        lowered = text.lower()
        if "windivert: error opening filter" in lowered and "parameter is incorrect" in lowered:
            return self._t(
                "WinDivert не смог открыть фильтр: один из параметров фильтра некорректен.",
                "WinDivert could not open the filter: one of the filter parameters is invalid.",
            )
        if "winws2 did not start" in lowered:
            return self._t(
                "winws2 не запустился. Запустите приложение от имени администратора и проверьте исключения антивируса для WinDivert.",
                "winws2 did not start. Run the app as Administrator and check antivirus exclusions for WinDivert.",
            )
        if "administrator rights are required" in lowered:
            return self._t(
                "Для winws2/WinDivert нужны права администратора.",
                "Administrator rights are required for winws2/WinDivert.",
            )
        if "failed to parse winws2 command" in lowered:
            return self._t(
                "Не удалось разобрать команду winws2 из выбранной конфигурации.",
                "Failed to parse the winws2 command from the selected configuration.",
            )
        if "no general script found" in lowered:
            return self._t("Zapret configuration was not found.")
        return text

    def _build_tools_menu(self) -> QMenu:
        menu = QMenu(self)
        run_tests = QAction(self._t("Find best configuration"), self)
        run_tests.triggered.connect(self._run_general_tests_popup)
        menu.addAction(run_tests)

        smart_select = QAction(
            self._t("Умный автоподбор", "Smart auto-select"), self
        )
        smart_select.triggered.connect(self._run_smart_autoselect_popup)
        menu.addAction(smart_select)

        tune_settings = QAction(self._t("Find best settings"), self)
        tune_settings.triggered.connect(self._run_settings_diagnostics_popup)
        menu.addAction(tune_settings)

        run_diag = QAction(self._t("Run diagnostics"), self)
        run_diag.triggered.connect(self._run_diagnostics_popup)
        menu.addAction(run_diag)

        check_updates = QAction(self._t("Check updates"), self)
        check_updates.triggered.connect(self._check_updates_popup)
        menu.addAction(check_updates)

        update_manager = QAction(self._t("Менеджер обновлений", "Update Manager"), self)
        update_manager.triggered.connect(self._show_update_manager)
        menu.addAction(update_manager)

        rebuild = QAction(self._t("Rebuild merged"), self)
        rebuild.triggered.connect(self._rebuild_runtime)
        menu.addAction(rebuild)

        refresh = QAction(self._t("Refresh all"), self)
        refresh.triggered.connect(self.refresh_all)
        menu.addAction(refresh)
        return menu

    def _build_sidebar(self) -> QWidget:
        side = SidebarPanel()
        side.setObjectName("Sidebar")
        side.setFixedWidth(self._SIDEBAR_WIDTH)
        col = QVBoxLayout(side)
        col.setContentsMargins(12, 12, 12, 12)
        col.setSpacing(10)

        for idx, item in enumerate(self._nav_items):
            btn = AnimatedNavButton()
            btn.setProperty("class", "nav")
            if item.key == "files":
                btn.setProperty("baseIconDx", 1.0)
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.setIcon(self._icon(item.icon_file))
            icon_size = 26
            if item.key in {"services", "mods"}:
                icon_size = 28
            btn.setIconSize(QSize(icon_size, icon_size))
            btn.setToolTip(item.tooltip)
            btn.clicked.connect(lambda _=False, index=idx: self._switch_page(index))
            self._attach_button_animations(btn)
            self._nav_buttons.append(btn)
            col.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)

        col.addStretch(1)
        github_btn = GitHubSidebarButton()
        github_btn.setIcon(self._icon("github.svg"))
        github_btn.setIconSize(QSize(22, 22))
        github_btn.set_button_theme(self.context.settings.get().theme)
        github_btn.setToolTip(self._t("Open repository"))
        github_btn.setFixedSize(44, 44)
        github_btn.setStyleSheet("QToolButton { background: transparent; border: none; }")
        github_btn.clicked.connect(lambda: webbrowser.open("https://github.com/peshk0v/Zapret-Zen/"))
        self._github_sidebar_btn = github_btn
        col.addWidget(github_btn, 0, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
        if self._nav_buttons:
            self._nav_buttons[0].setChecked(True)
        QTimer.singleShot(0, lambda: self._sync_nav_highlight(animated=False))
        return side

    # --- Collapsible sidebar -------------------------------------------------

    def _sidebar_should_be_visible(self) -> bool:
        """Сайдбар виден, пока окно достаточно широкое (без учёта hover)."""
        return self.width() >= self._SIDEBAR_AUTO_COLLAPSE_WIDTH

    def _animate_sidebar_width(self, target: int, *, animated: bool) -> None:
        host = self._sidebar_host
        if host is None:
            return
        anim = self._sidebar_width_anim
        if anim is not None:
            try:
                if anim.state() == QAbstractAnimation.State.Running:
                    anim.stop()
            except RuntimeError:
                anim = None
                self._sidebar_width_anim = None
        if not animated or host.maximumWidth() == target:
            host.setMaximumWidth(target)
            host.updateGeometry()
            return
        if anim is None:
            # Одна переиспользуемая анимация на контейнер: stop() + новые
            # start/end значения, без создания объектов на каждый клик.
            anim = QPropertyAnimation(host, b"maximumWidth", self)
            anim.setDuration(240)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._sidebar_width_anim = anim
        anim.setStartValue(host.maximumWidth())
        anim.setEndValue(target)
        anim.start()

    def _sync_sidebar_state(self, *, animated: bool = True) -> None:
        self._sidebar_stored_visible = self._sidebar_should_be_visible()
        if self._sidebar_stored_visible:
            # Сайдбар раскрыт — наведение ничего не решает.
            self._sidebar_hover_peek = False
        self._update_sidebar_target(animated=animated)

    def _update_sidebar_target(self, *, animated: bool) -> None:
        host = self._sidebar_host
        if host is None:
            return
        expanded = self._sidebar_stored_visible or self._sidebar_hover_peek
        self._sidebar_visible = expanded
        target = self._SIDEBAR_WIDTH if expanded else self._SIDEBAR_STRIP_WIDTH
        changed = host.maximumWidth() != target
        self._apply_sidebar_strip_style(not expanded)
        self._animate_sidebar_width(target, animated=animated)
        if not expanded:
            # Сайдбар уезжает в полоску — подсветка активного пункта не должна
            # выглядывать из-под кромки. Панель уезжает вместе с ней, но на
            # узкой полоске (или в анимации) прямоугольник всё равно виден,
            # поэтому гасим его по завершении выезда.
            if animated:
                QTimer.singleShot(300, self._clear_nav_highlight_if_collapsed)
            else:
                self._clear_nav_highlight_if_collapsed()
        else:
            self._sync_nav_highlight(animated=False)
        if changed:
            # Ширина контента изменилась, хотя само окно не ресайзилось:
            # сетки сервисов/модов пересобираются вручную (как в resizeEvent).
            if animated:
                QTimer.singleShot(300, self._reformat_pages_for_sidebar)
            else:
                self._reformat_pages_for_sidebar()

    def _apply_sidebar_strip_style(self, collapsed: bool) -> None:
        """Оформление полоски у края окна в свёрнутом состоянии.

        Сайдбар не уходит до конца: у левого края остаётся видимая кромка
        панели — по наведению на неё сайдбар выезжает.

        НИКАКОЙ ПЕРЕКРАСКИ И ЛИНИЙ: тема оставляет свой фон панели. Раньше
        здесь были синяя заливка и акцентная линия 2px, затем тонкая
        кромка border-right — всё это читалось как лишняя полоска на краю,
        поэтому от неё отказались совсем.
        """
        panel = self._sidebar_panel
        if panel is None:
            return
        if panel.styleSheet():
            panel.setStyleSheet("")

    def _clear_nav_highlight_if_collapsed(self) -> None:
        """Гасит подсветку активного пункта, пока сайдбар свёрнут в полоску."""
        if self._sidebar_stored_visible or self._sidebar_hover_peek:
            return
        sidebar = self._sidebar_panel
        if sidebar is not None:
            sidebar.clear_highlight()

    def _on_sidebar_hover_enter(self) -> None:
        if self._sidebar_stored_visible or self._sidebar_hover_peek:
            return
        if getattr(self, "_onboarding_active", False):
            return
        # Сайдбар свёрнут в полоску — наведение временно выдвигает его.
        self._sidebar_hover_peek = True
        self._update_sidebar_target(animated=True)

    def _on_sidebar_hover_leave(self) -> None:
        if not self._sidebar_hover_peek:
            return
        self._sidebar_hover_peek = False
        self._update_sidebar_target(animated=True)

    def _reformat_pages_for_sidebar(self) -> None:
        if not hasattr(self, "pages"):
            return
        index = self.pages.currentIndex()
        if index == 0:
            # Дашборд: ширина контента изменилась — перерисовать карточки
            # и вернуть ауру питания в центр (как в resizeEvent).
            self.refresh_dashboard()
            self._sync_power_aura_geometry()
        elif index == 1:
            self.refresh_services()
            self._fit_category_cards()
        elif index == 2:
            self._sync_settings_components_if_visible()

    def _sync_sidebar_for_width(self) -> None:
        """Вызывается из resizeEvent: авто-скрытие в узком окне."""
        small = self.width() < self._SIDEBAR_AUTO_COLLAPSE_WIDTH
        if small != self._sidebar_small:
            # Пересекли порог ширины — временный выезд по наведению
            # сбрасываем, решают настройка и авто-логика.
            self._sidebar_small = small
            self._sidebar_hover_peek = False
            if self._sidebar_host is not None:
                self._sync_sidebar_state(animated=self.isVisible())

    def _build_content(self) -> QWidget:
        pane = QFrame()
        pane.setObjectName("Content")
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        body = QFrame()
        body.setObjectName("ContentSurface")
        self._content_surface = body
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(12, 12, 12, 0)
        body_layout.setSpacing(8)
        self._content_surface_layout = body_layout

        pages_shell = QWidget()
        pages_shell.setObjectName("PagesShell")
        pages_shell.setProperty("class", "pageCanvas")
        pages_shell.setAutoFillBackground(False)
        pages_shell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        pages_shell_layout = QVBoxLayout(pages_shell)
        pages_shell_layout.setContentsMargins(0, 0, 0, 0)
        pages_shell_layout.setSpacing(0)
        self._pages_shell = pages_shell

        pages_host = QWidget()
        pages_host.setObjectName("PagesHost")
        pages_host.setProperty("class", "pageCanvas")
        pages_host_layout = QVBoxLayout(pages_host)
        pages_host_layout.setContentsMargins(0, 0, 0, 0)
        pages_host_layout.setSpacing(0)

        self.pages = QStackedWidget()
        self.pages.setObjectName("PagesStack")
        self.pages.setProperty("class", "pageCanvas")
        self.pages.setAutoFillBackground(False)
        self.pages.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.pages.addWidget(self._build_dashboard_page())
        self.pages.addWidget(self._build_services_page())
        self.pages.addWidget(self._build_settings_page())
        self._page_blur_effect = None
        pages_host_layout.addWidget(self.pages)
        pages_shell_layout.addWidget(pages_host)
        self._page_opacity_effect = QGraphicsOpacityEffect(pages_host)
        self._page_opacity_effect.setOpacity(1.0)
        pages_host.setGraphicsEffect(self._page_opacity_effect)
        overlay = PageTransitionOverlay(body)
        overlay.setObjectName("PageTransitionOverlay")
        self._page_transition_overlay = overlay
        self._page_transition_overlay_label = None
        self._page_transition_overlay_next_label = None
        self._page_transition_overlay_blur_effect = None
        self._page_transition_overlay_opacity_effect = None
        self._page_transition_overlay_next_opacity_effect = None
        self._reposition_page_transition_overlay()
        onboarding = self._build_onboarding_page()
        self._onboarding_widget = onboarding
        onboarding.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        onboarding.hide()
        body_layout.addWidget(onboarding, 1)
        body_layout.addWidget(pages_shell)
        layout.addWidget(body, 1)
        return pane

    def _build_onboarding_page(self) -> QWidget:
        page = OnboardingPageWidget()
        page.setObjectName("OnboardingPage")
        page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        back_btn = QToolButton(page)
        back_btn.setObjectName("OnboardingBackButton")
        back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        back_btn.setIcon(self._icon("arrow_left.svg"))
        back_btn.setIconSize(QSize(17, 17))
        back_btn.setFixedSize(32, 32)
        back_btn.setToolTip(self._t("Back"))
        back_btn.clicked.connect(self._cancel_quick_onboarding)
        back_btn.hide()
        self._onboarding_back_btn = back_btn
        self._sync_onboarding_back_button_style()

        wrap = QWidget()
        wrap.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._onboarding_wrap_widget = wrap
        wrap_layout = QVBoxLayout(wrap)
        wrap_layout.setContentsMargins(0, 0, 0, 0)
        wrap_layout.setSpacing(0)

        stage_host = QWidget()
        stage_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        stage_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._onboarding_stage_host = stage_host
        stage_layout = QStackedLayout(stage_host)
        stage_layout.setContentsMargins(0, 0, 0, 0)
        stage_layout.setSpacing(0)
        stage_layout.setStackingMode(QStackedLayout.StackingMode.StackAll)
        self._onboarding_stage_layout = stage_layout
        wrap_layout.addWidget(stage_host, 1)

        intro_panel = QWidget(stage_host)
        intro_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        intro_shell = QVBoxLayout(intro_panel)
        intro_shell.setContentsMargins(0, 0, 0, 0)
        intro_shell.setSpacing(0)
        intro_shell.addStretch(1)
        intro_center = QWidget(intro_panel)
        intro_layout = QVBoxLayout(intro_center)
        intro_layout.setContentsMargins(0, 0, 0, 0)
        intro_layout.setSpacing(10)
        intro_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        intro_shell.addWidget(intro_center, 0, Qt.AlignmentFlag.AlignHCenter)
        intro_shell.addStretch(1)
        self._onboarding_intro_panel = intro_panel
        stage_layout.addWidget(intro_panel)

        intro_title = QLabel(self._t("Welcome"))
        intro_title.setProperty("class", "title")
        intro_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._onboarding_intro_title_label = intro_title
        intro_icon = QLabel()
        intro_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        intro_icon.setFixedSize(160, 160)
        icon_path = self._icons_dir / "app_large.png"
        if icon_path.exists():
            pixmap = QPixmap(str(icon_path))
            if not pixmap.isNull():
                scaled = pixmap.scaled(160, 160, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                intro_icon.setPixmap(scaled)
        self._onboarding_intro_icon = intro_icon
        intro_layout.addWidget(intro_icon, 0, Qt.AlignmentFlag.AlignCenter)

        intro_layout.addWidget(intro_title, 0, Qt.AlignmentFlag.AlignCenter)

        intro_desc = QLabel(
            self._t(
                "Zapret-Zen - это ваш главный помощник в обходе сервисов. Хотите приступить к первичной настройке?",
                "Zapret-Zen is your ultimate assistant for bypassing restrictions. Ready to run the initial setup?",
            )
        )
        intro_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        intro_desc.setWordWrap(True)
        intro_desc.setMinimumWidth(440)
        intro_desc.setMaximumWidth(680)
        intro_desc.setMinimumHeight(0)
        intro_desc.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._onboarding_intro_desc_label = intro_desc
        intro_layout.addWidget(intro_desc, 0, Qt.AlignmentFlag.AlignCenter)

        actions = QWidget()
        actions_layout = QVBoxLayout(actions)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(12)

        primary = QPushButton(self._t("Run initial setup"))
        primary.setMinimumWidth(320)
        primary.setMinimumHeight(44)
        primary.clicked.connect(self._handle_onboarding_primary_action)
        self._onboarding_primary_btn = primary
        actions_layout.addWidget(primary, 0, Qt.AlignmentFlag.AlignCenter)

        secondary = QPushButton(self._t("Skip"))
        secondary.setFlat(True)
        secondary.setCursor(Qt.CursorShape.PointingHandCursor)
        secondary.setStyleSheet("background: transparent; border: none; padding: 6px 10px; color: rgba(255,255,255,0.62);")
        secondary.clicked.connect(self._handle_onboarding_secondary_action)
        self._onboarding_secondary_btn = secondary
        actions_layout.addWidget(secondary, 0, Qt.AlignmentFlag.AlignCenter)
        secondary.hide()
        self._onboarding_actions_widget = actions
        intro_layout.addWidget(actions, 0, Qt.AlignmentFlag.AlignCenter)

        services_stage_panel = QWidget(stage_host)
        services_stage_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        services_shell = QVBoxLayout(services_stage_panel)
        services_shell.setContentsMargins(0, 0, 0, 0)
        services_shell.setSpacing(0)
        services_shell.addStretch(1)
        services_center = QWidget(services_stage_panel)
        services_layout = QVBoxLayout(services_center)
        services_layout.setContentsMargins(0, 0, 0, 0)
        services_layout.setSpacing(10)
        services_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        services_shell.addWidget(services_center, 0, Qt.AlignmentFlag.AlignHCenter)
        services_shell.addStretch(1)
        services_stage_panel.hide()
        self._onboarding_services_stage_panel = services_stage_panel
        stage_layout.addWidget(services_stage_panel)

        title = QLabel(self._t("Choose services"))
        title.setProperty("class", "title")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._onboarding_title_label = title
        services_layout.addWidget(title, 0, Qt.AlignmentFlag.AlignCenter)

        desc = QLabel("")
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        desc.setWordWrap(True)
        desc.setMinimumWidth(440)
        desc.setMaximumWidth(680)
        desc.setMinimumHeight(0)
        desc.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._onboarding_desc_label = desc
        services_layout.addWidget(desc, 0, Qt.AlignmentFlag.AlignCenter)

        services_panel = self._build_onboarding_services_panel()
        self._onboarding_services_panel = services_panel
        services_layout.addWidget(services_panel, 0, Qt.AlignmentFlag.AlignCenter)

        running_stage_panel = QWidget(stage_host)
        running_stage_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        running_shell = QVBoxLayout(running_stage_panel)
        running_shell.setContentsMargins(0, 0, 0, 0)
        running_shell.setSpacing(0)
        running_shell.addStretch(1)
        running_center = QWidget(running_stage_panel)
        running_layout = QVBoxLayout(running_center)
        running_layout.setContentsMargins(0, 0, 0, 0)
        running_layout.setSpacing(8)
        running_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        running_shell.addWidget(running_center, 0, Qt.AlignmentFlag.AlignHCenter)
        running_shell.addStretch(1)
        running_stage_panel.hide()
        self._onboarding_running_stage_panel = running_stage_panel
        stage_layout.addWidget(running_stage_panel)

        running_title = QLabel(self._t("Selecting configuration"))
        running_title.setProperty("class", "title")
        running_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._onboarding_running_title_label = running_title
        running_layout.addWidget(running_title, 0, Qt.AlignmentFlag.AlignCenter)

        running_desc = QLabel("")
        running_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        running_desc.setWordWrap(True)
        running_desc.setMinimumWidth(440)
        running_desc.setMaximumWidth(680)
        running_desc.setMinimumHeight(0)
        running_desc.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._onboarding_running_desc_label = running_desc
        running_layout.addWidget(running_desc, 0, Qt.AlignmentFlag.AlignCenter)

        progress_label = QLabel("")
        progress_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        progress_label.setProperty("class", "muted")
        self._onboarding_progress_label = progress_label
        running_layout.addWidget(progress_label, 0, Qt.AlignmentFlag.AlignCenter)

        progress = RoundedProgressBar()
        progress.setRange(0, 100)
        progress.setValue(0)
        progress.setMinimumWidth(360)
        progress.setMaximumWidth(520)
        progress.setMinimumHeight(12)
        progress.setMaximumHeight(12)
        progress.setTextVisible(False)
        self._onboarding_progress_bar = progress
        running_layout.addWidget(progress, 0, Qt.AlignmentFlag.AlignCenter)

        smart_chart = SmartAutoselectChart(self, translator=self._t)
        smart_chart.setMinimumWidth(360)
        smart_chart.setMaximumWidth(520)
        smart_chart.setFixedHeight(150)
        smart_chart.set_theme(self.context.settings.get().theme)
        self._onboarding_smart_chart = smart_chart
        running_layout.addWidget(smart_chart, 0, Qt.AlignmentFlag.AlignCenter)

        progress_counter = QLabel("")
        progress_counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        progress_counter.setProperty("class", "muted")
        self._onboarding_progress_counter_label = progress_counter
        running_layout.addWidget(progress_counter, 0, Qt.AlignmentFlag.AlignCenter)

        result_stage_panel = QWidget(stage_host)
        result_stage_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        result_shell = QVBoxLayout(result_stage_panel)
        result_shell.setContentsMargins(0, 0, 0, 0)
        result_shell.setSpacing(0)
        result_shell.addStretch(1)
        result_center = QWidget(result_stage_panel)
        result_layout = QVBoxLayout(result_center)
        result_layout.setContentsMargins(0, 0, 0, 0)
        result_layout.setSpacing(10)
        result_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        result_shell.addWidget(result_center, 0, Qt.AlignmentFlag.AlignHCenter)
        result_shell.addStretch(1)
        result_stage_panel.hide()
        self._onboarding_result_stage_panel = result_stage_panel
        stage_layout.addWidget(result_stage_panel)

        result_title = QLabel(self._t("Setup complete"))
        result_title.setProperty("class", "title")
        result_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._onboarding_result_title_label = result_title
        result_layout.addWidget(result_title, 0, Qt.AlignmentFlag.AlignCenter)

        result_desc = QLabel("")
        result_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        result_desc.setWordWrap(True)
        result_desc.setMinimumWidth(440)
        result_desc.setMaximumWidth(680)
        result_desc.setMinimumHeight(0)
        result_desc.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._onboarding_result_desc_label = result_desc
        result_layout.addWidget(result_desc, 0, Qt.AlignmentFlag.AlignCenter)

        result_card = QWidget()
        result_card.setMinimumWidth(520)
        result_card.setMaximumWidth(838)
        result_inner = QVBoxLayout(result_card)
        result_inner.setContentsMargins(0, 0, 0, 0)
        result_inner.setSpacing(8)
        result_body = QLabel(self._t("A suitable configuration has been found."))
        result_body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        result_body.setWordWrap(False)
        result_body.setMinimumHeight(28)
        result_general = QLabel("")
        result_general.setAlignment(Qt.AlignmentFlag.AlignCenter)
        result_general.setWordWrap(False)
        result_general.setMinimumHeight(28)
        result_inner.addWidget(result_body)
        result_inner.addWidget(result_general)
        self._onboarding_result_card = result_card
        self._onboarding_result_label = result_body
        self._onboarding_found_label = result_general
        result_layout.addWidget(result_card, 0, Qt.AlignmentFlag.AlignCenter)

        result_actions = QWidget()
        result_actions_layout = QVBoxLayout(result_actions)
        result_actions_layout.setContentsMargins(0, 0, 0, 0)
        result_actions_layout.setSpacing(12)
        result_primary = QPushButton(self._t("Next"))
        result_primary.setMinimumWidth(320)
        result_primary.setMinimumHeight(44)
        result_primary.clicked.connect(self._handle_onboarding_primary_action)
        result_actions_layout.addWidget(result_primary, 0, Qt.AlignmentFlag.AlignCenter)
        self._onboarding_result_actions_widget = result_actions
        self._onboarding_result_primary_btn = result_primary
        result_layout.addWidget(result_actions, 0, Qt.AlignmentFlag.AlignCenter)

        root.addWidget(wrap, 1)
        service_action = OnboardingServiceProgressButton(services_stage_panel)
        service_action.setText(self._t("Continue"))
        service_action.clicked.connect(self._handle_onboarding_primary_action)
        service_action.hide()
        self._onboarding_service_action_btn = service_action
        return page

    def _card(self) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setProperty("class", "card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 6, 14, 14)
        layout.setSpacing(10)
        return card, layout

    def _build_dashboard_page(self) -> QWidget:
        page = QWidget()
        page.setProperty("class", "pageRoot")
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 0, 0, 12)
        root.setSpacing(4)

        top, top_layout = self._card()
        top_layout.setContentsMargins(14, 14, 14, 14)

        title = QLabel(self._t("Quick Access"))
        title.setObjectName("DashboardTitle")
        title.setProperty("class", "title")
        self._dashboard_title_label = title
        top_layout.addWidget(title)

        # настройка general перенесена в компоненты
        general_label = QLabel(self._t("General"))
        self.general_combo = ClickSelectComboBox()
        self.general_combo.currentIndexChanged.connect(self._on_general_selected)
        self.general_combo.hide()

        power_block = QWidget()
        power_block.setObjectName("DashboardPowerBlock")
        power_block_layout = QVBoxLayout(power_block)
        power_block_layout.setContentsMargins(0, 0, 0, 0)
        power_block_layout.setSpacing(2)

        self.power_aura = PowerAuraWidget(top)
        self.power_aura.set_power_theme(self.context.settings.get().theme)
        self.power_aura.lower()

        power_stage = QWidget(power_block)
        power_stage.setFixedSize(224, 188)
        power_stage.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        power_stage.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        power_stage.setStyleSheet("background: transparent;")
        power_stage_layout = QVBoxLayout(power_stage)
        power_stage_layout.setContentsMargins(0, 28, 0, 28)
        power_stage_layout.setSpacing(0)
        power_stage_layout.addStretch(1)
        power_button_row = QHBoxLayout()
        power_button_row.setContentsMargins(0, 0, 0, 0)
        power_button_row.setSpacing(0)
        power_button_row.addStretch(1)
        self.power_button = AnimatedPowerButton(power_stage)
        self.power_button.setProperty("class", "power")
        self.power_button.setIcon(self._icon("power.svg"))
        self.power_button.setIconSize(QSize(42, 42))
        self.power_button.setFixedSize(132, 132)
        self.power_button.setEnabled(False)
        self.power_button.clicked.connect(self._toggle_master_runtime)
        self._attach_button_animations(self.power_button)
        self.power_button.set_power_theme(self.context.settings.get().theme)
        power_button_row.addWidget(self.power_button, 0, Qt.AlignmentFlag.AlignHCenter)
        power_button_row.addStretch(1)
        power_stage_layout.addLayout(power_button_row)
        power_stage_layout.addStretch(1)

        power_block_layout.addWidget(power_stage, 0, Qt.AlignmentFlag.AlignHCenter)

        self._power_aura_host = top
        self._power_block = power_block
        self._power_stage = power_stage
        QTimer.singleShot(0, self._sync_power_aura_geometry)

        top_layout.addStretch(1)
        top_layout.addWidget(power_block, 0, Qt.AlignmentFlag.AlignHCenter)
        top_layout.addStretch(1)

        self._toggle_status_card = QFrame()
        self._toggle_status_card.setProperty("class", "modBadge")
        self._toggle_status_card.setObjectName("ToggleStatusCard")
        self._toggle_status_card.setFixedHeight(28)
        self._toggle_status_card.hide()
        status_layout = QHBoxLayout(self._toggle_status_card)
        status_layout.setContentsMargins(10, 3, 10, 3)
        self._toggle_status_dot = QLabel()
        self._toggle_status_dot.setFixedSize(6, 6)
        self._toggle_status_dot.setObjectName("ToggleStatusDot")
        self._toggle_status_label = QLabel("")
        self._toggle_status_label.setProperty("class", "muted")
        self._toggle_status_label.setObjectName("ToggleStatusLabel")
        status_layout.addWidget(self._toggle_status_dot)
        status_layout.addSpacing(4)
        status_layout.addWidget(self._toggle_status_label)

        self._profile_carousel_card = None
        self._profile_carousel_label = None

        # Статусная капсула и капсула перезапуска живут поверх карточки и не
        # участвуют в layout: иначе появление строки статуса сжимает stretch'и
        # и кнопка питания подпрыгивает вверх при каждом клике.
        badges_host = QWidget(top)
        badges_host.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        badges_host.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        badges_host.setStyleSheet("background: transparent;")
        lw = QHBoxLayout(badges_host)
        lw.setContentsMargins(0, 0, 0, 0)
        lw.setSpacing(8)
        lw.addWidget(self._toggle_status_card)
        lw.addStretch(1)
        # Host для капсулы перезапуска zapret на дашборде.
        self._dash_restart_layout = lw
        self._dashboard_badges_host = badges_host
        top.installEventFilter(self)
        badges_host.raise_()
        # Компенсирует прежний вертикальный spacing под stretch'ами, чтобы
        # кнопка питания осталась на той же высоте, что и до выноса оверлея.
        top_layout.addSpacing(10)

        root.addWidget(top)

        fav_panel = QFrame()
        fav_panel.setProperty("class", "modBadge")
        fav_panel.setObjectName("DashboardFavoritesPanel")
        fav_layout = QVBoxLayout(fav_panel)
        fav_layout.setContentsMargins(14, 10, 14, 10)
        fav_layout.setSpacing(8)
        fav_title = QLabel(self._t("Избранные сервисы", "Favorite services"))
        fav_title.setProperty("class", "muted")
        self._dashboard_favorites_title = fav_title
        fav_layout.addWidget(fav_title)
        self._dashboard_favorites_panel = fav_panel
        self._dashboard_favorites_layout = QVBoxLayout()
        self._dashboard_favorites_layout.setSpacing(6)
        fav_layout.addLayout(self._dashboard_favorites_layout)
        root.addWidget(fav_panel)
        self._refresh_dashboard_favorites()
        return page

    def _build_status_badge(self, key: str, icon_name: str, title: str) -> QWidget:
        card, layout = self._card()
        card.setMinimumHeight(96)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        head = QHBoxLayout()
        icon_label = QLabel()
        icon_label.setPixmap(self._icon(icon_name).pixmap(18, 18))
        text_label = QLabel(title)
        text_label.setProperty("class", "muted")
        head.addWidget(icon_label)
        head.addWidget(text_label)
        head.addStretch(1)
        layout.addLayout(head)

        value = QLabel("...")
        value.setProperty("class", "title")
        value.setWordWrap(False)
        layout.addWidget(value)
        self._status_badges[key] = StatusBadge(key, icon_name, title, text_label, icon_label, value)
        return card

    def _build_services_page(self) -> QWidget:
        page = QWidget()
        page.setProperty("class", "pageRoot")
        root = QVBoxLayout(page)
        root.setContentsMargins(1, 0, 1, 0)
        root.setSpacing(10)

        self._services_mode_bar = None
        self._services_stack = None

        services_content = QWidget()
        services_root = QVBoxLayout(services_content)
        services_root.setContentsMargins(0, 0, 0, 0)
        services_root.setSpacing(12)

        hero, hero_layout = self._card()
        hero_layout.setContentsMargins(16, 16, 16, 16)
        hero_layout.setSpacing(10)

        title = QLabel(self._t("Choose services"))
        title.setProperty("class", "title")
        self._services_title_label = title
        hero_layout.addWidget(title)

        subtitle = QLabel(
            self._t(
                "Выберите категории сервисов, которыми вы пользуетесь.",
                "Choose the service categories you actually use.",
            )
        )
        subtitle.setProperty("class", "muted")
        subtitle.setWordWrap(True)
        self._services_subtitle_label = subtitle
        hero_layout.addWidget(subtitle)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 2, 0, 0)
        meta_row.setSpacing(10)
        count_label = QLabel()
        count_label.setObjectName("ServicesCountChip")
        count_label.setProperty("class", "modMeta")
        self._services_count_label = count_label
        meta_row.addWidget(count_label, 0, Qt.AlignmentFlag.AlignLeft)

        hint = QLabel(
            self._t(
                "Приложение автоматически настраивает свою работу для обеспечения доступа к выбранным сервисам.",
                "The app automatically adjusts its behavior to provide access to the selected services.",
            )
        )
        hint.setProperty("class", "muted")
        hint.setWordWrap(True)
        self._services_hint_label = hint
        meta_row.addWidget(hint, 1)
        add_mod_btn = QPushButton(self._t("Добавить мод", "Add mod"))
        add_mod_btn.setProperty("class", "primary")
        add_mod_btn.setMinimumHeight(32)
        add_mod_btn.clicked.connect(self._import_mod_any)
        self._services_add_mod_btn = add_mod_btn
        meta_row.addWidget(add_mod_btn)
        hero_layout.addLayout(meta_row)
        services_root.addWidget(hero)

        scroll = QScrollArea()
        scroll.setObjectName("ServicesScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        canvas = QWidget()
        canvas.setObjectName("ServicesCanvas")
        canvas.setProperty("class", "pageCanvas")
        canvas_layout = QVBoxLayout(canvas)
        canvas_layout.setContentsMargins(0, 14, 0, 14)
        canvas_layout.setSpacing(0)
        cards_layout = QGridLayout()
        cards_layout.setContentsMargins(0, 0, 0, 0)
        cards_layout.setHorizontalSpacing(16)
        cards_layout.setVerticalSpacing(16)
        self._services_cards_layout = cards_layout
        self._category_cards = self._create_category_cards(scope="main")
        canvas_layout.addLayout(cards_layout)
        scroll.setWidget(canvas)
        self._register_scroll_fade(scroll, surface_color=_content_surface_color(self.context.settings.get().theme))
        self._register_smooth_scroll(scroll, duration=150, angle_divisor=1.0)
        self._services_scroll = scroll
        self._layout_category_cards()
        services_root.addWidget(scroll, 1)

        self._services_page_widget = page
        self._services_content_widget = services_content
        save_btn = PulsingButton(page)
        save_btn.setText(self._t("Сохранить", "Save"))
        save_btn.setObjectName("ServicesSaveButton")
        save_btn.setProperty("class", "primary")
        save_btn.setMinimumHeight(44)
        save_btn.setMinimumWidth(160)
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.clicked.connect(self._save_pending_service_selection)
        self._attach_button_animations(save_btn)
        save_btn.hide()
        self._services_save_btn = save_btn
        save_btn.raise_()

        root.addWidget(services_content, 1)
        QTimer.singleShot(0, self._fit_category_cards)
        QTimer.singleShot(0, self._position_services_save_button)
        return page

    def _position_services_save_button(self) -> None:
        button = getattr(self, "_services_save_btn", None)
        page = getattr(self, "_services_page_widget", None)
        if button is None or page is None:
            return
        button.adjustSize()
        margin_right = 22
        margin_bottom = 26
        x = max(12, page.width() - button.width() - margin_right)
        y = max(12, page.height() - button.height() - margin_bottom)
        button.move(x, y)
        button.raise_()

    def _on_services_mode_tab_changed(self, index: int) -> None:
        stack = getattr(self, "_services_stack", None)
        if stack is not None:
            stack.setCurrentIndex(int(index))
        if int(index) == 1:
            cached = self._page_payload_cache.get("mods")
            if cached is not None:
                self.refresh_mods(cached)
            else:
                self._request_page_refresh("mods")
            self._sync_mod_card_layout()
        else:
            self.refresh_services()
            QTimer.singleShot(0, self._fit_category_cards)

    def _build_onboarding_services_panel(self) -> QWidget:
        panel = QWidget()
        panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        panel.hide()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        count = QLabel("")
        count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        count.setProperty("class", "muted")
        count.hide()
        self._onboarding_services_count_label = count
        layout.addWidget(count)

        scroll = QScrollArea()
        scroll.setObjectName("OnboardingServicesScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setStyleSheet(
            "QScrollArea#OnboardingServicesScroll, "
            "QScrollArea#OnboardingServicesScroll > QWidget#qt_scrollarea_viewport, "
            "QWidget#OnboardingServicesCanvas { background: transparent; border: none; }"
        )
        canvas = QWidget()
        canvas.setObjectName("OnboardingServicesCanvas")
        canvas.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        canvas_layout = QVBoxLayout(canvas)
        canvas_layout.setContentsMargins(0, 0, 8, 0)
        canvas_layout.setSpacing(0)
        cards_layout = QGridLayout()
        cards_layout.setContentsMargins(0, 0, 0, 0)
        cards_layout.setHorizontalSpacing(16)
        cards_layout.setVerticalSpacing(16)
        self._onboarding_services_scroll = scroll
        self._onboarding_services_canvas = canvas
        self._onboarding_cards_layout = cards_layout
        self._onboarding_category_cards = self._create_category_cards(scope="onboarding")
        for card in self._onboarding_category_cards:
            card.setMinimumWidth(250)
            card.setFixedHeight(240)
        self._onboarding_cards_columns = 0
        self._layout_onboarding_category_cards(3 * 250 + 2 * 16)
        canvas_layout.addLayout(cards_layout)
        canvas_layout.addStretch(1)
        scroll.setWidget(canvas)
        layout.addWidget(scroll, 1)
        return panel

    def _layout_onboarding_category_cards(self, available_width: int) -> None:
        layout = getattr(self, "_onboarding_cards_layout", None)
        cards = list(getattr(self, "_onboarding_category_cards", []) or [])
        if not isinstance(layout, QGridLayout) or not cards:
            return
        if available_width >= 3 * 250 + 2 * 16:
            columns = 3
        elif available_width >= 2 * 250 + 16:
            columns = 2
        else:
            columns = 1
        columns = max(1, min(columns, len(cards)))
        if (
            getattr(self, "_onboarding_cards_columns", None) == columns
            and layout.count() == len(cards)
        ):
            return
        while layout.count():
            layout.takeAt(0)
        for row in range(16):
            layout.setRowStretch(row, 0)
        for col in range(4):
            layout.setColumnStretch(col, 0)
        for index, card in enumerate(cards):
            layout.addWidget(card, index // columns, index % columns)
        for col in range(columns):
            layout.setColumnStretch(col, 1)
        self._onboarding_cards_columns = columns

    @staticmethod
    def _obj_field(obj: object, name: str, default: object = "") -> object:
        if isinstance(obj, dict):
            return obj.get(name, default)
        return getattr(obj, name, default)

    def _qt_object_alive(self, obj: object) -> bool:
        if obj is None:
            return False
        try:
            import shiboken6
            return bool(shiboken6.isValid(obj))
        except Exception:
            try:
                obj.objectName()
                return True
            except Exception:
                return False

    def _read_mod_metadata_category(self, mod_path: str) -> str:
        if not mod_path:
            return ""
        meta_path = Path(mod_path) / "mod.json"
        if not meta_path.is_file():
            return ""
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        except Exception:
            return ""
        if isinstance(meta, dict):
            return str(meta.get("category", "") or "").strip()
        return ""

    def _create_category_cards(self, *, scope: str) -> list[ServiceCategoryCard]:
        cards: list[ServiceCategoryCard] = []
        settings = self.context.settings.get()
        theme = settings.theme
        accent = settings.accent_color
        selected = set(self._selected_service_ids())
        preset_map = {preset.id: preset for preset in self._all_service_presets()}
        for cat in self._all_service_categories():
            card = ServiceCategoryCard(cat)
            card.set_visual_scope(scope)
            card.set_headers_font(self._headers_font_family)
            is_selected = any(sid in selected for sid in cat.member_ids)
            card.set_texts(cat.title_en, self._t(cat.description_ru, cat.description_en))
            card.set_icon_pixmap(self._category_card_icon_pixmap(cat, 28, selected=is_selected, onboarding=scope == "onboarding"))
            card.set_check_pixmap(self._service_check_pixmap(10))
            card.set_theme(theme)
            card.set_accent_color(accent)
            card.set_selected(is_selected)
            card.toggled.connect(self._on_category_card_toggled)
            cat_presets = [preset_map[sid] for sid in cat.member_ids if sid in preset_map]
            pixmaps: dict[str, QPixmap] = {}
            for preset in cat_presets:
                pixmaps[preset.id] = self._service_icon_pixmap(preset, 24, selected=preset.id in selected)
            card.set_service_toggles(cat_presets, pixmaps, selected)
            card.service_toggled.connect(self._on_service_card_toggled)
            card.service_details_requested.connect(self._show_service_details)
            card.expand_changed.connect(lambda expanded, c=card: self._on_category_expand_changed(c, expanded))
            cards.append(card)
        return cards

    def _category_grid_columns(self, width: int) -> int:
        width = max(0, int(width))
        if width >= 900:
            return 3
        if width >= 600:
            return 2
        return 1

    def _layout_category_cards(self) -> None:
        layout = getattr(self, "_services_cards_layout", None)
        if not isinstance(layout, QGridLayout):
            return
        cards = list(getattr(self, "_category_cards", None) or [])
        if not cards:
            if layout.count():
                while layout.count():
                    layout.takeAt(0)
            self._category_layout_signature = None
            return
        scroll = getattr(self, "_services_scroll", None)
        viewport = scroll.viewport() if scroll is not None else None
        width = viewport.width() if viewport is not None else self.width()
        columns = self._category_grid_columns(max(1, width))
        columns = max(1, min(columns, len(cards)))
        signature = (tuple(id(card) for card in cards), columns)
        if self._category_layout_signature == signature:
            return
        while layout.count():
            layout.takeAt(0)
        self._category_columns = columns
        for row in range(16):
            layout.setRowStretch(row, 0)
        for col in range(4):
            layout.setColumnStretch(col, 1 if col < columns else 0)
        for index, card in enumerate(cards):
            if card.minimumWidth() != 280:
                card.setMinimumWidth(280)
            layout.addWidget(card, index // columns, index % columns)
        layout.setRowStretch((len(cards) + columns - 1) // columns, 1)
        self._category_layout_signature = signature

    def _apply_category_card_heights(self) -> None:
        collapsed = int(getattr(self, "_category_collapsed_height", 200) or 200)
        expanded = int(getattr(self, "_category_expanded_height", 460) or 460)
        for card in getattr(self, "_category_cards", None) or []:
            try:
                is_expanded = bool(getattr(card, "_expanded", False))
                target = expanded if is_expanded else collapsed
                if card.minimumHeight() == target and card.maximumHeight() == target:
                    continue
                card.setFixedHeight(target)
            except Exception:
                continue

    def _on_category_expand_changed(self, card: ServiceCategoryCard, expanded: bool) -> None:
        if card in (getattr(self, "_category_cards", None) or []):
            self._apply_category_card_heights()

    def _fit_category_cards(self) -> None:
        scroll = getattr(self, "_services_scroll", None)
        if scroll is None:
            return
        viewport = scroll.viewport()
        if viewport is None:
            return
        self._layout_category_cards()
        cards = list(getattr(self, "_category_cards", None) or [])
        if not cards:
            return
        avail = viewport.height() - 28  # canvas margins
        self._category_collapsed_height = 200
        if avail >= 100:
            self._category_expanded_height = max(360, min(520, int(avail * 0.9)))
        else:
            self._category_expanded_height = 420
        self._apply_category_card_heights()

    def _service_card_texts(self, preset: ServicePreset, *, scope: str = "onboarding") -> tuple[str, str]:
        description_ru = preset.description_ru
        description_en = preset.description_en
        if scope == "main":
            description_ru = preset.short_description_ru or description_ru
            description_en = preset.short_description_en or description_en
        return self._t(preset.title_ru, preset.title_en), self._t(description_ru, description_en)

    def _service_title_by_id(self, service_id: str) -> str:
        preset = next((item for item in self._all_service_presets() if item.id == service_id), None)
        if preset is None:
            return service_id
        return self._t(preset.title_ru, preset.title_en)

    def _all_service_presets(self) -> list[ServicePreset]:
        presets = list(SERVICE_PRESETS)
        known = {preset.id for preset in presets}
        for preset in (getattr(self, "_catalog_presets", None) or {}).values():
            if preset.id not in known:
                presets.append(preset)
                known.add(preset.id)
        return presets

    def _all_service_categories(self) -> list[ServiceCategory]:
        catalog_groups: dict[str, list[str]] = {}
        for service in getattr(self, "_catalog_services", None) or []:
            if not isinstance(service, dict):
                continue
            sid = str(service.get("id") or "").strip()
            group = str(service.get("group") or "general").strip() or "general"
            if sid:
                catalog_groups.setdefault(group, []).append(sid)
        result: list[ServiceCategory] = []
        used: set[str] = set()
        for base in SERVICE_CATEGORIES:
            members = list(base.member_ids)
            for sid in catalog_groups.get(base.id, []):
                if sid not in members:
                    members.append(sid)
            result.append(
                ServiceCategory(
                    base.id, base.title_ru, base.title_en,
                    base.description_ru, base.description_en, base.icon_file,
                    tuple(members),
                )
            )
            used.add(base.id)
        labels = {
            "platform": ("Платформы", "Platforms"),
            "general": ("Другое", "Other"),
            "clouds": ("Clouds", "Clouds"),
            "mods": ("Моды", "Mods"),
        }
        order = [g for g in ("platform", "general", "clouds") if g in catalog_groups]
        order += [g for g in catalog_groups if g not in used and g not in order]
        for group in order:
            if group in used:
                continue
            members = tuple(dict.fromkeys(catalog_groups.get(group, [])))
            if not members:
                continue
            title_ru, title_en = labels.get(group, (group, group))
            result.append(
                ServiceCategory(
                    group, title_ru, title_en,
                    title_ru, title_en, "services.svg", members,
                )
            )
        return result

    def _mod_service_id(self, mod_id: str) -> str:
        return f"mod:{str(mod_id or '').strip()}"

    @staticmethod
    def _mod_id_from_service(service_id: str) -> str:
        text = str(service_id or "").strip()
        return text[4:] if text.startswith("mod:") else ""

    def _mod_installed_entry(self, mod_id: str) -> object | None:
        mod_id = str(mod_id or "").strip()
        if not mod_id:
            return None
        for key, entry in (getattr(self, "_mods_installed_cache", None) or {}).items():
            entry_id = str(self._obj_field(entry, "id", "") or key)
            if entry_id == mod_id or str(key) == mod_id:
                return entry
        return None

    def _mod_index_entry(self, mod_id: str) -> dict:
        mod_id = str(mod_id or "").strip()
        for item in getattr(self, "_mods_index_cache", None) or []:
            if isinstance(item, dict) and str(item.get("id") or "") == mod_id:
                return item
            if not isinstance(item, dict):
                if str(getattr(item, "id", "") or "") == mod_id:
                    return {
                        "id": mod_id,
                        "name": str(getattr(item, "name", "") or mod_id),
                        "category": str(getattr(item, "category", "") or ""),
                        "description": str(getattr(item, "description", "") or ""),
                        "author": str(getattr(item, "author", "") or ""),
                        "version": str(getattr(item, "version", "") or ""),
                    }
        return {}

    def _mod_metadata(self, mod_id: str) -> dict:
        metadata = dict(self._mod_index_entry(mod_id))
        entry = self._mod_installed_entry(mod_id)
        if entry is not None:
            metadata.setdefault("id", mod_id)
            metadata.setdefault("name", str(self._obj_field(entry, "name", "") or mod_id))
            metadata.setdefault("description", str(self._obj_field(entry, "description", "") or ""))
            metadata.setdefault("author", str(self._obj_field(entry, "author", "") or ""))
            metadata.setdefault("version", str(self._obj_field(entry, "version", "") or ""))
            path_text = str(self._obj_field(entry, "path", "") or "")
            if path_text:
                meta_path = Path(path_text) / "mod.json"
                if meta_path.is_file():
                    try:
                        raw = json.loads(meta_path.read_text(encoding="utf-8-sig"))
                    except Exception:
                        raw = {}
                    if isinstance(raw, dict):
                        for key in ("name", "description", "author", "version", "category"):
                            value = raw.get(key)
                            if value not in (None, ""):
                                metadata[key] = value
        return metadata

    def _mod_category_group(self, mod_id: str) -> str:
        metadata = self._mod_metadata(mod_id)
        category = str(metadata.get("category") or "").strip().lower()
        if category in {item.id for item in SERVICE_CATEGORIES}:
            return category
        return "workplace"

    def _read_mod_service_domains(self, mod_id: str) -> list[str]:
        entry = self._mod_installed_entry(mod_id)
        if entry is None:
            return []
        path_text = str(self._obj_field(entry, "path", "") or "")
        if not path_text:
            return []
        root = Path(path_text)
        domains: list[str] = []
        seen: set[str] = set()
        host_pattern = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
        def add_host(raw: str) -> None:
            host = str(raw or "").strip().lower()
            host = host[2:] if host.startswith("*.") else host
            host = host.rstrip(".")
            if not host or "/" in host or ":" in host:
                return
            if host_pattern.match(host) and host not in seen:
                seen.add(host)
                domains.append(host)
        meta_path = root / "mod.json"
        if meta_path.is_file():
            try:
                raw = json.loads(meta_path.read_text(encoding="utf-8-sig"))
            except Exception:
                raw = {}
            if isinstance(raw, dict) and isinstance(raw.get("domains"), list):
                for item in raw["domains"]:
                    if isinstance(item, str):
                        add_host(item)
        lists_dir = root / "lists"
        if lists_dir.is_dir():
            files = sorted(lists_dir.rglob("*.txt"))
            for file_path in files:
                if len(domains) >= 5000:
                    break
                try:
                    lines = file_path.read_text(encoding="utf-8", errors="ignore").splitlines()
                except Exception:
                    continue
                for raw_line in lines:
                    line = raw_line.strip()
                    if not line or line.startswith(("#", "--", "//")):
                        continue
                    token = line.split()[0]
                    add_host(token)
                    if len(domains) >= 5000:
                        break
        return domains

    def _augment_services_with_mods(self, services: list[object]) -> list[dict]:
        normalized: list[dict] = [
            dict(item) for item in services if isinstance(item, dict) and str(item.get("id") or "").strip()
        ]
        by_id = {str(item.get("id") or ""): item for item in normalized}
        installed: dict[str, object] = {}
        for key, entry in (getattr(self, "_mods_installed_cache", None) or {}).items():
            mod_id = str(self._obj_field(entry, "id", "") or key).strip()
            if mod_id:
                installed[mod_id] = entry
        index: dict[str, dict] = {}
        for item in getattr(self, "_mods_index_cache", None) or []:
            if isinstance(item, dict):
                mod_id = str(item.get("id") or "").strip()
                if mod_id:
                    index[mod_id] = item
            else:
                mod_id = str(getattr(item, "id", "") or "").strip()
                if mod_id:
                    index[mod_id] = {
                        "id": mod_id,
                        "name": str(getattr(item, "name", "") or mod_id),
                        "category": str(getattr(item, "category", "") or ""),
                        "description": str(getattr(item, "description", "") or ""),
                    }
        # Include mod services returned by the API even if cache is stale.
        for sid in list(by_id):
            mod_id = self._mod_id_from_service(sid)
            if mod_id and mod_id not in index and mod_id not in installed:
                index[mod_id] = {"id": mod_id}
        existing_mod_ids = {
            self._mod_id_from_service(sid) for sid in by_id if self._mod_id_from_service(sid)
        }
        all_mod_ids = sorted(set(installed) | existing_mod_ids)
        for mod_id in all_mod_ids:
            sid = self._mod_service_id(mod_id)
            metadata = self._mod_metadata(mod_id)
            lower_text = " ".join(str(metadata.get(k, "") or "") for k in ("id", "name", "category")).lower()
            if "shizapret" in lower_text:
                continue
            name = str(metadata.get("name") or mod_id).strip() or mod_id
            group = self._mod_category_group(mod_id)
            description = str(metadata.get("description") or "").strip()
            is_installed = mod_id in installed
            entry = installed.get(mod_id)
            enabled = bool(self._obj_field(entry, "enabled", True)) if entry is not None else False
            existing = by_id.get(sid)
            parts = []
            if existing is not None and isinstance(existing.get("parts"), list):
                for part in existing["parts"]:
                    if isinstance(part, dict):
                        parts.append(dict(part))
            domains: list[str] = []
            for part in parts:
                for domain in part.get("domains") or []:
                    domain_text = str(domain or "").strip()
                    if domain_text and domain_text not in domains:
                        domains.append(domain_text)
            if is_installed and not domains:
                domains = self._read_mod_service_domains(mod_id)
            if not parts:
                parts = [{
                    "id": "mod",
                    "name": name,
                    "kind": "mixed",
                    "domains": domains,
                    "ips": [],
                    "test_targets": [
                        {"name": domain, "url": f"https://{domain}"}
                        for domain in domains[:12]
                    ],
                }]
            service = {
                "id": sid,
                "name": name,
                "group": group,
                "icon": str((existing or {}).get("icon") or "mods.svg"),
                "always_apply": False,
                "selected": bool((existing or {}).get("selected", False)),
                "parts": parts,
                "description": description or (existing or {}).get("description", ""),
                "_mod_installed": is_installed,
                "_mod_enabled": enabled,
                "_mod_id": mod_id,
            }
            by_id[sid] = service
        return list(by_id.values())

    def _set_service_catalog(self, services: list[object]) -> None:
        normalized = [item for item in services if isinstance(item, dict)]
        base_ids = {preset.id for preset in SERVICE_PRESETS}
        presets: dict[str, ServicePreset] = {}
        icons_dir = getattr(self, "_service_icons_dir", None)
        for service in normalized:
            sid = str(service.get("id") or "").strip()
            if not sid or sid in base_ids:
                continue
            name = str(service.get("name") or sid).strip() or sid
            icon = str(service.get("icon") or "").strip() or "document.svg"
            if icons_dir is not None and not (icons_dir / icon).exists():
                icon = "mods.svg" if str(sid).startswith("mod:") and (icons_dir / "mods.svg").exists() else "document.svg"
                if icons_dir is not None and not (icons_dir / icon).exists():
                    icon = ""
            desc_ru = str(service.get("description") or "").strip() or self._t("Маршрутизация сервиса", "Service routing")
            presets[sid] = ServicePreset(
                sid, name, name, desc_ru, desc_ru, icon, "#7380ff",
                desc_ru, desc_ru,
            )
        if (
            getattr(self, "_category_cards", None)
            and normalized == getattr(self, "_catalog_services", None)
            and presets == getattr(self, "_catalog_presets", None)
        ):
            return
        self._catalog_services = normalized
        self._catalog_presets = presets
        self._service_catalog_revision += 1
        self._services_refresh_signature = None
        rebuild = getattr(self, "_rebuild_main_service_cards", None)
        if callable(rebuild):
            rebuild()
        refresh_favorites = getattr(self, "_refresh_dashboard_favorites", None)
        if callable(refresh_favorites):
            refresh_favorites()

    def _sync_mod_services_from_mods(self) -> None:
        base = getattr(self, "_api_catalog_services", None)
        if not isinstance(base, list) or not base:
            base = [
                item for item in (getattr(self, "_catalog_services", None) or [])
                if isinstance(item, dict) and not str(item.get("id") or "").startswith("mod:")
            ]
        if not hasattr(self, "_catalog_services"):
            self._catalog_services = []
        self._set_service_catalog(self._augment_services_with_mods(base))

    def _rebuild_service_catalog(self, services: list[object]) -> None:
        normalized = [dict(item) for item in services if isinstance(item, dict)]
        self._api_catalog_services = normalized
        self._set_service_catalog(self._augment_services_with_mods(normalized))

    def _rebuild_main_service_cards(self) -> None:
        layout = getattr(self, "_services_cards_layout", None)
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._category_layout_signature = None
        self._services_refresh_signature = None
        self._category_cards = self._create_category_cards(scope="main")
        self._layout_category_cards()
        self.refresh_services()
        QTimer.singleShot(0, self._fit_category_cards)

    def _service_mode_for(self, service_id: str) -> str:
        config = getattr(self, "_routing_api_config", None)
        if isinstance(config, dict):
            modes = config.get("service_modes")
            if isinstance(modes, dict) and isinstance(modes.get(service_id), dict):
                return str(modes[service_id].get("mode") or "auto")
            rules = config.get("rules") if isinstance(config.get("rules"), list) else []
            for rule in rules:
                if isinstance(rule, dict) and str(rule.get("service_id") or "") == service_id:
                    return "own"
        if str(service_id or "").startswith("mod:"):
            return "own"
        return "auto"

    def _service_domains(self, service_id: str) -> list[str]:
        for service in getattr(self, "_catalog_services", None) or []:
            if not isinstance(service, dict) or str(service.get("id") or "") != service_id:
                continue
            domains: list[str] = []
            for part in service.get("parts") or []:
                if not isinstance(part, dict):
                    continue
                for domain in part.get("domains") or []:
                    text = str(domain).strip()
                    if text and text not in domains:
                        domains.append(text)
            return domains
        mod_id = str(service_id or "").strip()
        mod_id = mod_id[4:] if mod_id.startswith("mod:") else ""
        reader = getattr(self, "_read_mod_service_domains", None)
        if mod_id and callable(reader):
            return reader(mod_id)
        return []

    def _service_test_targets(self, service_id: str) -> list[dict[str, str]]:
        targets: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for service in getattr(self, "_catalog_services", None) or []:
            if not isinstance(service, dict) or str(service.get("id") or "") != service_id:
                continue
            for part in service.get("parts") or []:
                if not isinstance(part, dict):
                    continue
                for target in part.get("test_targets") or []:
                    if not isinstance(target, dict):
                        continue
                    name = str(target.get("name") or "").strip()
                    url = str(target.get("url") or "").strip()
                    if not url:
                        continue
                    key = (name, url)
                    if key in seen:
                        continue
                    seen.add(key)
                    targets.append({"name": name or url, "url": url})
        if not targets:
            for domain in self._service_domains(service_id)[:12]:
                if domain and ("https://" + domain, domain) not in seen:
                    targets.append({"name": domain, "url": f"https://{domain}"})
        return targets

    def _service_effective_strategy(self, service_id: str, fallback: str = "") -> str:
        if self._service_mode_for(service_id) == "own":
            config = getattr(self, "_routing_api_config", None)
            if isinstance(config, dict):
                for rule in config.get("rules") or []:
                    if not isinstance(rule, dict) or str(rule.get("service_id") or "") != service_id:
                        continue
                    strategy = rule.get("strategy") if isinstance(rule.get("strategy"), dict) else {}
                    if str(strategy.get("kind") or "") == "zapret":
                        strategy_id = str(strategy.get("strategy_id") or "").strip()
                        if strategy_id:
                            return strategy_id
        try:
            selected = str(self.context.settings.get().selected_zapret_general or "").strip()
        except Exception:
            selected = ""
        if selected:
            return selected
        if fallback:
            return fallback
        getter = getattr(self, "_routing_default_strategy", None)
        return str(getter() if callable(getter) else "")

    def _service_check_params(self, service_id: str) -> dict:
        params: dict = {}
        strategy = self._service_effective_strategy(service_id)
        if strategy:
            params["strategy_id"] = strategy
        targets = self._service_test_targets(service_id)
        if targets:
            params["targets"] = targets
        return params

    def _set_service_favorite(self, service_id: str, favorite: bool) -> None:
        settings = self.context.settings.get()
        current = [str(item) for item in (getattr(settings, "favorite_service_ids", None) or []) if str(item)]
        updated = [item for item in current if item != service_id]
        if favorite:
            updated.append(service_id)
        self.context.settings.update(favorite_service_ids=updated)
        self._refresh_dashboard_favorites()

    def _service_availability(self, service_id: str) -> dict | None:
        return (getattr(self, "_service_availability_cache", None) or {}).get(str(service_id))

    def _set_service_availability(self, service_id: str, result: dict) -> None:
        cache = getattr(self, "_service_availability_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._service_availability_cache = cache
        cache[str(service_id)] = dict(result)
        refresh = getattr(self, "_refresh_dashboard_favorites", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass

    def _service_availability_text(self, service_id: str) -> str:
        record = self._service_availability(service_id)
        if isinstance(record, dict) and record:
            passed = int(record.get("passed_targets", 0) or 0)
            total = int(record.get("total_targets", 0) or 0)
            if total:
                if passed >= total:
                    return self._t(f"доступно {passed}/{total}", f"available {passed}/{total}")
                return self._t(f"недоступно {passed}/{total}", f"unavailable {passed}/{total}")
        state = getattr(self, "_routing_api_state", None)
        if isinstance(state, dict):
            timestamp = self._format_check_timestamp(state.get("last_check_at_unix_ms"))
            if bool(state.get("degraded")):
                return self._t("деградация", "degraded")
            if timestamp:
                return self._t(f"проверено {timestamp}", f"checked {timestamp}")
        return self._t("не проверялось", "not checked")

    def _refresh_dashboard_favorites(self) -> None:
        layout = getattr(self, "_dashboard_favorites_layout", None)
        panel = getattr(self, "_dashboard_favorites_panel", None)
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        presets = {preset.id: preset for preset in self._all_service_presets()}
        try:
            favorite_ids = list(self.context.settings.get().favorite_service_ids or [])
        except Exception:
            favorite_ids = []
        favorite_ids = [sid for sid in favorite_ids if sid in presets]
        if not favorite_ids:
            if panel is not None:
                panel.setVisible(False)
            return
        if panel is not None:
            panel.setVisible(True)
        row_host = QWidget()
        row = QHBoxLayout(row_host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        selected = set(self._selected_service_ids())
        for sid in favorite_ids:
            preset = presets[sid]
            name = self._t(preset.title_ru, preset.title_en)
            mode = self._service_mode_for(sid)
            state = self._t("выбран", "selected") if sid in selected else self._t("не выбран", "not selected")
            availability = self._service_availability_text(sid)
            btn = QPushButton(f"{name} · {state} · {mode} · {availability}")
            btn.setToolTip(self._t(
                f"Доступность: {availability}",
                f"Availability: {availability}",
            ))
            btn.setObjectName(f"FavoriteService_{sid}")
            btn.setProperty("class", "action")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setMinimumHeight(30)
            btn.clicked.connect(lambda _=False, service_id=sid: self._show_service_details(service_id))
            row.addWidget(btn)
        row.addStretch(1)
        layout.addWidget(row_host)

    def _show_service_details(self, service_id: str) -> None:
        service_id = str(service_id or "").strip()
        if not service_id:
            return
        preset = next((item for item in self._all_service_presets() if item.id == service_id), None)
        title = self._t(preset.title_ru, preset.title_en) if preset is not None else service_id
        dialog = AppDialog(self, self.context, title)
        body = dialog.body_layout
        description = self._t(preset.description_ru, preset.description_en) if preset is not None else ""
        if description:
            desc_label = QLabel(description)
            desc_label.setProperty("class", "muted")
            desc_label.setWordWrap(True)
            body.addWidget(desc_label)
        domains = self._service_domains(service_id)
        domains_label = QLabel(
            self._t("Домены:", "Domains:") + " "
            + (", ".join(domains[:24]) + (" …" if len(domains) > 24 else "") if domains else self._t("из каталога", "from catalog"))
        )
        domains_label.setProperty("class", "muted")
        domains_label.setWordWrap(True)
        body.addWidget(domains_label)
        availability_label = QLabel(
            self._t("Доступность: ", "Availability: ") + self._service_availability_text(service_id)
        )
        availability_label.setProperty("class", "muted")
        availability_label.setWordWrap(True)
        body.addWidget(availability_label)

        mod_id = self._mod_id_from_service(service_id)
        mod_entry = self._mod_installed_entry(mod_id) if mod_id else None
        if mod_id:
            is_installed_mod = mod_entry is not None
            is_enabled_mod = bool(self._obj_field(mod_entry, "enabled", False)) if mod_entry is not None else False
            mod_info = QLabel(
                self._t(
                    f"Мод сообщества · {'включён' if is_enabled_mod else ('выключен' if is_installed_mod else 'не установлен')}",
                    f"Community mod · {'enabled' if is_enabled_mod else ('disabled' if is_installed_mod else 'not installed')}",
                )
            )
            mod_info.setProperty("class", "muted")
            mod_info.setWordWrap(True)
            body.addWidget(mod_info)
            mod_actions = QHBoxLayout()
            mod_actions.setSpacing(8)
            if is_installed_mod:
                edit_mod_btn = QPushButton(self._t("Редактировать", "Edit"))
                edit_mod_btn.clicked.connect(lambda _=False, mid=mod_id: (dialog.accept(), self._open_mod_editor(mid)))
                mod_actions.addWidget(edit_mod_btn)
                toggle_mod_btn = QPushButton(
                    self._t("Выключить", "Disable") if is_enabled_mod else self._t("Включить", "Enable")
                )
                toggle_mod_btn.clicked.connect(lambda _=False, mid=mod_id: (dialog.accept(), self._toggle_mod_by_id(mid)))
                mod_actions.addWidget(toggle_mod_btn)
                export_mod_btn = QPushButton(self._t("Экспорт", "Export"))
                export_mod_btn.clicked.connect(lambda _=False, mid=mod_id: (dialog.accept(), self._request_mod_export(mid)))
                mod_actions.addWidget(export_mod_btn)
                remove_mod_btn = QPushButton(self._t("Удалить", "Delete"))
                remove_mod_btn.setProperty("class", "danger")
                remove_mod_btn.clicked.connect(lambda _=False, mid=mod_id: (dialog.accept(), self._remove_mod_with_confirmation(mid)))
                mod_actions.addWidget(remove_mod_btn)
                mod_actions.addStretch(1)
                body.addLayout(mod_actions)
            else:
                install_mod_btn = QPushButton(self._t("Установить мод", "Install mod"))
                install_mod_btn.setProperty("class", "primary")
                install_mod_btn.clicked.connect(
                    lambda _=False, mid=mod_id: (dialog.accept(), self._install_mod_from_catalog(mid))
                )
                mod_actions.addWidget(install_mod_btn)
                close_mod_btn = QPushButton(self._t("Закрыть", "Close"))
                close_mod_btn.clicked.connect(dialog.accept)
                mod_actions.addWidget(close_mod_btn)
                mod_actions.addStretch(1)
                body.addLayout(mod_actions)
                dialog.exec()
                return

        favorite_check = QCheckBox(self._t("В избранном", "Favorite"))
        try:
            favorite_check.setChecked(service_id in (self.context.settings.get().favorite_service_ids or []))
        except Exception:
            favorite_check.setChecked(False)
        favorite_check.toggled.connect(lambda checked: self._set_service_favorite(service_id, bool(checked)))
        body.addWidget(favorite_check)

        mode_row = QHBoxLayout()
        mode_group = QButtonGroup(dialog)
        mode_buttons: dict[str, QPushButton] = {}
        current_mode = self._service_mode_for(service_id)
        if mod_id and current_mode == "auto":
            current_mode = "own"
        for label, value in (
            (self._t("Авто", "Auto"), "auto"),
            (self._t("Общий маршрут", "General Route"), "general"),
            (self._t("Свой маршрут", "Own Route"), "own"),
        ):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(value == current_mode)
            mode_group.addButton(btn)
            mode_buttons[value] = btn
            mode_row.addWidget(btn)
        body.addLayout(mode_row)

        strategy_combo = QComboBox()
        options = list(getattr(self, "_routing_strategy_options", None) or [])
        if not options:
            options = list(getattr(self, "_general_options_cache", None) or [])
        for option in options:
            if isinstance(option, dict):
                sid = str(option.get("id") or "")
                if sid:
                    strategy_combo.addItem(str(option.get("name") or sid), sid)
        current_rule = None
        config = getattr(self, "_routing_api_config", None)
        if isinstance(config, dict):
            for rule in config.get("rules") or []:
                if isinstance(rule, dict) and str(rule.get("service_id") or "") == service_id:
                    current_rule = rule
                    break
        if current_rule is not None:
            strategy = current_rule.get("strategy") if isinstance(current_rule.get("strategy"), dict) else {}
            chosen = str(strategy.get("strategy_id") or "")
            if chosen:
                index = strategy_combo.findData(chosen)
                if index >= 0:
                    strategy_combo.setCurrentIndex(index)
        strategy_label = QLabel(self._t("Стратегия для своего маршрута:", "Strategy for Own Route:"))
        strategy_label.setProperty("class", "muted")
        body.addWidget(strategy_label)
        body.addWidget(strategy_combo)

        status_label = QLabel("")
        status_label.setProperty("class", "muted")
        status_label.setWordWrap(True)
        body.addWidget(status_label)

        actions = QHBoxLayout()
        check_btn = QPushButton(self._t("Проверить доступность", "Check availability"))

        def _start_check() -> None:
            params = self._service_check_params(service_id)

            def _progress(progress) -> None:
                if not isinstance(progress, dict):
                    return
                current = int(progress.get("current", 0) or 0)
                total = int(progress.get("total", 0) or 0)
                target = str(progress.get("target") or progress.get("name") or "")
                status_label.setText(
                    self._t(
                        f"Проверка {current}/{total}: {target}",
                        f"Checking {current}/{total}: {target}",
                    )
                )

            def _done(result) -> None:
                if not isinstance(result, dict):
                    status_label.setText(self._t("Проверка завершена", "Check finished"))
                    return
                passed = int(result.get("passed_targets", 0) or 0)
                total = int(result.get("total_targets", 0) or 0)
                failed = list(result.get("failed_targets") or []) + list(result.get("blocked_targets") or [])
                text = self._t(
                    f"Проверка завершена: доступно {passed} из {total}",
                    f"Check finished: {passed} of {total} available",
                )
                if failed:
                    text += " · " + self._t("Недоступно: ", "Unavailable: ") + ", ".join(str(item) for item in failed[:6])
                status_label.setText(text)
                self._set_service_availability(service_id, {
                    "status": str(result.get("status", "") or ""),
                    "passed_targets": passed,
                    "total_targets": total,
                    "failed_targets": failed,
                    "checked_at": result.get("checked_at_unix_ms"),
                })
                availability_label.setText(self._t("Доступность: ", "Availability: ") + self._service_availability_text(service_id))

            def _error(error) -> None:
                status_label.setText(str(error))

            started = self.start_routing_check_via_api(
                params,
                on_progress=_progress,
                on_done=_done,
                on_error=_error,
            )
            if started is None and not status_label.text():
                status_label.setText(self._t("API маршрутизации недоступен", "Routing API is unavailable"))

        check_btn.clicked.connect(_start_check)
        actions.addWidget(check_btn)

        save_btn = QPushButton(self._t("Сохранить", "Save"))
        save_btn.setProperty("class", "primary")

        def _save() -> None:
            mode = next((value for value, button in mode_buttons.items() if button.isChecked()), "auto")
            strategy_id = str(strategy_combo.currentData() or "") if mode == "own" else ""
            if mode == "own" and not strategy_id:
                status_label.setText(self._t("Выберите стратегию", "Choose a strategy"))
                return
            client = self._get_routing_api()
            if client is None or not callable(getattr(client, "set_service_mode", None)):
                status_label.setText(self._t("API маршрутизации недоступен", "Routing API is unavailable"))
                return
            def _done(result) -> None:
                state = result.get("state") if isinstance(result, dict) else None
                config = state.get("config") if isinstance(state, dict) else None
                if isinstance(config, dict):
                    self._apply_api_routing_config(config)
                status_label.setText(self._t("Сохранено", "Saved"))
                self._refresh_dashboard_favorites()
            def _error(error) -> None:
                status_label.setText(str(error))
            try:
                client.set_service_mode(
                    service_id,
                    mode,
                    strategy_id=strategy_id,
                    sections=[],
                    expected_revision=getattr(self, "_routing_api_revision", None),
                    on_done=_done,
                    on_error=_error,
                )
            except Exception as error:  # noqa: BLE001
                status_label.setText(str(error))

        save_btn.clicked.connect(_save)
        actions.addWidget(save_btn)
        close_btn = QPushButton(self._t("Закрыть", "Close"))
        close_btn.clicked.connect(dialog.accept)
        actions.addWidget(close_btn)
        body.addLayout(actions)
        dialog.exec()

    def _category_card_icon_pixmap(self, category: ServiceCategory, size: int, *, selected: bool, onboarding: bool = False) -> QPixmap:
        theme = self.context.settings.get().theme
        accent = ServiceCategoryCard.get_category_accents(self.context.settings.get().accent_color).get(category.id, self.context.settings.get().accent_color)
        tint = QColor(accent) if selected else (QColor("#7b8798") if (onboarding or is_light_theme(theme)) else QColor("#6f7a8c"))
        dpr = self._service_icon_device_ratio()
        cache_key = f"cat_{category.id}|{size}|{dpr:.2f}|{tint.name(QColor.NameFormat.HexArgb)}"
        cached = self._service_icon_cache.get(cache_key)
        if cached is not None and not cached.isNull():
            return cached
        icon_path = self._icons_dir / category.icon_file
        pixmap = QPixmap()
        physical_px = max(64, int(round(size * dpr)))
        if icon_path.exists():
            if icon_path.suffix.lower() == ".svg":
                renderer = QSvgRenderer(str(icon_path))
                if renderer.isValid():
                    image = QImage(physical_px, physical_px, QImage.Format.Format_ARGB32_Premultiplied)
                    image.fill(Qt.GlobalColor.transparent)
                    painter = QPainter(image)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                    renderer.render(painter, QRectF(0, 0, physical_px, physical_px))
                    painter.end()
                    image = self._trim_transparent_bounds(image, padding=max(2, physical_px // 10))
                    pixmap = QPixmap.fromImage(image)
                    pixmap.setDevicePixelRatio(dpr)
            if pixmap.isNull():
                pixmap = QIcon(str(icon_path)).pixmap(QSize(physical_px, physical_px))
                if not pixmap.isNull() and pixmap.devicePixelRatio() < dpr:
                    pixmap.setDevicePixelRatio(dpr)
        if pixmap.isNull():
            pixmap = QPixmap(physical_px, physical_px)
            pixmap.fill(Qt.GlobalColor.transparent)
            pixmap.setDevicePixelRatio(dpr)
        if not pixmap.isNull():
            source = QPixmap(physical_px, physical_px)
            source.fill(Qt.GlobalColor.transparent)
            source.setDevicePixelRatio(dpr)
            source_painter = QPainter(source)
            source_painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            source_painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            if hasattr(QPainter.RenderHint, "LosslessImageRendering"):
                source_painter.setRenderHint(QPainter.RenderHint.LosslessImageRendering, True)
            source_size = pixmap.deviceIndependentSize() if hasattr(pixmap, "deviceIndependentSize") else QSizeF(
                float(pixmap.width()) / max(1.0, float(pixmap.devicePixelRatio())),
                float(pixmap.height()) / max(1.0, float(pixmap.devicePixelRatio())),
            )
            target_width = float(source_size.width())
            target_height = float(source_size.height())
            max_box = float(size) * 0.84
            if target_width > 0.0 and target_height > 0.0:
                scale = min(max_box / target_width, max_box / target_height, 1.0)
                target_width *= scale
                target_height *= scale
            source_painter.drawPixmap(
                QRectF((size - target_width) / 2.0, (size - target_height) / 2.0, target_width, target_height),
                pixmap,
                QRectF(0, 0, pixmap.width(), pixmap.height()),
            )
            source_painter.end()
            tinted = QPixmap(source.size())
            tinted.fill(Qt.GlobalColor.transparent)
            tinted.setDevicePixelRatio(dpr)
            painter = QPainter(tinted)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            if hasattr(QPainter.RenderHint, "LosslessImageRendering"):
                painter.setRenderHint(QPainter.RenderHint.LosslessImageRendering, True)
            painter.drawPixmap(0, 0, source)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            painter.fillRect(tinted.rect(), tint)
            painter.end()
            pixmap = tinted
        self._service_icon_cache[cache_key] = pixmap
        return pixmap

    def _on_category_card_toggled(self, category_id: str, selected: bool) -> None:
        cat = next((c for c in self._all_service_categories() if c.id == category_id), None)
        if cat is None:
            return
        current = set(self._selected_service_ids())
        if selected:
            current.update(cat.member_ids)
        else:
            current.difference_update(cat.member_ids)
        self._set_selected_service_ids(list(current))

    def _service_ids_from_failed_targets(self, failed_targets: list[object]) -> list[str]:
        selected = self._selected_service_ids()
        if not selected or not failed_targets:
            return []
        aliases = {
            "telegram-desktop": ("telegram",),
            "cloudflare": ("cloudflare", "1.1.1.1"),
            "discord": ("discord",),
            "youtube": ("youtube", "youtu", "googlevideo"),
            "roblox": ("roblox", "rbx"),
            "clouds": ("clouds", "cloudfront", "amazon", "aws", "bunny", "ovh", "fastly", "akamai"),
            "tiktok": ("tiktok",),
            "instagram": ("instagram",),
            "epic-games": ("epic",),
            "battle-net": ("battle", "blizzard"),
            "fortnite": ("fortnite", "epic", "unreal", "launcher", "hcaptcha"),
            "spotify": ("spotify",),
            "reddit": ("reddit",),
            "x-twitter": ("x ", "x/", "twitter"),
            "github": ("github",),
            "riot-games": ("riot",),
            "league-of-legends": ("league", "lol"),
            "figma": ("figma",),
            "netflix": ("netflix",),
            "facebook": ("facebook",),
        }
        failed_text = "\n".join(str(item).lower() for item in failed_targets)
        result: list[str] = []
        for service_id in selected:
            if service_id == "telegram-desktop":
                continue
            tokens = aliases.get(service_id, (service_id.replace("-", " "),))
            if any(token in failed_text for token in tokens):
                result.append(service_id)
        return result

    def _service_icon_pixmap(self, preset: ServicePreset, size: int, *, selected: bool, onboarding: bool = False) -> QPixmap:
        settings = self.context.settings.get()
        tint = QColor(str(settings.accent_color or "") or DEFAULT_ACCENT)
        if not tint.isValid():
            tint = QColor(DEFAULT_ACCENT)
        dpr = self._service_icon_device_ratio()
        cache_key = f"{preset.icon_file}|{size}|{dpr:.2f}|{tint.name(QColor.NameFormat.HexArgb)}"
        cached = self._service_icon_cache.get(cache_key)
        if cached is not None and not cached.isNull():
            return cached
        icon_path = self._service_icons_dir / preset.icon_file
        pixmap = QPixmap()
        physical_px = max(64, int(round(size * dpr)))
        if icon_path.exists():
            if icon_path.suffix.lower() == ".svg":
                renderer = QSvgRenderer(str(icon_path))
                if renderer.isValid():
                    image = QImage(physical_px, physical_px, QImage.Format.Format_ARGB32_Premultiplied)
                    image.fill(Qt.GlobalColor.transparent)
                    painter = QPainter(image)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                    renderer.render(painter, QRectF(0, 0, physical_px, physical_px))
                    painter.end()
                    image = self._trim_transparent_bounds(image, padding=max(2, physical_px // 10))
                    pixmap = QPixmap.fromImage(image)
                    pixmap.setDevicePixelRatio(dpr)
            if pixmap.isNull():
                image = QImage(str(icon_path))
                if not image.isNull():
                    image = self._trim_transparent_bounds(image, padding=max(2, physical_px // 10))
                    scaled = image.scaled(
                        physical_px,
                        physical_px,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    pixmap = QPixmap.fromImage(scaled)
                    pixmap.setDevicePixelRatio(dpr)
                else:
                    pixmap = QIcon(str(icon_path)).pixmap(QSize(physical_px, physical_px))
                    if not pixmap.isNull() and pixmap.devicePixelRatio() < dpr:
                        pixmap.setDevicePixelRatio(dpr)
        if pixmap.isNull():
            pixmap = self._fallback_service_icon_pixmap(preset, size)
        if not pixmap.isNull():
            source = QPixmap(physical_px, physical_px)
            source.fill(Qt.GlobalColor.transparent)
            source.setDevicePixelRatio(dpr)
            source_painter = QPainter(source)
            source_painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            source_painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            if hasattr(QPainter.RenderHint, "LosslessImageRendering"):
                source_painter.setRenderHint(QPainter.RenderHint.LosslessImageRendering, True)
            source_size = pixmap.deviceIndependentSize() if hasattr(pixmap, "deviceIndependentSize") else QSizeF(
                float(pixmap.width()) / max(1.0, float(pixmap.devicePixelRatio())),
                float(pixmap.height()) / max(1.0, float(pixmap.devicePixelRatio())),
            )
            target_width = float(source_size.width())
            target_height = float(source_size.height())
            max_box = float(size) * 0.84
            if target_width > 0.0 and target_height > 0.0:
                scale = min(max_box / target_width, max_box / target_height, 1.0)
                target_width *= scale
                target_height *= scale
            source_painter.drawPixmap(
                QRectF((size - target_width) / 2.0, (size - target_height) / 2.0, target_width, target_height),
                pixmap,
                QRectF(0, 0, pixmap.width(), pixmap.height()),
            )
            source_painter.end()
            tinted = QPixmap(source.size())
            tinted.fill(Qt.GlobalColor.transparent)
            tinted.setDevicePixelRatio(dpr)
            painter = QPainter(tinted)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            if hasattr(QPainter.RenderHint, "LosslessImageRendering"):
                painter.setRenderHint(QPainter.RenderHint.LosslessImageRendering, True)
            painter.drawPixmap(0, 0, source)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            painter.fillRect(tinted.rect(), tint)
            painter.end()
            pixmap = tinted
        self._service_icon_cache[cache_key] = pixmap
        return pixmap

    def _service_check_pixmap(self, size: int) -> QPixmap:
        theme = self.context.settings.get().theme
        dpr = self._service_icon_device_ratio()
        cache_key = f"{size}|{theme}|{dpr:.2f}"
        cached = self._service_check_cache.get(cache_key)
        if cached is not None and not cached.isNull():
            return cached
        icon_path = self._icons_dir / "service_check.svg"
        pixmap = QPixmap()
        if icon_path.exists():
            renderer = QSvgRenderer(str(icon_path))
            if renderer.isValid():
                physical_px = max(48, int(round(size * dpr)))
                image = QImage(physical_px, physical_px, QImage.Format.Format_ARGB32_Premultiplied)
                image.fill(Qt.GlobalColor.transparent)
                painter = QPainter(image)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                if hasattr(QPainter.RenderHint, "LosslessImageRendering"):
                    painter.setRenderHint(QPainter.RenderHint.LosslessImageRendering, True)
                renderer.render(painter, QRectF(0, 0, physical_px, physical_px))
                painter.end()
                image = self._trim_transparent_bounds(image, padding=max(2, physical_px // 7))
                pixmap = QPixmap.fromImage(image)
                pixmap.setDevicePixelRatio(dpr)
        self._service_check_cache[cache_key] = pixmap
        return pixmap

    def _service_icon_device_ratio(self) -> float:
        screen = self.windowHandle().screen() if self.windowHandle() is not None else QApplication.primaryScreen()
        if screen is None:
            return 2.0
        return max(2.0, min(4.0, float(screen.devicePixelRatio())))

    def _trim_transparent_bounds(self, image: QImage, *, padding: int = 0) -> QImage:
        if image.isNull():
            return image
        candidate = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        width = candidate.width()
        height = candidate.height()
        left = width
        top = height
        right = -1
        bottom = -1
        for y in range(height):
            for x in range(width):
                if candidate.pixelColor(x, y).alpha() <= 6:
                    continue
                if x < left:
                    left = x
                if y < top:
                    top = y
                if x > right:
                    right = x
                if y > bottom:
                    bottom = y
        if right < left or bottom < top:
            return candidate
        pad = max(0, int(padding))
        left = max(0, left - pad)
        top = max(0, top - pad)
        right = min(width - 1, right + pad)
        bottom = min(height - 1, bottom + pad)
        return candidate.copy(left, top, right - left + 1, bottom - top + 1)

    def _fallback_service_icon_pixmap(self, preset: ServicePreset, size: int) -> QPixmap:
        settings = self.context.settings.get()
        fill = QColor(str(settings.accent_color or "") or DEFAULT_ACCENT)
        if not fill.isValid():
            fill = QColor(DEFAULT_ACCENT)
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(0, 0, size, size), max(6.0, size * 0.28), max(6.0, size * 0.28))
        painter.setPen(QColor("#ffffff"))
        font = painter.font()
        font.setBold(True)
        font.setPointSizeF(max(8.0, size * 0.34))
        painter.setFont(font)
        painter.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, (preset.title_en or preset.title_ru or "?")[0].upper())
        painter.end()
        return pixmap

    def _build_components_group_page(self, component_id: str) -> tuple[QWidget, QWidget]:
        wrapper = QWidget()
        wrapper.setProperty("class", "pageRoot")
        root = QVBoxLayout(wrapper)
        root.setContentsMargins(1, 0, 1, 0)
        root.setSpacing(0)
        page = ComponentsPage(self)
        page.setObjectName(f"ComponentsPage_{component_id}")
        root.addWidget(page, 1)
        self._component_group_pages[component_id] = page
        self._component_group_layouts[component_id] = page._cards_layout
        self._component_group_scrolls[component_id] = page._scroll
        if component_id == "zapret" or self._components_cards_layout is None:
            self._components_page = page
            self._components_scroll = page._scroll
            self._components_cards_root = page._cards_root
            self._components_cards_layout = page._cards_layout
            self._components_card_by_id = page._card_by_id
            self._components_scroll_target_component_id = page._scroll_target_component_id
        return wrapper, page

    def _component_layout_mapping(self) -> dict[str, QVBoxLayout]:
        mapping = getattr(self, "_component_group_layouts", None)
        if isinstance(mapping, dict) and mapping:
            return mapping
        fallback = getattr(self, "_components_cards_layout", None)
        if fallback is not None:
            return {"zapret": fallback}
        return {}

    def _component_layouts(self) -> list[QVBoxLayout]:
        return list(self._component_layout_mapping().values())

    def _add_component_card(self, card: QWidget, component_id: str) -> None:
        mapping = self._component_layout_mapping()
        if not mapping:
            return
        key = {"zapret": "zapret", "dns-manager": "dns", "tg-ws-proxy": "proxy"}.get(component_id, "zapret")
        layout = mapping.get(key) or next(iter(mapping.values()))
        layout.addWidget(card)

    def _build_files_page(self) -> QWidget:
        page = QWidget()
        page.setProperty("class", "pageRoot")
        page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        root = QVBoxLayout(page)
        root.setContentsMargins(1, 0, 1, 0)
        root.setSpacing(0)

        stack = QStackedWidget()
        stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._file_mode_stack = stack

        chooser_scroll = QScrollArea()
        chooser_scroll.setWidgetResizable(True)
        chooser_scroll.setFrameShape(QFrame.Shape.NoFrame)
        chooser_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        chooser_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        chooser_scroll.setProperty("class", "pageCanvas")
        chooser_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        chooser_host = QWidget()
        chooser_host.setProperty("class", "pageCanvas")
        chooser_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        chooser_host_layout = QVBoxLayout(chooser_host)
        chooser_host_layout.setContentsMargins(12, 8, 12, 12)
        chooser_host_layout.setSpacing(0)
        chooser_host_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        chooser, chooser_layout = self._card()
        chooser.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        chooser_layout.setContentsMargins(14, 10, 14, 14)
        chooser_layout.setSpacing(8)
        self._file_home_page = chooser_scroll
        self._files_home_host = chooser_host
        self._files_home_card = chooser
        intro = QLabel(
            self._t(
                "Выберите режим: общие и исключающие доменные листы, IP-листы, IP-исключения или полноценное редактирование файлов.",
                "Choose the mode you need: include/exclude domain lists, IP lists, exclude IPs, or full file editing.",
            )
        )
        intro.setWordWrap(True)
        self._files_intro_label = intro
        chooser_layout.addWidget(intro)
        chooser_grid = QGridLayout()
        chooser_grid.setContentsMargins(0, 2, 0, 0)
        chooser_grid.setHorizontalSpacing(12)
        chooser_grid.setVerticalSpacing(12)
        chooser_layout.addLayout(chooser_grid, 1)
        file_modes = [
            (
                self._t("Domains"),
                self._t("Add services that should be placed into the general bypass list."),
                "domains",
                "files_domains.svg",
            ),
            (
                self._t("Exclude domains"),
                self._t("A separate list of domains that should be excluded from rules."),
                "exclude_domains",
                "files_exclude.svg",
            ),
            (
                self._t("IP lists"),
                self._t("A manual list of IPs and subnets that should be added into the main IPSet."),
                "all_ips",
                "files_ip.svg",
            ),
            (
                self._t("Exclude IPs"),
                self._t("A manual list of IPs and subnets to exclude from IPSet."),
                "ips",
                "files_exclude.svg",
            ),
            (
                self._t("General"),
                self._t("Edit available Zapret general configurations."),
                "generals",
                "components.svg",
            ),
            (
                self._t("Hosts"),
                self._t(
                    "Открыть локальный файл .service/hosts из встроенного Zapret.",
                    "Open the local .service/hosts file from the bundled Zapret runtime.",
                ),
                "hosts",
                "files.svg",
            ),
            (
                self._t("Системный Hosts", "System Hosts"),
                self._t(
                    f"Добавить записи из модов в {platform_compat.system_hosts_path()}.",
                    f"Add mod entries to {platform_compat.system_hosts_path()}.",
                ),
                "system_hosts",
                "files.svg",
            ),
            (
                self._t("Advanced editor"),
                self._t("Open the full file list and the text editor."),
                "advanced",
                "files_editor.svg",
            ),
        ]
        self._file_mode_cards = []
        for index, (label, description, kind, _icon_name) in enumerate(file_modes):
            card = ClickableCard()
            card.setMinimumHeight(70)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(16, 10, 16, 10)
            card_layout.setSpacing(3)

            title_label = QLabel(label)
            title_label.setProperty("class", "title")
            title_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
            title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            card_layout.addWidget(title_label)

            desc_label = QLabel(description)
            desc_label.setProperty("class", "muted")
            desc_label.setWordWrap(True)
            desc_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
            desc_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            card_layout.addWidget(desc_label)
            card_layout.addStretch(1)

            card.clicked.connect(lambda target=kind: self._open_files_mode(target))
            chooser_grid.addWidget(card, index // 2, index % 2)
            self._file_mode_cards.append(
                {
                    "kind": kind,
                    "title": title_label,
                    "description": desc_label,
                }
            )
        chooser_grid.setColumnStretch(0, 1)
        chooser_grid.setColumnStretch(1, 1)
        chooser_host_layout.addWidget(chooser)
        chooser_host_layout.addSpacing(10)
        reset_btn = QPushButton(self._t("Reset all changes"))
        reset_btn.setProperty("class", "danger")
        reset_btn.setMinimumHeight(40)
        reset_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        reset_btn.clicked.connect(self._reset_all_file_overrides)
        self._attach_button_animations(reset_btn)
        reset_row = QHBoxLayout()
        reset_row.setContentsMargins(14, 0, 14, 0)
        reset_row.addWidget(reset_btn)
        chooser_host_layout.addLayout(reset_row)
        chooser_host_layout.addStretch(1)
        chooser_scroll.setWidget(chooser_host)
        self._register_scroll_fade(chooser_scroll)
        self._register_smooth_scroll(chooser_scroll)
        self._files_home_scroll = chooser_scroll

        tags_page, tags_layout = self._card()
        self._file_tags_page = tags_page
        back_row = QHBoxLayout()
        back_row.setContentsMargins(0, 0, 0, 0)
        back_row.setSpacing(8)
        back_btn = QToolButton()
        back_btn.setProperty("class", "action")
        back_btn.setIcon(self._icon("back.svg"))
        back_btn.setIconSize(QSize(16, 16))
        back_btn.setToolTip(self._t("Back"))
        back_btn.clicked.connect(lambda: self._open_files_mode("home"))
        back_row.addWidget(back_btn, 0)
        tag_title = QLabel()
        tag_title.setProperty("class", "title")
        self._file_tag_title = tag_title
        back_row.addWidget(tag_title, 0)
        back_row.addStretch(1)
        tags_layout.addLayout(back_row)
        tag_subtitle = QLabel()
        tag_subtitle.setProperty("class", "muted")
        tag_subtitle.setWordWrap(True)
        self._file_tag_subtitle = tag_subtitle
        tags_layout.addWidget(tag_subtitle)
        tag_input = QLineEdit()
        tag_input.setPlaceholderText(self._t("Type a domain or IP and press Enter"))
        tag_input.returnPressed.connect(self._commit_tag_input)
        tag_input.installEventFilter(self)
        self._file_tag_input = tag_input
        tags_layout.addWidget(tag_input)
        tag_scroll = QScrollArea()
        tag_scroll.setWidgetResizable(True)
        tag_scroll.setFrameShape(QFrame.Shape.NoFrame)
        tag_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tag_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        tag_canvas = QWidget()
        tag_flow = FlowLayout(tag_canvas, margin=0, spacing=8)
        tag_canvas.setLayout(tag_flow)
        tag_scroll.setWidget(tag_canvas)
        tag_surface = _files_inner_surface_css(self.context.settings.get().theme)
        tag_scroll.setStyleSheet(
            f"QScrollArea, QScrollArea > QWidget#qt_scrollarea_viewport {{ background: {tag_surface}; border: none; }}"
        )
        tag_canvas.setStyleSheet(f"background: {tag_surface}; border: none;")
        self._register_scroll_fade(tag_scroll, surface_color=_files_inner_surface_color(self.context.settings.get().theme))
        self._register_smooth_scroll(tag_scroll)
        tag_canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        tag_flow.setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
        self._file_tag_scroll = tag_scroll
        self._file_tag_canvas = tag_canvas
        self._file_tag_flow = tag_flow
        tags_stack = QStackedWidget()
        tags_loading = QLabel(self._t("Loading..."))
        tags_loading.setProperty("class", "muted")
        tags_loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._files_tags_loading_label = tags_loading
        self._files_tags_stack = tags_stack
        tags_stack.addWidget(tags_loading)
        tags_stack.addWidget(tag_scroll)
        tags_shell = QWidget(tags_page)
        tags_shell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        tags_shell.setAutoFillBackground(False)
        tags_shell.setStyleSheet("background: transparent;")
        tags_grid = QGridLayout(tags_shell)
        tags_grid.setContentsMargins(0, 0, 0, 0)
        tags_grid.setSpacing(0)
        tags_grid.addWidget(tags_stack, 0, 0)
        tag_search_shell, tag_search_panel, tag_search_toggle, tag_search_input, tag_search_prev_btn, tag_search_next_btn = self._build_file_search_variant(
            tags_shell,
            placeholder=self._t("Find value"),
        )
        tags_grid.addWidget(tag_search_shell, 0, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        tags_layout.addWidget(tags_shell, 1)
        self._register_file_search_variant(
            "tags",
            shell=tag_search_shell,
            panel=tag_search_panel,
            toggle=tag_search_toggle,
            field=tag_search_input,
            prev_btn=tag_search_prev_btn,
            next_btn=tag_search_next_btn,
        )
        advanced_btn = QPushButton(self._t("Open file editor"))
        advanced_btn.clicked.connect(lambda: self._open_files_mode("advanced"))
        tags_layout.addWidget(advanced_btn)
        tags_layout.addSpacing(12)

        advanced_page = QWidget()
        self._file_advanced_page = advanced_page
        advanced_root = QVBoxLayout(advanced_page)
        advanced_root.setContentsMargins(24, 0, 24, 12)
        advanced_root.setSpacing(12)
        advanced_back = QToolButton()
        advanced_back.setProperty("class", "action")
        advanced_back.setIcon(self._icon("back.svg"))
        advanced_back.setIconSize(QSize(16, 16))
        advanced_back.setToolTip(self._t("Back"))
        advanced_back.clicked.connect(lambda: self._open_files_mode("home"))
        advanced_split = QHBoxLayout()
        advanced_split.setContentsMargins(0, 0, 0, 0)
        advanced_split.setSpacing(12)

        left, left_layout = self._card()
        left_title_row = QHBoxLayout()
        left_title_row.setContentsMargins(0, 0, 0, 0)
        left_title_row.setSpacing(8)
        left_title_row.addWidget(advanced_back, 0, Qt.AlignmentFlag.AlignVCenter)
        left_title = QLabel(self._t("Files list"))
        left_title.setProperty("class", "title")
        left_title_row.addWidget(left_title, 0, Qt.AlignmentFlag.AlignVCenter)
        left_title_row.addStretch(1)
        left_layout.addLayout(left_title_row)
        self.files_list = QListWidget()
        self.files_list.setObjectName("FilesList")
        self.files_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.files_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.files_list.setSpacing(8)
        self.files_list.currentItemChanged.connect(self._load_selected_file)
        list_stack = QStackedWidget()
        list_loading = QLabel(self._t("Loading files..."))
        list_loading.setProperty("class", "muted")
        list_loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._files_list_loading_label = list_loading
        self._files_list_stack = list_stack
        list_stack.addWidget(list_loading)
        list_stack.addWidget(self.files_list)
        left_layout.addWidget(list_stack)
        advanced_split.addWidget(left, 1)

        right, right_layout = self._card()
        right_title = QLabel(self._t("Editor"))
        right_title.setProperty("class", "title")
        self._editor_title_label = right_title
        right_layout.addWidget(right_title)
        self.file_path_label = QLabel(self._t("Select a file"))
        self.file_path_label.setProperty("class", "muted")
        path_row = QHBoxLayout()
        path_row.addWidget(self.file_path_label, 1)
        self.rename_file_btn = QToolButton()
        self.rename_file_btn.setProperty("class", "action")
        self.rename_file_btn.setIcon(self._icon("edit.svg"))
        self.rename_file_btn.setToolTip(self._t("Rename selected file"))
        self.rename_file_btn.clicked.connect(self._rename_current_file)
        self._attach_button_animations(self.rename_file_btn)
        path_row.addWidget(self.rename_file_btn)
        right_layout.addLayout(path_row)
        self.file_editor = QTextEdit()
        self.file_editor.setObjectName("FileEditor")
        self.file_editor.textChanged.connect(self._on_file_editor_text_changed)
        editor_stack = QStackedWidget()
        editor_loading = QLabel(self._t("Loading file..."))
        editor_loading.setProperty("class", "muted")
        editor_loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._files_editor_loading_label = editor_loading
        self._files_editor_stack = editor_stack
        editor_stack.addWidget(editor_loading)
        editor_stack.addWidget(self.file_editor)
        editor_shell = QWidget()
        editor_shell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        editor_shell.setAutoFillBackground(False)
        editor_shell.setStyleSheet("background: transparent;")
        editor_grid = QGridLayout(editor_shell)
        editor_grid.setContentsMargins(0, 0, 0, 0)
        editor_grid.setSpacing(0)
        editor_grid.addWidget(editor_stack, 0, 0)

        search_shell, search_panel, search_toggle, search_input, search_prev_btn, search_next_btn = self._build_file_search_variant(
            editor_shell,
            placeholder=self._t("Find in file"),
        )
        editor_grid.addWidget(search_shell, 0, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        self._register_file_search_variant(
            "document",
            shell=search_shell,
            panel=search_panel,
            toggle=search_toggle,
            field=search_input,
            prev_btn=search_prev_btn,
            next_btn=search_next_btn,
        )
        self._use_file_search_variant("document")

        right_layout.addWidget(editor_shell, 1)
        save_btn = QPushButton(self._t("Save file"))
        save_btn.clicked.connect(self._save_current_file)
        self._attach_button_animations(save_btn)
        self._files_save_btn = save_btn
        system_hosts_apply_btn = QPushButton(
            self._t("Применить к системному hosts", "Apply to system hosts")
        )
        system_hosts_apply_btn.clicked.connect(self._apply_system_hosts)
        self._attach_button_animations(system_hosts_apply_btn)
        self._files_system_hosts_apply_btn = system_hosts_apply_btn
        system_hosts_revert_btn = QPushButton(
            self._t("Вернуть системный hosts", "Revert system hosts")
        )
        system_hosts_revert_btn.clicked.connect(self._revert_system_hosts)
        self._attach_button_animations(system_hosts_revert_btn)
        self._files_system_hosts_revert_btn = system_hosts_revert_btn
        right_layout.addWidget(save_btn)
        right_layout.addWidget(system_hosts_apply_btn)
        right_layout.addWidget(system_hosts_revert_btn)
        system_hosts_apply_btn.hide()
        system_hosts_revert_btn.hide()
        advanced_split.addWidget(right, 2)
        advanced_root.addLayout(advanced_split, 1)

        stack.addWidget(chooser_scroll)
        stack.addWidget(tags_page)
        stack.addWidget(advanced_page)
        self._files_mode_opacity_effect = None
        root.addWidget(stack, 1)
        stack.setCurrentIndex(1)
        stack.setCurrentIndex(0)
        page.layout().activate()
        return page

    def _build_logs_page(self) -> QWidget:
        self._logs_page = LogsPage(self)
        self.logs_text = self._logs_page.logs_text
        self._logs_title_label = self._logs_page._title_label
        self._logs_source_combo = self._logs_page.source_combo
        self._logs_stack = self._logs_page._logs_stack
        self._logs_loading_label = self._logs_page._loading_label
        self._logs_refresh_btn = None
        self._current_log_source = self._logs_page.current_log_source
        self._rebuild_logs_source_combo()
        self._logs_source_combo.currentIndexChanged.connect(self._on_logs_source_changed)
        self.logs_text.selectionChanged.connect(self._on_logs_selection_changed)
        return self._logs_page

    # ── Settings sub-tab builders ───────────────────────────────────────────────

    def _build_app_settings_page(self) -> tuple[QWidget, dict]:
        page = QWidget()
        scroll = QScrollArea()
        scroll.setObjectName("SettingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        # На очень узких окнах строка оформления (~638px) может не поместиться
        # — вместо обрезки дадим горизонтальную полосу прокрутки.
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        canvas = QWidget()
        canvas.setObjectName("SettingsCanvas")
        layout = QVBoxLayout(canvas)
        layout.setContentsMargins(24, 12, 24, 24)
        layout.setSpacing(16)
        scroll.setWidget(canvas)
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(scroll, 1)

        ctrl: dict = {}

        def _segment(items, current, key):
            seg = QWidget()
            seg.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
            row = QHBoxLayout(seg)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            group = QButtonGroup(seg)
            for i, (label, value) in enumerate(items):
                btn = QPushButton(label)
                btn.setCheckable(True)
                btn.setFixedHeight(30)
                btn.setProperty("class", "settingsSegment")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setChecked(value == current)
                btn._seg_value = value
                group.addButton(btn, i)
                row.addWidget(btn)
            group.setExclusive(True)
            ctrl[key] = group
            return seg, group

        def _section(title):
            frame = QFrame()
            frame.setProperty("class", "settingsSection")
            fl = QVBoxLayout(frame)
            fl.setContentsMargins(16, 14, 16, 14)
            fl.setSpacing(10)
            if title:
                lbl = QLabel(title)
                lbl.setProperty("class", "title")
                fl.addWidget(lbl)
            layout.addWidget(frame)
            return fl

        def _divider():
            line = QFrame()
            line.setObjectName("SettingsDivider")
            line.setFixedHeight(1)
            layout.addWidget(line)

        settings = self.context.settings.get()
        ui_language = settings.language

        app_section = _section(self._t("Основные", "General"))
        current_theme_mode = (
            str(settings.theme)
            if str(settings.theme) in THEME_MODES
            else resolve_theme(str(settings.theme))
        )
        mode_items = [
            (self._t("System"), "system"),
            (self._t("Light"), "light"),
            (self._t("Dark"), "dark"),
        ]
        mode_w, mode_group = _segment(mode_items, current_theme_mode, "theme_mode")
        # Кнопки тем одинаковой ширины: берём ширину самой длинной подписи.
        theme_buttons = mode_group.buttons()
        if theme_buttons:
            max_theme_hint = max(b.sizeHint().width() for b in theme_buttons)
            for theme_btn in theme_buttons:
                theme_btn.setMinimumWidth(max_theme_hint)

        palette_row = QWidget()
        palette_row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        palette_layout = QHBoxLayout(palette_row)
        palette_layout.setContentsMargins(0, 0, 0, 0)
        palette_layout.setSpacing(6)
        palette_group = QButtonGroup(palette_row)
        for i, hex_color in enumerate(ACCENT_PALETTE):
            btn = QPushButton()
            btn.setFixedHeight(30)
            btn.setMinimumWidth(24)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setCheckable(True)
            btn.setChecked(hex_color == settings.accent_color)
            btn._palette_value = hex_color
            is_sel = hex_color == settings.accent_color
            btn.setStyleSheet(
                f"QPushButton {{ background: {hex_color}; border-radius: 8px; border: {3 if is_sel else 2}px solid {'white' if is_sel else 'transparent'}; }}"
                f"QPushButton:hover {{ border: 3px solid white; }}"
            )
            palette_group.addButton(btn, i)
            palette_layout.addWidget(btn, 1)
        palette_group.setExclusive(True)
        ctrl["accent_palette"] = palette_group

        # Тема и цвет акцента описывают один и тот же выбор оформления:
        # полоса тем, стрелка-разделитель и растянутая палитра в одну линию.
        arrow_lbl = QLabel("→")
        arrow_lbl.setProperty("class", "muted")
        arrow_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        arrow_font = arrow_lbl.font()
        arrow_font.setPointSize(14)
        arrow_font.setBold(True)
        arrow_lbl.setFont(arrow_font)

        appearance_row = QWidget()
        appearance_row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        appearance_layout = QHBoxLayout(appearance_row)
        appearance_layout.setContentsMargins(0, 0, 0, 0)
        appearance_layout.setSpacing(10)
        appearance_layout.addWidget(mode_w)
        appearance_layout.addWidget(arrow_lbl)
        appearance_layout.addWidget(palette_row, 1)
        app_section.addWidget(QLabel(self._t("Theme")))
        app_section.addWidget(appearance_row)
        lang_items = [(_language_display_name(l, ui_language), l) for l in ("ru", "en")]
        lang_w, _ = _segment(lang_items, settings.language, "language")
        app_section.addWidget(QLabel(self._t("Language")))
        app_section.addWidget(lang_w)

        # Блок остальных чекбокс-опций — под заголовком, как Тема/Язык.
        app_section.addWidget(QLabel(self._t("Options")))
        autostart_group = QFrame()
        autostart_group.setProperty("class", "autostartGroup")
        autostart_layout = QVBoxLayout(autostart_group)
        autostart_layout.setContentsMargins(12, 10, 12, 10)
        autostart_layout.setSpacing(8)
        autostart_title = QLabel(self._t("Autostart"))
        autostart_title.setProperty("class", "groupTitle")
        autostart_layout.addWidget(autostart_title)
        autostart_cb = QCheckBox(
            self._t("Запускать вместе с системой", "Launch at system startup")
        )
        autostart_cb.setChecked(settings.autostart_windows)
        ctrl["autostart"] = autostart_cb
        autostart_layout.addWidget(autostart_cb)
        tray_cb = QCheckBox(
            self._t("Запускать свёрнутым в системный трей", "Start minimized to system tray")
        )
        tray_cb.setChecked(settings.start_in_tray)
        ctrl["tray"] = tray_cb
        autostart_layout.addWidget(tray_cb)
        auto_comp_cb = QCheckBox(
            self._t(
                "Автоматически запускать компоненты приложения",
                "Automatically start application components",
            )
        )
        auto_comp_cb.setChecked(settings.auto_run_components)
        ctrl["auto_components"] = auto_comp_cb
        autostart_layout.addWidget(auto_comp_cb)
        app_section.addWidget(autostart_group)
        tray_notif_cb = QCheckBox(self._t("Tray notifications"))
        tray_notif_cb.setChecked(settings.tray_notifications_enabled)
        ctrl["tray_notifications"] = tray_notif_cb
        app_section.addWidget(tray_notif_cb)
        discord_rpc_cb = QCheckBox(self._t("Discord Rich Presence"))
        discord_rpc_cb.setChecked(settings.discord_rpc_enabled)
        ctrl["discord_rpc"] = discord_rpc_cb
        app_section.addWidget(discord_rpc_cb)

        telegram_connect_btn = QPushButton(
            self._t("Подключить Telegram", "Connect Telegram")
        )
        telegram_connect_btn.setObjectName("TelegramConnectButton")
        telegram_connect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        telegram_connect_btn.setMinimumHeight(36)
        telegram_connect_btn.clicked.connect(self._prompt_tg_proxy_connect)
        self._attach_button_animations(telegram_connect_btn)
        app_section.addWidget(telegram_connect_btn)

        # Разделитель между «Основными» и «Обновлениями» — тот же,
        # что перед менеджером профилей.
        _divider()

        # --- Updates section: авто-обновление, ветка, слайдер бэкапов ---
        updates_section = _section(self._t("Обновления", "Updates"))
        install_context = self.context.updates.install_context
        if install_context.managed_by_package_manager:
            package = install_context.aur_package
            aur_label = QLabel(
                self._t(
                    "Установлено из AUR"
                    + (f" ({package})" if package else "")
                    + ". Встроенное обновление отключено: обновляйтесь через "
                    + install_context.package_manager_hint
                    + ".",
                    "Installed from the AUR"
                    + (f" ({package})" if package else "")
                    + ". The in-app updater is disabled; update with "
                    + install_context.package_manager_hint
                    + ".",
                )
            )
            aur_label.setWordWrap(True)
            aur_label.setProperty("class", "subtitle")
            aur_label.setStyleSheet(
                "QLabel { background: rgba(115,128,255,0.12); border: 1px solid rgba(115,128,255,0.35);"
                " border-radius: 8px; padding: 8px 10px; }"
            )
            updates_section.addWidget(aur_label)
        check_upd_cb = QCheckBox(self._t("Auto-update"))
        check_upd_cb.setChecked(bool(settings.auto_update_enabled) and not install_context.managed_by_package_manager)
        check_upd_cb.setEnabled(not install_context.managed_by_package_manager)
        ctrl["check_updates"] = check_upd_cb
        updates_section.addWidget(check_upd_cb)

        check_startup_cb = QCheckBox(self._t("Check for updates"))
        check_startup_cb.setChecked(settings.check_updates_on_start)
        ctrl["check_updates_on_start"] = check_startup_cb
        updates_section.addWidget(check_startup_cb)

        branch_items = [
            (self._t("Stable"), "release"),
            (self._t("Beta"), "prerelease"),
        ]
        branch_value = "prerelease" if str(settings.update_branch).lower() in {"prerelease", "beta", "pre-release"} else "release"
        branch_w, _ = _segment(branch_items, branch_value, "update_branch")
        updates_section.addWidget(QLabel(self._t("Update branch")))
        updates_section.addWidget(branch_w)

        slider_row = QWidget()
        slider_row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        slider_layout = QHBoxLayout(slider_row)
        slider_layout.setContentsMargins(0, 0, 0, 0)
        slider_layout.setSpacing(10)
        backup_slider = QSlider(Qt.Orientation.Horizontal)
        backup_slider.setRange(1, 5)
        backup_slider.setSingleStep(1)
        backup_slider.setPageStep(1)
        backup_slider.setValue(max(1, min(5, int(settings.update_backup_keep_count))))
        backup_slider.setCursor(Qt.CursorShape.PointingHandCursor)
        backup_value_lbl = QLabel(str(backup_slider.value()))
        backup_value_lbl.setProperty("class", "subtitle")
        backup_value_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        backup_value_lbl.setMinimumWidth(18)
        slider_layout.addWidget(QLabel(self._t("Сохраняемых бэкапов:", "Backups to keep:")))
        slider_layout.addWidget(backup_slider, 1)
        slider_layout.addWidget(backup_value_lbl)
        updates_section.addWidget(slider_row)

        # Live-пересчёт суммарного размера при движении слайдера.
        backup_size_lbl = QLabel("")
        backup_size_lbl.setProperty("class", "muted")
        backup_size_lbl.setWordWrap(True)
        updates_section.addWidget(backup_size_lbl)

        def _refresh_backup_size(value: int) -> None:
            backup_value_lbl.setText(str(value))
            try:
                total = self.context.update_backups.estimate_total_size(value)
                from zapret_zen.domain import format_bytes
                backup_size_lbl.setText(
                    self._t(
                        f"Примерный суммарный размер: {format_bytes(total)}",
                        f"Approximate total size: {format_bytes(total)}",
                    )
                )
            except Exception:
                backup_size_lbl.setText("")

        backup_slider.valueChanged.connect(_refresh_backup_size)
        _refresh_backup_size(backup_slider.value())
        ctrl["backup_keep"] = backup_slider

        self._settings_profiles_grid_layout = None
        self._settings_profiles_grid = None

        _divider()
        advanced_section = _section(self._t("Расширенные настройки", "Advanced Settings"))
        advanced_hint = QLabel(
            self._t(
                "Технические настройки движка, DNS, TG Proxy, каталога, модов, файлов и логов открываются в отдельном окне.",
                "Technical settings for engine, DNS, TG Proxy, catalog, mods, files, and logs open in a separate window.",
            )
        )
        advanced_hint.setProperty("class", "muted")
        advanced_hint.setWordWrap(True)
        advanced_section.addWidget(advanced_hint)
        advanced_btn = QPushButton(self._t("Открыть расширенные настройки", "Open Advanced Settings"))
        advanced_btn.setObjectName("AdvancedModeButton")
        advanced_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        advanced_btn.setMinimumHeight(36)
        advanced_btn.clicked.connect(self._open_advanced_settings_window)
        self._advanced_mode_btn = advanced_btn
        advanced_section.addWidget(advanced_btn)

        layout.addStretch(1)
        return page, ctrl

    def _resolve_general_display_name(self, general_id: str) -> str:
        if not general_id:
            return self._t("Не выбрана", "Not set")
        for opt in self._sorted_general_options():
            if opt.get("id") == general_id:
                return str(opt.get("name") or general_id).strip()
        name = general_id
        if "|" in name:
            name = name.rsplit("|", 1)[-1]
        for suffix in (".bat", ".conf", ".sh", ".txt"):
            if name.lower().endswith(suffix):
                name = name[: -len(suffix)]
                break
        return name.strip() or general_id

    def _refresh_settings_profiles_list(self) -> None:
        grid = getattr(self, "_settings_profiles_grid_layout", None)
        if grid is None:
            return
        while grid.count():
            item = grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
        active = self._active_profile_id()
        profiles = self.context.profiles.list_profiles()
        columns = 2
        for idx, p in enumerate(profiles):
            general_id = (p.settings_snapshot or {}).get("selected_zapret_general", "")
            strategy_name = self._resolve_general_display_name(str(general_id))
            card = ProfileCardFrame(p, p.id == active, translator=self._t)
            card.set_theme(self.context.settings.get().theme)
            card.set_app_accent(str(self.context.settings.get().accent_color or DEFAULT_ACCENT))
            card._strategy_label.setText(self._t("Стратегия:", "Strategy:") + " " + strategy_name)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            card.selected.connect(self._settings_profile_card_selected)
            card.rename_requested.connect(self._settings_profile_card_rename)
            card.delete_requested.connect(self._settings_profile_card_delete)
            row = idx // columns
            col = idx % columns
            grid.addWidget(card, row, col)

    def _refresh_settings_profiles_header(self, accent_hex: str | None = None, theme: str | None = None) -> None:
        header = getattr(self, "_settings_profiles_header", None)
        if header is None:
            return
        settings = self.context.settings.get()
        accent_hex = str(accent_hex or settings.accent_color or DEFAULT_ACCENT)
        theme = str(theme or settings.theme)
        accent = QColor(accent_hex)
        light = is_light_theme(theme)
        accent_top = accent.lighter(118 if light else 116)
        accent_bottom = accent.darker(100)
        ar, ag, ab = accent.red(), accent.green(), accent.blue()
        if light:
            title_color = "#10233d"
            sub_color = "rgba(16, 35, 61, 168)"
            btn_bg = "rgba(16, 35, 61, 190)"
            btn_fg = "#ffffff"
            btn_border = "rgba(16, 35, 61, 0)"
            btn_hover = "rgba(16, 35, 61, 235)"
            btn_pressed = "rgba(16, 35, 61, 255)"
            top_a, bot_a, border_a = 44, 24, 64
        else:
            title_color = "#ffffff"
            sub_color = "rgba(255, 255, 255, 178)"
            btn_bg = "rgba(255, 255, 255, 26)"
            btn_fg = "#ffffff"
            btn_border = "rgba(255, 255, 255, 70)"
            btn_hover = "rgba(255, 255, 255, 45)"
            btn_pressed = "rgba(255, 255, 255, 58)"
            top_a, bot_a, border_a = 54, 34, 70
        header.setStyleSheet(
            "QFrame#ProfilesHeader {"
            " background: qlineargradient(x1:0, y1:0, x2:1, y2:1,"
            f" stop:0 rgba({accent_top.red()}, {accent_top.green()}, {accent_top.blue()}, {top_a}),"
            f" stop:1 rgba({accent_bottom.red()}, {accent_bottom.green()}, {accent_bottom.blue()}, {bot_a}));"
            f" border: 1px solid rgba({ar}, {ag}, {ab}, {border_a});"
            " border-radius: 16px;"
            "}"
            f' QLabel#ProfilesTitle {{ color: {title_color}; font-size: 16px; font-weight: 700; background: transparent; }}'
            f' QLabel#ProfilesSubtitle {{ color: {sub_color}; font-size: 12px; background: transparent; }}'
            f' QPushButton#AddProfileButton {{ background: {btn_bg}; color: {btn_fg}; border: 1px solid {btn_border};'
            " border-radius: 9px; padding: 7px 18px; font-size: 12px; font-weight: 600; }"
            f' QPushButton#AddProfileButton:hover {{ background: {btn_hover}; }}'
            f' QPushButton#AddProfileButton:pressed {{ background: {btn_pressed}; }}'
        )

    def _settings_profile_card_selected(self, profile_id: str) -> None:
        if profile_id == self._active_profile_id():
            return
        self._switch_profile(profile_id)

    def _settings_profile_card_rename(self, profile_id: str) -> None:
        if profile_id == "default":
            return
        profile = self.context.profiles.get_profile(profile_id)
        if profile is None:
            return
        name = self._ask_text_value(
            self._t("Rename profile"),
            self._t("New name:"),
            initial=profile.name,
            ok_text=self._t("OK"),
        )
        if not name:
            return
        self.context.profiles.update_profile(profile_id, name=name)
        self._refresh_settings_profiles_list()
        self._update_profile_carousel()

    def _settings_profile_card_delete(self, profile_id: str) -> None:
        if profile_id == "default":
            return
        profile = self.context.profiles.get_profile(profile_id)
        if profile is None:
            return
        ok = self._ask_yes_no(
            self._t("Delete profile"),
            self._t('Delete profile "{name}"? This action cannot be undone.').replace("{name}", profile.name),
        )
        if not ok:
            return
        self.context.profiles.delete_profile(profile_id)
        if self._active_profile_id() == profile_id:
            self._switch_profile("default")
        self._refresh_settings_profiles_list()
        self._update_profile_carousel()

    def _settings_segment(self, items: list[tuple[str, str]], current: str, key: str, ctrl: dict) -> QWidget:
        seg = QWidget()
        seg.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        row = QHBoxLayout(seg)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        group = QButtonGroup(seg)
        for i, (label, value) in enumerate(items):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setFixedHeight(30)
            btn.setProperty("class", "settingsSegment")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setChecked(value == current)
            btn._seg_value = value
            group.addButton(btn, i)
            row.addWidget(btn)
        group.setExclusive(True)
        ctrl[key] = group
        return seg

    def _add_component_card_heading(self, card_layout: QVBoxLayout, component_id: str, display_name: str) -> None:
        settings_titles = {
            "zapret": self._t("Настройки Zapret", "Zapret settings"),
            "dns-manager": self._t("Настройки DNS Manager", "DNS Manager settings"),
            "tg-ws-proxy": self._t("Настройки TG Proxy", "TG Proxy settings"),
        }
        title_text = settings_titles.get(component_id, display_name)
        title_label = QLabel(title_text)
        title_label.setProperty("class", "cardTitle")
        title_label.setContentsMargins(0, 8, 0, 0)
        title_label.setWordWrap(True)
        card_layout.addWidget(title_label)

    def _current_settings_value(self, ctrl: dict, key: str, fallback: object) -> object:
        existing = ctrl.get(key)
        if isinstance(existing, QButtonGroup):
            for btn in existing.buttons():
                if btn.isChecked() and hasattr(btn, "_seg_value"):
                    return str(btn._seg_value)
            return fallback
        if isinstance(existing, QCheckBox):
            return existing.isChecked()
        if isinstance(existing, QLineEdit):
            return existing.text()
        if isinstance(existing, QTextEdit):
            return existing.toPlainText()
        if isinstance(existing, QComboBox):
            return existing.currentData()
        return fallback

    def _wire_component_settings_widgets(self, *widgets: object) -> None:
        for widget in widgets:
            if isinstance(widget, (QLineEdit, QTextEdit)):
                widget.textChanged.connect(self._schedule_settings_save)
            elif isinstance(widget, QCheckBox):
                widget.stateChanged.connect(self._schedule_settings_save)
            elif isinstance(widget, QButtonGroup):
                widget.buttonClicked.connect(lambda _btn=None: self._schedule_settings_save())
            elif isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._schedule_settings_save)

    def _schedule_settings_save(self) -> None:
        marker = getattr(self, "_mark_advanced_settings_dirty", None)
        if callable(marker):
            marker()
        timer = getattr(self, "_components_settings_save_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(300)
            timer.timeout.connect(self._flush_settings_save_from_components)
            self._components_settings_save_timer = timer
        timer.start()

    def _flush_settings_save_from_components(self) -> None:
        page = self.pages.widget(2) if self.pages.count() > 2 else None
        if page is None:
            return
        try:
            self._save_settings_page(page)
        except Exception as error:
            self.context.logging.log("error", "settings_save_failed", error=str(error))

    def _components_settings_ctrl(self) -> dict | None:
        ctrl = getattr(self, "_components_settings_ctrl_dict", None)
        if isinstance(ctrl, dict):
            return ctrl
        pages = getattr(self, "_advanced_pages", None)
        if not isinstance(pages, dict):
            return None
        for key in ("zapret", "dns", "proxy", "components"):
            entry = pages.get(key)
            if entry and isinstance(entry, (list, tuple)) and len(entry) > 1 and isinstance(entry[1], dict):
                return entry[1]
        return None

    def _build_zapret_card_settings(self, layout: QVBoxLayout, ctrl: dict) -> None:
        settings = self.context.settings.get()
        ipset_current = self._current_settings_value(ctrl, "ipset_mode", settings.zapret_ipset_mode)
        layout.addWidget(QLabel(self._t("IPSet mode")))
        layout.addWidget(
            self._settings_segment(
                [("loaded", "loaded"), ("none", "none"), ("any", "any")],
                ipset_current,
                "ipset_mode",
                ctrl,
            )
        )
        game_items = [
            (self._t("disabled"), "disabled"),
            (self._t("tcp + udp"), "tcpudp"),
            (self._t("tcp only"), "tcp"),
            (self._t("udp only"), "udp"),
        ]
        layout.addWidget(QLabel(self._t("Gaming mode")))
        layout.addWidget(
            self._settings_segment(
                game_items,
                self._current_settings_value(ctrl, "gaming_mode", settings.zapret_game_filter_mode),
                "gaming_mode",
                ctrl,
            )
        )
        udp_excl = QLineEdit()
        udp_excl.setText(str(self._current_settings_value(ctrl, "udp_exclude", settings.zapret_udp_exclude_ports or "") or ""))
        ctrl["udp_exclude"] = udp_excl
        layout.addWidget(QLabel(self._t("Exclude UDP ports")))
        layout.addWidget(udp_excl)
        quic_cb = QCheckBox(self._t("Block QUIC (UDP 443)"))
        quic_cb.setChecked(bool(self._current_settings_value(ctrl, "block_quic", settings.zapret_block_quic)))
        ctrl["block_quic"] = quic_cb
        layout.addWidget(quic_cb)

        ws_label = QLabel(self._t("Youtube WS"))
        ws_hint_text = self._t(
            "Trades a little speed for stable YouTube video buffering. "
            "Enabled by default upstream (zapret-discord-youtube 2.0.0); "
            "with it disabled some videos may stop loading."
        )
        ws_label.setToolTip(ws_hint_text)
        ws_combo = ClickSelectComboBox()
        ws_combo.setObjectName("YoutubeWsModeCombo")
        for label, value in (
            (self._t("Выключен", "Disabled"), "disabled"),
            (self._t("WS Fake"), "ws-fake"),
            (self._t("WS Disorder"), "ws-disorder"),
            (self._t("WS Disorder 2"), "ws-disorder2"),
        ):
            ws_combo.addItem(label, value)
        ws_current = str(self._current_settings_value(ctrl, "youtube_ws_mode", settings.youtube_ws_mode) or "")
        ws_index = ws_combo.findData(ws_current)
        ws_combo.setCurrentIndex(ws_index if ws_index >= 0 else ws_combo.findData("ws-disorder"))
        ws_combo.setToolTip(ws_hint_text)
        ctrl["youtube_ws_mode"] = ws_combo
        layout.addWidget(ws_label)
        layout.addWidget(ws_combo)
        ws_hint = QLabel(ws_hint_text)
        ws_hint.setProperty("class", "muted")
        ws_hint.setWordWrap(True)
        layout.addWidget(ws_hint)
        self._wire_component_settings_widgets(ctrl["ipset_mode"], ctrl["gaming_mode"], udp_excl, quic_cb, ws_combo)

    def _build_tg_card_settings(self, layout: QVBoxLayout, ctrl: dict) -> None:
        settings = self.context.settings.get()
        tg_host = QLineEdit()
        tg_host.setText(str(self._current_settings_value(ctrl, "tg_host", settings.tg_proxy_host or "") or ""))
        ctrl["tg_host"] = tg_host
        layout.addWidget(QLabel(self._t("Host")))
        layout.addWidget(tg_host)
        tg_port = QLineEdit()
        tg_port.setText(str(self._current_settings_value(ctrl, "tg_port", settings.tg_proxy_port or "") or ""))
        ctrl["tg_port"] = tg_port
        layout.addWidget(QLabel(self._t("Port")))
        layout.addWidget(tg_port)
        tg_secret = QLineEdit()
        tg_secret.setText(str(self._current_settings_value(ctrl, "tg_secret", settings.tg_proxy_secret or "") or ""))
        ctrl["tg_secret"] = tg_secret
        layout.addWidget(QLabel(self._t("Secret")))
        layout.addWidget(tg_secret)
        tg_media_items = [
            (self._t("Default"), "default"),
            (self._t("Media fix"), "media_fix"),
            (self._t("No DC override"), "empty"),
        ]
        layout.addWidget(QLabel(self._t("Media mode")))
        layout.addWidget(
            self._settings_segment(
                tg_media_items,
                self._current_settings_value(ctrl, "tg_media_mode", settings.tg_proxy_media_mode),
                "tg_media_mode",
                ctrl,
            )
        )
        tg_dc = QTextEdit()
        tg_dc.setFixedHeight(72)
        tg_dc.setText(str(self._current_settings_value(ctrl, "tg_dc", settings.tg_proxy_dc_ip or "") or ""))
        ctrl["tg_dc"] = tg_dc
        layout.addWidget(QLabel(self._t("DC -> IP")))
        layout.addWidget(tg_dc)
        tg_cf_cb = QCheckBox(self._t("Cloudflare fallback"))
        tg_cf_cb.setChecked(bool(self._current_settings_value(ctrl, "tg_cfproxy", settings.tg_proxy_cfproxy_enabled)))
        ctrl["tg_cfproxy"] = tg_cf_cb
        layout.addWidget(tg_cf_cb)
        tg_cf_prio_cb = QCheckBox(self._t("Try Cloudflare first"))
        tg_cf_prio_cb.setChecked(bool(self._current_settings_value(ctrl, "tg_cfproxy_priority", settings.tg_proxy_cfproxy_priority)))
        ctrl["tg_cfproxy_priority"] = tg_cf_prio_cb
        layout.addWidget(tg_cf_prio_cb)
        tg_cf_domain = QLineEdit()
        tg_cf_domain.setText(str(self._current_settings_value(ctrl, "tg_cf_domain", settings.tg_proxy_cfproxy_domain or "") or ""))
        ctrl["tg_cf_domain"] = tg_cf_domain
        layout.addWidget(QLabel(self._t("CF domain")))
        layout.addWidget(tg_cf_domain)
        tg_fake_tls = QLineEdit()
        tg_fake_tls.setText(str(self._current_settings_value(ctrl, "tg_fake_tls", settings.tg_proxy_fake_tls_domain or "") or ""))
        ctrl["tg_fake_tls"] = tg_fake_tls
        layout.addWidget(QLabel(self._t("Fake TLS domain")))
        layout.addWidget(tg_fake_tls)
        tg_buf = QLineEdit()
        tg_buf.setText(str(self._current_settings_value(ctrl, "tg_buf", settings.tg_proxy_buf_kb or "") or ""))
        ctrl["tg_buf"] = tg_buf
        layout.addWidget(QLabel(self._t("Buffer, KB")))
        layout.addWidget(tg_buf)
        tg_pool = QLineEdit()
        tg_pool.setText(str(self._current_settings_value(ctrl, "tg_pool", settings.tg_proxy_pool_size or "") or ""))
        ctrl["tg_pool"] = tg_pool
        layout.addWidget(QLabel(self._t("Pool size")))
        layout.addWidget(tg_pool)

        media_grp = ctrl["tg_media_mode"]

        def _apply_tg_media_preset(btn_id: int) -> None:
            btn = media_grp.button(btn_id)
            if btn is None:
                return
            mode = str(getattr(btn, "_seg_value", "default"))
            if mode == "media_fix":
                tg_dc.setPlainText("4:149.154.167.220")
            elif mode == "empty":
                tg_dc.setPlainText("")
            else:
                tg_dc.setPlainText("2:149.154.167.220\n4:149.154.167.220")

        media_grp.idClicked.connect(_apply_tg_media_preset)

        tune_row = QWidget()
        tune_row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        tune_layout = QHBoxLayout(tune_row)
        tune_layout.setContentsMargins(0, 8, 0, 0)
        tune_layout.setSpacing(8)
        tune_fast_btn = QPushButton(self._t("Быстрый подбор моста [Beta]", "Pick bridge fast [Beta]"))
        tune_fast_btn.setProperty("class", "primary")
        tune_fast_btn.setMinimumHeight(36)
        tune_fast_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        tune_fast_btn.clicked.connect(lambda: self._start_tg_proxy_tuning_from_settings("fast"))
        tune_layout.addWidget(tune_fast_btn, 1)
        tune_full_btn = QPushButton(self._t("Полный подбор [Beta]", "Pick best settings [Beta]"))
        tune_full_btn.setProperty("class", "primary")
        tune_full_btn.setMinimumHeight(36)
        tune_full_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        tune_full_btn.clicked.connect(lambda: self._start_tg_proxy_tuning_from_settings("full"))
        tune_layout.addWidget(tune_full_btn, 1)
        layout.addWidget(tune_row)

        self._wire_component_settings_widgets(
            ctrl["tg_media_mode"],
            tg_host,
            tg_port,
            tg_secret,
            tg_dc,
            tg_cf_cb,
            tg_cf_prio_cb,
            tg_cf_domain,
            tg_fake_tls,
            tg_buf,
            tg_pool,
        )

    def _build_files_settings_page(self) -> tuple[QWidget, dict]:
        return self._build_files_page(), {}

    def _build_logs_settings_page(self) -> tuple[QWidget, dict]:
        return self._build_logs_page(), {}

    # ── Advanced Settings window ──────────────────────────────────────────────

    def _advanced_settings_labels(self) -> dict[str, str]:
        return {
            "zapret": self._t("Zapret", "Zapret"),
            "dns": self._t("DNS", "DNS"),
            "proxy": self._t("TG Proxy", "TG Proxy"),
            "routing": self._t("Маршрутизация и каталог", "Routing & Catalog"),
            "system": self._t("Система", "System"),
            "updates": self._t("Обновления и бэкапы", "Updates & Backups"),
            "diagnostics": self._t("Диагностика", "Diagnostics"),
            "files": self._t("Файлы и hosts", "Files & Hosts"),
            "logs": self._t("Логи", "Logs"),
        }

    def _build_advanced_settings_window(self) -> None:
        labels = self._advanced_settings_labels()
        pages: list[tuple[str, str, QWidget]] = []
        self._advanced_pages: dict[str, tuple[QWidget, dict]] = {}
        self._component_group_layouts = {}
        self._component_group_pages = {}
        self._component_group_scrolls = {}
        self._components_settings_ctrl_dict = {}
        if getattr(self, "components_list", None) is None:
            self.components_list = QListWidget()
            self.components_list.hide()
        for key in ("zapret", "dns", "proxy"):
            try:
                group_page, _group_inner = self._build_components_group_page(key)
                pages.append((key, labels[key], group_page))
                self._advanced_pages[key] = (group_page, self._components_settings_ctrl_dict)
            except Exception as error:  # noqa: BLE001
                self.context.logging.log("error", "advanced_components_page_failed", key=key, error=str(error))
        try:
            routing_page, routing_ctrl = self._build_routing_settings_page()
            pages.append(("routing", labels["routing"], routing_page))
            self._advanced_pages["routing"] = (routing_page, routing_ctrl if isinstance(routing_ctrl, dict) else {})
        except Exception as error:  # noqa: BLE001
            self.context.logging.log("error", "advanced_routing_page_failed", error=str(error))
        try:
            pages.append(("system", labels["system"], self._build_advanced_system_page()))
        except Exception as error:  # noqa: BLE001
            self.context.logging.log("error", "advanced_system_page_failed", error=str(error))
        try:
            pages.append(("updates", labels["updates"], self._build_advanced_updates_page()))
        except Exception as error:  # noqa: BLE001
            self.context.logging.log("error", "advanced_updates_page_failed", error=str(error))
        try:
            pages.append(("diagnostics", labels["diagnostics"], self._build_advanced_diagnostics_page()))
        except Exception as error:  # noqa: BLE001
            self.context.logging.log("error", "advanced_diagnostics_page_failed", error=str(error))
        try:
            files_page, files_ctrl = self._build_files_settings_page()
            pages.append(("files", labels["files"], files_page))
            self._advanced_pages["files"] = (files_page, files_ctrl if isinstance(files_ctrl, dict) else {})
        except Exception as error:  # noqa: BLE001
            self.context.logging.log("error", "advanced_files_page_failed", error=str(error))
        try:
            logs_page, logs_ctrl = self._build_logs_settings_page()
            pages.append(("logs", labels["logs"], logs_page))
            self._advanced_pages["logs"] = (logs_page, logs_ctrl if isinstance(logs_ctrl, dict) else {})
        except Exception as error:  # noqa: BLE001
            self.context.logging.log("error", "advanced_logs_page_failed", error=str(error))
        title = self._t("Расширенные настройки — Zapret Zen", "Advanced Settings — Zapret Zen")
        self._advanced_settings_window = AdvancedSettingsWindow(
            self,
            title,
            pages,
            on_close=self._save_advanced_window_geometry,
            on_page_changed=self._on_advanced_settings_page_changed,
        )
        window = self._advanced_settings_window
        window.set_save_text(self._t("Сохранить", "Save"))
        window.set_save_handler(self._save_advanced_settings)
        self._wire_advanced_settings_dirty_tracking(window)
        window.clear_dirty()
        self._apply_advanced_window_appearance()
        window.hide()

    def _mark_advanced_settings_dirty(self) -> None:
        window = getattr(self, "_advanced_settings_window", None)
        if window is not None:
            try:
                window.mark_dirty()
            except Exception:
                pass

    def _save_advanced_settings(self) -> bool:
        timer = getattr(self, "_components_settings_save_timer", None)
        if isinstance(timer, QTimer) and timer.isActive():
            timer.stop()
        try:
            self._flush_routing_save()
        except Exception:
            pass
        page = self.pages.widget(2) if hasattr(self, "pages") and self.pages.count() > 2 else None
        if page is not None:
            try:
                self._save_settings_page(page)
            except Exception as error:
                self.context.logging.log("error", "advanced_settings_save_failed", error=str(error))
        try:
            self._save_routing_controls()
        except Exception:
            pass
        return True

    def _wire_advanced_settings_dirty_tracking(self, window: AdvancedSettingsWindow) -> None:
        save_button = getattr(window, "save_button", None)
        for widget in window.findChildren(QLineEdit):
            widget.textEdited.connect(self._mark_advanced_settings_dirty)
        for widget in window.findChildren(QTextEdit):
            if widget.isReadOnly():
                continue
            widget.textChanged.connect(self._mark_advanced_settings_dirty)
        for widget in window.findChildren(QCheckBox):
            widget.clicked.connect(lambda _checked=False: self._mark_advanced_settings_dirty())
        for widget in window.findChildren(QComboBox):
            widget.activated.connect(lambda _index=0: self._mark_advanced_settings_dirty())
        for widget in window.findChildren(QSlider):
            widget.actionTriggered.connect(lambda _action=0: self._mark_advanced_settings_dirty())
        for widget in window.findChildren(QSpinBox):
            widget.valueChanged.connect(
                lambda _value=0: (
                    None
                    if getattr(self, "_routing_controls_loading", False)
                    else self._mark_advanced_settings_dirty()
                )
            )
        for widget in window.findChildren(QPushButton):
            if widget is save_button:
                continue
            if widget.isCheckable():
                widget.clicked.connect(lambda _checked=False: self._mark_advanced_settings_dirty())

    def _apply_advanced_window_appearance(self) -> None:
        window = getattr(self, "_advanced_settings_window", None)
        if window is None:
            return
        settings = self.context.settings.get()
        try:
            window.apply_appearance(
                theme=resolve_theme(str(settings.theme or "system")),
                accent_color=str(settings.accent_color or DEFAULT_ACCENT),
                stylesheet=str(getattr(self, "_theme_base_css", "") or ""),
            )
        except Exception:
            pass

    def _on_advanced_settings_page_changed(self, key: str) -> None:
        if key in {"zapret", "dns", "proxy"}:
            try:
                self._refresh_components_for_settings()
            except Exception:
                pass
        elif key == "routing":
            try:
                self._refresh_routing_page()
                self._load_routing_controls()
            except Exception:
                pass
        elif key in {"files", "logs"}:
            try:
                if key == "logs":
                    self._set_logs_live_enabled(True)
                self._request_page_refresh(key)
            except Exception:
                pass
        else:
            try:
                self._set_logs_live_enabled(False)
            except Exception:
                pass

    def _open_advanced_settings_window(self) -> None:
        window = getattr(self, "_advanced_settings_window", None)
        if window is None:
            self._build_advanced_settings_window()
            window = getattr(self, "_advanced_settings_window", None)
        if window is None:
            return
        try:
            raw = str(self.context.settings.get().advanced_window_geometry or "")
            if raw:
                window.restoreGeometry(QByteArray.fromBase64(raw.encode("ascii")))
        except Exception:
            pass
        self._apply_advanced_window_appearance()
        window.show()
        window.raise_()
        window.activateWindow()
        if window.current_key in {"zapret", "dns", "proxy"}:
            try:
                self._refresh_components_for_settings()
            except Exception:
                pass
        elif window.current_key == "routing":
            try:
                self._refresh_routing_page()
                self._load_routing_controls()
            except Exception:
                pass

    def _save_advanced_window_geometry(self) -> None:
        window = getattr(self, "_advanced_settings_window", None)
        if window is None:
            return
        try:
            data = bytes(window.saveGeometry().toBase64()).decode("ascii")
            if data and data != str(self.context.settings.get().advanced_window_geometry or ""):
                self.context.settings.update(advanced_window_geometry=data)
        except Exception:
            pass

    def _advanced_page_shell(self, title_text: str) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(12)
        title = QLabel(title_text)
        title.setProperty("class", "title")
        root.addWidget(title)
        return page, root

    def _advanced_tool_button(self, layout: QVBoxLayout, text: str, slot) -> QPushButton:
        btn = QPushButton(text)
        btn.setMinimumHeight(34)
        btn.clicked.connect(slot)
        layout.addWidget(btn)
        return btn

    def _build_advanced_diagnostics_page(self) -> QWidget:
        page, layout = self._advanced_page_shell(self._t("Диагностика", "Diagnostics"))
        self._advanced_tool_button(layout, self._t("Find best configuration"), self._run_general_tests_popup)
        self._advanced_tool_button(layout, self._t("Умный автоподбор", "Smart auto-select"), self._run_smart_autoselect_popup)
        self._advanced_tool_button(layout, self._t("Find best settings"), self._run_settings_diagnostics_popup)
        self._advanced_tool_button(layout, self._t("Run diagnostics"), self._run_diagnostics_popup)
        layout.addStretch(1)
        return page

    def _build_advanced_updates_page(self) -> QWidget:
        page, layout = self._advanced_page_shell(self._t("Обновления и бэкапы", "Updates & Backups"))
        self._advanced_tool_button(layout, self._t("Check updates"), self._check_updates_popup)
        self._advanced_tool_button(layout, self._t("Install from file"), self._update_from_file)
        self._advanced_tool_button(layout, self._t("Откат к бэкапу", "Rollback to backup"), self._show_rollback_backup_dialog)
        self._advanced_tool_button(layout, self._t("Менеджер обновлений", "Update Manager"), self._show_update_manager)
        layout.addStretch(1)
        return page

    def _build_advanced_system_page(self) -> QWidget:
        page, layout = self._advanced_page_shell(self._t("Система", "System"))
        status = QLabel("")
        status.setProperty("class", "muted")
        status.setWordWrap(True)
        self._advanced_system_status_label = status

        def _hide_advanced_window() -> None:
            window = getattr(self, "_advanced_settings_window", None)
            if window is not None:
                try:
                    self._save_advanced_window_geometry()
                    window.hide()
                except Exception:
                    pass

        def _run(action, success_text: str) -> None:
            try:
                action()
                status.setText(success_text)
            except Exception as error:
                status.setText(str(error))

        self._advanced_tool_button(
            layout,
            self._t("Rebuild merged", "Rebuild merged"),
            lambda: _run(self._rebuild_runtime, self._t("Пересборка запущена", "Rebuild started")),
        )
        self._advanced_tool_button(
            layout,
            self._t("Refresh all", "Refresh all"),
            lambda: _run(self._refresh_all_from_advanced, self._t("Обновлено", "Refreshed")),
        )
        self._advanced_tool_button(
            layout,
            self._t("Вернуть стандартный размер окна", "Reset window size"),
            lambda: _run(self._reset_window_size, self._t("Размер окна сброшен", "Window size reset")),
        )

        def _configure_again() -> None:
            _hide_advanced_window()
            try:
                self._restart_onboarding_from_settings()
            except Exception as error:
                self._show_error(self._t("Система", "System"), str(error))

        restart_btn = QPushButton(self._t("Configure again", "Configure again"))
        restart_btn.setObjectName("RestartOnboardingButton")
        restart_btn.setMinimumHeight(38)
        restart_btn.clicked.connect(_configure_again)
        layout.addWidget(restart_btn)

        def _exit_app() -> None:
            _hide_advanced_window()
            try:
                self._exit_application()
            except Exception as error:
                self._show_error(self._t("Система", "System"), str(error))

        self._advanced_tool_button(layout, self._t("Exit", "Exit"), _exit_app)
        layout.addWidget(status)
        credits = QLabel(
            self._t(
                "Данное приложения является fork версией Zapret-Hub от goshkow.",
                "This application is a fork version of Zapret-Hub by goshkow.",
            )
        )
        credits.setProperty("class", "muted")
        credits.setWordWrap(True)
        layout.addWidget(credits)
        layout.addStretch(1)
        return page

    def _refresh_all_from_advanced(self) -> None:
        self.refresh_all()
        try:
            self._refresh_components_for_settings()
        except Exception:
            pass
        try:
            self._refresh_routing_page()
            self._load_routing_controls()
        except Exception:
            pass
        try:
            self._request_page_refresh("logs")
        except Exception:
            pass
        try:
            self._request_page_refresh("files")
        except Exception:
            pass

    # ── Main settings page builder ─────────────────────────────────────────────


    def _settings_tab_labels(self) -> list[str]:
        return [self._t("Приложение", "Application")]

    def _build_settings_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SettingsPage")

        root = QVBoxLayout(page)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._settings_tab_bar = None
        self._settings_stack = None

        # One page only: settings live in the Application page; advanced pages
        # are in the separate Advanced Settings window.
        all_ctrl: dict = {}
        sub_page, sub_ctrl = self._build_app_settings_page()
        all_ctrl.update(sub_ctrl)
        root.addWidget(sub_page, 1)

        page._settings_ctrl = all_ctrl
        self._components_settings_index = -1
        self._routing_settings_index = -1
        self._files_settings_index = -1

        # --- Auto-save connections ---

        def _theme_changed() -> None:
            mode_grp = all_ctrl.get("theme_mode")
            pal_grp = all_ctrl.get("accent_palette")
            mode = ""
            accent = ""
            if isinstance(mode_grp, QButtonGroup):
                checked = mode_grp.checkedButton()
                if checked is not None and hasattr(checked, "_seg_value"):
                    mode = str(checked._seg_value)
            if isinstance(pal_grp, QButtonGroup):
                checked = pal_grp.checkedButton()
                if checked is not None and hasattr(checked, "_palette_value"):
                    accent = str(checked._palette_value)
            if not mode:
                self._theme_busy = False
                return
            current = self.context.settings.get()
            if not accent:
                accent = str(current.accent_color or DEFAULT_ACCENT)
            if mode == str(current.theme) and accent == str(current.accent_color):
                self._theme_busy = False
                return
            self._pending_theme = None
            if getattr(self, '_theme_busy', False):
                self._pending_theme = (mode, accent)
                return
            self._theme_busy = True
            try:
                self.context.settings.update(theme=mode, accent_color=accent)
                self._theme_last_commit = (str(mode), str(accent))
                self._apply_theme()
                QTimer.singleShot(0, _finish_theme_switch)
            except Exception:
                self._theme_busy = False
                raise

        def _finish_theme_switch() -> None:
            self._reload_settings_page()
            QTimer.singleShot(200, self._animate_settings_saved)
            self._theme_busy = False
            pending = getattr(self, '_pending_theme', None)
            if pending is not None:
                self._pending_theme = None
                mode, accent = pending
                current = self.context.settings.get()
                if str(mode) == str(current.theme) and str(accent) == str(current.accent_color):
                    return
                try:
                    self.context.settings.update(theme=str(mode), accent_color=str(accent))
                    self._theme_last_commit = (str(mode), str(accent))
                    self._apply_theme()
                    QTimer.singleShot(0, _finish_theme_switch)
                except Exception:
                    self._theme_busy = False
                    raise

        def _lang_changed() -> None:
            grp = all_ctrl.get("language")
            if isinstance(grp, QButtonGroup):
                checked = grp.checkedButton()
                if checked is not None and hasattr(checked, "_seg_value"):
                    self.context.settings.update(language=str(checked._seg_value))
                    _tr.set_language(str(checked._seg_value))
                    self._retranslate_ui()
                    self._schedule_full_locale_theme_refresh()

        def _ctrl_changed(_=None) -> None:
            self._save_settings_page(page)

        debounce = QTimer(page)
        debounce.setSingleShot(True)
        debounce.setInterval(300)
        debounce.timeout.connect(lambda: self._save_settings_page(page))

        def _schedule_ctrl_save() -> None:
            debounce.stop()
            debounce.start()

        def _make_button_handler(key: str):
            def handler(btn: QAbstractButton) -> None:
                self._save_settings_page(page)
            return handler

        mode_grp = all_ctrl.get("theme_mode")
        if isinstance(mode_grp, QButtonGroup):
            mode_grp.idClicked.connect(_theme_changed)
        pal_grp = all_ctrl.get("accent_palette")
        if isinstance(pal_grp, QButtonGroup):
            pal_grp.idClicked.connect(_theme_changed)
        lang_grp = all_ctrl.get("language")
        if isinstance(lang_grp, QButtonGroup):
            lang_grp.idClicked.connect(_lang_changed)
        for key in ("autostart", "tray", "auto_components", "check_updates", "tray_notifications", "tg_cfproxy", "tg_cfproxy_priority", "discord_rpc"):
            cb = all_ctrl.get(key)
            if isinstance(cb, QCheckBox):
                cb.stateChanged.connect(_ctrl_changed)
        backup_slider = all_ctrl.get("backup_keep")
        if isinstance(backup_slider, QSlider):
            backup_slider.valueChanged.connect(_schedule_ctrl_save)
        for seg_key in ("update_branch", "ipset_mode", "gaming_mode", "tg_media_mode"):
            grp = all_ctrl.get(seg_key)
            if isinstance(grp, QButtonGroup):
                grp.buttonClicked.connect(_make_button_handler(seg_key))
        for key in ("udp_exclude", "tg_host", "tg_port", "tg_secret", "tg_cf_domain", "tg_fake_tls", "tg_buf", "tg_pool"):
            inp = all_ctrl.get(key)
            if isinstance(inp, QLineEdit):
                inp.textChanged.connect(_schedule_ctrl_save)
        tg_dc = all_ctrl.get("tg_dc")
        if isinstance(tg_dc, QTextEdit):
            tg_dc.textChanged.connect(_schedule_ctrl_save)

        return page

    def _showing_components_settings_tab(self) -> bool:
        window = getattr(self, "_advanced_settings_window", None)
        if window is None:
            return False
        try:
            return window.isVisible() and window.current_key in {"zapret", "dns", "proxy"}
        except Exception:
            return False

    def _refresh_components_for_settings(self) -> None:
        try:
            cached = self._page_payload_cache.get("components")
            if isinstance(cached, dict):
                self.refresh_components(cached)
            else:
                self.refresh_components(self._build_components_cached_payload())
        except Exception as error:
            self.context.logging.log("error", "components_settings_prewarm_failed", error=str(error))
            try:
                self.refresh_components({"components": [], "states": []})
            except Exception:
                pass
        self._sync_component_card_layout()
        QTimer.singleShot(0, self._sync_component_card_layout)
        try:
            self._request_page_refresh("components")
        except Exception as error:
            self.context.logging.log("error", "components_settings_refresh_failed", error=str(error))

    def _sync_settings_components_if_visible(self) -> None:
        if not self._showing_components_settings_tab():
            return
        if hasattr(self, "pages") and self.pages.currentIndex() == 2:
            self._sync_component_card_layout()
            QTimer.singleShot(0, self._sync_component_card_layout)
            try:
                self._request_page_refresh("components")
            except Exception:
                pass

    def _reload_settings_page(self) -> None:
        page = self.pages.widget(2) if self.pages.count() > 2 else None
        if page is None:
            return
        ctrl = dict(getattr(page, "_settings_ctrl", {}) or {})
        if not ctrl:
            return
        settings = self.context.settings.get()

        def _set_seg(key: str, value: str) -> None:
            grp = ctrl.get(key)
            if isinstance(grp, QButtonGroup):
                grp.blockSignals(True)
                for btn in grp.buttons():
                    if hasattr(btn, "_seg_value") and str(btn._seg_value) == value:
                        btn.setChecked(True)
                        break
                grp.blockSignals(False)

        current_theme_mode = (
            str(settings.theme)
            if str(settings.theme) in THEME_MODES
            else resolve_theme(str(settings.theme))
        )
        _set_seg("theme_mode", current_theme_mode)
        pal_grp = ctrl.get("accent_palette")
        if isinstance(pal_grp, QButtonGroup):
            pal_grp.blockSignals(True)
            for btn in pal_grp.buttons():
                hex_color = getattr(btn, "_palette_value", "")
                is_selected = hex_color == settings.accent_color
                if is_selected:
                    btn.setChecked(True)
                btn.setStyleSheet(
                    f"QPushButton {{ background: {hex_color}; border-radius: 8px; border: {3 if is_selected else 2}px solid {'white' if is_selected else 'transparent'}; }}"
                    f"QPushButton:hover {{ border: 3px solid white; }}"
                )
            pal_grp.blockSignals(False)
        _set_seg("language", settings.language)
        cb = ctrl.get("autostart")
        if isinstance(cb, QCheckBox):
            cb.setChecked(settings.autostart_windows)
        cb = ctrl.get("tray")
        if isinstance(cb, QCheckBox):
            cb.setChecked(settings.start_in_tray)
        cb = ctrl.get("auto_components")
        if isinstance(cb, QCheckBox):
            cb.setChecked(settings.auto_run_components)
        cb = ctrl.get("check_updates")
        if isinstance(cb, QCheckBox):
            cb.setChecked(settings.auto_update_enabled)
        cb = ctrl.get("check_updates_on_start")
        if isinstance(cb, QCheckBox):
            cb.setChecked(settings.check_updates_on_start)
        slider = ctrl.get("backup_keep")
        if isinstance(slider, QSlider):
            # Не блокируем сигналы: valueChanged обновляет live-подпись размера,
            # а повторное сохранение того же значения безвредно (debounce).
            slider.setValue(max(1, min(5, int(settings.update_backup_keep_count))))
        cb = ctrl.get("tray_notifications")
        if isinstance(cb, QCheckBox):
            cb.setChecked(settings.tray_notifications_enabled)
        _set_seg("update_branch", settings.update_branch)

        tab_bar = page.findChild(_SettingsTabBar, "SettingsTabBar")
        if tab_bar is not None:
            accent_color = QColor(settings.accent_color)
            tab_bar.set_accent(accent_color)

        _set_seg("ipset_mode", settings.zapret_ipset_mode)
        _set_seg("gaming_mode", settings.zapret_game_filter_mode)
        _set_seg("tg_media_mode", settings.tg_proxy_media_mode)
        combo = ctrl.get("youtube_ws_mode")
        if isinstance(combo, QComboBox):
            combo.blockSignals(True)
            ws_index = combo.findData(str(settings.youtube_ws_mode or "ws-disorder"))
            if ws_index >= 0:
                combo.setCurrentIndex(ws_index)
            combo.blockSignals(False)
        inp = ctrl.get("udp_exclude")
        if isinstance(inp, QLineEdit):
            inp.setText(settings.zapret_udp_exclude_ports or "")
        cb = ctrl.get("block_quic")
        if isinstance(cb, QCheckBox):
            cb.setChecked(settings.zapret_block_quic)

        inp = ctrl.get("tg_host")
        if isinstance(inp, QLineEdit):
            inp.setText(settings.tg_proxy_host or "")
        inp = ctrl.get("tg_port")
        if isinstance(inp, QLineEdit):
            inp.setText(str(settings.tg_proxy_port or ""))
        inp = ctrl.get("tg_secret")
        if isinstance(inp, QLineEdit):
            inp.setText(settings.tg_proxy_secret or "")
        inp = ctrl.get("tg_dc")
        if isinstance(inp, QTextEdit):
            inp.setPlainText(settings.tg_proxy_dc_ip or "")
        cb = ctrl.get("tg_cfproxy")
        if isinstance(cb, QCheckBox):
            cb.setChecked(settings.tg_proxy_cfproxy_enabled)
        cb = ctrl.get("tg_cfproxy_priority")
        if isinstance(cb, QCheckBox):
            cb.setChecked(settings.tg_proxy_cfproxy_priority)
        inp = ctrl.get("tg_cf_domain")
        if isinstance(inp, QLineEdit):
            inp.setText(settings.tg_proxy_cfproxy_domain or "")
        inp = ctrl.get("tg_fake_tls")
        if isinstance(inp, QLineEdit):
            inp.setText(settings.tg_proxy_fake_tls_domain or "")
        inp = ctrl.get("tg_buf")
        if isinstance(inp, QLineEdit):
            inp.setText(str(settings.tg_proxy_buf_kb or ""))
        inp = ctrl.get("tg_pool")
        if isinstance(inp, QLineEdit):
            inp.setText(str(settings.tg_proxy_pool_size or ""))

        combo = ctrl.get("dns_preset")
        if isinstance(combo, QComboBox):
            combo.blockSignals(True)
            for i in range(combo.count()):
                if str(combo.itemData(i) or "") == settings.selected_dns_preset:
                    combo.setCurrentIndex(i)
                    break
            combo.blockSignals(False)
        cb = ctrl.get("dns_custom")
        if isinstance(cb, QCheckBox):
            cb.blockSignals(True)
            cb.setChecked(settings.dns_custom_server)
            cb.blockSignals(False)
        inp = ctrl.get("dns_custom_doh")
        if isinstance(inp, QLineEdit):
            inp.blockSignals(True)
            inp.setText(settings.dns_custom_doh or "")
            inp.blockSignals(False)

        for btn in page.findChildren(QPushButton):
            if btn.property("class") == "settingsSegment":
                btn.style().unpolish(btn)
                btn.style().polish(btn)
                btn.update()
        for cb in page.findChildren(QCheckBox):
            cb.style().unpolish(cb)
            cb.style().polish(cb)
            cb.update()

    def _save_settings_page(self, page: QWidget) -> None:
        ctrl = dict(getattr(page, "_settings_ctrl", {}) or {})
        components_ctrl = getattr(self, "_components_settings_ctrl_dict", None)
        if isinstance(components_ctrl, dict):
            ctrl = {
                **{
                    key: value
                    for key, value in components_ctrl.items()
                    if self._qt_object_alive(value)
                },
                **ctrl,
            }
        if not ctrl:
            return
        payload: dict[str, object] = {}

        def _read_seg(key: str) -> str | None:
            grp = ctrl.get(key)
            if not self._qt_object_alive(grp):
                return None
            try:
                if isinstance(grp, QButtonGroup):
                    for btn in grp.buttons():
                        if btn.isChecked() and hasattr(btn, "_seg_value"):
                            return str(btn._seg_value)
            except RuntimeError:
                return None
            return None

        val = _read_seg("language")
        if val:
            payload["language"] = val
        cb = ctrl.get("autostart")
        if isinstance(cb, QCheckBox):
            payload["autostart_windows"] = cb.isChecked()
        cb = ctrl.get("tray")
        if isinstance(cb, QCheckBox):
            payload["start_in_tray"] = cb.isChecked()
        cb = ctrl.get("auto_components")
        if isinstance(cb, QCheckBox):
            payload["auto_run_components"] = cb.isChecked()
        cb = ctrl.get("check_updates")
        if isinstance(cb, QCheckBox):
            payload["auto_update_enabled"] = cb.isChecked()
        cb = ctrl.get("check_updates_on_start")
        if isinstance(cb, QCheckBox):
            payload["check_updates_on_start"] = cb.isChecked()
        slider = ctrl.get("backup_keep")
        if isinstance(slider, QSlider):
            payload["update_backup_keep_count"] = max(1, min(5, int(slider.value())))
        cb = ctrl.get("tray_notifications")
        if isinstance(cb, QCheckBox):
            payload["tray_notifications_enabled"] = cb.isChecked()
        val = _read_seg("update_branch")
        if val:
            payload["update_branch"] = val

        val = _read_seg("ipset_mode")
        if val:
            payload["zapret_ipset_mode"] = val
        val = _read_seg("gaming_mode")
        if val:
            payload["zapret_game_filter_mode"] = val
        inp = ctrl.get("udp_exclude")
        if isinstance(inp, QLineEdit):
            payload["zapret_udp_exclude_ports"] = inp.text()
        cb = ctrl.get("block_quic")
        if isinstance(cb, QCheckBox):
            payload["zapret_block_quic"] = cb.isChecked()
        combo = ctrl.get("youtube_ws_mode")
        if isinstance(combo, QComboBox):
            ws_mode = str(combo.currentData() or "").strip()
            if ws_mode:
                payload["youtube_ws_mode"] = ws_mode

        inp = ctrl.get("tg_host")
        if isinstance(inp, QLineEdit):
            payload["tg_proxy_host"] = inp.text()
        inp = ctrl.get("tg_port")
        if isinstance(inp, QLineEdit):
            payload["tg_proxy_port"] = inp.text()
        inp = ctrl.get("tg_secret")
        if isinstance(inp, QLineEdit):
            payload["tg_proxy_secret"] = inp.text()
        inp = ctrl.get("tg_dc")
        if isinstance(inp, QTextEdit):
            payload["tg_proxy_dc_ip"] = inp.toPlainText()
        cb = ctrl.get("tg_cfproxy")
        if isinstance(cb, QCheckBox):
            payload["tg_proxy_cfproxy_enabled"] = cb.isChecked()
        cb = ctrl.get("tg_cfproxy_priority")
        if isinstance(cb, QCheckBox):
            payload["tg_proxy_cfproxy_priority"] = cb.isChecked()
        inp = ctrl.get("tg_cf_domain")
        if isinstance(inp, QLineEdit):
            payload["tg_proxy_cfproxy_domain"] = inp.text()
        inp = ctrl.get("tg_fake_tls")
        if isinstance(inp, QLineEdit):
            payload["tg_proxy_fake_tls_domain"] = inp.text()
        inp = ctrl.get("tg_buf")
        if isinstance(inp, QLineEdit):
            payload["tg_proxy_buf_kb"] = inp.text()
        inp = ctrl.get("tg_pool")
        if isinstance(inp, QLineEdit):
            payload["tg_proxy_pool_size"] = inp.text()
        val = _read_seg("tg_media_mode")
        if val:
            payload["tg_proxy_media_mode"] = val

        combo = ctrl.get("dns_preset")
        if isinstance(combo, QComboBox):
            payload["selected_dns_preset"] = str(combo.currentData() or "")
        cb = ctrl.get("dns_custom")
        if isinstance(cb, QCheckBox):
            payload["dns_custom_server"] = cb.isChecked()
        inp = ctrl.get("dns_custom_doh")
        if isinstance(inp, QLineEdit):
            payload["dns_custom_doh"] = inp.text()

        cb = ctrl.get("discord_rpc")
        if isinstance(cb, QCheckBox):
            payload["discord_rpc_enabled"] = cb.isChecked()

        before = self.context.settings.get()
        QTimer.singleShot(0, lambda p=payload, b=before: self._apply_settings_payload(b, p))

    def _setup_tray(self) -> None:
        tray_color = self._tray_icon_color()
        self.tray_icon = QSystemTrayIcon(self._runtime_tray_icon(tray_color), self)
        self._tray_icon_signature = self._tray_icon_signature_for(tray_color)
        menu = QMenu(self)
        show_action = QAction(self._t("Open"), self)
        toggle_action = QAction(self._t("Components"), self)
        quit_action = QAction(self._t("Exit"), self)
        show_action.triggered.connect(self._restore_from_tray)
        toggle_action.triggered.connect(self._tray_toggle_master_runtime)
        quit_action.triggered.connect(self._exit_application)
        self._tray_show_action = show_action
        self._tray_toggle_action = toggle_action
        self._tray_quit_action = quit_action
        menu.addAction(show_action)
        menu.addAction(toggle_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.setToolTip("Zapret-Zen")
        self.tray_icon.show()
        self._rebuild_tray_menu()
        self._install_tray_theme_watcher()
        self._taskbar_created_message = self._register_taskbar_created_message()
        QTimer.singleShot(700, lambda: self._refresh_tray_icon(kick=True))

    @staticmethod
    def _register_taskbar_created_message() -> int:
        if not sys.platform.startswith("win"):
            return 0
        try:
            return int(ctypes.windll.user32.RegisterWindowMessageW("TaskbarCreated"))  # type: ignore[attr-defined]
        except Exception:
            return 0

    def _refresh_tray_icon(self, *, kick: bool = False) -> None:
        if getattr(self, "tray_icon", None) is None:
            return
        try:
            color = self._tray_icon_color()
            signature = self._tray_icon_signature_for(color)
            if not kick and signature == getattr(self, "_tray_icon_signature", None):
                return
            self._tray_icon_signature = signature
            self.tray_icon.setIcon(self._runtime_tray_icon(color))
            self.tray_icon.setToolTip("Zapret-Zen")
            if kick:
                self.tray_icon.hide()
            self.tray_icon.show()
        except Exception:
            pass

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._active_emoji_popup is not None and self._active_emoji_popup.isVisible():
            popup_rect = self._active_emoji_popup.geometry()
            if not popup_rect.contains(event.position().toPoint()):
                self._active_emoji_popup.close()
                self._active_emoji_popup = None
                app = QCoreApplication.instance()
                if app is not None:
                    try:
                        app.removeEventFilter(self)
                    except Exception:
                        pass
        if event.button() == Qt.MouseButton.LeftButton:
            edge = self._frameless_edge_at(event.position().toPoint())
            if edge:
                self._begin_resize_from_edge(edge, event.globalPosition().toPoint())
                event.accept()
                return
        if (
            event.button() == Qt.MouseButton.LeftButton
            and event.position().y() <= self._title_bar_height_for_drag()
            and not self.isMaximized()
            and not self.isFullScreen()
        ):
            if self._start_system_window_move():
                event.accept()
                return
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._resize_edge and self._resize_rect is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._apply_frameless_resize(event.globalPosition().toPoint() - self._resize_origin)
            event.accept()
            return
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        if not event.buttons() & Qt.MouseButton.LeftButton:
            # Курсоры ресайза для резервного режима: при работающем
            # нативном hit-test этих событий у краёв нет вовсе и курсор
            # рисует Windows сама.
            edge = self._frameless_edge_at(event.position().toPoint())
            if edge:
                self.setCursor(self._frameless_edge_cursor(edge))
            elif self.cursor().shape() in (
                Qt.CursorShape.SizeHorCursor,
                Qt.CursorShape.SizeVerCursor,
                Qt.CursorShape.SizeFDiagCursor,
                Qt.CursorShape.SizeBDiagCursor,
            ):
                self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._resize_edge or self._manual_resize_active:
            self._finish_manual_resize()
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Print:
            super().keyPressEvent(event)
            return
        super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._flush_routing_save()
        if self._window_fade_pending_action is not None:
            event.ignore()
            return
        if self._general_test_running:
            self._cancel_general_tests()
        if not self._force_exit:
            if self._should_background_on_close():
                event.ignore()
                self._animate_window_fade(showing=False, action="tray")
                self._notify_background_if_needed()
                return
            event.ignore()
            self._begin_fast_exit()
            return
        event.accept()
        super().closeEvent(event)

    def _start_system_window_move(self) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        if self.isMaximized() or self.isFullScreen():
            return False
        handle = self.windowHandle()
        if handle is None:
            return False
        try:
            return bool(handle.startSystemMove())
        except Exception:
            return False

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

    def _begin_resize_from_edge(self, edge: str, global_pos: QPoint) -> None:
        if self.isMaximized() or self.isFullScreen():
            return
        self._finish_manual_resize()
        if self._start_system_resize(edge):
            return
        self._resize_edge = edge
        self._resize_origin = QPoint(global_pos)
        self._resize_rect = QRect(self.geometry())
        self._manual_resize_active = True

    def _update_manual_resize(self, global_pos: QPoint) -> None:
        if not self._resize_edge or self._resize_rect is None:
            return
        self._apply_frameless_resize(global_pos - self._resize_origin)

    def _finish_manual_resize(self) -> None:
        self._resize_edge = ""
        self._resize_rect = None
        self._manual_resize_active = False

    def _setup_frameless_resize_handles(self) -> None:
        if not sys.platform.startswith("linux"):
            return
        if getattr(self, "_linux_de_corner_radius", 0) <= 0:
            return
        if self._resize_handles:
            return
        for edge in ("l", "r", "t", "b", "tl", "tr", "bl", "br"):
            handle = FramelessResizeHandle(self, edge, self._frameless_edge_cursor(edge))
            handle.setObjectName(f"FramelessResizeHandle_{edge}")
            handle.show()
            self._resize_handles[edge] = handle
        self._position_resize_handles()

    def _position_resize_handles(self) -> None:
        handles = getattr(self, "_resize_handles", None)
        if not handles:
            return
        width, height = self.width(), self.height()
        if width <= 0 or height <= 0:
            return
        border = max(4, int(self._FRAMELESS_RESIZE_BORDER))
        corner = min(border * 2, max(1, width // 3), max(1, height // 3))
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
        visible = (
            self.isVisible()
            and not self.isMinimized()
            and not self.isMaximized()
            and not self.isFullScreen()
        )
        for edge, handle in handles.items():
            handle.setGeometry(rects.get(edge, QRect()))
            if visible:
                handle.show()
                handle.raise_()
            else:
                handle.hide()

    def _install_linux_titlebar_drag_filter(self) -> None:
        if not sys.platform.startswith("linux"):
            return
        bar = self._title_bar
        if bar is None:
            return
        candidates = [bar, *bar.findChildren(QWidget)]
        for widget in candidates:
            if isinstance(widget, QAbstractButton):
                continue
            if any(widget is existing for existing in self._title_bar_drag_targets):
                continue
            widget.installEventFilter(self)
            self._title_bar_drag_targets.append(widget)

    def _handle_linux_titlebar_drag_press(self, watched: QObject, event: QEvent) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        if event.type() != QEvent.Type.MouseButtonPress:
            return False
        if not isinstance(event, QMouseEvent) or not isinstance(watched, QWidget):
            return False
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        if not self._title_bar_drag_targets:
            return False
        if not any(watched is target for target in self._title_bar_drag_targets):
            return False
        if watched.window() is not self:
            return False
        if not self.isVisible() or self.isMinimized():
            return False
        if self.isMaximized() or self.isFullScreen():
            return False
        pos = self.mapFromGlobal(event.globalPosition().toPoint())
        if pos.y() > self._title_bar_height_for_drag():
            return False
        if self._frameless_edge_at(pos):
            return False
        widget = watched
        while widget is not None and widget is not self:
            if isinstance(widget, QAbstractButton):
                return False
            widget = widget.parentWidget()
        if self._start_system_window_move():
            event.accept()
            return True
        return False

    def _frameless_edge_at(self, pos: QPoint) -> str:
        """Зона изменения размера у края окна (логические пиксели).

        Резервный, Qt-уровневый путь ресайза: работает, когда нативный
        WM_NCHITTEST не отработал и Qt получил обычные мышиные события.
        Возвращает комбинацию букв "l"/"r"/"t"/"b" или "".
        """
        if self.isMinimized():
            return ""
        border = self._FRAMELESS_RESIZE_BORDER
        x, y = pos.x(), pos.y()
        on_left = x <= border
        on_right = x >= self.width() - border
        on_top = y <= border
        on_bottom = y >= self.height() - border
        if on_top and on_left:
            return "tl"
        if on_top and on_right:
            return "tr"
        if on_left and on_bottom:
            return "bl"
        if on_right and on_bottom:
            return "br"
        if on_left:
            return "l"
        if on_right:
            return "r"
        if on_top:
            return "t"
        if on_bottom:
            return "b"
        return ""

    @staticmethod
    def _frameless_edge_cursor(edge: str):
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

    def _apply_frameless_resize(self, delta: QPoint) -> None:
        """Применяет перетаскивание края/угла к геометрии окна."""
        start = self._resize_rect
        if start is None:
            return
        edge = self._resize_edge
        left, top = start.x(), start.y()
        right = left + start.width()   # правая/нижняя границы — исключающие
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

    def _ensure_frameless_resize_style(self) -> None:
        """Включает WS_THICKFRAME для безрамочного окна.

        Без этого стиля Windows не запускает цикл изменения размера, когда
        WM_NCHITTEST возвращает HTLEFT/HTRIGHT/HTTOP/... — перетаскивание
        за края молча игнорируется. Вызывается при каждом применении маски
        (бит ставится один раз и дальше просто проверяется).
        """
        if sys.platform != "win32":
            return
        try:
            from ctypes import wintypes as _wt

            hwnd = int(self.winId())
            if not hwnd or not ctypes.windll.user32.IsWindow(_wt.HWND(hwnd)):
                return
            user32 = ctypes.windll.user32
            gwl_style = -16
            ws_thickframe = 0x00040000
            is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
            getter = user32.GetWindowLongPtrW if is_64 else user32.GetWindowLongW
            setter = user32.SetWindowLongPtrW if is_64 else user32.SetWindowLongW
            getter.argtypes = (_wt.HWND, ctypes.c_int)
            getter.restype = ctypes.c_ssize_t
            setter.argtypes = (_wt.HWND, ctypes.c_int, ctypes.c_ssize_t)
            setter.restype = ctypes.c_ssize_t
            style = int(getter(_wt.HWND(hwnd), gwl_style))
            if style & ws_thickframe:
                return
            setter(_wt.HWND(hwnd), gwl_style, style | ws_thickframe)
            swp_flags = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED
            user32.SetWindowPos(_wt.HWND(hwnd), _wt.HWND(0), 0, 0, 0, 0, swp_flags)
            _startup_trace("MainWindow: WS_THICKFRAME enabled (frameless resize)")
        except Exception as error:
            _startup_trace(f"MainWindow: WS_THICKFRAME setup failed: {error!r}")

    def _frameless_hit_test(self, hwnd: int, lparam: int) -> int:
        """WM_NCHITTEST: зоны изменения размера у безрамочного окна.

        Возвращает HT*-коды (10..17) для краёв/углов в пределах ~6px
        физических пикселей, 0 — если попадание обычное (клиентская
        область, тогда работает штатная логика перетаскивания заголовка).
        Координаты из lParam и прямоугольник окна берутся в физических
        пикселях, поэтому HiDPI учитывается только при масштабировании
        толщины рамки.
        """
        from ctypes import wintypes

        try:
            rect = wintypes.RECT()
            if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
                return 0
            lp = int(lparam)
            x = lp & 0xFFFF
            if x >= 0x8000:
                x -= 0x10000
            y = (lp >> 16) & 0xFFFF
            if y >= 0x8000:
                y -= 0x10000
            left = int(rect.left)
            top = int(rect.top)
            width = int(rect.right) - left
            height = int(rect.bottom) - top
            if width <= 0 or height <= 0:
                return 0
            lx = x - left
            ly = y - top
            try:
                dpr = float(self.devicePixelRatioF())
            except Exception:
                dpr = 1.0
            border = max(4, int(round(6.0 * dpr)))
            on_left = lx <= border
            on_right = lx >= width - border
            on_top = ly <= border
            on_bottom = ly >= height - border
            # Константы winuser.h (проверено эмпирически: система читает
            # WM_NCHITTEST как есть и пускает цикл ресайза по формуле
            # WMSZ = HT - 9): HTLEFT=10 HTRIGHT=11 HTTOP=12 HTTOPLEFT=13
            # HTTOPRIGHT=14 HTBOTTOM=15 HTBOTTOMLEFT=16 HTBOTTOMRIGHT=17.
            # Раньше для TL/TR/BOTTOM стояли 14/15/13: система видела
            # HTTOPRIGHT/HTBOTTOM/HTTOPLEFT — нижний край двигал верхний
            # левый угол, а углы «инвертировались» при перетаскивании.
            if on_top and on_left:
                return 13  # HTTOPLEFT
            if on_top and on_right:
                return 14  # HTTOPRIGHT
            if on_bottom and on_left:
                return 16  # HTBOTTOMLEFT
            if on_bottom and on_right:
                return 17  # HTBOTTOMRIGHT
            if on_left:
                return 10  # HTLEFT
            if on_right:
                return 11  # HTRIGHT
            if on_top:
                return 12  # HTTOP
            if on_bottom:
                return 15  # HTBOTTOM
        except Exception:
            return 0
        return 0

    def nativeEvent(self, eventType: QByteArray, message: int) -> tuple[bool, int]:
        if sys.platform.startswith("win"):
            try:
                msg = ctypes.wintypes.MSG.from_address(int(message))  # type: ignore[attr-defined]
                message_id = int(msg.message)
                if message_id == 0x0231:
                    # WM_ENTERSIZEMOVE: нативный цикл ресайза начался —
                    # тяжёлые отложенные обновления страниц придерживаем.
                    self._in_native_resize = True
                elif message_id == 0x0232:
                    # WM_EXITSIZEMOVE: цикл ресайза завершён — выполняем
                    # накопленные обновления страниц один раз.
                    self._in_native_resize = False
                    if getattr(self, "_pending_resize_refreshes", None):
                        self._schedule_resize_refresh_flush()
                if message_id == 0x0084 and not self.isMinimized():
                    # WM_NCHITTEST: родные рамки изменения размера для
                    # безрамочного окна (курсоры и поведение как у обычного
                    # окна Windows, включая углы; минимум окна соблюдается
                    # через WM_GETMINMAXINFO).
                    # NB: поле MSG называется hWnd (с большой W) — msg.hwnd
                    # бросает AttributeError, который раньше глотался ниже.
                    hit = self._frameless_hit_test(int(msg.hWnd), int(msg.lParam))
                    if hit:
                        return True, hit
                taskbar_id = getattr(self, "_taskbar_created_message", 0)
                if taskbar_id and int(msg.message) == int(taskbar_id):
                    QTimer.singleShot(0, lambda: self._refresh_tray_icon(kick=True))
                wm_powerbroadcast = 0x0218
                pbt_apmsuspend = 0x0004
                pbt_apmresumeautomatic = 0x0012
                pbt_apmresumesuspend = 0x0007
                if int(msg.message) == wm_powerbroadcast:
                    if int(msg.wParam) == pbt_apmsuspend:
                        QTimer.singleShot(0, self._handle_system_suspend)
                    elif int(msg.wParam) in {pbt_apmresumeautomatic, pbt_apmresumesuspend}:
                        QTimer.singleShot(1200, self._handle_system_resume)
            except Exception as error:
                _startup_trace(f"MainWindow: nativeEvent error: {error!r}")
        return super().nativeEvent(eventType, message)

    def _handle_system_suspend(self) -> None:
        if self._resume_restart_pending:
            return
        running_ids: list[str] = []
        try:
            states = self._component_states()
            components = self._component_defs()
            for component_id, component in components.items():
                state = states.get(component_id)
                if getattr(component, "enabled", False) and state is not None and getattr(state, "status", "") == "running":
                    running_ids.append(component_id)
        except Exception:
            running_ids = []
        self._resume_component_ids = list(running_ids)
        self._resume_restart_pending = bool(running_ids)
        for component_id in running_ids:
            try:
                self._submit_backend_task(
                    "stop_component", {"component_id": component_id}
                )
            except Exception:
                continue
        if running_ids:
            self._mark_dirty("dashboard", "components", "tray")

    def _handle_system_resume(self) -> None:
        self._refresh_tray_icon()
        if not self._resume_restart_pending:
            return
        restart_ids = list(self._resume_component_ids)
        self._resume_component_ids = []
        self._resume_restart_pending = False
        if not restart_ids:
            return
        for component_id in restart_ids:
            try:
                self._submit_backend_task(
                    "start_component", {"component_id": component_id}
                )
            except Exception:
                continue
        self._mark_dirty("dashboard", "components", "tray")

    def _restore_from_tray(self) -> None:
        self._sync_window_icon()
        self._refresh_tray_icon()
        if self._window_opacity_animation is not None:
            self._window_opacity_animation.stop()
        self._window_fade_pending_action = None
        self._skip_next_show_fade = True
        self._skip_next_show_focus = False
        _set_window_opacity(self, 1.0)
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self._schedule_post_show_sync()
        QTimer.singleShot(0, lambda: _bring_widget_to_front(self))

    def _tray_toggle_master_runtime(self) -> None:
        if self._toggle_in_progress:
            return
        self._toggle_master_runtime()

    def start_enabled_components_async(self, *, autostart_only: bool = False, _attempt: int = 0) -> None:
        if self._toggle_in_progress:
            if _attempt < 30:
                self.context.logging.log("info", "start_enabled_components_retry", attempt=_attempt + 1, autostart_only=autostart_only)
                QTimer.singleShot(1000, lambda a=autostart_only, n=_attempt + 1: self.start_enabled_components_async(autostart_only=a, _attempt=n))
            return
        self.context.logging.log("info", "start_enabled_components_requested", autostart_only=autostart_only, attempt=_attempt)
        self._loading_action = "connect"
        self._toggle_in_progress = True
        if autostart_only:
            self._autostart_in_progress = True
            self._autostart_watchdog.start()
        self._loading_timer.start()
        self._advance_loading_caption()
        self._state_generation += 1
        self._submit_backend_task("start_enabled_components", {"autostart_only": autostart_only})

    def _tray_select_general(self, general_id: str) -> None:
        if not general_id:
            return
        current = self.context.settings.get().selected_zapret_general
        if general_id == current:
            return
        self.context.settings.get().selected_zapret_general = general_id
        states = self._component_states()
        if states.get("zapret") and states["zapret"].status == "running":
            self._toggle_in_progress = True
            self._loading_action = "connect"
            self._loading_timer.start()
            self._advance_loading_caption()
            self._submit_backend_task("select_general", {"selected": general_id})
        else:
            self._submit_backend_task("select_general", {"selected": general_id})
            self.refresh_all()

    def restore_from_external_launch(self) -> None:
        self._restore_from_tray()

    def _exit_application(self) -> None:
        self._begin_fast_exit()

    def _begin_fast_exit(self) -> None:
        self._force_exit = True
        if self._window_opacity_animation is not None:
            self._window_opacity_animation.stop()
            self._window_opacity_animation = None
        self._skip_next_show_fade = False
        self._skip_next_show_focus = False
        self._animate_window_fade(showing=False, action="exit-fast")

    def _quit_for_update(self) -> None:
        self._force_exit = True
        if self._window_opacity_animation is not None:
            self._window_opacity_animation.stop()
        self._window_fade_pending_action = None
        _set_window_opacity(self, 1.0)
        self._toast_notification("info", self._t("Updates"), self._t("Restarting the application..."))
        QCoreApplication.processEvents()
        self.hide()
        self._shutdown_runtime(blocking=False)
        app = QCoreApplication.instance()
        if app is not None:
            QTimer.singleShot(400, app.quit)

    def _finalize_exit(self) -> None:
        self._shutdown_runtime(blocking=False)
        app = QCoreApplication.instance()
        if app is not None:
            QTimer.singleShot(0, app.quit)

    def _shutdown_runtime(self, *, blocking: bool) -> None:
        if self._shutdown_started:
            return
        self._shutdown_started = True
        self._loading_timer.stop()
        self._component_loading_timer.stop()
        self._general_test_eta_timer.stop()
        self._general_test_running = False
        try:
            if self.context.backend is not None:
                if blocking:
                    self.context.backend.stop()
                else:
                    self.context.backend.request_shutdown_background()
            else:
                self.context.logging.log("warning", "Cannot stop runtime: backend is unavailable")
        except Exception:
            pass
        if hasattr(self, "tray_icon") and self.tray_icon is not None:
            try:
                self.tray_icon.hide()
                self.tray_icon.setContextMenu(None)
                self.tray_icon.deleteLater()
            except Exception:
                pass

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._restore_from_tray()

    def _rebuild_tray_menu(self) -> None:
        states = self._component_states()
        active_ids = self._master_active_components()
        running_ids = {cid for cid in active_ids if states.get(cid) and states[cid].status == "running"}
        if self._tray_toggle_action is not None:
            fully_running = bool(active_ids) and running_ids == set(active_ids)
            partially_running = bool(running_ids) and not fully_running
            if fully_running:
                icon_name = "status_ok.svg"
                state_text = self._t("Enabled")
            elif partially_running:
                icon_name = "status_warn.svg"
                state_text = self._t("Partial")
            else:
                icon_name = "status_off.svg"
                state_text = self._t("Disabled")
            self._tray_toggle_action.setIcon(self._icon(icon_name))
            self._tray_toggle_action.setText(f"{self._t('Components')}: {state_text}")
        self._refresh_tray_icon()

    def _should_background_on_close(self) -> bool:
        # Closing the window must never stop the bypass while it is running.
        # With a tray host the window hides there; on a bare Wayland session
        # without a StatusNotifier host it hides to the background, and the
        # single-instance launcher brings the same window back.
        states = self._component_states()
        for component_id in self._master_active_components():
            state = states.get(component_id)
            if state and state.status == "running":
                return True
        return False

    def _notify_background_if_needed(self) -> None:
        tray = getattr(self, "tray_icon", None)
        if (
            tray is not None
            and QSystemTrayIcon.isSystemTrayAvailable()
            and tray.isVisible()
        ):
            return
        if self._background_notice_shown:
            return
        self._background_notice_shown = True
        message = self._t(
            "Zapret-Zen работает в фоне, обход остаётся включённым. "
            "Запустите приложение снова, чтобы открыть окно.",
            "Zapret-Zen keeps running in the background with the bypass on. "
            "Launch it again to open the window.",
        )
        try:
            if shutil.which("notify-send"):
                subprocess.Popen(
                    ["notify-send", "-a", "Zapret-Zen", "Zapret-Zen", message],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        except Exception:
            pass

    def _attach_button_animations(self, widget: QWidget) -> None:
        if isinstance(widget, AnimatedNavButton):
            settings = self.context.settings.get()
            widget.set_nav_theme(settings.theme)
            widget.set_accent_color(settings.accent_color)
            return
        if isinstance(widget, AnimatedPowerButton):
            return
        if isinstance(widget, OnboardingServiceProgressButton):
            return
        if isinstance(widget, (QPushButton, QToolButton)):
            marker = widget.property("_interactionBound")
            if not marker:
                widget.setProperty("_interactionBound", True)
                self._button_interactions.append(ButtonInteractionFilter(widget))

    def _attach_button_animations_recursive(self, root: QWidget | None) -> None:
        if root is None:
            return
        for widget in root.findChildren(QWidget):
            self._attach_button_animations(widget)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is getattr(self, "_power_aura_host", None) and event.type() == QEvent.Type.Resize:
            self._position_dashboard_badges()
        if self._handle_linux_titlebar_drag_press(watched, event):
            return True
        if watched is self._sidebar_host or watched is self._sidebar_panel:
            if event.type() == QEvent.Type.Enter:
                self._on_sidebar_hover_enter()
            elif event.type() == QEvent.Type.Leave:
                self._on_sidebar_hover_leave()
        if watched is self._file_tag_input and isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Comma, Qt.Key.Key_Semicolon):
                self._commit_tag_input()
                return True
        if watched is self._file_search_input and isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self._toggle_file_search(False)
                return True
        if self._file_search_expanded and self._file_search_panel is not None and event.type() == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
            panel_rect = QRect(self._file_search_panel.mapToGlobal(QPoint(0, 0)), self._file_search_panel.size())
            if not panel_rect.contains(event.globalPosition().toPoint()):
                self._toggle_file_search(False)
        if self._active_emoji_popup is not None:
            if event.type() == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
                popup = self._active_emoji_popup
                global_pos = event.globalPosition().toPoint()
                popup_rect = QRect(popup.mapToGlobal(QPoint(0, 0)), popup.size())
                if not popup_rect.contains(global_pos):
                    popup.close()
                    self._active_emoji_popup = None
                    app = QCoreApplication.instance()
                    if app is not None:
                        try:
                            app.removeEventFilter(self)
                        except Exception:
                            pass
            elif event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent) and event.key() == Qt.Key.Key_Escape:
                self._active_emoji_popup.close()
                self._active_emoji_popup = None
                app = QCoreApplication.instance()
                if app is not None:
                    try:
                        app.removeEventFilter(self)
                    except Exception:
                        pass
                return True
        return super().eventFilter(watched, event)

    def _clear_deferred_services_draft(self) -> None:
        if getattr(self, "_services_draft_service_ids", None) is None:
            return
        previous = set(self._selected_service_ids())
        self._services_draft_service_ids = None
        self._refresh_category_cards_for_changes(
            previous | set(self._saved_selected_service_ids())
        )
        self._update_service_selection_summary()
        self._update_services_save_button()

    def _switch_page(self, index: int) -> None:
        current_index = self.pages.currentIndex()
        if current_index == 1 and index != 1:
            self._clear_deferred_services_draft()
        try:
            if self._active_emoji_popup is not None:
                try:
                    self._active_emoji_popup.close()
                except Exception:
                    pass
                self._active_emoji_popup = None
                app = QCoreApplication.instance()
                if app is not None:
                    try:
                        app.removeEventFilter(self)
                    except Exception:
                        pass
            for i, btn in enumerate(self._nav_buttons):
                btn.setChecked(i == index)
            self._sync_nav_highlight(animated=True)
            if index == 1:
                self.refresh_services()
                if self._services_scroll is not None:
                    QTimer.singleShot(0, self._fit_category_cards)
                    QTimer.singleShot(0, lambda: self._services_scroll.verticalScrollBar().setValue(0))
                QTimer.singleShot(0, self._position_services_save_button)
                self._sync_mod_services_from_mods()
                self._request_page_refresh("mods")
            elif index == 0:
                self.refresh_dashboard()
                self._sync_power_aura_geometry()
            elif index == 2:
                self._reload_settings_page()
                self.refresh_dashboard()
            self._animate_glow_for_page(index)
            if index != self.pages.currentIndex():
                self._prepare_page_geometry_for_index(index)
                try:
                    self._animate_page_switch(index)
                except Exception as error:
                    self.context.logging.log("error", "switch_page_animation_failed", index=index, error=str(error))
                    self._cancel_page_transition()
                    self.pages.setCurrentIndex(index)
                    if self._pages_shell is not None:
                        self._pages_shell.show()
            self._set_logs_live_enabled(False)
            section_map = {
                0: "dashboard",
                1: "services",
                2: "settings",
            }
            section = section_map.get(index)
            if section:
                self._mark_dirty(section)
            else:
                self._schedule_dirty_refresh()
            # Переставляем капсулу перезапуска zapret под новую страницу.
            if self._zapret_restart_active:
                self._sync_zapret_restart_indicator(page_index=index)
        except Exception as error:
            self.context.logging.log("error", "switch_page_failed", index=index, error=str(error))
            self._cancel_page_transition()
            actual_index = self.pages.currentIndex()
            for i, btn in enumerate(self._nav_buttons):
                btn.setChecked(i == actual_index)
            self._sync_nav_highlight(animated=False)
            self._set_logs_live_enabled(False)

    PAGE_GLOW_POSITIONS: dict[int, tuple[float, float]] = {
        0: (0.50, 0.50),
        1: (0.80, 0.15),
        2: (0.15, 0.80),
        3: (0.50, 0.85),
    }

    def _animate_glow_for_page(self, index: int) -> None:
        if self._pages_host is None:
            return
        target = self.PAGE_GLOW_POSITIONS.get(index)
        if target is None:
            return
        self._pages_host.set_glow_position(target[0], target[1], animated=True, duration=500)

    def _sync_nav_highlight(self, *, animated: bool) -> None:
        sidebar = self.findChild(SidebarPanel, "Sidebar")
        if sidebar is None:
            return
        if not (self._sidebar_stored_visible or self._sidebar_hover_peek):
            # Сайдбар свёрнут в полоску: подсветка не нужна.
            sidebar.clear_highlight()
            return
        current = next((btn for btn in self._nav_buttons if btn.isChecked()), None)
        if current is None:
            sidebar.clear_highlight()
            return
        rect = current.geometry()
        if rect.isNull() or not sidebar.contentsRect().adjusted(-6, -6, 6, 6).contains(rect):
            QTimer.singleShot(0, lambda: self._sync_nav_highlight(animated=False))
            return
        sidebar.move_highlight(rect, animated=animated)

    def _cancel_page_transition(self) -> None:
        if self._page_transition_out is not None:
            try:
                self._page_transition_out.stop()
            except Exception:
                pass
        if self._page_transition_in is not None:
            try:
                self._page_transition_in.stop()
            except Exception:
                pass
        self._page_transition_out = None
        self._page_transition_in = None
        self._page_transition_running = False
        self._page_transition_started_at = 0.0
        if self._page_opacity_effect is not None:
            self._page_opacity_effect.setOpacity(1.0)
        if self._page_transition_overlay is not None:
            self._page_transition_overlay.hide()
            self._page_transition_overlay.set_background_color(QColor(0, 0, 0, 0))
            self._page_transition_overlay.clear_transition()
        if self._pages_shell is not None:
            self._pages_shell.show()

    def _animate_page_switch(self, index: int) -> None:
        effect = self._page_opacity_effect
        if effect is None:
            self.pages.setCurrentIndex(index)
            return
        if self._page_transition_running:
            self._cancel_page_transition()
        if self.pages.currentIndex() == index:
            return
        self._page_transition_target = index
        self._page_transition_running = True
        self._page_transition_started_at = time.monotonic()
        fade_out = QPropertyAnimation(effect, b"opacity", self)
        fade_out.setDuration(60)
        fade_out.setStartValue(1.0)
        fade_out.setEndValue(0.0)
        fade_out.setEasingCurve(QEasingCurve.Type.InOutCubic)

        def _finish() -> None:
            if self.pages.currentIndex() == 0:
                self.refresh_dashboard()
                self._sync_power_aura_geometry()
            elif self.pages.currentIndex() == 1:
                self.refresh_services()
                self._fit_category_cards()
            elif self.pages.currentIndex() == 2:
                self._sync_settings_components_if_visible()
                self._schedule_files_page_geometry()
            self._page_transition_running = False
            self._page_transition_started_at = 0.0
            self._page_transition_target = self.pages.currentIndex()
            self._page_transition_out = None
            self._page_transition_in = None

        def _start_fade_in() -> None:
            self.pages.setCurrentIndex(index)
            if index == 0:
                self.refresh_dashboard()
            self._prepare_page_geometry_for_index(index)
            fade_in = QPropertyAnimation(effect, b"opacity", self)
            fade_in.setDuration(110)
            fade_in.setStartValue(0.0)
            fade_in.setEndValue(1.0)
            fade_in.setEasingCurve(QEasingCurve.Type.InOutCubic)
            self._page_transition_in = fade_in
            fade_in.finished.connect(_finish)
            fade_in.start()

        self._page_transition_out = fade_out
        self._page_transition_in = None
        fade_out.finished.connect(_start_fade_in)
        fade_out.start()
        return

    def _animate_window_fade(self, *, showing: bool, action: str | None = None) -> None:
        if self._window_opacity_animation is not None:
            self._window_opacity_animation.stop()
        if not _window_opacity_supported():
            if not showing:
                if action == "tray":
                    self.hide()
                elif action == "minimize":
                    self.showMinimized()
                elif action in {"exit", "exit-fast"}:
                    self.hide()
                    QTimer.singleShot(0, self._finalize_exit)
            return
        animation = QPropertyAnimation(self, QByteArray(b"windowOpacity"), self)
        fade_out_duration = 95 if action == "exit-fast" else 130
        animation.setDuration(170 if showing else fade_out_duration)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic if showing else QEasingCurve.Type.InCubic)
        if showing:
            self.setWindowOpacity(0.0)
            animation.setStartValue(0.0)
            animation.setEndValue(1.0)
        else:
            self._window_fade_pending_action = action
            animation.setStartValue(float(self.windowOpacity()))
            animation.setEndValue(0.0)

            def _finish_hide() -> None:
                pending = self._window_fade_pending_action
                self._window_fade_pending_action = None
                if pending == "tray":
                    _set_window_opacity(self, 1.0)
                    self.hide()
                elif pending == "minimize":
                    self.showMinimized()
                    QTimer.singleShot(0, lambda: _set_window_opacity(self, 1.0))
                elif pending in {"exit", "exit-fast"}:
                    _set_window_opacity(self, 1.0)
                    self.hide()
                    QTimer.singleShot(0, self._finalize_exit)
                else:
                    _set_window_opacity(self, 1.0)

            animation.finished.connect(_finish_hide)
        self._window_opacity_animation = animation
        animation.start()


    def _apply_settings_payload(self, before, payload: dict[str, object]) -> None:
        effective_payload = dict(payload)
        before_theme = str(getattr(before, "theme", self.context.settings.get().theme))
        before_language = str(getattr(before, "language", self.context.settings.get().language))
        before_accent = str(getattr(before, "accent_color", self.context.settings.get().accent_color))
        next_theme = str(effective_payload.get("theme", before_theme))
        next_language = str(effective_payload.get("language", before_language))
        next_accent = str(effective_payload.get("accent_color", before_accent))
        theme_changed = before_theme != next_theme or before_accent != next_accent
        language_changed = before_language != next_language
        self._settings_save_revision += 1
        revision = self._settings_save_revision
        self._pending_settings_payload = dict(effective_payload)
        self.context.settings.update(**effective_payload)
        if "discord_rpc_enabled" in effective_payload:
            current = self.context.settings.get()
            if current.discord_rpc_enabled:
                self.context.discord_rpc.configure(enabled=True)
            else:
                self.context.discord_rpc.stop()
        if theme_changed:
            self._apply_theme()
        if language_changed:
            self._retranslate_ui()
        if theme_changed or language_changed:
            self._schedule_full_locale_theme_refresh()
        if theme_changed or language_changed or "accent_color" in effective_payload:
            if self._pages_host is not None:
                self._pages_host.set_accent_color(str(effective_payload.get("accent_color", self.context.settings.get().accent_color)))
                QTimer.singleShot(200, self._pages_host.animate_pulse)
        backend_payload = dict(effective_payload)
        backend_payload["client_revision"] = revision
        self._submit_backend_task("apply_settings", backend_payload, action_id="__settings__")
        requested_ws_mode = str(effective_payload.get("youtube_ws_mode", "") or "").strip().lower()
        if requested_ws_mode and requested_ws_mode != str(getattr(before, "youtube_ws_mode", "") or ""):
            # Отдельное действие: apply_settings меняет режим и в настройках, и в
            # utils/youtube_ws.enabled, но restart/лог остаются у set_youtube_ws_mode.
            self._submit_backend_task(
                "set_youtube_ws_mode",
                {"mode": requested_ws_mode},
                action_id="__youtube_ws__",
            )

    def _animate_settings_saved(self) -> None:
        if self._pages_host is not None:
            self._pages_host.animate_pulse()

    def _schedule_full_locale_theme_refresh(self) -> None:
        QTimer.singleShot(0, self._refresh_ui_after_locale_theme_change)

    def _refresh_ui_after_locale_theme_change(self) -> None:
        previous_updates = self.updatesEnabled()
        self.setUpdatesEnabled(False)
        try:
            self._icon_cache.clear()
            self._service_icon_cache.clear()
            self._service_check_cache.clear()
            self._page_payload_cache.clear()
            self._cancel_page_transition()
            self.refresh_dashboard()
            self.refresh_services()
            self.refresh_components()
            self._sync_mod_services_from_mods()
            self._request_page_refresh("files")
            self._request_page_refresh("logs")
            self._force_repolish_widget_tree()
            self._refresh_current_page_after_theme_change()
            self._mark_dirty("dashboard", "services", "components", "mods", "files", "logs", "tray")
            self._rebuild_settings_page()
        finally:
            self.setUpdatesEnabled(previous_updates)
            self.update()
            QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            QTimer.singleShot(0, self._force_repolish_widget_tree)

    def _force_repolish_widget_tree(self) -> None:
        for widget in [self, *self.findChildren(QWidget)]:
            try:
                widget.style().unpolish(widget)
                widget.style().polish(widget)
                widget.update()
            except Exception:
                continue

    def _rebuild_settings_page(self) -> None:
        if not hasattr(self, "pages"):
            return
        self._flush_routing_save()
        old = self.pages.widget(2)
        if old is None:
            return
        was_current = self.pages.currentWidget() is old
        self.pages.removeWidget(old)
        old.deleteLater()
        new_page = self._build_settings_page()
        self.pages.insertWidget(2, new_page)
        if was_current:
            self.pages.setCurrentWidget(new_page)
            self._sync_nav_highlight(animated=True)

    def _refresh_current_page_after_theme_change(self) -> None:
        if not hasattr(self, "pages"):
            return
        current_index = self.pages.currentIndex()
        if current_index == 0:
            self.refresh_dashboard()
        elif current_index == 1:
            self.refresh_services()
            self._sync_mod_services_from_mods()
        elif current_index == 2:
            self._reload_settings_page()
            self._sync_settings_components_if_visible()

    def _restore_optimistic_settings_if_needed(self) -> None:
        if self._pending_settings_payload is None:
            return
        if self._settings_save_acked_revision >= self._settings_save_revision:
            self._pending_settings_payload = None
            return
        self.context.settings.update(**self._pending_settings_payload)

    def _run_settings_diagnostics_popup(self) -> None:
        if self._settings_diag_task_id:
            return
        self._settings_diag_cancelled = False
        dialog = AppDialog(self, self.context, self._t("Find best settings"))
        label = QLabel(
            self._t(
                "Сейчас приложение проверит разные комбинации IPSet mode и Gaming mode для выбранной конфигурации.",
                "The app will now test different IPSet mode and Gaming mode combinations for the selected configuration.",
            )
        )
        label.setWordWrap(True)
        dialog.body_layout.addWidget(label)
        status = QLabel(self._t("Preparing..."))
        status.setProperty("class", "muted")
        dialog.body_layout.addWidget(status)
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        dialog.body_layout.addWidget(bar)
        dialog.prepare_and_center()
        dialog.show()
        self._settings_diag_dialog = dialog
        self._settings_diag_status_label = status
        self._settings_diag_progress_bar = bar
        dialog.rejected.connect(self._cancel_settings_diagnostics)
        self._settings_diag_task_id = self._submit_backend_task("run_settings_diagnostics", action_id="__settings_diag__")
        self._set_strategy_selection_active(True)

    def _cancel_settings_diagnostics(self) -> None:
        self._settings_diag_cancelled = True
        if self.context.backend is not None and self._settings_diag_task_id:
            self.context.backend.cancel(self._settings_diag_task_id)

    def _start_tg_proxy_tuning_from_settings(self, mode: str = "full") -> None:
        self._run_tg_proxy_tuning_popup(mode)

    def _run_tg_proxy_tuning_popup(self, mode: str = "full") -> None:
        if self._tg_tuning_task_id or self._tg_tuning_dialog is not None:
            return
        dialog = AppDialog(self, self.context, self._t("Подобрать настройки", "Pick best settings"))
        label = QLabel(
            self._t(
                "Сейчас приложение проверит мосты Cloudflare и прямое соединение, чтобы подобрать самые быстрые настройки.",
                "The app will now test Cloudflare bridges and the direct connection to pick the fastest settings.",
            )
        )
        label.setWordWrap(True)
        dialog.body_layout.addWidget(label)
        status = QLabel(self._t("Preparing..."))
        status.setProperty("class", "muted")
        dialog.body_layout.addWidget(status)
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        dialog.body_layout.addWidget(bar)
        dialog.prepare_and_center()
        dialog.show()
        self._tg_tuning_dialog = dialog
        self._tg_tuning_status_label = status
        self._tg_tuning_progress_bar = bar
        dialog.rejected.connect(self._cancel_tg_proxy_tuning)
        self._tg_tuning_task_id = self._submit_backend_task(
            "run_tg_proxy_tuning",
            {"mode": mode},
            action_id="__tg_tuning__",
        )

    def _cancel_tg_proxy_tuning(self) -> None:
        if self.context.backend is not None and self._tg_tuning_task_id:
            self.context.backend.cancel(self._tg_tuning_task_id)

    def _close_tg_proxy_tuning_dialog(self) -> None:
        if self._tg_tuning_dialog is not None:
            self._tg_tuning_dialog.accept()
        self._tg_tuning_dialog = None
        self._tg_tuning_status_label = None
        self._tg_tuning_progress_bar = None
        self._tg_tuning_task_id = None

    def _submit_backend_call(
        self,
        action: str,
        payload: dict[str, object] | None,
        on_done: Callable[[dict], None],
        on_error: Callable[[str], None] | None = None,
    ) -> str:
        """Submit an action and run a callback when its reply arrives."""
        action_id = f"call:{action}:{uuid.uuid4().hex}"
        self._backend_callbacks[action_id] = (on_done, on_error)
        return self._submit_backend_task(action, payload, action_id=action_id)

    def _submit_backend_task(self, action: str, payload: dict[str, object] | None = None, *, action_id: str | None = None) -> str:
        if self.context.backend is None:
            raise RuntimeError("Backend worker is not available")
        task_id = self.context.backend.submit(action, payload or {})
        self._backend_tasks[task_id] = action_id or action
        self._task_generation[task_id] = self._state_generation
        return task_id

    def _on_backend_task_finished(self, message: dict) -> None:
        task_id = str(message.get("id", ""))
        action = str(message.get("action", ""))
        action_id = self._backend_tasks.pop(task_id, action)
        self._set_zapret_restart_active(False, task_id=task_id)
        task_gen = self._task_generation.pop(task_id, 0)
        payload = message.get("payload", {})
        backend_call = self._backend_callbacks.pop(action_id, None)
        if backend_call is not None:
            try:
                backend_call[0](payload if isinstance(payload, dict) else {})
            except Exception as error:  # noqa: BLE001 - UI callback must not kill polling
                self.context.logging.log("warning", "Backend callback failed", error=str(error))
            return
        service_response_revision = 0
        settings_response_revision = 0
        if action == "set_selected_services" and isinstance(payload, dict):
            try:
                service_response_revision = int(payload.get("client_revision", 0) or 0)
            except (TypeError, ValueError):
                service_response_revision = 0
            if service_response_revision and service_response_revision < self._services_selection_revision:
                return
        if action == "apply_settings" and isinstance(payload, dict):
            try:
                settings_response_revision = int(payload.get("client_revision", 0) or 0)
            except (TypeError, ValueError):
                settings_response_revision = 0
            if settings_response_revision and settings_response_revision < self._settings_save_revision:
                return
        # Store pending theme before reload to restore it if needed
        pending_theme = self._pending_settings_payload.get("theme") if self._pending_settings_payload else None
        if action != "apply_settings":
            self.context.settings.reload()
        if action == "apply_settings" and settings_response_revision:
            self._settings_save_acked_revision = max(self._settings_save_acked_revision, settings_response_revision)
            is_latest_settings_ack = settings_response_revision >= self._settings_save_revision
            if is_latest_settings_ack:
                self._pending_settings_payload = None
                self._settings_save_acked_revision = self._settings_save_revision
            if pending_theme and self.context.settings.get().theme != pending_theme:
                last_commit = getattr(self, "_theme_last_commit", None)
                if is_latest_settings_ack and last_commit is not None and str(last_commit[0]) == str(pending_theme):
                    self.context.settings.update(theme=str(pending_theme))
                    self._apply_theme()
        self._restore_optimistic_settings_if_needed()
        self._restore_optimistic_service_selection_if_needed()
        if task_gen >= self._state_generation:
            self._update_runtime_snapshot_from_payload(payload)
        self._update_mods_cache_from_payload(payload)
        self._update_general_options_from_payload(payload)
        if action in {"toggle_master_runtime", "start_enabled_components", "start_component", "select_general", "apply_settings", "load_startup_snapshot", "load_components_payload", "select_runtime_mode"}:
            self._notify_component_errors_from_payload(payload)
        self._notify_telegram_proxy_status_from_payload(payload)
        self._notify_zapret_restart_from_payload(payload)
        if action in {"toggle_mod", "toggle_component_enabled", "move_mod", "set_mod_emoji", "install_mod", "remove_mod", "import_mod_from_github", "import_mod_from_paths", "import_mod_from_path", "rebuild_merge_runtime", "set_selected_services", "select_runtime_mode"}:
            self._page_payload_cache.clear()
            if action in {"toggle_mod", "move_mod", "set_mod_emoji", "install_mod", "remove_mod", "import_mod_from_github", "import_mod_from_paths", "import_mod_from_path", "rebuild_merge_runtime"} and isinstance(payload, dict):
                raw_index = payload.get("index")
                raw_installed = payload.get("installed")
                if raw_index is not None or raw_installed is not None:
                    self._page_payload_cache["mods"] = {
                        "index": raw_index if isinstance(raw_index, list) else list(self._mods_index_cache),
                        "installed": raw_installed if raw_installed is not None else dict(self._mods_installed_cache),
                    }
        if action == "load_startup_snapshot":
            self._startup_snapshot_ready = True
            self._page_payload_cache["components"] = {
                "components": payload.get("components", []),
                "states": payload.get("states", []),
                "general_options": payload.get("general_options", []),
                "dns_presets": payload.get("dns_presets", []),
            }
            self._page_payload_cache["mods"] = {
                "index": payload.get("index", []),
                "installed": payload.get("installed", []),
            }
            self._mark_dirty("dashboard", "services", "components", "mods", "files", "tray")
            return
        if action == "apply_settings":
            desired_autostart = bool(self.context.settings.get().autostart_windows)
            actual_autostart = self.context.autostart.is_enabled()
            if bool(payload.get("autostart_changed")) or desired_autostart != actual_autostart:
                actual_autostart = self.context.autostart.set_enabled(desired_autostart)
                if actual_autostart != desired_autostart:
                    self.context.settings.update(autostart_windows=actual_autostart)
                    self._toast_notification(
                        "error",
                        self._t("Autostart"),
                        self._t(*platform_compat.autostart_error_hint()),
                    )
            if bool(payload.get("theme_changed")):
                self._apply_theme()
            if bool(payload.get("language_changed")):
                self._retranslate_ui()
            if bool(payload.get("theme_changed")) or bool(payload.get("language_changed")):
                self._schedule_full_locale_theme_refresh()
            self._mark_dirty("dashboard", "services", "components", "mods", "files", "logs", "tray")
        if action == "start_enabled_components":
            pass
        if action in {"toggle_master_runtime", "start_enabled_components", "select_general"}:
            self._mark_dirty("dashboard", "components", "tray")
            if action == "toggle_master_runtime" and self._profile_restart_pending:
                self._profile_restart_pending = False
                self._loading_action = "connect"
                self._loading_frame = 0
                self._state_generation += 1
                self._submit_backend_task("toggle_master_runtime")
                return
            self._ui_signals.toggle_done.emit()
            if action == "select_general":
                self._ui_signals.component_action_done.emit("__general__")
            return
        if action in {"start_component", "stop_component"}:
            self._mark_dirty("dashboard", "components", "tray")
            self._ui_signals.component_action_done.emit(action_id)
            return
        if action in {"select_runtime_mode"}:
            self._mark_dirty("dashboard", "components", "tray")
            self._ui_signals.component_action_done.emit(action_id)
            return
        if action == "prepare_general_autotest_runtime":
            self._on_general_test_runtime_prepared(payload)
            return
        if action == "restore_general_autotest_runtime":
            self._mark_dirty("dashboard", "components", "tray")
            return
        if action == "apply_settings":
            self._ui_signals.component_action_done.emit("__settings__")
            return
        if action == "toggle_component_enabled":
            self._mark_dirty("dashboard", "components", "tray")
            self._ui_signals.component_action_done.emit(action_id)
            return
        if action == "toggle_component_autostart":
            self._mark_dirty("components")
            self._ui_signals.component_action_done.emit(action_id)
            return
        if action == "set_selected_services":
            if service_response_revision:
                self._services_selection_acked_revision = max(
                    self._services_selection_acked_revision,
                    service_response_revision,
                )
                self._optimistic_selected_service_ids = None
            self._mark_dirty("dashboard", "services", "components", "files", "tray")
            return
        if action == "toggle_mod":
            if isinstance(payload, dict):
                mod_id = str(payload.get("mod_id", "") or "")
                self._update_mods_cache_from_payload(payload)
                self._show_mod_welcome_once()
                self._page_payload_cache["mods"] = {
                    "index": payload.get("index", []),
                    "installed": payload.get("installed", []),
                }
            self._sync_mod_services_from_mods()
            self.refresh_services()
            self._mark_dirty("dashboard", "services", "mods", "files", "logs", "tray")
            return
        if action in {"install_mod", "remove_mod", "import_mod_from_github", "import_mod_from_paths", "import_mod_from_path"}:
            if isinstance(payload, dict) and action in {"install_mod", "import_mod_from_github", "import_mod_from_paths", "import_mod_from_path"}:
                self._show_mod_welcome_once()
                mod_finished_id = str(payload.get("mod_id", "") or "")
                if mod_finished_id:
                    self._pending_mod_add_ids.discard(mod_finished_id)
            self._sync_mod_services_from_mods()
            self.refresh_services()
            self._mark_dirty("dashboard", "services", "mods", "components", "files", "logs", "tray")
            return
        if action in {"move_mod", "set_mod_emoji"}:
            self._mark_dirty("mods", "components", "files")
            return
        if action == "restart_zapret_if_running":
            self._mark_dirty("dashboard", "components", "tray")
            return
        if action in {"add_collection_values", "remove_collection_value", "reset_user_overrides"}:
            files_payload = payload.get("files_payload") if isinstance(payload, dict) else None
            if isinstance(files_payload, dict):
                self._page_payload_cache["files"] = files_payload
                self.refresh_files(files_payload)
            self._mark_dirty("dashboard", "files", "logs", "tray")
            self._ui_signals.component_action_done.emit("__files_collection__")
            return
        if action == "load_files_payload":
            files_payload = payload.get("files_payload") if isinstance(payload, dict) else None
            if isinstance(files_payload, dict):
                self._page_payload_cache["files"] = files_payload
                self.refresh_files(files_payload)
            return
        if action == "load_components_payload":
            if isinstance(payload, dict):
                self._page_payload_cache["components"] = payload
                if self.pages.currentIndex() == 2 and self._showing_components_settings_tab():
                    self.refresh_components(payload)
            return
        if action == "write_file_text":
            saved_path = str(payload.get("path", "") or "")
            if saved_path:
                self.context.logging.log("info", "File saved", path=saved_path)
            self._mark_dirty("files", "logs")
            self._ui_signals.component_action_done.emit("__file_saved__")
            return
        if action == "load_system_hosts" and isinstance(payload, dict):
            content = str(payload.get("content", "") or "")
            mod_entries = payload.get("mod_entries", [])
            self.file_editor.setPlainText(content)
            self._set_files_mode_loading(False)
            if mod_entries:
                mod_text = "\n".join(f"  {e}" for e in mod_entries)
                header = self._t(
                    f"Записи из модов ({len(mod_entries)}):\n{mod_text}\n\n---\n\n",
                    f"Mod entries ({len(mod_entries)}):\n{mod_text}\n\n---\n\n",
                )
                self.file_editor.setPlainText(header + content)
            return
        if action == "apply_system_hosts" and isinstance(payload, dict):
            ok = bool(payload.get("ok"))
            msg = str(payload.get("message", "") or "")
            if ok:
                self._toast_notification("success", "Hosts", self._t("Системный hosts обновлён.", "System hosts updated."))
                if self._current_file_list_filter == "system_hosts":
                    self._submit_backend_task("load_system_hosts", action_id="__system_hosts__")
            else:
                self._toast_notification("error", "Hosts", msg or self._t("Ошибка", "Error"))
            return
        if action == "rebuild_merge_runtime":
            self._ui_signals.component_action_done.emit("__merge_rebuild__")
            return
        if action == "run_general_diagnostics":
            self._ui_signals.general_test_done.emit(payload.get("results", []))
            return
        if action == "run_general_diagnostic_single":
            self._ui_signals.general_test_done.emit(payload)
            return
        if action == "run_general_diagnostic_batch":
            results = payload.get("results", []) if isinstance(payload, dict) else []
            self._general_test_results = list(results) if isinstance(results, list) else []
            self._ui_signals.general_test_done.emit(self._general_test_results)
            return
        if action == "run_smart_autoselect":
            self._on_smart_autoselect_done(payload if isinstance(payload, dict) else {})
            return
        if action == "run_settings_diagnostics":
            self._show_settings_diagnostics_result(payload)
            return
        if action == "run_tg_proxy_tuning":
            self._close_tg_proxy_tuning_dialog()
            if not isinstance(payload, dict):
                return
            status = str(payload.get("status", "") or "")
            title = self._t("Подобрать настройки", "Pick best settings")
            if status == "ok":
                summary = str(payload.get("summary", "") or "")
                self._show_info(title, summary)
            else:
                error = str(
                    payload.get(
                        "error",
                        self._t(
                            "Не удалось подобрать настройки. Проверьте подключение к интернету.",
                            "Could not pick settings. Check your internet connection.",
                        ),
                    )
                )
                self._show_error(title, error)
            self._mark_dirty("dashboard", "services", "components", "mods", "files", "logs", "tray")
            return

    def _on_backend_task_failed(self, message: dict) -> None:
        task_id = str(message.get("id", ""))
        action = str(message.get("action", ""))
        action_id = self._backend_tasks.pop(task_id, action)
        self._set_zapret_restart_active(False, task_id=task_id)
        backend_call = self._backend_callbacks.pop(action_id, None)
        if backend_call is not None:
            error_text = str(message.get("error", self._t("Unknown error.")))
            if backend_call[1] is not None:
                try:
                    backend_call[1](error_text)
                except Exception as error:  # noqa: BLE001
                    self.context.logging.log("warning", "Backend error callback failed", error=str(error))
            return
        source = self._backend_error_source(action, str(message.get("source", "") or ""))
        raw_error = str(message.get("error", self._t("Unknown error.")))
        error = self._friendly_backend_error(raw_error, source=source, action=action)
        if action == "load_startup_snapshot":
            self.context.logging.log("error", "startup_snapshot_failed", error=error)
            self._ensure_local_runtime_snapshot()
            self._startup_snapshot_ready = True
            self._mark_dirty("dashboard", "components", "tray")
            return
        if action in {"toggle_master_runtime", "start_enabled_components", "select_general"}:
            self._profile_restart_pending = False
            self._ui_signals.toggle_done.emit()
            if action == "select_general":
                self._ui_signals.component_action_done.emit("__general__")
        if action == "apply_settings":
            self._ui_signals.component_action_done.emit("__settings__")
        if action in {"toggle_component_enabled", "toggle_component_autostart", "start_component", "stop_component"}:
            self._ui_signals.component_action_done.emit(action_id)
        if action == "run_smart_autoselect":
            self._smart_autoselect_task_id = None
            status = getattr(self, "_smart_autoselect_status", None)
            if isinstance(status, QLabel):
                status.setText(error)
            start_btn = getattr(self, "_smart_autoselect_start", None)
            if isinstance(start_btn, QPushButton):
                start_btn.setEnabled(True)
            return
        if action == "prepare_general_autotest_runtime":
            self._general_test_waiting_runtime_prepare = False
            if self._general_test_running and not self._general_test_cancelled:
                self._start_next_general_test()
            return
        if action in {"run_general_diagnostics", "run_general_diagnostic_single", "run_general_diagnostic_batch"}:
            if self._general_test_cancelled:
                self._general_test_task_id = None
                self._general_test_eta_timer.stop()
                self._general_test_cancelled = False
                self._clear_windows_taskbar_progress()
                self._restore_general_test_runtime_after_run()
                return
            self._general_test_running = False
            self._general_test_task_id = None
            self._general_test_eta_timer.stop()
            self._clear_windows_taskbar_progress()
            if self._general_test_dialog is not None:
                self._general_test_dialog.reject()
            self._general_test_dialog = None
            self._general_test_status_label = None
            self._general_test_eta_label = None
            self._general_test_counter_label = None
            self._general_test_progress_bar = None
            self._restore_general_test_runtime_after_run()
        if action == "run_settings_diagnostics":
            self._settings_diag_task_id = None
            self._set_strategy_selection_active(False)
            if self._settings_diag_dialog is not None:
                self._settings_diag_dialog.reject()
            self._settings_diag_dialog = None
            self._settings_diag_status_label = None
            self._settings_diag_progress_bar = None
        if action == "run_tg_proxy_tuning":
            self._close_tg_proxy_tuning_dialog()
            self._show_error(self._backend_error_title(source), error)
            return
        if action == "install_mod":
            if str(action_id).startswith("mod:"):
                self._pending_mod_add_ids.discard(str(action_id)[4:])
                self._mark_dirty("mods")
        title = self._backend_error_title(source)
        self._toast_notification("error", title, error)
        self._show_error(title, error)

    def _backend_error_source(self, action: str, fallback: str = "") -> str:
        source = (fallback or "").strip().lower()
        if source:
            return source
        normalized = (action or "").strip().lower()
        if "tg_ws_proxy" in normalized or "tg-ws-proxy" in normalized or "tg_proxy" in normalized or "telegram" in normalized:
            return "tg-ws-proxy"
        if "zapret" in normalized or "general" in normalized or "merge" in normalized:
            return "zapret"
        if "mod" in normalized:
            return "mods"
        if "settings" in normalized:
            return "settings"
        if "file" in normalized:
            return "files"
        return "backend"

    def _backend_error_title(self, source: str) -> str:
        label = self._backend_source_label(source)
        return self._t(f"Ошибка {label}", f"{label} error")

    def _backend_source_label(self, source: str) -> str:
        labels = {
            "tg-ws-proxy": "TG WS Proxy",
            "zapret": "Zapret",
            "mods": self._t("Mods"),
            "settings": self._t("Settings"),
            "files": self._t("Files"),
            "backend": "Backend",
        }
        return labels.get((source or "").strip().lower(), "Backend")

    def _friendly_backend_error(self, error: str, *, source: str, action: str = "") -> str:
        text = str(error or "").strip() or self._t("Unknown error.")
        lowered = text.lower()
        if "expecting value" in lowered and "line 1 column 1" in lowered:
            source_label = self._backend_source_label(source)
            return self._t(
                f"{source_label}: получен пустой или повреждённый JSON-ответ. Приложение уже защитило локальные данные, повторите действие. Если ошибка повторится, откройте логи - там будет указан backend action: {action or 'unknown'}.",
                f"{source_label}: an empty or corrupted JSON response was received. Local data is protected; try again. If it repeats, open logs - backend action is: {action or 'unknown'}.",
            )
        return text

    def _prepare_general_test_runtime_before_run(self) -> None:
        self._general_test_waiting_runtime_prepare = True
        self._general_test_runtime_restore_payload = None
        self._submit_backend_task(
            "prepare_general_autotest_runtime",
            action_id="__general_test_runtime_prepare__",
        )

    def _on_general_test_runtime_prepared(self, payload: object) -> None:
        self._general_test_waiting_runtime_prepare = False
        if isinstance(payload, dict) and isinstance(payload.get("restore_runtime"), dict):
            self._general_test_runtime_restore_payload = dict(payload.get("restore_runtime") or {})
        self._mark_dirty("dashboard", "components", "tray")
        if self._general_test_running and not self._general_test_cancelled:
            self._start_batch_general_test()

    def _restore_general_test_runtime_after_run(self) -> None:
        restore_payload = self._general_test_runtime_restore_payload
        self._general_test_runtime_restore_payload = None
        self._general_test_waiting_runtime_prepare = False
        if not restore_payload:
            return
        self._submit_backend_task(
            "restore_general_autotest_runtime",
            {"restore_runtime": restore_payload},
            action_id="__general_test_runtime_restore__",
        )

    def _show_settings_diagnostics_result(self, payload: object) -> None:
        self._settings_diag_task_id = None
        self._set_strategy_selection_active(False)
        if self._settings_diag_dialog is not None:
            self._settings_diag_dialog.accept()
        self._settings_diag_dialog = None
        self._settings_diag_status_label = None
        self._settings_diag_progress_bar = None
        if self._settings_diag_cancelled:
            self._settings_diag_cancelled = False
            return
        if not isinstance(payload, dict):
            self._show_error(self._t("Find best settings"), self._t("Failed to get results."))
            return
        best = payload.get("best") if isinstance(payload.get("best"), dict) else None
        if not best or int(best.get("passed_targets", 0) or 0) <= 0:
            self._show_info(
                self._t("Find best settings"),
                self._t(
                    "Не удалось подобрать устойчивые настройки. Сначала запустите подбор конфигурации и выберите рабочую конфигурацию, затем повторите попытку.",
                    "Could not find stable settings. Run configuration selection first, choose a working configuration, and try again.",
                ),
            )
            return
        dialog = AppDialog(self, self.context, self._t("Find best settings"))
        summary = QLabel(
            self._t(
                f"Лучшая комбинация найдена.\n\nIPSet mode: {best.get('ipset_mode')}\nGaming mode: {best.get('game_mode')}\nУспешно: {best.get('passed_targets')}/{best.get('total_targets')}\nВремя: {best.get('elapsed')} сек.\n\nПрименить эти настройки?",
                f"Best combination found.\n\nIPSet mode: {best.get('ipset_mode')}\nGaming mode: {best.get('game_mode')}\nPassed: {best.get('passed_targets')}/{best.get('total_targets')}\nTime: {best.get('elapsed')}s.\n\nApply these settings?",
            )
        )
        summary.setWordWrap(True)
        dialog.body_layout.addWidget(summary)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close_btn = QPushButton(self._t("Close"))
        apply_btn = QPushButton(self._t("Apply best settings"))
        apply_btn.setProperty("class", "primary")
        close_btn.clicked.connect(dialog.reject)
        apply_btn.clicked.connect(dialog.accept)
        buttons.addWidget(close_btn)
        buttons.addWidget(apply_btn)
        dialog.body_layout.addLayout(buttons)
        dialog.prepare_and_center()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._submit_backend_task(
                "apply_settings",
                {
                    "zapret_ipset_mode": str(best.get("ipset_mode", "loaded")),
                    "zapret_game_filter_mode": str(best.get("game_mode", "disabled")),
                },
                action_id="__settings__",
            )

    def _on_backend_task_progress(self, message: dict) -> None:
        action = str(message.get("action", ""))
        task_id = str(message.get("id", ""))
        payload = message.get("payload", {})
        if isinstance(payload, dict) and payload.get("zapret_restart"):
            self._set_zapret_restart_active(True, task_id=task_id)
        if action == "toggle_master_runtime" and isinstance(payload, dict):
            status = payload.get("status", "")
            if status:
                self._update_toggle_status(status)
        if action == "run_general_diagnostics" and isinstance(payload, dict):
            self._ui_signals.general_test_progress.emit(
                {
                    "target_current": int(payload.get("current", 0) or 0),
                    "target_total": int(payload.get("total", 0) or 0),
                    "target_name": str(payload.get("name", "") or ""),
                    "config_index": max(1, self._general_test_next_option_index + 1),
                    "config_total": max(1, self._general_test_total),
                }
            )
        if action == "run_general_diagnostic_single" and isinstance(payload, dict):
            self._ui_signals.general_test_progress.emit(
                {
                    "target_current": int(payload.get("current", 0) or 0),
                    "target_total": int(payload.get("total", 0) or 0),
                    "target_name": str(payload.get("name", "") or ""),
                    "config_index": max(1, self._general_test_next_option_index + 1),
                    "config_total": max(1, self._general_test_total),
                }
            )
        if action == "run_general_diagnostic_batch" and isinstance(payload, dict):
            kind = str(payload.get("kind", "") or "")
            if kind == "general_result":
                result = payload.get("result")
                if isinstance(result, dict):
                    self._on_batch_general_result(result)
            else:
                self._ui_signals.general_test_progress.emit(
                    {
                        "config_only": True,
                        "config_index": int(payload.get("current", 0) or 0),
                        "config_total": int(payload.get("total", 0) or 0),
                        "config_name": str(payload.get("name", "") or ""),
                    }
                )
        if action == "run_smart_autoselect" and isinstance(payload, dict):
            self._on_smart_autoselect_progress(payload)
            return
        if action == "run_settings_diagnostics" and isinstance(payload, dict):
            if self._settings_diag_progress_bar is not None:
                total = max(1, int(payload.get("total", 1) or 1))
                current = max(0, min(total, int(payload.get("current", 0) or 0)))
                self._settings_diag_progress_bar.setMaximum(total)
                self._settings_diag_progress_bar.setValue(current)
                self._set_strategy_selection_active(True, current=current, total=total)
            if self._settings_diag_status_label is not None:
                self._settings_diag_status_label.setText(
                    self._t(
                        f"Проверяется: {str(payload.get('name', '') or '')}",
                        f"Checking: {str(payload.get('name', '') or '')}",
                    )
                )
        if action == "run_tg_proxy_tuning" and isinstance(payload, dict):
            if self._tg_tuning_progress_bar is not None:
                total = max(1, int(payload.get("total", 1) or 1))
                current = max(0, min(total, int(payload.get("current", 0) or 0)))
                self._tg_tuning_progress_bar.setMaximum(total)
                self._tg_tuning_progress_bar.setValue(current)
            if self._tg_tuning_status_label is not None:
                name = str(payload.get("name", "") or str(payload.get("stage", "") or ""))
                self._tg_tuning_status_label.setText(self._t(f"Проверка: {name}", f"Working: {name}"))

    def _apply_theme(self) -> None:
        load_theme_registry(self.context.paths.themes_dir)
        settings = self.context.settings.get()
        theme = resolve_theme(settings.theme)
        accent = settings.accent_color
        self._light_theme = is_light_theme(theme)
        self._icon_cache.clear()
        self._service_icon_cache.clear()
        self._service_check_cache.clear()
        chevron = str((self._icons_dir / "chevron_down.svg").resolve())
        check_name = "check_dark.svg" if accent_foreground(accent) == "#142033" else "check.svg"
        check_path = self._icons_dir / check_name
        if not check_path.is_file():
            check_name = "check.svg"
        check = str((self._icons_dir / check_name).resolve())
        self._theme_base_css = build_stylesheet(
            theme, chevron_icon=chevron, check_icon=check, accent=accent
        )
        self._apply_window_corner_css()
        self._update_power_icon()
        if isinstance(self.power_button, AnimatedPowerButton):
            self.power_button.set_power_theme(theme, accent)
        if self.power_aura is not None:
            self.power_aura.set_power_theme(theme, accent)
        if self._pages_host is not None:
            self._pages_host.set_accent_color(accent)
            self._pages_host.set_theme(theme)
            self._pages_host.set_opaque_mode(True)
            self._pages_host.setVisible(True)
        self._apply_opaque_frame_style()
        sidebar = self.findChild(SidebarPanel, "Sidebar")
        if sidebar is not None:
            sidebar.set_theme(theme)
            sidebar.set_accent_color(QColor(accent))
        # Inline-стиль тонкой полоски свёрнутого сайдбара зависит от темы —
        # обновляем его вместе с темой.
        self._apply_sidebar_strip_style(not self._sidebar_visible)
        tab_bar = self.findChild(_SettingsTabBar, "SettingsTabBar")
        if tab_bar is not None:
            tab_bar.set_accent(QColor(accent))
            tab_bar.set_light_theme(self._light_theme)
        self._apply_advanced_window_appearance()
        for btn in self._nav_buttons:
            if isinstance(btn, AnimatedNavButton):
                btn.set_nav_theme(theme)
                btn.set_accent_color(accent)
        if self._github_sidebar_btn is not None:
            self._github_sidebar_btn.setIcon(self._icon("github.svg"))
            self._github_sidebar_btn.set_button_theme(theme)
            self._github_sidebar_btn.set_accent_color(accent)
        if self._zapret_restart_active and self._zapret_restart_badge is not None:
            # Акцент точки перезапуска зависит от темы — перезапускаем пульс.
            self._start_zapret_restart_pulse()
        for overlay in self._scroll_fade_overlays[:]:
            try:
                overlay.set_theme(theme)
            except RuntimeError:
                self._scroll_fade_overlays.remove(overlay)
                continue
            if getattr(overlay, "_scrollable", None) is getattr(self, "_file_tag_scroll", None):
                overlay.set_surface_color(_files_inner_surface_color(theme))
            elif getattr(overlay, "_scrollable", None) is getattr(self, "_services_scroll", None):
                overlay.set_surface_color(_content_surface_color(theme))
            elif getattr(overlay, "_scrollable", None) is getattr(self, "_onboarding_services_scroll", None):
                overlay.set_surface_color(_chrome_surface_color(theme))
            overlay._sync_state()
        if self._file_tag_scroll is not None and self._file_tag_canvas is not None:
            tag_surface = _files_inner_surface_css(theme)
            self._file_tag_scroll.setStyleSheet(
                f"QScrollArea, QScrollArea > QWidget#qt_scrollarea_viewport {{ background: {tag_surface}; border: none; }}"
            )
            self._file_tag_canvas.setStyleSheet(f"background: {tag_surface}; border: none;")
        self._sync_nav_highlight(animated=False)
        self._apply_titlebar_icons(theme)
        self._sync_onboarding_back_button_style()
        self._apply_onboarding_style()
        self._apply_file_search_style()
        if self._file_search_toggle is not None:
            self._file_search_toggle.setIcon(self._icon("search.svg"))
        QTimer.singleShot(80, self.refresh_services)
        if hasattr(self, "mods_cards_layout"):
            QTimer.singleShot(80, self.refresh_mods)
        self._update_profile_carousel()
        grid = getattr(self, "_settings_profiles_grid_layout", None)
        if grid is not None:
            try:
                for i in range(grid.count()):
                    w = grid.itemAt(i).widget()
                    if isinstance(w, ProfileCardFrame):
                        w.set_theme(theme)
                        w.set_app_accent(str(accent))
            except Exception:
                pass
        try:
            self._refresh_settings_profiles_header(str(accent), theme)
        except Exception:
            pass
        self._refresh_tray_icon()

    def _apply_onboarding_style(self) -> None:
        if self._content_surface is None:
            return
        settings = self.context.settings.get()
        theme = resolve_theme(settings.theme)
        onboarding_active = bool(
            self._onboarding_active
            and self._onboarding_widget is not None
        )
        self._apply_onboarding_chrome(theme, onboarding_active)
        text_color = _onboarding_text_color(theme)
        muted_color = _onboarding_muted_color(theme)
        selected_accent = QColor(str(settings.accent_color or DEFAULT_ACCENT))
        if not selected_accent.isValid():
            selected_accent = QColor(DEFAULT_ACCENT)
        accent = selected_accent.name()
        accent_hover = selected_accent.lighter(118).name()
        accent_r, accent_g, accent_b = (
            selected_accent.red(),
            selected_accent.green(),
            selected_accent.blue(),
        )
        accent_hover_bg = f"rgba({accent_r}, {accent_g}, {accent_b}, 26)"
        chrome = _chrome_surface_color(theme).name()
        if onboarding_active:
            self._apply_titlebar_icons_onboard()
        else:
            self._apply_titlebar_icons(theme)
        if self._onboarding_wrap_widget is not None:
            self._onboarding_wrap_widget.setStyleSheet("background: transparent;")
        if self._onboarding_intro_title_label is not None:
            title_color = accent if onboarding_active else text_color
            self._onboarding_intro_title_label.setStyleSheet(
                f"color: {title_color}; background: transparent; font-size: 28px; font-weight: 820;"
            )
        if self._onboarding_intro_desc_label is not None:
            self._onboarding_intro_desc_label.setStyleSheet(f"color: {muted_color}; background: transparent; font-size: 10.5pt;")
        if self._onboarding_title_label is not None:
            title_size = 28 if self._onboarding_stage == "services" else 28
            self._onboarding_title_label.setStyleSheet(
                f"color: {text_color}; background: transparent; font-size: {title_size}px; font-weight: 820;"
            )
        if self._onboarding_desc_label is not None:
            self._onboarding_desc_label.setStyleSheet(f"color: {muted_color}; background: transparent; font-size: 10.5pt;")
        if self._onboarding_running_title_label is not None:
            self._onboarding_running_title_label.setStyleSheet(
                f"color: {text_color}; background: transparent; font-size: 28px; font-weight: 820;"
            )
        if self._onboarding_running_desc_label is not None:
            self._onboarding_running_desc_label.setStyleSheet(f"color: {muted_color}; background: transparent; font-size: 10.5pt;")
        if self._onboarding_result_title_label is not None:
            self._onboarding_result_title_label.setStyleSheet(
                f"color: {text_color}; background: transparent; font-size: 28px; font-weight: 820;"
            )
        if self._onboarding_result_desc_label is not None:
            self._onboarding_result_desc_label.setStyleSheet(f"color: {muted_color}; background: transparent; font-size: 10.5pt;")
        if self._onboarding_services_title_label is not None:
            self._onboarding_services_title_label.setStyleSheet(f"color: {text_color}; background: transparent;")
        if self._onboarding_services_hint_label is not None:
            self._onboarding_services_hint_label.setStyleSheet(f"color: {muted_color}; background: transparent;")
        if self._onboarding_services_scroll is not None:
            self._onboarding_services_scroll.setStyleSheet(
                "QScrollArea#OnboardingServicesScroll, "
                "QScrollArea#OnboardingServicesScroll > QWidget#qt_scrollarea_viewport, "
                "QWidget#OnboardingServicesCanvas { background: transparent; border: none; }"
            )
        if self._services_scroll is not None:
            self._services_scroll.setStyleSheet(
                "QScrollArea#ServicesScroll, "
                "QScrollArea#ServicesScroll > QWidget#qt_scrollarea_viewport, "
                "QWidget#ServicesCanvas { background: transparent; border: none; }"
            )
        if self._onboarding_service_action_btn is not None:
            self._onboarding_service_action_btn.set_theme(theme)
            self._onboarding_service_action_btn.set_force_light(True)
        if self._onboarding_result_card is not None:
            self._onboarding_result_card.setStyleSheet(
                "background: transparent; border: none;"
            )
        if self._onboarding_result_label is not None:
            self._onboarding_result_label.setStyleSheet(f"color: {muted_color}; background: transparent; border: none;")
        if self._onboarding_found_label is not None:
            self._onboarding_found_label.setStyleSheet(f"color: {text_color}; background: transparent; border: none;")
        if self._onboarding_progress_label is not None:
            self._onboarding_progress_label.setStyleSheet(f"color: {muted_color}; background: transparent; border: none;")
        if self._onboarding_progress_counter_label is not None:
            self._onboarding_progress_counter_label.setStyleSheet(f"color: {muted_color}; background: transparent; border: none;")
        if isinstance(self._onboarding_progress_bar, RoundedProgressBar):
            track = QColor(231, 238, 249, 210) if is_light_theme(theme) else QColor(166, 187, 222, 60)
            border = QColor("#c7d4ea") if is_light_theme(theme) else QColor("#2f4467")
            chunk_start = QColor(selected_accent)
            chunk_end = QColor(selected_accent.lighter(125 if is_light_theme(theme) else 135))
            self._onboarding_progress_bar.set_theme_colors(
                track=track,
                border=border,
                chunk_start=chunk_start,
                chunk_end=chunk_end,
            )
            self._onboarding_progress_bar.setStyleSheet("background: transparent; border: none;")
        elif self._onboarding_progress_bar is not None:
            self._onboarding_progress_bar.setStyleSheet("background: transparent; border: none;")
        if self._onboarding_primary_btn is not None:
            self._onboarding_primary_btn.setStyleSheet(
                "QPushButton {"
                f"background: transparent; border: 1px solid {accent}; border-radius: 14px; padding: 10px 22px; color: {text_color}; font-weight: 700;"
                "}"
                "QPushButton:hover {"
                f"background: {accent_hover_bg}; border: 1px solid {accent_hover};"
                "}"
            )
        if self._onboarding_result_primary_btn is not None:
            self._onboarding_result_primary_btn.setStyleSheet(
                "QPushButton {"
                f"background: transparent; border: 1px solid {accent}; border-radius: 14px; padding: 10px 22px; color: {text_color}; font-weight: 700;"
                "}"
                "QPushButton:hover {"
                f"background: {accent_hover_bg}; border: 1px solid {accent_hover};"
                "}"
            )
        if self._onboarding_secondary_btn is not None:
            secondary_color = "rgba(25, 32, 43, 0.58)"
            self._onboarding_secondary_btn.setStyleSheet(
                f"background: transparent; border: none; padding: 6px 10px; color: {secondary_color};"
            )

    def _apply_onboarding_chrome(self, theme: str, onboarding_active: bool) -> None:
        if not onboarding_active:
            self._content_surface.setStyleSheet("")
            root_frame = self.findChild(OnboardingFrame, "RootFrame")
            if root_frame is not None:
                root_frame.set_onboarding_background(_chrome_surface_color(theme), False)
            if self._onboarding_services_fade is not None:
                self._onboarding_services_fade.set_onboarding_background_frame(None)
            title_bar = self.findChild(QFrame, "TitleBar")
            if title_bar is not None:
                title_bar.setAutoFillBackground(False)
                title_bar.setStyleSheet("")
            self._apply_titlebar_icons(theme)
        else:
            color = _chrome_surface_color(theme).name()
            accent = QColor(str(self.context.settings.get().accent_color or DEFAULT_ACCENT))
            if not accent.isValid():
                accent = QColor(DEFAULT_ACCENT)
            accent_hex = accent.name()
            root_frame = self.findChild(OnboardingFrame, "RootFrame")
            if root_frame is not None:
                root_frame.set_onboarding_background(QColor(color), True)
            if self._onboarding_services_fade is not None:
                self._onboarding_services_fade.set_onboarding_background_frame(root_frame)
            title_bar = self.findChild(QFrame, "TitleBar")
            if title_bar is not None:
                title_bar.setAutoFillBackground(False)
                title_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
                title_bar.setStyleSheet(
                    "QFrame#TitleBar {"
                    "background: transparent;"
                    "border: none;"
                    "border-top-left-radius: 16px;"
                    "border-top-right-radius: 16px;"
                    "}"
                    "QFrame#TitleBar QLabel, QFrame#TitleBar QToolButton {"
                    "background: transparent;"
                    f"color: {accent_hex};"
                    "}"
                )
            self._content_surface.setStyleSheet(
                "QFrame#ContentSurface {"
                "background: transparent;"
                "border: none;"
                "border-top-left-radius: 18px;"
                "border-top-right-radius: 0px;"
                "border-bottom-left-radius: 16px;"
                "border-bottom-right-radius: 16px;"
                "}"
            )
        chrome = _chrome_surface_color(theme).name()
        if isinstance(self._onboarding_widget, OnboardingPageWidget):
            self._onboarding_widget.set_background_color(QColor(0, 0, 0, 0) if onboarding_active else QColor(chrome))
            if self._onboarding_widget.property("onboardingPageStyleReady") is not True:
                self._onboarding_widget.setStyleSheet("QWidget#OnboardingPage { border: none; }")
                self._onboarding_widget.setProperty("onboardingPageStyleReady", True)
        elif self._onboarding_widget is not None:
            self._onboarding_widget.setStyleSheet(f"QWidget#OnboardingPage {{ background: {chrome}; border: none; }}")

    def _register_scroll_fade(self, scrollable: QAbstractScrollArea, surface_color: QColor | None = None) -> ScrollFadeOverlay:
        overlay = ScrollFadeOverlay(scrollable)
        overlay.set_theme(self.context.settings.get().theme)
        if surface_color is not None:
            overlay.set_surface_color(surface_color)
        self._scroll_fade_overlays.append(overlay)
        return overlay

    def _register_scroll_arrow(self, scrollable: QAbstractScrollArea) -> ScrollArrowOverlay:
        overlay = ScrollArrowOverlay(scrollable)
        return overlay

    def _apply_file_search_style(self) -> None:
        panel = self._file_search_panel
        if panel is None:
            return
        theme = self.context.settings.get().theme
        surface = _content_surface_color(theme)
        bg = f"rgba({surface.red()}, {surface.green()}, {surface.blue()}, 0.94)"
        if is_light_theme(theme):
            border = "rgba(131, 159, 212, 0.95)"
            red = "rgba(239, 68, 68, 0.95)"
        else:
            border = "rgba(90, 122, 186, 0.95)"
            red = "rgba(251, 94, 94, 0.95)"
        panel.setStyleSheet(
            "QFrame#FileSearchPanel {"
            "background: transparent;"
            "border: 1px solid transparent;"
            "border-radius: 18px;"
            "}"
            "QFrame#FileSearchPanel[expanded=\"true\"] {"
            f"background: {bg};"
            f"border: 1px solid {border};"
            "border-radius: 18px;"
            "}"
            "QFrame#FileSearchPanel[expanded=\"true\"][searchState=\"empty\"] {"
            f"border-color: {red};"
            "}"
            "QFrame#FileSearchPanel QLineEdit {"
            "background: transparent;"
            "border: none;"
            "outline: none;"
            "padding: 0px 2px;"
            "margin: 0px;"
            "}"
            "QFrame#FileSearchPanel QToolButton {"
            "background: transparent;"
            "border: none;"
            "padding: 0px;"
            "margin: 0px;"
            "}"
        )

    def _register_smooth_scroll(self, scrollable: QAbstractScrollArea, *, duration: int = 170, angle_divisor: float = 2.0) -> None:
        self._smooth_scroll_helpers.append(SmoothScrollController(scrollable, duration=duration, angle_divisor=angle_divisor))

    def _apply_titlebar_icons(self, theme: str) -> None:
        if self._min_btn is None or self._close_btn is None:
            return
        suffix = "light" if is_light_theme(theme) else "dark"
        self._min_btn.setIcon(self._icon(f"window_min_{suffix}.svg"))
        self._close_btn.setIcon(self._icon(f"window_close_{suffix}.svg"))

    def _apply_titlebar_icons_onboard(self) -> None:
        if self._min_btn is None or self._close_btn is None:
            return
        assets = self.context.paths.ui_assets_dir / "icons"
        self._min_btn.setIcon(QIcon(str(assets / "window_min_onboard.svg")))
        self._close_btn.setIcon(QIcon(str(assets / "window_close_onboard.svg")))

    def _update_power_icon(self) -> None:
        if not hasattr(self, "power_button") or self.power_button is None:
            return
        theme = self.context.settings.get().theme
        state = str(self.power_button.property("state") or "off")
        if self._toggle_in_progress or state != "off" or not is_light_theme(theme):
            power_icon = "power_dark.svg"
        else:
            power_icon = "power_light.svg"
        self.power_button.setIcon(self._icon(power_icon))

    def _retranslate_ui(self) -> None:
        nav_tooltips = [
            self._t("Dashboard"),
            self._t("Services"),
            self._t("Settings"),
        ]
        for index, btn in enumerate(self._nav_buttons):
            if index < len(nav_tooltips):
                btn.setToolTip(nav_tooltips[index])

        if self._zapret_restart_badge_label is not None:
            self._zapret_restart_badge_label.setText(self._t("Перезапуск Zapret…", "Restarting Zapret…"))

        if getattr(self, "_settings_btn", None) is not None:
            self._settings_btn.setToolTip(self._t("Settings"))
        if getattr(self, "_settings_tab_bar", None) is not None:
            self._settings_tab_bar.set_texts(self._settings_tab_labels())
        advanced_window = getattr(self, "_advanced_settings_window", None)
        if advanced_window is not None:
            try:
                if advanced_window.isVisible():
                    current_key = advanced_window.current_key
                    geometry = advanced_window.saveGeometry()
                    advanced_window.hide()
                    advanced_window.deleteLater()
                    self._build_advanced_settings_window()
                    rebuilt = getattr(self, "_advanced_settings_window", None)
                    if rebuilt is not None:
                        try:
                            if geometry is not None:
                                rebuilt.restoreGeometry(geometry)
                        except Exception:
                            pass
                        rebuilt.set_save_text(self._t("Сохранить", "Save"))
                        if current_key:
                            rebuilt.show_page(current_key)
                        rebuilt.show()
                else:
                    advanced_window.set_labels(self._advanced_settings_labels())
                    try:
                        advanced_window.set_save_text(self._t("Сохранить", "Save"))
                    except Exception:
                        pass
            except Exception:
                try:
                    advanced_window.set_labels(self._advanced_settings_labels())
                except Exception:
                    pass
        if getattr(self, "_onboarding_back_btn", None) is not None:
            self._onboarding_back_btn.setToolTip(self._t("Back"))
        if self._dashboard_title_label is not None:
            self._dashboard_title_label.setText(self._t("Quick Access"))
        if self._services_title_label is not None:
            self._services_title_label.setText(self._t("Choose services"))
        if self._services_subtitle_label is not None:
            self._services_subtitle_label.setText(
                self._t(
                    "Выберите приложения, сайты и сервисы, которыми вы пользуетесь.",
                    "Choose the apps, sites, and services you actually use.",
                )
            )
        if self._services_hint_label is not None:
                self._services_hint_label.setText(
                    self._t(
                        "Приложение автоматически настраивает свою работу для обеспечения доступа к выбранным сервисам.",
                        "The app automatically adjusts its behavior to provide access to the selected services.",
                    )
                )
        if self._mods_title_label is not None:
            self._mods_title_label.setText(self._t("Mods"))
        if self._mods_subtitle_label is not None:
            self._mods_subtitle_label.setText(
                self._t(
                    "Здесь можно аккуратно подключать свои сборки, не ломая базовую конфигурацию.",
                    "This is where you can attach your own packs without touching the base configuration.",
                )
            )
        if self._mods_add_btn is not None:
            self._mods_add_btn.setText(self._t("Add"))
        if hasattr(self, "mods_import_hint") and self.mods_import_hint is not None:
            self.mods_import_hint.setText(
                self._t(
                    "Можно добавить папку, ZIP, отдельные файлы или целый GitHub-репозиторий. Приложение само заберет general-файлы, списки и совместимые runtime-конфиги.",
                    "You can add a folder, ZIP, selected files, or a full GitHub repository. The app will keep general files, lists, and compatible runtime configs.",
                )
            )
        if self._files_intro_label is not None:
            self._files_intro_label.setText(
                self._t(
                    "Выберите режим: общие и исключающие доменные листы, IP-листы, IP-исключения или полноценное редактирование файлов.",
                    "Choose the mode you need: include/exclude domain lists, IP lists, exclude IPs, or full file editing.",
                )
            )
        file_mode_texts = {
            "domains": (
                self._t("Domains"),
                self._t(
                    "Добавляйте сервисы, которые нужно направить в общий список обхода.",
                    "Add services that should be placed into the general bypass list.",
                ),
            ),
            "exclude_domains": (
                self._t("Exclude domains"),
                self._t(
                    "Отдельный список доменов, которые нужно исключить из правил.",
                    "A separate list of domains that should be excluded from rules.",
                ),
            ),
            "all_ips": (
                self._t("IP lists"),
                self._t(
                    "Ручной список IP и подсетей, которые нужно добавить в основной IPSet.",
                    "A manual list of IPs and subnets that should be added into the main IPSet.",
                ),
            ),
            "ips": (
                self._t("Exclude IPs"),
                self._t(
                    "Ручной список IP и подсетей, которые нужно исключить из IPSet.",
                    "A manual list of IPs and subnets to exclude from IPSet.",
                ),
            ),
            "advanced": (
                self._t("Advanced editor"),
                self._t(
                    "Открыть полноценный список файлов и текстовый редактор.",
                    "Open the full file list and the text editor.",
                ),
            ),
        }
        for entry in self._file_mode_cards:
            kind = str(entry.get("kind", ""))
            title_desc = file_mode_texts.get(kind)
            if not title_desc:
                continue
            title_label = entry.get("title")
            desc_label = entry.get("description")
            if isinstance(title_label, QLabel):
                title_label.setText(title_desc[0])
            if isinstance(desc_label, QLabel):
                desc_label.setText(title_desc[1])
        if self._editor_title_label is not None:
            self._editor_title_label.setText(self._t("Editor"))
        if self._logs_title_label is not None:
            self._logs_title_label.setText(self._t("Logs"))
        if self._onboarding_stage == "intro":
            self._reset_onboarding_intro_state()
        elif self._onboarding_stage == "services":
            self._show_onboarding_services_stage()
        self.refresh_services()
        self._rebuild_logs_source_combo()

        for key in ("app", "zapret", "tg", "mods", "theme"):
            if key in self._status_badges:
                badge = self._status_badges[key]
                titles = {"app": self._t("App"), "zapret": "Zapret", "tg": "TG Proxy", "mods": "Mods", "theme": self._t("Theme")}
                badge.title = titles[key]
                badge.title_label.setText(titles[key])
        self._mark_dirty("dashboard")

        if self._tray_show_action is not None:
            self._tray_show_action.setText(self._t("Open"))
        if self._tray_toggle_action is not None:
            self._tray_toggle_action.setText(self._t("Components"))
        if self._tray_quit_action is not None:
            self._tray_quit_action.setText(self._t("Exit"))

        if hasattr(self, "files_list") and self.files_list.currentItem() is None:
            self.file_path_label.setText(self._t("Select a file"))

        self._rebuild_tray_menu()

    def _format_general_option_label(self, option: dict[str, str]) -> str:
        favorite = str(option.get("id", "")) in self._favorite_general_ids()
        return general_option_label(option, favorite=favorite)

    def _available_mod_emojis(self) -> list[str]:
        return ["✨", "🪄", "🔥", "⚡", "🧩", "🎮", "🌐", "🛡️", "🚀", "💎", "📦", "🧪"]

    def _resolve_mod_emoji(self, mod_id: str, emoji: str) -> str:
        if emoji in self._available_mod_emojis():
            return emoji
        return self._available_mod_emojis()[abs(hash(mod_id)) % len(self._available_mod_emojis())]

    def _accent_badge_palette(self) -> tuple[str, str, str]:
        accent = QColor(self.context.settings.get().accent_color)
        bg = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 25)"
        border = self.context.settings.get().accent_color
        fg = border
        return bg, border, fg

    def _mod_badge_offset(self, emoji: str) -> tuple[float, float]:
        if emoji == "🎮":
            return 0.0, -1.0
        return 0.0, 0.0

    def _emoji_popup_palette(self) -> tuple[str, str, str, str, str]:
        theme = resolve_theme(self.context.settings.get().theme)
        if theme == "light":
            return "#f5f8fe", "#c8d7ee", "#152033", "#e6eefb", "#d6e4fa"
        if theme == "light blue":
            return "#edf6ff", "#bfd6f4", "#16324f", "#dcecff", "#d0e6fb"
        if theme == "dark":
            return "#1a1d23", "#3d4655", "#eef2fb", "#242a34", "#2b3340"
        if is_light_theme(theme):
            return "#f5f8fe", "#c8d7ee", "#152033", "#e6eefb", "#d6e4fa"
        return "#141f32", "#304463", "#eef2fb", "#1d2740", "#273349"

    def _open_mod_emoji_menu(self, mod_id: str, button: QToolButton) -> None:
        if self._active_emoji_popup is not None:
            try:
                self._active_emoji_popup.close()
            except Exception:
                pass
            self._active_emoji_popup = None
        popup = QFrame(self)
        popup.setWindowFlags(Qt.WindowType.SubWindow | Qt.WindowType.FramelessWindowHint)
        popup.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        bg, border, fg, hover, selected = self._emoji_popup_palette()
        popup.setStyleSheet("QFrame { background: transparent; border: none; }")
        outer = QVBoxLayout(popup)
        outer.setContentsMargins(6, 6, 6, 6)
        frame = QFrame(popup)
        frame.setStyleSheet(
            f"background: {bg}; border: 1px solid {border}; border-radius: 14px;"
        )
        outer.addWidget(frame)
        layout = QGridLayout(frame)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(8)
        current = ""
        for item in self._mods_installed_cache.values():
            if item.id == mod_id:
                current = self._resolve_mod_emoji(mod_id, getattr(item, "emoji", "") or "")
                break
        for index, emoji in enumerate(self._available_mod_emojis()):
            emoji_btn = QToolButton(frame)
            emoji_btn.setText(emoji)
            emoji_btn.setCheckable(True)
            emoji_btn.setChecked(emoji == current)
            emoji_btn.setStyleSheet(
                "QToolButton {"
                f"min-width: 44px; min-height: 44px; max-width: 44px; max-height: 44px;"
                f"border-radius: 12px; background: transparent; border: 1px solid transparent;"
                f"font-size: 20px; color: {fg};"
                "}"
                "QToolButton:hover {"
                f"background: {hover}; border: 1px solid {border}; border-radius: 12px;"
                "}"
                "QToolButton:checked {"
                f"background: {selected}; border: 1px solid {border}; border-radius: 12px;"
                "}"
            )
            emoji_btn.clicked.connect(lambda _=False, mid=mod_id, e=emoji, dlg=popup: self._set_mod_emoji_immediate(mid, e, dlg))
            layout.addWidget(emoji_btn, index // 4, index % 4)
        popup.adjustSize()
        local_pos = self.mapFromGlobal(button.mapToGlobal(button.rect().bottomLeft()))
        popup.move(local_pos + QPoint(-4, 6))
        popup.raise_()
        popup.destroyed.connect(lambda *_: setattr(self, "_active_emoji_popup", None))
        self._active_emoji_popup = popup
        app = QCoreApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        popup.show()

    def _set_mod_emoji_immediate(self, mod_id: str, emoji: str, popup: QWidget | None = None) -> None:
        try:
            self._submit_backend_task("set_mod_emoji", {"mod_id": mod_id, "emoji": emoji}, action_id=f"mod-emoji:{mod_id}")
        except Exception as error:
            self._show_error(self._t("Mods"), str(error))
        finally:
            if popup is not None:
                popup.close()
            self._active_emoji_popup = None
            app = QCoreApplication.instance()
            if app is not None:
                try:
                    app.removeEventFilter(self)
                except Exception:
                    pass

    def _move_mod(self, mod_id: str, direction: int) -> None:
        try:
            self._submit_backend_task("move_mod", {"mod_id": mod_id, "direction": direction}, action_id=f"mod-move:{mod_id}")
        except Exception as error:
            self._show_error(self._t("Mods"), str(error))

    def _favorite_general_ids(self) -> list[str]:
        return list(self.context.settings.get().favorite_zapret_generals or [])

    def _is_general_favorite(self, general_id: str) -> bool:
        return general_id in set(self._favorite_general_ids())

    def _set_general_favorite(self, general_id: str, favorite: bool) -> None:
        favorites = [item for item in self._favorite_general_ids() if item]
        if favorite and general_id not in favorites:
            favorites.append(general_id)
        if not favorite:
            favorites = [item for item in favorites if item != general_id]
        self.context.settings.update(favorite_zapret_generals=favorites)

    def _load_general_options_native(self) -> None:
        """Populate the routing/strategy combos before the first paint."""
        try:
            payload = core_bridge.general_options_json(
                core_bridge.serialize_paths(self.context.paths)
            )
            if payload:
                value = json.loads(payload)
                if isinstance(value, list):
                    self._general_options_cache = [
                        dict(item) for item in value if isinstance(item, dict)
                    ]
        except Exception as error:
            self.context.logging.log(
                "warning", "Failed to load general options from the core", error=str(error)
            )

    def _invalidate_general_options_cache(self) -> None:
        self._general_options_cache = None

    def _sorted_general_options(self) -> list[dict[str, str]]:
        if self._general_options_cache is None:
            return []
        options = list(self._general_options_cache)
        favorites = {item for item in self._favorite_general_ids() if item}
        installed_order = {
            item.id: index
            for index, item in enumerate(self._mods_installed_cache.values())
            if getattr(item, "enabled", False)
        }
        def general_number(name: str) -> int:
            lowered = str(name or "").lower()
            match = re.search(r"alt\s*(\d+)", lowered)
            if match:
                return int(match.group(1))
            if lowered == "general.bat":
                return 0
            return -1

        return sorted(
            options,
            key=lambda item: (
                0 if item["id"] in favorites else 1,
                # Strategies from the Windows pack are translated for nfqws2 and
                # must never outrank the native pack: autotune stops on the first
                # working config and otherwise keeps the first one, so a translated
                # ALT* profile used to win over the native strategy that works.
                1 if str(item.get("bundle_id", "")) == "windows-strategies" else 0,
                0 if str(item.get("bundle_id", "")) == "unified-general" else 2 if str(item.get("bundle_id", "")) == "base" else 1,
                installed_order.get(str(item.get("bundle_id", "")), 9999),
                -general_number(str(item.get("name", ""))),
                (item.get("name") or "").lower(),
            ),
        )

    def _general_options_for_current_service_tests(self, options: list[dict[str, str]]) -> list[dict[str, str]]:
        return options

    def _start_component_loading(self, component_id: str, button: QPushButton, base_text: str) -> None:
        self._component_loading_buttons[component_id] = button
        self._component_loading_base_text[component_id] = base_text
        button.setEnabled(False)
        self._component_loading_frame = 0
        if not self._component_loading_timer.isActive():
            self._component_loading_timer.start()
        self._advance_component_loading()

    def _stop_component_loading(self, component_id: str) -> None:
        button = self._component_loading_buttons.pop(component_id, None)
        base_text = self._component_loading_base_text.pop(component_id, None)
        if button is not None:
            try:
                button.setEnabled(True)
                if base_text is not None:
                    button.setText(base_text)
            except RuntimeError:
                pass
        if not self._component_loading_buttons and self._general_loading_label is None:
            self._component_loading_timer.stop()

    def _animate_label_text(self, label: QLabel, text: str, *, duration: int = 170) -> None:
        try:
            if label.text() == text:
                return
            parent = label.parentWidget()
            if parent is None:
                label.setText(text)
                return
            old = QLabel(parent)
            old.setText(label.text())
            old.setGeometry(label.geometry())
            old.setFont(label.font())
            old.setAlignment(label.alignment())
            old.setObjectName(label.objectName())
            old.setProperty("class", label.property("class"))
            old.setStyleSheet("background: transparent;")
            old.show()
            old.raise_()
            old.style().unpolish(old)
            old.style().polish(old)
            old_opacity = QGraphicsOpacityEffect(old)
            old_opacity.setOpacity(1.0)
            old.setGraphicsEffect(old_opacity)
            fade_old = QPropertyAnimation(old_opacity, b"opacity", self)
            fade_old.setDuration(duration)
            fade_old.setStartValue(1.0)
            fade_old.setEndValue(0.0)
            fade_old.setEasingCurve(QEasingCurve.Type.InCubic)
            blur_effect = getattr(label, "_text_blur_effect", None)
            if blur_effect is None:
                blur_effect = QGraphicsBlurEffect(label)
                blur_effect.setBlurRadius(0.0)
                label.setGraphicsEffect(blur_effect)
                setattr(label, "_text_blur_effect", blur_effect)
            label.setText(text)
            blur_effect.setBlurRadius(7.0)
            blur_anim = QPropertyAnimation(blur_effect, b"blurRadius", self)
            blur_anim.setDuration(duration + 40)
            blur_anim.setStartValue(7.0)
            blur_anim.setEndValue(0.0)
            blur_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            group = QParallelAnimationGroup(self)
            group.addAnimation(fade_old)
            group.addAnimation(blur_anim)
            group.finished.connect(old.deleteLater)
            group.start()
        except Exception:
            label.setText(text)

    def _advance_component_loading(self) -> None:
        frames = ["", ".", "..", "...", "..", "."]
        frame = frames[self._component_loading_frame % len(frames)]
        self._component_loading_frame += 1
        for button in list(self._component_loading_buttons.values()):
            try:
                button.setText(frame)
            except RuntimeError:
                continue
        if self._general_loading_label is not None:
            try:
                self._general_loading_label.setText(f"{self._t('Applying')}{frame}")
            except RuntimeError:
                self._general_loading_label = None
        if not self._component_loading_buttons and self._general_loading_label is None:
            self._component_loading_timer.stop()

    def _minimize_window_native(self) -> None:
        # Minimize straight to the taskbar. A fade-out would leave the window
        # fully invisible yet still foreground for ~130 ms (the reported
        # "disappears for a split second" flicker), and showMinimized() firing
        # a showEvent would trigger the fade-in + bring-to-front logic (see
        # showEvent) that pops the window back up immediately.
        self.showMinimized()

    def _selected_component_id(self) -> str | None:
        item = self.components_list.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _selected_mod_id(self) -> str | None:
        if not hasattr(self, "mods_list"):
            return None
        item = self.mods_list.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _open_files_mode(self, mode: str) -> None:
        if self._file_mode_stack is None:
            return
        if mode == "home":
            self._cancel_file_tag_render()
            self._current_file_list_filter = "all"
            self._file_mode_stack.setCurrentIndex(0)
            self._set_files_mode_loading(False)
            self._toggle_file_search(False)
            if self._files_home_scroll is not None:
                self._files_home_scroll.verticalScrollBar().setValue(0)
            QTimer.singleShot(0, self._sync_files_home_layout)
            return
        if mode in {"advanced", "hosts", "generals"}:
            self._cancel_file_tag_render()
            self._current_file_list_filter = "generals" if mode == "generals" else ("hosts" if mode == "hosts" else "all")
            self._preferred_file_path = str(self._local_hosts_path()) if mode == "hosts" else ""
            self._file_mode_stack.setCurrentIndex(2)
            self._use_file_search_variant("document")
            self._file_search_mode = "document"
            self.file_path_label.setText(
                self._t("Loading General...")
                if mode == "generals"
                else ("Hosts" if mode == "hosts" else self._t("Loading files..."))
            )
            self.file_editor.clear()
            self.files_list.clear()
            self._set_files_mode_loading(True)
            QTimer.singleShot(0, lambda: self._request_page_refresh("files"))
            return
        if mode == "system_hosts":
            self._cancel_file_tag_render()
            self._current_file_list_filter = "system_hosts"
            self._file_mode_stack.setCurrentIndex(2)
            self.file_path_label.setText(str(platform_compat.system_hosts_path()))
            self.file_editor.setReadOnly(True)
            self.file_editor.clear()
            self.files_list.clear()
            self._set_files_mode_loading(True)
            if self._files_save_btn is not None:
                self._files_save_btn.hide()
            if self._files_system_hosts_apply_btn is not None:
                self._files_system_hosts_apply_btn.show()
            if self._files_system_hosts_revert_btn is not None:
                self._files_system_hosts_revert_btn.show()
            self._submit_backend_task("load_system_hosts", action_id="__system_hosts__")
            return
        self.file_editor.setReadOnly(False)
        self._cancel_file_tag_render()
        self._current_file_list_filter = "all"
        if self._files_save_btn is not None:
            self._files_save_btn.show()
        if self._files_system_hosts_apply_btn is not None:
            self._files_system_hosts_apply_btn.hide()
        if self._files_system_hosts_revert_btn is not None:
            self._files_system_hosts_revert_btn.hide()
        self._use_file_search_variant("tags")
        self._file_search_mode = "tags"
        self._current_file_collection = mode
        self._apply_file_collection_meta()
        self._current_file_values_cache = []
        self._render_file_tags([])
        self._file_mode_stack.setCurrentIndex(1)
        self._set_files_mode_loading(True)
        if self._file_tag_scroll is not None:
            self._file_tag_scroll.verticalScrollBar().setValue(0)
        QTimer.singleShot(0, lambda: self._request_page_refresh("files"))

    def _cancel_files_mode_transition(self) -> None:
        if self._files_mode_transition_out is not None:
            try:
                self._files_mode_transition_out.stop()
            except Exception:
                pass
        if self._files_mode_transition_in is not None:
            try:
                self._files_mode_transition_in.stop()
            except Exception:
                pass
        self._files_mode_transition_out = None
        self._files_mode_transition_in = None
        self._files_mode_transition_running = False
        if self._files_mode_opacity_effect is not None:
            self._files_mode_opacity_effect.setOpacity(1.0)

    def _switch_files_mode_index(
        self,
        index: int,
        *,
        before: callable | None = None,
        after: callable | None = None,
    ) -> None:
        stack = self._file_mode_stack
        if stack is None:
            return
        if before is not None:
            before()
        if stack.currentIndex() != index:
            stack.setCurrentIndex(index)
        if index == 1:
            self._refresh_file_collection_view_with_values(self._current_file_values_cache)
        if after is not None:
            QTimer.singleShot(0, after)
        if self._file_search_shell is not None:
            self._file_search_shell.raise_()

    def _refresh_file_collection_view(self) -> None:
        self._refresh_file_collection_view_with_values(self._current_file_values_cache)

    def _sync_files_home_layout(self) -> None:
        if self._files_home_scroll is None:
            return
        host = self._files_home_host if hasattr(self, "_files_home_host") else self._files_home_scroll.widget()
        viewport = self._files_home_scroll.viewport()
        if host is None or viewport is None:
            return
        viewport_width = viewport.width()
        if viewport_width <= 0:
            return
        target_host_width = max(0, viewport_width)
        host.setFixedWidth(target_host_width)
        if host.layout() is not None:
            host.layout().activate()
        viewport.update()

    def _schedule_files_page_geometry(self) -> None:
        for delay in (0, 60, 160):
            QTimer.singleShot(delay, self._prepare_files_page_geometry)

    def _prepare_files_page_geometry(self) -> None:
        if self._file_mode_stack is None and self._files_home_host is None and self._files_home_card is None:
            return
        if self._file_mode_stack is not None and self._file_mode_stack.layout() is not None:
            self._file_mode_stack.layout().activate()
        if self._files_home_host is not None and self._files_home_host.layout() is not None:
            self._files_home_host.layout().activate()
        if self._files_home_card is not None and self._files_home_card.layout() is not None:
            self._files_home_card.layout().activate()
        self._sync_files_home_layout()
        if self._file_tag_scroll is not None and self._file_mode_stack is not None and self._file_mode_stack.currentIndex() == 1:
            self._sync_file_tag_canvas_geometry()
        if self._file_search_shell is not None:
            self._file_search_shell.raise_()

    def _build_components_cached_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {"components": [], "states": []}
        if self._component_defs_cache:
            payload["components"] = [asdict(item) for item in self._component_defs_cache.values()]
        if self._component_states_cache:
            payload["states"] = [asdict(item) for item in self._component_states_cache.values()]
        if getattr(self, "_dns_presets_cache", None):
            payload["dns_presets"] = [dict(item) for item in self._dns_presets_cache]
        return payload

    def _refresh_file_collection_view_with_values(self, values: list[str] | None, *, finish_loading: bool = False) -> None:
        self._apply_file_collection_meta()
        if self._file_tag_input is not None:
            self._file_tag_input.clear()
        self._render_file_tags(values, finish_loading=finish_loading)
        if self._file_search_shell is not None:
            self._file_search_shell.raise_()

    def _apply_file_collection_meta(self) -> None:
        titles = {
            "domains": (
                self._t("Domains"),
                self._t(
                    "Добавляйте домены, которые нужно включить в пользовательский список обхода.",
                    "Add domains that should be included in the user bypass list.",
                ),
            ),
            "exclude_domains": (
                self._t("Exclude domains"),
                self._t(
                    "Здесь можно указать домены, которые нужно исключить из правил Zapret.",
                    "Here you can list domains that should be excluded from Zapret rules.",
                ),
            ),
            "all_ips": (
                self._t("IP lists"),
                self._t(
                    "Здесь можно указать IP-адреса и подсети, которые должны попадать в основной IPSet.",
                    "Here you can list IP addresses and subnets that should be included in the main IPSet.",
                ),
            ),
            "ips": (
                self._t("Exclude IPs"),
                self._t(
                    "Добавляйте IP-адреса и подсети, которые нужно исключить из IPSet.",
                    "Add IP addresses and subnets that should be excluded from IPSet.",
                ),
            ),
        }
        title, subtitle = titles.get(self._current_file_collection, (self._t("Files"), ""))
        if self._file_tag_title is not None:
            self._file_tag_title.setText(title)
        if self._file_tag_subtitle is not None:
            self._file_tag_subtitle.setText(subtitle)
        if self._file_tag_input is not None:
            placeholder = self._t("Type a value and press Enter")
            if self._current_file_collection in {"domains", "exclude_domains"}:
                placeholder = self._t("Type a domain and press Enter")
            elif self._current_file_collection in {"all_ips", "ips"}:
                placeholder = self._t("Type an IP or subnet and press Enter")
            self._file_tag_input.setPlaceholderText(placeholder)

    def _cancel_file_tag_render(self) -> None:
        self._file_tag_render_generation += 1
        try:
            self._file_tag_render_timer.stop()
        except Exception:
            pass
        self._file_tag_render_values = []
        self._file_tag_render_index = 0
        self._file_tag_render_finish_loading = False
        self._file_tag_render_summary = ""
        self._file_tag_display_signature = None

    def _clear_file_tag_widgets(self) -> None:
        if self._file_tag_flow is None:
            return
        while self._file_tag_flow.count():
            item = self._file_tag_flow.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _create_file_tag_chip(self, value: str) -> QFrame:
        chip = QFrame()
        chip.setProperty("class", "modMeta")
        chip.setProperty("tagValue", value)
        chip.setProperty("searchState", "idle")
        chip.setMinimumHeight(42)
        chip.setStyleSheet(
            "QFrame { border-radius: 14px; border: 1px solid rgba(79, 96, 128, 0.24); background: rgba(79, 96, 128, 0.12); }"
            "QFrame[searchState=\"match\"] { border-color: rgba(126, 164, 255, 0.62); background: rgba(126, 164, 255, 0.08); }"
            "QFrame[searchState=\"active\"] { border-color: rgba(88, 101, 242, 0.95); background: rgba(88, 101, 242, 0.18); }"
        )
        chip_layout = QHBoxLayout(chip)
        chip_layout.setContentsMargins(12, 6, 8, 6)
        chip_layout.setSpacing(8)
        label = QLabel(value)
        label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        label.setStyleSheet("background: transparent; border: none; padding: 0px; margin: 0px;")
        chip_layout.addWidget(label)
        settings = self.context.settings.get()
        managed = core_bridge.collections_is_managed(
            core_bridge.serialize_paths(
                self.context.paths, {"tg_proxy_host": settings.tg_proxy_host}
            ),
            self._current_file_collection,
            value,
        )
        if not managed:
            remove_btn = QToolButton()
            remove_btn.setProperty("class", "action")
            remove_btn.setText("×")
            remove_btn.setFixedSize(18, 18)
            remove_btn.setProperty("hoverRadius", 9)
            remove_btn.setStyleSheet(
                "QToolButton { background: transparent; border: none; padding: 0px; margin: 0px; font-size: 14px; font-weight: 600; }"
            )
            remove_btn.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
            remove_btn.clicked.connect(lambda _=False, item=value: self._remove_file_tag(item))
            self._attach_button_animations(remove_btn)
            chip_layout.addWidget(remove_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return chip

    def _create_file_tag_summary_chip(self, text: str) -> QFrame:
        chip = QFrame()
        chip.setProperty("class", "modMeta")
        chip.setProperty("searchState", "idle")
        chip.setMinimumHeight(42)
        chip.setStyleSheet(
            "QFrame { border-radius: 14px; border: 1px solid rgba(126, 164, 255, 0.34); background: rgba(126, 164, 255, 0.08); }"
        )
        layout = QHBoxLayout(chip)
        layout.setContentsMargins(12, 6, 12, 6)
        label = QLabel(text)
        label.setProperty("class", "muted")
        label.setStyleSheet("background: transparent; border: none; padding: 0px; margin: 0px;")
        layout.addWidget(label)
        return chip

    def _visible_file_tag_values(self, values: list[str]) -> tuple[list[str], str]:
        limit = max(100, int(self._file_tag_display_limit))
        query = ""
        if (
            self._file_search_mode == "tags"
            and self._file_search_expanded
            and self._file_search_input is not None
        ):
            query = self._file_search_input.text().strip().lower()
        if query:
            matched = [value for value in values if query in value.lower()]
            if len(matched) > limit:
                return matched[:limit], self._t(
                    f"Показано первые {limit} из {len(matched)} совпадений. Уточните поиск, чтобы сузить список.",
                    f"Showing first {limit} of {len(matched)} matches. Refine search to narrow the list.",
                )
            if len(values) > limit:
                return matched, self._t(
                    f"Найдено {len(matched)} из {len(values)} значений.",
                    f"Found {len(matched)} of {len(values)} values.",
                )
            return matched, ""
        if len(values) > limit:
            return values[:limit], self._t(
                f"Показано первые {limit} из {len(values)} значений. Используйте поиск, чтобы быстро найти нужный IP.",
                f"Showing first {limit} of {len(values)} values. Use search to quickly find the IP you need.",
            )
        return values, ""

    def _render_file_tags(self, values: list[str] | None = None, *, finish_loading: bool = False) -> None:
        if self._file_tag_flow is None:
            return
        resolved_values = list(values if values is not None else self._current_file_values_cache)
        visible_values, summary = self._visible_file_tag_values(resolved_values)
        search_query = ""
        if self._file_search_mode == "tags" and self._file_search_input is not None:
            search_query = self._file_search_input.text().strip().lower()
        display_signature = (search_query, len(visible_values), summary)
        if (
            resolved_values == self._current_file_values_cache
            and self._file_tag_flow.count() == len(visible_values) + (1 if summary else 0)
            and self._file_tag_display_signature == display_signature
            and len(resolved_values) > 0
        ):
            if self._file_search_mode == "tags" and self._file_search_expanded and self._file_search_input is not None and self._file_search_input.text().strip():
                self._refresh_file_search_matches()
            if finish_loading:
                self._set_files_mode_loading(False)
            return
        self._cancel_file_tag_render()
        self._clear_file_tag_widgets()
        self._current_file_values_cache = resolved_values
        self._file_tag_display_signature = display_signature
        self._file_tag_render_values = list(visible_values)
        self._file_tag_render_index = 0
        self._file_tag_render_finish_loading = finish_loading
        self._file_tag_render_summary = summary
        if not self._file_tag_render_values:
            if summary:
                self._file_tag_flow.addWidget(self._create_file_tag_summary_chip(summary))
            if finish_loading:
                self._set_files_mode_loading(False)
            self._sync_file_tag_canvas_geometry()
            if self._file_search_mode == "tags" and self._file_search_expanded and self._file_search_input is not None and self._file_search_input.text().strip():
                self._refresh_file_search_matches()
            return
        self._file_tag_render_timer.start(0)

    def _render_file_tags_chunk(self) -> None:
        if self._file_tag_flow is None or self._file_tag_canvas is None:
            return
        render_generation = self._file_tag_render_generation
        values = self._file_tag_render_values
        if not values:
            return
        chunk_size = 120
        start = self._file_tag_render_index
        end = min(start + chunk_size, len(values))
        for value in values[start:end]:
            self._file_tag_flow.addWidget(self._create_file_tag_chip(value))
        self._file_tag_render_index = end
        if start == 0 and self._file_tag_render_finish_loading:
            self._set_files_mode_loading(False)
        if start == 0 or end >= len(values) or end % 600 == 0:
            self._sync_file_tag_canvas_geometry()
        self._file_tag_canvas.update()
        if self._file_tag_scroll is not None:
            self._file_tag_scroll.viewport().update()
        if end < len(values):
            if render_generation == self._file_tag_render_generation:
                self._file_tag_render_timer.start(0)
            return
        if self._file_tag_render_summary:
            self._file_tag_flow.addWidget(self._create_file_tag_summary_chip(self._file_tag_render_summary))
            self._file_tag_render_summary = ""
        self._file_tag_render_values = []
        self._file_tag_render_index = 0
        finish_loading = self._file_tag_render_finish_loading
        self._file_tag_render_finish_loading = False
        if finish_loading:
            self._set_files_mode_loading(False)
        if self._file_search_mode == "tags" and self._file_search_expanded and self._file_search_input is not None and self._file_search_input.text().strip():
            self._refresh_file_search_matches()

    def _sync_file_tag_canvas_geometry(self) -> None:
        if self._file_tag_scroll is None or self._file_tag_canvas is None or self._file_tag_flow is None:
            return
        self._file_tag_canvas.adjustSize()
        target_width = max(0, self._file_tag_scroll.viewport().width())
        if target_width > 0 and self._file_tag_canvas.width() != target_width:
            self._file_tag_canvas.resize(target_width, self._file_tag_canvas.sizeHint().height())
        self._file_tag_canvas.setMinimumHeight(self._file_tag_canvas.sizeHint().height())
        self._file_tag_scroll.viewport().update()

    def _commit_tag_input(self) -> None:
        if self._file_tag_input is None:
            return
        raw = self._file_tag_input.text().strip()
        if not raw:
            return
        self._file_tag_input.clear()
        self._submit_backend_task(
            "add_collection_values",
            {
                "collection_id": self._current_file_collection,
                "raw": raw,
            },
            action_id="__files_collection__",
        )

    def _remove_file_tag(self, value: str) -> None:
        self._submit_backend_task(
            "remove_collection_value",
            {
                "collection_id": self._current_file_collection,
                "value": value,
            },
            action_id="__files_collection__",
        )

    def _reset_all_file_overrides(self) -> None:
        confirmed = self._ask_yes_no(
            self._t("Reset changes"),
            self._t(
                "Точно вы хотите сбросить все изменения? Это удалит все пользовательские правки, сделанные в разделе Файлы.",
                "Are you sure you want to reset all changes? This will remove all user edits made in the Files section.",
            ),
        )
        if not confirmed:
            return
        self._current_file_values_cache = []
        self._submit_backend_task(
            "reset_user_overrides",
            {"collection_id": self._current_file_collection},
            action_id="__files_collection__",
        )

    def _restart_zapret_if_running(self) -> None:
        try:
            states = self._component_states()
            if states.get("zapret") and states["zapret"].status == "running":
                self._submit_backend_task("restart_zapret_if_running")
        except Exception:
            return

    def _selected_file_path(self) -> str | None:
        item = self.files_list.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _toggle_master_runtime(self) -> None:
        if self._toggle_in_progress or not self._startup_snapshot_ready:
            return
        self._sync_power_aura_geometry()
        states = self._component_states()
        active_ids = self._master_active_components()
        running_ids = {cid for cid in active_ids if states.get(cid) and states[cid].status == "running"}
        self._loading_action = "disconnect" if running_ids else "connect"
        self._partial_restart_count = 0
        self._partial_restart_timer.stop()
        self._toggle_in_progress = True
        self.power_button.setEnabled(False)
        if isinstance(self.power_button, AnimatedPowerButton):
            self.power_button.play_wave(outward=self._loading_action == "connect")
        if self.power_aura is not None:
            self.power_aura.play_wave(outward=self._loading_action == "connect")
        self._loading_frame = 0
        self._loading_timer.start()
        self._advance_loading_caption()
        self._state_generation += 1
        self._submit_backend_task("toggle_master_runtime")

    def _auto_restart_partial(self) -> None:
        if self._toggle_in_progress or not self._startup_snapshot_ready:
            return
        if self._partial_restart_count >= 3:
            return
        states = self._component_states()
        active_ids = self._master_active_components()
        running_ids = {cid for cid in active_ids if states.get(cid) and states[cid].status == "running"}
        if running_ids and len(running_ids) < len(active_ids):
            self._partial_restart_count += 1
            self._component_states_cache = {}
            self._ensure_local_runtime_snapshot()
            self._mark_dirty("dashboard", "components", "tray")

    def _on_master_toggle_finished(self) -> None:
        self._loading_timer.stop()
        self._autostart_watchdog.stop()
        self._toggle_in_progress = False
        self._autostart_in_progress = False
        self.power_button.setEnabled(bool(self._startup_snapshot_ready))
        self._update_power_icon()
        if isinstance(self.power_button, AnimatedPowerButton):
            self.power_button.set_spinner_active(False)
        self.refresh_all()
        self._toggle_status_card.setVisible(False)
        self._toggle_status_label.setText("")
        self._stop_toggle_pulse()
        if self._pending_info_message is not None:
            title, text = self._pending_info_message
            self._pending_info_message = None
            self._show_info(title, text)

    def _on_autostart_watchdog_timeout(self) -> None:
        worker_alive = True
        backend = self.context.backend
        process = getattr(backend, "_process", None) if backend is not None else None
        if process is not None and hasattr(process, "is_alive"):
            try:
                worker_alive = bool(process.is_alive())
            except Exception:
                worker_alive = True
        self.context.logging.log(
            "warning",
            "autostart_watchdog_timeout",
            worker_alive=worker_alive,
        )
        self._autostart_watchdog.stop()
        self._loading_timer.stop()
        self._toggle_in_progress = False
        self._autostart_in_progress = False
        self._profile_restart_pending = False
        self.power_button.setEnabled(bool(self._startup_snapshot_ready))
        self._update_power_icon()
        if isinstance(self.power_button, AnimatedPowerButton):
            self.power_button.set_spinner_active(False)
        self._component_states_cache = {}
        self._ensure_local_runtime_snapshot()
        self._mark_dirty("dashboard", "components", "tray")
        self.refresh_all()
        self._toggle_status_card.setVisible(False)
        self._toggle_status_label.setText("")
        self._stop_toggle_pulse()

    def _advance_loading_caption(self) -> None:
        if not self._toggle_in_progress:
            return
        self._loading_frame += 1
        self.power_button.setProperty("state", "loading")
        if isinstance(self.power_button, AnimatedPowerButton):
            self.power_button.set_loading_state(True, animate=True)
            self.power_button.set_spinner_active(True)
        if self.power_aura is not None:
            self.power_aura.set_idle_pulse_enabled(False)
            self.power_aura.set_status_glow_enabled(True)
        self._update_power_icon()

    def _start_selected_component(self) -> None:
        component_id = self._selected_component_id()
        if component_id:
            self._submit_backend_task("start_component", {"component_id": component_id}, action_id=component_id)

    def _stop_selected_component(self) -> None:
        component_id = self._selected_component_id()
        if component_id:
            self._submit_backend_task("stop_component", {"component_id": component_id}, action_id=component_id)

    def _toggle_selected_component_enabled(self) -> None:
        component_id = self._selected_component_id()
        if component_id:
            self._submit_backend_task("toggle_component_enabled", {"component_id": component_id}, action_id=component_id)

    def _toggle_selected_component_autostart(self) -> None:
        component_id = self._selected_component_id()
        if component_id:
            self._submit_backend_task("toggle_component_autostart", {"component_id": component_id}, action_id=component_id)

    def _toggle_component_card(self, component_id: str, button: QPushButton) -> None:
        if component_id in self._component_loading_buttons:
            return
        self._start_component_loading(component_id, button, button.text())
        self._submit_backend_task("toggle_component_enabled", {"component_id": component_id}, action_id=component_id)

    def _toggle_component_card_worker(self, component_id: str) -> None:
        self._submit_backend_task("toggle_component_enabled", {"component_id": component_id}, action_id=component_id)

    def _install_selected_mod(self) -> None:
        mod_id = self._selected_mod_id()
        if mod_id:
            self._submit_backend_task("install_mod", {"mod_id": mod_id}, action_id=f"mod-install:{mod_id}")

    def _toggle_selected_mod(self) -> None:
        mod_id = self._selected_mod_id()
        if not mod_id:
            return
        installed = dict(self._mods_installed_cache)
        if mod_id not in installed:
            self._show_info(self._t("Mod"), self._t("Install selected mod before enabling it."))
            return
        self._toggle_mod_by_id(mod_id)

    def _remove_selected_mod(self) -> None:
        mod_id = self._selected_mod_id()
        if mod_id:
            self._submit_backend_task("remove_mod", {"mod_id": mod_id}, action_id=f"mod-remove:{mod_id}")

    def _import_mod_any(self) -> None:
        previous_selected_general = str(self.context.settings.get().selected_zapret_general or "")
        chooser = AppDialog(self, self.context, self._t("Add modification"))
        chooser.setMinimumWidth(520)
        chooser_text = QLabel(
            self._t(
                "Выберите удобный источник. Хаб сам вытащит только совместимые TXT, PS1 и BAT-файлы.",
                "Choose the source you want. The hub will keep only compatible TXT, PS1, and BAT files.",
            )
        )
        chooser_text.setWordWrap(True)
        chooser_text.setProperty("class", "muted")
        chooser.body_layout.addWidget(chooser_text)

        buttons = QGridLayout()
        buttons.setHorizontalSpacing(10)
        buttons.setVerticalSpacing(10)
        folder_btn = QPushButton(self._t("Folder"))
        folder_btn.setProperty("class", "primary")
        zip_btn = QPushButton(self._t("ZIP archive"))
        zip_btn.setProperty("class", "primary")
        files_btn = QPushButton(self._t("File(s)"))
        files_btn.setProperty("class", "primary")
        github_btn = QPushButton(self._t("GitHub"))
        github_btn.setProperty("class", "primary")
        cancel_btn = QPushButton(self._t("Cancel"))
        self._attach_button_animations(folder_btn)
        self._attach_button_animations(zip_btn)
        self._attach_button_animations(files_btn)
        self._attach_button_animations(github_btn)
        self._attach_button_animations(cancel_btn)
        buttons.addWidget(folder_btn, 0, 0)
        buttons.addWidget(zip_btn, 0, 1)
        buttons.addWidget(files_btn, 1, 0)
        buttons.addWidget(github_btn, 1, 1)
        buttons.addWidget(cancel_btn, 2, 0, 1, 2)
        chooser.body_layout.addLayout(buttons)

        selected_kind: dict[str, str] = {"kind": ""}
        folder_btn.clicked.connect(lambda: (selected_kind.__setitem__("kind", "folder"), chooser.accept()))
        zip_btn.clicked.connect(lambda: (selected_kind.__setitem__("kind", "zip"), chooser.accept()))
        files_btn.clicked.connect(lambda: (selected_kind.__setitem__("kind", "files"), chooser.accept()))
        github_btn.clicked.connect(lambda: (selected_kind.__setitem__("kind", "github"), chooser.accept()))
        cancel_btn.clicked.connect(chooser.reject)
        chooser.prepare_and_center()
        if chooser.exec() != QDialog.DialogCode.Accepted:
            return

        path = ""
        paths: list[str] = []
        if selected_kind["kind"] == "folder":
            path = QFileDialog.getExistingDirectory(self, self._t("Select modification folder"))
            if path:
                paths = [path]
        elif selected_kind["kind"] == "zip":
            path, _ = QFileDialog.getOpenFileName(
                self,
                self._t("Select modification ZIP archive"),
                filter=self._t("ZIP archive (*.zip)"),
            )
            if path:
                paths = [path]
        elif selected_kind["kind"] == "files":
            paths, _ = QFileDialog.getOpenFileNames(
                self,
                self._t("Select modification files"),
                filter=self._t(*platform_compat.mod_file_filter()),
            )
        elif selected_kind["kind"] == "github":
            repo_url = self._ask_text_value(
                self._t("GitHub modification"),
                self._t("Paste a GitHub repository link."),
                self._t("Example: https://github.com/user/repo"),
            )
            if not repo_url:
                return
            try:
                self._submit_backend_task(
                    "import_mod_from_github",
                    {
                        "repo_url": repo_url,
                        "previous_selected_general": previous_selected_general,
                    },
                    action_id="__mods_import__",
                )
            except Exception as error:
                self._show_error(self._t("Mods"), f"{self._t('Failed to import repository')}:\n{error}")
            return

        if not paths:
            return
        try:
            self._submit_backend_task(
                "import_mod_from_paths",
                {
                    "paths": paths,
                    "previous_selected_general": previous_selected_general,
                },
                action_id="__mods_import__",
            )
        except Exception as error:
            self._show_error(self._t("Mods"), f"{self._t('Failed to import modification')}:\n{error}")

    def _show_mods_catalog_dialog(self) -> None:
        dialog = AppDialog(self, self.context, self._t("Каталог модов", "Mod catalog"))
        dialog.setMinimumWidth(520)
        hint = QLabel(
            self._t(
                "Установленные моды отображаются как сервисы. Здесь можно установить мод из каталога.",
                "Installed mods appear as services. Install a mod from the catalog here.",
            )
        )
        hint.setProperty("class", "muted")
        hint.setWordWrap(True)
        dialog.body_layout.addWidget(hint)
        installed = dict(getattr(self, "_mods_installed_cache", None) or {})
        index = list(getattr(self, "_mods_index_cache", None) or [])
        if not index:
            dialog.body_layout.addWidget(QLabel(self._t("Каталог модов пуст или ещё загружается.", "Mod catalog is empty or still loading.")))
        for item in index:
            if isinstance(item, dict):
                mod_id = str(item.get("id") or "").strip()
                name = str(item.get("name") or mod_id).strip()
                description = str(item.get("description") or "").strip()
            else:
                mod_id = str(getattr(item, "id", "") or "").strip()
                name = str(getattr(item, "name", "") or mod_id).strip()
                description = str(getattr(item, "description", "") or "").strip()
            if not mod_id or "shizapret" in f"{mod_id} {name}".lower():
                continue
            row_host = QWidget()
            row = QHBoxLayout(row_host)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            text_host = QWidget()
            text_layout = QVBoxLayout(text_host)
            text_layout.setContentsMargins(0, 0, 0, 0)
            text_layout.setSpacing(1)
            name_label = QLabel(name)
            text_layout.addWidget(name_label)
            if description:
                desc_label = QLabel(description)
                desc_label.setProperty("class", "muted")
                desc_label.setWordWrap(True)
                text_layout.addWidget(desc_label)
            row.addWidget(text_host, 1)
            is_installed = mod_id in installed
            action = QPushButton(
                self._t("Установлен", "Installed") if is_installed else self._t("Установить", "Install")
            )
            action.setEnabled(not is_installed)
            if not is_installed:
                action.clicked.connect(lambda _=False, mid=mod_id, btn=action: (btn.setEnabled(False), self._install_mod_from_catalog(mid)))
            row.addWidget(action)
            dialog.body_layout.addWidget(row_host)
        close_btn = QPushButton(self._t("Закрыть", "Close"))
        close_btn.clicked.connect(dialog.accept)
        dialog.body_layout.addWidget(close_btn)
        dialog.prepare_and_center()
        dialog.exec()

    def _create_mod_dialog(self) -> None:
        name = self._ask_text_value(
            self._t("New modification"),
            self._t("Enter modification name."),
            self._t("Example: My game fix"),
        )
        if not name:
            return
        author = self._ask_text_value(
            self._t("Modification author"),
            self._t("Who should be listed as author? Leave empty to use \"unknown\"."),
            self._t("unknown"),
        ) or self._t("unknown")

        def created(payload: dict) -> None:
            mod_id = str(payload.get("mod_id", "") or "")
            self._mark_dirty("mods", "components", "files")
            self._request_page_refresh("mods")
            if mod_id:
                self._open_mod_editor(mod_id, payload)

        self._submit_backend_call(
            "create_mod",
            {"name": name, "author": author, "description": ""},
            created,
            lambda error: self._show_error(self._t("Mods"), error),
        )

    def _open_mod_editor(self, mod_id: str, payload: dict | None = None) -> None:
        if payload is not None:
            self._show_mod_editor(mod_id, payload)
            return
        self._submit_backend_call(
            "load_mod_editor",
            {"mod_id": mod_id},
            lambda data: self._show_mod_editor(mod_id, data),
            lambda error: self._show_error(self._t("Mods"), error),
        )

    def _show_mod_editor(self, mod_id: str, payload: dict) -> None:
        entry = payload.get("mod") if isinstance(payload.get("mod"), dict) else {}
        if not entry:
            self._show_error(self._t("Mods"), self._t("Modification not found."))
            return
        dialog = AppDialog(self, self.context, self._t("Modification editor"))
        dialog.setMinimumSize(760, 560)

        form = QFormLayout()
        name_input = QLineEdit(str(entry.get("name") or mod_id))
        author_input = QLineEdit(str(entry.get("author") or self._t("unknown")))
        version_input = QLineEdit(str(entry.get("version") or datetime.utcnow().strftime("%Y.%m.%d")))
        description_input = QTextEdit(str(entry.get("description") or ""))
        description_input.setFixedHeight(86)
        form.addRow(self._t("Name"), name_input)
        form.addRow(self._t("Author"), author_input)
        form.addRow(self._t("Version"), version_input)
        form.addRow(self._t("Description"), description_input)
        dialog.body_layout.addLayout(form)

        split = QHBoxLayout()
        split.setContentsMargins(0, 0, 0, 0)
        split.setSpacing(12)
        files_list = QListWidget()
        files_list.setObjectName("ModFilesList")
        files_list.setMinimumWidth(260)
        files_list.setMaximumWidth(300)
        files_list.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        files_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        files_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        files_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        editor = QTextEdit()
        editor.setObjectName("FileEditor")
        editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        current_path: dict[str, str] = {"path": ""}
        modified: dict[str, bool] = {"value": False}

        def apply_files(files: object) -> None:
            files_list.clear()
            for item in files if isinstance(files, list) else []:
                if not isinstance(item, dict):
                    continue
                rel = str(item.get("path", ""))
                row = QListWidgetItem(f"{rel}\n{self._t('Size')}: {item.get('size', 0)}")
                row.setData(Qt.ItemDataRole.UserRole, rel)
                row.setToolTip(rel)
                files_list.addItem(row)

        def reload_files(after=None) -> None:
            def loaded(data: dict) -> None:
                apply_files(data.get("files"))
                if after is not None:
                    after()

            self._submit_backend_call(
                "load_mod_editor",
                {"mod_id": mod_id},
                loaded,
                lambda error: self._show_error(self._t("Mods"), error),
            )

        def select_file(item: QListWidgetItem | None) -> None:
            rel = str(item.data(Qt.ItemDataRole.UserRole) if item else "")
            current_path["path"] = rel
            if not rel:
                editor.clear()
                return

            def loaded(data: dict) -> None:
                if current_path["path"] != rel:
                    return
                editor.setPlainText(str(data.get("content", "")))

            self._submit_backend_call(
                "read_mod_file",
                {"mod_id": mod_id, "path": rel},
                loaded,
                lambda error: self._show_error(self._t("Mod file"), error),
            )

        files_list.currentItemChanged.connect(lambda item, _prev=None: select_file(item))
        apply_files(payload.get("files"))
        files_fade = ScrollFadeOverlay(files_list)
        files_fade.set_surface_color(_dialog_surface_color(self.context.settings.get().theme))
        editor_fade = ScrollFadeOverlay(editor)
        editor_fade.set_surface_color(_dialog_surface_color(self.context.settings.get().theme))
        dialog._scroll_fade_overlays = [files_fade, editor_fade]  # type: ignore[attr-defined]
        self._smooth_scroll_helpers.append(SmoothScrollController(files_list))
        self._smooth_scroll_helpers.append(SmoothScrollController(editor))
        split.addWidget(files_list, 1)
        split.addWidget(editor, 2)
        dialog.body_layout.addLayout(split, 1)

        buttons = QHBoxLayout()
        save_meta_btn = QPushButton(self._t("Save details"))
        add_file_btn = QPushButton(self._t("Add file"))
        save_file_btn = QPushButton(self._t("Save file"))
        delete_file_btn = QPushButton(self._t("Delete file"))
        close_btn = QPushButton(self._t("Close"))
        for btn in (save_meta_btn, add_file_btn, save_file_btn, delete_file_btn, close_btn):
            self._attach_button_animations(btn)
            buttons.addWidget(btn)
        dialog.body_layout.addLayout(buttons)

        def save_metadata() -> None:
            def saved(_data: dict) -> None:
                self._mark_dirty("mods")
                modified["value"] = True

            self._submit_backend_call(
                "update_mod_metadata",
                {
                    "mod_id": mod_id,
                    "name": name_input.text(),
                    "description": description_input.toPlainText(),
                    "author": author_input.text(),
                    "version": version_input.text(),
                },
                saved,
                lambda error: self._show_error(self._t("Mods"), error),
            )

        def add_file() -> None:
            rel = self._ask_text_value(
                self._t("New file"),
                self._t("Path inside the modification."),
                "lists/list-general.txt",
            )
            if not rel:
                return

            def written(_data: dict) -> None:
                reload_files()
                self._mark_dirty("mods", "components", "files")
                modified["value"] = True

            self._submit_backend_call(
                "write_mod_file",
                {"mod_id": mod_id, "path": rel, "content": ""},
                written,
                lambda error: self._show_error(self._t("Mod file"), error),
            )

        def save_file() -> None:
            rel = current_path["path"]
            if not rel:
                return

            def written(_data: dict) -> None:
                reload_files()
                self._mark_dirty("mods", "components", "files")
                modified["value"] = True

            self._submit_backend_call(
                "write_mod_file",
                {"mod_id": mod_id, "path": rel, "content": editor.toPlainText()},
                written,
                lambda error: self._show_error(self._t("Mod file"), error),
            )

        def delete_file() -> None:
            rel = current_path["path"]
            if not rel:
                return

            def deleted(_data: dict) -> None:
                current_path["path"] = ""
                editor.clear()
                reload_files()
                self._mark_dirty("mods", "components", "files")
                modified["value"] = True

            self._submit_backend_call(
                "delete_mod_file",
                {"mod_id": mod_id, "path": rel},
                deleted,
                lambda error: self._show_error(self._t("Mod file"), error),
            )

        save_meta_btn.clicked.connect(save_metadata)
        add_file_btn.clicked.connect(add_file)
        save_file_btn.clicked.connect(save_file)
        delete_file_btn.clicked.connect(delete_file)
        close_btn.clicked.connect(dialog.accept)
        dialog.prepare_and_center()
        dialog.exec()
        if modified["value"]:
            self._request_page_refresh("mods")

    def _import_mod_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, self._t("Select modification folder"))
        if not path:
            return
        try:
            self._submit_backend_task("import_mod_from_path", {"path": path}, action_id="__mods_import__")
        except Exception as error:
            self._show_error(self._t("Mods"), f"{self._t('Failed to import folder')}:\n{error}")

    def _import_mod_archive(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            self._t("Select modification ZIP archive"),
            filter=self._t("ZIP archive (*.zip)"),
        )
        if not path:
            return
        try:
            self._submit_backend_task("import_mod_from_path", {"path": path}, action_id="__mods_import__")
        except Exception as error:
            self._show_error(self._t("Mods"), f"{self._t('Failed to import archive')}:\n{error}")

    def _rebuild_runtime(self) -> None:
        self._submit_backend_task("rebuild_merge_runtime", action_id="__merge_rebuild__")

    def _show_rollback_backup_dialog(self) -> None:
        """Модалка «Rollback to backup»: выбор бэкапа из списка + Start."""
        from zapret_zen.domain import format_bytes

        dialog = AppDialog(self, self.context, self._t("Откат к бэкапу", "Rollback to backup"))
        try:
            backups = self.context.update_backups.list_update_backups()
        except Exception as error:
            backups = []
            self.context.logging.log("warning", "Rollback dialog: list failed", error=str(error))

        if not backups:
            empty = QLabel(self._t("Нет сохранённых бэкапов обновления.", "No update backups available."))
            empty.setWordWrap(True)
            dialog.body_layout.addWidget(empty)
            close_btn = QPushButton(self._t("Закрыть", "Close"))
            close_btn.setObjectName("DialogSecondaryButton")
            close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            close_btn.setMinimumHeight(36)
            close_btn.clicked.connect(dialog.reject)
            dialog.body_layout.addWidget(close_btn)
            dialog.exec()
            return

        info_lbl = QLabel(self._t(
            "Выберите бэкап для восстановления файлов приложения. Персональные данные (data, mods, configs) не затрагиваются.",
            "Select a backup to restore application files. Personal data (data, mods, configs) is not touched.",
        ))
        info_lbl.setWordWrap(True)
        info_lbl.setProperty("class", "muted")
        dialog.body_layout.addWidget(info_lbl)

        combo = QComboBox()
        combo.setMinimumHeight(36)
        for item in backups:
            created = str(item.created_at or "")[:19].replace("T", " ")
            label = f"{item.version_from} — {created} — {format_bytes(item.size_bytes)}"
            combo.addItem(label, item.id)
        dialog.body_layout.addWidget(combo)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()
        start_btn = QPushButton(self._t("Start"))
        start_btn.setObjectName("DialogPrimaryButton")
        start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        start_btn.setMinimumHeight(36)
        cancel_btn = QPushButton(self._t("Cancel"))
        cancel_btn.setObjectName("DialogSecondaryButton")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setMinimumHeight(36)
        cancel_btn.clicked.connect(dialog.reject)
        btn_row.addWidget(start_btn)
        btn_row.addWidget(cancel_btn)
        dialog.body_layout.addLayout(btn_row)

        def _start() -> None:
            backup_id = str(combo.currentData() or "")
            if not backup_id:
                return
            dialog.accept()
            self._start_manual_rollback(backup_id)

        start_btn.clicked.connect(_start)
        dialog.exec()

    def _start_manual_rollback(self, backup_id: str) -> None:
        """Запускает ручной откат внешним скриптом и завершает приложение."""
        from zapret_zen.services.update_guard import start_manual_rollback

        try:
            started = start_manual_rollback(backup_id)
        except Exception as error:
            self._show_error(self._t("Откат к бэкапу", "Rollback to backup"), str(error))
            return
        if not started:
            self._show_error(
                self._t("Откат к бэкапу", "Rollback to backup"),
                self._t(
                    "Не удалось запустить скрипт отката. Бэкап мог быть удалён.",
                    "Failed to start the rollback script. The backup may have been removed.",
                ),
            )
            return
        self._toast_notification(
            "success",
            self._t("Откат к бэкапу", "Rollback to backup"),
            self._t("Восстановление запущено, приложение перезапустится.", "Restoration started; the app will restart."),
        )
        self._quit_for_update()

    def _check_updates_popup(self) -> None:
        self._start_update_check(manual=True)

    def _update_from_file(self) -> None:
        context = self.context.updates.install_context
        if context.managed_by_package_manager:
            self._show_info(
                self._t("Обновление", "Update"),
                context.block_reason,
            )
            return
        if context.method.value == "windows":
            file_filter = self._t("ZIP archive (*.zip)")
        elif context.method.value == "linux_deb":
            file_filter = self._t("Debian package (*.deb)")
        elif context.method.value == "linux_rpm":
            file_filter = self._t("RPM package (*.rpm)")
        elif context.method.value == "linux_appimage":
            file_filter = self._t("AppImage (*.AppImage)")
        else:
            file_filter = self._t("Release archive (*.tar.gz)")
        path, _ = QFileDialog.getOpenFileName(
            self,
            self._t("Select update file"),
            "",
            file_filter,
        )
        if not path:
            return
        if self._update_prepare_dialog is not None:
            return
        self._update_prepare_cancelled = False
        self._update_prepare_last_fraction = 0.0
        dialog = AppDialog(self, self.context, self._t("Preparing update"))
        label = QLabel(self._t("Preparing update from file..."))
        label.setWordWrap(True)
        dialog.body_layout.addWidget(label)
        bar = QProgressBar()
        bar.setRange(0, 0)
        dialog.body_layout.addWidget(bar)
        cancel_btn = QPushButton(self._t("Cancel"))
        cancel_btn.setObjectName("DialogSecondaryButton")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setMinimumHeight(36)
        cancel_btn.clicked.connect(lambda: self._cancel_update_prepare(dialog))
        dialog.body_layout.addWidget(cancel_btn)
        dialog.prepare_and_center()
        dialog.show()
        self._update_prepare_dialog = dialog
        is_cancelled = lambda: self._update_prepare_cancelled
        thread = threading.Thread(target=self._run_local_update_prepare_worker, args=(path,), kwargs={"is_cancelled": is_cancelled}, daemon=True)
        thread.start()

    def _check_updates_on_start(self) -> None:
        _startup_trace("MainWindow: _check_updates_on_start")
        if self._launch_hidden:
            _startup_trace("MainWindow: _check_updates_on_start skipped (hidden)")
            return
        if not self.context.settings.get().check_updates_on_start:
            _startup_trace("MainWindow: _check_updates_on_start skipped (check_updates_on_start=False)")
            return
        if (
            not self.context.settings.get().auto_update_enabled
            and not self.context.updates.managed_by_package_manager
        ):
            _startup_trace("MainWindow: _check_updates_on_start skipped (auto_update_enabled=False)")
            return
        _startup_trace("MainWindow: _check_updates_on_start launching update check")
        self._start_update_check(manual=False)

    def _start_silent_update_stage(self, release: dict[str, str]) -> None:
        """Тихая фоновая загрузка обновления в staging (без диалогов и прогресса)."""
        if not getattr(self.context.updates, "supports_silent_staging", False):
            return
        if self._update_stage_in_progress:
            return
        if not isinstance(release, dict):
            return
        latest = str(release.get("latest_version", "") or "")
        staged = self.context.updates.staged_update_info()
        if staged and str(staged.get("version", "")) == latest:
            # Уже скачано на прошлом старте — не качаем повторно.
            return
        self._update_stage_in_progress = True
        thread = threading.Thread(target=self._run_silent_update_stage, args=(release,), daemon=True)
        thread.start()

    def _run_silent_update_stage(self, release: dict[str, str]) -> None:
        try:
            prepared = self.context.updates.prepare_update(release)
            self.context.updates.stage_prepared_update(prepared)
            self._ui_signals.update_stage_done.emit({"ok": True, "version": str(prepared.get("version", ""))})
        except Exception as error:
            # Молчаливый retry: сбой (сеть/сервер) не показываем, повторим на
            # следующем старте — требование фонового авто-апдейта.
            self._ui_signals.update_stage_done.emit({"ok": False, "error": str(error)})

    def _on_update_stage_done(self, payload: object) -> None:
        self._update_stage_in_progress = False
        if not isinstance(payload, dict):
            return
        if payload.get("ok"):
            self.context.logging.log(
                "info",
                "App update staged in background (will install on next launch)",
                version=str(payload.get("version", "")),
            )
            return
        self.context.logging.log(
            "warning",
            "Background update download failed; will retry on next launch",
            error=str(payload.get("error", "")),
        )

    def _start_update_check(self, manual: bool) -> None:
        if self._update_check_in_progress:
            return
        self._update_check_in_progress = True
        if manual:
            self._show_update_check_dialog()
        thread = threading.Thread(target=self._run_update_check_worker, args=(manual,), daemon=True)
        thread.start()

    def _run_update_check_worker(self, manual: bool) -> None:
        def emit_progress(fraction: float | None, received: int, total: int, status: str, detail: str = "") -> None:
            self._ui_signals.update_check_progress.emit(
                {"fraction": fraction, "received": received, "total": total, "status": status, "detail": detail}
            )

        try:
            branch = self.context.settings.get().update_branch
            release = self.context.updates.fetch_latest_application_release(update_branch=branch, progress=emit_progress, force=manual)
        except Exception as error:
            release = {
                "status": "error",
                "current_version": __version__,
                "latest_version": __version__,
                "error": str(error),
            }
        self._ui_signals.update_check_done.emit(release, manual)

    def _on_update_check_progress(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        if self._update_check_label is None or not isinstance(self._update_check_label, QLabel):
            return
        status = str(payload.get("status", ""))
        detail = str(payload.get("detail", "") or "")
        self._update_check_label.setText(self._update_status_text(status, detail))

    def _on_update_check_done(self, release: object, manual: bool) -> None:
        self._update_check_in_progress = False
        self._close_update_check_dialog()
        if not isinstance(release, dict):
            if manual:
                self._show_error(self._t("Updates"), self._t("Failed to check for updates."))
            return

        status = str(release.get("status", "error"))
        prompt_key = self._update_prompt_key(release)
        managed = bool(release.get("managed_by_package_manager"))
        if status == "available" and managed:
            dismissed_key = self.context.settings.get().dismissed_app_update_key
            if manual or dismissed_key != prompt_key:
                self._last_prompted_update_version = prompt_key
                self._show_update_prompt(release)
            return
        if status == "up-to-date":
            settings = self.context.settings.get()
            changes: dict[str, object] = {}
            if settings.apply_update_on_next_launch:
                changes["apply_update_on_next_launch"] = False
            if settings.dismissed_app_update_key:
                changes["dismissed_app_update_key"] = ""
            if changes:
                self.context.settings.update(**changes)
        if (
            status == "available"
            and not manual
            and self.context.settings.get().auto_update_enabled
            and getattr(self.context.updates, "supports_silent_staging", False)
        ):
            # Фоновый авто-апдейт: тихо скачиваем в staging, без диалогов.
            # Установка — только на следующем старте (ранний apply-хук в app.py).
            self._start_silent_update_stage(release)
            return
        if (
            status == "available"
            and not manual
            and self.context.settings.get().apply_update_on_next_launch
            and bool(release.get("self_update_allowed", True))
        ):
            self._last_prompted_update_version = prompt_key
            self._start_update_apply(None, release)
            return
        if status == "available":
            dismissed_key = self.context.settings.get().dismissed_app_update_key
            should_prompt = manual or (
                dismissed_key != prompt_key and self._last_prompted_update_version != prompt_key
            )
            if should_prompt:
                self._last_prompted_update_version = prompt_key
                self._show_update_prompt(release)
            return
        if status == "error":
            message = str(release.get("error", self._t("Failed to check for updates.")))
            self._toast_notification("error", self._t("Updates"), message)
            if manual:
                self._show_error(self._t("Updates"), message)
            return
        if manual and status == "up-to-date":
            self._show_info(
                self._t("Updates"),
                self._t(
                    f"У вас уже установлена последняя версия: {release.get('current_version', '')}.",
                    f"You already have the latest version: {release.get('current_version', '')}.",
                ),
            )

    def _show_update_check_dialog(self) -> None:
        if self._update_check_dialog is not None:
            try:
                self._update_check_dialog.prepare_and_center()
                self._update_check_dialog.show()
                self._update_check_dialog.raise_()
                self._update_check_dialog.activateWindow()
            except Exception:
                pass
            return
        dialog = AppDialog(self, self.context, self._t("Updates"))
        label = QLabel(self._t("Checking for updates..."))
        label.setWordWrap(True)
        dialog.body_layout.addWidget(label)
        bar = QProgressBar()
        bar.setRange(0, 0)
        dialog.body_layout.addWidget(bar)
        dialog.prepare_and_center()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        self._update_check_dialog = dialog
        self._update_check_label = label

    def _close_update_check_dialog(self) -> None:
        dialog = self._update_check_dialog
        self._update_check_dialog = None
        self._update_check_label = None
        if dialog is None:
            return
        try:
            dialog.close()
            dialog.deleteLater()
        except Exception:
            pass

    @staticmethod
    def _strip_markdown_images(text: str) -> str:
        text = re.sub(r'<img\s+[^>]*>', '', text, flags=re.IGNORECASE)
        text = re.sub(r'!\[[^\]]*\]\([^)]+\)', '', text)
        return text.strip()

    def _show_update_manager(self) -> None:
        try:
            self._show_update_manager_impl()
        except Exception as exc:
            self._show_error(self._t("Менеджер обновлений", "Update Manager"), str(exc))

    def _show_update_manager_impl(self) -> None:
        dialog = AppDialog(self, self.context, self._t("Менеджер обновлений", "Update Manager"))
        status_label = QLabel(self._t("Проверка обновлений...", "Checking for updates..."))
        status_label.setWordWrap(True)
        dialog.body_layout.addWidget(status_label)

        grid = QGridLayout()
        grid.setSpacing(8)
        headers = [
            QLabel(self._t("Компонент", "Component")),
            QLabel(self._t("Текущая", "Current")),
            QLabel(self._t("Доступна", "Available")),
            QLabel(self._t("Статус", "Status")),
            QLabel(""),
        ]
        for col, h in enumerate(headers):
            h.setProperty("class", "subtitle")
            grid.addWidget(h, 0, col)
        grid.setColumnStretch(0, 2)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        grid.setColumnStretch(3, 1)
        grid.setColumnStretch(4, 1)

        components = [
            ("application", self._t("Приложение", "Application")),
        ]
        self._update_manager_dialog = dialog
        self._update_manager_rows: dict[str, dict[str, object]] = {}
        self._update_manager_results: dict[str, dict[str, str]] = {}
        self._update_manager_done = False
        for idx, (cid, name) in enumerate(components, start=1):
            name_label = QLabel(name)
            current_label = QLabel("—")
            latest_label = QLabel("—")
            status_label_item = QLabel(self._t("Проверка...", "Checking..."))
            update_btn = QPushButton(self._t("Обновить", "Update"))
            update_btn.setObjectName("DialogPrimaryButton")
            update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            update_btn.setMinimumHeight(32)
            update_btn.setEnabled(False)
            grid.addWidget(name_label, idx, 0)
            grid.addWidget(current_label, idx, 1)
            grid.addWidget(latest_label, idx, 2)
            grid.addWidget(status_label_item, idx, 3)
            grid.addWidget(update_btn, idx, 4)
            self._update_manager_rows[cid] = {
                "current": current_label,
                "latest": latest_label,
                "status": status_label_item,
                "btn": update_btn,
            }
        dialog.body_layout.addLayout(grid)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)
        close_btn = QPushButton(self._t("Закрыть", "Close"))
        close_btn.setObjectName("DialogSecondaryButton")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setMinimumHeight(36)
        close_btn.clicked.connect(dialog.reject)
        btn_row.addWidget(close_btn)
        dialog.body_layout.addLayout(btn_row)

        dialog.setMinimumWidth(640)
        dialog.prepare_and_center()

        self._update_manager_poll_timer = QTimer(self)
        self._update_manager_poll_timer.setInterval(200)
        self._update_manager_poll_timer.timeout.connect(self._poll_update_manager_results)

        def _run_checks() -> None:
            for cid, _name in components:
                try:
                    if cid == "application":
                        branch = self.context.settings.get().update_branch
                        release = self.context.updates.fetch_latest_application_release(update_branch=branch)
                        info = {
                            "current_version": __version__,
                            "latest_version": str(release.get("latest_version", __version__)),
                            "status": str(release.get("status", "error")),
                            "body": str(release.get("body", "")),
                            "html_url": str(release.get("html_url", "")),
                            "install_method": str(release.get("install_method", "")),
                            "managed_by_package_manager": bool(release.get("managed_by_package_manager")),
                            "self_update_allowed": bool(release.get("self_update_allowed", True)),
                            "package_manager_hint": str(release.get("package_manager_hint", "")),
                            "error": str(release.get("error", "")),
                        }
                except Exception as exc:
                    info = {"current_version": "—", "latest_version": "—", "status": "error", "error": str(exc)}
                self._update_manager_results[cid] = info

            self._update_manager_done = True

        thread = threading.Thread(target=_run_checks, daemon=True)
        thread.start()
        self._update_manager_poll_timer.start()
        dialog.exec()
        self._update_manager_poll_timer.stop()

    def _poll_update_manager_results(self) -> None:
        try:
            rows = getattr(self, "_update_manager_rows", {})
            results = getattr(self, "_update_manager_results", {})
            connected = getattr(self, "_update_manager_connected_btns", set())
            for cid, w in rows.items():
                info = results.get(cid)
                if not info:
                    continue
                current = str(info.get("current_version", "") or "—")
                latest = str(info.get("latest_version", "") or "—")
                status = str(info.get("status", "error"))
                w["current"].setText(current)
                w["latest"].setText(latest)
                managed = bool(info.get("managed_by_package_manager"))
                allowed = bool(info.get("self_update_allowed", True)) and not managed
                has_update = status == "available"
                if has_update and managed:
                    w["status"].setText(
                        self._t(
                            f"AUR: обновите через {info.get('package_manager_hint') or 'yay -Syu'}",
                            f"AUR: update with {info.get('package_manager_hint') or 'yay -Syu'}",
                        )
                    )
                elif has_update and not allowed:
                    w["status"].setText(
                        self._t("Обновление недоступно", "Update unavailable")
                    )
                elif has_update:
                    w["status"].setText(self._t("Доступно обновление", "Update available"))
                elif status == "up-to-date":
                    w["status"].setText(self._t("Актуально", "Up to date"))
                else:
                    err = str(info.get("error", "")) or self._t("Ошибка", "Error")
                    w["status"].setText(err)
                btn = w["btn"]
                btn.setEnabled(has_update and allowed)
                if has_update and allowed and cid not in connected:
                    connected.add(cid)
                    btn.clicked.connect(lambda c=cid: self._update_manager_apply(c))
            self._update_manager_connected_btns = connected
            if getattr(self, "_update_manager_done", False):
                dialog = getattr(self, "_update_manager_dialog", None)
                status_label_item = dialog.findChild(QLabel) if dialog else None
                if status_label_item:
                    status_label_item.setText(self._t("Проверка завершена.", "Check complete."))
        except Exception:
            pass

    def _update_manager_apply(self, component_id: str) -> None:
        results = dict(getattr(self, "_update_manager_results", {}))
        info = results.get(component_id, {})
        dialog = getattr(self, "_update_manager_dialog", None)
        if dialog is not None:
            dialog.reject()
        if component_id == "application":
            if bool(info.get("managed_by_package_manager")) or not bool(info.get("self_update_allowed", True)):
                self._show_info(
                    self._t("Обновление", "Update"),
                    self.context.updates.install_context.block_reason
                    or str(info.get("package_manager_hint") or ""),
                )
                return
            QTimer.singleShot(150, lambda i=info: self._start_update_apply(None, i))

    @staticmethod
    def _update_prompt_key(release: dict[str, object]) -> str:
        latest_version = str(release.get("latest_version", ""))
        if bool(release.get("is_hotfix")):
            hotfix_id = str(release.get("hotfix_id", ""))
            if hotfix_id:
                return f"{latest_version}:{hotfix_id}"
        return latest_version

    def _show_update_prompt(self, release: dict[str, str]) -> None:
        is_hotfix = bool(release.get("is_hotfix"))
        managed = bool(release.get("managed_by_package_manager"))
        self_update_allowed = bool(release.get("self_update_allowed", True)) and not managed
        dialog = AppDialog(self, self.context, self._t("Hotfix available") if is_hotfix else self._t("Update available"))
        if is_hotfix:
            message_text_ru = (
                "Доступна обновленная сборка текущей версии Zapret-Zen.\n\n"
                f"Версия: {release.get('current_version', '')}\n"
                "Рекомендуется установить hotfix, даже если номер версии не изменился."
            )
            message_text_en = (
                "An updated build of the current Zapret-Zen version is available.\n\n"
                f"Version: {release.get('current_version', '')}\n"
                "Installing this hotfix is recommended even though the version number did not change."
            )
        else:
            message_text_ru = f"Вышла новая версия Zapret-Zen.\n\nТекущая версия: {release.get('current_version', '')}\nНовая версия: {release.get('latest_version', '')}"
            message_text_en = f"A new Zapret-Zen version is available.\n\nCurrent version: {release.get('current_version', '')}\nNew version: {release.get('latest_version', '')}"
        message = QLabel(
            self._t(message_text_ru, message_text_en)
        )
        message.setWordWrap(True)
        dialog.body_layout.addWidget(message)

        if managed or not self_update_allowed:
            package = ""
            hint = str(release.get("package_manager_hint") or "")
            if managed:
                package = str(self.context.updates.install_context.aur_package or "")
            banner_text_ru = (
                "Приложение установлено из AUR"
                + (f" ({package})" if package else "")
                + ". Встроенное обновление отключено — обновитесь через AUR-хелпер: "
                + (hint or "yay -Syu (или paru -Syu)")
                + "."
            )
            banner_text_en = (
                "This build is installed from the AUR"
                + (f" ({package})" if package else "")
                + ". The in-app updater is disabled; update it with your AUR helper: "
                + (hint or "yay -Syu (or paru -Syu)")
                + "."
            )
            if not managed:
                banner_text_ru = "Встроенное обновление недоступно. " + str(release.get("error") or "Обновитесь вручную из релиза.")
                banner_text_en = "The in-app updater is unavailable. " + str(release.get("error") or "Update manually from the release.")
            banner = QLabel(self._t(banner_text_ru, banner_text_en))
            banner.setWordWrap(True)
            banner.setProperty("class", "subtitle")
            banner.setStyleSheet(
                "QLabel { background: rgba(115,128,255,0.12); border: 1px solid rgba(115,128,255,0.35);"
                " border-radius: 8px; padding: 8px 10px; }"
            )
            dialog.body_layout.addWidget(banner)

        releases = release.get("releases", [])
        release_list: list[dict[str, object]] = list(releases) if isinstance(releases, list) else []
        if not release_list:
            release_list = [
                {
                    "version": str(release.get("latest_version", "")).strip(),
                    "body": str(release.get("body", "")).strip(),
                    "html_url": str(release.get("html_url", "")).strip(),
                    "is_latest": True,
                }
            ]
        show_version_list = len(release_list) > 1
        dialog.setMinimumWidth(760 if show_version_list else 620)

        body_shell = QWidget()
        body_shell.setObjectName("UpdatePromptBody")
        body_layout = QHBoxLayout(body_shell)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(10)
        body_shell.setStyleSheet("#UpdatePromptBody { background: transparent; border: none; }")

        versions_list = QListWidget()
        versions_list.setMaximumWidth(170)
        versions_list.setMinimumHeight(160)
        versions_list.setSpacing(6)
        if show_version_list:
            body_layout.addWidget(versions_list, 0)

        notes = QTextEdit()
        notes.setReadOnly(True)
        notes.setMinimumHeight(160)
        notes.setMaximumHeight(260)
        notes.setMinimumWidth(520 if not show_version_list else 0)
        notes.setMaximumWidth(560 if not show_version_list else 16777215)
        notes.setProperty("class", "muted")
        body_layout.addWidget(notes, 1)

        for item in release_list:
            version = str(item.get("version", "")).strip()
            title = version
            if bool(item.get("is_latest")):
                title = f"{version} · {self._t('latest')}"
            if bool(item.get("is_hotfix")):
                title = f"{version} · hotfix"
            row_item = QListWidgetItem(title)
            row_item.setData(Qt.ItemDataRole.UserRole, dict(item))
            row_item.setSizeHint(QSize(140, 38))
            if show_version_list:
                versions_list.addItem(row_item)

        def _render_release(payload: object) -> None:
            if not isinstance(payload, dict):
                notes.clear()
                return
            version = str(payload.get("version", "")).strip()
            body = str(payload.get("body", "")).strip()
            html_url = str(payload.get("html_url", "")).strip()
            parts = [f"v{version}"] if version else []
            if html_url:
                parts.append(html_url)
            if body:
                parts.append("")
                parts.append(body)
            raw_text = "\n".join(parts).strip()
            notes.setMarkdown(self._strip_markdown_images(raw_text))

        def _select_release(item: QListWidgetItem | None) -> None:
            _render_release(item.data(Qt.ItemDataRole.UserRole) if item is not None else {})

        if show_version_list:
            versions_list.currentItemChanged.connect(_select_release)
            if versions_list.count() > 0:
                versions_list.setCurrentRow(0)
        elif release_list:
            _render_release(release_list[0])
        dialog.body_layout.addWidget(body_shell)

        next_launch_checkbox: QCheckBox | None = None
        if self_update_allowed:
            next_launch_checkbox = QCheckBox(self._t("Update on next launch"))
            next_launch_checkbox.setChecked(bool(self.context.settings.get().apply_update_on_next_launch))
            dialog.body_layout.addWidget(next_launch_checkbox)

        row = QHBoxLayout()
        row.addStretch(1)
        close_btn = QPushButton(self._t("Close"))
        link_btn = QPushButton(self._t("Open link"))
        self._attach_button_animations(close_btn)
        self._attach_button_animations(link_btn)
        close_btn.clicked.connect(dialog.reject)
        link_btn.clicked.connect(lambda: self._open_update_link(str(release.get("html_url", ""))))
        row.addWidget(close_btn)
        row.addWidget(link_btn)
        if self_update_allowed:
            update_btn = QPushButton(self._t("Update now"))
            update_btn.setProperty("class", "primary")
            self._attach_button_animations(update_btn)

            def _sync_update_button() -> None:
                assert next_launch_checkbox is not None
                update_btn.setText(
                    self._t("Apply") if next_launch_checkbox.isChecked() else self._t("Update now")
                )

            _sync_update_button()
            assert next_launch_checkbox is not None
            next_launch_checkbox.toggled.connect(lambda _checked=False: _sync_update_button())
            update_btn.clicked.connect(
                lambda: self._start_update_apply(
                    dialog, release, schedule_only=next_launch_checkbox.isChecked()
                )
            )
            row.addWidget(update_btn)
        dialog.body_layout.addLayout(row)
        dialog.prepare_and_center()
        prompt_key = self._update_prompt_key(release)
        result = dialog.exec()
        if result != QDialog.DialogCode.Accepted:
            settings = self.context.settings.get()
            if settings.dismissed_app_update_key != prompt_key:
                settings.dismissed_app_update_key = prompt_key
                self.context.settings.save()

    def _open_update_link(self, url: str) -> None:
        if not url:
            return
        try:
            if sys.platform.startswith("win"):
                import os

                os.startfile(url)  # type: ignore[attr-defined]
            else:
                webbrowser.open(url)
        except Exception:
            webbrowser.open(url)

    def _start_update_apply(self, parent_dialog: AppDialog | None, release: dict[str, str], *, schedule_only: bool = False) -> None:
        if bool(release.get("managed_by_package_manager")) or not bool(release.get("self_update_allowed", True)):
            if parent_dialog is not None:
                parent_dialog.accept()
            context = self.context.updates.install_context
            self._show_info(
                self._t("Обновление", "Update"),
                context.block_reason
                or str(release.get("package_manager_hint") or "")
                or self._t("Встроенное обновление недоступно.", "The in-app updater is unavailable."),
            )
            return
        if parent_dialog is not None:
            parent_dialog.accept()
        if schedule_only:
            self.context.settings.update(apply_update_on_next_launch=True)
            return
        if self.context.settings.get().apply_update_on_next_launch:
            self.context.settings.update(apply_update_on_next_launch=False)
        if self._update_prepare_dialog is not None:
            return
        self._update_prepare_cancelled = False
        self._update_prepare_last_fraction = 0.0
        dialog = AppDialog(self, self.context, self._t("Preparing update"))
        status_label = QLabel(self._update_status_text("download-github", ""))
        status_label.setWordWrap(True)
        dialog.body_layout.addWidget(status_label)
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        dialog.body_layout.addWidget(bar)
        detail_label = QLabel(self._t("Начинаем загрузку обновления...", "Starting update download..."))
        detail_label.setProperty("class", "subtitle")
        detail_label.setWordWrap(True)
        dialog.body_layout.addWidget(detail_label)
        cancel_btn = QPushButton(self._t("Cancel"))
        cancel_btn.setObjectName("DialogSecondaryButton")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setMinimumHeight(36)
        cancel_btn.clicked.connect(lambda: self._cancel_update_prepare(dialog))
        dialog.body_layout.addWidget(cancel_btn)
        dialog.prepare_and_center()
        dialog.show()
        self._update_prepare_dialog = dialog
        self._update_prepare_status_label = status_label
        self._update_prepare_detail_label = detail_label
        self._update_prepare_bar = bar
        thread = threading.Thread(target=self._run_update_prepare_worker, args=(release,), daemon=True)
        thread.start()

    def _cancel_update_prepare(self, dialog: AppDialog) -> None:
        self._update_prepare_cancelled = True
        try:
            dialog.reject()
        except Exception:
            pass

    def _run_update_prepare_worker(self, release: dict[str, str]) -> None:
        def emit_progress(fraction: float | None, received: int, total: int, status: str, detail: str = "") -> None:
            self._ui_signals.update_prepare_progress.emit(
                {"fraction": fraction, "received": received, "total": total, "status": status, "detail": detail}
            )

        try:
            prepared = self.context.updates.prepare_update(
                release,
                progress=emit_progress,
                is_cancelled=lambda: self._update_prepare_cancelled,
            )
            self._ui_signals.update_prepare_done.emit({"ok": True, "prepared": prepared})
        except Exception as error:
            self._ui_signals.update_prepare_done.emit({"ok": False, "error": str(error)})

    def _on_update_prepare_progress(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        if self._update_prepare_dialog is None:
            return
        status = str(payload.get("status", ""))
        detail = str(payload.get("detail", "") or "")
        received = int(payload.get("received", 0) or 0)
        total = int(payload.get("total", 0) or 0)
        fraction = payload.get("fraction")
        if self._update_prepare_status_label is not None:
            self._update_prepare_status_label.setText(self._update_status_text(status, detail))
        if self._update_prepare_bar is not None:
            if isinstance(fraction, (int, float)) and fraction is not None:
                self._update_prepare_bar.setRange(0, 100)
                effective_fraction = max(float(fraction), getattr(self, "_update_prepare_last_fraction", 0.0))
                self._update_prepare_last_fraction = effective_fraction
                self._update_prepare_bar.setValue(int(round(max(0.0, min(1.0, effective_fraction)) * 100)))
            else:
                self._update_prepare_bar.setRange(0, 0)
        if self._update_prepare_detail_label is not None:
            if status in ("download-github", "download-sourceforge", "download-codeberg", "download-zapret"):
                if total > 0:
                    percent = int(round(received / total * 100)) if total else 0
                    self._update_prepare_detail_label.setText(
                        self._t(
                            f"Скачано {received} из {total} байт ({percent}%)",
                            f"Downloaded {received} of {total} bytes ({percent}%)",
                        )
                    )
                else:
                    self._update_prepare_detail_label.setText(
                        self._t(f"Скачано {received} байт", f"Downloaded {received} bytes")
                    )
            elif status == "verify":
                self._update_prepare_detail_label.setText(detail or self._t("Проверка SHA-256...", "Checking SHA-256..."))
            elif status == "checksums":
                self._update_prepare_detail_label.setText(
                    self._t("Сверка с SHA256SUMS.txt...", "Matching SHA256SUMS.txt...")
                )
            elif status == "extract":
                self._update_prepare_detail_label.setText(
                    self._t("Распаковка и установка компонентов...", "Extracting and installing components...")
                )
            else:
                self._update_prepare_detail_label.setText("")

    def _update_status_text(self, status: str, detail: str) -> str:
        if status == "check-github":
            return self._t(
                "Проверка доступности GitHub...",
                "Checking GitHub availability...",
            )
        if status == "check-github-fallback":
            return self._t(
                "GitHub недоступен. Проверка SourceForge...",
                "GitHub is unreachable. Checking SourceForge...",
            )
        if status == "check-codeberg":
            return self._t(
                "GitHub и SourceForge недоступны. Проверка зеркала на Codeberg...",
                "GitHub and SourceForge are unreachable. Checking the Codeberg mirror...",
            )
        if status == "download-github":
            return self._t(
                "Скачивание обновления с GitHub...",
                "Downloading the update from GitHub...",
            )
        if status == "download-sourceforge":
            return self._t(
                "Скачивание обновления с SourceForge...",
                "Downloading the update from SourceForge...",
            )
        if status == "download-codeberg":
            return self._t(
                "Скачивание обновления с зеркала на Codeberg...",
                "Downloading the update from the Codeberg mirror...",
            )
        if status == "download-zapret":
            if "codeberg" in detail.lower():
                return self._t(
                    "Включение Zapret для обхода блокировки Codeberg...",
                    "Enabling Zapret to bypass Codeberg blocking...",
                )
            if "sourceforge" in detail.lower():
                return self._t(
                    "Включение Zapret для обхода блокировки SourceForge...",
                    "Enabling Zapret to bypass SourceForge blocking...",
                )
            return self._t(
                "Включение Zapret для обхода блокировки GitHub...",
                "Enabling Zapret to bypass GitHub blocking...",
            )
        if status == "checksums":
            return self._t(
                "Загрузка контрольных сумм релиза...",
                "Downloading the release checksums...",
            )
        if status == "verify":
            return self._t(
                "Проверка целостности обновления...",
                "Verifying the update integrity...",
            )
        if status == "install-package":
            return self._t(
                "Установка пакета через менеджер пакетов...",
                "Installing the package through the package manager...",
            )
        if status == "install-tar":
            return self._t(
                "Подготовка замены файлов приложения...",
                "Preparing to replace the application files...",
            )
        if status == "install-appimage":
            return self._t(
                "Замена файла AppImage...",
                "Replacing the AppImage file...",
            )
        if status == "extract":
            return self._t(
                "Распаковка и установка компонентов...",
                "Extracting and installing components...",
            )
        return self._t("Подготовка обновления...", "Preparing the update...")

    def _run_local_update_prepare_worker(self, zip_path: str, *, is_cancelled: Callable[[], bool] | None = None) -> None:
        try:
            prepared = self.context.updates.prepare_local_update(zip_path)
            self._ui_signals.update_prepare_done.emit({"ok": True, "prepared": prepared})
        except Exception as error:
            self._ui_signals.update_prepare_done.emit({"ok": False, "error": str(error)})

    def _on_update_prepare_done(self, payload: object) -> None:
        if getattr(self, "_update_prepare_cancelled", False):
            self._update_prepare_cancelled = False
            self._update_prepare_dialog = None
            self._update_prepare_status_label = None
            self._update_prepare_detail_label = None
            self._update_prepare_bar = None
            self._update_prepare_last_fraction = 0.0
            return
        if self._update_prepare_dialog is not None:
            self._update_prepare_dialog.accept()
            self._update_prepare_dialog = None
        self._update_prepare_status_label = None
        self._update_prepare_detail_label = None
        self._update_prepare_bar = None
        self._update_prepare_last_fraction = 0.0
        if not isinstance(payload, dict) or not payload.get("ok"):
            message = str((payload or {}).get("error", self._t("Failed to prepare the update."))) if isinstance(payload, dict) else self._t("Failed to prepare the update.")
            self._toast_notification("error", self._t("Updates"), message)
            self._show_error(
                self._t("Updates"),
                message,
            )
            return
        prepared = payload.get("prepared")
        if not isinstance(prepared, dict):
            self._show_error(self._t("Updates"), self._t("Invalid update package."))
            return
        if str(prepared.get("install_method") or "").startswith("linux_"):
            self._start_linux_update_install(prepared)
            return
        try:
            self._launch_update_with_backup(prepared)
        except Exception as error:
            self._toast_notification("error", self._t("Updates"), str(error))
            self._show_error(self._t("Updates"), str(error))
            return
        self._toast_notification("success", self._t("Updates"), self._t("Update is prepared, restarting the app."))
        self._quit_for_update()

    def _start_linux_update_install(self, prepared: dict[str, object]) -> None:
        if self._update_install_dialog is not None:
            return
        dialog = AppDialog(self, self.context, self._t("Установка обновления", "Installing update"))
        label = QLabel(self._t("Установка обновления...", "Installing the update..."))
        label.setWordWrap(True)
        dialog.body_layout.addWidget(label)
        bar = QProgressBar()
        bar.setRange(0, 0)
        dialog.body_layout.addWidget(bar)
        hint = str(
            self.context.updates.install_context.package_manager_hint
            if self.context.updates.install_context.requires_elevation
            else ""
        )
        if hint:
            hint_label = QLabel(
                self._t(
                    "Может потребоваться пароль администратора (pkexec).",
                    "Administrator authentication may be required (pkexec).",
                )
            )
            hint_label.setProperty("class", "subtitle")
            hint_label.setWordWrap(True)
            dialog.body_layout.addWidget(hint_label)
        dialog.prepare_and_center()
        dialog.show()
        self._update_install_dialog = dialog
        self._update_install_label = label
        self._update_install_bar = bar
        thread = threading.Thread(
            target=self._run_linux_install_worker, args=(prepared,), daemon=True
        )
        thread.start()

    def _run_linux_install_worker(self, prepared: dict[str, object]) -> None:
        def emit_progress(
            fraction: float | None, received: int, total: int, status: str, detail: str = ""
        ) -> None:
            self._ui_signals.update_install_progress.emit(
                {
                    "fraction": fraction,
                    "received": received,
                    "total": total,
                    "status": status,
                    "detail": detail,
                }
            )

        try:
            result = self.context.updates.launch_update(prepared, progress=emit_progress)
            self._ui_signals.update_install_done.emit({"ok": True, "result": result})
        except Exception as error:
            self._ui_signals.update_install_done.emit({"ok": False, "error": str(error)})

    def _on_update_install_progress(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        status = str(payload.get("status", ""))
        detail = str(payload.get("detail", "") or "")
        if self._update_install_label is not None:
            self._update_install_label.setText(self._update_status_text(status, detail))
        if self._update_install_bar is not None:
            fraction = payload.get("fraction")
            if isinstance(fraction, (int, float)):
                self._update_install_bar.setRange(0, 100)
                self._update_install_bar.setValue(
                    int(round(max(0.0, min(1.0, float(fraction))) * 100))
                )
            else:
                self._update_install_bar.setRange(0, 0)

    def _on_update_install_done(self, payload: object) -> None:
        dialog = self._update_install_dialog
        self._update_install_dialog = None
        self._update_install_label = None
        self._update_install_bar = None
        if dialog is not None:
            try:
                dialog.accept()
                dialog.deleteLater()
            except Exception:
                pass
        if not isinstance(payload, dict) or not payload.get("ok"):
            message = (
                str(payload.get("error", self._t("Failed to install the update.")))
                if isinstance(payload, dict)
                else self._t("Failed to install the update.")
            )
            self._toast_notification("error", self._t("Updates"), message)
            self._show_error(self._t("Updates"), message)
            return
        self._toast_notification(
            "success",
            self._t("Updates"),
            self._t("Обновление установлено, приложение перезапустится.", "Update installed; the app will restart."),
        )
        self._quit_for_update()

    def _launch_update_with_backup(self, prepared: dict[str, str]) -> None:
        """Создаёт бэкап текущей версии, пишет фазу installed и запускает апдейтер.

        Бэкап — источник истины для авто-отката, если новая версия не стартует.
        В dev-режиме бэкап не создаётся (git-репо), фаза пишется без backup_id.
        """
        from zapret_zen import __version__ as _cur_version
        from zapret_zen.services.update_guard import clear_update_state, write_update_state

        if not sys.platform.startswith("win"):
            self.context.updates.launch_update(prepared)
            return

        backup_id = ""
        try:
            info = self.context.update_backups.create_update_backup(_cur_version)
            if info is not None:
                backup_id = info.id
                keep = int(getattr(self.context.settings.get(), "update_backup_keep_count", 2))
                self.context.update_backups.prune(keep)
        except Exception as backup_error:
            self.context.logging.log("warning", "Update backup creation failed", error=str(backup_error))

        try:
            self.context.updates.launch_update(prepared)
        except Exception:
            try:
                clear_update_state()
            except Exception:
                pass
            raise
        write_update_state(
            phase="installed",
            backup_id=backup_id,
            version=str(prepared.get("version", "")),
            attempts=0,
        )

    def _run_diagnostics_popup(self) -> None:
        def shown(payload: dict) -> None:
            results = payload.get("results")
            lines: list[str] = []
            for item in results if isinstance(results, list) else []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "") or "")
                status = str(item.get("status", "") or "")
                message = str(item.get("message", "") or "")
                lines.append(f"{name}: {status}" + (f" ({message})" if message else ""))
            self._show_info(
                self._t("Diagnostics"),
                "\n".join(lines) or self._t("No diagnostics data."),
            )

        self._submit_backend_call(
            "run_self_check",
            None,
            shown,
            lambda error: self._show_error(self._t("Diagnostics"), error),
        )

    def _load_selected_file(self, *_args: object) -> None:
        full_path = self._selected_file_path()
        if not full_path:
            return
        item = self.files_list.currentItem()
        label_text = item.text().split("\n")[0] if item else full_path
        self.file_path_label.setText(label_text)
        if self.rename_file_btn is not None:
            self.rename_file_btn.setEnabled(Path(full_path) != self._local_hosts_path())
        self._request_file_content(full_path)

    def _save_current_file(self) -> None:
        if self._current_file_list_filter == "system_hosts":
            return
        full_path = self._selected_file_path()
        if not full_path:
            self._show_info(self._t("Files"), self._t("Select a file before saving."))
            return
        self._submit_backend_task(
            "write_file_text",
            {"path": full_path, "content": self.file_editor.toPlainText()},
            action_id="__file_saved__",
        )

    def _apply_system_hosts(self) -> None:
        self._submit_backend_task("apply_system_hosts", {"action": "apply"})

    def _revert_system_hosts(self) -> None:
        self._submit_backend_task("apply_system_hosts", {"action": "revert"})

    def _toggle_file_search(self, expanded: bool | None = None) -> None:
        panel = self._file_search_panel
        field = self._file_search_input
        if panel is None or field is None:
            return
        if self._file_search_shell is not None:
            self._file_search_shell.raise_()
        target_expanded = (not self._file_search_expanded) if expanded is None else bool(expanded)
        self._file_search_expanded = target_expanded
        panel.setProperty("expanded", target_expanded)
        panel.style().unpolish(panel)
        panel.style().polish(panel)
        if self._file_search_anim is not None:
            self._file_search_anim.stop()
            self._file_search_anim = None
        if target_expanded:
            field.setVisible(True)
            target_width = self._current_file_search_expanded_width()
        else:
            self._clear_file_search(reset_text=True)
            target_width = 44
        group = QParallelAnimationGroup(self)
        for prop_name in (b"minimumWidth", b"maximumWidth"):
            anim = QPropertyAnimation(panel, prop_name, self)
            anim.setDuration(180 if target_expanded else 120)
            current = panel.minimumWidth() if prop_name == b"minimumWidth" else panel.maximumWidth()
            anim.setStartValue(current)
            anim.setEndValue(target_width)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic if target_expanded else QEasingCurve.Type.InCubic)
            group.addAnimation(anim)

        def _after() -> None:
            if not target_expanded:
                field.setVisible(False)
                if self._file_search_prev_btn is not None:
                    self._file_search_prev_btn.setVisible(False)
                if self._file_search_next_btn is not None:
                    self._file_search_next_btn.setVisible(False)
                app = QCoreApplication.instance()
                if app is not None:
                    try:
                        app.removeEventFilter(self)
                    except Exception:
                        pass
            else:
                app = QCoreApplication.instance()
                if app is not None:
                    try:
                        app.installEventFilter(self)
                    except Exception:
                        pass
                field.setFocus(Qt.FocusReason.MouseFocusReason)
                field.selectAll()
                self._update_file_search_controls()
                if field.text().strip():
                    self._refresh_file_search_matches()

        group.finished.connect(_after)
        group.start()
        self._file_search_anim = group

    def _register_file_search_variant(
        self,
        name: str,
        *,
        shell: QWidget,
        panel: QFrame,
        toggle: QToolButton,
        field: QLineEdit,
        prev_btn: QToolButton,
        next_btn: QToolButton,
    ) -> None:
        self._file_search_variants[name] = {
            "shell": shell,
            "panel": panel,
            "toggle": toggle,
            "field": field,
            "prev": prev_btn,
            "next": next_btn,
        }

    def _use_file_search_variant(self, name: str) -> None:
        variant = self._file_search_variants.get(name)
        if variant is None:
            return
        self._file_search_shell = variant["shell"]
        self._file_search_panel = variant["panel"]  # type: ignore[assignment]
        self._file_search_toggle = variant["toggle"]  # type: ignore[assignment]
        self._file_search_input = variant["field"]  # type: ignore[assignment]
        self._file_search_prev_btn = variant["prev"]  # type: ignore[assignment]
        self._file_search_next_btn = variant["next"]  # type: ignore[assignment]
        if self._file_search_panel is not None:
            expanded = bool(self._file_search_expanded)
            self._file_search_panel.setProperty("expanded", expanded)
            expanded_width = self._current_file_search_expanded_width()
            self._file_search_panel.setMinimumWidth(expanded_width if expanded else 44)
            self._file_search_panel.setMaximumWidth(expanded_width if expanded else 44)
        if self._file_search_input is not None:
            self._file_search_input.setVisible(bool(self._file_search_expanded))
        if self._file_search_shell is not None:
            self._file_search_shell.raise_()
        self._apply_file_search_style()
        self._update_file_search_controls()

    def _build_file_search_variant(self, parent: QWidget, *, placeholder: str) -> tuple[QWidget, QFrame, QToolButton, QLineEdit, QToolButton, QToolButton]:
        search_shell = QWidget(parent)
        search_shell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        search_shell.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        search_shell.setAutoFillBackground(False)
        search_shell.setStyleSheet("background: transparent;")
        search_layout = QHBoxLayout(search_shell)
        search_layout.setContentsMargins(0, 0, 0, 0)
        search_layout.setSpacing(8)
        search_layout.addStretch(1)

        search_panel = QFrame(search_shell)
        search_panel.setObjectName("FileSearchPanel")
        search_panel.setProperty("expanded", False)
        search_panel.setProperty("searchState", "idle")
        search_panel.setMaximumWidth(44)
        search_panel.setMinimumWidth(44)
        search_panel.setMinimumHeight(38)
        search_panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        search_panel_layout = QHBoxLayout(search_panel)
        search_panel_layout.setContentsMargins(8, 4, 4, 4)
        search_panel_layout.setSpacing(4)

        search_input = QLineEdit()
        search_input.setPlaceholderText(placeholder)
        search_input.setFixedWidth(156)
        search_input.setVisible(False)
        search_input.installEventFilter(self)
        search_input.textChanged.connect(self._on_file_search_text_changed)
        search_panel_layout.addWidget(search_input)

        search_prev_btn = QToolButton()
        search_prev_btn.setProperty("class", "action")
        search_prev_btn.setArrowType(Qt.ArrowType.UpArrow)
        search_prev_btn.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
        search_prev_btn.setVisible(False)
        search_prev_btn.clicked.connect(lambda: self._jump_file_search_match(-1))
        search_panel_layout.addWidget(search_prev_btn)

        search_next_btn = QToolButton()
        search_next_btn.setProperty("class", "action")
        search_next_btn.setArrowType(Qt.ArrowType.DownArrow)
        search_next_btn.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
        search_next_btn.setVisible(False)
        search_next_btn.clicked.connect(lambda: self._jump_file_search_match(1))
        search_panel_layout.addWidget(search_next_btn)

        search_toggle = QToolButton()
        search_toggle.setProperty("class", "action")
        search_toggle.setIcon(self._icon("search.svg"))
        search_toggle.setIconSize(QSize(16, 16))
        search_toggle.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
        search_toggle.clicked.connect(lambda _=False: self._toggle_file_search())
        search_panel_layout.addWidget(search_toggle)

        search_layout.addWidget(search_panel, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        self._attach_button_animations(search_prev_btn)
        self._attach_button_animations(search_next_btn)
        self._attach_button_animations(search_toggle)
        return search_shell, search_panel, search_toggle, search_input, search_prev_btn, search_next_btn

    def _clear_file_search(self, *, reset_text: bool) -> None:
        if reset_text and self._file_search_input is not None:
            self._file_search_input.blockSignals(True)
            self._file_search_input.clear()
            self._file_search_input.blockSignals(False)
        self._file_search_matches = []
        self._file_search_index = -1
        self._file_tag_search_matches = []
        self._file_tag_search_index = -1
        self.file_editor.setExtraSelections([])
        self._apply_tag_search_highlights()
        if self._file_search_panel is not None:
            self._file_search_panel.setProperty("searchState", "idle")
            self._file_search_panel.style().unpolish(self._file_search_panel)
            self._file_search_panel.style().polish(self._file_search_panel)
        self._update_file_search_controls()

    def _on_file_search_text_changed(self, _text: str) -> None:
        if self._file_search_mode == "tags":
            self._render_file_tags(self._current_file_values_cache)
            return
        self._refresh_file_search_matches()

    def _on_file_editor_text_changed(self) -> None:
        if self._file_search_expanded and self._file_search_input is not None and self._file_search_input.text().strip():
            self._refresh_file_search_matches()

    def _refresh_file_search_matches(self) -> None:
        if self._file_search_input is None:
            return
        query = self._file_search_input.text().strip()
        if not query:
            self._clear_file_search(reset_text=False)
            return
        if self._file_search_mode == "tags":
            self._refresh_tag_search_matches(query)
            return
        self._file_search_matches = []
        document = self.file_editor.document()
        cursor = QTextCursor(document)
        while True:
            cursor = document.find(query, cursor, QTextDocument.FindFlag(0))
            if cursor.isNull():
                break
            self._file_search_matches.append((cursor.selectionStart(), cursor.selectionEnd()))
        if not self._file_search_matches:
            self.file_editor.setExtraSelections([])
            self._file_search_index = -1
            if self._file_search_panel is not None:
                self._file_search_panel.setProperty("searchState", "empty")
                self._file_search_panel.style().unpolish(self._file_search_panel)
                self._file_search_panel.style().polish(self._file_search_panel)
            self._update_file_search_controls()
            return
        if self._file_search_panel is not None:
            self._file_search_panel.setProperty("searchState", "ok")
            self._file_search_panel.style().unpolish(self._file_search_panel)
            self._file_search_panel.style().polish(self._file_search_panel)
        self._file_search_index = 0
        self._apply_file_search_highlights()
        self._focus_file_search_match(self._file_search_index)
        self._update_file_search_controls()

    def _refresh_tag_search_matches(self, query: str) -> None:
        self._file_tag_search_matches = []
        query_lower = query.lower()
        if self._file_tag_flow is not None:
            for idx in range(self._file_tag_flow.count()):
                item = self._file_tag_flow.itemAt(idx)
                widget = item.widget() if item is not None else None
                if isinstance(widget, QFrame):
                    value = str(widget.property("tagValue") or "")
                    if query_lower in value.lower():
                        self._file_tag_search_matches.append(widget)
        if not self._file_tag_search_matches:
            self._file_tag_search_index = -1
            if self._file_search_panel is not None:
                self._file_search_panel.setProperty("searchState", "empty")
                self._file_search_panel.style().unpolish(self._file_search_panel)
                self._file_search_panel.style().polish(self._file_search_panel)
            self._apply_tag_search_highlights()
            self._update_file_search_controls()
            return
        if self._file_search_panel is not None:
            self._file_search_panel.setProperty("searchState", "ok")
            self._file_search_panel.style().unpolish(self._file_search_panel)
            self._file_search_panel.style().polish(self._file_search_panel)
        self._file_tag_search_index = 0
        self._apply_tag_search_highlights()
        self._focus_tag_search_match(self._file_tag_search_index)
        self._update_file_search_controls()

    def _apply_file_search_highlights(self) -> None:
        selections: list[QTextEdit.ExtraSelection] = []
        for index, (start, end) in enumerate(self._file_search_matches):
            cursor = self.file_editor.textCursor()
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            selection = QTextEdit.ExtraSelection()
            selection.cursor = cursor
            fmt = QTextCharFormat()
            if index == self._file_search_index:
                fmt.setBackground(QColor(88, 101, 242, 145))
                fmt.setForeground(QColor("#ffffff"))
            else:
                fmt.setBackground(QColor(126, 164, 255, 72))
            selection.format = fmt
            selections.append(selection)
        self.file_editor.setExtraSelections(selections)

    def _apply_tag_search_highlights(self) -> None:
        if self._file_tag_flow is None:
            return
        active_widget = None
        if 0 <= self._file_tag_search_index < len(self._file_tag_search_matches):
            active_widget = self._file_tag_search_matches[self._file_tag_search_index]
        for idx in range(self._file_tag_flow.count()):
            item = self._file_tag_flow.itemAt(idx)
            widget = item.widget() if item is not None else None
            if not isinstance(widget, QFrame):
                continue
            if widget is active_widget:
                state = "active"
            elif widget in self._file_tag_search_matches:
                state = "match"
            else:
                state = "idle"
            widget.setProperty("searchState", state)
            widget.style().unpolish(widget)
            widget.style().polish(widget)
            widget.update()

    def _focus_file_search_match(self, index: int) -> None:
        if index < 0 or index >= len(self._file_search_matches):
            return
        start, end = self._file_search_matches[index]
        cursor = self.file_editor.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        self.file_editor.setTextCursor(cursor)
        self.file_editor.ensureCursorVisible()

    def _focus_tag_search_match(self, index: int) -> None:
        if index < 0 or index >= len(self._file_tag_search_matches):
            return
        widget = self._file_tag_search_matches[index]
        if self._file_tag_scroll is not None:
            self._file_tag_scroll.ensureWidgetVisible(widget, 12, 12)

    def _jump_file_search_match(self, step: int) -> None:
        if self._file_search_mode == "tags":
            if not self._file_tag_search_matches:
                return
            self._file_tag_search_index = (self._file_tag_search_index + step) % len(self._file_tag_search_matches)
            self._apply_tag_search_highlights()
            self._focus_tag_search_match(self._file_tag_search_index)
            self._update_file_search_controls()
            return
        if not self._file_search_matches:
            return
        self._file_search_index = (self._file_search_index + step) % len(self._file_search_matches)
        self._apply_file_search_highlights()
        self._focus_file_search_match(self._file_search_index)
        self._update_file_search_controls()

    def _update_file_search_controls(self) -> None:
        count = len(self._file_tag_search_matches) if self._file_search_mode == "tags" else len(self._file_search_matches)
        multi = count > 1 and self._file_search_expanded
        if self._file_search_prev_btn is not None:
            self._file_search_prev_btn.setVisible(multi)
            self._file_search_prev_btn.setEnabled(count > 1)
        if self._file_search_next_btn is not None:
            self._file_search_next_btn.setVisible(multi)
            self._file_search_next_btn.setEnabled(count > 1)
        if self._file_search_input is not None:
            self._file_search_input.setFixedWidth(156 if not multi else 170)
        if self._file_search_panel is not None and self._file_search_expanded:
            width = self._current_file_search_expanded_width()
            self._file_search_panel.setMinimumWidth(width)
            self._file_search_panel.setMaximumWidth(width)

    def _current_file_search_expanded_width(self) -> int:
        count = len(self._file_tag_search_matches) if self._file_search_mode == "tags" else len(self._file_search_matches)
        return 278 if count > 1 else 214

    def _rename_current_file(self) -> None:
        full_path = self._selected_file_path()
        if not full_path:
            self._show_info(self._t("Files"), self._t("Select a file before renaming."))
            return
        path = Path(full_path)
        new_name, ok = QInputDialog.getText(
            self,
            self._t("Переименовать файл", "Rename file"),
            self._t("Новое имя файла:", "New file name:"),
            text=path.name,
        )
        if not ok:
            return
        new_name = new_name.strip()
        if not new_name or new_name == path.name:
            return
        target = path.with_name(new_name)
        if target.exists():
            self._show_warning(self._t("Files"), self._t("A file with this name already exists."))
            return
        try:
            path.rename(target)
            self.context.logging.log("info", "File renamed", source=str(path), target=str(target))
            self._set_files_mode_loading(True)
            self._request_page_refresh("files")
            self.refresh_logs()
        except Exception as error:
            self._show_error(self._t("Files"), f"{self._t('Failed to rename file')}:\n{error}")

    def schedule_refresh_all(self) -> None:
        self._refresh_dirty_sections.update({"dashboard", "services", "components", "mods", "files", "logs", "tray"})
        self._schedule_dirty_refresh()

    def _mark_dirty(self, *sections: str) -> None:
        self._refresh_dirty_sections.update(sections)
        self._schedule_dirty_refresh()

    def _schedule_dirty_refresh(self) -> None:
        if self._refresh_scheduled:
            return
        self._refresh_scheduled = True
        delay = 0 if not (self._page_transition_running or self._files_mode_transition_running) else 140
        QTimer.singleShot(delay, self._flush_dirty_refresh)

    def _flush_dirty_refresh(self) -> None:
        if self._page_transition_running or self._files_mode_transition_running:
            self._refresh_scheduled = False
            self._schedule_dirty_refresh()
            return
        self._refresh_scheduled = False
        dirty = set(self._refresh_dirty_sections)
        self._refresh_dirty_sections.clear()

        if "dashboard" in dirty:
            try:
                self.refresh_dashboard()
            except Exception as error:
                self.context.logging.log("error", "refresh_dashboard_failed", error=str(error))
        if "services" in dirty:
            try:
                self.refresh_services()
            except Exception as error:
                self.context.logging.log("error", "refresh_services_failed", error=str(error))
        if "tray" in dirty:
            try:
                self._rebuild_tray_menu()
            except Exception:
                pass
        if "components" in dirty:
            try:
                self.refresh_components()
            except Exception as error:
                self.context.logging.log("error", "refresh_components_failed", error=str(error))
        if "mods" in dirty:
            try:
                self.refresh_mods()
            except Exception:
                pass
        if "files" in dirty:
            try:
                self._request_page_refresh("files")
            except Exception:
                pass
        if "logs" in dirty:
            try:
                self._request_page_refresh("logs")
            except Exception:
                pass

        if self._initial_refresh_pending:
            self._initial_refresh_pending = False
            self._hide_loading_overlay()

    def refresh_all(self) -> None:
        self.schedule_refresh_all()

    def _request_page_refresh(self, section: str) -> None:
        if section == "logs":
            try:
                lines = self.context.logging.read_source_lines(self._current_log_source, limit=600)
                payload = {"source": self._current_log_source, "lines": list(lines)}
                self._page_payload_cache["logs"] = payload
                self._page_refresh_in_progress.discard("logs")
                self.refresh_logs(payload)
                return
            except Exception as error:
                self.context.logging.log("error", "logs_read_failed", error=str(error))
                self._page_refresh_in_progress.discard("logs")
                if self.logs_text is not None:
                    self.refresh_logs({"source": self._current_log_source, "lines": [str(error)]})
                return
        if section == "files":
            self._files_refresh_token += 1
            token = self._files_refresh_token
            mode_index = self._file_mode_stack.currentIndex() if self._file_mode_stack is not None else 0
            collection_id = self._current_file_collection
            file_filter = self._current_file_list_filter
            cached = self._page_payload_cache.get(section)
            if isinstance(cached, dict):
                cached_mode = int(cached.get("mode_index", -1) or -1)
                cached_collection = str(cached.get("collection_id", "") or "")
                cached_filter = str(cached.get("file_filter", "all") or "all")
                if cached_mode == mode_index and cached_collection == collection_id and cached_filter == file_filter:
                    self.refresh_files(cached)
            if self.context.backend is not None:
                try:
                    self._submit_backend_task(
                        "load_files_payload",
                        {"_token": token, "mode_index": mode_index, "collection_id": collection_id, "file_filter": file_filter},
                        action_id="__files_payload__",
                    )
                    return
                except Exception:
                    pass
            self.context.logging.log(
                "warning", "Files refresh skipped: backend unavailable", section="files"
            )
            return
        if section == "components" and self.context.backend is not None:
            try:
                self._submit_backend_task("load_components_payload", action_id="__components_payload__")
                return
            except Exception:
                pass
        cached = self._page_payload_cache.get(section)
        if cached is not None:
            if section == "components":
                self.refresh_components(cached)
            elif section == "mods":
                self.refresh_mods(cached)
            elif section == "files":
                self.refresh_files(cached)
            elif section == "logs":
                self.refresh_logs(cached)
        if section in self._page_refresh_in_progress:
            return
        self._page_refresh_in_progress.add(section)
        self.context.logging.log(
            "warning", "Page refresh skipped: backend reply pending", section=section
        )

    def _on_page_payload_ready(self, section: str, payload: object) -> None:
        if section == "file_content" and isinstance(payload, dict):
            if int(payload.get("_token", 0) or 0) != self._file_content_refresh_token:
                return
            if str(payload.get("path", "") or "") != self._pending_file_content_path:
                return
            self.file_editor.setPlainText(str(payload.get("content", "") or ""))
            self._refresh_file_search_matches()
            self._set_file_editor_loading(False)
            return
        self._page_refresh_in_progress.discard(section)
        if section == "files" and isinstance(payload, dict):
            if int(payload.get("_token", 0) or 0) != self._files_refresh_token:
                return
        if payload is not None:
            self._page_payload_cache[section] = payload
            if section == "components":
                self._update_runtime_snapshot_from_payload(payload)
                self._update_general_options_from_payload(payload)
                self._notify_component_errors_from_payload(payload)
            elif section == "mods":
                self._update_mods_cache_from_payload(payload)
        visible_page = self.pages.currentIndex() if hasattr(self, "pages") else 0
        if section == "components":
            self.context.logging.log("info", "components_payload_received", payload_type=type(payload).__name__)
            self.refresh_components(payload)
            QTimer.singleShot(0, self._sync_component_card_layout)
            self.context.logging.log("info", "components_render_done")
        elif section == "mods":
            self._update_mods_cache_from_payload(payload)
            self._sync_mod_services_from_mods()
        elif section == "files":
            self.refresh_files(payload)
        elif section == "logs":
            self.refresh_logs(payload)
        if self._loading_overlay_context == f"page:{section}":
            self._hide_loading_overlay()

    def refresh_dashboard(self) -> None:
        if self._page_transition_running and (
            self.pages.currentIndex() == 0 or getattr(self, "_page_transition_target", -1) == 0
        ):
            self._refresh_dirty_sections.add("dashboard")
            return
        settings = self.context.settings.get()
        if not self._startup_snapshot_ready:
            self._ensure_local_runtime_snapshot()
        if not self._startup_snapshot_ready:
            self.power_button.setEnabled(False)
            self.power_button.setProperty("state", "loading")
            self._update_power_icon()
            if isinstance(self.power_button, AnimatedPowerButton):
                self.power_button.set_loading_state(True, animate=not self._page_transition_running)
                self.power_button.set_spinner_active(True)
            if self.power_aura is not None:
                self.power_aura.set_idle_pulse_enabled(False)
                self.power_aura.set_status_glow_enabled(True)
            return
        if self._autostart_in_progress:
            self.power_button.setEnabled(False)
            self.power_button.setProperty("state", "loading")
            self._update_power_icon()
            if isinstance(self.power_button, AnimatedPowerButton):
                self.power_button.set_loading_state(True, animate=not self._page_transition_running)
                self.power_button.set_spinner_active(True)
            if self.power_aura is not None:
                self.power_aura.set_idle_pulse_enabled(False)
                self.power_aura.set_status_glow_enabled(True)
            return
        if self.general_combo.isVisible():
            self._refresh_general_combo(settings.selected_zapret_general)
        states = self._component_states()
        components = self._component_defs()
        active_ids = self._master_active_components()
        zapret_state = states.get("zapret", None)
        tg_state = states.get("tg-ws-proxy", None)
        running_ids = {cid for cid in active_ids if states.get(cid) and states[cid].status == "running"}
        any_running = len(running_ids) > 0
        fully_running = bool(active_ids) and set(active_ids) == running_ids

        partially_running = any_running and not fully_running
        if partially_running:
            state_str = "partial"
        elif fully_running:
            state_str = "on"
        else:
            state_str = "off"
        self.power_button.setProperty("state", state_str)
        self._update_power_icon()
        self.power_button.setEnabled(not self._toggle_in_progress)
        if fully_running and settings.discord_rpc_enabled:
            self.context.discord_rpc.configure(enabled=True)
        elif not fully_running or not settings.discord_rpc_enabled:
            self.context.discord_rpc.stop()
        if isinstance(self.power_button, AnimatedPowerButton):
            animate_power = not self._page_transition_running
            self.power_button.set_active_state(fully_running, animate=animate_power)
            self.power_button.set_partial_state(partially_running)
        if partially_running and self._partial_restart_count < 3 and not self._toggle_in_progress:
            if not self._partial_restart_timer.isActive():
                self._partial_restart_timer.start()
        else:
            self._partial_restart_timer.stop()
        if self.power_aura is not None:
            self.power_aura.set_idle_pulse_enabled(fully_running and not self._toggle_in_progress)
            self.power_aura.set_status_glow_enabled(fully_running or self._toggle_in_progress)
        self._refresh_dashboard_favorites()
        self._refresh_tray_icon()

    def _power_status_palette(self, state: str) -> tuple[str, str, int]:
        theme = self.context.settings.get().theme
        light = is_light_theme(theme)
        colors = {
            "on": ("#132447" if light else "#dce5ff", "#1f4fbf" if light else "#6e8fff", 26),
            "partial": ("#3d2b08" if light else "#ffe1a0", "#c77908" if light else "#f0a020", 24),
            "loading": ("#132447" if light else "#dce5ff", "#1f4fbf" if light else "#4fbfe8", 22),
            "off": ("#334155" if light else "#b4bfcd", "#526071" if light else "#8793a4", 14),
        }
        return colors.get(state, colors["off"])

    def _set_zapret_restart_active(self, active: bool, *, task_id: str = "") -> None:
        """Показывает/скрывает индикатор перезапуска zapret.

        Активность учитывается по набору task_id: индикатор гаснет только когда
        завершились все задачи, заявлявшие перезапуск.
        """
        if active:
            if task_id:
                self._zapret_restart_task_ids.add(task_id)
            self._zapret_restart_active = True
        else:
            if task_id:
                self._zapret_restart_task_ids.discard(task_id)
            if self._zapret_restart_task_ids:
                # Остались ещё активные задачи с перезапуском — не гасим.
                return
            self._zapret_restart_active = False
        self._sync_zapret_restart_indicator()

    def _sync_zapret_restart_indicator(self, *, page_index: int | None = None) -> None:
        active = self._zapret_restart_active
        badge = self._zapret_restart_badge
        if badge is not None:
            if active:
                self._place_zapret_restart_capsule(page_index=page_index)
                badge.setVisible(True)
                self._start_zapret_restart_pulse()
            else:
                badge.setVisible(False)
                self._stop_zapret_restart_pulse()
        # Спиннер на кнопке питания — только на дашборде. Не перехватываем
        # состояние подбора стратегии: если оно активно, кнопку не трогаем.
        on_dashboard = (self._current_page_index() if page_index is None else int(page_index)) == 0
        power_button = getattr(self, "power_button", None)
        if not self._strategy_selection_active and isinstance(power_button, AnimatedPowerButton):
            power_button.set_diagnostic_inactive(bool(active and on_dashboard))

    def _current_page_index(self) -> int:
        pages = getattr(self, "pages", None)
        if pages is None:
            return 0
        try:
            return int(pages.currentIndex())
        except Exception:
            return 0

    def _place_zapret_restart_capsule(self, *, page_index: int | None = None) -> None:
        """Переносит капсулу перезапуска в нужное место.

        На дашборде (страница 0) — на место статусной капсулы (left_wing, слева
        под кнопкой питания). На остальных страницах — в титлбар (видна всегда).
        """
        badge = self._zapret_restart_badge
        if badge is None:
            return
        on_dashboard = (self._current_page_index() if page_index is None else int(page_index)) == 0
        target = self._dash_restart_layout if on_dashboard else self._title_bar_row
        if target is None:
            return
        # Уже в нужном хосте — не трогаем (избежать лишних relayout).
        if target.indexOf(badge) != -1:
            return
        # Отсоединяем от любого предыдущего хоста.
        for host in (self._title_bar_row, self._dash_restart_layout):
            if host is not None and host.indexOf(badge) != -1:
                host.removeWidget(badge)
        badge.setParent(None)
        if on_dashboard:
            target.insertWidget(0, badge, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        else:
            # В титлбаре — сразу перед кнопками окна (после stretch).
            index = target.indexOf(self._min_btn) if self._min_btn is not None else -1
            if index == -1:
                target.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
            else:
                target.insertWidget(index, badge, 0, Qt.AlignmentFlag.AlignVCenter)

    def _start_zapret_restart_pulse(self) -> None:
        if self._zapret_restart_pulse is not None:
            self._zapret_restart_pulse.stop()
        dot = self._zapret_restart_dot
        if dot is None:
            return
        settings = self.context.settings.get()
        accent = QColor(settings.accent_color)

        def on_value(val: float) -> None:
            c = QColor(accent)
            c.setAlphaF(0.3 + 0.7 * val)
            dot.setStyleSheet(
                f"background: {c.name(QColor.NameFormat.HexArgb)}; border-radius: 3px;"
            )

        anim = QVariantAnimation(self)
        anim.setDuration(800)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setLoopCount(-1)
        anim.valueChanged.connect(on_value)
        anim.setEasingCurve(QEasingCurve.Type.SineCurve)
        anim.start()
        self._zapret_restart_pulse = anim

    def _stop_zapret_restart_pulse(self) -> None:
        if self._zapret_restart_pulse is not None:
            self._zapret_restart_pulse.stop()
            self._zapret_restart_pulse = None
        if self._zapret_restart_dot is not None:
            self._zapret_restart_dot.setStyleSheet("")

    def _set_strategy_selection_active(self, active: bool, *, current: int = 0, total: int = 0) -> None:
        if active:
            self._strategy_selection_active = True
            if isinstance(self.power_button, AnimatedPowerButton):
                self.power_button.set_diagnostic_inactive(True)
            self.power_button.setEnabled(False)
            label = self._t("Подбор стратегии…", "Selecting strategy…")
            if total > 0:
                pct = max(0, min(100, int(current * 100.0 / total)))
                label = f"{label} {pct}%"
            self._toggle_status_label.setText(label)
            if not self._toggle_status_card.isVisible():
                self._toggle_status_card.setVisible(True)
                self._start_toggle_pulse()
        else:
            if not self._strategy_selection_active:
                return
            self._strategy_selection_active = False
            if isinstance(self.power_button, AnimatedPowerButton):
                self.power_button.set_diagnostic_inactive(False)
            self._toggle_status_label.setText("")
            self._toggle_status_card.setVisible(False)
            self._stop_toggle_pulse()
            self.refresh_dashboard()

    def _update_toggle_status(self, status_key: str) -> None:
        labels = {
            "start_zapret": self._t("Запуск Zapret…", "Starting Zapret…"),
            "start_tg-ws-proxy": self._t("Запуск TG WS Proxy…", "Starting TG WS Proxy…"),
            "start_dns-manager": self._t("Настройка DNS…", "Configuring DNS…"),
            "stop_zapret": self._t("Остановка Zapret…", "Stopping Zapret…"),
            "stop_tg-ws-proxy": self._t("Остановка TG WS Proxy…", "Stopping TG WS Proxy…"),
            "stop_dns-manager": self._t("Остановка DNS…", "Stopping DNS…"),
        }
        if status_key not in labels:
            return
        self._toggle_status_label.setText(labels[status_key])
        if not self._toggle_status_card.isVisible():
            self._toggle_status_card.setVisible(True)
            self._start_toggle_pulse()

    def _start_toggle_pulse(self) -> None:
        if self._toggle_pulse_anim is not None:
            self._toggle_pulse_anim.stop()
        settings = self.context.settings.get()
        accent = QColor(settings.accent_color)

        def on_value(val: float) -> None:
            c = QColor(accent)
            c.setAlphaF(0.3 + 0.7 * val)
            self._toggle_status_dot.setStyleSheet(
                f"background: {c.name(QColor.NameFormat.HexArgb)}; border-radius: 3px;"
            )

        anim = QVariantAnimation(self)
        anim.setDuration(800)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setLoopCount(-1)
        anim.valueChanged.connect(on_value)
        anim.setEasingCurve(QEasingCurve.Type.SineCurve)
        anim.start()
        self._toggle_pulse_anim = anim

    def _stop_toggle_pulse(self) -> None:
        if self._toggle_pulse_anim is not None:
            self._toggle_pulse_anim.stop()
            self._toggle_pulse_anim = None
        self._toggle_status_dot.setStyleSheet("")

    def _inactive_control_style_values(self) -> tuple[str, QColor, QColor]:
        text_color, accent, alpha = self._power_status_palette("off")
        border = QColor(accent)
        border.setAlpha(56)
        fill = QColor(accent)
        fill.setAlpha(alpha)
        return text_color, border, fill

    def _master_runtime_has_running_components(self) -> bool:
        try:
            return any(str(state.status or "") == "running" for state in self._component_states().values())
        except Exception:
            return False

    def _ensure_components_scroll_target_visible(self) -> None:
        target_id = self._components_scroll_target_component_id
        if not target_id:
            return
        target = self._components_card_by_id.get(target_id)
        scrolls = list((getattr(self, "_component_group_scrolls", None) or {}).values())
        if self._components_scroll is not None and self._components_scroll not in scrolls:
            scrolls.insert(0, self._components_scroll)
        if not scrolls:
            return
        if target is not None and target.isVisible():
            for scroll in scrolls:
                try:
                    scroll.ensureWidgetVisible(target, 18, 18)
                    self._components_scroll_target_component_id = ""
                    return
                except Exception:
                    continue
        for scroll in scrolls:
            try:
                scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
            except Exception:
                pass
        if target is not None:
            self._components_scroll_target_component_id = ""

    def _sync_onboarding_back_button_style(self) -> None:
        button = self._onboarding_back_btn
        if button is None:
            return
        text, border, fill = self._inactive_control_style_values()
        hover = QColor(fill)
        hover.setAlpha(min(255, fill.alpha() + 14))
        button.setIcon(self._build_tinted_icon(self._icons_dir / "arrow_left.svg", QColor(text)))
        button.setStyleSheet(
            "QToolButton#OnboardingBackButton {"
            f"background: {fill.name(QColor.NameFormat.HexArgb)};"
            f"border: 1px solid {border.name(QColor.NameFormat.HexArgb)};"
            f"color: {text};"
            "border-radius: 16px;"
            "padding: 0px;"
            "margin: 0px;"
            "}"
            "QToolButton#OnboardingBackButton:hover {"
            f"background: {hover.name(QColor.NameFormat.HexArgb)};"
            "}"
        )

    def _sync_onboarding_back_button_visibility(self, *, force: bool = False) -> None:
        button = self._onboarding_back_btn
        if button is None:
            return
        show = force or (
            self._onboarding_stage == "services"
            and (self._onboarding_quick_restart or self._onboarding_manual_restart)
        )
        if show:
            self._reset_widget_opacity(button)
            button.setVisible(True)
            button.raise_()
        else:
            button.setVisible(False)

    def _ensure_merge_runtime_ready(self) -> None:
        if self._merge_ensure_in_progress:
            return
        self._merge_ensure_in_progress = True

        def _done(_payload: dict) -> None:
            self._merge_ensure_in_progress = False
            self._ui_signals.component_action_done.emit("__merge__")

        def _failed(_error: str) -> None:
            self._merge_ensure_in_progress = False

        self._submit_backend_call("rebuild_merge_runtime", None, _done, _failed)

    def _component_badge_state(self, component: object, state: object, any_running: bool) -> tuple[str, str]:
        status = str(getattr(state, "status", "unknown") or "unknown").lower()
        last_error = str(getattr(state, "last_error", "") or "").strip()
        enabled = bool(getattr(component, "enabled", False))
        if status == "running":
            return self._t("Running"), "status_ok.svg"
        if last_error or (enabled and any_running):
            return self._t("Error") if last_error else self._t("Not Running"), "status_warn.svg"
        if status == "stopped":
            return self._t("Stopped"), "status_off.svg"
        return self._t("Unknown"), "status_off.svg"

    def _refresh_general_combo(self, selected_id: str) -> None:
        options = self._general_options_for_current_service_tests(self._sorted_general_options())
        self._updating_general_combo = True
        try:
            self.general_combo.clear()
            for option in options:
                label = self._format_general_option_label(option)
                self.general_combo.addItem(label, option["id"])
            if self.general_combo.count() == 0:
                return
            target_id = selected_id
            if not target_id:
                target_id = self.general_combo.itemData(0)
            for i in range(self.general_combo.count()):
                if self.general_combo.itemData(i) == target_id:
                    self.general_combo.setCurrentIndex(i)
                    break
        finally:
            self._updating_general_combo = False

    def _on_general_selected(self, _index: int) -> None:
        if self._updating_general_combo:
            return
        selected = self.general_combo.currentData()
        if not selected:
            return
        current = self.context.settings.get().selected_zapret_general
        if selected == current:
            return
        self.context.settings.get().selected_zapret_general = selected
        self.context.settings.save()
        states = self._component_states()
        zapret_running = states.get("zapret") and states["zapret"].status == "running"
        if zapret_running:
            self._loading_action = "connect"
            self._toggle_in_progress = True
            self.power_button.setEnabled(False)
            self._loading_frame = 0
            self._loading_timer.start()
            self._advance_loading_caption()
            self._submit_backend_task("select_general", {"selected": selected}, action_id="__general__")
        else:
            self._submit_backend_task("select_general", {"selected": selected}, action_id="__general__")
            self._mark_dirty("dashboard", "components", "tray")

    def _on_general_selected_from_components(self, selected: str, combo: QComboBox, status_label: QLabel) -> None:
        if not selected:
            return
        current = self.context.settings.get().selected_zapret_general
        if selected == current:
            return
        if self._general_loading_combo is not None:
            return
        self.context.settings.get().selected_zapret_general = selected
        self.context.settings.save()
        self._general_loading_combo = combo
        self._general_loading_label = status_label
        combo.setEnabled(False)
        status_label.show()
        self._component_loading_frame = 0
        if not self._component_loading_timer.isActive():
            self._component_loading_timer.start()
        self._advance_component_loading()
        self._submit_backend_task("select_general", {"selected": selected}, action_id="__general__")

    def _sync_general_favorite_button(self, general_id: str, button: QToolButton) -> None:
        favorite = self._is_general_favorite(general_id)
        button.setIcon(self._icon("star_filled.svg" if favorite else "star_outline.svg"))
        button.setIconSize(QSize(16, 16))
        button.setToolTip(
            self._t("Remove from favorites")
            if favorite
            else self._t("Add to favorites")
        )

    def _toggle_general_favorite_from_button(self, general_id: str, button: QToolButton) -> None:
        if not general_id:
            return
        favorite = not self._is_general_favorite(general_id)
        self._sync_general_favorite_button(general_id, button)
        current = self.context.settings.get()
        favorites = [item for item in self._favorite_general_ids() if item]
        if favorite and general_id not in favorites:
            favorites.append(general_id)
        if not favorite:
            favorites = [item for item in favorites if item != general_id]
        current.favorite_zapret_generals = favorites
        self._refresh_general_combo(current.selected_zapret_general)
        self._mark_dirty("components", "tray")
        self._submit_backend_task("set_favorite_generals", {"favorites": favorites}, action_id="__favorite__")

    def _master_active_components(self) -> list[str]:
        return [c.id for c in self._component_defs().values() if c.enabled and c.id != "dns-manager"]

    def _maybe_run_first_general_autotest(self) -> None:
        settings = self.context.settings.get()
        if self._skip_autosettings:
            self.context.settings.update(general_autotest_done=True)
            return
        if settings.general_autotest_done:
            return
        options = self._sorted_general_options()
        if not options:
            return
        self._set_onboarding_visible(True)

    def _set_onboarding_visible(self, visible: bool) -> None:
        self._onboarding_active = visible
        self._onboarding_transition_busy = False
        self._onboarding_transition_token += 1
        self._clear_onboarding_intro_transition_overlay()
        if not visible:
            self._stop_onboarding_glow_orbit()
            self._onboarding_quick_restart = False
        if visible:
            theme = self.context.settings.get().theme
            if self._onboarding_quick_restart:
                self._apply_onboarding_quick_chrome(theme, True)
                if self._onboarding_widget is not None:
                    self._onboarding_widget.setVisible(True)
                if self._pages_shell is not None:
                    self._pages_shell.setVisible(False)
                if self._sidebar_widget is not None:
                    self._sidebar_widget.setVisible(False)
            else:
                self._reset_onboarding_intro_state()
                self._prepare_onboarding_services_stage()
                self._sync_onboarding_background_stage(animated=False)
            if not self._onboarding_prewarming:
                QTimer.singleShot(0, self._schedule_onboarding_services_prewarm)
        if self._onboarding_widget is not None:
            self._onboarding_widget.setVisible(visible)
        if self._pages_shell is not None:
            self._pages_shell.setVisible(not visible)
            if not visible:
                self._pages_shell.show()
        if self._page_transition_overlay is not None:
            self._page_transition_overlay.hide()
            self._page_transition_overlay.clear_transition()
        self._page_transition_running = False
        self._page_transition_started_at = 0.0
        self._page_transition_target = self.pages.currentIndex() if hasattr(self, "pages") else -1
        if self._content_surface_layout is not None:
            if visible:
                self._content_surface_layout.setContentsMargins(0, 0, 0, 0)
                self._content_surface_layout.setSpacing(0)
            else:
                self._content_surface_layout.setContentsMargins(12, 12, 12, 0)
                self._content_surface_layout.setSpacing(8)
        if self._sidebar_widget is not None:
            self._sidebar_widget.setVisible(not visible)
        if not visible and self._onboarding_service_action_btn is not None:
            self._onboarding_service_action_btn.hide()
        if not visible and self._onboarding_back_btn is not None:
            self._onboarding_back_btn.hide()
        if not visible:
            self._apply_onboarding_chrome(self.context.settings.get().theme, False)
        elif not self._onboarding_quick_restart:
            self._apply_onboarding_style()
        self._relayout_onboarding_content()
        if visible:
            QTimer.singleShot(0, self._relayout_onboarding_content)
        else:
            QTimer.singleShot(160, self._cache_quick_onboarding_entry_snapshot)

    def _apply_onboarding_quick_chrome(self, theme: str, onboarding_active: bool) -> None:
        if self._content_surface is None:
            return
        chrome = _chrome_surface_color(theme).name()
        root_frame = self.findChild(OnboardingFrame, "RootFrame")
        if root_frame is not None:
            root_frame.set_onboarding_background(QColor(chrome), onboarding_active)
        if self._onboarding_services_fade is not None:
            self._onboarding_services_fade.set_onboarding_background_frame(root_frame if onboarding_active else None)
        title_bar = self.findChild(QFrame, "TitleBar")
        if title_bar is not None:
            title_bar.setAutoFillBackground(False)
            title_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            title_bar.setStyleSheet(
                "QFrame#TitleBar {"
                "background: transparent;"
                "border: none;"
                "border-top-left-radius: 16px;"
                "border-top-right-radius: 16px;"
                "}"
                "QFrame#TitleBar QLabel, QFrame#TitleBar QToolButton {"
                "background: transparent;"
                "}"
            )
        self._content_surface.setStyleSheet(
            "QFrame#ContentSurface {"
            "background: transparent;"
            "border: none;"
            "border-top-left-radius: 18px;"
            "border-top-right-radius: 0px;"
            "border-bottom-left-radius: 16px;"
            "border-bottom-right-radius: 16px;"
            "}"
        )
        if isinstance(self._onboarding_widget, OnboardingPageWidget):
            self._onboarding_widget.set_background_color(QColor(0, 0, 0, 0) if onboarding_active else QColor(chrome))
            if self._onboarding_widget.property("onboardingPageStyleReady") is not True:
                self._onboarding_widget.setStyleSheet("QWidget#OnboardingPage { border: none; }")
                self._onboarding_widget.setProperty("onboardingPageStyleReady", True)
        elif self._onboarding_widget is not None:
            self._onboarding_widget.setStyleSheet(f"QWidget#OnboardingPage {{ background: {chrome}; border: none; }}")

    def _sync_onboarding_background_stage(self, *, animated: bool = True) -> None:
        frame = self.findChild(OnboardingFrame, "RootFrame")
        if frame is None:
            return
        stage = self._onboarding_stage
        if stage == "intro":
            target = (0.12, 0.55)
        elif stage in {"services_transition", "services"}:
            target = (0.50, 1.18)
        elif stage == "running":
            target = (0.84, 0.18)
        elif stage in {"success", "failed"}:
            target = (0.50, -0.08)
        else:
            target = (0.50, 1.18)
        frame.set_glow_position(target[0], target[1], animated=animated)
        if self._onboarding_services_fade is not None:
            self._onboarding_services_fade.update()

    def _start_onboarding_glow_orbit(self) -> None:
        self._onboarding_glow_orbit_index = 0
        self._onboarding_glow_orbit_phase = -0.88
        self._advance_onboarding_glow_orbit()
        if not self._onboarding_glow_orbit_timer.isActive():
            self._onboarding_glow_orbit_timer.start()

    def _stop_onboarding_glow_orbit(self) -> None:
        if self._onboarding_glow_orbit_timer.isActive():
            self._onboarding_glow_orbit_timer.stop()

    def _advance_onboarding_glow_orbit(self) -> None:
        frame = self.findChild(OnboardingFrame, "RootFrame")
        if frame is None or not self._onboarding_active or self._onboarding_stage != "running":
            return
        self._onboarding_glow_orbit_phase = (self._onboarding_glow_orbit_phase + 0.018) % (math.pi * 2.0)
        phase = self._onboarding_glow_orbit_phase
        x = 0.5 + math.cos(phase) * 0.43
        y = 0.5 + math.sin(phase) * 0.72
        frame.set_glow_position(x, y, animated=False)

    def _restore_sidebar_after_onboarding(self) -> None:
        self._nav_highlight_initialized = False
        if self._sidebar_widget is not None:
            if self._sidebar_widget.layout() is not None:
                self._sidebar_widget.layout().activate()
            self._sidebar_widget.updateGeometry()
            self._sidebar_widget.update()
        sidebar = self.findChild(SidebarPanel, "Sidebar")
        if sidebar is not None:
            sidebar.clear_highlight()
        # Ширина сайдбара могла измениться, пока он был скрыт онбордингом
        # (например, окно сузилось ниже порога) — применяем заново.
        # Временный «выезд» по наведению тоже сбрасываем: мыши давно нет
        # над полоской, а событий Leave во время скрытия могло не прийти.
        self._sidebar_hover_peek = False
        self._sync_sidebar_state(animated=False)
        self._sync_nav_highlight(animated=False)

    def _clear_onboarding_intro_transition_overlay(self) -> None:
        overlay = self._onboarding_intro_transition_overlay
        if overlay is None:
            return
        try:
            effect = overlay.graphicsEffect()
            if isinstance(effect, QGraphicsOpacityEffect):
                effect.setOpacity(1.0)
            overlay.hide()
            overlay.deleteLater()
        finally:
            self._onboarding_intro_transition_overlay = None

    def _handle_onboarding_primary_action(self) -> None:
        if self._onboarding_transition_busy:
            return
        if self._onboarding_stage == "intro":
            self._show_onboarding_services_stage()
            return
        if self._onboarding_stage == "services_transition":
            return
        if self._onboarding_stage == "services":
            if len(self._selected_service_ids()) < self._onboarding_services_minimum:
                self._update_service_selection_summary()
                return
            self._start_onboarding_flow()
            return
        if self._onboarding_stage in {"success", "failed"}:
            self._finish_onboarding()
            return

    def _handle_onboarding_secondary_action(self) -> None:
        if self._onboarding_stage == "services":
            self._skip_onboarding()
            return
        self._skip_onboarding()

    def _show_onboarding_services_stage(self) -> None:
        if self._onboarding_transition_busy:
            return
        self._onboarding_stage = "services"
        self._sync_onboarding_background_stage(animated=True)
        self._run_onboarding_transition(
            outgoing=self._onboarding_intro_panel,
            incoming=self._onboarding_services_stage_panel,
            out_duration=230,
            in_duration=190,
            overlap=100,
            prepare_in=self._finish_show_onboarding_services_stage,
        )

    def _finish_show_onboarding_services_stage(self, token: int | None = None) -> None:
        if token is not None and token != self._onboarding_transition_token:
            return
        if self._onboarding_title_label is not None:
            self._onboarding_title_label.setText(self._t("Choose services"))
        if self._onboarding_desc_label is not None:
            self._onboarding_desc_label.setText(
                self._t(
                    "Выберите категории сервисов, которыми вы планируете пользоваться. Приложение само настроит Zapret так, чтобы выбранные сервисы работали.",
                    "Choose the service categories you plan to use. The app will configure Zapret so the selected services work.",
                )
            )
        if self._onboarding_services_panel is not None:
            self._onboarding_services_panel.show()
        if self._onboarding_primary_btn is not None:
            self._onboarding_primary_btn.setText(self._t("Continue"))
        if self._onboarding_actions_widget is not None:
            self._onboarding_actions_widget.hide()
        if self._onboarding_service_action_btn is not None:
            self._onboarding_service_action_btn.set_theme(self.context.settings.get().theme)
            self._onboarding_service_action_btn.set_force_light(True)
            self._onboarding_service_action_btn.set_selection_state(
                len(self._selected_service_ids()),
                self._onboarding_services_minimum,
                text=self._t("Continue"),
            )
            self._onboarding_service_action_btn.show()
            self._position_onboarding_service_action()
            self._onboarding_service_action_btn.raise_()
        if self._onboarding_secondary_btn is not None:
            self._onboarding_secondary_btn.hide()
            self._onboarding_secondary_btn.setText(self._t("Skip"))
        self._update_service_selection_summary()
        self._sync_onboarding_back_button_visibility()

    def _sync_onboarding_service_action_button(self) -> None:
        button = self._onboarding_service_action_btn
        if button is None or self._onboarding_stage != "services" or self._onboarding_transition_busy:
            return
        self._reset_widget_opacity(button)
        button.setEnabled(True)
        button.setVisible(True)
        button.set_theme(self.context.settings.get().theme)
        button.set_selection_state(
            len(self._selected_service_ids()),
            self._onboarding_services_minimum,
            text=self._t("Continue"),
        )
        self._position_onboarding_service_action()
        button.raise_()

    def _reset_onboarding_intro_state(self) -> None:
        self._onboarding_running = False
        self._onboarding_stage = "intro"
        self._sync_onboarding_background_stage(animated=False)
        self._reset_widget_opacity(self._onboarding_intro_panel)
        self._reset_widget_opacity(self._onboarding_services_stage_panel)
        self._reset_widget_opacity(self._onboarding_running_stage_panel)
        self._reset_widget_opacity(self._onboarding_result_stage_panel)
        self._reset_widget_opacity(self._onboarding_actions_widget)
        if self._onboarding_stage_layout is not None and self._onboarding_intro_panel is not None:
            self._onboarding_stage_layout.setCurrentWidget(self._onboarding_intro_panel)
        if self._onboarding_intro_panel is not None:
            self._onboarding_intro_panel.show()
        if self._onboarding_services_stage_panel is not None:
            self._onboarding_services_stage_panel.hide()
        if self._onboarding_running_stage_panel is not None:
            self._onboarding_running_stage_panel.hide()
        if self._onboarding_result_stage_panel is not None:
            self._onboarding_result_stage_panel.hide()
        legacy_seen = self._legacy_onboarding_seen() and not self._onboarding_seen() and not self._onboarding_manual_restart
        if self._onboarding_intro_title_label is not None:
            self._onboarding_intro_title_label.setText(self._t("The app has been updated") if legacy_seen else self._t("Welcome"))
        if self._onboarding_intro_desc_label is not None:
            self._onboarding_intro_desc_label.setText(
                self._t(
                    "В новой версии Zapret-Zen появилась настройка обхода по сервисам. Выберите приложения, сайты и игры, которыми пользуетесь, а приложение само подготовит подходящие правила.",
                    "This Zapret-Zen update adds per-service bypass setup. Choose the apps, sites, and games you use, and the app will prepare the right rules automatically.",
                )
                if legacy_seen
                else self._t(
                    "Zapret-Zen - это ваш главный помощник в обходе сервисов. Хотите приступить к первичной настройке?",
                    "Zapret-Zen is your ultimate assistant for bypassing restrictions. Ready to run the initial setup?",
                )
            )
        if self._onboarding_result_card is not None:
            self._onboarding_result_card.hide()
        if self._onboarding_progress_label is not None:
            self._onboarding_progress_label.hide()
            self._onboarding_progress_label.setText("")
        if self._onboarding_progress_counter_label is not None:
            self._onboarding_progress_counter_label.hide()
            self._onboarding_progress_counter_label.setText("")
        if self._onboarding_progress_bar is not None:
            self._onboarding_progress_bar.hide()
            self._onboarding_progress_bar.setValue(0)
        if self._onboarding_services_panel is not None:
            self._onboarding_services_panel.hide()
        if self._onboarding_result_actions_widget is not None:
            self._onboarding_result_actions_widget.hide()
        if self._onboarding_result_primary_btn is not None:
            self._onboarding_result_primary_btn.setText(self._t("Next"))
        if self._onboarding_primary_btn is not None:
            self._onboarding_primary_btn.setEnabled(True)
            self._onboarding_primary_btn.setVisible(True)
            self._onboarding_primary_btn.setText(self._t("Next"))
        if self._onboarding_secondary_btn is not None:
            self._onboarding_secondary_btn.hide()
            self._onboarding_secondary_btn.setText(self._t("Skip"))
        if self._onboarding_actions_widget is not None:
            self._onboarding_actions_widget.show()
        if self._onboarding_service_action_btn is not None:
            self._reset_widget_opacity(self._onboarding_service_action_btn)
            self._onboarding_service_action_btn.hide()
        self._update_service_selection_summary()
        self._relayout_onboarding_content()

    def _animate_widget_visibility(self, widget: QWidget, visible: bool, *, duration: int = 220) -> QPropertyAnimation:
        effect = getattr(widget, "_opacity_effect", None)
        if not isinstance(effect, QGraphicsOpacityEffect):
            effect = QGraphicsOpacityEffect(widget)
            widget.setGraphicsEffect(effect)
            widget._opacity_effect = effect  # type: ignore[attr-defined]
        animation = getattr(widget, "_opacity_animation", None)
        if isinstance(animation, QPropertyAnimation):
            animation.stop()
        if visible:
            widget.show()
            effect.setOpacity(0.0)
            start_value = 0.0
            end_value = 1.0
        else:
            start_value = float(effect.opacity())
            end_value = 0.0
        animation = QPropertyAnimation(effect, b"opacity", widget)
        animation.setDuration(duration)
        animation.setStartValue(start_value)
        animation.setEndValue(end_value)
        animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        if not visible:
            animation.finished.connect(widget.hide)
        animation.start()
        widget._opacity_animation = animation  # type: ignore[attr-defined]
        return animation

    def _reset_widget_opacity(self, widget: QWidget | None) -> None:
        if widget is None:
            return
        animation = getattr(widget, "_opacity_animation", None)
        if isinstance(animation, QPropertyAnimation):
            animation.stop()
        effect = getattr(widget, "_opacity_effect", None)
        if isinstance(effect, QGraphicsOpacityEffect):
            effect.setOpacity(1.0)
        widget.show()

    def _run_onboarding_transition(
        self,
        *,
        outgoing: QWidget | None,
        incoming: QWidget | None,
        out_duration: int,
        in_duration: int,
        overlap: int,
        prepare_in,
        on_finished=None,
    ) -> None:
        if outgoing is None or incoming is None:
            return
        self._onboarding_transition_token += 1
        token = self._onboarding_transition_token
        self._onboarding_transition_busy = True
        self._ensure_widget_opacity_ready(outgoing)
        self._ensure_widget_opacity_ready(incoming)
        outgoing_effect = getattr(outgoing, "_opacity_effect", None)
        incoming_effect = getattr(incoming, "_opacity_effect", None)
        if not isinstance(outgoing_effect, QGraphicsOpacityEffect) or not isinstance(incoming_effect, QGraphicsOpacityEffect):
            self._onboarding_transition_busy = False
            return

        for panel in (
            self._onboarding_intro_panel,
            self._onboarding_services_stage_panel,
            self._onboarding_running_stage_panel,
            self._onboarding_result_stage_panel,
        ):
            animation = getattr(panel, "_opacity_animation", None)
            if isinstance(animation, QPropertyAnimation):
                animation.stop()

        outgoing.show()
        outgoing.raise_()
        outgoing_effect.setOpacity(1.0)
        incoming.hide()
        incoming_effect.setOpacity(0.0)

        out_animation = QPropertyAnimation(outgoing_effect, b"opacity", outgoing)
        out_animation.setDuration(out_duration)
        out_animation.setStartValue(1.0)
        out_animation.setEndValue(0.0)
        out_animation.setEasingCurve(QEasingCurve.Type.InCubic)
        outgoing._opacity_animation = out_animation  # type: ignore[attr-defined]
        out_animation.start()

        begin_delay = max(0, out_duration - max(0, overlap))
        end_delay = max(out_duration, begin_delay + in_duration)

        def _begin_in() -> None:
            if token != self._onboarding_transition_token:
                return
            prepare_in(token)
            if self._onboarding_stage_layout is not None:
                self._onboarding_stage_layout.setCurrentWidget(incoming)
            incoming.show()
            incoming.raise_()
            incoming_effect.setOpacity(0.0)
            in_animation = QPropertyAnimation(incoming_effect, b"opacity", incoming)
            in_animation.setDuration(in_duration)
            in_animation.setStartValue(0.0)
            in_animation.setEndValue(1.0)
            in_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            incoming._opacity_animation = in_animation  # type: ignore[attr-defined]
            in_animation.start()

        QTimer.singleShot(begin_delay, _begin_in)
        QTimer.singleShot(
            end_delay,
            lambda: self._finish_onboarding_transition(
                token,
                outgoing=outgoing,
                incoming=incoming,
                on_finished=on_finished,
            ),
        )

    def _finish_onboarding_transition(
        self,
        token: int,
        *,
        outgoing: QWidget,
        incoming: QWidget,
        on_finished=None,
    ) -> None:
        if token != self._onboarding_transition_token:
            return
        outgoing.hide()
        outgoing_effect = getattr(outgoing, "_opacity_effect", None)
        incoming_effect = getattr(incoming, "_opacity_effect", None)
        if isinstance(outgoing_effect, QGraphicsOpacityEffect):
            outgoing_effect.setOpacity(1.0)
        if isinstance(incoming_effect, QGraphicsOpacityEffect):
            incoming_effect.setOpacity(1.0)
        incoming.show()
        incoming.raise_()
        self._onboarding_transition_busy = False
        if self._onboarding_stage == "services":
            QTimer.singleShot(0, self._sync_onboarding_service_action_button)
        if on_finished is not None:
            on_finished(token)

    def _skip_onboarding(self) -> None:
        self._mark_onboarding_seen()
        self.context.settings.update(general_autotest_done=True)
        self._submit_backend_task("set_general_autotest_done", {"done": True}, action_id="__autotest_declined__")
        self._set_onboarding_visible(False)
        self.refresh_all()
        QTimer.singleShot(0, self._restore_sidebar_after_onboarding)
        QTimer.singleShot(80, self._restore_sidebar_after_onboarding)

    def _start_onboarding_flow(self) -> None:
        if self._onboarding_running or self._onboarding_transition_busy:
            return
        if self._onboarding_back_btn is not None and self._onboarding_back_btn.isVisible():
            self._animate_widget_visibility(self._onboarding_back_btn, False, duration=140)
        self._onboarding_stage = "running"
        self._sync_onboarding_background_stage(animated=True)
        self._start_onboarding_glow_orbit()
        self._onboarding_running = True
        self._finish_start_onboarding_flow()
        self._run_onboarding_transition(
            outgoing=self._onboarding_services_stage_panel,
            incoming=self._onboarding_running_stage_panel,
            out_duration=230,
            in_duration=200,
            overlap=55,
            prepare_in=lambda _token: None,
            on_finished=lambda token: (
                token == self._onboarding_transition_token
                and self._run_onboarding_smart_autoselect()
            ),
        )

    def _finish_start_onboarding_flow(self, token: int | None = None) -> None:
        if token is not None and token != self._onboarding_transition_token:
            return
        if token is not None and self._onboarding_back_btn is not None:
            self._onboarding_back_btn.hide()
        if self._onboarding_running_title_label is not None:
            self._onboarding_running_title_label.setText(
                self._t("Умный подбор стратегии", "Smart strategy selection")
            )
        if self._onboarding_running_desc_label is not None:
            self._onboarding_running_desc_label.setText(
                self._t(
                    "Сейчас приложение просканирует доступные стратегии по выбранным сервисам и подберёт лучшую конфигурацию.",
                    "The app will scan available strategies for the selected services and pick the best configuration.",
                )
            )
        if self._onboarding_progress_label is not None:
            self._onboarding_progress_label.setText(self._t("Подготовка…", "Preparing…"))
            self._onboarding_progress_label.show()
        if self._onboarding_progress_counter_label is not None:
            self._onboarding_progress_counter_label.setText("")
            self._onboarding_progress_counter_label.show()
        if self._onboarding_progress_bar is not None:
            self._onboarding_progress_bar.setRange(0, 0)
            self._onboarding_progress_bar.setValue(0)
            self._onboarding_progress_bar.show()
        chart = getattr(self, "_onboarding_smart_chart", None)
        if chart is not None:
            try:
                chart.set_theme(self.context.settings.get().theme)
                chart.clear()
                chart.show()
            except Exception:
                pass
        if self._onboarding_actions_widget is not None:
            self._onboarding_actions_widget.hide()
        if self._onboarding_service_action_btn is not None:
            self._onboarding_service_action_btn.hide()

    def _run_onboarding_smart_autoselect(self) -> None:
        if self._onboarding_stage != "running":
            return
        self._smart_autoselect_embedded = True
        self._smart_autoselect_pending_proposal = None
        self._smart_autoselect_task_id = None
        self._smart_autoselect_operation_id = None
        self._smart_autoselect_cancelled = False
        self._smart_autoselect_use_api = False
        self._smart_autoselect_progress = self._onboarding_progress_bar
        self._smart_autoselect_status = self._onboarding_progress_label
        self._smart_autoselect_result = None
        self._smart_autoselect_start = None
        chart = getattr(self, "_onboarding_smart_chart", None)
        self._smart_autoselect_chart = chart
        if chart is not None:
            try:
                chart.set_theme(self.context.settings.get().theme)
                chart.clear()
            except Exception:
                pass
        if self._onboarding_progress_bar is not None:
            self._onboarding_progress_bar.setRange(0, 0)
            self._onboarding_progress_bar.setValue(0)
        self._start_smart_autoselect()

    def _finish_onboarding_smart_autoselect(
        self,
        *,
        success: bool,
        chosen_id: str = "",
        failed_targets: list[object] | None = None,
    ) -> None:
        if not getattr(self, "_smart_autoselect_embedded", False):
            return
        self._smart_autoselect_embedded = False
        self._onboarding_running = False
        self._stop_onboarding_glow_orbit()
        if self._onboarding_services_panel is not None:
            self._onboarding_services_panel.hide()
        self.context.settings.update(general_autotest_done=True)
        self._mark_onboarding_seen()
        self._submit_backend_task(
            "set_general_autotest_done",
            {"done": True},
            action_id="__autotest_declined__",
        )
        self._show_onboarding_completion_stage(
            success=success,
            chosen_id=chosen_id,
            best_failed_targets=list(failed_targets or []),
        )

    def _show_onboarding_completion_stage(
        self,
        *,
        success: bool,
        chosen_id: str,
        best_failed_targets: list[object],
    ) -> None:
        self._onboarding_stage = "success" if success else "failed"
        self._sync_onboarding_background_stage(animated=True)

        def _begin_completion_stage(token: int) -> None:
            if token != self._onboarding_transition_token:
                return
            if self._onboarding_result_title_label is not None:
                self._onboarding_result_title_label.setText(
                    self._t("Setup complete")
                    if success
                    else self._t("Setup was not completed")
                )
            if self._onboarding_result_desc_label is not None:
                if success:
                    failed_service_ids = self._service_ids_from_failed_targets(best_failed_targets)
                    if failed_service_ids:
                        failed_names = ", ".join(self._service_title_by_id(service_id) for service_id in failed_service_ids)
                        text = self._t(
                            f"Приложение выбрало лучшую доступную конфигурацию, но не смогло настроить подключение к: {failed_names}. Эти сервисы могут не работать.",
                            f"The app selected the best available configuration, but could not configure access to: {failed_names}. These services may not work.",
                        )
                    else:
                        text = self._t(
                            "Подходящая конфигурация уже выбрана и применена. Можно перейти в главное меню.",
                            "A suitable configuration has been selected and applied. You can continue to the main interface.",
                        )
                else:
                    text = self._t(
                        "Не удалось автоматически подобрать полностью рабочую конфигурацию. Вы можете продолжить без этого шага.",
                        "Could not automatically find a fully working configuration. You can continue without this step.",
                    )
                self._onboarding_result_desc_label.setText(text)
            if success and chosen_id and self._onboarding_result_card is not None:
                chosen_label = self._format_general_option_label(
                    next((item for item in self._sorted_general_options() if item["id"] == chosen_id), {"id": chosen_id, "bundle": "", "name": chosen_id})
                )
                if self._onboarding_found_label is not None:
                    self._onboarding_found_label.setText(self._format_onboarding_general_line(f"General: {chosen_label}"))
                self._reset_widget_opacity(self._onboarding_result_card)
                self._onboarding_result_card.show()
            elif self._onboarding_result_card is not None:
                self._onboarding_result_card.hide()
            if self._onboarding_actions_widget is not None:
                self._onboarding_actions_widget.hide()
            if self._onboarding_result_actions_widget is not None:
                self._reset_widget_opacity(self._onboarding_result_actions_widget)
                self._onboarding_result_actions_widget.show()
            if self._onboarding_result_primary_btn is not None:
                self._onboarding_result_primary_btn.setEnabled(True)
                self._onboarding_result_primary_btn.setVisible(True)
                self._onboarding_result_primary_btn.setText(self._t("Next") if success else self._t("Continue"))
            if self._onboarding_secondary_btn is not None:
                self._onboarding_secondary_btn.hide()
        self._run_onboarding_transition(
            outgoing=self._onboarding_running_stage_panel,
            incoming=self._onboarding_result_stage_panel,
            out_duration=190,
            in_duration=210,
            overlap=82,
            prepare_in=_begin_completion_stage,
        )

    def _finish_onboarding(self) -> None:
        self._mark_onboarding_seen()
        self._onboarding_quick_restart = False
        self._fade_out_onboarding_to_app()

    def _fade_out_onboarding_to_app(self) -> None:
        if self._onboarding_widget is None:
            self._set_onboarding_visible(False)
            self.refresh_all()
            QTimer.singleShot(0, self._restore_sidebar_after_onboarding)
            return
        self._stop_onboarding_glow_orbit()
        pixmap = self._onboarding_widget.grab()
        top_left = self._onboarding_widget.mapTo(self, QPoint(0, 0))
        overlay = QLabel(self)
        overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        overlay.setPixmap(pixmap)
        overlay.setGeometry(QRect(top_left, self._onboarding_widget.size()))
        overlay.show()
        overlay.raise_()
        self._startup_snapshot_ready = True
        self._set_onboarding_visible(False)
        self._sync_power_aura_geometry()
        self.refresh_all()
        QTimer.singleShot(0, self._restore_sidebar_after_onboarding)
        QTimer.singleShot(0, self._sync_power_aura_geometry)
        QTimer.singleShot(80, self._sync_power_aura_geometry)
        effect = QGraphicsOpacityEffect(overlay)
        overlay.setGraphicsEffect(effect)
        effect.setOpacity(1.0)
        anim = QPropertyAnimation(effect, b"opacity", overlay)
        anim.setDuration(280)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)

        def _finish() -> None:
            overlay.hide()
            overlay.deleteLater()
            QTimer.singleShot(80, self._restore_sidebar_after_onboarding)

        anim.finished.connect(_finish)
        overlay._finish_fade_animation = anim  # type: ignore[attr-defined]
        anim.start()

    def _saved_selected_service_ids(self) -> list[str]:
        selected = list(self.context.settings.get().selected_service_ids or [])
        valid = {preset.id for preset in self._all_service_presets()}
        return [item for item in selected if item in valid]

    def _selected_service_ids(self) -> list[str]:
        draft = getattr(self, "_services_draft_service_ids", None)
        if draft is not None:
            return self._normalize_service_ids(draft)
        return self._saved_selected_service_ids()

    def _services_selection_is_deferred(self) -> bool:
        return not bool(getattr(self, "_onboarding_active", False))

    def _update_services_save_button(self) -> None:
        button = getattr(self, "_services_save_btn", None)
        if button is None:
            return
        saved = self._normalize_service_ids(self._saved_selected_service_ids())
        draft = getattr(self, "_services_draft_service_ids", None)
        current = saved if draft is None else self._normalize_service_ids(draft)
        dirty = current != saved
        button.setVisible(dirty)
        if dirty:
            self._position_services_save_button()
            if isinstance(button, PulsingButton):
                button.start_pulse()
        elif isinstance(button, PulsingButton):
            button.stop_pulse()

    def _stage_service_selection(self, normalized: list[str]) -> None:
        previous = set(self._selected_service_ids())
        saved = self._normalize_service_ids(self._saved_selected_service_ids())
        self._services_draft_service_ids = None if normalized == saved else list(normalized)
        self._refresh_category_cards_for_changes(previous.symmetric_difference(normalized))
        self._update_service_selection_summary()
        self._update_services_save_button()

    def _save_pending_service_selection(self) -> None:
        draft = getattr(self, "_services_draft_service_ids", None)
        if draft is None:
            self._update_services_save_button()
            return
        normalized = self._normalize_service_ids(draft)
        self._services_draft_service_ids = None
        self._apply_selected_service_ids(normalized)
        self._update_services_save_button()

    def _normalize_service_ids(self, service_ids: list[str] | tuple[str, ...] | set[str]) -> list[str]:
        raw = {str(item).strip() for item in service_ids if str(item).strip()}
        ordered: list[str] = []
        for preset in self._all_service_presets():
            if preset.id in raw:
                ordered.append(preset.id)
        return ordered

    def _apply_fortnite_service_preferences_locally(self) -> None:
        changes: dict[str, str] = {
            "zapret_ipset_mode": "any",
            "zapret_game_filter_mode": "tcpudp",
        }
        self.context.settings.update(**changes)

    def _on_service_card_toggled(self, service_id: str, selected: bool) -> None:
        mod_id = self._mod_id_from_service(service_id)
        if mod_id:
            entry = self._mod_installed_entry(mod_id)
            if entry is None or not bool(self._obj_field(entry, "enabled", False)):
                self.refresh_services()
                self._show_service_details(service_id)
                return
        current = set(self._selected_service_ids())
        selected = service_id not in current
        if selected:
            current.add(service_id)
        else:
            current.discard(service_id)
        self._set_selected_service_ids(list(current))

    def _schedule_selected_services_backend_sync(self, normalized: list[str], revision: int) -> None:
        self._pending_selected_service_ids = list(normalized)
        self._pending_selected_services_revision = int(revision)
        self._optimistic_selected_service_ids = list(normalized)
        self._services_sync_timer.start(140)

    def _restore_optimistic_service_selection_if_needed(self) -> None:
        if self._optimistic_selected_service_ids is None:
            return
        if self._services_selection_acked_revision >= self._services_selection_revision:
            self._optimistic_selected_service_ids = None
            return
        normalized = self._normalize_service_ids(self._optimistic_selected_service_ids)
        if normalized != self._selected_service_ids():
            self.context.settings.update(selected_service_ids=normalized)
            if "fortnite" in normalized:
                self._apply_fortnite_service_preferences_locally()
            if "ai" in normalized:
                self.context.settings.update(selected_dns_preset="xbox-dns")

    def _flush_selected_services_backend_sync(self) -> None:
        pending = list(self._pending_selected_service_ids or [])
        revision = int(self._pending_selected_services_revision)
        self._pending_selected_service_ids = None
        self._pending_selected_services_revision = 0
        if self.context.backend is None:
            return
        try:
            self._submit_backend_task(
                "set_selected_services",
                {"service_ids": pending, "client_revision": revision},
                action_id="__services_selection__",
            )
        except Exception as error:
            self._show_error(self._t("Services"), str(error))

    def _set_selected_service_ids(self, service_ids: list[str] | tuple[str, ...] | set[str]) -> None:
        normalized = self._normalize_service_ids(service_ids)
        if self._services_selection_is_deferred():
            self._stage_service_selection(normalized)
            return
        self._services_draft_service_ids = None
        self._apply_selected_service_ids(normalized)
        self._update_services_save_button()

    def _apply_selected_service_ids(self, normalized: list[str]) -> None:
        current = self._saved_selected_service_ids()
        if normalized != current:
            self._services_selection_revision += 1
            revision = self._services_selection_revision
            self.context.settings.update(selected_service_ids=normalized)
            if "fortnite" in normalized:
                self._apply_fortnite_service_preferences_locally()
            self._update_profile_carousel()
            self._refresh_category_cards_for_changes(set(current).symmetric_difference(normalized))
            self._update_service_selection_summary()
            self._refresh_dashboard_favorites()
            self._schedule_selected_services_backend_sync(normalized, revision)
            return
        self._update_service_selection_summary()

    def _refresh_category_cards_for_changes(self, changed_ids: set[str]) -> None:
        selected = set(self._selected_service_ids())
        preset_map = {preset.id: preset for preset in self._all_service_presets()}
        for card in self._all_category_cards():
            cat = card.category
            category_changed = bool(changed_ids.intersection(cat.member_ids))
            is_selected = any(sid in selected for sid in cat.member_ids)
            try:
                card.blockSignals(True)
                if category_changed:
                    card.set_icon_pixmap(
                        self._category_card_icon_pixmap(cat, 28, selected=is_selected)
                    )
                    card.set_check_pixmap(self._service_check_pixmap(10))
                    card.set_selected(is_selected)
                changed_presets = [
                    preset_map[sid]
                    for sid in cat.member_ids
                    if sid in preset_map and sid in changed_ids
                ]
                if changed_presets:
                    pixmaps = {
                        preset.id: self._service_icon_pixmap(
                            preset, 24, selected=preset.id in selected
                        )
                        for preset in changed_presets
                    }
                    card.refresh_service_toggles(pixmaps, selected)
            finally:
                try:
                    card.blockSignals(False)
                except Exception:
                    pass

    def _update_service_selection_summary(self) -> None:
        selected = set(self._selected_service_ids())
        categories = self._all_service_categories()
        cat_count = sum(1 for cat in categories if any(sid in selected for sid in cat.member_ids))
        total_cats = len(categories)
        if self._services_count_label is not None:
            self._services_count_label.setText(
                self._t(
                    f"Выбрано: {cat_count} из {total_cats}",
                    f"Selected: {cat_count} of {total_cats}",
                )
            )
        if self._onboarding_services_count_label is not None:
            self._onboarding_services_count_label.hide()
            if cat_count >= self._onboarding_services_minimum:
                text = self._t(
                    f"Выбрано {cat_count} категорий. Можно продолжать.",
                    f"{cat_count} categories selected. You can continue.",
                )
            else:
                remaining = self._onboarding_services_minimum - cat_count
                text = self._t(
                    f"Нужно выбрать ещё {remaining}, минимум {self._onboarding_services_minimum}.",
                    f"Choose {remaining} more, at least {self._onboarding_services_minimum} total.",
                )
            self._onboarding_services_count_label.setText(text)
            good = cat_count >= self._onboarding_services_minimum
            color = "#4f73d9" if (good and is_light_theme(self.context.settings.get().theme)) else "#b86b4b" if is_light_theme(self.context.settings.get().theme) else "#7ea5ff" if good else "#d18a5e"
            self._onboarding_services_count_label.setStyleSheet(
                f"color: {color}; background: transparent;"
            )
        if self._onboarding_primary_btn is not None and self._onboarding_stage == "services":
            self._onboarding_primary_btn.setEnabled(False)
            self._onboarding_primary_btn.setVisible(False)
        if self._onboarding_service_action_btn is not None:
            self._onboarding_service_action_btn.set_selection_state(
                cat_count,
                self._onboarding_services_minimum,
                text=self._t("Continue"),
            )
            self._position_onboarding_service_action()
        self._update_services_save_button()

    def _all_category_cards(self) -> list[ServiceCategoryCard]:
        seen: set[int] = set()
        result: list[ServiceCategoryCard] = []
        for card in self._category_cards + self._onboarding_category_cards:
            cid = id(card)
            if cid not in seen:
                seen.add(cid)
                result.append(card)
        return result

    def refresh_services(self) -> None:
        settings = self.context.settings.get()
        theme = settings.theme
        accent = settings.accent_color
        selected = set(self._selected_service_ids())
        cards = self._all_category_cards()
        signature = (
            theme,
            str(accent),
            tuple(sorted(selected)),
            str(getattr(settings, "language", "")),
            tuple(id(card) for card in cards),
            int(getattr(self, "_service_catalog_revision", 0)),
        )
        if signature == getattr(self, "_services_refresh_signature", None):
            self._update_service_selection_summary()
            return
        preset_map = {preset.id: preset for preset in self._all_service_presets()}
        for card in cards:
            cat = card.category
            is_selected = any(sid in selected for sid in cat.member_ids)
            try:
                card.blockSignals(True)
                card.set_theme(theme)
                card.set_accent_color(accent)
                card.set_texts(cat.title_en, self._t(cat.description_ru, cat.description_en))
                card.set_icon_pixmap(self._category_card_icon_pixmap(cat, 28, selected=is_selected))
                card.set_check_pixmap(self._service_check_pixmap(10))
                card.set_selected(is_selected)
                cat_presets = [preset_map[sid] for sid in cat.member_ids if sid in preset_map]
                pixmaps: dict[str, QPixmap] = {}
                for preset in cat_presets:
                    pixmaps[preset.id] = self._service_icon_pixmap(preset, 24, selected=preset.id in selected)
                card.refresh_service_toggles(pixmaps, selected)
            finally:
                try:
                    card.blockSignals(False)
                except Exception:
                    pass
        self._services_refresh_signature = signature
        self._update_service_selection_summary()

    def _refresh_category_cards(self) -> None:
        selected = set(self._selected_service_ids())
        cards = self._all_category_cards()
        preset_map = {preset.id: preset for preset in self._all_service_presets()}
        changed_ids = set(selected)
        changed_ids.update(self._saved_selected_service_ids())
        for card in cards:
            cat = card.category
            is_selected = any(sid in selected for sid in cat.member_ids)
            try:
                card.blockSignals(True)
                card.set_icon_pixmap(self._category_card_icon_pixmap(cat, 28, selected=is_selected))
                card.set_check_pixmap(self._service_check_pixmap(10))
                card.set_selected(is_selected)
                cat_presets = [preset_map[sid] for sid in cat.member_ids if sid in preset_map]
                pixmaps: dict[str, QPixmap] = {}
                for preset in cat_presets:
                    if changed_ids and preset.id not in changed_ids:
                        continue
                    pixmaps[preset.id] = self._service_icon_pixmap(preset, 24, selected=preset.id in selected)
                card.refresh_service_toggles(pixmaps, selected)
            finally:
                try:
                    card.blockSignals(False)
                except Exception:
                    pass

    def _on_component_action_done(self, action_id: str) -> None:
        if action_id == "__settings__":
            self._hide_loading_overlay()
            self._mark_dirty("dashboard", "components", "files", "tray")
            return

        if action_id == "__favorite__":
            return

        if action_id == "__autotest_declined__":
            return

        if action_id == "__merge__":
            self._mark_dirty("dashboard")
            return

        if action_id == "__merge_rebuild__":
            self._mark_dirty("dashboard", "mods", "files", "logs", "tray")
            return

        if action_id == "__files_collection__":
            self._mark_dirty("dashboard", "files", "logs", "tray")
            return

        if action_id == "__file_saved__":
            self._request_page_refresh("logs")
            return

        if action_id == "__general__":
            if self._general_loading_combo is not None:
                try:
                    self._general_loading_combo.setEnabled(True)
                except RuntimeError:
                    pass
            if self._general_loading_label is not None:
                try:
                    self._general_loading_label.hide()
                    self._general_loading_label.setText("")
                except RuntimeError:
                    pass
            self._general_loading_combo = None
            self._general_loading_label = None
            if not self._component_loading_buttons:
                self._component_loading_timer.stop()
            self._mark_dirty("dashboard", "components", "tray")
            return

        self._stop_component_loading(action_id)
        self._mark_dirty("dashboard", "components", "tray")

    def _run_general_tests_popup(self, auto_apply: bool = False, embedded: bool = False) -> None:
        if self._general_test_running:
            return
        options = self._general_options_for_current_service_tests(self._sorted_general_options())
        if not options:
            if embedded:
                self._onboarding_running = False
                if self._onboarding_progress_label is not None:
                    self._onboarding_progress_label.hide()
                if self._onboarding_progress_counter_label is not None:
                    self._onboarding_progress_counter_label.hide()
                if self._onboarding_progress_bar is not None:
                    self._onboarding_progress_bar.hide()
                if self._onboarding_actions_widget is not None:
                    self._onboarding_actions_widget.show()
            self._show_info(self._t("Find best configuration"), self._t("The configuration list is empty."))
            return

        self._general_test_running = True
        self._general_test_cancelled = False
        self._general_test_show_results = True
        self._general_test_auto_apply = auto_apply
        self._general_test_embedded = embedded
        self._general_test_original_general = str(self.context.settings.get().selected_zapret_general or "")
        self._general_test_started_at = time.time()
        self._general_test_current_index = 0
        self._general_test_total = len(options)
        self._general_test_last_progress_at = self._general_test_started_at
        self._general_test_options = options
        self._general_test_results = []
        self._general_test_next_option_index = 0
        targets = self._standard_test_targets()
        self._general_test_target_budget_seconds = sum(3 if str(item.get("type", "url")) == "url" else 2 for item in targets)
        self._general_test_remaining_budget_seconds = max(1, self._general_test_total * self._general_test_target_budget_seconds)
        self._general_test_found_working_id = ""
        if embedded:
            self._general_test_dialog = None
            self._general_test_status_label = self._onboarding_progress_label
            self._general_test_eta_label = None
            self._general_test_counter_label = self._onboarding_progress_counter_label
            self._general_test_progress_bar = self._onboarding_progress_bar
            self._prepare_general_test_runtime_before_run()
            return

        dialog = AppDialog(self, self.context, self._t("Find best configuration"))
        title = QLabel(
            self._t(
                "Сейчас приложение по очереди проверит все доступные конфигурации и посмотрит, какие из них действительно дают подключение ко всем тестовым серверам. Этот процесс может занять много времени.",
                "The app will now test each available configuration and show which ones can actually reach all test servers. This process may take a while.",
            )
        )
        title.setWordWrap(True)
        dialog.body_layout.addWidget(title)
        status = QLabel(self._t("Preparing..."))
        status.setProperty("class", "muted")
        dialog.body_layout.addWidget(status)
        eta = QLabel(self._t("Estimating time..."))
        eta.setProperty("class", "muted")
        dialog.body_layout.addWidget(eta)
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        dialog.body_layout.addWidget(bar)
        counter = QLabel("")
        counter.setProperty("class", "muted")
        counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dialog.body_layout.addWidget(counter)
        dialog.prepare_and_center()
        dialog.show()
        self._general_test_dialog = dialog
        self._general_test_status_label = status
        self._general_test_eta_label = eta
        self._general_test_counter_label = counter
        self._general_test_progress_bar = bar
        dialog.rejected.connect(self._cancel_general_tests)
        self._update_general_test_eta()
        self._general_test_eta_timer.start()
        self._prepare_general_test_runtime_before_run()

    def _cancel_general_tests(self) -> None:
        if not self._general_test_running and not self._general_test_task_id:
            return
        self._general_test_cancelled = True
        self._general_test_show_results = False
        self._general_test_running = False
        self._general_test_eta_timer.stop()
        if self.context.backend is not None and self._general_test_task_id:
            self.context.backend.cancel(self._general_test_task_id)
        original = str(self._general_test_original_general or "").strip()
        if original:
            self.context.settings.update(selected_zapret_general=original)
        if self._general_test_dialog is not None:
            self._general_test_dialog = None
        self._general_test_status_label = None
        self._general_test_eta_label = None
        self._general_test_counter_label = None
        self._general_test_progress_bar = None
        self._general_test_auto_apply = False
        self._clear_windows_taskbar_progress()
        if self._general_test_embedded:
            self._general_test_embedded = False
            self._onboarding_running = False
            if self._onboarding_progress_label is not None:
                self._onboarding_progress_label.setText(self._t("Configuration selection stopped."))
            if self._onboarding_primary_btn is not None:
                self._onboarding_primary_btn.setEnabled(True)
                self._onboarding_primary_btn.setVisible(True)
                self._onboarding_primary_btn.setText(self._t("Next"))
            if self._onboarding_actions_widget is not None:
                self._onboarding_actions_widget.show()
        self._mark_dirty("dashboard", "components", "tray")
        self._restore_general_test_runtime_after_run()

    # ── Smart auto-select ─────────────────────────────────────────────────────

    def _run_smart_autoselect_popup(self) -> None:
        if getattr(self, "_smart_autoselect_task_id", None):
            return
        settings = self.context.settings.get()
        dialog = AppDialog(
            self, self.context, self._t("Умный автоподбор", "Smart auto-select")
        )
        intro = QLabel(
            self._t(
                "Проверяет все стратегии на всех целевых доменах, выбирает базовую "
                "стратегию и добавляет правила маршрутизации для доменов, которые "
                "она не покрывает.",
                "Scans every strategy against all target domains, picks the base "
                "strategy and adds routing rules for the domains it misses.",
            )
        )
        intro.setWordWrap(True)
        dialog.body_layout.addWidget(intro)
        modes = QLabel(
            self._t(
                f"Режимы: ipset {settings.zapret_ipset_mode}, game filter {settings.zapret_game_filter_mode}.",
                f"Modes: ipset {settings.zapret_ipset_mode}, game filter {settings.zapret_game_filter_mode}.",
            )
        )
        modes.setProperty("class", "muted")
        modes.setWordWrap(True)
        dialog.body_layout.addWidget(modes)

        progress = QProgressBar()
        progress.setRange(0, 0)
        dialog.body_layout.addWidget(progress)
        chart = SmartAutoselectChart(self, translator=self._t)
        chart.set_theme(settings.theme)
        dialog.body_layout.addWidget(chart)
        status = QLabel(self._t("Готово к сканированию.", "Ready to scan."))
        status.setWordWrap(True)
        dialog.body_layout.addWidget(status)
        result_label = QLabel("")
        result_label.setWordWrap(True)
        dialog.body_layout.addWidget(result_label)

        row = QHBoxLayout()
        row.addStretch(1)
        close_btn = QPushButton(self._t("Закрыть", "Close"))
        start_btn = QPushButton(self._t("Начать сканирование", "Start scan"))
        start_btn.setProperty("class", "primary")
        close_btn.clicked.connect(dialog.reject)
        start_btn.clicked.connect(self._start_smart_autoselect)
        row.addWidget(close_btn)
        row.addWidget(start_btn)
        dialog.body_layout.addLayout(row)

        self._smart_autoselect_dialog = dialog
        self._smart_autoselect_progress = progress
        self._smart_autoselect_chart = chart
        self._smart_autoselect_status = status
        self._smart_autoselect_result = result_label
        self._smart_autoselect_start = start_btn
        self._smart_autoselect_rows = []
        self._smart_autoselect_task_id = None
        self._smart_autoselect_cancelled = False
        dialog.finished.connect(self._on_smart_autoselect_dialog_closed)
        dialog.prepare_and_center()
        dialog.exec()

    def _start_smart_autoselect(self) -> None:
        pending = getattr(self, "_smart_autoselect_pending_proposal", None)
        if isinstance(pending, dict) and getattr(self, "_smart_autoselect_use_api", False):
            self._apply_smart_autoselect_via_api()
            return
        if getattr(self, "_smart_autoselect_task_id", None) or getattr(
            self, "_smart_autoselect_operation_id", None
        ):
            return
        settings = self.context.settings.get()
        start_btn = getattr(self, "_smart_autoselect_start", None)
        status = getattr(self, "_smart_autoselect_status", None)
        progress = getattr(self, "_smart_autoselect_progress", None)
        if isinstance(start_btn, QPushButton):
            start_btn.setEnabled(False)
        if isinstance(status, QLabel):
            status.setText(self._t("Сканирование стратегий…", "Scanning strategies…"))
        if isinstance(progress, QProgressBar):
            progress.setRange(0, 0)
        self._smart_autoselect_cancelled = False
        self._smart_autoselect_rows = []
        self._smart_autoselect_pending_proposal = None
        chart = getattr(self, "_smart_autoselect_chart", None)
        if chart is not None:
            try:
                chart.set_theme(settings.theme)
                chart.clear()
            except Exception:
                pass
        self._smart_autoselect_apply_button(False)
        client = self._get_routing_api()
        if client is not None:
            supports = getattr(client, "supports", None)
            api_ok = callable(supports) and bool(supports("autoselect.start"))
        else:
            api_ok = False
        if api_ok:
            self._smart_autoselect_use_api = True
            self._smart_autoselect_operation_id = None
            try:
                task_id = client.autoselect_start(
                    {
                        "ipset_mode": str(settings.zapret_ipset_mode or "loaded"),
                        "game_filter_mode": str(settings.zapret_game_filter_mode or "tcpudp"),
                    },
                    on_done=self._on_smart_autoselect_api_handle,
                    on_error=self._on_smart_autoselect_api_error,
                )
                self._smart_autoselect_task_id = task_id
                return
            except Exception as error:  # noqa: BLE001
                self._smart_autoselect_use_api = False
                if isinstance(status, QLabel):
                    status.setText(str(error))
                if isinstance(start_btn, QPushButton):
                    start_btn.setEnabled(True)
                return
        try:
            self._smart_autoselect_task_id = self._submit_backend_task(
                "run_smart_autoselect",
                {
                    "ipset_mode": str(settings.zapret_ipset_mode or "loaded"),
                    "game_mode": str(settings.zapret_game_filter_mode or "tcpudp"),
                },
                action_id="__smart_autoselect__",
            )
        except Exception as error:
            if isinstance(status, QLabel):
                status.setText(str(error))
            if isinstance(start_btn, QPushButton):
                start_btn.setEnabled(True)

    def _on_smart_autoselect_progress(self, payload: dict) -> None:
        kind = str(payload.get("kind", "") or "")
        progress = getattr(self, "_smart_autoselect_progress", None)
        status = getattr(self, "_smart_autoselect_status", None)
        if kind == "scan_result":
            row = payload.get("result")
            if isinstance(row, dict):
                rows = getattr(self, "_smart_autoselect_rows", None)
                if isinstance(rows, list):
                    rows.append(row)
                covered = int(row.get("covered_count", 0) or 0)
                chart = getattr(self, "_smart_autoselect_chart", None)
                if chart is not None:
                    try:
                        chart.add_scan(row)
                    except Exception:
                        pass
                if isinstance(status, QLabel):
                    status.setText(
                        self._t(
                            f"Проверено: {row.get('name', '')} — покрыто {covered} домен(ов).",
                            f"Checked: {row.get('name', '')} — {covered} domain(s) covered.",
                        )
                    )
                if getattr(self, "_smart_autoselect_embedded", False):
                    counter = getattr(self, "_onboarding_progress_counter_label", None)
                    if isinstance(counter, QLabel):
                        count = len(rows) if isinstance(rows, list) else 0
                        counter.setText(
                            self._t(
                                f"Проверено стратегий: {count}",
                                f"Strategies checked: {count}",
                            )
                        )
            return
        total = max(1, int(payload.get("total", 1) or 1))
        current = max(0, min(total, int(payload.get("current", 0) or 0)))
        name = str(payload.get("name", "") or "")
        if isinstance(progress, QProgressBar):
            progress.setRange(0, total)
            progress.setValue(current)
        if isinstance(status, QLabel):
            status.setText(
                self._t(
                    f"Сканирование {current} из {total}: {name}",
                    f"Scanning {current} of {total}: {name}",
                )
            )
        if getattr(self, "_smart_autoselect_embedded", False):
            counter = getattr(self, "_onboarding_progress_counter_label", None)
            if isinstance(counter, QLabel):
                counter.setText(f"{current} / {total}")

    def _cancel_active_smart_autoselect(self) -> None:
        task_id = getattr(self, "_smart_autoselect_task_id", None)
        operation_id = getattr(self, "_smart_autoselect_operation_id", None)
        pending = isinstance(
            getattr(self, "_smart_autoselect_pending_proposal", None), dict
        )
        if not task_id and not operation_id:
            if pending:
                self._smart_autoselect_pending_proposal = None
                self._smart_autoselect_finish(enable_button=True, clear_pending=True)
            return
        self._smart_autoselect_cancelled = True
        client = self._get_routing_api()
        if client is not None and operation_id:
            try:
                client.operation_cancel(str(operation_id))
            except Exception:
                pass
        backend = getattr(getattr(self, "context", None), "backend", None)
        if backend is not None and task_id:
            try:
                backend.cancel(str(task_id))
            except Exception:
                pass

    def _on_smart_autoselect_dialog_closed(self, _result: int) -> None:
        self._cancel_active_smart_autoselect()

    def _cancel_smart_autoselect(self) -> None:
        self._cancel_active_smart_autoselect()

    def _on_smart_autoselect_done(self, payload: dict) -> None:
        was_cancelled = bool(getattr(self, "_smart_autoselect_cancelled", False))
        self._smart_autoselect_task_id = None
        self._smart_autoselect_cancelled = False
        self._smart_autoselect_operation_id = None
        self._smart_autoselect_pending_proposal = None
        apply_button = getattr(self, "_smart_autoselect_apply_button", None)
        if callable(apply_button):
            apply_button(False)
        progress = getattr(self, "_smart_autoselect_progress", None)
        status = getattr(self, "_smart_autoselect_status", None)
        result_label = getattr(self, "_smart_autoselect_result", None)
        start_btn = getattr(self, "_smart_autoselect_start", None)
        if isinstance(progress, QProgressBar):
            progress.setRange(0, 1)
            progress.setValue(1)
        if isinstance(start_btn, QPushButton):
            start_btn.setEnabled(True)

        state = str(payload.get("status", "") or "error")
        if was_cancelled and state == "ok":
            # The dialog was closed while the last strategy was still running.
            scanned = len(payload.get("scanned") or [])
            total = int(payload.get("strategies_total", 0) or 0)
            if not total or scanned < total:
                state = "cancelled"
        if state == "cancelled":
            if isinstance(status, QLabel):
                status.setText(
                    self._t(
                        "Сканирование отменено. Настройки не изменены.",
                        "Scan cancelled. Settings were left unchanged.",
                    )
                )
            _maybe_finish_onboarding_smart(self, success=False)
            return
        if state == "no_working_strategy":
            if isinstance(status, QLabel):
                status.setText(
                    self._t(
                        "Ни одна стратегия не покрывает целевые домены. Настройки не изменены.",
                        "No strategy covers the target domains. Settings were left unchanged.",
                    )
                )
            _maybe_finish_onboarding_smart(self, success=False)
            return
        if state != "ok" or not payload.get("base_strategy_id"):
            if isinstance(status, QLabel):
                status.setText(
                    str(payload.get("error", "") or self._t("Не удалось выполнить сканирование.", "The scan failed."))
                )
            _maybe_finish_onboarding_smart(self, success=False)
            return

        rules = payload.get("rules") if isinstance(payload.get("rules"), list) else []
        base_id = str(payload.get("base_strategy_id", "") or "")
        # A pending edit in the routing table would otherwise be flushed by the
        # refresh below and overwrite the freshly generated rules.
        self._flush_routing_save()
        existing_rules = list(getattr(self.context.settings.get(), "routing_rules", []) or [])
        merged_rules = merge_smart_rules(existing_rules, rules)
        self.context.settings.update(
            selected_zapret_general=base_id,
            zapret_ipset_mode=str(payload.get("ipset_mode", "loaded") or "loaded"),
            zapret_game_filter_mode=str(payload.get("game_mode", "tcpudp") or "tcpudp"),
            routing_rules=merged_rules,
            general_autotest_done=True,
        )
        try:
            self._set_general_favorite(base_id, True)
        except Exception:
            pass
        if isinstance(status, QLabel):
            status.setText(self._t("Готово.", "Done."))
        base_label = " ".join(
            part
            for part in (
                f"({payload.get('base_bundle')})" if payload.get("base_bundle") else "",
                str(payload.get("base_name", "") or base_id),
            )
            if part
        )
        uncovered = payload.get("uncovered") if isinstance(payload.get("uncovered"), list) else []
        summary = self._t(
            f"Базовая стратегия: {base_label}. Правил маршрутизации: {len(merged_rules)}. "
            f"Покрыто доменов: {payload.get('covered_count', 0)} из {payload.get('domains_count', 0)}.",
            f"Base strategy: {base_label}. Routing rules: {len(merged_rules)}. "
            f"Domains covered: {payload.get('covered_count', 0)} of {payload.get('domains_count', 0)}.",
        )
        if uncovered:
            summary += "\n" + self._t(
                "Без обхода: " + ", ".join(str(item) for item in uncovered[:12]),
                "Uncovered: " + ", ".join(str(item) for item in uncovered[:12]),
            )
        summary += "\n" + self._t(
            "Настройки применятся при следующем запуске Zapret.",
            "The settings apply the next time Zapret starts.",
        )
        if isinstance(result_label, QLabel):
            result_label.setText(summary)
        self._mark_dirty("dashboard", "components", "tray")
        self.refresh_all()
        if getattr(self, "_routing_table", None) is not None:
            self._refresh_routing_page()
        chart = getattr(self, "_smart_autoselect_chart", None)
        if chart is not None and getattr(chart, "scans_count", 0) == 0:
            for scan in payload.get("scans") or payload.get("matrix") or []:
                try:
                    chart.add_scan(scan)
                except Exception:
                    pass
        _maybe_finish_onboarding_smart(self, success=True, chosen_id=base_id)

    def _start_next_general_test(self) -> None:
        if self._general_test_cancelled:
            return
        if self._general_test_next_option_index >= len(self._general_test_options):
            self._on_general_test_done(list(self._general_test_results))
            return
        option = self._general_test_options[self._general_test_next_option_index]
        config_index = self._general_test_next_option_index + 1
        if self._general_test_progress_bar is not None:
            self._general_test_progress_bar.setMaximum(100)
            self._general_test_progress_bar.setValue(0)
        if self._general_test_counter_label is not None:
            self._general_test_counter_label.setText(self._format_general_test_counter(config_index, self._general_test_total))
            self._general_test_counter_label.show()
        self._set_windows_taskbar_progress(0)
        self._general_test_task_id = self._submit_backend_task(
            "run_general_diagnostic_single",
            {
                "general_id": option["id"],
                "ipset_mode": option.get("ipset_mode", "loaded"),
                "game_mode": option.get("game_mode", "tcpudp"),
            },
            action_id="__general_test__",
        )

    def _start_batch_general_test(self) -> None:
        if self._general_test_cancelled:
            return
        batch = [
            {
                "general_id": str(opt.get("id", "") or ""),
                "ipset_mode": str(opt.get("ipset_mode", "loaded") or "loaded"),
                "game_mode": str(opt.get("game_mode", "tcpudp") or "tcpudp"),
            }
            for opt in self._general_test_options
        ]
        if not batch:
            self._on_general_test_done([])
            return
        if self._general_test_progress_bar is not None:
            self._general_test_progress_bar.setMaximum(100)
            self._general_test_progress_bar.setValue(0)
        if self._general_test_counter_label is not None:
            self._general_test_counter_label.setText(
                self._format_general_test_counter(0, self._general_test_total)
            )
            self._general_test_counter_label.show()
        self._set_windows_taskbar_progress(0)
        self._general_test_task_id = self._submit_backend_task(
            "run_general_diagnostic_batch",
            {"batch": batch},
            action_id="__general_test_batch__",
        )

    def _format_general_test_counter(self, current: int, total: int) -> str:
        return self._t(
            f"{max(1, int(current))} конфигурация из {max(1, int(total))}",
            f"Configuration {max(1, int(current))} of {max(1, int(total))}",
        )

    def _on_general_test_progress(self, payload: object) -> None:
        config_only = isinstance(payload, dict) and bool(payload.get("config_only"))
        if config_only:
            config_index = int(payload.get("config_index", 1) or 1)
            config_total = int(payload.get("config_total", 1) or 1)
            name = str(payload.get("config_name", "") or "")
            current = max(0, config_index - 1)
            total = config_total
        elif isinstance(payload, dict):
            current = int(payload.get("target_current", payload.get("current", 0)) or 0)
            total = int(payload.get("target_total", payload.get("total", 0)) or 0)
            name = str(payload.get("target_name", payload.get("name", "")) or "")
            config_index = int(payload.get("config_index", self._general_test_next_option_index + 1) or 1)
            config_total = int(payload.get("config_total", self._general_test_total) or self._general_test_total or 1)
        else:
            current = 0
            total = 0
            name = ""
            config_index = self._general_test_next_option_index + 1
            config_total = self._general_test_total or 1
        self._general_test_current_index = current
        self._general_test_last_progress_at = time.time()
        progress_value = 0
        if total > 0:
            progress_value = int(round((max(0, min(total, current)) / max(1, total)) * 100))
        if self._general_test_progress_bar is not None:
            self._general_test_progress_bar.setMaximum(100)
            self._general_test_progress_bar.setValue(max(0, min(100, progress_value)))
        if self._general_test_counter_label is not None:
            self._general_test_counter_label.setText(self._format_general_test_counter(config_index, config_total))
            self._general_test_counter_label.show()
        self._set_windows_taskbar_progress(progress_value)
        if self._general_test_status_label is not None:
            if config_only:
                self._general_test_status_label.setText(
                    name or self._t("Проверяется конфигурация...", "Checking configuration...")
                )
            else:
                self._general_test_status_label.setText(
                    self._t(
                        f"Проверяется: {name}" if name else "Проверяется текущая конфигурация...",
                        f"Checking: {name}" if name else "Checking current configuration...",
                    )
                )
        self._update_general_test_eta()

    def _update_general_test_eta(self) -> None:
        if self._general_test_eta_label is None or self._general_test_total <= 0:
            return
        if self._general_test_started_at <= 0:
            self._general_test_eta_label.setText(self._t("Estimating time..."))
            return
        if self._general_test_running and self._general_test_remaining_budget_seconds > 0:
            self._general_test_remaining_budget_seconds = max(0, self._general_test_remaining_budget_seconds - 1)
        shown_seconds = max(1, int(round(self._general_test_remaining_budget_seconds * 0.75))) if self._general_test_running else 0
        self._general_test_eta_label.setText(
            self._t(
                f"Осталось примерно: {shown_seconds} сек.",
                f"About {shown_seconds}s remaining.",
            )
        )

    def _on_batch_general_result(self, result: dict) -> None:
        if not self._general_test_running:
            return
        self._general_test_next_option_index += 1
        self._general_test_last_progress_at = time.time()
        passed = int(result.get("passed_targets", 0) or 0)
        total_targets = int(result.get("total_targets", 0) or 0)
        self._general_test_remaining_budget_seconds = max(
            0,
            self._general_test_remaining_budget_seconds - max(1, self._general_test_target_budget_seconds),
        )
        if self._general_test_progress_bar is not None:
            self._general_test_progress_bar.setMaximum(100)
            pct = int(round((self._general_test_next_option_index / max(1, self._general_test_total)) * 100))
            self._general_test_progress_bar.setValue(min(100, pct))
        if self._general_test_counter_label is not None:
            self._general_test_counter_label.setText(
                self._format_general_test_counter(self._general_test_next_option_index, self._general_test_total)
            )
            self._general_test_counter_label.show()
        self._set_windows_taskbar_progress(min(100, int(round((self._general_test_next_option_index / max(1, self._general_test_total)) * 100))))
        if str(result.get("status", "")) == "ok" and not self._general_test_found_working_id:
            self._general_test_found_working_id = str(result.get("id", ""))
            if self._general_test_embedded:
                pass
            else:
                dialog = AppDialog(self, self.context, self._t("Working configuration found"))
                label = QLabel(
                    self._t(
                        "Найдена полностью рабочая конфигурация. Остановиться и использовать её или продолжить проверку остальных?",
                        "A fully working configuration has been found. Stop and use it, or continue checking the rest?",
                    )
                )
                label.setWordWrap(True)
                dialog.body_layout.addWidget(label)
                row = QHBoxLayout()
                row.addStretch(1)
                stop_btn = QPushButton(self._t("Use found config"))
                cont_btn = QPushButton(self._t("Check the rest"))
                stop_btn.setProperty("class", "primary")
                stop_btn.clicked.connect(dialog.accept)
                cont_btn.clicked.connect(dialog.reject)
                row.addWidget(cont_btn)
                row.addWidget(stop_btn)
                dialog.body_layout.addLayout(row)
                dialog.prepare_and_center()
                use_found = dialog.exec() == QDialog.DialogCode.Accepted
                if use_found:
                    chosen_id = self._general_test_found_working_id
                    if chosen_id:
                        chosen_raw = next((raw for raw in self._general_test_results if str(raw.get("id", "")) == chosen_id), {})
                        current_settings = self.context.settings.get()
                        self.context.settings.update(
                            selected_zapret_general=chosen_id,
                            zapret_ipset_mode=str(chosen_raw.get("ipset_mode", current_settings.zapret_ipset_mode) or current_settings.zapret_ipset_mode),
                            zapret_game_filter_mode=str(chosen_raw.get("game_mode", current_settings.zapret_game_filter_mode) or current_settings.zapret_game_filter_mode),
                            general_autotest_done=True,
                        )
                        self._set_general_favorite(chosen_id, True)
                    self._general_test_cancelled = True
                    if self.context.backend is not None and self._general_test_task_id:
                        self.context.backend.cancel(self._general_test_task_id)

    def _on_general_test_done(self, results: object) -> None:
        if self._general_test_cancelled:
            self._general_test_task_id = None
            self._general_test_auto_apply = False
            self._general_test_embedded = False
            self._clear_windows_taskbar_progress()
            return
        if isinstance(results, dict) and results.get("id"):
            self._general_test_task_id = None
            self._general_test_results.append(results)
            self._general_test_next_option_index += 1
            if self._general_test_progress_bar is not None:
                self._general_test_progress_bar.setMaximum(100)
                self._general_test_progress_bar.setValue(100)
            self._set_windows_taskbar_progress(100)
            passed = int(results.get("passed_targets", 0) or 0)
            total_targets = int(results.get("total_targets", 0) or 0)
            self._general_test_remaining_budget_seconds = max(
                0,
                self._general_test_remaining_budget_seconds - max(1, self._general_test_target_budget_seconds),
            )
            if str(results.get("status", "")) == "ok" and not self._general_test_found_working_id:
                self._general_test_found_working_id = str(results.get("id", ""))
                if self._general_test_embedded:
                    results = list(self._general_test_results)
                else:
                    dialog = AppDialog(self, self.context, self._t("Working configuration found"))
                    label = QLabel(
                        self._t(
                            "Найдена полностью рабочая конфигурация. Остановиться и использовать её или продолжить проверку остальных?",
                            "A fully working configuration has been found. Stop and use it, or continue checking the rest?",
                        )
                    )
                    label.setWordWrap(True)
                    dialog.body_layout.addWidget(label)
                    row = QHBoxLayout()
                    row.addStretch(1)
                    stop_btn = QPushButton(self._t("Use found config"))
                    cont_btn = QPushButton(self._t("Check the rest"))
                    stop_btn.setProperty("class", "primary")
                    stop_btn.clicked.connect(dialog.accept)
                    cont_btn.clicked.connect(dialog.reject)
                    row.addWidget(cont_btn)
                    row.addWidget(stop_btn)
                    dialog.body_layout.addLayout(row)
                    dialog.prepare_and_center()
                    use_found = dialog.exec() == QDialog.DialogCode.Accepted
                    if use_found:
                        chosen_id = self._general_test_found_working_id
                        if chosen_id:
                            chosen_raw = next((raw for raw in self._general_test_results if str(raw.get("id", "")) == chosen_id), {})
                            current_settings = self.context.settings.get()
                            self.context.settings.update(
                                selected_zapret_general=chosen_id,
                                zapret_ipset_mode=str(chosen_raw.get("ipset_mode", current_settings.zapret_ipset_mode) or current_settings.zapret_ipset_mode),
                                zapret_game_filter_mode=str(chosen_raw.get("game_mode", current_settings.zapret_game_filter_mode) or current_settings.zapret_game_filter_mode),
                                general_autotest_done=True,
                            )
                            self._set_general_favorite(chosen_id, True)
                        results = list(self._general_test_results)
                    else:
                        self._start_next_general_test()
                        return
            elif self._general_test_next_option_index < len(self._general_test_options):
                self._start_next_general_test()
                return
            else:
                results = list(self._general_test_results)

        self._general_test_running = False
        self._general_test_task_id = None
        self._general_test_eta_timer.stop()
        if self._general_test_dialog is not None:
            self._general_test_dialog.accept()
        self._general_test_dialog = None
        self._general_test_status_label = None
        self._general_test_eta_label = None
        self._general_test_counter_label = None
        self._general_test_progress_bar = None
        self._clear_windows_taskbar_progress()
        self._show_mod_welcome_once()
        if self.isMinimized() or not self.isActiveWindow():
            hwnd = self._window_hwnd()
            if hwnd:
                self._windows_taskbar.flash_attention(hwnd)

        checked = results if isinstance(results, list) else []
        working: list[str] = []
        failed: list[str] = []
        best_label = ""
        best_score = -1
        best_total = 0
        best_id = ""
        best_working_id = ""
        best_failed_targets: list[object] = []
        for raw in checked:
            if not isinstance(raw, dict):
                continue
            label = self._format_general_option_label(
                {
                    "id": str(raw.get("id", "")),
                    "bundle": str(raw.get("bundle", "")),
                    "name": str(raw.get("name", "")),
                }
            )
            passed = int(str(raw.get("passed_targets", 0)) or 0)
            total = int(str(raw.get("total_targets", 0)) or 0)
            if passed > best_score:
                best_score = passed
                best_total = total
                best_label = label
                best_id = str(raw.get("id", ""))
                best_failed_targets = list(raw.get("failed_targets", []) or [])
            if raw.get("status") == "ok":
                working.append(label)
                if not best_working_id:
                    best_working_id = str(raw.get("id", ""))
            else:
                error_text = str(raw.get("error", "")).strip() or self._t("failed to start")
                failed.append(f"{label} - {error_text}")

        chosen_id = best_working_id or best_id
        auto_applied = False
        if self._general_test_auto_apply and chosen_id:
            chosen_raw = next((raw for raw in checked if isinstance(raw, dict) and str(raw.get("id", "")) == chosen_id), {})
            current_settings = self.context.settings.get()
            self.context.settings.update(
                selected_zapret_general=chosen_id,
                zapret_ipset_mode=str(chosen_raw.get("ipset_mode", current_settings.zapret_ipset_mode) or current_settings.zapret_ipset_mode),
                zapret_game_filter_mode=str(chosen_raw.get("game_mode", current_settings.zapret_game_filter_mode) or current_settings.zapret_game_filter_mode),
                general_autotest_done=True,
            )
            self._set_general_favorite(chosen_id, True)
            self.refresh_all()
            auto_applied = True
        self._general_test_auto_apply = False
        self._restore_general_test_runtime_after_run()

        if self._general_test_embedded:
            self._general_test_embedded = False
            self._onboarding_running = False
            self._stop_onboarding_glow_orbit()
            if self._onboarding_services_panel is not None:
                self._onboarding_services_panel.hide()
            self._show_onboarding_completion_stage(
                success=bool(chosen_id and self._onboarding_result_card is not None),
                chosen_id=chosen_id,
                best_failed_targets=best_failed_targets,
            )
            self.context.settings.update(general_autotest_done=True)
            self._mark_onboarding_seen()
            self._submit_backend_task("set_general_autotest_done", {"done": True}, action_id="__autotest_declined__")
            return

        if not self._general_test_show_results:
            self._mark_dirty("dashboard", "components", "tray")
            return

        dialog = AppDialog(self, self.context, self._t("Test results"))
        title = QLabel(self._t("Testing is complete."))
        title.setProperty("class", "title")
        dialog.body_layout.addWidget(title)
        extra_lines = self._general_test_result_notes(checked)
        if extra_lines:
            extra = QLabel("\n".join(extra_lines))
            extra.setProperty("class", "muted")
            extra.setWordWrap(True)
            dialog.body_layout.addWidget(extra)
        summary = QTextEdit()
        summary.setReadOnly(True)
        summary.setMinimumHeight(260)
        summary.setPlainText(
            f"{self._t('Working:')}\n"
            + ("\n".join(working) if working else self._t("No fully working configurations."))
            + "\n\n"
            + (
                f"{self._t('Best result:')}\n{best_label} ({best_score}/{best_total})\n\n"
                if not working and best_label
                else ""
            )
            + (
                f"{self._t('Applied automatically:')}\n"
                f"{self._format_general_option_label(next((item for item in self._sorted_general_options() if item['id'] == chosen_id), {'id': chosen_id, 'bundle': '', 'name': chosen_id}))}\n\n"
                if auto_applied and chosen_id
                else ""
            )
            + f"{self._t('Not working or failed:')}\n"
            + ("\n".join(failed) if failed else self._t("No failed configurations."))
        )
        dialog.body_layout.addWidget(summary)
        row = QHBoxLayout()
        row.addStretch(1)
        ok_btn = QPushButton(self._t("OK"))
        ok_btn.setProperty("class", "primary")
        self._attach_button_animations(ok_btn)
        ok_btn.clicked.connect(dialog.accept)
        row.addWidget(ok_btn)
        dialog.body_layout.addLayout(row)
        dialog.prepare_and_center()
        dialog.exec()

    def _ws_effectively_active(self, raw: dict) -> bool:
        if "youtube_ws_active" in raw:
            return bool(raw.get("youtube_ws_active"))
        return youtube_ws_effective(
            str(raw.get("youtube_ws_mode", "") or ""),
            posix=platform_compat.IS_POSIX,
        )

    def _format_ws_target_entry(self, entry: object, suffix_key: str) -> str:
        raw_name = entry.get("name") if isinstance(entry, dict) else entry
        status = str(entry.get("status", "") or "") if isinstance(entry, dict) else ""
        name = str(raw_name or "")
        suffix = self._t("(informational)") if suffix_key == "informational" else self._t("(skipped)")
        return f"{name} {suffix}" + (f" — {status}" if status else "")

    def _general_test_result_notes(self, checked: list) -> list[str]:
        """Пояснения к результатам: режим Youtube WS, информационные и пропущенные таргеты.

        Статусы (passed/failed) уже посчитаны бэкендом — здесь только подписи.
        """
        informational = self._collect_ws_result_entries(checked, "informational_targets")
        skipped = self._collect_ws_result_entries(checked, "skipped_targets")
        notes: list[str] = []
        if informational:
            notes.append(f"{self._t('Informational:')} " + "; ".join(informational))
        if skipped:
            notes.append(f"{self._t('Skipped:')} " + "; ".join(skipped))
        if any(self._ws_effectively_active(raw) for raw in checked if isinstance(raw, dict)):
            notes.append(
                self._t(
                    "Youtube WS is on, so the YouTubeVideoRedirect status can be misleading — "
                    "real video playback is the actual check."
                )
            )
        return notes

    def _collect_ws_result_entries(self, checked: list, key: str) -> list[str]:
        found: list[str] = []
        for raw in checked:
            if not isinstance(raw, dict):
                continue
            entries = raw.get(key)
            if not isinstance(entries, list):
                continue
            suffix_key = "informational" if key == "informational_targets" else "skipped"
            for entry in entries:
                text = self._format_ws_target_entry(entry, suffix_key)
                if text and text not in found:
                    found.append(text)
        return found

    def _show_info(self, title: str, text: str) -> None:
        dialog = AppDialog(self, self.context, title)
        label = QLabel(text)
        label.setWordWrap(True)
        dialog.body_layout.addWidget(label)
        row = QHBoxLayout()
        row.addStretch(1)
        ok_btn = QPushButton(self._t("OK"))
        ok_btn.setProperty("class", "primary")
        self._attach_button_animations(ok_btn)
        ok_btn.clicked.connect(dialog.accept)
        row.addWidget(ok_btn)
        dialog.body_layout.addLayout(row)
        dialog.prepare_and_center()
        dialog.exec()

    def _show_warning(self, title: str, text: str) -> None:
        self._show_info(title, text)

    def _show_error(self, title: str, text: str) -> None:
        self._show_info(title, self._friendly_ui_error_text(text))

    def _friendly_ui_error_text(self, text: str) -> str:
        message = str(text or "").strip()
        lowered = message.lower()
        if "expecting value" in lowered and "line 1 column 1" in lowered:
            return self._t(
                "Получен пустой или повреждённый JSON-ответ. Локальные данные защищены, повторите действие. Если ошибка повторится, откройте логи - там будет указан источник операции.",
                "An empty or corrupted JSON response was received. Local data is protected; try again. If it repeats, open logs - the operation source will be listed there.",
            )
        return message

    def _ask_text_value(
        self,
        title: str,
        text: str,
        placeholder: str = "",
        initial: str = "",
        ok_text: str | None = None,
    ) -> str:
        dialog = AppDialog(self, self.context, title)
        label = QLabel(text)
        label.setWordWrap(True)
        dialog.body_layout.addWidget(label)
        field = QLineEdit()
        field.setText(initial)
        field.setPlaceholderText(placeholder)
        dialog.body_layout.addWidget(field)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel_btn = QPushButton(self._t("Cancel"))
        ok_btn = QPushButton(ok_text or self._t("OK"))
        ok_btn.setProperty("class", "primary")
        self._attach_button_animations(cancel_btn)
        self._attach_button_animations(ok_btn)
        cancel_btn.clicked.connect(dialog.reject)
        ok_btn.clicked.connect(dialog.accept)
        row.addWidget(cancel_btn)
        row.addWidget(ok_btn)
        dialog.body_layout.addLayout(row)
        dialog.prepare_and_center()
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return ""
        return field.text().strip()

    def _ask_yes_no(self, title: str, text: str) -> bool:
        dialog = AppDialog(self, self.context, title)
        label = QLabel(text)
        label.setWordWrap(True)
        dialog.body_layout.addWidget(label)
        row = QHBoxLayout()
        row.addStretch(1)
        no_btn = QPushButton(self._t("No"))
        yes_btn = QPushButton(self._t("Yes"))
        yes_btn.setProperty("class", "primary")
        self._attach_button_animations(no_btn)
        self._attach_button_animations(yes_btn)
        no_btn.clicked.connect(dialog.reject)
        yes_btn.clicked.connect(dialog.accept)
        row.addWidget(no_btn)
        row.addWidget(yes_btn)
        dialog.body_layout.addLayout(row)
        dialog.prepare_and_center()
        return dialog.exec() == QDialog.DialogCode.Accepted

    def refresh_components(self, payload: object | None = None) -> None:
        components: list[ComponentDefinition] = []
        states: dict[str, ComponentState] = {}
        general_options_from_payload: list[dict[str, str]] | None = None
        explicit_payload = False
        if isinstance(payload, dict):
            explicit_payload = "components" in payload or "states" in payload
            raw_general_options = payload.get("general_options")
            if isinstance(raw_general_options, list):
                general_options_from_payload = [
                    item for item in raw_general_options if isinstance(item, dict) and item.get("id")
                ]
                if general_options_from_payload:
                    self._general_options_cache = general_options_from_payload
            raw_dns = payload.get("dns_presets")
            if isinstance(raw_dns, list):
                self._dns_presets_cache = [item for item in raw_dns if isinstance(item, dict) and item.get("id")]
            raw_components = payload.get("components", [])
            raw_states = payload.get("states", {})
            if isinstance(raw_components, list):
                for item in raw_components:
                    if isinstance(item, ComponentDefinition):
                        components.append(item)
                    elif isinstance(item, dict):
                        try:
                            components.append(ComponentDefinition(**item))
                        except Exception:
                            continue
            if isinstance(raw_states, dict):
                for key, item in raw_states.items():
                    if isinstance(item, ComponentState):
                        states[str(key)] = item
                    elif isinstance(item, dict):
                        try:
                            states[str(key)] = ComponentState(**item)
                        except Exception:
                            continue
            elif isinstance(raw_states, list):
                for item in raw_states:
                    if isinstance(item, ComponentState):
                        states[item.component_id] = item
                    elif isinstance(item, dict) and item.get("component_id"):
                        try:
                            parsed = ComponentState(**item)
                            states[parsed.component_id] = parsed
                        except Exception:
                            continue
        if not components and not explicit_payload:
            components = list(self._component_defs().values())
        if not states and not explicit_payload:
            states = self._component_states()
        if any(getattr(component, "id", "") == "dns-manager" for component in components) and not self._dns_presets_cache:
            try:
                native = core_bridge.dns_presets_json(
                    core_bridge.serialize_paths(self.context.paths)
                )
                raw = list(json.loads(native)) if native else []
                self._dns_presets_cache = [item for item in raw if isinstance(item, dict) and item.get("id")]
            except Exception:
                pass
        order = {"zapret": 0, "dns-manager": 1, "tg-ws-proxy": 2}
        components = sorted(components, key=lambda item: order.get(item.id, 99))
        components_list = getattr(self, "components_list", None)
        if components_list is not None:
            components_list.clear()
        self._components_card_by_id = {}
        layouts = self._component_layouts()
        if not layouts:
            return
        if not self._startup_snapshot_ready and not components:
            for target_layout in layouts:
                while target_layout.count():
                    layout_item = target_layout.takeAt(0)
                    widget = layout_item.widget()
                    if widget is not None:
                        widget.deleteLater()
                loading, loading_layout = self._card()
                loading_title = QLabel(self._t("Components are loading"))
                loading_title.setProperty("class", "title")
                loading_text = QLabel(
                    self._t(
                        "Подождите немного: сначала приложение получает реальный snapshot состояния компонентов.",
                        "Please wait a moment while the app gets the real component snapshot.",
                    )
                )
                loading_text.setProperty("class", "muted")
                loading_text.setWordWrap(True)
                loading_layout.addWidget(loading_title)
                loading_layout.addWidget(loading_text)
                target_layout.addWidget(loading)
            return
        for component in components:
            state = states.get(component.id)
            status_text = state.status if state else "stopped"
            subtitle = f"{self._t('Version')}: {component.version} | {self._t('Enabled')}: {self._t('yes') if component.enabled else self._t('no')} | {self._t('Autostart')}: {self._t('yes') if component.autostart else self._t('no')} | {self._t('Status')}: {status_text}"
            source = f"{self._t('Source')}: {component.source}"
            display_name = {"zapret": "Zapret", "dns-manager": "DNS Manager", "tg-ws-proxy": "TG Proxy"}.get(component.id, component.name)
            item = QListWidgetItem(f"{display_name}\n{subtitle}\n{source}")
            item.setData(Qt.ItemDataRole.UserRole, component.id)
            item.setSizeHint(QSize(200, 70))
            if components_list is not None:
                components_list.addItem(item)
        if not layouts:
            return

        component_ctrl = self._components_settings_ctrl()
        if isinstance(component_ctrl, dict):
            component_ctrl.clear()
        for target_layout in layouts:
            while target_layout.count():
                layout_item = target_layout.takeAt(0)
                widget = layout_item.widget()
                if widget is not None:
                    widget.deleteLater()

        if not components:
            for target_layout in layouts:
                empty, empty_layout = self._card()
                empty_title = QLabel(self._t("Components are currently unavailable"))
                empty_title.setProperty("class", "title")
                empty_text = QLabel(
                    self._t(
                        "Данные ещё подгружаются. Попробуйте открыть вкладку ещё раз через секунду.",
                        "Data is still loading. Try opening this tab again in a second.",
                    )
                )
                empty_text.setProperty("class", "muted")
                empty_text.setWordWrap(True)
                empty_layout.addWidget(empty_title)
                empty_layout.addWidget(empty_text)
                target_layout.addWidget(empty)
            return

        descriptions = {
            "zapret": self._t(
                "Классический способ обхода блокировок через DPI.",
                "A classic DPI-based bypass method for blocked services.",
            ),
            "dns-manager": self._t(
                "Настройка DNS-серверов и выбор DNS-провайдера для стабильного доступа к сайтам.",
                "Configure DNS servers and pick a provider for stable access to websites.",
            ),
            "tg-ws-proxy": self._t(
                "Локальный Telegram Proxy. Позволяет подключаться к Telegram в обход блокировок, маскируясь под обычный https-трафик.",
                "Local Telegram Proxy. Lets Telegram connect through restrictions by blending in with regular HTTPS traffic.",
            ),
        }
        component_cards: list[QFrame] = []
        settings_ctrl: dict = self._components_settings_ctrl()
        if not isinstance(settings_ctrl, dict):
            settings_ctrl = {}
        self._components_settings_ctrl_dict = settings_ctrl

        for index, component in enumerate(components):
            state = states.get(component.id)
            status_text, _status_icon = self._component_badge_state(component, state, any_running=False)
            display_name = {"zapret": "Zapret", "dns-manager": "DNS Manager", "tg-ws-proxy": "TG Proxy"}.get(component.id, component.name)
            card, card_layout = self._card()
            card.setMinimumWidth(360)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self._components_card_by_id[component.id] = card
            self._add_component_card_heading(card_layout, component.id, display_name)

            description_text = descriptions.get(component.id, component.description)
            desc = QLabel(description_text)
            desc.setProperty("class", "muted")
            desc.setWordWrap(True)
            card_layout.addWidget(desc)

            source_author = {"zapret": "Flowseal", "tg-ws-proxy": "Flowseal", "dns-manager": "peshk0v"}.get(
                component.id,
                component.source.rstrip("/").split("/")[-1] if "/" in component.source else component.source,
            )
            details = QLabel(
                f"{self._t('Author')}: {source_author}\n"
                f"{self._t('Status')}: {status_text}\n"
                f"{self._t('Version')}: {component.version}"
            )
            details.setProperty("class", "muted")
            details.setWordWrap(True)
            card_layout.addWidget(details)

            if component.id == "zapret":
                if not self._sorted_general_options() and general_options_from_payload:
                    self._general_options_cache = general_options_from_payload
                config_label = QLabel(self._t("Zapret Configuration"))
                config_label.setProperty("class", "muted")
                config_label.setContentsMargins(0, 6, 0, 0)
                card_layout.addWidget(config_label)
                config_combo = ClickSelectComboBox()
                config_status = QLabel("")
                config_status.setProperty("class", "muted")
                config_status.hide()
                options = self._sorted_general_options()
                selected = self.context.settings.get().selected_zapret_general
                for option in options:
                    config_combo.addItem(self._format_general_option_label(option), option["id"])
                if config_combo.count() == 0:
                    config_combo.addItem(self._t("Configurations are loading"), "")
                    config_combo.setEnabled(False)
                    try:
                        self._submit_backend_task("load_components_payload")
                    except Exception:
                        pass
                if config_combo.count() > 0:
                    picked_index = 0
                    for i in range(config_combo.count()):
                        if config_combo.itemData(i) == selected:
                            picked_index = i
                            break
                    config_combo.setCurrentIndex(picked_index)
                config_row = QHBoxLayout()
                config_row.setContentsMargins(0, 0, 0, 0)
                config_row.setSpacing(8)
                config_combo.currentIndexChanged.connect(
                    lambda _=0, combo=config_combo, status_label=config_status: self._on_general_selected_from_components(
                        str(combo.currentData() or ""),
                        combo,
                        status_label,
                    )
                )
                favorite_btn = QToolButton()
                favorite_btn.setProperty("class", "action")
                current_general = str(config_combo.currentData() or "")
                self._sync_general_favorite_button(current_general, favorite_btn)
                favorite_btn.clicked.connect(
                    lambda _=False, combo=config_combo, btn=favorite_btn: self._toggle_general_favorite_from_button(
                        str(combo.currentData() or ""),
                        btn,
                    )
                )
                config_combo.currentIndexChanged.connect(
                    lambda _=0, combo=config_combo, btn=favorite_btn: self._sync_general_favorite_button(
                        str(combo.currentData() or ""),
                        btn,
                    )
                )
                config_row.addWidget(config_combo, 1)
                config_row.addWidget(favorite_btn, 0)
                card_layout.addLayout(config_row)
                card_layout.addWidget(config_status)
                self._build_zapret_card_settings(card_layout, settings_ctrl)

            if component.id == "tg-ws-proxy":
                telegram_link = QLabel()
                telegram_link.setProperty("class", "muted")
                link_color = "#2563eb" if is_light_theme(self.context.settings.get().theme) else "#60a5fa"
                telegram_link.setText(
                    f'<a style="color:{link_color};" href="tg-download://telegram-desktop">{self._t("Download Telegram Desktop")}</a>'
                )
                telegram_link.setTextFormat(Qt.TextFormat.RichText)
                telegram_link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
                telegram_link.setOpenExternalLinks(False)
                telegram_link.linkActivated.connect(self._open_external_url)
                telegram_link.setContentsMargins(0, 6, 0, 0)
                card_layout.addWidget(telegram_link)
                connect_btn = QPushButton(self._t("Connect to Telegram"))
                connect_btn.clicked.connect(self._prompt_tg_proxy_connect)
                self._attach_button_animations(connect_btn)
                card_layout.addWidget(connect_btn)
                self._build_tg_card_settings(card_layout, settings_ctrl)

            if component.id == "dns-manager":
                settings_dns = self.context.settings.get()
                dns_presets = self._dns_presets_cache
                config_label = QLabel(self._t("DNS Server"))
                config_label.setProperty("class", "muted")
                config_label.setContentsMargins(0, 6, 0, 0)
                card_layout.addWidget(config_label)
                if dns_presets:
                    dns_combo = ClickSelectComboBox()
                    config_status = QLabel("")
                    config_status.setProperty("class", "muted")
                    config_status.hide()
                    selected = str(
                        self._current_settings_value(
                            settings_ctrl, "dns_preset", getattr(settings_dns, "selected_dns_preset", "") or ""
                        )
                        or ""
                    )
                    first_id = ""
                    for preset in dns_presets:
                        name = str(preset.get("name", preset.get("id", "")))
                        pid = str(preset.get("id", ""))
                        doh = str(preset.get("doh", "") or "")
                        label = f"{name} — {doh}" if doh else name
                        dns_combo.addItem(label, pid)
                        if not first_id:
                            first_id = pid
                    if not selected:
                        selected = first_id
                    picked_index = 0
                    for i in range(dns_combo.count()):
                        if dns_combo.itemData(i) == selected:
                            picked_index = i
                            break
                    dns_combo.setCurrentIndex(picked_index)
                    card_layout.addWidget(dns_combo)
                    card_layout.addWidget(config_status)
                    custom_dns_cb = QCheckBox(self._t("Свой DNS-сервер", "Custom server"))
                    custom_dns_cb.setChecked(
                        bool(
                            self._current_settings_value(
                                settings_ctrl,
                                "dns_custom",
                                bool(getattr(settings_dns, "dns_custom_server", False)),
                            )
                        )
                    )
                    custom_doh_label = QLabel(self._t("Адрес DNS-over-HTTPS", "DNS-over-HTTPS address"))
                    custom_doh_label.setProperty("class", "muted")
                    custom_doh_label.setContentsMargins(0, 6, 0, 0)
                    custom_doh_input = QLineEdit()
                    custom_doh_input.setPlaceholderText("https://…/dns-query")
                    custom_doh_input.setText(
                        str(
                            self._current_settings_value(
                                settings_ctrl,
                                "dns_custom_doh",
                                getattr(settings_dns, "dns_custom_doh", "") or "",
                            )
                            or ""
                        )
                    )
                    def _sync_dns_custom_ui() -> None:
                        custom_on = custom_dns_cb.isChecked()
                        dns_combo.setEnabled(not custom_on)
                        custom_doh_label.setVisible(custom_on)
                        custom_doh_input.setVisible(custom_on)

                    custom_dns_cb.stateChanged.connect(lambda _=0: _sync_dns_custom_ui())
                    _sync_dns_custom_ui()
                    card_layout.addWidget(custom_dns_cb)
                    card_layout.addWidget(custom_doh_label)
                    card_layout.addWidget(custom_doh_input)
                    settings_ctrl["dns_preset"] = dns_combo
                    settings_ctrl["dns_custom"] = custom_dns_cb
                    settings_ctrl["dns_custom_doh"] = custom_doh_input
                    self._wire_component_settings_widgets(dns_combo, custom_dns_cb, custom_doh_input)

            if state is not None and getattr(state, "last_error", ""):
                error_label = QLabel(str(getattr(state, "last_error", "")))
                error_label.setProperty("class", "muted")
                error_label.setWordWrap(True)
                card_layout.addWidget(error_label)

            toggle_btn = QPushButton(
                self._t("Disable component")
                if component.enabled
                else self._t("Enable component")
            )
            toggle_btn.setProperty("class", "danger" if component.enabled else "primary")
            toggle_btn.clicked.connect(lambda _=False, cid=component.id, btn=toggle_btn: self._toggle_component_card(cid, btn))
            self._attach_button_animations(toggle_btn)
            card_layout.addWidget(toggle_btn)
            component_cards.append(card)
            self._add_component_card(card, component.id)
        self._sync_component_card_layout(component_cards)
        if self._components_scroll_target_component_id:
            QTimer.singleShot(0, self._ensure_components_scroll_target_visible)
            QTimer.singleShot(120, self._ensure_components_scroll_target_visible)

    # ── Profile methods ──────────────────────────────────────────────────────

    def _save_active_profile_snapshot(self) -> None:
        active_id = self._active_profile_id()
        self.context.profiles.save_profile_snapshot(active_id, self.context.settings)

    def _get_profiles(self) -> list[ConfigProfile]:
        return self.context.profiles.list_profiles()

    def _active_profile_id(self) -> str:
        return self.context.settings.get().active_profile_id or "default"

    def _carousel_arrow_icon(self, direction: str, size: int) -> QIcon:
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            '<path d="M10.48,19a1,1,0,0,1-.7-.29L5.19,14.12a3,3,0,0,1,0-4.24L9.78,5.29a1,1,0,0,1,1.41,0,1,1,0,0,1,0,1.42L6.6,11.29a1,1,0,0,0,0,1.42l4.59,4.58a1,1,0,0,1,0,1.42A1,1,0,0,1,10.48,19Z" fill="#90a1c2"/>'
            '<path d="M17.48,19a1,1,0,0,1-.7-.29l-6-6a1,1,0,0,1,0-1.42l6-6a1,1,0,0,1,1.41,0,1,1,0,0,1,0,1.42L12.9,12l5.29,5.29a1,1,0,0,1,0,1.42A1,1,0,0,1,17.48,19Z" fill="#90a1c2"/>'
            '</svg>'
        ) if direction == "left" else (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            '<path d="M13.1,19a1,1,0,0,1-.7-1.71L17,12.71a1,1,0,0,0,0-1.42L12.4,6.71a1,1,0,0,1,0-1.42,1,1,0,0,1,1.41,0L18.4,9.88a3,3,0,0,1,0,4.24l-4.59,4.59A1,1,0,0,1,13.1,19Z" fill="#90a1c2"/>'
            '<path d="M6.1,19a1,1,0,0,1-.7-1.71L10.69,12,5.4,6.71a1,1,0,0,1,0-1.42,1,1,0,0,1,1.41,0l6,6a1,1,0,0,1,0,1.42l-6,6A1,1,0,0,1,6.1,19Z" fill="#90a1c2"/>'
            '</svg>'
        )
        renderer = QSvgRenderer(QByteArray(svg.encode()))
        image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
        return QIcon(QPixmap.fromImage(image))

    def _switch_profile(self, profile_id: str) -> None:
        if self._profile_restart_pending:
            return
        if profile_id == self._active_profile_id():
            return
        if self.context.profiles.get_profile(profile_id) is None:
            return
        cb = self._save_active_profile_snapshot
        self.context.settings.remove_on_save_callback(cb)
        try:
            self.context.profiles.switch_profile(profile_id, self.context.settings)
        finally:
            self.context.settings.add_on_save_callback(cb)
        self._apply_theme()
        self._update_profile_carousel()
        self._update_profile_card_selection()
        states = self._component_states()
        active_ids = self._master_active_components()
        running_ids = {cid for cid in active_ids if states.get(cid) and states[cid].status == "running"}
        if running_ids and self._startup_snapshot_ready and not self._toggle_in_progress:
            self._profile_restart_pending = True
            self._sync_power_aura_geometry()
            self._loading_action = "disconnect"
            self._partial_restart_count = 0
            self._partial_restart_timer.stop()
            self._toggle_in_progress = True
            self.power_button.setEnabled(False)
            if isinstance(self.power_button, AnimatedPowerButton):
                self.power_button.play_wave(outward=False)
            if self.power_aura is not None:
                self.power_aura.play_wave(outward=False)
            self._loading_frame = 0
            self._loading_timer.start()
            self._advance_loading_caption()
            self._state_generation += 1
            self._submit_backend_task("toggle_master_runtime")
        else:
            self.refresh_dashboard()

    def _update_profile_carousel(self) -> None:
        label = getattr(self, "_profile_carousel_label", None)
        if label is None:
            return
        active = self._active_profile_id()
        p = self.context.profiles.get_profile(active)
        name = p.name if p else "Default"
        label.setText(name)

    def _update_profile_card_selection(self) -> None:
        active = self._active_profile_id()
        grid = getattr(self, "_settings_profiles_grid_layout", None)
        if grid is None:
            return
        for i in range(grid.count()):
            w = grid.itemAt(i).widget()
            if isinstance(w, ProfileCardFrame):
                w.set_selected_state(w.profile.id == active)
                w.set_theme(self.context.settings.get().theme)
                w.set_app_accent(str(self.context.settings.get().accent_color or DEFAULT_ACCENT))

    def _create_profile(self) -> None:
        name = self._ask_text_value(
            self._t("Create profile"),
            self._t("Profile name:"),
            ok_text=self._t("Создать", "Create"),
        )
        if not name:
            return
        current_id = self._active_profile_id()
        source = self.context.profiles.get_profile(current_id)
        if source is None:
            snapshot = self.context.profiles._make_snapshot(self.context.settings)
        else:
            snapshot = source.settings_snapshot or {}
        self.context.profiles.create_profile(name, snapshot)
        self._update_profile_carousel()

    def _rename_profile(self, profile_id: str) -> None:
        profile = self.context.profiles.get_profile(profile_id)
        if profile is None:
            return
        if profile_id == "default":
            return
        name = self._ask_text_value(
            self._t("Rename profile"),
            self._t("New name:"),
            initial=profile.name,
            ok_text=self._t("OK"),
        )
        if not name:
            return
        self.context.profiles.update_profile(profile_id, name=name)
        self._update_profile_carousel()

    def _delete_profile(self, profile_id: str) -> None:
        if profile_id == "default":
            return
        profile = self.context.profiles.get_profile(profile_id)
        if profile is None:
            return
        ok = self._ask_yes_no(
            self._t("Delete profile"),
            self._t('Delete profile "{name}"? This action cannot be undone.').replace("{name}", profile.name),
        )
        if not ok:
            return
        self.context.profiles.delete_profile(profile_id)
        if self._active_profile_id() == profile_id:
            self._switch_profile("default")
        self._update_profile_carousel()

    def _prompt_tg_proxy_connect(self) -> None:
        try:
            self._submit_backend_call(
                "open_telegram_proxy",
                None,
                self._notify_telegram_proxy_status_from_payload,
                lambda error: self.context.logging.log(
                    "warning", "Failed to open Telegram proxy link", error=error
                ),
            )
        except Exception as error:
            self._show_error(
                self._t("TG Proxy"),
                f"{self._t('Failed to open Telegram connection prompt.')}\n{error}",
            )

    def _telegram_release_asset_url(self, release: object, *, want_arm: bool) -> str:
        if not isinstance(release, dict):
            return ""
        assets = release.get("assets") or []
        preferred_markers = ("arm64", "arm") if want_arm else ("x64",)
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "").lower()
            url = str(asset.get("browser_download_url") or "").strip()
            if not url or not name.endswith(".exe"):
                continue
            if "tsetup" not in name:
                continue
            if any(marker in name for marker in preferred_markers):
                return url
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "").lower()
            url = str(asset.get("browser_download_url") or "").strip()
            if url and name.startswith("tsetup.") and name.endswith(".exe"):
                return url
        return ""

    def _telegram_download_url(self) -> str:
        if not platform_compat.IS_WINDOWS:
            return platform_compat.telegram_desktop_download_url()
        machine = platform.machine().lower()
        want_arm = "arm" in machine or "aarch64" in machine
        release_page = "https://github.com/telegramdesktop/tdesktop/releases/latest"
        releases: list[object] = []
        try:
            payload = self.context.updates.github.github_json(
                "https://api.github.com/repos/telegramdesktop/tdesktop/releases?per_page=100",
                timeout=15,
                purpose="telegram-release-metadata",
            )
        except Exception:
            try:
                payload = self.context.updates.github.github_json(
                    "https://api.github.com/repos/telegramdesktop/tdesktop/releases/latest",
                    timeout=10,
                    purpose="telegram-release-metadata",
                )
            except Exception:
                return release_page
        if isinstance(payload, list):
            releases = [entry for entry in payload if isinstance(entry, dict)]
        elif isinstance(payload, dict):
            releases = [payload]
        if not releases:
            return release_page
        for release in releases:
            if bool(release.get("draft")) or bool(release.get("prerelease")):
                continue
            url = self._telegram_release_asset_url(release, want_arm=want_arm)
            if url:
                self.context.updates.logging.log(
                    "info",
                    "Telegram Desktop release selected",
                    tag=str(release.get("tag_name") or ""),
                    url=url,
                )
                return url
        for release in releases:
            if bool(release.get("draft")):
                continue
            url = self._telegram_release_asset_url(release, want_arm=want_arm)
            if url:
                self.context.updates.logging.log(
                    "info",
                    "Telegram Desktop prerelease selected (no stable asset)",
                    tag=str(release.get("tag_name") or ""),
                    url=url,
                )
                return url
        self.context.updates.logging.log(
            "warning",
            "No Telegram Desktop Windows asset found in checked releases; opening the releases page",
        )
        return release_page

    def _open_external_url(self, url: str) -> None:
        if not url:
            return
        if url.startswith("tg-download://"):
            url = self._telegram_download_url()
        try:
            if sys.platform.startswith("win"):
                os.startfile(url)  # type: ignore[attr-defined]
            else:
                webbrowser.open(url)
        except Exception:
            webbrowser.open(url)

    def _sync_component_card_layout(self, cards: list[QFrame] | None = None) -> None:
        layouts = self._component_layouts()
        if not layouts:
            return
        for layout in layouts:
            try:
                layout.activate()
            except Exception:
                pass
        pages = getattr(self, "_component_group_pages", None)
        if isinstance(pages, dict) and pages:
            for page in pages.values():
                try:
                    root = getattr(page, "_cards_root", None)
                    if root is not None:
                        root.updateGeometry()
                    scroll = getattr(page, "_scroll", None)
                    if scroll is not None and scroll.viewport() is not None:
                        scroll.viewport().update()
                except Exception:
                    continue
            return
        if self._components_cards_root is not None:
            self._components_cards_root.updateGeometry()
        if self._components_scroll is not None and self._components_scroll.viewport() is not None:
            self._components_scroll.viewport().update()

    def _sync_mod_card_layout(self) -> None:
        scroll = getattr(self, "mods_scroll", None)
        canvas = getattr(self, "mods_canvas", None)
        layout = getattr(self, "mods_cards_layout", None)
        if scroll is None or canvas is None or layout is None:
            return
        try:
            layout.activate()
        except Exception:
            pass
        canvas.updateGeometry()
        scroll.viewport().update()

    def _install_mod_from_catalog(self, mod_id: str) -> None:
        if str(mod_id) in self._pending_mod_add_ids:
            return
        self._pending_mod_add_ids.add(str(mod_id))
        self._mark_dirty("mods")
        try:
            self._submit_backend_task("install_mod", {"mod_id": mod_id}, action_id=f"mod:{mod_id}")
        except Exception as e:
            self._pending_mod_add_ids.discard(str(mod_id))
            self._mark_dirty("mods")
            self.context.logging.log("error", "Mod install submit failed", mod_id=mod_id, error=str(e))
            self._show_error(self._t("Can't install modification"), str(e))

    def _toggle_mod_by_id(self, mod_id: str) -> None:
        try:
            installed = dict(self._mods_installed_cache)
            target = installed.get(mod_id)
            if target is not None:
                was_enabled = bool(self._obj_field(target, "enabled", False))
                if isinstance(target, dict):
                    target["enabled"] = not was_enabled
                else:
                    target.enabled = not was_enabled
                self._mods_installed_cache = installed
                self._sync_mod_services_from_mods()
                self.refresh_services()
        except Exception:
            pass
        self._submit_backend_task("toggle_mod", {"mod_id": mod_id}, action_id=f"mod:{mod_id}")

    def _mod_circle_action_style(self, role: str, *, active: bool) -> str:
        theme = self.context.settings.get().theme
        if role == "power" and active:
            border = "#2f8f5d"
            fg = "#a8efc1" if not is_light_theme(theme) else "#1f6b45"
            fill = "rgba(44, 163, 93, 0.14)"
            hover = "rgba(44, 163, 93, 0.22)"
        elif role == "delete":
            border = "#fb5e5e"
            fg = "#ffd9dd" if not is_light_theme(theme) else "#bc4357"
            fill = "rgba(239, 68, 68, 0.08)"
            hover = "rgba(239, 68, 68, 0.16)"
        else:
            if is_light_theme(theme):
                border = "#bfd2f0"
                fg = "#37507e"
                fill = "rgba(191, 210, 240, 0.18)"
                hover = "rgba(148, 170, 205, 0.28)"
            else:
                border = "#35517f"
                fg = "#dbe5fb"
                fill = "rgba(53, 81, 127, 0.16)"
                hover = "rgba(83, 108, 148, 0.26)"
        return (
            "QToolButton {"
            f"border: 1px solid {border};"
            f"color: {fg};"
            f"background: {fill};"
            "border-radius: 18px;"
            "padding: 0px;"
            "}"
            "QToolButton:disabled { opacity: 0.45; }"
        )

    def _choose_save_file_dialog(self, title: str, start_path: str, file_filter: str) -> str:
        _bring_widget_to_front(self)
        start = Path(start_path)
        self.context.logging.log("info", "Mod export save dialog opened", start_path=str(start_path))
        selected_path = ""
        native_failed = False
        try:
            dialog = QFileDialog(self, title, str(start.parent))
            dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
            dialog.setFileMode(QFileDialog.FileMode.AnyFile)
            dialog.setNameFilter(file_filter)
            dialog.setDefaultSuffix("zip")
            dialog.selectFile(start.name)
            dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
            result = dialog.exec()
            if result == QDialog.DialogCode.Accepted:
                files = dialog.selectedFiles()
                selected_path = files[0] if files else ""
            else:
                self.context.logging.log("info", "Mod export native dialog cancelled")
                return ""
        except Exception as error:
            native_failed = True
            self.context.logging.log("warning", "Native save dialog failed", error=str(error))
        if selected_path:
            return selected_path
        if not native_failed:
            return ""
        dialog = QFileDialog(self, title, str(start.parent))
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setFileMode(QFileDialog.FileMode.AnyFile)
        dialog.setNameFilter(file_filter)
        dialog.setDefaultSuffix("zip")
        dialog.selectFile(start.name)
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.raise_()
        dialog.activateWindow()
        self.context.logging.log("info", "Mod export fallback dialog opened")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.context.logging.log("info", "Mod export fallback dialog cancelled")
            return ""
        files = dialog.selectedFiles()
        return files[0] if files else ""

    def _export_mod_by_id(self, mod_id: str) -> None:
        self.context.logging.log("info", "Mod export requested", mod_id=mod_id)
        mod_entry = self._mods_installed_cache.get(mod_id)
        version = str(getattr(mod_entry, "version", "") or "") or __version__
        suggested_name = f"{mod_id}-{version}.zip"
        desktop_dir = Path.home() / "Desktop"
        default_dir = desktop_dir if desktop_dir.exists() else self.context.paths.install_root
        target_path = self._choose_save_file_dialog(
            self._t("Save modification ZIP"),
            str(default_dir / suggested_name),
            self._t("ZIP archive (*.zip)"),
        )
        if not target_path:
            self.context.logging.log("info", "Mod export cancelled", mod_id=mod_id)
            return
        if not str(target_path).lower().endswith(".zip"):
            target_path = f"{target_path}.zip"
        self.context.logging.log(
            "info", "Mod export target selected", mod_id=mod_id, target_path=str(target_path)
        )

        def exported(payload: dict) -> None:
            archive_path = str(payload.get("archive_path", "") or "")
            self.context.logging.log(
                "info", "Mod export finished", mod_id=mod_id, archive_path=archive_path
            )
            self._show_info(
                self._t("Mods"),
                self._t(
                    f"Модификация сохранена:\n{archive_path}",
                    f"Modification exported:\n{archive_path}",
                ),
            )

        self._submit_backend_call(
            "export_mod",
            {"mod_id": mod_id, "target_path": str(target_path)},
            exported,
            lambda error: self._show_error(self._t("Mods"), error),
        )

    def _request_mod_export(self, mod_id: str) -> None:
        self.context.logging.log("info", "Mod export click dispatched", mod_id=mod_id)
        self._export_mod_by_id(mod_id)

    def _remove_mod_with_confirmation(self, mod_id: str) -> None:
        if not self._ask_yes_no(
            self._t("Delete modification"),
            self._t(
                "Точно удалить эту модификацию? Это действие нельзя отменить.",
                "Delete this modification? This action cannot be undone.",
            ),
        ):
            return
        try:
            self._submit_backend_task("remove_mod", {"mod_id": mod_id}, action_id=f"mod-remove:{mod_id}")
        except Exception as error:
            self._show_error(self._t("Mods"), str(error))

    def _show_mod_welcome_once(self) -> None:
        if self._onboarding_active or self._general_test_running:
            return
        welcome = self.context.settings.get().pending_mod_welcome
        if not isinstance(welcome, dict) or not welcome.get("text"):
            return
        mod_name = str(welcome.get("mod_name", "") or "")
        text = str(welcome.get("text", "") or "")
        signature = (mod_name, text)
        seen = dict(self.context.settings.get().seen_mod_welcomes or {})
        if seen.get(mod_name) == text:
            return
        if self._mod_welcome_shown or signature in self._mod_welcome_shown_signatures:
            return
        self._mod_welcome_shown = True
        self._mod_welcome_shown_signatures.add(signature)
        self.context.settings.update(seen_mod_welcomes={**seen, mod_name: text})
        QTimer.singleShot(0, lambda w=welcome: self._show_mod_welcome(w))

    def _show_mod_welcome(self, welcome: dict[str, str]) -> None:
        mod_name = str(welcome.get("mod_name", ""))
        text = str(welcome.get("text", ""))
        dialog = AppDialog(self, self.context, self._t("Привет от мода", "Welcome from") + (" " + mod_name if mod_name else ""))
        text_edit = QTextEdit()
        text_edit.setReadOnly(True)
        text_edit.setMarkdown(text)
        text_edit.setMinimumHeight(200)
        text_edit.setMaximumHeight(400)
        dialog.body_layout.addWidget(text_edit, 1)
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        continue_btn = QPushButton(self._t("Продолжить", "Continue"))
        continue_btn.setProperty("class", "primary")
        continue_btn.setMinimumHeight(38)
        continue_btn.setMinimumWidth(160)
        self._attach_button_animations(continue_btn)

        def _dismiss() -> None:
            self._mod_welcome_shown = False
            self.context.settings.update(pending_mod_welcome={})
            dialog.accept()

        continue_btn.clicked.connect(_dismiss)
        btn_row.addWidget(continue_btn)
        dialog.body_layout.addLayout(btn_row)
        dialog.prepare_and_center()
        dialog.show()

    def refresh_mods(self, payload: object | None = None) -> None:
        self._show_mod_welcome_once()

        def _field(obj: object, name: str, default: object = "") -> object:
            if isinstance(obj, dict):
                return obj.get(name, default)
            return getattr(obj, name, default)

        index: list[object] = []
        installed: dict[str, object] = {}
        if isinstance(payload, dict):
            raw_index = payload.get("index", [])
            raw_installed = payload.get("installed", {})
            if isinstance(raw_index, list):
                index = list(raw_index)
            if isinstance(raw_installed, dict):
                installed = {str(key): value for key, value in raw_installed.items()}
            elif isinstance(raw_installed, list):
                for item in raw_installed:
                    item_id = str(_field(item, "id", "") or "")
                    if item_id:
                        installed[item_id] = item
        if not index:
            index = list(self._mods_index_cache)
        if not installed:
            installed = dict(self._mods_installed_cache)
        combined: list[dict[str, str | bool | int]] = []
        index_map = {str(_field(item, "id", "") or ""): item for item in index if str(_field(item, "id", "") or "")}
        installed_items = list(installed.values())
        seen: set[str] = set()
        for order, installed_item in enumerate(installed_items):
            mod_id = str(_field(installed_item, "id", "") or "")
            if not mod_id:
                continue
            seen.add(mod_id)
            indexed = index_map.get(mod_id)
            enabled = bool(_field(installed_item, "enabled", False))
            state = "enabled" if enabled else "installed"
            mod_path = str(_field(installed_item, "path", "") or "")
            meta = {}
            if mod_path:
                meta_path = os.path.join(mod_path, "mod.json")
                if os.path.isfile(meta_path):
                    try:
                        with open(meta_path, "r", encoding="utf-8") as f:
                            meta = json.loads(f.read())
                    except Exception:
                        pass
            mod_name = str(meta.get("name", _field(indexed or installed_item, "name", mod_id) or mod_id))
            mod_author = str(meta.get("author", _field(indexed or installed_item, "author", self._t("unknown")) or self._t("unknown")))
            mod_version = str(meta.get("version", _field(installed_item, "version", _field(indexed or installed_item, "version", ""))))
            mod_desc = str(meta.get("description", _field(indexed or installed_item, "description", "") or self._t("Local mod without description.")))
            combined.append(
                {
                    "id": mod_id,
                    "name": mod_name,
                    "description": mod_desc,
                    "subtitle": f"{self._t('Author')}: {mod_author} | {self._t('Version')}: {mod_version}",
                    "state": state,
                    "enabled": enabled,
                    "changelog": str(_field(indexed or installed_item, "changelog", "") or ""),
                    "emoji": self._resolve_mod_emoji(mod_id, str(_field(installed_item, "emoji", "") or "")),
                    "installed": True,
                    "order": order,
                    "path": mod_path,
                }
            )

        for item in index:
            item_id = str(_field(item, "id", "") or "")
            if not item_id or item_id in seen:
                continue
            combined.append(
                {
                    "id": item_id,
                    "name": str(_field(item, "name", item_id)),
                    "description": str(_field(item, "description", "") or self._t("No description.")),
                    "subtitle": f"{self._t('Author')}: {str(_field(item, 'author', self._t('unknown')) or self._t('unknown'))} | {self._t('Version')}: {str(_field(item, 'version', ''))}",
                    "state": "not installed",
                    "enabled": False,
                    "changelog": str(_field(item, "changelog", "") or ""),
                    "emoji": self._resolve_mod_emoji(item_id, ""),
                    "installed": False,
                    "order": 9999,
                }
            )

        if not hasattr(self, "mods_cards_layout"):
            return
        scroll_bar = self.mods_scroll.verticalScrollBar() if getattr(self, "mods_scroll", None) is not None else None
        previous_scroll_value = int(scroll_bar.value()) if scroll_bar is not None else 0

        def restore_scroll_position() -> None:
            if scroll_bar is None:
                return
            scroll_bar.setValue(min(previous_scroll_value, scroll_bar.maximum()))

        enabled_count = sum(1 for mod in combined if bool(mod["enabled"]))
        accent = str(self.context.settings.get().accent_color or DEFAULT_ACCENT)
        if hasattr(self, "mods_summary_chip"):
            self.mods_summary_chip.setText(
                self._t(
                    f"Всего пакетов: {len(combined)}",
                    f"Total packs: {len(combined)}",
                )
            )
        if hasattr(self, "mods_enabled_chip"):
            self.mods_enabled_chip.setText(
                self._t(
                    f"Активно сейчас: {enabled_count}",
                    f"Active now: {enabled_count}",
                )
            )

        while self.mods_cards_layout.count():
            child = self.mods_cards_layout.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.deleteLater()

        if not combined:
            if self._mods_catalog_loading:
                load_card, load_layout = self._card()
                load_card.setProperty("class", "modCard")
                load_layout.setContentsMargins(14, 14, 14, 14)
                load_row = QHBoxLayout()
                load_row.setContentsMargins(0, 0, 0, 0)
                load_row.setSpacing(12)
                spinner = SpinnerBadge()
                spinner.set_theme(self._light_theme)
                spinner.set_accent_color(accent)
                spinner.start()
                load_row.addWidget(spinner)
                load_col = QVBoxLayout()
                load_col.setContentsMargins(0, 0, 0, 0)
                load_col.setSpacing(5)
                load_title = QLabel(self._t("Загружаем каталог модификаций...", "Loading the mod catalog..."))
                load_title.setProperty("class", "title")
                load_text = QLabel(
                    self._t(
                        "Каталог модификаций подгружается из источника, пожалуйста, подождите.",
                        "The mod catalog is being fetched, please wait.",
                    )
                )
                load_text.setProperty("class", "muted")
                load_text.setWordWrap(True)
                load_col.addWidget(load_title)
                load_col.addWidget(load_text)
                load_row.addLayout(load_col, 1)
                load_layout.addLayout(load_row)
                self.mods_cards_layout.addWidget(load_card)
                self.mods_cards_layout.addStretch(1)
                QTimer.singleShot(0, restore_scroll_position)
                return
            empty, empty_layout = self._card()
            empty.setProperty("class", "modCard")
            empty_layout.setContentsMargins(14, 14, 14, 14)
            title = QLabel(self._t("Nothing here yet"))
            title.setProperty("class", "title")
            text = QLabel(
                self._t(
                    "Добавьте архив, конфиг или папку с файлами, чтобы здесь появились модификации.",
                    "Add an archive, config, or folder with files and your modifications will appear here.",
                )
            )
            text.setProperty("class", "muted")
            text.setWordWrap(True)
            empty_layout.addWidget(title)
            empty_layout.addWidget(text)
            self.mods_cards_layout.addWidget(empty)
            self.mods_cards_layout.addStretch(1)
            QTimer.singleShot(0, restore_scroll_position)
            return

        for mod in combined:
            mod_id = str(mod["id"])
            enabled = bool(mod["enabled"])
            state = str(mod["state"])

            card = ModCardFrame(mod_id, bool(mod.get("installed")))
            card.setProperty("class", "modCard")
            if bool(mod.get("installed")):
                card.clicked.connect(self._open_mod_editor)
            card_layout = QHBoxLayout(card)
            card_layout.setContentsMargins(16, 16, 16, 16)
            card_layout.setSpacing(16)

            left_col = QVBoxLayout()
            left_col.setContentsMargins(0, 0, 0, 0)
            left_col.setSpacing(10)
            left_col.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

            icon_wrap = QFrame()
            icon_wrap.setProperty("class", "")
            icon_wrap.setFixedSize(60, 60)

            mod_path = str(mod.get("path", "") or "")
            fav_path = os.path.join(mod_path, "favicon.png") if mod_path else ""
            has_favicon = bool(mod_path and os.path.isfile(fav_path))

            palette_bg, palette_border, palette_fg = self._accent_badge_palette()
            icon_wrap.setStyleSheet(
                f"QFrame {{ background: {palette_bg}; border: 1px solid {palette_border}; border-radius: 16px; }}"
            )

            icon_row = QVBoxLayout(icon_wrap)
            icon_row.setContentsMargins(2, 2, 2, 2)
            icon_row.setSpacing(0)

            if has_favicon:
                src = QPixmap(fav_path)
                img = QImage(56, 56, QImage.Format.Format_ARGB32_Premultiplied)
                img.fill(QColor(0, 0, 0, 0))
                p = QPainter(img)
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                path = QPainterPath()
                path.addRoundedRect(0, 0, 56, 56, 14, 14)
                p.setClipPath(path)
                p.drawPixmap(0, 0, src.scaled(56, 56, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                p.end()
                icon_label = QLabel()
                icon_label.setFixedSize(56, 56)
                icon_label.setPixmap(QPixmap.fromImage(img))
                icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                icon_label.setStyleSheet("border: none; background: transparent;")
                icon_row.addWidget(icon_label, 1, Qt.AlignmentFlag.AlignCenter)
            else:
                emoji_btn = EmojiBadgeButton(str(mod["emoji"]))
                emoji_btn.setToolTip(self._t("Choose emoji"))
                emoji_btn.setFixedSize(48, 48)
                emoji_btn.setStyleSheet("border: none; background: transparent;")
                emoji_btn.setEmojiColor(palette_fg)
                badge_dx, badge_dy = self._mod_badge_offset(str(mod["emoji"]))
                emoji_btn.setEmojiOffset(badge_dx, badge_dy)
                emoji_btn.clicked.connect(lambda _=False, mid=mod_id, btn=emoji_btn: self._open_mod_emoji_menu(mid, btn))
                emoji_btn.setEnabled(bool(mod.get("installed")))
                icon_row.addWidget(emoji_btn, 1, Qt.AlignmentFlag.AlignCenter)
            left_col.addWidget(icon_wrap, 0, Qt.AlignmentFlag.AlignHCenter)

            body = QVBoxLayout()
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(10)

            head = QHBoxLayout()
            head.setContentsMargins(0, 0, 0, 0)
            head.setSpacing(10)

            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(5)
            title = QLabel(str(mod["name"]))
            title.setProperty("class", "title")
            text_col.addWidget(title)

            state_map = {
                "enabled": self._t("Enabled"),
                "installed": self._t("Disabled"),
                "not installed": self._t("Not added yet"),
            }
            badge = QLabel(state_map.get(state, state))
            badge.setProperty("class", "modState")
            badge.setProperty("state", state)
            badge.setObjectName("ModStateBadge")
            text_col.addWidget(badge, 0, Qt.AlignmentFlag.AlignLeft)
            head.addLayout(text_col, 1)

            actions = QHBoxLayout()
            actions.setContentsMargins(0, 0, 0, 0)
            actions.setSpacing(8)

            if bool(mod.get("installed")):
                move_controls = QVBoxLayout()
                move_controls.setContentsMargins(0, 6, 0, 0)
                move_controls.setSpacing(2)
                move_up = QToolButton()
                move_up.setProperty("class", "action")
                move_up.setArrowType(Qt.ArrowType.UpArrow)
                move_up.setToolTip(self._t("Move up"))
                move_up.clicked.connect(lambda _=False, mid=mod_id: self._move_mod(mid, -1))
                move_down = QToolButton()
                move_down.setProperty("class", "action")
                move_down.setArrowType(Qt.ArrowType.DownArrow)
                move_down.setToolTip(self._t("Move down"))
                move_down.clicked.connect(lambda _=False, mid=mod_id: self._move_mod(mid, 1))
                installed_total = sum(1 for item in combined if bool(item.get("installed")))
                if installed_total > 1:
                    if int(mod.get("order", 9999)) > 0:
                        move_controls.addWidget(move_up, 0, Qt.AlignmentFlag.AlignHCenter)
                    if int(mod.get("order", 9999)) < installed_total - 1:
                        move_controls.addWidget(move_down, 0, Qt.AlignmentFlag.AlignHCenter)
                if move_controls.count() > 0:
                    left_col.addLayout(move_controls)
                else:
                    left_col.addSpacing(30)

                card_layout.addLayout(left_col, 0)

                toggle_btn = QToolButton()
                toggle_btn.setToolTip(self._t("Disable modification") if enabled else self._t("Enable modification"))
                toggle_btn.setIcon(self._icon("power.svg"))
                toggle_btn.setIconSize(QSize(16, 16))
                toggle_btn.setFixedSize(36, 36)
                toggle_btn.setProperty("hoverRadius", 18)
                toggle_btn.setStyleSheet(self._mod_circle_action_style("power", active=enabled))
                toggle_btn.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
                toggle_btn.clicked.connect(lambda _=False, mid=mod_id: self._toggle_mod_by_id(mid))
                self._attach_button_animations(toggle_btn)
                actions.addWidget(toggle_btn)

                share_btn = QToolButton()
                share_btn.setToolTip(self._t("Export modification"))
                share_btn.setIcon(self._icon("share.svg"))
                share_btn.setIconSize(QSize(16, 16))
                share_btn.setFixedSize(36, 36)
                share_btn.setProperty("hoverRadius", 18)
                share_btn.setStyleSheet(self._mod_circle_action_style("share", active=enabled))
                share_btn.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
                share_btn.clicked.connect(lambda _=False, mid=mod_id: self._request_mod_export(mid))
                self._attach_button_animations(share_btn)
                actions.addWidget(share_btn)

                remove_btn = QToolButton()
                remove_btn.setToolTip(self._t("Delete modification"))
                remove_btn.setIcon(self._icon("trash.svg"))
                remove_btn.setIconSize(QSize(16, 16))
                remove_btn.setFixedSize(36, 36)
                remove_btn.setProperty("hoverRadius", 18)
                remove_btn.setStyleSheet(self._mod_circle_action_style("delete", active=False))
                remove_btn.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
                remove_btn.clicked.connect(lambda _=False, mid=mod_id: self._remove_mod_with_confirmation(mid))
                self._attach_button_animations(remove_btn)
                actions.addWidget(remove_btn)
            else:
                left_col.addSpacing(30)
                card_layout.addLayout(left_col, 0)
                add_btn = LoadingActionButton()
                add_btn.setProperty("class", "primary")
                add_btn.setText(self._t("Установить", "Install"))
                add_btn.setMinimumHeight(34)
                add_btn.setMinimumWidth(120)
                add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                add_btn.set_theme(self._light_theme)
                add_btn.set_accent_color(accent)
                add_btn.set_text_for_loading(self._t("Установить", "Install"))
                add_btn.setEnabled(str(mod_id) not in self._pending_mod_add_ids)
                add_btn.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
                if str(mod_id) in self._pending_mod_add_ids:
                    add_btn.set_loading(True)
                add_btn.clicked.connect(lambda _=False, mid=mod_id: self._install_mod_from_catalog(mid))
                self._attach_button_animations(add_btn)
                actions.addWidget(add_btn)
            head.addLayout(actions)
            body.addLayout(head)

            desc = ExpandableDescriptionLabel(str(mod["description"]))
            body.addWidget(desc)

            meta_row = QHBoxLayout()
            meta_row.setContentsMargins(0, 0, 0, 0)
            meta_row.setSpacing(8)
            for meta_text in str(mod["subtitle"]).split(" | "):
                meta = QLabel(meta_text)
                meta.setProperty("class", "modMeta")
                meta.setObjectName("ModMetaChip")
                meta_row.addWidget(meta)
            meta_row.addStretch(1)
            body.addLayout(meta_row)
            card_layout.addLayout(body, 1)
            self.mods_cards_layout.addWidget(card)

        self.mods_cards_layout.addStretch(1)
        QTimer.singleShot(0, restore_scroll_position)

    def refresh_files(self, payload: object | None = None) -> None:
        mode_index = self._file_mode_stack.currentIndex() if self._file_mode_stack is not None else 0
        if isinstance(payload, dict):
            payload_mode = int(payload.get("mode_index", -1) or -1)
            if payload_mode not in {-1, mode_index}:
                return
            payload_collection = str(payload.get("collection_id", "") or "")
            payload_filter = str(payload.get("file_filter", "all") or "all")
            if mode_index == 2 and payload_filter != self._current_file_list_filter:
                return
            if mode_index == 1 and payload_collection != self._current_file_collection:
                return
            if mode_index == 1 and payload_collection == self._current_file_collection and payload.get("collection_values") is not None:
                incoming_values = list(payload.get("collection_values", []))
                self._apply_file_collection_meta()
                if incoming_values != self._current_file_values_cache or self._file_tag_flow is None or self._file_tag_flow.count() != len(incoming_values):
                    self._refresh_file_collection_view_with_values(incoming_values, finish_loading=True)
                else:
                    self._set_files_mode_loading(False)
            elif mode_index == 1:
                self._apply_file_collection_meta()
                self._set_files_mode_loading(False)
            records = payload.get("records", []) if payload.get("records") is not None else []
        else:
            if mode_index == 1:
                self._refresh_file_collection_view()
            records = []
        if mode_index == 0:
            QTimer.singleShot(0, self._prepare_files_page_geometry)
            return
        if mode_index != 2:
            if self._file_search_shell is not None:
                self._file_search_shell.raise_()
            return
        self._set_files_mode_loading(False)
        selected = self._selected_file_path()
        preferred = self._preferred_file_path
        self.files_list.clear()
        for record in records:
            if isinstance(record, dict):
                relative_path = str(record.get("relative_path", "") or record.get("path", ""))
                size = int(record.get("size", 0) or 0)
                path = str(record.get("path", "") or "")
            else:
                relative_path = str(getattr(record, "relative_path", ""))
                size = int(getattr(record, "size", 0) or 0)
                path = str(getattr(record, "path", "") or "")
            row_item = QListWidgetItem(f"{relative_path}\n{self._t('Size')}: {size} {self._t('bytes')}")
            row_item.setData(Qt.ItemDataRole.UserRole, path)
            row_item.setSizeHint(QSize(200, 54))
            self.files_list.addItem(row_item)
        if not records:
            self.file_path_label.setText(
                self._t("No General files found")
                if self._current_file_list_filter == "generals"
                else ("Hosts" if self._current_file_list_filter == "hosts" else self._t("No files found"))
            )
            self.file_editor.clear()
            self._set_file_editor_loading(False)
            return
        if preferred:
            for i in range(self.files_list.count()):
                it = self.files_list.item(i)
                if it.data(Qt.ItemDataRole.UserRole) == preferred:
                    self.files_list.setCurrentItem(it)
                    self._preferred_file_path = ""
                    break
            else:
                self._preferred_file_path = ""
                if self.files_list.count() > 0:
                    self.files_list.setCurrentRow(0)
        elif selected:
            for i in range(self.files_list.count()):
                it = self.files_list.item(i)
                if it.data(Qt.ItemDataRole.UserRole) == selected:
                    self.files_list.setCurrentItem(it)
                    break
            else:
                if self.files_list.count() > 0:
                    self.files_list.setCurrentRow(0)
        elif self.files_list.count() > 0:
            self.files_list.setCurrentRow(0)
        if self._file_search_shell is not None:
            self._file_search_shell.raise_()

    def _advance_files_loading_frame(self) -> None:
        self._files_loading_frame = (self._files_loading_frame + 1) % 4
        dots = "." * self._files_loading_frame
        if self._files_tags_loading_label is not None:
            self._files_tags_loading_label.setText(f"{self._t('Loading')}{dots}")
        if self._files_list_loading_label is not None:
            self._files_list_loading_label.setText(f"{self._t('Loading files')}{dots}")
        if self._files_editor_loading_label is not None:
            self._files_editor_loading_label.setText(f"{self._t('Loading file')}{dots}")

    def _set_files_mode_loading(self, loading: bool, *, mode_index_override: int | None = None) -> None:
        mode_index = mode_index_override if mode_index_override is not None else (
            self._file_mode_stack.currentIndex() if self._file_mode_stack is not None else 0
        )
        self._files_loading_mode_index = mode_index
        if self._files_tags_stack is not None:
            self._files_tags_stack.setCurrentIndex(0 if (loading and mode_index == 1) else 1)
        if self._files_list_stack is not None:
            self._files_list_stack.setCurrentIndex(0 if (loading and mode_index == 2) else 1)
        if self._files_editor_stack is not None and mode_index == 2:
            self._files_editor_stack.setCurrentIndex(0 if loading else 1)
        active = (
            (self._files_tags_stack is not None and self._files_tags_stack.currentIndex() == 0)
            or (self._files_list_stack is not None and self._files_list_stack.currentIndex() == 0)
            or (self._files_editor_stack is not None and self._files_editor_stack.currentIndex() == 0)
        )
        if active and not self._files_loading_timer.isActive():
            self._files_loading_timer.start()
            self._advance_files_loading_frame()
        elif not active and self._files_loading_timer.isActive():
            self._files_loading_timer.stop()

    def _set_file_editor_loading(self, loading: bool) -> None:
        if self._files_editor_stack is not None:
            self._files_editor_stack.setCurrentIndex(0 if loading else 1)
        active = (
            (self._files_tags_stack is not None and self._files_tags_stack.currentIndex() == 0)
            or (self._files_list_stack is not None and self._files_list_stack.currentIndex() == 0)
            or (self._files_editor_stack is not None and self._files_editor_stack.currentIndex() == 0)
        )
        if active and not self._files_loading_timer.isActive():
            self._files_loading_timer.start()
            self._advance_files_loading_frame()
        elif not active and self._files_loading_timer.isActive():
            self._files_loading_timer.stop()

    def _standard_test_targets(self) -> list[dict[str, str]]:
        candidates = [
            self.context.paths.runtime_dir / platform_compat.RUNTIME_PACK / "utils" / "targets.txt",
            self.context.paths.merged_runtime_dir / "zapret" / "utils" / "targets.txt",
        ]
        text = None
        for candidate in candidates:
            try:
                if candidate.is_file():
                    text = candidate.read_text(encoding="utf-8", errors="ignore")
                    break
            except OSError:
                continue
        selected = list(self.context.settings.get().selected_service_ids or [])
        native = core_bridge.diagnostics_standard_targets_json(
            text, json.dumps(selected)
        )
        if not native:
            return []
        value = json.loads(native)
        return [dict(item) for item in value if isinstance(item, dict)]

    def _local_hosts_path(self) -> Path:
        return (
            self.context.paths.runtime_dir
            / platform_compat.RUNTIME_PACK
            / ".service"
            / "hosts"
        )

    def _request_file_content(self, full_path: str) -> None:
        self._file_content_refresh_token += 1
        token = self._file_content_refresh_token
        self._pending_file_content_path = full_path
        self._set_file_editor_loading(True)

        def loaded(payload: dict) -> None:
            if token != self._file_content_refresh_token:
                return
            if str(payload.get("path", "") or "") != full_path:
                return
            self.file_editor.setPlainText(str(payload.get("content", "") or ""))
            self._refresh_file_search_matches()

        def failed(_error: str) -> None:
            if token != self._file_content_refresh_token:
                return
            self.file_editor.setPlainText("")
            self._refresh_file_search_matches()

        self._submit_backend_call("read_file_text", {"path": full_path}, loaded, failed)

    def _export_logs_json(self) -> None:
        default_name = f"zapret-zen-logs-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        path, _selected = QFileDialog.getSaveFileName(
            self,
            self._t("Экспорт логов", "Export logs"),
            str(Path.home() / default_name),
            "JSON (*.json)",
        )
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != ".json":
            target = target.with_suffix(".json")
        try:
            categories: dict[str, dict[str, object]] = {}
            for source_id, label in (
                ("app", "App"),
                ("zapret", "Zapret"),
                ("tg-ws-proxy", "TG WS Proxy"),
            ):
                lines = self.context.logging.read_source_lines(source_id, limit=1_000_000)
                categories[source_id] = {
                    "label": label,
                    "count": len(lines),
                    "lines": lines,
                }
            payload = {
                "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "app_version": __version__,
                "categories": categories,
            }
            target.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except Exception as error:
            self._show_error(self._t("Экспорт логов", "Export logs"), str(error))
            return
        self.context.logging.log("info", "logs_exported", path=str(target))
        self._show_info(
            self._t("Экспорт логов", "Export logs"),
            self._t(f"Логи экспортированы: {target}", f"Logs exported to: {target}"),
        )

    def _rebuild_logs_source_combo(self) -> None:
        if self._logs_source_combo is None:
            return
        options = [
            ("app", self._t("App")),
            ("zapret", "Zapret"),
            ("tg-ws-proxy", "TG WS Proxy"),
            ("all", self._t("All logs")),
        ]
        current = self._current_log_source
        self._logs_source_combo.blockSignals(True)
        self._logs_source_combo.clear()
        for source_id, title in options:
            self._logs_source_combo.addItem(title, source_id)
        index = max(0, self._logs_source_combo.findData(current))
        self._logs_source_combo.setCurrentIndex(index)
        self._logs_source_combo.blockSignals(False)

    def _on_logs_source_changed(self, *_args: object) -> None:
        if self._logs_source_combo is None:
            return
        self._current_log_source = str(self._logs_source_combo.currentData() or "app")
        self._logs_force_scroll_top = True
        self.refresh_logs()

    def _set_logs_live_enabled(self, enabled: bool) -> None:
        if enabled:
            if not self._logs_live_timer.isActive():
                self._logs_live_timer.start()
        elif self._logs_live_timer.isActive():
            self._logs_live_timer.stop()

    def _refresh_logs_live(self) -> None:
        if not self._logs_live_timer.isActive():
            return
        if self._logs_view_update_locked():
            return
        self._request_page_refresh("logs")

    def refresh_logs(self, payload: object | None = None) -> None:
        if self.logs_text is None:
            return
        if payload is None:
            self._logs_force_scroll_top = True
            if self._logs_stack is not None:
                self._logs_stack.setCurrentIndex(0)
            self._request_page_refresh("logs")
            return
        if isinstance(payload, dict):
            if str(payload.get("source", "") or "") != self._current_log_source:
                return
            lines = list(payload.get("lines", []))
        elif isinstance(payload, list):
            lines = payload
        else:
            lines = []
        if self._logs_view_update_locked():
            self._pending_logs_payload = {
                "source": self._current_log_source,
                "lines": list(lines),
            }
            if self._logs_stack is not None:
                self._logs_stack.setCurrentIndex(1)
            return
        self._pending_logs_payload = None
        scrollbar = self.logs_text.verticalScrollBar()
        old_maximum = scrollbar.maximum()
        old_value = scrollbar.value()
        distance_from_top = max(0, old_value - scrollbar.minimum())
        at_top = bool(self._logs_force_scroll_top) or distance_from_top <= 4
        self._logs_force_scroll_top = False
        if self._logs_stack is not None:
            self._logs_stack.setCurrentIndex(1)
        self.logs_text.setPlainText("\n".join(lines) if lines else self._t("No logs yet."))

        def _restore_scroll_position() -> None:
            if at_top:
                scrollbar.setValue(scrollbar.minimum())
            else:
                target = old_value
                scrollbar.setValue(min(target, scrollbar.maximum()))

        QTimer.singleShot(0, _restore_scroll_position)
        if at_top:
            QTimer.singleShot(40, _restore_scroll_position)

    def _logs_view_update_locked(self) -> bool:
        if not hasattr(self, "logs_text") or self.logs_text is None:
            return False
        try:
            return self.logs_text.textCursor().hasSelection()
        except Exception:
            return False

    def _on_logs_selection_changed(self) -> None:
        if self._logs_view_update_locked():
            return
        pending = self._pending_logs_payload
        if isinstance(pending, dict):
            self.refresh_logs(pending)



