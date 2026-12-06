"""Linux package installation and tar.gz update helpers.

Package installs run the privileged package manager synchronously (the UI
shows progress in a worker thread). A tar.gz update is handed to the Rust
sidecar, which waits for the UI to exit, swaps the installation directory and
relaunches the app; a POSIX shell fallback covers builds without the sidecar.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Callable

from zapret_zen.services.install_method import (
    InstallContext,
    InstallMethod,
    PRESERVE_NAMES,
    package_install_commands,
)

ProgressCallback = Callable[[float | None, int, int, str, str], None]


def _emit(progress: ProgressCallback | None, fraction: float | None, status: str, detail: str = "") -> None:
    if progress is not None:
        progress(fraction, 0, 0, status, detail)


def _log_tail(text: str, limit: int = 400) -> str:
    value = (text or "").strip()
    if len(value) <= limit:
        return value
    return value[-limit:]


def run_package_install(
    context: InstallContext,
    package_path: str | Path,
    *,
    progress: ProgressCallback | None = None,
) -> dict[str, object]:
    """Install a downloaded `.deb`/`.rpm` through `apt`/`dnf`/`rpm`.

    Returns a small result dict for the UI log. Raises ``RuntimeError`` when
    every candidate command fails.
    """
    path = Path(package_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Update package not found: {path}")
    elevated = context.requires_elevation and os.geteuid() != 0
    commands = package_install_commands(context.method, path, elevated=elevated)
    if not commands:
        raise RuntimeError(
            "No supported package manager was found (tried apt-get, apt, dpkg, dnf, zypper, rpm)."
        )
    errors: list[str] = []
    _emit(progress, 0.0, "install-package", path.name)
    for index, command in enumerate(commands):
        if shutil.which(command[0]) is None and command[0] != "pkexec":
            errors.append(f"{command[0]}: not found")
            continue
        _emit(
            progress,
            (index / max(1, len(commands))) if len(commands) > 1 else None,
            "install-package",
            " ".join(command),
        )
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=900,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            errors.append(f"{command[0]}: {error}")
            continue
        if result.returncode == 0:
            _emit(progress, 1.0, "install-package", path.name)
            return {
                "mode": "installed",
                "method": context.method.value,
                "command": command,
                "returncode": 0,
            }
        errors.append(
            f"{command[0]} exited {result.returncode}: {_log_tail(result.stderr or result.stdout)}"
        )
    raise RuntimeError("Package installation failed. " + " | ".join(errors))


def validate_tar_archive(archive_path: str | Path) -> str:
    """Check a release `.tar.gz` without unpacking it.

    Returns the expected top-level directory name (may be empty). Rejects
    absolute paths and `..` components before the sidecar ever extracts it.
    """
    path = Path(archive_path)
    top_level = ""
    with tarfile.open(path, mode="r:gz") as archive:
        members = archive.getmembers()
        if not members:
            raise ValueError("The update archive is empty.")
        found_executable = False
        for member in members:
            raw = member.name.replace("\\", "/")
            if not raw or raw.startswith("/") or ".." in Path(raw).parts:
                raise ValueError(f"Unsafe path in the update archive: {member.name}")
            name = raw[2:] if raw.startswith("./") else raw
            if member.issym() or member.islnk():
                if not _safe_link_target(str(member.linkname or "")):
                    raise ValueError(f"Unsafe link in the update archive: {member.name}")
            parts = Path(name).parts
            if not top_level and parts:
                top_level = parts[0]
            if parts and parts[-1] == "zapret-zen" and len(parts) in (1, 2):
                found_executable = True
    if not found_executable:
        raise ValueError("The update archive does not contain a zapret-zen executable.")
    return top_level


def _safe_link_target(target: str) -> bool:
    value = target.replace("\\", "/")
    if value.startswith("/"):
        return False
    depth = 0
    for part in value.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            depth -= 1
            if depth < 0:
                return False
        else:
            depth += 1
    return True


def _sidecar_path(context: InstallContext) -> Path | None:
    candidates = [
        context.install_root / "zapret-zen-core",
        context.executable.parent / "zapret-zen-core",
    ]
    found = shutil.which("zapret-zen-core")
    if found:
        candidates.append(Path(found))
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _update_log_path() -> Path:
    root = Path(tempfile.gettempdir()) / "zapret_zen_updates"
    root.mkdir(parents=True, exist_ok=True)
    return root / f"apply_update_{int(time.time() * 1000)}.log"


def _spawn(command: list[str], *, log_path: Path) -> int:
    log = open(log_path, "ab")
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            close_fds=True,
        )
        return int(process.pid)
    finally:
        log.close()


def spawn_tar_apply(
    context: InstallContext,
    archive_path: str | Path,
    *,
    log_path: Path | None = None,
) -> dict[str, object]:
    """Start the detached tar.gz applier and return where it logs."""
    archive = Path(archive_path).resolve()
    if not archive.is_file():
        raise FileNotFoundError(f"Update archive not found: {archive}")
    log = log_path or _update_log_path()
    sidecar = _sidecar_path(context)
    if sidecar is not None:
        command = [
            str(sidecar),
            "apply-update",
            "--archive",
            str(archive),
            "--install-root",
            str(context.install_root),
            "--parent-pid",
            str(os.getpid()),
            "--relaunch",
            str(context.executable),
            "--log",
            str(log),
        ]
        if context.requires_elevation:
            command = ["pkexec", *command]
        try:
            pid = _spawn(command, log_path=log)
            return {"mode": "detached", "helper": "sidecar", "pid": pid, "log": str(log)}
        except OSError as error:
            if not context.requires_elevation:
                raise RuntimeError(f"Cannot start the update helper: {error}") from error
    script = _write_tar_helper(context, archive, log)
    command = ["/bin/sh", str(script)]
    if context.requires_elevation:
        command = ["pkexec", *command]
    pid = _spawn(command, log_path=log)
    return {"mode": "detached", "helper": "shell", "pid": pid, "log": str(log)}


def _write_tar_helper(context: InstallContext, archive: Path, log: Path) -> Path:
    script = Path(tempfile.gettempdir()) / "zapret_zen_updates" / f"apply_tar_{os.getpid()}.sh"
    script.parent.mkdir(parents=True, exist_ok=True)
    preserve = " ".join(PRESERVE_NAMES)
    script.write_text(
        f"""#!/bin/sh
set -eu
pid={os.getpid()}
src={sh_quote(str(archive))}
dst={sh_quote(str(context.install_root))}
app={sh_quote(str(context.executable))}
log={sh_quote(str(log))}
preserve="{preserve}"
while kill -0 "$pid" 2>/dev/null; do sleep 0.3; done
stage="${{dst}}.update-$$"
old="${{dst}}.old-$$"
rm -rf "$stage" "$old"
mkdir -p "$stage"
tar -xzf "$src" -C "$stage"
payload="$stage"
for candidate in "$stage"/*; do
  if [ -d "$candidate" ] && [ -x "$candidate/zapret-zen" ]; then payload="$candidate"; break; fi
done
if [ ! -x "$payload/zapret-zen" ]; then
  echo "update payload has no zapret-zen executable" >>"$log"
  rm -rf "$stage"
  exit 1
fi
if [ -d "$dst" ]; then mv "$dst" "$old"; fi
if ! mv "$payload" "$dst"; then
  if [ -d "$old" ]; then mv "$old" "$dst"; fi
  rm -rf "$stage"
  exit 1
fi
for name in $preserve; do
  if [ -e "$old/$name" ] && [ ! -e "$dst/$name" ]; then mv "$old/$name" "$dst/$name"; fi
done
rm -rf "$old" "$stage"
setsid "$app" >>"$log" 2>&1 &
""",
        encoding="utf-8",
    )
    script.chmod(0o700)
    return script


def sh_quote(value: str) -> str:
    return "'" + str(value).replace("'", "'\\''") + "'"


def spawn_relaunch(context: InstallContext, *, log_path: Path | None = None) -> int:
    """Relaunch the app after a package install completes."""
    log = log_path or _update_log_path()
    script = Path(tempfile.gettempdir()) / "zapret_zen_updates" / f"relaunch_{os.getpid()}.sh"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        f"""#!/bin/sh
set -eu
pid={os.getpid()}
app={sh_quote(str(context.executable))}
log={sh_quote(str(log))}
while kill -0 "$pid" 2>/dev/null; do sleep 0.3; done
setsid "$app" >>"$log" 2>&1 &
""",
        encoding="utf-8",
    )
    script.chmod(0o700)
    return _spawn(["/bin/sh", str(script)], log_path=log)


def install_update(
    context: InstallContext,
    prepared: dict[str, object],
    *,
    progress: ProgressCallback | None = None,
) -> dict[str, object]:
    """Install a prepared Linux update and return the action the UI must take."""
    method = InstallMethod.parse(prepared.get("install_method") or context.method.value)
    if method is None:
        method = context.method
    if method.managed_by_package_manager:
        raise RuntimeError(context.block_reason or "This installation is managed by the AUR.")
    if method in (InstallMethod.LINUX_DEB, InstallMethod.LINUX_RPM):
        package_path = str(prepared.get("package_path") or "")
        result = run_package_install(context, package_path, progress=progress)
        result["relaunch_pid"] = spawn_relaunch(context)
        return result
    if method is InstallMethod.LINUX_TAR_GZ:
        archive = str(prepared.get("archive_path") or prepared.get("package_path") or "")
        validate_tar_archive(archive)
        return spawn_tar_apply(context, archive)
    raise RuntimeError(f"Unsupported Linux update method: {method.value}")
