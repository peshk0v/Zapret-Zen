"""Routing rules: a domain list that gets its own strategy profile.

A rule is stored in ``settings.json`` as a plain mapping so the Rust settings
loader and the Python dataclass keep writing the same file:

    {"id": "youtube", "enabled": true, "hostlist": ["googlevideo.com"],
     "strategy_id": "base|general.bat", "sections": []}

``strategy_id`` uses the same ``<bundle>|<script>`` shape as
``list_zapret_generals()``. ``sections`` optionally limits the rule to some
profiles of the chosen strategy (``tcp:443``, ``udp:443``, ``l7:stun``); an
empty list means every profile.

The settings key itself defaults to an empty list, so an old ``settings.json``
without ``routing_rules`` simply means "no routes" and needs no file rewrite.
Normalisation happens on read in :func:`normalize_rules`: malformed entries are
dropped instead of failing the whole settings file.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence, TypeVar

DEFAULT_RULE_PREFIX = "route"


def normalize_hosts(values: Any) -> tuple[str, ...]:
    """Domain list as lowercase, de-duplicated host names.

    Accepts a list, a comma-separated string or a multi-line string, because the
    UI edits the list in a text area and older hand-edited settings files use a
    single line.
    """
    if values is None:
        return ()
    if isinstance(values, str):
        chunks: Iterable[str] = values.replace(",", "\n").splitlines()
    elif isinstance(values, (list, tuple, set)):
        chunks = []
        for item in values:
            if isinstance(item, str):
                chunks.extend(item.replace(",", "\n").splitlines())
            elif item is not None:
                chunks.append(str(item))
    else:
        return ()
    hosts: list[str] = []
    seen: set[str] = set()
    for raw in chunks:
        host = str(raw).strip().lower()
        if not host or host.startswith("#"):
            continue
        if host.startswith("."):
            host = host[1:]
        if host in seen:
            continue
        seen.add(host)
        hosts.append(host)
    return tuple(hosts)


def _as_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in {"0", "false", "no", "off", ""}
    if value is None:
        return default
    return bool(value)


@dataclass(frozen=True, slots=True)
class RoutingRule:
    """One "these domains go through that strategy" entry."""

    id: str
    hostlist: tuple[str, ...] = ()
    strategy_id: str = ""
    sections: tuple[str, ...] = ()
    enabled: bool = True

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any], *, index: int = 0) -> "RoutingRule":
        rule_id = str(raw.get("id") or "").strip() or f"{DEFAULT_RULE_PREFIX}-{index + 1}"
        sections: list[str] = []
        for item in raw.get("sections") or []:
            token = str(item or "").strip().lower()
            if token and token not in sections:
                sections.append(token)
        return cls(
            id=rule_id,
            hostlist=normalize_hosts(raw.get("hostlist")),
            strategy_id=str(raw.get("strategy_id") or "").strip(),
            sections=tuple(sections),
            enabled=_as_bool(raw.get("enabled", True)),
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "enabled": self.enabled,
            "hostlist": list(self.hostlist),
            "strategy_id": self.strategy_id,
            "sections": list(self.sections),
        }


def normalize_rules(raw: Any) -> list[RoutingRule]:
    """Any stored value as a list of rules with unique ids.

    Unknown entry types are skipped, missing ids are generated from the index
    and a repeated id gets a numeric suffix so the UI can always address a row.
    """
    if isinstance(raw, Mapping):
        raw = raw.get("rules")
    if not isinstance(raw, (list, tuple)):
        return []
    rules: list[RoutingRule] = []
    for index, item in enumerate(raw):
        if isinstance(item, RoutingRule):
            rules.append(item)
        elif isinstance(item, Mapping):
            rules.append(RoutingRule.from_mapping(item, index=index))
    return rules


def rules_to_mappings(rules: Iterable[RoutingRule]) -> list[dict[str, Any]]:
    return [rule.to_mapping() for rule in rules]


T = TypeVar("T")


def reorder_items(items: Sequence[T], source_rows: Iterable[int], target: int) -> list[T]:
    """Move rows ``source_rows`` to the gap before index ``target``.

    Used by the routing table: the drop target is an index in the *original*
    list, so a move downwards has to compensate for the rows removed above it.
    Out-of-range input is clamped instead of raising.
    """
    result = list(items)
    sources = sorted({row for row in source_rows if 0 <= row < len(result)})
    if not sources:
        return result
    moved = [result[row] for row in sources]
    removed = set(sources)
    rest = [item for index, item in enumerate(result) if index not in removed]
    insert_at = target - sum(1 for row in sources if row < target)
    insert_at = max(0, min(len(rest), insert_at))
    for offset, item in enumerate(moved):
        rest.insert(insert_at + offset, item)
    return rest
