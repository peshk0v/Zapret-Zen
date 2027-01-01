#!/usr/bin/env python3
"""Root smoke test for the macOS utunws2 capture bring-up.

Run on a native macOS host/runner after the app bundle is built:

    sudo python3 scripts/smoke_macos_capture.py --app /path/to/Zapret-Zen.app

Unlike the real app this invokes ``macos_capture.start_capture`` directly as
root (no ``osascript`` prompt), so CI can verify the engine, utun50, PF anchor
and watchdog cleanup deterministically.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from zapret_zen.services import macos_capture  # noqa: E402


def _run(argv: list[str], *, timeout: float = 10.0):
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def _log_tail(path: Path, limit: int = 6000) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    if len(data) > limit:
        data = data[-limit:]
    return data.decode("utf-8", errors="replace").strip()


def _scan_engine_log(path: Path) -> tuple[bool, bool]:
    """Scan the full engine log for startup and fatal capture markers.

    Real traffic routed through utun50 can produce many packet debug lines, so
    the startup line may not be present in ``_log_tail``.
    """
    saw_utun = False
    fatal = False
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if "utun interface:" in line:
                    saw_utun = True
                if "BPF reinject" in line or "open utun" in line:
                    fatal = True
                if saw_utun and fatal:
                    break
    except OSError:
        pass
    return saw_utun, fatal


def _reap(pid: int, timeout: float) -> bool:
    """Wait for a direct child engine to exit and reap its zombie."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            waited, _status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return True
        if waited == pid:
            return True
        time.sleep(0.1)
    return False


def _process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _pf_capture_rules_present() -> bool:
    result = _run([macos_capture.PFCTL, "-a", macos_capture.ANCHOR, "-sr"])
    text = (result.stdout or "") + (result.stderr or "")
    return "route-to" in text or "utun50" in text


def _force_cleanup() -> None:
    """Best-effort safety cleanup after a failed watchdog verification."""
    _run([macos_capture.PFCTL, "-a", macos_capture.ANCHOR, "-F", "all"])
    try:
        macos_capture._release_pf_token(None, owned=True)
    except Exception:  # noqa: BLE001 - cleanup must not mask the test result
        pass
    try:
        if macos_capture.KEEPINIT_FILE.is_file():
            previous = macos_capture.KEEPINIT_FILE.read_text(
                encoding="utf-8"
            ).strip()
            if previous.isdigit():
                macos_capture._restore_keepinit(None, previous)
    except Exception:  # noqa: BLE001 - cleanup must not mask the test result
        pass


def _cleanup_failures(engine_pid: int | None) -> list[str]:
    failures: list[str] = []
    if engine_pid is not None and _process_alive(engine_pid):
        failures.append(f"engine pid {engine_pid} is still alive")
    if _pf_capture_rules_present():
        failures.append("watchdog did not flush the PF capture anchor")
    if macos_capture.PF_TOKEN_FILE.exists():
        failures.append("watchdog did not remove the PF enable token")
    if macos_capture.KEEPINIT_FILE.exists():
        failures.append("watchdog did not restore/remove keepinit state")
    return failures


def _verify_cleanup(engine_pid: int | None) -> list[str]:
    deadline = time.monotonic() + 8.0
    failures = _cleanup_failures(engine_pid)
    while failures and time.monotonic() < deadline:
        time.sleep(0.2)
        failures = _cleanup_failures(engine_pid)
    if failures:
        _force_cleanup()
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, help="path to Zapret-Zen.app")
    parser.add_argument(
        "--user",
        default="",
        help="desktop user for --user= (default: SUDO_USER or USER)",
    )
    args = parser.parse_args(argv)

    if os.geteuid() != 0:
        print("smoke_macos_capture: must run as root (use sudo)", file=sys.stderr)
        return 2

    app = Path(args.app).resolve()
    resources = app / "Contents" / "Resources"
    pack = resources / "runtime" / "zapret2-macos"
    engine = pack / "bin" / "utunws2"
    lua_dir = pack / "lua"
    required = [
        engine,
        lua_dir / "blobs.lua",
        lua_dir / "zapret-lib.lua",
        lua_dir / "zapret-antidpi.lua",
        pack / "bin" / "tls_clienthello_www_google_com.bin",
    ]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        print("missing staged runtime files:\n  " + "\n  ".join(missing), file=sys.stderr)
        return 1

    user = (args.user or os.environ.get("SUDO_USER") or os.environ.get("USER") or "").strip()
    if user == "root":
        user = ""
    if user:
        import pwd

        try:
            pwd.getpwnam(user)
        except KeyError:
            print(f"smoke_macos_capture: unknown user: {user}", file=sys.stderr)
            return 1

    work_dir = Path(tempfile.mkdtemp(prefix="zapret-zen-capture-smoke-"))
    log_path = work_dir / "utunws2.log"
    engine_args = [
        "--debug=1",
        f"--lua-init=@{lua_dir / 'blobs.lua'}",
        f"--lua-init=@{lua_dir / 'zapret-lib.lua'}",
        f"--lua-init=@{lua_dir / 'zapret-antidpi.lua'}",
        "--filter-tcp=443",
        "--payload=tls_client_hello",
        "--lua-desync=fake:blob=tls_google",
        "--new",
    ]
    payload = {
        "program": str(engine),
        "args": engine_args,
        "cwd": str(engine.parent),
        "log_path": str(log_path),
        "user": user,
        "parent_pid": os.getpid(),
        "tcp_ports": [[80, 80], [443, 443]],
        "udp_ports": [[443, 443]],
    }

    engine_pid: int | None = None
    failures: list[str] = []
    try:
        print(
            f"starting utunws2 smoke capture engine={engine} log={log_path}",
            flush=True,
        )
        result = macos_capture.start_capture(payload)
        engine_pid = int(result["pid"])
        print(f"start_capture returned pid={engine_pid} result={result}", flush=True)

        time.sleep(0.75)
        if not _process_alive(engine_pid):
            failures.append("utunws2 exited immediately after start_capture")

        ifconfig = _run([macos_capture.IFCONFIG, macos_capture.UTUN_INTERFACE])
        ifconfig_text = (ifconfig.stdout or "") + (ifconfig.stderr or "")
        if ifconfig.returncode != 0:
            failures.append(f"ifconfig {macos_capture.UTUN_INTERFACE} failed")
        if macos_capture.UTUN_LOCAL not in ifconfig_text:
            failures.append(
                f"{macos_capture.UTUN_INTERFACE} has no {macos_capture.UTUN_LOCAL} address"
            )
        if macos_capture.UTUN_REMOTE not in ifconfig_text:
            failures.append(
                f"{macos_capture.UTUN_INTERFACE} has no {macos_capture.UTUN_REMOTE} peer"
            )

        pf_rules = _run(
            [macos_capture.PFCTL, "-a", macos_capture.ANCHOR, "-sr"]
        )
        pf_text = (pf_rules.stdout or "") + (pf_rules.stderr or "")
        if pf_rules.returncode != 0 or "route-to" not in pf_text or "utun50" not in pf_text:
            failures.append(
                "PF capture anchor does not contain the expected route-to rules"
            )
        else:
            print("PF anchor rules:", flush=True)
            print(pf_text.strip(), flush=True)

        saw_utun, fatal_log = _scan_engine_log(log_path)
        if not saw_utun:
            failures.append("utunws2 log does not mention opening the utun interface")
        if fatal_log:
            failures.append("utunws2 log contains a capture fatal error")

        if failures:
            print("engine log tail:\n" + _log_tail(log_path), file=sys.stderr)
    except Exception as error:  # noqa: BLE001 - report structured smoke failure
        failures.append(f"start_capture raised: {error}")
        print("engine log tail:\n" + _log_tail(log_path), file=sys.stderr)
    finally:
        if engine_pid is not None:
            try:
                os.kill(engine_pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            if not _reap(engine_pid, 5.0):
                try:
                    os.kill(engine_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                if not _reap(engine_pid, 2.0):
                    failures.append(f"engine pid {engine_pid} did not exit")
        failures.extend(_verify_cleanup(engine_pid))

    if failures:
        print("SMOKE FAILED:", file=sys.stderr)
        for failure in failures:
            print(f" - {failure}", file=sys.stderr)
        return 1
    print("utunws2 capture smoke test PASSED", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
