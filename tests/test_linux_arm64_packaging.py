"""Linux ARM64 packaging and architecture-detection preparation tests."""

from __future__ import annotations

import gzip
import importlib.util
import os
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
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"
LINUX_BUILD_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "linux-build.yml"
CORE_LINUX_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "core-linux.yml"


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

    def test_appimage_build_stages_non_ascii_paths_into_ascii_staging(self) -> None:
        arch = self.package.host_arch()
        if arch not in self.package.SUPPORTED_ARCHES:
            self.skipTest(f"unsupported host arch: {arch}")
        work = self.root / "Проекты" / "Сборка"
        work.mkdir(parents=True)
        tool = work / "appimagetool.AppImage"
        tool.write_bytes(b"#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
        runtime = work / "runtime"
        runtime.write_bytes(b"runtime-bytes")
        bundle = work / "bundle"
        bundle.mkdir()
        out = work / "выпуск"
        captured: dict[str, object] = {}

        def fake_run(command, **kwargs):
            captured["command"] = list(command)
            captured["cwd"] = kwargs.get("cwd")
            captured["tool_exists"] = Path(command[0]).is_file()
            runtime_arg = command[command.index("--runtime-file") + 1]
            captured["runtime_bytes"] = Path(runtime_arg).read_bytes()
            Path(command[-1]).write_bytes(b"fake-appimage")
            return self.package.subprocess.CompletedProcess(command, 0, "", "")

        with (
            mock.patch.object(
                self.package.shutil, "which", return_value="/usr/bin/mksquashfs"
            ),
            mock.patch.object(self.package, "_appimage_tool", return_value=tool),
            mock.patch.object(self.package, "_appimage_runtime", return_value=runtime),
            mock.patch.object(
                self.package,
                "_stage_appdir",
                side_effect=lambda _bundle, appdir, _version: appdir.mkdir(
                    parents=True, exist_ok=True
                ),
            ),
            mock.patch.object(self.package.subprocess, "run", side_effect=fake_run),
            mock.patch.object(self.package, "_verify_appimage"),
        ):
            target = self.package.build_appimage(bundle, "1.0", arch, out)

        command = captured["command"]
        self.assertTrue(all(arg.isascii() for arg in command), command)
        self.assertTrue(captured["tool_exists"])
        self.assertEqual(captured["runtime_bytes"], b"runtime-bytes")
        self.assertTrue(str(captured["cwd"]).isascii())
        self.assertEqual(
            target, out / self.package.artifact_name("1.0", arch, "appimage")
        )
        self.assertEqual(target.read_bytes(), b"fake-appimage")
        if os.name != "nt":
            self.assertTrue(target.stat().st_mode & 0o111)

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

    def test_native_host_guard_rejects_foreign_arch_packaging(self) -> None:
        with mock.patch.object(self.package.platform, "machine", return_value="x86_64"):
            self.package._require_native_host("x86_64", "rpm")
            with self.assertRaises(SystemExit) as raised:
                self.package._require_native_host("aarch64", "rpm")
            self.assertIn("native aarch64 host", str(raised.exception))
        with mock.patch.object(self.package.platform, "machine", return_value="aarch64"):
            self.package._require_native_host("arm64", "deb")
            with self.assertRaises(SystemExit):
                self.package._require_native_host("x86_64", "deb")
        bundle = BUNDLE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("native builds only", bundle)
        self.assertIn("HOST_ARCH", bundle)

    def test_appimage_exec_command_supports_emulated_runner_override(self) -> None:
        target = self.root / "Zapret-Zen-aarch64.AppImage"
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("APPIMAGE_RUNNER", None)
            self.assertEqual(self.package._appimage_exec_command(target), [str(target)])
        with mock.patch.dict(os.environ, {"APPIMAGE_RUNNER": "/usr/bin/qemu-aarch64-static"}):
            self.assertEqual(
                self.package._appimage_exec_command(target),
                ["/usr/bin/qemu-aarch64-static", str(target)],
            )

    def test_payload_elf_arch_validation_rejects_foreign_binaries(self) -> None:
        files = {
            "usr/lib/zapret-zen/zapret-zen-core": (0o100755, _elf_header(183)),
            "usr/lib/zapret-zen/tool": (0o100755, _elf_header(62)),
        }
        with self.assertRaises(SystemExit) as raised:
            self.package._verify_payload_elf_arch("test", files, "aarch64")
        self.assertIn("EM_X86_64", str(raised.exception))
        files["usr/lib/zapret-zen/tool"] = (0o100755, _elf_header(183))
        self.package._verify_payload_elf_arch("test", files, "aarch64")

    def test_stage_payload_matching_detects_missing_altered_and_permission_changes(self) -> None:
        stage = self.root / "stage"
        tree = self.root / "tree"
        (stage / "usr" / "lib").mkdir(parents=True)
        (tree / "usr" / "lib").mkdir(parents=True)
        source = stage / "usr" / "lib" / "tool"
        target = tree / "usr" / "lib" / "tool"
        source.write_bytes(b"tool")
        source.chmod(0o755)
        target.write_bytes(b"tool")
        target.chmod(0o755)
        self.package._verify_stage_matches_tree("test", stage, tree)
        target.write_bytes(b"changed")
        with self.assertRaises(SystemExit):
            self.package._verify_stage_matches_tree("test", stage, tree)
        target.write_bytes(b"tool")
        if os.name == "posix":
            # Windows has no POSIX permission bits to flip.
            target.chmod(0o644)
            with self.assertRaises(SystemExit):
                self.package._verify_stage_matches_tree("test", stage, tree)
        target.chmod(0o755)
        target.unlink()
        with self.assertRaises(SystemExit):
            self.package._verify_stage_matches_tree("test", stage, tree)

    def test_rpm_parser_reads_legacy_cpio_gzip_payload_and_arch_tags(self) -> None:
        def header(tags: dict[int, bytes]) -> bytes:
            index: list[bytes] = []
            store = bytearray()
            for tag in sorted(tags):
                value = tags[tag]
                index.append(struct.pack(">IIII", tag, 6, len(store), 1))
                store.extend(value + b"\x00")
            return (
                b"\x8e\xad\xe8\x01\x00\x00\x00\x00"
                + struct.pack(">II", len(index), len(store))
                + b"".join(index)
                + bytes(store)
            )

        def cpio_entry(name: str, mode: int, content: bytes = b"") -> bytes:
            name_bytes = name.encode("utf-8") + b"\x00"
            fields = [0, mode, 0, 0, 1, 0, len(content), 0, 0, 0, 0, len(name_bytes), 0]
            entry = b"070701" + b"".join(f"{value:08x}".encode() for value in fields)
            entry += name_bytes
            entry += b"\x00" * ((-len(entry)) % 4)
            entry += content
            entry += b"\x00" * ((-len(entry)) % 4)
            return entry

        lead = b"\xed\xab\xee\xdb" + bytes([3]) + b"\x00" * 91
        signature = header({})
        main = header(
            {
                self.package._RPM_TAG_ARCH: b"aarch64",
                self.package._RPM_TAG_POSTIN: b"echo post",
                self.package._RPM_TAG_PREUN: b"echo preun",
                self.package._RPM_TAG_PAYLOADFORMAT: b"cpio",
                self.package._RPM_TAG_PAYLOADCOMPRESSOR: b"gzip",
            }
        )
        payload = gzip.compress(
            cpio_entry("./usr/lib/zapret-zen/zapret-zen-core", 0o100755, _elf_header(183))
            + cpio_entry("TRAILER!!!", 0)
        )
        rpm = self.root / "sample.rpm"
        rpm.write_bytes(lead + signature + main + payload)
        tags, entries = self.package._read_rpm_payload(rpm)
        self.assertEqual(tags[self.package._RPM_TAG_ARCH], b"aarch64")
        self.assertIn("usr/lib/zapret-zen/zapret-zen-core", entries)
        self.assertEqual(entries["usr/lib/zapret-zen/zapret-zen-core"][0] & 0o777, 0o755)
        bad = self.root / "bad.rpm"
        bad.write_bytes(b"\xed\xab\xee\xdb\x03" + b"\x00" * 200)
        with self.assertRaises(SystemExit):
            self.package._read_rpm_payload(bad)

    def test_linux_build_workflow_is_shared_native_and_verified(self) -> None:
        ci = CI_WORKFLOW.read_text(encoding="utf-8")
        release = RELEASE_WORKFLOW.read_text(encoding="utf-8")
        linux = LINUX_BUILD_WORKFLOW.read_text(encoding="utf-8")
        core = CORE_LINUX_WORKFLOW.read_text(encoding="utf-8")

        # Both pipelines delegate to the shared Linux workflow so the build,
        # test and verification steps cannot drift between architectures.
        for text in (ci, release):
            self.assertIn("uses: ./.github/workflows/linux-build.yml", text)
            self.assertIn("  build-linux-x64:", text)
            self.assertIn("  build-linux-arm64:", text)
            self.assertIn("arch: x86_64", text)
            self.assertIn("runner: ubuntu-22.04", text)
            self.assertIn('glibc_baseline: "2.35"', text)
            self.assertIn("artifact_name: zapret-zen-linux-x64", text)
            self.assertIn("arch: aarch64", text)
            self.assertIn("runner: ubuntu-24.04-arm", text)
            self.assertIn('glibc_baseline: "2.39"', text)
            self.assertIn("artifact_name: zapret-zen-linux-arm64", text)
            # No copy-pasted build implementation stays in the callers.
            self.assertNotIn("run: bash scripts/build_linux_bundle.sh", text)

        # Native runner is selected per arch; same steps build both targets.
        self.assertIn("runs-on: ${{ inputs.runner }}", linux)
        self.assertIn("ARCH: ${{ inputs.arch }}", linux)
        self.assertIn("APPIMAGE_GLIBC_BASELINE: ${{ inputs.glibc_baseline }}", linux)
        self.assertIn("Zapret-Zen-${ARCH}.AppImage", linux)
        self.assertIn("linux-${ARCH}.deb", linux)
        self.assertIn("linux-${ARCH}.rpm", linux)
        self.assertIn("linux-${ARCH}.tar.gz", linux)
        # Architecture metadata and required binary checks for both arches.
        self.assertIn("dpkg-deb -f", linux)
        self.assertIn("rpm -qp --qf '%{ARCH}'", linux)
        self.assertIn("ELF 64-bit LSB .*, x86-64", linux)
        self.assertIn("ELF 64-bit LSB .*, ARM aarch64", linux)
        self.assertIn("/zapret-zen-core$", linux)
        self.assertIn("/runtime/tg-ws-proxy-rs$", linux)
        self.assertIn("libnetfilter_queue.so.1", linux)
        # Tests, linting and formatting checks run on both native runners.
        self.assertIn("python -m unittest discover", linux)
        self.assertIn("ZAPRET_ZEN_BUILD_CHANNEL: development", linux)
        self.assertIn("PYTHONPATH: ${{ github.workspace }}/src", linux)
        self.assertIn(
            "git checkout -- \\\n"
            "            src/zapret_zen/build_info.py \\\n"
            "            src/zapret_zen/__init__.py \\\n"
            "            pyproject.toml",
            linux,
        )
        self.assertLess(
            linux.index("      - name: Sync project version"),
            linux.index("      - name: Build Linux bundle and packages"),
        )
        self.assertLess(
            linux.index("      - name: Build Linux bundle and packages"),
            linux.index("      - name: Restore clean source metadata for Python tests"),
        )
        self.assertLess(
            linux.index("      - name: Restore clean source metadata for Python tests"),
            linux.index("      - name: Python tests"),
        )
        self.assertIn("shellcheck -S warning", linux)
        self.assertIn("python -m compileall", linux)
        self.assertIn("cargo fmt --all --check", core)
        self.assertIn("cargo clippy --workspace --all-targets -- -D warnings", core)
        self.assertIn("cargo test --workspace", core)
        self.assertIn("Build PyO3 extension module", core)
        # Real runtime verification on the matching native host.
        self.assertIn("--diagnose-window", linux)
        self.assertIn("packaged (is_packaged_runtime): yes", linux)
        self.assertIn("--appimage-extract", linux)
        self.assertIn("--self-test", BUNDLE_SCRIPT.read_text(encoding="utf-8"))

        # CI keeps both native Rust core jobs through the shared workflow.
        self.assertIn("uses: ./.github/workflows/core-linux.yml", ci)
        self.assertIn("runner: ubuntu-latest", ci)
        self.assertIn("runner: ubuntu-24.04-arm", ci)

        self.assertIn("Build Linux x86_64", release)
        self.assertIn("Build Linux ARM64", release)
        # The release job must depend on both native Linux builds.
        release_section = release[release.index("  release:"):]
        self.assertIn("- build-linux-x64", release_section)
        self.assertIn("- build-linux-arm64", release_section)
        self.assertIn("zapret-zen-linux-x64", release_section)
        self.assertIn("zapret-zen-linux-arm64", release_section)


if __name__ == "__main__":
    unittest.main(verbosity=2)
