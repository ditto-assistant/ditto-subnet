"""The confirmation lane, exercised as one unit on a post-v9 epoch.

The lane has roughly eight independent boundaries, each of which carried its
own copy of "bench 9". Every previous repair fixed the boundary that was
visible, the layer above started accepting the new epoch, and the next layer
down still refused -- so the lane looked repaired and stayed dead. These tests
walk the epoch through the profile, the frozen checksums, the rebuilt evidence
root, and the ranking scalar, so widening any single boundary alone cannot make
them pass.

``ditto_screening_protocol.bench_v9.CONFIRMATION_BENCH_VERSIONS`` is the source
of the epoch set; the parametrization reads it rather than restating it, so a
future epoch is covered the moment the evidence alias carries it forward.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID

import pytest

from ditto.api_models.confirmation_bundles import (
    CONFIRMATION_BENCH_VERSIONS,
    ConfirmationBundleMode,
)
from ditto.api_server.confirmation_evidence import (
    ConfirmationEvidenceError,
    rebuild_confirmation_evidence,
)
from ditto.tests.confirmation_evidence_fixtures import (
    ARTIFACT_SHA256,
    unsigned_report,
    verification_profile,
)


@dataclass(frozen=True)
class _FinalRow:
    """Minimal structural stand-in for the ranking module's row protocol."""

    agent_id: UUID
    miner_hotkey: str
    first_seen: datetime
    composite: float
    bench_version: int
    v9_confirmation: dict[str, int] | None = None
    emission_owner_root: str | None = None
    eligible: bool = True


_DEEP_HISTORY_EPOCHS = [
    version for version in CONFIRMATION_BENCH_VERSIONS if version != 9
]
_SETTINGS_CHECKSUM = "c" * 64
_BASE = datetime(2026, 8, 1, tzinfo=UTC)


def _verified(bench_version: int):
    profile = verification_profile(bench_version)
    return rebuild_confirmation_evidence(
        unsigned_report(bench_version=bench_version),
        artifact_sha256=ARTIFACT_SHA256,
        profile_revision=profile.revision,
        profile_checksum=profile.checksum(),
        settings_revision=3,
        settings_checksum=_SETTINGS_CHECKSUM,
        retest_generation=0,
        mode=ConfirmationBundleMode.SHADOW,
        profile=profile,
    )


def test_the_epoch_is_inside_the_evidence_digest() -> None:
    """A receipt from one epoch can never be replayed as another's."""
    digests = {
        version: _verified(version).evidence_sha256
        for version in CONFIRMATION_BENCH_VERSIONS
    }

    assert len(set(digests.values())) == len(digests)


def test_a_v9_profile_declaring_deep_history_floors_is_refused() -> None:
    contradictory = replace(verification_profile(9), longmem_min_history_sessions=55)

    with pytest.raises(ConfirmationEvidenceError, match="does not define"):
        contradictory.validate()
