"""A card's examples run as a plain reader of the source's namespace: when a run is due,
the search each example makes and the principal it makes it as, each outcome, the probe
row it writes, and the deferred run after a card write."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from server.auth.context import current_auth_var
from server.core.errors import BackendUnavailableError
from server.knowledge.api.models_catalog import ExampleResult
from server.knowledge.api.models_knowledge import KnowledgeSearchInput
from server.knowledge.app import catalog_probe, catalog_stats, knowledge_search
from server.knowledge.domain.catalog_card import CardExample, examples_json
from server.knowledge.domain.sources import MIRRORED_ACCESS, KnowledgeSource
from server.knowledge.store import catalog as catalog_store
from server.observability import degradations
from server.operations.base import Role

ORG, NS = "acme", "support"
NOW = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
SRC = KnowledgeSource(org=ORG, namespace=NS, name="tickets", kind="mcp", source_id="s_1")
EXAMPLES = examples_json(
    [
        CardExample(query="open incidents", tags=["state:open"]),
        CardExample(query="zzqx nothing", fields=["severity"]),
    ]
)


def _probe_row(raw: str, *, failing: bool, at: datetime = NOW) -> tuple[datetime, str]:
    probe = catalog_probe.Probe(catalog_probe.examples_sha256(raw), (), (), failing)
    return at, probe.body()


# ---- when a run is due ----


def test_a_card_with_examples_is_due_with_no_row_another_digest_or_a_day_old_row() -> None:
    assert catalog_probe.due(EXAMPLES, None, NOW)
    assert catalog_probe.due(EXAMPLES, _probe_row("[]", failing=False), NOW)
    assert not catalog_probe.due(EXAMPLES, _probe_row(EXAMPLES, failing=True), NOW)
    hour_short = NOW - timedelta(seconds=catalog_probe.CARD_PROBE_INTERVAL_S - 3600)
    assert not catalog_probe.due(EXAMPLES, _probe_row(EXAMPLES, failing=False, at=hour_short), NOW)
    day_old = NOW - timedelta(seconds=catalog_probe.CARD_PROBE_INTERVAL_S)
    assert catalog_probe.due(EXAMPLES, _probe_row(EXAMPLES, failing=False, at=day_old), NOW)


def test_a_card_without_examples_is_due_only_while_its_last_probe_flags_it() -> None:
    """Fails when a card whose examples were removed keeps its flag, or when a card that
    never had examples is run."""
    assert not catalog_probe.due("[]", None, NOW)
    assert not catalog_probe.due("[]", _probe_row(EXAMPLES, failing=False), NOW)
    assert catalog_probe.due("[]", _probe_row(EXAMPLES, failing=True), NOW)


def test_a_row_this_build_cannot_read_is_due_again() -> None:
    assert catalog_probe.parse_probe('{"examples": [{"example": "x"}]}') is None
    assert catalog_probe.due(EXAMPLES, (NOW, '{"examples": [{"example": "x"}]}'), NOW)


def test_the_probe_principal_is_a_viewer_of_the_namespace_alone() -> None:
    auth = catalog_probe.viewer(SRC)
    assert (auth.org, auth.namespaces, auth.roles) == (ORG, (NS,), (Role.VIEWER,))
    assert auth.ns_roles == ((NS, "viewer"),)
    assert auth.subject == catalog_probe.PROBE_SUBJECT and auth.is_service_account


# ---- a run ----


class _Run:
    """The stores a run reads and writes, and the searches it makes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.examples = EXAMPLES
        self.fields: str | None = None  # the newest fields row's body
        # Each query's best hit, by its similarity, or what its search raises.
        self.hits: dict[str, float | Exception] = {"open incidents": 0.9, "zzqx nothing": 0.05}
        self.fleet = True
        self.searches: list[tuple[KnowledgeSearchInput, Any]] = []
        self.written: list[dict[str, Any]] = []

        async def read_shown_cards(org: str, namespace: str, keys: Any, **_: Any) -> Any:
            return {k: {"examples": self.examples} for k in keys}

        async def newest_of(org: str, namespace: str, ids: Any, kinds: Any) -> Any:
            assert (org, namespace, list(ids)) == (ORG, NS, [SRC.source_id])
            if "fields" in kinds and self.fields is not None:
                return {(SRC.source_id, "fields"): (NOW, self.fields)}
            return {}

        async def write_stats(rows: Any) -> None:
            self.written += [dict(r) for r in rows]

        async def search(input: KnowledgeSearchInput) -> Any:
            self.searches.append((input, current_auth_var.get()))
            found = self.hits[input.query]
            if isinstance(found, Exception):
                raise found
            # A search always ranks some copy: a far one answers nothing.
            hit = SimpleNamespace(similarity=found, keys_matched=False)
            return SimpleNamespace(results=[hit])

        async def fleet() -> bool:
            return self.fleet

        monkeypatch.setattr(catalog_store, "read_shown_cards", read_shown_cards)
        monkeypatch.setattr(catalog_store, "newest_of", newest_of)
        monkeypatch.setattr(catalog_store, "write_stats", write_stats)
        monkeypatch.setattr(knowledge_search, "handle_knowledge_search", search)
        monkeypatch.setattr(catalog_stats, "require_stats_fleet", fleet)

    def run(self, src: KnowledgeSource = SRC) -> catalog_probe.Probe | None:
        return asyncio.run(catalog_probe.run(src))


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _Run:
    return _Run(monkeypatch)


def test_each_example_searches_the_sources_copies_with_its_tags_as_the_viewer(
    world: _Run,
) -> None:
    """Fails when an example searches past its source, matches any one tag rather than
    all of them, reads another namespace, reranks, or runs as the caller."""
    world.run()
    [(first, auth), (second, _)] = world.searches
    assert first.tags == ["source:tickets", "state:open"] and first.tags_every
    assert second.tags == ["source:tickets"]
    assert (first.namespace_scope, first.rerank) == ("this", "none")
    assert auth is not None and auth.subject == catalog_probe.PROBE_SUBJECT
    assert current_auth_var.get() is None  # the principal is gone after the run


def test_an_example_whose_nearest_copy_answers_nothing_flags_the_card(world: _Run) -> None:
    """Fails when a far hit counts as found, so a question the source does not hold
    passes, or when the flag is not written in one probe row."""
    probe = world.run()
    assert probe is not None and probe.failing
    assert [(r.outcome, r.reason) for r in probe.results] == [("ok", ""), ("no_hit", "")]
    [row] = world.written
    assert (row["kind"], row["namespace"], row["home_namespace"]) == ("probe", NS, NS)
    body = json.loads(row["body"])
    assert body["examples_sha256"] == catalog_probe.examples_sha256(EXAMPLES)
    assert body["failing"] is True and body["missing_fields"] == []
    assert probe.line() == "1 of 2 examples found nothing"


def test_an_example_the_probe_cannot_run_is_unknown_and_flags_nothing(world: _Run) -> None:
    """Fails when an embedder outage flags a card, or when it goes unnoted."""
    world.hits = {"open incidents": BackendUnavailableError("embedder down"), "zzqx nothing": 0.9}
    with degradations.scoped():
        probe = world.run()
        noted = degradations.current()
    assert probe is not None and not probe.failing
    assert [r.outcome for r in probe.results] == ["unknown", "ok"]
    assert probe.results[0].reason == "BACKEND_UNAVAILABLE"
    assert noted == ["catalog_probe: example_unknown (BACKEND_UNAVAILABLE)"]


def test_a_field_the_last_complete_listing_lacked_flags_the_card(world: _Run) -> None:
    world.hits["zzqx nothing"] = 0.9
    world.fields = json.dumps({"seen": ["label", "state"]})
    probe = world.run()
    assert probe is not None and probe.failing and probe.missing_fields == ("severity",)
    assert probe.line() == "fields missing: severity"


def test_no_field_is_missing_before_a_listing_was_read_nor_for_a_mirrored_source(
    world: _Run,
) -> None:
    world.hits["zzqx nothing"] = 0.9
    assert (probe := world.run()) is not None and probe.missing_fields == ()
    world.fields = json.dumps({"seen": []})
    mirrored = dataclasses.replace(SRC, access=MIRRORED_ACCESS)
    assert (probe := world.run(mirrored)) is not None and probe.missing_fields == ()


def test_a_card_without_examples_writes_a_row_that_clears_its_flag(world: _Run) -> None:
    world.examples = "[]"
    probe = world.run()
    assert probe is not None and not probe.failing and world.searches == []
    assert [json.loads(r["body"])["failing"] for r in world.written] == [False]


def test_nothing_runs_until_the_fleet_runs_the_stats_tables_migration(world: _Run) -> None:
    world.fleet = False
    assert world.run() is None
    assert world.searches == [] and world.written == []


def test_a_write_starts_a_deferred_run_that_notes_a_failure(
    world: _Run, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fails(_src: KnowledgeSource) -> None:
        raise BackendUnavailableError("down")

    async def started() -> None:
        catalog_probe.start(SRC)
        await asyncio.sleep(0.01)

    world.run()
    assert len(world.written) == 1
    asyncio.run(started())
    assert len(world.written) == 2
    monkeypatch.setattr(catalog_probe, "run", fails)
    asyncio.run(started())
    assert "card probe: not run after a change: BACKEND_UNAVAILABLE" in caplog.text


def test_a_probe_body_reads_back_whole() -> None:
    probe = catalog_probe.Probe(
        "d", (ExampleResult(example=0, outcome="unknown", reason="TimeoutError"),), ("x",), True
    )
    assert catalog_probe.parse_probe(probe.body()) == probe


def test_a_hit_answers_when_it_is_close_or_an_exact_key_match() -> None:
    def hit(similarity: float, keys: bool = False) -> Any:
        return SimpleNamespace(similarity=similarity, keys_matched=keys)

    assert knowledge_search.answered([hit(0.05), hit(0.9)])
    assert knowledge_search.answered([hit(0.0, keys=True)])
    assert not knowledge_search.answered([hit(0.05)]) and not knowledge_search.answered([])
