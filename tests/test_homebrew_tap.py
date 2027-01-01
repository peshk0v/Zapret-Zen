"""Homebrew tap metadata generation and release integration contracts."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "update_homebrew_tap.py"
TEMPLATE_DIR = REPO_ROOT / "packaging" / "homebrew"
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"


def _load_module():
    spec = importlib.util.spec_from_file_location("update_homebrew_tap", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


homebrew = _load_module()


def _asset_names(version: str) -> dict[str, str]:
    return {
        "linux_arm64": f"zapret-zen-v{version}-linux-aarch64.tar.gz",
        "linux_x86_64": f"zapret-zen-v{version}-linux-x86_64.tar.gz",
        "macos_arm64": f"zapret-zen-v{version}-macos-arm64.zip",
        "macos_x86_64": f"zapret-zen-v{version}-macos-x86_64.zip",
    }


def _fixture(
    root: Path,
    *,
    version: str = "3.3",
    tag: str = "3.3",
    repository: str = "peshk0v/Zapret-Zen",
    prerelease: bool = False,
    draft: bool = False,
    missing: set[str] | None = None,
    bad_digest: str | None = None,
    bad_url_platform: str | None = None,
    omit_sums: set[str] | None = None,
) -> tuple[Path, Path]:
    missing = missing or set()
    omit_sums = omit_sums or set()
    names = _asset_names(version)
    digests = {
        "linux_arm64": "1" * 64,
        "linux_x86_64": "2" * 64,
        "macos_arm64": "3" * 64,
        "macos_x86_64": "4" * 64,
    }
    if bad_digest:
        digests[bad_digest] = "f" * 64
    sums_lines = []
    assets = []
    for platform, name in names.items():
        if platform in omit_sums:
            continue
        sums_lines.append(f"{digests[platform]}  {name}\n")
    sums_text = "".join(sums_lines)
    sums_path = root / "SHA256SUMS.txt"
    sums_path.write_text(sums_text, encoding="utf-8")
    sums_digest = hashlib.sha256(sums_path.read_bytes()).hexdigest()
    for platform, name in names.items():
        if platform in missing:
            continue
        url = f"https://github.com/{repository}/releases/download/{tag}/{name}"
        if platform == bad_url_platform:
            url = f"https://example.invalid/{name}"
        digest = digests[platform]
        if platform == bad_digest:
            # Release digest differs from SHA256SUMS.txt but is still a valid
            # 64-hex GitHub digest.
            digest = "e" * 64
        assets.append(
            {
                "name": name,
                "browser_download_url": url,
                "digest": f"sha256:{digest}",
            }
        )
    assets.append(
        {
            "name": "SHA256SUMS.txt",
            "browser_download_url": f"https://github.com/{repository}/releases/download/{tag}/SHA256SUMS.txt",
            "digest": f"sha256:{sums_digest}",
        }
    )
    release = {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "assets": assets,
    }
    release_path = root / "release.json"
    release_path.write_text(json.dumps(release, indent=2), encoding="utf-8")
    return release_path, sums_path


def _run_generator(root: Path, release_path: Path, sums_path: Path, **extra) -> subprocess.CompletedProcess[str]:
    command = [
        sys.executable,
        str(SCRIPT),
        "--release-json",
        str(release_path),
        "--sums-file",
        str(sums_path),
        "--output",
        str(root / "out"),
    ]
    for key, value in extra.items():
        if value is True:
            command.append(f"--{key.replace('_', '-')}")
        else:
            command.extend([f"--{key.replace('_', '-')}", str(value)])
    return subprocess.run(command, text=True, capture_output=True, check=False)


class HomebrewMetadataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_generates_all_four_platforms_with_arch_and_os_selection(self) -> None:
        release_path, sums_path = _fixture(self.root)
        result = _run_generator(self.root, release_path, sums_path, version="3.3", tag="3.3")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        formula = (self.root / "out" / "Formula" / "zapret-zen.rb").read_text(encoding="utf-8")
        cask = (self.root / "out" / "Casks" / "zapret-zen.rb").read_text(encoding="utf-8")

        self.assertIn('version "3.3"', formula)
        self.assertIn("if Hardware::CPU.arm?", formula)
        self.assertIn(
            "https://github.com/peshk0v/Zapret-Zen/releases/download/3.3/"
            "zapret-zen-v3.3-linux-aarch64.tar.gz",
            formula,
        )
        self.assertIn("1" * 64, formula)
        self.assertIn(
            "https://github.com/peshk0v/Zapret-Zen/releases/download/3.3/"
            "zapret-zen-v3.3-linux-x86_64.tar.gz",
            formula,
        )
        self.assertIn("2" * 64, formula)
        self.assertIn("depends_on :linux", formula)
        self.assertNotIn("macos-", formula)

        self.assertIn('version "3.3"', cask)
        self.assertIn('sha256 arm:   "' + "3" * 64 + '"', cask)
        self.assertIn('intel: "' + "4" * 64 + '"', cask)
        self.assertIn(
            "releases/download/3.3/zapret-zen-v#{version}-macos-arm64.zip", cask
        )
        self.assertIn(
            "releases/download/3.3/zapret-zen-v#{version}-macos-x86_64.zip", cask
        )
        self.assertIn("depends_on macos: :monterey", cask)
        self.assertIn('app "Zapret-Zen.app"', cask)
        self.assertNotIn("linux-", cask)
        self.assertNotIn("@@", formula + cask)

    def test_v_prefixed_tag_is_preserved_in_urls(self) -> None:
        release_path, sums_path = _fixture(self.root, version="3.4", tag="v3.4")
        result = _run_generator(self.root, release_path, sums_path, version="3.4", tag="v3.4")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        formula = (self.root / "out" / "Formula" / "zapret-zen.rb").read_text(encoding="utf-8")
        cask = (self.root / "out" / "Casks" / "zapret-zen.rb").read_text(encoding="utf-8")
        self.assertIn("/releases/download/v3.4/zapret-zen-v3.4-linux-x86_64.tar.gz", formula)
        self.assertIn("/releases/download/v3.4/zapret-zen-v#{version}-macos-x86_64.zip", cask)

    def test_generates_beta_formula_and_cask_from_prerelease(self) -> None:
        release_path, sums_path = _fixture(
            self.root, version="3.3b1", tag="3.3b1", prerelease=True
        )
        result = _run_generator(
            self.root,
            release_path,
            sums_path,
            version="3.3b1",
            tag="3.3b1",
            channel="beta",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        formula = (
            self.root / "out" / "Formula" / "zapret-zen-beta.rb"
        ).read_text(encoding="utf-8")
        cask = (
            self.root / "out" / "Casks" / "zapret-zen-beta.rb"
        ).read_text(encoding="utf-8")
        self.assertFalse((self.root / "out" / "Formula" / "zapret-zen.rb").exists())
        self.assertFalse((self.root / "out" / "Casks" / "zapret-zen.rb").exists())

        self.assertIn("class ZapretZenBeta < Formula", formula)
        self.assertIn('version "3.3b1"', formula)
        self.assertIn("beta channel", formula)
        self.assertIn(
            "releases/download/3.3b1/zapret-zen-v3.3b1-linux-aarch64.tar.gz",
            formula,
        )
        self.assertIn(
            "releases/download/3.3b1/zapret-zen-v3.3b1-linux-x86_64.tar.gz",
            formula,
        )
        self.assertIn('bin/"zapret-zen-beta"', formula)
        self.assertIn('desktop_path = libexec/"zapret-zen-beta.desktop"', formula)
        self.assertIn('desktop_path = libexec/"zapret-zen.desktop" unless desktop_path.exist?', formula)
        self.assertIn('share/"applications/zapret-zen-beta.desktop"', formula)
        self.assertIn("depends_on :linux", formula)

        self.assertIn('cask "zapret-zen-beta" do', cask)
        self.assertIn('name "Zapret-Zen Beta"', cask)
        self.assertIn('app "Zapret-Zen Beta.app"', cask)
        self.assertIn('version "3.3b1"', cask)
        self.assertIn(
            "releases/download/3.3b1/zapret-zen-v#{version}-macos-arm64.zip",
            cask,
        )
        self.assertIn(
            "releases/download/3.3b1/zapret-zen-v#{version}-macos-x86_64.zip",
            cask,
        )
        self.assertIn('launchctl: "com.peshkov.zapret-zen.beta"', cask)
        self.assertIn('"~/Library/Application Support/Zapret-Zen Beta"', cask)
        self.assertNotIn("@@", formula + cask)

    def test_beta_channel_allows_linux_only_prerelease(self) -> None:
        release_path, sums_path = _fixture(
            self.root,
            version="3.3b2",
            tag="3.3b2",
            prerelease=True,
            missing={"macos_arm64", "macos_x86_64"},
        )
        result = _run_generator(
            self.root,
            release_path,
            sums_path,
            version="3.3b2",
            tag="3.3b2",
            channel="beta",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        formula = (self.root / "out" / "Formula" / "zapret-zen-beta.rb").read_text(
            encoding="utf-8"
        )
        self.assertIn('version "3.3b2"', formula)
        self.assertIn("linux-x86_64.tar.gz", formula)
        self.assertIn("linux-aarch64.tar.gz", formula)
        self.assertNotIn("@@", formula)
        self.assertFalse((self.root / "out" / "Casks" / "zapret-zen-beta.rb").exists())

    def test_beta_channel_allows_macos_only_prerelease(self) -> None:
        release_path, sums_path = _fixture(
            self.root,
            version="3.3b2",
            tag="3.3b2",
            prerelease=True,
            missing={"linux_arm64", "linux_x86_64"},
        )
        result = _run_generator(
            self.root,
            release_path,
            sums_path,
            version="3.3b2",
            tag="3.3b2",
            channel="beta",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        cask = (self.root / "out" / "Casks" / "zapret-zen-beta.rb").read_text(
            encoding="utf-8"
        )
        self.assertIn('version "3.3b2"', cask)
        self.assertIn("macos-arm64.zip", cask)
        self.assertIn("macos-x86_64.zip", cask)
        self.assertNotIn("@@", cask)
        self.assertFalse((self.root / "out" / "Formula" / "zapret-zen-beta.rb").exists())

    def test_beta_channel_rejects_partial_platform_pair(self) -> None:
        release_path, sums_path = _fixture(
            self.root,
            version="3.3b2",
            tag="3.3b2",
            prerelease=True,
            missing={"macos_x86_64"},
        )
        result = _run_generator(
            self.root,
            release_path,
            sums_path,
            version="3.3b2",
            tag="3.3b2",
            channel="beta",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("macos-x86_64.zip", result.stderr)
        self.assertFalse((self.root / "out").exists())

    def test_beta_channel_rejects_incomplete_release(self) -> None:
        release_path, sums_path = _fixture(
            self.root,
            version="3.3b2",
            tag="3.3b2",
            prerelease=True,
            missing={"linux_arm64", "linux_x86_64", "macos_arm64", "macos_x86_64"},
        )
        result = _run_generator(
            self.root,
            release_path,
            sums_path,
            version="3.3b2",
            tag="3.3b2",
            channel="beta",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing required artifacts", result.stderr)
        self.assertFalse((self.root / "out").exists())

    def test_beta_channel_rejects_stable_release_or_version(self) -> None:
        release_path, sums_path = _fixture(self.root, version="3.3b1", tag="3.3b1", prerelease=False)
        result = _run_generator(
            self.root, release_path, sums_path, version="3.3b1", tag="3.3b1", channel="beta"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("prerelease", result.stderr)
        self.assertFalse((self.root / "out").exists())

        release_path, sums_path = _fixture(self.root, version="3.3", tag="3.3", prerelease=True)
        result = _run_generator(
            self.root, release_path, sums_path, version="3.3", tag="3.3", channel="beta"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("beta version", result.stderr)
        self.assertFalse((self.root / "out").exists())

    def test_stable_channel_rejects_beta_version(self) -> None:
        release_path, sums_path = _fixture(self.root, version="3.3b1", tag="3.3b1")
        result = _run_generator(
            self.root, release_path, sums_path, version="3.3b1", tag="3.3b1"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("beta version", result.stderr)
        self.assertFalse((self.root / "out").exists())

    def test_rejects_prerelease_and_draft_releases(self) -> None:
        release_path, sums_path = _fixture(self.root, prerelease=True)
        result = _run_generator(self.root, release_path, sums_path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("prerelease", result.stderr)
        self.assertFalse((self.root / "out").exists())

        release_path, sums_path = _fixture(self.root, draft=True)
        result = _run_generator(self.root, release_path, sums_path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("draft", result.stderr)
        self.assertFalse((self.root / "out").exists())

    def test_rejects_incomplete_release(self) -> None:
        release_path, sums_path = _fixture(self.root, missing={"macos_x86_64"})
        result = _run_generator(self.root, release_path, sums_path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("macos-x86_64.zip", result.stderr)
        self.assertFalse((self.root / "out").exists())

    def test_rejects_digest_mismatch(self) -> None:
        release_path, sums_path = _fixture(self.root, bad_digest="linux_arm64")
        result = _run_generator(self.root, release_path, sums_path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("checksum mismatch", result.stderr)
        self.assertFalse((self.root / "out").exists())

    def test_rejects_wrong_asset_url(self) -> None:
        release_path, sums_path = _fixture(self.root, bad_url_platform="macos_arm64")
        result = _run_generator(self.root, release_path, sums_path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("URL is", result.stderr)
        self.assertFalse((self.root / "out").exists())

    def test_rejects_missing_sums_entry(self) -> None:
        release_path, sums_path = _fixture(self.root, omit_sums={"linux_x86_64"})
        result = _run_generator(self.root, release_path, sums_path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("has no entry for", result.stderr)

    def test_rejects_version_tag_mismatch(self) -> None:
        release_path, sums_path = _fixture(self.root, version="3.3", tag="3.3")
        result = _run_generator(self.root, release_path, sums_path, version="3.4", tag="3.3")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("version mismatch", result.stderr)

    def test_templates_are_valid_ruby_when_rendered(self) -> None:
        for channel, version, tag, prerelease in (
            ("stable", "3.3", "3.3", False),
            ("beta", "3.3b1", "3.3b1", True),
        ):
            root = self.root / channel
            root.mkdir()
            release_path, sums_path = _fixture(
                root, version=version, tag=tag, prerelease=prerelease
            )
            extra = {"version": version, "tag": tag}
            if channel == "beta":
                extra["channel"] = "beta"
            result = _run_generator(root, release_path, sums_path, **extra)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            package = "zapret-zen-beta" if channel == "beta" else "zapret-zen"
            ruby = Path("/var/home/linuxbrew/.linuxbrew/Homebrew/Library/Homebrew/vendor/portable-ruby/4.0.10/bin/ruby")
            if ruby.is_file():
                for path in (
                    root / "out" / "Formula" / f"{package}.rb",
                    root / "out" / "Casks" / f"{package}.rb",
                ):
                    checked = subprocess.run(
                        [str(ruby), "-c", str(path)], text=True, capture_output=True, check=False
                    )
                    self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_release_workflow_publishes_channel_specific_homebrew_files(self) -> None:
        workflow = RELEASE_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("  publish-homebrew:", workflow)
        job = workflow.split("  publish-homebrew:", 1)[1]
        self.assertIn("needs:\n      - prepare\n      - release", job)
        self.assertNotIn("prerelease == 'false'", job)
        self.assertIn("CHANNEL: ${{ needs.prepare.outputs.channel }}", job)
        self.assertIn("HOMEBREW_TAP_TOKEN", job)
        self.assertIn("scripts/update_homebrew_tap.py", job)
        self.assertIn("--channel \"$CHANNEL\"", job)
        self.assertIn("peshk0v/homebrew-zapret-zen", job)
        self.assertIn("SHA256SUMS.txt", job)
        self.assertIn("PACKAGE=\"zapret-zen-beta\"", job)
        self.assertIn("Formula/${PACKAGE}.rb", job)
        self.assertIn("Casks/${PACKAGE}.rb", job)
        # Validate before commit/push.
        self.assertLess(job.index("update_homebrew_tap.py"), job.index("git push"))


if __name__ == "__main__":
    unittest.main()
