#!/usr/bin/env python3
"""Backport the NetZapret 1.7.0-1.11.0 YouTube/Discord fixes into the
generated strategy presets.

The NetZapret importer copies presets verbatim. That is why the ``Default``
family kept the old behaviour: a QUIC section faked with an all-zero payload
and no ``quic_upgrade``, a googlevideo profile without the ``nz_first2`` window
fix, and no ``--ctrack-timeouts``. Video then starts (the request succeeds) and
stalls a few seconds later, when the DPI cuts the first server response and the
long-lived flow loses its conntrack entry.

This script upgrades an already generated ``.bat`` in place and is idempotent:
running it twice changes nothing. The same ``transform_argv`` is called by
``import_netzapret_presets.py`` so a fresh import of a new NetZapret release
keeps the fixes.

Ported from RixyPow/netzapret:
  * ``nz_first2`` (YT FIX, 1.5.3-1.8.0) on googlevideo/youtube profiles and on
    the Google video-node address ranges;
  * ``quic_upgrade`` (Flowseal 2.0.0, 1.8.0) after the YouTube QUIC fake;
  * a QUIC-by-name profile so QUIC that cannot be matched by IP is covered;
  * ``--ctrack-timeouts=60:43200:60:300`` (1.11.0 optimizer);
  * Discord: QUIC-by-name profile, a dedicated voice address fallback and the
    ``35.214.224.0/20`` voice subnet;
  * safe exclusions: negative ``--hostlist-exclude`` / ``--ipset-exclude`` on
    every profile for Roblox downloads and the user's exclude lists, plus
    narrower UDP capture so media streams and QUIC are not corrupted by broad
    ``payload=all`` fallbacks.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LUA_VIDEO = '--lua-init=@"%LUA%nz-video.lua"'
LUA_QUIC = '--lua-init=@"%LUA%nz-quic-upgrade.lua"'
LUA_PREFIX = "--lua-init="
CTRACK_TIMEOUTS = "--ctrack-timeouts=60:43200:60:300"

OLD_QUIC_FAKE = "--lua-desync=fake:repeats=6:blob=fake_default_quic"
NEW_QUIC_FAKE = (
    "--lua-desync=fake:blob=quic_google:"
    "ip_autottl=-2,3-20:ip6_autottl=-2,3-20:repeats=10:payload=all"
)
QUIC_UPGRADE = "--lua-desync=quic_upgrade"
NZ_FIRST2_RESET = "--lua-desync=nz_first2:reset:far=35"

YT_INTERFACE = "youtube.com (интерфейс)"
YT_CDN = "googlevideo.com (CDN сервера)"
YT_QUIC = "youtube.com (QUIC)"
YT_QUIC_NAME = "youtube.com (QUIC по имени)"
DISCORD_VOICE = "Голосовые звонки/чаты"
DISCORD_QUIC_NAME = "discord.com (QUIC по имени)"
DISCORD_VOICE_IPS = "Discord voice (IP fallback)"

DISCORD_VOICE_NET = """# Discord: голосовые подсети (IP fallback).
#
# Звук идёт по UDP на голые адреса, доменного имени в пакете нет. Список
# намеренно узкий: широкие /16 из ipset-discord.txt задевают чужие сервисы
# Google Cloud и Cloudflare. 35.214.224.0/20 добавлена по отчёту NetZapret
# NZ-14CDF2 (12.12.2026), остальные — из журнала голосовых подключений.
104.29.128.0/19
35.214.224.0/20
35.217.0.0/20
35.217.16.0/20
35.217.32.0/20
35.217.48.0/20
"""

SAFE_EXCLUDE_FILE = "nz-safe-exclude.txt"
SAFE_EXCLUDE_NET = """# Защита загрузок и медиа от DPI-десинка.
#
# Домены, которые работают напрямую и ломаются при подмене/разбиении TLS:
# загрузка установщика и контента Roblox. Подключается как
# --hostlist-exclude, чтобы эти запросы не попали ни в один профиль и не
# обрывались на больших файлах.
setup.rbxcdn.com
setup.roblox.com
contentdelivery.roblox.com
assetdelivery.roblox.com
tr.rbxcdn.com
"""

# Профили по широким диапазонам адресов, которым не нужен весь UDP-поток:
# они ловят только QUIC (443), иначе fake с payload=all попадает в медиа-
# потоки и QUIC чужих сервисов (YouTube, Discord-демонстрации и т.п.).
WIDE_UDP_PROFILES = frozenset(
    {
        "Discord UDP (обычно не нужно)",
        "Cloudflare UDP",
        "Cloudflare legacy UDP",
        "Cloudflare IPv6 legacy UDP",
        "Cloudflare alt UDP",
        "Amazon UDP",
        "OVH UDP",
        "WARP UDP",
        "ZapretKVN UDP",
        "Timeweb UDP",
        "Akamai UDP",
        "Fastly UDP",
        "Google Cloud UDP",
        "DigitalOcean UDP",
        "Hetzner UDP",
        "NovoServe UDP",
        "Datacamp UDP",
        "Railway UDP",
        "FranTech Solutions UDP",
        "Все сайты UDP (айпи)",
    }
)

# Negative exclude filters added to every profile. They are safe when the list
# is empty: an empty *positive* ``--hostlist``/``--ipset`` matches every packet,
# so an early ``pass`` profile built on one would disable the whole strategy
# (the 3.1b9 regression), while ``--hostlist-exclude`` / ``--ipset-exclude``
# simply excludes nothing.
EXCLUDE_OPTIONS: tuple[str, ...] = (
    '--hostlist-exclude="%LISTS%nz-safe-exclude.txt"',
    '--hostlist-exclude="%LISTS%list-exclude-user.txt"',
    '--ipset-exclude="%LISTS%ipset-exclude-user.txt"',
)
# Old 3.1b9 protection profiles: stripped on sight so re-running the transform
# repairs already generated presets.
LEGACY_PROTECTION_PREFIX = "Защита:"

# Upstream carries the YT FIX in the current presets (V13/V14) and in the
# Default family. Legacy Universal V8-V12 are left on their original recipe,
# exactly as NetZapret ships them.
APPLY_PREFIXES: tuple[str, ...] = ("Default v", "Universal V13", "Universal V14")


def should_apply(stem: str) -> bool:
    """True for the presets the ported overlay is meant for."""
    return stem.startswith(APPLY_PREFIXES)


def _split_sections(argv: list[str]) -> list[list[str]]:
    sections: list[list[str]] = []
    current: list[str] = []
    for arg in argv:
        if arg == "--new":
            sections.append(current)
            current = []
        else:
            current.append(arg)
    sections.append(current)
    return sections


def _join_sections(sections: list[list[str]]) -> list[str]:
    argv: list[str] = []
    for index, section in enumerate(sections):
        if index:
            argv.append("--new")
        argv.extend(section)
    return argv


def _section_name(section: list[str]) -> str:
    for arg in section:
        if arg.startswith("--name="):
            return arg[len("--name=") :].strip('"')
    return ""


def _insert_once(argv: list[str], argument: str, after_prefix: str | None = None) -> bool:
    if argument in argv:
        return False
    if after_prefix is not None:
        for index, item in enumerate(argv):
            if item.startswith(after_prefix):
                argv.insert(index + 1, argument)
                return True
    return False


def _globals_end(argv: list[str]) -> int:
    try:
        return argv.index("--new")
    except ValueError:
        return len(argv)


def transform_argv(argv: list[str]) -> list[str]:
    """Apply every ported fix to one engine argv. Idempotent."""
    argv = list(argv)
    sections = _split_sections(argv)
    names = {_section_name(section) for section in sections}

    # Only presets with the canonical YouTube layout are touched. Presets with
    # their own section names ("Default + YouTube no QUIC + wssize") carry a
    # different, deliberate recipe and must be left alone.
    if not names & {YT_INTERFACE, YT_CDN, YT_QUIC}:
        return argv

    head = _globals_end(argv)

    # 1. nz-video / nz-quic-upgrade have to be loaded before any section uses
    #    nz_first2 or quic_upgrade.
    for argument in (LUA_VIDEO, LUA_QUIC):
        if argument in argv[:head]:
            continue
        insert_at = head
        for index in range(head):
            if argv[index].startswith(LUA_PREFIX):
                insert_at = index + 1
        argv.insert(insert_at, argument)
        head += 1

    # 2. The 1.11.0 conntrack optimizer: a long-lived TCP flow must not lose its
    #    engine-side entry after 300 s. 60:43200:60:300 is SYN:EST:FIN:UDP.
    if "--ctrack-disable=0" in argv[:head] and CTRACK_TIMEOUTS not in argv[:head]:
        index = argv.index("--ctrack-disable=0")
        argv.insert(index + 1, CTRACK_TIMEOUTS)
        head += 1
    sections = _split_sections(argv)

    # 3. Profile-level YT FIX and QUIC upgrade.
    for section in sections:
        name = _section_name(section)
        if name in (YT_INTERFACE, YT_CDN):
            if not any("nz_first2" in arg for arg in section):
                first = next(
                    (i for i, arg in enumerate(section) if arg.startswith("--lua-desync=")),
                    len(section),
                )
                section.insert(first, NZ_FIRST2_RESET)
        elif name == YT_QUIC:
            if OLD_QUIC_FAKE in section:
                section.remove(OLD_QUIC_FAKE)
                section.append(NEW_QUIC_FAKE)
            if any(arg.startswith("--lua-desync=fake:") for arg in section):
                if not any("blob=quic_google" in arg for arg in section):
                    for i, arg in enumerate(section):
                        if arg.startswith("--lua-desync=fake:"):
                            section[i] = NEW_QUIC_FAKE
                            break
            if QUIC_UPGRADE not in section:
                section.append(QUIC_UPGRADE)
            if not any(arg == "--payload=all" for arg in section):
                section.append("--payload=all")

    # 4. Discord voice fake: an all-zero payload no longer survives the UDP
    #    filter, the QUIC/Google fake does (NetZapret 1.9.1).
    for section in sections:
        if _section_name(section) != DISCORD_VOICE:
            continue
        for i, arg in enumerate(section):
            if arg.startswith("--lua-desync=fake:") and "fake_default_udp" in arg:
                section[i] = (
                    "--lua-desync=fake:blob=quic_google:"
                    "ip_autottl=-2,3-20:ip6_autottl=-2,3-20:payload=all:repeats=10"
                )

    existing = {_section_name(section) for section in sections}

    def already_present(profile: list[str]) -> bool:
        """True when an equivalent profile exists under any name."""
        ranges = [arg for arg in profile if arg.startswith("--ipset-ip=")]
        if ranges:
            return any(
                all(rng in section for rng in ranges) for section in sections
            )
        if "--filter-l7=quic" in profile:
            hosts = {arg for arg in profile if arg.startswith("--hostlist=")}
            return any(
                "--filter-l7=quic" in section
                and {arg for arg in section if arg.startswith("--hostlist=")} == hosts
                for section in sections
            )
        ipsets = [arg for arg in profile if arg.startswith("--ipset=")]
        return any(all(ipset in section for ipset in ipsets) for section in sections)

    # 5. New profiles, inserted right after the section they extend.
    def add_after(anchor: str, new_sections: list[tuple[str, list[str]]]) -> None:
        nonlocal sections
        anchor_index = next(
            (i for i, section in enumerate(sections) if _section_name(section) == anchor),
            None,
        )
        if anchor_index is None:
            return
        pending = [
            (name, profile)
            for name, profile in new_sections
            if name not in existing and not already_present(profile)
        ]
        for offset, (name, profile) in enumerate(pending):
            sections.insert(anchor_index + 1 + offset, profile)
            existing.add(name)

    add_after(
        YT_QUIC,
        [
            (
                YT_QUIC_NAME,
                [
                    f'--name="{YT_QUIC_NAME}"',
                    "--filter-udp=443",
                    "--filter-l7=quic",
                    '--hostlist="%LISTS%googlevideo.txt"',
                    '--hostlist="%LISTS%youtube.txt"',
                    "--out-range=-n8",
                    "--payload=all",
                    NEW_QUIC_FAKE,
                    QUIC_UPGRADE,
                ],
            ),
            (
                "Узлы видео Google: малое окно по надобности",
                [
                    '--name="Узлы видео Google: малое окно по надобности"',
                    "--filter-tcp=443",
                    "--ipset-ip=74.125.0.0/16,173.194.0.0/16",
                    "--out-range=a",
                    "--payload=all",
                    "--lua-desync=nz_first2:syn:far=35:scale=1",
                ],
            ),
            (
                "Узлы видео Google: малое окно, запасные сети",
                [
                    '--name="Узлы видео Google: малое окно, запасные сети"',
                    "--filter-tcp=443",
                    "--ipset-ip=209.85.128.0/17,172.217.0.0/16",
                    "--out-range=a",
                    "--payload=all",
                    "--lua-desync=nz_first2:syn:far=35",
                ],
            ),
        ],
    )

    # Discord QUIC and the voice address fallback must sit above the wide
    # "Discord UDP" catch-all, otherwise UDP 443 is swallowed by it.
    anchor = DISCORD_VOICE
    if anchor not in existing:
        anchor = "discord.media (voice RTC)"
    add_after(
        anchor,
        [
            (
                DISCORD_QUIC_NAME,
                [
                    f'--name="{DISCORD_QUIC_NAME}"',
                    "--filter-udp=443",
                    "--filter-l7=quic",
                    '--hostlist="%LISTS%discord.txt"',
                    "--out-range=-n8",
                    "--payload=all",
                    NEW_QUIC_FAKE,
                ],
            ),
            (
                DISCORD_VOICE_IPS,
                [
                    f'--name="{DISCORD_VOICE_IPS}"',
                    "--filter-udp=19294-19344,50000-51000",
                    '--ipset="%LISTS%nz-discord-voice-net.txt"',
                    "--out-range=-n12",
                    "--payload=stun,discord_ip_discovery",
                    "--lua-desync=fake:blob=stun_pat:"
                    "ip_autottl=-2,3-20:ip6_autottl=-2,3-20:repeats=6:payload=all",
                ],
            ),
        ],
    )

    _harden_sections(sections)
    sections = _apply_exclusions(sections)
    return _join_sections(sections)


def _harden_sections(sections: list[list[str]]) -> None:
    """Keep broad UDP fallbacks away from media streams and unrelated QUIC."""
    for section in sections:
        name = _section_name(section)
        if name == DISCORD_VOICE_IPS:
            for index, arg in enumerate(section):
                if arg == "--payload=all":
                    section[index] = "--payload=stun,discord_ip_discovery"
                    break
        if name in WIDE_UDP_PROFILES:
            for index, arg in enumerate(section):
                if arg == "--filter-udp=443-65535":
                    section[index] = "--filter-udp=443"
                    break


def _apply_exclusions(sections: list[list[str]]) -> list[list[str]]:
    """Apply negative exclusion filters to every profile.

    The bundled Roblox list and the user's exclude lists are attached with
    ``--hostlist-exclude`` / ``--ipset-exclude``. A list-filter that is empty
    must not become a positive match-all profile: the previous ``pass``
    profiles with ``--hostlist="%LISTS%list-exclude-user.txt"`` swallowed all
    TCP/UDP traffic for users with no personal exceptions.
    """
    cleaned: list[list[str]] = []
    for section in sections:
        name_index = next(
            (index for index, arg in enumerate(section) if arg.startswith("--name=")),
            None,
        )
        if name_index is not None and _section_name(section).startswith(
            LEGACY_PROTECTION_PREFIX
        ):
            # The first section carries the global options; keep them, drop
            # only the removed protection profile itself.
            head = section[:name_index]
            if head:
                cleaned.append(head)
            continue
        cleaned.append(section)

    # Dropping the first protection profile must not leave the global options
    # as their own `--new`-separated section: nfqws2 treats an unnamed profile
    # with no filter as matching everything and ignores every profile after it.
    # Keep the globals attached to the next real profile, as in upstream files.
    if len(cleaned) > 1 and not any(
        arg.startswith("--name=") for arg in cleaned[0]
    ):
        cleaned = [cleaned[0] + cleaned[1]] + cleaned[2:]

    for section in cleaned:
        name_index = next(
            (index for index, arg in enumerate(section) if arg.startswith("--name=")),
            None,
        )
        if name_index is None:
            continue
        existing = set(section)
        missing = [option for option in EXCLUDE_OPTIONS if option not in existing]
        for offset, option in enumerate(missing):
            section.insert(name_index + 1 + offset, option)
    return cleaned


def _parse_bat(text: str) -> tuple[str, str, list[str]] | None:
    """Return (preamble, start_prefix, argv) for a generated strategy."""
    lines = text.replace("\r\n", "\n").split("\n")
    start_index = next(
        (i for i, line in enumerate(lines) if line.lstrip().lower().startswith('start "')),
        None,
    )
    if start_index is None:
        return None
    header = lines[start_index]
    marker = 'winws2.exe" '
    if marker not in header:
        marker = 'nfqws2" '
    if marker not in header:
        return None
    prefix, first = header.split(marker, 1)
    prefix += marker
    first = first.rstrip()
    if first.endswith(" ^"):
        first = first[:-2].rstrip()

    argv = [first]
    seen_last = False
    for line in lines[start_index + 1 :]:
        stripped = line.rstrip()
        if not stripped:
            continue
        if stripped.endswith(" ^"):
            argv.append(stripped[:-2].rstrip())
        else:
            argv.append(stripped)
            seen_last = True
            break
    if not seen_last:
        return None
    preamble = "\n".join(lines[:start_index]) + "\n"
    return preamble, prefix, argv


def _render_bat(preamble: str, prefix: str, argv: list[str]) -> str:
    if not argv:
        return preamble
    body = " ^\n".join(argv[1:])
    text = f"{preamble}{prefix}{argv[0]} ^\n{body}\n"
    return text.replace("\n", "\r\n")


def _write_voice_list(target: Path) -> None:
    lists = target / "lists"
    if not lists.is_dir():
        return
    path = lists / "nz-discord-voice-net.txt"
    if not path.exists():
        path.write_text(DISCORD_VOICE_NET, encoding="utf-8")
    safe = lists / SAFE_EXCLUDE_FILE
    if not safe.exists():
        safe.write_text(SAFE_EXCLUDE_NET, encoding="utf-8")


def patch_file(path: Path) -> bool:
    text = path.read_text(encoding="utf-8-sig")
    parsed = _parse_bat(text)
    if parsed is None:
        print(f"skip (not a generated strategy): {path}", file=sys.stderr)
        return False
    preamble, prefix, argv = parsed
    new_argv = transform_argv(argv)
    needs_newline = not text.endswith(("\n", "\r\n"))
    if new_argv == argv and not needs_newline:
        return False
    path.write_bytes(_render_bat(preamble, prefix, new_argv).encode("utf-8"))
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target",
        action="append",
        default=None,
        help="strategy folder (default: strategies/netzapret and strategies/netzapret-linux)",
    )
    parser.add_argument(
        "--pattern",
        default="*.bat",
        help=(
            "glob of the files to patch inside each target (default: *.bat); only "
            "stems passing should_apply() are touched. The specialised "
            "'Default + YouTube no QUIC + wssize' preset uses its own section names "
            "and recipe and is deliberately left alone."
        ),
    )
    args = parser.parse_args()

    targets = [Path(item) for item in args.target] if args.target else [
        ROOT / "strategies" / "netzapret",
        ROOT / "strategies" / "netzapret-linux",
    ]
    changed = 0
    for target in targets:
        if not target.is_dir():
            continue
        _write_voice_list(target)
        for path in sorted(target.glob(args.pattern)):
            if not should_apply(path.stem):
                continue
            if patch_file(path):
                print(f"patched {path}")
                changed += 1
    print(f"strategies patched: {changed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
