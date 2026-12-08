"""Architectural guard: business logic must live in Rust, not in Python services.

The migration is staged, so the allowlist below is a **ratchet**: it names the
modules that still contain OS/process/network code and the migration stage that
removes it. Any new file that gains such an import fails the test; removing an
entry also fails until the allowlist is updated, which keeps the bookkeeping
honest.

Run:

    .venv/bin/python -m unittest tests.test_python_layer_guard -v
"""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"

#: Root modules that must not appear in the Python service layer. Pointless
#: exceptions (`urllib.parse` for URL parsing) are handled explicitly.
FORBIDDEN = {
    "subprocess",
    "multiprocessing",
    "socket",
    "ssl",
    "ctypes",
    "winreg",
    "tarfile",
    "zipfile",
    "httpx",
    "urllib.request",
    "urllib.error",
    "http.client",
    "http.server",
}

#: Transitional allowlist: file -> forbidden imports. Each entry disappears in
#: the stage noted in `STAGE`.
ALLOWLIST: dict[str, set[str]] = {
    # Stage 3: the worker transport and component supervisor move to Rust.
    "autostart.py": {"subprocess", "winreg"},
    "backend_worker.py": {"multiprocessing"},
    "components.py": {"ctypes", "socket", "subprocess"},
    # Stage 3/6: process inspection and installation helpers.
    "github_network.py": {"ssl", "urllib.error", "urllib.request"},
    "install_method.py": {"subprocess"},
    "linux_install.py": {"subprocess", "tarfile"},
    "mods.py": {"ctypes", "zipfile"},
    "platform_compat.py": {"subprocess"},
    "privileged_daemon.py": {"socket", "subprocess"},
    "process_compat.py": {"ctypes"},
    "rust_sidecar.py": {"subprocess"},
    "runtime_updates.py": {"zipfile"},
    "settings.py": {"ctypes", "winreg"},
    "update_guard.py": {"subprocess"},
    "updates.py": {"zipfile"},
    "vpn_detector.py": {"subprocess"},
    "win_update_launch.py": {"subprocess"},
    # Stage 2/7: probe execution has a Rust path; the Python fallback goes away
    # with the cutover.
    "zapret_probes.py": {"subprocess"},
    "zapret_runtime.py": {"ctypes"},
    # Stage 2/6: tg-proxy tuning probes and encrypted DC map parsing.
    "tg_proxy_tuner.py": {"socket", "ssl", "urllib.request"},
}

#: Where each allowlisted file is expected to lose its forbidden imports.
STAGE = {
    "autostart.py": "stage 3 (platform autostart)",
    "backend_worker.py": "stage 3 (worker actions)",
    "components.py": "stage 3 (supervisor)",
    "github_network.py": "stage 6 (github client)",
    "install_method.py": "stage 6 (install)",
    "linux_install.py": "stage 6 (install)",
    "mods.py": "stage 6 (mods)",
    "platform_compat.py": "stage 3 (platform paths)",
    "privileged_daemon.py": "stage 4 (privileged helper)",
    "process_compat.py": "stage 3 (platform)",
    "rust_sidecar.py": "stage 3 (sidecar transport)",
    "runtime_updates.py": "stage 6 (updates)",
    "settings.py": "stage 3 (settings migrations)",
    "update_guard.py": "stage 6 (updates)",
    "updates.py": "stage 6 (updates)",
    "vpn_detector.py": "stage 3 (windows platform)",
    "win_update_launch.py": "stage 6 (updates)",
    "zapret_probes.py": "stage 7 (no fallback)",
    "zapret_runtime.py": "stage 6 (runtime)",
    "tg_proxy_tuner.py": "stage 2 (autotune probes)",
}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                for forbidden in FORBIDDEN:
                    if name == forbidden or name.startswith(forbidden + "."):
                        found.add(forbidden)
        elif isinstance(node, ast.ImportFrom) and node.module:
            name = node.module
            for forbidden in FORBIDDEN:
                if name == forbidden or name.startswith(forbidden + "."):
                    found.add(forbidden)
    return found


def _scan() -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for path in sorted((SRC / "zapret_zen" / "services").glob("*.py")):
        imports = _imports(path)
        if imports:
            result[path.name] = imports
    return result


class PythonLayerGuardTests(unittest.TestCase):
    def test_no_new_business_logic_imports(self) -> None:
        actual = _scan()
        added = {
            name: sorted(imports - ALLOWLIST.get(name, set()))
            for name, imports in actual.items()
            if imports - ALLOWLIST.get(name, set())
        }
        if added:
            details = "\n".join(
                f"  {name}: {', '.join(imports)}"
                for name, imports in sorted(added.items())
            )
            self.fail(
                "Business logic leaked into the Python service layer.\n"
                "Move it to Rust (zen-core / zen-platform / zen-supervisor) or, "
                "for a staged migration, extend ALLOWLIST with a STAGE note:\n"
                f"{details}"
            )

    def test_allowlist_does_not_keep_removed_imports(self) -> None:
        actual = _scan()
        stale = {
            name: sorted(imports - actual.get(name, set()))
            for name, imports in ALLOWLIST.items()
            if imports - actual.get(name, set())
        }
        if stale:
            details = "\n".join(
                f"  {name}: {', '.join(imports)} ({STAGE.get(name, 'unknown stage')})"
                for name, imports in sorted(stale.items())
            )
            self.fail(
                "ALLOWLIST is stale: the following imports were already removed.\n"
                "Delete those entries so the ratchet keeps tightening:\n"
                f"{details}"
            )

    def test_removed_worker_modules_stay_removed(self) -> None:
        package = SRC / "zapret_zen"
        for name in ("workers.py", "worker_entry.py", "cli_args.py"):
            with self.subTest(name=name):
                self.assertFalse((package / name).exists())

    def test_services_do_not_reference_the_python_worker(self) -> None:
        offenders: list[str] = []
        for path in (SRC / "zapret_zen").rglob("*.py"):
            text = path.read_text(encoding="utf-8-sig")
            for needle in ("zapret_zen.worker_entry", "zapret_zen.workers"):
                if needle in text:
                    offenders.append(f"{path.relative_to(REPO_ROOT)}: {needle}")
        self.assertEqual(offenders, [])

    def test_pure_modules_have_no_os_imports(self) -> None:
        for name in ("smart_autoselect.py", "core_bridge.py", "files.py"):
            path = SRC / "zapret_zen" / "services" / name
            if not path.exists():
                continue
            with self.subTest(name=name):
                self.assertEqual(_imports(path), set(), name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
