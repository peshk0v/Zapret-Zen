#!/usr/bin/env python3
"""Build a pinned, provenance-tracked Zapret-Mods catalog for Zapret Zen.

The generated ``core-rs/data/mods_catalog.json`` is embedded into the Rust core
and used as the first-run/offline catalog. It never contains Shizapret (excluded
from the supported product) and records the exact source commit plus SHA-256
hashes of every packaged file.

Usage:
    python scripts/import_zapret_mods.py [--source PATH] [--check] [--report]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT.parent / "Zapret-Mods"
DEFAULT_OUTPUT = ROOT / "core-rs" / "data" / "mods_catalog.json"

PINNED_BRANCH = "main"
PINNED_COMMIT = "20fd073a100a55f93df9022a984bdfe0e36a072e"
REPO_URL = "https://github.com/peshk0v/Zapret-Mods"
EXCLUDED_FOLDERS = {"Shizapret-Mod"}
SCHEMA_VERSION = 1
MAX_FILES = 512
MAX_FILE_BYTES = 4 * 1024 * 1024


def _is_excluded(folder: str, metadata: dict) -> bool:
    text = " ".join(
        str(value or "")
        for value in (folder, metadata.get("id"), metadata.get("name"))
    ).lower()
    return "shizapret" in text


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_head(source: Path) -> str | None:
    if not (source / ".git").exists():
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(source), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout.strip() or None


def build_catalog(source: Path, *, allow_other_commit: bool = False) -> dict:
    source = source.resolve()
    if not source.is_dir():
        raise SystemExit(f"Zapret-Mods source directory not found: {source}")
    head = _git_head(source)
    if head is not None and head != PINNED_COMMIT and not allow_other_commit:
        raise SystemExit(
            f"Zapret-Mods HEAD {head} does not match pinned commit {PINNED_COMMIT}. "
            "Update PINNED_COMMIT and regenerate the catalog intentionally."
        )
    commit = head or PINNED_COMMIT
    mods: list[dict] = []
    excluded: set[str] = set(EXCLUDED_FOLDERS)
    for manifest_path in sorted(source.glob("*/mod.json")):
        folder = manifest_path.parent
        try:
            metadata = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            raise SystemExit(f"Invalid manifest {manifest_path}: {error}") from error
        if not isinstance(metadata, dict):
            raise SystemExit(f"Manifest is not an object: {manifest_path}")
        if _is_excluded(folder.name, metadata):
            excluded.add(folder.name)
            continue
        core = str(metadata.get("core") or "zapret2").strip() or "zapret2"
        if core != "zapret2":
            raise SystemExit(f"Unsupported mod core {core!r} in {manifest_path}")
        files: list[dict] = []
        for file_path in sorted(folder.rglob("*")):
            if not file_path.is_file() or ".git" in file_path.parts:
                continue
            relative = file_path.relative_to(folder).as_posix()
            size = file_path.stat().st_size
            if size > MAX_FILE_BYTES:
                raise SystemExit(f"File too large in {manifest_path}: {relative} ({size} bytes)")
            files.append(
                {
                    "path": relative,
                    "size": size,
                    "sha256": _sha256(file_path),
                }
            )
        if len(files) > MAX_FILES:
            raise SystemExit(f"Too many files in {manifest_path}: {len(files)}")
        settings = metadata.get("settings") if isinstance(metadata.get("settings"), dict) else {}
        mods.append(
            {
                "id": str(metadata.get("id") or "").strip(),
                "folder": folder.name,
                "name": str(metadata.get("name") or metadata.get("id") or folder.name).strip(),
                "version": str(metadata.get("version") or "").strip(),
                "description": str(metadata.get("description") or "").strip(),
                "author": str(metadata.get("author") or "").strip(),
                "core": core,
                "schema": str(metadata.get("schema") or "").strip(),
                "min_app_version": str(metadata.get("min_app_version") or "").strip(),
                "settings": settings,
                "source_url": str(metadata.get("source_url") or "").strip() or REPO_URL,
                "category": str(metadata.get("category") or "").strip().lower() or "general",
                "emoji": str(metadata.get("emoji") or "").strip(),
                "changelog": str(metadata.get("changelog") or "").strip(),
                "files": files,
            }
        )
    mods.sort(key=lambda item: (item["folder"].lower(), item["id"]))
    if not mods:
        raise SystemExit("No Zapret-Mods manifests found")
    return {
        "schema_version": SCHEMA_VERSION,
        "source": {
            "name": "peshk0v/Zapret-Mods",
            "url": REPO_URL,
            "branch": PINNED_BRANCH,
            "commit": commit,
            "license": "",
            "retrieved_at": "",
        },
        "excluded": sorted(excluded),

        "mods": mods,
    }


def serialize_catalog(catalog: dict) -> str:
    return json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true", help="verify the committed catalog")
    parser.add_argument("--report", action="store_true", help="print a summary")
    parser.add_argument(
        "--allow-other-commit",
        action="store_true",
        help="build from a different local commit (for development only)",
    )
    args = parser.parse_args(argv)
    catalog = build_catalog(args.source, allow_other_commit=args.allow_other_commit)
    text = serialize_catalog(catalog)
    if args.check:
        if not args.output.is_file():
            print(f"missing: {args.output}", file=sys.stderr)
            return 1
        current = args.output.read_text(encoding="utf-8")
        if current != text:
            print("mods_catalog.json is out of date; re-run the importer", file=sys.stderr)
            return 1
        print(f"ok: {len(catalog['mods'])} mods @ {catalog['source']['commit']}")
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding="utf-8")
    if args.report:
        print(
            f"wrote {args.output}: {len(catalog['mods'])} mods, "
            f"excluded={catalog['excluded']}, files="
            f"{sum(len(item['files']) for item in catalog['mods'])}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
