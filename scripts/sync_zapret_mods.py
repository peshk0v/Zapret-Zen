#!/usr/bin/env python3
"""Sync bundled sample mods from a Zapret-Mods checkout.

Used by the Build & Release workflow before packaging so every release ships
the current official Zapret-Mods mods (including newly added ones) together
with a freshly generated embedded ``mods_catalog.json``.

Usage:
    python scripts/sync_zapret_mods.py --source ../Zapret-Mods \
        --target sample_data/default_mods
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT.parent / "Zapret-Mods"
DEFAULT_TARGET = ROOT / "sample_data" / "default_mods"

IGNORED_NAMES = {
    ".DS_Store",
    ".git",
    ".github",
    ".mypy_cache",
    ".pytest_cache",
    "__pycache__",
}


def _is_excluded(folder: str, metadata: dict) -> bool:
    text = " ".join(
        str(value or "")
        for value in (folder, metadata.get("id"), metadata.get("name"))
    ).lower()
    return "shizapret" in text


def _copy_ignore(_directory: str, names: list[str]) -> set[str]:
    return {
        name
        for name in names
        if name in IGNORED_NAMES or name.endswith(".pyc") or name.endswith(".pyo")
    }


def discover_mods(source: Path) -> list[tuple[str, Path, dict]]:
    """Return ``(folder_name, path, manifest)`` for every supported mod."""
    source = source.resolve()
    if not source.is_dir():
        raise ValueError(f"Zapret-Mods source directory not found: {source}")
    mods: list[tuple[str, Path, dict]] = []
    for folder in sorted(source.iterdir(), key=lambda path: path.name.lower()):
        if not folder.is_dir() or folder.name in IGNORED_NAMES or folder.name.startswith("."):
            continue
        manifest_path = folder / "mod.json"
        if not manifest_path.is_file():
            continue
        try:
            metadata = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            raise ValueError(f"Invalid manifest {manifest_path}: {error}") from error
        if not isinstance(metadata, dict):
            raise ValueError(f"Manifest is not an object: {manifest_path}")
        if _is_excluded(folder.name, metadata):
            continue
        mods.append((folder.name, folder, metadata))
    if not mods:
        raise ValueError("No Zapret-Mods manifests found")
    return mods


def sync_mods(source: Path, target: Path) -> dict[str, object]:
    """Mirror official mod folders into ``target`` and return a summary."""
    mods = discover_mods(source)
    target = target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    existing_dirs = (
        {
            entry.name
            for entry in target.iterdir()
            if entry.is_dir() and not entry.name.startswith(".")
        }
        if target.is_dir()
        else set()
    )
    source_names = {name for name, _folder, _metadata in mods}
    staging = target.with_name(f".{target.name}.sync-{os.getpid()}")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        for name, folder, _metadata in mods:
            shutil.copytree(folder, staging / name, ignore=_copy_ignore)
        if target.exists():
            shutil.rmtree(target)
        staging.rename(target)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    added = sorted(source_names - existing_dirs)
    updated = sorted(source_names & existing_dirs)
    removed = sorted(existing_dirs - source_names)
    return {
        "mods": len(mods),
        "names": sorted(source_names),
        "added": added,
        "updated": updated,
        "removed": removed,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET)
    args = parser.parse_args(argv)
    try:
        summary = sync_mods(args.source, args.target)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(
        f"synced {summary['mods']} mods into {args.target}: "
        + ", ".join(str(name) for name in summary["names"])
    )
    if summary["added"]:
        print("added: " + ", ".join(str(name) for name in summary["added"]))
    if summary["removed"]:
        print("removed: " + ", ".join(str(name) for name in summary["removed"]))
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write("### Synced mods\n\n")
                handle.write(
                    f"Synced `{summary['mods']}` mods from `{args.source}`: "
                    + ", ".join(f"`{name}`" for name in summary["names"])
                    + "\n\n"
                )
                if summary["added"]:
                    handle.write(
                        "Added: " + ", ".join(f"`{name}`" for name in summary["added"]) + "\n\n"
                    )
                if summary["removed"]:
                    handle.write(
                        "Removed: "
                        + ", ".join(f"`{name}`" for name in summary["removed"])
                        + "\n\n"
                    )
        except OSError as error:
            print(f"warning: could not write step summary: {error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
