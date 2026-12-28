"""Discord Rich Presence client using pypresence.

The presence is published as a WATCHING activity ("Watching Zapret Zen")
instead of PLAYING.  Presence updates use the existing long-lived RPC
connection lifecycle: connect, refresh periodically, reconnect on failure,
and close when disabled.

Discord only shows one activity per user and can replace or be replaced by
another client's presence (including Discord's own game detection).  This
service therefore treats update failures as recoverable, reconnects with a
capped backoff, and never attempts to disable or alter Discord's game
detection.
"""

from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)

APP_ID = "1539264958054006825"
RPC_NAME = "Zapret Zen"
RPC_DETAIL = RPC_NAME
RPC_STATE = "Использует для обхода блокировок"
RPC_BUTTON_URL = "https://zapret-zen.neocities.org/"
WATCHING_STATE = "WATCHING"
_REFRESH_SECONDS = 15.0


def _activity_type():
    """Return pypresence's WATCHING activity type when available."""
    try:
        from pypresence.types import ActivityType
    except Exception:
        try:
            from pypresence import ActivityType  # type: ignore[attr-defined]
        except Exception:
            return None
    return getattr(ActivityType, "WATCHING", None)


class DiscordRPCService:
    def __init__(self) -> None:
        self._detail = RPC_DETAIL
        self._state = RPC_STATE
        self._running = False
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._update_event = threading.Event()
        self._lock = threading.Lock()
        self._last_presence: tuple[str, str] | None = None
        self._consecutive_failures = 0

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def last_presence(self) -> tuple[str, str] | None:
        with self._lock:
            return self._last_presence

    def configure(self, enabled: bool) -> None:
        if enabled and not self._running:
            self.start()
        elif not enabled and self._running:
            self.stop()

    def set_state(self, state: str) -> None:
        """Update the published application state without reconnecting."""
        value = str(state or "").strip()
        with self._lock:
            if value == self._state:
                return
            self._state = value
        self._update_event.set()

    def start(self) -> None:
        if self._running:
            return
        self._stop_event = threading.Event()
        self._update_event = threading.Event()
        self._consecutive_failures = 0
        self._running = True
        self._thread = threading.Thread(
            target=self._run, args=(self._stop_event,),
            daemon=True, name="discord-rpc",
        )
        self._thread.start()
        logger.info("Discord RPC: started")

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._stop_event.set()
        self._update_event.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            # Bounded wait so the UI thread is never blocked by a slow socket.
            thread.join(timeout=0.2)
        with self._lock:
            self._last_presence = None
        logger.info("Discord RPC: stopped")

    def _connect(self):
        import pypresence
        rpc = pypresence.Presence(APP_ID)
        rpc.connect()
        return rpc

    def _update_kwargs(self) -> dict:
        state = self.state
        return {
            "details": self._detail,
            "state": state or None,
            "large_image": "ds_icon",
            "large_text": RPC_NAME,
            "buttons": [
                {"label": "Подробнее", "url": RPC_BUTTON_URL},
            ],
        }

    def _set_activity(self, rpc, detail: str | None = None, state: str | None = None) -> bool:
        kwargs = self._update_kwargs()
        if detail is not None:
            kwargs["details"] = detail
        if state is not None:
            kwargs["state"] = state or None
        activity_type = _activity_type()
        if activity_type is not None:
            kwargs["activity_type"] = activity_type
        try:
            rpc.update(**kwargs)
        except TypeError:
            # Older pypresence releases do not accept activity_type.  Keep the
            # connection working, but still use the preferred call whenever
            # supported.
            kwargs.pop("activity_type", None)
            try:
                rpc.update(**kwargs)
            except Exception as exc:
                logger.warning("Discord RPC: set_activity failed: %s", exc)
                return False
        except Exception as exc:
            logger.warning("Discord RPC: set_activity failed: %s", exc)
            return False
        with self._lock:
            self._last_presence = (str(kwargs.get("details") or ""), str(kwargs.get("state") or ""))
        logger.info(
            "Discord RPC: presence set (type=%s detail=%s state=%s)",
            WATCHING_STATE if activity_type is not None else "PLAYING",
            kwargs.get("details"),
            kwargs.get("state") or "",
        )
        return True

    def _close(self, rpc) -> None:
        if rpc is not None:
            try:
                rpc.close()
            except Exception:
                pass

    def _backoff_seconds(self) -> float:
        delay = min(30.0, 3.0 * (2 ** min(self._consecutive_failures, 4)))
        return max(3.0, delay)

    def _run(self, stop: threading.Event) -> None:
        rpc = None
        while self._running and not stop.is_set():
            try:
                self._close(rpc)
                rpc = self._connect()
                if stop.is_set() or not self._running:
                    break
                self._consecutive_failures = 0
                logger.info("Discord RPC: connected")
                if not self._set_activity(rpc):
                    self._consecutive_failures += 1
                    self._wait_refresh(stop, timeout=self._backoff_seconds())
                    continue
                while self._running and not stop.is_set():
                    self._update_event.clear()
                    # Wait either for a state change or periodic refresh.
                    self._update_event.wait(timeout=_REFRESH_SECONDS)
                    if not self._running or stop.is_set():
                        break
                    if not self._set_activity(rpc):
                        self._consecutive_failures += 1
                        logger.info("Discord RPC: reconnecting...")
                        break
                if self._running and not stop.is_set():
                    # The inner loop ended because Discord dropped or rejected
                    # the presence; back off and reconnect instead of exiting.
                    self._wait_refresh(stop, timeout=self._backoff_seconds())
            except Exception as exc:
                self._consecutive_failures += 1
                logger.warning("Discord RPC: %s", exc)
                self._wait_refresh(stop, timeout=self._backoff_seconds())
            finally:
                self._close(rpc)
                rpc = None

    def _wait_refresh(self, stop: threading.Event, *, timeout: float) -> None:
        deadline = timeout
        step = 0.25
        elapsed = 0.0
        while elapsed < deadline and self._running and not stop.is_set():
            stop.wait(timeout=min(step, deadline - elapsed))
            elapsed += step
