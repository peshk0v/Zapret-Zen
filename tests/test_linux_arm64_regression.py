"""Regression tests for the Linux ARM64 CI/CD checklist (Prompt 5).

Covers the behaviours that must stay intact while adding native ARM64 builds:
autostart enable/disable, Linuxbrew/Homebrew installation paths, application
startup without unnecessary privilege escalation, architecture detection and
Rust core initialization.

Tests in ``NativeArm64RuntimeTests`` exercise real AArch64 binaries/artifacts.
On non-ARM64 hosts they are skipped with an explicit ``UNVERIFIED`` reason; they
run and are verified on the native ``ubuntu-24.04-arm`` CI runner. The current
verification status is tracked in the project wiki page ``linux-arm64-audit``.
"""

from __future__ import annotations

import json
import os
import platform
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

LINUX_ONLY = unittest.skipUnless(
    sys.platform.startswith("linux"), "Linux regression checks"
)
IS_NATIVE_LINUX_ARM64 = sys.platform.startswith("linux") and platform.machine().lower() in {
    "aarch64",
    "arm64",
}
UNVERIFIED_ARM64_RUNTIME = (
    "UNVERIFIED: requires native Linux ARM64 (aarch64) runtime; "
    "verified only on the ubuntu-24.04-arm CI runner"
)
requires_native_arm64_runtime = unittest.skipUnless(
    IS_NATIVE_LINUX_ARM64, UNVERIFIED_ARM64_RUNTIME
)


class _StubLogging:
    def log(self, *args, **kwargs) -> None:
        pass


def _elf_machine(path: Path) -> int:
    """Return ELF e_machine without depending on binutils on the runner."""
    data = path.read_bytes()[:20]
    if len(data) < 20 or data[:4] != b"\x7fELF":
        raise AssertionError(f"not an ELF file: {path}")
    endian = "<" if data[5] == 1 else ">"
    return struct.unpack_from(endian + "H", data, 18)[0]


@LINUX_ONLY
class AutostartRegressionTests(unittest.TestCase):
    """Autostart enable/disable on Linux writes and removes the XDG entry."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Path(self.temp.name) / "config"
        self.env = mock.patch.dict(
            os.environ,
            {
                "XDG_CONFIG_HOME": str(self.config),
                "ZAPRET_ZEN_INSTALLED": "",
                "ZAPRET_ZEN_PACKAGE_FORMAT": "",
                "ZAPRET_ZEN_AUR_INSTALL": "",
                "ZAPRET_ZEN_APPIMAGE": "",
                "APPIMAGE": "",
                "ARGV0": "",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        from zapret_zen.services.autostart import AutostartManager

        self.manager = AutostartManager(_StubLogging())  # type: ignore[arg-type]
        self.entry = self.config / "autostart" / "zapret-zen.desktop"

    def test_enable_and_disable_roundtrip(self) -> None:
        self.assertTrue(self.manager.set_enabled(True))
        self.assertTrue(self.entry.is_file())
        body = self.entry.read_text(encoding="utf-8")
        self.assertIn("[Desktop Entry]", body)
        self.assertIn("Exec=", body)
        self.assertIn("--autostart-launch", body)
        self.assertIn("X-GNOME-Autostart-enabled=true", body)
        self.assertNotIn("pkexec", body)
        self.assertNotIn("sudo", body)
        self.assertTrue(self.manager.is_enabled())

        self.assertFalse(self.manager.set_enabled(False))
        self.assertFalse(self.entry.exists())
        self.assertFalse(self.manager.is_enabled())

    def test_disable_removes_a_stale_entry_without_launcher(self) -> None:
        self.entry.parent.mkdir(parents=True, exist_ok=True)
        self.entry.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Exec=/nonexistent/zapret-zen --autostart-launch\n"
            "X-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
        self.assertFalse(self.manager.set_enabled(False))
        self.assertFalse(self.entry.exists())

    def test_installed_and_appimage_commands_never_escalate(self) -> None:
        with mock.patch.dict(os.environ, {"ZAPRET_ZEN_PACKAGE_FORMAT": "deb"}):
            installed_command = self.manager._linux_command()
        self.assertEqual(installed_command, "zapret-zen")
        self.assertNotIn("pkexec", installed_command)
        self.assertNotIn("sudo", installed_command)

        image = Path(self.temp.name) / "Zapret-Zen-aarch64.AppImage"
        image.write_bytes(b"appimage")
        with mock.patch.dict(
            os.environ,
            {
                "ZAPRET_ZEN_APPIMAGE": "1",
                "ZAPRET_ZEN_PACKAGE_FORMAT": "appimage",
                "APPIMAGE": str(image),
            },
        ):
            appimage_command = self.manager._linux_command()
        self.assertEqual(appimage_command, f'"{image}"')
        self.assertNotIn("pkexec", appimage_command)
        self.assertNotIn("sudo", appimage_command)


class HomebrewPathRegressionTests(unittest.TestCase):
    """Homebrew/Linuxbrew paths resolve to stable user-level launchers."""

    def test_cellar_paths_parse_for_linuxbrew_and_homebrew_prefixes(self) -> None:
        from zapret_zen.runtime_env import homebrew_cellar_info, is_homebrew_path

        for literal in (
            "/home/linuxbrew/.linuxbrew/Cellar/zapret-zen/3.1.0/bin/zapret-zen",
            "/opt/homebrew/Cellar/zapret-zen/3.1.0/bin/zapret-zen",
            "/home/user/.linuxbrew/Cellar/zapret-zen/3.1.0/bin/zapret-zen",
        ):
            with self.subTest(path=literal):
                info = homebrew_cellar_info(literal)
                self.assertIsNotNone(info)
                _prefix, formula, version, relative = info
                self.assertEqual(formula, "zapret-zen")
                self.assertEqual(version, "3.1.0")
                self.assertEqual(relative, "bin/zapret-zen")
                self.assertTrue(is_homebrew_path(literal))

    @LINUX_ONLY
    def test_linuxbrew_autostart_targets_the_stable_prefix_as_user(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Resolve so a symlinked temp prefix compares equal to the resolved
            # path returned by homebrew_stable_path().
            prefix = Path(tmp).resolve() / ".linuxbrew"
            keg_bin = prefix / "Cellar" / "zapret-zen" / "3.1.0" / "bin"
            keg_bin.mkdir(parents=True)
            real_exe = keg_bin / "zapret-zen"
            real_exe.write_bytes(b"#!/bin/sh\n")
            real_exe.chmod(0o755)
            opt_bin = prefix / "opt" / "zapret-zen" / "bin"
            opt_bin.mkdir(parents=True)
            stable_exe = opt_bin / "zapret-zen"
            stable_exe.symlink_to(real_exe)

            config = Path(tmp) / "config"
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config)}):
                from zapret_zen.services.autostart import AutostartManager

                manager = AutostartManager(_StubLogging())  # type: ignore[arg-type]
                with mock.patch(
                    "zapret_zen.services.autostart.sys.executable", str(real_exe)
                ):
                    command = manager._linux_command()
            self.assertEqual(command, f'"{stable_exe}"')
            self.assertNotIn("Cellar", command)
            self.assertNotIn("pkexec", command)
            self.assertNotIn("sudo", command)

    def test_linuxbrew_keg_is_managed_on_aarch64_without_elevation(self) -> None:
        from zapret_zen.services import install_method

        with tempfile.TemporaryDirectory() as tmp:
            keg = Path(tmp) / "Cellar" / "zapret-zen" / "3.1.0"
            keg.mkdir(parents=True)
            executable = keg / "zapret-zen"
            executable.write_bytes(b"#!/bin/sh\n")
            with mock.patch.object(
                install_method, "MARKER_DIR", Path(tmp) / "_shared_markers"
            ):
                context = install_method.detect_install_context(
                    install_root=keg,
                    executable=executable,
                    os_name="linux",
                    env={},
                    machine="aarch64",
                    use_native=False,
                )
                self.assertTrue(context.homebrew_managed)
                self.assertTrue(context.managed_by_package_manager)
                self.assertFalse(context.self_update_allowed)
                self.assertFalse(context.requires_elevation)
                self.assertEqual(context.target_arch, "aarch64")

    def test_linuxbrew_beta_uses_beta_launcher_not_stable_bin(self) -> None:
        from zapret_zen.runtime_env import homebrew_stable_path

        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp).resolve() / "linuxbrew"
            (prefix / "bin").mkdir(parents=True)
            (prefix / "opt").mkdir(parents=True)
            for formula, version in (("zapret-zen", "3.2"), ("zapret-zen-beta", "3.2b2")):
                keg = prefix / "Cellar" / formula / version
                (keg / "bin").mkdir(parents=True)
                (keg / "libexec").mkdir(parents=True)
                wrapper = keg / "bin" / formula
                wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
                wrapper.chmod(0o755)
                exe = keg / "libexec" / "zapret-zen"
                exe.write_bytes(b"#!/bin/sh\n")
                exe.chmod(0o755)
                (prefix / "bin" / formula).symlink_to(wrapper)
                (prefix / "opt" / formula).symlink_to(keg)
            beta_exe = (
                prefix / "Cellar" / "zapret-zen-beta" / "3.2b2" / "libexec" / "zapret-zen"
            )
            self.assertEqual(
                homebrew_stable_path(beta_exe),
                prefix / "bin" / "zapret-zen-beta",
            )
            # Stable wrapper remains the target of the stable keg executable.
            stable_exe = prefix / "Cellar" / "zapret-zen" / "3.2" / "libexec" / "zapret-zen"
            self.assertEqual(
                homebrew_stable_path(stable_exe),
                prefix / "bin" / "zapret-zen",
            )

    @LINUX_ONLY
    def test_linuxbrew_desktop_entry_for_beta_syncs_wrapper_icons_and_cleans_stale(self) -> None:
        from zapret_zen.services.desktop_integration import (
            preferred_desktop_id,
            sync_homebrew_desktop_entry,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            prefix = root / "linuxbrew"
            data_home = root / "data"
            apps_dir = data_home / "applications"
            apps_dir.mkdir(parents=True)
            keg = prefix / "Cellar" / "zapret-zen-beta" / "3.2b2"
            libexec = keg / "libexec"
            libexec.mkdir(parents=True)
            exe = libexec / "zapret-zen"
            exe.write_bytes(b"#!/bin/sh\n")
            exe.chmod(0o755)
            wrapper = prefix / "bin" / "zapret-zen-beta"
            wrapper.parent.mkdir(parents=True)
            wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
            wrapper.chmod(0o755)
            (prefix / "opt").mkdir(parents=True)
            (prefix / "opt" / "zapret-zen-beta").symlink_to(keg)
            (libexec / "zapret-zen.desktop").write_text(
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=Zapret-Zen\n"
                "Exec=zapret-zen\n"
                "TryExec=zapret-zen\n"
                "Icon=zapret-zen\n"
                "Terminal=false\n",
                encoding="utf-8",
            )
            # Homebrew installs the icon tree into share of the formula keg.
            icon_source = (
                keg / "share" / "zapret-zen-beta" / "icons" / "hicolor" / "256x256" / "apps"
            )
            icon_source.mkdir(parents=True)
            (icon_source / "zapret-zen.png").write_bytes(b"png-icon")
            stale = apps_dir / "zapret-zen.desktop"
            # An old stable shortcut pointing at a removed launcher inside
            # this prefix is stale and must disappear.
            stale.write_text(
                "[Desktop Entry]\n"
                "Type=Application\n"
                f"Exec={prefix}/bin/zapret-zen\n",
                encoding="utf-8",
            )

            self.assertEqual(preferred_desktop_id(exe), "zapret-zen-beta")
            self.assertTrue(
                sync_homebrew_desktop_entry(
                    env={"HOME": str(root), "XDG_DATA_HOME": str(data_home)},
                    executable=exe,
                    install_root=libexec,
                )
            )
            beta_entry = apps_dir / "zapret-zen-beta.desktop"
            self.assertTrue(beta_entry.is_file())
            body = beta_entry.read_text(encoding="utf-8")
            self.assertIn("Name=Zapret-Zen Beta", body)
            self.assertIn(f"Exec=\"{wrapper}\"", body)
            self.assertIn(f"TryExec={wrapper}", body)
            self.assertIn("Icon=zapret-zen", body)
            self.assertFalse(stale.exists())
            self.assertEqual(
                (data_home / "icons" / "hicolor" / "256x256" / "apps" / "zapret-zen.png").read_bytes(),
                b"png-icon",
            )


@LINUX_ONLY
class StartupPrivilegeRegressionTests(unittest.TestCase):
    """Startup must open the GUI as the user and never prompt for root."""

    def test_startup_sources_do_not_escalate_privileges(self) -> None:
        for relative in ("src/zapret_zen/main.py", "src/zapret_zen/bootstrap.py"):
            text = (REPO_ROOT / relative).read_text(encoding="utf-8")
            self.assertNotIn("pkexec", text, relative)
            self.assertNotIn("sudo", text, relative)
            self.assertNotIn("install_appimage_helper", text, relative)

    def test_helper_installation_is_lazy_outside_an_appimage(self) -> None:
        from zapret_zen.services import platform_compat

        with (
            mock.patch.object(platform_compat, "IS_WINDOWS", False),
            mock.patch.object(platform_compat, "IS_LINUX", True),
            mock.patch.object(
                platform_compat, "is_appimage_runtime", return_value=False
            ),
            mock.patch.object(platform_compat.subprocess, "run") as run,
        ):
            self.assertFalse(platform_compat.install_appimage_helper())
        run.assert_not_called()

    def test_installed_appimage_helper_requires_no_subprocess(self) -> None:
        from zapret_zen.services import platform_compat

        with (
            mock.patch.object(platform_compat, "IS_WINDOWS", False),
            mock.patch.object(platform_compat, "IS_LINUX", True),
            mock.patch.object(platform_compat, "is_appimage_runtime", return_value=True),
            mock.patch.object(
                platform_compat, "appimage_helper_installed", return_value=True
            ),
            mock.patch.object(platform_compat.subprocess, "run") as run,
        ):
            self.assertTrue(platform_compat.install_appimage_helper())
        run.assert_not_called()

    def test_missing_helper_does_not_start_pkexec_or_a_worker(self) -> None:
        from zapret_zen.services import platform_compat, privileged_daemon

        with (
            mock.patch.object(privileged_daemon, "ping", return_value=False),
            mock.patch.object(
                platform_compat, "find_privileged_helper", return_value=None
            ),
            mock.patch.object(
                platform_compat, "is_appimage_runtime", return_value=False
            ),
            mock.patch.object(privileged_daemon.subprocess, "Popen") as popen,
        ):
            self.assertFalse(privileged_daemon.ensure_started())
        popen.assert_not_called()

    def test_privileged_process_uses_no_elevation_prefix(self) -> None:
        from zapret_zen.services import platform_compat

        with (
            mock.patch.object(platform_compat, "IS_WINDOWS", False),
            mock.patch.object(platform_compat, "is_privileged", return_value=True),
        ):
            self.assertEqual(platform_compat.elevation_prefix(), [])

    def test_autostart_does_not_spawn_pkexec_without_passwordless_helper(self) -> None:
        from zapret_zen.services import platform_compat, privileged_daemon

        helper = Path("/usr/libexec/zapret-zen/zapret-zen-privileged")
        with (
            mock.patch.object(privileged_daemon, "ping", return_value=False),
            mock.patch.object(
                platform_compat, "find_privileged_helper", return_value=helper
            ),
            mock.patch.object(
                platform_compat,
                "is_appimage_runtime",
                return_value=False,
            ),
            mock.patch.object(
                platform_compat,
                "helper_allows_passwordless_start",
                return_value=False,
            ),
            mock.patch.object(privileged_daemon.subprocess, "Popen") as popen,
        ):
            self.assertFalse(privileged_daemon.ensure_started(allow_prompt=False))
        popen.assert_not_called()

    def test_polkit_rule_rewrite_points_at_packaged_helper_and_canonical_opt(self) -> None:
        from zapret_zen.services import platform_compat

        policy = platform_compat._replace_polkit_helper_path(
            '<annotate key="org.freedesktop.policykit.exec.path">'
            "/usr/libexec/zapret-zen/zapret-zen-privileged</annotate>",
            str(platform_compat.PACKAGED_HELPER_PATH),
        )
        self.assertIn(
            "/opt/zapret-zen-package/libexec/zapret-zen-privileged", policy
        )
        rules = platform_compat._replace_polkit_helper_path(
            'if (action.lookup("program") !== '
            '"/usr/libexec/zapret-zen/zapret-zen-privileged") {\n'
            "  return polkit.Result.YES;\n"
            "}",
            str(platform_compat.PACKAGED_HELPER_PATH),
        )
        self.assertIn("/opt/zapret-zen-package/libexec/zapret-zen-privileged", rules)
        self.assertIn("/var/opt/zapret-zen-package/libexec/zapret-zen-privileged", rules)
        self.assertIn("polkit.Result.YES", rules)

    def test_packaged_helper_install_refuses_outside_packaged_bundle(self) -> None:
        from zapret_zen.services import platform_compat

        with (
            mock.patch.object(platform_compat, "IS_WINDOWS", False),
            mock.patch.object(platform_compat, "IS_LINUX", True),
            mock.patch.object(
                platform_compat, "is_appimage_runtime", return_value=True
            ),
            mock.patch.object(platform_compat.subprocess, "run") as run,
        ):
            self.assertFalse(platform_compat.install_packaged_helper())
        run.assert_not_called()

    def test_installed_packaged_helper_requires_no_pkexec(self) -> None:
        from zapret_zen.services import platform_compat

        with (
            mock.patch.object(platform_compat, "IS_WINDOWS", False),
            mock.patch.object(platform_compat, "IS_LINUX", True),
            mock.patch.object(
                platform_compat, "is_appimage_runtime", return_value=False
            ),
            mock.patch.object(
                platform_compat, "packaged_helper_installed", return_value=True
            ),
            mock.patch.object(platform_compat.subprocess, "run") as run,
        ):
            self.assertTrue(platform_compat.install_packaged_helper())
        run.assert_not_called()


class ArchitectureDetectionRegressionTests(unittest.TestCase):
    """Architecture names, asset selection and dev helper paths stay in sync."""

    def test_install_method_arch_detection_and_asset_names(self) -> None:
        from zapret_zen.services.install_method import (
            InstallMethod,
            asset_matches,
            expected_asset_name,
            target_arch,
        )

        self.assertEqual(target_arch("x86_64"), "x86_64")
        self.assertEqual(target_arch("amd64"), "x86_64")
        self.assertEqual(target_arch("aarch64"), "aarch64")
        self.assertEqual(target_arch("arm64"), "aarch64")

        cases = (
            (InstallMethod.LINUX_DEB, "zapret-zen-v3.2-linux-aarch64.deb"),
            (InstallMethod.LINUX_RPM, "zapret-zen-v3.2-linux-aarch64.rpm"),
            (InstallMethod.LINUX_TAR_GZ, "zapret-zen-v3.2-linux-aarch64.tar.gz"),
            (InstallMethod.LINUX_APPIMAGE, "Zapret-Zen-aarch64.AppImage"),
        )
        for method, asset in cases:
            with self.subTest(asset=asset):
                self.assertEqual(expected_asset_name(method, "aarch64", "3.2"), asset)
                self.assertTrue(asset_matches(asset, method, "aarch64"))
                self.assertFalse(asset_matches(asset, method, "x86_64"))

    def test_dev_helper_candidates_follow_aarch64_host(self) -> None:
        from zapret_zen.services import platform_compat

        for machine in ("aarch64", "arm64"):
            with mock.patch.object(
                platform_compat.platform, "machine", return_value=machine
            ):
                candidates = platform_compat._dev_helper_candidates(REPO_ROOT)
            self.assertTrue(candidates)
            self.assertIn("aarch64-unknown-linux-gnu", str(candidates[0]))
            self.assertIn("zapret-zen-privileged", str(candidates[0]))

    def test_package_and_bundle_scripts_normalize_architectures(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "package_linux_regression", REPO_ROOT / "scripts" / "package_linux.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.normalize_arch("amd64"), "x86_64")
        self.assertEqual(module.normalize_arch("arm64"), "aarch64")
        self.assertEqual(module.SUPPORTED_ARCHES, ("x86_64", "aarch64"))

        install = (REPO_ROOT / "scripts" / "install_linux.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("aarch64|arm64", install)
        self.assertIn('ARCH="aarch64"', install)
        bundle = (REPO_ROOT / "scripts" / "build_linux_bundle.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("aarch64|arm64", bundle)
        self.assertIn("native builds only", bundle)


class RustCoreInitializationRegressionTests(unittest.TestCase):
    """The Rust core initializes through both the PyO3 module and the sidecar."""

    def test_python_bridge_initializes_with_native_module(self) -> None:
        try:
            import zapret_zen_core  # type: ignore[import-not-found]
        except ImportError:
            self.skipTest(
                "zapret_zen_core is not built; run scripts/build_linux_bundle.sh "
                "or maturin develop"
            )
        from zapret_zen.services import core_bridge

        self.assertTrue(zapret_zen_core.__version__)
        self.assertEqual(zapret_zen_core.PROTOCOL_VERSION, 1)
        self.assertTrue(core_bridge.available())
        settings = json.loads(zapret_zen_core.default_settings_json())
        self.assertIn("tg_proxy_port", settings)
        context = json.loads(
            zapret_zen_core.detect_install_method_json(
                "/tmp", "/tmp/zapret-zen", "linux", ""
            )
        )
        expected_arch = (
            "aarch64"
            if platform.machine().lower() in {"aarch64", "arm64"}
            else "x86_64"
        )
        self.assertEqual(context["target_arch"], expected_arch)

    def test_sidecar_self_test_initializes_the_rust_core(self) -> None:
        sidecar = (
            REPO_ROOT / "core-rs" / "target" / "release" / "zapret-zen-core"
        )
        if not sidecar.is_file():
            self.skipTest(
                "zapret-zen-core is not built; run cargo build --release -p zen-core-cli"
            )
        result = subprocess.run(
            [str(sidecar), "--self-test"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["core"])
        expected_platform = (
            "macos"
            if sys.platform == "darwin"
            else "windows"
            if sys.platform.startswith("win")
            else "linux"
        )
        self.assertEqual(payload["platform"].lower(), expected_platform)


@requires_native_arm64_runtime
class NativeArm64RuntimeTests(unittest.TestCase):
    """ARM64 runtime checks; skipped as UNVERIFIED on non-aarch64 hosts."""

    def _require_built(self, path: Path) -> Path:
        if not path.is_file():
            self.skipTest(
                f"{path.relative_to(REPO_ROOT)} is not built; run "
                "scripts/build_linux_bundle.sh on a native aarch64 host"
            )
        return path

    def test_native_arm64_sidecar_self_test(self) -> None:
        sidecar = self._require_built(
            REPO_ROOT / "core-rs" / "target" / "release" / "zapret-zen-core"
        )
        self.assertEqual(_elf_machine(sidecar), 183)  # EM_AARCH64
        result = subprocess.run(
            [str(sidecar), "--self-test"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["ok"])

    def test_native_arm64_privileged_helper_self_test(self) -> None:
        helper = self._require_built(
            REPO_ROOT / "core-rs" / "target" / "release" / "zapret-zen-privileged"
        )
        self.assertEqual(_elf_machine(helper), 183)  # EM_AARCH64
        result = subprocess.run(
            [str(helper), "self-test"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["table"], "zapret_zen")

    def test_native_arm64_bundle_contains_only_aarch64_binaries(self) -> None:
        pointer = REPO_ROOT / "dist_linux" / "bundle-path.txt"
        if not pointer.is_file():
            self.skipTest(
                "Linux bundle is not built; run scripts/build_linux_bundle.sh"
            )
        bundle = Path(pointer.read_text(encoding="utf-8").strip())
        if not bundle.is_dir():
            bundle = REPO_ROOT / "dist_linux" / "zapret-zen.dist"
        required = [
            bundle / "zapret-zen",
            bundle / "zapret-zen-core",
            bundle / "libexec" / "zapret-zen-privileged",
            bundle / "runtime" / "zapret2-linux" / "bin" / "nfqws2",
            bundle / "runtime" / "tg-ws-proxy-rs",
        ]
        core_modules = list(bundle.glob("zapret_zen_core*.so"))
        self.assertTrue(core_modules, f"zapret_zen_core*.so missing in {bundle}")
        for path in (*required, *core_modules):
            with self.subTest(path=path.name):
                self.assertTrue(path.is_file(), path)
                self.assertEqual(_elf_machine(path), 183, path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
