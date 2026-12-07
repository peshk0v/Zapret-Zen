"""Strategy sources and their labels.

A strategy folder under ``strategies/`` may carry a ``mod.json`` with a
human name (``NetZapret``) and its origin. The name becomes the bundle
title, and the UI shows it in front of every strategy of that folder as
``(NetZapret) Universal V14.bat`` — the same shape mods already use, so a
new folder gets its badge without touching the UI.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping


METADATA_NAME = "mod.json"


def read_bundle_title(root: Path) -> str:
    """Title of a strategy folder: ``mod.json`` name, else the folder name."""
    try:
        payload = json.loads((Path(root) / METADATA_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Path(root).name
    if isinstance(payload, dict):
        title = str(payload.get("name") or "").strip()
        if title:
            return title
    return Path(root).name


def general_option_label(option: Mapping[str, Any], *, favorite: bool = False) -> str:
    """Label of one strategy: ``(bundle) name``, starred when pinned."""
    bundle = str(option.get("bundle") or "").strip()
    name = str(option.get("name", "")).strip()
    label = name if not bundle else f"({bundle}) {name}"
    return f"★ {label}" if favorite else label
