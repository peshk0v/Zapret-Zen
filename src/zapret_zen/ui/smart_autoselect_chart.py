"""Visual chart for smart strategy selection progress."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from zapret_zen.ui.theme import DEFAULT_ACCENT, is_light_theme, resolve_design_tokens, resolve_theme


class SmartAutoselectChart(QWidget):
    """Compact bar chart of covered domains / latency per scanned strategy."""

    def __init__(self, parent: QWidget | None = None, *, translator: Callable[..., str] | None = None) -> None:
        super().__init__(parent)
        self._translator = translator
        self._scans: list[dict[str, Any]] = []
        self._theme = "light"
        self._accent_color = DEFAULT_ACCENT
        self._current = ""
        self.setMinimumHeight(150)
        self.setMaximumHeight(170)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_theme(self, theme: str) -> None:
        self._theme = resolve_theme(str(theme or "system"))
        self.update()

    def set_accent_color(self, color: str | QColor) -> None:
        value = QColor(color) if not isinstance(color, QColor) else QColor(color)
        if not value.isValid():
            value = QColor(DEFAULT_ACCENT)
        self._accent_color = value.name(QColor.NameFormat.HexRgb)
        self.update()

    def clear(self) -> None:
        self._scans = []
        self._current = ""
        self.update()

    @property
    def scans(self) -> list[dict[str, Any]]:
        return list(self._scans)

    @property
    def scans_count(self) -> int:
        return len(self._scans)

    @property
    def best_name(self) -> str:
        best = self._best_scan()
        return str(best.get("name", "")) if best else ""

    def add_scan(self, row: Any) -> None:
        if not isinstance(row, dict):
            return
        name = (
            row.get("name")
            or row.get("strategy_name")
            or row.get("id")
            or row.get("strategy_id")
            or "?"
        )
        covered = row.get("covered_count")
        if covered is None:
            covered = len(row.get("covered") or [])
        try:
            covered = max(0, int(covered or 0))
        except (TypeError, ValueError):
            covered = 0
        latency = row.get("average_latency_ms")
        try:
            latency_value = float(latency) if latency is not None else None
        except (TypeError, ValueError):
            latency_value = None
        self._scans.append(
            {
                "name": str(name),
                "covered": covered,
                "latency": latency_value,
                "status": str(row.get("status") or ""),
                "error": str(row.get("error") or ""),
            }
        )
        self.update()

    def _best_scan(self) -> dict[str, Any] | None:
        if not self._scans:
            return None
        return max(self._scans, key=lambda item: (item["covered"], -(item["latency"] or 1e12)))

    def _t(self, ru: str, en: str) -> str:
        translator = self._translator
        if callable(translator):
            try:
                return str(translator(ru, en))
            except Exception:
                pass
        return en

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return QSize(480, 160)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light_theme(self._theme)
        tokens = resolve_design_tokens(self._theme, self._accent_color)
        width = float(self.width())
        height = float(self.height())
        background = QColor(tokens.surface)
        border = QColor(tokens.border)
        text_color = QColor(tokens.text)
        muted = QColor(tokens.text_muted)
        accent = QColor(tokens.accent)
        ok_color = QColor(tokens.accent_text)
        failed = QColor(tokens.text_disabled)

        painter.setPen(QPen(border, 1.0))
        painter.setBrush(background)
        painter.drawRoundedRect(QRectF(0.5, 0.5, width - 1.0, height - 1.0), 10.0, 10.0)

        margin_x = 14.0
        margin_top = 10.0
        margin_bottom = 22.0
        caption_font = QFont(self.font())
        caption_font.setPointSize(9)
        painter.setFont(caption_font)
        painter.setPen(text_color)
        caption = self._t("Покрытие доменов по стратегиям", "Domain coverage by strategy")
        painter.drawText(
            QRectF(margin_x, margin_top, width - margin_x * 2, 16.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            caption,
        )

        if not self._scans:
            painter.setPen(muted)
            painter.drawText(
                QRectF(margin_x, margin_top + 18.0, width - margin_x * 2, height - margin_top - 26.0),
                Qt.AlignmentFlag.AlignCenter,
                self._t("Ожидание сканирования…", "Waiting for scan…"),
            )
            painter.end()
            return

        best = self._best_scan() or {}
        max_covered = max(1, int(best.get("covered", 1)))
        best_name = str(best.get("name", ""))
        if best_name:
            painter.setPen(muted)
            painter.drawText(
                QRectF(margin_x, margin_top, width - margin_x * 2, 16.0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                f"{best_name} · {max_covered}",
            )

        chart_top = margin_top + 22.0
        chart_bottom = height - margin_bottom
        chart_height = max(8.0, chart_bottom - chart_top)
        chart_width = max(8.0, width - margin_x * 2)

        # subtle horizontal grid (25/50/75/100%)
        grid_pen = QPen(QColor(148, 163, 184, 40 if light else 55), 1.0)
        painter.setPen(grid_pen)
        for fraction in (0.25, 0.5, 0.75, 1.0):
            y = chart_bottom - chart_height * fraction
            painter.drawLine(int(margin_x), int(y), int(width - margin_x), int(y))

        count = len(self._scans)
        slot = chart_width / max(1, count)
        bar_width = max(2.0, min(26.0, slot * 0.62))
        for index, scan in enumerate(self._scans):
            covered = int(scan.get("covered", 0))
            ratio = max(0.0, min(1.0, covered / max_covered))
            bar_height = max(1.0, chart_height * ratio)
            x = margin_x + slot * index + (slot - bar_width) / 2.0
            y = chart_bottom - bar_height
            status = str(scan.get("status", "") or "").lower()
            if scan is best or covered == max_covered:
                color = QColor(accent)
            elif status in {"error", "failed", "unavailable"} or scan.get("error"):
                color = QColor(failed)
            else:
                color = QColor(ok_color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(x, y, bar_width, bar_height), 2.0, 2.0)
            if scan is best:
                painter.setPen(QPen(accent, 1.0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(QRectF(x - 1, y - 1, bar_width + 2, bar_height + 2), 3.0, 3.0)

        painter.setPen(muted)
        axis_font = QFont(self.font())
        axis_font.setPointSize(8)
        painter.setFont(axis_font)
        painter.drawText(
            QRectF(margin_x, chart_bottom + 2.0, chart_width, margin_bottom - 4.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._t("Стратегии", "Strategies"),
        )
        painter.drawText(
            QRectF(margin_x, chart_bottom + 2.0, chart_width, margin_bottom - 4.0),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            self._t(f"Просканировано: {count}", f"Scanned: {count}"),
        )
        painter.end()
