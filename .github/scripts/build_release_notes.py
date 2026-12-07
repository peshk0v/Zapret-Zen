#!/usr/bin/env python3
"""Build the extended GitHub Release body.

Reads the base changelog text (from ``base_body.md``) and appends:

  * commits and merged pull requests between ``PREV_TAG`` and ``TAG``;
  * mirror / package download links (SourceForge, Codeberg, AUR);
  * build & attestation info with a ``gh attestation verify`` command;
  * a full-changelog compare link.

All values arrive through the environment so the workflow file stays declarative.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime, timezone


def sh(args: list[str]) -> str:
    try:
        return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        return ""


def read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def commits_section(prev_tag: str, tag: str, repo: str) -> str:
    if not prev_tag:
        return "_No previous tag found; this is the first release in the range._"
    pretty = f"- [`%h`](https://github.com/{repo}/commit/%H) %s"
    log = sh(["git", "log", "--no-merges", f"--pretty=format:{pretty}", f"{prev_tag}..{tag}"])
    if not log:
        return "_No commits in this range._"
    lines = [line for line in log.splitlines() if line.strip()]
    if len(lines) > 50:
        shown = "\n".join(lines[:50])
        return f"{shown}\n\n_… and {len(lines) - 50} more commits._"
    return "\n".join(lines)


def prs_section(prev_tag: str, tag: str, repo: str) -> str:
    numbers: list[int] = []
    if prev_tag:
        raw = sh(["git", "log", "--pretty=format:%s", f"{prev_tag}..{tag}"])
        seen: set[int] = set()
        for subject in raw.splitlines():
            for match in re.finditer(r"\(#(\d+)\)", subject):
                num = int(match.group(1))
                if num not in seen:
                    seen.add(num)
                    numbers.append(num)
    if not numbers:
        return ""
    items = [f"- [#{n}](https://github.com/{repo}/pull/{n})" for n in sorted(numbers, reverse=True)]
    return "\n".join(items)


def main() -> int:
    tag = os.environ["TAG"]
    version = os.environ["VERSION"]
    prev_tag = os.environ.get("PREV_TAG", "").strip()
    repo = os.environ["REPOSITORY"]
    aur_package = os.environ.get("AUR_PACKAGE", "zapret-zen-bin")
    sha = os.environ.get("GITHUB_SHA", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    base = read("base_body.md") or f"Zapret-Zen {version} release."
    build_date = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    parts = [base, ""]

    # --- Changelog -------------------------------------------------------
    parts.append("## Changelog")
    parts.append("")
    parts.append(commits_section(prev_tag, tag, repo))
    parts.append("")
    prs = prs_section(prev_tag, tag, repo)
    if prs:
        parts.append("### Pull Requests")
        parts.append("")
        parts.append(prs)
        parts.append("")

    # --- Mirrors & packages ---------------------------------------------
    parts.append("---")
    parts.append("")
    parts.append("## Зеркала и пакеты для скачивания")
    parts.append("")
    parts.append(
        f"- **GitHub Releases:** https://github.com/{repo}/releases/tag/{tag}"
    )
    parts.append(
        f"- **SourceForge:** https://sourceforge.net/projects/zapret-zen/files/{version}/"
    )
    parts.append(
        f"- **Codeberg:** https://codeberg.org/{repo}/releases/tag/{tag}"
    )
    parts.append(
        f"- **AUR:** https://aur.archlinux.org/packages/{aur_package}"
    )
    parts.append("")
    parts.append("```bash")
    parts.append("# Arch Linux / AUR")
    parts.append(f"yay -S {aur_package}")
    parts.append("# или")
    parts.append(f"paru -S {aur_package}")
    parts.append("```")
    parts.append("")

    # --- Build & attestation --------------------------------------------
    parts.append("---")
    parts.append("")
    parts.append("## Build & Attestation Info")
    parts.append("")
    parts.append(f"- **Tag:** `{tag}`")
    parts.append(f"- **Commit:** `{sha}`")
    parts.append(f"- **Built (UTC):** {build_date}")
    if run_id:
        parts.append(f"- **Workflow run:** {server}/{repo}/actions/runs/{run_id}")
    parts.append("")
    parts.append("Артефакты имеют криптографическую аттестацию происхождения сборки")
    parts.append("(GitHub build provenance). Проверка через GitHub CLI:")
    parts.append("")
    parts.append("```bash")
    parts.append(f"gh attestation verify <имя_файла> --owner {repo.split('/')[0]}")
    parts.append("```")
    parts.append("")
    parts.append("Проверить контрольные суммы:")
    parts.append("")
    parts.append("```bash")
    parts.append("sha256sum -c SHA256SUMS.txt")
    parts.append("```")
    parts.append("")

    # --- Full changelog --------------------------------------------------
    if prev_tag:
        parts.append("---")
        parts.append("")
        parts.append("**Full Changelog:**")
        parts.append(f"https://github.com/{repo}/compare/{prev_tag}...{tag}")
        parts.append("")

    with open("release_body.md", "w", encoding="utf-8") as handle:
        handle.write("\n".join(parts).rstrip() + "\n")

    print(f"Wrote release_body.md for {tag} (prev={prev_tag or '-'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
