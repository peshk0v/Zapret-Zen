"""Smoke tests for the native `zapret_zen_core` module.

The module is optional during the migration: if it is not built yet, the tests
are skipped instead of failing the suite.

Build it first, either with maturin:

    .venv\\Scripts\\pip install maturin
    .venv\\Scripts\\maturin develop --release --manifest-path core-rs/crates/zen-py/Cargo.toml

or manually (no extra tools required):

    cd core-rs
    cargo build -p zapret-zen-core-py --features extension-module
    copy target\\debug\\zapret_zen_core.dll .venv\\Lib\\site-packages\\zapret_zen_core.pyd

Run:

    .venv\\Scripts\\python.exe tests\\test_rust_core.py
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

try:
    import zapret_zen_core  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - depends on the local build
    zapret_zen_core = None


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class RustCoreParityTests(unittest.TestCase):
    def test_version_is_reported(self) -> None:
        self.assertTrue(zapret_zen_core.__version__)
        self.assertEqual(zapret_zen_core.PROTOCOL_VERSION, 1)

    def test_strategy_parser_matches_python(self) -> None:
        from zapret_zen.services.strategy_parser import parse_strategy_text

        text = (
            '@echo off\n'
            'set "LOCAL_VERSION=2.1"\n'
            '"%BIN%winws2.exe" --filter-tcp=443 --dpi-desync=split2 '
            '--hostlist="%LISTS%list-general.txt"\n'
        )
        variables = {
            "%BIN%": "C:\\zapret\\bin\\",
            "%LISTS%": "C:\\zapret\\lists\\",
        }
        python_result = parse_strategy_text(text, variables)
        rust_argv = zapret_zen_core.parse_strategy(text, variables)

        self.assertIsNotNone(python_result)
        self.assertEqual(python_result.argv, rust_argv)

    def test_strategy_parser_returns_none_without_winws(self) -> None:
        self.assertIsNone(zapret_zen_core.parse_strategy("@echo off\necho hi\n", {}))

    def test_list_merge_matches_python(self) -> None:
        from zapret_zen.services.zapret_runtime import ZapretRuntimeBuilder

        existing = ["keep.me", "shared.me"]
        incoming = ["shared.me", "new.me"]
        opposite = ["new.me"]

        class _Builder(ZapretRuntimeBuilder):
            def __init__(self) -> None:  # skip storage wiring
                pass

        python_merged = _Builder()._merge_with_conflict_resolution(
            Path("lists"), "list-general.txt", existing, incoming
        )
        # The Python helper reads the opposite file from disk; the equivalent
        # in-memory call is what the Rust core exposes.
        rust_merged = zapret_zen_core.merge_lists(
            "list-general.txt", existing, incoming, []
        )
        self.assertEqual(rust_merged, python_merged)
        self.assertEqual(
            zapret_zen_core.merge_lists("list-general.txt", existing, incoming, opposite),
            ["keep.me", "shared.me"],
        )

    def test_port_range_arithmetic(self) -> None:
        self.assertEqual(
            zapret_zen_core.subtract_port_ranges("443,1000-1010", "1005-1006"),
            "443,1000-1004,1007-1010",
        )
        self.assertEqual(
            zapret_zen_core.exclude_udp_ports(
                ["--filter-tcp=443", "--wf-udp=443"], "443"
            ),
            ["--filter-tcp=443", "--wf-udp=12"],
        )

    def test_domain_normalization_matches_python(self) -> None:
        from zapret_zen.services.files import FilesManager

        class _Files(FilesManager):
            def __init__(self) -> None:  # skip storage wiring
                pass

        for value in ("HTTPS://WWW.Example.COM/x?y=1", "...sub.example.org", "bad domain"):
            self.assertEqual(
                zapret_zen_core.normalize_domain(value),
                _Files()._normalize_domain(value),
                value,
            )

    def test_settings_defaults_cover_python_fields(self) -> None:
        from zapret_zen.domain.models import AppSettings

        rust_keys = set(zapret_zen_core.known_settings_keys())
        python_keys = set(AppSettings.__dataclass_fields__)
        self.assertEqual(rust_keys, python_keys)

        payload = json.loads(zapret_zen_core.default_settings_json())
        self.assertEqual(payload["tg_proxy_port"], 1443)
        self.assertEqual(payload["youtube_ws_mode"], "ws-disorder")

    def test_action_source_matches_python(self) -> None:
        from zapret_zen.services.backend_worker import _action_error_source

        for action in (
            "start_component",
            "run_general_diagnostics",
            "toggle_mod",
            "apply_settings",
            "write_file_text",
            "run_tg_proxy_tuning",
        ):
            self.assertEqual(
                zapret_zen_core.action_source(action),
                _action_error_source(action),
                action,
            )

    def test_hosts_block_roundtrip(self) -> None:
        original = "127.0.0.1 localhost\n"
        applied = zapret_zen_core.apply_hosts_block(original, ["1.2.3.4 example.com"])
        self.assertIn("# === Zapret Zen START ===", applied)
        self.assertIn("1.2.3.4 example.com", applied)
        reverted = zapret_zen_core.apply_hosts_block(applied, [])
        self.assertNotIn("# === Zapret Zen START ===", reverted)
        self.assertIn("127.0.0.1 localhost", reverted)


if __name__ == "__main__":
    unittest.main(verbosity=2)
