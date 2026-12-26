#!/usr/bin/env python3
"""Deploy docs/website/ to Neocities through the official API.

The script is intentionally dependency-free (Python standard library only).
It uses the hashes returned by /api/list to upload only changed files,
deletes remote files that no longer exist in the source directory, and then
re-lists the site to verify the result. The API key is read from the
NEOCITIES_API_KEY environment variable and is never printed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

DEFAULT_API_BASE = "https://neocities.org/api"
UPLOAD_BATCH_FILES = 8
UPLOAD_BATCH_BYTES = 80 * 1024 * 1024
DELETE_BATCH_FILES = 50
REQUEST_TIMEOUT = 300

# Remote paths under these prefixes are never deleted by this deployment.
# The website itself does not use them, but they are commonly managed by the
# hosting platform or external verification tooling.
PROTECTED_PREFIXES = (".well-known/",)


class DeployError(RuntimeError):
    """A clear, user-facing deployment error."""


def log(message: str) -> None:
    print(message, flush=True)


def sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_site_path(raw: str) -> str:
    value = str(raw or "").replace("\\", "/").strip("/")
    if not value:
        raise DeployError("empty path returned by the Neocities API")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise DeployError(f"unsafe site path returned by the Neocities API: {raw!r}")
    return value


def is_protected_remote_path(path: str) -> bool:
    normalized = path.lstrip("/")
    return any(normalized.startswith(prefix) for prefix in PROTECTED_PREFIXES)


def collect_local_files(source: Path) -> list[tuple[str, Path]]:
    if not source.is_dir():
        raise DeployError(f"source directory does not exist: {source}")
    if not (source / "index.html").is_file():
        raise DeployError(f"source directory has no index.html: {source}")

    ignored_names = {".DS_Store", "Thumbs.db"}
    files: list[tuple[str, Path]] = []
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            raise DeployError(f"refusing to deploy symbolic link: {path}")
        if not path.is_file():
            continue
        if path.name in ignored_names:
            continue
        relative = path.relative_to(source).as_posix()
        if any(part in ("", ".", "..") for part in relative.split("/")):
            raise DeployError(f"unsafe local path: {relative!r}")
        files.append((relative, path))
    if not files:
        raise DeployError(f"source directory contains no files: {source}")
    return files


class NeocitiesClient:
    def __init__(self, api_key: str, api_base: str = DEFAULT_API_BASE) -> None:
        self._api_key = api_key
        self._api_base = api_base.rstrip("/")

    def _request(
        self,
        method: str,
        endpoint: str,
        *,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict:
        url = f"{self._api_base}{endpoint}"
        request_headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
            "User-Agent": "ZapretZen-Neocities-Deploy/1.0",
        }
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(
            url,
            data=data,
            headers=request_headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as error:
            raw = error.read().decode("utf-8", "replace")
            message = raw[:500]
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    message = str(parsed.get("message") or parsed.get("error_type") or message)
            except ValueError:
                pass
            raise DeployError(
                f"{method} {endpoint} failed with HTTP {error.code}: {message}"
            ) from None
        except urllib.error.URLError as error:
            raise DeployError(
                f"network error calling {endpoint}: {error.reason}"
            ) from None

        if status != 200:
            raise DeployError(f"{method} {endpoint} returned HTTP {status}")

        try:
            payload = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise DeployError(f"{method} {endpoint} returned invalid JSON") from None
        if not isinstance(payload, dict) or payload.get("result") != "success":
            message = payload.get("message") if isinstance(payload, dict) else ""
            error_type = payload.get("error_type") if isinstance(payload, dict) else ""
            raise DeployError(
                f"{method} {endpoint} did not succeed: {error_type or ''} {message or ''}".strip()
            )
        return payload

    def list_site(self) -> tuple[dict[str, dict], set[str]]:
        payload = self._request("GET", "/list")
        raw_files = payload.get("files")
        if not isinstance(raw_files, list):
            raise DeployError("GET /list response did not include a files list")

        files: dict[str, dict] = {}
        directories: set[str] = set()
        for item in raw_files:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            path = normalize_site_path(str(item["path"]))
            if item.get("is_directory"):
                directories.add(path)
            else:
                files[path] = {
                    "size": item.get("size"),
                    "sha1": str(item.get("sha1_hash") or ""),
                }
        return files, directories

    def upload_batch(self, batch: list[tuple[str, Path]]) -> None:
        boundary = f"----ZapretZen{uuid.uuid4().hex}"
        chunks: list[bytes] = []
        for relative, path in batch:
            content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            chunks.append(f"--{boundary}\r\n".encode("ascii"))
            chunks.append(
                (
                    f'Content-Disposition: form-data; name="{relative}"; '
                    f'filename="{path.name}"\r\n'
                ).encode("utf-8")
            )
            chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("ascii"))
            chunks.append(path.read_bytes())
            chunks.append(b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode("ascii"))
        body = b"".join(chunks)
        self._request(
            "POST",
            "/upload",
            data=body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(len(body)),
            },
        )

    def delete_batch(self, paths: list[str]) -> None:
        body = urllib.parse.urlencode(
            [("filenames[]", path) for path in paths]
        ).encode("utf-8")
        self._request(
            "POST",
            "/delete",
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Content-Length": str(len(body)),
            },
        )


def batch_uploads(
    files: list[tuple[str, Path, str, int]]
) -> list[list[tuple[str, Path]]]:
    batches: list[list[tuple[str, Path]]] = []
    current: list[tuple[str, Path]] = []
    current_bytes = 0
    for relative, path, _sha1, size in files:
        if size > UPLOAD_BATCH_BYTES:
            raise DeployError(
                f"file is larger than the {UPLOAD_BATCH_BYTES // (1024 * 1024)} MB upload safety limit: {relative}"
            )
        if current and (
            len(current) >= UPLOAD_BATCH_FILES or current_bytes + size > UPLOAD_BATCH_BYTES
        ):
            batches.append(current)
            current = []
            current_bytes = 0
        current.append((relative, path))
        current_bytes += size
    if current:
        batches.append(current)
    return batches


def verify_deployment(
    client: NeocitiesClient,
    local_files: dict[str, dict],
    deleted_paths: list[str],
) -> None:
    remote_files, _directories = client.list_site()
    problems: list[str] = []

    for relative, info in sorted(local_files.items()):
        remote = remote_files.get(relative)
        if remote is None:
            problems.append(f"missing remotely: {relative}")
            continue
        remote_sha1 = remote.get("sha1") or ""
        if remote_sha1 and remote_sha1 != info["sha1"]:
            problems.append(f"hash mismatch: {relative}")
        if remote.get("size") not in (None, info["size"]):
            problems.append(
                f"size mismatch: {relative} (local {info['size']}, remote {remote.get('size')})"
            )

    for relative in deleted_paths:
        if is_protected_remote_path(relative):
            continue
        if relative in remote_files:
            problems.append(f"still present remotely after deletion: {relative}")

    if problems:
        details = "\n  - ".join(problems[:30])
        suffix = "" if len(problems) <= 30 else f"\n  ... and {len(problems) - 30} more"
        raise DeployError(
            f"deployment verification failed ({len(problems)} problem(s)):\n  - {details}{suffix}"
        )


def run(source: Path, api_key: str, api_base: str, dry_run: bool) -> None:
    source = source.resolve()
    if source.name != "website" or source.parent.name != "docs":
        raise DeployError(
            f"refusing to deploy unexpected source directory: {source} "
            "(expected docs/website, never docs/)"
        )

    local_entries = collect_local_files(source)
    local_files: dict[str, dict] = {}
    upload_candidates: list[tuple[str, Path, str, int]] = []
    total_bytes = 0
    for relative, path in local_entries:
        size = path.stat().st_size
        sha1 = sha1_file(path)
        local_files[relative] = {"size": size, "sha1": sha1}
        upload_candidates.append((relative, path, sha1, size))
        total_bytes += size

    log(
        f"Source: {source}\n"
        f"Local files: {len(local_files)} ({total_bytes / (1024 * 1024):.2f} MB)"
    )

    client = NeocitiesClient(api_key, api_base)
    remote_files, _remote_dirs = client.list_site()
    log(f"Remote files: {len(remote_files)}")

    to_upload: list[tuple[str, Path, str, int]] = []
    for relative, path, sha1, size in upload_candidates:
        remote = remote_files.get(relative)
        if remote is None:
            to_upload.append((relative, path, sha1, size))
            continue
        remote_sha1 = remote.get("sha1") or ""
        if remote_sha1 != sha1 or remote.get("size") not in (None, size):
            to_upload.append((relative, path, sha1, size))

    to_delete: list[str] = []
    for relative in sorted(remote_files):
        if relative in local_files:
            continue
        if is_protected_remote_path(relative):
            log(f"Preserving protected remote path: {relative}")
            continue
        to_delete.append(relative)

    log(f"Files to upload: {len(to_upload)}")
    for relative, _path, _sha1, _size in to_upload:
        log(f"  upload {relative}")
    log(f"Files to delete: {len(to_delete)}")
    for relative in to_delete:
        log(f"  delete {relative}")

    if dry_run:
        log("Dry run: no changes were applied.")
        return

    batches = batch_uploads(to_upload)
    for index, batch in enumerate(batches, start=1):
        log(
            f"Uploading batch {index}/{len(batches)} "
            f"({len(batch)} file(s))…"
        )
        client.upload_batch(batch)

    for index in range(0, len(to_delete), DELETE_BATCH_FILES):
        batch = to_delete[index : index + DELETE_BATCH_FILES]
        log(f"Deleting {len(batch)} file(s)…")
        client.delete_batch(batch)

    log("Verifying remote files against local hashes…")
    verify_deployment(client, local_files, to_delete)
    log(
        "Deployment complete: "
        f"{len(to_upload)} uploaded, {len(to_delete)} deleted, "
        f"{len(local_files)} verified."
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        default="docs/website",
        help="website source directory (must be docs/website)",
    )
    parser.add_argument(
        "--api-base",
        default=DEFAULT_API_BASE,
        help="Neocities API base URL",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="show the plan without uploading or deleting anything",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    api_key = os.environ.get("NEOCITIES_API_KEY", "").strip()
    if not api_key:
        print(
            "error: NEOCITIES_API_KEY environment variable is not set "
            "(configure the repository secret NEOCITIES_API_KEY)",
            file=sys.stderr,
        )
        return 1
    try:
        run(Path(args.source), api_key, args.api_base, bool(args.dry_run))
    except DeployError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
