#!/usr/bin/env python3
"""Generate the Zapret-Zen Homebrew formula and cask from a published release.

The generator consumes the GitHub Releases API JSON and the release's
``SHA256SUMS.txt`` file. It refuses to emit files unless:

* the release matches the requested channel (stable releases cannot be beta,
  and beta prereleases must use a beta version such as ``3.3b1``);
* each generated package has its complete platform set: Linux x86_64 + aarch64
  tarballs for the Formula and macOS arm64 + x86_64 zips for the Cask. Stable
  releases must provide all four; beta prereleases may provide either platform
  pair, but never a partial pair;
* every artifact URL is the canonical release asset URL in this repository;
* the SHA-256 in ``SHA256SUMS.txt`` is valid and matches the asset digest
  reported by GitHub (when available, which is enforced by default);
* the downloaded ``SHA256SUMS.txt`` matches its release asset digest.

Output is written to ``<output>/Formula/<package>.rb`` and
``<output>/Casks/<package>.rb`` (``zapret-zen`` for stable,
``zapret-zen-beta`` for beta), omitting a package whose platform artifacts are
not available for a partial beta release. The release workflow validates the
generated Ruby before committing it to the separate Homebrew tap repository.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TEMPLATE_DIR = ROOT / "packaging" / "homebrew"
DEFAULT_REPOSITORY = "peshk0v/Zapret-Zen"
SUMS_ASSET_NAME = "SHA256SUMS.txt"
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]*$")
BETA_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)*b[0-9]+$", re.IGNORECASE)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SUMS_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")
PLACEHOLDER_RE = re.compile(r"@@[A-Z0-9_]+@@")

CHANNELS = ("stable", "beta")
CHANNEL_FILES = {
    "stable": ("zapret-zen", "zapret-zen"),
    "beta": ("zapret-zen-beta", "zapret-zen-beta"),
}

# key -> (release asset suffix, template token prefix)
PLATFORMS: Mapping[str, tuple[str, str]] = {
    "linux_arm64": ("linux-aarch64.tar.gz", "LINUX_ARM64"),
    "linux_x86_64": ("linux-x86_64.tar.gz", "LINUX_X86_64"),
    "macos_arm64": ("macos-arm64.zip", "MACOS_ARM64"),
    "macos_x86_64": ("macos-x86_64.zip", "MACOS_X86_64"),
}
PACKAGE_PLATFORMS: Mapping[str, tuple[str, ...]] = {
    "formula": ("linux_arm64", "linux_x86_64"),
    "cask": ("macos_arm64", "macos_x86_64"),
}


class UpdateError(SystemExit):
    """Fatal validation or rendering error with a concise message."""

    def __init__(self, message: str) -> None:
        print(f"error: {message}", file=sys.stderr)
        super().__init__(1)


def _version_from_tag(tag: str) -> str:
    value = tag.strip()
    if value[:1] in {"v", "V"}:
        value = value[1:]
    return value


def normalize_tag(release: Mapping[str, Any], explicit_tag: str | None) -> str:
    tag = str(release.get("tag_name") or "").strip()
    if not tag:
        raise UpdateError("release metadata has no tag_name")
    if explicit_tag is not None and explicit_tag.strip() != tag:
        raise UpdateError(
            f"tag mismatch: --tag {explicit_tag!r} != release tag_name {tag!r}"
        )
    if "/" in tag or "\\" in tag or tag in {".", ".."}:
        raise UpdateError(f"unsafe release tag: {tag!r}")
    return tag


def resolve_version(
    release: Mapping[str, Any], explicit_version: str | None, tag: str
) -> str:
    derived = _version_from_tag(tag)
    if explicit_version is None:
        version = derived
    else:
        version = explicit_version.strip()
        if version != derived:
            raise UpdateError(
                f"version mismatch: --version {version!r} != tag {tag!r} ({derived!r})"
            )
    if not VERSION_RE.fullmatch(version) or ".." in version:
        raise UpdateError(f"invalid release version: {version!r}")
    return version


def is_beta_version(version: str) -> bool:
    return bool(BETA_VERSION_RE.fullmatch(str(version or "").strip()))


def validate_stable_release(release: Mapping[str, Any]) -> None:
    if not isinstance(release, Mapping):
        raise UpdateError("release metadata must be a JSON object")
    if release.get("draft") is True:
        raise UpdateError("refusing to generate Homebrew files from a draft release")
    if release.get("prerelease") is True:
        raise UpdateError(
            "refusing to update the stable Homebrew tap from a prerelease"
        )
    if release.get("prerelease") not in {None, False}:
        raise UpdateError("release metadata has an invalid prerelease flag")
    if release.get("draft") not in {None, False}:
        raise UpdateError("release metadata has an invalid draft flag")


def validate_release_channel(
    release: Mapping[str, Any], channel: str, version: str
) -> None:
    if channel not in CHANNELS:
        raise UpdateError(f"invalid Homebrew channel: {channel!r}")
    if not isinstance(release, Mapping):
        raise UpdateError("release metadata must be a JSON object")
    if release.get("draft") is True:
        raise UpdateError("refusing to generate Homebrew files from a draft release")
    if release.get("draft") not in {None, False}:
        raise UpdateError("release metadata has an invalid draft flag")
    prerelease = release.get("prerelease")
    if prerelease not in {None, False, True}:
        raise UpdateError("release metadata has an invalid prerelease flag")
    if channel == "stable":
        if prerelease is True:
            raise UpdateError(
                "refusing to update the stable Homebrew tap from a prerelease"
            )
        if is_beta_version(version):
            raise UpdateError(
                f"stable Homebrew package cannot use beta version {version!r}"
            )
        return
    if prerelease is not True:
        raise UpdateError(
            "beta Homebrew package requires a prerelease release"
        )
    if not is_beta_version(version):
        raise UpdateError(
            f"beta Homebrew package requires a beta version like 3.3b1, got {version!r}"
        )


def parse_sha256sums(text: str) -> dict[str, str]:
    sums: dict[str, str] = {}
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = SUMS_LINE_RE.fullmatch(line)
        if not match:
            raise UpdateError(
                f"SHA256SUMS.txt line {number} is malformed: {raw_line!r}"
            )
        digest, name = match.group(1).lower(), match.group(2).strip()
        if name.startswith("./"):
            name = name[2:]
        if not name or "/" in name or "\\" in name:
            raise UpdateError(
                f"SHA256SUMS.txt line {number} has an unsafe filename: {name!r}"
            )
        if not SHA256_RE.fullmatch(digest):
            raise UpdateError(f"SHA256SUMS.txt line {number} has an invalid digest")
        previous = sums.get(name)
        if previous is not None and previous != digest:
            raise UpdateError(
                f"SHA256SUMS.txt has conflicting checksums for {name}"
            )
        sums[name] = digest
    return sums


def asset_name(version: str, platform: str) -> str:
    suffix, _token = PLATFORMS[platform]
    return f"zapret-zen-v{version}-{suffix}"


def _asset_map(release: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("release metadata has no assets list")
    result: dict[str, Mapping[str, Any]] = {}
    for asset in assets:
        if not isinstance(asset, Mapping):
            raise UpdateError("release contains an invalid asset entry")
        name = str(asset.get("name") or "").strip()
        if not name:
            raise UpdateError("release contains an asset without a name")
        if name in result:
            raise UpdateError(f"release contains duplicate asset {name!r}")
        result[name] = asset
    return result


def _expected_url(repository: str, tag: str, name: str) -> str:
    return (
        f"https://github.com/{repository}/releases/download/{tag}/{name}"
    )


def _asset_digest(asset: Mapping[str, Any], name: str) -> str:
    digest = asset.get("digest")
    if not isinstance(digest, str) or not digest:
        raise UpdateError(
            f"release asset {name!r} has no GitHub SHA-256 digest; "
            "cannot verify checksum"
        )
    match = re.fullmatch(r"sha256:([0-9a-f]{64})", digest.strip().lower())
    if not match:
        raise UpdateError(f"release asset {name!r} has an invalid digest: {digest!r}")
    return match.group(1)


def validate_release_and_assets(
    release: Mapping[str, Any],
    *,
    repository: str,
    tag: str,
    version: str,
    sums: Mapping[str, str],
    sums_file_bytes: bytes,
    allow_partial_platforms: bool = False,
) -> dict[str, dict[str, str]]:
    assets = _asset_map(release)
    sums_asset = assets.get(SUMS_ASSET_NAME)
    if sums_asset is None:
        raise UpdateError(f"release has no {SUMS_ASSET_NAME} asset")
    sums_url = str(sums_asset.get("browser_download_url") or "")
    expected_sums_url = _expected_url(repository, tag, SUMS_ASSET_NAME)
    if sums_url != expected_sums_url:
        raise UpdateError(
            f"{SUMS_ASSET_NAME} URL is {sums_url!r}, expected {expected_sums_url!r}"
        )
    sums_digest = _asset_digest(sums_asset, SUMS_ASSET_NAME)
    actual_sums_digest = hashlib.sha256(sums_file_bytes).hexdigest()
    if actual_sums_digest != sums_digest:
        raise UpdateError(
            f"{SUMS_ASSET_NAME} content digest {actual_sums_digest} does not match "
            f"release asset digest {sums_digest}"
        )

    resolved: dict[str, dict[str, str]] = {}
    missing: list[str] = []
    for platforms in PACKAGE_PLATFORMS.values():
        present = {
            platform: assets.get(asset_name(version, platform))
            for platform in platforms
        }
        available = {p: a for p, a in present.items() if a is not None}
        if not available:
            if not allow_partial_platforms:
                missing.extend(asset_name(version, platform) for platform in platforms)
            continue
        if len(available) != len(platforms):
            # A half-populated platform pair cannot produce a working package.
            missing.extend(
                asset_name(version, platform)
                for platform, asset in present.items()
                if asset is None
            )
            continue
        for platform, asset in available.items():
            name = asset_name(version, platform)
            url = str(asset.get("browser_download_url") or "")
            expected_url = _expected_url(repository, tag, name)
            if url != expected_url:
                raise UpdateError(
                    f"asset {name} URL is {url!r}, expected {expected_url!r}"
                )
            digest = _asset_digest(asset, name)
            checksum = sums.get(name)
            if checksum is None:
                raise UpdateError(f"{SUMS_ASSET_NAME} has no entry for {name}")
            if checksum != digest:
                raise UpdateError(
                    f"checksum mismatch for {name}: {SUMS_ASSET_NAME} has {checksum}, "
                    f"release asset digest is {digest}"
                )
            resolved[platform] = {"url": url, "sha256": checksum}
    if not resolved and not missing:
        missing = [asset_name(version, platform) for platform in PLATFORMS]
    if missing:
        raise UpdateError(
            "release is missing required artifacts for Homebrew: " + ", ".join(missing)
        )
    return resolved


def verify_downloads(resolved: Mapping[str, Mapping[str, str]]) -> None:
    """Download each artifact and verify its SHA-256 (opt-in, CI-friendly)."""
    for platform, data in resolved.items():
        url = data["url"]
        expected = data["sha256"]
        request = urllib.request.Request(
            url, headers={"User-Agent": "Zapret-Zen-homebrew-updater"}
        )
        hasher = hashlib.sha256()
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    hasher.update(chunk)
        except Exception as error:  # noqa: BLE001 - report download failure
            raise UpdateError(f"cannot download {url}: {error}") from error
        actual = hasher.hexdigest()
        if actual != expected:
            raise UpdateError(
                f"downloaded {platform} artifact checksum mismatch: "
                f"expected {expected}, got {actual}"
            )
        print(f"verified download {platform}: {url} ({actual})")


def render_template(template: str, replacements: Mapping[str, str]) -> str:
    rendered = template
    for key, value in replacements.items():
        token = f"@@{key}@@"
        if token not in rendered:
            raise UpdateError(f"template is missing placeholder {token}")
        rendered = rendered.replace(token, value)
    leftovers = sorted(set(PLACEHOLDER_RE.findall(rendered)))
    if leftovers:
        raise UpdateError(
            "template has unresolved placeholders: " + ", ".join(leftovers)
        )
    return rendered


def render_files(
    *,
    template_dir: Path,
    version: str,
    tag: str,
    resolved: Mapping[str, Mapping[str, str]],
    channel: str = "stable",
) -> dict[str, str]:
    if channel not in CHANNELS:
        raise UpdateError(f"invalid Homebrew channel: {channel!r}")
    formula_name, cask_name = CHANNEL_FILES[channel]
    files: dict[str, str] = {}

    formula_platforms = PACKAGE_PLATFORMS["formula"]
    if all(platform in resolved for platform in formula_platforms):
        formula_template_path = template_dir / "Formula" / f"{formula_name}.rb.in"
        try:
            formula_template = formula_template_path.read_text(encoding="utf-8")
        except OSError as error:
            raise UpdateError(f"cannot read formula template: {error}") from error
        formula_replacements = {"VERSION": version}
        for platform in formula_platforms:
            _suffix, token = PLATFORMS[platform]
            formula_replacements[f"URL_{token}"] = resolved[platform]["url"]
            formula_replacements[f"SHA256_{token}"] = resolved[platform]["sha256"]
        files[f"Formula/{formula_name}.rb"] = render_template(
            formula_template, formula_replacements
        )

    cask_platforms = PACKAGE_PLATFORMS["cask"]
    if all(platform in resolved for platform in cask_platforms):
        cask_template_path = template_dir / "Casks" / f"{cask_name}.rb.in"
        try:
            cask_template = cask_template_path.read_text(encoding="utf-8")
        except OSError as error:
            raise UpdateError(f"cannot read cask template: {error}") from error
        cask_replacements = {"VERSION": version, "TAG": tag}
        for platform in cask_platforms:
            _suffix, token = PLATFORMS[platform]
            cask_replacements[f"SHA256_{token}"] = resolved[platform]["sha256"]
        files[f"Casks/{cask_name}.rb"] = render_template(
            cask_template, cask_replacements
        )

    if not files:
        raise UpdateError(
            "release has no complete platform package (Linux formula or macOS cask)"
        )
    return files


def write_outputs(output_dir: Path, files: Mapping[str, str]) -> list[Path]:
    written: list[Path] = []
    for relative, content in files.items():
        target = output_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        written.append(target)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default=None, help="Release version (e.g. 3.3 or 3.3b1)")
    parser.add_argument("--tag", default=None, help="Release tag (e.g. 3.3 or v3.3)")
    parser.add_argument(
        "--channel",
        default="stable",
        choices=CHANNELS,
        help="Release channel: stable (zapret-zen) or beta (zapret-zen-beta)",
    )
    parser.add_argument(
        "--repository",
        default=DEFAULT_REPOSITORY,
        help="GitHub repository that hosts the release",
    )
    parser.add_argument(
        "--release-json",
        required=True,
        help="GitHub Releases API JSON for the release",
    )
    parser.add_argument(
        "--sums-file",
        required=True,
        help="Downloaded SHA256SUMS.txt for the release",
    )
    parser.add_argument(
        "--template-dir",
        default=str(DEFAULT_TEMPLATE_DIR),
        help="Directory containing Formula/*.rb.in and Casks/*.rb.in",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="Output directory (Formula/<package>.rb and Casks/<package>.rb)",
    )
    parser.add_argument(
        "--verify-downloads",
        action="store_true",
        help="Also download every release artifact and verify its SHA-256",
    )
    args = parser.parse_args(argv)

    try:
        release_path = Path(args.release_json)
        sums_path = Path(args.sums_file)
        try:
            release = json.loads(release_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise UpdateError(f"cannot read release JSON: {error}") from error
        try:
            sums_bytes = sums_path.read_bytes()
        except OSError as error:
            raise UpdateError(f"cannot read SHA256SUMS.txt: {error}") from error

        tag = normalize_tag(release, args.tag)
        version = resolve_version(release, args.version, tag)
        validate_release_channel(release, args.channel, version)
        sums = parse_sha256sums(sums_bytes.decode("utf-8", errors="strict"))
        resolved = validate_release_and_assets(
            release,
            repository=args.repository,
            tag=tag,
            version=version,
            sums=sums,
            sums_file_bytes=sums_bytes,
            allow_partial_platforms=args.channel == "beta",
        )
        if args.verify_downloads:
            verify_downloads(resolved)
        files = render_files(
            template_dir=Path(args.template_dir),
            version=version,
            tag=tag,
            resolved=resolved,
            channel=args.channel,
        )
        written = write_outputs(Path(args.output), files)
    except UnicodeDecodeError as error:
        raise UpdateError(f"SHA256SUMS.txt is not valid UTF-8: {error}") from error

    package_label = "Zapret-Zen Beta" if args.channel == "beta" else "Zapret-Zen"
    print(f"Generated Homebrew metadata for {package_label} {version} (tag {tag}):")
    for path in written:
        print(f"  {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
