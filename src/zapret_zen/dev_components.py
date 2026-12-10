"""Developer-only runtime component updater.

Component updates are intentionally absent from the application UI: a newly
published zapret/tg-ws-proxy build can change file layout, strategy names or
engine flags and break the app until the developer adapts it. Run this module
from ``dev_run.sh`` (or ``dev_run.ps1 -UpdateComponents``) when you want to
refresh the local runtime on purpose.

Usage::

    python -m zapret_zen.dev_components --all
    python -m zapret_zen.dev_components --zapret --ref master
    python -m zapret_zen.dev_components --tg
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TG_REPO_API = "https://api.github.com/repos/valnesfjord/tg-ws-proxy-rs/releases/latest"
TG_DOWNLOAD = "https://github.com/valnesfjord/tg-ws-proxy-rs/releases/download"


def _say(message: str) -> None:
    print(f"[components] {message}", flush=True)


def _fail(message: str) -> int:
    print(f"[components] error: {message}", file=sys.stderr, flush=True)
    return 1


def tg_asset_name(system: str, machine: str) -> str:
    """Release asset for the host, or an empty string when unsupported."""
    machine = (machine or "").lower()
    arch = "aarch64" if ("arm" in machine or "aarch64" in machine) else "x86_64"
    if system.startswith("win"):
        return "tg-ws-proxy-x86_64-pc-windows-gnu.zip" if arch == "x86_64" else ""
    if system == "darwin":
        return f"tg-ws-proxy-{arch}-apple-darwin.tar.gz"
    return f"tg-ws-proxy-{arch}-unknown-linux-musl.tar.gz"


def _curl(url: str, destination: Path | None = None) -> bytes:
    command = ["curl", "-fsSL", "--retry", "3", "--max-time", "120", url]
    if destination is not None:
        command += ["-o", str(destination)]
        subprocess.run(command, check=True)
        return b""
    return subprocess.check_output(command)


def _latest_tg_release() -> tuple[str, str]:
    payload = json.loads(_curl(TG_REPO_API).decode("utf-8"))
    tag = str(payload.get("tag_name") or "").strip()
    asset_name = tg_asset_name(sys.platform, platform.machine())
    if not tag or not asset_name:
        raise RuntimeError("no tg-ws-proxy-rs asset for this platform")
    assets = {
        str(item.get("name") or ""): str(item.get("browser_download_url") or "")
        for item in payload.get("assets") or []
        if isinstance(item, dict)
    }
    url = assets.get(asset_name, "")
    if not url:
        raise RuntimeError(f"release {tag} has no asset {asset_name}")
    return tag, url


def _extract_binary(archive: Path, target_name: str, work: Path) -> Path:
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as bundle:
            for name in bundle.namelist():
                if name.startswith("/") or ".." in Path(name).parts:
                    raise RuntimeError(f"unsafe path in {archive.name}: {name}")
            bundle.extractall(work)
    else:
        with tarfile.open(archive, mode="r:gz") as bundle:
            try:
                bundle.extractall(work, filter="data")
            except TypeError:  # Python < 3.12
                bundle.extractall(work)
    for path in work.rglob("*"):
        if path.is_file() and path.name == target_name:
            return path
    raise RuntimeError(f"{target_name} is missing from {archive.name}")


def update_tg() -> int:
    """Download the latest tg-ws-proxy-rs binary into ``runtime/``."""
    try:
        tag, url = _latest_tg_release()
    except Exception as error:  # noqa: BLE001 - dev tool reports and exits
        return _fail(f"tg-ws-proxy-rs: {error}")
    windows = sys.platform.startswith("win")
    target = ROOT / "runtime" / ("tg-ws-proxy-rs.exe" if windows else "tg-ws-proxy-rs")
    target.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="zapret_zen_tg_"))
    try:
        asset_name = tg_asset_name(sys.platform, platform.machine())
        archive = work / asset_name
        _say(f"downloading tg-ws-proxy-rs {tag} ({asset_name})")
        _curl(url, archive)
        binary = _extract_binary(
            archive, "tg-ws-proxy.exe" if windows else "tg-ws-proxy", work
        )
        shutil.copy2(binary, target)
        target.chmod(0o755)
    except Exception as error:  # noqa: BLE001
        return _fail(f"tg-ws-proxy-rs: {error}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _say(f"installed tg-ws-proxy-rs {tag} -> {target.relative_to(ROOT)}")
    return 0


def _bootstrap():
    from zapret_zen.bootstrap import bootstrap_application

    return bootstrap_application()


def update_zapret(ref: str | None) -> int:
    """Refresh the zapret engine runtime for this platform."""
    if sys.platform.startswith("win"):
        try:
            context = _bootstrap()
            result = context.processes.updates.update_zapret_runtime()
        except Exception as error:  # noqa: BLE001
            return _fail(f"zapret: {error}")
        status = str(result.get("status", ""))
        if status in {"updated", "up-to-date"}:
            _say(f"zapret: {status} {result.get('version', '')}".rstrip())
            return 0
        return _fail(f"zapret: {result.get('error', status)}")

    if not sys.platform.startswith("linux"):
        return _fail("zapret component updates are not supported on this platform")

    checkout = ROOT / ".build" / "zapret2"
    if checkout.exists():
        _say("removing the previous zapret2 checkout")
        shutil.rmtree(checkout, ignore_errors=True)
    env = dict(os.environ)
    env["ZAPRET2_REF"] = ref or env.get("ZAPRET2_REF") or "master"
    _say(f"building nfqws2 from {env['ZAPRET2_REF']}")
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "build_nfqws2.sh")],
        cwd=ROOT,
        env=env,
        check=False,
    )
    if result.returncode != 0:
        return _fail(f"build_nfqws2.sh exited {result.returncode}")
    _say("installed the zapret2 engine into runtime/zapret2-linux")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m zapret_zen.dev_components",
        description="Update developer runtime components (not shipped in the UI).",
    )
    parser.add_argument("--zapret", action="store_true", help="update the zapret engine")
    parser.add_argument("--tg", action="store_true", help="update tg-ws-proxy-rs")
    parser.add_argument("--all", action="store_true", help="update both components")
    parser.add_argument(
        "--ref",
        default="",
        help="zapret2 tag/branch for the Linux engine build (default: master)",
    )
    args = parser.parse_args(argv)
    if not (args.zapret or args.tg or args.all):
        args.all = True

    failures = 0
    if args.all or args.zapret:
        failures += update_zapret(args.ref)
    if args.all or args.tg:
        failures += update_tg()
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
