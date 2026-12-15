"""Sidecar transport for backend actions.

Stage 7 removed the Python multiprocessing worker and the
``ZAPRET_ZEN_CORE`` switch. Every action is executed by the Rust sidecar;
a missing or dead sidecar is surfaced as an explicit ``task_failed``.
"""

from __future__ import annotations

import os
import tempfile
import time
import uuid
from collections import deque
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal


def _action_error_source(action: str) -> str:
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


class BackendWorkerClient(QObject):
    """Execute backend actions on the Rust sidecar."""

    task_finished = Signal(dict)
    task_failed = Signal(dict)
    task_progress = Signal(dict)

    def __init__(
        self,
        parent: QObject | None = None,
        bootstrap_tasks: list[tuple[str, dict[str, Any] | None]] | None = None,
        logger: Any = None,
    ) -> None:
        super().__init__(parent)
        self._bootstrap_tasks = list(bootstrap_tasks or [])
        self._cancel_paths: dict[str, str] = {}
        self._logger = logger
        self._restart_times: deque[float] = deque(maxlen=4)
        self._restart_window = 30.0
        self._max_restarts = 3
        self._eof_reported = False

        self._sidecar, self._sidecar_actions, self._backend_error = self._build_sidecar()
        if self._sidecar is not None:
            bootstrap, self._bootstrap_tasks = self._bootstrap_tasks, []
            for action, payload in bootstrap:
                self.submit(action, payload)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(40)
        self._poll_timer.timeout.connect(self._poll_results)
        self._poll_timer.start()

    def _build_sidecar(self) -> tuple[Any, set[str] | None, str]:
        """Spawn the sidecar and run the ``list_actions`` handshake."""
        sidecar = _create_sidecar(on_progress=self._on_sidecar_progress)
        if sidecar is None:
            return (
                None,
                None,
                "Rust sidecar `zapret-zen-core` was not found. Build it with "
                "`cargo build --release -p zen-core-cli` or reinstall the app.",
            )
        supported = sidecar.supported_actions()
        if supported:
            self._eof_reported = False
            return sidecar, supported, ""
        detail = sidecar.stderr_tail() if hasattr(sidecar, "stderr_tail") else ""
        try:
            sidecar.shutdown()
        except Exception:
            pass
        message = (
            "Rust sidecar did not answer `list_actions`. Rebuild it with "
            "`cargo build --release -p zen-core-cli`."
        )
        if detail:
            message = f"{message} {detail}"
        return None, None, message

    def _log_sidecar_event(self, level: str, message: str, **context: Any) -> None:
        logger = self._logger
        if logger is None:
            return
        try:
            logger.log(level, message, **context)
        except Exception:
            pass

    def _restart_sidecar(self) -> bool:
        """Bring a dead/crashed sidecar back, throttled to avoid restart loops."""
        now = time.monotonic()
        while self._restart_times and now - self._restart_times[0] > self._restart_window:
            self._restart_times.popleft()
        if len(self._restart_times) >= self._max_restarts:
            return False
        self._restart_times.append(now)
        old = self._sidecar
        old_pid = getattr(old, "pid", None) if old is not None else None
        self._sidecar = None
        self._sidecar_actions = None
        if old is not None:
            self._log_sidecar_event("warning", "sidecar_restart_closing", pid=old_pid)
            try:
                old.shutdown()
            except Exception:
                pass
        sidecar, supported, error = self._build_sidecar()
        self._sidecar = sidecar
        self._sidecar_actions = supported
        if sidecar is None:
            self._backend_error = error
            self._log_sidecar_event("error", "sidecar_restart_failed", error=error)
            return False
        self._backend_error = ""
        self._eof_reported = False
        self._log_sidecar_event("info", "sidecar_restarted")
        return True

    def _on_sidecar_progress(self, message: dict[str, Any]) -> None:
        self.task_progress.emit(message)

    def _sidecar_submit(self, task_id: str, action: str, payload: dict[str, Any]) -> None:
        self._sidecar.submit(action, payload, task_id=task_id)

    def submit(self, action: str, payload: dict[str, Any] | None = None) -> str:
        task_id = uuid.uuid4().hex
        task_payload = dict(payload or {})
        if action in {
            "run_general_diagnostics",
            "run_general_diagnostic_single",
            "run_general_diagnostic_batch",
            "run_settings_diagnostics",
            "run_smart_autoselect",
        }:
            cancel_path = os.path.join(tempfile.gettempdir(), f"zapret_zen_cancel_{task_id}.flag")
            try:
                if os.path.exists(cancel_path):
                    os.remove(cancel_path)
            except OSError:
                pass
            self._cancel_paths[task_id] = cancel_path
            task_payload["cancel_path"] = cancel_path
        supported = self._sidecar_actions
        sidecar = self._sidecar
        if sidecar is None or not sidecar.available:
            self._log_sidecar_event(
                "warning",
                "sidecar_restart_triggered",
                action=action,
                available=bool(sidecar.available) if sidecar is not None else False,
                pid=getattr(sidecar, "pid", None) if sidecar is not None else None,
            )
            if self._restart_sidecar():
                supported = self._sidecar_actions
                sidecar = self._sidecar
        if (
            sidecar is not None
            and sidecar.available
            and (supported is None or action in supported)
        ):
            try:
                self._sidecar_submit(task_id, action, task_payload)
                return task_id
            except Exception as error:  # noqa: BLE001 - report, do not fall back
                self._backend_error = f"Rust sidecar request failed: {error}"
        self.task_failed.emit(
            {
                "id": task_id,
                "action": action,
                "ok": False,
                "error": self._backend_error
                or f"Rust sidecar is unavailable or does not implement `{action}`.",
                "source": "backend",
            }
        )
        return task_id

    def cancel(self, task_id: str) -> None:
        if self._sidecar is not None:
            try:
                self._sidecar.cancel(task_id)
            except Exception:
                pass
        cancel_path = self._cancel_paths.get(task_id)
        if not cancel_path:
            return
        try:
            with open(cancel_path, "w", encoding="utf-8") as handle:
                handle.write("cancelled")
        except OSError:
            pass

    def _poll_results(self) -> None:
        if self._sidecar is not None:
            self._drain_sidecar()
            if self._sidecar is not None and self._sidecar.at_eof():
                sidecar = self._sidecar
                detail = (
                    sidecar.stderr_tail() if hasattr(sidecar, "stderr_tail") else ""
                )
                code = sidecar.returncode if hasattr(sidecar, "returncode") else None
                parts: list[str] = []
                if code is not None:
                    parts.append(f"exit code {code}")
                if detail:
                    parts.append(detail)
                self._backend_error = "Rust sidecar exited."
                if parts:
                    self._backend_error = (
                        f"{self._backend_error} ({'; '.join(parts)})"
                    )
                else:
                    self._backend_error = (
                        f"{self._backend_error} Check the application logs and restart."
                    )
                if not self._eof_reported:
                    self._eof_reported = True
                    self._log_sidecar_event(
                        "error",
                        "sidecar_exited",
                        returncode=code,
                        stderr=detail,
                    )

    def _drain_sidecar(self) -> None:
        for message in self._sidecar.poll():
            self._dispatch_message(message)

    def _dispatch_message(self, message: dict[str, Any]) -> None:
        if str(message.get("kind", "")) == "progress":
            self.task_progress.emit(message)
            return
        task_id = str(message.get("id", ""))
        cancel_path = self._cancel_paths.pop(task_id, None)
        if cancel_path:
            try:
                if os.path.exists(cancel_path):
                    os.remove(cancel_path)
            except OSError:
                pass
        if bool(message.get("ok")):
            self.task_finished.emit(message)
        else:
            self.task_failed.emit(message)

    def stop(self) -> None:
        self._poll_timer.stop()
        self._sidecar_actions = None
        if self._sidecar is not None:
            sidecar = self._sidecar
            self._sidecar = None
            self._log_sidecar_event(
                "info", "sidecar_stop_closing", pid=getattr(sidecar, "pid", None)
            )
            try:
                sidecar.shutdown()
            except Exception:
                pass

    def request_shutdown_background(self) -> None:
        if self._sidecar is not None:
            sidecar = self._sidecar
            self._sidecar = None
            self._log_sidecar_event(
                "info", "sidecar_background_shutdown", pid=getattr(sidecar, "pid", None)
            )
            try:
                sidecar.request_shutdown_background()
            except Exception:
                pass
        self._poll_timer.stop()


def _create_sidecar(on_progress) -> Any:
    """Try to spawn ``zapret-zen-core``; ``None`` on any failure."""
    try:
        from zapret_zen.services.rust_sidecar import RustSidecarTransport

        return RustSidecarTransport.try_create(
            install_root=None,
            on_progress=on_progress,
        )
    except Exception:
        return None
