"""Release channel resolution: beta numbering and stable guards.

Runs ``.github/scripts/resolve_release.py`` against a throw-away git repository
so the workflow contract is checked without touching the real tags.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / ".github" / "scripts" / "resolve_release.py"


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
