"""Smart auto-select: one base strategy plus greedy routing rules.

Pure module. It takes the per-strategy scan matrix (strategy × domain) and
decides which strategy should carry traffic by default and which domains need
their own route, so that every routable domain is covered by the smallest
number of strategies. No I/O, no subprocesses, no Qt: the UI feeds scan results
in and writes the returned rules through
:mod:`zapret_zen.domain.routing`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Iterable, Mapping
from urllib.parse import urlsplit

__all__ = [
    "SmartRoute",
    "SmartSelection",
    "StrategyScan",
    "is_routable_domain",
    "normalize_domain",
    "select_smart",
]

_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_IPV4_LIKE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
_MAX_DOMAIN_LENGTH = 253


def _split_host(value: str) -> str:
    """Strip scheme, path, query, userinfo, port and trailing dot."""
    host = value.strip().lower()
    if not host:
        return ""
    if "://" in host or host.startswith("//"):
        try:
            parsed = urlsplit(host if "://" in host else f"//{host}")
        except ValueError:
            return ""
        host = parsed.hostname or ""
    else:
        # "example.com:443/path", "user@example.com:443", bare "/" path.
        for separator in ("/", "?", "#"):
            head, _, _tail = host.partition(separator)
            if _tail:
                host = head
        if "@" in host:
            host = host.rsplit("@", 1)[1]
        if host.startswith("["):
            end = host.find("]")
            return host[: end + 1] if end >= 0 else host
        if host.count(":") == 1:
            name, _, port = host.partition(":")
            if port.isdigit() or not port:
                host = name
        host = host.strip()
    return host.rstrip(".")


def normalize_domain(value: str) -> str:
    """Lowercase registrable-looking host name, or "" when not routable.

    Accepts URLs, ``host:port``, trailing dots, uppercase and punycode
    (``xn--``) labels. Returns "" for empty input, IP literals (v4/v6),
    underscore labels and anything that is not a syntactically valid DNS name.
    """
    if not isinstance(value, str):
        return ""
    host = _split_host(value)
    if not host:
        return ""
    if host.startswith("[") and host.endswith("]"):
        return ""
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            return ""
    if _IPV4_LIKE.match(host):
        return ""
    if len(host) > _MAX_DOMAIN_LENGTH or "." not in host:
        return ""
    labels = host.split(".")
    if any(not _LABEL.match(label) for label in labels):
        return ""
    if labels[-1].isdigit():
        return ""
    return host


def is_routable_domain(value: str) -> bool:
    return bool(normalize_domain(value))


@dataclass(frozen=True, slots=True)
class StrategyScan:
    strategy_id: str
    order: int
    covered: frozenset[str]
    latencies: Mapping[str, float] = field(default_factory=dict)
    status: str = "ok"
    error: str = ""


@dataclass(frozen=True, slots=True)
class SmartRoute:
    strategy_id: str
    domains: tuple[str, ...]
    average_latency: float | None = None


@dataclass(frozen=True, slots=True)
class SmartSelection:
    status: str
    cancelled: bool
    base_strategy_id: str | None
    base_covered: tuple[str, ...]
    rules: tuple[SmartRoute, ...]
    uncovered: tuple[str, ...]
    scanned: tuple[str, ...]
    average_latency: float | None

    @property
    def covered_count(self) -> int:
        return len(self.base_covered) + sum(len(rule.domains) for rule in self.rules)

    @property
    def all_domains_count(self) -> int:
        return self.covered_count + len(self.uncovered)

    def to_routing_rules(self) -> list[dict]:
        return [
            {
                "id": f"smart-{index}",
                "enabled": True,
                "hostlist": list(rule.domains),
                "strategy_id": rule.strategy_id,
                "sections": [],
            }
            for index, rule in enumerate(self.rules, start=1)
        ]


def _valid_latency(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if math.isnan(number) or math.isinf(number) or number < 0:
        return None
    return number


def _average(
    domains: Iterable[str], latencies: Mapping[str, float]
) -> float | None:
    """Mean latency over domains that have a usable entry; None if none do."""
    values: list[float] = []
    for domain in domains:
        latency = _valid_latency(latencies.get(domain))
        if latency is not None:
            values.append(latency)
    if not values:
        return None
    return sum(values) / len(values)


def _latency_key(value: float | None) -> tuple[int, float]:
    if value is None:
        return (1, 0.0)
    return (0, value)


def _dedupe_domains(values: Iterable[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in values:
        domain = normalize_domain(raw)
        if not domain or domain in seen:
            continue
        seen.add(domain)
        ordered.append(domain)
    return ordered


def _normalize_scans(scans: Iterable[StrategyScan]) -> list[StrategyScan]:
    """First scan per strategy id wins; covered sets get normalized."""
    result: list[StrategyScan] = []
    seen: set[str] = set()
    for index, scan in enumerate(scans):
        strategy_id = str(scan.strategy_id)
        if strategy_id in seen:
            continue
        seen.add(strategy_id)
        try:
            order = int(scan.order)
        except (TypeError, ValueError):
            order = index
        covered = frozenset(
            domain
            for domain in (normalize_domain(item) for item in scan.covered)
            if domain
        )
        result.append(
            StrategyScan(
                strategy_id=strategy_id,
                order=order,
                covered=covered,
                latencies=dict(scan.latencies or {}),
                status=str(scan.status),
                error=str(scan.error or ""),
            )
        )
    return result


def select_smart(
    scans: Iterable[StrategyScan],
    *,
    all_domains: Iterable[str],
    cancelled: bool = False,
) -> SmartSelection:
    """Pick the base strategy and cover the rest with greedy routing rules."""
    domains = _dedupe_domains(all_domains)
    domain_set = set(domains)
    normalized = _normalize_scans(scans)
    scanned = tuple(scan.strategy_id for scan in normalized)

    working: list[tuple[StrategyScan, frozenset[str]]] = []
    for scan in normalized:
        if scan.status != "ok":
            continue
        hit = scan.covered.intersection(domain_set)
        if hit:
            working.append((scan, hit))

    # Coverage desc, then (latency, order, id). ``min`` keeps the first on ties.
    def base_key(entry: tuple[StrategyScan, frozenset[str]]) -> tuple:
        scan, hit = entry
        return (-len(hit), _latency_key(_average(hit, scan.latencies)), scan.order, scan.strategy_id)

    base_scan: StrategyScan | None = None
    base_hit: frozenset[str] = frozenset()
    if working:
        base_scan, base_hit = min(working, key=base_key)

    base_covered = tuple(domain for domain in domains if domain in base_hit)
    base_average = (
        _average(base_covered, base_scan.latencies) if base_scan is not None else None
    )

    remaining = set(domains) - base_hit
    pool = [entry for entry in working if base_scan is None or entry[0].strategy_id != base_scan.strategy_id]

    rules: list[SmartRoute] = []
    while remaining:
        candidates: list[tuple[tuple, StrategyScan, frozenset[str]]] = []
        for scan, hit in pool:
            contributed = hit & remaining
            if not contributed:
                continue
            key = (
                -len(contributed),
                _latency_key(_average(contributed, scan.latencies)),
                scan.order,
                scan.strategy_id,
            )
            candidates.append((key, scan, contributed))
        if not candidates:
            break
        _, scan, contributed = min(candidates, key=lambda item: item[0])
        assigned = tuple(domain for domain in domains if domain in contributed)
        rules.append(
            SmartRoute(
                strategy_id=scan.strategy_id,
                domains=assigned,
                average_latency=_average(assigned, scan.latencies),
            )
        )
        remaining -= contributed
        pool = [entry for entry in pool if entry[0].strategy_id != scan.strategy_id]

    uncovered = tuple(domain for domain in domains if domain in remaining)

    if cancelled:
        status = "cancelled"
    elif base_scan is None:
        status = "no_working_strategy"
    else:
        status = "ok"

    return SmartSelection(
        status=status,
        cancelled=bool(cancelled),
        base_strategy_id=base_scan.strategy_id if base_scan is not None else None,
        base_covered=base_covered,
        rules=tuple(rules),
        uncovered=uncovered,
        scanned=scanned,
        average_latency=base_average,
    )
