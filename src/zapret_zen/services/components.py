from __future__ import annotations

import ctypes
import importlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from zapret_zen.domain import ComponentDefinition, ComponentState
from zapret_zen.domain.routing import normalize_rules
from zapret_zen.services import core_bridge
from zapret_zen.services import engine_args
from zapret_zen.services import platform_compat as platform
from zapret_zen.services import privileged_daemon
from zapret_zen.services.tg_supervisor import TgProxySupervisor, TgProxySupervisorError
from zapret_zen.services.github_network import GitHubNetworkClient, is_recoverable_github_error
from zapret_zen.services.logging_service import LoggingManager
from zapret_zen.services.process_compat import decode_process_output
from zapret_zen.services.service_catalog import ALWAYS_APPLY_SERVICE_IDS
from zapret_zen.services.service_rules import SERVICE_RULES
from zapret_zen.services.settings import SettingsManager
from zapret_zen.services.storage import StorageManager
from zapret_zen.services.strategy_composer import compose_with_report
from zapret_zen.services.strategy_parser import (
    WINWS2_EXE,
    parse_strategy_text,
    read_strategy_text,
)
from zapret_zen.services.vpn_detector import VpnDetector
from zapret_zen.services.github_recovery import GitHubRecovery
from zapret_zen.services.tg_proxy_manager import TelegramProxyManager
from zapret_zen.services.runtime_diagnostics import RuntimeDiagnostics
from zapret_zen.services.runtime_updates import RuntimeUpdateManager
from zapret_zen.services.engine_warnings import windows_only_losses
from zapret_zen.services.zapret_probes import (
    apply_youtube_ws_signal,
    build_result,
    evaluate_target_results,
    probe_target,
    youtube_ws_probe_status,
)
from zapret_zen.services.zapret_runtime import BASE_RUNTIME_DIRNAME, ZapretRuntimeBuilder
from zapret_zen.services.zapret_v2_state import (
    YOUTUBE_WS_FILENAME,
    build_game_filter_text,
    ensure_youtube_ws_mode_file,
    game_filter_vars,
    normalize_game_filter_mode,
    normalize_youtube_ws_mode,
    parse_game_filter,
    read_youtube_ws_mode,
    resolve_youtube_ws_args,
    youtube_ws_active,
    youtube_ws_effective,
)

# Windows path fragments that must be translated for nfqws2 on Linux.
_WINDOWS_PATH_HINT = re.compile(
    r"(?:^|[=:,\s])[A-Za-z]:\\|\\\\[^\\\s]+\\|\\[\w .-]+\.(?:txt|bin|lua|bat|conf|json|ini)\b",
    re.IGNORECASE,
)


_VPN_PROCESS_PATTERNS = (
    "nekobox",
    "nekoray",
    "v2rayn",
    "xray",
    "xrayw",
    "sing-box",
    "singbox",
    "clash",
    "mihomo",
    "hiddify",
    "outline",
    "wireguard",
    "openvpn",
    "amnezia",
    "warp",
)

_VPN_ADAPTER_PATTERNS = (
    "wintun",
    "wireguard",
    "openvpn",
    "tap-",
    "tap_windows",
    "vpn",
    "v2ray",
    "xray",
    "nekobox",
    "nekoray",
    "sing-box",
    "clash",
    "mihomo",
    "tun",
)

_ZAPRET_DRIVER_SERVICE_NAMES = ("zapret", "WinDivert", "WinDivert14")
# Единственное место, где приложение вспоминает v1-бинарник: остановка обязана
# гасить процесс, оставшийся от прежней версии. Запуск и разбор стратегии на
# него не опираются — там только WINWS2_EXE.
LEGACY_V1_EXE = "winws.exe"
_UDP_PORT_ARG_PREFIXES = ("--wf-udp-out=", "--wf-udp=", "--filter-udp=")
_TORRENT_PROCESS_NAMES = (
    "qbittorrent.exe",
    "qbittorrent",
    "transmission-qt.exe",
    "transmission.exe",
    "utorrent.exe",
    "bittorrent.exe",
    "deluge.exe",
    "aria2c.exe",
    "biglybt.exe",
    "vuze.exe",
    "tixati.exe",
    "webtorrent.exe",
)


_PING_TIME_RE = re.compile(
    r"(?:time|время|tiempo|temps)\s*[=<]\s*([0-9]+(?:[.,][0-9]+)?)\s*(?:ms|мс|milliseconds|миллисекунд)",
    re.IGNORECASE,
)


_RUST_UNSET = object()


def _parse_ping_latency(output: str) -> float | None:
    """Latency in milliseconds from ping output in common locales.

    ``time<1ms`` (and ``время<1мс``) means the reply was faster than the
    timer's resolution, so half a millisecond is reported instead of zero.
    The parser lives in ``zen-platform::probe``; the Python copy is a fallback.
    """
    text = str(output or "")
    if core_bridge.enabled():
        native = core_bridge.parse_ping_latency(text, fallback=lambda: _RUST_UNSET)
        if native is not _RUST_UNSET:
            return None if native is None else float(native)
    match = _PING_TIME_RE.search(text)
    if not match:
        return None
    raw = match.group(1).replace(",", ".")
    try:
        value = float(raw)
    except ValueError:
        return None
    if value < 0:
        return None
    if "<" in match.group(0):
        # "time<1ms": the real value is somewhere in (0, bound).
        return round(value / 2, 2)
    return round(value, 2)


class _WindowsJob:
    def __init__(self) -> None:
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.job = self.kernel32.CreateJobObjectW(None, None)
        if not self.job:
            return

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
        JobObjectExtendedLimitInformation = 9

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        self.kernel32.SetInformationJobObject(
            self.job,
            JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )

    def assign_pid(self, pid: int) -> None:
        if not self.job:
            return
        PROCESS_ALL_ACCESS = 0x1F0FFF
        handle = self.kernel32.OpenProcess(PROCESS_ALL_ACCESS, False, pid)
        if handle:
            self.kernel32.AssignProcessToJobObject(self.job, handle)
            self.kernel32.CloseHandle(handle)


class ProcessManager:
    def __init__(
        self,
        storage: StorageManager,
        logging: LoggingManager,
        settings: SettingsManager,
    ) -> None:
        self.storage = storage
        self.logging = logging
        self.settings = settings
        self._processes: dict[str, subprocess.Popen[Any]] = {}
        self._process_lock = threading.RLock()
        self._states: dict[str, ComponentState] = {}
        self._current_zapret_runtime: Path | None = None
        self._linux_capture_tcp = ""
        self._linux_capture_udp = ""
        self._state_cache: list[ComponentState] = []
        self._state_cache_at = 0.0
        self._hub_runtime_token = secrets.token_urlsafe(24)
        self._log_streams: dict[str, Any] = {}
        self._telegram_proxy_launch_info: dict[str, Any] | None = None
        self._tg_supervisor: TgProxySupervisor | None = None
        self._tg_supervisor_signature: tuple[Any, ...] | None = None
        self._diagnostic_runtime_override = False
        self._diagnostic_youtube_ws_mode = ""
        self._youtube_ws_mode_explicit = False
        # Предупреждения компилятора последней команды движка и последнего
        # запуска: нужны оценке стратегий (потеря Windows-only аргументов).
        self._last_command_warnings: list[str] = []
        self._last_start_warnings: list[str] = []
        self._last_strategy_warning: str | None = None
        self._job = _WindowsJob() if sys.platform.startswith("win") else None
        self.github = GitHubNetworkClient(logging, recovery_runner=self.with_github_connectivity_recovery)
        self._popen_kwargs = platform.popen_platform_kwargs()
        self._creationflags = int(self._popen_kwargs.get("creationflags", 0) or 0)
        self._startupinfo = self._popen_kwargs.get("startupinfo")
        self._app_started_services: set[str] = set()

        self.vpn_detector = VpnDetector(logging)
        self.runtime_builder = ZapretRuntimeBuilder(storage, logging, settings)
        self._batch_current_bundle_id: str | None = None
        self.tg_proxy_manager = TelegramProxyManager(storage, logging, settings)
        self.github_recovery = GitHubRecovery(
            logging, settings,
            start_component=self.start_component,
            stop_component=self.stop_component,
            is_image_running=self._is_image_running,
            list_zapret_generals=self.list_zapret_generals,
        )
        self.diagnostics = RuntimeDiagnostics(
            logging, settings,
            stop_component=self.stop_component,
            start_component=self.start_component,
            is_image_running=self._is_image_running,
            list_zapret_generals=self.list_zapret_generals,
            load_standard_test_targets=self._load_standard_test_targets,
            run_connectivity_check=self._run_general_connectivity_check,
            run_batch_connectivity_check=self._run_batch_connectivity_check,
            reset_batch_state=self._reset_batch_state,
            set_diagnostic_override=self._set_diagnostic_runtime_override,
            get_youtube_ws_mode=self.youtube_ws_mode,
            begin_youtube_ws_session=self.begin_youtube_ws_session,
            end_youtube_ws_session=self.end_youtube_ws_session,
            routing_summary=self.describe_routing_rules,
        )
        self.updates = RuntimeUpdateManager(
            storage, logging, self.github,
            stop_component=self.stop_component,
            start_component=self.start_component,
            is_image_running=self._is_image_running,
            rebuild_snapshot=self.rebuild_zapret_runtime_snapshot,
            tg_running=self._tg_worker_alive,
            probe_tgws_worker=self.probe_tg_ws_proxy_worker,
            get_youtube_ws_mode=self.youtube_ws_mode,
        )

    def _tg_worker_alive(self) -> bool:
        if self._tg_supervisor is not None:
            status = self._tg_supervisor.status()
            if status is not None:
                return str(status.get("status") or "") == "running"
            self._tg_supervisor = None
        worker = self._processes.get("tg-ws-proxy")
        return worker is not None and worker.poll() is None

    @staticmethod
    def _tg_settings_signature(settings) -> tuple[Any, ...]:
        return (
            str(settings.tg_proxy_host),
            int(settings.tg_proxy_port),
            str(settings.tg_proxy_secret),
            str(settings.tg_proxy_dc_ip),
            bool(settings.tg_proxy_cfproxy_enabled),
            bool(settings.tg_proxy_cfproxy_priority),
            str(settings.tg_proxy_cfproxy_domain),
            str(settings.tg_proxy_fake_tls_domain),
            int(settings.tg_proxy_buf_kb),
            int(settings.tg_proxy_pool_size),
        )

    def _tg_supervisor_client(self, settings=None) -> TgProxySupervisor | None:
        signature = self._tg_settings_signature(settings) if settings is not None else None
        if self._tg_supervisor is not None:
            if (
                self._tg_supervisor.available
                and (signature is None or signature == self._tg_supervisor_signature)
            ):
                return self._tg_supervisor
            self._tg_supervisor.shutdown()
            self._tg_supervisor = None
            self._tg_supervisor_signature = None
        try:
            self._tg_supervisor = TgProxySupervisor.try_create(self.storage.paths)
        except Exception as error:
            self.logging.log("warning", "Rust TG supervisor unavailable", error=str(error))
            self._tg_supervisor = None
            return None
        self._tg_supervisor_signature = signature
        return self._tg_supervisor

    def _after_tg_proxy_ready(self, settings, secret: str) -> None:
        signature = (
            f"{settings.tg_proxy_host}:{int(settings.tg_proxy_port)}:{secret}:"
            f"{settings.tg_proxy_dc_ip}:{settings.tg_proxy_cfproxy_enabled}:"
            f"{settings.tg_proxy_cfproxy_priority}:{settings.tg_proxy_cfproxy_domain}:"
            f"{settings.tg_proxy_fake_tls_domain}:{settings.tg_proxy_buf_kb}:{settings.tg_proxy_pool_size}"
        )
        if settings.tg_proxy_link_prompt_signature != signature:
            self._ensure_telegram_and_open_proxy_link(
                host=settings.tg_proxy_host,
                port=int(settings.tg_proxy_port),
                secret=secret,
            )
            self.settings.update(tg_proxy_link_prompt_signature=signature)

    def list_components(self) -> list[ComponentDefinition]:
        raw_items = self.storage.read_json(self.storage.paths.data_dir / "components.json", default=[])
        settings = self.settings.get()
        components = [ComponentDefinition(**item) for item in raw_items]
        for component in components:
            component.enabled = component.id in settings.enabled_component_ids
            component.autostart = component.id in settings.autostart_component_ids
        return components

    def list_zapret_generals(self) -> list[dict[str, str]]:
        options: list[dict[str, str]] = []
        bundles = self._get_zapret_bundles(enabled_only=True, include_hidden_generals=True)
        for bundle in bundles:
            bundle_id = bundle["id"]
            bundle_title = bundle["title"]
            root = bundle["path"]
            scripts = [
                script
                for pattern in ("*.bat", "*.sh", "*.conf")
                for script in root.glob(pattern)
            ]
            for script in sorted(scripts, key=lambda item: item.name.lower()):
                name = script.name.lower()
                if name.startswith("service"):
                    continue
                option_id = f"{bundle_id}|{script.name}"
                options.append(
                    {
                        "id": option_id,
                        "name": script.name,
                        "bundle": bundle_title,
                        "bundle_id": bundle_id,
                        "path": str(script),
                    }
                )
        return sorted(options, key=self._general_option_sort_key)

    def prompt_telegram_proxy_link(self) -> None:
        settings = self.settings.get()
        secret = (settings.tg_proxy_secret or "").strip().lower()
        if secret.startswith("dd") and len(secret) > 2:
            secret = secret[2:]
        if not secret:
            secret = secrets.token_hex(16)
            settings = self.settings.update(tg_proxy_secret=secret)
        self._ensure_telegram_and_open_proxy_link(
            host=settings.tg_proxy_host,
            port=int(settings.tg_proxy_port),
            secret=secret,
        )

    def tg_proxy_connect_links(self) -> list[str]:
        """Ссылки подключения к tg-прокси для ручной настройки клиента.

        tg:// — для Telegram Desktop/Unigram, t.me — для мобильных клиентов.
        Секрет в ссылках с префиксом 'dd' (MTProto fake-tls).
        """
        settings = self.settings.get()
        secret = (settings.tg_proxy_secret or "").strip().lower()
        if secret.startswith("dd") and len(secret) > 2:
            secret = secret[2:]
        if not secret:
            secret = secrets.token_hex(16)
            self.settings.update(tg_proxy_secret=secret)
        host = str(settings.tg_proxy_host or "").strip()
        port = int(settings.tg_proxy_port or 443)
        dd_secret = f"dd{secret}"
        return [
            f"tg://proxy?server={host}&port={port}&secret={dd_secret}",
            f"https://t.me/proxy?server={host}&port={port}&secret={dd_secret}",
        ]

    def is_telegram_installed(self) -> bool:
        """True, если найден Telegram Desktop по известным путям."""
        return any(c.is_file() for c in self._telegram_desktop_candidates())

    def consume_telegram_proxy_launch_info(self) -> dict[str, Any] | None:
        info = self._telegram_proxy_launch_info
        self._telegram_proxy_launch_info = None
        return dict(info) if isinstance(info, dict) else None

    def list_states(self) -> list[ComponentState]:
        if self._state_cache and (time.time() - self._state_cache_at) < 0.7:
            return [
                ComponentState(
                    component_id=state.component_id,
                    status=state.status,
                    pid=state.pid,
                    last_error=state.last_error,
                )
                for state in self._state_cache
            ]
        states = self._compute_states()
        self._state_cache = [
            ComponentState(
                component_id=state.component_id,
                status=state.status,
                pid=state.pid,
                last_error=state.last_error,
            )
            for state in states
        ]
        self._state_cache_at = time.time()
        return states

    def _compute_states(self) -> list[ComponentState]:
        states: list[ComponentState] = []
        settings = self.settings.get()
        for component in self.list_components():
            state = self._states.get(component.id, ComponentState(component_id=component.id))
            if component.id == "zapret":
                was_running = self._zapret_process_running()
                state.status = "running" if was_running else "stopped"
                state.pid = None
            elif component.id == "tg-ws-proxy":
                worker = self._processes.get(component.id)
                listening = self._is_port_listening(settings.tg_proxy_host, int(settings.tg_proxy_port))
                if (worker and worker.poll() is None) or listening:
                    state.status = "running"
                    state.pid = worker.pid if worker and worker.poll() is None else None
                elif state.status != "error":
                    state.status = "stopped"
                    state.pid = None
            elif component.id == "dns-manager":
                active = self._dns_manager_is_active()
                state.status = "running" if active else "stopped"
                state.pid = None
            else:
                process = self._processes.get(component.id)
                if process and process.poll() is None:
                    state.status = "running"
                    state.pid = process.pid
                else:
                    state.status = "stopped"
                    state.pid = None
            states.append(state)
        return states

    def _invalidate_state_cache(self) -> None:
        self._state_cache = []
        self._state_cache_at = 0.0

    def start_component(self, component_id: str) -> ComponentState:
        with self._process_lock:
            return self._start_component_unlocked(component_id)

    def _start_component_unlocked(self, component_id: str) -> ComponentState:
        component = next(item for item in self.list_components() if item.id == component_id)
        if component.id == "zapret":
            state = self._start_zapret(component_id)
            self._invalidate_state_cache()
            return state
        if component.id == "tg-ws-proxy":
            state = self._start_tg_ws_proxy(component_id)
            self._invalidate_state_cache()
            return state
        if component.id == "dns-manager":
            state = self._start_dns_manager(component_id)
            self._invalidate_state_cache()
            return state
        current = self._processes.get(component_id)
        if current and current.poll() is None:
            return self._states.get(component_id, ComponentState(component_id=component_id, status="running", pid=current.pid))

        process = subprocess.Popen(
            component.command,
            text=True,
            **self._popen_kwargs,
        )
        if self._job:
            self._job.assign_pid(process.pid)
        state = ComponentState(component_id=component_id, status="running", pid=process.pid)
        self._processes[component_id] = process
        self._states[component_id] = state
        self.logging.log("info", "Component started", component_id=component_id, pid=process.pid)
        self._invalidate_state_cache()
        return state

    def stop_component(self, component_id: str) -> ComponentState:
        with self._process_lock:
            return self._stop_component_unlocked(component_id)

    def _stop_component_unlocked(self, component_id: str) -> ComponentState:
        state = self._states.get(component_id, ComponentState(component_id=component_id))

        if component_id == "zapret":
            active_runtime = self._current_zapret_runtime
            self._force_stop_zapret_runtime()
            self._close_source_log_stream("zapret")
            self._processes.pop(component_id, None)
            if active_runtime is not None:
                self._reset_active_runtime_dir(active_runtime)
            state.status = "stopped" if not self._zapret_process_running() else "running"
            state.pid = None
            if state.status != "stopped":
                state.last_error = "Failed to stop the zapret engine"
            self._states[component_id] = state
            self.logging.log("info", "Zapret stopped")
            self._invalidate_state_cache()
            return state

        if component_id == "tg-ws-proxy":
            if self._tg_supervisor is not None:
                try:
                    self._tg_supervisor.stop()
                except TgProxySupervisorError as error:
                    self.logging.log("warning", "Rust TG supervisor stop failed", error=str(error))
                self._processes.pop(component_id, None)
                self._kill_image("TgWsProxy_windows.exe")
                self._kill_image("tg-ws-proxy-rs")
                self._close_source_log_stream("tg-ws-proxy")
                state.status = "stopped"
                state.pid = None
                self._states[component_id] = state
                self.logging.log("info", "TG WS Proxy stopped")
                self._invalidate_state_cache()
                return state
            process = self._processes.get(component_id)
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        pass
            if process and process.pid and platform.IS_WINDOWS:
                self._run_quiet(["taskkill", "/PID", str(process.pid), "/F"])
            self._processes.pop(component_id, None)
            self._kill_image("TgWsProxy_windows.exe")
            self._kill_image("tg-ws-proxy-rs")
            self._close_source_log_stream("tg-ws-proxy")
            state.status = "stopped"
            state.pid = None
            self._states[component_id] = state
            self.logging.log("info", "TG WS Proxy stopped")
            self._invalidate_state_cache()
            return state

        if component_id == "dns-manager":
            state = self._stop_dns_manager(component_id)
            self._invalidate_state_cache()
            return state

        process = self._processes.get(component_id)
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        self._processes.pop(component_id, None)
        state.status = "stopped"
        state.pid = None
        self._states[component_id] = state
        self.logging.log("info", "Component stopped", component_id=component_id)
        self._close_source_log_stream(component_id)
        self._invalidate_state_cache()
        return state

    def start_enabled_components(self) -> list[ComponentState]:
        started = []
        for component in self.list_components():
            if component.enabled:
                try:
                    started.append(self.start_component(component.id))
                except Exception as error:
                    state = ComponentState(
                        component_id=component.id,
                        status="error",
                        last_error=str(error),
                    )
                    self._states[component.id] = state
                    self.logging.log("error", "Enabled component failed to start", component_id=component.id, error=str(error))
                    started.append(state)
        return started

    def start_autostart_components(self) -> list[ComponentState]:
        started = []
        for component in self.list_components():
            if not (component.enabled and component.autostart):
                continue
            if (
                platform.IS_LINUX
                and component.id == "zapret"
                and not platform.helper_allows_passwordless_start()
            ):
                self.logging.log(
                    "info",
                    "Autostart skipped privileged component: authentication required",
                    component_id=component.id,
                )
                continue
            try:
                started.append(self.start_component(component.id))
            except Exception as error:
                state = ComponentState(
                    component_id=component.id,
                    status="error",
                    last_error=str(error),
                )
                self._states[component.id] = state
                self.logging.log("error", "Autostart component failed to start", component_id=component.id, error=str(error))
                started.append(state)
        return started

    def stop_all(self) -> list[ComponentState]:
        stopped = [self.stop_component(component.id) for component in self.list_components()]
        if self._tg_supervisor is not None:
            self._tg_supervisor.shutdown()
            self._tg_supervisor = None
            self._tg_supervisor_signature = None
        self._cleanup_merged_runtime()
        return stopped

    def toggle_component_enabled(self, component_id: str) -> ComponentDefinition:
        components = self.list_components()
        target = next(component for component in components if component.id == component_id)
        target.enabled = not target.enabled
        enabled_ids = sorted(component.id for component in components if component.enabled)
        self.settings.update(enabled_component_ids=enabled_ids)
        if not target.enabled:
            self.stop_component(component_id)
        elif component_id == "dns-manager":
            self.start_component(component_id)
        self.logging.log("info", "Component enabled state changed", component_id=component_id, enabled=target.enabled)
        self._invalidate_state_cache()
        return target

    def toggle_component_autostart(self, component_id: str) -> ComponentDefinition:
        components = self.list_components()
        target = next(component for component in components if component.id == component_id)
        target.autostart = not target.autostart
        autostart_ids = sorted(component.id for component in components if component.autostart)
        self.settings.update(autostart_component_ids=autostart_ids)
        self.logging.log("info", "Component autostart state changed", component_id=component_id, autostart=target.autostart)
        return target

    def _start_zapret(self, component_id: str) -> ComponentState:
        if platform.IS_MACOS or not platform.CAPTURE_ENGINE_AVAILABLE:
            message = (
                "Packet capture engine is not supported on macOS: nfqws2/winws2 and a "
                "signed Network Extension are unavailable. Zapret cannot be started on "
                "this platform."
            )
            state = ComponentState(
                component_id=component_id,
                status="error",
                last_error=message,
            )
            self._states[component_id] = state
            self._invalidate_state_cache()
            self.logging.log(
                "error",
                "Zapret start rejected: capture engine unavailable",
                platform=platform.PLATFORM_IDENTIFIER,
                error=message,
            )
            return state
        # всегда перезапускаем, чтобы не было конфликтов со сторонними процессами
        self.stop_component(component_id)
        self._last_command_warnings = []
        self._last_start_warnings = []
        self._last_strategy_warning = None
        selected_option = self._resolve_selected_general_option()
        if selected_option is None:
            state = ComponentState(component_id=component_id, status="error", last_error="No general script found.")
            self._states[component_id] = state
            return state

        if platform.IS_POSIX and not self._diagnostic_runtime_override:
            losses = self._option_windows_only_losses(selected_option)
            if losses:
                fallback = next(
                    (
                        candidate
                        for candidate in self.list_zapret_generals()
                        if candidate.get("id") != selected_option.get("id")
                        and not self._option_windows_only_losses(candidate)
                    ),
                    None,
                )
                if fallback is not None:
                    message = (
                        f"Стратегия '{selected_option.get('name', '')}' содержит Windows-only аргументы "
                        f"({'; '.join(losses)}); на Linux она не запускается. Автоматически выбрана "
                        f"'{fallback.get('name', '')}'."
                    )
                    self._last_strategy_warning = message
                    self.logging.log(
                        "warning",
                        "Degraded strategy skipped on Linux",
                        strategy=str(selected_option.get("id", "")),
                        fallback=str(fallback.get("id", "")),
                        warnings=list(losses),
                    )
                    self.settings.update(selected_zapret_general=str(fallback.get("id", "")))
                    selected_option = fallback
                else:
                    message = (
                        f"Стратегия '{selected_option.get('name', '')}' содержит Windows-only аргументы "
                        f"({'; '.join(losses)}); на Linux она не может работать, а чистой Linux-стратегии "
                        "не найдено. Запустите умный подбор."
                    )
                    self._last_strategy_warning = message
                    state = ComponentState(
                        component_id=component_id, status="error", last_error=message
                    )
                    self._states[component_id] = state
                    self.logging.log(
                        "error",
                        "Degraded strategy refused on Linux",
                        strategy=str(selected_option.get("id", "")),
                        warnings=list(losses),
                    )
                    return state

        selected_script = Path(selected_option["path"])
        selected_bundle_root = Path(selected_script).parent
        active_root: Path | None = None
        process: subprocess.Popen[Any] | None = None
        try:
            active_root = self._prepare_active_zapret_runtime(
                selected_bundle_root=selected_bundle_root,
                selected_bundle_id=selected_option["bundle_id"],
                selected_script_name=selected_script.name,
            )
            self._current_zapret_runtime = active_root
            self._apply_zapret_runtime_switches(active_root)
            active_script = active_root / selected_script.name
            self._ensure_zapret_user_lists(active_root / "lists")
            self._materialize_visible_merged_runtime(active_root)
            bin_dir = active_root / "bin"
            lists_dir = active_root / "lists"
            if not active_script.exists():
                raise FileNotFoundError(f"Selected general was not materialized: {active_script}")
            if not (bin_dir / WINWS2_EXE).exists():
                raise FileNotFoundError(f"{WINWS2_EXE} was not materialized: {bin_dir / WINWS2_EXE}")
            self.logging.log(
                "info",
                "Zapret runtime activated",
                strategy=str(selected_option.get("id", "")),
                bundle=str(selected_option.get("bundle_id", "")),
                active_root=str(active_root),
                script_exists=active_script.is_file(),
                engine_exists=(bin_dir / WINWS2_EXE).is_file(),
            )
            zapret2_command = self._extract_zapret2_command(active_script, bin_dir=bin_dir, lists_dir=lists_dir)
            self._last_start_warnings = list(self._last_command_warnings)
            zapret2_command = self._apply_selected_service_command_extensions(zapret2_command, lists_dir=lists_dir)
            zapret2_command = self._apply_vpn_priority_to_command(zapret2_command, lists_dir=lists_dir)
            zapret2_command = self._apply_routing_rules(
                zapret2_command, bin_dir=bin_dir, lists_dir=lists_dir
            )
            if platform.IS_LINUX:
                self.logging.log(
                    "info",
                    "Linux zapret launch",
                    executable=zapret2_command[0] if zapret2_command else "",
                    argv=zapret2_command[1:],
                    capture_tcp=self._linux_capture_tcp,
                    capture_udp=self._linux_capture_udp,
                )
            if not zapret2_command:
                state = ComponentState(
                    component_id=component_id,
                    status="error",
                    last_error="Failed to parse winws2 command from selected general file.",
                )
                self._states[component_id] = state
                self.logging.log("error", "Zapret command parse failed", script=str(active_script))
                return state
            self.logging.log(
                "info",
                "Zapret configuration ready",
                strategy=str(selected_option.get("id", "")),
                active_root=str(active_root),
                argv_args=len(zapret2_command) - 1,
            )
            process, engine_pid = self._spawn_zapret_engine(
                zapret2_command, bin_dir, args_root=active_root
            )
            self.logging.log(
                "info",
                "Zapret engine spawned",
                pid=engine_pid,
                active_root=str(active_root),
                owner="python",
            )
            if process is not None:
                self._processes[component_id] = process
            # Linux: nfqws2 уже запущен воркером, ждём привязку к NFQUEUE.
            attempts = 24 if platform.IS_WINDOWS else 120
            delay = 0.25 if platform.IS_WINDOWS else 0.5
            running = self._await_engine_ready(process, attempts, delay)
            if running:
                try:
                    (active_root / ".driver_path_in_use").write_text(datetime.utcnow().isoformat(), encoding="utf-8")
                except Exception:
                    pass
                self._track_active_driver_services()
                state = ComponentState(component_id=component_id, status="running", pid=engine_pid)
                engine_status = privileged_daemon.engine_status() if process is None else None
                if engine_status:
                    self.logging.log(
                        "info",
                        "Linux engine status",
                        qnum=engine_status.get("qnum"),
                        tcp=engine_status.get("tcp"),
                        udp=engine_status.get("udp"),
                        rules_active=engine_status.get("rules_active"),
                        queue_bound=engine_status.get("queue_bound"),
                    )
                    if not engine_status.get("rules_active"):
                        self.logging.log("warning", "nftables capture rules are not active")
                    if not engine_status.get("queue_bound"):
                        self.logging.log(
                            "warning",
                            "nfqws2 is running but not bound to its NFQUEUE",
                            qnum=engine_status.get("qnum"),
                        )
                self.logging.log("info", "Zapret started", script=str(active_script), command=zapret2_command[0])
            else:
                self._close_source_log_stream("zapret")
                log_hint = self._recent_source_log_error("zapret")
                error_message = log_hint or "winws2 did not start. Run app as Administrator and check antivirus exclusions for WinDivert."
                if not log_hint:
                    started_then_exited = self._check_log_hint(
                        "zapret",
                        ("windivert", "capture is started", "queue", "qnum", "nfqueue"),
                    )
                    if started_then_exited:
                        error_message = "winws2 started but exited immediately. This script may not target the tested sites."
                state = ComponentState(
                    component_id=component_id,
                    status="error",
                    last_error=error_message,
                )
                self.logging.log("error", "Zapret failed to start", script=str(active_script), error=error_message)
        except ValueError as error:
            state = ComponentState(component_id=component_id, status="error", last_error=str(error))
            self.logging.log(
                "error",
                "Zapret configuration error",
                error=str(error),
                active_root=str(active_root) if active_root is not None else "",
            )
        except OSError as error:
            needs_privileges = getattr(error, "winerror", 0) == 740 or isinstance(error, PermissionError)
            if needs_privileges:
                state = ComponentState(
                    component_id=component_id,
                    status="error",
                    last_error=(
                        "Administrator rights are required for winws2/WinDivert."
                        if platform.IS_WINDOWS
                        else f"Привилегированный воркер недоступен: {error}"
                    ),
                )
                self.logging.log("error", "Zapret start failed: admin required")
            else:
                state = ComponentState(component_id=component_id, status="error", last_error=str(error))
                self.logging.log("error", "Zapret start failed", error=str(error))
        except shutil.Error as error:
            state = ComponentState(component_id=component_id, status="error", last_error=str(error))
            self.logging.log("error", "Zapret runtime build failed", error=str(error))
        except Exception as error:
            state = ComponentState(component_id=component_id, status="error", last_error=str(error))
            self.logging.log("error", "Zapret start crashed", error=str(error))
        if state.status != "running":
            if process and process.poll() is None:
                try:
                    process.terminate()
                    process.wait(timeout=2)
                except Exception:
                    try:
                        process.kill()
                    except Exception:
                        pass
            self._force_stop_zapret_runtime()
            if active_root is not None:
                self._reset_active_runtime_dir(active_root)
            self._current_zapret_runtime = None
        self._states[component_id] = state
        return state

    def _start_zapret_for_batch(
        self,
        component_id: str,
        *,
        general_id: str,
        ipset_mode: str,
        game_mode: str,
    ) -> ComponentState:
        if platform.IS_MACOS or not platform.CAPTURE_ENGINE_AVAILABLE:
            message = (
                "Packet capture engine is not supported on macOS: nfqws2/winws2 and a "
                "signed Network Extension are unavailable. Zapret cannot be started on "
                "this platform."
            )
            state = ComponentState(
                component_id=component_id,
                status="error",
                last_error=message,
            )
            self._states[component_id] = state
            self._invalidate_state_cache()
            self.logging.log(
                "error",
                "Zapret batch start rejected: capture engine unavailable",
                platform=platform.PLATFORM_IDENTIFIER,
                error=message,
            )
            return state
        self.stop_component(component_id)
        selected_option = self._resolve_selected_general_option()
        if selected_option is None:
            state = ComponentState(component_id=component_id, status="error", last_error="No general script found.")
            self._states[component_id] = state
            return state
        selected_script = Path(selected_option["path"])
        selected_bundle_root = Path(selected_script).parent
        selected_bundle_id = str(selected_option.get("bundle_id", "") or "")
        same_bundle = (
            self._batch_current_bundle_id is not None
            and self._batch_current_bundle_id == selected_bundle_id
            and self._current_zapret_runtime is not None
            and self._current_zapret_runtime.exists()
        )
        active_root: Path | None = None
        process: subprocess.Popen[Any] | None = None
        try:
            if same_bundle:
                active_root = self._current_zapret_runtime
                self._apply_zapret_runtime_switches(active_root)
            else:
                active_root = self._prepare_active_zapret_runtime(
                    selected_bundle_root=selected_bundle_root,
                    selected_bundle_id=selected_bundle_id,
                    selected_script_name=selected_script.name,
                )
                self._current_zapret_runtime = active_root
                self._apply_zapret_runtime_switches(active_root)
                self._ensure_zapret_user_lists(active_root / "lists")
                self._materialize_visible_merged_runtime(active_root)
            self._batch_current_bundle_id = selected_bundle_id
            active_script = active_root / selected_script.name
            bin_dir = active_root / "bin"
            lists_dir = active_root / "lists"
            if not active_script.exists():
                raise FileNotFoundError(f"Selected general was not materialized: {active_script}")
            if not (bin_dir / WINWS2_EXE).exists():
                raise FileNotFoundError(f"{WINWS2_EXE} was not materialized: {bin_dir / WINWS2_EXE}")
            zapret2_command = self._extract_zapret2_command(active_script, bin_dir=bin_dir, lists_dir=lists_dir)
            self._last_start_warnings = list(self._last_command_warnings)
            zapret2_command = self._apply_selected_service_command_extensions(zapret2_command, lists_dir=lists_dir)
            zapret2_command = self._apply_vpn_priority_to_command(zapret2_command, lists_dir=lists_dir)
            zapret2_command = self._apply_routing_rules(
                zapret2_command, bin_dir=bin_dir, lists_dir=lists_dir
            )
            if platform.IS_LINUX:
                self.logging.log(
                    "info",
                    "Linux zapret launch",
                    executable=zapret2_command[0] if zapret2_command else "",
                    argv=zapret2_command[1:],
                    capture_tcp=self._linux_capture_tcp,
                    capture_udp=self._linux_capture_udp,
                )
            if not zapret2_command:
                state = ComponentState(
                    component_id=component_id,
                    status="error",
                    last_error="Failed to parse winws2 command from selected general file.",
                )
                self._states[component_id] = state
                return state
            process, engine_pid = self._spawn_zapret_engine(
                zapret2_command, bin_dir, args_root=active_root
            )
            if process is not None:
                self._processes[component_id] = process
            attempts = 10 if platform.IS_WINDOWS else 40
            delay = 0.2 if platform.IS_WINDOWS else 0.5
            running = self._await_engine_ready(process, attempts, delay)
            if running:
                try:
                    (active_root / ".driver_path_in_use").write_text(datetime.utcnow().isoformat(), encoding="utf-8")
                except Exception:
                    pass
                self._track_active_driver_services()
                state = ComponentState(component_id=component_id, status="running", pid=engine_pid)
            else:
                self._close_source_log_stream("zapret")
                log_hint = self._recent_source_log_error("zapret")
                error_message = log_hint or "winws2 did not start."
                state = ComponentState(component_id=component_id, status="error", last_error=error_message)
        except ValueError as error:
            state = ComponentState(component_id=component_id, status="error", last_error=str(error))
        except OSError as error:
            needs_privileges = getattr(error, "winerror", 0) == 740 or isinstance(error, PermissionError)
            if needs_privileges:
                state = ComponentState(
                    component_id=component_id,
                    status="error",
                    last_error=(
                        "Administrator rights are required for winws2/WinDivert."
                        if platform.IS_WINDOWS
                        else f"Привилегированный воркер недоступен: {error}"
                    ),
                )
            else:
                state = ComponentState(component_id=component_id, status="error", last_error=str(error))
        except Exception as error:
            state = ComponentState(component_id=component_id, status="error", last_error=str(error))
        if state.status != "running":
            if process and process.poll() is None:
                try:
                    process.terminate()
                    process.wait(timeout=2)
                except Exception:
                    try:
                        process.kill()
                    except Exception:
                        pass
            # A failed start must not leave a runtime that the next strategy
            # of the same bundle would reuse.
            self._force_stop_zapret_runtime()
            if active_root is not None:
                self._reset_active_runtime_dir(active_root)
            self._current_zapret_runtime = None
            self._batch_current_bundle_id = None
        self._states[component_id] = state
        return state

    def _spawn_zapret_engine(self, command: list[str], bin_dir: Path, *, args_root: Path | None = None):
        """Запустить nfqws2 через единый воркер или напрямую (fallback).

        ``args_root`` задаёт активный runtime, относительно которого
        аргументы с путями сокращаются до относительных (рабочий каталог
        движка — ``bin``). Команда, не помещающаяся в лимит Windows
        CreateProcess, проверяется до запуска: движок принимает один
        ``@config`` не больше 16380 байт, поэтому слишком длинная команда
        отклоняется с понятной ошибкой, а не запускает движок впустую.
        """
        if not command:
            raise ValueError("engine command is empty")
        command = self._ensure_engine_qnum(command)
        if platform.IS_LINUX:
            if not self._linux_capture_tcp and not self._linux_capture_udp:
                self._capture_from_engine_args(command)
        if args_root is not None and platform.IS_WINDOWS:
            compacted = engine_args.compact_runtime_paths(
                list(command[1:]), Path(args_root), Path(bin_dir)
            )
            command = [command[0], *compacted]
            launch, args_path = engine_args.prepare_engine_launch(
                command, Path(args_root)
            )
            self.logging.log(
                "info",
                "Zapret engine launch prepared",
                mode="config_file" if args_path is not None else "direct",
                args=len(command) - 1,
                command_length=engine_args.command_line_length(
                    command[0], command[1:]
                ),
                path=str(args_path) if args_path is not None else "",
                active_root=str(args_root),
            )
            if args_path is not None:
                self.logging.log(
                    "info",
                    "Zapret engine command written to file",
                    path=str(args_path),
                    args=len(command) - 1,
                    size_bytes=engine_args.validate_args_file(args_path),
                )
            command = launch
        if platform.IS_LINUX:
            try:
                reply = privileged_daemon.start_engine(
                    command,
                    capture_tcp=self._linux_capture_tcp,
                    capture_udp=self._linux_capture_udp,
                    cwd=bin_dir,
                    log_path=self.logging.source_log_path("zapret"),
                )
            except privileged_daemon.DaemonUnavailable as error:
                raise PermissionError(str(error)) from error
            pid = int(reply.get("pid") or 0)
            return None, pid or None
        process = subprocess.Popen(
            self._engine_launch_command(command),
            cwd=str(bin_dir),
            **self._popen_kwargs,
            stdout=self._open_source_log_stream("zapret"),
            stderr=subprocess.STDOUT,
        )
        if self._job:
            self._job.assign_pid(process.pid)
        return process, process.pid

    def _engine_launch_command(self, command: list[str]) -> list[str]:
        """Linux: nfqws2 запускается через polkit-helper с правами root.

        Windows и уже привилегированный процесс запускают движок напрямую.
        """
        if platform.IS_WINDOWS:
            return list(command)
        wrapped = platform.wrap_privileged(
            command,
            capture_tcp=self._linux_capture_tcp,
            capture_udp=self._linux_capture_udp,
        )
        if wrapped is None:
            raise PermissionError(
                "Нет прав на nfqws2/nftables и не найден pkexec. "
                "Установите polkit и zapret-zen-privileged."
            )
        return wrapped

    def _remember_linux_capture(self, capture: Any) -> None:
        if not platform.IS_LINUX or not isinstance(capture, dict):
            return

        def _format(ranges: Any) -> str:
            parts: list[str] = []
            for item in list(ranges or []):
                try:
                    start, end = int(item[0]), int(item[1])
                except (TypeError, ValueError, IndexError):
                    continue
                parts.append(str(start) if start == end else f"{start}-{end}")
            return ",".join(parts)

        self._linux_capture_tcp = _format(
            [*list(capture.get("tcp_out") or []), *list(capture.get("tcp_in") or [])]
        )
        self._linux_capture_udp = _format(
            [*list(capture.get("udp_out") or []), *list(capture.get("udp_in") or [])]
        )

    def _allocate_linux_qnum(self) -> int:
        """Свободный номер NFQUEUE (200–299), как в Rust-supervisor."""
        used: set[int] = set()
        try:
            for line in Path("/proc/net/netfilter/nfnetlink_queue").read_text(
                encoding="utf-8", errors="ignore"
            ).splitlines():
                fields = line.split()
                if fields and fields[0].isdigit():
                    used.add(int(fields[0]))
        except OSError:
            pass
        for qnum in range(200, 300):
            if qnum not in used:
                return qnum
        return 200

    def _capture_from_engine_args(self, argv: list[str]) -> None:
        tcp: list[str] = []
        udp: list[str] = []
        for arg in argv:
            lowered = arg.lower()
            if lowered.startswith("--filter-tcp="):
                tcp.extend(part for part in arg.split("=", 1)[1].split(",") if part)
            elif lowered.startswith("--filter-udp="):
                udp.extend(part for part in arg.split("=", 1)[1].split(",") if part)
        if tcp:
            self._linux_capture_tcp = ",".join(dict.fromkeys(tcp))
        if udp:
            self._linux_capture_udp = ",".join(dict.fromkeys(udp))

    def _ensure_engine_qnum(self, command: list[str]) -> list[str]:
        """nfqws2 обязан слушать ту же очередь, что и nftables."""
        if not platform.IS_LINUX or not command:
            return command
        if any(arg.startswith("--qnum=") for arg in command[1:]):
            return command
        command.insert(1, f"--qnum={self._allocate_linux_qnum()}")
        return command

    @staticmethod
    def _looks_like_windows_path(arg: str) -> bool:
        return _WINDOWS_PATH_HINT.search(arg) is not None

    def _linuxify_engine_args(
        self, argv: list[str], warnings: list[str] | None = None
    ) -> list[str]:
        """Перевести winws2-флаги в nfqws2, когда Rust-ядро недоступно."""
        if not platform.IS_LINUX:
            return list(argv)
        result: list[str] = []
        for arg in argv:
            lowered = arg.lower()
            if lowered.startswith("--wf-tcp-"):
                result.append("--filter-tcp=" + arg.split("=", 1)[-1])
                continue
            if lowered.startswith("--wf-udp-"):
                result.append("--filter-udp=" + arg.split("=", 1)[-1])
                continue
            if lowered.startswith("--wf-"):
                # WinDivert-специфичные фильтры nfqws2 не понимает.
                if warnings is not None:
                    if lowered.startswith("--wf-raw-part"):
                        warnings.append(
                            "--wf-raw-part is Windows-only and cannot be reduced to ports: "
                            f"{arg}"
                        )
                    else:
                        warnings.append(
                            f"Windows-only argument dropped for nfqws2: {arg}"
                        )
                continue
            # Only path-like arguments lose their backslashes: desync values
            # may legitimately contain regex escapes such as ``\d``.
            if "\\" in arg and _looks_like_windows_path(arg):
                result.append(arg.replace("\\", "/"))
            else:
                result.append(arg)
        return result

    def _compact_windows_command_paths(
        self,
        command: list[str],
        *,
        runtime_root: Path,
        bin_dir: Path,
    ) -> list[str]:
        """Shorten absolute active-runtime paths relative to the engine cwd."""
        if not platform.IS_WINDOWS or not command:
            return command
        compacted = engine_args.compact_runtime_paths(
            [str(arg) for arg in command[1:]],
            Path(runtime_root),
            Path(bin_dir),
        )
        return [command[0], *compacted]

    def _extract_zapret2_command(self, script_path: Path, bin_dir: Path, lists_dir: Path) -> list[str]:
        self._last_command_warnings = []
        options = {
            "script_path": str(script_path),
            "bin_dir": str(bin_dir),
            "lists_dir": str(lists_dir),
            "include_service_extensions": False,
            "apply_vpn_priority": False,
        }
        if platform.IS_LINUX:
            qnum = self._allocate_linux_qnum()
            options.update(
                {
                    "nfqws2_path": str(bin_dir / WINWS2_EXE),
                    "executable": str(bin_dir / WINWS2_EXE),
                    "qnum": qnum,
                }
            )
        plan = self._rust_command_plan(
            script_name=script_path.name,
            options=options,
        )
        if plan is not None and plan.get("argv"):
            self._last_command_warnings = [
                str(warning) for warning in (plan.get("warnings") or [])
            ]
            self._remember_linux_capture(plan.get("capture"))
            executable = Path(str(plan.get("executable", "")))
            if executable.exists():
                command = [str(executable), *[str(arg) for arg in plan["argv"]]]
                return self._compact_windows_command_paths(
                    command,
                    runtime_root=script_path.parent,
                    bin_dir=bin_dir,
                )
            return []
        variables = self._strategy_variables(script_path, bin_dir=bin_dir, lists_dir=lists_dir)
        strategy = parse_strategy_text(read_strategy_text(script_path), variables)
        if strategy is None:
            return []
        executable = bin_dir / WINWS2_EXE
        if not executable.exists():
            return []
        fallback_warnings: list[str] = []
        fallback_argv = self._linuxify_engine_args(strategy.argv, fallback_warnings)
        self._last_command_warnings = fallback_warnings
        if platform.IS_LINUX:
            self._capture_from_engine_args(fallback_argv)
            if not any(arg.startswith("--qnum=") for arg in fallback_argv):
                fallback_argv.insert(0, f"--qnum={self._allocate_linux_qnum()}")
        command = [str(executable), *fallback_argv]
        return self._compact_windows_command_paths(
            command,
            runtime_root=script_path.parent,
            bin_dir=bin_dir,
        )

    def _rust_command_plan(self, *, script_name: str, options: dict[str, Any]) -> dict[str, Any] | None:
        """Windows command plan from the native core, or ``None`` to fall back."""
        if not core_bridge.enabled():
            return None
        if platform.IS_MACOS:
            dialect = "macos"
        elif platform.IS_WINDOWS:
            dialect = "windows"
        else:
            dialect = "linux"
        payload = core_bridge.compose_command(
            core_bridge.serialize_paths(self.storage.paths),
            core_bridge.serialize_settings(self.settings.get()),
            script_name,
            dialect,
            json.dumps(options, ensure_ascii=False),
        )
        if not payload:
            return None
        try:
            plan = json.loads(payload)
        except ValueError:
            return None
        return plan if isinstance(plan, dict) else None

    def _strategy_variables(self, script_path: Path, *, bin_dir: Path, lists_dir: Path) -> dict[str, str]:
        script_dir = script_path.parent
        lua_dir = script_dir / "lua"
        game_filter, game_filter_tcp, game_filter_udp = self._get_game_filter_values(script_dir)
        youtube_mode = read_youtube_ws_mode(script_dir / "utils" / YOUTUBE_WS_FILENAME)
        youtube_options, youtube_profile = resolve_youtube_ws_args(youtube_mode)
        return {
            "%~dp0": str(script_dir) + os.sep,
            "%CD%": str(script_dir),
            "%BIN%": str(bin_dir) + os.sep,
            "%LISTS%": str(lists_dir) + os.sep,
            "%LUA%": str(lua_dir) + os.sep,
            "%GameFilter%": game_filter,
            "%GameFilterTCP%": game_filter_tcp,
            "%GameFilterUDP%": game_filter_udp,
            "%YoutubeWSOptions%": " ".join(youtube_options),
            "%YoutubeWSProfile%": " ".join(youtube_profile),
        }

    def _apply_vpn_priority_to_command(self, command: list[str], *, lists_dir: Path) -> list[str]:
        if not command or not sys.platform.startswith("win"):
            return command
        try:
            vpn_data = self.vpn_detector.detect_vpn_priority_context()
        except Exception as error:
            self.logging.log("warning", "Failed to detect VPN priority context", error=str(error))
            return command

        adapter_indexes = [int(item) for item in vpn_data.get("adapter_indexes", []) if str(item).isdigit()]
        remote_ips = [str(item).strip() for item in vpn_data.get("remote_ips", []) if str(item).strip()]
        excluded_udp_ports = self.vpn_detector.parse_port_ranges(self.settings.get().zapret_udp_exclude_ports)
        if excluded_udp_ports:
            command = self._exclude_udp_ports_from_command(command, excluded_udp_ports)
        if not adapter_indexes and not remote_ips:
            return command

        updated = list(command)
        raw_parts: list[str] = []
        if adapter_indexes:
            raw_filter = " and ".join(f"(ifIdx != {index} and subIfIdx != {index})" for index in sorted(set(adapter_indexes)))
            raw_parts.append(raw_filter)

        if remote_ips:
            vpn_exclude_path = lists_dir / "ipset-vpn-exclude.txt"
            vpn_exclude_path.write_text("\n".join(sorted(set(remote_ips))) + "\n", encoding="utf-8")
            updated.append(f"--ipset-exclude={vpn_exclude_path}")

        if raw_parts:
            combined_filter = " and ".join(f"({part})" for part in raw_parts)
            updated.append(f"--wf-raw-part={combined_filter}")

        self.logging.log(
            "info",
            "Applied VPN priority safeguards to zapret",
            adapter_indexes=sorted(set(adapter_indexes)),
            remote_ips=sorted(set(remote_ips)),
            excluded_udp_ports=self.settings.get().zapret_udp_exclude_ports,
        )
        runtime_root = lists_dir.parent
        return self._compact_windows_command_paths(
            updated,
            runtime_root=runtime_root,
            bin_dir=runtime_root / "bin",
        )

    def _exclude_udp_ports_from_command(self, command: list[str], excluded_ranges: list[tuple[int, int]]) -> list[str]:
        updated: list[str] = []
        for arg in command:
            if arg.startswith(_UDP_PORT_ARG_PREFIXES):
                key, value = arg.split("=", 1)
                ranges = self._parse_port_ranges(value)
                if ranges:
                    filtered = self._subtract_port_ranges(ranges, excluded_ranges)
                    value = self._format_port_ranges(filtered) or "12"
                    arg = f"{key}={value}"
            updated.append(arg)
        return updated

    def _subtract_port_ranges(
        self,
        ranges: list[tuple[int, int]],
        excluded_ranges: list[tuple[int, int]],
    ) -> list[tuple[int, int]]:
        result: list[tuple[int, int]] = []
        for start, end in ranges:
            segments = [(start, end)]
            for ex_start, ex_end in excluded_ranges:
                next_segments: list[tuple[int, int]] = []
                for seg_start, seg_end in segments:
                    if ex_end < seg_start or ex_start > seg_end:
                        next_segments.append((seg_start, seg_end))
                        continue
                    if seg_start < ex_start:
                        next_segments.append((seg_start, ex_start - 1))
                    if ex_end < seg_end:
                        next_segments.append((ex_end + 1, seg_end))
                segments = next_segments
            result.extend(segment for segment in segments if segment[0] <= segment[1])
        return result

    def _format_port_ranges(self, ranges: list[tuple[int, int]]) -> str:
        return ",".join(str(start) if start == end else f"{start}-{end}" for start, end in ranges)

    def _parse_port_ranges(self, value: str) -> list[tuple[int, int]]:
        ranges: list[tuple[int, int]] = []
        seen: set[tuple[int, int]] = set()
        for raw in re.split(r"[\s,;]+", str(value or "")):
            token = raw.strip()
            if not token:
                continue
            if "-" in token:
                left, right = token.split("-", 1)
            else:
                left = right = token
            try:
                start = int(left)
                end = int(right)
            except ValueError:
                continue
            if start > end:
                start, end = end, start
            if start < 1 or end > 65535:
                continue
            item = (start, end)
            if item in seen:
                continue
            seen.add(item)
            ranges.append(item)
        return ranges

    def _detect_vpn_priority_context(self) -> dict[str, list[str]]:
        script = r"""
$patterns = @('nekobox','nekoray','v2rayn','xray','xrayw','sing-box','singbox','clash','mihomo','hiddify','outline','wireguard','openvpn','amnezia','warp')
$adapterPatterns = @('wintun','wireguard','openvpn','tap-','tap_windows','vpn','v2ray','xray','nekobox','nekoray','sing-box','clash','mihomo','tun')

$procById = @{}
Get-CimInstance Win32_Process | ForEach-Object {
  $name = ([string]$_.Name).ToLowerInvariant()
  $path = ([string]$_.ExecutablePath).ToLowerInvariant()
  $cmd = ([string]$_.CommandLine).ToLowerInvariant()
  foreach ($pattern in $patterns) {
    if ($name.Contains($pattern) -or $path.Contains($pattern) -or $cmd.Contains($pattern)) {
      $procById[[int]$_.ProcessId] = $true
      break
    }
  }
}

$remoteIps = New-Object System.Collections.Generic.HashSet[string]
Get-NetTCPConnection -State Established -ErrorAction SilentlyContinue | ForEach-Object {
  $pid = [int]$_.OwningProcess
  if (-not $procById.ContainsKey($pid)) { return }
  $ip = ([string]$_.RemoteAddress).Trim()
  if (-not $ip) { return }
  if ($ip -in @('127.0.0.1','0.0.0.0','::','::1')) { return }
  [void]$remoteIps.Add($ip)
}

$adapterIndexes = New-Object System.Collections.Generic.HashSet[int]
Get-NetAdapter -ErrorAction SilentlyContinue | ForEach-Object {
  $joined = (([string]$_.Name) + ' ' + ([string]$_.InterfaceDescription)).ToLowerInvariant()
  foreach ($pattern in $adapterPatterns) {
    if ($joined.Contains($pattern)) {
      [void]$adapterIndexes.Add([int]$_.ifIndex)
      break
    }
  }
}

[pscustomobject]@{
  adapter_indexes = @($adapterIndexes | Sort-Object)
  remote_ips = @($remoteIps | Sort-Object)
} | ConvertTo-Json -Compress
"""
        proc = self._run_powershell_json(script)
        if not proc:
            return {"adapter_indexes": [], "remote_ips": []}
        try:
            payload = json.loads(proc)
        except json.JSONDecodeError:
            return {"adapter_indexes": [], "remote_ips": []}
        adapter_indexes = payload.get("adapter_indexes", []) if isinstance(payload, dict) else []
        remote_ips = payload.get("remote_ips", []) if isinstance(payload, dict) else []
        if not isinstance(adapter_indexes, list):
            adapter_indexes = [adapter_indexes] if adapter_indexes not in (None, "") else []
        if not isinstance(remote_ips, list):
            remote_ips = [remote_ips] if remote_ips not in (None, "") else []
        return {
            "adapter_indexes": [str(item) for item in adapter_indexes if str(item).strip()],
            "remote_ips": [str(item) for item in remote_ips if self._looks_like_ip_address(str(item))],
        }

    def _run_powershell_json(self, script: str) -> str:
        startup = self._startupinfo
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            capture_output=True,
            check=False,
            **self._popen_kwargs,
            startupinfo=startup,
        )
        stderr = decode_process_output(proc.stderr)
        if proc.returncode != 0:
            self.logging.log("warning", "PowerShell helper failed", stderr=stderr.strip()[-1000:])
            return ""
        return decode_process_output(proc.stdout).strip()

    def _looks_like_ip_address(self, value: str) -> bool:
        candidate = value.strip()
        if not candidate:
            return False
        if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", candidate):
            return True
        return ":" in candidate and re.fullmatch(r"[0-9a-fA-F:]+", candidate) is not None

    def _fortnite_service_selected(self) -> bool:
        return "fortnite" in {str(item) for item in list(self.settings.get().selected_service_ids or [])}

    def _set_diagnostic_runtime_override(self, enabled: bool) -> None:
        self._diagnostic_runtime_override = bool(enabled)

    QUIC_BLOCK_RULE_NAME = "Zapret-Zen Block QUIC"
    QUIC_BLOCK_MARKER = "quic_block.enabled"

    def _quic_block_marker(self) -> Path:
        return self.storage.paths.data_dir / self.QUIC_BLOCK_MARKER

    def _quic_block_rule_exists(self) -> bool:
        try:
            proc = self._run_quiet([
                "netsh", "advfirewall", "firewall", "show", "rule",
                f"name={self.QUIC_BLOCK_RULE_NAME}",
            ])
        except Exception as error:
            self.logging.log("warning", "Failed to query QUIC firewall rule", error=str(error))
            return False
        return proc.returncode == 0

    def _set_quic_blocked_unix(self, blocked: bool) -> bool:
        marker = self._quic_block_marker()
        if not blocked and not marker.exists():
            # Таблицы нет: не дёргаем helper и не показываем polkit ради no-op.
            return True
        if platform.IS_MACOS:
            self.logging.log(
                "warning",
                "QUIC firewall rule change failed",
                enabled=blocked,
                output=(
                    "macOS pf anchor updates require the privileged helper and "
                    "the Rust core networking backend; no packet capture engine is available."
                ),
            )
            return False
        from zapret_zen.services import privileged_daemon

        try:
            if privileged_daemon.ensure_started() and privileged_daemon.set_quic_blocked(blocked):
                self._sync_quic_block_marker(blocked, marker)
                self.logging.log("info", "QUIC firewall rule updated", enabled=blocked)
                return True
        except Exception as error:
            self.logging.log("warning", "Failed to change QUIC firewall rule", enable=blocked, error=str(error))
        helper = platform.find_privileged_helper()
        pkexec = shutil.which("pkexec") if not platform.is_privileged() else None
        if helper is None or (not platform.is_privileged() and pkexec is None):
            self.logging.log(
                "warning",
                "QUIC firewall rule change failed",
                enabled=blocked,
                output=platform.last_helper_error()
                or "zapret-zen-privileged/pkexec not found",
            )
            return False
        prefix = [str(helper)] if platform.is_privileged() else [pkexec, str(helper)]
        state = "on" if blocked else "off"
        try:
            proc = self._run_quiet([*prefix, "quic", "--state", state])
        except Exception as error:
            self.logging.log("warning", "Failed to change QUIC firewall rule", enable=blocked, error=str(error))
            return False
        ok = proc.returncode == 0
        if ok:
            self._sync_quic_block_marker(blocked, marker)
            self.logging.log("info", "QUIC firewall rule updated", enabled=blocked)
        else:
            self.logging.log(
                "warning",
                "QUIC firewall rule change failed",
                enabled=blocked,
                output=(proc.stderr or proc.stdout or "").strip(),
            )
        return ok

    def _sync_quic_block_marker(self, blocked: bool, marker: Path) -> None:
        try:
            if blocked:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text("1\n", encoding="utf-8")
            elif marker.exists():
                marker.unlink()
        except OSError as error:
            self.logging.log("debug", "Failed to update QUIC block marker", error=str(error))

    def set_quic_blocked(self, blocked: bool) -> bool:
        if not platform.IS_WINDOWS:
            return self._set_quic_blocked_unix(blocked)
        exists = self._quic_block_rule_exists()
        if blocked == exists:
            return True
        command = [
            "netsh", "advfirewall", "firewall",
            "add" if blocked else "delete", "rule",
            f"name={self.QUIC_BLOCK_RULE_NAME}",
        ]
        if blocked:
            command += ["dir=out", "action=block", "protocol=udp", "remoteport=443"]
        try:
            proc = self._run_quiet(command)
        except Exception as error:
            self.logging.log("warning", "Failed to change QUIC firewall rule", enable=blocked, error=str(error))
            return False
        ok = proc.returncode == 0
        if ok:
            self.logging.log("info", "QUIC firewall rule updated", enabled=blocked)
        else:
            self.logging.log(
                "warning",
                "QUIC firewall rule change failed",
                enabled=blocked,
                output=(proc.stderr or proc.stdout or "").strip(),
            )
        return ok

    def ensure_quic_firewall_state(self) -> None:
        try:
            desired = bool(self.settings.get().zapret_block_quic)
        except Exception:
            return
        self.set_quic_blocked(desired)

    def _should_force_fortnite_runtime_modes(self) -> bool:
        return self._fortnite_service_selected() and not self._diagnostic_runtime_override

    def _runtime_game_filter(self, runtime_root: Path) -> tuple[str, str, str]:
        mode_file = runtime_root / "utils" / "game_filter.enabled"
        if not mode_file.exists():
            return ("disabled", "", "")
        try:
            text = mode_file.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ("disabled", "", "")
        return parse_game_filter(text)

    def _get_game_filter_values(self, runtime_root: Path) -> tuple[str, str, str]:
        requested = normalize_game_filter_mode((self.settings.get().zapret_game_filter_mode or "").strip().lower())
        if self._should_force_fortnite_runtime_modes():
            requested = "all"
        runtime_mode, tcp_range, udp_range = self._runtime_game_filter(runtime_root)
        if requested != "disabled":
            if runtime_mode == requested and tcp_range and udp_range:
                return game_filter_vars(requested, tcp_range, udp_range)
            return game_filter_vars(requested)
        if runtime_mode != "disabled":
            return game_filter_vars(runtime_mode, tcp_range, udp_range)
        return game_filter_vars("disabled")

    def _apply_zapret_runtime_switches(self, runtime_root: Path) -> None:
        """Привести переключатели runtime (ipset, game filter, Youtube WS) к настройкам.

        Идемпотентна: повторный вызов с теми же настройками не меняет файлы
        youtube_ws.enabled/game_filter.enabled, если содержимое уже верное.
        Вызывается до разбора стратегии и старта winws2, поэтому активный
        runtime всегда отражает выбор пользователя.
        """
        settings = self.settings.get()
        lists_dir = runtime_root / "lists"
        utils_dir = runtime_root / "utils"
        lists_dir.mkdir(parents=True, exist_ok=True)
        utils_dir.mkdir(parents=True, exist_ok=True)

        # Youtube WS: upstream читает mode=<...> из utils/youtube_ws.enabled.
        # Выключение — не удаление файла, а mode=disabled (так же, как делает
        # сам service.bat при выборе "disabled").
        ensure_youtube_ws_mode_file(
            utils_dir / YOUTUBE_WS_FILENAME,
            self.youtube_ws_mode(),
        )

        ipset_mode = (settings.zapret_ipset_mode or "loaded").strip().lower()
        if self._should_force_fortnite_runtime_modes():
            ipset_mode = "any"
        ipset_all = lists_dir / "ipset-all.txt"
        if ipset_mode == "none":
            ipset_all.write_text("203.0.113.113/32\n", encoding="utf-8")
        elif ipset_mode == "any":
            ipset_all.write_text("", encoding="utf-8")
        elif not ipset_all.exists():
            ipset_all.write_text("", encoding="utf-8")

        game_mode = normalize_game_filter_mode((settings.zapret_game_filter_mode or "disabled").strip().lower())
        if self._should_force_fortnite_runtime_modes():
            game_mode = "all"
        game_flag = utils_dir / "game_filter.enabled"
        if game_mode != "disabled":
            runtime_mode, tcp_range, udp_range = self._runtime_game_filter(runtime_root)
            if runtime_mode != game_mode:
                tcp_range, udp_range = "", ""
            game_flag.write_text(build_game_filter_text(game_mode, tcp_range, udp_range), encoding="utf-8")
        elif game_flag.exists():
            game_flag.unlink(missing_ok=True)

    def youtube_ws_mode(self) -> str:
        """Текущий режим Youtube WS из настроек (нормализованный)."""
        if self._youtube_ws_mode_explicit and self._diagnostic_youtube_ws_mode:
            return self._diagnostic_youtube_ws_mode
        return normalize_youtube_ws_mode(self.settings.get().youtube_ws_mode)

    def youtube_ws_effective_active(self) -> bool:
        """Активен ли WS-профиль GooglevideoWS на текущей платформе."""
        return youtube_ws_effective(self.youtube_ws_mode(), posix=platform.IS_POSIX)

    def begin_youtube_ws_session(self, mode: str | None = None) -> str:
        """Зафиксировать режим WS на весь прогон диагностики/автовыбора.

        Если mode передан — он же применяется в настройках (и, соответственно,
        в utils/youtube_ws.enabled). Если нет — берётся текущий режим, чтобы
        переключение WS во время прогона не смешивало наборы таргетов.
        """
        if mode is not None:
            normalized = normalize_youtube_ws_mode(mode)
            if normalized != self.settings.get().youtube_ws_mode:
                self.settings.update(youtube_ws_mode=normalized)
            self.apply_youtube_ws_mode()
        else:
            normalized = normalize_youtube_ws_mode(self.settings.get().youtube_ws_mode)
        self._diagnostic_youtube_ws_mode = normalized
        self._youtube_ws_mode_explicit = True
        return normalized

    def end_youtube_ws_session(self) -> None:
        self._diagnostic_youtube_ws_mode = ""
        self._youtube_ws_mode_explicit = False

    def apply_youtube_ws_mode(self) -> str:
        """Переписать utils/youtube_ws.enabled в уже материализованных runtime.

        Нужен при смене режима без перезапуска: активный каталог (_active_N)
        и видимый merged-снапшот обновляются сразу, остальные переключатели
        (ipset/game filter) не трогаем.
        """
        mode = self.youtube_ws_mode()
        targets: list[Path] = []
        if self._current_zapret_runtime is not None:
            targets.append(Path(self._current_zapret_runtime))
        targets.append(self.storage.paths.merged_runtime_dir / "zapret")
        for root in targets:
            try:
                if not root.exists():
                    continue
                ensure_youtube_ws_mode_file(root / "utils" / YOUTUBE_WS_FILENAME, mode)
            except OSError as error:
                self.logging.log("warning", "Failed to apply youtube ws mode", root=str(root), error=str(error))
        return mode

    def _resolve_tg_proxy_rs_binary(self) -> Path | None:
        """Найти бинарник tg-ws-proxy-rs (bundle, AUR, PATH)."""
        names = ["tg-ws-proxy-rs.exe", "tg-ws-proxy-rs"] if platform.IS_WINDOWS else ["tg-ws-proxy-rs"]
        roots = [
            self.storage.paths.install_root,
            self.storage.paths.runtime_dir,
            self.storage.paths.runtime_dir / "tg-ws-proxy",
            self.storage.paths.install_root / "runtime",
        ]
        for root in roots:
            for name in names:
                candidate = root / name
                if candidate.is_file():
                    return candidate
        for name in names:
            found = shutil.which(name)
            if found:
                return Path(found)
        return None

    def _tg_proxy_rs_command(self, binary: Path, settings, secret: str) -> tuple[list[str], str] | None:
        """Собрать argv через Rust-ядро (``tg_proxy_argv_json``)."""
        if not core_bridge.enabled():
            return None
        payload = core_bridge.tg_proxy_argv_json(
            core_bridge.serialize_settings(settings),
            str(self.storage.paths.logs_dir / "tg-ws-proxy-rs.log"),
        )
        if not payload:
            return None
        try:
            data = json.loads(payload)
        except ValueError:
            return None
        if not isinstance(data, dict) or not isinstance(data.get("args"), list):
            return None
        normalized = str(data.get("secret") or secret)
        return [str(binary), *[str(item) for item in data["args"]]], normalized

    def _start_tg_ws_proxy(self, component_id: str) -> ComponentState:
        # всегда перезапускаем, чтобы не было конфликтов со сторонними процессами
        self.stop_component(component_id)

        settings = self.settings.get()
        secret = (settings.tg_proxy_secret or "").strip().lower()
        if secret.startswith("dd") and len(secret) > 2:
            secret = secret[2:]
        if not secret:
            secret = secrets.token_hex(16)
        if secret != settings.tg_proxy_secret:
            settings = self.settings.update(tg_proxy_secret=secret)
        supervisor = self._tg_supervisor_client(settings)
        if supervisor is not None and self._resolve_tg_proxy_rs_binary() is not None:
            try:
                state_data = supervisor.start()
            except TgProxySupervisorError as error:
                self.logging.log("warning", "Rust TG supervisor start failed", error=str(error))
                self._tg_supervisor = None
            else:
                pid = int(state_data.get("pid") or 0)
                if str(state_data.get("status") or "") == "running" or pid:
                    self._processes.pop(component_id, None)
                    state = ComponentState(component_id=component_id, status="running", pid=pid or None)
                    self._states[component_id] = state
                    self.logging.log("info", "TG WS Proxy started by Rust supervisor", pid=pid)
                    self._after_tg_proxy_ready(settings, secret)
                    return state
                self.logging.log("warning", "Rust TG supervisor returned a non-running state", state=state_data)
                self._tg_supervisor = None

        # Only tg-ws-proxy-rs may run the proxy: the Python port was removed
        # from the active execution path (migration stage 5).
        binary = self._resolve_tg_proxy_rs_binary()
        if binary is None:
            error_hint = (
                "tg-ws-proxy-rs не найден. Положите бинарник рядом с приложением "
                "или в runtime/ и повторите запуск."
            )
            self.logging.log("error", "TG WS Proxy binary is missing", error=error_hint)
            state = ComponentState(component_id=component_id, status="error", last_error=error_hint)
            self._states[component_id] = state
            self._invalidate_state_cache()
            return state
        rs_command = self._tg_proxy_rs_command(binary, settings, secret)
        if rs_command is None:
            error_hint = (
                "Rust-ядро недоступно: без него нельзя собрать argv tg-ws-proxy-rs. "
                "Соберите zapret_zen_core (maturin develop --release)."
            )
            self.logging.log("error", "TG WS Proxy argv builder is unavailable", error=error_hint)
            state = ComponentState(component_id=component_id, status="error", last_error=error_hint)
            self._states[component_id] = state
            self._invalidate_state_cache()
            return state

        # подчищаем старый процесс, если он остался в трее
        self._kill_image("tg-ws-proxy-rs")
        self._close_source_log_stream("tg-ws-proxy")
        command, secret = rs_command
        if secret and secret != settings.tg_proxy_secret:
            settings = self.settings.update(tg_proxy_secret=secret)
        display_command: list[str] = []
        hide_next = False
        for item in command:
            if hide_next:
                display_command.append("***")
                hide_next = False
            elif item == "--secret":
                display_command.append(item)
                hide_next = True
            else:
                display_command.append(item)
        self.logging.log("info", "TG WS Proxy starting", command=" ".join(display_command))
        process = subprocess.Popen(
            command,
            cwd=str(self.storage.paths.install_root),
            **self._popen_kwargs,
            stdout=self._open_source_log_stream("tg-ws-proxy"),
            stderr=subprocess.STDOUT,
        )
        listen_host = settings.tg_proxy_host
        listen_port = int(settings.tg_proxy_port)
        ready = False
        exit_code = None
        for _ in range(60):
            exit_code = process.poll()
            if exit_code is not None:
                break
            if self._is_port_listening(listen_host, listen_port):
                ready = True
                break
            time.sleep(0.5)
        if not ready:
            if exit_code is None:
                exit_code = process.poll()
            error_hint = "tg-ws-proxy-rs did not open the listening port."
            worker_error = self._recent_source_log_error("tg-ws-proxy")
            if not worker_error:
                try:
                    rs_log = self.storage.paths.logs_dir / "tg-ws-proxy-rs.log"
                    if rs_log.exists():
                        worker_error = rs_log.read_text(encoding="utf-8", errors="ignore")[-1000:].strip()
                except OSError:
                    pass
            if worker_error:
                error_hint = worker_error
            if exit_code is not None:
                error_hint += f" (exit code: {exit_code})"
            try:
                process.kill()
            except Exception:
                pass
            try:
                process.wait(timeout=2)
            except Exception:
                pass
            self._close_source_log_stream("tg-ws-proxy")
            state = ComponentState(
                component_id=component_id,
                status="error",
                last_error=error_hint,
            )
            self._states[component_id] = state
            self.logging.log("error", "TG WS Proxy failed to start", error=error_hint)
            return state
        if self._job:
            self._job.assign_pid(process.pid)
        state = ComponentState(component_id=component_id, status="running", pid=process.pid)
        self._processes[component_id] = process
        self._states[component_id] = state
        self.logging.log("info", "TG WS Proxy started", pid=process.pid)
        self._after_tg_proxy_ready(settings, secret)
        return state

    def _import_dns_manager(self):
        script_path = self.storage.paths.runtime_dir / "dns_manager.py"
        if not script_path.exists():
            raise FileNotFoundError(f"dns_manager.py not found at {script_path}")
        import importlib.util
        spec = importlib.util.spec_from_file_location("dns_manager", str(script_path))
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not load dns_manager.py from {script_path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def _dns_manager_state_file(self) -> Path:
        return self.storage.paths.data_dir / "dns_manager_state.json"

    def _dns_manager_is_active(self) -> bool:
        state_file = self._dns_manager_state_file()
        if not state_file.exists():
            return False
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            return bool(data.get("active", False))
        except (json.JSONDecodeError, OSError):
            return False

    def _start_dns_manager(self, component_id: str) -> ComponentState:
        if not platform.IS_WINDOWS and not platform.IS_LINUX and not platform.IS_MACOS:
            state = ComponentState(
                component_id=component_id,
                status="error",
                last_error="DNS Manager is not supported on this platform.",
            )
            self._states[component_id] = state
            return state
        settings = self.settings.get()
        custom = bool(getattr(settings, "dns_custom_server", False))
        custom_doh = (getattr(settings, "dns_custom_doh", "") or "").strip()
        preset = (settings.selected_dns_preset or "").strip()
        if custom:
            if not custom_doh:
                state = ComponentState(
                    component_id=component_id,
                    status="error",
                    last_error="Custom DNS-over-HTTPS address is empty.",
                )
                self._states[component_id] = state
                return state
            source = "custom"
        else:
            source = preset or "preset"
            if not preset:
                try:
                    presets = self.list_dns_presets()
                    if presets:
                        preset = str(presets[0].get("id", "")).strip()
                except Exception:
                    preset = ""
            if not preset:
                state = ComponentState(
                    component_id=component_id,
                    status="error",
                    last_error="No DNS preset selected.",
                )
                self._states[component_id] = state
                return state
        try:
            dns = self._import_dns_manager()
            state_file = self._dns_manager_state_file()

            if self._dns_manager_is_active():
                try:
                    state = dns.read_state(state_file)
                    adapters = state.get("previous_adapters")
                    if adapters:
                        try:
                            dns.restore_system_dns(adapters)
                        except RuntimeError:
                            pass
                except Exception:
                    pass
                try:
                    dns.reset_system_dns()
                except RuntimeError:
                    pass
                try:
                    dns.write_state(state_file, {"active": False})
                except Exception:
                    pass

            if custom:
                ipv4, ipv6 = dns.resolve_doh_host(custom_doh)
                if not ipv4 and not ipv6:
                    raise ValueError(f"Could not resolve DNS-over-HTTPS host: {custom_doh}")
                doh_url = custom_doh
            else:
                p = dns.PRESETS.get(preset)
                if p is None:
                    raise ValueError(f"Unknown DNS preset: {preset}")
                ipv4 = list(p["ipv4"])
                ipv6 = list(p.get("ipv6", []))
                doh_url = p.get("doh", "")
                if doh_url:
                    resolved4, resolved6 = dns.resolve_doh_host(doh_url)
                    if resolved4:
                        ipv4 = resolved4
                    if resolved6:
                        ipv6 = resolved6

            adapters = dns.snapshot_system_dns()
            if not adapters:
                raise RuntimeError("No active network adapters/links found for DNS snapshot")

            if platform.IS_MACOS and not platform.is_root():
                # Use the one-shot macOS authorization workflow instead of a
                # direct networksetup call that would fail with EPERM.
                from zapret_zen.services import macos_privileged

                privileged = macos_privileged.run_dns_action(
                    "dns_apply",
                    {
                        "snapshot": adapters,
                        "ipv4": list(ipv4),
                        "ipv6": list(ipv6),
                    },
                )
                if not privileged.ok:
                    raise PermissionError(
                        privileged.message
                        or "Для изменения DNS на macOS требуются права администратора."
                    )
            else:
                dns.apply_system_dns(adapters, ipv4, ipv6, doh=doh_url)
            dns.write_state(state_file, {
                "active": True,
                "servers": {"ipv4": list(ipv4), "ipv6": list(ipv6), "source": source, "doh": doh_url},
                "previous_adapters": adapters,
                "snapshot_at": datetime.utcnow().isoformat(),
                "updated_at": datetime.utcnow().isoformat(),
                "last_error": "",
            })

            state = ComponentState(component_id=component_id, status="running")
            self._states[component_id] = state
            self.logging.log("info", "DNS Manager applied DNS-over-HTTPS", source=source, doh=doh_url)
            return state
        except Exception as error:
            state = ComponentState(
                component_id=component_id,
                status="error",
                last_error=str(error),
            )
            self._states[component_id] = state
            self.logging.log("error", "DNS Manager failed to apply DNS-over-HTTPS", source=source, error=str(error))
            return state

    def _stop_dns_manager(self, component_id: str) -> ComponentState:
        state = ComponentState(component_id=component_id, status="stopped")
        if not platform.IS_WINDOWS and not platform.IS_LINUX and not platform.IS_MACOS:
            self._states[component_id] = state
            return state
        try:
            dns = self._import_dns_manager()
            state_file = self._dns_manager_state_file()

            s = dns.read_state(state_file)
            adapters = s.get("previous_adapters")
            if adapters and not (platform.IS_MACOS and not platform.is_root()):
                try:
                    dns.restore_system_dns(adapters)
                except RuntimeError as error:
                    self.logging.log("warning", "DNS Manager restore had issues", error=str(error))
            reset_ok = True
            if platform.IS_MACOS and not platform.is_root():
                from zapret_zen.services import macos_privileged

                reset = macos_privileged.run_dns_action("dns_reset")
                if not reset.ok:
                    reset_ok = False
                    state.last_error = (
                        reset.message
                        or "Не удалось сбросить DNS на macOS: нужны права администратора."
                    )
                    self.logging.log("warning", "DNS Manager reset had issues", error=state.last_error)
            else:
                try:
                    dns.reset_system_dns()
                except RuntimeError as error:
                    reset_ok = False
                    state.last_error = str(error)
                    self.logging.log("warning", "DNS Manager reset had issues", error=str(error))
            if not reset_ok:
                # DNS was not restored/reset: never report a clean "stopped".
                state.status = "error"
            dns.write_state(state_file, {
                "active": not reset_ok,
                "reset_at": datetime.utcnow().isoformat(),
                "last_error": state.last_error,
            })
            if reset_ok:
                self.logging.log("info", "DNS Manager stopped (DNS reset)")
        except Exception as error:
            state.last_error = str(error)
            try:
                dns = self._import_dns_manager()
                dns.write_state(self._dns_manager_state_file(), {
                    "active": False,
                    "reset_at": datetime.utcnow().isoformat(),
                    "last_error": str(error),
                })
            except Exception:
                pass
            self.logging.log("warning", "DNS Manager reset failed", error=str(error))
        self._states[component_id] = state
        return state

    def list_dns_presets(self) -> list[dict[str, str]]:
        try:
            dns = self._import_dns_manager()
            presets = []
            existing_ids: set[str] = set()
            for key, p in dns.PRESETS.items():
                presets.append({
                    "id": key,
                    "name": p.get("name", key),
                    "ipv4": ", ".join(p.get("ipv4", [])),
                    "ipv6": ", ".join(p.get("ipv6", [])),
                    "doh": p.get("doh", ""),
                })
                existing_ids.add(key)
            presets.extend(self._load_mod_dns_presets(existing_ids))
            return presets
        except Exception as error:
            self.logging.log("warning", "Failed to list DNS presets", error=str(error))
            return []

    def _load_mod_dns_presets(self, existing_ids: set[str]) -> list[dict[str, str]]:
        installed_path = self.storage.paths.data_dir / "installed_mods.json"
        if not installed_path.exists():
            return []
        try:
            installed = json.loads(installed_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        if not isinstance(installed, list):
            return []
        presets: list[dict[str, str]] = []
        for mod_entry in installed:
            if not isinstance(mod_entry, dict):
                continue
            if not mod_entry.get("enabled", False):
                continue
            mod_path = Path(str(mod_entry.get("path", "")))
            dns_file = mod_path / "utils" / "dns_manager.json"
            if not dns_file.is_file():
                continue
            try:
                raw = json.loads(dns_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                self.logging.log("warning", "Failed to read dns_manager.json", mod_id=mod_entry.get("id", ""))
                continue
            if not isinstance(raw, list):
                continue
            mod_id = str(mod_entry.get("id", "mod"))
            for entry in raw:
                if not isinstance(entry, dict):
                    continue
                preset_id = str(entry.get("id", "")).strip()
                if not preset_id:
                    continue
                if preset_id in existing_ids:
                    continue
                existing_ids.add(preset_id)
                ipv4_list = entry.get("ipv4", [])
                ipv6_list = entry.get("ipv6", [])
                if not isinstance(ipv4_list, list):
                    ipv4_list = []
                if not isinstance(ipv6_list, list):
                    ipv6_list = []
                presets.append({
                    "id": preset_id,
                    "name": str(entry.get("name", preset_id)),
                    "ipv4": ", ".join(str(ip) for ip in ipv4_list),
                    "ipv6": ", ".join(str(ip) for ip in ipv6_list),
                    "doh": entry.get("doh", ""),
                })
        return presets

    def _get_zapret_bundles(self, enabled_only: bool, *, include_hidden_generals: bool = False) -> list[dict[str, Any]]:
        return self.runtime_builder.get_zapret_bundles(enabled_only, include_hidden_generals=include_hidden_generals)

    def _general_option_sort_key(self, item: dict[str, str]) -> tuple[int, int, str]:
        return self.runtime_builder.general_option_sort_key(item)

    def _resolve_selected_general_option(self) -> dict[str, str] | None:
        options = self.list_zapret_generals()
        if not options:
            return None
        settings = self.settings.get()
        selected = settings.selected_zapret_general
        picked = next((item for item in options if item["id"] == selected), None)
        if picked is None:
            picked = options[0]
        return picked

    def _option_windows_only_losses(self, option: dict[str, str]) -> tuple[str, ...]:
        """Windows-only аргументы, которые будут потеряны при переводе на nfqws2."""
        if not platform.IS_POSIX:
            return ()
        raw_path = str(option.get("path", "") or "").strip()
        if not raw_path:
            return ()
        script = Path(raw_path)
        if not script.is_file():
            return ()
        root = script.parent
        runtime_root = self.storage.paths.runtime_dir / platform.RUNTIME_PACK

        def pick(name: str) -> Path:
            in_bundle = root / name
            return in_bundle if in_bundle.is_dir() else runtime_root / name

        options = {
            "script_path": str(script),
            "bin_dir": str(pick("bin")),
            "lists_dir": str(pick("lists")),
            "lua_dir": str(pick("lua")),
            "include_service_extensions": False,
            "apply_vpn_priority": False,
            "check_paths": False,
        }
        plan = self._rust_command_plan(script_name=script.name, options=options)
        if plan is None:
            return ()
        return windows_only_losses(
            [str(warning) for warning in (plan.get("warnings") or [])]
        )

    def _prepare_active_zapret_runtime(
        self,
        selected_bundle_root: Path,
        selected_bundle_id: str,
        selected_script_name: str,
        *,
        protected_root: Path | None = None,
    ) -> Path:
        return self.runtime_builder.prepare_active_zapret_runtime(
            selected_bundle_root,
            selected_bundle_id,
            selected_script_name,
            protected_root=protected_root,
        )

    def _materialize_visible_merged_runtime(self, active_root: Path) -> None:
        target_root = self.storage.paths.merged_runtime_dir / "zapret"
        if target_root.exists():
            shutil.rmtree(target_root, ignore_errors=True)
        shutil.copytree(active_root, target_root, dirs_exist_ok=True, ignore=self._runtime_copy_ignore)

    def _runtime_copy_ignore(self, directory: str, names: list[str]) -> set[str]:
        ignored_names = {".git", ".github", "__pycache__", ".mypy_cache", ".pytest_cache"}
        ignored_suffixes = {".pyc", ".pyo"}
        return {name for name in names if name in ignored_names or Path(name).suffix.lower() in ignored_suffixes}

    def _merge_lists_into_target(self, target_lists: Path, source_lists: Path) -> None:
        for source in source_lists.glob("*.txt"):
            target = target_lists / source.name
            existing = self._read_list_lines(target)
            incoming = self._read_list_lines(source)
            merged = self._merge_with_conflict_resolution(target_lists, target.name.lower(), existing, incoming)
            target.write_text("\n".join(merged) + ("\n" if merged else ""), encoding="utf-8")

    def _merge_with_conflict_resolution(
        self,
        target_lists: Path,
        filename: str,
        existing: list[str],
        incoming: list[str],
    ) -> list[str]:
        conflict_map = {
            "list-general.txt": "list-exclude.txt",
            "list-exclude.txt": "list-general.txt",
            "ipset-all.txt": "ipset-exclude.txt",
            "ipset-exclude.txt": "ipset-all.txt",
            "list-general-user.txt": "list-exclude-user.txt",
            "list-exclude-user.txt": "list-general-user.txt",
            "ipset-all-user.txt": "ipset-exclude-user.txt",
            "ipset-exclude-user.txt": "ipset-all-user.txt",
        }
        merged: list[str] = []
        seen: set[str] = set()
        for line in [*existing, *incoming]:
            if not line or line in seen:
                continue
            seen.add(line)
            merged.append(line)
        opposite = conflict_map.get(filename)
        if not opposite:
            return merged
        opposite_path = target_lists / opposite
        if not opposite_path.exists():
            return merged
        opposite_values = set(self._read_list_lines(opposite_path))
        return [line for line in merged if line not in opposite_values]

    def _apply_user_collection_overrides(self, lists_dir: Path) -> None:
        overrides_path = self.storage.paths.data_dir / "file_overrides.json"
        raw = self.storage.read_json(overrides_path, default={}) or {}
        mapping = {
            "domains": "list-general.txt",
            "exclude_domains": "list-exclude.txt",
            "all_ips": "ipset-all.txt",
            "ips": "ipset-exclude.txt",
        }
        for kind, filename in mapping.items():
            target = lists_dir / filename
            values = self._read_list_lines(target)
            override = raw.get(kind, {}) if isinstance(raw, dict) else {}
            removed = {str(item).strip() for item in list((override or {}).get("removed", []) or []) if str(item).strip()}
            added = [str(item).strip() for item in list((override or {}).get("added", []) or []) if str(item).strip()]
            result = [item for item in values if item not in removed]
            seen = set(result)
            for item in added:
                if item in seen:
                    continue
                seen.add(item)
                result.append(item)
            target.write_text("\n".join(result) + ("\n" if result else ""), encoding="utf-8")

    def _apply_selected_service_rules(self, active_root: Path) -> None:
        selected_ids = list(self.settings.get().selected_service_ids or [])
        selected_ids = list(dict.fromkeys([*ALWAYS_APPLY_SERVICE_IDS, *selected_ids]))
        lists_dir = active_root / "lists"
        lists_dir.mkdir(parents=True, exist_ok=True)
        mapping = {
            "list-general.txt": "list_general",
            "list-exclude.txt": "list_exclude",
            "list-google.txt": "list_google",
            "ipset-all.txt": "ipset_all",
            "ipset-exclude.txt": "ipset_exclude",
        }
        for filename, attr in mapping.items():
            incoming: list[str] = []
            for service_id in selected_ids:
                rule = SERVICE_RULES.get(str(service_id))
                if rule is None:
                    continue
                incoming.extend(getattr(rule, attr))
            if not incoming:
                continue
            target = lists_dir / filename
            existing = self._read_list_lines(target)
            merged = self._merge_with_conflict_resolution(lists_dir, filename, existing, incoming)
            target.write_text("\n".join(merged) + ("\n" if merged else ""), encoding="utf-8")
        for service_id in selected_ids:
            rule = SERVICE_RULES.get(str(service_id))
            if rule is None:
                continue
            for filename, lines in rule.extra_lists:
                safe_name = Path(filename).name
                if not safe_name.endswith(".txt"):
                    continue
                target = lists_dir / safe_name
                existing = self._read_list_lines(target)
                merged = self._merge_with_conflict_resolution(lists_dir, safe_name.lower(), existing, list(lines))
                target.write_text("\n".join(merged) + ("\n" if merged else ""), encoding="utf-8")
            for filename, relative_source in getattr(rule, "extra_list_files", ()):
                safe_name = Path(filename).name
                if not safe_name.endswith(".txt"):
                    continue
                source = (self.storage.paths.install_root / str(relative_source)).resolve()
                if not source.exists() or not source.is_file():
                    continue
                incoming = self._read_list_lines(source)
                if not incoming:
                    continue
                target = lists_dir / safe_name
                existing = self._read_list_lines(target)
                merged = self._merge_with_conflict_resolution(lists_dir, safe_name.lower(), existing, incoming)
                target.write_text("\n".join(merged) + ("\n" if merged else ""), encoding="utf-8")
        self._merge_selected_service_hosts(active_root)

    def _merge_selected_service_hosts(self, active_root: Path) -> None:
        selected_ids = list(self.settings.get().selected_service_ids or [])
        selected_ids = list(dict.fromkeys([*ALWAYS_APPLY_SERVICE_IDS, *selected_ids]))
        incoming: list[str] = []
        for service_id in selected_ids:
            rule = SERVICE_RULES.get(str(service_id))
            if rule is None:
                continue
            incoming.extend(rule.hosts)
        if not incoming:
            return
        service_dir = active_root / ".service"
        service_dir.mkdir(parents=True, exist_ok=True)
        target = service_dir / "hosts"
        existing = self._read_hosts_lines(target)
        merged: list[str] = []
        seen: set[str] = set()
        for line in [*existing, *incoming]:
            if not line.strip() or line.lstrip().startswith("#"):
                merged.append(line)
                continue
            key = " ".join(line.split()).lower()
            if key in seen:
                continue
            seen.add(key)
            merged.append(line)
        target.write_text("\n".join(merged) + ("\n" if merged else ""), encoding="utf-8")

    def _read_hosts_lines(self, path: Path) -> list[str]:
        if not path.exists():
            return []
        return [raw.rstrip() for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines()]

    def _apply_selected_service_command_extensions(self, command: list[str], *, lists_dir: Path) -> list[str]:
        if not command:
            return command
        options = {
            "base_command": list(command),
            "lists_dir": str(lists_dir),
            "include_service_extensions": True,
            "apply_vpn_priority": False,
        }
        if platform.IS_LINUX:
            qnum = self._allocate_linux_qnum()
            for arg in command:
                if arg.startswith("--qnum=") and arg.split("=", 1)[1].strip().isdigit():
                    qnum = int(arg.split("=", 1)[1])
                    break
            options.update({"nfqws2_path": command[0], "qnum": qnum})
        plan = self._rust_command_plan(
            script_name="general.bat",
            options=options,
        )
        runtime_root = lists_dir.parent
        runtime_bin = runtime_root / "bin"
        if plan is not None:
            executable = str(plan.get("executable") or command[0])
            extended = [executable, *[str(arg) for arg in plan.get("argv", [])]]
            return self._compact_windows_command_paths(
                extended, runtime_root=runtime_root, bin_dir=runtime_bin
            )
        selected_ids = list(self.settings.get().selected_service_ids or [])
        extra_args: list[str] = []
        seen_segments: set[tuple[str, ...]] = set()
        for service_id in selected_ids:
            rule = SERVICE_RULES.get(str(service_id))
            if rule is None or not rule.zapret2_args:
                continue
            segment = tuple(rule.zapret2_args)
            if segment in seen_segments:
                continue
            seen_segments.add(segment)
            for arg in segment:
                extra_args.append(str(arg).replace("{lists}", str(lists_dir)))
        extended = [*command, *extra_args] if extra_args else command
        return self._compact_windows_command_paths(
            extended, runtime_root=runtime_root, bin_dir=runtime_bin
        )

    def _read_list_lines(self, path: Path) -> list[str]:
        if not path.exists():
            return []
        lines: list[str] = []
        for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line:
                continue
            lines.append(line)
        return lines

    def _union_capture_ports(self, *values: object) -> str:
        result: list[str] = []
        seen: set[str] = set()
        for value in values:
            for token in str(value or "").split(","):
                token = token.strip()
                if token and token not in seen:
                    seen.add(token)
                    result.append(token)
        return ",".join(result)

    def _routing_strategies(
        self,
        rules: list,
        *,
        bin_dir: Path,
        lists_dir: Path,
    ) -> tuple[dict[str, list[str]], str, str]:
        """argv of every routed strategy plus its Linux capture ports.

        Parsing uses the active runtime binaries and lists, so the generated
        profiles point at the same files as the base strategy. The capture
        plan of each strategy is collected because on Linux it is not part of
        argv and the composer can only union ``--wf-*`` tokens.
        """
        options = {str(option["id"]): option for option in self.list_zapret_generals()}
        strategies: dict[str, list[str]] = {}
        capture_tcp: list[str] = []
        capture_udp: list[str] = []
        saved_tcp, saved_udp = self._linux_capture_tcp, self._linux_capture_udp
        try:
            for rule in rules:
                strategy_id = str(rule.strategy_id or "")
                if not strategy_id or strategy_id in strategies:
                    continue
                option = options.get(strategy_id)
                if option is None:
                    continue  # composer reports it as unknown-strategy
                script = Path(str(option.get("path", "")))
                if not script.exists():
                    continue
                self._linux_capture_tcp = ""
                self._linux_capture_udp = ""
                try:
                    command = self._extract_zapret2_command(
                        script, bin_dir=bin_dir, lists_dir=lists_dir
                    )
                except Exception as error:  # noqa: BLE001 - one bad rule must not break start
                    self.logging.log(
                        "warning",
                        "Routing strategy parse failed",
                        strategy=strategy_id,
                        error=str(error),
                    )
                    continue
                if len(command) < 2:
                    continue
                strategies[strategy_id] = command[1:]
                capture_tcp.extend(
                    token for token in str(self._linux_capture_tcp).split(",") if token
                )
                capture_udp.extend(
                    token for token in str(self._linux_capture_udp).split(",") if token
                )
        finally:
            self._linux_capture_tcp, self._linux_capture_udp = saved_tcp, saved_udp
        return strategies, ",".join(dict.fromkeys(capture_tcp)), ",".join(dict.fromkeys(capture_udp))

    def _apply_routing_rules(
        self,
        command: list[str],
        *,
        bin_dir: Path,
        lists_dir: Path,
    ) -> list[str]:
        """Insert domain routes before the base profiles.

        Without enabled rules the command is returned untouched. Diagnostics
        and autotune run with routing disabled on purpose: they compare bare
        strategies, and leftover routes would change the measured result.
        """
        if not command:
            return command
        rules = normalize_rules(getattr(self.settings.get(), "routing_rules", []))
        enabled = [rule for rule in rules if rule.enabled]
        if not enabled:
            return command
        if getattr(self, "_diagnostic_runtime_override", False):
            self.logging.log(
                "debug",
                "Routing rules skipped during diagnostics",
                rules=len(enabled),
            )
            return command
        try:
            strategies, capture_tcp, capture_udp = self._routing_strategies(
                enabled, bin_dir=bin_dir, lists_dir=lists_dir
            )
            result = compose_with_report(command[1:], rules, strategies)
        except Exception as error:  # noqa: BLE001 - routing must never block the engine
            self.logging.log("error", "Routing composition failed", error=str(error))
            return command
        for issue in result.skipped:
            self.logging.log(
                "warning",
                "Routing rule skipped",
                rule=issue.rule_id,
                code=issue.code,
                reason=issue.message,
            )
        for issue in result.warnings:
            self.logging.log(
                "warning",
                "Routing rule warning",
                rule=issue.rule_id,
                code=issue.code,
                reason=issue.message,
            )
        if not result.applied:
            if enabled:
                self.logging.log(
                    "warning",
                    "No routing rule could be applied",
                    rules=len(enabled),
                )
            return command
        if platform.IS_LINUX:
            self._linux_capture_tcp = self._union_capture_ports(
                self._linux_capture_tcp, capture_tcp
            )
            self._linux_capture_udp = self._union_capture_ports(
                self._linux_capture_udp, capture_udp
            )
        self.logging.log(
            "info",
            "Routing rules applied",
            rules=result.applied,
            argv=len(result.argv),
        )
        combined = [command[0], *result.argv]
        return self._compact_windows_command_paths(
            combined,
            runtime_root=bin_dir.parent,
            bin_dir=bin_dir,
        )

    def describe_routing_rules(self) -> dict[str, object]:
        """Rules and validation issues for diagnostics and the UI."""
        rules = normalize_rules(getattr(self.settings.get(), "routing_rules", []))
        enabled = [rule for rule in rules if rule.enabled]
        return {
            "rules": [rule.to_mapping() for rule in rules],
            "enabled": len(enabled),
            "strategies": len(
                {rule.strategy_id for rule in enabled if rule.strategy_id}
            ),
        }

    def auto_select_working_general(self) -> dict[str, object] | None:
        return self.diagnostics.auto_select_working_general()

    def _capture_diagnostic_settings(self) -> dict[str, object]:
        settings = self.settings.get()
        return {
            "selected_zapret_general": settings.selected_zapret_general,
            "zapret_ipset_mode": settings.zapret_ipset_mode,
            "zapret_game_filter_mode": settings.zapret_game_filter_mode,
            "zapret_udp_exclude_ports": settings.zapret_udp_exclude_ports,
        }

    def _restore_diagnostic_settings(self, snapshot: dict[str, object]) -> None:
        self.settings.update(
            selected_zapret_general=str(snapshot.get("selected_zapret_general", "") or ""),
            zapret_ipset_mode=str(snapshot.get("zapret_ipset_mode", "loaded") or "loaded"),
            zapret_game_filter_mode=str(snapshot.get("zapret_game_filter_mode", "disabled") or "disabled"),
            zapret_udp_exclude_ports=str(snapshot.get("zapret_udp_exclude_ports", "51820") or "51820"),
        )

    def _prepare_diagnostic_runtime(self, *, general_id: str, ipset_mode: str, game_mode: str) -> bool:
        original_running = self._zapret_process_running()
        if original_running:
            self.stop_component("zapret")
        self.settings.update(
            selected_zapret_general=general_id,
            zapret_ipset_mode=ipset_mode,
            zapret_game_filter_mode=game_mode,
        )
        return original_running

    def run_single_general_diagnostic(
        self,
        general_id: str,
        *,
        ipset_mode: str = "loaded",
        game_mode: str = "tcpudp",
        progress_callback: callable | None = None,
        stop_callback: callable | None = None,
    ) -> dict[str, object]:
        return self.diagnostics.run_single_general_diagnostic(
            general_id, ipset_mode=ipset_mode, game_mode=game_mode,
            progress_callback=progress_callback, stop_callback=stop_callback,
        )

    def run_general_diagnostics(
        self,
        progress_callback: callable | None = None,
        stop_callback: callable | None = None,
    ) -> list[dict[str, str]]:
        return self.diagnostics.run_general_diagnostics(progress_callback=progress_callback, stop_callback=stop_callback)

    def run_general_diagnostic_batch(
        self,
        batch: list[dict[str, str]],
        *,
        targets: list[dict[str, str]] | None = None,
        progress_callback: callable | None = None,
        result_callback: callable | None = None,
        stop_callback: callable | None = None,
    ) -> list[dict[str, object]]:
        return self.diagnostics.run_general_diagnostic_batch(
            batch, targets=targets, progress_callback=progress_callback,
            result_callback=result_callback, stop_callback=stop_callback,
        )

    def run_settings_diagnostics(
        self,
        progress_callback: callable | None = None,
        stop_callback: callable | None = None,
    ) -> dict[str, object]:
        return self.diagnostics.run_settings_diagnostics(progress_callback=progress_callback, stop_callback=stop_callback)

    def run_smart_autoselect(
        self,
        *,
        ipset_mode: str | None = None,
        game_mode: str | None = None,
        progress_callback: callable | None = None,
        result_callback: callable | None = None,
        stop_callback: callable | None = None,
    ) -> dict[str, object]:
        return self.diagnostics.run_smart_autoselect(
            ipset_mode=ipset_mode,
            game_mode=game_mode,
            progress_callback=progress_callback,
            result_callback=result_callback,
            stop_callback=stop_callback,
        )

    def _evaluate_connectivity_targets(
        self,
        targets: list[dict[str, str]],
        *,
        stop_callback: Callable | None = None,
        progress_callback: Callable | None = None,
        measure: bool = False,
    ) -> dict[str, object] | None:
        """Прогнать все таргеты параллельно и свести результат.

        WS-режим определяет состав значимых таргетов ДО прогона, поэтому
        сравнение стратегий всегда идёт на одном и том же наборе. Возвращает
        None при отмене.
        """
        ws_mode = self.youtube_ws_mode()
        ws_active = youtube_ws_effective(ws_mode, posix=platform.IS_POSIX)
        prepared = apply_youtube_ws_signal(
            targets, ws_mode=ws_mode, posix=platform.IS_POSIX
        )
        ws_probe = lambda: youtube_ws_probe_status(run_quiet=self._run_quiet)  # noqa: E731
        total = len(prepared)
        results: dict[int, tuple[str, float | None]] = {}
        completed = 0
        with ThreadPoolExecutor(max_workers=min(8, max(1, total))) as executor:
            future_map: dict[Any, tuple[int, dict[str, str]]] = {}
            for index, target in enumerate(prepared):
                future = executor.submit(
                    self._probe_target_entry,
                    target,
                    ws_probe=ws_probe,
                    measure=measure,
                )
                future_map[future] = (index, target)
            for future in as_completed(future_map):
                if stop_callback is not None and stop_callback():
                    executor.shutdown(wait=False, cancel_futures=True)
                    return None
                index, target = future_map[future]
                try:
                    raw_status, latency = future.result()
                except Exception:
                    raw_status, latency = "failed", None
                results[index] = (raw_status, latency)
                completed += 1
                if progress_callback is not None:
                    progress_callback(completed, total, _target_label(target))
        entries = [
            (prepared[index], *results.get(index, ("failed", None)))
            for index in range(len(prepared))
        ]
        aggregated = evaluate_target_results(entries)
        return build_result(
            aggregated,
            all_targets=prepared,
            ws_mode=ws_mode,
            posix=platform.IS_POSIX,
        )

    def _run_general_connectivity_check(
        self,
        general_id: str,
        stop_callback: Callable | None = None,
        targets: list[dict[str, str]] | None = None,
        progress_callback: Callable | None = None,
    ) -> dict[str, object]:
        self.settings.update(selected_zapret_general=general_id)
        state = self._start_zapret("zapret")
        engine_warnings = list(self._last_start_warnings)
        if state.status != "running":
            return {
                "status": "error",
                "error": state.last_error or "failed to start",
                "passed_targets": 0,
                "total_targets": 0,
                "failed_targets": [],
                "blocked_targets": [],
                "skipped_targets": [],
                "informational_targets": [],
                "youtube_ws_mode": self.youtube_ws_mode(),
                "youtube_ws_active": self.youtube_ws_effective_active(),
                "engine_warnings": engine_warnings,
            }

        targets = list(targets or self._load_standard_test_targets())
        if not targets:
            return {
                "status": "ok",
                "error": "",
                "passed_targets": 0,
                "total_targets": 0,
                "failed_targets": [],
                "blocked_targets": [],
                "informational_targets": [],
                "youtube_ws_mode": self.youtube_ws_mode(),
                "youtube_ws_active": self.youtube_ws_effective_active(),
                "engine_warnings": engine_warnings,
            }
        if stop_callback is not None and stop_callback():
            return {
                "status": "cancelled",
                "error": "cancelled",
                "passed_targets": 0,
                "total_targets": len(targets),
                "failed_targets": [str(target.get("name", "")) for target in targets],
                "blocked_targets": [],
                "engine_warnings": engine_warnings,
            }
        outcome = self._evaluate_connectivity_targets(
            targets,
            stop_callback=stop_callback,
            progress_callback=progress_callback,
        )
        if outcome is None:
            return {
                "status": "cancelled",
                "error": "cancelled",
                "passed_targets": 0,
                "total_targets": len(targets),
                "failed_targets": [str(target.get("name", "")) for target in targets],
                "blocked_targets": [],
                "engine_warnings": engine_warnings,
            }
        outcome["engine_warnings"] = engine_warnings
        return outcome

    def _run_batch_connectivity_check(
        self,
        general_id: str,
        *,
        ipset_mode: str = "loaded",
        game_mode: str = "tcpudp",
        stop_callback: Callable | None = None,
        targets: list[dict[str, str]] | None = None,
        measure: bool = False,
    ) -> dict[str, object]:
        self.settings.update(
            selected_zapret_general=general_id,
            zapret_ipset_mode=ipset_mode,
            zapret_game_filter_mode=game_mode,
        )
        state = self._start_zapret_for_batch(
            "zapret",
            general_id=general_id,
            ipset_mode=ipset_mode,
            game_mode=game_mode,
        )
        engine_warnings = list(self._last_start_warnings)
        if state.status != "running":
            return {
                "status": "error",
                "error": state.last_error or "failed to start",
                "passed_targets": 0,
                "total_targets": 0,
                "failed_targets": [],
                "blocked_targets": [],
                "skipped_targets": [],
                "informational_targets": [],
                "youtube_ws_mode": self.youtube_ws_mode(),
                "youtube_ws_active": self.youtube_ws_effective_active(),
                "engine_warnings": engine_warnings,
            }
        targets = list(targets or self._load_standard_test_targets())
        if not targets:
            return {
                "status": "ok",
                "error": "",
                "passed_targets": 0,
                "total_targets": 0,
                "failed_targets": [],
                "blocked_targets": [],
                "informational_targets": [],
                "youtube_ws_mode": self.youtube_ws_mode(),
                "youtube_ws_active": self.youtube_ws_effective_active(),
                "engine_warnings": engine_warnings,
            }
        if stop_callback is not None and stop_callback():
            return {
                "status": "cancelled",
                "error": "cancelled",
                "passed_targets": 0,
                "total_targets": len(targets),
                "failed_targets": [str(t.get("name", "")) for t in targets],
                "engine_warnings": engine_warnings,
            }
        outcome = self._evaluate_connectivity_targets(
            targets, stop_callback=stop_callback, measure=measure
        )
        if outcome is None:
            return {
                "status": "cancelled",
                "error": "cancelled",
                "passed_targets": 0,
                "total_targets": len(targets),
                "failed_targets": [str(t.get("name", "")) for t in targets],
                "engine_warnings": engine_warnings,
            }
        outcome["engine_warnings"] = engine_warnings
        return outcome

    def _reset_batch_state(self) -> None:
        self._batch_current_bundle_id = None
        self.stop_component("zapret")
        self._force_stop_zapret_runtime()
        self._current_zapret_runtime = None

    def with_github_connectivity_recovery(self, operation: Callable[[], Any], purpose: str) -> Any:
        snapshot = self._capture_github_recovery_snapshot()
        errors: list[str] = []
        try:
            result = self._try_github_operation(operation, errors, f"{purpose}: current")
            if result[0]:
                return result[1]

            if bool(snapshot["was_running"]):
                self.stop_component("zapret")
                time.sleep(0.8)
                result = self._try_github_operation(operation, errors, f"{purpose}: stopped")
                if result[0]:
                    return result[1]

                self._restore_github_recovery_snapshot(snapshot, restart=True)
                time.sleep(1.2)
                result = self._try_github_operation(operation, errors, f"{purpose}: original-restarted")
                if result[0]:
                    return result[1]

            for candidate in self._github_recovery_candidates(snapshot):
                self.stop_component("zapret")
                self._apply_github_recovery_settings(
                    selected_zapret_general=str(candidate["general_id"]),
                    zapret_ipset_mode=str(candidate["ipset_mode"]),
                    zapret_game_filter_mode=str(candidate["game_mode"]),
                    zapret_udp_exclude_ports=str(snapshot["zapret_udp_exclude_ports"]),
                )
                state = self.start_component("zapret")
                if state.status != "running":
                    errors.append(f"{purpose}: failed to start temporary Zapret profile {candidate}")
                    continue
                time.sleep(1.0)
                result = self._try_github_operation(operation, errors, f"{purpose}: {candidate['label']}")
                if result[0]:
                    return result[1]
        finally:
            self._restore_github_recovery_snapshot(snapshot, restart=bool(snapshot["was_running"]))
        raise RuntimeError("; ".join(errors) or "GitHub request failed after Zapret recovery")

    def with_domain_connectivity_recovery(
        self,
        domains: list[str] | tuple[str, ...] | str,
        operation: Callable[[], Any],
        purpose: str,
    ) -> Any:
        raw_domains: list[str]
        if isinstance(domains, str):
            raw_domains = [domains]
        else:
            raw_domains = list(domains)
        domain_list: list[str] = []
        for item in raw_domains:
            value = str(item or "").strip().lower()
            if value and value not in domain_list:
                domain_list.append(value)
        if not domain_list:
            return self.with_github_connectivity_recovery(operation, purpose)
        snapshot = self._capture_github_recovery_snapshot()
        errors: list[str] = []
        try:
            result = self._try_github_operation(operation, errors, f"{purpose}: direct")
            if result[0]:
                return result[1]
            state = self.start_component("zapret")
            if getattr(state, "status", None) != "running":
                raise RuntimeError(f"{purpose}: Zapret could not be enabled for domain bypass")
            time.sleep(1.0)
            self._inject_runtime_domains(domain_list)
            try:
                self.stop_component("zapret")
                state = self.start_component("zapret")
                if getattr(state, "status", None) != "running":
                    raise RuntimeError(f"{purpose}: Zapret restart with domains failed")
                time.sleep(1.0)
                result = self._try_github_operation(operation, errors, f"{purpose}: zapret+{','.join(domain_list)}")
                if result[0]:
                    return result[1]
            finally:
                self._remove_runtime_domains(domain_list)
        finally:
            self._restore_github_recovery_snapshot(snapshot, restart=bool(snapshot["was_running"]))
        raise RuntimeError("; ".join(errors) or "Download failed after domain bypass")

    def _inject_runtime_domains(self, domains: list[str]) -> None:
        overrides_path = self.storage.paths.data_dir / "file_overrides.json"
        raw = self.storage.read_json(overrides_path, default={}) or {}
        entry = raw.get("domains")
        entry = entry if isinstance(entry, dict) else {}
        added = {str(item).strip() for item in list(entry.get("added", []) or []) if str(item).strip()}
        for domain in domains:
            added.add(domain)
        entry["added"] = sorted(added)
        raw["domains"] = entry
        self.storage.write_json(overrides_path, raw)
        self.logging.log("info", "Temporary domains injected for download bypass", domains=list(domains))

    def _remove_runtime_domains(self, domains: list[str]) -> None:
        try:
            overrides_path = self.storage.paths.data_dir / "file_overrides.json"
            raw = self.storage.read_json(overrides_path, default={}) or {}
            entry = raw.get("domains")
            entry = entry if isinstance(entry, dict) else {}
            added = [str(item).strip() for item in list(entry.get("added", []) or []) if str(item).strip()]
            keep = [item for item in added if item not in set(domains)]
            entry["added"] = keep
            raw["domains"] = entry
            self.storage.write_json(overrides_path, raw)
        except Exception as error:
            self.logging.log("warning", "Failed to roll back temporary bypass domains", error=str(error))

    def _try_github_operation(self, operation: Callable[[], Any], errors: list[str], label: str) -> tuple[bool, Any]:
        try:
            return True, operation()
        except Exception as error:
            errors.append(f"{label}: {error}")
            self.logging.log("warning", "GitHub recovery attempt failed", attempt=label, error=str(error))
            if not is_recoverable_github_error(error):
                raise
            time.sleep(0.8)
            return False, None

    def _capture_github_recovery_snapshot(self) -> dict[str, object]:
        settings = self.settings.get()
        return {
            "selected_zapret_general": settings.selected_zapret_general,
            "zapret_ipset_mode": settings.zapret_ipset_mode,
            "zapret_game_filter_mode": settings.zapret_game_filter_mode,
            "zapret_udp_exclude_ports": settings.zapret_udp_exclude_ports,
            "was_running": self._zapret_process_running(),
        }

    def _restore_github_recovery_snapshot(self, snapshot: dict[str, object], *, restart: bool) -> None:
        self.settings.update(
            selected_zapret_general=str(snapshot.get("selected_zapret_general", "") or ""),
            zapret_ipset_mode=str(snapshot.get("zapret_ipset_mode", "loaded") or "loaded"),
            zapret_game_filter_mode=str(snapshot.get("zapret_game_filter_mode", "disabled") or "disabled"),
            zapret_udp_exclude_ports=str(snapshot.get("zapret_udp_exclude_ports", "51820") or "51820"),
        )
        if restart:
            try:
                self.stop_component("zapret")
                self.start_component("zapret")
            except Exception as error:
                self.logging.log("warning", "Failed to restore Zapret after GitHub recovery", error=str(error))
        else:
            try:
                self.stop_component("zapret")
            except Exception:
                pass

    def _apply_github_recovery_settings(self, **changes: str) -> None:
        current = self.settings.get()
        for key, value in changes.items():
            setattr(current, key, value)

    def _github_recovery_candidates(self, snapshot: dict[str, object]) -> list[dict[str, str]]:
        current_general = str(snapshot.get("selected_zapret_general", "") or "").strip()
        base_general = ""
        for option in self.list_zapret_generals():
            if str(option.get("name", "")).lower() == "general.bat" and str(option.get("bundle_id", "")) == "base":
                base_general = str(option.get("id", "") or "")
                break
        favorite_general = next((item for item in self.settings.get().favorite_zapret_generals if str(item).strip()), "")
        general_fallback = favorite_general or base_general
        raw: list[tuple[str, str, str, str]] = [
            ("current loaded/disabled", current_general, "loaded", "disabled"),
            ("current any/disabled", current_general, "any", "disabled"),
            ("current loaded/tcp+udp", current_general, "loaded", "tcpudp"),
        ]
        if general_fallback and general_fallback != current_general:
            raw.append(("fallback loaded/disabled", general_fallback, "loaded", "disabled"))
        candidates: list[dict[str, str]] = []
        seen: set[tuple[str, str, str]] = set()
        for label, general_id, ipset_mode, game_mode in raw:
            if not general_id:
                continue
            key = (general_id, ipset_mode, game_mode)
            if key in seen:
                continue
            seen.add(key)
            candidates.append(
                {
                    "label": label,
                    "general_id": general_id,
                    "ipset_mode": ipset_mode,
                    "game_mode": game_mode,
                }
            )
        return candidates

    def _load_standard_test_targets(self) -> list[dict[str, str]]:
        targets_file = self._resolve_test_targets_file()
        text = None
        if targets_file is not None and targets_file.exists():
            text = targets_file.read_text(encoding="utf-8", errors="ignore")
        selected = list(self.settings.get().selected_service_ids or [])
        native = core_bridge.diagnostics_standard_targets_json(
            text,
            json.dumps(selected),
        )
        if native is None:
            raise RuntimeError("Rust core does not provide diagnostic targets")
        value = json.loads(native)
        return [dict(item) for item in value if isinstance(item, dict)]

    def _resolve_test_targets_file(self) -> Path | None:
        """utils/targets.txt актуального runtime (v2), затем база, затем merged.

        Список таргетов меняется между версиями zapret-discord-youtube, поэтому
        выдумывать адреса нельзя: если файла нет — диагностика уходит на
        встроенный минимум (google.com + пинг), а не на адреса v1.
        """
        candidates = [
            (self._current_zapret_runtime / "utils" / "targets.txt") if self._current_zapret_runtime else None,
            self.storage.paths.runtime_dir / platform.RUNTIME_PACK / "utils" / "targets.txt",
            self.storage.paths.merged_runtime_dir / "zapret" / "utils" / "targets.txt",
        ]
        for candidate in candidates:
            if candidate is not None and candidate.exists():
                return candidate
        return None

    def _convert_test_target(self, name: str, value: str) -> dict[str, str]:
        native = core_bridge.diagnostics_convert_target_json(name, value)
        if native is None:
            raise RuntimeError("Rust core does not provide diagnostic target conversion")
        return dict(json.loads(native))

    def _probe_target_entry(
        self,
        target: dict[str, str],
        *,
        ws_probe: Callable[[], str],
        measure: bool,
    ) -> tuple[str, float | None]:
        """Raw status + latency for one target (None latency when not measured)."""
        if not measure:
            return probe_target(target, check_target=self._check_target, ws_probe=ws_probe), None
        if str(target.get("type", "")) == "ws-probe":
            return ws_probe(), None
        return self._check_target_measured(target)

    def _target_is_reachable(self, target: dict[str, str]) -> bool:
        return self._check_target(target) == "ok"

    def _check_target(self, target: dict[str, str]) -> str:
        return self._check_target_measured(target)[0]

    def _check_target_measured(self, target: dict[str, str]) -> tuple[str, float | None]:
        """Same verdict as ``_check_target`` plus the fastest successful latency."""
        if core_bridge.enabled():
            native = core_bridge.probe_target(target, fallback=lambda: _RUST_UNSET)
            if native is not _RUST_UNSET and isinstance(native, dict):
                status = str(native.get("status", "failed"))
                latency = native.get("latency_ms")
                if isinstance(latency, bool) or not isinstance(latency, (int, float)):
                    latency = None
                else:
                    latency = float(latency)
                return status, latency
        target_type = target.get("type", "url")
        if target_type == "ping":
            ok, latency = self._ping_target_measured(target.get("host", ""))
            return ("ok" if ok else "failed"), latency
        url = target.get("url", "").strip()
        if not url:
            return "failed", None
        tests = [
            ["--http1.1"],
            ["--tlsv1.2", "--tls-max", "1.2"],
            ["--tlsv1.3", "--tls-max", "1.3"],
        ]
        saw_451 = False
        for extra in tests:
            status, latency = self._curl_probe(url, extra)
            if status == 451:
                saw_451 = True
            elif status > 0:
                return "ok", latency
        return ("blocked" if saw_451 else "failed"), None

    def _target_explicitly_blocked(self, target: dict[str, str]) -> bool:
        return self._check_target(target) == "blocked"

    def _curl_status(self, url: str, extra_args: list[str]) -> int:
        return self._curl_probe(url, extra_args)[0]

    def _curl_probe(self, url: str, extra_args: list[str]) -> tuple[int, float | None]:
        """HTTP status code and total request time in milliseconds."""
        curl_path = (shutil.which("curl.exe") or shutil.which("curl")) if platform.IS_WINDOWS else shutil.which("curl")
        if not curl_path:
            return 0, None
        proc = self._run_quiet(
            [
                curl_path,
                "-I",
                "-s",
                "--connect-timeout",
                "2",
                "-m",
                "3",
                "-o",
                "NUL" if platform.IS_WINDOWS else "/dev/null",
                "-w",
                "%{http_code} %{time_total}",
                "--show-error",
                *extra_args,
                url,
            ]
        )
        parts = (proc.stdout or "").strip().split()
        if not parts or not parts[0].isdigit():
            return 0, None
        code = int(parts[0])
        latency: float | None = None
        if len(parts) > 1:
            try:
                seconds = float(parts[1].replace(",", "."))
            except ValueError:
                seconds = -1.0
            if seconds >= 0:
                latency = round(seconds * 1000.0, 1)
        return code, latency

    def _curl_target(self, url: str, extra_args: list[str]) -> bool:
        return self._curl_status(url, extra_args) > 0

    def _ping_target(self, host: str) -> bool:
        return self._ping_target_measured(host)[0]

    def _ping_target_measured(self, host: str) -> tuple[bool, float | None]:
        if not host:
            return False, None
        if platform.IS_WINDOWS:
            command = ["ping", "-n", "1", "-w", "1200", host]
        elif platform.IS_MACOS:
            # BSD/macOS ping -W takes milliseconds, not seconds.
            command = ["ping", "-c", "1", "-W", "2000", host]
        else:
            command = ["ping", "-c", "1", "-W", "2", host]
        proc = self._run_quiet(command)
        if proc.returncode != 0:
            return False, None
        return True, _parse_ping_latency(proc.stdout or "")

    def fetch_latest_zapret_release(self) -> dict[str, str]:
        return self.updates.fetch_latest_zapret_release()

    def fetch_latest_tg_ws_proxy_release(self) -> dict[str, str]:
        return self.updates.fetch_latest_tg_ws_proxy_release()

    def update_zapret_runtime(self) -> dict[str, str]:
        return self.updates.update_zapret_runtime()

    def update_tg_ws_proxy_runtime(self) -> dict[str, str]:
        return self.updates.update_tg_ws_proxy_runtime()

    def check_component_updates(self) -> dict[str, dict[str, str]]:
        result: dict[str, dict[str, str]] = {}
        for component_id, fetch_fn, detect_fn in [
            ("zapret", self.updates.fetch_latest_zapret_release, self.storage._detect_zapret_version),
            ("tg_ws_proxy", self.updates.fetch_latest_tg_ws_proxy_release, self.storage._detect_tgws_version),
        ]:
            if component_id == "zapret" and platform.IS_LINUX:
                # На Linux nfqws2 обновляется вместе с пакетом zapret-zen.
                continue
            try:
                release = fetch_fn()
                latest = str(release.get("latest_version", "")).strip()
                current = detect_fn()
                if latest and current not in ("", "unknown") and latest != current:
                    result[component_id] = {
                        "latest_version": latest,
                        "current_version": current,
                        "component_name": "Zapret" if component_id == "zapret" else "TG WS Proxy",
                    }
            except Exception:
                continue
        return result

    def _rebuild_visible_zapret_runtime_snapshot(self) -> None:
        selected = self._resolve_selected_general_option()
        if selected is not None:
            active_root = self._prepare_active_zapret_runtime(
                selected_bundle_root=Path(selected["path"]).parent,
                selected_bundle_id=str(selected.get("bundle_id", "")),
                selected_script_name=Path(selected["path"]).name,
            )
            self._apply_zapret_runtime_switches(active_root)
            self._ensure_zapret_user_lists(active_root / "lists")
            self._materialize_visible_merged_runtime(active_root)
            self._reset_active_runtime_dir(active_root)
            return
        base_root = self.storage.paths.runtime_dir / BASE_RUNTIME_DIRNAME
        if base_root.exists():
            target_root = self.storage.paths.merged_runtime_dir / "zapret"
            if target_root.exists():
                shutil.rmtree(target_root, ignore_errors=True)
            shutil.copytree(base_root, target_root, dirs_exist_ok=True, ignore=self._runtime_copy_ignore)

    def rebuild_zapret_runtime_snapshot(self) -> None:
        self._rebuild_visible_zapret_runtime_snapshot()

    def _cleanup_merged_runtime(self) -> None:
        merged_root = self.storage.paths.merged_runtime_dir
        if not merged_root.exists():
            return
        for entry in merged_root.iterdir():
            if entry.is_dir():
                try:
                    shutil.rmtree(entry, ignore_errors=True)
                except Exception:
                    pass

    def _ensure_zapret_user_lists(self, lists_dir: Path) -> None:
        defaults = {
            "ipset-all-user.txt": "",
            "ipset-exclude-user.txt": "",
            "list-general-user.txt": "",
            "list-exclude-user.txt": "",
        }
        for filename, content in defaults.items():
            source = self.storage.paths.configs_dir / filename
            target = lists_dir / filename
            if source.exists():
                try:
                    target.write_text(source.read_text(encoding="utf-8", errors="ignore"), encoding="utf-8")
                    continue
                except Exception:
                    pass
            if not target.exists():
                target.write_text(content, encoding="utf-8")

    def _is_image_running(self, image_name: str) -> bool:
        if not platform.IS_WINDOWS:
            return platform.is_image_running(image_name)
        proc = self._run_quiet(["tasklist", "/FI", f"IMAGENAME eq {image_name}"])
        output = (proc.stdout or "").lower()
        # tasklist без подходящего процесса печатает «INFO: No tasks are running…»,
        # поэтому одного поиска имени в выводе мало: фильтр по IMAGENAME eq вернёт
        # строки только с нужным образом, но имя должно стоять отдельным полем.
        return re.search(rf"\b{re.escape(image_name.lower())}\s+\d+\b", output) is not None

    def _await_engine_ready(self, process, attempts: int, delay: float) -> bool:
        """Дождаться реальной привязки движка к NFQUEUE на Linux."""
        for index in range(attempts):
            if platform.IS_LINUX:
                status = privileged_daemon.engine_status() if index % 4 == 0 else None
                if status is not None:
                    if not status.get("running"):
                        return False
                    if status.get("queue_bound"):
                        return True
            elif self._zapret_process_running():
                return True
            if process is not None and process.poll() is not None:
                return False
            time.sleep(delay)
        return False

    def _zapret_process_running(self) -> bool:
        return self._is_image_running(WINWS2_EXE)

    def _kill_image(self, image_name: str) -> None:
        if not platform.IS_WINDOWS:
            platform.kill_image(image_name)
            return
        self._run_quiet(["taskkill", "/IM", image_name, "/F", "/T"])

    def _stop_linux_capture(self) -> None:
        """Снять nftables/iptables-правила через воркер или helper."""
        if platform.IS_WINDOWS:
            return
        if privileged_daemon.stop_engine():
            return
        # Без воркера правила снимает только уже привилегированный процесс;
        # иначе не плодим новый запрос пароля — watchdog воркера сделал это сам.
        if platform.is_privileged():
            helper = platform.find_privileged_helper()
            if helper is not None:
                subprocess.run([str(helper), "stop"], capture_output=True, check=False)

    def _force_stop_zapret_runtime(self) -> None:
        process = self._processes.get("zapret")
        if platform.IS_LINUX and privileged_daemon.stop_engine():
            process = None
        if process and process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=3)
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass
        if process and process.pid and platform.IS_WINDOWS:
            self._run_quiet(["taskkill", "/PID", str(process.pid), "/F", "/T"])
        if not platform.IS_WINDOWS:
            self._stop_linux_capture()
        self._cleanup_zapret_driver_services(self._current_zapret_runtime)
        for _ in range(8):
            self._kill_image(WINWS2_EXE)
            # Очистка остатков v1: winws.exe больше не запускается и не лежит в
            # runtime, но процесс мог остаться от старой версии приложения.
            # Убиваем его здесь же, чтобы «стоп» гарантированно освобождал WinDivert.
            self._kill_image(LEGACY_V1_EXE)
            if not self._zapret_process_running():
                break
            time.sleep(0.35)
        self._processes.pop("zapret", None)
        self._current_zapret_runtime = None
        self._linux_capture_tcp = ""
        self._linux_capture_udp = ""

    def _reset_active_runtime_dir(self, active_root: Path) -> None:
        driver_marker = active_root / ".driver_path_in_use"
        if driver_marker.exists() and (active_root / "bin" / "WinDivert64.sys").exists():
            self._cleanup_zapret_driver_services(active_root)
            if self._driver_service_references_runtime(active_root):
                self.logging.log(
                    "info",
                    "Keeping Zapret active runtime path because a driver service still references it",
                    path=str(active_root),
                )
                return
        for _ in range(6):
            try:
                shutil.rmtree(active_root, ignore_errors=False)
                return
            except PermissionError:
                self._force_stop_zapret_runtime()
                self._cleanup_zapret_driver_services(active_root)
                time.sleep(0.35)
            except Exception:
                shutil.rmtree(active_root, ignore_errors=True)
                if not active_root.exists():
                    return
        quarantine_root = Path(tempfile.gettempdir()) / "zapret_zen_runtime_cleanup"
        quarantine_root.mkdir(parents=True, exist_ok=True)
        quarantine_target = quarantine_root / f"active_zapret_{int(time.time() * 1000)}"
        try:
            shutil.move(str(active_root), str(quarantine_target))
            shutil.rmtree(quarantine_target, ignore_errors=True)
        except Exception:
            shutil.rmtree(active_root, ignore_errors=True)

    def _next_active_runtime_dir(self) -> Path:
        self.storage.paths.merged_runtime_dir.mkdir(parents=True, exist_ok=True)
        return self.storage.paths.merged_runtime_dir / f"active_zapret_{int(time.time() * 1000)}"

    def _cleanup_inactive_zapret_runtimes(self) -> None:
        merged_root = self.storage.paths.merged_runtime_dir
        if not merged_root.exists():
            return
        current_root = self._current_zapret_runtime.resolve() if self._current_zapret_runtime and self._current_zapret_runtime.exists() else None
        for candidate in merged_root.glob("active_zapret*"):
            try:
                if current_root and candidate.resolve() == current_root:
                    continue
            except Exception:
                pass
            self._reset_active_runtime_dir(candidate)

    def _zapret_service_exists(self) -> bool:
        proc = self._run_quiet(["sc", "query", "zapret"])
        return proc.returncode == 0

    def _track_active_driver_services(self) -> None:
        if not platform.IS_WINDOWS:
            return
        for service_name in _ZAPRET_DRIVER_SERVICE_NAMES:
            if self._service_exists(service_name):
                self._app_started_services.add(service_name)

    def _cleanup_zapret_driver_services(self, runtime_root: Path | None = None) -> None:
        if not platform.IS_WINDOWS:
            self._stop_linux_capture()
            return
        for service_name in _ZAPRET_DRIVER_SERVICE_NAMES:
            if not self._service_exists(service_name):
                self._app_started_services.discard(service_name)
                continue
            if service_name.lower() != "zapret":
                image_path = self._service_image_path(service_name)
                if not image_path:
                    continue
                if image_path and runtime_root is not None and not self._path_mentions_runtime(image_path, runtime_root):
                    continue
                if image_path and runtime_root is None and not self._path_mentions_runtime(
                    image_path,
                    self.storage.paths.install_root,
                ):
                    continue
            owner = "app" if service_name in self._app_started_services else "external/unknown"
            self.logging.log("info", "Stopping driver service", service_name=service_name, owner=owner)
            stop_result = self._run_quiet(["sc", "stop", service_name])
            if stop_result.returncode != 0:
                self.logging.log(
                    "warning",
                    "sc stop failed for driver service",
                    service_name=service_name,
                    error=(stop_result.stderr or "").strip(),
                )
            for _ in range(10):
                state = self._service_state(service_name)
                if state in ("", "STOPPED"):
                    break
                time.sleep(0.5)
            else:
                final_state = self._service_state(service_name)
                self.logging.log(
                    "warning",
                    "Driver service did not reach STOPPED in time",
                    service_name=service_name,
                    final_state=final_state,
                )
            del_result = self._run_quiet(["sc", "delete", service_name])
            if del_result.returncode != 0:
                self.logging.log(
                    "warning",
                    "sc delete failed for driver service",
                    service_name=service_name,
                    error=(del_result.stderr or "").strip(),
                    hint="A program may still be using WinDivert. Close other DPI bypass tools, then restart the app.",
                )
            self._app_started_services.discard(service_name)

    def _driver_service_references_runtime(self, runtime_root: Path) -> bool:
        for service_name in _ZAPRET_DRIVER_SERVICE_NAMES:
            if not self._service_exists(service_name):
                continue
            image_path = self._service_image_path(service_name)
            if image_path and self._path_mentions_runtime(image_path, runtime_root):
                return True
        return False

    def _service_exists(self, service_name: str) -> bool:
        proc = self._run_quiet(["sc", "query", service_name])
        return proc.returncode == 0

    def _service_state(self, service_name: str) -> str:
        proc = self._run_quiet(["sc", "query", service_name])
        if proc.returncode != 0:
            return ""
        for line in (proc.stdout or "").splitlines():
            if "STATE" in line:
                parts = line.split()
                if len(parts) >= 4:
                    return parts[3]
        return ""

    def _service_image_path(self, service_name: str) -> str:
        proc = self._run_quiet(["sc", "qc", service_name])
        if proc.returncode != 0:
            return ""
        for line in (proc.stdout or "").splitlines():
            if "BINARY_PATH_NAME" not in line:
                continue
            return line.split(":", 1)[-1].strip().strip('"')
        return ""

    def _path_mentions_runtime(self, image_path: str, runtime_root: Path) -> bool:
        raw = image_path.strip().strip('"').lower()
        if not raw:
            return False
        try:
            runtime_text = str(runtime_root.resolve()).lower()
        except Exception:
            runtime_text = str(runtime_root).lower()
        return runtime_text in raw

    def _run_quiet(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        # NB: no text=True — Windows tools print the OEM codepage, while
        # Python 3.14+ would decode it as UTF-8 and crash the reader
        # thread (stdout becomes None). Decode manually instead.
        proc = subprocess.run(
            command,
            capture_output=True,
            check=False,
            **self._popen_kwargs,
        )
        return subprocess.CompletedProcess(
            command,
            proc.returncode,
            stdout=decode_process_output(proc.stdout),
            stderr=decode_process_output(proc.stderr),
        )

    def _is_port_listening(self, host: str, port: int) -> bool:
        try:
            with socket.create_connection((host, port), timeout=0.8):
                return True
        except OSError:
            return False

    def _find_free_local_port(self) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe_socket:
            probe_socket.bind(("127.0.0.1", 0))
            return int(probe_socket.getsockname()[1])

    def probe_tg_ws_proxy_worker(self, runtime_root: Path) -> tuple[bool, str]:
        """Проверить обновлённый runtime, запустив tg-ws-proxy-rs на временном порту.

        Source-раскладка может не содержать бинарник: тогда проверять нечего и
        активный бинарник резолвится через ``_resolve_tg_proxy_rs_binary``.
        """
        binary: Path | None = None
        for name in ("tg-ws-proxy-rs.exe", "tg-ws-proxy-rs"):
            candidate = runtime_root / name
            if candidate.is_file():
                binary = candidate
                break
        if binary is None:
            return True, ""
        try:
            port = self._find_free_local_port()
        except OSError as error:
            return False, f"Could not reserve a local port for the probe: {error}"
        command = [
            str(binary),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--secret",
            secrets.token_hex(16),
        ]
        try:
            process = subprocess.Popen(
                command,
                cwd=str(self.storage.paths.install_root),
                **self._popen_kwargs,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as error:
            return False, f"tg-ws-proxy-rs probe did not launch: {error}"
        try:
            for _ in range(24):
                if process.poll() is not None:
                    return False, f"tg-ws-proxy-rs probe exited with code {process.returncode}."
                if self._is_port_listening("127.0.0.1", port):
                    return True, ""
                time.sleep(0.25)
            return False, f"tg-ws-proxy-rs probe did not open port {port}."
        finally:
            if process.poll() is None:
                try:
                    process.kill()
                except Exception:
                    pass
                try:
                    process.wait(timeout=3)
                except Exception:
                    pass

    def _open_source_log_stream(self, source: str):
        self._close_source_log_stream(source)
        path = Path(self.logging.source_log_path(source))
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a", encoding="utf-8", errors="ignore")
        handle.write(f"\n[{datetime.utcnow().isoformat()}] session-start\n")
        handle.flush()
        self._log_streams[source] = handle
        return handle

    def _recent_source_log_error(self, source: str) -> str:
        path = Path(self.logging.source_log_path(source))
        if not path.exists():
            return ""
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:
            return ""
        for line in reversed(lines[-80:]):
            text = line.strip()
            if not text or text.startswith("["):
                continue
            lowered = text.lower()
            if "windivert initialized" in lowered or "capture is started" in lowered:
                continue
            if "error" in lowered or "failed" in lowered or "windivert" in lowered:
                return text
        return ""

    def _check_log_hint(self, source: str, phrases: tuple[str, ...]) -> bool:
        path = Path(self.logging.source_log_path(source))
        if not path.exists():
            return False
        try:
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
        except Exception:
            return False
        return any(phrase in text for phrase in phrases)

    def _close_source_log_stream(self, source: str) -> None:
        handle = self._log_streams.pop(source, None)
        if handle is None:
            return
        try:
            handle.flush()
            handle.close()
        except Exception:
            pass

    def _is_telegram_running(self) -> bool:
        if not platform.IS_WINDOWS:
            for name in ("telegram-desktop", "Telegram", "telegram"):
                if platform.is_image_running(name):
                    return True
            return False
        for image_name in ("Telegram.exe", "Telegram Desktop.exe"):
            if self._is_image_running(image_name):
                return True
        return False

    def _telegram_desktop_candidates(self) -> list[Path]:
        if platform.IS_MACOS:
            candidates = [
                Path("/Applications/Telegram.app"),
                Path.home() / "Applications" / "Telegram.app",
                Path("/Applications/Telegram Desktop.app"),
                Path("/Applications/Telegram.localized/Telegram.app"),
            ]
            resolved = shutil.which("telegram-desktop") or shutil.which("Telegram")
            if resolved:
                candidates.append(Path(resolved))
            return [path for path in candidates if path.exists()]
        if not platform.IS_WINDOWS:
            candidates: list[Path] = []
            for name in ("telegram-desktop", "Telegram", "telegram"):
                resolved = shutil.which(name)
                if resolved:
                    candidates.append(Path(resolved))
            candidates.extend(
                [
                    Path("/var/lib/flatpak/exports/bin/org.telegram.desktop"),
                    Path.home() / ".local/share/flatpak/exports/bin/org.telegram.desktop",
                    Path("/snap/bin/telegram-desktop"),
                    Path.home() / ".local/bin/Telegram",
                ]
            )
            return [path for path in candidates if path.exists()]
        candidates = [
            Path(os.environ.get("APPDATA", "")) / "Telegram Desktop" / "Telegram.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Telegram Desktop" / "Telegram.exe",
            Path(os.environ.get("ProgramFiles", "")) / "Telegram Desktop" / "Telegram.exe",
            Path(os.environ.get("ProgramFiles(x86)", "")) / "Telegram Desktop" / "Telegram.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "Telegram.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "Telegram Desktop.exe",
        ]
        for image_name in ("Telegram.exe", "telegram.exe", "Telegram Desktop.exe"):
            resolved = shutil.which(image_name)
            if resolved:
                candidates.append(Path(resolved))
        unique: list[Path] = []
        seen: set[str] = set()
        for candidate in candidates:
            key = str(candidate).strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            unique.append(candidate)
        return unique

    def _launch_telegram_candidate(self, candidate: Path, link: str = "") -> bool:
        if platform.IS_MACOS and candidate.suffix.lower() == ".app":
            opener = shutil.which("open") or "/usr/bin/open"
            command = [opener, "-a", str(candidate)]
            if link:
                command.append(link)
            subprocess.Popen(command, **self._popen_kwargs)
            return True
        command = [str(candidate)]
        if link:
            command.append(link)
        subprocess.Popen(command, **self._popen_kwargs)
        return True

    def _start_telegram_desktop(self) -> tuple[bool, bool]:
        candidates = self._telegram_desktop_candidates()
        candidate_found = False
        for candidate in candidates:
            if candidate.exists():
                candidate_found = True
                try:
                    self._launch_telegram_candidate(candidate)
                    self.logging.log("info", "Telegram launch requested", path=str(candidate))
                    return candidate_found, True
                except Exception as error:
                    self.logging.log("warning", "Failed to start Telegram", path=str(candidate), error=str(error))
        return candidate_found, False

    def _ensure_telegram_and_open_proxy_link(self, host: str, port: int, secret: str) -> dict[str, Any]:
        self.logging.log("info", "TG WS Proxy auto-connect requested", component_id="tg-ws-proxy", host=host, port=port)
        running_before = self._is_telegram_running()
        candidate_found = False
        launch_requested = False
        if not running_before:
            self.logging.log("info", "Telegram Desktop is not running, attempting to launch it", component_id="tg-ws-proxy")
            candidate_found, launch_requested = self._start_telegram_desktop()
            for _ in range(40):
                if self._is_telegram_running():
                    self.logging.log("info", "Telegram Desktop detected after launch", component_id="tg-ws-proxy")
                    break
                time.sleep(0.25)
        running_after = self._is_telegram_running()
        self.logging.log("info", "Sending proxy link to Telegram", component_id="tg-ws-proxy")
        link_opened = self._open_telegram_proxy_link(host=host, port=port, secret=secret)
        info = {
            "running_before": running_before,
            "running_after": running_after,
            "desktop_candidate_found": candidate_found,
            "launch_requested": launch_requested,
            "link_opened": link_opened,
            "missing": not running_after and not candidate_found and not link_opened,
        }
        self._telegram_proxy_launch_info = info
        if not running_after and not link_opened:
            self.logging.log("warning", "Telegram was not detected after proxy start", component_id="tg-ws-proxy")
        return info

    def _open_telegram_proxy_link(self, host: str, port: int, secret: str) -> bool:
        tg_link = f"tg://proxy?server={host}&port={port}&secret=dd{secret}"
        web_link = f"https://t.me/proxy?server={host}&port={port}&secret=dd{secret}"

        # 1) Prefer a known Telegram Desktop binary: hand it the tg:// URL.
        for candidate in self._telegram_desktop_candidates():
            try:
                self._launch_telegram_candidate(candidate, tg_link)
                self.logging.log("info", "Telegram proxy link handed to Telegram", link=tg_link, path=str(candidate))
                return True
            except Exception as error:
                self.logging.log("warning", "Failed to launch Telegram with the proxy link", path=str(candidate), error=str(error))

        try:
            if platform.IS_WINDOWS:
                os.startfile(tg_link)  # type: ignore[attr-defined]
                self.logging.log("info", "Telegram proxy link opened", link=tg_link)
                return True
            if sys.platform == "darwin":
                subprocess.Popen(["open", tg_link])
                self.logging.log("info", "Telegram proxy link opened", link=tg_link)
                return True
            # Linux: only hand tg:// to xdg-open when a handler exists. Without
            # one, the default browser (Chrome) opens a blank tab for the scheme.
            if self._has_tg_scheme_handler():
                result = subprocess.run(["xdg-open", tg_link], capture_output=True, check=False)
                if result.returncode == 0:
                    self.logging.log("info", "Telegram proxy link opened", link=tg_link)
                    return True
            # No Telegram handler: open the https:// link the browser understands.
            webbrowser.open(web_link)
            self.logging.log("info", "Telegram proxy web link opened", link=web_link)
            return True
        except Exception as error:
            self.logging.log("warning", "Failed to open Telegram proxy link", link=tg_link, error=str(error))
            return False

    @staticmethod
    def _has_tg_scheme_handler() -> bool:
        """True, если в системе зарегистрирован обработчик схемы tg://."""
        try:
            result = subprocess.run(
                ["xdg-mime", "query", "default", "x-scheme-handler/tg"],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            return False
        return result.returncode == 0 and bool((result.stdout or "").strip())
