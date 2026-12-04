"""Verify ``core-rs/data/service_rules.json`` against the Python catalogue.

Checks, in order:

1. every ``SERVICE_RULES`` id is exported and nothing extra appears;
2. the exported id set covers ``SERVICE_PRESET_IDS`` plus the always-applied
   services (``ALWAYS_APPLY_SERVICE_IDS``);
3. every field of every rule matches ``services/service_rules.py``;
4. the committed file is exactly what ``export_service_rules.py`` would write.

Exit code 0 means the Rust core and the Python reference agree. The runtime
parity test runs this script, so a stale export fails CI instead of silently
changing the merged lists.

Usage (from the repository root):

    .venv\\Scripts\\python.exe scripts\\check_service_rules.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from export_service_rules import OUTPUT_PATH, build_payload  # noqa: E402

from zapret_zen.services.service_catalog import (  # noqa: E402
    ALWAYS_APPLY_SERVICE_IDS,
    SERVICE_PRESET_IDS,
)
from zapret_zen.services.service_rules import SERVICE_RULES  # noqa: E402


def main() -> int:
    if not OUTPUT_PATH.exists():
        print(f"missing export: {OUTPUT_PATH}")
        return 1

    exported = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
    rules = exported.get("rules")
    if not isinstance(rules, list):
        print("export has no 'rules' array")
        return 1

    exported_ids = [str(rule.get("id", "")) for rule in rules if isinstance(rule, dict)]
    if len(exported_ids) != len(set(exported_ids)):
        print("export contains duplicate ids")
        return 1

    expected_ids = set(SERVICE_RULES)
    if set(exported_ids) != expected_ids:
        missing = sorted(expected_ids - set(exported_ids))
        extra = sorted(set(exported_ids) - expected_ids)
        print(f"id mismatch: missing={missing} extra={extra}")
        return 1

    covered = set(SERVICE_PRESET_IDS) | set(ALWAYS_APPLY_SERVICE_IDS)
    if set(exported_ids) != covered:
        missing = sorted(covered - set(exported_ids))
        extra = sorted(set(exported_ids) - covered)
        print(f"preset ids are not covered: missing={missing} extra={extra}")
        return 1

    expected = build_payload()
    if exported != expected:
        for left, right in zip(rules, expected["rules"], strict=False):
            if left != right:
                print(f"rule content mismatch: {left.get('id')}")
                break
        else:
            print("export content mismatch")
        return 1

    print(f"service rules OK: {len(exported_ids)} ids match the Python catalogue")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
