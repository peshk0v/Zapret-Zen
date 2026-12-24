"""Separate resizable Advanced Settings window with its own sidebar."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)


class AdvancedSettingsWindow(QDialog):
    """Extension window of the main application (not a separate product)."""

    def __init__(
        self,
        parent: QWidget,
        title: str,
        pages: list[tuple[str, str, QWidget]],
        *,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(False)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumSize(760, 500)
        self.resize(980, 660)
        self._on_close = on_close
        self._keys: list[str] = []
        self._labels: dict[str, str] = {}
        self._pages: dict[str, QWidget] = {}
        self._current_key = ""

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.sidebar = QListWidget(self)
        self.sidebar.setObjectName("AdvancedSettingsSidebar")
        self.sidebar.setFixedWidth(240)
        self.sidebar.setStyleSheet(
            "QListWidget { border: none; padding: 8px; background: transparent; }"
            "QListWidget::item { padding: 10px 12px; border-radius: 8px; }"
            "QListWidget::item:selected { background: rgba(115, 128, 255, 0.18); }"
        )
        root.addWidget(self.sidebar)

        self.stack = QStackedWidget(self)
        self.stack.setObjectName("AdvancedSettingsStack")
        root.addWidget(self.stack, 1)

        for key, label, widget in pages:
            self._keys.append(key)
            self._labels[key] = label
            self._pages[key] = widget
            self.sidebar.addItem(QListWidgetItem(label))
            self.stack.addWidget(widget)

        self.sidebar.currentRowChanged.connect(self._on_row_changed)
        if self._keys:
            self.sidebar.setCurrentRow(0)

    def _on_row_changed(self, row: int) -> None:
        if row < 0 or row >= len(self._keys):
            return
        self._current_key = self._keys[row]
        self.stack.setCurrentIndex(row)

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
