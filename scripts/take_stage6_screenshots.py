"""Capture screenshots for the new app icon, tray icon and window controls.

Run with the repository virtualenv, e.g.:
    QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/take_stage6_screenshots.py
Optional env vars: STAGE6_LANG=en|ru, STAGE6_PREFIX=stage6, STAGE6_ACCENT=#bfc3c9
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

OUTPUT = ROOT / "screenshots"
OUTPUT.mkdir(parents=True, exist_ok=True)
WINDOW_SIZE = (1280, 840)
THEMES = ("light", "dark")
ACCENT = os.environ.get("STAGE6_ACCENT", "#bfc3c9").strip() or "#bfc3c9"
LANGUAGE = os.environ.get("STAGE6_LANG", "en").strip().lower() or "en"
PREFIX = os.environ.get("STAGE6_PREFIX", "stage6").strip() or "stage6"


def _shot(name: str) -> Path:
    return OUTPUT / f"{PREFIX}-{name}.png"


def _grab(widget, path: Path) -> None:
    from PySide6.QtWidgets import QApplication

    widget.repaint()
    QApplication.processEvents()
    pixmap = widget.grab()
    pixmap.save(str(path), "PNG")
    print(f"Saved {path} ({pixmap.width()}x{pixmap.height()})")


def _wait(ms: int) -> None:
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    QApplication.processEvents()


def _tray_strip_shot(window) -> None:
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter

    cells = (
        ("#141f32", QColor("#f3f7ff")),
        ("#141f32", QColor(ACCENT)),
        ("#f3f6fd", QColor("#2d3c57")),
    )
    cell = 80
    image = QImage(cell * len(cells), cell, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    for index, (background, color) in enumerate(cells):
        x = index * cell
        painter.fillRect(x, 0, cell, cell, QColor(background))
        icon = window._runtime_tray_icon(color)
        pixmap = icon.pixmap(48, 48)
        painter.drawPixmap(
            QRectF(x + (cell - 48) / 2.0, (cell - 48) / 2.0, 48, 48),
            pixmap,
            QRectF(0, 0, pixmap.width(), pixmap.height()),
        )
    painter.end()
    path = _shot("tray-icons")
    image.save(str(path), "PNG")
    print(f"Saved {path} ({image.width()}x{image.height()})")


def main() -> int:
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QApplication, QLabel

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Zapret-Zen")
    app.setOrganizationName("ZapretZen")

    from zapret_zen.bootstrap import bootstrap_application, build_startup_snapshot
    from zapret_zen.services import translation as tr
    from zapret_zen.ui.main_window import AppDialog, MainWindow

    context = bootstrap_application()
    tr.set_language(LANGUAGE)
    original_theme = context.settings.get().theme
    original_accent = context.settings.get().accent_color
    original_language = context.settings.get().language
    context.settings.update(language=LANGUAGE)
    snapshot = build_startup_snapshot(context)
    if context.backend is not None:
        context.backend = None

    window = MainWindow(
        context,
        launch_hidden=False,
        startup_show_onboarding=False,
        startup_snapshot=snapshot if isinstance(snapshot, dict) else None,
        skip_autosettings=True,
    )
    window._submit_backend_task = lambda *args, **kwargs: None
    window._submit_backend_call = lambda *args, **kwargs: None
    window._prime_cached_dialogs = lambda: None
    window.resize(*WINDOW_SIZE)
    context.settings.update(theme=THEMES[0], accent_color=ACCENT, language=LANGUAGE)
    window.show()
    _wait(600)
    window.resize(*WINDOW_SIZE)
    window._open_advanced_settings_window()
    advanced = window._advanced_settings_window
    if advanced is not None:
        advanced.resize(1080, 720)

    app_source = ROOT / "ui_assets" / "icons" / "app.png"
    if app_source.is_file():
        QPixmap(str(app_source)).save(str(_shot("app-icon.png")), "PNG")

    try:
        _tray_strip_shot(window)
        for theme in THEMES:
            context.settings.update(theme=theme, accent_color=ACCENT, language=LANGUAGE)
            window._apply_theme()
            _wait(350)
            if advanced is not None:
                advanced.apply_appearance(
                    theme=theme,
                    accent_color=ACCENT,
                    stylesheet=str(getattr(window, "_theme_base_css", "") or ""),
                )

            window._switch_page(0)
            _wait(450)
            window.setWindowOpacity(1.0)
            _grab(window, _shot(f"main-{theme}"))

            close_btn = getattr(window, "_close_btn", None)
            min_btn = getattr(window, "_min_btn", None)
            if close_btn is not None and min_btn is not None:
                close_btn._animate("hover", 1.0, 1)
                min_btn._animate("hover", 1.0, 1)
                _wait(260)
                _grab(window, _shot(f"titlebar-hover-{theme}"))
                close_btn._animate("hover", 0.0, 1)
                min_btn._animate("hover", 0.0, 1)
                _wait(160)

            if advanced is not None:
                advanced.show()
                advanced.raise_()
                advanced.setWindowOpacity(1.0)
                advanced.show_page("system")
                _wait(320)
                _grab(advanced, _shot(f"advanced-{theme}"))
                advanced.hide()

            dialog = AppDialog(window, context, "Zapret-Zen")
            label = QLabel("Dialog with the new circular window controls")
            label.setProperty("class", "muted")
            dialog.body_layout.addWidget(label)
            dialog.resize(480, 200)
            dialog.show()
            _wait(260)
            dialog.setWindowOpacity(1.0)
            _grab(dialog, _shot(f"dialog-{theme}"))
            if getattr(dialog, "close_button", None) is not None:
                dialog.close_button._animate("hover", 1.0, 1)
                _wait(220)
                _grab(dialog, _shot(f"dialog-hover-{theme}"))
            dialog.hide()
            dialog.deleteLater()
            _wait(80)
    finally:
        if advanced is not None:
            advanced.hide()
        context.settings.update(
            theme=original_theme,
            accent_color=original_accent,
            language=original_language,
        )
        window.hide()
        QCoreApplication.processEvents()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
