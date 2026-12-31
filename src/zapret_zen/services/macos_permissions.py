"""macOS permission detection and user-facing authorization workflow.

The macOS backend from Step 2 never elevates itself: host changes (DNS via
``networksetup``, routes, PF, ``/etc/hosts``) require administrator/root
rights and, for packet interception, a signed Network Extension that this
project does not ship yet. This module turns those requirements into explicit,
testable states and provides a one-shot ``osascript`` authorization helper
(no persistent helper exists yet).

All host commands are injected through ``runner`` in tests; nothing here
touches the real system when a fake runner is supplied.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from zapret_zen.services import platform_compat as platform

MIN_SUPPORTED_MACOS_VERSION: tuple[int, int, int] = (12, 0, 0)
SUPPORTED_MACOS_ARCHES = ("arm64", "x86_64")


@dataclass(frozen=True)
class PlatformIssue:
    code: str
    message_ru: str
    message_en: str


@dataclass(frozen=True)
class PrivilegedRunResult:
    ok: bool
    status: str
    stdout: str = ""
    stderr: str = ""
    message: str = ""


@dataclass(frozen=True)
class PermissionRequirement:
    id: str
    title_ru: str
    title_en: str
    what_ru: str
    what_en: str
    why_ru: str
    why_en: str
    how_ru: str
    how_en: str
    status: str
    details: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_macos_version(value: str | None) -> tuple[int, int, int] | None:
    text = str(value or "").strip()
    if not text:
        return None
    parts = text.split(".")
    numbers: list[int] = []
    for part in parts[:3]:
        digits = "".join(ch for ch in part if ch.isdigit())
        if not digits:
            return None
        numbers.append(int(digits))
    while len(numbers) < 3:
        numbers.append(0)
    return tuple(numbers[:3])  # type: ignore[return-value]


def detect_macos_version(
    *,
    platform_version: str | None = None,
    runner: Callable[[list[str]], Any] | None = None,
) -> str:
    """Detect the macOS product version without trusting the Python build."""
    if platform_version is not None:
        return str(platform_version).strip()
    try:
        import platform as _platform

        value = str(_platform.mac_ver()[0] or "").strip()
    except Exception:
        value = ""
    if value:
        return value
    run = runner or _run_command
    try:
        proc = run(["sw_vers", "-productVersion"])
    except Exception:
        return ""
    if getattr(proc, "returncode", 1) != 0:
        return ""
    return str(getattr(proc, "stdout", "") or "").strip()


def is_supported_macos_version(version: str | None) -> bool:
    parsed = parse_macos_version(version)
    if parsed is None:
        return False
    return parsed >= MIN_SUPPORTED_MACOS_VERSION


def _format_version(version: tuple[int, int, int]) -> str:
    return ".".join(str(part) for part in version[:2])


def macos_support_issue(
    *,
    info: platform.PlatformInfo | None = None,
    version: str | None = None,
) -> PlatformIssue | None:
    """Return a blocking issue for an unsupported macOS environment."""
    info = info or platform.platform_info()
    if info.os_name != "macos":
        return None
    if info.arch not in SUPPORTED_MACOS_ARCHES:
        return PlatformIssue(
            code="unsupported_arch",
            message_ru=(
                f"Архитектура macOS «{info.arch}» не поддерживается. "
                "Поддерживаются Apple Silicon (arm64) и Intel (x86_64)."
            ),
            message_en=(
                f"The macOS architecture \"{info.arch}\" is not supported. "
                "Apple Silicon (arm64) and Intel (x86_64) are supported."
            ),
        )
    detected_version = version if version is not None else (info.version or detect_macos_version())
    parsed = parse_macos_version(detected_version)
    if parsed is not None and parsed < MIN_SUPPORTED_MACOS_VERSION:
        return PlatformIssue(
            code="unsupported_version",
            message_ru=(
                f"macOS {detected_version} не поддерживается. Требуется macOS "
                f"{_format_version(MIN_SUPPORTED_MACOS_VERSION)} или новее."
            ),
            message_en=(
                f"macOS {detected_version} is not supported. macOS "
                f"{_format_version(MIN_SUPPORTED_MACOS_VERSION)} or newer is required."
            ),
        )
    return None


def _run_command(argv: list[str], *, timeout: float = 15.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def osascript_path() -> str | None:
    candidate = shutil.which("osascript")
    if candidate:
        return candidate
    if Path("/usr/bin/osascript").is_file():
        return "/usr/bin/osascript"
    return None


def admin_group_member() -> bool:
    if not platform.IS_MACOS:
        return False
    try:
        import grp
        import pwd

        entry = pwd.getpwuid(os.geteuid())
        gids = set(os.getgroups()) | {os.getegid(), entry.pw_gid}
        group = grp.getgrnam("admin")
        return group.gr_gid in gids or entry.pw_name in group.gr_mem
    except Exception:
        return False


def launch_agents_writable() -> bool:
    target = platform.autostart_launch_agent_path().parent
    try:
        if target.is_dir():
            return os.access(target, os.W_OK)
        parent = target.parent
        return parent.is_dir() and os.access(parent, os.W_OK)
    except OSError:
        return False


def permission_requirements(
    *,
    version: str | None = None,
    admin_group: bool | None = None,
    root: bool | None = None,
) -> list[PermissionRequirement]:
    is_root = platform.is_root() if root is None else bool(root)
    in_admin = admin_group_member() if admin_group is None else bool(admin_group)
    osascript_available = bool(osascript_path())
    detected_version = version if version is not None else detect_macos_version()
    version_ok = is_supported_macos_version(detected_version) if detected_version else False
    version_details = detected_version or "unknown"
    admin_status = "granted" if is_root else ("authorization_required" if in_admin else "denied")
    admin_details = (
        "root"
        if is_root
        else (
            "admin group membership found; administrator authorization is available"
            if in_admin
            else "current user is not in the macOS admin group"
        )
    )
    return [
        PermissionRequirement(
            id="admin_privileges",
            title_ru="Права администратора macOS",
            title_en="macOS administrator privileges",
            what_ru=(
                "Приложению нужны права администратора для изменения системных настроек сети."
            ),
            what_en=(
                "The application needs administrator rights to change system network settings."
            ),
            why_ru=(
                "macOS разрешает менять DNS (networksetup), таблицы маршрутизации (route) и "
                "правила пакетного фильтра (pf) только с правами root/администратора. "
                "Без них изменения не применяются."
            ),
            why_en=(
                "macOS only allows DNS (networksetup), routing table (route) and packet filter "
                "(pf) changes with root/administrator rights. Without them changes are not applied."
            ),
            how_ru=(
                "Выполните действие с правами администратора (системный запрос авторизации) "
                "или запустите приложение с правами администратора."
            ),
            how_en=(
                "Run the action with administrator rights (macOS authorization prompt) or launch "
                "the application with administrator privileges."
            ),
            status=admin_status,
            details=admin_details,
        ),
        PermissionRequirement(
            id="system_dns",
            title_ru="Изменение системного DNS",
            title_en="System DNS changes",
            what_ru="DNS Manager меняет DNS-серверы активных сетевых служб через networksetup.",
            what_en="DNS Manager changes DNS servers of active network services via networksetup.",
            why_ru=(
                "Без прав администратора networksetup отклоняет изменение DNS; приложение не "
                "покажет DNS активным, если бэкенд не подтвердил запись."
            ),
            why_en=(
                "Without administrator rights networksetup rejects DNS changes; the app does not "
                "report DNS as active unless the backend confirmed the change."
            ),
            how_ru=(
                "Запросите права администратора при запуске DNS Manager или используйте "
                "приложение от администратора."
            ),
            how_en=(
                "Request administrator authorization when starting DNS Manager or run the "
                "application as an administrator."
            ),
            status=admin_status,
            details=admin_details,
        ),
        PermissionRequirement(
            id="routing_firewall",
            title_ru="Маршрутизация и PF",
            title_en="Routing and PF firewall",
            what_ru="Маршруты и правила PF требуют запуска с правами администратора.",
            what_en="Routes and PF rules require administrator privileges.",
            why_ru=(
                "Команды route и pfctl меняют сетевую конфигурацию системы и доступны только root."
            ),
            why_en="The route and pfctl commands modify host networking and are root-only.",
            how_ru="Используйте системную авторизацию администратора для этих операций.",
            how_en="Use the macOS administrator authorization prompt for these operations.",
            status=admin_status,
            details=admin_details,
        ),
        PermissionRequirement(
            id="capture_engine",
            title_ru="Движок захвата пакетов (utunws2)",
            title_en="Packet capture engine (utunws2)",
            what_ru=(
                "macOS использует utunws2: zapret2 с транспортом utun + PF route-to + /dev/bpf."
            ),
            what_en=(
                "macOS uses utunws2: zapret2 with utun + PF route-to + /dev/bpf transport."
            ),
            why_ru=(
                "Для открытия utun, настройки PF route-to и /dev/bpf нужен однократный запрос "
                "прав администратора macOS; затем движок работает от имени пользователя."
            ),
            why_en=(
                "Opening utun, configuring PF route-to and /dev/bpf requires a one-shot macOS "
                "administrator authorization; the engine then drops to the desktop user."
            ),
            how_ru=(
                "Разрешите запрос администратора при запуске компонента Zapret. Watchdog сбросит "
                "PF и восстановит сеть после остановки движка или приложения."
            ),
            how_en=(
                "Approve the administrator prompt when starting Zapret. The watchdog flushes PF "
                "and restores networking when the engine or application exits."
            ),
            status=(
                "granted"
                if (platform.IS_MACOS and platform.CAPTURE_ENGINE_AVAILABLE and is_root)
                else (
                    "authorization_required"
                    if in_admin
                    else "denied"
                )
            ),
            details="capture=utun; engine=utunws2; PF route-to + BPF",
        ),
        PermissionRequirement(
            id="autostart",
            title_ru="Автозапуск (LaunchAgent)",
            title_en="Autostart (LaunchAgent)",
            what_ru="Автозапуск создаёт LaunchAgent в ~/Library/LaunchAgents.",
            what_en="Autostart creates a LaunchAgent in ~/Library/LaunchAgents.",
            why_ru="LaunchAgent загружается через launchctl в сеансе пользователя.",
            why_en="The LaunchAgent is loaded through launchctl in the user session.",
            how_ru="Убедитесь, что пользователь может писать в ~/Library/LaunchAgents.",
            how_en="Make sure the user can write to ~/Library/LaunchAgents.",
            status="granted" if launch_agents_writable() else "denied",
            details=str(platform.autostart_launch_agent_path()),
        ),
        PermissionRequirement(
            id="network_extension",
            title_ru="Network Extension",
            title_en="Network Extension",
            what_ru="Прозрачный прокси/туннель macOS требует подписанного расширения.",
            what_en="A macOS transparent proxy/tunnel requires a signed extension.",
            why_ru=(
                "Приложению нужен платный Apple Developer аккаунт, entitlement и одобрение "
                "пользователя в «Системных настройках»."
            ),
            why_en=(
                "It requires a paid Apple Developer account, an entitlement and user approval in "
                "System Settings."
            ),
            how_ru="В этой версии расширение не поставляется; функция недоступна.",
            how_en="This build does not ship the extension; the feature is unavailable.",
            status="unavailable",
            details="not implemented/signed in this release",
        ),
        PermissionRequirement(
            id="macos_version",
            title_ru="Поддерживаемая версия macOS",
            title_en="Supported macOS version",
            what_ru="Проверка минимальной версии macOS.",
            what_en="Minimum macOS version check.",
            why_ru="Для PySide6 и сетевых API требуется macOS 12 или новее.",
            why_en="PySide6 and the networking APIs require macOS 12 or newer.",
            how_ru="Обновите macOS до поддерживаемой версии.",
            how_en="Update macOS to a supported version.",
            status="granted" if (version_ok or not detected_version) else "unsupported",
            details=version_details,
        ),
    ]


def permission_snapshot(
    *,
    version: str | None = None,
    admin_group: bool | None = None,
    root: bool | None = None,
) -> dict[str, Any]:
    info = platform.platform_info()
    detected_version = version if version is not None else detect_macos_version()
    issue = macos_support_issue(info=info, version=detected_version)
    requirements = permission_requirements(
        version=detected_version,
        admin_group=admin_group,
        root=root,
    )
    return {
        "platform": info.identifier,
        "os": info.os_name,
        "arch": info.arch,
        "process_arch": info.process_arch,
        "rosetta": info.is_rosetta,
        "macos_version": detected_version,
        "supported": issue is None,
        "issue": asdict(issue) if issue is not None else None,
        "supported_arch": info.arch in SUPPORTED_MACOS_ARCHES,
        "minimum_version": _format_version(MIN_SUPPORTED_MACOS_VERSION),
        "is_root": platform.is_root() if root is None else bool(root),
        "admin_group": admin_group_member() if admin_group is None else bool(admin_group),
        "osascript_available": bool(osascript_path()),
        "capture_engine_available": bool(platform.IS_MACOS and platform.CAPTURE_ENGINE_AVAILABLE),
        "requirements": [item.as_dict() for item in requirements],
    }


def requirement_by_id(
    requirement_id: str,
    *,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    data = snapshot if snapshot is not None else permission_snapshot()
    for item in data.get("requirements", []) or []:
        if isinstance(item, dict) and item.get("id") == requirement_id:
            return item
    return None


def permission_requirement_for_action(action: str) -> str:
    normalized = str(action or "").strip().lower()
    known = {
        "admin_privileges",
        "system_dns",
        "routing_firewall",
        "capture_engine",
        "autostart",
        "network_extension",
        "macos_version",
    }
    if normalized in known:
        return normalized
    if normalized in {"dns", "dns-manager", "dns_apply", "dns_restore", "dns_reset"}:
        return "system_dns"
    if normalized in {"quic", "pf", "route", "routing", "firewall"}:
        return "routing_firewall"
    if normalized in {"hosts", "write_hosts"}:
        return "admin_privileges"
    if normalized in {"zapret", "engine", "capture"}:
        return "capture_engine"
    if normalized in {"autostart"}:
        return "autostart"
    if normalized in {"network_extension", "proxy"}:
        return "network_extension"
    return "admin_privileges"


def is_permission_error(message: object) -> bool:
    text = str(message or "").lower()
    if not text:
        return False
    markers = (
        "permission denied",
        "operation not permitted",
        "not authorized",
        "access denied",
        "must be run as root",
        "requires root",
        "administrator privileges",
        "недостаточно прав",
        "требуются права администратора",
        "доступ запрещён",
        "доступ запрещен",
    )
    return any(marker in text for marker in markers)


def _applescript_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_osascript_command(command: list[str], *, env: dict[str, str] | None = None) -> str:
    """Build the AppleScript source for one privileged shell command."""
    shell_command = shlex.join([str(part) for part in command])
    if env:
        assignments = " ".join(
            f"{key}={shlex.quote(str(value))}" for key, value in sorted(env.items())
        )
        shell_command = f"env {assignments} {shell_command}"
    return f"do shell script {_applescript_quote(shell_command)} with administrator privileges"


def run_with_administrator_privileges(
    command: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = 120.0,
    runner: Callable[..., Any] | None = None,
    macos: bool | None = None,
) -> PrivilegedRunResult:
    """Run one command with the macOS authorization prompt (one-shot).

    The current process is NOT elevated; only the spawned shell command runs
    as root after the user approves the system prompt. There is no persistent
    helper on macOS, so callers must use this only for explicit actions.
    """
    is_macos = platform.IS_MACOS if macos is None else bool(macos)
    if not is_macos:
        return PrivilegedRunResult(
            False,
            "unavailable",
            message="Авторизация администратора доступна только на macOS.",
        )
    executable = osascript_path() if runner is None else "/usr/bin/osascript"
    if not executable:
        return PrivilegedRunResult(
            False,
            "unavailable",
            message="osascript не найден: системная авторизация macOS недоступна.",
        )
    script = build_osascript_command(command, env=env)
    argv = [executable, "-e", script]
    try:
        if runner is not None:
            proc = runner(argv)
        else:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
    except subprocess.TimeoutExpired:
        return PrivilegedRunResult(
            False,
            "timeout",
            message="Запрос прав администратора не завершён по таймауту.",
        )
    except OSError as error:
        return PrivilegedRunResult(
            False,
            "unavailable",
            message=f"Не удалось запустить osascript: {error}",
        )
    stdout = str(getattr(proc, "stdout", "") or "")
    stderr = str(getattr(proc, "stderr", "") or "")
    returncode = int(getattr(proc, "returncode", 1) or 0)
    if returncode == 0:
        return PrivilegedRunResult(True, "ok", stdout=stdout, stderr=stderr)
    detail = (stderr or stdout or "").strip()
    lowered = detail.lower()
    if "user canceled" in lowered or "user cancelled" in lowered or "-128" in lowered:
        return PrivilegedRunResult(
            False,
            "cancelled",
            stdout=stdout,
            stderr=stderr,
            message="Авторизация отменена пользователем.",
        )
    if "not authorized" in lowered or "permission denied" in lowered or "not permitted" in lowered:
        return PrivilegedRunResult(
            False,
            "denied",
            stdout=stdout,
            stderr=stderr,
            message=f"macOS отклонила авторизацию администратора: {detail}".strip(),
        )
    message = "macOS не выполнила привилегированную операцию"
    if detail:
        message = f"{message}: {detail}"
    return PrivilegedRunResult(False, "failed", stdout=stdout, stderr=stderr, message=message)


def request_admin_permission(*, runner: Callable[..., Any] | None = None) -> PrivilegedRunResult:
    """Ask macOS to authorize an administrator action without changing state."""
    return run_with_administrator_privileges(
        ["/usr/bin/true"],
        runner=runner,
    )


def system_settings_url(pane: str = "network") -> str:
    urls = {
        "network": "x-apple.systempreferences:com.apple.Network-Settings.extension",
        "privacy": "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension",
        "security": "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension",
        "users": "x-apple.systempreferences:com.apple.Users-Groups-Settings.extension",
        "login_items": "x-apple.systempreferences:com.apple.LoginItems-Settings.extension",
    }
    return urls.get(pane, urls["network"])


def open_system_settings(pane: str = "network") -> bool:
    url = system_settings_url(pane)
    opener = shutil.which("open") or "/usr/bin/open"
    try:
        proc = subprocess.run(
            [opener, url],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


class PermissionPromptTracker:
    """Persists which permission prompt was already shown to avoid nagging."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict[str, Any]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass

    def should_prompt(
        self,
        requirement_id: str,
        *,
        reason: str = "",
        force: bool = False,
    ) -> bool:
        if force:
            return True
        entry = self._load().get(requirement_id)
        if not isinstance(entry, dict):
            return True
        return str(entry.get("reason", "")) != str(reason or "")

    def mark_prompted(self, requirement_id: str, *, reason: str = "") -> None:
        data = self._load()
        data[requirement_id] = {
            "reason": str(reason or ""),
            "prompted_at": datetime.now(timezone.utc).isoformat(),
        }
        self._save(data)

    def clear(self, requirement_id: str | None = None) -> None:
        if requirement_id is None:
            self._save({})
            return
        data = self._load()
        if requirement_id in data:
            data.pop(requirement_id, None)
            self._save(data)
