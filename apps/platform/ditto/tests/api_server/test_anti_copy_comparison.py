from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from ditto.api_models.admin_copy_review import AdminCopyReviewCurrentComparison
from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.anti_copy_comparison import compare_anti_copy_pair
from ditto.api_server.fingerprint import reference_corpus_provenance
from ditto.db.queries.scores import LedgerRow

_NOW = datetime(2026, 7, 16, tzinfo=UTC)
_CORPUS = reference_corpus_provenance()["corpus_id"]


def _fp(
    values: set[str], *, version: int | str = 2, corpus: str | None = _CORPUS
) -> dict:
    fingerprint = {
        "v": version,
        "k": 256,
        "card": len(values),
        "m": sorted(values),
    }
    if corpus is not None:
        fingerprint["corpus"] = corpus
    return fingerprint


def _row(
    *,
    agent_id: int,
    miner: str,
    first_seen: datetime,
    sha256: str,
    content: dict | None,
    structural: dict | None = None,
    prompt: dict | None = None,
    normalized: str | None = None,
    size: int | None = 500_000,
    coldkey: str | None = None,
    code_embedding: list | None = None,
    code_embed_model: str | None = None,
) -> LedgerRow:
    return LedgerRow(
        miner_hotkey=miner,
        agent_id=UUID(int=agent_id),
        composite=0.8,
        tool_mean=0.8,
        memory_mean=0.8,
        first_seen=first_seen,
        sha256=sha256,
        size_bytes=size,
        run_id="run",
        seed=1,
        validator_hotkey="validator",
        signature=None,
        status=AgentStatus.SCORED,
        miner_coldkey=coldkey,
        content_fingerprint=content,
        structural_fingerprint=structural,
        normalized_source_hash=normalized,
        prompt_fingerprint=prompt,
        code_embedding=code_embedding,
        code_embed_model=code_embed_model,
    )


def test_module_split_copy_reports_the_line_channel_that_held_it() -> None:
    """A line-triggered hold must not read as a lexical miss that still held."""
    lines = _fp({f"{i:016x}" for i in range(40)}, version="l1")
    reference = _row(
        agent_id=1,
        miner="reference-miner",
        first_seen=_NOW,
        sha256="a" * 64,
        content={**_fp({f"a{i:015x}" for i in range(12)}), "lines": lines},
    )
    candidate = _row(
        agent_id=2,
        miner="candidate-miner",
        first_seen=_NOW + timedelta(seconds=1),
        sha256="b" * 64,
        content={**_fp({f"b{i:015x}" for i in range(12)}), "lines": lines},
        size=500_001,
    )

    result = compare_anti_copy_pair(candidate=candidate, reference=reference)

    assert result.current_decision == "hold"
    assert result.lexical.above_threshold is False
    assert result.line.above_threshold is True
    assert result.line.jaccard == 1.0
    assert result.line.decision_role == "trigger"
    assert result.line_fingerprint_version == "l1"
    assert '"m"' not in json.dumps(result.to_wire())


def test_reverse_direction_lexical_containment_is_not_a_trigger() -> None:
    small = {f"{i:016x}" for i in range(20)}
    large = small | {f"x{i:015x}" for i in range(60)}

    result = compare_anti_copy_pair(
        candidate=_row(
            agent_id=2,
            miner="candidate-miner",
            first_seen=_NOW + timedelta(seconds=1),
            sha256="b" * 64,
            content=_fp(small),
            size=500_001,
        ),
        reference=_row(
            agent_id=1,
            miner="reference-miner",
            first_seen=_NOW,
            sha256="a" * 64,
            content=_fp(large),
        ),
    )

    assert result.lexical.containment == 1.0
    assert result.lexical.above_threshold is False
    assert result.current_decision == "clear"


def test_later_reference_is_not_chronology_eligible() -> None:
    values = {f"{i:016x}" for i in range(12)}
    candidate = _row(
        agent_id=1,
        miner="candidate-miner",
        first_seen=_NOW,
        sha256="a" * 64,
        content=_fp(values),
    )
    reference = _row(
        agent_id=2,
        miner="reference-miner",
        first_seen=_NOW + timedelta(seconds=1),
        sha256="a" * 64,
        content=_fp(values),
    )

    result = compare_anti_copy_pair(candidate=candidate, reference=reference)

    assert result.chronology_direction == "candidate_earlier"
    assert result.chronology_eligible is False
    assert result.current_decision == "clear"
    assert result.exact_byte_match is True
    assert result.bulk_eligible is False


def test_same_coldkey_pair_across_hotkeys_is_explicitly_excluded() -> None:
    values = {f"{i:016x}" for i in range(12)}
    reference = _row(
        agent_id=1,
        miner="old-hotkey",
        coldkey="shared-coldkey",
        first_seen=_NOW,
        sha256="a" * 64,
        content=_fp(values),
    )
    candidate = _row(
        agent_id=2,
        miner="new-hotkey",
        coldkey="shared-coldkey",
        first_seen=_NOW + timedelta(seconds=1),
        sha256="a" * 64,
        content=_fp(values),
    )

    result = compare_anti_copy_pair(candidate=candidate, reference=reference)

    assert result.same_miner_excluded is True
    assert result.current_decision == "excluded"
    assert result.exact_byte_match is False


def test_code_embedding_advisory_available_without_triggering_hold() -> None:
    """Identical same-model embeddings report cosine=1.0 as advisory only."""
    reference = _row(
        agent_id=1,
        miner="reference-miner",
        first_seen=_NOW,
        sha256="a" * 64,
        content=_fp({f"a{i:015x}" for i in range(12)}),
        code_embedding=[0.123456, 0.987654, 0.0],
        code_embed_model="qwen3-embed-0.6b@rev1",
    )
    candidate = _row(
        agent_id=2,
        miner="candidate-miner",
        first_seen=_NOW + timedelta(seconds=1),
        sha256="b" * 64,
        content=_fp({f"b{i:015x}" for i in range(12)}),
        size=500_001,
        code_embedding=[0.123456, 0.987654, 0.0],
        code_embed_model="qwen3-embed-0.6b@rev1",
    )

    result = compare_anti_copy_pair(candidate=candidate, reference=reference)

    assert result.triggered is False
    assert result.current_decision == "clear"
    assert result.bulk_eligible is True
    assert result.code_embedding is not None
    assert result.code_embedding.status == "available"
    assert result.code_embedding.applicable is True
    assert result.code_embedding.candidate_model == "qwen3-embed-0.6b@rev1"
    assert result.code_embedding.reference_model == "qwen3-embed-0.6b@rev1"
    assert result.code_embedding.cosine == pytest.approx(1.0)
    assert result.code_embedding.decision_role == "advisory"

    # Wire model round-trip stays valid and never leaks raw vector floats.
    wire = result.to_wire()
    parsed = AdminCopyReviewCurrentComparison.model_validate(wire)
    assert parsed.code_embedding is not None
    assert parsed.code_embedding.status == "available"
    assert parsed.code_embedding.cosine == pytest.approx(1.0)
    serialized = json.dumps(wire)
    assert "0.123456" not in serialized
    assert "0.987654" not in serialized


@pytest.mark.parametrize(
    ("cand_vec", "cand_model", "ref_vec", "ref_model", "expected_status"),
    [
        (None, None, [1.0, 0.0], "m@1", "missing"),
        ([1.0, 0.0], "m@1", None, None, "missing"),
        ([], "m@1", [1.0, 0.0], "m@1", "missing"),
        ([1.0, 0.0], "", [1.0, 0.0], "", "missing"),
        ([1.0, 0.0], "m@1", [1.0, 0.0], "   ", "missing"),
        ([float("nan"), 0.0], "m@1", [1.0, 0.0], "m@1", "missing"),
        ([True, 0.0], "m@1", [1.0, 0.0], "m@1", "missing"),
        ([1.0, 0.0], "m@1", [1.0, 0.0], "m@2", "model_mismatch"),
        ([1.0, 0.0], "m@1", [1.0, 0.0, 0.0], "m@1", "dimension_mismatch"),
    ],
)
def test_code_embedding_missing_and_mismatch_degrade_cleanly(
    cand_vec: list | None,
    cand_model: str | None,
    ref_vec: list | None,
    ref_model: str | None,
    expected_status: str,
) -> None:
    reference = _row(
        agent_id=1,
        miner="reference-miner",
        first_seen=_NOW,
        sha256="a" * 64,
        content=_fp({f"a{i:015x}" for i in range(12)}),
        code_embedding=ref_vec,
        code_embed_model=ref_model,
    )
    candidate = _row(
        agent_id=2,
        miner="candidate-miner",
        first_seen=_NOW + timedelta(seconds=1),
        sha256="b" * 64,
        content=_fp({f"b{i:015x}" for i in range(12)}),
        size=500_001,
        code_embedding=cand_vec,
        code_embed_model=cand_model,
    )

    result = compare_anti_copy_pair(candidate=candidate, reference=reference)

    assert result.triggered is False
    assert result.current_decision == "clear"
    assert result.code_embedding is not None
    assert result.code_embedding.status == expected_status
    assert result.code_embedding.applicable is False
    assert result.code_embedding.cosine is None
    assert result.code_embedding.decision_role == "advisory"
