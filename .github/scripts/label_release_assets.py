#!/usr/bin/env python3
"""Set readable labels on published GitHub release assets.

The workflow uploads assets in Windows-then-Linux order; this script applies
the labels requested for each artifact using the GitHub Releases API.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request


def release_asset_labels(version: str) -> dict[str, str]:
    """Map exact release asset names to their GitHub display labels.

    Insertion order is also the intended Windows-then-Linux presentation order.
    """
    version = str(version or "").strip()
    if not version:
        raise ValueError("release version is empty")
    return {
        f"install_zapretzen_{version}_universal.exe": "Windows Installer",
        f"zapret_zen_{version}_portable_win_x64.zip": "Windows Portable x64",
        f"zapret_zen_{version}_portable_win_arm64.zip": "Windows Portable ARM64",
        "install.sh": "Linux Installer",
        f"zapret-zen-v{version}-linux-x86_64.deb": "Linux DEB",
        f"zapret-zen-v{version}-linux-x86_64.rpm": "Linux RPM",
        f"zapret-zen-v{version}-linux-x86_64.tar.gz": "Linux TAR GZ",
        "Zapret-Zen-x86_64.AppImage": "Linux APPIMAGE",
        f"zapret-zen-v{version}-linux-aarch64.deb": "Linux DEB ARM64",
        f"zapret-zen-v{version}-linux-aarch64.rpm": "Linux RPM ARM64",
        f"zapret-zen-v{version}-linux-aarch64.tar.gz": "Linux TAR GZ ARM64",
        "Zapret-Zen-aarch64.AppImage": "Linux APPIMAGE ARM64",
        f"zapret-zen-v{version}-macos-x86_64.dmg": "macOS Intel DMG",
        f"zapret-zen-v{version}-macos-x86_64.zip": "macOS Intel ZIP",
        f"zapret-zen-v{version}-macos-arm64.dmg": "macOS ARM64 DMG",
        f"zapret-zen-v{version}-macos-arm64.zip": "macOS ARM64 ZIP",
    }


def _request_json(
    url: str,
    *,
    token: str,
    method: str = "GET",
    payload: dict[str, object] | None = None,
) -> object:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read().decode("utf-8")
    return json.loads(raw) if raw else None


def apply_asset_labels(
    api_url: str,
    repository: str,
    tag: str,
    version: str,
    token: str,
    *,
    request_json=_request_json,
) -> list[str]:
    base = api_url.rstrip("/")
    tag_path = urllib.parse.quote(str(tag), safe="")
    release = request_json(
        f"{base}/repos/{repository}/releases/tags/{tag_path}",
        token=token,
    )
    assets = release.get("assets") if isinstance(release, dict) else []
    assets_by_name = {
        str(asset.get("name") or ""): asset
        for asset in (assets or [])
        if isinstance(asset, dict)
    }
    labeled: list[str] = []
    for asset_name, label in release_asset_labels(version).items():
        asset = assets_by_name.get(asset_name)
        asset_id = asset.get("id") if isinstance(asset, dict) else None
        if not asset_id:
            print(f"::warning::release asset not found: {asset_name}", file=sys.stderr)
            continue
        request_json(
            f"{base}/repos/{repository}/releases/assets/{asset_id}",
            token=token,
            method="PATCH",
            payload={"label": label},
        )
        print(f"Labeled {asset_name}: {label}")
        labeled.append(asset_name)
    return labeled


def main() -> int:
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    tag = os.environ.get("RELEASE_TAG", "").strip()
    version = os.environ.get("RELEASE_VERSION", "").strip()
    token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if not repository or not tag or not version:
        print("::error::GITHUB_REPOSITORY, RELEASE_TAG and RELEASE_VERSION are required", file=sys.stderr)
        return 1
    if not token:
        print("::error::GITHUB_TOKEN is required", file=sys.stderr)
        return 1
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    try:
        labeled = apply_asset_labels(api_url, repository, tag, version, token)
    except Exception as exc:
        print(f"::error::failed to label release assets: {exc}", file=sys.stderr)
        return 1
    expected = len(release_asset_labels(version))
    if len(labeled) != expected:
        print(
            f"::warning::labeled {len(labeled)} of {expected} expected release assets",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
