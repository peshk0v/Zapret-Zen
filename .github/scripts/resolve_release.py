#!/usr/bin/env python3
"""Resolve release metadata for the Build & Release workflow.

Reads the workflow event and its ``workflow_dispatch`` inputs and writes the
following GitHub Actions outputs:

  tag          final release tag, e.g. ``v3.0`` or ``v3.0-b3``
  version      version embedded in artifacts / AUR pkgver, e.g. ``3.0`` or ``3.0b3``
  aur_version  same as ``version`` (kept explicit for the AUR job)
  name         GitHub release title
  prerelease   ``true`` / ``false``
  channel      ``stable`` / ``beta``
  aur_package  ``zapret-zen-bin`` / ``zapret-zen-beta-bin``
  prev_tag     previous release tag (for the changelog) or empty
  create_tag   ``true`` when the tag must be created from the dispatched commit

Tag conventions
---------------
* Stable:   user enters ``3.0`` (or ``3.0.0``)  -> tag ``3.0``
* Beta:     user enters ``3.0`` + prerelease     -> next ``3.0b<N>``

The tag must equal the version embedded in the application (``__version__``)
and in the release asset names. The in-app updater derives the version from
``tag_name.lstrip("v")`` and compares it with its own ``__version__``, so a
dashed tag such as ``v3.1-b1`` would be parsed as a stable ``3.1`` and break
update detection. Hence the tag is dash-free and matches ``version`` exactly.

Beta numbering scans existing tags (local and remote) in every format already
seen in this repository (``3.0b1``, ``v3.0b2``, ``v3.0-b3``) and continues
from the highest ``N``.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys


def out(name: str, value: str) -> None:
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def fail(message: str) -> "NoReturn":  # type: ignore[name-defined]
    print(f"::error::{message}")
    raise SystemExit(1)


def collect_tags() -> set[str]:
    tags: set[str] = set()
    for cmd in (["git", "tag", "--list"], ["git", "ls-remote", "--tags", "--refs", "origin"]):
        try:
            raw = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL)
        except Exception:
            continue
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            ref = line.split("\t")[-1]
            tags.add(ref.replace("refs/tags/", ""))
    return {t for t in tags if t}


STABLE_OR_BETA = re.compile(r"^(?P<base>\d+(?:\.\d+){0,2})(?:-?b(?P<beta>\d+))?$")


def main() -> None:
    event = os.environ.get("EVENT_NAME", "")
    github_sha = os.environ.get("GITHUB_SHA", "")
    ref_name = os.environ.get("REF_NAME", "")
    input_version = os.environ.get("INPUT_VERSION", "").strip()
    input_prerelease = os.environ.get("INPUT_PRERELEASE", "").strip().lower() in {"1", "true", "yes"}
    input_name = os.environ.get("INPUT_NAME", "").strip()

    create_tag = False

    if event == "push":
        # Tag already pushed by a maintainer: honour it as-is.
        tag = ref_name.replace("refs/tags/", "").strip()
        if not tag:
            fail("Cannot resolve the pushed tag")
        match = STABLE_OR_BETA.match(tag[1:] if tag[:1] in "vV" else tag)
        if not match:
            fail(f"Tag '{tag}' is not a release version (expected X.Y, X.YbN or vX.Y-bN)")
        base = match.group("base")
        beta = match.group("beta")
        is_beta = beta is not None
        version = f"{base}b{beta}" if is_beta else base
        # Keep the pushed tag verbatim: legacy tags (``3.0b2``) already exist and
        # must not be rewritten to the new ``v3.0-b2`` spelling.
    elif event == "workflow_dispatch":
        raw = input_version[1:] if input_version[:1] in "vV" else input_version
        if not re.fullmatch(r"\d+(?:\.\d+){0,2}", raw):
            fail(f"version must look like 3.0 or 3.0.0, got '{input_version}'")
        base = raw
        is_beta = input_prerelease
        if is_beta:
            # Continue from the highest existing beta number for this base.
            pattern = re.compile(rf"^v?{re.escape(base)}-?b(\d+)$", re.IGNORECASE)
            numbers = [int(m.group(1)) for t in collect_tags() if (m := pattern.match(t))]
            next_beta = (max(numbers) if numbers else 0) + 1
            version = f"{base}b{next_beta}"
            tag = version
        else:
            version = base
            tag = base
        create_tag = True
    else:
        fail(f"Unsupported event '{event}'")

    channel = "beta" if is_beta else "stable"
    aur_package = "zapret-zen-beta-bin" if is_beta else "zapret-zen-bin"
    name = input_name or f"Zapret-Zen {version}"

    # Previous tag: commit right before the tagged one, as requested.
    prev_tag = ""
    if create_tag:
        subprocess.run(
            ["git", "tag", "-a", tag, "-m", f"Zapret-Zen {version}", github_sha or "HEAD"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    try:
        prev_tag = subprocess.check_output(
            ["git", "describe", "--tags", "--abbrev=0", f"{tag}^"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        prev_tag = ""

    out("tag", tag)
    out("version", version)
    out("aur_version", version)
    out("name", name)
    out("prerelease", "true" if is_beta else "false")
    out("channel", channel)
    out("aur_package", aur_package)
    out("prev_tag", prev_tag)
    out("create_tag", "true" if create_tag else "false")

    print(
        f"Release tag={tag} version={version} channel={channel} "
        f"aur={aur_package} prerelease={is_beta} prev_tag={prev_tag or '-'} create_tag={create_tag}"
    )


if __name__ == "__main__":
    sys.exit(main())
