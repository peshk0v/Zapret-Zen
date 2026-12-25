from __future__ import annotations

import functools
import os
import sys
from pathlib import Path


_PYTHON_EXECUTABLE_NAMES = {
    "python",
    "python3",
    "python.exe",
    "pythonw.exe",
    "py.exe",
    "pypy",
    "pypy3",
    "pypy.exe",
    "pypy3.exe",
}


def is_appimage() -> bool:
    """True when this process runs from a Zapret-Zen AppImage mount.

    ``APPIMAGE``/``APPDIR`` are also inherited from any parent AppImage
    (e.g. a terminal opened from another AppImage), so rely on AppRun's own
    markers first and only trust APPIMAGE when the current packaged executable
    is inside APPDIR.
    """
    if os.environ.get("ZAPRET_ZEN_APPIMAGE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return True
    if os.environ.get("ZAPRET_ZEN_PACKAGE_FORMAT", "").strip().lower() == "appimage":
        return True
    appimage = os.environ.get("APPIMAGE", "").strip()
    appdir = os.environ.get("APPDIR", "").strip()
    if not appimage or not appdir or not is_packaged_runtime():
        return False
    try:
        executable = Path(sys.executable).resolve()
        root = Path(appdir).resolve()
        return executable == root or root in executable.parents
    except OSError:
        return False


@functools.lru_cache(maxsize=1)
def is_packaged_runtime() -> bool:
    # AUR/системная установка из исходников: launcher выставляет флаг, иначе
    # приложение приняло бы /usr/lib/zapret-zen за portable-каталог.
    if os.environ.get("ZAPRET_ZEN_INSTALLED") == "1":
        return True
    if getattr(sys, "frozen", False):
        return True
    if "__compiled__" in globals():
        return True
    if getattr(sys, "nuitka_version", None):
        return True
    main_module = sys.modules.get("__main__")
    if getattr(main_module, "__compiled__", None):
        return True
    exe_path = Path(sys.executable)
    exe_name = exe_path.name.lower()
    if exe_path.suffix.lower() == ".exe" and exe_name not in _PYTHON_EXECUTABLE_NAMES:
        return True
    if not sys.platform.startswith("win") and not exe_name.startswith("python"):
        # Linux/macOS: Nuitka standalone даёт ELF без .exe. Отличаем его от
        # интерпретатора по имени и наличию каталога lib/ рядом.
        if exe_name not in _PYTHON_EXECUTABLE_NAMES:
            return True
    return False


def development_install_root(anchor: str | Path) -> Path:
    return Path(anchor).resolve().parents[2]


def packaged_install_root() -> Path:
    override = os.environ.get("ZAPRET_ZEN_APP_ROOT", "").strip()
    if override:
        return Path(override).resolve()
    return Path(sys.executable).resolve().parent


def packaged_resource_root() -> Path:
    install_root = packaged_install_root()
    return Path(getattr(sys, "_MEIPASS", install_root))

