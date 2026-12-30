#!/usr/bin/env python3
"""Resolve a clearly marked macOS Intel beta version, tag and title.

The dedicated macOS Intel beta workflow must never build a stable version or
reuse a stable release tag. This helper accepts an explicit ``X.YbN`` beta
version or derives the next beta from git tags, then emits the GitHub Actions
outputs ``version``, ``tag`` and ``title``.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

BETA_VERSION = re.compile(r"^(\d+(?:\.\d+){0,2})b(\d+)$")
VERSION_TAG = re.compile(r"^(\d+(?:\.\d+){0,2})(?:b(\d+))?$")
BETA_ID = re.compile(r"^[A-Za-z0-9._-]+$")


def parse_beta_version(value: str) -> str:
    """Validate and normalize an explicit beta version; stable is rejected."""
    raw = str(value or "").strip().lstrip("vV")
    match = BETA_VERSION.fullmatch(raw)
    if not match:
        raise ValueError(
            "version must be a beta version like 3.3b3 (with bN); "
            "stable versions are rejected by the beta workflow"
        )
    return f"{match.group(1)}b{int(match.group(2))}"


def next_beta_version(tags: list[str] | tuple[str, ...]) -> str:
    """Pick the highest base version and return the next beta for that base."""
    parsed: list[tuple[tuple[int, ...], str, int | None]] = []
    for raw_tag in tags:
        tag = str(raw_tag or "").strip().replace("refs/tags/", "").lstrip("vV")
        match = VERSION_TAG.fullmatch(tag)
        if not match:
            continue
        base = match.group(1)
        parts = [int(part) for part in base.split(".")]
        key = tuple(parts + [0] * (3 - len(parts)))
        beta_number = int(match.group(2)) if match.group(2) is not None else None
        parsed.append((key, base, beta_number))
    if not parsed:
        raise ValueError("no version tags found; pass version explicitly")
    latest_key = max(item[0] for item in parsed)
    base_text = next(item[1] for item in parsed if item[0] == latest_key)
    beta_numbers = [
        item[2]
        for item in parsed
        if item[0] == latest_key and item[2] is not None
    ]
    next_beta = (max(beta_numbers) if beta_numbers else 0) + 1
    return f"{base_text}b{next_beta}"


def resolve(
    input_version: str,
    beta_id: str,
    *,
    tags: list[str] | tuple[str, ...] = (),
) -> dict[str, str]:
    identifier = str(beta_id or "").strip()
    if not BETA_ID.fullmatch(identifier):
        raise ValueError(f"invalid beta_id: {beta_id!r}")
    if str(input_version or "").strip():
        version = parse_beta_version(input_version)
    else:
        version = next_beta_version(tags)
    return {
        "version": version,
        "tag": f"macos-beta-{version}-{identifier}",
        "title": f"Zapret-Zen {version} — macOS Intel Beta ({identifier})",
    }


def remote_tags() -> list[str]:
    try:
        output = subprocess.check_output(
            ["git", "ls-remote", "--tags", "--refs", "origin"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except Exception as error:  # noqa: BLE001 - surface a clear workflow error
        raise ValueError(f"cannot read origin tags: {error}") from error
    tags: list[str] = []
    for line in output.splitlines():
        fields = line.split("\t")
        if len(fields) >= 2:
            tags.append(fields[1].replace("refs/tags/", ""))
    return tags


def main() -> int:
    input_version = os.environ.get("INPUT_VERSION", "")
    beta_id = os.environ.get("BETA_ID", "intel-1")
    tags = [] if str(input_version).strip() else remote_tags()
    try:
        result = resolve(input_version, beta_id, tags=tags)
    except ValueError as error:
        print(f"::error::{error}")
        return 1
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as handle:
            for key in ("version", "tag", "title"):
                handle.write(f"{key}={result[key]}\n")
    print(f"Beta version: {result['version']}")
    print(f"Pre-release tag: {result['tag']}")
    print(f"Title: {result['title']}")
    ref_name = os.environ.get("REF_NAME", "")
    if ref_name and ref_name != "feat/macos-support":
        print(
            "::warning::Intel beta dispatched from "
            f"{ref_name} (expected feat/macos-support while macOS support is in development)"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
