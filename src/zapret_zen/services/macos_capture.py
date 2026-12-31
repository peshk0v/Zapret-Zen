"""Root-only macOS packet-capture setup for ``utunws2``.

The engine follows the Flowseal macOS transport: it opens a ``utun`` control
socket, receives packets that PF routes into it through ``route-to`` and
reinjects raw Ethernet frames through ``/dev/bpf*``.  This module performs the
root-only bring-up that the unprivileged application cannot do itself:

* resolve the physical default interface, gateway and gateway MAC addresses;
* start ``utunws2`` with the required environment and log file;
* assign ``10.77.0.1``/``10.77.0.2`` to the utun interface;
* enable PF when needed, remember its enable token and load the capture anchor;
* start a tiny root watchdog that tears the anchor down when the app or engine
  exits.

The request arrives from the hidden ``--macos-privileged-action`` entry point,
so every path/value is validated here even though the caller is the same app.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Sequence

ANCHOR = "com.apple/zapret-zen"
UTUN_INTERFACE = "utun50"
UTUN_LOCAL = "10.77.0.1"
UTUN_REMOTE = "10.77.0.2"
UTUN_UNIT = "51"
PF_TOKEN_FILE = Path("/var/run/zapret-zen.pf-token")
KEEPINIT_FILE = Path("/var/db/zapret-zen.keepinit")
WATCHDOG_SCRIPT = Path("/var/run/zapret-zen-capture-watchdog.sh")
KEEPINIT_VALUE = "7000"
UTUN_READY_ATTEMPTS = 100
UTUN_READY_INTERVAL = 0.1
PFCTL = "/sbin/pfctl"
IFCONFIG = "/sbin/ifconfig"
ROUTE = "/sbin/route"
ARP = "/usr/sbin/arp"
NDP = "/usr/sbin/ndp"
PING = "/sbin/ping"
SYSCTL = "/usr/sbin/sysctl"
PKILL = "/usr/bin/pkill"

CommandRunner = Callable[..., Any]
PopenFactory = Callable[..., Any]


class CaptureSetupError(RuntimeError):
    """Raised when the root capture bring-up cannot be completed."""


def _run(
    runner: CommandRunner | None,
    argv: Sequence[str],
    *,
    input_text: str | None = None,
    timeout: float = 20.0,
) -> Any:
    command = [str(part) for part in argv]
    if runner is None:
        return subprocess.run(
            command,
            input=input_text,
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    if input_text is None:
        return runner(command)
    return runner(command, input=input_text)


def _output_text(result: Any) -> str:
    stdout = getattr(result, "stdout", "") or ""
    stderr = getattr(result, "stderr", "") or ""
    return f"{stdout}{stderr}".strip()


def _fail_if_bad(result: Any, description: str) -> Any:
    if getattr(result, "returncode", 1) != 0:
        detail = _output_text(result)
        message = f"{description} failed"
        if detail:
            message = f"{message}: {detail}"
        raise CaptureSetupError(message)
    return result


def parse_default_route(text: str) -> tuple[str, str]:
    """Return ``(interface, gateway)`` from ``route -n get default`` output."""
    interface = ""
    gateway = ""
    for line in str(text or "").splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if key == "interface" and value:
            interface = value
        elif key == "gateway" and value:
            gateway = value
    return interface, gateway


def parse_mac(text: str) -> str | None:
    """Extract the first colon-separated MAC address from command output."""
    match = re.search(
        r"(?<![0-9a-fA-F:])(?:[0-9a-fA-F]{1,2}:){5}[0-9a-fA-F]{1,2}(?![0-9a-fA-F:])",
        str(text or ""),
    )
    return match.group(0) if match else None


def normalize_port_ranges(value: Any) -> list[tuple[int, int]]:
    """Validate JSON port pairs or a compact ``80,443,1000-2000`` string."""
    ranges: list[tuple[int, int]] = []
    items: list[Any]
    if isinstance(value, str):
        items = [item for item in re.split(r"[\s,;]+", value) if item]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        return ranges
    for item in items:
        start: int
        end: int
        if isinstance(item, str) and "-" in item:
            left, right = item.split("-", 1)
            try:
                start, end = int(left), int(right)
            except ValueError as error:
                raise CaptureSetupError(f"invalid port range: {item!r}") from error
        elif isinstance(item, str):
            try:
                start = end = int(item)
            except ValueError as error:
                raise CaptureSetupError(f"invalid port: {item!r}") from error
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            try:
                start, end = int(item[0]), int(item[1])
            except (TypeError, ValueError) as error:
                raise CaptureSetupError(f"invalid port pair: {item!r}") from error
        elif isinstance(item, int):
            start = end = item
        else:
            raise CaptureSetupError(f"invalid port range: {item!r}")
        if start > end:
            start, end = end, start
        if start < 1 or end > 65535:
            raise CaptureSetupError(f"port range out of bounds: {start}-{end}")
        if (start, end) not in ranges:
            ranges.append((start, end))
    return ranges


def _format_pf_ports(ranges: Sequence[tuple[int, int]]) -> str:
    values: list[str] = []
    for start, end in ranges:
        values.append(str(start) if start == end else f"{start}:{end}")
    return ",".join(values)


def build_pf_rules(
    tcp_ports: Sequence[tuple[int, int]],
    udp_ports: Sequence[tuple[int, int]],
    *,
    interface: str = UTUN_INTERFACE,
    gateway: str = UTUN_REMOTE,
) -> str:
    """Render the PF ``route-to`` anchor consumed by ``pfctl -a ... -f -``."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", interface):
        raise CaptureSetupError(f"invalid utun interface name: {interface!r}")
    if not re.fullmatch(r"[0-9A-Fa-f:.]+", gateway):
        raise CaptureSetupError(f"invalid utun gateway address: {gateway!r}")
    lines: list[str] = []
    for protocol, ranges in (("tcp", tcp_ports), ("udp", udp_ports)):
        if not ranges:
            continue
        ports = _format_pf_ports(ranges)
        lines.append(
            "pass out quick route-to "
            f"({interface} {gateway}) inet proto {protocol} from any to any "
            f"port {{ {ports} }} user {{ >root }} no state"
        )
    return "\n".join(lines) + ("\n" if lines else "")


def _parse_pf_token(text: str) -> str:
    match = re.search(r"Token\s*:\s*(\d+)", str(text or ""))
    return match.group(1) if match else ""


def watchdog_script_text(
    *,
    anchor: str = ANCHOR,
    token_file: Path = PF_TOKEN_FILE,
    keepinit_file: Path = KEEPINIT_FILE,
) -> str:
    """Shell watchdog that releases PF and stops the engine on app/engine exit."""
    return f"""#!/bin/sh
# Managed by Zapret-Zen; removed automatically when no longer needed.
SUPERVISOR_PID=$1
ENGINE_PID=$2
ANCHOR={anchor}
TOKEN_FILE={token_file}
KEEPINIT_FILE={keepinit_file}
while kill -0 "$SUPERVISOR_PID" 2>/dev/null && kill -0 "$ENGINE_PID" 2>/dev/null; do
    sleep 0.2
done
/sbin/pfctl -a "$ANCHOR" -F all >/dev/null 2>&1 || true
kill "$ENGINE_PID" >/dev/null 2>&1 || true
if [ -s "$TOKEN_FILE" ]; then
    TOKEN=$(cat "$TOKEN_FILE" 2>/dev/null || true)
    if [ -n "$TOKEN" ]; then /sbin/pfctl -X "$TOKEN" >/dev/null 2>&1 || true; fi
    rm -f "$TOKEN_FILE"
fi
if [ -s "$KEEPINIT_FILE" ]; then
    KEEPINIT=$(cat "$KEEPINIT_FILE" 2>/dev/null || true)
    case "$KEEPINIT" in
        *[!0-9]*|'') ;;
        *) /usr/sbin/sysctl -w "net.inet.tcp.keepinit=$KEEPINIT" >/dev/null 2>&1 || true ;;
    esac
    rm -f "$KEEPINIT_FILE"
fi
"""


def _clear_anchor(runner: CommandRunner | None) -> None:
    _run(runner, [PFCTL, "-a", ANCHOR, "-F", "all"])


def _release_pf_token(runner: CommandRunner | None, *, owned: bool) -> None:
    if not owned:
        return
    try:
        token = PF_TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    if token:
        _run(runner, [PFCTL, "-X", token])
    try:
        PF_TOKEN_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _restore_keepinit(runner: CommandRunner | None, previous: str | None) -> None:
    if previous is None:
        return
    _run(runner, [SYSCTL, "-w", f"net.inet.tcp.keepinit={previous}"])
    try:
        KEEPINIT_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _prepare_keepinit(runner: CommandRunner | None) -> str | None:
    """Set the short initial SYN retry timeout used by Flowseal and return old."""
    try:
        if KEEPINIT_FILE.is_file():
            current = KEEPINIT_FILE.read_text(encoding="utf-8").strip()
            if current.isdigit():
                _run(runner, [SYSCTL, "-w", f"net.inet.tcp.keepinit={KEEPINIT_VALUE}"])
            return current or None
    except OSError:
        pass
    result = _run(runner, [SYSCTL, "-n", "net.inet.tcp.keepinit"])
    previous = str(getattr(result, "stdout", "") or "").strip()
    if getattr(result, "returncode", 1) == 0 and previous.isdigit():
        try:
            KEEPINIT_FILE.write_text(previous + "\n", encoding="utf-8")
        except OSError:
            pass
        _run(runner, [SYSCTL, "-w", f"net.inet.tcp.keepinit={KEEPINIT_VALUE}"])
        return previous
    return None


def _log_tail(path: Path, limit: int = 4096) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    if len(data) > limit:
        data = data[-limit:]
    return data.decode("utf-8", errors="replace").strip()


def _resolve_gateway_macs(
    runner: CommandRunner | None,
    *,
    gateway: str,
) -> tuple[str, str]:
    _run(runner, [PING, "-c", "1", "-t", "1", gateway], timeout=4.0)
    arp = _run(runner, [ARP, "-n", gateway])
    gateway4_mac = parse_mac(_output_text(arp))
    if not gateway4_mac:
        raise CaptureSetupError(
            f"cannot resolve gateway MAC address for {gateway}: {_output_text(arp)}"
        )
    gateway6_mac = ""
    route6 = _run(runner, [ROUTE, "-n", "get", "-inet6", "default"])
    if getattr(route6, "returncode", 1) == 0:
        _, gateway6 = parse_default_route(getattr(route6, "stdout", "") or "")
        if gateway6:
            ndp = _run(runner, [NDP, "-n", gateway6])
            gateway6_mac = parse_mac(_output_text(ndp)) or ""
    return gateway4_mac, gateway6_mac or gateway4_mac


def _validate_payload(payload: dict[str, Any]) -> dict[str, Any]:
    program = str(payload.get("program", "") or "").strip()
    if not program or not Path(program).is_absolute():
        raise CaptureSetupError("capture program must be an absolute path")
    if Path(program).name != "utunws2":
        raise CaptureSetupError("capture program must be utunws2")
    args_raw = payload.get("args") or []
    if not isinstance(args_raw, list) or not all(isinstance(item, str) for item in args_raw):
        raise CaptureSetupError("capture args must be a list of strings")
    if args_raw and args_raw[0].startswith(("@", "$")) and len(args_raw) != 1:
        raise CaptureSetupError(
            "zapret2 accepts an @config file only as the single engine argument"
        )
    cwd = str(payload.get("cwd", "") or "").strip()
    log_path = str(payload.get("log_path", "") or "").strip()
    if not cwd or not Path(cwd).is_absolute():
        raise CaptureSetupError("capture cwd must be an absolute path")
    if not log_path or not Path(log_path).is_absolute():
        raise CaptureSetupError("capture log_path must be an absolute path")
    user = str(payload.get("user", "") or "").strip()
    try:
        parent_pid = int(payload.get("parent_pid", 0) or 0)
    except (TypeError, ValueError) as error:
        raise CaptureSetupError("capture parent_pid is invalid") from error
    if parent_pid <= 0:
        raise CaptureSetupError("capture parent_pid is required")
    tcp_ports = normalize_port_ranges(payload.get("tcp_ports") or [])
    udp_ports = normalize_port_ranges(payload.get("udp_ports") or [])
    if not tcp_ports and not udp_ports:
        raise CaptureSetupError("capture port plan is empty")
    return {
        "program": program,
        "args": list(args_raw),
        "cwd": cwd,
        "log_path": log_path,
        "user": user,
        "parent_pid": parent_pid,
        "tcp_ports": tcp_ports,
        "udp_ports": udp_ports,
    }


def start_capture(
    payload: dict[str, Any],
    *,
    runner: CommandRunner | None = None,
    popen: PopenFactory = subprocess.Popen,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Start ``utunws2`` and install the PF route-to anchor.

    Returns ``{"pid": ..., "interface": ..., "anchor": ...}``.  All cleanup is
    handled on failure; on success the detached root watchdog owns teardown
    when either the app (``parent_pid``) or engine exits.
    """
    spec = _validate_payload(payload)
    if not Path(spec["program"]).is_file():
        raise CaptureSetupError(f"capture engine is missing: {spec['program']}")
    cwd = Path(spec["cwd"])
    if not cwd.is_dir():
        raise CaptureSetupError(f"capture working directory is missing: {cwd}")
    log_path = Path(spec["log_path"])
    log_path.parent.mkdir(parents=True, exist_ok=True)

    route = _fail_if_bad(
        _run(runner, [ROUTE, "-n", "get", "default"]),
        "resolve default route",
    )
    interface, gateway = parse_default_route(getattr(route, "stdout", "") or "")
    if not interface or not gateway:
        raise CaptureSetupError("default route has no interface/gateway")
    gateway4_mac, gateway6_mac = _resolve_gateway_macs(runner, gateway=gateway)

    rules = build_pf_rules(spec["tcp_ports"], spec["udp_ports"])
    if not rules:
        raise CaptureSetupError("capture port plan produced no PF rules")

    # Clear state from a previous crashed instance. The watchdog usually does
    # this, but the helper also owns recovery after an unclean shutdown.
    _clear_anchor(runner)
    _run(runner, [PKILL, "-9", "-x", "utunws2"])
    _release_pf_token(runner, owned=True)

    previous_keepinit = _prepare_keepinit(runner)
    engine_argv = [spec["program"], *spec["args"]]
    has_user = any(
        arg == "--user" or arg.startswith("--user=") for arg in spec["args"]
    )
    uses_config_file = bool(spec["args"]) and spec["args"][0].startswith(("@", "$"))
    if spec["user"] and not has_user and not uses_config_file:
        # Insert before profile arguments; zapret2's --user is a global option.
        engine_argv.insert(1, f"--user={spec['user']}")

    env = os.environ.copy()
    env["ZAPRET_IFACE"] = interface
    env["ZAPRET_GATEWAY_MAC"] = gateway4_mac
    env["ZAPRET_GATEWAY6_MAC"] = gateway6_mac
    env["ZAPRET_UTUN_UNIT"] = UTUN_UNIT
    env.setdefault("PATH", "/usr/sbin:/sbin:/usr/bin:/bin")

    process: Any | None = None
    watchdog: Any | None = None
    pf_token_owned = False
    try:
        with log_path.open("ab") as log_stream:
            process = popen(
                engine_argv,
                cwd=str(cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )

        ready = False
        for _ in range(UTUN_READY_ATTEMPTS):
            if process.poll() is not None:
                raise CaptureSetupError(
                    "utunws2 exited before creating utun50"
                    + (f": {_log_tail(log_path)}" if _log_tail(log_path) else "")
                )
            check = _run(runner, [IFCONFIG, UTUN_INTERFACE])
            if getattr(check, "returncode", 1) == 0:
                ready = True
                break
            sleep(UTUN_READY_INTERVAL)
        if not ready:
            raise CaptureSetupError("utunws2 did not create utun50 in time")

        _fail_if_bad(
            _run(
                runner,
                [
                    IFCONFIG,
                    UTUN_INTERFACE,
                    UTUN_LOCAL,
                    UTUN_REMOTE,
                    "netmask",
                    "255.255.255.255",
                    "up",
                ],
            ),
            "configure utun50",
        )

        WATCHDOG_SCRIPT.write_text(watchdog_script_text(), encoding="utf-8")
        WATCHDOG_SCRIPT.chmod(0o700)
        watchdog = popen(
            ["/bin/sh", str(WATCHDOG_SCRIPT), str(spec["parent_pid"]), str(process.pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )

        pf_info = _fail_if_bad(
            _run(runner, [PFCTL, "-s", "info"]),
            "query PF status",
        )
        pf_text = getattr(pf_info, "stdout", "") or ""
        if "Status: Enabled" not in pf_text:
            enable = _fail_if_bad(_run(runner, [PFCTL, "-E"]), "enable PF")
            token = _parse_pf_token(_output_text(enable))
            if not token:
                raise CaptureSetupError("pfctl -E did not return an enable token")
            PF_TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
            try:
                PF_TOKEN_FILE.chmod(0o600)
            except OSError:
                pass
            pf_token_owned = True

        _run(runner, [PFCTL, "-a", ANCHOR, "-F", "all"])
        _fail_if_bad(
            _run(runner, [PFCTL, "-a", ANCHOR, "-f", "-"], input_text=rules),
            "load PF capture anchor",
        )
        return {
            "pid": int(process.pid),
            "interface": UTUN_INTERFACE,
            "anchor": ANCHOR,
        }
    except Exception:
        if watchdog is not None:
            try:
                watchdog.terminate()
            except Exception:
                pass
        if process is not None:
            try:
                process.terminate()
            except Exception:
                pass
        _clear_anchor(runner)
        _release_pf_token(runner, owned=pf_token_owned)
        _restore_keepinit(runner, previous_keepinit)
        raise
