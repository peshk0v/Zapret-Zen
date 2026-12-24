"""Python client for the routing API v1 spoke by ``zapret-zen-core``.

The client is Qt-independent: it keeps a pending callback per request id and
dispatches ``api_finished`` / ``api_failed`` messages and API events coming
from the backend worker (or directly from a test fake). When the sidecar does
not advertise API v1 methods, :meth:`available` is false and the UI falls back
to the legacy actions/settings path.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

API_VERSION = 1


@dataclass(slots=True)
class ApiError:
    code: str
    message: str
    details: Any = None
    retryable: bool = False

    @classmethod
    def from_payload(cls, payload: Any) -> "ApiError":
        if isinstance(payload, dict):
            return cls(
                code=str(payload.get("code", "") or "internal"),
                message=str(payload.get("message", "") or ""),
                details=payload.get("details"),
                retryable=bool(payload.get("retryable", False)),
            )
        return cls(code="internal", message=str(payload or "Unknown API error"))

    def __str__(self) -> str:
        return self.message or self.code


@dataclass(slots=True)
class _Pending:
    method: str
    on_done: Callable[[Any], None] | None = None
    on_error: Callable[[ApiError], None] | None = None
    created_at: float = field(default_factory=time.monotonic)


class RoutingApiClient:
    """Async callback client for the routing API v1."""

    def __init__(self, backend: Any | None = None) -> None:
        self._backend: Any | None = None
        self._connected_signals: set[int] = set()
        self._pending: dict[str, _Pending] = {}
        self._event_listeners: list[Callable[[dict[str, Any]], None]] = []
        self.last_event: dict[str, Any] | None = None
        self.attach(backend)

    # -- backend wiring ---------------------------------------------------

    @property
    def backend(self) -> Any | None:
        return self._backend

    def attach(self, backend: Any | None) -> None:
        self._backend = backend
        if backend is None:
            return
        for signal_name, handler in (
            ("api_finished", self._on_api_finished),
            ("api_failed", self._on_api_failed),
            ("api_event", self._on_api_event),
        ):
            signal = getattr(backend, signal_name, None)
            connect = getattr(signal, "connect", None)
            if callable(connect) and id(signal) not in self._connected_signals:
                try:
                    connect(handler)
                    self._connected_signals.add(id(signal))
                except Exception:
                    pass

    def api_methods(self) -> set[str]:
        backend = self._backend
        if backend is None:
            return set()
        getter = getattr(backend, "api_methods", None)
        if callable(getter):
            try:
                return {str(item) for item in (getter() or [])}
            except Exception:
                return set()
        if isinstance(getter, (set, list, tuple)):
            return {str(item) for item in getter}
        return set()

    def supports(self, method: str) -> bool:
        backend = self._backend
        if backend is None:
            return False
        checker = getattr(backend, "supports_api", None)
        if callable(checker):
            try:
                if not checker(method):
                    return False
            except Exception:
                return False
        methods = self.api_methods()
        return not methods or str(method) in methods

    @property
    def available(self) -> bool:
        backend = self._backend
        if backend is None:
            return False
        checker = getattr(backend, "supports_api", None)
        if callable(checker):
            try:
                return bool(checker())
            except Exception:
                return False
        return bool(self.api_methods())

    # -- listeners --------------------------------------------------------

    def add_event_listener(self, callback: Callable[[dict[str, Any]], None]) -> None:
        if callback not in self._event_listeners:
            self._event_listeners.append(callback)

    def remove_event_listener(self, callback: Callable[[dict[str, Any]], None]) -> None:
        if callback in self._event_listeners:
            self._event_listeners.remove(callback)

    # -- request dispatch -------------------------------------------------

    def expire_pending(self, max_age_sec: float = 60.0) -> int:
        """Fail callbacks whose reply never arrived (e.g. lost sidecar line)."""
        if max_age_sec <= 0:
            return 0
        now = time.monotonic()
        expired = [
            (task_id, pending)
            for task_id, pending in self._pending.items()
            if now - pending.created_at >= max_age_sec
        ]
        for task_id, pending in expired:
            self._pending.pop(task_id, None)
            if pending.on_error is not None:
                try:
                    pending.on_error(
                        ApiError(
                            code="timeout",
                            message=f"no reply for `{pending.method}`",
                            retryable=True,
                        )
                    )
                except Exception:
                    pass
        return len(expired)

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[ApiError], None] | None = None,
    ) -> str | None:
        self.expire_pending()
        method = str(method)
        if not self.available or not self.supports(method):
            error = ApiError(
                code="engine_unavailable" if not self.available else "unknown_method",
                message=(
                    "Rust sidecar API v1 is unavailable"
                    if not self.available
                    else f"Rust sidecar does not implement `{method}`"
                ),
                retryable=not self.available,
            )
            if on_error is not None:
                try:
                    on_error(error)
                except Exception:
                    pass
            return None
        submit_api = getattr(self._backend, "submit_api", None)
        if not callable(submit_api):
            error = ApiError(code="engine_unavailable", message="backend has no API v1 transport")
            if on_error is not None:
                try:
                    on_error(error)
                except Exception:
                    pass
            return None
        try:
            task_id = str(submit_api(method, dict(params or {})))
        except Exception as error:  # noqa: BLE001
            api_error = ApiError(code="internal", message=str(error))
            if on_error is not None:
                try:
                    on_error(api_error)
                except Exception:
                    pass
            return None
        self._pending[task_id] = _Pending(method=method, on_done=on_done, on_error=on_error)
        return task_id

    def _on_api_finished(self, message: dict[str, Any]) -> None:
        task_id = str(message.get("id", ""))
        pending = self._pending.pop(task_id, None)
        if pending is None:
            return
        if pending.on_done is not None:
            try:
                pending.on_done(message.get("result"))
            except Exception:
                pass

    def _on_api_failed(self, message: dict[str, Any]) -> None:
        task_id = str(message.get("id", ""))
        pending = self._pending.pop(task_id, None)
        if pending is None:
            return
        error = ApiError.from_payload(message.get("error"))
        if pending.on_error is not None:
            try:
                pending.on_error(error)
            except Exception:
                pass

    def _on_api_event(self, message: dict[str, Any]) -> None:
        self.last_event = message
        for listener in list(self._event_listeners):
            try:
                listener(message)
            except Exception:
                pass

    def forget_task(self, task_id: str | None) -> None:
        if task_id:
            self._pending.pop(str(task_id), None)

    # -- convenience calls ------------------------------------------------

    def _call_method(self, method: str, params: dict[str, Any] | None = None, **callbacks: Any):
        return self.call(method, params or {}, **callbacks)

    def api_info(self, **callbacks: Any):
        return self._call_method("api.info", {}, **callbacks)

    def get_config(self, **callbacks: Any):
        return self._call_method("routing.get_config", {}, **callbacks)

    def get_state(self, **callbacks: Any):
        return self._call_method("routing.get_state", {}, **callbacks)

    def list_services(self, **callbacks: Any):
        return self._call_method("services.list", {}, **callbacks)

    def list_strategies(self, **callbacks: Any):
        return self._call_method("strategies.list", {}, **callbacks)

    def list_routes(self, **callbacks: Any):
        return self._call_method("routes.list", {}, **callbacks)

    def history(self, *, limit: int | None = None, before_id: int | None = None, **callbacks: Any):
        params: dict[str, Any] = {}
        if limit is not None:
            params["limit"] = int(limit)
        if before_id is not None:
            params["before_id"] = int(before_id)
        return self._call_method("routing.history", params, **callbacks)

    def set_global(
        self,
        strategy: dict[str, Any],
        manual: bool,
        *,
        expected_revision: int | None = None,
        **callbacks: Any,
    ):
        params: dict[str, Any] = {"strategy": strategy, "manual": bool(manual)}
        if expected_revision is not None:
            params["expected_revision"] = int(expected_revision)
        return self._call_method("routing.set_global", params, **callbacks)

    def upsert_rule(
        self,
        rule: dict[str, Any],
        *,
        expected_revision: int | None = None,
        **callbacks: Any,
    ):
        params: dict[str, Any] = {"rule": rule}
        if expected_revision is not None:
            params["expected_revision"] = int(expected_revision)
        return self._call_method("routing.upsert_rule", params, **callbacks)

    def remove_rule(
        self,
        rule_id: str,
        *,
        expected_revision: int | None = None,
        **callbacks: Any,
    ):
        params: dict[str, Any] = {"rule_id": str(rule_id)}
        if expected_revision is not None:
            params["expected_revision"] = int(expected_revision)
        return self._call_method("routing.remove_rule", params, **callbacks)

    def set_rule_enabled(
        self,
        rule_id: str,
        enabled: bool,
        *,
        expected_revision: int | None = None,
        **callbacks: Any,
    ):
        params: dict[str, Any] = {"rule_id": str(rule_id), "enabled": bool(enabled)}
        if expected_revision is not None:
            params["expected_revision"] = int(expected_revision)
        return self._call_method("routing.set_rule_enabled", params, **callbacks)

    def reorder_rules(
        self,
        ordered_rule_ids: list[str],
        *,
        expected_revision: int | None = None,
        **callbacks: Any,
    ):
        params: dict[str, Any] = {"ordered_rule_ids": [str(item) for item in ordered_rule_ids]}
        if expected_revision is not None:
            params["expected_revision"] = int(expected_revision)
        return self._call_method("routing.reorder_rules", params, **callbacks)

    def replace_rules(
        self,
        rules: list[dict[str, Any]],
        *,
        overwrite_user_rules: bool = False,
        expected_revision: int | None = None,
        **callbacks: Any,
    ):
        params: dict[str, Any] = {
            "rules": list(rules),
            "overwrite_user_rules": bool(overwrite_user_rules),
        }
        if expected_revision is not None:
            params["expected_revision"] = int(expected_revision)
        return self._call_method("routing.replace_rules", params, **callbacks)

    def set_settings(self, params: dict[str, Any], **callbacks: Any):
        return self._call_method("routing.set_settings", params, **callbacks)

    def set_service_mode(
        self,
        service_id: str,
        mode: str,
        *,
        strategy_id: str = "",
        sections: list[str] | None = None,
        expected_revision: int | None = None,
        **callbacks: Any,
    ):
        params: dict[str, Any] = {
            "service_id": str(service_id),
            "mode": str(mode),
            "strategy_id": str(strategy_id or ""),
            "sections": [str(item) for item in (sections or [])],
        }
        if expected_revision is not None:
            params["expected_revision"] = int(expected_revision)
        return self._call_method("routing.set_service_mode", params, **callbacks)

    def rollback_last_stable(
        self,
        *,
        expected_revision: int | None = None,
        **callbacks: Any,
    ):
        params: dict[str, Any] = {}
        if expected_revision is not None:
            params["expected_revision"] = int(expected_revision)
        return self._call_method("routing.rollback_last_stable", params, **callbacks)

    def check_start(self, params: dict[str, Any] | None = None, **callbacks: Any):
        return self._call_method("check.start", params or {}, **callbacks)

    def autoselect_start(self, params: dict[str, Any] | None = None, **callbacks: Any):
        return self._call_method("autoselect.start", params or {}, **callbacks)

    def autoselect_apply(self, params: dict[str, Any], **callbacks: Any):
        return self._call_method("autoselect.apply", params, **callbacks)

    def operation_get(self, operation_id: str, **callbacks: Any):
        return self._call_method(
            "operation.get", {"operation_id": str(operation_id)}, **callbacks
        )

    def operation_cancel(self, operation_id: str, **callbacks: Any):
        return self._call_method(
            "operation.cancel", {"operation_id": str(operation_id)}, **callbacks
        )

    def export_config(self, **callbacks: Any):
        return self._call_method("routing.export_config", {}, **callbacks)

    def import_preview(self, document: dict[str, Any], **callbacks: Any):
        return self._call_method("routing.import_preview", {"document": document}, **callbacks)

    def import_apply(
        self,
        document: dict[str, Any],
        *,
        expected_revision: int,
        overwrite_user_rules: bool = False,
        **callbacks: Any,
    ):
        params = {
            "document": document,
            "expected_revision": int(expected_revision),
            "overwrite_user_rules": bool(overwrite_user_rules),
        }
        return self._call_method("routing.import_apply", params, **callbacks)

    def catalog_export(self, **callbacks: Any):
        return self._call_method("catalog.export", {}, **callbacks)

    def catalog_import_preview(self, document: dict[str, Any], **callbacks: Any):
        return self._call_method("catalog.import_preview", {"document": document}, **callbacks)

    def catalog_import_apply(self, document: dict[str, Any], **callbacks: Any):
        return self._call_method("catalog.import_apply", {"document": document}, **callbacks)
