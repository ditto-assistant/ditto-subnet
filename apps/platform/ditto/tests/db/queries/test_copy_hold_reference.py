"""Pure helpers behind the copy-hold reference-release fact (SN-499)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from ditto.db.queries.copy_hold_reference import (
    reference_release_from_provenance,
)

_T0 = datetime(2026, 11, 1, tzinfo=UTC)


def test_recorded_fact_round_trips_and_rejects_junk() -> None:
    reference = uuid4()
    fact = reference_release_from_provenance(
        {
            "reference_public_release": {
                "reference_agent_id": str(reference),
                "published_at": _T0.isoformat(),
                "public_before_upload": True,
            }
        }
    )
    assert fact is not None
    assert fact.reference_agent_id == reference
    assert fact.published_at == _T0
    assert fact.source == "recorded"
    assert fact.as_provenance()["public_before_upload"] is True
    assert reference_release_from_provenance({}) is None
    assert (
        reference_release_from_provenance(
            {"reference_public_release": {"reference_agent_id": "nope"}}
        )
        is None
    )
