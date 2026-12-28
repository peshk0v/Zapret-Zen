"""License layout: one repository license and a non-REUSE third-party folder.

GitHub licensee scans the repository root and a top-level ``LICENSES/``
directory (REUSE). When several licenses are found there, the repository is
reported as ``NOASSERTION`` / "multiple licenses" instead of MIT, so the
third-party texts live in ``third-party-licenses/``.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECK_SCRIPT = REPO_ROOT / "scripts" / "check_licenses.py"
THIRD_PARTY = REPO_ROOT / "third-party-licenses"

ROOT_LICENSE_NAMES = {"LICENSE", "LICENCE", "COPYING", "COPYING.TXT"}


class LicenseLayoutTests(unittest.TestCase):
    def test_no_reuse_licenses_directory(self) -> None:
        self.assertFalse(
            (REPO_ROOT / "LICENSES").exists(),
            "top-level LICENSES/ makes GitHub licensee report multiple licenses",
        )

    def test_root_has_exactly_one_license_candidate(self) -> None:
        candidates = sorted(
            path.name
            for path in REPO_ROOT.iterdir()
            if path.is_file() and path.name.upper() in ROOT_LICENSE_NAMES
        )
        self.assertEqual(candidates, ["LICENSE"])

    def test_third_party_texts_are_kept(self) -> None:
        for name in (
            "MIT.txt",
            "Apache-2.0.txt",
            "LGPL-3.0.txt",
            "GPL-3.0.txt",
            "MPL-2.0.txt",
            "CC-BY-4.0.txt",
            "OFL-1.1.txt",
            "Unicode-3.0.txt",
            "Zlib.txt",
            "0BSD.txt",
            "Unlicense.txt",
            "NOTICE.md",
        ):
            self.assertTrue((THIRD_PARTY / name).is_file(), name)
        self.assertTrue((REPO_ROOT / "THIRD_PARTY_NOTICES.md").is_file())
        ui_licenses = REPO_ROOT / "ui_assets" / "licenses"
        self.assertTrue(ui_licenses.is_dir(), "ui_assets/licenses is missing")
        for name in ("MIT.txt", "CC-BY-4.0.txt", "MPL-2.0.txt", "OFL-1.1.txt", "Apache-2.0.txt"):
            self.assertTrue((ui_licenses / name).is_file(), f"ui_assets/licenses/{name}")

    def test_component_licenses_stay_next_to_their_files(self) -> None:
        for relative in (
            "runtime/tg-ws-proxy/LICENSE",
            "runtime/zapret-discord-youtube/LICENSE.txt",
            "strategies/zapret/LICENSE.txt",
            "strategies/netzapret/LICENSE.txt",
            "strategies/netzapret-linux/LICENSE.txt",
        ):
            self.assertTrue((REPO_ROOT / relative).is_file(), relative)

    def test_check_script_passes(self) -> None:
        spec = importlib.util.spec_from_file_location("check_licenses", CHECK_SCRIPT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.main(), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
