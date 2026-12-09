#!/usr/bin/env python3
"""Export `runtime/dns_manager.py` presets to core-rs/data/dns_presets.json."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "runtime" / "dns_manager.py"
TARGET = ROOT / "core-rs" / "data" / "dns_presets.json"


def main() -> None:
    spec = importlib.util.spec_from_file_location("dns_manager", SOURCE)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load {SOURCE}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    presets = []
    for preset_id, entry in module.PRESETS.items():
        presets.append(
            {
                "id": preset_id,
                "name": str(entry.get("name", preset_id)),
                "ipv4": [str(item) for item in entry.get("ipv4", [])],
                "ipv6": [str(item) for item in entry.get("ipv6", [])],
                "doh": str(entry.get("doh", "")),
            }
        )
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(
        json.dumps({"presets": presets}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
