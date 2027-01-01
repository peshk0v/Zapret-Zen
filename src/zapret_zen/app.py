import argparse
import ctypes
import multiprocessing
import os
import subprocess
import sys
import threading
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path

if sys.platform.startswith("win"):
    import winreg

from PySide6.QtCore import QEvent, QLoggingCategory, QObject, QTimer, Qt, Slot
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from zapret_zen import branding
from zapret_zen.runtime_env import (
    development_install_root,
    is_macos_app_bundle,
    is_packaged_runtime,
    packaged_install_root,
    packaged_resource_root,
)
from zapret_zen.services import platform_compat as _platform

def _startup_trace(message: str) -> None:
    try:
        path = Path(tempfile.gettempdir()) / "zapret_zen_startup_trace.log"
        with path.open("a", encoding="utf-8") as stream:
            stream.write(f"[{datetime.now().isoformat(timespec='seconds')}] {message}\n")
    except Exception:
        pass


def _write_startup_error(message: str) -> None:
    try:
        path = Path(tempfile.gettempdir()) / "zapret_zen_startup_error.log"
        with path.open("a", encoding="utf-8") as stream:
            stream.write(f"[{datetime.now().isoformat(timespec='seconds')}] {message}\n")
    except Exception:
        pass


def _install_exception_hooks() -> None:
    """Install exception hooks that write tracebacks to the startup error log.

    Essential for frozen/console-less (``--windows-console-mode=disable``) builds
    where ``print()`` / ``sys.stderr`` produce no visible output.
    """

    def _hook(exc_type, exc_value, exc_tb) -> None:
        if exc_type is SystemExit:
            return
        try:
            _startup_trace(f"uncaught exception: {exc_value!r}")
            path = Path(tempfile.gettempdir()) / "zapret_zen_startup_error.log"
            with path.open("a", encoding="utf-8", errors="replace") as stream:
                stream.write(f"[{datetime.now().isoformat(timespec='seconds')}] uncaught exception: {exc_value!r}\n")
                stream.write("".join(traceback.format_exception(exc_type, exc_value, exc_tb)))
                stream.write("\n")
        except Exception:
            pass

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        try:
            _startup_trace(f"uncaught thread exception: {args.exc_value!r}")
            path = Path(tempfile.gettempdir()) / "zapret_zen_startup_error.log"
            with path.open("a", encoding="utf-8", errors="replace") as stream:
                stream.write(f"[{datetime.now().isoformat(timespec='seconds')}] uncaught thread exception: {args.exc_value!r}\n")
                if args.exc_traceback is not None:
                    stream.write("".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
                stream.write("\n")
        except Exception:
            pass

    if getattr(sys.excepthook, "_zapret_zen_hook", False):
        return
    _hook._zapret_zen_hook = True  # type: ignore[attr-defined]
    sys.excepthook = _hook
    try:
        threading.excepthook = _thread_hook
    except Exception:
        pass


def _set_windows_app_id() -> None:
    if not sys.platform.startswith("win"):
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(  # type: ignore[attr-defined]
            branding.windows_app_user_model_id()
        )
    except Exception:
        return


def _desktop_file_name(env: dict[str, str] | None = None) -> str:
    """Return the installed Linux desktop-entry id matching the window app_id.

    Wayland panels (GNOME Shell in particular) associate a window with its
    desktop entry by app_id.  Most packages install ``zapret-zen.desktop``,
    while AppImage integrations may create ``zapretzen.desktop`` from the
    image file name.  Picking an existing entry prevents the shell from
    falling back to a stale icon-theme asset with the same name.
    """
    environment = os.environ if env is None else env
    home = environment.get("HOME") or str(Path.home())
    data_home = environment.get("XDG_DATA_HOME") or str(Path(home) / ".local" / "share")
    data_dirs = environment.get("XDG_DATA_DIRS")
    if data_dirs is None:
        data_dirs = "/usr/local/share:/usr/share"
    search_roots = [Path(data_home)]
    search_roots.extend(Path(item) for item in data_dirs.split(os.pathsep) if item)
    preferred: list[str] = []
    try:
        from zapret_zen.services.desktop_integration import preferred_desktop_id

        selected = preferred_desktop_id()
        if selected:
            preferred.append(selected)
    except Exception:
        pass
    candidates = tuple(
        dict.fromkeys(
            [
                *preferred,
                branding.linux_desktop_id(),
                "zapret-zen-beta",
                "zapret-zen",
                "zapretzen",
            ]
        )
    )
    for candidate in candidates:
        for root in search_roots:
            if (root / "applications" / f"{candidate}.desktop").is_file():
                return candidate
    return preferred[0] if preferred else "zapret-zen"


def _configure_frozen_window_environment() -> None:
    if not (is_packaged_runtime() and sys.platform.startswith("win")):
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # type: ignore[attr-defined]
        _startup_trace("win: DPI awareness set to per-monitor")
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()  # type: ignore[attr-defined]
        except Exception:
            pass
    if not os.environ.get("QT_OPENGL"):
        os.environ["QT_OPENGL"] = "software"
        _startup_trace("win: forced QT_OPENGL=software for frozen build")


def _expected_python_dll_name() -> str:
    return f"python{sys.version_info.major}{sys.version_info.minor}.dll"


def _uninstall_registry_keys() -> list[tuple[int, str]]:
    channel_key = branding.windows_uninstall_key()
    keys = [
        (winreg.HKEY_LOCAL_MACHINE, channel_key),
        (winreg.HKEY_CURRENT_USER, channel_key),
    ]
    if branding.normalize_channel(branding.current_channel()) in {
        branding.CHANNEL_STABLE,
        branding.CHANNEL_DEVELOPMENT,
    }:
        keys.extend(
            [
                (winreg.HKEY_LOCAL_MACHINE, _INNO_UNINSTALL_KEY),
                (winreg.HKEY_CURRENT_USER, _INNO_UNINSTALL_KEY),
                (winreg.HKEY_LOCAL_MACHINE, _LEGACY_UNINSTALL_KEY),
                (winreg.HKEY_CURRENT_USER, _LEGACY_UNINSTALL_KEY),
            ]
        )
    return keys


def _self_heal_windows_install() -> None:
    if not (is_packaged_runtime() and sys.platform.startswith("win")):
        return
    install_dir = packaged_install_root()
    try:
        if install_dir.is_dir():
            expected = _expected_python_dll_name()
            stale_dlls = [item for item in install_dir.glob("python3*.dll") if item.name.lower() != expected.lower()]
            if stale_dlls:
                bat = Path(tempfile.gettempdir()) / "zapret_zen_stale_runtime_cleanup.bat"
                lines = ["@echo off", "ping 127.0.0.1 -n 4 > nul"]
                for dll in stale_dlls:
                    lines.append(f'del /f /q "{dll}"')
                lines.append(f'del /f /q "{bat}"')
                bat.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
                subprocess.Popen(["cmd", "/c", str(bat)], creationflags=subprocess.CREATE_NO_WINDOW)
                _startup_trace("win: self-heal queued removal of stale python dlls: " + ", ".join(item.name for item in stale_dlls))

        inno_uninstaller = install_dir / "unins000.exe"
        if not inno_uninstaller.exists():
            exe = install_dir / "zapret_zen.exe"
            if exe.exists():
                uninstall_string = f'"{exe}" --uninstall --install-dir "{install_dir}"'
                quiet_string = f'{uninstall_string} --silent'
                display_icon = f'"{exe}",0'
                repointed = False
                created_count = 0
                from zapret_zen import __version__ as _version_string
                for hive, subkey in _uninstall_registry_keys():
                    try:
                        handle = winreg.CreateKeyEx(hive, subkey, 0, winreg.KEY_SET_VALUE)
                    except OSError:
                        continue
                    try:
                        with handle:
                            def _existing_value(h, name: str) -> str:
                                try:
                                    value, _ = winreg.QueryValueEx(h, name)
                                    return str(value)
                                except OSError:
                                    return ""
                            winreg.SetValueEx(handle, "UninstallString", 0, winreg.REG_SZ, uninstall_string)
                            winreg.SetValueEx(handle, "QuietUninstallString", 0, winreg.REG_SZ, quiet_string)
                            winreg.SetValueEx(handle, "DisplayIcon", 0, winreg.REG_SZ, display_icon)
                            winreg.SetValueEx(handle, "InstallLocation", 0, winreg.REG_SZ, str(install_dir))
                            if not _existing_value(handle, "DisplayName"):
                                winreg.SetValueEx(
                                    handle,
                                    "DisplayName",
                                    0,
                                    winreg.REG_SZ,
                                    branding.application_name(),
                                )
                            if not _existing_value(handle, "DisplayVersion"):
                                winreg.SetValueEx(handle, "DisplayVersion", 0, winreg.REG_SZ, _version_string)
                            winreg.SetValueEx(handle, "NoModify", 0, winreg.REG_DWORD, 1)
                            winreg.SetValueEx(handle, "NoRepair", 0, winreg.REG_DWORD, 1)
                        created_count += 1
                        repointed = True
                    except OSError:
                        continue
                if repointed:
                    trace_message = "win: self-heal re-pointed uninstall registry entry to built-in uninstaller (unins000.exe missing)"
                    if created_count:
                        trace_message = "win: self-heal created or re-pointed uninstall registry entries to built-in uninstaller (unins000.exe missing)"
                    _startup_trace(trace_message)
                else:
                    _startup_trace("win: self-heal: unins000.exe missing and no uninstall registry entry found")
    except Exception as error:
        _startup_trace(f"win: self-heal failed: {error}")


def _is_admin_windows() -> bool:
    if not sys.platform.startswith("win"):
        # На Linux GUI намеренно работает от пользователя: привилегии на
        # nfqws2/nftables выдаёт polkit по требованию, а не весь интерфейс.
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return True


def _ensure_admin_windows(argv: list[str]) -> int:
    if not sys.platform.startswith("win"):
        return 0
    if _is_admin_windows():
        return 0

    if is_packaged_runtime():
        executable = sys.executable
        params_args = list(argv)
    else:
        executable = sys.executable
        src_root = development_install_root(__file__) / "src"
        current_pythonpath = os.environ.get("PYTHONPATH", "")
        os.environ["PYTHONPATH"] = str(src_root) if not current_pythonpath else f"{src_root}{os.pathsep}{current_pythonpath}"
        params_args = ["-m", "zapret_zen.main", *argv]
    params = " ".join(f'"{arg}"' if " " in arg else arg for arg in params_args)
    _startup_trace(f"run: relaunch elevated executable={executable} params={params}")
    result = ctypes.windll.shell32.ShellExecuteW(None, "runas", executable, params, None, 1)
    if result <= 32:
        _write_startup_error(f"Failed to request administrator rights. ShellExecuteW returned {result}.")
        return 3
    return 2


def _single_instance_key() -> str:
    # Never derive this from sys.executable: each AppImage launch is mounted
    # under a fresh /tmp/.mount_* directory, so a path-based key made every
    # launch look like a brand-new application instance. The channel suffix
    # lets stable and beta installations run side by side.
    uid = getattr(os, "getuid", lambda: None)()
    suffix = branding.single_instance_suffix()
    if uid is not None:
        return f"zapret_zen_single_instance_v1{suffix}_{uid}"
    return f"zapret_zen_single_instance_v1{suffix}"


class _SingleInstanceLock:
    def __init__(self, release) -> None:
        self._release = release
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            self._release()
        except Exception:
            pass


def _acquire_single_instance_lock(instance_key: str) -> _SingleInstanceLock | None:
    """Cross-platform exclusive lock held for the lifetime of the GUI process.

    QLocalServer.listen() is not exclusive on Windows (named pipes allow
    several listeners with the same name), so the lock itself must decide
    which process is primary.
    """
    if sys.platform.startswith("win"):
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.CreateMutexW(None, False, f"Local\\{instance_key}")
        if not handle:
            return None
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return None
        return _SingleInstanceLock(lambda: kernel32.CloseHandle(handle))

    import fcntl

    path = Path(tempfile.gettempdir()) / f"{instance_key}.lock"
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return _SingleInstanceLock(lambda: os.close(fd))


def _notify_existing_instance(server_name: str, message: bytes = b"SHOW") -> bool:
    socket = QLocalSocket()
    socket.connectToServer(server_name)
    if not socket.waitForConnected(220):
        return False
    if socket.write(message) != len(message):
        socket.disconnectFromServer()
        return False
    socket.flush()
    socket.waitForBytesWritten(220)
    # Keep the socket open briefly so the primary instance can read the
    # notification and acknowledge it (Windows named pipes discard buffered
    # data if the client closes immediately).
    deadline = time.monotonic() + 0.25
    while (
        socket.bytesAvailable() <= 0
        and socket.state() == QLocalSocket.LocalSocketState.ConnectedState
        and time.monotonic() < deadline
    ):
        socket.waitForReadyRead(50)
    if socket.bytesAvailable() > 0:
        socket.readAll()
    socket.disconnectFromServer()
    return True


def _server_is_live(server_name: str) -> bool:
    socket = QLocalSocket()
    socket.connectToServer(server_name)
    connected = socket.waitForConnected(150)
    if connected:
        socket.disconnectFromServer()
    return connected


def _create_single_instance_server(server_name: str) -> QLocalServer | None:
    # Windows named pipes allow several servers with the same name, so a
    # successful listen() there does not mean this process is the first one.
    if sys.platform.startswith("win") and _server_is_live(server_name):
        return None
    server = QLocalServer()
    if server.listen(server_name):
        return server
    # Never unlink a live instance's socket: doing so used to let a second
    # launch silently take over the name and start its own Rust core.
    if _server_is_live(server_name):
        return None
    QLocalServer.removeServer(server_name)
    if server.listen(server_name):
        return server
    return None


def _icon_names_for_platform() -> tuple[str, ...]:
    # Linux panels/AppIndicator need an icon with explicit pixmap sizes, so
    # prefer the multi-size PNG over an SVG-only QIcon. Windows uses the
    # embedded ICO or PNG fallback; macOS prefers the bundled .icns/PNG.
    if sys.platform.startswith("linux"):
        return ("app.png", "app.svg", "app.ico")
    if sys.platform.startswith("win"):
        return ("app.ico", "app.png")
    if sys.platform == "darwin":
        return ("app.icns", "app.png", "app.svg")
    return ("app.png", "app.ico")


class _ZapretApplication(QApplication):
    """QApplication with macOS Dock icon / reopen handling."""

    def event(self, event) -> bool:
        if sys.platform == "darwin" and event.type() == QEvent.Type.ApplicationActivate:
            window = getattr(self, "_single_instance_window", None)
            if window is not None:
                try:
                    if not window.isVisible():
                        window.restore_from_external_launch()
                except Exception:
                    pass
        return super().event(event)


def _platform_support_error() -> str:
    """Return a user-facing error when the OS/architecture is unsupported."""
    try:
        from zapret_zen.services import macos_permissions

        issue = macos_permissions.macos_support_issue()
    except Exception:
        issue = None
    if issue is not None:
        if _platform.IS_MACOS:
            language = os.environ.get("LANG", "") or os.environ.get("LC_ALL", "")
            if language.lower().startswith("ru") or not language:
                return issue.message_ru
            return issue.message_en
        return "Unsupported platform or architecture."
    if not _platform.PLATFORM_SUPPORTED:
        return f"Unsupported platform or architecture: {_platform.PLATFORM_IDENTIFIER}"
    return ""


def _show_platform_support_error(message: str) -> None:
    _startup_trace(f"run: unsupported platform: {message}")
    _write_startup_error(message)
    try:
        print(message, file=sys.stderr)
    except Exception:
        pass
    try:
        if QApplication.instance() is None:
            _ZapretApplication(sys.argv)
        QMessageBox.critical(None, branding.application_name(), message)
    except Exception:
        pass


def _resolve_app_icon_path() -> Path | None:
    names = _icon_names_for_platform()
    roots: list[Path] = []
    if is_packaged_runtime():
        roots.extend([packaged_install_root(), packaged_resource_root()])
    else:
        roots.append(development_install_root(__file__))
    for root in roots:
        icons_dir = root / "ui_assets" / "icons"
        for name in names:
            path = icons_dir / name
            if path.exists():
                return path
    return None


def _load_app_icon() -> QIcon | None:
    path = _resolve_app_icon_path()
    if path is None:
        return None
    if path.suffix.lower() == ".png":
        image = QImage(str(path))
        if image.isNull():
            return None
        source = QPixmap.fromImage(image)
        if source.isNull():
            return None
        icon = QIcon()
        for size in (16, 20, 24, 32, 48, 64, 128, 256):
            icon.addPixmap(
                source.scaled(
                    size,
                    size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        return icon if not icon.isNull() else None
    icon = QIcon(str(path))
    return icon if not icon.isNull() else None


def _preload_startup_onboarding(context, *, launch_hidden: bool, startup_snapshot: dict[str, object] | None = None) -> bool:
    if launch_hidden:
        return False
    try:
        marker = context.paths.data_dir / ".services_onboarding_seen_v2"
        if marker.exists():
            return False
        if isinstance(startup_snapshot, dict):
            raw_options = startup_snapshot.get("general_options")
            if isinstance(raw_options, list):
                return any(isinstance(item, dict) and item.get("id") for item in raw_options)
        return False
    except Exception:
        return False


_INNO_UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\F5A2C73E-9B11-4E6B-8C2D-1A7E5D0B3F91_is1"
_LEGACY_UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\ZapretZen"


def _registered_install_dir() -> Path | None:
    if not sys.platform.startswith("win"):
        return None
    subkeys = [branding.windows_uninstall_key()]
    if branding.normalize_channel(branding.current_channel()) in {
        branding.CHANNEL_STABLE,
        branding.CHANNEL_DEVELOPMENT,
    }:
        subkeys.extend([_INNO_UNINSTALL_KEY, _LEGACY_UNINSTALL_KEY])
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for subkey in subkeys:
            try:
                with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as key:
                    value, _ = winreg.QueryValueEx(key, "InstallLocation")
                    path = Path(str(value))
                    if path.exists():
                        return path
            except Exception:
                continue
    return None


def _run_uninstall(install_dir_arg: str, silent: bool = False) -> int:
    if not sys.platform.startswith("win"):
        return 0
    if not _is_admin_windows():
        args = ["--uninstall"]
        if install_dir_arg:
            args.extend(["--install-dir", install_dir_arg])
        if silent:
            args.append("--silent")
        return _ensure_admin_windows(args)

    if install_dir_arg:
        install_dir = Path(install_dir_arg)
    else:
        install_dir = _registered_install_dir() or (
            Path("C:\\Program Files") / branding.windows_install_dir_name()
        )
    inno_uninstaller = install_dir / "unins000.exe"
    if inno_uninstaller.exists():
        args = [str(inno_uninstaller), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
        subprocess.Popen(args, cwd=str(install_dir))
        return 0

    legacy_uninstaller = install_dir / "uninstall_zapretzen.exe"
    if legacy_uninstaller.exists():
        args = [str(legacy_uninstaller), "--uninstall", "--install-dir", str(install_dir)]
        if silent:
            args.append("--silent")
        subprocess.Popen(args)
        return 0

    # fallback: delete the install dir via a delayed batch script and drop registry entries
    reg_delete_lines = []
    for hive, subkey in _uninstall_registry_keys():
        hive_path = "HKLM" if hive == winreg.HKEY_LOCAL_MACHINE else "HKCU"
        reg_delete_lines.append(f'reg delete "{hive_path}\\{subkey}" /f')
    cmd = (
        "@echo off\r\n"
        "ping 127.0.0.1 -n 4 > nul\r\n"
        f'rmdir /s /q "{install_dir}"\r\n'
        + "\r\n".join(reg_delete_lines)
        + "\r\n"
    )
    bat = Path(tempfile.gettempdir()) / "zapret_zen_cleanup.bat"
    bat.write_text(cmd, encoding="utf-8")
    subprocess.Popen(["cmd", "/c", str(bat)], creationflags=subprocess.CREATE_NO_WINDOW)
    return 0


def _configure_qt_logging() -> None:
    """Silence Qt platform diagnostics that come from the host environment.

    The xdg-desktop-portal registration warning originates in the Qt portal
    bridge when the desktop session already owns the connection/app ID; the app
    cannot fix or recover it, so keep the console clean.
    """
    try:
        QLoggingCategory.setFilterRules("qt.qpa.services.warning=false")
    except Exception:
        pass


def run(argv: list[str] | None = None) -> int:
    if "--macos-privileged-action" in (sys.argv[1:] if argv is None else list(argv)):
        from zapret_zen.services.macos_privileged import cli_main

        return cli_main(sys.argv[1:] if argv is None else list(argv))
    multiprocessing.freeze_support()
    _configure_qt_logging()
    _startup_trace("run: freeze_support passed")
    _install_exception_hooks()
    try:
        return _run_inner(argv)
    except SystemExit:
        raise
    except Exception as error:
        _startup_trace(f"run: fatal exception: {error!r}")
        try:
            path = Path(tempfile.gettempdir()) / "zapret_zen_startup_error.log"
            with path.open("a", encoding="utf-8", errors="replace") as stream:
                stream.write(f"[{datetime.now().isoformat(timespec='seconds')}] run: fatal exception: {error!r}\n")
                stream.write("".join(traceback.format_exc()))
                stream.write("\n")
        except Exception:
            pass
        try:
            qapp = QApplication.instance()
            if qapp is not None:
                qapp.quit()
        except Exception:
            pass
        return 1


def _run_inner(argv: list[str] | None = None) -> int:
    try:
        from zapret_zen import __version__
        _startup_trace(f"run: version={__version__}")
        _startup_trace(
            f"run: app={branding.application_name()} channel={branding.current_channel()}"
        )
    except Exception:
        pass
    runtime_argv = list(argv if argv is not None else sys.argv[1:])
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--autostart-launch", action="store_true")
    parser.add_argument("--skip-autosettings", action="store_true")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--install-dir", default="")
    parser.add_argument("--silent", action="store_true")
    parser.add_argument("--diagnose-window", action="store_true")
    known, _ = parser.parse_known_args(runtime_argv)

    support_error = _platform_support_error()
    if support_error:
        _show_platform_support_error(support_error)
        return 4

    if sys.platform.startswith("linux"):
        try:
            from zapret_zen.services.desktop_integration import ensure_desktop_integration

            ensure_desktop_integration()
        except Exception:
            pass

    if known.uninstall:
        return _run_uninstall(known.install_dir, known.silent)

    if known.diagnose_window:
        _startup_trace("run: diagnose-window start")
        _set_windows_app_id()
        _configure_frozen_window_environment()
        _self_heal_windows_install()
        app = _ZapretApplication(sys.argv)
        app.setApplicationName(branding.application_name())
        app.setOrganizationName("ZapretZen")
        app.setApplicationDisplayName(branding.application_name())
        if sys.platform.startswith("linux") and hasattr(app, "setDesktopFileName"):
            app.setDesktopFileName(_desktop_file_name())
        app.setQuitOnLastWindowClosed(False)
        _startup_trace("run: diagnose-window bootstrap")
        from zapret_zen.bootstrap import bootstrap_application
        from zapret_zen.ui.main_window import MainWindow
        from zapret_zen.window_diagnose import run_diagnose
        context = bootstrap_application()
        _startup_trace("run: diagnose-window context ready")
        window = MainWindow(
            context,
            launch_hidden=False,
            startup_show_onboarding=False,
            startup_snapshot=None,
            skip_autosettings=True,
        )
        _startup_trace("run: diagnose-window MainWindow created")
        window.show()
        window.raise_()
        target = Path(tempfile.gettempdir()) / "zapret_zen_window_diagnose.txt"
        _startup_trace("run: diagnose-window first pass (immediate)")
        try:
            run_diagnose(app, window, output=target)
        except Exception as error:
            _startup_trace(f"run: diagnose-window early pass failed: {error!r}")
        _startup_trace("run: diagnose-window settling 2500ms")
        from PySide6.QtCore import QEventLoop
        settle_loop = QEventLoop()
        QTimer.singleShot(2500, settle_loop.quit)
        try:
            settle_loop.exec()
        except Exception as error:
            _startup_trace(f"run: diagnose-window settle failed: {error!r}")
        _startup_trace("run: diagnose-window second pass")
        code = 0
        try:
            code = run_diagnose(app, window, output=target)
        except Exception as error:
            _startup_trace(f"run: diagnose-window final pass failed: {error!r}")
            _write_startup_error(f"diagnose-window: {error}")
            code = 2
        _startup_trace(f"run: diagnose-window wrote {target} (code={code})")
        sys.stdout.flush()
        os._exit(code)

    # Ранняя валидация запуска после обновления: если предыдущая версия упала
    # при старте (фаза "launching" без подтверждения "healthy") — спавним внешний
    # откат и тихо выходим. До admin-elevation/QApplication, чтобы сработать даже
    # если bootstrap или Qt падают.
    try:
        from zapret_zen.services.update_guard import evaluate_startup_update_state
        _startup_trace("run: update guard evaluating")
        if evaluate_startup_update_state() == "rollback":
            _startup_trace("run: update guard triggered rollback, exiting")
            return 0
    except Exception as guard_error:
        _startup_trace(f"run: update guard failed (continuing): {guard_error!r}")

    if not known.autostart_launch:
        _startup_trace("run: ensure_admin start")
        elevate_result = _ensure_admin_windows(runtime_argv)
        _startup_trace(f"run: ensure_admin result={elevate_result}")
        if elevate_result in (2, 3):
            return elevate_result
    elif not _is_admin_windows():
        _startup_trace("run: autostart-launch without admin, requesting elevation")
        elevate_result = _ensure_admin_windows(runtime_argv)
        _startup_trace(f"run: autostart-launch elevate result={elevate_result}")
        if elevate_result in (2, 3):
            return elevate_result

    _set_windows_app_id()
    _configure_frozen_window_environment()
    _self_heal_windows_install()
    from zapret_zen.services.updates import record_installed_build_stamp
    record_installed_build_stamp()
    _startup_trace("run: before QApplication")
    app = _ZapretApplication(sys.argv)
    _startup_trace("run: QApplication created")
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(branding.application_name())
    app.setOrganizationName("ZapretZen")
    app.setApplicationDisplayName(branding.application_name())
    if sys.platform.startswith("linux") and hasattr(app, "setDesktopFileName"):
        app.setDesktopFileName(_desktop_file_name())
    app_icon = _load_app_icon()
    _startup_trace(f"run: app_icon loaded={app_icon is not None}")
    if app_icon is not None:
        app.setWindowIcon(app_icon)
    instance_key = _single_instance_key()
    notify_message = b"PING" if known.autostart_launch else b"SHOW"
    # Claim the cross-platform lock and IPC name before bootstrap so two
    # simultaneous launches cannot both start duplicate Rust cores/services.
    instance_lock = _acquire_single_instance_lock(instance_key)
    if instance_lock is None:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if _notify_existing_instance(instance_key, notify_message):
                _startup_trace("run: existing instance notified, exiting")
                return 0
            time.sleep(0.05)
        message = f"Cannot acquire single-instance lock: {instance_key}"
        _startup_trace(f"run: {message}")
        _write_startup_error(message)
        return 3
    server = _create_single_instance_server(instance_key)
    if server is None:
        if _notify_existing_instance(instance_key, notify_message):
            instance_lock.release()
            _startup_trace("run: existing instance notified, exiting")
            return 0
        instance_lock.release()
        message = f"Cannot acquire single-instance lock: {instance_key}"
        _startup_trace(f"run: {message}")
        _write_startup_error(message)
        return 3
    app._single_instance_lock = instance_lock  # type: ignore[attr-defined]
    app._single_instance_server = server  # type: ignore[attr-defined]
    app._single_instance_window = None  # type: ignore[attr-defined]
    single_instance_pending_show = {"value": False}

    def _on_single_instance_connection() -> None:
        while server.hasPendingConnections():
            client = server.nextPendingConnection()
            if client is None:
                continue
            deadline = time.monotonic() + 0.35
            while client.bytesAvailable() <= 0 and time.monotonic() < deadline:
                client.waitForReadyRead(50)
            payload = bytes(client.readAll()).strip()
            if payload == b"SHOW":
                window = getattr(app, "_single_instance_window", None)
                if window is None:
                    # A second launch happened while bootstrap was still
                    # running; replay the activation once the window exists.
                    single_instance_pending_show["value"] = True
                else:
                    try:
                        window.restore_from_external_launch()
                    except Exception:
                        pass
            # "PING" (autostart) only needs to know another instance is alive.
            if payload:
                try:
                    client.write(b"OK")
                    client.flush()
                    client.waitForBytesWritten(200)
                except Exception:
                    pass
            client.disconnectFromServer()

    server.newConnection.connect(_on_single_instance_connection)

    def _close_single_instance_server() -> None:
        try:
            server.close()
        except Exception:
            pass
        try:
            QLocalServer.removeServer(instance_key)
        except Exception:
            pass
        try:
            instance_lock.release()
        except Exception:
            pass

    app.aboutToQuit.connect(_close_single_instance_server)

    class _BootstrapBridge(QObject):
        @Slot(object)
        def finish_bootstrap(self, bundle: object) -> None:
            from zapret_zen.ui.main_window import MainWindow
            from zapret_zen.services.backend_worker import BackendWorkerClient

            _startup_trace("finish_bootstrap: entered")
            if not isinstance(bundle, dict):
                raise RuntimeError("Bootstrap result is invalid")
            context = bundle.get("context")
            startup_snapshot = bundle.get("startup_snapshot")
            startup_show_onboarding = bool(bundle.get("startup_show_onboarding"))
            if context is None:
                raise RuntimeError("Application context is missing")
            settings = context.settings.get()
            if sys.platform.startswith("linux"):
                try:
                    context.autostart.repair_linux_entry()
                except Exception:
                    pass
            elif sys.platform == "darwin":
                try:
                    context.autostart.repair_macos_entry()
                except Exception:
                    pass
            actual_autostart = bool(context.autostart.is_enabled())
            if actual_autostart:
                try:
                    context.autostart.ensure_runs_elevated()
                except Exception:
                    pass
            if bool(settings.autostart_windows) != actual_autostart:
                context.settings.update(autostart_windows=actual_autostart)
                settings = context.settings.get()
            launch_hidden = bool(known.autostart_launch and settings.start_in_tray)
            if launch_hidden:
                startup_show_onboarding = False
            context.backend = None
            _startup_trace("finish_bootstrap: before MainWindow")
            window = MainWindow(
                context,
                launch_hidden=launch_hidden,
                startup_show_onboarding=startup_show_onboarding,
                startup_snapshot=startup_snapshot if isinstance(startup_snapshot, dict) else None,
                skip_autosettings=bool(known.skip_autosettings),
            )
            _startup_trace("finish_bootstrap: MainWindow created")
            if app_icon is not None:
                try:
                    window.setWindowIcon(app_icon)
                except Exception:
                    pass
            app._single_instance_window = window  # type: ignore[attr-defined]
            if single_instance_pending_show["value"]:
                single_instance_pending_show["value"] = False
                QTimer.singleShot(0, window.restore_from_external_launch)

            def _cleanup_before_quit() -> None:
                def _stop_runtime() -> None:
                    try:
                        if context.backend is not None:
                            context.backend.request_shutdown_background()
                        else:
                            context.logging.log(
                                "warning", "Cannot stop runtime: backend is unavailable"
                            )
                    except Exception:
                        pass
                    # The privileged worker deliberately outlives the GUI:
                    # it stops the engine with the sidecar shutdown above and
                    # then retires on its idle timeout. Keeping it alive means
                    # the next launch reuses the socket and asks for no password.

                try:
                    threading.Thread(
                        target=_stop_runtime,
                        name="zapret-zen-runtime-shutdown",
                        daemon=True,
                    ).start()
                except Exception:
                    pass

            app.aboutToQuit.connect(_cleanup_before_quit)
            bootstrap_autostart = bool(known.autostart_launch and settings.auto_run_components)
            if launch_hidden:
                _startup_trace("finish_bootstrap: hide window")
                window.hide()
            else:
                _startup_trace("finish_bootstrap: show window")
                window.show()
            _startup_trace("finish_bootstrap: after window visible call")

            def _probe_privileged_daemon() -> None:
                # Never elevate just because the GUI opened: the worker starts
                # on the first action that needs it (start engine, hosts, QUIC),
                # so browsing settings or an autostart launch stays password-free.
                try:
                    from zapret_zen.services import privileged_daemon

                    running = privileged_daemon.ping()
                    _startup_trace(f"privileged daemon: running={running}")
                except Exception as error:
                    _startup_trace(f"privileged daemon probe failed: {error!r}")

            if sys.platform.startswith("linux"):
                threading.Thread(
                    target=_probe_privileged_daemon,
                    name="zapret-zen-privileged-probe",
                    daemon=True,
                ).start()

            def _confirm_update_launch_healthy() -> None:
                try:
                    from zapret_zen.services.update_guard import confirm_launch_healthy
                    confirm_launch_healthy()
                    _startup_trace("update guard: launch confirmed healthy")
                except Exception as confirm_error:
                    _startup_trace(f"update guard: confirm failed: {confirm_error!r}")

            # Подтверждаем здоровый старт после того, как окно показано и прошёл
            # короткий grace-period (ловим краши сразу после show).
            QTimer.singleShot(4000, _confirm_update_launch_healthy)

            def _attach_backend_after_show() -> None:
                _startup_trace("attach_backend: start")
                bootstrap_tasks = (
                    [("start_enabled_components", {"autostart_only": True})] if bootstrap_autostart else None
                )
                backend = BackendWorkerClient(
                    app,
                    bootstrap_tasks=bootstrap_tasks,
                    logger=context.logging,
                )
                _startup_trace("attach_backend: client created")
                context.backend = backend
                window.attach_backend_client(backend)
                _startup_trace("attach_backend: attached")

            QTimer.singleShot(900, _attach_backend_after_show)
            _startup_trace("finish_bootstrap: backend attach scheduled")

            if sys.platform == "darwin":
                def _run_macos_startup_checks() -> None:
                    try:
                        from zapret_zen.services import macos_integration

                        macos_integration.run_startup_checks(
                            context.logging,
                            context.notifications,
                            context.paths,
                        )
                    except Exception as macos_error:  # noqa: BLE001
                        context.logging.log(
                            "warning",
                            "macOS startup checks failed",
                            error=str(macos_error),
                        )

                QTimer.singleShot(1200, _run_macos_startup_checks)

        @Slot(str)
        def fail_bootstrap(self, message: str) -> None:
            _startup_trace(f"finish_bootstrap: failed {message}")
            _write_startup_error(message or "Failed to prepare the application")
            QMessageBox.critical(
                None,
                branding.application_name(),
                message or "Failed to prepare the application",
            )
            app.quit()

    bootstrap_bridge = _BootstrapBridge()
    app._bootstrap_bridge = bootstrap_bridge  # type: ignore[attr-defined]

    def _bootstrap_on_main_thread() -> None:
        try:
            from zapret_zen.bootstrap import bootstrap_application, build_startup_snapshot

            _startup_trace("run: bootstrap main-thread start")
            context = bootstrap_application()

            # Фоновый авто-обновлёр: если на прошлом запуске тихо скачано
            # обновление — ставим его сейчас (бэкап + фаза installed + внешний
            # PS: замена каталога и авто-рестарт новой версии). При успехе
            # приложение молча завершается, не создавая MainWindow.
            try:
                from zapret_zen.services.update_auto import apply_pending_staged_update
                if apply_pending_staged_update(context):
                    _startup_trace("run: staged update applied, exiting for relaunch")
                    QTimer.singleShot(500, app.quit)
                    return
            except Exception as staged_error:
                _startup_trace(f"run: staged update apply failed (continuing): {staged_error!r}")

            startup_snapshot = build_startup_snapshot(context)
            startup_show_onboarding = _preload_startup_onboarding(
                context,
                launch_hidden=False,
                startup_snapshot=startup_snapshot,
            )
            _startup_trace("run: bootstrap main-thread ready")
            bootstrap_bridge.finish_bootstrap(
                {
                    "context": context,
                    "startup_snapshot": startup_snapshot,
                    "startup_show_onboarding": startup_show_onboarding,
                }
            )
        except Exception as error:
            bootstrap_bridge.fail_bootstrap(str(error))

    QTimer.singleShot(0, _bootstrap_on_main_thread)
    _startup_trace("run: bootstrap scheduled")
    return app.exec()

