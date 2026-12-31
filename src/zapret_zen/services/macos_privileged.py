"""One-shot privileged actions for macOS via the hidden application entry point.

macOS has no persistent root helper yet (Step 2 blocker). For explicit,
user-approved actions the application re-invokes itself through
``osascript ... with administrator privileges`` and executes a narrow,
allowlisted request in ``--macos-privileged-action`` mode. The request carries
explicit paths and content, is written with mode 0600, and uses the same Rust
core networking backend from Step 2.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from zapret_zen.services import macos_permissions
from zapret_zen.services import platform_compat as platform

ALLOWED_ACTIONS = frozenset(
    {
        "dns_snapshot",
        "dns_apply",
        "dns_restore",
        "dns_reset",
        "dns_flush_cache",
        "write_hosts",
        "capture_start",
    }
)


@dataclass(frozen=True)
class PrivilegedActionResult:
    ok: bool
    status: str
    result: Any = None
    message: str = ""

    def as_response(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "result": self.result,
            "message": self.message,
        }


def _validate_request(request: Any) -> tuple[str, dict[str, Any]]:
    if not isinstance(request, dict):
        raise ValueError("request must be a JSON object")
    action = str(request.get("action", "") or "").strip()
    if action not in ALLOWED_ACTIONS:
        raise ValueError(f"privileged action is not allowed: {action}")
    payload = request.get("payload")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    return action, payload


def _write_hosts_atomically(path: Path, content: str) -> None:
    target = Path(path)
    mode = 0o644
    try:
        mode = target.stat().st_mode & 0o777
    except OSError:
        pass
    directory = target.parent
    fd, temp_name = tempfile.mkstemp(
        prefix=".zapret-zen-hosts-",
        dir=str(directory),
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(str(content))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_path, mode)
        os.replace(temp_path, target)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def execute_request(request: dict[str, Any]) -> dict[str, Any]:
    """Execute one allowlisted privileged request in the current process."""
    try:
        action, payload = _validate_request(request)
    except ValueError as error:
        return PrivilegedActionResult(False, "invalid_request", message=str(error)).as_response()

    home = str(request.get("home", "") or "").strip()
    if home:
        os.environ["HOME"] = home
    try:
        if action == "write_hosts":
            requested_path = str(payload.get("path", "") or "")
            if requested_path != "/etc/hosts":
                raise ValueError("write_hosts only allows /etc/hosts")
            _write_hosts_atomically(Path(requested_path), str(payload.get("content", "") or ""))
            return PrivilegedActionResult(True, "ok", result={"path": requested_path}).as_response()
        if action == "capture_start":
            from zapret_zen.services import macos_capture

            result = macos_capture.start_capture(payload)
            return PrivilegedActionResult(True, "ok", result=result).as_response()

        from zapret_zen.services import core_bridge

        if action == "dns_snapshot":
            value = core_bridge.macos_dns_snapshot_json()
            return PrivilegedActionResult(
                True,
                "ok",
                result=json.loads(value) if isinstance(value, str) else value,
            ).as_response()
        if action == "dns_apply":
            snapshot = payload.get("snapshot")
            ipv4 = payload.get("ipv4") or []
            ipv6 = payload.get("ipv6") or []
            core_bridge.macos_dns_apply_json(
                json.dumps(snapshot, ensure_ascii=False),
                json.dumps(list(ipv4), ensure_ascii=False),
                json.dumps(list(ipv6), ensure_ascii=False),
            )
            return PrivilegedActionResult(True, "ok", result={"applied": True}).as_response()
        if action == "dns_restore":
            snapshot = payload.get("snapshot")
            core_bridge.macos_dns_restore_json(
                json.dumps(snapshot, ensure_ascii=False)
            )
            return PrivilegedActionResult(True, "ok", result={"restored": True}).as_response()
        if action == "dns_reset":
            core_bridge.macos_dns_reset()
            return PrivilegedActionResult(True, "ok", result={"reset": True}).as_response()
        if action == "dns_flush_cache":
            core_bridge.macos_dns_flush_cache()
            return PrivilegedActionResult(True, "ok", result={"flushed": True}).as_response()
    except Exception as error:  # noqa: BLE001 - report structured failure
        message = str(error)
        code = (
            "permission_denied"
            if macos_permissions.is_permission_error(message)
            or isinstance(error, PermissionError)
            else "error"
        )
        return PrivilegedActionResult(False, code, message=message).as_response()
    return PrivilegedActionResult(False, "invalid_request", message="unknown action").as_response()


def cli_main(argv: list[str]) -> int:
    """Handle ``--macos-privileged-action <request> <response>``."""
    try:
        index = argv.index("--macos-privileged-action")
        request_path = Path(argv[index + 1])
        response_path = Path(argv[index + 2])
    except (ValueError, IndexError):
        print(
            "usage: --macos-privileged-action <request.json> <response.json>",
            file=sys.stderr,
        )
        return 2
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        response = PrivilegedActionResult(
            False, "invalid_request", message=f"cannot read request: {error}"
        ).as_response()
    else:
        response = execute_request(request)
    try:
        response_path.write_text(
            json.dumps(response, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError as error:
        print(f"cannot write response: {error}", file=sys.stderr)
        return 1
    if not response.get("ok"):
        print(str(response.get("message") or response.get("status") or "failed"), file=sys.stderr)
        return 1
    return 0


def privileged_app_command(request_path: Path, response_path: Path) -> list[str]:
    """Command line that re-invokes this application in privileged mode."""
    argv = ["--macos-privileged-action", str(request_path), str(response_path)]
    try:
        from zapret_zen import runtime_env

        packaged = runtime_env.is_packaged_runtime()
    except Exception:
        packaged = False
    executable = Path(sys.executable)
    name = executable.name.lower()
    if packaged and not name.startswith("python"):
        return [str(executable), *argv]
    return [str(executable), "-m", "zapret_zen.main", *argv]


def _privileged_env() -> dict[str, str]:
    env: dict[str, str] = {}
    home = os.environ.get("HOME", "").strip()
    if home:
        env["HOME"] = home
    try:
        src_root = Path(__file__).resolve().parents[2]
        if (src_root / "zapret_zen").is_dir():
            existing = os.environ.get("PYTHONPATH", "")
            env["PYTHONPATH"] = (
                str(src_root) if not existing else f"{src_root}{os.pathsep}{existing}"
            )
    except (IndexError, OSError):
        pass
    return env


def run_privileged_action(
    action: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 120.0,
    runner: Callable[..., Any] | None = None,
    command_builder: Callable[[Path, Path], list[str]] | None = None,
    macos: bool | None = None,
) -> PrivilegedActionResult:
    if action not in ALLOWED_ACTIONS:
        return PrivilegedActionResult(
            False,
            "invalid_request",
            message=f"privileged action is not allowed: {action}",
        )
    if macos is False or (macos is None and not platform.IS_MACOS):
        return PrivilegedActionResult(
            False,
            "unavailable",
            message="Привилегированные действия macOS доступны только на macOS.",
        )
    request = {
        "action": action,
        "payload": dict(payload or {}),
        "home": os.environ.get("HOME", str(Path.home())),
    }
    request_dir = Path(tempfile.mkdtemp(prefix="zapret-zen-priv-"))
    try:
        request_path = request_dir / "request.json"
        response_path = request_dir / "response.json"
        request_path.write_text(
            json.dumps(request, ensure_ascii=False),
            encoding="utf-8",
        )
        try:
            request_path.chmod(0o600)
        except OSError:
            pass
        builder = command_builder or privileged_app_command
        command = builder(request_path, response_path)
        result = macos_permissions.run_with_administrator_privileges(
            command,
            env=_privileged_env(),
            timeout=timeout,
            runner=runner,
            macos=macos,
        )
        if not result.ok:
            return PrivilegedActionResult(
                False,
                result.status,
                message=result.message or "macOS не выполнила привилегированное действие.",
            )
        try:
            response = json.loads(response_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            detail = (result.stderr or result.stdout or "").strip()
            message = f"Привилегированный процесс не вернул результат: {error}"
            if detail:
                message = f"{message}: {detail}"
            return PrivilegedActionResult(False, "failed", message=message)
        if not isinstance(response, dict):
            return PrivilegedActionResult(
                False, "failed", message="Привилегированный процесс вернул некорректный ответ."
            )
        return PrivilegedActionResult(
            bool(response.get("ok")),
            str(response.get("status", "ok" if response.get("ok") else "failed")),
            result=response.get("result"),
            message=str(response.get("message", "") or ""),
        )
    except OSError as error:
        return PrivilegedActionResult(
            False, "failed", message=f"Не удалось подготовить привилегированное действие: {error}"
        )
    finally:
        try:
            import shutil

            shutil.rmtree(request_dir, ignore_errors=True)
        except Exception:
            pass


def write_hosts_privileged(
    path: Path,
    content: str,
    *,
    runner: Callable[..., Any] | None = None,
) -> PrivilegedActionResult:
    result = run_privileged_action(
        "write_hosts",
        {"path": str(path), "content": content},
        runner=runner,
    )
    if not result.ok:
        message = result.message or "Не удалось записать системный файл hosts на macOS."
        return PrivilegedActionResult(False, result.status, message=message)
    try:
        written = Path(path).read_text(encoding="utf-8")
    except OSError as error:
        return PrivilegedActionResult(
            False,
            "failed",
            message=f"Не удалось проверить запись {path}: {error}",
        )
    if written != content:
        return PrivilegedActionResult(
            False,
            "failed",
            message=f"Содержимое {path} после записи не совпало с ожидаемым.",
        )
    return PrivilegedActionResult(True, "ok", result={"path": str(path)})


def run_dns_action(
    action: str,
    payload: dict[str, Any] | None = None,
    *,
    runner: Callable[..., Any] | None = None,
    timeout: float = 120.0,
) -> PrivilegedActionResult:
    if action not in {"dns_snapshot", "dns_apply", "dns_restore", "dns_reset", "dns_flush_cache"}:
        return PrivilegedActionResult(False, "invalid_request", message="unknown DNS action")
    return run_privileged_action(action, payload, runner=runner, timeout=timeout)
