"""Optional Apple Touch Bar integration for Zapret-Zen (macOS, Intel MacBook Pro).

The Touch Bar is available only on a subset of Intel MacBook Pro models with a
physical Touch Bar. This module:

* detects real hardware/capability (model identifier, Intel architecture and
  documented AppKit classes) without private or undocumented APIs;
* exposes a small, testable state model and controller that only dispatches
  actions to the existing application callbacks;
* contains a minimal PyObjC backend using ``NSTouchBar``,
  ``NSTouchBarDelegate`` and ``NSCustomTouchBarItem``.

PyObjC is optional: when it is missing, AppKit classes are unavailable or the
host has no Touch Bar hardware, the integration stays disabled and the main
application continues normally.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from zapret_zen.services import platform_compat as platform

#: NSTouchBar was introduced in macOS 10.12.2. The application already requires
#: macOS 12+, but keeping the API baseline explicit makes the check honest.
MIN_TOUCHBAR_MACOS_VERSION: tuple[int, int, int] = (10, 12, 2)

#: Intel MacBook Pro model identifiers shipped with a physical Touch Bar.
#: This is deliberately a whitelist: Intel Macs without a Touch Bar
#: (MacBookPro13,1, MacBookPro14,1, older models, MacBook Air, desktops) and
#: Apple Silicon Macs (macos-arm64) must not initialize Touch Bar code.
TOUCH_BAR_MACBOOK_PRO_MODELS = frozenset(
    {
        "MacBookPro13,2",
        "MacBookPro13,3",
        "MacBookPro14,2",
        "MacBookPro14,3",
        "MacBookPro15,1",
        "MacBookPro15,2",
        "MacBookPro15,3",
        "MacBookPro15,4",
        "MacBookPro16,1",
        "MacBookPro16,2",
        "MacBookPro16,3",
        "MacBookPro16,4",
    }
)

#: Public reverse-DNS item identifiers for the custom Touch Bar items.
ITEM_STATUS = "com.peshkov.zapret-zen.touchbar.status"
ITEM_TOGGLE = "com.peshkov.zapret-zen.touchbar.toggle"
ITEM_CONNECTION = "com.peshkov.zapret-zen.touchbar.connection"
ITEM_SERVICES = "com.peshkov.zapret-zen.touchbar.services"
ITEM_OPEN = "com.peshkov.zapret-zen.touchbar.open"

TOUCHBAR_ENV = "ZAPRET_ZEN_TOUCHBAR"


@dataclass(frozen=True)
class TouchBarCapability:
    """Result of hardware/API capability detection."""

    available: bool
    code: str
    reason: str = ""
    hardware_model: str = ""
    arch: str = ""
    macos_version: str = ""
    pyobjc_available: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "code": self.code,
            "reason": self.reason,
            "hardware_model": self.hardware_model,
            "arch": self.arch,
            "macos_version": self.macos_version,
            "pyobjc_available": self.pyobjc_available,
        }


@dataclass(frozen=True)
class TouchBarState:
    """State shown on the Touch Bar; always derived from real app state."""

    state_key: str = "initializing"
    status_text: str = "Initializing..."
    connection_text: str = "Connecting..."
    services_text: str = "Services: -"
    toggle_title: str = "Start"
    toggle_enabled: bool = False
    open_text: str = "Open"
    error_text: str = ""


def _parse_version(value: str | None) -> tuple[int, int, int] | None:
    text = str(value or "").strip()
    if not text:
        return None
    numbers: list[int] = []
    for part in text.split(".")[:3]:
        digits = "".join(ch for ch in part if ch.isdigit())
        if not digits:
            return None
        numbers.append(int(digits))
    while len(numbers) < 3:
        numbers.append(0)
    return tuple(numbers[:3])  # type: ignore[return-value]


def _env_disabled(env: Mapping[str, str] | None) -> bool:
    values = os.environ if env is None else env
    raw = str(values.get(TOUCHBAR_ENV, "") or "").strip().lower()
    return raw in {"0", "false", "off", "no", "disable", "disabled"}


def load_touchbar_modules() -> tuple[Any, Any, Any | None]:
    """Import PyObjC AppKit/Foundation lazily; raises ImportError if absent."""
    import objc  # type: ignore[import-not-found]
    import AppKit  # type: ignore[import-not-found]

    try:
        import Foundation  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - AppKit re-exports NSObject on some builds
        Foundation = None
    return objc, AppKit, Foundation


def detect_touchbar_capability(
    *,
    platform_info: Any | None = None,
    hardware_model: str | None = None,
    macos_version: str | None = None,
    objc_module: Any | None = None,
    appkit_module: Any | None = None,
    foundation_module: Any | None = None,
    module_loader: Callable[[], tuple[Any, Any, Any | None]] | None = None,
    env: Mapping[str, str] | None = None,
) -> TouchBarCapability:
    """Detect whether Touch Bar integration should be initialized.

    The check is conservative: anything not positively identified as an Intel
    MacBook Pro with a physical Touch Bar is treated as unsupported. No error
    is surfaced to ordinary users in that case.
    """
    if _env_disabled(env):
        return TouchBarCapability(
            available=False,
            code="disabled_by_environment",
            reason=f"{TOUCHBAR_ENV} disables the Touch Bar integration",
        )

    info = platform_info if platform_info is not None else platform.platform_info()
    arch = str(getattr(info, "arch", "") or "")
    version = (
        str(macos_version).strip()
        if macos_version is not None
        else str(getattr(info, "version", "") or "").strip()
    )
    if str(getattr(info, "os_name", "") or "") != "macos":
        return TouchBarCapability(
            available=False,
            code="not_macos",
            reason="Touch Bar integration is macOS-only",
            arch=arch,
            macos_version=version,
        )

    if arch != "x86_64" or bool(getattr(info, "is_rosetta", False)):
        return TouchBarCapability(
            available=False,
            code="not_intel_mac",
            reason="Touch Bar integration targets Intel Macs only",
            arch=arch,
            macos_version=version,
        )

    parsed = _parse_version(version)
    if parsed is not None and parsed < MIN_TOUCHBAR_MACOS_VERSION:
        return TouchBarCapability(
            available=False,
            code="unsupported_macos_version",
            reason=(
                f"macOS {version} is older than "
                f"{'.'.join(str(part) for part in MIN_TOUCHBAR_MACOS_VERSION)}"
            ),
            arch=arch,
            macos_version=version,
        )

    model = (
        str(hardware_model).strip()
        if hardware_model is not None
        else platform.macos_hardware_model()
    )
    if model not in TOUCH_BAR_MACBOOK_PRO_MODELS:
        return TouchBarCapability(
            available=False,
            code="no_touchbar_hardware",
            reason=(
                f"Hardware model {model or 'unknown'} is not a Touch Bar MacBook Pro"
            ),
            hardware_model=model,
            arch=arch,
            macos_version=version,
        )

    if objc_module is not None and appkit_module is not None:
        objc_mod, appkit_mod, foundation_mod = (
            objc_module,
            appkit_module,
            foundation_module,
        )
    else:
        loader = module_loader or load_touchbar_modules
        try:
            loaded = loader()
        except Exception as error:  # noqa: BLE001 - PyObjC is optional
            return TouchBarCapability(
                available=False,
                code="pyobjc_unavailable",
                reason=f"PyObjC AppKit is not available: {error}",
                hardware_model=model,
                arch=arch,
                macos_version=version,
            )
        if not isinstance(loaded, tuple) or len(loaded) < 2:
            return TouchBarCapability(
                available=False,
                code="pyobjc_unavailable",
                reason="PyObjC loader returned an invalid module set",
                hardware_model=model,
                arch=arch,
                macos_version=version,
            )
        objc_mod = objc_module if objc_module is not None else loaded[0]
        appkit_mod = appkit_module if appkit_module is not None else loaded[1]
        foundation_mod = (
            foundation_module
            if foundation_module is not None
            else (loaded[2] if len(loaded) > 2 else None)
        )

    required = ("NSTouchBar", "NSCustomTouchBarItem", "NSButton", "NSTextField")
    missing = [name for name in required if getattr(appkit_mod, name, None) is None]
    if missing or not callable(getattr(objc_mod, "objc_object", None)):
        return TouchBarCapability(
            available=False,
            code="appkit_touchbar_unavailable",
            reason=(
                "AppKit Touch Bar classes are unavailable"
                + (f" (missing: {', '.join(missing)})" if missing else "")
            ),
            hardware_model=model,
            arch=arch,
            macos_version=version,
            pyobjc_available=True,
        )

    return TouchBarCapability(
        available=True,
        code="available",
        reason="Intel MacBook Pro Touch Bar hardware and AppKit API detected",
        hardware_model=model,
        arch=arch,
        macos_version=version,
        pyobjc_available=True,
    )


def _pick(language: str, ru: str, en: str) -> str:
    return ru if str(language or "").strip().lower().startswith("ru") else en


def _short_text(value: object, limit: int = 36) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def build_touchbar_state(
    *,
    ready: bool,
    toggle_in_progress: bool = False,
    loading_action: str = "",
    running_ids: Iterable[str] = (),
    active_ids: Iterable[str] = (),
    error_names: Iterable[str] = (),
    last_error: str = "",
    backend_attached: bool = True,
    language: str = "en",
) -> TouchBarState:
    """Derive the Touch Bar view model from the real application state.

    This is a pure function so state synchronization can be tested without Qt
    or AppKit. It mirrors the dashboard's precedence: busy -> error -> partial
    -> running -> stopped, without inventing success when the backend is
    missing or an action failed.
    """
    active_list = list(dict.fromkeys(str(item) for item in active_ids if str(item)))
    running_set = {str(item) for item in running_ids if str(item)}
    if active_list:
        running_count = sum(1 for item in active_list if item in running_set)
    else:
        running_count = len(running_set)
    any_running = running_count > 0
    fully_running = bool(active_list) and running_count == len(active_list)
    partially_running = any_running and not fully_running

    errors = [str(item).strip() for item in error_names if str(item).strip()]
    errors = list(dict.fromkeys(errors))
    error_text = _short_text(last_error) if str(last_error or "").strip() else ""
    has_error = bool(errors) and not fully_running and not partially_running

    if active_list:
        services_summary = _pick(
            language,
            f"Службы: {running_count}/{len(active_list)}",
            f"Services: {running_count}/{len(active_list)}",
        )
    else:
        services_summary = _pick(language, "Службы: нет", "Services: none")

    if not ready:
        state_key = "initializing"
    elif toggle_in_progress:
        state_key = "starting" if str(loading_action or "") == "connect" else "stopping"
    elif not backend_attached:
        state_key = "offline"
    elif error_text or has_error:
        state_key = "error"
    elif partially_running:
        state_key = "partial"
    elif fully_running:
        state_key = "running"
    else:
        state_key = "stopped"

    status_map = {
        "initializing": _pick(language, "Инициализация…", "Initializing…"),
        "offline": _pick(language, "Нет связи", "Offline"),
        "starting": _pick(language, "Запуск…", "Starting…"),
        "stopping": _pick(language, "Остановка…", "Stopping…"),
        "running": _pick(language, "Активен", "Active"),
        "partial": _pick(language, "Частично", "Partial"),
        "error": _pick(language, "Ошибка", "Error"),
        "stopped": _pick(language, "Остановлен", "Stopped"),
    }
    connection_map = {
        "initializing": _pick(language, "Подключение…", "Connecting…"),
        "offline": _pick(language, "Нет связи", "Offline"),
        "starting": _pick(language, "Подключение…", "Connecting…"),
        "stopping": _pick(language, "Отключение…", "Disconnecting…"),
        "running": _pick(language, "Подключено", "Connected"),
        "partial": _pick(language, "Подключено", "Connected"),
        "error": _pick(language, "Подключено", "Connected")
        if any_running
        else _pick(language, "Нет подключения", "Disconnected"),
        "stopped": _pick(language, "Нет подключения", "Disconnected"),
    }

    if errors:
        names = ", ".join(errors)
        services_text = _pick(language, f"Ошибка: {names}", f"Error: {names}")
    elif error_text:
        services_text = error_text
    else:
        services_text = services_summary
    services_text = _short_text(services_text, 40)

    if state_key in {"starting", "stopping"}:
        toggle_title = _pick(language, "Запуск…", "Starting…") if state_key == "starting" else _pick(
            language, "Остановка…", "Stopping…"
        )
    elif any_running:
        toggle_title = _pick(language, "Остановить", "Stop")
    else:
        toggle_title = _pick(language, "Запустить", "Start")

    toggle_enabled = bool(ready and backend_attached and not toggle_in_progress)

    return TouchBarState(
        state_key=state_key,
        status_text=status_map[state_key],
        connection_text=connection_map[state_key],
        services_text=services_text,
        toggle_title=toggle_title,
        toggle_enabled=toggle_enabled,
        open_text=_pick(language, "Открыть", "Open"),
        error_text=error_text or (", ".join(errors) if errors else ""),
    )


class TouchBarController:
    """Synchronizes app state with the Touch Bar backend.

    The controller owns no networking or process logic. Toggle/show requests
    are delegated to callbacks bound to the existing MainWindow actions, which
    already guard against duplicate operations. The controller adds its own
    pending-action guard for UI-level double taps.
    """

    def __init__(
        self,
        capability: TouchBarCapability,
        *,
        backend_factory: Callable[..., Any] | None = None,
        on_toggle: Callable[[], Any] | None = None,
        on_show: Callable[[], Any] | None = None,
        logger: Any = None,
    ) -> None:
        self.capability = capability
        self._backend_factory = backend_factory
        self._on_toggle = on_toggle
        self._on_show = on_show
        self._logger = logger
        self._backend: Any = None
        self._state = TouchBarState()
        self._started = False
        self._closed = False
        self._init_failed = False
        self._action_pending = False
        self.last_error = ""

    @property
    def started(self) -> bool:
        return self._started

    @property
    def state(self) -> TouchBarState:
        return self._state

    @property
    def backend(self) -> Any:
        return self._backend

    def _log(self, level: str, message: str, **context: Any) -> None:
        if self._logger is None:
            return
        try:
            self._logger.log(level, message, **context)
        except Exception:
            pass

    def start(
        self,
        *,
        window_provider: Callable[[], Any] | None = None,
    ) -> bool:
        if self._closed:
            return False
        if self._started:
            return True
        if not self.capability.available or self._init_failed:
            self._log(
                "info",
                "Touch Bar integration disabled",
                code=self.capability.code,
                reason=self.capability.reason,
            )
            return False
        factory = self._backend_factory or PyObjCTouchBarBackend
        try:
            backend = factory(
                controller=self,
                window_provider=window_provider,
                logger=self._logger,
            )
        except Exception as error:  # noqa: BLE001 - optional UI feature
            self._init_failed = True
            self.last_error = str(error)
            self._log(
                "info",
                "Touch Bar initialization failed; feature disabled",
                error=str(error),
            )
            return False
        if backend is None:
            self._init_failed = True
            return False
        self._backend = backend
        self._started = True
        self._apply_state()
        return True

    def update(self, state: TouchBarState) -> None:
        if self._closed:
            return
        self._state = state
        if state.toggle_enabled and self._action_pending:
            self._action_pending = False
        self._apply_state()

    def _apply_state(self) -> None:
        if not self._started or self._backend is None:
            return
        try:
            self._backend.apply_state(self._state)
        except Exception as error:  # noqa: BLE001 - never break the main UI
            self._disable_after_failure(error)

    def _disable_after_failure(self, error: Exception) -> None:
        self.last_error = str(error)
        self._log(
            "warning",
            "Touch Bar backend failed; integration disabled",
            error=str(error),
        )
        backend = self._backend
        self._backend = None
        self._started = False
        self._init_failed = True
        if backend is not None:
            try:
                backend.close()
            except Exception:
                pass

    def handle_toggle_request(self) -> None:
        if self._closed or not self._started or self._on_toggle is None:
            return
        if not self._state.toggle_enabled or self._action_pending:
            return
        self._action_pending = True
        try:
            self._on_toggle()
        except Exception as error:  # noqa: BLE001 - user action must not crash
            self.last_error = str(error)
            self._action_pending = False
            self._log("warning", "Touch Bar toggle action failed", error=str(error))
            return
        # If the callback did not transition the app to a busy state (for
        # example it refused because startup snapshot is not ready yet), allow
        # the next tap instead of blocking the button forever.
        if self._state.toggle_enabled:
            self._action_pending = False

    def handle_show_request(self) -> None:
        if self._closed or not self._started or self._on_show is None:
            return
        try:
            self._on_show()
        except Exception as error:  # noqa: BLE001 - user action must not crash
            self._log("warning", "Touch Bar open action failed", error=str(error))

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._started = False
        backend = self._backend
        self._backend = None
        if backend is not None:
            try:
                backend.close()
            except Exception as error:  # noqa: BLE001 - cleanup must not fail exit
                self._log("info", "Touch Bar cleanup failed", error=str(error))


class PyObjCTouchBarBackend:
    """Minimal AppKit Touch Bar backend built with documented PyObjC APIs.

    It uses ``NSTouchBar``, ``NSTouchBarDelegate`` methods,
    ``NSCustomTouchBarItem`` wrappers, ``NSTextField`` labels and
    ``NSButton`` controls attached to the Qt window's native ``NSWindow``.
    No private frameworks or undocumented selectors are used.
    """

    def __init__(
        self,
        *,
        controller: TouchBarController,
        window_provider: Callable[[], Any] | None = None,
        logger: Any = None,
        objc_module: Any | None = None,
        appkit_module: Any | None = None,
        foundation_module: Any | None = None,
    ) -> None:
        self._controller = controller
        self._window_provider = window_provider
        self._logger = logger
        self._state = TouchBarState()
        self._items: dict[str, Any] = {}
        self._status_label: Any = None
        self._toggle_button: Any = None
        self._connection_label: Any = None
        self._services_label: Any = None
        self._open_button: Any = None
        self._window: Any = None
        self._touch_bar: Any = None
        self._delegate: Any = None
        self._closed = False

        if objc_module is not None and appkit_module is not None:
            objc_mod, appkit_mod, foundation_mod = (
                objc_module,
                appkit_module,
                foundation_module,
            )
        else:
            objc_mod, appkit_mod, foundation_mod = load_touchbar_modules()
        self._objc = objc_mod
        self._appkit = appkit_mod
        self._foundation = foundation_mod
        self._build()

    def _log(self, level: str, message: str, **context: Any) -> None:
        if self._logger is None:
            return
        try:
            self._logger.log(level, message, **context)
        except Exception:
            pass

    def _build(self) -> None:
        appkit = self._appkit
        objc = self._objc
        base = getattr(appkit, "NSObject", None)
        if base is None and self._foundation is not None:
            base = getattr(self._foundation, "NSObject", None)
        if base is None:
            base = object
        owner = self

        class _TouchBarDelegate(base):  # type: ignore[valid-type, misc]
            def touchBar_makeItemForIdentifier_(self, touch_bar, identifier):
                return owner.make_item(str(identifier))

            def touchBarTogglePressed_(self, sender):
                owner._handle_toggle()

            def touchBarOpenPressed_(self, sender):
                owner._handle_show()

        alloc = getattr(_TouchBarDelegate, "alloc", None)
        if callable(alloc):
            self._delegate = alloc().init()
        else:
            self._delegate = _TouchBarDelegate()

        touch_bar_cls = getattr(appkit, "NSTouchBar", None)
        if touch_bar_cls is None:
            raise RuntimeError("AppKit.NSTouchBar is unavailable")
        touch_bar = touch_bar_cls.alloc().init()
        touch_bar.setDelegate_(self._delegate)
        identifiers = [
            ITEM_STATUS,
            ITEM_TOGGLE,
            ITEM_CONNECTION,
            ITEM_SERVICES,
        ]
        flexible = getattr(appkit, "NSTouchBarItemIdentifierFlexibleSpace", None)
        if flexible is not None:
            identifiers.append(flexible)
        identifiers.append(ITEM_OPEN)
        touch_bar.setDefaultItemIdentifiers_(identifiers)
        if hasattr(touch_bar, "setPrincipalItemIdentifier_"):
            try:
                touch_bar.setPrincipalItemIdentifier_(ITEM_STATUS)
            except Exception:
                pass
        self._touch_bar = touch_bar

        window = self._resolve_window()
        if window is None:
            raise RuntimeError("Native NSWindow is unavailable for the Touch Bar")
        setter = getattr(window, "setTouchBar_", None)
        if not callable(setter):
            raise RuntimeError("NSWindow does not support setTouchBar_")
        setter(touch_bar)
        self._window = window
        self._log(
            "info",
            "Touch Bar attached to native window",
            identifiers=len(identifiers),
        )

    def _resolve_window(self) -> Any:
        provider = self._window_provider
        raw = None
        if provider is not None:
            try:
                raw = provider()
            except Exception as error:  # noqa: BLE001 - fall back to NSApplication
                self._log(
                    "warning",
                    "Touch Bar window provider failed; falling back to NSApplication",
                    error=str(error),
                )
                raw = None
        if raw is not None:
            if isinstance(raw, int):
                try:
                    native_view = self._objc.objc_object(c_void_p=raw)
                except Exception:
                    native_view = None
                if native_view is not None:
                    window_fn = getattr(native_view, "window", None)
                    if callable(window_fn):
                        try:
                            window = window_fn()
                        except Exception:
                            window = None
                        if window is not None:
                            return window
            elif callable(getattr(raw, "setTouchBar_", None)):
                return raw
        app_cls = getattr(self._appkit, "NSApplication", None)
        if app_cls is not None:
            shared = getattr(app_cls, "sharedApplication", None)
            if callable(shared):
                try:
                    app = shared()
                except Exception:
                    app = None
                if app is not None:
                    for name in ("keyWindow", "mainWindow"):
                        getter = getattr(app, name, None)
                        if callable(getter):
                            try:
                                window = getter()
                            except Exception:
                                window = None
                            if window is not None:
                                return window
        return None

    def _make_label(self, text: str) -> Any:
        field_cls = getattr(self._appkit, "NSTextField", None)
        if field_cls is None:
            raise RuntimeError("AppKit.NSTextField is unavailable")
        label = field_cls.labelWithString_(str(text))
        font_cls = getattr(self._appkit, "NSFont", None)
        if font_cls is not None and hasattr(font_cls, "systemFontOfSize_"):
            try:
                label.setFont_(font_cls.systemFontOfSize_(13.0))
            except Exception:
                pass
        return label

    def _make_button(self, title: str, action_selector: bytes) -> Any:
        button_cls = getattr(self._appkit, "NSButton", None)
        if button_cls is None:
            raise RuntimeError("AppKit.NSButton is unavailable")
        return button_cls.buttonWithTitle_target_action_(
            str(title), self._delegate, action_selector
        )

    def _status_color(self, state_key: str) -> Any:
        appkit = self._appkit
        color_cls = getattr(appkit, "NSColor", None)
        if color_cls is None:
            return None
        mapping = {
            "running": "systemGreenColor",
            "partial": "systemOrangeColor",
            "starting": "systemOrangeColor",
            "stopping": "systemOrangeColor",
            "error": "systemRedColor",
            "initializing": "secondaryLabelColor",
            "offline": "secondaryLabelColor",
            "stopped": "labelColor",
        }
        method_name = mapping.get(str(state_key), "labelColor")
        method = getattr(color_cls, method_name, None)
        if not callable(method):
            return None
        try:
            return method()
        except Exception:
            return None

    def make_item(self, identifier: str) -> Any:
        if self._closed:
            return None
        cached = self._items.get(identifier)
        if cached is not None:
            return cached
        custom_cls = getattr(self._appkit, "NSCustomTouchBarItem", None)
        if custom_cls is None:
            raise RuntimeError("AppKit.NSCustomTouchBarItem is unavailable")
        if identifier not in {
            ITEM_STATUS,
            ITEM_TOGGLE,
            ITEM_CONNECTION,
            ITEM_SERVICES,
            ITEM_OPEN,
        }:
            # System identifiers (for example flexible space) are provided by
            # AppKit; unknown custom identifiers are ignored.
            return None
        item = custom_cls.alloc().initWithIdentifier_(identifier)
        if identifier == ITEM_STATUS:
            label = self._make_label(self._state.status_text)
            self._apply_label_color(label)
            item.setView_(label)
            self._status_label = label
        elif identifier == ITEM_TOGGLE:
            button = self._make_button(
                self._state.toggle_title, b"touchBarTogglePressed:"
            )
            try:
                button.setEnabled_(bool(self._state.toggle_enabled))
            except Exception:
                pass
            item.setView_(button)
            self._toggle_button = button
        elif identifier == ITEM_CONNECTION:
            label = self._make_label(self._state.connection_text)
            item.setView_(label)
            self._connection_label = label
        elif identifier == ITEM_SERVICES:
            label = self._make_label(self._state.services_text)
            item.setView_(label)
            self._services_label = label
        elif identifier == ITEM_OPEN:
            button = self._make_button(self._state.open_text, b"touchBarOpenPressed:")
            item.setView_(button)
            self._open_button = button
        self._items[identifier] = item
        return item

    def _apply_label_color(self, label: Any) -> None:
        color = self._status_color(self._state.state_key)
        if color is None:
            return
        setter = getattr(label, "setTextColor_", None)
        if callable(setter):
            try:
                setter(color)
            except Exception:
                pass

    def apply_state(self, state: TouchBarState) -> None:
        if self._closed:
            return
        self._state = state
        if self._status_label is not None:
            setter = getattr(self._status_label, "setStringValue_", None)
            if callable(setter):
                setter(str(state.status_text))
            self._apply_label_color(self._status_label)
        if self._connection_label is not None:
            setter = getattr(self._connection_label, "setStringValue_", None)
            if callable(setter):
                setter(str(state.connection_text))
        if self._services_label is not None:
            setter = getattr(self._services_label, "setStringValue_", None)
            if callable(setter):
                setter(str(state.services_text))
        if self._toggle_button is not None:
            title_setter = getattr(self._toggle_button, "setTitle_", None)
            if callable(title_setter):
                title_setter(str(state.toggle_title))
            enabled_setter = getattr(self._toggle_button, "setEnabled_", None)
            if callable(enabled_setter):
                enabled_setter(bool(state.toggle_enabled))
        if self._open_button is not None:
            title_setter = getattr(self._open_button, "setTitle_", None)
            if callable(title_setter):
                title_setter(str(state.open_text))

    def _handle_toggle(self) -> None:
        try:
            self._controller.handle_toggle_request()
        except Exception as error:  # noqa: BLE001 - ObjC callback boundary
            self._log("warning", "Touch Bar toggle callback failed", error=str(error))

    def _handle_show(self) -> None:
        try:
            self._controller.handle_show_request()
        except Exception as error:  # noqa: BLE001 - ObjC callback boundary
            self._log("warning", "Touch Bar open callback failed", error=str(error))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        window = self._window
        if window is not None:
            setter = getattr(window, "setTouchBar_", None)
            if callable(setter):
                try:
                    setter(None)
                except Exception:
                    pass
        touch_bar = self._touch_bar
        if touch_bar is not None:
            setter = getattr(touch_bar, "setDelegate_", None)
            if callable(setter):
                try:
                    setter(None)
                except Exception:
                    pass
        self._items.clear()
        self._status_label = None
        self._toggle_button = None
        self._connection_label = None
        self._services_label = None
        self._open_button = None
        self._touch_bar = None
        self._delegate = None
        self._window = None
