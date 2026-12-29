"""Smoke tests for the Rust privileged helper.

The rule rendering, argument-file expansion and port parsing are covered by
`cargo test -p zen-privileged`. This module checks the built binary and the
packaging contract: the polkit path, the absence of the old Python helper, and
the `self-test` handshake used by CI and the release scripts.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from unittest import mock
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
HELPER = REPO_ROOT / "core-rs" / "target" / "release" / "zapret-zen-privileged"
POLICY = REPO_ROOT / "packaging" / "linux" / "org.zapretzen.policy"
PYTHON_HELPER = REPO_ROOT / "packaging" / "linux" / "zapret-zen-privileged"

LINUX_ONLY = unittest.skipUnless(
    sys.platform.startswith("linux"), "the privileged helper is Linux-only"
)


@LINUX_ONLY
@unittest.skipUnless(HELPER.is_file(), "build with: cargo build --release -p zen-privileged")
class HelperBinaryTests(unittest.TestCase):
    def test_self_test_reports_the_capture_contract(self) -> None:
        result = subprocess.run(
            [str(HELPER), "self-test"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["table"], "zapret_zen")
        self.assertTrue(payload["queue_rule"])
        self.assertTrue(payload["full_flow_switch"])

    def test_unknown_subcommand_is_rejected_before_root(self) -> None:
        result = subprocess.run(
            [str(HELPER), "definitely-not-a-command"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown subcommand", result.stderr)


class PackagingContractTests(unittest.TestCase):
    def test_polkit_points_at_the_installed_helper(self) -> None:
        policy = POLICY.read_text(encoding="utf-8")
        self.assertIn(
            "<annotate key=\"org.freedesktop.policykit.exec.path\">"
            "/usr/libexec/zapret-zen/zapret-zen-privileged</annotate>",
            policy,
        )

    def test_polkit_rule_matches_the_installed_helper_only(self) -> None:
        rules = (REPO_ROOT / "packaging" / "linux" / "49-zapret-zen.rules").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            '/usr/libexec/zapret-zen/zapret-zen-privileged', rules
        )
        self.assertIn('isInGroup("wheel")', rules)
        self.assertIn('isInGroup("sudo")', rules)

    def test_python_helper_is_gone(self) -> None:
        self.assertFalse(PYTHON_HELPER.exists(), "the Python helper must stay removed")

    def test_appimage_startup_never_runs_pkexec(self) -> None:
        script = (REPO_ROOT / "scripts" / "package_linux.py").read_text(encoding="utf-8")
        apprun = script.split('APP_RUN_SCRIPT = """', 1)[1].split('"""', 1)[0]
        self.assertNotIn("pkexec", apprun)
        self.assertNotIn("install_appimage_helper", apprun)
        self.assertIn("ZAPRET_ZEN_APPIMAGE=1", apprun)

    def test_appimage_helper_installation_is_lazy_and_reports_errors(self) -> None:
        compat = (
            REPO_ROOT / "src" / "zapret_zen" / "services" / "platform_compat.py"
        ).read_text(encoding="utf-8")
        self.assertIn("def install_appimage_helper()", compat)
        self.assertIn("last_helper_error()", compat)
        self.assertIn("APPIMAGE_HELPER_PATH", compat)
        daemon = (
            REPO_ROOT / "src" / "zapret_zen" / "services" / "privileged_daemon.py"
        ).read_text(encoding="utf-8")
        self.assertIn("install_appimage_helper()", daemon)

    def test_appimage_apprun_adds_sbin_to_path_for_firewall_tools(self) -> None:
        script = (REPO_ROOT / "scripts" / "package_linux.py").read_text(encoding="utf-8")
        apprun = script.split('APP_RUN_SCRIPT = """', 1)[1].split('"""', 1)[0]
        self.assertIn(":/usr/local/sbin:/usr/sbin:/sbin", apprun)

    def test_appimage_polkit_rule_accepts_var_opt_canonical_path(self) -> None:
        script = (REPO_ROOT / "scripts" / "package_linux.py").read_text(encoding="utf-8")
        self.assertIn('APPIMAGE_HELPER_PATH.replace("/opt/", "/var/opt/", 1)', script)

    def test_polkit_rule_allows_local_sessions_without_active_check(self) -> None:
        rules = (REPO_ROOT / "packaging" / "linux" / "49-zapret-zen.rules").read_text(
            encoding="utf-8"
        )
        self.assertIn("if (!subject.local)", rules)
        self.assertNotIn("!subject.active", rules)

    def test_x86_64_baseline_is_enforced_for_release_binaries(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "package_linux", REPO_ROOT / "scripts" / "package_linux.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(
            module._isa_needed_levels(
                "  Свойства: x86 ISA needed: x86-64-baseline, x86-64-v2, x86-64-v3\n"
            ),
            {"x86-64-baseline", "x86-64-v2", "x86-64-v3"},
        )
        self.assertEqual(
            module._isa_needed_levels("  x86 ISA needed: x86-64-baseline\n"),
            {"x86-64-baseline"},
        )
        bundle = (REPO_ROOT / "scripts" / "build_linux_bundle.sh").read_text(encoding="utf-8")
        self.assertIn("-C target-cpu=x86-64", bundle)
        nfq = (REPO_ROOT / "scripts" / "build_nfqws2.sh").read_text(encoding="utf-8")
        self.assertIn("-march=x86-64 -mtune=generic", nfq)
        package = (REPO_ROOT / "scripts" / "package_linux.py").read_text(encoding="utf-8")
        self.assertIn("_verify_x86_isa_baseline", package)

    def test_packaging_scripts_install_the_rust_binary(self) -> None:
        bundle = (REPO_ROOT / "scripts" / "build_linux_bundle.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("cargo build --release -p zen-privileged", bundle)
        self.assertIn('install -m 0755 "$HELPER" "$DIST/libexec/zapret-zen-privileged"', bundle)
        source_pkgbuild = (
            REPO_ROOT / "packaging" / "aur" / "zapret-zen-source" / "PKGBUILD"
        ).read_text(encoding="utf-8")
        self.assertIn("cargo build --release -p zen-privileged", source_pkgbuild)
        self.assertIn(
            "core-rs/target/release/zapret-zen-privileged", source_pkgbuild
        )


class DevHelperDiscoveryTests(unittest.TestCase):
    """The helper is found in both native and target-triple cargo layouts."""

    def test_dev_candidates_follow_the_host_architecture(self) -> None:
        sys.path.insert(0, str(REPO_ROOT / "src"))
        from zapret_zen.services import platform_compat

        with mock.patch(
            "zapret_zen.services.platform_compat.platform.machine",
            return_value="aarch64",
        ):
            candidates = platform_compat._dev_helper_candidates(REPO_ROOT)
        self.assertIn(
            REPO_ROOT
            / "core-rs"
            / "target"
            / "aarch64-unknown-linux-gnu"
            / "release"
            / "zapret-zen-privileged",
            candidates,
        )
        self.assertIn(
            REPO_ROOT / "core-rs" / "target" / "release" / "zapret-zen-privileged",
            candidates,
        )

        with mock.patch(
            "zapret_zen.services.platform_compat.platform.machine",
            return_value="amd64",
        ):
            candidates = platform_compat._dev_helper_candidates(REPO_ROOT)
        self.assertIn(
            REPO_ROOT
            / "core-rs"
            / "target"
            / "x86_64-unknown-linux-gnu"
            / "release"
            / "zapret-zen-privileged",
            candidates,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)


@unittest.skipUnless(
    sys.platform.startswith("linux"), "pkexec helper trust is Linux-only"
)
class PrivilegedHelperTrustTests(unittest.TestCase):
    """pkexec must never be pointed at a user-writable helper (Linuxbrew etc.)."""

    def test_user_writable_helper_is_rejected(self) -> None:
        import tempfile

        sys.path.insert(0, str(REPO_ROOT / "src"))
        from zapret_zen.services import platform_compat

        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp) / "zapret-zen-privileged"
            helper.write_bytes(b"#!/bin/sh\n")
            helper.chmod(0o755)
            self.assertFalse(platform_compat.is_trusted_privileged_helper(helper))

    def test_linuxbrew_cellar_helper_is_not_selected(self) -> None:
        import tempfile

        sys.path.insert(0, str(REPO_ROOT / "src"))
        from zapret_zen import runtime_env
        from zapret_zen.runtime_env import homebrew_cellar_info, homebrew_stable_path
        from zapret_zen.services import platform_compat

        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp).resolve() / "homebrew"
            keg = prefix / "Cellar" / "zapret-zen" / "3.1.0"
            libexec = keg / "libexec"
            libexec.mkdir(parents=True)
            helper = libexec / "zapret-zen-privileged"
            helper.write_bytes(b"#!/bin/sh\n")
            helper.chmod(0o755)
            self.assertEqual(
                homebrew_cellar_info(helper),
                (prefix, "zapret-zen", "3.1.0", "libexec/zapret-zen-privileged"),
            )
            opt = prefix / "opt" / "zapret-zen"
            opt.parent.mkdir(parents=True)
            opt.symlink_to(keg)
            self.assertEqual(
                homebrew_stable_path(helper),
                opt / "libexec" / "zapret-zen-privileged",
            )
            with mock.patch.dict(
                os.environ, {platform_compat.HELPER_ENV: "", "PATH": ""}
            ):
                with mock.patch.object(
                    runtime_env, "is_packaged_runtime", return_value=True
                ), mock.patch.object(
                    runtime_env, "is_appimage", return_value=False
                ), mock.patch.object(
                    runtime_env, "packaged_install_root", return_value=keg
                ), mock.patch.object(
                    platform_compat, "HELPER_INSTALL_PATHS", ()
                ), mock.patch.object(
                    platform_compat, "_dev_helper_candidates", return_value=[]
                ), mock.patch.object(
                    platform_compat.shutil, "which", return_value=None
                ):
                    self.assertIsNone(platform_compat.find_privileged_helper())


class WorkerLifetimeContractTests(unittest.TestCase):
    """The worker outlives the GUI so pkexec is not asked on every launch."""

    def setUp(self) -> None:
        sys.path.insert(0, str(REPO_ROOT / "src"))
        from zapret_zen.services import privileged_daemon

        self.daemon = privileged_daemon

    def test_launch_keeps_the_worker_between_gui_runs(self) -> None:
        import os

        with mock.patch.object(self.daemon.platform, "is_privileged", return_value=True):
            command = self.daemon._launch_command(Path("/opt/zapret-zen"), 1000, os.getpid())
        self.assertIn("--parent-pid", command)
        self.assertEqual(command[command.index("--parent-pid") + 1], str(os.getpid()))
        self.assertIn("--idle-timeout", command)
        self.assertGreater(int(command[command.index("--idle-timeout") + 1]), 0)

    def test_idle_timeout_can_be_disabled_from_the_environment(self) -> None:
        import os

        with mock.patch.object(self.daemon.platform, "is_privileged", return_value=True):
            with mock.patch.dict(os.environ, {"ZAPRET_ZEN_PRIV_IDLE_TIMEOUT": "0"}):
                command = self.daemon._launch_command(Path("/opt/zapret-zen"), 1000, 0)
        self.assertEqual(command[command.index("--idle-timeout") + 1], "0")
