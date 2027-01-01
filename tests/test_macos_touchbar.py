"""Optional macOS Touch Bar integration: detection, state, actions and fallback."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen.services import macos_touchbar, platform_compat  # noqa: E402


class _Log:
    def __init__(self) -> None:
        self.entries: list[tuple[str, str, dict]] = []

    def log(self, level: str, message: str, **context) -> None:
        self.entries.append((level, message, context))


def _intel_info() -> SimpleNamespace:
    return SimpleNamespace(
        os_name="macos",
        system="Darwin",
        identifier="macos-x86_64",
        arch="x86_64",
        process_arch="x86_64",
        python_arch="x86_64",
        is_rosetta=False,
        version="13.6",
        supported=True,
    )


def _arm_info() -> SimpleNamespace:
    return SimpleNamespace(
        os_name="macos",
        system="Darwin",
        identifier="macos-arm64",
        arch="arm64",
        process_arch="arm64",
        python_arch="arm64",
        is_rosetta=False,
        version="14.5",
        supported=True,
    )


class _AllocMixin:
    @classmethod
    def alloc(cls):
        return object.__new__(cls)


class _FakeTouchBar(_AllocMixin):
    def init(self):
        self.delegate = None
        self.default_identifiers: list[str] = []
        self.principal_identifier = None
        return self

    def setDelegate_(self, delegate) -> None:
        self.delegate = delegate

    def setDefaultItemIdentifiers_(self, identifiers) -> None:
        self.default_identifiers = list(identifiers)

    def setPrincipalItemIdentifier_(self, identifier) -> None:
        self.principal_identifier = identifier


class _FakeCustomItem(_AllocMixin):
    def initWithIdentifier_(self, identifier):
        self.identifier = str(identifier)
        self.view = None
        return self

    def setView_(self, view) -> None:
        self.view = view


class _FakeTextField:
    def __init__(self, text: str) -> None:
        self.text = str(text)
        self.color = None
        self.font = None

    @classmethod
    def labelWithString_(cls, text):
        return cls(text)

    def setStringValue_(self, text) -> None:
        self.text = str(text)

    def setTextColor_(self, color) -> None:
        self.color = color

    def setFont_(self, font) -> None:
        self.font = font


class _FakeButton:
    def __init__(self, title: str, target, action) -> None:
        self.title = str(title)
        self.target = target
        self.action = action
        self.enabled = True

    @classmethod
    def buttonWithTitle_target_action_(cls, title, target, action):
        return cls(title, target, action)

    def setTitle_(self, title) -> None:
        self.title = str(title)

    def setEnabled_(self, enabled) -> None:
        self.enabled = bool(enabled)


class _FakeFont:
    @staticmethod
    def systemFontOfSize_(size):
        return ("font", size)


class _FakeColor:
    @staticmethod
    def labelColor():
        return "label"

    @staticmethod
    def secondaryLabelColor():
        return "secondary"

    @staticmethod
    def systemGreenColor():
        return "green"

    @staticmethod
    def systemOrangeColor():
        return "orange"

    @staticmethod
    def systemRedColor():
        return "red"


class _FakeWindow:
    def __init__(self) -> None:
        self.touch_bar = None
        self.calls: list[object] = []

    def setTouchBar_(self, touch_bar) -> None:
        self.touch_bar = touch_bar
        self.calls.append(touch_bar)


class _FakeNativeView:
    def __init__(self, window: _FakeWindow) -> None:
        self._window = window

    def window(self):
        return self._window


class _FakeNSObject:
    pass


class _FakeApplication:
    def __init__(self, window: _FakeWindow) -> None:
        self._window = window

    def keyWindow(self):
        return self._window

    def mainWindow(self):
        return None


def _fake_appkit(window: _FakeWindow | None = None) -> SimpleNamespace:
    window = window or _FakeWindow()

    class NSApplication:
        @classmethod
        def sharedApplication(cls):
            return _FakeApplication(window)

    return SimpleNamespace(
        NSObject=_FakeNSObject,
        NSTouchBar=_FakeTouchBar,
        NSCustomTouchBarItem=_FakeCustomItem,
        NSTextField=_FakeTextField,
        NSButton=_FakeButton,
        NSFont=_FakeFont,
        NSColor=_FakeColor,
        NSApplication=NSApplication,
        NSTouchBarItemIdentifierFlexibleSpace="flex-space",
        _window=window,
    )


def _fake_objc(view: _FakeNativeView):
    return SimpleNamespace(objc_object=lambda *, c_void_p=None: view)


class CapabilityDetectionTests(unittest.TestCase):
    def setUp(self) -> None:
        # Packaging/CI smoke tests set ZAPRET_ZEN_TOUCHBAR=0 for the running
        # application; capability tests must not inherit that process override.
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(macos_touchbar.TOUCHBAR_ENV, None)

    def test_touchbar_detected_on_supported_intel_macbook_pro(self) -> None:
        appkit = _fake_appkit()
        objc = _fake_objc(_FakeNativeView(_FakeWindow()))
        capability = macos_touchbar.detect_touchbar_capability(
            platform_info=_intel_info(),
            hardware_model="MacBookPro14,3",
            objc_module=objc,
            appkit_module=appkit,
        )
        self.assertTrue(capability.available)
        self.assertEqual(capability.code, "available")
        self.assertTrue(capability.pyobjc_available)
        self.assertEqual(capability.hardware_model, "MacBookPro14,3")

    def test_non_macos_is_unavailable(self) -> None:
        linux = SimpleNamespace(
            os_name="linux",
            arch="x86_64",
            is_rosetta=False,
            version="",
        )
        capability = macos_touchbar.detect_touchbar_capability(
            platform_info=linux,
            hardware_model="MacBookPro14,3",
        )
        self.assertFalse(capability.available)
        self.assertEqual(capability.code, "not_macos")

    def test_apple_silicon_is_unavailable(self) -> None:
        capability = macos_touchbar.detect_touchbar_capability(
            platform_info=_arm_info(),
            hardware_model="MacBookPro14,3",
        )
        self.assertFalse(capability.available)
        self.assertEqual(capability.code, "not_intel_mac")

    def test_intel_under_rosetta_is_unavailable(self) -> None:
        info = _intel_info()
        info.is_rosetta = True
        capability = macos_touchbar.detect_touchbar_capability(
            platform_info=info,
            hardware_model="MacBookPro14,3",
        )
        self.assertFalse(capability.available)
        self.assertEqual(capability.code, "not_intel_mac")

    def test_intel_mac_without_touchbar_is_unavailable(self) -> None:
        capability = macos_touchbar.detect_touchbar_capability(
            platform_info=_intel_info(),
            hardware_model="MacBookPro14,1",
        )
        self.assertFalse(capability.available)
        self.assertEqual(capability.code, "no_touchbar_hardware")
        self.assertEqual(capability.hardware_model, "MacBookPro14,1")

    def test_unknown_hardware_is_unavailable(self) -> None:
        capability = macos_touchbar.detect_touchbar_capability(
            platform_info=_intel_info(),
            hardware_model="",
        )
        self.assertFalse(capability.available)
        self.assertEqual(capability.code, "no_touchbar_hardware")

    def test_missing_pyobjc_is_unavailable_without_error(self) -> None:
        def failing_loader():
            raise ImportError("No module named 'objc'")

        capability = macos_touchbar.detect_touchbar_capability(
            platform_info=_intel_info(),
            hardware_model="MacBookPro14,3",
            module_loader=failing_loader,
        )
        self.assertFalse(capability.available)
        self.assertEqual(capability.code, "pyobjc_unavailable")
        self.assertIn("objc", capability.reason)

    def test_missing_appkit_touchbar_class_is_unavailable(self) -> None:
        appkit = SimpleNamespace(NSButton=_FakeButton, NSTextField=_FakeTextField)
        objc = _fake_objc(_FakeNativeView(_FakeWindow()))
        capability = macos_touchbar.detect_touchbar_capability(
            platform_info=_intel_info(),
            hardware_model="MacBookPro14,3",
            objc_module=objc,
            appkit_module=appkit,
        )
        self.assertFalse(capability.available)
        self.assertEqual(capability.code, "appkit_touchbar_unavailable")
        self.assertIn("NSTouchBar", capability.reason)

    def test_environment_can_disable_touchbar(self) -> None:
        for value in ("0", "false", "off", "no", "disable", "disabled", " FALSE "):
            with self.subTest(value=value):
                capability = macos_touchbar.detect_touchbar_capability(
                    platform_info=_intel_info(),
                    hardware_model="MacBookPro14,3",
                    env={"ZAPRET_ZEN_TOUCHBAR": value},
                )
                self.assertFalse(capability.available)
                self.assertEqual(capability.code, "disabled_by_environment")

    def test_explicit_enable_environment_still_requires_real_hardware(self) -> None:
        capability = macos_touchbar.detect_touchbar_capability(
            platform_info=_intel_info(),
            hardware_model="MacBookPro14,3",
            objc_module=_fake_objc(_FakeNativeView(_FakeWindow())),
            appkit_module=_fake_appkit(),
            env={"ZAPRET_ZEN_TOUCHBAR": "1"},
        )
        self.assertTrue(capability.available)
        self.assertEqual(capability.code, "available")

    def test_old_macos_version_is_unavailable(self) -> None:
        capability = macos_touchbar.detect_touchbar_capability(
            platform_info=_intel_info(),
            hardware_model="MacBookPro14,3",
            macos_version="10.11.6",
        )
        self.assertFalse(capability.available)
        self.assertEqual(capability.code, "unsupported_macos_version")

    def test_hardware_model_reads_hw_model_through_platform(self) -> None:
        with mock.patch.object(platform_compat, "IS_MACOS", True):
            self.assertEqual(
                platform_compat.macos_hardware_model(
                    sysctl_reader=lambda name: "MacBookPro15,2" if name == "hw.model" else ""
                ),
                "MacBookPro15,2",
            )
        with mock.patch.object(platform_compat, "IS_MACOS", False):
            self.assertEqual(platform_compat.macos_hardware_model(), "")


class TouchBarStateTests(unittest.TestCase):
    def test_application_startup_reports_initializing(self) -> None:
        state = macos_touchbar.build_touchbar_state(
            ready=False,
            active_ids=["zapret", "tg-ws-proxy"],
            language="en",
        )
        self.assertEqual(state.state_key, "initializing")
        self.assertEqual(state.status_text, "Initializing…")
        self.assertEqual(state.connection_text, "Connecting…")
        self.assertFalse(state.toggle_enabled)

    def test_stopped_core_shows_start_control(self) -> None:
        state = macos_touchbar.build_touchbar_state(
            ready=True,
            active_ids=["zapret", "tg-ws-proxy"],
            running_ids=[],
            language="en",
        )
        self.assertEqual(state.state_key, "stopped")
        self.assertEqual(state.status_text, "Stopped")
        self.assertEqual(state.connection_text, "Disconnected")
        self.assertEqual(state.services_text, "Services: 0/2")
        self.assertEqual(state.toggle_title, "Start")
        self.assertTrue(state.toggle_enabled)

    def test_running_core_shows_stop_control_and_service_count(self) -> None:
        state = macos_touchbar.build_touchbar_state(
            ready=True,
            active_ids=["zapret", "tg-ws-proxy"],
            running_ids=["zapret", "tg-ws-proxy"],
            language="en",
        )
        self.assertEqual(state.state_key, "running")
        self.assertEqual(state.status_text, "Active")
        self.assertEqual(state.connection_text, "Connected")
        self.assertEqual(state.services_text, "Services: 2/2")
        self.assertEqual(state.toggle_title, "Stop")
        self.assertTrue(state.toggle_enabled)

    def test_starting_core_updates_state_and_disables_toggle(self) -> None:
        state = macos_touchbar.build_touchbar_state(
            ready=True,
            toggle_in_progress=True,
            loading_action="connect",
            active_ids=["zapret"],
            running_ids=[],
            language="en",
        )
        self.assertEqual(state.state_key, "starting")
        self.assertEqual(state.status_text, "Starting…")
        self.assertEqual(state.connection_text, "Connecting…")
        self.assertFalse(state.toggle_enabled)

    def test_stopping_core_updates_state_and_disables_toggle(self) -> None:
        state = macos_touchbar.build_touchbar_state(
            ready=True,
            toggle_in_progress=True,
            loading_action="disconnect",
            active_ids=["zapret"],
            running_ids=["zapret"],
            language="en",
        )
        self.assertEqual(state.state_key, "stopping")
        self.assertEqual(state.status_text, "Stopping…")
        self.assertEqual(state.connection_text, "Disconnecting…")
        self.assertFalse(state.toggle_enabled)

    def test_partial_running_reflects_service_and_keeps_stop(self) -> None:
        state = macos_touchbar.build_touchbar_state(
            ready=True,
            active_ids=["zapret", "tg-ws-proxy"],
            running_ids=["zapret"],
            language="en",
        )
        self.assertEqual(state.state_key, "partial")
        self.assertEqual(state.services_text, "Services: 1/2")
        self.assertEqual(state.toggle_title, "Stop")

    def test_component_error_is_reflected(self) -> None:
        state = macos_touchbar.build_touchbar_state(
            ready=True,
            active_ids=["zapret"],
            running_ids=[],
            error_names=["Zapret"],
            language="en",
        )
        self.assertEqual(state.state_key, "error")
        self.assertEqual(state.status_text, "Error")
        self.assertEqual(state.services_text, "Error: Zapret")
        self.assertTrue(state.toggle_enabled)

    def test_backend_action_error_is_reflected(self) -> None:
        state = macos_touchbar.build_touchbar_state(
            ready=True,
            active_ids=["zapret"],
            running_ids=[],
            last_error="permission denied",
            language="en",
        )
        self.assertEqual(state.state_key, "error")
        self.assertEqual(state.services_text, "permission denied")

    def test_missing_backend_is_offline_and_disables_toggle(self) -> None:
        state = macos_touchbar.build_touchbar_state(
            ready=True,
            backend_attached=False,
            active_ids=["zapret"],
            language="en",
        )
        self.assertEqual(state.state_key, "offline")
        self.assertFalse(state.toggle_enabled)

    def test_russian_localization(self) -> None:
        state = macos_touchbar.build_touchbar_state(
            ready=True,
            active_ids=["zapret"],
            running_ids=["zapret"],
            language="ru",
        )
        self.assertEqual(state.status_text, "Активен")
        self.assertEqual(state.connection_text, "Подключено")
        self.assertEqual(state.services_text, "Службы: 1/1")
        self.assertEqual(state.toggle_title, "Остановить")
        self.assertEqual(state.open_text, "Открыть")


class _FakeBackend:
    def __init__(self, *, controller, window_provider=None, logger=None) -> None:
        self.controller = controller
        self.window_provider = window_provider
        self.logger = logger
        self.states: list[macos_touchbar.TouchBarState] = []
        self.closed = 0
        self.fail_apply = False

    def apply_state(self, state: macos_touchbar.TouchBarState) -> None:
        if self.fail_apply:
            raise RuntimeError("apply failed")
        self.states.append(state)

    def close(self) -> None:
        self.closed += 1


class TouchBarControllerTests(unittest.TestCase):
    def _available(self) -> macos_touchbar.TouchBarCapability:
        return macos_touchbar.TouchBarCapability(
            available=True,
            code="available",
            hardware_model="MacBookPro14,3",
        )

    def test_unavailable_hardware_does_not_initialize_backend(self) -> None:
        created: list[object] = []

        def factory(**kwargs):
            created.append(kwargs)
            return _FakeBackend(**kwargs)

        controller = macos_touchbar.TouchBarController(
            macos_touchbar.TouchBarCapability(False, "no_touchbar_hardware"),
            backend_factory=factory,
        )
        self.assertFalse(controller.start(window_provider=lambda: 1))
        self.assertEqual(created, [])
        self.assertFalse(controller.started)

    def test_start_initializes_backend_and_syncs_updates(self) -> None:
        log = _Log()
        created: list[_FakeBackend] = []

        def factory(*, controller, window_provider=None, logger=None):
            backend = _FakeBackend(
                controller=controller,
                window_provider=window_provider,
                logger=logger,
            )
            created.append(backend)
            return backend

        controller = macos_touchbar.TouchBarController(
            self._available(),
            backend_factory=factory,
            logger=log,
        )
        self.assertTrue(controller.start(window_provider=lambda: 42))
        self.assertTrue(controller.started)
        self.assertEqual(len(created), 1)
        self.assertEqual(len(created[0].states), 1)
        state = macos_touchbar.build_touchbar_state(
            ready=True, active_ids=["zapret"], running_ids=["zapret"]
        )
        controller.update(state)
        self.assertIs(created[0].states[-1], state)
        self.assertIs(controller.state, state)

    def test_action_dispatch_and_duplicate_guard(self) -> None:
        created: list[_FakeBackend] = []
        calls: list[str] = []

        def factory(*, controller, window_provider=None, logger=None):
            backend = _FakeBackend(controller=controller)
            created.append(backend)
            return backend

        def toggle() -> None:
            calls.append("toggle")
            controller.update(
                macos_touchbar.build_touchbar_state(
                    ready=True,
                    active_ids=["zapret"],
                    running_ids=[],
                    toggle_in_progress=True,
                    loading_action="connect",
                )
            )

        controller = macos_touchbar.TouchBarController(
            self._available(),
            backend_factory=factory,
            on_toggle=toggle,
            on_show=lambda: calls.append("show"),
        )
        controller.start(window_provider=lambda: 1)
        controller.update(
            macos_touchbar.build_touchbar_state(
                ready=True, active_ids=["zapret"], running_ids=[]
            )
        )
        controller.handle_toggle_request()
        controller.handle_toggle_request()
        self.assertEqual(calls, ["toggle"])
        controller.handle_show_request()
        self.assertEqual(calls, ["toggle", "show"])
        # Operation finishes and the control becomes enabled -> next tap works.
        controller.update(
            macos_touchbar.build_touchbar_state(
                ready=True, active_ids=["zapret"], running_ids=["zapret"]
            )
        )
        controller.handle_toggle_request()
        self.assertEqual(calls.count("toggle"), 2)

    def test_callback_exception_is_logged_not_raised(self) -> None:
        log = _Log()
        controller = macos_touchbar.TouchBarController(
            self._available(),
            backend_factory=lambda **kwargs: _FakeBackend(**kwargs),
            on_toggle=lambda: (_ for _ in ()).throw(RuntimeError("toggle boom")),
            on_show=lambda: (_ for _ in ()).throw(RuntimeError("show boom")),
            logger=log,
        )
        controller.start(window_provider=lambda: 1)
        controller.update(
            macos_touchbar.build_touchbar_state(
                ready=True, active_ids=["zapret"], running_ids=[]
            )
        )
        controller.handle_toggle_request()
        controller.handle_show_request()
        self.assertTrue(any("toggle boom" in str(entry[2]) for entry in log.entries))
        self.assertTrue(any("show boom" in str(entry[2]) for entry in log.entries))
        # A failed callback must not block the next attempt.
        self.assertFalse(controller._action_pending)

    def test_factory_failure_degrades_gracefully(self) -> None:
        log = _Log()
        calls = 0

        def failing_factory(**kwargs):
            nonlocal calls
            calls += 1
            raise RuntimeError("AppKit missing")

        controller = macos_touchbar.TouchBarController(
            self._available(),
            backend_factory=failing_factory,
            logger=log,
        )
        self.assertFalse(controller.start(window_provider=lambda: 1))
        self.assertFalse(controller.start(window_provider=lambda: 1))
        self.assertEqual(calls, 1)
        self.assertIn("AppKit missing", controller.last_error)
        self.assertFalse(controller.started)

    def test_backend_update_failure_disables_feature_without_raising(self) -> None:
        log = _Log()
        created: list[_FakeBackend] = []

        def factory(*, controller, window_provider=None, logger=None):
            backend = _FakeBackend(controller=controller)
            created.append(backend)
            return backend

        controller = macos_touchbar.TouchBarController(
            self._available(),
            backend_factory=factory,
            logger=log,
        )
        controller.start(window_provider=lambda: 1)
        created[0].fail_apply = True
        controller.update(
            macos_touchbar.build_touchbar_state(
                ready=True, active_ids=["zapret"], running_ids=["zapret"]
            )
        )
        self.assertFalse(controller.started)
        self.assertEqual(created[0].closed, 1)
        self.assertTrue(any(entry[0] == "warning" for entry in log.entries))
        # Later updates are no-ops and do not touch the failed backend.
        controller.update(
            macos_touchbar.build_touchbar_state(
                ready=True, active_ids=["zapret"], running_ids=[]
            )
        )

    def test_shutdown_is_idempotent(self) -> None:
        created: list[_FakeBackend] = []

        def factory(*, controller, window_provider=None, logger=None):
            backend = _FakeBackend(controller=controller)
            created.append(backend)
            return backend

        controller = macos_touchbar.TouchBarController(
            self._available(),
            backend_factory=factory,
        )
        controller.start(window_provider=lambda: 1)
        controller.shutdown()
        controller.shutdown()
        self.assertEqual(created[0].closed, 1)
        self.assertFalse(controller.started)

    def test_state_updated_before_start_is_applied_on_start(self) -> None:
        created: list[_FakeBackend] = []

        def factory(*, controller, window_provider=None, logger=None):
            backend = _FakeBackend(controller=controller)
            created.append(backend)
            return backend

        controller = macos_touchbar.TouchBarController(
            self._available(),
            backend_factory=factory,
        )
        state = macos_touchbar.build_touchbar_state(
            ready=True, active_ids=["zapret"], running_ids=["zapret"]
        )
        controller.update(state)
        self.assertEqual(created, [])
        self.assertTrue(controller.start(window_provider=lambda: 1))
        self.assertEqual(len(created[0].states), 1)
        self.assertIs(created[0].states[0], state)
        self.assertIs(controller.state, state)

    def test_toggle_request_is_ignored_while_disabled(self) -> None:
        calls: list[str] = []
        controller = macos_touchbar.TouchBarController(
            self._available(),
            backend_factory=lambda **kwargs: _FakeBackend(**kwargs),
            on_toggle=lambda: calls.append("toggle"),
        )
        controller.start(window_provider=lambda: 1)
        controller.update(
            macos_touchbar.build_touchbar_state(
                ready=True,
                active_ids=["zapret"],
                running_ids=[],
                toggle_in_progress=True,
                loading_action="connect",
            )
        )
        self.assertFalse(controller.state.toggle_enabled)
        controller.handle_toggle_request()
        self.assertEqual(calls, [])
        self.assertFalse(controller._action_pending)


class PyObjCBackendTests(unittest.TestCase):
    def _build(self):
        window = _FakeWindow()
        view = _FakeNativeView(window)
        appkit = _fake_appkit(window)
        objc = _fake_objc(view)
        calls: list[str] = []
        controller = macos_touchbar.TouchBarController(
            macos_touchbar.TouchBarCapability(True, "available"),
            on_toggle=lambda: calls.append("toggle"),
            on_show=lambda: calls.append("show"),
        )

        def factory(*, controller, window_provider=None, logger=None):
            return macos_touchbar.PyObjCTouchBarBackend(
                controller=controller,
                window_provider=window_provider,
                logger=logger,
                objc_module=objc,
                appkit_module=appkit,
            )

        controller._backend_factory = factory
        started = controller.start(window_provider=lambda: 1234)
        backend = controller.backend
        return controller, backend, window, calls

    def test_backend_attaches_touchbar_and_builds_items(self) -> None:
        controller, backend, window, calls = self._build()
        self.assertTrue(controller.started)
        self.assertIsNotNone(backend)
        self.assertIsNotNone(window.touch_bar)
        self.assertIsNotNone(window.touch_bar.delegate)
        identifiers = window.touch_bar.default_identifiers
        for expected in (
            macos_touchbar.ITEM_STATUS,
            macos_touchbar.ITEM_TOGGLE,
            macos_touchbar.ITEM_CONNECTION,
            macos_touchbar.ITEM_SERVICES,
            "flex-space",
            macos_touchbar.ITEM_OPEN,
        ):
            self.assertIn(expected, identifiers)
        delegate = window.touch_bar.delegate
        for identifier in (
            macos_touchbar.ITEM_STATUS,
            macos_touchbar.ITEM_TOGGLE,
            macos_touchbar.ITEM_CONNECTION,
            macos_touchbar.ITEM_SERVICES,
            macos_touchbar.ITEM_OPEN,
        ):
            item = delegate.touchBar_makeItemForIdentifier_(window.touch_bar, identifier)
            self.assertIsNotNone(item)
            self.assertIsNotNone(item.view)
            # Repeated creation returns the cached item.
            self.assertIs(
                delegate.touchBar_makeItemForIdentifier_(window.touch_bar, identifier),
                item,
            )
        self.assertIsNone(
            delegate.touchBar_makeItemForIdentifier_(window.touch_bar, "unknown")
        )
        toggle_item = backend.make_item(macos_touchbar.ITEM_TOGGLE)
        self.assertEqual(toggle_item.view.action, b"touchBarTogglePressed:")
        open_item = backend.make_item(macos_touchbar.ITEM_OPEN)
        self.assertEqual(open_item.view.action, b"touchBarOpenPressed:")

    def test_backend_state_updates_and_actions(self) -> None:
        controller, backend, window, calls = self._build()
        delegate = window.touch_bar.delegate
        for identifier in (
            macos_touchbar.ITEM_STATUS,
            macos_touchbar.ITEM_TOGGLE,
            macos_touchbar.ITEM_CONNECTION,
            macos_touchbar.ITEM_SERVICES,
            macos_touchbar.ITEM_OPEN,
        ):
            delegate.touchBar_makeItemForIdentifier_(window.touch_bar, identifier)
        controller.update(
            macos_touchbar.build_touchbar_state(
                ready=True, active_ids=["zapret"], running_ids=["zapret"]
            )
        )

        def on_toggle():
            calls.append("toggle")
            controller.update(
                macos_touchbar.build_touchbar_state(
                    ready=True,
                    active_ids=["zapret"],
                    running_ids=["zapret"],
                    toggle_in_progress=True,
                    loading_action="disconnect",
                )
            )

        controller._on_toggle = on_toggle
        self.assertEqual(backend._status_label.text, "Active")
        self.assertEqual(backend._status_label.color, "green")
        self.assertEqual(backend._connection_label.text, "Connected")
        self.assertEqual(backend._services_label.text, "Services: 1/1")
        self.assertEqual(backend._toggle_button.title, "Stop")
        self.assertTrue(backend._toggle_button.enabled)
        self.assertEqual(backend._open_button.title, "Open")

        delegate.touchBarTogglePressed_(None)
        delegate.touchBarTogglePressed_(None)
        self.assertEqual(calls, ["toggle"])
        self.assertEqual(backend._toggle_button.title, "Stopping…")
        self.assertFalse(backend._toggle_button.enabled)

        delegate.touchBarOpenPressed_(None)
        self.assertEqual(calls, ["toggle", "show"])

    def test_backend_close_clears_touchbar(self) -> None:
        controller, backend, window, _calls = self._build()
        controller.shutdown()
        self.assertIsNone(window.touch_bar)
        self.assertEqual(window.calls[-1], None)

    def test_backend_falls_back_to_application_key_window(self) -> None:
        window = _FakeWindow()
        appkit = _fake_appkit(window)
        objc = _fake_objc(_FakeNativeView(window))
        controller = macos_touchbar.TouchBarController(
            macos_touchbar.TouchBarCapability(True, "available"),
        )
        backend = macos_touchbar.PyObjCTouchBarBackend(
            controller=controller,
            window_provider=lambda: None,
            objc_module=objc,
            appkit_module=appkit,
        )
        self.assertIsNotNone(backend)
        self.assertIsNotNone(window.touch_bar)

    def test_backend_falls_back_when_window_provider_raises(self) -> None:
        window = _FakeWindow()
        appkit = _fake_appkit(window)
        objc = _fake_objc(_FakeNativeView(window))
        log = _Log()
        controller = macos_touchbar.TouchBarController(
            macos_touchbar.TouchBarCapability(True, "available"),
        )

        def failing_provider():
            raise RuntimeError("window already deleted")

        backend = macos_touchbar.PyObjCTouchBarBackend(
            controller=controller,
            window_provider=failing_provider,
            logger=log,
            objc_module=objc,
            appkit_module=appkit,
        )
        self.assertIsNotNone(backend)
        self.assertIsNotNone(window.touch_bar)
        self.assertTrue(any("window provider failed" in entry[1] for entry in log.entries))

    def test_backend_falls_back_when_objc_bridge_returns_none(self) -> None:
        window = _FakeWindow()
        appkit = _fake_appkit(window)
        objc = SimpleNamespace(objc_object=lambda *, c_void_p=None: None)
        controller = macos_touchbar.TouchBarController(
            macos_touchbar.TouchBarCapability(True, "available"),
        )
        backend = macos_touchbar.PyObjCTouchBarBackend(
            controller=controller,
            window_provider=lambda: 4321,
            objc_module=objc,
            appkit_module=appkit,
        )
        self.assertIsNotNone(backend)
        self.assertIsNotNone(window.touch_bar)

    def test_items_created_after_state_update_use_current_state(self) -> None:
        controller, backend, window, _calls = self._build()
        state = macos_touchbar.build_touchbar_state(
            ready=True,
            active_ids=["zapret", "tg-ws-proxy"],
            running_ids=["zapret"],
            language="ru",
        )
        controller.update(state)
        delegate = window.touch_bar.delegate
        delegate.touchBar_makeItemForIdentifier_(window.touch_bar, macos_touchbar.ITEM_STATUS)
        delegate.touchBar_makeItemForIdentifier_(window.touch_bar, macos_touchbar.ITEM_TOGGLE)
        delegate.touchBar_makeItemForIdentifier_(window.touch_bar, macos_touchbar.ITEM_CONNECTION)
        delegate.touchBar_makeItemForIdentifier_(window.touch_bar, macos_touchbar.ITEM_SERVICES)
        delegate.touchBar_makeItemForIdentifier_(window.touch_bar, macos_touchbar.ITEM_OPEN)
        self.assertEqual(backend._status_label.text, "Частично")
        self.assertEqual(backend._status_label.color, "orange")
        self.assertEqual(backend._toggle_button.title, "Остановить")
        self.assertTrue(backend._toggle_button.enabled)
        self.assertEqual(backend._connection_label.text, "Подключено")
        self.assertEqual(backend._services_label.text, "Службы: 1/2")
        self.assertEqual(backend._open_button.title, "Открыть")

    def test_toggle_click_is_ignored_while_button_disabled(self) -> None:
        controller, backend, window, calls = self._build()
        delegate = window.touch_bar.delegate
        delegate.touchBar_makeItemForIdentifier_(window.touch_bar, macos_touchbar.ITEM_TOGGLE)
        controller.update(
            macos_touchbar.build_touchbar_state(
                ready=False,
                active_ids=["zapret"],
                running_ids=[],
                toggle_in_progress=True,
                loading_action="connect",
            )
        )
        self.assertFalse(backend._toggle_button.enabled)
        delegate.touchBarTogglePressed_(None)
        self.assertEqual(calls, [])

    def test_backend_missing_window_raises_and_controller_handles_it(self) -> None:
        appkit = _fake_appkit(_FakeWindow())
        appkit.NSApplication = None
        objc = SimpleNamespace(objc_object=lambda *, c_void_p=None: None)
        controller = macos_touchbar.TouchBarController(
            macos_touchbar.TouchBarCapability(True, "available"),
            logger=_Log(),
        )

        def factory(*, controller, window_provider=None, logger=None):
            return macos_touchbar.PyObjCTouchBarBackend(
                controller=controller,
                window_provider=lambda: 999,
                logger=logger,
                objc_module=objc,
                appkit_module=appkit,
            )

        controller._backend_factory = factory
        self.assertFalse(controller.start(window_provider=lambda: 999))
        self.assertFalse(controller.started)


class MainWindowTouchBarIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from zapret_zen.ui.main_window import MainWindow
        except Exception as error:  # pragma: no cover - optional Qt runtime
            raise unittest.SkipTest(f"MainWindow import failed: {error}")
        cls.MainWindow = MainWindow

    def test_window_state_mapping(self) -> None:
        states = {
            "zapret": SimpleNamespace(status="running", last_error=""),
            "tg-ws-proxy": SimpleNamespace(status="error", last_error="boom"),
        }
        fake_self = SimpleNamespace(
            context=SimpleNamespace(
                settings=SimpleNamespace(
                    get=lambda: SimpleNamespace(language="en")
                ),
                backend=object(),
            ),
            _component_states=lambda: states,
            _master_active_components=lambda: ["zapret", "tg-ws-proxy"],
            _component_display_name=lambda cid: {
                "zapret": "Zapret",
                "tg-ws-proxy": "TG Proxy",
            }.get(cid, cid),
            _startup_snapshot_ready=True,
            _toggle_in_progress=False,
            _autostart_in_progress=False,
            _loading_action="",
            _macos_touchbar_last_error="",
        )
        state = self.MainWindow._build_macos_touchbar_state(fake_self)
        self.assertEqual(state.state_key, "partial")
        self.assertEqual(state.services_text, "Error: TG Proxy")
        self.assertEqual(state.toggle_title, "Stop")

        fake_self._toggle_in_progress = True
        fake_self._loading_action = "disconnect"
        state = self.MainWindow._build_macos_touchbar_state(fake_self)
        self.assertEqual(state.state_key, "stopping")
        self.assertFalse(state.toggle_enabled)

    def test_sync_skips_without_controller_and_updates_with_one(self) -> None:
        fake_self = SimpleNamespace(_macos_touchbar=None)
        self.MainWindow._sync_macos_touchbar_state(fake_self)  # no exception

        updated: list[object] = []
        fake_self._macos_touchbar = SimpleNamespace(
            update=lambda state: updated.append(state)
        )
        state = macos_touchbar.build_touchbar_state(
            ready=True, active_ids=["zapret"], running_ids=[]
        )
        fake_self._build_macos_touchbar_state = lambda: state
        self.MainWindow._sync_macos_touchbar_state(fake_self)
        self.assertEqual(updated, [state])

    def test_setup_skips_unsupported_hardware_without_creating_controller(self) -> None:
        log = _Log()
        fake_self = SimpleNamespace(
            _macos_touchbar_attempted=False,
            _macos_touchbar=None,
            _macos_touchbar_last_error="",
            context=SimpleNamespace(logging=log),
            _sync_macos_touchbar_state=lambda: None,
        )
        unavailable = macos_touchbar.TouchBarCapability(
            available=False,
            code="no_touchbar_hardware",
            hardware_model="MacBookPro14,1",
        )
        with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
            macos_touchbar,
            "detect_touchbar_capability",
            return_value=unavailable,
        ) as detect:
            self.MainWindow._setup_macos_touchbar(fake_self)
        detect.assert_called_once()
        self.assertTrue(fake_self._macos_touchbar_attempted)
        self.assertIsNone(fake_self._macos_touchbar)
        self.assertTrue(
            any("unavailable" in entry[1].lower() for entry in log.entries)
        )
        # Second call is not repeating detection/initialization.
        with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
            macos_touchbar,
            "detect_touchbar_capability",
            return_value=unavailable,
        ) as detect_again:
            self.MainWindow._setup_macos_touchbar(fake_self)
        detect_again.assert_not_called()

    def test_setup_creates_controller_and_syncs_initial_state(self) -> None:
        log = _Log()
        created: list[object] = []
        synced: list[str] = []

        class _FakeController:
            def __init__(self, capability, *, on_toggle=None, on_show=None, logger=None):
                self.capability = capability
                self.on_toggle = on_toggle
                self.on_show = on_show
                self.logger = logger
                self.started = False
                self.window_provider = None
                created.append(self)

            def start(self, *, window_provider=None):
                self.started = True
                self.window_provider = window_provider
                return True

            def update(self, state):
                synced.append(state.state_key)

            def shutdown(self):
                pass

        fake_self = SimpleNamespace(
            _macos_touchbar_attempted=False,
            _macos_touchbar=None,
            _macos_touchbar_last_error="",
            context=SimpleNamespace(logging=log),
            winId=lambda: 777,
            _tray_toggle_master_runtime=lambda: None,
            _restore_from_tray=lambda: None,
            _sync_macos_touchbar_state=lambda: synced.append("sync"),
        )
        available = macos_touchbar.TouchBarCapability(
            available=True, code="available", hardware_model="MacBookPro14,3"
        )
        with mock.patch.object(platform_compat, "IS_MACOS", True), mock.patch.object(
            macos_touchbar,
            "detect_touchbar_capability",
            return_value=available,
        ), mock.patch.object(
            macos_touchbar, "TouchBarController", _FakeController
        ):
            self.MainWindow._setup_macos_touchbar(fake_self)
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].started)
        self.assertEqual(created[0].window_provider(), 777)
        self.assertIs(fake_self._macos_touchbar, created[0])
        self.assertIn("sync", synced)


if __name__ == "__main__":
    unittest.main()
