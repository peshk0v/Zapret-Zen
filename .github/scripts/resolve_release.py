#!/usr/bin/env python3
"""Resolve release metadata for the Build & Release workflow.

Reads the workflow event and its ``workflow_dispatch`` inputs and writes the
following GitHub Actions outputs:

  tag          final release tag, e.g. ``3.1`` or ``3.1b6``
  version      version embedded in artifacts / AUR pkgver, e.g. ``3.1`` or ``3.1b6``
  aur_version  same as ``version`` (kept explicit for the AUR job)
  name         GitHub release title
  prerelease   ``true`` / ``false``
  channel      ``stable`` / ``beta``
  aur_package  ``zapret-zen-bin`` / ``zapret-zen-beta-bin``
  prev_tag     previous release tag (for the changelog) or empty
  create_tag   ``true`` when the tag must be created from the dispatched commit

Release channels
----------------
* ``main`` -> stable releases (``3.1``) and the ``zapret-zen-bin`` AUR package.
* ``beta`` -> prereleases (``3.1b6``) and the ``zapret-zen-beta-bin`` AUR
  package. Beta numbers continue from the highest existing beta for the base.

A ``workflow_dispatch`` run resolves the channel from the selected branch unless
``channel`` is set explicitly. Stable releases are refused unless they are
dispatched from ``main`` and the operator retypes the version in
``confirm_tag``; beta releases are refused outside ``beta``. Pushed tags are
checked against the branch they must belong to, so a beta tag cannot be used to
publish beta code as ``latest``.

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

STABLE_OR_BETA = re.compile(r"^(?P<base>\d+(?:\.\d+){0,2})(?:-?b(?P<beta>\d+))?$")
STABLE_ONLY = re.compile(r"^v?(?P<base>\d+(?:\.\d+){0,2})$")
BASE_VERSION = re.compile(r"^\d+(?:\.\d+){0,2}$")


def out(name: str, value: str) -> None:
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def fail(message: str) -> "NoReturn":  # type: ignore[name-defined]
    print(f"::error::{message}")
    raise SystemExit(1)


def warn(message: str) -> None:
    print(f"::warning::{message}")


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


def _version_key(base: str) -> tuple[int, ...]:
    parts = [int(part) for part in base.split(".")]
    return tuple(parts + [0] * (3 - len(parts)))


def latest_stable_base(tags: set[str]) -> str:
    bases = [match.group("base") for tag in tags if (match := STABLE_ONLY.fullmatch(tag))]
    return max(bases, key=_version_key, default="")


def _ensure_remote_ref(branch: str) -> bool:
    ref = f"refs/remotes/origin/{branch}"
    check = ["git", "show-ref", "--verify", "--quiet", ref]
    if subprocess.run(check, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        return True
    subprocess.run(
        ["git", "fetch", "--no-tags", "origin", f"{branch}:{ref}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return subprocess.run(check, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def is_on_branch(revision: str, branch: str) -> bool | None:
    """``True``/``False``, or ``None`` when the branch could not be fetched."""
    if not revision:
        return None
    if not _ensure_remote_ref(branch):
        return None
    code = subprocess.run(
        ["git", "merge-base", "--is-ancestor", revision, f"origin/{branch}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode
    return None if code not in (0, 1) else code == 0


def verify_tag_ancestry(sha: str, *, beta: bool, beta_branch: str, stable_branch: str) -> None:
    """A stable tag must live on ``main``; a beta tag on ``beta`` (or ``main``)."""
    allowed = [beta_branch, stable_branch] if beta else [stable_branch]
    result = {branch: is_on_branch(sha, branch) for branch in allowed}
    if any(value is True for value in result.values()):
        return
    if all(value is None for value in result.values()):
        warn(
            "Cannot verify which branch "
            f"{sha[:8]} belongs to ({', '.join(allowed)} not fetched); continuing."
        )
        return
    fail(
        f"Tag points at {sha[:8]}, which is not on "
        + " or ".join(f"origin/{branch}" for branch in allowed)
    )


def main() -> None:
    event = os.environ.get("EVENT_NAME", "")
    github_sha = os.environ.get("GITHUB_SHA", "")
    ref_name = os.environ.get("REF_NAME", "")
    input_version = os.environ.get("INPUT_VERSION", "").strip()
    input_prerelease = os.environ.get("INPUT_PRERELEASE", "").strip().lower() in {"1", "true", "yes"}
    input_channel = (os.environ.get("INPUT_CHANNEL") or "auto").strip().lower()
    input_confirm = os.environ.get("INPUT_CONFIRM_TAG", "").strip()
    input_name = os.environ.get("INPUT_NAME", "").strip()
    stable_branch = os.environ.get("STABLE_BRANCH", "main")
    beta_branch = os.environ.get("BETA_BRANCH", "beta")

    if input_channel not in {"auto", "stable", "beta"}:
        fail(f"channel must be auto, stable or beta, got '{input_channel}'")

    create_tag = False
    known_tags = collect_tags()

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
        if input_channel != "auto" and input_channel != ("beta" if is_beta else "stable"):
            fail(f"Tag '{tag}' is a {'beta' if is_beta else 'stable'} tag, but channel={input_channel}")
        verify_tag_ancestry(
            github_sha,
            beta=is_beta,
            beta_branch=beta_branch,
            stable_branch=stable_branch,
        )
        # Keep the pushed tag verbatim: legacy tags (``3.0b2``) already exist and
        # must not be rewritten to the new ``v3.0-b2`` spelling.
    elif event == "workflow_dispatch":
        from_branch = (
            "beta" if ref_name == beta_branch else "stable" if ref_name == stable_branch else None
        )
        if from_branch is None:
            fail(
                f"Releases are dispatched from '{stable_branch}' or '{beta_branch}', "
                f"got '{ref_name}'"
            )

        if input_channel == "auto":
            resolved = "beta" if (from_branch == "beta" or input_prerelease) else "stable"
        else:
            resolved = input_channel
        is_beta = resolved == "beta"

        # Hard guard: a stable release never comes off the beta branch.
        if not is_beta and from_branch != "stable":
            fail(
                f"Refusing a STABLE release from '{ref_name}': "
                f"stable releases come from '{stable_branch}'"
            )
        if is_beta and from_branch != "beta":
            fail(
                f"Refusing a BETA release from '{ref_name}': "
                f"beta releases come from '{beta_branch}'"
            )

        raw = input_version[1:] if input_version[:1] in "vV" else input_version
        if not raw:
            if not is_beta:
                fail("version is required for a stable release")
            raw = latest_stable_base(known_tags)
            if not raw:
                fail("version is empty and no stable tag exists to derive the beta base")
        if not BASE_VERSION.fullmatch(raw):
            fail(f"version must look like 3.1 or 3.1.0, got '{input_version}'")
        base = raw

        # Retyping the version makes an accidental stable release unlikely.
        if not is_beta and input_confirm != base:
            fail(
                "Refusing an unconfirmed STABLE release: repeat the version in "
                f"'confirm_tag' (expected '{base}', got '{input_confirm}')"
            )

        if is_beta:
            # Continue from the highest existing beta number for this base.
            pattern = re.compile(rf"^v?{re.escape(base)}(?:\.0)*-?b(\d+)$", re.IGNORECASE)
            numbers = [int(m.group(1)) for t in known_tags if (m := pattern.match(t))]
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

    # Previous tag: commit right before the tagged one, as requested. A stable
    # changelog must not start at the previous beta tag.
    prev_tag = ""
    if create_tag:
        subprocess.run(
            ["git", "tag", "-a", tag, "-m", f"Zapret-Zen {version}", github_sha or "HEAD"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    describe = ["git", "describe", "--tags", "--abbrev=0"]
    if not is_beta:
        describe += ["--exclude=*b[0-9]*", "--exclude=*-b[0-9]*"]
    try:
        prev_tag = subprocess.check_output(
            [*describe, f"{tag}^"],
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
