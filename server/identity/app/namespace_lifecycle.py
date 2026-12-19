"""A namespace's archive (docs/features/knowledge.md, Archived sources): the date it is
archived from, the namespaces that replace it and the factor a search's `down_rank`
multiplies its hits by. `namespace.register` and `collection.settings_set` set them;
`namespace.get`, `collection.list` and a search's labels serve them. Archiving stops no
sync and hides no hit.

A build without the columns writes a whole registry row without them, which would reset
them, so a write that sets one waits for every live replica to run their migration
(`admit`). A stored replacement list is served only as far as the reader reaches it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

from server.auth import authz, machines
from server.core.errors import ValidationError
from server.core.naming import fits_namespace
from server.core.numbers import float32
from server.identity.store import namespaces as namespaces_repo
from server.operations.base import Role

LIFECYCLE_MIGRATION: Final = 302  # the migration that adds the namespace's lifecycle columns
FIELDS: Final = ("archived_on", "preferred_namespaces", "archived_down_rank_factor")


def patch_of(sent: Mapping[str, Any]) -> dict[str, Any]:
    """The lifecycle columns `sent` (field -> value, the fields a request set) changes,
    as the columns store them: a replacement list without repeats, a factor as Float32
    holds it. A list sent null keeps the stored one."""
    patch = {f: sent[f] for f in FIELDS if f in sent}
    if "preferred_namespaces" in patch:
        names = patch["preferred_namespaces"]
        if names is None:
            del patch["preferred_namespaces"]
        else:
            patch["preferred_namespaces"] = list(dict.fromkeys(names))
    factor = patch.get("archived_down_rank_factor")
    if factor is not None:
        patch["archived_down_rank_factor"] = float32(factor)
    return patch


async def admit(namespace: str, patch: Mapping[str, Any], ch: Any) -> None:
    """Refuse a write of `patch` to `namespace`'s lifecycle columns: 422 for a
    replacement that is the namespace itself or no namespace name, 503
    `rollout_incomplete` until every live replica runs LIFECYCLE_MIGRATION (an unread
    fleet refuses). Nothing is read for a write that sets none."""
    if not any(f in patch for f in FIELDS):
        return
    for name in patch.get("preferred_namespaces") or ():
        if name == namespace:
            raise ValidationError("preferred_namespaces names this namespace itself.")
        if not fits_namespace(name):
            raise ValidationError(f"preferred_namespaces entry {name!r} is not a namespace name.")
    await machines.require_fleet(ch, LIFECYCLE_MIGRATION)


def stored(row: Mapping[str, Any] | None) -> dict[str, Any]:
    """A registry row's lifecycle columns as a write carries them forward."""
    held = row or {}
    return {
        "archived_on": held.get("archived_on"),
        "preferred_namespaces": list(held.get("preferred_namespaces") or []),
        "archived_down_rank_factor": held.get("archived_down_rank_factor"),
    }


def served_factor(value: Any) -> float | None:
    """A stored factor as it was set: a Float32 read back rounds to six places."""
    return None if value is None else round(float(value), 6)


async def reaches(org: str, namespace: str, reached: dict[str, bool]) -> bool:
    """Whether the caller reaches `namespace` as a viewer, kept in `reached` for the rest
    of the request: a refusal that could not be verified counts as unreachable, since a
    replacement left out leaves the answer whole."""
    if namespace not in reached:
        reached[namespace] = await authz.row_reach(org, namespace, Role.VIEWER) is True
    return reached[namespace]


async def served_preferred(
    org: str, names: Iterable[str], reached: dict[str, bool] | None = None
) -> list[str]:
    """The namespaces of `names` the caller reaches, in order (`reaches`)."""
    memo = {} if reached is None else reached
    return [name for name in names if await reaches(org, name, memo)]


async def served_rows(org: str, namespaces: Sequence[str]) -> dict[str, dict[str, Any]]:
    """{namespace: its lifecycle as the caller is served it} of each of `namespaces` with
    a registry row: the replacements filtered by reach, the factor as it was set."""
    rows = await namespaces_repo.lifecycle_rows(org, namespaces)
    reached: dict[str, bool] = {}
    out = {}
    for name, row in rows.items():
        held = stored(row)
        out[name] = {
            "archived_on": held["archived_on"],
            "preferred_namespaces": await served_preferred(
                org, held["preferred_namespaces"], reached
            ),
            "archived_down_rank_factor": served_factor(held["archived_down_rank_factor"]),
        }
    return out


async def lifecycle_rows(org: str, namespaces: Sequence[str]) -> dict[str, dict[str, Any]]:
    """{namespace: its lifecycle columns} of each of `namespaces` with a registry row."""
    return await namespaces_repo.lifecycle_rows(org, namespaces)
