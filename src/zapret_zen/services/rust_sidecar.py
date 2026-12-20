"""Транспорт к sidecar ``zapret-zen-core``.

Sidecar — отдельный процесс ядра (``core-rs/crates/zen-cli``). Python-UI и он
общаются построчно: запрос ``{"id", "action", "payload"}`` + ``\\n`` на stdin,
один JSON-ответ на строку в stdout (``core-rs/crates/zen-supervisor/src/protocol.rs``).
Ответ с ``kind == "progress"`` — событие прогресса, остальное — финальный ответ.

Модуль намеренно не зависит от Qt: поток чтения пишет в ``queue.Queue`` и
вызывает колбэк прогресса, а ``poll()`` забирает готовые ответы из очереди.
Выбор бэкенда и адаптер к Qt-сигналам живут в ``backend_worker.py``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path
from queue import Empty, Queue
from typing import Any

BINARY_NAME = "zapret-zen-core"
ENV_SIDECAR = "ZAPRET_ZEN_CORE_SIDECAR"
ENV_INSTALL_ROOT = "ZEN_INSTALL_ROOT"
PROGRESS_KIND = "progress"


def _binary_filename() -> str:
    return f"{BINARY_NAME}.exe" if sys.platform.startswith("win") else BINARY_NAME


def default_install_root() -> Path:
    """Каталог, в котором лежат ``core-rs/``, ``runtime/`` и т.д.

    Порядок: ``ZEN_INSTALL_ROOT`` → каталог упакованного приложения → корень
    репозитория для запуска из исходников.
    """
    override = os.environ.get(ENV_INSTALL_ROOT)
    if override:
        return Path(override)
    from zapret_zen.runtime_env import is_packaged_runtime, packaged_install_root

    if is_packaged_runtime():
        return packaged_install_root()
    # services/rust_sidecar.py → services → zapret_zen → src → корень репозитория
    return Path(__file__).resolve().parents[3]


def find_binary(install_root: Path | str | None = None) -> Path | None:
    """Путь к sidecar или ``None``: env → рядом с exe → target → ``PATH``."""
    override = os.environ.get(ENV_SIDECAR)
    if override:
        candidate = Path(override)
        if candidate.is_file():
            return candidate
        return None
    root = Path(install_root) if install_root is not None else default_install_root()
    name = _binary_filename()
    # Packaged builds carry the sidecar next to the executable (and older
    # layouts may keep it under ``core/``).
    for candidate in (root / name, root / "core" / name):
        if candidate.is_file():
            return candidate
    for profile in ("release", "debug"):
        candidate = root / "core-rs" / "target" / profile / name
        if candidate.is_file():
            return candidate
    found = shutil.which(BINARY_NAME)
    return Path(found) if found else None


def is_portable_install(install_root: Path | str | None = None) -> bool:
    """Portable layout: the marker, an explicit env flag, or a source checkout.

    ``bootstrap`` keeps state inside the repository when the app is not frozen,
    so the sidecar must use the same data root; otherwise the UI reads
    ``<repo>/data`` while the Rust core reads ``~/.zapret-zen``.
    """
    root = Path(install_root) if install_root is not None else default_install_root()
    if (root / "portable.flag").is_file():
        return True
    if os.environ.get("ZAPRET_ZEN_PORTABLE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return True
    try:
        from zapret_zen.runtime_env import is_packaged_runtime

        return not is_packaged_runtime() and (root / "src" / "zapret_zen").is_dir()
    except Exception:  # noqa: BLE001 - never break sidecar discovery
        return False


def _no_window_flags() -> dict[str, int]:
    """Windows: запускаем sidecar без консольного окна.

    ``zapret-zen-core.exe`` — консольный под-процесс; без этого флага рядом с
    окном приложения открывается терминал, и его закрытие убивает ядро
    (CTRL_CLOSE_EVENT), после чего все запросы падают с «sidecar exited».
    На остальных платформах флага нет.
    """
    if os.name != "nt":
        return {}
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0x0800_0000)
    # ``startupinfo`` со скрытым окном защищает и от тех случаев, когда флаг
    # не подхватывается (например, очень старые сборки): окно всё равно не
    # появится.
    startupinfo = getattr(subprocess, "STARTUPINFO", None)
    if startupinfo is not None and getattr(subprocess, "STARTF_USESHOWWINDOW", None):
        info = startupinfo()
        try:
            info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            info.wShowWindow = 0  # SW_HIDE
        except (AttributeError, OSError):  # pragma: no cover - runtime-dependent
            info = None
        if info is not None:
            return {"creationflags": flag, "startupinfo": info}
    return {"creationflags": flag}


class RustSidecarTransport:
    """Построчный JSON-транспорт к ``zapret-zen-core``.

    API намеренно повторяет то, что нужно ``BackendWorkerClient``: ``submit``
    возвращает id задачи, ``poll`` отдаёт готовые ответы, ``shutdown``
    останавливает процесс. Поток чтения принадлежит транспорту.
    """

    def __init__(
        self,
        process: subprocess.Popen,
        *,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        binary: Path | None = None,
    ) -> None:
        self._process = process
        self._on_progress = on_progress
        self._on_event = on_event
        self._binary = binary
        self._api_methods: set[str] = set()
        self._api_versions: set[int] = set()
        self._results: Queue[dict[str, Any]] = Queue()
        self._pending: dict[str, tuple[str, dict[str, Any]]] = {}
        self._stderr_tail: deque[str] = deque(maxlen=8)
        self._pending_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._ended = threading.Event()
        self._closed = False
        self._reader = threading.Thread(
            target=self._reader_main,
            name="zen-sidecar-reader",
            daemon=True,
        )
        self._reader.start()
        self._stderr_reader = threading.Thread(
            target=self._stderr_main,
            name="zen-sidecar-stderr",
            daemon=True,
        )
        self._stderr_reader.start()

    # -- интроспекция -----------------------------------------------------

    @property
    def binary(self) -> Path | None:
        return self._binary

    @property
    def api_methods(self) -> set[str]:
        """API v1 methods advertised by the sidecar in ``list_actions``."""
        return set(self._api_methods)

    @property
    def api_versions(self) -> set[int]:
        return set(self._api_versions)

    @property
    def pid(self) -> int | None:
        return self._process.pid

    @property
    def returncode(self) -> int | None:
        """Код возврата процесса (``None``, пока он ещё не завершился)."""
        return self._process.poll()

    @property
    def available(self) -> bool:
        """Жив ли sidecar и не закрыт ли транспорт."""
        if self._closed or self._ended.is_set():
            return False
        return self._process.poll() is None

    def at_eof(self) -> bool:
        """Прочитан ли уже конец потока (процесс завершился или закрыт stdin)."""
        return self._ended.is_set()

    # -- фабрика ----------------------------------------------------------

    @classmethod
    def try_create(
        cls,
        install_root: Path | str | None = None,
        *,
        data_root: Path | str | None = None,
        portable: bool | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        binary: Path | str | None = None,
        env: dict[str, str] | None = None,
    ) -> RustSidecarTransport | None:
        """Поднять sidecar; ``None``, если бинарника нет или запуск не удался."""
        resolved = Path(binary) if binary is not None else None
        if resolved is None:
            resolved = find_binary(install_root)
        if resolved is None:
            return None
        root = Path(install_root) if install_root is not None else default_install_root()
        if portable is None:
            portable = is_portable_install(root)
        # A ``.py`` binary (tests, prototyping) runs under the current Python.
        launch = [sys.executable, str(resolved)] if resolved.suffix == ".py" else [str(resolved)]
        command = launch + ["--install-root", str(root)]
        if portable:
            command += ["--data-root", str(Path(data_root) if data_root is not None else root)]
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
                **_no_window_flags(),
            )
        except OSError:
            return None
        return cls(process, on_progress=on_progress, on_event=on_event, binary=resolved)

    # -- запросы ----------------------------------------------------------

    def submit(
        self,
        action: str,
        payload: dict[str, Any] | None = None,
        *,
        task_id: str | None = None,
    ) -> str:
        """Отправить действие; возвращает id задачи.

        ``task_id`` позволяет вызывающей стороне сохранить свой id (нужно
        ``BackendWorkerClient``); без него используется ``uuid4().hex``.
        Если sidecar уже завершился, запрос сразу получает отказ в очереди,
        чтобы вызывающая сторона увидела ``task_failed``, а не потеряла его.
        """
        task_id = task_id or uuid.uuid4().hex
        request = {"id": task_id, "action": str(action), "payload": dict(payload or {})}
        if not self.available:
            self._results.put(
                {
                    "id": task_id,
                    "action": str(action),
                    "ok": False,
                    "error": "Rust core sidecar is not running",
                    "source": _action_error_source(action),
                }
            )
            return task_id
        with self._pending_lock:
            self._pending[task_id] = (str(action), request["payload"])
        try:
            self._write(request)
        except (OSError, ValueError):
            with self._pending_lock:
                self._pending.pop(task_id, None)
            self._results.put(
                {
                    "id": task_id,
                    "action": str(action),
                    "ok": False,
                    "error": "Rust core sidecar stopped accepting requests",
                    "source": _action_error_source(action),
                }
            )
        return task_id

    def submit_api(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        task_id: str | None = None,
        api_version: int = 1,
    ) -> str:
        """Send an API v1 request ``{api_version,id,method,params}``.

        Responses keep the API envelope and are queued for the backend; API
        events arrive through the ``on_event`` callback instead of ``poll``.
        """
        task_id = task_id or uuid.uuid4().hex
        method = str(method)
        request = {
            "api_version": int(api_version),
            "id": task_id,
            "method": method,
            "params": dict(params or {}),
        }
        if not self.available:
            self._results.put(
                _api_failure_reply(
                    task_id,
                    method,
                    "engine_unavailable",
                    "Rust core sidecar is not running",
                    retryable=True,
                )
            )
            return task_id
        with self._pending_lock:
            self._pending[task_id] = (f"api:{method}", request["params"])
        try:
            self._write(request)
        except (OSError, ValueError):
            with self._pending_lock:
                self._pending.pop(task_id, None)
            self._results.put(
                _api_failure_reply(
                    task_id,
                    method,
                    "engine_unavailable",
                    "Rust core sidecar stopped accepting requests",
                    retryable=True,
                )
            )
        return task_id

    def supported_actions(self, timeout: float = 5.0) -> set[str]:
        """Спросить у ядра список реализованных действий.

        Пока миграция не завершена, ``BackendWorkerClient`` отправляет в
        sidecar только поддерживаемые действия, а остальные обслуживает
        Python-воркер. Пустой набор означает, что handshake не удался: такой
        sidecar нельзя использовать для запросов.
        """
        if not self.available:
            return set()
        task_id = uuid.uuid4().hex
        self.submit("list_actions", {}, task_id=task_id)
        deadline = time.monotonic() + max(0.1, timeout)
        deferred: list[dict[str, Any]] = []
        try:
            while time.monotonic() < deadline:
                for reply in self.poll():
                    if str(reply.get("id", "")) == task_id:
                        if not reply.get("ok"):
                            return set()
                        payload = reply.get("payload")
                        if not isinstance(payload, dict):
                            return set()
                        actions = payload.get("actions")
                        if not isinstance(actions, list):
                            return set()
                        self._store_api_capabilities(payload)
                        return {str(item) for item in actions if str(item)}
                    deferred.append(reply)
                if not self.available:
                    return set()
                time.sleep(0.02)
            return set()
        finally:
            # No other request may be in flight during startup; if one was,
            # put it back so its owner still sees the reply.
            for reply in deferred:
                self._results.put(reply)

    def _store_api_capabilities(self, payload: dict[str, Any]) -> None:
        methods = payload.get("methods")
        if isinstance(methods, list):
            self._api_methods = {str(item) for item in methods if str(item)}
        versions = payload.get("api_versions")
        if isinstance(versions, list):
            parsed: set[int] = set()
            for item in versions:
                try:
                    parsed.add(int(item))
                except (TypeError, ValueError):
                    continue
            self._api_versions = parsed

    def poll(self) -> list[dict[str, Any]]:
        """Забрать все готовые финальные ответы (прогресс идёт в колбэк)."""
        replies: list[dict[str, Any]] = []
        while True:
            try:
                replies.append(self._results.get_nowait())
            except Empty:
                break
        return replies

    def cancel(self, task_id: str) -> None:
        """Отмена не поддерживается протоколом — best-effort no-op."""
        return None

    def shutdown(self, timeout: float = 3.0) -> None:
        """Попросить ядро завершиться, затем добить процесс при необходимости."""
        if self._closed:
            return
        self._closed = True
        if self._process.poll() is None:
            try:
                self._write({"id": uuid.uuid4().hex, "action": "shutdown", "payload": {}})
            except (OSError, ValueError):
                pass
        try:
            if self._process.stdin is not None:
                self._process.stdin.close()
        except (OSError, ValueError):
            pass
        self._reader.join(timeout=timeout)
        if self._process.poll() is None:
            try:
                self._process.terminate()
            except OSError:
                pass
            try:
                self._process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    self._process.kill()
                except OSError:
                    pass
                try:
                    self._process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
        self._close_pipes()

    def request_shutdown_background(self) -> None:
        """Отправить ``shutdown`` и вернуться, не дожидаясь процесса."""
        if self._closed:
            return
        self._closed = True
        try:
            self._write({"id": uuid.uuid4().hex, "action": "shutdown", "payload": {}})
        except (OSError, ValueError):
            pass

    # -- внутреннее -------------------------------------------------------

    def _write(self, message: dict[str, Any]) -> None:
        with self._write_lock:
            stdin = self._process.stdin
            if stdin is None or stdin.closed:
                raise ValueError("sidecar stdin is closed")
            stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            stdin.flush()

    def _reader_main(self) -> None:
        stdout = self._process.stdout
        try:
            if stdout is not None:
                for line in stdout:
                    self._handle_line(line)
        except (OSError, ValueError):
            pass
        finally:
            self._end_of_stream()

    def _stderr_main(self) -> None:
        stderr = self._process.stderr
        try:
            if stderr is not None:
                for line in stderr:
                    text = line.strip()
                    if text:
                        self._stderr_tail.append(text)
        except (OSError, ValueError):
            pass

    def stderr_tail(self) -> str:
        """Last stderr lines, useful when the sidecar exits during startup."""
        return " | ".join(self._stderr_tail)

    def _handle_line(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        try:
            reply = json.loads(text)
        except ValueError:
            return
        if not isinstance(reply, dict):
            return
        if "event" in reply and "api_version" in reply:
            if self._on_event is not None:
                try:
                    self._on_event(reply)
                except Exception:  # noqa: BLE001
                    pass
            return
        if "api_version" in reply and "method" in reply:
            task_id = str(reply.get("id", ""))
            with self._pending_lock:
                self._pending.pop(task_id, None)
            self._results.put(reply)
            return
        if reply.get("kind") == PROGRESS_KIND:
            if self._on_progress is not None:
                try:
                    self._on_progress(reply)
                except Exception:  # noqa: BLE001 - колбэк не должен ронять чтение
                    pass
            return
        task_id = str(reply.get("id", ""))
        with self._pending_lock:
            self._pending.pop(task_id, None)
        if not reply.get("source") and not reply.get("ok", True):
            reply["source"] = _action_error_source(str(reply.get("action", "")))
        self._results.put(reply)

    def _end_of_stream(self) -> None:
        if self._ended.is_set():
            return
        self._ended.set()
        with self._pending_lock:
            pending = list(self._pending.items())
            self._pending.clear()
        code = self.returncode
        if code is None:
            # stdout can hit EOF a moment before Windows reaps the process; poll
            # briefly so the error carries the real exit code (a crash code is
            # the main clue on Windows).
            deadline = time.monotonic() + 0.3
            while code is None and time.monotonic() < deadline:
                time.sleep(0.01)
                code = self._process.poll()
        if code is not None:
            # Let the stderr reader drain the pipe: a panic/error message is
            # written just before the process exits, and reading it too early
            # hides the actual cause from the pending request errors.
            self._stderr_reader.join(timeout=0.2)
        detail = self.stderr_tail()
        message = "Rust core sidecar exited before replying"
        parts: list[str] = []
        if code is not None:
            parts.append(f"exit code {code}")
        if detail:
            parts.append(detail)
        if parts:
            message = f"{message}: {'; '.join(parts)}"
        for task_id, (action, _payload) in pending:
            if action.startswith("api:"):
                self._results.put(
                    _api_failure_reply(
                        task_id,
                        action.split(":", 1)[1],
                        "engine_unavailable",
                        message,
                        retryable=True,
                    )
                )
                continue
            self._results.put(
                {
                    "id": task_id,
                    "action": action,
                    "ok": False,
                    "error": message,
                    "source": _action_error_source(action),
                }
            )

    def _close_pipes(self) -> None:
        for stream in (self._process.stdin, self._process.stdout, self._process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except (OSError, ValueError):
                pass


def _api_failure_reply(
    task_id: str,
    method: str,
    code: str,
    message: str,
    *,
    retryable: bool = False,
) -> dict[str, Any]:
    return {
        "api_version": 1,
        "id": task_id,
        "method": method,
        "ok": False,
        "error": {
            "code": code,
            "message": message,
            "details": None,
            "retryable": bool(retryable),
        },
    }


def _action_error_source(action: str) -> str:
    """Подсистема ошибки действия (паритет с ``backend_worker._action_error_source``)."""
    normalized = (action or "").strip().lower()
    if (
        "tg_ws_proxy" in normalized
        or "tg-ws-proxy" in normalized
        or "tg_proxy" in normalized
        or "telegram" in normalized
    ):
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
