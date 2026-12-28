"""Capture Stage 3 Mods Manager screenshots into ``screenshots/``.

Run with the repository virtualenv, e.g.:
    QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/take_stage3_screenshots.py
"""

from __future__ import annotations

import json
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
ACCENT = os.environ.get("STAGE3_ACCENT", "#3b82f6").strip() or "#3b82f6"


class _StaticRoutingApi:
    available = True

    def supports(self, method: str | None = None) -> bool:
        return True

    def add_event_listener(self, callback) -> None:
        return None

    def set_service_mode(
        self,
        service_id,
        mode,
        *,
        strategy_id="",
        sections=None,
        expected_revision=None,
        on_done=None,
        on_error=None,
    ):
        if on_done is not None:
            on_done({"state": {"config": {}}})
        return "static"


def _seed_mods(window) -> None:
    catalog_path = ROOT / "core-rs" / "data" / "mods_catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    sample_root = ROOT / "sample_data" / "default_mods"
    index: list[dict] = []
    installed: dict[str, dict] = {}
    installed_ids = {
        "fortnite": True,
        "canva_hub-20260818130000": False,
        "minecraft-fix_hub-20260818124553": True,
    }
    for item in catalog.get("mods") or []:
        mod_id = str(item.get("id") or "")
        if not mod_id:
            continue
        index.append(
            {
                "id": mod_id,
                "name": item.get("name") or mod_id,
                "description": item.get("description") or "",
                "author": item.get("author") or "",
                "version": item.get("version") or "1.0.0",
                "category": item.get("category") or "",
                "core": item.get("core") or "zapret2",
                "schema": item.get("schema") or "zapret-zen-mod-v2",
                "min_app_version": item.get("min_app_version") or "",
                "source_url": item.get("source_url") or "",
                "changelog": item.get("changelog") or "",
            }
        )
        if mod_id in installed_ids:
            folder = item.get("folder") or mod_id
            mod_path = sample_root / folder
            if not mod_path.is_dir():
                continue
            installed[mod_id] = {
                "id": mod_id,
                "name": item.get("name") or mod_id,
                "description": item.get("description") or "",
                "author": item.get("author") or "",
                "version": item.get("version") or "1.0.0",
                "path": str(mod_path),
                "enabled": bool(installed_ids[mod_id]),
            }
    # Demonstrate the unavailable state without touching real user mods.
    index.append(
        {
            "id": "legacy-core-sample",
            "name": "Legacy Core Sample",
            "description": "Requires the old zapret core and is not supported",
            "author": "demo",
            "version": "0.9.0",
            "category": "gaming",
            "core": "zapret",
            "schema": "zapret-zen-mod-v2",
        }
    )
    window._update_mods_cache_from_payload(
        {"index": index, "installed": list(installed.values())},
        refresh=False,
    )
    window._mods_catalog_loading = False
    window._mod_routing_strategy = str(
        (getattr(window, "_general_options_cache", None) or [{}])[0].get("id", "")
    )


def _configure_routing_demo(window, mod_id: str) -> None:
    strategy = str(
        (getattr(window, "_general_options_cache", None) or [{}])[0].get("id", "")
    )
    if not strategy:
        strategy = "base|general.bat"
    options = list(getattr(window, "_general_options_cache", None) or [])
    if options:
        window._routing_strategy_options = [
            {
                "id": str(item.get("id") or ""),
                "name": str(item.get("name") or item.get("id") or ""),
                "sections": list(item.get("sections") or []),
                "available": bool(item.get("available", True)),
            }
            for item in options
            if str(item.get("id") or "")
        ]
    service_id = f"mod:{mod_id}"
    window._routing_api = _StaticRoutingApi()
    window._routing_api_config = {
        "revision": 4,
        "global": {
            "strategy": {"kind": "zapret", "strategy_id": strategy},
            "manual": False,
        },
        "rules": [
            {
                "id": f"service:{service_id}",
                "service_id": service_id,
                "enabled": True,
                "strategy": {
                    "kind": "zapret",
                    "strategy_id": strategy,
                    "sections": [],
                },
            }
        ],
        "service_modes": {
            service_id: {
                "mode": "own",
                "strategy_id": strategy,
                "sections": [],
            }
        },
    }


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
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Zapret-Zen")
    app.setOrganizationName("ZapretZen")

    from zapret_zen.bootstrap import bootstrap_application, build_startup_snapshot
    from zapret_zen.ui import main_window as main_window_module
    from zapret_zen.ui.main_window import MainWindow

    context = bootstrap_application()
    snapshot = build_startup_snapshot(context)
    context.backend = None
    original_theme = context.settings.get().theme
    original_accent = context.settings.get().accent_color
    original_selected = list(getattr(context.settings.get(), "selected_service_ids", []) or [])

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
    window._seed_startup_snapshot(snapshot if isinstance(snapshot, dict) else {})
    window._general_options_cache = list((snapshot or {}).get("general_options") or [])
    _seed_mods(window)
    _configure_routing_demo(window, "fortnite")
    context.settings.update(
        theme=THEMES[0],
        accent_color=ACCENT,
        selected_service_ids=sorted(set(original_selected) | {"mod:fortnite"}),
    )

    window.show()
    _wait(700)
    window.resize(*WINDOW_SIZE)
    window._switch_page(2)
    _wait(500)

    original_exec = main_window_module.AppDialog.exec
    try:
        for theme in THEMES:
            context.settings.update(theme=theme, accent_color=ACCENT)
            window._apply_theme()
            window._switch_page(2)
            _wait(600)
            window.setWindowOpacity(1.0)
            window.refresh_mods()
            _wait(250)
            _grab(window, OUTPUT / f"stage3-mods-{theme}.png")

            captured: list[object] = []

            def _show_nonmodal(dialog_self):
                dialog_self.setStyleSheet(window.styleSheet())
                dialog_self.show()
                captured.append(dialog_self)
                return 0

            main_window_module.AppDialog.exec = _show_nonmodal
            window._show_mod_details("fortnite")
            _wait(350)
            if captured:
                dialog = captured[-1]
                dialog.setWindowOpacity(1.0)
                dialog.adjustSize()
                _wait(150)
                _grab(dialog, OUTPUT / f"stage3-mod-details-{theme}.png")
                dialog.close()
                dialog.deleteLater()
                _wait(100)
            main_window_module.AppDialog.exec = original_exec
    finally:
        main_window_module.AppDialog.exec = original_exec
        context.settings.update(
            theme=original_theme,
            accent_color=original_accent,
            selected_service_ids=original_selected,
        )
        window.hide()
        QCoreApplication.processEvents()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
