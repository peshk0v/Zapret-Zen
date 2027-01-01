from __future__ import annotations

from pathlib import Path
import os
import plistlib
import shlex
import shutil
from subprocess import CompletedProcess
import subprocess
import sys

from zapret_zen import branding
from zapret_zen.runtime_env import (
    homebrew_stable_path,
    is_appimage,
    is_homebrew_path,
)
from zapret_zen.services import platform_compat as platform
from zapret_zen.services.logging_service import LoggingManager

if platform.IS_WINDOWS:
    import winreg


# One user-facing "Autostart" checkbox controls the complete startup
# behaviour: the OS login entry (``autostart_windows``), hiding the window to
# the tray on an autostart launch (``start_in_tray``) and starting the enabled
# application components with the autostart launch (``auto_run_components``).
# The individual keys stay in settings.json so existing profiles keep working.
AUTOSTART_SETTING_KEYS: tuple[str, ...] = (
    "autostart_windows",
    "start_in_tray",
    "auto_run_components",
)


def combined_autostart_enabled(settings: object, *, os_enabled: bool | None = None) -> bool:
    """Return whether the combined Autostart switch is enabled.

    ``autostart_windows`` is the stored OS login-entry flag (the historical
    name is kept for configuration compatibility).  The tray/component flags
    are part of the combined startup behaviour and are written together when
    the single checkbox changes, while legacy profiles that only set some of
    them are not silently rewritten on unrelated settings saves.
    """
    enabled = bool(getattr(settings, "autostart_windows", False))
    if os_enabled is not None:
        return enabled and bool(os_enabled)
    return enabled


def autostart_settings_payload(enabled: bool) -> dict[str, bool]:
    """Settings keys written when the single Autostart checkbox changes."""
    state = bool(enabled)
    return {key: state for key in AUTOSTART_SETTING_KEYS}


def _is_python_executable(path: Path) -> bool:
    name = path.name.lower()
    return name.startswith("python") or name in {"py", "pypy", "pypy3"}


def _current_uid() -> int:
    """Return the POSIX user id, or 0 on platforms without ``os.getuid``."""
    getter = getattr(os, "getuid", None)
    return int(getter()) if callable(getter) else 0


class AutostartManager:
    """Автозапуск приложения при входе в систему.

    Windows: планировщик задач с повышением прав, затем ключ ``Run``.
    Linux: XDG-файл ``~/.config/autostart/zapret-zen.desktop``. Сам GUI
    запускается от пользователя; привилегии на nfqws2 выдаёт polkit.
    """

    RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
    LEGACY_APP_NAMES = ("ZapretHub", "Zapret-Zen")

    @property
    def APP_NAME(self) -> str:
        return branding.windows_autostart_name()

    @property
    def TASK_NAME(self) -> str:
        return branding.windows_autostart_name()

    def _owned_run_entry_names(self) -> tuple[str, ...]:
        names = [branding.windows_autostart_name()]
        if not branding.single_instance_suffix():
            names.extend(["ZapretZen", *self.LEGACY_APP_NAMES])
        return tuple(dict.fromkeys(names))

    def __init__(self, logging: LoggingManager) -> None:
        self.logging = logging

    # -- публичный API ----------------------------------------------------

    def is_enabled(self) -> bool:
        if platform.IS_WINDOWS:
            return self._task_exists() or self._run_entry_exists()
        if platform.IS_MACOS:
            return self._macos_entry_is_valid()
        return self._linux_entry_is_valid()

    def has_entry(self) -> bool:
        """Whether an OS login entry file/task exists (even if it is stale)."""
        if platform.IS_WINDOWS:
            return self._task_exists() or self._run_entry_exists()
        if platform.IS_MACOS:
            return platform.autostart_launch_agent_path().is_file()
        return platform.autostart_desktop_path().is_file()

    def set_enabled(self, enabled: bool) -> bool:
        """Apply ``enabled`` and return the resulting *actual* enabled state.

        Callers compare the result with the requested state to detect failures
        (including a failed disable), so the return value must never be a
        plain "operation succeeded" flag.
        """
        if platform.IS_WINDOWS:
            return self._set_enabled_windows(enabled)
        if platform.IS_MACOS:
            return self._set_enabled_macos(enabled)
        return self._set_enabled_linux(enabled)

    def ensure_runs_elevated(self) -> None:
        """Windows: перенести автозапуск в задачу с высокими правами.

        На Linux GUI намеренно не запускается от root, поэтому миграция не
        нужна: движок поднимается через pkexec по требованию.
        """
        if not platform.IS_WINDOWS:
            return
        if not self._task_exists():
            if not self._run_entry_exists():
                return
            command = self._build_command()
            if self._create_task(command):
                self._remove_legacy_run_entries()
                self.logging.log("info", "Windows autostart migrated from Run entry to scheduled task")
            return
        self._create_task(self._build_command())

    # -- macOS: LaunchAgent ----------------------------------------------

    @property
    def MACOS_LABEL(self) -> str:
        return platform.macos_launch_agent_label()

    def _macos_program_arguments(self) -> list[str]:
        executable = Path(sys.executable)
        if is_homebrew_path(executable):
            stable = homebrew_stable_path(executable, prefer_bin=True) or executable
            executable = stable
        if not _is_python_executable(executable) and executable.suffix.lower() != ".exe":
            return [str(executable), "--autostart-launch"]
        main_module = Path(__file__).resolve().parents[1] / "main.py"
        return [str(executable), str(main_module), "--autostart-launch"]

    def _macos_render_plist(self) -> bytes:
        logs_dir = platform.user_logs_root()
        program_args = self._macos_program_arguments()
        payload = {
            "Label": self.MACOS_LABEL,
            "ProgramArguments": program_args,
            "RunAtLoad": True,
            "KeepAlive": False,
            "ProcessType": "Interactive",
            "StandardOutPath": str(logs_dir / "autostart.log"),
            "StandardErrorPath": str(logs_dir / "autostart.log"),
        }
        return plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=False)

    def _launchctl(self, args: list[str]) -> CompletedProcess[str]:
        launchctl = shutil.which("launchctl") or "/bin/launchctl"
        return subprocess.run(
            [launchctl, *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )

    def _macos_launchctl_loaded(self) -> bool:
        if not platform.IS_MACOS:
            return False
        try:
            proc = self._launchctl(["print", f"gui/{_current_uid()}/{self.MACOS_LABEL}"])
        except Exception:
            return False
        return proc.returncode == 0

    def _macos_entry_is_valid(self) -> bool:
        target = platform.autostart_launch_agent_path()
        if not target.is_file():
            return False
        try:
            payload = plistlib.loads(target.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            return False
        if not isinstance(payload, dict):
            return False
        if str(payload.get("Label", "") or "") != self.MACOS_LABEL:
            return False
        args = payload.get("ProgramArguments")
        if not isinstance(args, list) or not args:
            return False
        program = str(args[0] or "").strip()
        if not program:
            return False
        if not (Path(program).is_file() or shutil.which(program)):
            return False
        return True

    def _macos_bootstrap(self) -> bool:
        target = platform.autostart_launch_agent_path()
        if self._macos_launchctl_loaded():
            return True
        try:
            proc = self._launchctl(["bootstrap", f"gui/{_current_uid()}", str(target)])
        except Exception as error:
            self.logging.log("warning", "launchctl bootstrap failed", error=str(error))
            return False
        if proc.returncode == 0:
            return True
        detail = (proc.stderr or proc.stdout or "").strip()
        lowered = detail.lower()
        if "already" in lowered or "service already loaded" in lowered or "bootstrap failed: 5" in lowered:
            return self._macos_launchctl_loaded() or proc.returncode == 0
        if "bootstrap failed: 5" in lowered:
            return self._macos_launchctl_loaded()
        self.logging.log(
            "warning",
            "launchctl bootstrap rejected LaunchAgent",
            error=detail,
            path=str(target),
        )
        return False

    def _set_enabled_macos(self, enabled: bool) -> bool:
        target = platform.autostart_launch_agent_path()
        if not enabled:
            try:
                proc = self._launchctl(["bootout", f"gui/{_current_uid()}/{self.MACOS_LABEL}"])
                if proc.returncode != 0:
                    detail = (proc.stderr or proc.stdout or "").strip()
                    lowered = detail.lower()
                    if detail and "could not find service" not in lowered and "no such process" not in lowered:
                        self.logging.log(
                            "warning",
                            "launchctl bootout returned an error",
                            error=detail,
                        )
            except Exception as error:
                self.logging.log("warning", "launchctl bootout failed", error=str(error))
            try:
                target.unlink(missing_ok=True)
            except OSError as error:
                self.logging.log("warning", "Failed to remove LaunchAgent", error=str(error))
            actual = self.is_enabled()
            if actual:
                self.logging.log(
                    "warning",
                    "macOS LaunchAgent still present after disable",
                    path=str(target),
                )
            else:
                self.logging.log("info", "macOS autostart disabled", path=str(target))
            return actual
        try:
            logs_dir = platform.user_logs_root()
            logs_dir.mkdir(parents=True, exist_ok=True)
            target.parent.mkdir(parents=True, exist_ok=True)
            data = self._macos_render_plist()
            temp = target.with_suffix(".plist.tmp")
            temp.write_bytes(data)
            temp.chmod(0o644)
            os.replace(temp, target)
        except OSError as error:
            self.logging.log("warning", "Failed to write LaunchAgent", error=str(error))
            return self.is_enabled()
        if not self._macos_entry_is_valid():
            self.logging.log(
                "warning",
                "LaunchAgent was written but its program does not resolve",
                path=str(target),
            )
            return False
        loaded = self._macos_bootstrap()
        if not loaded:
            self.logging.log(
                "error",
                "macOS rejected LaunchAgent bootstrap",
                path=str(target),
            )
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            return False
        actual = self._macos_entry_is_valid() and self._macos_launchctl_loaded()
        if actual:
            self.logging.log("info", "macOS autostart enabled", path=str(target))
        else:
            self.logging.log(
                "warning",
                "macOS LaunchAgent is not loaded after bootstrap",
                path=str(target),
            )
        return actual

    def repair_macos_entry(self) -> bool:
        """Rewrite a stale macOS LaunchAgent program path if needed."""
        if not platform.IS_MACOS:
            return False
        target = platform.autostart_launch_agent_path()
        if not target.is_file():
            return False
        try:
            payload = plistlib.loads(target.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            payload = {}
        expected = self._macos_program_arguments()
        if isinstance(payload, dict) and payload.get("ProgramArguments") == expected:
            return False
        try:
            logs_dir = platform.user_logs_root()
            logs_dir.mkdir(parents=True, exist_ok=True)
            temp = target.with_suffix(".plist.tmp")
            temp.write_bytes(self._macos_render_plist())
            temp.chmod(0o644)
            os.replace(temp, target)
        except OSError:
            return False
        self._launchctl(["bootout", f"gui/{_current_uid()}/{self.MACOS_LABEL}"])
        self._macos_bootstrap()
        self.logging.log("info", "macOS autostart LaunchAgent repaired", path=str(target))
        return True

    # -- Linux: XDG autostart --------------------------------------------

    def _linux_command(self) -> str:
        if platform.IS_LINUX and is_appimage():
            # An AppImage is a single file: autostart must launch the same
            # image, not a "zapret-zen" command that is not on PATH. APPIMAGE
            # is normally set by the AppImage runtime; ARGV0 is a fallback for
            # launchers that invoke AppRun slightly differently.
            for env_name in ("APPIMAGE", "ARGV0"):
                appimage = os.environ.get(env_name, "").strip()
                if appimage and Path(appimage).is_file():
                    return platform.desktop_exec_quote(appimage)
            self.logging.log(
                "warning",
                "Cannot resolve the AppImage path for autostart",
            )
            return ""
        executable = Path(sys.executable)
        if platform.IS_LINUX and is_homebrew_path(executable):
            # Linuxbrew/Homebrew: never point autostart at a versioned Cellar
            # path (it disappears on `brew upgrade`), and never use pkexec or
            # sudo here — the GUI must start as the logged-in user.
            return self._linuxbrew_command(executable)
        if self._linux_is_installed():
            # Always go through /usr/bin/<channel launcher>: the wrapper
            # exports the install marker that the updater and autostart rely on.
            return branding.linux_desktop_id()
        if platform.IS_LINUX and not _is_python_executable(executable):
            return platform.desktop_exec_quote(str(executable))
        main_module = Path(__file__).resolve().parents[1] / "main.py"
        python = platform.desktop_exec_quote(str(executable))
        module = platform.desktop_exec_quote(str(main_module))
        return f"{python} {module}"

    def _linuxbrew_command(self, executable: Path) -> str:
        """Autostart command for a Homebrew/Linuxbrew installation.

        Resolves the prefix from the executable path (no hardcoded home or
        `/home/linuxbrew`), prefers the stable `bin/` or `opt/` launcher and
        launches the GUI directly as the regular user.
        """
        python_launcher = _is_python_executable(executable)
        stable = homebrew_stable_path(executable, prefer_bin=not python_launcher)
        if stable is None:
            stable = homebrew_stable_path(executable)
        target = stable or executable
        if not python_launcher:
            return platform.desktop_exec_quote(str(target))
        main_module = Path(__file__).resolve().parents[1] / "main.py"
        stable_module = homebrew_stable_path(main_module) or main_module
        python = platform.desktop_exec_quote(str(target))
        module = platform.desktop_exec_quote(str(stable_module))
        return f"{python} {module}"

    def repair_linux_entry(self) -> bool:
        """Rewrite an existing AppImage autostart entry whose target is stale.

        Older entries could point at ``zapret-zen`` (not on PATH for an
        AppImage) or at a previous AppImage path. Preserve the user's enabled
        state by repairing the file in place instead of silently disabling it.
        """
        if not platform.IS_LINUX:
            return False
        target = platform.autostart_desktop_path()
        if not target.is_file():
            return False
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        if "--autostart-launch" not in text:
            return False
        if "X-GNOME-Autostart-enabled=false" in text:
            return False
        command = self._linux_command()
        if not command:
            return False
        if self._linux_entry_is_valid():
            # Repair a stale versioned Homebrew Cellar path even while the old
            # keg still exists: brew upgrades replace the current version.
            if f"Exec={command} --autostart-launch" in text:
                return False
            existing = self._linux_entry_exec_line(text)
            if not existing or not (
                is_homebrew_path(existing) or is_homebrew_path(command)
            ):
                return False
        try:
            target.write_text(self._render_desktop_entry(), encoding="utf-8")
            target.chmod(0o644)
        except OSError:
            return False
        self.logging.log(
            "info",
            "Linux autostart entry repaired",
            path=str(target),
            command=command,
        )
        return True

    @staticmethod
    def _linux_entry_exec_line(text: str) -> str:
        for line in text.splitlines():
            if line.startswith("Exec="):
                return line[len("Exec=") :].strip()
        return ""

    @staticmethod
    def _linux_is_installed() -> bool:
        if any(
            os.environ.get(name)
            for name in ("ZAPRET_ZEN_INSTALLED", "ZAPRET_ZEN_PACKAGE_FORMAT", "ZAPRET_ZEN_AUR_INSTALL")
        ):
            return True
        if is_homebrew_path(sys.executable):
            return True
        if not getattr(sys, "frozen", False):
            return False
        executable = Path(sys.executable).resolve()
        return any(root in executable.parents for root in (Path("/usr/lib"), Path("/usr/bin"), Path("/opt")))

    def _linux_entry_is_valid(self) -> bool:
        """An existing entry counts only while enabled and its command resolves."""
        target = platform.autostart_desktop_path()
        if not target.is_file():
            return False
        try:
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return True
        disabled = False
        exec_line = ""
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("Hidden="):
                if stripped.split("=", 1)[1].strip().lower() == "true":
                    disabled = True
            elif stripped.startswith("X-GNOME-Autostart-enabled="):
                if stripped.split("=", 1)[1].strip().lower() == "false":
                    disabled = True
            elif line.startswith("Exec="):
                exec_line = line
        if disabled:
            return False
        if not exec_line:
            return False
        try:
            argv = shlex.split(exec_line[len("Exec=") :].strip(), posix=True)
        except ValueError:
            return False
        if not argv:
            return False
        command = argv[0]
        if shutil.which(command) or Path(command).is_file():
            return True
        if command == branding.linux_desktop_id() and self._linux_is_installed():
            return True
        return False

    def _set_enabled_linux(self, enabled: bool) -> bool:
        target = platform.autostart_desktop_path()
        if not enabled:
            try:
                target.unlink(missing_ok=True)
            except OSError as error:
                self.logging.log("warning", "Failed to remove autostart entry", error=str(error))
                return self.is_enabled()
            actual = self.is_enabled()
            if actual:
                self.logging.log(
                    "warning", "Linux autostart entry still present after disable", path=str(target)
                )
            else:
                self.logging.log("info", "Linux autostart disabled", path=str(target))
            return actual
        command = self._linux_command()
        if not command:
            self.logging.log(
                "warning",
                "Failed to enable autostart: launch command is unavailable",
            )
            return self.is_enabled()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(self._render_desktop_entry(), encoding="utf-8")
            target.chmod(0o644)
        except OSError as error:
            self.logging.log("warning", "Failed to write autostart entry", error=str(error))
            return self.is_enabled()
        actual = self.is_enabled()
        if not actual:
            self.logging.log(
                "warning",
                "Linux autostart entry was written but its command does not resolve",
                path=str(target),
            )
        else:
            self.logging.log("info", "Linux autostart enabled", path=str(target))
        return actual

    def _render_desktop_entry(self) -> str:
        return (
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={branding.application_name()}\n"
            "Comment=DPI bypass and network utilities\n"
            f"Exec={self._linux_command()} --autostart-launch\n"
            "Icon=zapret-zen\n"
            "Terminal=false\n"
            "Categories=Network;Utility;\n"
            "X-GNOME-Autostart-enabled=true\n"
            "X-GNOME-Autostart-Delay=5\n"
            "StartupNotify=false\n"
        )

    # -- Windows: планировщик и реестр -----------------------------------

    def _set_enabled_windows(self, enabled: bool) -> bool:
        command = self._build_command()
        self._remove_legacy_run_entries()
        self._delete_task()
        result = False
        if enabled:
            result = self._create_task(command)
            if not result:
                result = self._set_run_entry(command)
        else:
            result = self.is_enabled()
        self.logging.log("info", "Windows autostart changed", enabled=enabled, actual=result, command=command if enabled else "")
        return result

    def _build_command(self) -> str:
        executable = Path(sys.executable)
        if executable.suffix.lower() == ".exe" and executable.name.lower() != "python.exe":
            return f'"{executable}" --autostart-launch'
        main_module = Path(__file__).resolve().parents[1] / "main.py"
        return f'"{executable}" "{main_module}" --autostart-launch'

    def _task_exists(self) -> bool:
        proc = self._run_schtasks(["/Query", "/TN", self.TASK_NAME])
        return proc.returncode == 0

    def _run_entry_exists(self) -> bool:
        if not platform.IS_WINDOWS:
            return False
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.RUN_KEY, 0, winreg.KEY_READ) as key:
                for name in self._owned_run_entry_names():
                    try:
                        value, _ = winreg.QueryValueEx(key, name)
                    except FileNotFoundError:
                        continue
                    if str(value or "").strip():
                        return True
        except FileNotFoundError:
            return False
        return False

    def _create_task(self, command: str) -> bool:
        proc = self._run_schtasks(
            [
                "/Create",
                "/F",
                "/SC",
                "ONLOGON",
                "/TN",
                self.TASK_NAME,
                "/TR",
                command,
                "/RL",
                "HIGHEST",
                "/IT",
            ]
        )
        if proc.returncode != 0:
            self.logging.log("warning", "Failed to create autostart task", error=(proc.stderr or proc.stdout or "").strip())
            return False
        return True

    def _delete_task(self) -> None:
        if not platform.IS_WINDOWS:
            return
        proc = self._run_schtasks(["/Delete", "/F", "/TN", self.TASK_NAME])
        if proc.returncode != 0:
            self.logging.log("warning", "Failed to delete autostart task (may require admin)", error=(proc.stderr or proc.stdout or "").strip())

    def _run_schtasks(self, args: list[str]) -> CompletedProcess[str]:
        proc = subprocess.run(
            ["schtasks", *args],
            capture_output=True,
            text=False,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return CompletedProcess(
            proc.args,
            proc.returncode,
            self._decode_process_output(proc.stdout),
            self._decode_process_output(proc.stderr),
        )

    @staticmethod
    def _decode_process_output(output: bytes | None) -> str:
        if not output:
            return ""
        for encoding in ("utf-8-sig", "cp866", "cp1251", "mbcs"):
            try:
                return output.decode(encoding)
            except UnicodeDecodeError:
                continue
            except LookupError:
                continue
        return output.decode("utf-8", errors="replace")

    def _set_run_entry(self, command: str) -> bool:
        if not platform.IS_WINDOWS:
            return False
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self.RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, self.APP_NAME, 0, winreg.REG_SZ, command)
            return self._run_entry_exists()
        except OSError as error:
            self.logging.log("warning", "Failed to create autostart Run entry", error=str(error))
            return False

    def _remove_legacy_run_entries(self) -> None:
        if not platform.IS_WINDOWS:
            return
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                for name in self._owned_run_entry_names():
                    try:
                        winreg.DeleteValue(key, name)
                    except FileNotFoundError:
                        pass
        except FileNotFoundError:
            return
