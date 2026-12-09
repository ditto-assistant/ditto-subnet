"""Reading back a revision written before a policy field was retired.

``prev_gen_carryover`` is stored WHOLE, so every revision written before a field
was retired still carries it. Models ignore unknown fields during rolling
upgrades, preserving the rest of the operator's policy rather than resetting it.

The same holds for the top-level ``deferred_source_review`` block retired
with source review: every production revision written before 2026-11-07
carries it.

Both stored documents and new writes drop the dead key. It cannot become an
authoritative setting or re-open retired behavior.
"""

from __future__ import annotations

from typing import cast

from ditto.api_models.queue_policy_settings import QueuePolicySettings
from ditto.api_server.queue_policy_settings import (
    DEFAULT_SETTINGS,
    settings_from_row,
)
from ditto.db.models import QueuePolicySettingsRevision


def _stored(**carryover_overrides: object) -> QueuePolicySettingsRevision:
    """A stored payload that still carries the retired key.

    Built as the real row type rather than a stand-in: ``settings_from_row``
    reads a revision straight out of the table, and a duck-typed stub would let
    the signature drift without anything noticing.
    """
    payload = QueuePolicySettings().model_dump(mode="json")
    payload["prev_gen_carryover"] = {
        **payload["prev_gen_carryover"],
        "allow_retired_era_backfill": False,
        **carryover_overrides,
    }
    return QueuePolicySettingsRevision(revision=7, settings=payload)


def test_a_revision_carrying_the_retired_key_still_decodes() -> None:
    decoded = settings_from_row(_stored())
    assert isinstance(decoded, QueuePolicySettings)
    assert not hasattr(decoded.prev_gen_carryover, "allow_retired_era_backfill")


def test_a_genuinely_corrupt_revision_still_fails_open() -> None:
    """Stripping retired keys must not swallow real corruption."""
    corrupt = QueuePolicySettingsRevision(
        revision=8, settings=cast(dict[str, object], {"prev_gen_carryover": "nonsense"})
    )
    assert settings_from_row(corrupt) == DEFAULT_SETTINGS


# ---------------------------------------------------------------------------
# deferred_source_review: a whole top-level block retired with source review
# ---------------------------------------------------------------------------

# Exactly what live revisions written before 2026-11-07 store.
_RETIRED_DEFERRED_SOURCE_REVIEW = {
    "mode": "bypass",
    "integrity_double_check_mode": "enforce",
    "min_cohort_size": 8,
    "composite_mad_multiplier": 6.0,
    "axis_mad_multiplier": 6.0,
    "min_composite_delta": 0.1,
    "min_axis_delta": 0.15,
}


def _stored_with_deferred_block(**overrides: object) -> QueuePolicySettingsRevision:
    payload = QueuePolicySettings().model_dump(mode="json")
    payload.update(overrides)
    payload["deferred_source_review"] = dict(_RETIRED_DEFERRED_SOURCE_REVIEW)
    return QueuePolicySettingsRevision(revision=16, settings=payload)
