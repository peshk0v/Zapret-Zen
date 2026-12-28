"""Capture Stage 5 sidebar, Dock hover and About-screen screenshots.

Run with the repository virtualenv, e.g.:
    QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/take_stage5_screenshots.py
Optional env vars: STAGE5_LANG=en|ru, STAGE5_PREFIX=stage5, STAGE5_ACCENT=#bfc3c9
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
ACCENT = os.environ.get("STAGE5_ACCENT", "#bfc3c9").strip() or "#bfc3c9"
LANGUAGE = os.environ.get("STAGE5_LANG", "en").strip().lower() or "en"
PREFIX = os.environ.get("STAGE5_PREFIX", "stage5").strip() or "stage5"


def _shot(name: str) -> Path:
    return OUTPUT / f"{PREFIX}-{name}.png"


def _seed_components(window) -> None:
    components = [
        {
            "id": "zapret",
            "name": "Zapret",
            "description": "DPI bypass engine",
            "version": "2.0.0",
            "source": "https://github.com/Flowseal/zapret-discord-youtube",
            "command": [],
            "enabled": True,
            "autostart": False,
        },
        {
            "id": "dns-manager",
            "name": "DNS Manager",
            "description": "DNS configuration",
            "version": "1.2.0",
            "source": "https://github.com/peshk0v/Zapret-Zen",
            "command": [],
            "enabled": False,
            "autostart": False,
        },
    ]
    states = [
        {"component_id": "zapret", "status": "stopped", "pid": None, "last_error": ""},
        {"component_id": "dns-manager", "status": "stopped", "pid": None, "last_error": ""},
    ]
    options = [{"id": "base|general.bat", "name": "general.bat", "bundle": "base"}]
    payload = {
        "components": components,
        "states": states,
        "general_options": options,
        "dns_presets": [
            {"id": "cloudflare", "name": "Cloudflare", "doh": "https://cloudflare-dns.com/dns-query"},
        ],
    }
    window._general_options_cache = options
    window._dns_presets_cache = payload["dns_presets"]
    window._startup_snapshot_ready = True
    window._page_payload_cache["components"] = payload
    window.refresh_components(payload)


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


def main() -> int:
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QApplication, QScrollArea

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Zapret-Zen")
    app.setOrganizationName("ZapretZen")

    from zapret_zen.bootstrap import bootstrap_application, build_startup_snapshot
    from zapret_zen.services import translation as tr
    from zapret_zen.ui.main_window import MainWindow, SidebarPanel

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
    if isinstance(snapshot, dict):
        window._seed_startup_snapshot(snapshot)
    _seed_components(window)
    context.settings.update(theme=THEMES[0], accent_color=ACCENT, language=LANGUAGE)
    window.show()
    _wait(600)
    window.resize(*WINDOW_SIZE)
    window._open_advanced_settings_window()
    advanced = window._advanced_settings_window
    if advanced is not None:
        advanced.resize(1080, 720)

    try:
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

            # Main window with vertically centred sidebar (Dashboard page).
            window._switch_page(0)
            _wait(450)
            window.setWindowOpacity(1.0)
            _grab(window, _shot(f"sidebar-{theme}"))

            # macOS Dock-inspired magnification around the hovered icon.
            sidebar = window.findChild(SidebarPanel, "Sidebar")
            if sidebar is not None:
                sidebar.set_dock_hover(2)
                _wait(360)
                _grab(window, _shot(f"sidebar-hover-{theme}"))
                sidebar.clear_dock_hover()
                _wait(300)

            # Services and Mods pages still render correctly with the new icons.
            window._switch_page(1)
            _wait(500)
            _grab(window, _shot(f"services-{theme}"))
            window._switch_page(2)
            _wait(500)
            _grab(window, _shot(f"mods-{theme}"))
            window._switch_page(0)
            _wait(350)

            if advanced is not None:
                advanced.show()
                advanced.raise_()
                advanced.setWindowOpacity(1.0)
                advanced.show_page("about")
                _wait(350)
                about_page = advanced.page("about")
                _grab(advanced, _shot(f"advanced-about-{theme}"))
                scroll = about_page.findChild(QScrollArea, "AdvancedSettingsScroll") if about_page else None
                if scroll is not None:
                    bar = scroll.verticalScrollBar()
                    bar.setValue(int(bar.maximum() * 0.35))
                    _wait(220)
                    _grab(advanced, _shot(f"advanced-about-licenses-{theme}"))
                    bar.setValue(int(bar.maximum() * 0.82))
                    _wait(220)
                    _grab(advanced, _shot(f"advanced-about-credits-{theme}"))
                    bar.setValue(0)
                    _wait(150)
                advanced.show_page("system")
                _wait(300)
                _grab(advanced, _shot(f"advanced-system-{theme}"))
                advanced.hide()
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
