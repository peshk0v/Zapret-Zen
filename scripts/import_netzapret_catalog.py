#!/usr/bin/env python3
"""Import the NetZapret service catalog into Zapret-Zen's extended schema.

The importer is offline and deterministic: it reads a checked-out
``RixyPow/netzapret`` tree at the pinned commit, parses
``src/NetZapret.Core/Services/ServiceCatalog.cs`` and the allowlisted
``config/lists/*.txt`` files, normalizes domains/CIDR entries, validates ids,
paths, uniqueness and limits, and writes the supplemental catalog layer used by
the Rust core. ``russia-blacklist`` stays a separate, disabled artifact and is
not copied into the repository.

Usage:
    python scripts/import_netzapret_catalog.py --source /path/to/netzapret
    python scripts/import_netzapret_catalog.py --source . --check
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "core-rs" / "data" / "service_catalog_netzapret.json"

PINNED_REPO_URL = "https://github.com/RixyPow/netzapret"
PINNED_COMMIT = "9c7944e3635b8bfd34fff7aa02bc258d70c25f64"
PINNED_VERSION = "1.11.3"

CATALOG_CS = "src/NetZapret.Core/Services/ServiceCatalog.cs"
CONSTANT_FILES = (
    "src/NetZapret.Core/Services/ServiceCatalog.cs",
    "src/NetZapret.Core/Rules/ProgramCapture.cs",
    "src/NetZapret.Core/Services/GameServerLearn.cs",
)
LIST_PREFIX = "config/lists/"
RUSSIA_BLACKLIST = "config/lists/russia-blacklist.txt"

MAX_SERVICES = 200
MAX_PARTS_PER_SERVICE = 64
MAX_DOMAINS_PER_PART = 10000
MAX_IPS_PER_PART = 10000
MAX_LIST_BYTES = 2 * 1024 * 1024
MAX_TOTAL_ENTRIES = 50000
# Minecraft is handled by the Minecraft Fix mod; keep the built-in service
# out of the catalog so it cannot double-apply domains or conflict with the mod.
EXCLUDED_SERVICE_IDS = {"minecraft"}

SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
SAFE_LIST_NAME = re.compile(r"^[A-Za-z0-9_.+-]+\.txt$")
DOMAIN_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

NAME_TO_ID = {
    "Discord": "discord",
    "YouTube": "youtube",
    "Telegram": "telegram-desktop",
    "Instagram": "instagram",
    "Facebook": "facebook",
    "Twitch": "twitch",
    "Kick": "kick",
    "DonationAlerts": "donationalerts",
    "Roblox": "roblox",
    "Steam": "steam",
    "Valheim": "valheim",
    "TikTok": "tiktok",
    "SoundCloud": "soundcloud",
    "WhatsApp": "whatsapp",
    "GitHub": "github",
    "VirusTotal": "virustotal",
    "Gemini и Antigravity": "gemini",
    "Claude": "claude",
    "Riot и Valorant": "riot-games",
    "Photon: R.E.P.O. и другие": "photon",
    "ARC Raiders": "arc-raiders",
    "Albion Online": "albion-online",
    "Pinterest": "pinterest",
    "Bluesky": "bluesky",
    "Google": "google",
    "Speedtest": "speedtest",
    "Капчи": "captcha",
    "Twitter / X": "x-twitter",
    "Reddit": "reddit",
    "Netflix": "netflix",
    "Figma": "figma",
    "Cloudflare": "cloudflare",
    "Epic Games и Fortnite": "epic-games",
    "Battle.net и Blizzard": "battle-net",
    "Spotify": "spotify",
    "Spotify: сайт и вход": "spotify",
    "Spotify: музыка и обложки": "spotify",
    "ChatGPT": "chatgpt",
    "DeepSeek": "deepseek",
    "Perplexity": "perplexity",
    "Grok": "grok",
    "Mistral": "mistral",
    "Hugging Face": "huggingface",
    "TMDB: постеры и описания": "tmdb",
    "Vimeo": "vimeo",
    "Crunchyroll": "crunchyroll",
    "SeriesGraph": "seriesgraph",
    "Signal": "signal",
    "Viber": "viber",
    "Ubisoft": "ubisoft",
    "Wardogs": "wardogs",
    "itch.io": "itch-io",
    "RuTracker": "rutracker",
    "Rutor": "rutor",
    "Notion": "notion",
    "Obsidian": "obsidian",
    "Fandom": "fandom",
    "Miro": "miro",
    "Slack": "slack",
    "Zoom": "zoom",
    "Atlassian: Jira, Confluence, Trello": "atlassian",
    "Dropbox": "dropbox",
    "Proton: почта и диск": "proton",
    "Stack Overflow": "stackoverflow",
    "npm": "npm",
    "PyPI и python.org": "pypi",
    "Docker Hub": "docker",
    "JetBrains": "jetbrains",
    "Википедия": "wikipedia",
    "Интернет-архив": "archive-org",
    "Medium": "medium",
    "CloudFront": "cloudfront",
    "Amazon": "amazon",
    "Apple": "apple",
    "Microsoft Store": "microsoft-store",
    "Rockstar": "rockstar",
    "Xbox": "xbox",
    "Twitter / X по адресам": "x-twitter",
    "Aion 2 и NCSoft Purple": "aion-2",
    "Arknights и Yostar": "arknights",
    "EA и Origin": "ea-origin",
    "HoYoverse: Genshin и Honkai": "hoyoverse",
    "Nexon и Blue Archive": "nexon",
}

SERVICE_GROUP_BY_ID = {
    "gaming": {
        "aion-2", "albion-online", "arc-raiders", "arknights", "battle-net",
        "dead-by-daylight", "dnd", "ea-origin", "easy-anti-cheat", "epic-games",
        "gog", "goose-goose-duck", "hoyoverse", "itch-io", "league-of-legends",
        "minecraft", "mtg-arena", "nexon", "nintendo", "photon",
        "playstation-network", "riot-games", "roblox", "rockstar", "steam",
        "ubisoft", "valheim", "wardogs", "xbox-live",
    },
    "socials": {
        "discord", "telegram-desktop", "signal", "viber", "whatsapp",
        "facetime", "facebook", "instagram", "tiktok", "x-twitter",
        "reddit", "bluesky", "pinterest", "linkedin", "wplace",
    },
    "media": {
        "youtube", "twitch", "kick", "netflix", "crunchyroll",
        "vimeo", "spotify", "soundcloud", "tmdb", "seriesgraph",
        "donationalerts",
    },
    "ai": {
        "ai", "chatgpt", "claude", "deepseek", "gemini",
        "grok", "huggingface", "mistral", "perplexity",
    },
    "dev": {
        "github", "jetbrains", "stackoverflow", "npm", "pypi",
        "docker",
    },
    "workplace": {
        "figma", "notion", "obsidian", "miro", "atlassian",
        "slack", "zoom", "medium", "wikipedia", "fandom",
    },
    "files": {
        "dropbox", "proton", "archive-org", "rutor", "rutracker",
    },
    "platform": {
        "amazon", "apple", "google", "microsoft-store", "cloudflare",
        "cloudfront", "speedtest", "captcha", "virustotal",
    },
}
GROUP_BY_SERVICE_ID = {
    service_id: group_id
    for group_id, service_ids in SERVICE_GROUP_BY_ID.items()
    for service_id in service_ids
}

GROUPS = [
    {"id": "gaming", "name": "Gaming", "order": 10},
    {"id": "socials", "name": "Social & Messaging", "order": 20},
    {"id": "media", "name": "Media & Streaming", "order": 30},
    {"id": "ai", "name": "AI", "order": 40},
    {"id": "dev", "name": "Development", "order": 50},
    {"id": "workplace", "name": "Workplace", "order": 60},
    {"id": "files", "name": "Files & Torrents", "order": 70},
    {"id": "platform", "name": "Platforms", "order": 80},
    {"id": "general", "name": "General", "order": 100},
]

def fail(message: str) -> None:
    raise SystemExit(f"import_netzapret_catalog: {message}")


def static_id(text: str) -> str:
    transliterated = "".join(TRANSLIT.get(ch, ch) for ch in text.lower())
    slug = re.sub(r"[^a-z0-9]+", "-", transliterated).strip("-")
    if not slug:
        slug = hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]
    return slug


def service_id_for(name: str) -> str:
    if name in NAME_TO_ID:
        return NAME_TO_ID[name]
    return static_id(name)


def group_for(name: str) -> str:
    return GROUP_BY_SERVICE_ID.get(service_id_for(name), "general")


def strip_comments(text: str) -> str:
    result: list[str] = []
    index = 0
    length = len(text)
    in_string = False
    verbatim = False
    while index < length:
        char = text[index]
        if in_string:
            result.append(char)
            if verbatim:
                if char == '"':
                    if index + 1 < length and text[index + 1] == '"':
                        result.append('"')
                        index += 2
                        continue
                    in_string = False
                    verbatim = False
            else:
                if char == "\\" and index + 1 < length:
                    result.append(text[index + 1])
                    index += 2
                    continue
                if char == '"':
                    in_string = False
            index += 1
            continue
        if char == '"':
            if result and result[-1] == "@":
                result.pop()
                verbatim = True
            else:
                verbatim = False
            in_string = True
            result.append('"')
            index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "/":
            while index < length and text[index] != "\n":
                index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "*":
            index += 2
            while index + 1 < length and not (text[index] == "*" and text[index + 1] == "/"):
                index += 1
            index += 2
            continue
        result.append(char)
        index += 1
    return "".join(result)


def find_matching(text: str, start: int, opener: str, closer: str) -> int:
    if start >= len(text) or text[start] != opener:
        fail(f"expected {opener!r} at offset {start}")
    depth = 0
    in_string = False
    verbatim = False
    index = start
    while index < len(text):
        char = text[index]
        if in_string:
            if verbatim:
                if char == '"':
                    if index + 1 < len(text) and text[index + 1] == '"':
                        index += 2
                        continue
                    in_string = False
                    verbatim = False
            else:
                if char == "\\":
                    index += 2
                    continue
                if char == '"':
                    in_string = False
            index += 1
            continue
        if char == "@" and index + 1 < len(text) and text[index + 1] == '"':
            in_string = True
            verbatim = True
            index += 2
            continue
        if char == '"':
            in_string = True
            verbatim = False
            index += 1
            continue
        if char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return index
        index += 1
    fail(f"unclosed {opener!r} at offset {start}")


def split_top_level(text: str, delimiter: str = ",") -> list[str]:
    items: list[str] = []
    current: list[str] = []
    depth = 0
    in_string = False
    verbatim = False
    index = 0
    while index < len(text):
        char = text[index]
        if in_string:
            current.append(char)
            if verbatim:
                if char == '"':
                    if index + 1 < len(text) and text[index + 1] == '"':
                        current.append('"')
                        index += 2
                        continue
                    in_string = False
                    verbatim = False
            else:
                if char == "\\" and index + 1 < len(text):
                    current.append(text[index + 1])
                    index += 2
                    continue
                if char == '"':
                    in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            current.append(char)
            index += 1
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == delimiter and depth == 0:
            items.append("".join(current).strip())
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    tail = "".join(current).strip()
    if tail:
        items.append(tail)
    return items


def parse_string_literals(value: str) -> str | None:
    parts: list[str] = []
    index = 0
    found = False
    while index < len(value):
        char = value[index]
        if char != '"':
            index += 1
            continue
        found = True
        index += 1
        buffer: list[str] = []
        while index < len(value):
            char = value[index]
            if char == "\\" and index + 1 < len(value):
                escape = value[index + 1]
                buffer.append({"n": "\n", "t": "\t", "r": "\r"}.get(escape, escape))
                index += 2
                continue
            if char == '"':
                index += 1
                break
            buffer.append(char)
            index += 1
        parts.append("".join(buffer))
    if not found:
        return None
    return "".join(parts)


def parse_properties(body: str) -> dict[str, str]:
    properties: dict[str, str] = {}
    for segment in split_top_level(body, ","):
        if "=" not in segment:
            continue
        key, value = segment.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        properties[key] = value.strip()
    return properties


def parse_bool(value: str | None) -> bool:
    return bool(value and value.strip().lower().startswith("true"))


def parse_helpers(clean: str) -> dict[str, tuple[list[str], dict[str, str]]]:
    helpers: dict[str, tuple[list[str], dict[str, str]]] = {}
    pattern = re.compile(r"\bstatic\s+ServicePart\s+(\w+)\s*\(([^)]*)\)\s*=>\s*new\s*\(\)\s*")
    for match in pattern.finditer(clean):
        brace = clean.find("{", match.end())
        if brace == -1:
            continue
        end = find_matching(clean, brace, "{", "}")
        params: list[str] = []
        for parameter in split_top_level(match.group(2), ","):
            if not parameter:
                continue
            params.append(parameter.strip().split()[-1])
        helpers[match.group(1)] = (params, parse_properties(clean[brace + 1 : end]))
    return helpers


def parse_part_element(
    element: str,
    helpers: dict[str, tuple[list[str], dict[str, str]]],
) -> dict[str, str] | None:
    element = element.strip()
    if not element:
        return None
    if element.startswith("new ServicePart"):
        brace = element.find("{")
        if brace == -1:
            return None
        end = find_matching(element, brace, "{", "}")
        return parse_properties(element[brace + 1 : end])
    call = re.match(r"^(\w+)\s*\((.*)\)\s*$", element, re.DOTALL)
    if not call:
        return None
    name = call.group(1)
    helper = helpers.get(name)
    if helper is None:
        return None
    params, template = helper
    arguments = [parse_string_literals(item) or item.strip() for item in split_top_level(call.group(2), ",")]
    bindings = dict(zip(params, arguments))
    resolved: dict[str, str] = {}
    for key, value in template.items():
        text = value.strip()
        if text in bindings:
            resolved[key] = json.dumps(bindings[text], ensure_ascii=False)
        else:
            resolved[key] = value
    return resolved


def parse_definitions(clean: str) -> tuple[list[dict], list[str]]:
    warnings: list[str] = []
    helpers = parse_helpers(clean)
    marker = re.search(r"IReadOnlyList\s*<\s*ServiceDefinition\s*>\s*All\s*\{[^}]*\}\s*=", clean)
    if marker is None:
        fail("could not find the ServiceCatalog.All collection")
    rest = clean[marker.end() :]
    bracket = rest.find("[")
    if bracket == -1:
        fail("ServiceCatalog.All is not a collection expression")
    end = find_matching(rest, bracket, "[", "]")
    collection = rest[bracket + 1 : end]
    definitions: list[dict] = []
    for match in re.finditer(r"\bnew\s+ServiceDefinition\s*\{", collection):
        brace = match.end() - 1
        block_end = find_matching(collection, brace, "{", "}")
        properties = parse_properties(collection[brace + 1 : block_end])
        name = parse_string_literals(properties.get("Name", "")) or ""
        if not name:
            warnings.append("skipped a ServiceDefinition without a Name")
            continue
        grouping = parse_bool(properties.get("Grouping"))
        parts: list[dict[str, str]] = []
        parts_value = properties.get("Parts", "")
        part_bracket = parts_value.find("[")
        if part_bracket != -1:
            part_end = find_matching(parts_value, part_bracket, "[", "]")
            for element in split_top_level(parts_value[part_bracket + 1 : part_end], ","):
                part = parse_part_element(element, helpers)
                if part is None:
                    warnings.append(f"{name}: skipped an unrecognised service part expression")
                    continue
                parts.append(part)
        definitions.append({"name": name, "grouping": grouping, "parts": parts})
    return definitions, warnings


def resolve_constants(source: Path) -> dict[str, str]:
    constants = {"RegistryList": RUSSIA_BLACKLIST}
    patterns = {
        "RiotNetwork": "src/NetZapret.Core/Rules/ProgramCapture.cs",
        "ArcRaidersList": "src/NetZapret.Core/Services/GameServerLearn.cs",
    }
    for constant, relative in patterns.items():
        path = source / relative
        if not path.is_file():
            fail(f"missing NetZapret constant file: {relative}")
        match = re.search(rf"\b{constant}\s*=\s*\"([^\"]+)\"", path.read_text(encoding="utf-8-sig"))
        if match is None:
            fail(f"constant {constant} not found in {relative}")
        constants[constant] = match.group(1)
    return constants


def resolve_list_value(value: str, constants: dict[str, str]) -> str | None:
    literal = parse_string_literals(value)
    if literal is not None:
        return literal.strip()
    identifier = value.strip()
    if identifier in constants:
        return constants[identifier]
    if identifier.startswith("GameServerLearn."):
        key = identifier.split(".", 1)[1]
        return constants.get(key)
    if identifier.startswith("ProgramCapture."):
        key = identifier.split(".", 1)[1]
        return constants.get(key)
    return None


def normalize_domain(raw: str) -> str | None:
    value = raw.strip().lower().rstrip(".")
    if not value:
        return None
    wildcard = False
    if value.startswith("*."):
        wildcard = True
        value = value[2:]
    if not value or "." not in value or len(value) > 253:
        return None
    if any(char.isspace() for char in value) or "/" in value or "\\" in value or ":" in value:
        return None
    labels = value.split(".")
    if any(not DOMAIN_LABEL.fullmatch(label) for label in labels):
        return None
    if labels[-1].isdigit():
        return None
    if any(len(label) > 63 for label in labels):
        return None
    return f"*.{value}" if wildcard else value


def normalize_ip(raw: str) -> str | None:
    value = raw.strip()
    try:
        if "/" in value:
            network = ipaddress.ip_network(value, strict=False)
            return str(network)
        address = ipaddress.ip_address(value)
        return str(address)
    except ValueError:
        return None


def safe_list_path(source: Path, list_value: str) -> tuple[str, Path] | None:
    normalized = list_value.replace("\\", "/").strip()
    if not normalized.startswith(LIST_PREFIX):
        return None
    name = normalized[len(LIST_PREFIX) :]
    if "/" in name or "\\" in name or ".." in name or name.startswith("."):
        return None
    if not SAFE_LIST_NAME.fullmatch(name):
        return None
    path = source / LIST_PREFIX / name
    try:
        resolved = path.resolve()
        root = (source / LIST_PREFIX).resolve()
        resolved.relative_to(root)
    except (OSError, ValueError):
        return None
    if not resolved.is_file():
        return None
    return normalized, resolved


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_list(
    path: Path,
    *,
    version: str,
    warnings: list[str],
    relative: str,
) -> tuple[list[str], list[str], dict]:
    size = path.stat().st_size
    if size > MAX_LIST_BYTES:
        fail(f"list {relative} exceeds the size limit ({size} > {MAX_LIST_BYTES} bytes)")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as error:
        fail(f"list {relative} is not UTF-8: {error}")
    domains: list[str] = []
    ips: list[str] = []
    seen_domains: set[str] = set()
    seen_ips: set[str] = set()
    invalid = 0
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        ip = normalize_ip(line)
        if ip is not None:
            if ip not in seen_ips:
                seen_ips.add(ip)
                ips.append(ip)
            continue
        domain = normalize_domain(line)
        if domain is None:
            invalid += 1
            if invalid <= 5:
                warnings.append(f"{relative}: skipped invalid entry {line[:80]!r}")
            continue
        if domain not in seen_domains:
            seen_domains.add(domain)
            domains.append(domain)
    if invalid > 5:
        warnings.append(f"{relative}: skipped {invalid} invalid entries in total")
    if len(domains) > MAX_DOMAINS_PER_PART:
        fail(f"list {relative} has too many domains ({len(domains)} > {MAX_DOMAINS_PER_PART})")
    if len(ips) > MAX_IPS_PER_PART:
        fail(f"list {relative} has too many addresses ({len(ips)} > {MAX_IPS_PER_PART})")
    return domains, ips, {
        "source_file": relative,
        "sha256": file_sha256(path),
        "source_version": version,
        "license": "MIT",
    }


def build_catalog(source: Path, version: str, commit: str) -> tuple[dict, list[str]]:
    catalog_path = source / CATALOG_CS
    if not catalog_path.is_file():
        fail(f"missing {CATALOG_CS}")
    license_path = source / "LICENSE"
    if not license_path.is_file():
        fail("missing NetZapret LICENSE")
    license_text = license_path.read_text(encoding="utf-8-sig", errors="replace")
    if "MIT License" not in license_text or "RixyPow" not in license_text:
        fail("NetZapret LICENSE does not look like the expected MIT notice")
    constants = resolve_constants(source)
    clean = strip_comments(catalog_path.read_text(encoding="utf-8-sig"))
    definitions, warnings = parse_definitions(clean)
    services_by_id: dict[str, dict] = {}
    separate: list[dict] = []
    total_entries = 0
    catalog_sha = file_sha256(catalog_path)

    def add_part_to_service(
        service_name: str,
        service_group: str,
        part_props: dict[str, str],
    ) -> None:
        nonlocal total_entries
        part_name = parse_string_literals(part_props.get("Name", "")) or "Part"
        list_value = resolve_list_value(part_props.get("List", ""), constants)
        if list_value is None:
            warnings.append(f"{service_name}/{part_name}: list expression is not allowlisted")
            return
        normalized = list_value.replace("\\", "/").strip()
        if normalized == RUSSIA_BLACKLIST:
            path = source / RUSSIA_BLACKLIST
            if not path.is_file():
                warnings.append("russia-blacklist list file is missing")
                return
            separate.append(
                {
                    "id": "russia-blacklist",
                    "title": "Реестр блокировок РФ",
                    "file": "russia-blacklist.txt",
                    "enabled": False,
                    "provenance": {
                        "source_file": RUSSIA_BLACKLIST,
                        "sha256": file_sha256(path),
                        "source_version": version,
                        "license": "MIT",
                    },
                }
            )
            return
        resolved = safe_list_path(source, list_value)
        if resolved is None:
            warnings.append(f"{service_name}/{part_name}: list path is not allowlisted: {list_value!r}")
            return
        relative, path = resolved
        domains, ips, provenance = read_list(
            path, version=version, warnings=warnings, relative=relative
        )
        if not domains and not ips:
            warnings.append(f"{service_name}/{part_name}: list is empty, part skipped ({relative})")
            return
        total_entries += len(domains) + len(ips)
        if total_entries > MAX_TOTAL_ENTRIES:
            fail(f"catalog exceeds the total entry limit ({total_entries} > {MAX_TOTAL_ENTRIES})")
        service_id = service_id_for(service_name)
        if service_id in EXCLUDED_SERVICE_IDS:
            return
        service = services_by_id.setdefault(
            service_id,
            {
                "id": service_id,
                "name": service_name,
                "group": service_group,
                "icon": f"{service_id}.png",
                "always_apply": False,
                "parts": [],
                "provenance": {
                    "source_file": CATALOG_CS,
                    "sha256": catalog_sha,
                    "source_version": version,
                    "license": "MIT",
                },
                "revision": 1,
            },
        )
        part_id = static_id(Path(relative).stem)
        existing_ids = {part["id"] for part in service["parts"]}
        if part_id in existing_ids:
            suffix = 2
            while f"{part_id}-{suffix}" in existing_ids:
                suffix += 1
            part_id = f"{part_id}-{suffix}"
        if len(service["parts"]) >= MAX_PARTS_PER_SERVICE:
            fail(f"service {service_id} has too many parts (limit {MAX_PARTS_PER_SERVICE})")
        kind = "mixed" if domains and ips else ("domain" if domains else "address")
        probe = parse_string_literals(part_props.get("Probe", "")) or ""
        note = parse_string_literals(part_props.get("Note", "")) or ""
        service["parts"].append(
            {
                "id": part_id,
                "name": part_name,
                "kind": kind,
                "domains": domains,
                "google_domains": [],
                "exclude_domains": [],
                "ips": ips,
                "exclude_ips": [],
                "hosts": [],
                "extra_lists": [],
                "extra_list_files": [],
                "zapret2_args": [],
                "test_targets": [],
                "provenance": provenance,
                "default_off": parse_bool(part_props.get("DefaultOff")),
                "note": note,
                "probe": probe,
            }
        )

    for definition in definitions:
        name = definition["name"]
        if name == "Реестр блокировок РФ":
            for part in definition["parts"]:
                add_part_to_service("russia-blacklist", "general", part)
            continue
        if definition["grouping"]:
            for part in definition["parts"]:
                part_name = parse_string_literals(part.get("Name", "")) or "Service"
                part_group = group_for(part_name)
                add_part_to_service(part_name, part_group, part)
            continue
        group = group_for(name)
        for part in definition["parts"]:
            add_part_to_service(name, group, part)

    if len(services_by_id) > MAX_SERVICES:
        fail(f"catalog has too many services ({len(services_by_id)} > {MAX_SERVICES})")
    services = [services_by_id[key] for key in sorted(services_by_id)]
    for service in services:
        if not SAFE_ID.fullmatch(service["id"]):
            fail(f"generated an unsafe service id: {service['id']!r}")
        if not service["parts"]:
            fail(f"service {service['id']} has no importable parts")
        for part in service["parts"]:
            if not SAFE_ID.fullmatch(part["id"]):
                fail(f"unsafe part id: {part['id']!r}")
    separate.sort(key=lambda item: item["id"])
    catalog = {
        "schema_version": 1,
        "source": {
            "name": "RixyPow/netzapret",
            "url": PINNED_REPO_URL,
            "version": version,
            "commit": commit,
            "license": "MIT",
            "license_file": "LICENSE",
            "retrieved_at": "",
        },
        "groups": GROUPS,
        "services": services,
        "separate_lists": separate,
    }
    return catalog, warnings


def summarize_catalog(catalog: dict) -> dict[str, int]:
    domains = 0
    ips = 0
    parts = 0
    for service in catalog["services"]:
        for part in service["parts"]:
            parts += 1
            domains += len(part["domains"]) + len(part["google_domains"])
            ips += len(part["ips"])
    return {
        "services": len(catalog["services"]),
        "parts": parts,
        "domains": domains,
        "ips": ips,
    }


def build_diff(old: dict | None, new: dict, warnings: list[str]) -> dict:
    old_services = {item["id"]: item for item in (old or {}).get("services", [])}
    new_services = {item["id"]: item for item in new["services"]}
    added = sorted(set(new_services) - set(old_services))
    removed = sorted(set(old_services) - set(new_services))
    changed = sorted(
        key for key in set(old_services) & set(new_services) if old_services[key] != new_services[key]
    )

    def part_map(catalog: dict) -> dict[str, dict]:
        return {
            f"{service['id']}/{part['id']}": part
            for service in catalog.get("services", [])
            for part in service.get("parts", [])
        }

    old_parts = part_map(old or {})
    new_parts = part_map(new)
    stats = summarize_catalog(new)
    return {
        "added_services": added,
        "removed_services": removed,
        "changed_services": changed,
        "added_parts": sorted(set(new_parts) - set(old_parts)),
        "removed_parts": sorted(set(old_parts) - set(new_parts)),
        "changed_parts": sorted(
            key for key in set(old_parts) & set(new_parts) if old_parts[key] != new_parts[key]
        ),
        "stats": stats,
        "warnings": warnings,
    }


def serialize(catalog: dict) -> bytes:
    text = json.dumps(catalog, ensure_ascii=False, indent=2)
    return (text + "\n").encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="checked-out RixyPow/netzapret tree")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--version", default=PINNED_VERSION)
    parser.add_argument("--commit", default=PINNED_COMMIT)
    parser.add_argument("--report", help="write a JSON diff report here")
    parser.add_argument("--check", action="store_true", help="fail if the output would change")
    args = parser.parse_args()

    source = Path(args.source).resolve()
    git_dir = source / ".git"
    if git_dir.exists():
        try:
            head = subprocess.check_output(
                ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
            ).strip()
        except (OSError, subprocess.CalledProcessError) as error:
            fail(f"cannot read git HEAD: {error}")
        if head != args.commit:
            fail(f"source commit {head} does not match pinned commit {args.commit}")

    catalog, warnings = build_catalog(source, args.version, args.commit)
    payload = serialize(catalog)
    output = Path(args.output).resolve()
    old_catalog = None
    old_bytes = None
    if output.is_file():
        old_bytes = output.read_bytes()
        try:
            old_catalog = json.loads(old_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            old_catalog = None
    diff = build_diff(old_catalog, catalog, warnings)
    diff["output_sha256"] = hashlib.sha256(payload).hexdigest()
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(diff, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    stats = diff["stats"]
    print(
        "services={services} parts={parts} domains={domains} ips={ips} "
        "added={a} removed={r} changed={c} warnings={w}".format(
            **stats,
            a=len(diff["added_services"]),
            r=len(diff["removed_services"]),
            c=len(diff["changed_services"]),
            w=len(warnings),
        )
    )
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if args.check:
        if old_bytes != payload:
            print(f"generated catalog is stale: {output}", file=sys.stderr)
            return 1
        print(f"catalog is up to date: {output}")
        return 0
    output.parent.mkdir(parents=True, exist_ok=True)
    if old_bytes != payload:
        output.write_bytes(payload)
    print(f"wrote {output} ({len(payload)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
