"""Card examples on the test's own ClickHouse, through the real HTTP transport in this
process on a server that requires a token: an update that changes a shared source's
examples runs them at once as a plain reader, an example nothing answers flags the card in
`knowledge.catalog` and as a `card_probe_failing` contract incident, and fixing it clears
both; a field an example relies on that the source's last complete listing lacked flags
the card, and the next complete listing that provides it runs the examples again and
clears it."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from tests.integration._mirrored_copy import document
from tests.integration._resources import unique_org
from tests.integration.test_catalog import _chat_source, _token
from tests.integration.test_catalog import served as served  # the fixture

FOUND = "escalation thread"
NOTHING = "zzqx qqzv vvkj"


async def _update(client: Any, bearer: str, org: str, ns: str, examples: Any) -> Any:
    r = await client.post(
        "/v1/knowledge.source.update",
        json={"org": org, "namespace": ns, "name": "chat", "examples": examples},
        headers={"Authorization": f"Bearer {bearer}"},
        timeout=60.0,
    )
    assert r.status_code == 200, r.text[:500]
    return r.json()


async def _card(client: Any, bearer: str, org: str, ns: str) -> dict[str, Any]:
    r = await client.post(
        "/v1/knowledge.catalog",
        json={"org": org, "namespace": ns, "fields": ["probe"]},
        headers={"Authorization": f"Bearer {bearer}"},
        timeout=60.0,
    )
    assert r.status_code == 200, r.text[:500]
    [card] = r.json()["sources"]
    return card


async def _probed(client: Any, bearer: str, org: str, ns: str, *, failing: bool) -> Any:
    """The card once its newest probe says `failing`, polled for up to 30 seconds."""
    deadline = time.monotonic() + 30
    while True:
        card = await _card(client, bearer, org, ns)
        if card["probe"] is not None and card["probe"]["failing"] is failing:
            return card
        assert time.monotonic() < deadline, f"no probe with failing={failing}: {card}"
        await asyncio.sleep(0.2)


async def _contract(org: str) -> list[tuple[str, str]]:
    from server.knowledge.app import catalog

    rows = await catalog.contract_incidents(org, scope="", scope_params={}, limit=10)
    return [(str(r["reason"]), str(r["detail"])) for r in rows]


async def test_an_example_nothing_answers_flags_the_card_until_it_is_fixed(
    served: Any, mint_test_token: Any
) -> None:
    org, ns = unique_org("card-probe"), "support"
    await _chat_source(org, ns)
    admin = _token(mint_test_token, org, ns, "admin")
    viewer = _token(mint_test_token, org, ns, "viewer")

    out = await _update(served, admin, org, ns, [{"query": FOUND}, {"query": NOTHING}])
    assert [e["query"] for e in out["card"]["examples"]] == [FOUND, NOTHING]

    card = await _probed(served, viewer, org, ns, failing=True)
    assert [r["outcome"] for r in card["probe"]["examples"]] == ["ok", "no_hit"]
    assert [e["query"] for e in card["examples"]] == [FOUND, NOTHING]
    assert card["missing_fields"] == []  # no complete listing was read
    assert ("card_probe_failing", "1 of 2 examples found nothing") in await _contract(org)

    await _update(served, admin, org, ns, [{"query": FOUND}])
    card = await _probed(served, viewer, org, ns, failing=False)
    assert [r["outcome"] for r in card["probe"]["examples"]] == ["ok"]
    assert all(reason != "card_probe_failing" for reason, _ in await _contract(org))


async def test_a_field_the_last_complete_listing_lacked_flags_the_card(
    served: Any, mint_test_token: Any
) -> None:
    from server.knowledge.app import catalog_probe
    from server.knowledge.domain.sources import SYNC_WORKER_ACTOR

    org, ns = unique_org("card-fields"), "support"
    src = await _chat_source(org, ns)
    admin = _token(mint_test_token, org, ns, "admin")
    viewer = _token(mint_test_token, org, ns, "viewer")
    await document(
        org,
        ns,
        "slack://T1/C1/1700000200.000300",
        "escalation thread about a crash",
        title="Escalation",
        tags=("source:chat", "label:bug"),
        actor=SYNC_WORKER_ACTOR,
    )
    await catalog_probe.record_fields(src, read=3)  # a complete listing of three ended

    await _update(served, admin, org, ns, [{"query": FOUND, "fields": ["label", "severity"]}])
    card = await _probed(served, viewer, org, ns, failing=True)
    assert card["missing_fields"] == ["severity"]
    assert [r["outcome"] for r in card["probe"]["examples"]] == ["ok"]
    assert ("card_probe_failing", "fields missing: severity") in await _contract(org)

    await document(
        org,
        ns,
        "slack://T1/C1/1700000300.000400",
        "escalation thread about an outage",
        title="Escalation",
        tags=("source:chat", "severity:high"),
        actor=SYNC_WORKER_ACTOR,
    )
    await catalog_probe.record_fields(src, read=4)  # the next complete listing
    card = await _probed(served, viewer, org, ns, failing=False)
    assert card["missing_fields"] == []
