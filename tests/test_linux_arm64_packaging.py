"""Linux ARM64 packaging and architecture-detection preparation tests."""

from __future__ import annotations

import importlib.util
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_SCRIPT = REPO_ROOT / "scripts" / "package_linux.py"
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install_linux.sh"
BUNDLE_SCRIPT = REPO_ROOT / "scripts" / "build_linux_bundle.sh"
NFQWS2_SCRIPT = REPO_ROOT / "scripts" / "build_nfqws2.sh"


def _load_package_module():
    spec = importlib.util.spec_from_file_location("package_linux", PACKAGE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _elf_header(machine: int, *, byte_order: int = 1) -> bytes:
    endian = "<" if byte_order == 1 else ">"
    header = bytearray(20)
    header[:4] = b"\x7fELF"
    header[4] = 2  # ELFCLASS64
    header[5] = byte_order
    header[6] = 1  # EV_CURRENT
    struct.pack_into(endian + "H", header, 18, machine)
    return bytes(header)


class LinuxArm64PackagingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.package = _load_package_module()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_architecture_aliases_normalize_to_release_names(self) -> None:
        self.assertEqual(self.package.normalize_arch("amd64"), "x86_64")
        self.assertEqual(self.package.normalize_arch("x86_64"), "x86_64")
        self.assertEqual(self.package.normalize_arch("arm64"), "aarch64")
        self.assertEqual(self.package.normalize_arch("AArch64"), "aarch64")
        self.assertEqual(self.package.SUPPORTED_ARCHES, ("x86_64", "aarch64"))

    def test_elf_machine_detection_and_mismatch(self) -> None:
        x86 = self.root / "x86"
        x86.write_bytes(_elf_header(62))
        arm = self.root / "arm"
        arm.write_bytes(_elf_header(183))
        self.assertEqual(self.package._elf_machine(x86), 62)
        self.assertEqual(self.package._elf_machine(arm), 183)
        self.assertIsNone(self.package._arch_mismatch(arm, "aarch64"))
        mismatch = self.package._arch_mismatch(x86, "aarch64")
        self.assertIsNotNone(mismatch)
        self.assertIn("EM_X86_64", mismatch)
        self.assertIn("EM_AARCH64", mismatch)

    def test_bundle_elf_arch_check_rejects_foreign_binaries(self) -> None:
        bundle = self.root / "bundle"
        bundle.mkdir()
        (bundle / "zapret-zen").write_bytes(_elf_header(62))
        with self.assertRaises(SystemExit):
            self.package._verify_elf_arch(bundle, "aarch64", "Linux bundle")
        (bundle / "zapret-zen").write_bytes(_elf_header(183))
        self.package._verify_elf_arch(bundle, "aarch64", "Linux bundle")

    def test_x86_isa_baseline_is_skipped_for_aarch64(self) -> None:
        bundle = self.root / "bundle"
        bundle.mkdir()
        (bundle / "nfqws2").write_bytes(_elf_header(183))
        self.package._verify_x86_isa_baseline(bundle, "Linux bundle", "aarch64")

    def test_appimage_assets_are_pinned_for_both_arches(self) -> None:
        self.assertEqual(set(self.package.APPIMAGE_ARCH), {"x86_64", "aarch64"})
        for arch, config in self.package.APPIMAGE_ARCH.items():
            self.assertEqual(self.package.normalize_arch(arch), arch)
            self.assertTrue(config["tool_url"].endswith(f"appimagetool-{arch}.AppImage"))
            self.assertEqual(len(config["tool_sha256"]), 64)
            self.assertTrue(config["runtime_url"].endswith(f"runtime-{arch}"))
            self.assertEqual(len(config["runtime_sha256"]), 64)
            self.assertTrue(config["glibc_baseline"])
        self.assertEqual(self.package.APPIMAGE_ARCH["aarch64"]["glibc_baseline"], "2.39")

    def test_appimage_system_library_regex_accepts_aarch64_loader(self) -> None:
        pattern = self.package._APPIMAGE_SYSTEM_LIBRARY_RE
        self.assertIsNotNone(pattern.match("ld-linux-aarch64.so.1"))
        self.assertIsNotNone(pattern.match("libc.so.6"))
        self.assertIsNone(pattern.match("libnetfilter_queue.so.1"))

    def test_scripts_are_architecture_aware(self) -> None:
        install = INSTALL_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("aarch64|arm64", install)
        self.assertIn('ARCH="aarch64"', install)
        self.assertNotIn("Linux releases are built for x86_64", install)
        bundle = BUNDLE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("aarch64|arm64", bundle)
        self.assertIn("tg-ws-proxy-aarch64-unknown-linux-musl.tar.gz", bundle)
        self.assertIn(
            "83bb999558412a1437a89835a335573cd3f772d0f9ec9c1f1900d76dc4292ba7",
            bundle,
        )
        nfq = NFQWS2_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("aarch64|arm64", nfq)

    def test_system_integration_modules_are_architecture_neutral(self) -> None:
        sys.path.insert(0, str(REPO_ROOT / "src"))
        from zapret_zen.services import install_method, platform_compat
        from zapret_zen.services.install_method import InstallMethod, expected_asset_name

        self.assertEqual(install_method.target_arch("aarch64"), "aarch64")
        self.assertEqual(install_method.target_arch("arm64"), "aarch64")
        self.assertEqual(install_method.target_arch("x86_64"), "x86_64")
        self.assertEqual(
            expected_asset_name(InstallMethod.LINUX_DEB, "aarch64", "3.1"),
            "zapret-zen-v3.1-linux-aarch64.deb",
        )
        self.assertEqual(
            expected_asset_name(InstallMethod.LINUX_APPIMAGE, "aarch64", "3.1"),
            "Zapret-Zen-aarch64.AppImage",
        )
        # The Linux DNS backends and the privileged helper use no ELF
        # architecture assumptions: only the host-arch dev discovery does.
        with mock.patch.object(
            platform_compat.platform, "machine", return_value="aarch64"
        ):
            candidates = platform_compat._dev_helper_candidates(REPO_ROOT)
        self.assertTrue(any("aarch64-unknown-linux-gnu" in str(p) for p in candidates))

    def test_dev_component_asset_selection_supports_arm64_linux(self) -> None:
        sys.path.insert(0, str(REPO_ROOT / "src"))
        from zapret_zen.dev_components import tg_asset_name

        self.assertEqual(
            tg_asset_name("linux", "aarch64"),
            "tg-ws-proxy-aarch64-unknown-linux-musl.tar.gz",
        )
        self.assertEqual(
            tg_asset_name("linux", "x86_64"),
            "tg-ws-proxy-x86_64-unknown-linux-musl.tar.gz",
        )
        self.assertEqual(
            tg_asset_name("win32", "arm64"),
            "",
        )

    def test_uninstall_removes_the_user_autostart_entry(self) -> None:
        install = INSTALL_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("autostart_entry", install)
        self.assertIn("zapret-zen.desktop", install)


if __name__ == "__main__":
    unittest.main(verbosity=2)
