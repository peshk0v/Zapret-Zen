"""Static contracts for multi-platform CI/CD, beta distribution and reporting."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
BETA_RESOLVER_PATH = REPO_ROOT / ".github" / "scripts" / "resolve_macos_beta.py"


def _load_beta_resolver():
    spec = importlib.util.spec_from_file_location(
        "resolve_macos_beta", BETA_RESOLVER_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CiMatrixTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        self.core_macos = (WORKFLOWS / "core-macos.yml").read_text(encoding="utf-8")
        self.macos_build = (WORKFLOWS / "macos-build.yml").read_text(encoding="utf-8")
        self.macos_beta = (WORKFLOWS / "macos-beta.yml").read_text(encoding="utf-8")
        self.linux_build = (WORKFLOWS / "linux-build.yml").read_text(encoding="utf-8")
        self.core_linux = (WORKFLOWS / "core-linux.yml").read_text(encoding="utf-8")
        self.core_windows = (WORKFLOWS / "core-windows.yml").read_text(encoding="utf-8")
        self.windows_build = (WORKFLOWS / "windows-build.yml").read_text(encoding="utf-8")
        self.release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")

    def test_six_platform_matrix_uses_native_runners(self) -> None:
        for needle in (
            "  core-linux:",
            "runner: ubuntu-latest",
            "  core-linux-arm64:",
            "runner: ubuntu-24.04-arm",
            "  core-macos-arm64:",
            "runner: macos-15",
            "arch: arm64",
            "  core-macos-x64:",
            "runner: macos-15-intel",
            "arch: x86_64",
            "  core-windows:",
            "runner: windows-latest",
            "  core-windows-arm64:",
            "runner: windows-11-arm",
            "  build-windows-x64:",
            "  build-windows-arm64:",
            "artifact_name: zapret-zen-linux-x64",
            "artifact_name: zapret-zen-linux-arm64",
            "artifact_name: zapret-zen-macos-x64",
            "artifact_name: zapret-zen-macos-arm64",
        ):
            self.assertIn(needle, self.ci)
        self.assertGreaterEqual(self.ci.count("uses: ./.github/workflows/core-macos.yml"), 2)
        self.assertGreaterEqual(self.ci.count("uses: ./.github/workflows/macos-build.yml"), 2)
        self.assertGreaterEqual(self.ci.count("uses: ./.github/workflows/core-windows.yml"), 2)
        self.assertGreaterEqual(self.ci.count("uses: ./.github/workflows/windows-build.yml"), 2)
        for workflow in (self.core_windows, self.windows_build):
            self.assertIn("workflow_call:", workflow)
            self.assertIn("runs-on: ${{ inputs.runner }}", workflow)
            self.assertIn("Verify native Windows runner architecture", workflow)
            self.assertIn("Swatinem/rust-cache@v2", workflow)
        for needle in (
            "cargo fmt --all --check",
            "cargo clippy --workspace --all-targets -- -D warnings",
            "cargo test --workspace",
            "maturin build --release",
            "Python routing UI tests",
        ):
            self.assertIn(needle, self.core_windows)
        for needle in (
            "arch: ${{ inputs.msvc_arch }}",
            "Get-PeMachine",
            "0xAA64",
            "0x8664",
            "Verify Rust core, PE architecture and channel metadata in the Windows dist",
            "Upload build artifacts",
        ):
            self.assertIn(needle, self.windows_build)
        self.assertNotIn("continue-on-error:", self.ci)
        self.assertNotIn("continue-on-error:", self.core_macos)
        self.assertNotIn("continue-on-error:", self.macos_build)

    def test_native_core_jobs_test_touchbar_and_verify_binaries(self) -> None:
        for needle in (
            "workflow_call:",
            "runs-on: ${{ inputs.runner }}",
            "Verify native macOS runner architecture",
            "Swatinem/rust-cache@v2",
            'cache: "pip"',
            "cargo fmt --all --check",
            "cargo clippy --workspace --all-targets -- -D warnings",
            "cargo test --workspace",
            "maturin build --release",
            "Build Rust sidecar and verify binary architectures and dependencies",
            "lipo -archs",
            "otool -L",
            "tests.test_macos_touchbar",
            "Touch Bar automated tests (mocked AppKit; physical hardware NOT tested)",
            "Full Python test suite (native macOS ${{ inputs.arch }})",
            "requires an Intel MacBook Pro with physical Touch Bar hardware",
        ):
            self.assertIn(needle, self.core_macos)
        for needle in (
            "Verify native Linux runner architecture",
            "Swatinem/rust-cache@v2",
            'cache: "pip"',
        ):
            self.assertIn(needle, self.linux_build)
        self.assertIn("Swatinem/rust-cache@v2", self.core_linux)

    def test_macos_build_verifies_bundle_architectures_dependencies_and_channel(self) -> None:
        for needle in (
            "Verify native runner architecture",
            "Swatinem/rust-cache@v2",
            'cache: "pip"',
            "build_channel:",
            "BUILD_CHANNEL: ${{ inputs.build_channel }}",
            '--channel "$BUILD_CHANNEL"',
            "Verify native Mach-O architectures, dependencies and build channel",
            "lipo -archs",
            "otool -L",
            "validate_macos_bundle.py",
            "--diagnose-window",
            "Record macOS platform validation status",
            "requires Intel MacBook Pro with Touch Bar",
            "AWAITING EXTERNAL BETA FEEDBACK",
            "SHA256SUMS-macos-${ARCH}.txt",
            "MACOS-BETA-TESTING.md",
            '"--prerelease"'.replace('"', ""),
            "--notes-file",
        ):
            self.assertIn(needle, self.macos_build)

    def test_ci_report_job_distinguishes_all_validation_states(self) -> None:
        for needle in (
            "  ci-status:",
            "if: always()",
            "needs:",
            "- core-linux",
            "- core-linux-arm64",
            "- core-macos-arm64",
            "- core-macos-x64",
            "- core-windows",
            "- core-windows-arm64",
            "- build-windows-x64",
            "- build-windows-arm64",
            "- build-linux-x64",
            "- build-linux-arm64",
            "- build-macos-x64",
            "- build-macos-arm64",
            "FAILED",
            "SKIPPED (not validated)",
            "PASSED",
            "NOT RUN",
            "PENDING",
            "AWAITING EXTERNAL BETA FEEDBACK",
            "Physical Touch Bar validation",
            '("Windows", "ARM64", ["core-windows-arm64", "build-windows-arm64"]',
            "Hosted ARM64 VM runner only",
            "does **not** mean full platform validation",
            "sys.exit(1 if failed_any else 0)",
            "ci-status-report.json",
        ):
            self.assertIn(needle, self.ci)
        self.assertIn("contents: read", self.ci)
        self.assertNotIn("contents: write", self.ci)

    def test_ci_report_generator_maps_jobs_to_their_own_platform(self) -> None:
        marker = "          python3 - <<'PY'\n"
        start = self.ci.index(marker) + len(marker)
        end = self.ci.index("\n          PY", start)
        script = textwrap.dedent(self.ci[start:end])
        job_names = [
            "core-windows",
            "build-windows-x64",
            "core-windows-arm64",
            "build-windows-arm64",
            "core-linux",
            "build-linux-x64",
            "core-linux-arm64",
            "build-linux-arm64",
            "core-macos-arm64",
            "build-macos-arm64",
            "core-macos-x64",
            "build-macos-x64",
        ]
        needs = {name: {"result": "success"} for name in job_names}
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env.update(
                {
                    "NEEDS_JSON": json.dumps(needs),
                    "RUN_URL": "https://example.invalid/run",
                    "COMMIT_SHA": "abc123",
                    "EVENT_NAME": "push",
                    "REF_NAME": "feat/macos-support",
                    "GITHUB_STEP_SUMMARY": str(Path(tmp) / "summary.md"),
                }
            )
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(
                (Path(tmp) / "ci-status-report.json").read_text(encoding="utf-8")
            )

        actual = {
            (row["platform"], row["arch"]): row["jobs"]
            for row in report["platforms"]
        }
        expected = {
            ("Windows", "x86_64"): {
                "core-windows": "success",
                "build-windows-x64": "success",
            },
            ("Windows", "ARM64"): {
                "core-windows-arm64": "success",
                "build-windows-arm64": "success",
            },
            ("Linux", "x86_64"): {
                "core-linux": "success",
                "build-linux-x64": "success",
            },
            ("Linux", "ARM64"): {
                "core-linux-arm64": "success",
                "build-linux-arm64": "success",
            },
            ("macOS", "ARM64"): {
                "core-macos-arm64": "success",
                "build-macos-arm64": "success",
            },
            ("macOS", "x86_64"): {
                "core-macos-x64": "success",
                "build-macos-x64": "success",
            },
        }
        self.assertEqual(actual, expected)
        self.assertEqual(report["overall"], "automated_passed")
        self.assertEqual(report["all_jobs"], {name: "success" for name in job_names})

    def test_beta_workflow_is_intel_only_prerelease_and_beta_versioned(self) -> None:
        for needle in (
            "workflow_dispatch:",
            "Beta version like 3.3b3",
            "stable versions are rejected",
            "python3 .github/scripts/resolve_macos_beta.py",
            "uses: ./.github/workflows/macos-build.yml",
            "arch: x86_64",
            "runner: macos-15-intel",
            "artifact_name: zapret-zen-macos-x64-intel-beta",
            "build_channel: beta",
            "sign_mode: auto",
            "notarize: auto",
            "publish_prerelease: true",
            "prerelease_tag: ${{ needs.prepare.outputs.tag }}",
            "prerelease_title: ${{ needs.prepare.outputs.title }}",
            "secrets: inherit",
        ):
            self.assertIn(needle, self.macos_beta)
        self.assertIn("permissions:\n      contents: write", self.macos_beta)

    def test_release_syncs_mods_from_official_zapret_mods_before_builds(self) -> None:
        self.assertIn("  sync-mods:", self.release)
        self.assertIn("repository: peshk0v/Zapret-Mods", self.release)
        self.assertIn("ref: main", self.release)
        self.assertIn("scripts/sync_zapret_mods.py", self.release)
        self.assertIn("scripts/import_zapret_mods.py", self.release)
        self.assertIn("--allow-other-commit", self.release)
        self.assertIn("name: synced-mods", self.release)
        self.assertEqual(self.release.count("- sync-mods"), 6)
        self.assertEqual(self.release.count("mods_artifact: synced-mods"), 4)
        self.assertIn("inputs.mods_artifact", self.linux_build)
        self.assertIn("inputs.mods_artifact", self.macos_build)
        self.assertIn("Download synced mods", self.linux_build)
        self.assertIn("Download synced mods", self.macos_build)
        self.assertIn("Apply synced mods", self.release)

    def test_release_passes_resolved_channel_to_all_platform_builds(self) -> None:
        self.assertEqual(
            self.release.count("build_channel: ${{ needs.prepare.outputs.channel }}"),
            4,
        )
        self.assertIn("artifact_name: zapret-zen-macos-x64", self.release)
        self.assertIn("artifact_name: zapret-zen-macos-arm64", self.release)
        self.assertIn("build_channel: development", self.ci)
        self.assertNotIn("build_channel: ci", self.ci)
        self.assertIn("BUILD_CHANNEL: ${{ needs.prepare.outputs.channel }}", self.release)
        self.assertIn("-Channel $env:BUILD_CHANNEL", self.release)
        self.assertIn("-Channel development", self.windows_build)
        self.assertIn("build_channel: development", self.ci)
        self.assertIn('--channel "$CHANNEL"', self.release)
        self.assertIn("BUILD_CHANNEL: ${{ inputs.build_channel }}", self.linux_build)
        linux_script = (
            REPO_ROOT / "scripts" / "build_linux_bundle.sh"
        ).read_text(encoding="utf-8")
        self.assertIn('--channel "$BUILD_CHANNEL"', linux_script)


class BetaVersionResolutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.resolver = _load_beta_resolver()

    def test_explicit_beta_version_and_marking(self) -> None:
        result = self.resolver.resolve("v3.3b3", "intel-1")
        self.assertEqual(result["version"], "3.3b3")
        self.assertEqual(result["tag"], "macos-beta-3.3b3-intel-1")
        self.assertIn("macOS Intel Beta", result["title"])
        self.assertIn("intel-1", result["title"])

    def test_stable_version_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.resolver.parse_beta_version("3.3")
        with self.assertRaises(ValueError):
            self.resolver.resolve("3.3", "intel-1")
        with self.assertRaises(ValueError):
            self.resolver.resolve("3.3b3", "bad id")

    def test_next_beta_derivation_never_picks_stable(self) -> None:
        self.assertEqual(
            self.resolver.next_beta_version(
                ["3.2", "3.3b1", "3.3b2", "v3.3b4", "not-a-version"]
            ),
            "3.3b5",
        )
        self.assertEqual(
            self.resolver.next_beta_version(["3.3b2", "3.4"]),
            "3.4b1",
        )
        with self.assertRaises(ValueError):
            self.resolver.next_beta_version(["garbage"])

    def test_workflow_description_keeps_stable_rejection_message(self) -> None:
        beta = (WORKFLOWS / "macos-beta.yml").read_text(encoding="utf-8")
        self.assertIn("with bN; stable versions are rejected", beta)
        self.assertIn("resolve_macos_beta.py", beta)


class BetaDocumentationAndToolingTests(unittest.TestCase):
    def test_beta_guide_covers_install_checklist_troubleshooting_logs_reporting(self) -> None:
        guide = (REPO_ROOT / "docs" / "macos-beta-testing.md").read_text(encoding="utf-8")
        for heading in (
            "Installation instructions",
            "Testing checklist",
            "Troubleshooting",
            "Collecting application logs",
            "Reporting issues",
            "Update channel policy",
            "Hardware and results tracking",
        ):
            self.assertIn(heading, guide)
        for needle in (
            "macOS Intel (x86_64)",
            "macOS ARM64 (Apple Silicon)",
            "Intel MacBook Pro",
            "Touch Bar",
            "AWAITING EXTERNAL BETA FEEDBACK",
            "NOT RUN",
            "GitHub Actions artifacts",
            "GitHub Releases",
            "xattr -dr com.apple.quarantine",
            "collect_macos_beta_logs.sh",
            "ZAPRET_ZEN_TOUCHBAR=0",
        ):
            self.assertIn(needle, guide)

    def test_ci_matrix_doc_documents_runners_limits_and_test_categories(self) -> None:
        doc = (REPO_ROOT / "docs" / "ci-testing-matrix.md").read_text(encoding="utf-8")
        for needle in (
            "Windows | x86_64",
            "Windows | ARM64",
            "Linux | x86_64",
            "Linux | ARM64",
            "macOS | ARM64",
            "macOS | x86_64",
            "macos-15-intel",
            "macos-15",
            "ubuntu-24.04-arm",
            "windows-latest",
            "public repositories",
            "private",
            "Automated tests passed",
            "Automated tests failed",
            "Tests skipped because of runner limitations",
            "Tests requiring physical hardware",
            "Tests awaiting external beta feedback",
            "AUTOMATED CI PASSED",
            "physical hardware",
            "scripts/smoke_macos_capture.py",
            "PF `route-to` anchor",
        ):
            self.assertIn(needle, doc)

    def test_log_collector_and_issue_template_exist(self) -> None:
        script = (REPO_ROOT / "scripts" / "collect_macos_beta_logs.sh").read_text(
            encoding="utf-8"
        )
        for needle in (
            "sw_vers",
            "uname -m",
            "sysctl -n hw.model",
            "plutil -p",
            "codesign -dv",
            "xattr -l",
            "Library/Logs/Zapret-Zen",
            "networking-state.json",
            "tar -czf",
        ):
            self.assertIn(needle, script)
        template = (
            REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "macos-beta-report.yml"
        ).read_text(encoding="utf-8")
        for needle in (
            "macos-beta",
            "Intel (x86_64)",
            "Apple Silicon (ARM64)",
            "Touch Bar",
            "macOS version",
            "Beta version",
            "Attach the log bundle",
        ):
            self.assertIn(needle, template)

    def test_no_committed_private_keys_or_plaintext_secrets(self) -> None:
        for path in WORKFLOWS.glob("*.yml"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("BEGIN PRIVATE KEY", text, path.name)
            self.assertNotIn("-----BEGIN RSA", text, path.name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
