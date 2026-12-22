"""Read-only aggregate adapter for one anti-copy candidate/reference pair.

The durable ATH review API calls :func:`compare_anti_copy_pair` after loading two
ledger rows. The adapter delegates the decision to the score-path gate and emits
only bounded aggregate evidence, public algorithm provenance, and each side's
label-only language inventory. It never returns hashes, sketches, source, paths,
artifact locations, or credentials, and it has no database or storage dependency.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

from ditto.api_server.embedding import cosine as embedding_cosine
from ditto.api_server.fingerprint import (
    _FP_VERSION,
    _LINE_VERSION,
    _NSH_VERSION,
    _PROMPT_VERSION,
    content_similarity,
    reference_corpus_provenance,
)
from ditto.api_server.scoring_gate import (
    _DEFAULT_CONTAINMENT_TOL,
    _DEFAULT_JACCARD_TOL,
    _DEFAULT_LINE_CONTAINMENT_TOL,
    _DEFAULT_LINE_JACCARD_TOL,
    _DEFAULT_STRUCTURAL_CONTAINMENT_TOL,
    _DEFAULT_STRUCTURAL_JACCARD_TOL,
    _PROMPT_ADVISORY_TOL,
    _copy_residual_is_padded,
    _fingerprint_versions_incompatible,
    _line_strength,
    _utc,
    evaluate_duplicate_signals,
)
from ditto.api_server.source_languages import stored_language_inventory
from ditto.db.queries.scores import LedgerRow

ANTI_COPY_ALGORITHM_VERSION = "reference-aware-v2"


@dataclass(frozen=True)
class SimilarityEvidence:
    """Wire-safe aggregate evidence for one fingerprint channel."""

    candidate_version: int | str | None
    reference_version: int | str | None
    compatible: bool
    applicable: bool
    candidate_cardinality: int | None
    reference_cardinality: int | None
    jaccard: float | None
    containment: float | None
    above_threshold: bool
    decision_role: str


@dataclass(frozen=True)
class CodeEmbeddingEvidence:
    """Wire-safe advisory cosine similarity for one pair's code embeddings."""

    status: Literal["available", "missing", "model_mismatch", "dimension_mismatch"]
    candidate_model: str | None
    reference_model: str | None
    applicable: bool
    cosine: float | None
    decision_role: str


@dataclass(frozen=True)
class AntiCopyComparison:
    """Wire-ready, aggregate-only result of a pure pair comparison."""

    availability: str
    bulk_eligible: bool
    algorithm_version: str
    lexical_fingerprint_version: int
    line_fingerprint_version: str
    normalized_source_fingerprint_version: str
    prompt_fingerprint_version: str
    canonical_reference_revision: str
    reference_corpus_id: str
    reference_exclusion_mode: str
    miner_exclusion_mode: str
    same_miner_excluded: bool
    chronology_direction: str
    chronology_eligible: bool
    exact_byte_match: bool
    normalized_source_match: bool
    lexical: SimilarityEvidence
    line: SimilarityEvidence
    structural: SimilarityEvidence
    prompt: SimilarityEvidence
    triggered: bool
    triggered_signal: str | None
    current_decision: str
    # Private language inventory of each side's fingerprinted members: counts by
    # fixed language label, never paths or content. ``None`` when the row was
    # fingerprinted before the inventory existed. Provenance only; it does not
    # feed ``triggered`` or ``current_decision``.
    candidate_languages: dict[str, Any] | None = None
    reference_languages: dict[str, Any] | None = None
    # Advisory code-embedding similarity when both rows carry same-model,
    # equal-length vectors. Never feeds ``triggered``, ``current_decision``, or
    # ``bulk_eligible``.
    code_embedding: CodeEmbeddingEvidence | None = None

    def to_wire(self) -> dict[str, Any]:
        """Return JSON-ready primitives without any submitted fingerprint data."""
        return asdict(self)


def _cardinality(fingerprint: dict | None) -> int | None:
    if not fingerprint or "card" not in fingerprint:
        return None
    try:
        return max(0, min(int(fingerprint["card"]), 500_000))
    except (TypeError, ValueError):
        return None


def _similarity(
    candidate: dict | None,
    reference: dict | None,
    *,
    jaccard_threshold: float,
    containment_threshold: float,
    decision_role: str,
) -> SimilarityEvidence:
    compatible = bool(
        candidate
        and reference
        and not _fingerprint_versions_incompatible(candidate, reference)
    )
    applicable = bool(
        compatible
        and candidate is not None
        and reference is not None
        and candidate.get("m")
        and reference.get("m")
    )
    jaccard, containment = content_similarity(candidate, reference)
    return SimilarityEvidence(
        candidate_version=candidate.get("v") if candidate else None,
        reference_version=reference.get("v") if reference else None,
        compatible=compatible,
        applicable=applicable,
        candidate_cardinality=_cardinality(candidate),
        reference_cardinality=_cardinality(reference),
        jaccard=round(max(0.0, min(jaccard, 1.0)), 6) if applicable else None,
        containment=(round(max(0.0, min(containment, 1.0)), 6) if applicable else None),
        above_threshold=bool(
            applicable
            and (jaccard >= jaccard_threshold or containment >= containment_threshold)
        ),
        decision_role=decision_role,
    )


def _clean_model_tag(model: str | None) -> str | None:
    if not isinstance(model, str):
        return None
    stripped = model.strip()
    return stripped or None


def _clean_embedding_vector(vector: list[Any] | None) -> list[float] | None:
    if not isinstance(vector, list) or not vector:
        return None
    cleaned: list[float] = []
    for item in vector:
        if isinstance(item, bool) or not isinstance(item, int | float):
            return None
        val = float(item)
        if not math.isfinite(val):
            return None
        cleaned.append(val)
    return cleaned


def _code_embedding_similarity(
    candidate: LedgerRow, reference: LedgerRow
) -> CodeEmbeddingEvidence:
    """Compute advisory code-embedding cosine without ever throwing or holding."""
    candidate_model = _clean_model_tag(candidate.code_embed_model)
    reference_model = _clean_model_tag(reference.code_embed_model)
    candidate_vec = _clean_embedding_vector(candidate.code_embedding)
    reference_vec = _clean_embedding_vector(reference.code_embedding)
    if (
        candidate_vec is None
        or reference_vec is None
        or candidate_model is None
        or reference_model is None
    ):
        return CodeEmbeddingEvidence(
            status="missing",
            candidate_model=candidate_model,
            reference_model=reference_model,
            applicable=False,
            cosine=None,
            decision_role="advisory",
        )
    if candidate_model != reference_model:
        return CodeEmbeddingEvidence(
            status="model_mismatch",
            candidate_model=candidate_model,
            reference_model=reference_model,
            applicable=False,
            cosine=None,
            decision_role="advisory",
        )
    if len(candidate_vec) != len(reference_vec):
        return CodeEmbeddingEvidence(
            status="dimension_mismatch",
            candidate_model=candidate_model,
            reference_model=reference_model,
            applicable=False,
            cosine=None,
            decision_role="advisory",
        )
    score = embedding_cosine(candidate_vec, reference_vec)
    if not math.isfinite(score):
        return CodeEmbeddingEvidence(
            status="missing",
            candidate_model=candidate_model,
            reference_model=reference_model,
            applicable=False,
            cosine=None,
            decision_role="advisory",
        )
    return CodeEmbeddingEvidence(
        status="available",
        candidate_model=candidate_model,
        reference_model=reference_model,
        applicable=True,
        cosine=round(max(-1.0, min(score, 1.0)), 6),
        decision_role="advisory",
    )


def _chronology(candidate: LedgerRow, reference: LedgerRow) -> tuple[str, bool]:
    candidate_time = _utc(candidate.first_seen)
    reference_time = _utc(reference.first_seen)
    if reference_time < candidate_time:
        return ("reference_earlier", True)
    if reference_time > candidate_time:
        return ("candidate_earlier", False)
    if reference.agent_id.int < candidate.agent_id.int:
        return ("equal_time_reference_uuid_first", True)
    if reference.agent_id.int > candidate.agent_id.int:
        return ("equal_time_candidate_uuid_first", False)
    return ("same_submission", False)


def _decision_fields(held: bool, reason: str | None) -> tuple[str | None, str]:
    if not held:
        return (None, "clear")
    if reason and reason.startswith("anti-copy comparison inconclusive"):
        return ("incompatible_fingerprint", "inconclusive_review")
    if reason and reason.startswith("exact sha256"):
        return ("exact_byte", "hold")
    if reason and reason.startswith("normalized-source"):
        return ("normalized_source", "hold")
    if reason and reason.startswith("content near-duplicate"):
        return ("lexical", "hold")
    if reason and reason.startswith("near-duplicate"):
        return ("size_fallback", "hold")
    return ("other", "hold")


def compare_anti_copy_pair(
    *, candidate: LedgerRow, reference: LedgerRow
) -> AntiCopyComparison:
    """Recompute the authoritative aggregate decision for one candidate pair.

    This function is pure and read-only. The reference row is passed as the sole
    eligible row to :func:`evaluate_duplicate_signals`, so decision precedence,
    chronology, same-miner exclusion, thresholds, and fallback behavior remain
    identical to the score-write path.

    **One deliberate scope difference.** The score path also withdraws a fired
    signal when the candidate had no opportunity to copy the reference — the
    content was already published by the subnet, or it predates the reference in
    the candidate's own lineage (see
    :class:`~ditto.api_server.scoring_gate.NoCopyOpportunity`). That test is not
    a property of the pair: it needs the published-release set and the owner's
    other generations, neither of which a two-row comparison can see without the
    database dependency this adapter exists to avoid. So a pair the score path
    would withdraw still reports ``triggered=True`` here, and consequently is
    never ``bulk_eligible`` — it waits for a person instead of being cleared in
    bulk. That is the safe direction: the adapter answers "do these two
    artifacts match", and matching is exactly what it still says.
    """
    direction, chronology_eligible = _chronology(candidate, reference)
    same_miner = candidate.miner_hotkey == reference.miner_hotkey or bool(
        candidate.miner_coldkey is not None
        and candidate.miner_coldkey == reference.miner_coldkey
    )
    decision = evaluate_duplicate_signals(
        agent_id=candidate.agent_id,
        miner_hotkey=candidate.miner_hotkey,
        miner_coldkey=candidate.miner_coldkey,
        submitted_at=candidate.first_seen,
        sha256=candidate.sha256,
        composite=candidate.composite,
        size_bytes=candidate.size_bytes,
        eligible=(reference,),
        normalized_source_hash=candidate.normalized_source_hash,
        content_fingerprint=candidate.content_fingerprint,
        structural_fingerprint=candidate.structural_fingerprint,
        prompt_fingerprint=candidate.prompt_fingerprint,
    )
    signal, current_decision = _decision_fields(decision.held, decision.reason)
    if same_miner:
        current_decision = "excluded"
        signal = "same_miner"

    provenance = reference_corpus_provenance()
    lexical = _similarity(
        candidate.content_fingerprint,
        reference.content_fingerprint,
        jaccard_threshold=_DEFAULT_JACCARD_TOL,
        containment_threshold=_DEFAULT_CONTAINMENT_TOL,
        decision_role="trigger",
    )
    # Containment only triggers in the padding direction, exactly as the gate
    # reads it; a small candidate inside a large reference is not a trigger.
    lexical = replace(
        lexical,
        above_threshold=lexical.applicable
        and (
            (lexical.jaccard or 0.0) >= _DEFAULT_JACCARD_TOL
            or (
                (lexical.containment or 0.0) >= _DEFAULT_CONTAINMENT_TOL
                and _copy_residual_is_padded(
                    candidate.content_fingerprint, reference.content_fingerprint
                )
            )
        ),
    )
    # The line sub-sketch triggers the copy rule beside the window channel, so
    # a module-split copy reads as "line above threshold", not as a lexical
    # miss that somehow held.
    line = _similarity(
        (candidate.content_fingerprint or {}).get("lines"),
        (reference.content_fingerprint or {}).get("lines"),
        jaccard_threshold=_DEFAULT_LINE_JACCARD_TOL,
        containment_threshold=_DEFAULT_LINE_CONTAINMENT_TOL,
        decision_role="trigger",
    )
    line = replace(
        line,
        above_threshold=line.applicable
        and _line_strength(candidate.content_fingerprint, reference.content_fingerprint)
        >= 1.0,
    )
    structural = _similarity(
        candidate.structural_fingerprint,
        reference.structural_fingerprint,
        jaccard_threshold=_DEFAULT_STRUCTURAL_JACCARD_TOL,
        containment_threshold=_DEFAULT_STRUCTURAL_CONTAINMENT_TOL,
        decision_role="advisory",
    )
    prompt = _similarity(
        candidate.prompt_fingerprint,
        reference.prompt_fingerprint,
        jaccard_threshold=_PROMPT_ADVISORY_TOL,
        containment_threshold=_PROMPT_ADVISORY_TOL,
        decision_role="advisory",
    )
    code_embedding = _code_embedding_similarity(candidate, reference)
    canonical_lexical_pair = bool(
        lexical.compatible
        and candidate.content_fingerprint
        and reference.content_fingerprint
        and candidate.content_fingerprint.get("v") == _FP_VERSION
        and reference.content_fingerprint.get("v") == _FP_VERSION
        and candidate.content_fingerprint.get("corpus") == provenance["corpus_id"]
        and reference.content_fingerprint.get("corpus") == provenance["corpus_id"]
        and "m" in candidate.content_fingerprint
        and "m" in reference.content_fingerprint
        and lexical.candidate_cardinality is not None
        and lexical.reference_cardinality is not None
    )
    return AntiCopyComparison(
        availability="available",
        bulk_eligible=bool(
            current_decision == "clear"
            and chronology_eligible
            and not same_miner
            and canonical_lexical_pair
        ),
        algorithm_version=ANTI_COPY_ALGORITHM_VERSION,
        lexical_fingerprint_version=_FP_VERSION,
        line_fingerprint_version=_LINE_VERSION,
        normalized_source_fingerprint_version=f"nsh{_NSH_VERSION}",
        prompt_fingerprint_version=_PROMPT_VERSION,
        canonical_reference_revision=provenance["revision"],
        reference_corpus_id=provenance["corpus_id"],
        reference_exclusion_mode=provenance["exclusion_mode"],
        miner_exclusion_mode="same-payment-coldkey-excluded-hotkey-fallback",
        same_miner_excluded=same_miner,
        chronology_direction=direction,
        chronology_eligible=chronology_eligible and not same_miner,
        exact_byte_match=(not same_miner and candidate.sha256 == reference.sha256),
        normalized_source_match=bool(
            not same_miner
            and chronology_eligible
            and candidate.normalized_source_hash is not None
            and candidate.normalized_source_hash == reference.normalized_source_hash
        ),
        lexical=lexical,
        line=line,
        structural=structural,
        prompt=prompt,
        triggered=decision.held,
        triggered_signal=signal,
        current_decision=current_decision,
        candidate_languages=stored_language_inventory(candidate.content_fingerprint),
        reference_languages=stored_language_inventory(reference.content_fingerprint),
        code_embedding=code_embedding,
    )
