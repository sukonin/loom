"""The archives a read applies (docs/features/knowledge.md, Archived sources): each source
card's archive date and replacements, each namespace's, and every card's authority
grade, read per request with no cache, so an admin's change shows on the next read. A
replacement is served only where the caller reaches its namespace, checked per call.

A card counts only where it was written for the live source of its name: a card a
removed source left, or one an older build carried forward, names no hit."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import date
from typing import TYPE_CHECKING, Any

from server.identity.app import namespace_lifecycle
from server.knowledge.api.models_catalog import CardLifecycle
from server.knowledge.domain import lifecycle as domain
from server.knowledge.domain.catalog_card import AUTHORITIES, AUTHORITY_DEFAULT, SourceAuthority
from server.knowledge.domain.sources import source_id_tag
from server.knowledge.store import catalog as catalog_store
from server.knowledge.store import sources as source_store
from server.memory.domain.use_guidance import with_lifecycle
from server.observability import degradations

if TYPE_CHECKING:
    from server.knowledge.api.models_knowledge import _SearchHit

# Whether the caller reaches a namespace.
Reach = Callable[[str], Awaitable[bool]]


def reach_of(org: str) -> Reach:
    """The caller's reach of `org`'s namespaces as a viewer, each asked once
    (`namespace_lifecycle.reaches`)."""
    return functools.partial(namespace_lifecycle.reaches, org, reached={})


async def _reached(refs: Sequence[tuple[str, str]], reach: Reach) -> tuple[str, ...]:
    return tuple([ref for ref, namespace in refs if await reach(namespace)])


def _grade(value: Any) -> SourceAuthority:
    """A stored grade; `unrated` for one a later build wrote."""
    return value if value in AUTHORITIES else AUTHORITY_DEFAULT


async def lifecycles(org: str, namespaces: Sequence[str], reach: Reach) -> domain.LifecycleMap:
    """The archives and grades of `namespaces`' live sources and the archives of the
    namespaces themselves, from the live sources, their cards and the namespace rows read
    at once; each replacement kept only where `reach` admits its namespace."""
    names = sorted(set(namespaces))
    if not names:
        return domain.LifecycleMap()
    live, cards, rows = await asyncio.gather(
        source_store.coverage_sources_in(org, names, limit=catalog_store.CARD_LIFECYCLE_READ_MAX),
        catalog_store.card_lifecycles(org, names),
        namespace_lifecycle.lifecycle_rows(org, names),
    )
    held = {(str(r["namespace"]), str(r["card_key"]), str(r["source_id"])): r for r in cards}
    factors = {ns: domain.factor_for(rows.get(ns)) for ns in names}
    sources: dict[tuple[str, str], domain.Archive] = {}
    source_ids: dict[str, domain.Archive] = {}
    authorities: dict[tuple[str, str], SourceAuthority] = {}
    for src in live:
        row = held.get((src.namespace, src.name, src.source_id))
        if row is None:
            continue
        authorities[(src.namespace, src.name)] = _grade(row.get("authority"))
        if row.get("archived_on") is None:
            continue
        refs = domain.preferred_refs(src.namespace, row.get("preferred_sources") or [])
        archive = domain.Archive(
            row["archived_on"], await _reached(refs, reach), *factors[src.namespace]
        )
        sources[(src.namespace, src.name)] = archive
        source_ids[src.source_id] = archive
    archived: dict[str, domain.Archive] = {}
    for ns, row in rows.items():
        if row.get("archived_on") is None:
            continue
        refs = [(n, n) for n in dict.fromkeys(row.get("preferred_namespaces") or [])]
        archived[ns] = domain.Archive(row["archived_on"], await _reached(refs, reach), *factors[ns])
    return domain.LifecycleMap(sources, source_ids, archived, authorities)


async def read(org: str, hits: Sequence[_SearchHit], reach: Reach) -> domain.LifecycleMap | None:
    """`lifecycles` of the namespaces `hits` are in; None when the read failed, noted, so
    the hits are served unlabelled and an option other than `include` is served as
    `include` (`domain.unread`)."""
    try:
        return await lifecycles(org, [hit.namespace for hit in hits], reach)
    except Exception as e:  # noqa: BLE001 — a failed lifecycle read serves the page unlabelled
        degradations.partial("knowledge.search", "lifecycle_unread", e)
        return None


def archive_for(hit: _SearchHit, lmap: domain.LifecycleMap) -> domain.Archive | None:
    """The archive `hit` falls under: a mirrored copy's source by the id its stored
    address ends in, any other by its `source:<name>` tag, and its namespace's."""
    tags = list(hit.tags)
    if hit._stored_at is not None:
        address, sep, source_id = hit._stored_at[1].rpartition("#")
        if sep and address:
            tags.append(source_id_tag(source_id))
    return lmap.archive_of(hit.namespace, tags)


def label(hits: Sequence[_SearchHit], lmap: domain.LifecycleMap) -> None:
    """Each hit's `use_guidance` with its document's lifecycle: `superseded` where a live
    document replaces it, `archived` with the date and the reached replacements under an
    archive, else `current`."""
    for hit in hits:
        if hit.use_guidance is None:
            continue
        replaced = "document_replaced" in hit.use_guidance.reasons
        view = domain.view_of(archive_for(hit, lmap), replaced=replaced)
        hit.use_guidance = with_lifecycle(
            hit.use_guidance, view.status, view.archived_on, list(view.preferred)
        )


async def card_lifecycle(
    namespace: str, row: Mapping[str, Any] | None, reach: Reach
) -> CardLifecycle | None:
    """The archive of a source of `namespace` whose card is `row`, its replacements as the
    caller reaches them; None when the source is not archived."""
    archived_on: date | None = (row or {}).get("archived_on")
    if row is None or archived_on is None:
        return None
    refs = domain.preferred_refs(namespace, row.get("preferred_sources") or [])
    return CardLifecycle(
        status="archived", archived_on=archived_on, preferred=list(await _reached(refs, reach))
    )
