#!/usr/bin/env python3
"""Validate the committed NetZapret supplemental service catalog.

Checks schema, source metadata/licence, unique safe ids, groups, part/entry
limits, domain/CIDR syntax, allowlisted provenance files and SHA-256 shape,
test-target links, and that ``russia-blacklist`` stays a separate disabled
artifact instead of a normal service.

Usage:
    python scripts/check_service_catalog.py
    python scripts/check_service_catalog.py --catalog path/to/catalog.json
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = ROOT / "core-rs" / "data" / "service_catalog_netzapret.json"

PINNED_COMMIT = "9c7944e3635b8bfd34fff7aa02bc258d70c25f64"
PINNED_VERSION = "1.11.3"

SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
SAFE_FILE = re.compile(r"^[A-Za-z0-9_.+-]+\.txt$")
DOMAIN_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
MAX_SERVICES = 200
MAX_PARTS = 64
MAX_DOMAINS = 10000
MAX_IPS = 10000


def valid_domain(value: str) -> bool:
    text = value[1:] if value.startswith("*.") else value
    if not text or len(text) > 253 or "." not in text:
        return False
    labels = text.split(".")
    if any(not DOMAIN_LABEL.fullmatch(label) for label in labels):
        return False
    return not labels[-1].isdigit()


def valid_ip(value: str) -> bool:
    try:
        if "/" in value:
            ipaddress.ip_network(value, strict=False)
        else:
            ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def valid_target(value: str) -> bool:
    if value.startswith("PING:"):
        return bool(value[5:].strip())
    return value.startswith(("https://", "http://")) and len(value) > 8 and " " not in value


def unsafe_path(value: str) -> bool:
    return (
        not value
        or value.startswith("/")
        or value.startswith("\\")
        or ".." in value.replace("\\", "/").split("/")
    )


def validate_catalog(catalog: object) -> list[str]:
    errors: list[str] = []
    if not isinstance(catalog, dict):
        return ["catalog root is not an object"]
    if catalog.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    source = catalog.get("source")
    if not isinstance(source, dict):
        errors.append("missing source metadata")
        source = {}
    if source.get("name") != "RixyPow/netzapret":
        errors.append("source.name must be RixyPow/netzapret")
    if source.get("url") != "https://github.com/RixyPow/netzapret":
        errors.append("source.url must point at RixyPow/netzapret")
    if source.get("commit") != PINNED_COMMIT:
        errors.append(f"source.commit must be the pinned commit {PINNED_COMMIT}")
    if source.get("version") != PINNED_VERSION:
        errors.append(f"source.version must be {PINNED_VERSION}")
    if source.get("license") != "MIT" or source.get("license_file") != "LICENSE":
        errors.append("source licence metadata must be MIT/LICENSE")

    groups = catalog.get("groups")
    group_ids = set()
    if not isinstance(groups, list):
        errors.append("groups must be a list")
        groups = []
    for group in groups:
        if not isinstance(group, dict) or not SAFE_ID.fullmatch(str(group.get("id", ""))):
            errors.append(f"invalid group entry: {group!r}")
        else:
            group_ids.add(group["id"])

    services = catalog.get("services")
    if not isinstance(services, list):
        errors.append("services must be a list")
        services = []
    if len(services) > MAX_SERVICES:
        errors.append(f"too many services: {len(services)} > {MAX_SERVICES}")
    seen_services: set[str] = set()
    total_domains = 0
    total_ips = 0
    for service in services:
        if not isinstance(service, dict):
            errors.append("service entry is not an object")
            continue
        sid = str(service.get("id", ""))
        if not SAFE_ID.fullmatch(sid):
            errors.append(f"unsafe service id: {sid!r}")
        if sid in seen_services:
            errors.append(f"duplicate service id: {sid}")
        seen_services.add(sid)
        if sid == "russia-blacklist":
            errors.append("russia-blacklist must not be a normal service")
        if service.get("group") not in group_ids:
            errors.append(f"{sid}: unknown group {service.get('group')!r}")
        provenance = service.get("provenance")
        if not isinstance(provenance, dict):
            errors.append(f"{sid}: missing service provenance")
        else:
            if provenance.get("license") != "MIT":
                errors.append(f"{sid}: provenance licence must be MIT")
            if not HEX64.fullmatch(str(provenance.get("sha256", ""))):
                errors.append(f"{sid}: invalid provenance sha256")
            if unsafe_path(str(provenance.get("source_file", ""))):
                errors.append(f"{sid}: unsafe provenance path")
        parts = service.get("parts")
        if not isinstance(parts, list) or not parts:
            errors.append(f"{sid}: service has no parts")
            continue
        if len(parts) > MAX_PARTS:
            errors.append(f"{sid}: too many parts ({len(parts)})")
        seen_parts: set[str] = set()
        for part in parts:
            if not isinstance(part, dict):
                errors.append(f"{sid}: part is not an object")
                continue
            pid = str(part.get("id", ""))
            if not SAFE_ID.fullmatch(pid):
                errors.append(f"{sid}: unsafe part id {pid!r}")
            if pid in seen_parts:
                errors.append(f"{sid}: duplicate part id {pid}")
            seen_parts.add(pid)
            if part.get("kind") not in {"domain", "address", "mixed"}:
                errors.append(f"{sid}/{pid}: invalid kind {part.get('kind')!r}")
            domains = part.get("domains", [])
            ips = part.get("ips", [])
            if not isinstance(domains, list) or not isinstance(ips, list):
                errors.append(f"{sid}/{pid}: domains/ips must be lists")
                continue
            if len(domains) > MAX_DOMAINS or len(ips) > MAX_IPS:
                errors.append(f"{sid}/{pid}: entry limit exceeded")
            total_domains += len(domains)
            total_ips += len(ips)
            for domain in domains:
                if not isinstance(domain, str) or not valid_domain(domain):
                    errors.append(f"{sid}/{pid}: invalid domain {domain!r}")
            for ip in ips:
                if not isinstance(ip, str) or not valid_ip(ip):
                    errors.append(f"{sid}/{pid}: invalid address {ip!r}")
            for target in part.get("test_targets", []) or []:
                if not isinstance(target, dict) or not valid_target(str(target.get("url", ""))):
                    errors.append(f"{sid}/{pid}: invalid test target {target!r}")
            part_provenance = part.get("provenance")
            if not isinstance(part_provenance, dict):
                errors.append(f"{sid}/{pid}: missing part provenance")
            else:
                source_file = str(part_provenance.get("source_file", ""))
                if not source_file.startswith("config/lists/") or unsafe_path(source_file):
                    errors.append(f"{sid}/{pid}: non-allowlisted source_file {source_file!r}")
                if not HEX64.fullmatch(str(part_provenance.get("sha256", ""))):
                    errors.append(f"{sid}/{pid}: invalid provenance sha256")
                if part_provenance.get("license") != "MIT":
                    errors.append(f"{sid}/{pid}: provenance licence must be MIT")
                if part_provenance.get("source_version") != PINNED_VERSION:
                    errors.append(f"{sid}/{pid}: provenance version mismatch")

    separate = catalog.get("separate_lists")
    if not isinstance(separate, list):
        errors.append("separate_lists must be a list")
        separate = []
    blacklist = [item for item in separate if isinstance(item, dict) and item.get("id") == "russia-blacklist"]
    if len(blacklist) != 1:
        errors.append("russia-blacklist must appear exactly once in separate_lists")
    else:
        artifact = blacklist[0]
        if artifact.get("enabled") is not False:
            errors.append("russia-blacklist must be disabled by default")
        if not SAFE_FILE.fullmatch(str(artifact.get("file", ""))):
            errors.append("russia-blacklist file must be a safe file name")
        provenance = artifact.get("provenance")
        if not isinstance(provenance, dict):
            errors.append("russia-blacklist is missing provenance")
        else:
            if provenance.get("source_file") != "config/lists/russia-blacklist.txt":
                errors.append("russia-blacklist provenance source_file mismatch")
            if not HEX64.fullmatch(str(provenance.get("sha256", ""))):
                errors.append("russia-blacklist provenance sha256 is invalid")
            if provenance.get("license") != "MIT":
                errors.append("russia-blacklist provenance licence must be MIT")

    if total_domains == 0 or total_ips == 0:
        errors.append("imported catalog has no domains or addresses")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    args = parser.parse_args()
    path = Path(args.catalog)
    if not path.is_file():
        print(f"missing catalog: {path}")
        return 1
    payload = path.read_bytes()
    try:
        catalog = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        print(f"invalid catalog JSON: {error}")
        return 1
    errors = validate_catalog(catalog)
    if errors:
        for error in errors[:50]:
            print(f"error: {error}")
        if len(errors) > 50:
            print(f"... and {len(errors) - 50} more")
        return 1
    stats = {
        "services": len(catalog["services"]),
        "parts": sum(len(service["parts"]) for service in catalog["services"]),
        "domains": sum(len(part["domains"]) for service in catalog["services"] for part in service["parts"]),
        "ips": sum(len(part["ips"]) for service in catalog["services"] for part in service["parts"]),
    }
    print(
        "service catalog OK: "
        + " ".join(f"{key}={value}" for key, value in stats.items())
        + f" sha256={hashlib.sha256(payload).hexdigest()}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
