"""Wire-shape tests for the validator ScoreReport / CaseScore models.

Focus: the per-case breakdown must round-trip the DittoBench Go scorer's
``CaseScore`` for *both* case families — in particular a memory case (where the
signal is ``kind=memory`` + ``correct`` + ``score``, not ``tool_score``), and
the Go scorer's null/absent list fields.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ditto.api_models.validator import ArtifactResponse


def _artifact_response(**overrides: object) -> ArtifactResponse:
    values = {
        "agent_id": uuid4(),
        "sha256": "ab" * 32,
        "download_url": "https://objects.example/agent.tar.gz",
        "expires_at": datetime.now(UTC),
        **overrides,
    }
    return ArtifactResponse.model_validate(values)


@pytest.mark.parametrize(
    "only_field",
    [
        {"screened_image_url": "https://objects.example/screened-image.tar"},
        {"screened_image_sha256": "12" * 32},
        {"screened_image_size_bytes": 123},
        {"screened_image_id": "sha256:" + "34" * 32},
        {"screened_image_ref": "ditto-screen/agent:latest"},
    ],
)
def test_artifact_response_rejects_partial_screened_image_metadata(
    only_field: dict[str, object],
) -> None:
    with pytest.raises(
        ValidationError, match="screened image metadata must be complete"
    ):
        _artifact_response(**only_field)
