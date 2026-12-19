"""The archives a search reads and applies: a card counts only where it was written for
the live source of its name, a replacement only where the caller reaches its namespace,
a mirrored copy falls under its source by the id its stored address ends in, and
`knowledge.search` labels its page, leaves archived hits out before the rerank, ranks
them lower after it, and serves `include` when the read failed."""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from server.knowledge.api.models_knowledge import KnowledgeSearchInput, KnowledgeSearchOutput
from server.knowledge.app import hit_documents, hit_marks, lifecycle
from server.knowledge.app import knowledge_search as app
from server.knowledge.app.search import ChunkHit
from server.knowledge.app.source_access import ReadPlan
from server.knowledge.domain import lifecycle as domain
from server.knowledge.domain.sources import KnowledgeSource
from server.memory.app import rerank as rerank_mod
from server.observability import degradations
from server.settings import settings

ORG, NS = "acme", "ns-a"
ON = date(2026, 1, 31)
WRITTEN = datetime(2031, 2, 1, 9, 0, 0)
# Saved before the unit default replaces it with a read of nothing.
REAL_READ = lifecycle.read


def _source(name: str, source_id: str, namespace: str = NS) -> KnowledgeSource:
    return KnowledgeSource(
        org=ORG, namespace=namespace, name=name, kind="gdrive", source_id=source_id
    )


def _card(name: str, source_id: str, **columns: Any) -> dict[str, Any]:
    row = {"archived_on": None, "preferred_sources": [], "authority": "unrated"} | columns
    return {"namespace": NS, "card_key": name, "source_id": source_id, **row}


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The live sources, the cards and the namespace rows `lifecycles` reads, and the
    namespaces the caller does not reach."""
    held: dict[str, Any] = {
        "live": [_source("old-wiki", "s_2"), _source("new-wiki", "s_3")],
        "cards": [
            # an earlier source of the name, removed by a build that kept the archive
            _card("old-wiki", "s_1", archived_on=date(2025, 1, 1), authority="primary"),
            _card(
                "old-wiki",
                "s_2",
                archived_on=ON,
                preferred_sources=["new-wiki", "ns-b/handbook"],
                authority="corroborating",
            ),
            _card("new-wiki", "s_3", authority="primary"),
        ],
        "rows": {NS: {"namespace": NS, "archived_down_rank_factor": 0.25}},
        "unreached": {"ns-b"},
    }

    async def live(org: str, names: list[str], *, limit: int) -> list[KnowledgeSource]:
        return [s for s in held["live"] if s.namespace in names]

    async def cards(org: str, names: list[str]) -> list[dict[str, Any]]:
        return [c for c in held["cards"] if c["namespace"] in names]

    async def rows(org: str, names: list[str]) -> dict[str, dict[str, Any]]:
        return {n: r for n, r in held["rows"].items() if n in names}

    async def row_reach(org: str, namespace: str, role: Any) -> bool:
        return namespace not in held["unreached"]

    monkeypatch.setattr(lifecycle.source_store, "coverage_sources_in", live)
    monkeypatch.setattr(lifecycle.catalog_store, "card_lifecycles", cards)
    monkeypatch.setattr(lifecycle.namespace_lifecycle, "lifecycle_rows", rows)
    monkeypatch.setattr(lifecycle.namespace_lifecycle.authz, "row_reach", row_reach)
    return held


async def test_a_card_counts_only_for_the_live_source_of_its_name(reads: dict[str, Any]) -> None:
    lmap = await lifecycle.lifecycles(ORG, [NS], lifecycle.reach_of(ORG))
    archive = lmap.sources[(NS, "old-wiki")]
    assert (archive.archived_on, archive.preferred) == (ON, ("ns-a/new-wiki",))
    assert (archive.factor, archive.own_factor) == (0.25, True)
    assert set(lmap.source_ids) == {"s_2"}  # not the removed source's s_1
    assert lmap.authority(NS, "old-wiki") == "corroborating"
    assert lmap.authority(NS, "new-wiki") == "primary"
    assert (NS, "new-wiki") not in lmap.sources


async def test_a_replacement_shows_once_its_namespace_is_reached(reads: dict[str, Any]) -> None:
    reads["unreached"] = set()
    lmap = await lifecycle.lifecycles(ORG, [NS], lifecycle.reach_of(ORG))
    assert lmap.sources[(NS, "old-wiki")].preferred == ("ns-a/new-wiki", "ns-b/handbook")


async def test_a_namespace_archive_names_the_namespaces_reached(reads: dict[str, Any]) -> None:
    reads["rows"][NS] |= {"archived_on": ON, "preferred_namespaces": ["ns-b", "ns-c"]}
    lmap = await lifecycle.lifecycles(ORG, [NS], lifecycle.reach_of(ORG))
    assert lmap.namespaces[NS].preferred == ("ns-c",)
    assert lmap.archive_of(NS, ["source:new-wiki"]) == lmap.namespaces[NS]


def _hit(uri: str, score: float, *tags: str) -> Any:
    from server.knowledge.api.models_knowledge import _SearchHit

    hit = _SearchHit(
        source_uri=uri,
        chunk_idx=0,
        content="",
        tags=list(tags),
        distance=0.5,
        similarity=0.5,
        namespace=NS,
        score=score,
    )
    return hit


async def test_a_mirrored_copy_falls_under_its_source_by_its_stored_id(
    reads: dict[str, Any],
) -> None:
    lmap = await lifecycle.lifecycles(ORG, [NS], lifecycle.reach_of(ORG))
    copy = _hit("drive:doc", 0.5)
    copy._stored_at = ("mirror-1", "drive:doc#s_2")
    assert lifecycle.archive_for(copy, lmap) == lmap.sources[(NS, "old-wiki")]
    other = _hit("drive:doc", 0.5)
    other._stored_at = ("mirror-1", "drive:doc#s_3")
    assert lifecycle.archive_for(other, lmap) is None


async def test_a_failed_read_is_noted_and_answers_none(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fails(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("down")

    monkeypatch.setattr(lifecycle, "lifecycles", fails)
    degradations.begin()
    assert await REAL_READ(ORG, [_hit("a", 0.5)], lifecycle.reach_of(ORG)) is None
    assert degradations.current() == ["knowledge.search: lifecycle_unread (RuntimeError)"]


# ---- knowledge.search


def _chunk(uri: str, score: float, *tags: str) -> ChunkHit:
    return ChunkHit(NS, uri, 0, f"Text of {uri}", list(tags), 0.5, score=score, ingested_at=WRITTEN)


def _chunks() -> list[ChunkHit]:
    return [
        _chunk("old/a", 1.0, "source:old-wiki"),
        _chunk("new/b", 0.2, "source:new-wiki"),
        _chunk("new/c", 0.15, "source:new-wiki"),
        _chunk("new/d", 0.09, "source:new-wiki"),
    ]


async def _search(
    monkeypatch: pytest.MonkeyPatch,
    lmap: domain.LifecycleMap | None,
    reranker: str = "",
    chunks: list[ChunkHit] | None = None,
    **fields: Any,
) -> KnowledgeSearchOutput:
    embedder = SimpleNamespace(model_name="fake", embed=AsyncMock(return_value=[1.0]))
    monkeypatch.setattr(app, "get_embedder", lambda: embedder)
    monkeypatch.setattr(app, "_rerank_endpoint", lambda _input: reranker)
    monkeypatch.setattr(app, "_namespaces_search", lambda *_a, **_k: None)
    ranked = [(NS, chunks if chunks is not None else _chunks())]
    monkeypatch.setattr(app, "_search_private_first", AsyncMock(return_value=ranked))
    monkeypatch.setattr(app, "_missed", lambda *_a, **_k: False)
    monkeypatch.setattr(hit_documents.documents, "page_documents", AsyncMock(return_value=[]))
    monkeypatch.setattr(hit_marks, "read", AsyncMock(return_value=hit_marks.ServedPage({}, {})))
    read = AsyncMock(return_value=lmap)
    monkeypatch.setattr(lifecycle, "read", read)
    degradations.begin()
    request = app.SearchRequest(
        KnowledgeSearchInput(org=ORG, namespace=NS, query="lamp", top_k=20, **fields), (NS,), ()
    )
    output = (await app.run_checked_search(request, ReadPlan(ORG))).output
    output.coverage = app._covered(request.input, output)
    return output


def _map(factor: float = 0.1) -> domain.LifecycleMap:
    held = domain.Archive(ON, ("ns-a/new-wiki",), factor, own_factor=True)
    return domain.LifecycleMap(sources={(NS, "old-wiki"): held})


def _uris(out: KnowledgeSearchOutput) -> list[str]:
    return [h.source_uri for h in out.results]


async def test_the_default_labels_the_page_and_keeps_the_rank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = await _search(monkeypatch, _map())
    assert _uris(out) == ["old/a", "new/b", "new/c", "new/d"]
    first, second = out.results[0].use_guidance, out.results[1].use_guidance
    assert first is not None and second is not None
    assert first.lifecycle.status == "archived" and "source_archived" in first.reasons
    assert (first.lifecycle.archived_on, first.lifecycle.preferred) == (ON, ["ns-a/new-wiki"])
    assert second.lifecycle.status == "current" and "source_archived" not in second.reasons
    assert out.applied == [] and "applied" not in out.model_dump()
    assert out.coverage is not None and out.coverage.trimmed == {}


async def test_exclude_archived_leaves_them_out_and_counts_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    included = await _search(monkeypatch, _map())
    out = await _search(monkeypatch, _map(), lifecycle="exclude_archived")
    assert _uris(out) == ["new/b", "new/c", "new/d"]
    assert out.coverage is not None and included.coverage is not None
    assert out.coverage.trimmed == {"archived": 1}
    assert out.coverage.complete == included.coverage.complete


async def test_a_reranker_cannot_lift_an_archived_hit_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def archived_first(**kw: Any) -> list[Any]:
        b, c, a, d = kw["candidates"]  # the fused order
        return [a, b, c, d]

    monkeypatch.setattr(rerank_mod, "rerank", archived_first)
    monkeypatch.setattr(settings, "knowledge_search_rerank_top", 30)
    chunks = [
        _chunk("old/a", 0.15, "source:old-wiki"),
        _chunk("new/b", 1.0, "source:new-wiki"),
        _chunk("new/c", 0.2, "source:new-wiki"),
        _chunk("new/d", 0.09, "source:new-wiki"),
    ]
    out = await _search(monkeypatch, _map(0.1), "builtin:openai", chunks, lifecycle="down_rank")
    # reranked a, b, c, d: the places score 1.0, 0.2, 0.15, 0.09; `a` serves 0.1
    assert _uris(out) == ["new/b", "new/c", "old/a", "new/d"]
    assert out.reranked_by == "builtin:openai"
    assert [(a.served, a.setting) for a in out.applied] == [(0.1, domain.NAMESPACE_FACTOR)]
    assert out.results[2].score == pytest.approx(0.015)  # its fused score times the factor


async def test_a_failed_read_serves_include_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    out = await _search(monkeypatch, None, lifecycle="exclude_archived")
    assert _uris(out) == ["old/a", "new/b", "new/c", "new/d"]
    assert [(a.served, a.reason) for a in out.applied] == [("include", "lifecycle_unread")]
    assert out.coverage is not None and out.coverage.trimmed == {}
    guidance = out.results[0].use_guidance
    assert guidance is not None and guidance.lifecycle.status == "unknown"
