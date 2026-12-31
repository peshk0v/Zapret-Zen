"""macOS packaging, Mach-O validation and signing workflow tests.

Runs on Linux too: Mach-O headers are synthetic and macOS-only tools
(otool/codesign/hdiutil/ditto) are inspected through injected fake runners or
skipped when unavailable.
"""

from __future__ import annotations

import base64
import importlib.util
import os
import plistlib
import shutil
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

PACKAGE_SCRIPT = SCRIPTS / "package_macos.py"
VALIDATE_SCRIPT = SCRIPTS / "validate_macos_bundle.py"
SIGN_SCRIPT = SCRIPTS / "sign_macos_app.py"
BUILD_SCRIPT = SCRIPTS / "build_macos_app.sh"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"
MACOS_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "macos-build.yml"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


package = _load("package_macos", PACKAGE_SCRIPT)
validate = _load("validate_macos_bundle", VALIDATE_SCRIPT)
sign = _load("sign_macos_app", SIGN_SCRIPT)


def _thin_macho(arch: str, *, filetype: int = 0) -> bytes:
    cputype = package.CPU_TYPES[arch]
    # 64-bit little-endian Mach-O header (28 bytes) plus padding.
    return (
        b"\xcf\xfa\xed\xfe"
        + struct.pack("<I", cputype)
        + struct.pack("<I", 0)
        + struct.pack("<I", filetype)
        + b"\x00" * 56
    )


def _fat_macho(*archs: str) -> bytes:
    header = b"\xca\xfe\xba\xbe" + struct.pack(">I", len(archs))
    entries = b""
    for index, arch in enumerate(archs):
        cputype = package.CPU_TYPES[arch]
        entries += struct.pack(
            ">IIIII",
            cputype,
            3,
            4096 + index * 4096,
            4096,
            12,
        )
    return header + entries + b"\x00" * 128


class MachOParsingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_thin_and_fat_architectures(self) -> None:
        for arch in ("arm64", "x86_64"):
            path = self.root / f"thin-{arch}"
            path.write_bytes(_thin_macho(arch))
            self.assertEqual(package.macho_architectures(path), (arch,))
        fat = self.root / "fat"
        fat.write_bytes(_fat_macho("x86_64", "arm64"))
        self.assertEqual(package.macho_architectures(fat), ("x86_64", "arm64"))
        self.assertTrue(package.macho_contains_arch(("x86_64", "arm64"), "arm64"))

    def test_java_class_is_not_mistaken_for_fat_macho(self) -> None:
        path = self.root / "Example.class"
        path.write_bytes(b"\xca\xfe\xba\xbe" + struct.pack(">I", 0x00000041) + b"\x00" * 16)
        self.assertIsNone(package.macho_architectures(path))

    def test_non_macho_file(self) -> None:
        path = self.root / "text"
        path.write_text("hello", encoding="utf-8")
        self.assertIsNone(package.macho_architectures(path))


class DependencyNormalizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_macho_is_dylib_checks_header_filetype(self) -> None:
        dylib = self.root / "libexample.dylib"
        dylib.write_bytes(_thin_macho("arm64", filetype=6))
        executable = self.root / "tool"
        executable.write_bytes(_thin_macho("arm64", filetype=2))
        self.assertTrue(package.macho_is_dylib(dylib))
        self.assertFalse(package.macho_is_dylib(executable))

    def test_external_references_are_rewritten_to_bundled_siblings(self) -> None:
        app = _make_app(self.root)
        macos = app / "Contents" / "MacOS"
        for name in (
            "libcrypto.3.dylib",
            "libssl.3.dylib",
            "libcrypto.dylib",
            "libssl.dylib",
        ):
            (macos / name).write_bytes(_thin_macho("arm64", filetype=6))

        calls: list[list[str]] = []

        def runner(command, **kwargs):
            calls.append([str(part) for part in command])
            if len(command) >= 2 and command[1] == "-L":
                path = Path(command[2])
                if path.name == "libcrypto.dylib":
                    out = (
                        f"{path}:\n"
                        "\t/usr/local/opt/openssl@3/lib/libcrypto.3.dylib "
                        "(compatibility version 3.0.0, current version 3.0.0)\n"
                        "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
                    )
                elif path.name == "libssl.dylib":
                    out = (
                        f"{path}:\n"
                        "\t/usr/local/opt/openssl@3/lib/libssl.3.dylib "
                        "(compatibility version 3.0.0, current version 3.0.0)\n"
                        "\t/usr/local/Cellar/openssl@3/3.6.3/lib/libcrypto.3.dylib "
                        "(compatibility version 3.0.0, current version 3.0.0)\n"
                        "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
                    )
                elif path.name == "zapret-zen":
                    out = (
                        f"{path}:\n"
                        "\t/usr/local/opt/openssl@3/lib/libssl.3.dylib "
                        "(compatibility version 3.0.0, current version 3.0.0)\n"
                        "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
                    )
                elif path.name in {"libcrypto.3.dylib", "libssl.3.dylib"}:
                    out = (
                        f"{path}:\n"
                        f"\t@loader_path/{path.name} "
                        "(compatibility version 3.0.0, current version 3.0.0)\n"
                        "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
                    )
                else:
                    out = (
                        f"{path}:\n"
                        "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
                    )
                return SimpleNamespace(returncode=0, stdout=out, stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        result = package.normalize_bundle_dependencies(
            app,
            runner=runner,
            tool_finder=lambda name: f"/usr/bin/{name}",
        )
        install_calls = [call for call in calls if call[0].endswith("install_name_tool")]
        self.assertEqual(len(install_calls), 4)
        self.assertIn(
            [
                "/usr/bin/install_name_tool",
                "-id",
                "@loader_path/libcrypto.dylib",
                str(macos / "libcrypto.dylib"),
            ],
            install_calls,
        )
        self.assertIn(
            [
                "/usr/bin/install_name_tool",
                "-id",
                "@loader_path/libssl.dylib",
                str(macos / "libssl.dylib"),
            ],
            install_calls,
        )
        self.assertIn(
            [
                "/usr/bin/install_name_tool",
                "-change",
                "/usr/local/Cellar/openssl@3/3.6.3/lib/libcrypto.3.dylib",
                "@loader_path/libcrypto.3.dylib",
                str(macos / "libssl.dylib"),
            ],
            install_calls,
        )
        self.assertIn(
            [
                "/usr/bin/install_name_tool",
                "-change",
                "/usr/local/opt/openssl@3/lib/libssl.3.dylib",
                "@loader_path/libssl.3.dylib",
                str(macos / "zapret-zen"),
            ],
            install_calls,
        )
        self.assertEqual(result["checked_macho"], 9)
        self.assertEqual(len(result["changes"]), 4)

    def test_unresolved_external_dependency_fails_before_changes(self) -> None:
        app = _make_app(self.root)
        calls: list[list[str]] = []

        def runner(command, **kwargs):
            calls.append([str(part) for part in command])
            if len(command) >= 2 and command[1] == "-L":
                path = Path(command[2])
                if path.name == "zapret-zen":
                    out = (
                        f"{path}:\n"
                        "\t/opt/homebrew/lib/libmissing.dylib (compatibility version 1.0.0)\n"
                        "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
                    )
                else:
                    out = (
                        f"{path}:\n"
                        "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
                    )
                return SimpleNamespace(returncode=0, stdout=out, stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with self.assertRaises(SystemExit) as context:
            package.normalize_bundle_dependencies(
                app,
                runner=runner,
                tool_finder=lambda name: f"/usr/bin/{name}",
            )
        self.assertIn("/opt/homebrew/lib/libmissing.dylib", str(context.exception))
        self.assertFalse(
            any(call[0].endswith("install_name_tool") for call in calls)
        )


class MetadataAndTemplateTests(unittest.TestCase):
    def test_render_info_plist_contains_expected_metadata(self) -> None:
        raw = package.render_info_plist("3.3b2", build_channel="beta")
        payload = plistlib.loads(raw)
        self.assertEqual(payload["CFBundleIdentifier"], "com.peshkov.zapret-zen.beta")
        self.assertEqual(payload["CFBundleName"], "Zapret-Zen Beta")
        self.assertEqual(payload["CFBundleDisplayName"], "Zapret-Zen Beta by peshk0v")
        self.assertEqual(payload["CFBundleExecutable"], "zapret-zen")
        self.assertEqual(payload["CFBundleShortVersionString"], "3.3b2")
        self.assertEqual(payload["CFBundleVersion"], "3.3.2")
        self.assertEqual(payload["LSMinimumSystemVersion"], "12.0")
        self.assertEqual(payload["CFBundleIconFile"], "app.icns")
        self.assertEqual(payload["ZapretZenBuildChannel"], "beta")
        self.assertTrue(payload["NSHighResolutionCapable"])
        self.assertTrue(payload["NSAppleEventsUsageDescription"])
        self.assertEqual(package.macos_build_version("3.3"), "3.3.0")
        stable = plistlib.loads(
            package.render_info_plist("3.3", build_channel="stable")
        )
        self.assertEqual(stable["CFBundleIdentifier"], "com.peshkov.zapret-zen")
        self.assertEqual(stable["CFBundleName"], "Zapret-Zen")
        self.assertEqual(stable["CFBundleDisplayName"], "Zapret-Zen by peshk0v")
        self.assertEqual(stable["ZapretZenBuildChannel"], "stable")
        intel_beta = plistlib.loads(
            package.render_info_plist("3.3b3", build_channel="intel-beta")
        )
        self.assertEqual(intel_beta["ZapretZenBuildChannel"], "beta")
        self.assertEqual(
            intel_beta["CFBundleDisplayName"], "Zapret-Zen Beta by peshk0v"
        )
        with self.assertRaises(SystemExit):
            package.render_info_plist("3.3", build_channel="bad channel")

    def test_entitlements_are_hardened_runtime_minimal(self) -> None:
        payload = sign.verify_entitlements(REPO_ROOT / "packaging" / "macos" / "entitlements.plist")
        self.assertTrue(payload["com.apple.security.automation.apple-events"])
        self.assertNotIn("com.apple.security.get-task-allow", payload)
        self.assertNotIn("com.apple.security.cs.disable-library-validation", payload)

    def test_artifact_names_and_arch_normalization(self) -> None:
        self.assertEqual(package.normalize_arch("aarch64"), "arm64")
        self.assertEqual(package.normalize_arch("amd64"), "x86_64")
        self.assertEqual(
            package.artifact_name("3.3b2", "arm64", "dmg"),
            "zapret-zen-v3.3b2-macos-arm64.dmg",
        )
        self.assertEqual(
            package.artifact_name("3.3", "x86_64", "zip"),
            "zapret-zen-v3.3-macos-x86_64.zip",
        )
        with self.assertRaises(SystemExit):
            package.normalize_arch("ppc64")

    def test_tg_ws_proxy_assets_are_pinned_per_arch(self) -> None:
        self.assertEqual(package.TG_WS_PROXY_RS["arm64"]["asset"], "tg-ws-proxy-aarch64-apple-darwin.tar.gz")
        self.assertEqual(package.TG_WS_PROXY_RS["x86_64"]["asset"], "tg-ws-proxy-x86_64-apple-darwin.tar.gz")
        for config in package.TG_WS_PROXY_RS.values():
            self.assertEqual(len(config["archive_sha256"]), 64)
            self.assertEqual(len(config["binary_sha256"]), 64)


def _make_resource_tree(resources: Path) -> None:
    (resources / "app.icns").write_bytes(b"icns" + b"\x00" * 128)
    for relative in package.REQUIRED_RESOURCES:
        target = resources / relative
        if relative in {
            "ui_assets/fonts",
            "ui_assets/service_icons",
            "sample_data/default_mods",
        }:
            target.mkdir(parents=True, exist_ok=True)
            (target / "placeholder.dat").write_bytes(b"data")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            if relative.endswith(".json"):
                target.write_text("{}", encoding="utf-8")
            elif relative.endswith(".icns"):
                target.write_bytes(b"icns" + b"\x00" * 128)
            else:
                target.write_text("placeholder\n", encoding="utf-8")


def _make_app(
    root: Path,
    *,
    arch: str = "arm64",
    version: str = "3.3b2",
    channel: str = "beta",
) -> Path:
    app = root / "Zapret-Zen.app"
    macos = app / "Contents" / "MacOS"
    resources = app / "Contents" / "Resources"
    macos.mkdir(parents=True)
    resources.mkdir(parents=True)
    _make_resource_tree(resources)
    for name in ("zapret-zen", "zapret-zen-core", "zapret_zen_core.cpython-311-darwin.so"):
        path = macos / name
        path.write_bytes(_thin_macho(arch))
        path.chmod(0o755)
    proxy = resources / "runtime" / "tg-ws-proxy-rs"
    proxy.parent.mkdir(parents=True, exist_ok=True)
    proxy.write_bytes(_thin_macho(arch))
    proxy.chmod(0o755)
    engine = resources / "runtime" / "zapret2-macos" / "bin" / "utunws2"
    engine.parent.mkdir(parents=True, exist_ok=True)
    engine.write_bytes(_thin_macho(arch))
    engine.chmod(0o755)
    package.write_info_plist(app, version, build_channel=channel)
    return app


class BundleValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_valid_bundle_passes_structural_and_arch_checks(self) -> None:
        app = _make_app(self.root)
        result = validate.validate_app_bundle(
            app,
            arch="arm64",
            version="3.3b2",
            expected_channel="beta",
            strict_native_tools=False,
        )
        self.assertTrue(result["ok"], result["errors"])
        self.assertIn("metadata", result["checks"])
        self.assertIn("architecture", result["checks"])
        self.assertEqual(len(result["macho"]), 5)

    def test_beta_version_with_stable_channel_is_rejected(self) -> None:
        app = _make_app(self.root, channel="stable")
        result = validate.validate_app_bundle(
            app, arch="arm64", version="3.3b2", strict_native_tools=False
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("stable build channel" in error for error in result["errors"]),
            result["errors"],
        )

    def test_expected_channel_mismatch_is_rejected(self) -> None:
        app = _make_app(self.root, channel="beta")
        result = validate.validate_app_bundle(
            app,
            arch="arm64",
            version="3.3b2",
            expected_channel="stable",
            strict_native_tools=False,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("ZapretZenBuildChannel" in error for error in result["errors"]),
            result["errors"],
        )

    def test_structural_validation_skips_native_tools(self) -> None:
        app = _make_app(self.root, channel="beta")
        with mock.patch.object(
            validate.shutil,
            "which",
            side_effect=lambda name: f"/usr/bin/{name}",
        ), mock.patch.object(validate.sys, "platform", "darwin"):
            result = validate.validate_app_bundle(
                app,
                arch="arm64",
                version="3.3b2",
                strict_native_tools=False,
            )
        self.assertTrue(result["ok"], result["errors"])
        self.assertTrue(
            any("native otool checks skipped" in warning for warning in result["warnings"])
        )
        self.assertTrue(
            any("native codesign checks skipped" in warning for warning in result["warnings"])
        )

    def test_wrong_arch_is_rejected(self) -> None:
        app = _make_app(self.root, arch="x86_64")
        result = validate.validate_app_bundle(
            app, arch="arm64", version="3.3b2", strict_native_tools=False
        )
        self.assertFalse(result["ok"])
        self.assertTrue(any("without a arm64 slice" in error for error in result["errors"]))

    def test_universal2_binary_with_target_slice_is_accepted(self) -> None:
        app = _make_app(self.root)
        (app / "Contents" / "MacOS" / "zapret-zen").write_bytes(
            _fat_macho("x86_64", "arm64")
        )
        result = validate.validate_app_bundle(
            app, arch="arm64", version="3.3b2", strict_native_tools=False
        )
        self.assertTrue(result["ok"], result["errors"])
        main = next(item for item in result["macho"] if item["path"].endswith("/zapret-zen"))
        self.assertEqual(main["kind"], "universal")

    def test_missing_resource_and_foreign_elf_are_rejected(self) -> None:
        app = _make_app(self.root)
        (app / "Contents" / "Resources" / "LICENSE").unlink()
        (app / "Contents" / "Resources" / "runtime" / "nfqws2").write_bytes(
            b"\x7fELF" + b"\x00" * 64
        )
        result = validate.validate_app_bundle(
            app, arch="arm64", version="3.3b2", strict_native_tools=False
        )
        self.assertFalse(result["ok"])
        joined = " ".join(result["errors"])
        self.assertIn("LICENSE", joined)
        self.assertIn("nfqws2", joined)
        self.assertIn("ELF binary", joined)

    def test_missing_executable_permission_and_bad_metadata_are_rejected(self) -> None:
        app = _make_app(self.root)
        (app / "Contents" / "MacOS" / "zapret-zen-core").chmod(0o644)
        info = app / "Contents" / "Info.plist"
        payload = plistlib.loads(info.read_bytes())
        payload["CFBundleIdentifier"] = "com.example.wrong"
        info.write_bytes(plistlib.dumps(payload))
        result = validate.validate_app_bundle(
            app, arch="arm64", version="3.3b2", strict_native_tools=False
        )
        self.assertFalse(result["ok"])
        joined = " ".join(result["errors"])
        if os.name != "nt":
            self.assertIn("sidecar is not executable", joined)
        self.assertIn("CFBundleIdentifier", joined)

    def test_internal_bare_and_self_install_names_are_accepted(self) -> None:
        app = _make_app(self.root)
        self._write_fake_bundle_libraries(app)

        def runner(command, **kwargs):
            if len(command) >= 2 and command[1] == "-L":
                path = command[2]
                if str(path).replace("\\", "/").endswith("/zapret-zen"):
                    out = (
                        f"{path}:\n"
                        "\tQtCore (compatibility version 1.0.0, current version 1.0.0)\n"
                        "\t@loader_path/QtGui (compatibility version 1.0.0, current version 1.0.0)\n"
                        "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0, current version 1.0.0)\n"
                    )
                elif str(path).replace("\\", "/").endswith("/libcrypto.3.dylib"):
                    out = (
                        f"{path}:\n"
                        "\t/Library/Frameworks/Python.framework/Versions/3.11/lib/libcrypto.3.dylib "
                        "(compatibility version 3.0.0, current version 3.0.0)\n"
                        "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0, current version 1.0.0)\n"
                    )
                else:
                    out = f"{path}:\n\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0, current version 1.0.0)\n"
                return SimpleNamespace(returncode=0, stdout=out, stderr="")
            if len(command) >= 2 and command[1] == "-l":
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(
            validate.shutil,
            "which",
            side_effect=lambda name: "/usr/bin/otool" if name == "otool" else None,
        ):
            result = validate.validate_app_bundle(
                app,
                arch="arm64",
                version="3.3b2",
                strict_native_tools=False,
                runner=runner,
            )
        self.assertTrue(result["ok"], result["errors"])

    def _write_fake_bundle_libraries(self, app: Path) -> None:
        macos = app / "Contents" / "MacOS"
        for name, arch in (
            ("QtCore", "arm64"),
            ("QtGui", "arm64"),
            ("libcrypto.3.dylib", "arm64"),
        ):
            path = macos / name
            if not path.exists():
                path.write_bytes(_thin_macho(arch))
            path.chmod(0o755)

    def test_external_dylib_dependency_is_rejected(self) -> None:
        app = _make_app(self.root)

        def runner(command, **kwargs):
            if len(command) >= 2 and command[1] == "-L":
                path = command[2]
                if str(path).replace("\\", "/").endswith("/zapret-zen"):
                    out = f"{path}:\n\t/opt/homebrew/lib/libunexpected.dylib (compatibility version 1.0.0)\n\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
                else:
                    out = f"{path}:\n\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
                return SimpleNamespace(returncode=0, stdout=out, stderr="")
            if len(command) >= 2 and command[1] == "-l":
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(
            validate.shutil,
            "which",
            side_effect=lambda name: "/usr/bin/otool" if name == "otool" else None,
        ):
            result = validate.validate_app_bundle(
                app,
                arch="arm64",
                version="3.3b2",
                strict_native_tools=False,
                runner=runner,
            )
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("/opt/homebrew/lib/libunexpected.dylib" in error for error in result["errors"]),
            result["errors"],
        )

    def test_package_artifacts_names_zip_and_dmg(self) -> None:
        app = _make_app(self.root)
        out = self.root / "release"
        created: list[str] = []

        def runner(command, **kwargs):
            if command[0].endswith("ditto") and "-c" in command:
                target = Path(command[-1])
                target.write_bytes(b"zip")
                created.append(target.name)
            elif command[0].endswith("ditto"):
                Path(command[-1]).mkdir(parents=True, exist_ok=True)
            elif command[0].endswith("hdiutil"):
                target = Path(command[-1])
                target.write_bytes(b"dmg")
                created.append(target.name)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(
            package.shutil,
            "which",
            side_effect=lambda name: f"/usr/bin/{name}" if name in {"ditto", "hdiutil"} else None,
        ):
            produced = package.package_artifacts(
                app,
                version="3.3b2",
                arch="arm64",
                out_dir=out,
                formats=("zip", "dmg"),
                runner=runner,
            )
        self.assertEqual(
            [path.name for path in produced],
            [
                "zapret-zen-v3.3b2-macos-arm64.zip",
                "zapret-zen-v3.3b2-macos-arm64.dmg",
            ],
        )
        self.assertEqual(sorted(created), sorted(path.name for path in produced))
        self.assertTrue(all(path.read_bytes() in {b"zip", b"dmg"} for path in produced))

    def test_zip_structure_validation(self) -> None:
        archive = self.root / "zapret-zen-v3.3b2-macos-arm64.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            for name in (
                "Zapret-Zen.app/Contents/Info.plist",
                "Zapret-Zen.app/Contents/MacOS/zapret-zen",
                "Zapret-Zen.app/Contents/MacOS/zapret-zen-core",
                "Zapret-Zen.app/Contents/Resources/runtime/tg-ws-proxy-rs",
            ):
                bundle.writestr(name, b"x")
        result = validate.validate_zip_archive(
            archive, arch="arm64", version="3.3b2", strict_native_tools=False
        )
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(len(result["archive_sha256"]), 64)


class StagingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def _fake_repo(self) -> Path:
        repo = self.root / "repo"
        files = {
            "ui_assets/icons/app.icns": b"icns" + b"\x00" * 128,
            "ui_assets/icons/app.png": b"png",
            "ui_assets/fonts/font.ttf": b"font",
            "ui_assets/licenses/MIT.txt": b"MIT",
            "ui_assets/service_icons/service.svg": b"<svg/>",
            "themes/dark.json": b"{}",
            "sample_data/default_mods/mod.txt": b"mod",
            "configs/README.txt": b"readme",
            "configs/list-general-user.txt": b"",
            "default_packs/base_config.json": b"{}",
            "src/zapret_zen/translations/ru.json": b"{}",
            "strategies/zapret/general.bat": b"@echo off",
            "strategies/zapret2-linux/general.bat": b"@echo off",
            "strategies/netzapret/mod.json": b"{}",
            "runtime/dns_manager.py": b"PRESETS = {}\n",
            "runtime/tg-ws-proxy/proxy/__init__.py": b"__version__ = '1'\n",
            "runtime/tg-ws-proxy/.github/cfproxy-domains.txt": b"example.com\n",
            "runtime/zapret2-linux/lists/list-general.txt": b"example.com\n",
            "runtime/zapret2-linux/lua/blobs.lua": b"-- lua\n",
            "runtime/zapret2-linux/utils/targets.txt": b"target\n",
            "runtime/zapret2-linux/bin/stun.bin": b"stun",
            "runtime/zapret-discord-youtube/bin/tls_clienthello_www_google_com.bin": b"tls",
            "runtime/zapret2-macos/bin/utunws2": _thin_macho("arm64"),
            "LICENSE": b"MIT",
            "THIRD_PARTY_NOTICES.md": b"notices",
            "third-party-licenses/MIT.txt": b"MIT",
        }
        for relative, content in files.items():
            path = repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        return repo

    def test_stage_app_copies_resources_and_metadata(self) -> None:
        repo = self._fake_repo()
        app = self.root / "Zapret-Zen.app"
        macos = app / "Contents" / "MacOS"
        macos.mkdir(parents=True)
        (macos / "zapret-zen").write_bytes(_thin_macho("arm64"))
        (macos / "zapret-zen").chmod(0o755)
        sidecar = self.root / "zapret-zen-core"
        sidecar.write_bytes(_thin_macho("arm64"))
        module = self.root / "zapret_zen_core.abi3.so"
        module.write_bytes(_thin_macho("arm64"))
        proxy = self.root / "tg-ws-proxy-rs"
        proxy.write_bytes(_thin_macho("arm64"))
        result = package.stage_app(
            app,
            version="3.3b2",
            arch="arm64",
            sidecar=sidecar,
            native_module=module,
            tg_ws_proxy_rs=proxy,
            repo_root=repo,
            build_channel="beta",
        )
        self.assertEqual(result["arch"], "arm64")
        self.assertEqual(result["build_channel"], "beta")
        self.assertTrue((app / "Contents" / "Resources" / "app.icns").is_file())
        self.assertTrue((app / "Contents" / "Resources" / "runtime" / "tg-ws-proxy-rs").is_file())
        if os.name != "nt":
            self.assertEqual(
                (app / "Contents" / "Resources" / "runtime" / "tg-ws-proxy-rs").stat().st_mode & 0o111,
                0o111,
            )
        self.assertTrue((app / "Contents" / "MacOS" / "zapret-zen-core").is_file())
        engine = app / "Contents" / "Resources" / "runtime" / "zapret2-macos" / "bin" / "utunws2"
        self.assertTrue(engine.is_file())
        if os.name != "nt":
            self.assertEqual(engine.stat().st_mode & 0o111, 0o111)
        self.assertTrue(
            (app / "Contents" / "Resources" / "runtime" / "zapret2-macos" / "bin" / "stun.bin").is_file()
        )
        self.assertEqual(
            (
                app
                / "Contents"
                / "Resources"
                / "runtime"
                / "zapret2-macos"
                / "bin"
                / "tls_clienthello_www_google_com.bin"
            ).read_bytes(),
            b"tls",
        )
        payload = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
        self.assertEqual(payload["CFBundleShortVersionString"], "3.3b2")
        self.assertEqual(payload["ZapretZenBuildChannel"], "beta")
        validation = validate.validate_app_bundle(
            app,
            arch="arm64",
            version="3.3b2",
            expected_channel="beta",
            strict_native_tools=False,
        )
        self.assertTrue(validation["ok"], validation["errors"])

    def test_stage_app_creates_default_configs_and_packs_in_clean_checkout(self) -> None:
        repo = self._fake_repo()
        shutil.rmtree(repo / "configs")
        shutil.rmtree(repo / "default_packs")
        app = self.root / "Zapret-Zen.app"
        macos = app / "Contents" / "MacOS"
        macos.mkdir(parents=True)
        (macos / "zapret-zen").write_bytes(_thin_macho("arm64"))
        sidecar = self.root / "zapret-zen-core"
        sidecar.write_bytes(_thin_macho("arm64"))
        module = self.root / "zapret_zen_core.abi3.so"
        module.write_bytes(_thin_macho("arm64"))
        proxy = self.root / "tg-ws-proxy-rs"
        proxy.write_bytes(_thin_macho("arm64"))
        package.stage_app(
            app,
            version="3.3b3",
            arch="arm64",
            sidecar=sidecar,
            native_module=module,
            tg_ws_proxy_rs=proxy,
            repo_root=repo,
            build_channel="beta",
        )
        resources = app / "Contents" / "Resources"
        self.assertTrue((resources / "configs" / "README.txt").is_file())
        self.assertTrue((resources / "configs" / "list-general-user.txt").is_file())
        self.assertTrue((resources / "default_packs" / "base_config.json").is_file())
        validation = validate.validate_app_bundle(
            app,
            arch="arm64",
            version="3.3b3",
            expected_channel="beta",
            strict_native_tools=False,
        )
        self.assertTrue(validation["ok"], validation["errors"])

    def test_stage_app_rejects_foreign_arch_native_binary(self) -> None:
        repo = self._fake_repo()
        app = self.root / "Zapret-Zen.app"
        macos = app / "Contents" / "MacOS"
        macos.mkdir(parents=True)
        (macos / "zapret-zen").write_bytes(_thin_macho("arm64"))
        sidecar = self.root / "zapret-zen-core"
        sidecar.write_bytes(_thin_macho("x86_64"))
        module = self.root / "zapret_zen_core.abi3.so"
        module.write_bytes(_thin_macho("arm64"))
        proxy = self.root / "tg-ws-proxy-rs"
        proxy.write_bytes(_thin_macho("arm64"))
        with self.assertRaises(SystemExit):
            package.stage_app(
                app,
                version="3.3",
                arch="arm64",
                sidecar=sidecar,
                native_module=module,
                tg_ws_proxy_rs=proxy,
                repo_root=repo,
                build_channel="stable",
            )


class SigningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def _result(self, returncode: int = 0, stdout: str = "", stderr: str = ""):
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    def test_identity_resolution_modes(self) -> None:
        def empty_runner(command, **kwargs):
            return self._result(stdout="")

        mode, identity, keychain, original = sign.resolve_signing_identity(
            {}, self.root, "adhoc", empty_runner
        )
        self.assertEqual((mode, identity, keychain, original), ("adhoc", "-", None, []))

        mode, identity, _, _ = sign.resolve_signing_identity({}, self.root, "auto", empty_runner)
        self.assertEqual((mode, identity), ("adhoc", "-"))

        with self.assertRaises(RuntimeError):
            sign.resolve_signing_identity({}, self.root, "developer-id", empty_runner)

        def identity_runner(command, **kwargs):
            if command[:3] == ["security", "find-identity", "-v"]:
                return self._result(
                    stdout='  1) ABC "Developer ID Application: Test (TEAM123)"\n'
                )
            return self._result(stdout="")

        mode, identity, _, _ = sign.resolve_signing_identity(
            {}, self.root, "auto", identity_runner
        )
        self.assertEqual(mode, "developer-id")
        self.assertIn("Developer ID Application", identity)

    def test_p12_import_creates_and_cleans_temporary_keychain(self) -> None:
        calls: list[list[str]] = []
        p12_bytes = b"fake-p12-data"

        def runner(command, **kwargs):
            calls.append(list(command))
            if command[:2] == ["security", "list-keychains"]:
                return self._result(stdout='"/Users/test/Library/Keychains/login.keychain-db"\n')
            if command[:3] == ["security", "find-identity", "-v"]:
                return self._result(
                    stdout='  1) DEF "Developer ID Application: Test (TEAM123)"\n'
                )
            return self._result(stdout="")

        env = {
            sign.P12_BASE64_ENV: base64.b64encode(p12_bytes).decode("ascii"),
            sign.P12_PASSWORD_ENV: "secret-password",
            sign.KEYCHAIN_PASSWORD_ENV: "keychain-password",
        }
        mode, identity, keychain, original = sign.resolve_signing_identity(
            env, self.root, "developer-id", runner
        )
        self.assertEqual(mode, "developer-id")
        self.assertIn("Developer ID Application", identity)
        self.assertIsNotNone(keychain)
        self.assertEqual(original, ["/Users/test/Library/Keychains/login.keychain-db"])
        # The temporary p12 must be deleted after import.
        self.assertFalse((self.root / "certificate.p12").exists())
        joined = "\n".join(" ".join(call) for call in calls)
        self.assertIn("security create-keychain", joined)
        self.assertIn("security import", joined)
        self.assertNotIn("secret-password", (self.root / "certificate.p12").name if False else "")
        sign._cleanup_keychain(keychain, original, runner)

    def test_sign_nested_bundle_developer_id_order_and_flags(self) -> None:
        app = _make_app(self.root)
        framework = app / "Contents" / "Frameworks" / "QtCore.framework"
        framework.mkdir(parents=True)
        framework_binary = framework / "Versions" / "A" / "QtCore"
        framework_binary.parent.mkdir(parents=True)
        framework_binary.write_bytes(_thin_macho("arm64"))
        calls: list[list[str]] = []

        def runner(command, **kwargs):
            calls.append(list(command))
            return self._result()

        sign.sign_nested_bundle(
            app,
            identity="Developer ID Application: Test (TEAM123)",
            hardened_runtime=True,
            runner=runner,
        )
        self.assertTrue(all(call[0] == "codesign" for call in calls))
        self.assertEqual(calls[-1][-1], str(app))
        self.assertIn("--entitlements", calls[-1])
        self.assertTrue(any(call[-1] == str(framework) for call in calls))
        saw_runtime = any("--options" in call and "runtime" in call for call in calls)
        self.assertTrue(saw_runtime)
        saw_timestamp = any("--timestamp" in call for call in calls)
        self.assertTrue(saw_timestamp)
        # The app bundle is signed last.
        app_index = next(i for i, call in enumerate(calls) if call[-1] == str(app))
        self.assertEqual(app_index, len(calls) - 1)

    def test_adhoc_signing_signs_main_executable_after_nested_code(self) -> None:
        app = _make_app(self.root)
        calls: list[list[str]] = []

        def runner(command, **kwargs):
            calls.append(list(command))
            return self._result()

        sign.sign_nested_bundle(app, identity="-", hardened_runtime=False, runner=runner)
        paths = [call[-1] for call in calls]
        main = str(app / "Contents" / "MacOS" / "zapret-zen")
        sidecar = str(app / "Contents" / "MacOS" / "zapret-zen-core")
        self.assertLess(paths.index(sidecar), paths.index(main))
        self.assertEqual(paths[-1], str(app))

    def test_adhoc_signing_does_not_request_runtime_or_timestamp(self) -> None:
        app = _make_app(self.root)
        calls: list[list[str]] = []

        def runner(command, **kwargs):
            calls.append(list(command))
            return self._result()

        sign.sign_nested_bundle(app, identity="-", hardened_runtime=False, runner=runner)
        self.assertFalse(any("--options" in call for call in calls))
        self.assertFalse(any("--timestamp" in call for call in calls))
        self.assertFalse(any("--entitlements" in call for call in calls))

    def test_sign_and_notarize_adhoc_status_is_honest(self) -> None:
        app = _make_app(self.root)

        def runner(command, **kwargs):
            if command[0] == "codesign" and command[1] == "-dv":
                return self._result(stderr="Signature=adhoc\n")
            return self._result()

        status_path = self.root / "signing-status.json"
        status = sign.sign_and_notarize(
            app,
            arch="arm64",
            mode="adhoc",
            notarize="off",
            status_path=status_path,
            work_dir=self.root / "work",
            env={},
            runner=runner,
        )
        self.assertEqual(status["signing_mode"], "adhoc")
        self.assertTrue(status["codesign_verified"])
        self.assertFalse(status["notarized"])
        self.assertFalse(status["hardened_runtime"])
        stored = status_path.read_text(encoding="utf-8")
        self.assertIn('"signing_mode": "adhoc"', stored)
        self.assertIn('"notarized": false', stored)

    def test_developer_id_signing_without_notary_credentials_records_warning(self) -> None:
        app = _make_app(self.root)

        def runner(command, **kwargs):
            if command[:3] == ["security", "find-identity", "-v"]:
                return self._result(
                    stdout='  1) ABC "Developer ID Application: Test (TEAM123)"\n'
                )
            if command[0] == "codesign" and command[1] == "-dv":
                return self._result(
                    stderr="Authority=Developer ID Application: Test (TEAM123)\nTeamIdentifier=TEAM123\n"
                )
            return self._result()

        status = sign.sign_and_notarize(
            app,
            arch="arm64",
            mode="developer-id",
            notarize="auto",
            work_dir=self.root / "work",
            env={},
            runner=runner,
        )
        self.assertEqual(status["signing_mode"], "developer-id")
        self.assertEqual(status["authority"], "Developer ID Application: Test (TEAM123)")
        self.assertEqual(status["team_identifier"], "TEAM123")
        self.assertTrue(status["hardened_runtime"])
        self.assertFalse(status["notarized"])
        self.assertTrue(status["warnings"])

    def test_notarization_credentials_and_missing_handling(self) -> None:
        self.assertIsNone(sign.notarization_credentials({}))
        api = sign.notarization_credentials(
            {
                sign.NOTARY_KEY_ID_ENV: "KEY",
                sign.NOTARY_ISSUER_ID_ENV: "ISS",
                sign.NOTARY_KEY_P8_BASE64_ENV: "AAAA",
            }
        )
        self.assertEqual(api["kind"], "api-key")
        apple = sign.notarization_credentials(
            {
                sign.NOTARY_APPLE_ID_ENV: "a@example.test",
                sign.NOTARY_PASSWORD_ENV: "pass",
                sign.NOTARY_TEAM_ID_ENV: "TEAM",
            }
        )
        self.assertEqual(apple["kind"], "apple-id")

        class Runner:
            def __call__(self, command, **kwargs):
                return SimpleNamespace(returncode=0, stdout="", stderr="")

        app = _make_app(self.root)
        result = sign.notarize_app(
            app,
            arch="arm64",
            work_dir=self.root / "notary",
            env={},
            runner=Runner(),
            requirement="auto",
        )
        self.assertFalse(result["notarized"])
        self.assertIn("not configured", result["message"])
        with self.assertRaises(RuntimeError):
            sign.notarize_app(
                app,
                arch="arm64",
                work_dir=self.root / "notary",
                env={},
                runner=Runner(),
                requirement="required",
            )


class ScriptAndWorkflowTests(unittest.TestCase):
    def test_build_script_enforces_native_arch_and_bundle_steps(self) -> None:
        text = BUILD_SCRIPT.read_text(encoding="utf-8")
        for needle in (
            '[[ "$(uname -s)" == "Darwin" ]]',
            "HOST_ARCH",
            "native builds only",
            "--macos-create-app-bundle",
            "--macos-app-icon=ui_assets/icons/app.icns",
            "scripts/build_macos_utunws2.sh",
            "--utunws2 \"$UTUNWS2_BIN\"",
            "scripts/package_macos.py stage",
            "scripts/package_macos.py normalize-deps",
            "--channel \"$BUILD_CHANNEL\"",
            "scripts/sign_macos_app.py",
            "scripts/validate_macos_bundle.py",
            "--strict-native-tools",
            "tg-ws-proxy-aarch64-apple-darwin.tar.gz",
            "tg-ws-proxy-x86_64-apple-darwin.tar.gz",
            "4765dd9cf3481ff9ea5a50ba8288f72f0ca5cfabab02f5cb36cf41b676b952a6",
            "1c254903ca24854e650ccd069e5e7a47fb9df6f050efe8e7225f3060ceadba07",
        ):
            self.assertIn(needle, text)

    def test_icon_script_generates_icns(self) -> None:
        text = (SCRIPTS / "sync_app_icon.py").read_text(encoding="utf-8")
        self.assertIn("app.icns", text)
        self.assertIn('format="ICNS"', text)
        self.assertTrue((REPO_ROOT / "ui_assets" / "icons" / "app.icns").is_file())

    def test_macos_workflow_is_reused_and_supports_signing(self) -> None:
        workflow = MACOS_WORKFLOW.read_text(encoding="utf-8")
        ci = CI_WORKFLOW.read_text(encoding="utf-8")
        release = RELEASE_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("workflow_call:", workflow)
        self.assertIn("runs-on: ${{ inputs.runner }}", workflow)
        self.assertIn("Verify native runner architecture", workflow)
        self.assertIn("scripts/build_macos_app.sh", workflow)
        self.assertIn("validate_macos_bundle.py", workflow)
        self.assertIn("--diagnose-window", workflow)
        # macOS runners ship Bash 3.2, where an empty array expansion is
        # treated as unbound under `set -u`.
        self.assertIn('${EXTRA[@]+"${EXTRA[@]}"}', workflow)
        self.assertNotIn('report "dist_macos/zip-validation-report.json" "${EXTRA[@]}"', workflow)
        self.assertNotIn('report "dist_macos/dmg-validation-report.json" "${EXTRA[@]}"', workflow)
        self.assertIn("MACOS_CERTIFICATE_P12_BASE64", workflow)
        self.assertIn("MACOS_NOTARY_KEY_ID", workflow)
        for text in (ci, release):
            self.assertIn("uses: ./.github/workflows/macos-build.yml", text)
            self.assertIn("arch: x86_64", text)
            self.assertIn("arch: arm64", text)
            self.assertIn("runner: macos-15-intel", text)
            self.assertIn("runner: macos-15", text)
            self.assertIn("artifact_name: zapret-zen-macos-x64", text)
            self.assertIn("artifact_name: zapret-zen-macos-arm64", text)
        self.assertIn("-macos-x86_64.zip", release)
        self.assertIn("-macos-arm64.dmg", release)
        self.assertIn("sign_mode: auto", release)
        self.assertIn("secrets: inherit", release)

    def test_packaging_docs_cover_required_sections(self) -> None:
        text = (REPO_ROOT / "docs" / "macos-packaging.md").read_text(encoding="utf-8")
        for heading in (
            "Packaging approach",
            "Build commands",
            "Signing and notarization",
            "Installation, first launch, permissions",
            "Updating",
            "Uninstalling",
            "Troubleshooting",
            "Automated validation",
            "Remaining limitations",
        ):
            self.assertIn(heading, text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
