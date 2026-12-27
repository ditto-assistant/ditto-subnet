"""The resolver that carries a backroom write to the admission path."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from ditto.api_server.inference_concurrency_settings import (
    DEFAULT_SETTINGS,
    InferenceConcurrencySettingsResolver,
    settings_from_row,
)
from ditto.db.queries.inference_concurrency_settings import (
    insert_inference_concurrency_settings_revision,
)

pytestmark = pytest.mark.asyncio


# The local `engine` / `session_maker` fixtures are gone: the root
# conftest provides both names against a real Postgres, so this file
# migrates by deletion and every test signature stays as it was.


def _row(settings: object, revision: int = 1) -> Any:
    """A stand-in revision row.

    Typed ``Any`` deliberately: the point of these cases is to feed the decoder
    payloads a real row could hold but the ORM type does not describe -- a
    negative int, a bare string -- so annotating it as the ORM class would make
    the type checker reject the very inputs under test.
    """
    return SimpleNamespace(settings=settings, revision=revision)


class TestDecoding:
    async def test_corrupt_row_fails_open_onto_the_default(self) -> None:
        """A bad revision must not be able to stall or unbound the lane.

        The defaults are a working configuration, so failing open costs an
        operator their revision, never a run.
        """
        assert settings_from_row(_row({"embedding_per_ticket_concurrency": -5})) == (
            DEFAULT_SETTINGS
        )
        assert settings_from_row(_row("not-an-object")) == DEFAULT_SETTINGS


class TestResolver:
    async def test_a_written_revision_governs(self, session_maker) -> None:
        resolver = InferenceConcurrencySettingsResolver(ttl_seconds=0)
        assert (await resolver.resolve(session_maker)).embedding_per_ticket_concurrency
        async with session_maker() as session, session.begin():
            await insert_inference_concurrency_settings_revision(
                session,
                parent_revision=0,
                scope="*",
                settings={
                    "embedding_per_ticket_concurrency": 3,
                    "embedding_per_validator_concurrency": 6,
                    "embedding_global_concurrency": 9,
                },
                checksum="b" * 64,
                reason="throttle the hosted embedding lane while observing",
                actor="tester",
            )
        resolved = await resolver.resolve(session_maker)
        assert resolved.embedding_per_ticket_concurrency == 3
