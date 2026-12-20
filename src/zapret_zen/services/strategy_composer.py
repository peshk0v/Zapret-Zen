"""Compose routing profiles into one engine command line.

The zapret2 engine is single-process: additional strategies are just profiles
separated by ``--new``. Profiles are matched strictly in order and the first
match wins, so a narrow route must come *before* the broad ``list-general``
profile of the base strategy.

This module works on the argv of a parsed strategy (``StrategyCommand.argv``,
the executable itself is not included) and is deliberately free of I/O and of
platform imports:

    compose(base_argv, rules, strategies) -> argv

``strategies`` maps ``strategy_id`` (``<bundle>|<script>``) to that strategy's
argv. With no applicable rules the base argv is returned unchanged, token for
token, which keeps every existing launch path identical.

Layout produced for rules ``r1, r2``:

    <globals> <r1 profiles> --new <r2 profiles> --new <base profiles>

Templates (``--template=NAME``) are expanded into the route profiles, so a route
never depends on a template defined later in the base strategy. Global
arguments of the route strategy are not spliced blindly: capture ports are
unioned, ``--qnum`` stays unique, ``--lua-init``/``--blob`` are merged by
identity, and anything else is dropped with a warning.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from zapret_zen.domain.routing import (
    RoutingRule,
    normalize_hosts,
    normalize_rules,
)
from zapret_zen.services import core_bridge

CAPTURE_PREFIXES: tuple[str, ...] = (
    "--wf-tcp-out=",
    "--wf-udp-out=",
    "--wf-tcp-in=",
    "--wf-udp-in=",
)
CAPTURE_PREFIXES_LOWER: tuple[str, ...] = tuple(prefix.lower() for prefix in CAPTURE_PREFIXES)
MERGEABLE_GLOBAL_PREFIXES: tuple[str, ...] = ("--lua-init=", "--blob=")

# An argument that can only belong to a profile. Everything before the first one
# is treated as global engine setup, matching the layout of every shipped .bat.
PROFILE_ARG_PREFIXES: tuple[str, ...] = (
    "--filter-",
    "--hostlist",
    "--ipset",
    "--name=",
    "--payload=",
    "--lua-desync",
    "--in-range=",
    "--out-range=",
    "--template=",
    "--import=",
)

# Selectors that make a profile match a wider set of traffic. A route replaces
# them with its own domain list, otherwise ``list-general`` would leak in.
INCLUDE_FILTER_PREFIXES: tuple[str, ...] = (
    "--hostlist=",
    "--hostlist-domains=",
    "--hostlist-auto=",
    "--ipset=",
    "--ipset-ip=",
)

FILTER_PREFIX_KINDS: tuple[tuple[str, str], ...] = (
    ("--filter-tcp=", "tcp"),
    ("--filter-udp=", "udp"),
    ("--filter-l7=", "l7"),
    ("--filter-ipp=", "ipp"),
    ("--filter-icmp=", "icmp"),
)

_HOST_RE = re.compile(r"^[a-z0-9*]([a-z0-9._*-]*[a-z0-9*])?$")


@dataclass(frozen=True, slots=True)
class RoutingIssue:
    """One problem found in the routing rules.

    ``level`` is ``error`` (the rule is skipped) or ``warning`` (the rule is
    applied, but the user should know).
    """

    rule_id: str
    code: str
    message: str
    level: str = "error"
    index: int = -1


@dataclass(slots=True)
class ComposeResult:
    argv: list[str]
    applied: list[str] = field(default_factory=list)
    skipped: list[RoutingIssue] = field(default_factory=list)
    warnings: list[RoutingIssue] = field(default_factory=list)


def _is_profile_arg(arg: str) -> bool:
    lowered = arg.lower()
    return any(lowered.startswith(prefix) for prefix in PROFILE_ARG_PREFIXES)


def _is_capture_arg(arg: str) -> bool:
    lowered = arg.lower()
    return any(lowered.startswith(prefix) for prefix in CAPTURE_PREFIXES_LOWER)


def _split_chunks(argv: Sequence[str]) -> list[list[str]]:
    """argv split at ``--new``; empty chunks are dropped."""
    chunks: list[list[str]] = []
    current: list[str] = []
    for arg in argv:
        if arg == "--new":
            if current:
                chunks.append(current)
            current = []
            continue
        current.append(arg)
    if current:
        chunks.append(current)
    return chunks


def _split_layout(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    """Split argv into (globals head, profile tail).

    Global-only chunks terminated by ``--new`` stay in the head together with
    the separator, but the last separator before the first profile is dropped:
    the route profiles take its place and inherit the globals.
    """
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--new":
            index += 1
            continue
        if _is_profile_arg(arg):
            break
        index += 1
    else:
        return list(argv), []
    head = list(argv[:index])
    while head and head[-1] == "--new":
        head.pop()
        break
    return head, list(argv[index:])


def _is_template_chunk(chunk: Sequence[str]) -> bool:
    return any(arg.lower().startswith("--template=") for arg in chunk)


def _profiles(tail: Sequence[str]) -> list[list[str]]:
    """Active (non-template) profiles of a strategy."""
    return [chunk for chunk in _split_chunks(tail) if not _is_template_chunk(chunk)]


def _template_table(argv: Sequence[str]) -> dict[str, list[str]]:
    """Templates declared by a strategy; globals are never part of one."""
    table: dict[str, list[str]] = {}
    _head, tail = _split_layout(argv)
    for chunk in _split_chunks(tail):
        name = ""
        body: list[str] = []
        for arg in chunk:
            if arg.lower().startswith("--template="):
                name = arg.split("=", 1)[1].strip().lower()
                continue
            body.append(arg)
        if name and name not in table:
            table[name] = body
    return table


def _expand_imports(
    args: Iterable[str],
    tables: Mapping[str, Sequence[str]],
    *,
    seen: frozenset[str] = frozenset(),
) -> tuple[list[str], list[str]]:
    """Replace ``--import=NAME`` tokens with the template body.

    Returns the expanded args and the names that could not be resolved. A cycle
    is reported like a missing template and left out.
    """
    result: list[str] = []
    unresolved: list[str] = []
    for arg in args:
        if arg.lower().startswith("--import="):
            name = arg.split("=", 1)[1].strip().lower()
            body = tables.get(name)
            if not name or body is None or name in seen:
                unresolved.append(name)
                continue
            expanded, missing = _expand_imports(
                body, tables, seen=seen | {name}
            )
            result.extend(expanded)
            unresolved.extend(missing)
            continue
        result.append(arg)
    return result, unresolved


def _profile_filter_ids(profile: Sequence[str]) -> set[str]:
    """Section ids of a profile: ``tcp:443``, ``udp:443``, ``l7:stun``, ``443``."""
    ids: set[str] = set()
    for arg in profile:
        lowered = arg.lower()
        for prefix, kind in FILTER_PREFIX_KINDS:
            if not lowered.startswith(prefix):
                continue
            value = lowered.split("=", 1)[1].strip()
            ids.add(f"{kind}:{value}")
            if kind not in {"l7", "ipp", "icmp"}:
                for token in value.split(","):
                    token = token.strip()
                    if token:
                        ids.add(token)
    return ids


def _profile_has_filter(profile: Sequence[str]) -> bool:
    lowered = [arg.lower() for arg in profile]
    return any(
        item.startswith(prefix) for item in lowered for prefix, _kind in FILTER_PREFIX_KINDS
    )


def _profile_matches_sections(profile: Sequence[str], sections: Sequence[str]) -> bool:
    if not sections:
        return True
    if not _profile_has_filter(profile):
        # A profile without filters applies to every captured port.
        return True
    wanted = {str(section).strip().lower() for section in sections if str(section).strip()}
    return bool(_profile_filter_ids(profile) & wanted)


def _valid_hosts(rule: RoutingRule) -> tuple[list[str], list[str]]:
    valid: list[str] = []
    invalid: list[str] = []
    for host in rule.hostlist:
        if _HOST_RE.match(host):
            valid.append(host)
        else:
            invalid.append(host)
    return valid, invalid


def _strategy_profiles(argv: Sequence[str]) -> list[list[str]]:
    _head, tail = _split_layout(argv)
    return _profiles(tail)


def strategy_sections(argv: Sequence[str]) -> list[str]:
    """Every section id a strategy exposes, in profile order (for the UI)."""
    sections: list[str] = []
    for profile in _strategy_profiles(argv):
        for section in sorted(_profile_filter_ids(profile)):
            if section not in sections:
                sections.append(section)
    return sections


def validate_rules(
    rules: Iterable[RoutingRule],
    strategies: Mapping[str, Sequence[str]],
) -> list[RoutingIssue]:
    """Errors and warnings for the current rule set.

    Disabled rules are not validated: they are not applied and the user may be
    editing them.
    """
    issues: list[RoutingIssue] = []
    seen_ids: set[str] = set()
    seen_hosts: dict[str, str] = {}
    for index, rule in enumerate(rules):
        if not rule.enabled:
            continue
        if not rule.id:
            issues.append(
                RoutingIssue("", "empty-id", "rule id is empty", index=index)
            )
            continue
        if rule.id in seen_ids:
            issues.append(
                RoutingIssue(
                    rule.id,
                    "duplicate-id",
                    f"rule id {rule.id!r} is repeated",
                    index=index,
                )
            )
            continue
        seen_ids.add(rule.id)
        valid, invalid = _valid_hosts(rule)
        if invalid:
            issues.append(
                RoutingIssue(
                    rule.id,
                    "invalid-domain",
                    "ignored invalid domains: " + ", ".join(invalid),
                    level="warning",
                    index=index,
                )
            )
        if not valid:
            issues.append(
                RoutingIssue(
                    rule.id, "empty-hostlist", "rule has no usable domains", index=index
                )
            )
            continue
        if not rule.strategy_id:
            issues.append(
                RoutingIssue(
                    rule.id, "empty-strategy", "rule has no strategy", index=index
                )
            )
            continue
        strategy_argv = strategies.get(rule.strategy_id)
        if strategy_argv is None:
            issues.append(
                RoutingIssue(
                    rule.id,
                    "unknown-strategy",
                    f"strategy {rule.strategy_id!r} is not available",
                    index=index,
                )
            )
            continue
        profiles = _strategy_profiles(strategy_argv)
        if not profiles:
            issues.append(
                RoutingIssue(
                    rule.id,
                    "strategy-has-no-profile",
                    f"strategy {rule.strategy_id!r} has no parsable profile",
                    index=index,
                )
            )
            continue
        if rule.sections and not any(
            _profile_matches_sections(profile, rule.sections) for profile in profiles
        ):
            issues.append(
                RoutingIssue(
                    rule.id,
                    "unknown-section",
                    "sections do not match any profile of "
                    f"{rule.strategy_id!r}: " + ", ".join(rule.sections),
                    index=index,
                )
            )
            continue
        for host in valid:
            owner = seen_hosts.get(host)
            if owner is not None:
                issues.append(
                    RoutingIssue(
                        rule.id,
                        "duplicate-domain",
                        f"{host} is already routed by {owner!r} and is ignored here",
                        level="warning",
                        index=index,
                    )
                )
            else:
                seen_hosts[host] = rule.id
    return issues


def _port_tokens(value: str) -> list[str]:
    return [token.strip() for token in value.split(",") if token.strip()]


def _capture_values(argv: Sequence[str]) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for arg in argv:
        lowered = arg.lower()
        for prefix in CAPTURE_PREFIXES:
            if lowered.startswith(prefix.lower()):
                values.setdefault(prefix, []).extend(
                    _port_tokens(arg.split("=", 1)[1])
                )
                break
    return values


def _dedupe(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _merge_capture(base_head: list[str], route_heads: Iterable[Sequence[str]]) -> list[str]:
    merged = _capture_values(base_head)
    for head in route_heads:
        for prefix, values in _capture_values(head).items():
            merged.setdefault(prefix, []).extend(values)
    if not merged:
        return base_head
    tokens = [
        f"{prefix}{','.join(_dedupe(values))}" for prefix, values in merged.items() if values
    ]
    first = next(
        (index for index, arg in enumerate(base_head) if _is_capture_arg(arg)),
        len(base_head),
    )
    head = [arg for arg in base_head if not _is_capture_arg(arg)]
    head[first:first] = tokens
    return head


def _global_identity(arg: str) -> str:
    if arg.lower().startswith("--blob="):
        return "--blob:" + arg.split("=", 1)[1].split(":", 1)[0].lower()
    return arg.lower()


def _merge_globals(
    base_head: list[str],
    route_heads: Iterable[Sequence[str]],
    warnings: list[RoutingIssue],
    *,
    rule_id: str,
) -> list[str]:
    head = _merge_capture(base_head, route_heads)

    qnum = next((arg for arg in head if arg.lower().startswith("--qnum=")), "")
    if not qnum:
        for route_head in route_heads:
            qnum = next(
                (arg for arg in route_head if arg.lower().startswith("--qnum=")), ""
            )
            if qnum:
                break
    head = [arg for arg in head if not arg.lower().startswith("--qnum=")]
    if qnum:
        head.append(qnum)

    known = {_global_identity(arg) for arg in head}
    seen_dropped: set[str] = set()
    for route_head in route_heads:
        for arg in route_head:
            lowered = arg.lower()
            if arg == "--new" or lowered.startswith("--qnum=") or _is_capture_arg(arg):
                continue
            if any(lowered.startswith(prefix) for prefix in MERGEABLE_GLOBAL_PREFIXES):
                identity = _global_identity(arg)
                if identity not in known:
                    known.add(identity)
                    head.append(arg)
                continue
            if arg in head or arg in seen_dropped:
                continue
            seen_dropped.add(arg)
            warnings.append(
                RoutingIssue(
                    rule_id,
                    "dropped-global",
                    f"global argument {arg!r} of the route strategy is not merged",
                    level="warning",
                )
            )
    return head


def _route_profiles(
    rule: RoutingRule,
    strategy_argv: Sequence[str],
    base_templates: Mapping[str, Sequence[str]],
    domains: Sequence[str],
    warnings: list[RoutingIssue],
) -> list[list[str]]:
    _head, tail = _split_layout(strategy_argv)
    profiles = _profiles(tail)
    tables = dict(base_templates)
    tables.update(_template_table(strategy_argv))
    hostlist_arg = "--hostlist-domains=" + ",".join(domains)
    result: list[list[str]] = []
    for profile in profiles:
        expanded, unresolved = _expand_imports(profile, tables)
        for name in _dedupe(unresolved):
            warnings.append(
                RoutingIssue(
                    rule.id,
                    "unresolved-import",
                    f"template {name!r} is not defined in either strategy",
                    level="warning",
                )
            )
        expanded = [arg for arg in expanded if arg != "--new"]
        if not expanded:
            continue
        if not _profile_matches_sections(expanded, rule.sections):
            continue
        body = [
            arg
            for arg in expanded
            if not arg.lower().startswith("--name=")
            and not any(arg.lower().startswith(prefix) for prefix in INCLUDE_FILTER_PREFIXES)
        ]
        if not body:
            continue
        suffix = "" if not result else f":{len(result) + 1}"
        result.append([f"--name=routing:{rule.id}{suffix}", hostlist_arg, *body])
    return result


def _rust_rules_payload(rules: Any) -> Any:
    """Serializable rule list for the Rust composer."""
    normalized = normalize_rules(rules)
    if not normalized:
        return []
    return [rule.to_mapping() for rule in normalized]


def _compose_via_rust(
    base: Sequence[str], rules: Any, strategies: Mapping[str, Sequence[str]]
) -> ComposeResult | None:
    if not core_bridge.enabled():
        return None
    payload = core_bridge.compose_routing(
        list(base), _rust_rules_payload(rules), dict(strategies)
    )
    if not isinstance(payload, str):
        return None
    try:
        data = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("argv"), list):
        return None

    def _issues(key: str) -> list[RoutingIssue]:
        result: list[RoutingIssue] = []
        for item in data.get(key) or []:
            if not isinstance(item, dict):
                continue
            try:
                index = int(item.get("index", -1))
            except (TypeError, ValueError):
                index = -1
            result.append(
                RoutingIssue(
                    rule_id=str(item.get("rule_id", "")),
                    code=str(item.get("code", "")),
                    message=str(item.get("message", "")),
                    level=str(item.get("level", "error")),
                    index=index,
                )
            )
        return result

    return ComposeResult(
        argv=[str(item) for item in data["argv"]],
        applied=[str(item) for item in (data.get("applied") or [])],
        skipped=_issues("skipped"),
        warnings=_issues("warnings"),
    )


def compose_with_report(
    base_argv: Sequence[str],
    rules: Any,
    strategies: Mapping[str, Sequence[str]] | None = None,
) -> ComposeResult:
    """Compose base argv and routing rules, explaining every skipped rule."""
    base = [str(arg) for arg in base_argv]
    available: Mapping[str, Sequence[str]] = strategies or {}
    native = _compose_via_rust(base, rules, available)
    if native is not None:
        return native
    normalized = normalize_rules(rules)
    issues = validate_rules(normalized, available)
    errors = {issue.index for issue in issues if issue.level == "error"}
    warnings = [issue for issue in issues if issue.level != "error"]

    skipped = [issue for issue in issues if issue.level == "error"]
    enabled = [
        rule
        for index, rule in enumerate(normalized)
        if rule.enabled and index not in errors
    ]
    if not enabled:
        return ComposeResult(argv=base, skipped=skipped, warnings=warnings)

    head, tail = _split_layout(base)
    if not tail:
        warnings.append(
            RoutingIssue(
                "",
                "base-has-no-profile",
                "base strategy has no parsable profile; routing rules are not applied",
                level="warning",
            )
        )
        return ComposeResult(argv=base, skipped=skipped, warnings=warnings)

    base_templates = _template_table(base)
    route_heads: list[list[str]] = []
    route_profiles: list[list[str]] = []
    applied: list[str] = []
    used_domains: set[str] = set()
    for rule in enabled:
        hosts, _invalid = _valid_hosts(rule)
        hosts = [host for host in hosts if host not in used_domains]
        if not hosts:
            warnings.append(
                RoutingIssue(
                    rule.id,
                    "no-domains-left",
                    "all domains of this rule are already routed earlier",
                    level="warning",
                )
            )
            continue
        strategy_argv = available.get(rule.strategy_id) or []
        profiles = _route_profiles(
            rule, strategy_argv, base_templates, hosts, warnings
        )
        if not profiles:
            warnings.append(
                RoutingIssue(
                    rule.id,
                    "no-profiles",
                    "strategy produced no profile for this rule; it is skipped",
                    level="warning",
                )
            )
            continue
        used_domains.update(hosts)
        route_heads.append(_split_layout(strategy_argv)[0])
        route_profiles.extend(profiles)
        applied.append(rule.id)

    if not route_profiles:
        return ComposeResult(argv=base, skipped=skipped, warnings=warnings)

    merged_head = _merge_globals(
        head, route_heads, warnings, rule_id=applied[0] if applied else ""
    )
    route_tokens: list[str] = []
    for index, profile in enumerate(route_profiles):
        if index:
            route_tokens.append("--new")
        route_tokens.extend(profile)
    argv = [*merged_head, *route_tokens, "--new", *tail]
    return ComposeResult(argv=argv, applied=applied, skipped=skipped, warnings=warnings)


def compose(
    base_argv: Sequence[str],
    rules: Any,
    strategies: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    """``compose_with_report(...).argv`` — the argv to launch."""
    return compose_with_report(base_argv, rules, strategies).argv
