"""Запуск ``tg-ws-proxy-rs`` через Rust-supervisor.

Python здесь только отдаёт команды ``start_component`` / ``stop_component``
sidecar-процессу ``zapret-zen-core``. Сам прокси запускает, проверяет
готовность и останавливает Rust-супервизор.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from zapret_zen.services.rust_sidecar import RustSidecarTransport, find_binary

COMPONENT_ID = "tg-ws-proxy"
_START_TIMEOUT = 60.0
_STOP_TIMEOUT = 15.0
_STATUS_TIMEOUT = 5.0


class TgProxySupervisorError(RuntimeError):
    pass


class TgProxySupervisor:
    def __init__(self, transport: RustSidecarTransport) -> None:
        self._transport = transport

    @classmethod
    def try_create(cls, paths: Any) -> "TgProxySupervisor | None":
        """Создать sidecar, если бинарник ядра доступен."""
        install_root = Path(paths.install_root)
        if find_binary(install_root) is None:
            return None
        data_root = Path(paths.data_dir).parent if not bool(paths.is_portable) else Path(paths.install_root)
        transport = RustSidecarTransport.try_create(
            install_root,
            data_root=data_root,
            portable=bool(paths.is_portable),
        )
        if transport is None:
            return None
        return cls(transport)

    @property
    def available(self) -> bool:
        return self._transport.available

    def _wait(self, action: str, payload: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
        task_id = self._transport.submit(action, payload or {})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for reply in self._transport.poll():
                if str(reply.get("id", "")) != task_id:
                    continue
                if not reply.get("ok", False):
                    raise TgProxySupervisorError(
                        str(reply.get("error") or f"{action} failed in the Rust supervisor")
                    )
                result = reply.get("payload")
                return result if isinstance(result, dict) else {}
            if not self._transport.available:
                raise TgProxySupervisorError("Rust supervisor exited before replying")
            time.sleep(0.05)
        raise TgProxySupervisorError(f"Rust supervisor timed out on {action}")

    def start(self) -> dict[str, Any]:
        result = self._wait(
            "start_component",
            {"component_id": COMPONENT_ID},
            _START_TIMEOUT,
        )
        state = result.get("state")
        return state if isinstance(state, dict) else {}

    def stop(self) -> dict[str, Any]:
        result = self._wait(
            "stop_component",
            {"component_id": COMPONENT_ID},
            _STOP_TIMEOUT,
        )
        state = result.get("state")
        return state if isinstance(state, dict) else {}

    def status(self) -> dict[str, Any] | None:
        try:
            result = self._wait("list_components", {}, _STATUS_TIMEOUT)
        except TgProxySupervisorError:
            return None
        for state in list(result.get("states") or []):
            if isinstance(state, dict) and state.get("component_id") == COMPONENT_ID:
                return state
        return None

    def shutdown(self) -> None:
        try:
            self._transport.shutdown()
        except Exception:
            pass
