"""macOS application integration: startup checks, diagnostics and notifications.

This module bridges the Step 2 Rust networking backend into the Python
application lifecycle. It is intentionally defensive: every backend probe is
wrapped so a missing native core, a failed command or a permission problem is
logged and surfaced to the user instead of being silently replaced by a
successful status.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from zapret_zen.services import macos_permissions
from zapret_zen import branding
from zapret_zen.services import platform_compat as platform

_DEDUPE_NETWORK = "macos_network_backend"
_DEDUPE_PERMISSIONS = "macos_permissions"


def _log(logging: Any, level: str, message: str, **context: Any) -> None:
    if logging is None:
        return
    try:
        logging.log(level, message, **context)
    except Exception:
        pass


def platform_description() -> str:
    info = platform.platform_info()
    parts = [
        f"os={info.os_name}",
        f"arch={info.arch}",
        f"process_arch={info.process_arch}",
        f"rosetta={'yes' if info.is_rosetta else 'no'}",
        f"python_arch={info.python_arch}",
        f"supported={'yes' if info.supported else 'no'}",
    ]
    if info.version:
        parts.append(f"version={info.version}")
    return " ".join(parts)


def log_platform_context(logging: Any, paths: Any = None) -> dict[str, Any]:
    """Log platform/capability/path information at application startup."""
    info = platform.platform_info()
    caps = platform.platform_capabilities(info)
    summary: dict[str, Any] = {
        "platform": info.identifier,
        "arch": info.arch,
        "process_arch": info.process_arch,
        "rosetta": info.is_rosetta,
        "supported": info.supported,
        "capture_engine_available": caps.engine_available,
    }
    context: dict[str, Any] = {
        "platform": info.identifier,
        "arch": info.arch,
        "process_arch": info.process_arch,
        "rosetta": info.is_rosetta,
        "python_arch": info.python_arch,
        "capture": caps.capture,
        "dns_backend": caps.dns_backend,
        "firewall_backend": caps.firewall_backend,
    }
    if paths is not None:
        for name in ("data_dir", "logs_dir", "cache_dir", "ui_assets_dir"):
            value = getattr(paths, name, None)
            if value is not None:
                context[name] = str(value)
    _log(
        logging,
        "info" if info.supported else "error",
        "Platform initialized",
        **context,
    )
    if info.os_name == "macos":
        summary["macos_version"] = macos_permissions.detect_macos_version()
        issue = macos_permissions.macos_support_issue(info=info)
        if issue is not None:
            summary["support_issue"] = issue.code
            _log(logging, "error", issue.message_ru, code=issue.code)
        if info.is_rosetta:
            _log(
                logging,
                "warning",
                "macOS process is running under Rosetta 2",
                arch=info.arch,
                process_arch=info.process_arch,
            )
        try:
            snapshot = macos_permissions.permission_snapshot(
                version=summary.get("macos_version")
            )
            summary["permission_status"] = {
                item.get("id"): item.get("status")
                for item in snapshot.get("requirements", [])
                if isinstance(item, dict)
            }
            _log(
                logging,
                "info",
                "macOS permission status",
                root=snapshot.get("is_root"),
                admin_group=snapshot.get("admin_group"),
                osascript=snapshot.get("osascript_available"),
                supported=snapshot.get("supported"),
            )
        except Exception as error:  # noqa: BLE001 - diagnostics must not fail startup
            _log(logging, "warning", "macOS permission check failed", error=str(error))
    if paths is not None:
        _log(logging, "info", "Application paths", **{
            name: str(getattr(paths, name))
            for name in ("install_root", "data_dir", "logs_dir", "cache_dir")
            if getattr(paths, name, None) is not None
        })
    return summary


def fetch_network_status() -> tuple[dict[str, Any] | None, str]:
    """Read the real Rust backend status; never invent a success payload."""
    if not platform.IS_MACOS:
        return None, "network status is macOS-specific"
    try:
        from zapret_zen.services import core_bridge

        payload, error = core_bridge.macos_network_status()
        if payload is None:
            return None, error or "macOS networking backend is unavailable"
        return payload, ""
    except Exception as error:  # noqa: BLE001
        return None, str(error)


def network_status_lines(status: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    detection = status.get("detection") if isinstance(status.get("detection"), dict) else {}
    lines.append(
        "macOS network: os={os} arch={arch} supported={supported}".format(
            os=detection.get("os", "?"),
            arch=detection.get("arch", "?"),
            supported=detection.get("supported_arch", False),
        )
    )
    if status.get("macos_version"):
        lines.append(f"macOS version: {status.get('macos_version')}")
    lines.append(
        "elevated={elevated} admin_group={admin}".format(
            elevated=status.get("elevated", False),
            admin=status.get("admin_group", False),
        )
    )
    capabilities = status.get("capabilities")
    if isinstance(capabilities, dict):
        lines.append(
            "capture={capture} engine={engine} host_dns={dns} host_routing={routing} "
            "host_firewall={firewall}".format(
                capture=capabilities.get("packet_capture", "none"),
                engine=capabilities.get("capture_engine", "none"),
                dns=capabilities.get("host_dns", False),
                routing=capabilities.get("host_routing", False),
                firewall=capabilities.get("host_firewall", "none"),
            )
        )
    if status.get("pending_restore"):
        lines.append("pending_restore=True (state journal will be restored)")
    if status.get("journal_error"):
        lines.append(f"journal_error: {status.get('journal_error')}")
    if status.get("startup_restore_error"):
        lines.append(f"startup_restore_error: {status.get('startup_restore_error')}")
    errors = status.get("errors")
    if isinstance(errors, list) and errors:
        lines.append("errors: " + "; ".join(str(item) for item in errors[:4]))
    return lines


def _notify(
    notifications: Any,
    level: str,
    title: str,
    message: str,
    *,
    dedupe_key: str,
) -> None:
    if notifications is None:
        return
    try:
        notifications.add(
            level,
            title,
            message,
            source="macos",
            details={"dedupe_key": dedupe_key},
        )
    except Exception:
        pass


def run_startup_checks(
    logging: Any,
    notifications: Any = None,
    paths: Any = None,
) -> dict[str, Any]:
    """Run macOS backend checks and surface real failures to logs/notifications."""
    if not platform.IS_MACOS:
        return {}
    summary = log_platform_context(logging, paths)
    status, error = fetch_network_status()
    if status is None:
        _log(logging, "warning", "macOS network backend status unavailable", error=error)
        summary["network_status_error"] = error
        return summary
    summary["network_status"] = status
    for line in network_status_lines(status):
        _log(logging, "info", "macOS network status", detail=line)
    if status.get("pending_restore"):
        _notify(
            notifications,
            "warning",
            branding.application_name(),
            "Найдено незавершённое изменение сетевых настроек macOS; выполняется восстановление.",
            dedupe_key=f"{_DEDUPE_NETWORK}:pending_restore",
        )
    restore_error = str(status.get("startup_restore_error") or "").strip()
    if restore_error:
        _log(logging, "error", "macOS startup network restore failed", error=restore_error)
        _notify(
            notifications,
            "error",
            branding.application_name(),
            f"Не удалось восстановить сетевые настройки macOS при запуске: {restore_error}",
            dedupe_key=f"{_DEDUPE_NETWORK}:restore_error",
        )
    journal_error = str(status.get("journal_error") or "").strip()
    if journal_error:
        _log(logging, "error", "macOS network journal is invalid", error=journal_error)
        _notify(
            notifications,
            "error",
            branding.application_name(),
            f"Файл состояния сети macOS повреждён или не поддерживается: {journal_error}",
            dedupe_key=f"{_DEDUPE_NETWORK}:journal_error",
        )
    errors = status.get("errors")
    if isinstance(errors, list) and errors:
        _log(logging, "warning", "macOS network probes reported errors", errors=errors[:8])
    if not bool(status.get("elevated")):
        # Do not prompt at startup: just record the honest state. The UI asks
        # for authorization only when an action actually needs it.
        _log(
            logging,
            "info",
            "macOS backend is not elevated; privileged actions will request authorization",
            admin_group=status.get("admin_group"),
        )
    return summary


def permission_requirement_message(
    requirement_id: str,
    *,
    language: str = "ru",
    snapshot: dict[str, Any] | None = None,
) -> dict[str, str]:
    item = macos_permissions.requirement_by_id(requirement_id, snapshot=snapshot) or {}
    if language == "en":
        return {
            "id": str(item.get("id", requirement_id)),
            "title": str(item.get("title_en", requirement_id)),
            "what": str(item.get("what_en", "")),
            "why": str(item.get("why_en", "")),
            "how": str(item.get("how_en", "")),
            "status": str(item.get("status", "unknown")),
            "details": str(item.get("details", "")),
        }
    return {
        "id": str(item.get("id", requirement_id)),
        "title": str(item.get("title_ru", requirement_id)),
        "what": str(item.get("what_ru", "")),
        "why": str(item.get("why_ru", "")),
        "how": str(item.get("how_ru", "")),
        "status": str(item.get("status", "unknown")),
        "details": str(item.get("details", "")),
    }


def diagnostics_summary() -> list[str]:
    """Lines for the diagnostics UI describing macOS host backend state."""
    if not platform.IS_MACOS:
        return []
    lines = [f"Platform: {platform.platform_identifier()} ({platform_description()})"]
    status, error = fetch_network_status()
    if status is None:
        lines.append(f"macOS network backend: unavailable ({error})")
    else:
        lines.extend(network_status_lines(status))
    snapshot = macos_permissions.permission_snapshot()
    issue = snapshot.get("issue")
    if isinstance(issue, dict):
        lines.append(f"Support issue: {issue.get('code')} — {issue.get('message_ru')}")
    for item in snapshot.get("requirements", []) or []:
        if isinstance(item, dict):
            lines.append(
                f"Permission {item.get('id')}: {item.get('status')} ({item.get('details', '')})"
            )
    return lines


def data_diagnostics_path(paths: Any) -> Path | None:
    try:
        return Path(paths.data_dir) / "macos_diagnostics.json"
    except Exception:
        return None


def apply_dns_manager_privileged(paths: Any, settings: Any) -> Any:
    """Apply the configured DNS preset as administrator via one-shot auth.

    Returns the :class:`PrivilegedActionResult` from the hidden privileged
    entry point. The Rust journal in Application Support records the original
    snapshot so a later stop/cleanup restores it.
    """
    from zapret_zen.services import macos_privileged

    def failed(message: str):
        return macos_privileged.PrivilegedActionResult(False, "failed", message=message)

    if not platform.IS_MACOS:
        return failed("Применение DNS через macOS-авторизацию доступно только на macOS.")
    try:
        import importlib.util

        script = Path(paths.runtime_dir) / "dns_manager.py"
        if not script.exists():
            return failed(f"dns_manager.py не найден: {script}")
        spec = importlib.util.spec_from_file_location("dns_manager_macos_priv", str(script))
        if spec is None or spec.loader is None:
            return failed(f"Не удалось загрузить dns_manager.py из {script}")
        dns = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dns)

        custom = bool(getattr(settings, "dns_custom_server", False))
        custom_doh = str(getattr(settings, "dns_custom_doh", "") or "").strip()
        preset = str(getattr(settings, "selected_dns_preset", "") or "").strip()
        if custom:
            if not custom_doh:
                return failed("Custom DNS-over-HTTPS address is empty.")
            ipv4, ipv6 = dns.resolve_doh_host(custom_doh)
            if not ipv4 and not ipv6:
                return failed(f"Could not resolve DNS-over-HTTPS host: {custom_doh}")
        else:
            if not preset:
                preset = next(iter(dns.PRESETS), "")
            preset_data = dns.PRESETS.get(preset)
            if preset_data is None:
                return failed(f"Unknown DNS preset: {preset}")
            ipv4 = list(preset_data.get("ipv4", []))
            ipv6 = list(preset_data.get("ipv6", []))
            doh_url = str(preset_data.get("doh", "") or "")
            if doh_url:
                resolved4, resolved6 = dns.resolve_doh_host(doh_url)
                if resolved4:
                    ipv4 = resolved4
                if resolved6:
                    ipv6 = resolved6
        adapters = dns.snapshot_system_dns()
        if not adapters:
            return failed("No active network adapters/links found for DNS snapshot")
        return macos_privileged.run_dns_action(
            "dns_apply",
            {
                "snapshot": adapters,
                "ipv4": list(ipv4),
                "ipv6": list(ipv6),
            },
        )
    except Exception as error:  # noqa: BLE001 - normalize for UI
        return failed(str(error))
