# Optional Apple Touch Bar Integration (STEP 4)

Branch: `feat/macos-support`. Companion to `docs/macos-networking-backend.md`
and `docs/macos-implementation-roadmap.md`.

## 1. Scope and approach

The Touch Bar integration is optional and only targets Intel MacBook Pro models
with a physical Touch Bar. Apple Silicon Macs, Intel Macs without a Touch Bar
and all other platforms keep the regular application unchanged.

Approach: **direct PyObjC AppKit integration from Python**, using only
documented public APIs:

- `NSTouchBar` attached to the Qt window's native `NSWindow` via
  `NSResponder.setTouchBar:`;
- `NSTouchBarDelegate` method `touchBar:makeItemForIdentifier:`;
- `NSCustomTouchBarItem` containing `NSTextField` labels and `NSButton`
  controls;
- the native `NSView` obtained from `QWidget.winId()` is bridged to PyObjC with
  `objc.objc_object(c_void_p=...)`, then `.window()`; if that is unavailable
  the app falls back to `NSApplication.keyWindow()` / `mainWindow()`.

No private frameworks, undocumented selectors or separate networking/process
implementation are used. A native helper process is not required: `NSTouchBar`
must be owned by the in-process `NSWindow`, and PyObjC can attach it directly
without changing the PySide6 architecture. PyObjC is an optional dependency
(`pip install .[macos-touchbar]`); packaging must bundle
`pyobjc-framework-Cocoa` when the Touch Bar is shipped (Step 5).

## 2. Hardware and capability detection

`detect_touchbar_capability()` is deliberately conservative:

1. not macOS -> disabled;
2. architecture is not `x86_64` or the process is running under Rosetta on
   Apple Silicon -> disabled (Intel only);
3. macOS version below the NSTouchBar baseline (10.12.2; the app already
   requires 12+) -> disabled;
4. `sysctl -n hw.model` is not in the documented Intel MacBook Pro Touch Bar
   model whitelist (`MacBookPro13,2/3`, `14,2/3`, `15,1-4`, `16,1-4`) ->
   disabled. Intel models such as `MacBookPro13,1` and `MacBookPro14,1` have no
   Touch Bar and are not assumed to support it;
5. PyObjC/AppKit cannot be imported or lacks the required classes -> disabled;
6. `ZAPRET_ZEN_TOUCHBAR=0` (or `false`/`off`/`no`) disables the feature.

Unsupported hosts skip initialization completely: no Touch Bar objects are
created, no dialog/toast is shown, and the normal app stays functional. All
failures are caught and logged at info/warning level; the feature is disabled
rather than breaking the UI.

## 3. Touch Bar controls

Simple five-item layout:

- **Status** (`ITEM_STATUS`): current Zapret-Zen state (Initializing, Offline,
  Starting/Stopping, Active, Partial, Error, Stopped) with status colour;
- **Start/Stop** (`ITEM_TOGGLE`): the same master action as the dashboard/tray
  (`_tray_toggle_master_runtime` -> `_toggle_master_runtime`); disabled while
  an operation is in progress or the backend is not attached;
- **Connection** (`ITEM_CONNECTION`): Connected / Disconnected / Connecting /
  Disconnecting / Error;
- **Services** (`ITEM_SERVICES`): running/active service count, or the failing
  component/error message;
- **Open** (`ITEM_OPEN`): restores and focuses the main Zapret-Zen window
  (`_restore_from_tray`).

System flexible space is inserted when the AppKit constant is available.

## 4. Synchronization

`MainWindow._build_macos_touchbar_state()` derives the view model from the same
cached component definitions/states used by the dashboard and feeds it to
`TouchBarController.update()`. The state is refreshed:

- on application startup (initializing state before the startup snapshot);
- after every dashboard refresh (start/stop, component actions, settings and
  language changes, tray/menu actions, task failures);
- immediately when the master toggle or startup begins (Starting/Stopping);
- in `_on_backend_task_failed` for master/component actions (error status and
  message shown; cleared on the next successful action);
- on the autostart watchdog timeout (timeout error);
- on shutdown (`TouchBarController.shutdown()` detaches the Touch Bar).

Duplicate/conflicting operations are prevented at two levels: the Touch Bar
toggle is disabled while busy and `TouchBarController` holds a pending-action
guard, while MainWindow's existing `_toggle_in_progress` guard remains the
single source of truth. The Touch Bar never starts processes or changes
networking state itself.

## 5. Tests

`tests/test_macos_touchbar.py` (44 tests) covers:

- capability detection: non-macOS, Apple Silicon, Rosetta, Intel without Touch
  Bar, unknown model, old macOS, missing PyObjC, missing AppKit classes,
  environment opt-out variants and explicit enable still requiring hardware,
  `hw.model` reading;
- state mapping: startup, stopped, running, starting/stopping, partial,
  component/backend errors, offline backend, Russian/English localization;
- controller: initialization skipped for unsupported hardware, state updated
  before start applied on start, state updates, action dispatch, duplicate-tap
  guard, disabled toggle ignored, callback/backend failure degradation,
  idempotent shutdown;
- PyObjC backend using a mocked AppKit/ObjC module: Touch Bar attachment,
  item creation/caching using the latest state, button titles/enabled state,
  action selectors, status colour updates, toggle ignored while disabled,
  fallback to `NSApplication.keyWindow()` when the provider is absent/raises or
  the ObjC bridge returns nothing, close cleanup;
- MainWindow integration helpers: state mapping, sync, setup skipped on
  unsupported hardware and controller creation on supported hardware.

These automated tests run on both native macOS runners
(`core-macos-arm64` on `macos-15` and `core-macos-x64` on `macos-15-intel`)
through `.github/workflows/core-macos.yml`. They are mocked AppKit tests and
do **not** prove real Touch Bar rendering or hardware behaviour; GitHub
Actions has no physical Touch Bar hardware. Physical Touch Bar validation is
reported as `NOT RUN` and remains an explicit external beta-tester gate on an
Intel MacBook Pro (`docs/macos-beta-testing.md`).

## 6. Compatibility limitations / physical validation required

- Physical Touch Bar rendering, safe-area layout, tap responsiveness and
  window focus behaviour must be validated on an Intel MacBook Pro with Touch
  Bar (e.g. MacBookPro14,3 or MacBookPro16,1) using the Intel beta
  (`docs/macos-beta-testing.md`). Do not mark this as passed until it has
  actually been tested; CI status is `NOT RUN` for physical Touch Bar
  validation.
- PyObjC must be installed in the macOS bundle (Step 5 packaging); without it
  the feature silently stays disabled.
- Only the documented Intel Touch Bar model whitelist enables the feature; an
  unlisted/future model stays disabled by design.
- macOS accessibility/Touch Bar settings, Secure Event Input, system Touch Bar
  customization, and behaviour when the window is hidden/minimized need manual
  checks.
- Qt may recreate the native `NSWindow` after certain window operations; a
  reattach-on-window-recreate path may be needed if observed on hardware.
