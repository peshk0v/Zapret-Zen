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
            "INPUT_PRERELEASE": "false",
            "INPUT_CHANNEL": "auto",
            "INPUT_CONFIRM_TAG": "",
            "INPUT_NAME": "",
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
            INPUT_CHANNEL="beta",
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["tag"], "3.1b1")
        self.assertEqual(values["channel"], "beta")
        self.assertEqual(values["prerelease"], "true")
        self.assertEqual(values["aur_package"], "zapret-zen-beta-bin")

    def test_beta_derives_the_base_from_the_latest_stable_tag(self) -> None:
        code, values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="beta",
            GITHUB_SHA=self.beta_sha,
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["channel"], "beta")
        self.assertEqual(values["version"], "3.1b1")

    def test_stable_release_is_refused_on_the_beta_branch(self) -> None:
        code, _values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="beta",
            GITHUB_SHA=self.beta_sha,
            INPUT_VERSION="3.2",
            INPUT_CHANNEL="stable",
            INPUT_CONFIRM_TAG="3.2",
        )
        self.assertNotEqual(code, 0)
        self.assertIn("Refusing a STABLE release", log)

    def test_stable_release_requires_the_confirmation(self) -> None:
        code, _values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="main",
            INPUT_VERSION="3.2",
        )
        self.assertNotEqual(code, 0)
        self.assertIn("unconfirmed STABLE release", log)

    def test_confirmed_stable_release_from_main(self) -> None:
        code, values, log = self._resolve(
            EVENT_NAME="workflow_dispatch",
            REF_NAME="main",
            INPUT_VERSION="3.2",
            INPUT_CONFIRM_TAG="3.2",
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["tag"], "3.2")
        self.assertEqual(values["channel"], "stable")
        self.assertEqual(values["aur_package"], "zapret-zen-bin")

    def test_beta_tag_pushed_from_a_main_commit_is_accepted(self) -> None:
        code, values, log = self._resolve(
            EVENT_NAME="push",
            REF_NAME="3.0b1",
            GITHUB_SHA=self._rev("3.0b1"),
        )
        self.assertEqual(code, 0, log)
        self.assertEqual(values["channel"], "beta")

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
