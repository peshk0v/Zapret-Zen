"""Smoke tests for the native `zapret_zen_core` module.

The module is optional during the migration: if it is not built yet, the parity
tests are skipped instead of failing the suite. The bridge tests at the bottom
run in both cases and verify that `core_bridge` degrades gracefully.

Build it first, either with the helper script:

    powershell -File scripts\\build_rust_core.ps1

or with maturin:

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

import copy
import dataclasses
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

try:
    import zapret_zen_core  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - depends on the local build
    zapret_zen_core = None


def _python_default_settings() -> dict[str, Any]:
    from zapret_zen.domain.models import AppSettings

    values: dict[str, Any] = {}
    for item in dataclasses.fields(AppSettings):
        if item.default is not dataclasses.MISSING:
            values[item.name] = copy.deepcopy(item.default)
        elif item.default_factory is not dataclasses.MISSING:
            values[item.name] = copy.deepcopy(item.default_factory())
    return values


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

    def test_strategy_parser_matches_python_on_continuations(self) -> None:
        from zapret_zen.services.strategy_parser import parse_strategy_text

        text = (
            "@echo off\n"
            ":: comment\n"
            '"%BIN%winws2.exe" --filter-tcp=443 ^\n'
            "  --dpi-desync=split2 ^\n"
            "  --wf-udp-out=443-500\n"
        )
        variables = {"%BIN%": "C:\\bin\\"}
        python_result = parse_strategy_text(text, variables)
        self.assertIsNotNone(python_result)
        self.assertEqual(
            zapret_zen_core.parse_strategy(text, variables), python_result.argv
        )

    def test_strategy_parser_returns_none_without_winws(self) -> None:
        self.assertIsNone(zapret_zen_core.parse_strategy("@echo off\necho hi\n", {}))

    def test_list_merge_matches_python(self) -> None:
        from zapret_zen.services.zapret_runtime import ZapretRuntimeBuilder

        existing = ["keep.me", "shared.me"]
        incoming = ["shared.me", "new.me"]

        class _Builder(ZapretRuntimeBuilder):
            def __init__(self) -> None:  # skip storage wiring
                pass

        with tempfile.TemporaryDirectory() as tmp:
            lists_dir = Path(tmp)
            python_merged = _Builder()._merge_with_conflict_resolution(
                lists_dir, "list-general.txt", existing, incoming
            )
            self.assertEqual(
                zapret_zen_core.merge_lists(
                    "list-general.txt", existing, incoming, []
                ),
                python_merged,
            )

            (lists_dir / "list-exclude.txt").write_text(
                "new.me\n", encoding="utf-8"
            )
            python_merged = _Builder()._merge_with_conflict_resolution(
                lists_dir, "list-general.txt", existing, incoming
            )
            self.assertEqual(
                zapret_zen_core.merge_lists(
                    "list-general.txt", existing, incoming, ["new.me"]
                ),
                python_merged,
            )

        self.assertEqual(
            zapret_zen_core.merge_lists(
                "list-general.txt", existing, incoming, ["new.me"]
            ),
            ["keep.me", "shared.me"],
        )

    def test_list_merge_is_unchanged_for_unknown_lists(self) -> None:
        rust_merged = zapret_zen_core.merge_lists(
            "list-google.txt", ["a"], ["a", "b"], ["a", "b"]
        )
        self.assertEqual(rust_merged, ["a", "b"])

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

    def test_port_ranges_match_python(self) -> None:
        from zapret_zen.services.components import ProcessManager

        class _Manager(ProcessManager):
            def __init__(self) -> None:  # only pure helpers are used
                pass

        manager = _Manager()
        ranges = manager._parse_port_ranges("443,1000-1010")
        excluded = manager._parse_port_ranges("1005-1006")
        self.assertEqual(
            zapret_zen_core.subtract_port_ranges("443,1000-1010", "1005-1006"),
            manager._format_port_ranges(
                manager._subtract_port_ranges(ranges, excluded)
            ),
        )

        command = [
            "--filter-tcp=443",
            "--wf-udp-out=443-500",
            "--filter-udp=1000,2000-2010",
            "--dpi-desync=split2",
        ]
        excluded_udp = manager._parse_port_ranges("443, 2005-2007")
        self.assertEqual(
            zapret_zen_core.exclude_udp_ports(command, "443, 2005-2007"),
            manager._exclude_udp_ports_from_command(command, excluded_udp),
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

    def test_ip_normalization_matches_python(self) -> None:
        from zapret_zen.services.files import FilesManager

        class _Files(FilesManager):
            def __init__(self) -> None:  # skip storage wiring
                pass

        for value in ("localhost", " 10.0.0.0/8 ", "garbage!", "::1"):
            self.assertEqual(
                zapret_zen_core.normalize_ip(value),
                _Files()._normalize_ip(value),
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
        self.assertEqual(payload, _python_default_settings())

    def test_action_source_matches_python(self) -> None:
        from zapret_zen.services.backend_worker import _action_error_source

        for action in (
            "start_component",
            "run_general_diagnostics",
            "toggle_mod",
            "apply_settings",
            "write_file_text",
            "run_tg_proxy_tuning",
            "start_tg_ws_proxy",
            "rebuild_merge_runtime",
            "load_startup_snapshot",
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


class CoreBridgeDefaultTests(unittest.TestCase):
    def test_packaged_default_and_python_override(self) -> None:
        from zapret_zen import runtime_env
        from zapret_zen.services import core_bridge

        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop(core_bridge.ENV_FLAG, None)
            with mock.patch.object(core_bridge, "available", return_value=True):
                with mock.patch.object(runtime_env, "is_packaged_runtime", return_value=True):
                    self.assertTrue(core_bridge.enabled())
                with mock.patch.object(runtime_env, "is_packaged_runtime", return_value=False):
                    self.assertFalse(core_bridge.enabled())
                os.environ[core_bridge.ENV_FLAG] = "python"
                with mock.patch.object(runtime_env, "is_packaged_runtime", return_value=True):
                    self.assertFalse(core_bridge.enabled())


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class CoreBridgeTests(unittest.TestCase):
    def test_bridge_reports_built_module(self) -> None:
        from zapret_zen.services import core_bridge

        self.assertTrue(core_bridge.available())
        self.assertEqual(core_bridge.version(), zapret_zen_core.__version__)

    def test_bridge_uses_rust_only_with_the_flag(self) -> None:
        from zapret_zen.services import core_bridge

        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop(core_bridge.ENV_FLAG, None)
            self.assertFalse(core_bridge.enabled())
            self.assertIsNone(core_bridge.normalize_domain("Example.COM"))
            self.assertIsNone(core_bridge.parse_strategy("winws2.exe --new", {}))

            os.environ[core_bridge.ENV_FLAG] = "rust"
            self.assertTrue(core_bridge.enabled())
            self.assertEqual(core_bridge.normalize_domain("Example.COM"), "example.com")
            self.assertEqual(core_bridge.parse_strategy("winws2.exe --new", {}), ["--new"])

    def test_bridge_defaults_to_rust_in_a_packaged_build(self) -> None:
        from zapret_zen import runtime_env
        from zapret_zen.services import core_bridge

        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop(core_bridge.ENV_FLAG, None)
            with mock.patch.object(runtime_env, "is_packaged_runtime", return_value=True):
                self.assertTrue(core_bridge.enabled())
            with mock.patch.object(runtime_env, "is_packaged_runtime", return_value=False):
                self.assertFalse(core_bridge.enabled())

            os.environ[core_bridge.ENV_FLAG] = "python"
            with mock.patch.object(runtime_env, "is_packaged_runtime", return_value=True):
                self.assertFalse(core_bridge.enabled())

    def test_bridge_matches_python_when_enabled(self) -> None:
        from zapret_zen.services import core_bridge
        from zapret_zen.services.files import FilesManager
        from zapret_zen.services.strategy_parser import parse_strategy_text

        class _Files(FilesManager):
            def __init__(self) -> None:  # skip storage wiring
                pass

        text = '"%BIN%winws2.exe" --filter-tcp=443 --dpi-desync=split2\n'
        variables = {"%BIN%": "C:\\bin\\"}
        with mock.patch.dict(os.environ, {core_bridge.ENV_FLAG: "rust"}):
            self.assertEqual(
                core_bridge.parse_strategy(text, variables),
                parse_strategy_text(text, variables).argv,
            )
            self.assertEqual(
                core_bridge.normalize_domain("HTTPS://WWW.Example.COM/x"),
                _Files()._normalize_domain("HTTPS://WWW.Example.COM/x"),
            )
            python_defaults = _python_default_settings()
            self.assertEqual(set(core_bridge.default_settings()), set(python_defaults))

    def test_bridge_merge_and_hosts_match_module(self) -> None:
        from zapret_zen.services import core_bridge

        with mock.patch.dict(os.environ, {core_bridge.ENV_FLAG: "rust"}):
            self.assertEqual(
                core_bridge.merge_lists("list-general.txt", ["a"], ["b"], []),
                zapret_zen_core.merge_lists("list-general.txt", ["a"], ["b"], []),
            )
            self.assertEqual(
                core_bridge.action_source("toggle_mod"),
                zapret_zen_core.action_source("toggle_mod"),
            )
            self.assertEqual(
                core_bridge.exclude_udp_ports(["--wf-udp=443"], "443"),
                zapret_zen_core.exclude_udp_ports(["--wf-udp=443"], "443"),
            )

    def test_bridge_default_settings_matches_module(self) -> None:
        from zapret_zen.services import core_bridge

        with mock.patch.dict(os.environ, {core_bridge.ENV_FLAG: "rust"}):
            self.assertEqual(
                core_bridge.default_settings(),
                json.loads(zapret_zen_core.default_settings_json()),
            )


class CoreBridgeFallbackTests(unittest.TestCase):
    """The bridge must stay importable when the native module is missing."""

    def setUp(self) -> None:
        from zapret_zen.services import core_bridge

        self.bridge = core_bridge

    def _without_module(self):
        return (
            mock.patch.object(self.bridge, "_resolved", True),
            mock.patch.object(self.bridge, "_module", None),
        )

    def test_unavailable_module_is_reported_without_import_error(self) -> None:
        resolved, module = self._without_module()
        with resolved, module:
            self.assertFalse(self.bridge.available())
            self.assertIsNone(self.bridge.version())
            self.assertFalse(self.bridge.enabled())
            self.assertIsNone(self.bridge.normalize_domain("Example.COM"))
            self.assertIsNone(self.bridge.merge_lists("list-general.txt", ["a"], ["b"]))
            self.assertIsNone(self.bridge.exclude_udp_ports(["--wf-udp=443"], "443"))

    def test_wrappers_call_the_given_fallback(self) -> None:
        resolved, module = self._without_module()
        with resolved, module:
            self.assertEqual(
                self.bridge.parse_strategy(
                    "winws2.exe --new", {}, fallback=lambda: ["from-python"]
                ),
                ["from-python"],
            )
            self.assertEqual(
                self.bridge.action_source("toggle_mod", fallback=lambda: "mods"),
                "mods",
            )

    def test_default_settings_fall_back_to_python_dataclass(self) -> None:
        from zapret_zen.domain.models import AppSettings

        resolved, module = self._without_module()
        with resolved, module:
            values = self.bridge.default_settings()
        self.assertEqual(set(values), set(AppSettings.__dataclass_fields__))
        self.assertEqual(values["tg_proxy_port"], 1443)
        self.assertEqual(values["youtube_ws_mode"], "ws-disorder")


class CoreBridgeEnabledFlagTests(unittest.TestCase):
    """``enabled()`` must treat any non-``rust`` flag value as off."""

    def setUp(self) -> None:
        from zapret_zen.services import core_bridge

        self.bridge = core_bridge

    def test_explicit_python_flag_is_off(self) -> None:
        with mock.patch.dict(os.environ, {self.bridge.ENV_FLAG: "python"}):
            self.assertFalse(self.bridge.enabled())

    def test_unset_and_blank_and_other_values_are_off(self) -> None:
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop(self.bridge.ENV_FLAG, None)
            self.assertFalse(self.bridge.enabled())
            os.environ[self.bridge.ENV_FLAG] = ""
            self.assertFalse(self.bridge.enabled())
            os.environ[self.bridge.ENV_FLAG] = "rust-plus"
            self.assertFalse(self.bridge.enabled())


class CoreBridgeDomainFallbackTests(unittest.TestCase):
    """The stage-8/9 domain wrappers degrade with the native module missing."""

    def setUp(self) -> None:
        from zapret_zen.services import core_bridge

        self.bridge = core_bridge

    def _without_module(self):
        return (
            mock.patch.object(self.bridge, "_resolved", True),
            mock.patch.object(self.bridge, "_module", None),
        )

    def test_domain_wrappers_return_none_without_the_module(self) -> None:
        resolved, module = self._without_module()
        with resolved, module:
            self.assertIsNone(self.bridge.tg_proxy_argv_json('{"tg_proxy_port":1443}'))
            self.assertIsNone(self.bridge.tg_proxy_connect_links("127.0.0.1", 1443, "abc"))
            self.assertIsNone(self.bridge.tg_proxy_normalize_secret("dd0011"))
            self.assertIsNone(self.bridge.diagnostics_aggregate_json("[]"))
            self.assertIsNone(self.bridge.diagnostics_build_result("{}", "[]", "ws-disorder"))
            self.assertIsNone(self.bridge.compare_versions("1.2.3", "1.10.0"))
            self.assertIsNone(self.bridge.autotune_decide_json("[]", "[]"))
            self.assertIsNone(self.bridge.mods_normalize_index_json("{}"))
            self.assertIsNone(self.bridge.mods_validate_relative_path("general.bat"))
            self.assertIsNone(self.bridge.update_version_key("1.2.3"))
            self.assertIsNone(self.bridge.normalize_release_entries_json("{}"))
            self.assertIsNone(self.bridge.check_updates_rows_json("1.0.0", "{}"))

    def test_domain_wrappers_call_the_given_fallback(self) -> None:
        resolved, module = self._without_module()
        with resolved, module:
            self.assertEqual(
                self.bridge.tg_proxy_connect_links("h", 1, "s", fallback=lambda: ["py"]),
                ["py"],
            )
            self.assertEqual(self.bridge.compare_versions("1", "2", fallback=lambda: -1), -1)
            self.assertTrue(
                self.bridge.mods_validate_relative_path("x", fallback=lambda: True)
            )


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class CoreBridgeDomainParityTests(unittest.TestCase):
    """When the native module is present, the wrappers just delegate."""

    def setUp(self) -> None:
        from zapret_zen.services import core_bridge

        self.bridge = core_bridge

    def test_domain_wrappers_match_the_module(self) -> None:
        with mock.patch.dict(os.environ, {self.bridge.ENV_FLAG: "rust"}):
            self.assertEqual(
                self.bridge.tg_proxy_connect_links("127.0.0.1", 1443, "abc"),
                list(zapret_zen_core.tg_proxy_connect_links("127.0.0.1", 1443, "abc")),
            )
            secret, warning = self.bridge.tg_proxy_normalize_secret("dd0011223344")
            rust_secret, rust_warning = zapret_zen_core.tg_proxy_normalize_secret(
                "dd0011223344"
            )
            self.assertEqual(secret, rust_secret)
            self.assertEqual(warning, rust_warning)
            self.assertEqual(
                self.bridge.compare_versions("1.2.3", "1.10.0"),
                zapret_zen_core.compare_versions("1.2.3", "1.10.0"),
            )
            self.assertEqual(
                self.bridge.update_version_key("1.2.3"),
                list(zapret_zen_core.update_version_key("1.2.3")),
            )
            self.assertTrue(self.bridge.mods_validate_relative_path("general.bat"))
            self.assertFalse(self.bridge.mods_validate_relative_path("../escape.bat"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
