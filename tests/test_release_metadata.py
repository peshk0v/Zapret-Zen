"""Release channel resolution: beta numbering and stable guards.

Runs ``.github/scripts/resolve_release.py`` against a throw-away git repository
so the workflow contract is checked without touching the real tags.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / ".github" / "scripts" / "resolve_release.py"
LABEL_SCRIPT = REPO_ROOT / ".github" / "scripts" / "label_release_assets.py"
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=cwd, text=True, capture_output=True, check=False
    )


@unittest.skipUnless(shutil.which("git"), "git is required")
class ReleaseChannelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.origin = self.root / "origin.git"

        self._git("init", "-q", "-b", "main")
        self._git("config", "user.email", "release@example.invalid")
        self._git("config", "user.name", "Release Test")
        (self.repo / "file.txt").write_text("one\n", encoding="utf-8")
        self._git("add", "file.txt")
        self._git("commit", "-qm", "one")
        self._git("tag", "3.0")
        (self.repo / "file.txt").write_text("two\n", encoding="utf-8")
        self._git("commit", "-qam", "two")
        self._git("tag", "3.0b1")
        self._git("tag", "3.1")

        self._git("checkout", "-qb", "beta")
        (self.repo / "file.txt").write_text("three\n", encoding="utf-8")
        self._git("commit", "-qam", "three")
        self.beta_sha = self._rev("HEAD")
        self.main_sha = self._rev("main")

        self._git("init", "-q", "--bare", str(self.origin))
        self._git("remote", "add", "origin", str(self.origin))
        self._git("push", "-q", "origin", "main", "beta", "--tags")

        shutil.copy2(SCRIPT, self.repo / "resolve_release.py")

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return _git(self.repo, *args)

    def _rev(self, ref: str) -> str:
        return self._git("rev-parse", ref).stdout.strip()

    def _resolve(self, **env: str) -> tuple[int, dict[str, str], str]:
        output = self.root / "github_output"
        output.write_text("", encoding="utf-8")
        base_env = {
            "PATH": os.environ.get("PATH", ""),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_SHA": self.main_sha,
            "STABLE_BRANCH": "main",
            "BETA_BRANCH": "beta",
            "INPUT_VERSION": "",
            "INPUT_BETA": "false",
        }
        base_env.update(env)
        result = subprocess.run(
            [sys.executable, "resolve_release.py"],
            cwd=self.repo,
            env=base_env,
            text=True,
            capture_output=True,
            check=False,
        )
        values: dict[str, str] = {}
        for line in output.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            values[key] = value
        return result.returncode, values, result.stdout + result.stderr

    def test_beta_dispatched_from_beta_numbers_the_next_prerelease(self) -> None:
        code, values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="beta",
            GITHUB_SHA=self.beta_sha,
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["tag"], "3.1b1")
        self.assertEqual(values["name"], "3.1 BETA 1")
        self.assertEqual(values["channel"], "beta")
        self.assertEqual(values["prerelease"], "true")
        self.assertEqual(values["aur_package"], "zapret-zen-beta-bin")

    def test_beta_derives_the_base_from_the_highest_tag(self) -> None:
        self._git("tag", "3.2b2", self.beta_sha)
        self._git("push", "-q", "origin", "3.2b2")
        code, values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="beta",
            GITHUB_SHA=self.beta_sha,
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["channel"], "beta")
        self.assertEqual(values["version"], "3.2b3")
        self.assertEqual(values["name"], "3.2 BETA 3")

    def test_beta_accepts_an_explicit_new_base(self) -> None:
        code, values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="beta",
            GITHUB_SHA=self.beta_sha,
            INPUT_VERSION="4.0",
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["tag"], "4.0b1")

    def test_stable_release_requires_a_version(self) -> None:
        code, _values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="main",
        )
        self.assertNotEqual(code, 0)
        self.assertIn("version is required for a stable release", log)

    def test_stable_release_from_main(self) -> None:
        code, values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="main",
            INPUT_VERSION="3.2",
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["tag"], "3.2")
        self.assertEqual(values["name"], "3.2")
        self.assertEqual(values["channel"], "stable")
        self.assertEqual(values["aur_package"], "zapret-zen-bin")

    def test_beta_checkbox_on_main_publishes_a_prerelease(self) -> None:
        code, values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="main",
            GITHUB_SHA=self.main_sha,
            INPUT_VERSION="3.2",
            INPUT_BETA="true",
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["tag"], "3.2b1")
        self.assertEqual(values["version"], "3.2b1")
        self.assertEqual(values["name"], "3.2 BETA 1")
        self.assertEqual(values["channel"], "beta")
        self.assertEqual(values["prerelease"], "true")
        self.assertEqual(values["aur_package"], "zapret-zen-beta-bin")
        self.assertEqual(values["create_tag"], "true")

    def test_beta_checkbox_on_main_derives_the_next_number_without_a_version(self) -> None:
        code, values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="main",
            GITHUB_SHA=self.main_sha,
            INPUT_BETA="true",
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["tag"], "3.1b1")
        self.assertEqual(values["channel"], "beta")

    def test_beta_checkbox_on_main_continues_the_beta_number(self) -> None:
        self._git("tag", "3.2b2")
        self._git("push", "-q", "origin", "3.2b2")
        code, values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="main",
            GITHUB_SHA=self.main_sha,
            INPUT_VERSION="3.2",
            INPUT_BETA="true",
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["tag"], "3.2b3")

    def test_beta_checkbox_false_on_main_stays_stable(self) -> None:
        code, values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="main",
            INPUT_VERSION="3.2",
            INPUT_BETA="false",
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["channel"], "stable")
        self.assertEqual(values["prerelease"], "false")

    def test_release_from_a_feature_branch_is_rejected(self) -> None:
        code, _values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="feature",
            GITHUB_SHA=self.beta_sha,
        )
        self.assertNotEqual(code, 0)
        self.assertIn("Releases are dispatched from", log)

    def test_beta_tag_pushed_from_a_main_commit_is_accepted(self) -> None:
        code, values, log = self._resolve(
            EVENT_NAME="push",
            REF_NAME="3.0b1",
            GITHUB_SHA=self._rev("3.0b1"),
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["channel"], "beta")
        self.assertEqual(values["name"], "3.0 BETA 1")

    def test_stable_tag_pushed_from_a_beta_commit_is_rejected(self) -> None:
        self._git("tag", "9.9")
        code, _values, log = self._resolve(
            EVENT_NAME="push",
            REF_NAME="9.9",
            GITHUB_SHA=self.beta_sha,
        )
        self.assertNotEqual(code, 0)
        self.assertIn("is not on origin/main", log)

    def test_dispatched_stable_release_finds_prev_tag_without_git_identity(self) -> None:
        self._git("config", "--unset-all", "user.name")
        self._git("config", "--unset-all", "user.email")
        home = self.root / "empty-home"
        home.mkdir()
        code, values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="main",
            GITHUB_SHA=self.main_sha,
            INPUT_VERSION="3.2",
            HOME=str(home),
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["tag"], "3.2")
        self.assertEqual(values["create_tag"], "true")
        self.assertEqual(values["prev_tag"], "3.0")
        self.assertEqual(self._git("tag", "--list", "3.2").stdout.strip(), "")


class ReleaseAssetWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.labels_script = _load_module("label_release_assets", LABEL_SCRIPT)

    def test_asset_labels_and_order_are_windows_then_linux(self) -> None:
        labels = self.labels_script.release_asset_labels("3.2b2")
        self.assertEqual(
            list(labels.items()),
            [
                ("install_zapretzen_3.2b2_universal.exe", "Windows Installer"),
                ("zapret_zen_3.2b2_portable_win_x64.zip", "Windows Portable x64"),
                ("zapret_zen_3.2b2_portable_win_arm64.zip", "Windows Portable ARM64"),
                ("install.sh", "Linux Installer"),
                ("zapret-zen-v3.2b2-linux-x86_64.deb", "Linux DEB"),
                ("zapret-zen-v3.2b2-linux-x86_64.rpm", "Linux RPM"),
                ("zapret-zen-v3.2b2-linux-x86_64.tar.gz", "Linux TAR GZ"),
                ("Zapret-Zen-x86_64.AppImage", "Linux APPIMAGE"),
                ("zapret-zen-v3.2b2-linux-aarch64.deb", "Linux DEB ARM64"),
                ("zapret-zen-v3.2b2-linux-aarch64.rpm", "Linux RPM ARM64"),
                ("zapret-zen-v3.2b2-linux-aarch64.tar.gz", "Linux TAR GZ ARM64"),
                ("Zapret-Zen-aarch64.AppImage", "Linux APPIMAGE ARM64"),
                ("zapret-zen-v3.2b2-macos-x86_64.dmg", "macOS Intel DMG"),
                ("zapret-zen-v3.2b2-macos-x86_64.zip", "macOS Intel ZIP"),
                ("zapret-zen-v3.2b2-macos-arm64.dmg", "macOS ARM64 DMG"),
                ("zapret-zen-v3.2b2-macos-arm64.zip", "macOS ARM64 ZIP"),
            ],
        )

    def test_apply_asset_labels_patches_every_release_asset(self) -> None:
        version = "3.2b2"
        labels = self.labels_script.release_asset_labels(version)
        calls: list[tuple[str, str, dict | None]] = []
        assets = [
            {"id": 100 + index, "name": name}
            for index, name in enumerate(labels)
        ]

        def fake_request(url: str, *, token: str, method: str = "GET", payload=None):
            self.assertEqual(token, "test-token")
            calls.append((method, url, payload))
            if method == "GET":
                return {"assets": assets}
            return {"label": payload["label"]}

        labeled = self.labels_script.apply_asset_labels(
            "https://api.example.test/",
            "owner/repo",
            "3.2b2",
            version,
            "test-token",
            request_json=fake_request,
        )
        self.assertEqual(labeled, list(labels))
        self.assertEqual(calls[0][0], "GET")
        self.assertTrue(calls[0][1].endswith("/repos/owner/repo/releases/tags/3.2b2"))
        patch_calls = [call for call in calls if call[0] == "PATCH"]
        self.assertEqual(len(patch_calls), len(labels))
        for index, (asset_name, label) in enumerate(labels.items()):
            method, url, payload = patch_calls[index]
            self.assertEqual(method, "PATCH")
            self.assertTrue(url.endswith(f"/releases/assets/{100 + index}"))
            self.assertEqual(payload, {"label": label})

    def test_release_workflow_orders_windows_before_linux_and_labels_assets(self) -> None:
        text = RELEASE_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("preserve_order: true", text)
        self.assertIn("python3 .github/scripts/label_release_assets.py", text)
        self.assertIn("build-macos-x64", text)
        self.assertIn("build-macos-arm64", text)
        self.assertIn("uses: ./.github/workflows/macos-build.yml", text)
        self.assertIn("-macos-x86_64.zip", text)
        self.assertIn("-macos-x86_64.dmg", text)
        self.assertIn("-macos-arm64.zip", text)
        self.assertIn("-macos-arm64.dmg", text)
        section = text[text.index("Publish release with all assets"):]
        order = [
            line.strip()
            for line in section.splitlines()
            if line.strip().startswith("dist/")
        ]
        expected = [
            "dist/install_zapretzen_${{ needs.prepare.outputs.version }}_universal.exe",
            "dist/zapret_zen_${{ needs.prepare.outputs.version }}_portable_win_x64.zip",
            "dist/zapret_zen_${{ needs.prepare.outputs.version }}_portable_win_arm64.zip",
            "dist/install.sh",
            "dist/zapret-zen-v${{ needs.prepare.outputs.version }}-linux-x86_64.deb",
            "dist/zapret-zen-v${{ needs.prepare.outputs.version }}-linux-x86_64.rpm",
            "dist/zapret-zen-v${{ needs.prepare.outputs.version }}-linux-x86_64.tar.gz",
            "dist/Zapret-Zen-x86_64.AppImage",
            "dist/zapret-zen-v${{ needs.prepare.outputs.version }}-linux-aarch64.deb",
            "dist/zapret-zen-v${{ needs.prepare.outputs.version }}-linux-aarch64.rpm",
            "dist/zapret-zen-v${{ needs.prepare.outputs.version }}-linux-aarch64.tar.gz",
            "dist/Zapret-Zen-aarch64.AppImage",
            "dist/zapret-zen-v${{ needs.prepare.outputs.version }}-macos-x86_64.zip",
            "dist/zapret-zen-v${{ needs.prepare.outputs.version }}-macos-x86_64.dmg",
            "dist/zapret-zen-v${{ needs.prepare.outputs.version }}-macos-arm64.zip",
            "dist/zapret-zen-v${{ needs.prepare.outputs.version }}-macos-arm64.dmg",
            "dist/SHA256SUMS.txt",
            "dist/README_RELEASE.txt",
        ]
        self.assertEqual(order, expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
