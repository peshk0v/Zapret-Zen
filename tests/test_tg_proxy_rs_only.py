"""Migration stage 5: only ``tg-ws-proxy-rs`` may run the proxy.

The Python port (`zapret_zen.workers`, `worker_entry`, `cli_args`) is removed
from the active path. These checks are source-level guards so a future edit
cannot quietly reintroduce it.
"""

from __future__ import annotations

import inspect
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
sys.path.insert(0, str(SRC))

from zapret_zen.services.components import ProcessManager  # noqa: E402
from zapret_zen.services.tg_proxy_manager import TelegramProxyManager  # noqa: E402


class PythonWorkerRemovalTests(unittest.TestCase):
    def test_python_worker_modules_are_gone(self) -> None:
        package = SRC / "zapret_zen"
        for name in ("workers.py", "worker_entry.py", "cli_args.py"):
            with self.subTest(name=name):
                self.assertFalse((package / name).exists(), name)

    def test_components_never_builds_a_python_worker(self) -> None:
        source = (SRC / "zapret_zen" / "services" / "components.py").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("zapret_zen.worker_entry", source)
        self.assertNotIn("_build_worker_command", source)
        self.assertNotIn("run_tg_ws_proxy_worker", source)
        start_source = inspect.getsource(ProcessManager._start_tg_ws_proxy)
        self.assertIn("tg-ws-proxy-rs", start_source)
        self.assertNotIn("worker_entry", start_source)

    def test_proxy_manager_has_no_command_builder(self) -> None:
        self.assertFalse(hasattr(TelegramProxyManager, "build_worker_command"))
        self.assertFalse(hasattr(TelegramProxyManager, "build_worker_env"))

    def test_binary_resolution_prefers_the_runtime_pack(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = root / "runtime" / "tg-ws-proxy"
            runtime.mkdir(parents=True)
            binary = runtime / "tg-ws-proxy-rs"
            binary.write_bytes(b"")
            manager = object.__new__(ProcessManager)
            manager.storage = SimpleNamespace(
                paths=SimpleNamespace(
                    install_root=root,
                    runtime_dir=root / "runtime",
                )
            )
            self.assertEqual(manager._resolve_tg_proxy_rs_binary(), binary)


if __name__ == "__main__":
    unittest.main(verbosity=2)
