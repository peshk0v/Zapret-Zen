"""Export the Python service rules to ``core-rs/data/service_rules.json``.

The Rust core embeds that file with ``include_str!`` and parses it into
``zen_core::service_rules::ServiceRule``. The file is a build artifact: run this
script after changing ``services/service_rules.py`` and commit the result.

Usage (from the repository root):

    .venv\\Scripts\\python.exe scripts\\export_service_rules.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from zapret_zen.services.service_rules import SERVICE_RULES  # noqa: E402

OUTPUT_PATH = REPO_ROOT / "core-rs" / "data" / "service_rules.json"


def build_payload() -> dict[str, Any]:
    """Serialize ``SERVICE_RULES`` in the shape the Rust core expects."""
    rules: list[dict[str, Any]] = []
    for rule_id, rule in SERVICE_RULES.items():
        rules.append(
            {
                "id": rule_id,
                "list_general": list(rule.list_general),
                "list_exclude": list(rule.list_exclude),
                "list_google": list(rule.list_google),
                "ipset_all": list(rule.ipset_all),
                "ipset_exclude": list(rule.ipset_exclude),
                "hosts": list(rule.hosts),
                "zapret2_args": list(rule.zapret2_args),
                "extra_lists": [
                    [filename, list(lines)] for filename, lines in rule.extra_lists
                ],
                "extra_list_files": [
                    [filename, relative_source]
                    for filename, relative_source in rule.extra_list_files
                ],
                "test_targets": [
                    [name, value] for name, value in rule.test_targets
                ],
            }
        )
    return {"rules": rules}


def write_payload(payload: dict[str, Any], path: Path = OUTPUT_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")


def main() -> int:
    payload = build_payload()
    write_payload(payload)
    print(f"wrote {len(payload['rules'])} rules to {OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
