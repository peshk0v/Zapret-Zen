"""Animated circular minimize/close buttons shared by all application windows."""

from __future__ import annotations

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QEvent,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
)
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QToolButton


class WindowControlButton(QToolButton):
    """Title-bar control built around the circular Solar Bold Duotone icon.

    The icons already contain a round duotone background, so the button draws
    no frame. Hover and press feedback is a soft palette-coloured halo plus a
    subtle animated icon scale.
    """

    BUTTON_SIZE = 34
    ICON_SIZE = 26.0
    _RENDER_SIZE = 96
    _HOVER_SCALE = 1.10
    _PRESS_SCALE = 0.94
    _HOVER_DURATION = 160
    _PRESS_DURATION = 80

    def __init__(
        self,
        role: str = "min",
        parent=None,
        *,
        text: str = "",
    ) -> None:
        super().__init__(parent)
        self._role = "close" if str(role) == "close" else "min"
        self._hover_progress = 0.0
        self._press_progress = 0.0
        self._hover_anim: QPropertyAnimation | None = None
        self._press_anim: QPropertyAnimation | None = None
        self.setText(text)
        self.setProperty("class", "window")
        self.setProperty("role", self._role)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFixedSize(self.BUTTON_SIZE, self.BUTTON_SIZE)
        self.setIconSize(QSize(round(self.ICON_SIZE), round(self.ICON_SIZE)))

    @property
    def role(self) -> str:
        return self._role

    def _animate(self, kind: str, target: float, duration: int) -> None:
        target = max(0.0, min(1.0, float(target)))
        if kind == "hover":
            current = self._hover_progress
            anim_attr = "_hover_anim"
            property_name = b"hoverProgress"
            setter = self._set_hover_progress
        else:
            current = self._press_progress
            anim_attr = "_press_anim"
            property_name = b"pressProgress"
            setter = self._set_press_progress
        animation = getattr(self, anim_attr)
        if animation is not None:
            animation.stop()
        if abs(current - target) < 0.001:
            setter(target)
            return
        if animation is None:
            animation = QPropertyAnimation(self, property_name, self)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            setattr(self, anim_attr, animation)
        animation.setDuration(int(duration))
        animation.setStartValue(float(current))
        animation.setEndValue(target)
        animation.start()

    def enterEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        self._animate("hover", 1.0, self._HOVER_DURATION)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        self._animate("press", 0.0, self._PRESS_DURATION)
        self._animate("hover", 0.0, self._HOVER_DURATION)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            self._animate("press", 1.0, self._PRESS_DURATION)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            self._animate("press", 0.0, self._PRESS_DURATION)
        super().mouseReleaseEvent(event)

    def _halo_color(self) -> QColor:
        palette = self.palette()
        if self._role == "close":
            color = QColor(palette.color(QPalette.ColorRole.Highlight))
            if not color.isValid():
                color = QColor("#bfc3c9")
            alpha = int(round(58 * self._hover_progress + 96 * self._press_progress))
        else:
            color = QColor(palette.color(QPalette.ColorRole.WindowText))
            if not color.isValid():
                color = QColor("#dde2ea")
            alpha = int(round(30 * self._hover_progress + 52 * self._press_progress))
        color.setAlpha(max(0, min(255, alpha)))
        return color

    def paintEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        width = float(self.width())
        height = float(self.height())
        if max(self._hover_progress, self._press_progress) > 0.001:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._halo_color())
            painter.drawEllipse(QRectF(1.0, 1.0, width - 2.0, height - 2.0))

        icon = self.icon()
        if not icon.isNull():
            pixmap = icon.pixmap(QSize(self._RENDER_SIZE, self._RENDER_SIZE))
            if not pixmap.isNull():
                scale = (
                    1.0
                    + (self._HOVER_SCALE - 1.0) * self._hover_progress
                    - (1.0 - self._PRESS_SCALE) * self._press_progress
                )
                side = self.ICON_SIZE * scale
                target = QRectF(
                    (width - side) / 2.0,
                    (height - side) / 2.0,
                    side,
                    side,
                )
                source = QRectF(0.0, 0.0, float(pixmap.width()), float(pixmap.height()))
                painter.drawPixmap(target, pixmap, source)
        painter.end()

    def _get_hover_progress(self) -> float:
        return self._hover_progress

    def _set_hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, float(value)))
        self.update()

    def _get_press_progress(self) -> float:
        return self._press_progress

    def _set_press_progress(self, value: float) -> None:
        self._press_progress = max(0.0, min(1.0, float(value)))
        self.update()

    hoverProgress = Property(float, _get_hover_progress, _set_hover_progress)
    pressProgress = Property(float, _get_press_progress, _set_press_progress)
