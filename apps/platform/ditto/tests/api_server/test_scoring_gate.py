"""Unit tests for the pure anti-copy gate :mod:`ditto.api_server.scoring_gate`."""

from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.fingerprint import (
    _FP_VERSION,
    _LINE_VERSION,
    _MINHASH_K,
    _PROMPT_VERSION,
    content_similarity,
    reference_corpus_provenance,
)
from ditto.api_server.scoring_gate import (
    PARTIAL_HOLDS_ENABLED,
    PublicSourceRelease,
    ReviewDecision,
)
from ditto.api_server.scoring_gate import (
    evaluate_duplicate_signals as _evaluate_duplicate_signals,
)
from ditto.db.queries.scores import LedgerRow, OwnerHistoryRow

_FIRST_SEEN = datetime(2026, 6, 8, 12, 0, 0, tzinfo=UTC)
_CHALLENGER_SEEN = _FIRST_SEEN + timedelta(hours=1)


def evaluate_duplicate_signals(**kwargs):
    """Keep ordinary fixtures chronological; tests may override for edge cases."""
    kwargs.setdefault("submitted_at", _CHALLENGER_SEEN)
    return _evaluate_duplicate_signals(**kwargs)


def _sk(shingles: set[str], *, k: int = _MINHASH_K) -> dict:
    """Build a fingerprint sketch from a set of shingle hashes.

    The sets here are far smaller than the bottom-k budget, so the sketch is the
    whole set and :func:`content_similarity` computes Jaccard/containment exactly —
    letting these gate tests assert on precise thresholds. Pass ``k`` at least
    the union size when a fixture must stay exact above ``_MINHASH_K``.
    """
    return {
        "v": _FP_VERSION,
        "k": k,
        "card": len(shingles),
        "m": sorted(shingles)[:k],
    }


_LSK_TAGS = itertools.count()


def _lsk(shingles: set[str], *, k: int = _MINHASH_K) -> dict:
    """A fingerprint whose window channel is unique and ``lines`` carries ``shingles``.

    Models a module-split refactor: every 4-line window differs, every line
    survives. The window sketch uses a per-call prefix so two calls never
    overlap there.
    """
    tag = next(_LSK_TAGS)
    window = _sk({f"w{tag:07x}{i:08x}" for i in range(40)})
    return {
        **window,
        "lines": {
            "v": _LINE_VERSION,
            "k": k,
            "card": len(shingles),
            "m": sorted(shingles)[:k],
        },
    }


def _psk(shingles: set[str]) -> dict:
    """Build an prompt sketch (version ``"p1"``) from a set of shingle hashes."""
    return {
        "v": _PROMPT_VERSION,
        "k": _MINHASH_K,
        "card": len(shingles),
        "m": sorted(shingles)[:_MINHASH_K],
    }


def _entry(
    *,
    composite: float,
    miner: str = "5Incumbent",
    sha256: str = "aa" * 32,
    size_bytes: int | None = 524288,
    content_fingerprint: dict | None = None,
    structural_fingerprint: dict | None = None,
    normalized_source_hash: str | None = None,
    prompt_fingerprint: dict | None = None,
    first_seen: datetime = _FIRST_SEEN,
    agent_id: UUID | None = None,
    coldkey: str | None = None,
) -> LedgerRow:
    return LedgerRow(
        miner_hotkey=miner,
        agent_id=agent_id or uuid4(),
        composite=composite,
        tool_mean=composite,
        memory_mean=composite,
        first_seen=first_seen,
        sha256=sha256,
        size_bytes=size_bytes,
        run_id="run_1",
        seed=42,
        validator_hotkey="5Validator",
        signature="ab" * 64,
        status=AgentStatus.SCORED,
        miner_coldkey=coldkey,
        content_fingerprint=content_fingerprint,
        structural_fingerprint=structural_fingerprint,
        normalized_source_hash=normalized_source_hash,
        prompt_fingerprint=prompt_fingerprint,
    )


class TestEvaluateAntidup:
    def test_exact_sha256_copy_is_held(self) -> None:
        incumbent = _entry(composite=0.70, sha256="cc" * 32, size_bytes=500000)
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="cc" * 32,  # byte-identical resubmission
            composite=0.70,
            size_bytes=500000,
            eligible=[incumbent],
        )
        assert decision.held is True
        assert decision.duplicate_of == incumbent.agent_id
        assert "sha256" in (decision.reason or "")

    def test_same_coldkey_across_hotkeys_is_lineage_not_copy(self) -> None:
        incumbent = _entry(
            composite=0.70,
            miner="5OldHotkey",
            coldkey="5SharedColdkey",
            sha256="cc" * 32,
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5NewHotkey",
            miner_coldkey="5SharedColdkey",
            sha256="cc" * 32,
            composite=0.70,
            size_bytes=incumbent.size_bytes,
            eligible=[incumbent],
        )

        assert decision.held is False

    def test_exact_repack_normalized_hash_is_held(self) -> None:
        # Different bytes (sha256) but the same canonicalized source: a reformat /
        # re-comment / file-reorder repack. Held on the hash equality alone, with
        # no score proximity (a distant score must not save it).
        incumbent = _entry(
            composite=0.60,
            sha256="cc" * 32,
            normalized_source_hash="ns" * 32,
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="dd" * 32,  # repackaged bytes differ
            composite=0.95,  # far from incumbent — proximity is irrelevant here
            size_bytes=999999,
            normalized_source_hash="ns" * 32,
            eligible=[incumbent],
        )
        assert decision.held is True
        assert decision.duplicate_of == incumbent.agent_id
        assert "repack" in (decision.reason or "")

    def test_later_upload_cannot_be_attributed_as_original(self) -> None:
        later = _entry(
            composite=0.60,
            normalized_source_hash="ns" * 32,
            first_seen=_CHALLENGER_SEEN + timedelta(hours=1),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Earlier",
            submitted_at=_CHALLENGER_SEEN,
            sha256="dd" * 32,
            composite=0.60,
            size_bytes=524288,
            normalized_source_hash="ns" * 32,
            eligible=[later],
        )
        assert decision.held is False

    def test_equal_timestamp_uses_agent_id_as_tie_break(self) -> None:
        earlier_id = uuid4()
        later_id = uuid4()
        if earlier_id.int > later_id.int:
            earlier_id, later_id = later_id, earlier_id
        original = _entry(
            composite=0.60,
            normalized_source_hash="ns" * 32,
            first_seen=_FIRST_SEEN,
            agent_id=earlier_id,
        )
        decision = evaluate_duplicate_signals(
            agent_id=later_id,
            miner_hotkey="5Later",
            submitted_at=_FIRST_SEEN,
            sha256="dd" * 32,
            composite=0.60,
            size_bytes=524288,
            normalized_source_hash="ns" * 32,
            eligible=[original],
        )
        assert decision.held is True
        assert decision.duplicate_of == earlier_id

    def test_oldest_matching_submission_is_attributed_as_original(self) -> None:
        oldest = _entry(
            composite=0.60,
            normalized_source_hash="ns" * 32,
            first_seen=_FIRST_SEEN,
        )
        newer = _entry(
            composite=0.60,
            normalized_source_hash="ns" * 32,
            first_seen=_FIRST_SEEN + timedelta(minutes=30),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Latest",
            submitted_at=_CHALLENGER_SEEN,
            sha256="dd" * 32,
            composite=0.60,
            size_bytes=524288,
            normalized_source_hash="ns" * 32,
            eligible=[newer, oldest],
        )
        assert decision.held is True
        assert decision.duplicate_of == oldest.agent_id

    def test_null_normalized_hash_never_matches(self) -> None:
        # An incumbent with no stored hash (uploaded before the normalized-source hash /
        # unreadable
        # tarball) must not match a challenger that also lacks one — null is
        # "no repack match", never a hit against null.
        incumbent = _entry(
            composite=0.60, sha256="cc" * 32, normalized_source_hash=None
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Challenger",
            sha256="dd" * 32,
            composite=0.85,
            size_bytes=700000,
            normalized_source_hash=None,
            eligible=[incumbent],
        )
        assert decision.held is False

    def test_near_dup_from_other_miner_is_held(self) -> None:
        incumbent = _entry(composite=0.80, sha256="aa" * 32, size_bytes=500000)
        # Another miner, different bytes, near-identical size + score.
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=500100,
            eligible=[incumbent],
        )
        assert decision.held is True
        assert decision.duplicate_of == incumbent.agent_id
        assert "near-duplicate" in (decision.reason or "")

    def test_distant_score_not_held(self) -> None:
        incumbent = _entry(composite=0.80, sha256="aa" * 32, size_bytes=500000)
        # Similar size but score gap > tol => not a near-dup.
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Challenger",
            sha256="bb" * 32,
            composite=0.75,
            size_bytes=500050,
            eligible=[incumbent],
        )
        assert decision.held is False

    def test_copy_not_masked_by_unrelated_midscorer(self) -> None:
        # A genuine unrelated agent scoring between the copied agent and the copy
        # must not let the copy escape the gate (the false-negative A2).
        original = _entry(
            composite=0.80, miner="5Orig", sha256="aa" * 32, size_bytes=500000
        )
        midscorer = _entry(
            composite=0.804, miner="5Mid", sha256="dd" * 32, size_bytes=900000
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=500050,  # matches the original's size, not the midscorer's
            eligible=[midscorer, original],
        )
        assert decision.held is True
        assert decision.duplicate_of == original.agent_id

    def test_content_dup_held_when_size_drifts(self) -> None:
        # A reformatted/locally-edited copy whose byte size moved past the size
        # tolerance, but whose shingle sketch is all but identical.
        shared = {f"{i:016x}" for i in range(20)}
        incumbent = _entry(
            composite=0.80,
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(shared),
        )
        # 19 of 20 shingles shared (Jaccard 19/21 = 0.905 >= 0.75) and the tarball
        # size drifted 100 KiB past the size rule.
        copy_fp = _sk({f"{i:016x}" for i in range(19)} | {"ff" * 8})
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=600000,  # well past the 8 KiB size tolerance
            content_fingerprint=copy_fp,
            eligible=[incumbent],
        )
        assert decision.held is True
        assert decision.duplicate_of == incumbent.agent_id
        assert "content near-duplicate" in (decision.reason or "")

    def test_padding_held_by_containment(self) -> None:
        # A verbatim copy padded with junk files dilutes Jaccard below the tol but
        # stays fully contained => the containment arm of rule 2 holds it.
        # Candidate is 3x the original (20 + 40), well above the 1.15 padding
        # ratio; Jaccard 20/60 = 0.333 stays under 0.75 so containment is the
        # arm that fires.
        shared = {f"{i:016x}" for i in range(20)}
        incumbent = _entry(
            composite=0.80,
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(shared),
        )
        padded = _sk(shared | {f"pad{i:013x}" for i in range(40)})  # jaccard 20/60
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=900000,
            content_fingerprint=padded,
            eligible=[incumbent],
        )
        assert decision.held is True
        assert "containment" in (decision.reason or "")

    def test_lucky_cursor_tiny_residual_containment_is_not_held(self) -> None:
        """Containment without a size direction held coincidental floor residuals.

        Production 2026-08-21: lucky v2 ``5addb1b0`` and cursor-miner-v1
        ``4904c032`` vs kaelith-ditto-miner v6 sat at Jaccard 0.004 and
        containment 1.000. An 8-shingle residual fully contained in a
        ~2000-shingle residual is Jaccard ≈ 8/2000 = 0.004 — coincidence at
        the cardinality floor, not a padded copy. The candidate is the
        *smaller* side, so the padding-ratio guard must refuse a
        containment-only hold. Jaccard stays well under 0.75.
        """
        kaelith = {f"{i:016x}" for i in range(2000)}
        lucky = {f"{i:016x}" for i in range(8)}
        k = 2048
        incumbent = _entry(
            composite=0.80,
            miner="5Kaelith",
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(kaelith, k=k),
        )
        candidate_fp = _sk(lucky, k=k)
        jaccard, containment = content_similarity(
            candidate_fp, incumbent.content_fingerprint
        )
        assert 0.003 <= jaccard <= 0.05
        assert containment == 1.0
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Lucky",
            sha256="bb" * 32,
            composite=0.25,
            size_bytes=120000,
            content_fingerprint=candidate_fp,
            eligible=[incumbent],
        )
        assert decision.held is False

    def test_containment_is_silent_when_copy_cards_are_missing(self) -> None:
        """No ``card`` means the subset direction cannot be established.

        Same pair as the padded-copy test — containment is a full 1.0 — but
        with the matched sketch's cardinality missing, so the rule cannot tell
        a padded copy from a tiny residual sitting inside a large one. Jaccard
        (0.333) still had its say and is under the bar.
        """
        shared = {f"{i:016x}" for i in range(20)}
        uncounted = _sk(shared)
        del uncounted["card"]
        incumbent = _entry(
            composite=0.80,
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=uncounted,
        )
        padded = _sk(shared | {f"pad{i:013x}" for i in range(40)})
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=900000,
            content_fingerprint=padded,
            eligible=[incumbent],
        )
        assert decision.held is False

    def test_structural_match_alone_never_holds(self) -> None:
        # The structural (AST) sketch is whole-crate — astfp performs no
        # reference subtraction — so it saturates between independent
        # starter-kit derivatives exactly like the pre-reference lexical
        # channel did (12 of the 66 audited holds sit at/above its
        # thresholds). Until dittobench ships reference-aware structural
        # sketches it corroborates, never triggers.
        struct = {f"{i:016x}" for i in range(30)}
        incumbent = _entry(
            composite=0.80,
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=_sk({f"lex{i:013x}" for i in range(30)}),
            structural_fingerprint=_sk(struct),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=700000,
            content_fingerprint=_sk({f"other{i:011x}" for i in range(30)}),
            structural_fingerprint=_sk(struct),
            eligible=[incumbent],
        )
        assert decision.held is False

    def test_below_floor_lexical_does_not_fall_through_to_structural(self) -> None:
        # THE audited-corpus regression: a near-pristine kit edit gets a
        # versioned EMPTY lexical sketch (residual below the cardinality
        # floor), which matches nothing — it must not fall through to the
        # saturated whole-crate structural channel and be re-held there.
        struct = {f"{i:016x}" for i in range(30)}
        incumbent = _entry(
            composite=0.80,
            sha256="aa" * 32,
            size_bytes=524288,
            content_fingerprint=_sk(set()),
            structural_fingerprint=_sk(struct),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Challenger",
            sha256="bb" * 32,
            composite=0.801,
            size_bytes=524289,
            content_fingerprint=_sk(set()),
            structural_fingerprint=_sk(struct),
            eligible=[incumbent],
        )
        assert decision.held is False

    def test_structural_overlap_annotates_lexical_hold(self) -> None:
        # When the lexical channel fires, high structural overlap with the
        # matched agent is appended to the audit reason as corroboration.
        lex = {f"lex{i:013x}" for i in range(30)}
        struct = {f"{i:016x}" for i in range(30)}
        incumbent = _entry(
            composite=0.80,
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(lex),
            structural_fingerprint=_sk(struct),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=700000,
            content_fingerprint=_sk(lex),
            structural_fingerprint=_sk(struct),
            eligible=[incumbent],
        )
        assert decision.held is True
        assert "content near-duplicate" in (decision.reason or "")
        assert "structural jaccard" in (decision.reason or "")

    def test_distinct_content_not_held_despite_close_score(self) -> None:
        # Two independent harnesses that only share reference scaffolding: close
        # score but low fingerprint overlap (5 of 30) => a genuine competitor.
        incumbent = _entry(
            composite=0.80,
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=_sk({f"{i:016x}" for i in range(20)}),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Challenger",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=900000,  # different size, so the size rule can't fire either
            content_fingerprint=_sk(
                {f"{i:016x}" for i in range(5)} | {f"x{i:015x}" for i in range(15)}
            ),
            eligible=[incumbent],
        )
        assert decision.held is False

    def test_dittotop_v0_incident(self) -> None:
        """The bench_version 7 copy the old 0.03 score window let through.

        Production, 2026-07-25. ``ditto-v7`` (composite 0.914322, uploaded
        12:26:49Z) and ``dittoTop-v0`` (composite 0.837497, uploaded 13:16:51Z,
        another miner) were **normalized-identical**: 15 of 15 files matched once
        comments and whitespace were canonicalized. dittoTop-v0 was never held,
        because the 0.076825 composite gap fell outside the 0.03 proximity window
        — while ``cliM@X-v1`` (delta 0.0277) and ``dittoLife-v1`` (delta 0.0199),
        both *less* similar, were held. Per-agent composite_stderr across these
        four agents ran 0.016–0.020, so identical code drifts roughly 2.5x wider
        than the window assumed; detection probability was inversely related to
        how lucky the copy's re-roll was.

        Fingerprints here are identical (Jaccard 1.0), matching the production
        evidence for the pairs that *were* held.
        """
        shared = _sk({f"{i:016x}" for i in range(40)})
        ditto_v7 = _entry(
            composite=0.914322,
            miner="5Fszh8YAWYdLms139nij2QHaJVMm5EjJ2mjwvjBwDkCekSdo",
            sha256="aa" * 32,
            size_bytes=524288,
            content_fingerprint=shared,
            first_seen=datetime(2026, 7, 25, 12, 26, 49, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5F7hzMMVJhaBtWg4hHsN5g8MqbCciKr9pqK9TCqvyyGmRLw3",
            submitted_at=datetime(2026, 7, 25, 13, 16, 51, tzinfo=UTC),
            sha256="bb" * 32,
            composite=0.837497,
            # Repacked, so neither the sha256 nor the archive size matches.
            size_bytes=524288 + 64 * 1024,
            content_fingerprint=shared,
            eligible=[ditto_v7],
        )
        assert decision.held is True
        assert decision.duplicate_of == ditto_v7.agent_id
        assert "content near-duplicate" in (decision.reason or "")
        # 0.0768: wider than the retired 0.03 window and than any window a
        # 0.016-0.020 stderr would justify.
        assert "composite delta 0.0768" in (decision.reason or "")

    def test_same_miner_content_dup_not_held(self) -> None:
        # A miner iterating on their own harness shares content with themselves —
        # never a copier, so the content rule must skip same-miner entries.
        shared = _sk({f"{i:016x}" for i in range(20)})
        incumbent = _entry(
            composite=0.80, miner="5Mine", sha256="aa" * 32, content_fingerprint=shared
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Mine",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=600000,
            content_fingerprint=shared,
            eligible=[incumbent],
        )
        assert decision.held is False

    def test_reference_only_fingerprint_disables_size_fallback(self) -> None:
        # v2 records a versioned empty sketch when a valid artifact contains too
        # little miner-authored residual after reference subtraction. That is a
        # negative moderation signal, not a missing legacy fingerprint.
        reference_only = {"v": 2, "k": 256, "card": 0, "m": []}
        incumbent = _entry(
            composite=0.80,
            size_bytes=500000,
            content_fingerprint=reference_only,
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            submitted_at=_CHALLENGER_SEEN,
            miner_hotkey="5Challenger",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=500100,
            content_fingerprint=reference_only,
            eligible=[incumbent],
        )
        assert decision.held is False

    def test_cross_version_comparison_routes_current_row_to_review(self) -> None:
        shared = {f"{i:016x}" for i in range(30)}
        legacy = _sk(shared)
        legacy["v"] = 1
        incumbent = _entry(
            composite=0.80,
            size_bytes=500000,
            content_fingerprint=legacy,
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            submitted_at=_CHALLENGER_SEEN,
            miner_hotkey="5Challenger",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=500100,
            content_fingerprint=_sk(shared),
            eligible=[incumbent],
        )
        assert decision.held is True
        assert decision.duplicate_of == incumbent.agent_id
        assert "comparison inconclusive" in (decision.reason or "")
        assert "lexical" in (decision.reason or "")

    @pytest.mark.parametrize("stale_side", ["reference", "candidate", "both"])
    def test_reference_refresh_does_not_hide_a_copy(self, stale_side: str) -> None:
        # From 2026-11-11 to 2026-12-27 such a pair was skipped without a record.
        shared = {f"{i:016x}" for i in range(30)}
        current = reference_corpus_provenance()["corpus_id"]
        reference_fp = _sk(shared)
        candidate_fp = _sk(shared)
        reference_fp["corpus"] = current if stale_side == "candidate" else "older"
        candidate_fp["corpus"] = current if stale_side == "reference" else "oldest"
        incumbent = _entry(composite=0.80, content_fingerprint=reference_fp)

        def decide(fingerprint: dict) -> ReviewDecision:
            return evaluate_duplicate_signals(
                agent_id=uuid4(),
                submitted_at=_CHALLENGER_SEEN,
                miner_hotkey="5Independent",
                sha256="bb" * 32,
                composite=0.805,
                size_bytes=500100,
                content_fingerprint=fingerprint,
                eligible=[incumbent],
            )

        decision = decide(candidate_fp)
        assert decision.held is True
        assert decision.duplicate_of == incumbent.agent_id
        assert "content near-duplicate" in (decision.reason or "")
        # A corpus mismatch is still not evidence by itself.
        distinct = _sk({f"{i:016x}" for i in range(100, 130)})
        distinct["corpus"] = candidate_fp["corpus"]
        assert decide(distinct).held is False

    @pytest.mark.parametrize("alibi", ["public_release", "self_lineage"])
    def test_an_alibi_on_an_older_corpus_still_excuses_the_match(
        self, alibi: str
    ) -> None:
        # Eight agents were held by mistake in November because the released
        # source that explained the match was on the previous corpus.
        shared = {f"{i:016x}" for i in range(30)}
        current = reference_corpus_provenance()["corpus_id"]
        fresh = {**_sk(shared), "corpus": current}
        excuse = _entry(
            miner="5Published" if alibi == "public_release" else "5Challenger",
            composite=0.5,
            content_fingerprint={**_sk(shared), "corpus": "older"},
            first_seen=_FIRST_SEEN - timedelta(days=2),
        )
        incumbent = _entry(composite=0.80, content_fingerprint=fresh)
        released = alibi == "public_release"

        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            submitted_at=_CHALLENGER_SEEN,
            miner_hotkey="5Challenger",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=None,
            content_fingerprint=fresh,
            eligible=[incumbent],
            eligible_history=[] if released else [excuse],
            public_release_candidates=[excuse] if released else [],
            public_source_releases=[
                PublicSourceRelease(agent_id=excuse.agent_id, available_at=_FIRST_SEEN)
            ]
            if released
            else [],
        )

        assert decision.held is False
        assert decision.no_copy_opportunity is not None
        assert decision.no_copy_opportunity.kind == alibi
        assert decision.no_copy_opportunity.source_agent_id == excuse.agent_id

    @pytest.mark.parametrize("excused", [True, False])
    def test_a_repack_match_is_excused_by_the_same_source_on_an_older_corpus(
        self, excused: bool
    ) -> None:
        shared = {f"{i:016x}" for i in range(30)}
        current = reference_corpus_provenance()["corpus_id"]

        def fingerprint(corpus: str, values: set[str]) -> dict:
            lines = {**_sk(values), "v": "l1", "corpus": corpus}
            return {**_sk(values), "corpus": corpus, "lines": lines}

        published = _entry(
            miner="5Published",
            composite=0.5,
            content_fingerprint=fingerprint(
                "older", shared if excused else {f"{i:016x}" for i in range(12, 42)}
            ),
            normalized_source_hash="nsh2:older:aa",
            first_seen=_FIRST_SEEN - timedelta(days=2),
        )
        incumbent = _entry(
            composite=0.80,
            content_fingerprint=fingerprint(current, shared),
            normalized_source_hash=f"nsh2:{current}:bb",
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            submitted_at=_CHALLENGER_SEEN,
            miner_hotkey="5Challenger",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=None,
            normalized_source_hash=f"nsh2:{current}:bb",
            content_fingerprint=fingerprint(current, shared),
            eligible=[incumbent],
            public_release_candidates=[published],
            public_source_releases=[
                PublicSourceRelease(
                    agent_id=published.agent_id, available_at=_FIRST_SEEN
                )
            ],
        )
        assert decision.held is not excused

    def test_cross_version_far_score_is_not_held(self) -> None:
        legacy = _sk({f"{i:016x}" for i in range(30)})
        legacy["v"] = 1
        incumbent = _entry(composite=0.60, content_fingerprint=legacy)
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            submitted_at=_CHALLENGER_SEEN,
            miner_hotkey="5Challenger",
            sha256="bb" * 32,
            composite=0.80,
            size_bytes=None,
            content_fingerprint=_sk({f"{i:016x}" for i in range(30)}),
            eligible=[incumbent],
        )
        assert decision.held is False

    def test_deterministic_and_self_excluded(self) -> None:
        # An entry with the same agent_id is the agent itself (re-score): neither
        # rule may match it. Verdict is repeatable.
        me = uuid4()
        entry = LedgerRow(
            miner_hotkey="5Me",
            agent_id=me,
            composite=0.80,
            tool_mean=0.80,
            memory_mean=0.80,
            first_seen=_FIRST_SEEN,
            sha256="dd" * 32,
            size_bytes=500000,
            run_id="run_1",
            seed=42,
            validator_hotkey="5Validator",
            signature=None,
            status=AgentStatus.SCORED,
        )
        d1 = evaluate_duplicate_signals(
            agent_id=me,
            miner_hotkey="5Me",
            sha256="dd" * 32,
            composite=0.80,
            size_bytes=500000,
            eligible=[entry],
        )
        d2 = evaluate_duplicate_signals(
            agent_id=me,
            miner_hotkey="5Me",
            sha256="dd" * 32,
            composite=0.80,
            size_bytes=500000,
            eligible=[entry],
        )
        assert d1.held is False
        assert d1 == d2


class TestLineSubSketchCopyRule:
    """Rule 2 also fires on the line channel, on the window channel's bars."""

    @staticmethod
    def _decide(candidate: dict, matched: dict | None):
        incumbent = _entry(
            composite=0.80,
            miner="5Lets",
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=matched,
        )
        return evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Ira",
            sha256="bb" * 32,
            composite=0.81,
            size_bytes=520000,
            content_fingerprint=candidate,
            eligible=[incumbent],
        )

    def test_module_split_copy_is_held_on_lines(self) -> None:
        """ira-1 ``4d44841b`` vs lets_638 ``8d3208ad``: window 0.55, line 0.908."""
        shared = {f"{i:016x}" for i in range(90)}
        original = _lsk(shared | {f"o{i:015x}" for i in range(5)})
        split = _lsk(shared | {f"s{i:015x}" for i in range(5)})
        assert content_similarity(split, original)[0] < 0.75
        decision = self._decide(split, original)
        assert decision.held is True
        assert "line jaccard 0.900" in (decision.reason or "")

    def test_independent_overlap_under_the_line_bar_is_not_held(self) -> None:
        """taowolf v16 / agiorin v12 measured line Jaccard 0.661 across owners."""
        shared = {f"{i:016x}" for i in range(65)}
        a = _lsk(shared | {f"a{i:015x}" for i in range(18)})
        b = _lsk(shared | {f"b{i:015x}" for i in range(17)})
        assert self._decide(a, b).held is False

    def test_padded_line_copy_is_held_by_containment(self) -> None:
        shared = {f"{i:016x}" for i in range(40)}
        original = _lsk(shared)
        padded = _lsk(shared | {f"p{i:015x}" for i in range(40)})
        decision = self._decide(padded, original)
        assert decision.held is True
        assert "line jaccard 0.500, containment 1.000" in (decision.reason or "")

    def test_pre_line_fingerprint_is_silent_on_the_line_channel(self) -> None:
        """A legacy fingerprint has no ``lines``; the window channel still decides."""
        shared = {f"{i:016x}" for i in range(90)}
        candidate = _lsk(shared)
        legacy = {k: v for k, v in _lsk(shared).items() if k != "lines"}
        assert self._decide(candidate, legacy).held is False


class TestPromptShadowSignal:
    """Prompt fingerprint in the gate: shadow mode. It never creates a hold on
    its own; it only annotates the audit reason of a hold another rule fired."""

    def test_prompt_match_alone_never_holds(self) -> None:
        # Identical prompt sketch to the incumbent, but distant score and distinct
        # sha / size / lexical: the prompt signal must NOT hold on its own.
        shared = {"pp" + f"{i:02d}" for i in range(20)}
        incumbent = _entry(
            composite=0.60,
            sha256="cc" * 32,
            size_bytes=400000,
            prompt_fingerprint=_psk(shared),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Challenger",
            sha256="dd" * 32,
            composite=0.90,  # far from incumbent
            size_bytes=700000,  # far in size
            prompt_fingerprint=_psk(shared),
            eligible=[incumbent],
        )
        assert decision.held is False

    def test_prompt_corroboration_annotates_lexical_hold(self) -> None:
        # A lexical near-dup fires (rule 2); a shared prompt sketch adds a note.
        shingles = {f"s{i:03d}" for i in range(30)}
        shared_prompt = {"pp" + f"{i:02d}" for i in range(20)}
        incumbent = _entry(
            composite=0.80,
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(shingles),
            prompt_fingerprint=_psk(shared_prompt),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=500100,
            content_fingerprint=_sk(shingles),  # jaccard 1.0 -> rule 2 holds
            prompt_fingerprint=_psk(shared_prompt),
            eligible=[incumbent],
        )
        assert decision.held is True
        assert "content near-duplicate" in (decision.reason or "")
        assert "prompt jaccard" in (decision.reason or "")


class TestAttestedOwnerLink:
    """The owner-link exemption.

    Models the real case: a miner's submissions stalled during an evaluation
    outage, they moved to a new coldkey/hotkey and resubmitted, and their newer
    work now copy-flags against their own earlier submission because the
    same-owner exemption keys on coldkey equality and they rotated.
    """

    def test_linked_hotkey_is_not_a_copy_source(self) -> None:
        """The Jupiter case: near-duplicate of one's own pre-rotation work."""
        shingles = {f"s{i:03d}" for i in range(40)}
        incumbent = _entry(
            composite=0.80,
            miner="5OldHotkey",
            coldkey="5OldColdkey",
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(shingles),
        )
        kwargs = {
            "agent_id": uuid4(),
            "miner_hotkey": "5NewHotkey",
            "miner_coldkey": "5NewColdkey",  # rotated: coldkey equality cannot help
            "sha256": "bb" * 32,
            "composite": 0.805,
            "size_bytes": 500100,
            "content_fingerprint": _sk(shingles),
            "eligible": [incumbent],
        }

        # Without the attestation this is held -- today's behaviour.
        assert evaluate_duplicate_signals(**kwargs).held is True

        # With it, the miner is not a copier of their own earlier work.
        decision = evaluate_duplicate_signals(
            **kwargs, linked_owner_hotkeys=frozenset({"5OldHotkey"})
        )
        assert decision.held is False

    def test_unlinked_hotkey_is_not_exempted(self) -> None:
        """An unrelated hotkey in the set exempts nothing."""
        shingles = {f"s{i:03d}" for i in range(40)}
        incumbent = _entry(
            composite=0.80,
            miner="5OldHotkey",
            size_bytes=500000,
            content_fingerprint=_sk(shingles),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5NewHotkey",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=500100,
            content_fingerprint=_sk(shingles),
            eligible=[incumbent],
            linked_owner_hotkeys=frozenset({"5SomeoneElse"}),
        )
        assert decision.held is True
        assert decision.duplicate_of == incumbent.agent_id

    def test_attestation_exempts_byte_identical_resubmission(self) -> None:
        """Exact generations within a proven owner pair are not plagiarism."""
        incumbent = _entry(
            composite=0.70, miner="5OldHotkey", sha256="cc" * 32, size_bytes=500000
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5NewHotkey",
            sha256="cc" * 32,
            composite=0.70,
            size_bytes=500000,
            eligible=[incumbent],
            linked_owner_hotkeys=frozenset({"5OldHotkey"}),
        )
        assert decision.held is False

    def test_attestation_does_not_shield_a_third_partys_work(self) -> None:
        """A link exempts only its counterparty.

        A miner with a genuine owner link still gets screened against every
        other miner, so a link cannot be used as blanket cover.
        """
        shingles = {f"s{i:03d}" for i in range(40)}
        own_prior = _entry(
            composite=0.50,
            miner="5OldHotkey",
            size_bytes=100000,
            content_fingerprint=_sk({f"z{i:03d}" for i in range(40)}),
        )
        stranger = _entry(
            composite=0.80,
            miner="5Stranger",
            size_bytes=500000,
            content_fingerprint=_sk(shingles),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5NewHotkey",
            sha256="bb" * 32,
            composite=0.805,
            size_bytes=500100,
            content_fingerprint=_sk(shingles),
            eligible=[own_prior, stranger],
            linked_owner_hotkeys=frozenset({"5OldHotkey"}),
        )
        assert decision.held is True
        assert decision.duplicate_of == stranger.agent_id


_EMBARGO = timedelta(hours=120)
"""Revision 3 of the subnet source-release policy (2026-07-28): five days."""


def _released(entry: LedgerRow, *, available_at: datetime) -> PublicSourceRelease:
    """Declare that the subnet published ``entry``'s source at ``available_at``."""
    return PublicSourceRelease(agent_id=entry.agent_id, available_at=available_at)


class TestPublicReleaseNoCopyOpportunity:
    """Content the subnet itself published is not content this miner stole.

    SN118 serves chain-confirmed kings' tarballs on an unauthenticated route
    once the embargo lapses, and the subnet owner has confirmed that building on
    a released agent is permitted. The gate must stop treating the consequence
    of its own publication policy as plagiarism -- without going quiet on the
    thing it exists to catch, which is a copy of an artifact that is still
    private.
    """

    def test_reference_public_before_candidate_is_not_held(self) -> None:
        shared = {f"{i:016x}" for i in range(20)}
        published = _entry(
            composite=0.80,
            miner="5Original",
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(shared),
            first_seen=_FIRST_SEEN,
        )
        # Published two hours before this candidate was uploaded.
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Builder",
            sha256="bb" * 32,
            composite=0.81,
            size_bytes=520000,
            content_fingerprint=_sk(shared | {"ff" * 8}),
            eligible=[published],
            submitted_at=_FIRST_SEEN + _EMBARGO + timedelta(hours=2),
            public_source_releases=[
                _released(published, available_at=_FIRST_SEEN + _EMBARGO)
            ],
        )
        assert decision.held is False
        assert decision.duplicate_of is None
        assert decision.reason is None
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "public_release"
        assert withdrawal.signal == "lexical"
        assert withdrawal.matched_agent_id == published.agent_id
        assert withdrawal.source_agent_id == published.agent_id

    def test_reference_still_inside_its_embargo_is_still_held(self) -> None:
        """The core case the screen exists for must keep firing."""
        shared = {f"{i:016x}" for i in range(20)}
        incumbent = _entry(
            composite=0.80,
            miner="5Original",
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(shared),
            first_seen=_FIRST_SEEN,
        )
        # Uploaded one hour before that artifact's source would have been served.
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="bb" * 32,
            composite=0.81,
            size_bytes=520000,
            content_fingerprint=_sk(shared | {"ff" * 8}),
            eligible=[incumbent],
            submitted_at=_FIRST_SEEN + _EMBARGO - timedelta(hours=1),
            public_source_releases=[
                _released(incumbent, available_at=_FIRST_SEEN + _EMBARGO)
            ],
        )
        assert decision.held is True
        assert decision.duplicate_of == incumbent.agent_id
        assert decision.no_copy_opportunity is None

    def test_exact_byte_copy_of_a_published_artifact_is_not_held(self) -> None:
        """Equality admits no ordering: a published twin is a complete account."""
        published = _entry(
            composite=0.80,
            miner="5Original",
            sha256="cc" * 32,
            size_bytes=500000,
            first_seen=_FIRST_SEEN,
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Redeployer",
            sha256="cc" * 32,
            composite=0.80,
            size_bytes=500000,
            eligible=[published],
            submitted_at=_FIRST_SEEN + _EMBARGO + timedelta(hours=1),
            public_source_releases=[
                _released(published, available_at=_FIRST_SEEN + _EMBARGO)
            ],
        )
        assert decision.held is False
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.signal == "exact_byte"

    def test_closer_match_to_an_embargoed_artifact_still_holds(self) -> None:
        """A published near-relative does not launder a closer private match.

        Both artifacts descend from one codebase, so both clear the threshold.
        The candidate carries the still-private one's custom surface verbatim and
        only partly overlaps the published one, so it took something that was
        never published -- and the strength ordering says so.
        """
        base = {f"{i:016x}" for i in range(20)}
        published = _entry(
            composite=0.78,
            miner="5Publisher",
            sha256="aa" * 32,
            size_bytes=480000,
            content_fingerprint=_sk(base | {f"pub{i:013x}" for i in range(20)}),
            first_seen=_FIRST_SEEN,
        )
        embargoed = _entry(
            composite=0.80,
            miner="5Original",
            sha256="bb" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(base | {f"new{i:013x}" for i in range(20)}),
            first_seen=_FIRST_SEEN + timedelta(hours=1),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="cc" * 32,
            composite=0.805,
            size_bytes=500100,
            content_fingerprint=_sk(base | {f"new{i:013x}" for i in range(20)}),
            eligible=[published, embargoed],
            submitted_at=_FIRST_SEEN + _EMBARGO + timedelta(hours=2),
            public_source_releases=[
                _released(published, available_at=_FIRST_SEEN + _EMBARGO)
            ],
        )
        assert decision.held is True
        assert decision.duplicate_of == embargoed.agent_id

    def test_withdrawal_for_one_reference_does_not_excuse_another(self) -> None:
        """Withdrawal is per-pair; the loop must keep checking."""
        public_shared = {f"{i:016x}" for i in range(20)}
        private_shared = {f"secret{i:010x}" for i in range(20)}
        published = _entry(
            composite=0.70,
            miner="5Publisher",
            sha256="aa" * 32,
            size_bytes=400000,
            content_fingerprint=_sk(public_shared),
            first_seen=_FIRST_SEEN,
        )
        embargoed = _entry(
            composite=0.80,
            miner="5Original",
            sha256="bb" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(private_shared),
            first_seen=_FIRST_SEEN + timedelta(hours=1),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            sha256="cc" * 32,
            composite=0.81,
            size_bytes=520000,
            # Carries both codebases: the published one lawfully, the other not.
            content_fingerprint=_sk(public_shared | private_shared),
            eligible=[published, embargoed],
            submitted_at=_FIRST_SEEN + _EMBARGO + timedelta(hours=2),
            public_source_releases=[
                _released(published, available_at=_FIRST_SEEN + _EMBARGO)
            ],
        )
        assert decision.held is True
        assert decision.duplicate_of == embargoed.agent_id

    def test_white_bolt_reproducing_published_red_dragon(self) -> None:
        """The concrete production case (both bans since reversed by hand).

        red-dragon v12 (``dc4b4c0d``) was uploaded 2026-08-04, crowned, weight-
        confirmed 11:46Z the same day, and its source went public 2026-08-09
        11:46Z under the 120-hour policy. white-bolt v1 was uploaded 2026-08-10
        and v2 on 2026-08-11 -- both after publication -- and both were held and
        then banned for reproducing red-dragon's engine.

        The detail production got wrong twice over: the hold on white-bolt v1
        named red-dragon **v16** (``e86e42f1``, uploaded 2026-08-07), the
        *nearest* earlier match, which was never published. The reference in the
        hold record was private while the content was not, so the withdrawal has
        to be driven by whichever artifact accounts for the shared content, not
        by whichever one the ledger happened to name.
        """
        engine = {f"engine{i:010x}" for i in range(30)}
        v12 = _entry(
            composite=0.90,
            miner="5DcpbvmTro",
            sha256="12" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(engine),
            first_seen=datetime(2026, 8, 4, 6, 21, 53, tzinfo=UTC),
        )
        v16 = _entry(
            composite=0.93,
            miner="5DcpbvmTro",
            sha256="16" * 32,
            size_bytes=505000,
            content_fingerprint=_sk(engine | {f"v16{i:013x}" for i in range(2)}),
            first_seen=datetime(2026, 8, 7, 14, 12, 32, tzinfo=UTC),
        )
        v12_public_at = datetime(2026, 8, 9, 11, 46, 31, tzinfo=UTC)
        white_bolt_v1 = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5HTUbRK5bN",
            sha256="wb" * 32,
            composite=0.91,
            size_bytes=510000,
            content_fingerprint=_sk(engine | {f"wb{i:014x}" for i in range(2)}),
            eligible=[v12, v16],
            submitted_at=datetime(2026, 8, 10, 18, 19, 33, tzinfo=UTC),
            public_source_releases=[_released(v12, available_at=v12_public_at)],
        )
        assert white_bolt_v1.held is False
        assert white_bolt_v1.duplicate_of is None
        withdrawal = white_bolt_v1.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "public_release"
        assert withdrawal.source_agent_id == v12.agent_id

        white_bolt_v2 = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5HTUbRK5bN",
            sha256="w2" * 32,
            composite=0.92,
            size_bytes=512000,
            content_fingerprint=_sk(engine | {f"w2{i:014x}" for i in range(3)}),
            eligible=[v12, v16],
            submitted_at=datetime(2026, 8, 11, 14, 39, 45, tzinfo=UTC),
            public_source_releases=[_released(v12, available_at=v12_public_at)],
        )
        assert white_bolt_v2.held is False


class TestReleasedSiblingInHistory:
    """A released generation that is not its owner's representative still counts.

    2026-11-16 copy-hold backfill: eleven holds named an unreleased dan0l
    (v57/v58/v61) or beast-d41 (v10/v12) generation while a *released* generation
    of the same owner (dan0l v59 ``a06c97e5``, public 2026-11-15 17:32Z;
    beast-d41 v10/v11/v12/v19) explained every shared file. The gate built its
    publication alibi from ``eligible`` alone, which holds one representative row
    per owner -- here a later, still-embargoed generation -- so the released
    sibling was invisible and every downstream fork was held.
    """

    ENGINE = {f"engine{i:010x}" for i in range(40)}
    V59 = {f"v59{i:013x}" for i in range(4)}

    def _family(self):
        owner = {"miner": "5DveEYviiP", "coldkey": "5HKVUoKsd4"}
        v58 = _entry(
            agent_id=_id("430a581c"),
            composite=0.80,
            sha256="58" * 32,
            content_fingerprint=_sk(self.ENGINE | {f"v58{i:013x}" for i in range(2)}),
            first_seen=datetime(2026, 11, 13, 0, 33, 58, tzinfo=UTC),
            **owner,
        )
        v59 = _entry(
            agent_id=_id("a06c97e5"),
            composite=0.81,
            sha256="59" * 32,
            content_fingerprint=_sk(self.ENGINE | self.V59),
            first_seen=datetime(2026, 11, 13, 13, 51, 44, tzinfo=UTC),
            **owner,
        )
        # The owner's representative row: a later, never-released generation.
        rep = _entry(
            agent_id=_id("d39820cb"),
            composite=0.82,
            sha256="69" * 32,
            content_fingerprint=_sk({f"rep{i:013x}" for i in range(40)}),
            first_seen=datetime(2026, 11, 16, 9, 42, 21, tzinfo=UTC),
            **owner,
        )
        # Another owner's unreleased fork of v59: the nearest visible match.
        relay = _entry(
            agent_id=_id("94c08dd2"),
            composite=0.79,
            miner="5RelayHk",
            coldkey="5RelayCold",
            sha256="94" * 32,
            content_fingerprint=_sk(
                self.ENGINE | self.V59 | {f"rl{i:014x}" for i in range(2)}
            ),
            first_seen=datetime(2026, 11, 15, 16, 0, 0, tzinfo=UTC),
        )
        released = _released(
            v59, available_at=datetime(2026, 11, 15, 17, 32, 28, tzinfo=UTC)
        )
        return v58, v59, rep, relay, released

    def test_fork_of_released_sibling_is_not_held(self) -> None:
        v58, v59, rep, relay, released = self._family()
        decision = evaluate_duplicate_signals(
            agent_id=_id("18c0168a"),
            miner_hotkey="5Dz5NvybxD",
            miner_coldkey="5D8FFBJMNZ",
            sha256="t2" * 32,
            size_bytes=None,
            composite=0.79,
            content_fingerprint=_sk(
                self.ENGINE | self.V59 | {f"own{i:013x}" for i in range(3)}
            ),
            eligible=[relay, rep],
            eligible_history=[v58, v59, relay, rep],
            public_source_releases=[released],
            submitted_at=datetime(2026, 11, 16, 8, 26, 30, tzinfo=UTC),
        )
        assert decision.held is False
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "public_release"
        assert withdrawal.source_agent_id == v59.agent_id

    def test_unreleased_only_content_is_still_held(self) -> None:
        """The released sibling must account for the match, not merely exist."""
        v58, v59, rep, relay, released = self._family()
        v58_only = {f"v58{i:013x}" for i in range(2)}
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            miner_coldkey="5CopierCold",
            sha256="cp" * 32,
            size_bytes=None,
            composite=0.80,
            content_fingerprint=_sk(self.ENGINE | v58_only),
            eligible=[v58],
            eligible_history=[v58, v59, rep],
            public_source_releases=[released],
            submitted_at=datetime(2026, 11, 16, 8, 26, 30, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == v58.agent_id

    def test_release_after_upload_is_no_alibi(self) -> None:
        v58, v59, rep, relay, released = self._family()
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Early",
            miner_coldkey="5EarlyCold",
            sha256="ea" * 32,
            size_bytes=None,
            composite=0.80,
            content_fingerprint=_sk(
                self.ENGINE | self.V59 | {f"own{i:013x}" for i in range(3)}
            ),
            eligible=[relay, rep],
            eligible_history=[v58, v59, relay, rep],
            public_source_releases=[released],
            submitted_at=datetime(2026, 11, 15, 17, 0, 0, tzinfo=UTC),
        )
        assert decision.held is True

    def test_live_released_king_is_an_alibi_only_when_passed(self) -> None:
        """A released king that is live now is outside both scored-only pools.

        Without ``public_release_candidates`` the gate cannot see it and the
        fork is held against the unreleased relay. With it, the released king
        accounts for the match and the hold is withdrawn.
        """
        v58, v59, rep, relay, released = self._family()
        live_v59 = replace(v59, status=AgentStatus.LIVE)
        kwargs = {
            "agent_id": uuid4(),
            "miner_hotkey": "5Dz5NvybxD",
            "miner_coldkey": "5D8FFBJMNZ",
            "sha256": "lk" * 32,
            "size_bytes": None,
            "composite": 0.79,
            "content_fingerprint": _sk(
                self.ENGINE | self.V59 | {f"own{i:013x}" for i in range(3)}
            ),
            "eligible": [relay, rep],
            "eligible_history": [v58, relay, rep],
            "public_source_releases": [released],
            "submitted_at": datetime(2026, 11, 16, 8, 26, 30, tzinfo=UTC),
        }
        assert evaluate_duplicate_signals(**kwargs).held is True

        decision = evaluate_duplicate_signals(
            **kwargs, public_release_candidates=[live_v59]
        )
        assert decision.held is False
        assert decision.no_copy_opportunity is not None
        assert decision.no_copy_opportunity.source_agent_id == v59.agent_id

    def test_unpublished_live_king_is_no_alibi(self) -> None:
        """A candidate row without a release dated before upload withdraws nothing."""
        v58, v59, rep, relay, _ = self._family()
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Dz5NvybxD",
            miner_coldkey="5D8FFBJMNZ",
            sha256="lu" * 32,
            size_bytes=None,
            composite=0.79,
            content_fingerprint=_sk(
                self.ENGINE | self.V59 | {f"own{i:013x}" for i in range(3)}
            ),
            eligible=[relay, rep],
            eligible_history=[v58, relay, rep],
            public_source_releases=[],
            public_release_candidates=[replace(v59, status=AgentStatus.LIVE)],
            submitted_at=datetime(2026, 11, 16, 8, 26, 30, tzinfo=UTC),
        )
        assert decision.held is True


class TestSelfLineagePrecedence:
    """An originator must not be held against its own downstream copy.

    When a published codebase spreads, the nearest earlier match is often the
    newest recipient rather than the source. red-dragon v18 was held against
    astrion-v9 -- whose entire history is two submissions -- while red-dragon had
    nineteen. Content this owner already shipped cannot have come from a
    submission that did not yet exist.
    """

    def test_owner_row_postdating_the_match_is_no_alibi(self) -> None:
        """Order is the whole argument: a later own row proves nothing.

        If this owner only acquired the shared surface *after* the reference
        existed, its own earlier generation cannot explain where the surface
        came from, and the hold stands.
        """
        engine = {f"engine{i:010x}" for i in range(30)}
        stranger = _entry(
            composite=0.90,
            miner="5Stranger",
            coldkey="5StrangerCold",
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(engine),
            first_seen=_FIRST_SEEN,
        )
        own_prior = _entry(
            composite=0.91,
            miner="5Copier",
            coldkey="5CopierCold",
            sha256="bb" * 32,
            size_bytes=502000,
            content_fingerprint=_sk(engine),
            first_seen=_FIRST_SEEN + timedelta(hours=1),
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            miner_coldkey="5CopierCold",
            sha256="cc" * 32,
            composite=0.92,
            size_bytes=503000,
            content_fingerprint=_sk(engine),
            eligible=[stranger, own_prior],
            submitted_at=_FIRST_SEEN + timedelta(hours=2),
        )
        assert decision.held is True
        assert decision.duplicate_of == stranger.agent_id

    def test_weaker_own_row_is_no_alibi(self) -> None:
        """The owner's own history must actually account for the shared surface."""
        engine = {f"engine{i:010x}" for i in range(30)}
        stranger = _entry(
            composite=0.90,
            miner="5Stranger",
            coldkey="5StrangerCold",
            sha256="aa" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(engine),
            first_seen=_FIRST_SEEN + timedelta(hours=1),
        )
        unrelated_own = _entry(
            composite=0.50,
            miner="5Copier",
            coldkey="5CopierCold",
            sha256="bb" * 32,
            size_bytes=300000,
            content_fingerprint=_sk({f"mine{i:012x}" for i in range(30)}),
            first_seen=_FIRST_SEEN,
        )
        decision = evaluate_duplicate_signals(
            agent_id=uuid4(),
            miner_hotkey="5Copier",
            miner_coldkey="5CopierCold",
            sha256="cc" * 32,
            composite=0.905,
            size_bytes=501000,
            content_fingerprint=_sk(engine),
            eligible=[stranger, unrelated_own],
            submitted_at=_FIRST_SEEN + timedelta(hours=2),
        )
        assert decision.held is True
        assert decision.duplicate_of == stranger.agent_id


def _id(prefix: str) -> UUID:
    """A stable UUID carrying a production agent id's real 8-hex prefix.

    The four inversion cases below and the pinned true positive are real
    production adjudications. Only the first octet of each agent id was recorded
    in the incident write-up, so the remainder is deterministic padding; the
    prefix is what ties a fixture to the artifact it reproduces.
    """
    return UUID(f"{prefix}-0000-4000-8000-000000000000")


class TestEarliestSourceAttribution:
    """A surviving hold must name the earliest artifact carrying the match.

    Four production holds were adjudicated by hand because the gate named the
    wrong party. All four share one mechanism: ``list_eligible_ledger`` returns
    one representative row per payment coldkey, so the nearest *visible* earlier
    match is routinely an intermediate recipient of a spreading codebase rather
    than its source — and the owner's own earlier generations, which prove they
    had the surface first, are not in that view at all.

    Every case below therefore puts the owner's real history in
    ``eligible_history`` and only the representative rows in ``eligible``, which
    is what the score path actually sees.
    """

    # Shared custom module set: the surface these submissions have in common.
    ENGINE = {f"engine{i:010x}" for i in range(40)}

    def test_red_dragon_v18_is_not_a_duplicate_of_astrion_v1(self) -> None:
        """Case 1: a 14-day developer held as a copy of a two-day-old newcomer.

        red-dragon v18 (``69bf2cc5``) was held naming astrion-v9 v1
        (``516f2a9b``) — an owner whose entire history is two submissions, the
        first of which postdates red-dragon v17 by two days. red-dragon's own
        v17 (``dd8bd390``) already carried the complete shared module set, and
        the same coldkey had been shipping it as ``kingbear-mem-v1`` since
        2026-07-25. The owner's representative row is a *later* generation, so
        the per-pair self-lineage test cannot see the alibi; only the full
        history can.
        """
        kingbear = _entry(
            agent_id=_id("6b17b3a4"),
            composite=0.91,
            miner="5KingbearHk",
            coldkey="5HgisASb3W",
            sha256="1a" * 32,
            size_bytes=498000,
            content_fingerprint=_sk(self.ENGINE),
            first_seen=datetime(2026, 7, 25, 9, 12, 0, tzinfo=UTC),
        )
        red_dragon_v17 = _entry(
            agent_id=_id("dd8bd390"),
            composite=0.93,
            miner="5DcpbvmTro",
            coldkey="5HgisASb3W",
            sha256="17" * 32,
            size_bytes=505000,
            content_fingerprint=_sk(self.ENGINE | {f"v17{i:013x}" for i in range(3)}),
            first_seen=datetime(2026, 8, 9, 15, 49, 16, tzinfo=UTC),
        )
        astrion_v1 = _entry(
            agent_id=_id("516f2a9b"),
            composite=0.94,
            miner="5CkuRmNC5R",
            coldkey="5AstrionCold",
            sha256="a9" * 32,
            size_bytes=507000,
            content_fingerprint=_sk(self.ENGINE | {f"as{i:014x}" for i in range(2)}),
            first_seen=datetime(2026, 8, 11, 17, 37, 48, tzinfo=UTC),
        )
        # What owner reduction actually leaves visible for red-dragon's coldkey:
        # its best generation, which postdates astrion v1.
        red_dragon_rep = _entry(
            agent_id=_id("aa11bb22"),
            composite=0.945,
            miner="5DcpbvmTro",
            coldkey="5HgisASb3W",
            sha256="2b" * 32,
            size_bytes=508000,
            content_fingerprint=_sk(self.ENGINE | {f"rep{i:013x}" for i in range(2)}),
            first_seen=datetime(2026, 8, 11, 20, 5, 0, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("69bf2cc5"),
            miner_hotkey="5DcpbvmTro",
            miner_coldkey="5HgisASb3W",
            sha256="18" * 32,
            composite=0.95,
            size_bytes=509000,
            content_fingerprint=_sk(self.ENGINE | {f"v18{i:013x}" for i in range(2)}),
            eligible=[astrion_v1, red_dragon_rep],
            eligible_history=[kingbear, red_dragon_v17, astrion_v1, red_dragon_rep],
            submitted_at=datetime(2026, 8, 12, 10, 40, 3, tzinfo=UTC),
        )
        assert decision.held is False
        assert decision.duplicate_of is None
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "self_lineage"
        assert withdrawal.matched_agent_id == astrion_v1.agent_id
        # The earliest artifact carrying the shared engine is this owner's own,
        # reached across two hotkeys on one payment coldkey. red-dragon v17 would
        # alibi it alone; kingbear is named because it is older still.
        assert withdrawal.source_agent_id == kingbear.agent_id
        assert red_dragon_v17.agent_id != withdrawal.source_agent_id

    def test_kaelith_v3_is_not_a_duplicate_of_banblackycat_v7(self) -> None:
        """Case 2: held against a reference its own v1 predates by 4h52m.

        Kaelith-ditto-miner v3 (``14fa4404``) was held naming banblackycat v7
        (``98d56bdf``, 2026-08-11T19:05). Kaelith's own v1 (``6fd58c8d``,
        2026-08-11T14:13) already carried the whole codebase. banblackycat v6 is
        in the history and is older still, but it is not in ``eligible`` and
        history is never a trigger surface, so it must not become a replacement
        accusation.
        """
        banblackycat_v6 = _entry(
            agent_id=_id("9603b036"),
            composite=0.88,
            miner="5Dvj3htj",
            coldkey="5BanColdkey",
            sha256="b6" * 32,
            size_bytes=494000,
            content_fingerprint=_sk(self.ENGINE),
            first_seen=datetime(2026, 8, 9, 3, 10, 0, tzinfo=UTC),
        )
        kaelith_v1 = _entry(
            agent_id=_id("6fd58c8d"),
            composite=0.90,
            miner="5EnPyord",
            coldkey="5KaelithCold",
            sha256="3c" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(self.ENGINE | {f"ka{i:014x}" for i in range(2)}),
            first_seen=datetime(2026, 8, 11, 14, 13, 0, tzinfo=UTC),
        )
        banblackycat_v7 = _entry(
            agent_id=_id("98d56bdf"),
            composite=0.92,
            miner="5Dvj3htj",
            coldkey="5BanColdkey",
            sha256="b7" * 32,
            size_bytes=503000,
            content_fingerprint=_sk(self.ENGINE | {f"bb{i:014x}" for i in range(2)}),
            first_seen=datetime(2026, 8, 11, 19, 5, 0, tzinfo=UTC),
        )
        kaelith_v2 = _entry(
            agent_id=_id("cc33dd44"),
            composite=0.925,
            miner="5EnPyord",
            coldkey="5KaelithCold",
            sha256="4d" * 32,
            size_bytes=504000,
            content_fingerprint=_sk(self.ENGINE | {f"k2{i:014x}" for i in range(2)}),
            first_seen=datetime(2026, 8, 11, 21, 0, 0, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("14fa4404"),
            miner_hotkey="5EnPyord",
            miner_coldkey="5KaelithCold",
            sha256="5e" * 32,
            composite=0.93,
            size_bytes=506000,
            content_fingerprint=_sk(self.ENGINE | {f"k3{i:014x}" for i in range(2)}),
            # Owner reduction leaves the *later* v2 as Kaelith's representative.
            eligible=[banblackycat_v7, kaelith_v2],
            eligible_history=[
                banblackycat_v6,
                kaelith_v1,
                banblackycat_v7,
                kaelith_v2,
            ],
            submitted_at=datetime(2026, 8, 12, 8, 30, 0, tzinfo=UTC),
        )
        assert decision.held is False
        assert decision.duplicate_of is None
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.matched_agent_id == banblackycat_v7.agent_id
        assert withdrawal.source_agent_id == kaelith_v1.agent_id

    def test_beking_v1_copy_of_gggggggg_v3_is_still_held(self) -> None:
        """The pinned true positive: this must keep firing.

        beking-v1 (``16eddfaf``) uploaded 67 minutes after gggggggg v3
        (``81266c17``) under a different coldkey, with ``src/baseline.rs`` at
        0.9943 similarity — +6/-10 of 1,408 lines. That figure is the file-level
        diff measurement; the gate compares 256-member bottom-k sketches, which
        at this edit distance agree completely, so the reason prints 1.000. The
        shingle counts below keep the production scale. beking has no prior
        submission, so no owner history can excuse it.
        """
        shared = {f"baseline{i:012x}" for i in range(1398)}
        gggggggg_v3 = _entry(
            agent_id=_id("81266c17"),
            composite=0.8871,
            miner="5Gggggggg",
            coldkey="5GgggCold",
            sha256="8b" * 32,
            size_bytes=511000,
            content_fingerprint=_sk(shared | {f"gonly{i:011x}" for i in range(2)}),
            first_seen=datetime(2026, 8, 10, 11, 2, 0, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("16eddfaf"),
            miner_hotkey="5Beking",
            miner_coldkey="5BekingCold",
            sha256="9c" * 32,
            composite=0.8904,
            size_bytes=511400,
            content_fingerprint=_sk(shared | {f"bonly{i:011x}" for i in range(6)}),
            eligible=[gggggggg_v3],
            eligible_history=[gggggggg_v3],
            submitted_at=datetime(2026, 8, 10, 12, 9, 0, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == gggggggg_v3.agent_id
        assert decision.no_copy_opportunity is None
        assert "content near-duplicate" in (decision.reason or "")

    def test_hold_retargets_to_the_originator_not_the_intermediate(self) -> None:
        """The positive half of earliest-source selection.

        A genuine copier with no owner history still gets held — but named
        against the *earliest* artifact carrying the surface, not the
        intermediate recipient that happened to be nearest in the ledger. This
        is the harm case 1 describes, with the copier's alibi removed.
        """
        originator = _entry(
            agent_id=_id("0a0a0a0a"),
            composite=0.90,
            miner="5Originator",
            coldkey="5OriginCold",
            sha256="0a" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(self.ENGINE),
            first_seen=datetime(2026, 7, 20, 8, 0, 0, tzinfo=UTC),
        )
        intermediate = _entry(
            agent_id=_id("0b0b0b0b"),
            composite=0.93,
            miner="5Intermediate",
            coldkey="5InterCold",
            sha256="0b" * 32,
            size_bytes=502000,
            content_fingerprint=_sk(self.ENGINE | {f"im{i:014x}" for i in range(2)}),
            first_seen=datetime(2026, 8, 11, 8, 0, 0, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("0c0c0c0c"),
            miner_hotkey="5Newcomer",
            miner_coldkey="5NewcomerCold",
            sha256="0c" * 32,
            composite=0.94,
            size_bytes=503000,
            content_fingerprint=_sk(self.ENGINE | {f"nc{i:014x}" for i in range(2)}),
            # Only the intermediate survives owner reduction as a visible match.
            eligible=[intermediate],
            eligible_history=[originator, intermediate],
            submitted_at=datetime(2026, 8, 12, 8, 0, 0, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == originator.agent_id
        assert "earliest artifact in the matching cluster" in (decision.reason or "")

    def test_history_alone_never_opens_a_new_hold(self) -> None:
        """History is an attribution and alibi surface, never a trigger surface.

        An artifact that matches only a *history* row — one owner reduction hid
        from the pool — must not be held. Widening what the gate can see must
        never widen what it accuses.
        """
        hidden = _entry(
            agent_id=_id("0d0d0d0d"),
            composite=0.90,
            miner="5Hidden",
            coldkey="5HiddenCold",
            sha256="0d" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(self.ENGINE),
            first_seen=datetime(2026, 8, 1, 8, 0, 0, tzinfo=UTC),
        )
        unrelated = _entry(
            agent_id=_id("0e0e0e0e"),
            composite=0.60,
            miner="5Unrelated",
            coldkey="5UnrelatedCold",
            sha256="0e" * 32,
            size_bytes=300000,
            content_fingerprint=_sk({f"other{i:011x}" for i in range(40)}),
            first_seen=datetime(2026, 8, 2, 8, 0, 0, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("0f0f0f0f"),
            miner_hotkey="5Candidate",
            miner_coldkey="5CandidateCold",
            sha256="0f" * 32,
            composite=0.91,
            size_bytes=501000,
            content_fingerprint=_sk(self.ENGINE),
            eligible=[unrelated],
            eligible_history=[hidden, unrelated],
            submitted_at=datetime(2026, 8, 12, 8, 0, 0, tzinfo=UTC),
        )
        assert decision.held is False
        assert decision.no_copy_opportunity is None

    def test_owner_holding_the_earliest_cluster_member_is_withdrawn(self) -> None:
        """``self_origin``: the backstop when pairwise ranking is too strict.

        The per-pair alibi requires this owner's earlier row to resemble the
        candidate *at least as much as the reference does*. An owner whose
        codebase has since moved on fails that bar against a nearer reference
        while still holding the earliest artifact in the cluster — and being
        earliest than everything that matches is the stronger argument, because
        it rules out every member of the cluster at once rather than one pair.
        """
        base = {f"shared{i:012x}" for i in range(100)}
        own_first = _entry(
            agent_id=_id("1a1a1a1a"),
            composite=0.80,
            miner="5Owner",
            coldkey="5OwnerCold",
            sha256="1a" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(base | {f"own{i:013x}" for i in range(10)}),
            first_seen=datetime(2026, 7, 1, 8, 0, 0, tzinfo=UTC),
        )
        reference = _entry(
            agent_id=_id("1b1b1b1b"),
            composite=0.92,
            miner="5Other",
            coldkey="5OtherCold",
            sha256="1b" * 32,
            size_bytes=502000,
            content_fingerprint=_sk(base | {f"ref{i:013x}" for i in range(7)}),
            first_seen=datetime(2026, 8, 1, 8, 0, 0, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("1c1c1c1c"),
            miner_hotkey="5Owner",
            miner_coldkey="5OwnerCold",
            sha256="1c" * 32,
            composite=0.93,
            size_bytes=503000,
            content_fingerprint=_sk(base | {f"cand{i:012x}" for i in range(18)}),
            eligible=[reference],
            eligible_history=[own_first, reference],
            submitted_at=datetime(2026, 8, 12, 8, 0, 0, tzinfo=UTC),
        )
        assert decision.held is False
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "self_origin"
        assert withdrawal.matched_agent_id == reference.agent_id
        assert withdrawal.source_agent_id == own_first.agent_id

    def test_exact_byte_hold_names_the_earliest_carrier(self) -> None:
        """Equality signals attribute by chronology too.

        Byte-identical artifacts form a cluster like any other. Naming the
        nearest member of it is the same inversion; the earliest is the only one
        that can be the source.
        """
        first = _entry(
            agent_id=_id("2a2a2a2a"),
            composite=0.90,
            miner="5First",
            coldkey="5FirstCold",
            sha256="ff" * 32,
            size_bytes=500000,
            first_seen=datetime(2026, 7, 5, 8, 0, 0, tzinfo=UTC),
        )
        relay = _entry(
            agent_id=_id("2b2b2b2b"),
            composite=0.91,
            miner="5Relay",
            coldkey="5RelayCold",
            sha256="ff" * 32,
            size_bytes=500000,
            first_seen=datetime(2026, 8, 5, 8, 0, 0, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("2c2c2c2c"),
            miner_hotkey="5Copier",
            miner_coldkey="5CopierCold",
            sha256="ff" * 32,
            composite=0.92,
            size_bytes=500000,
            eligible=[relay],
            eligible_history=[first, relay],
            submitted_at=datetime(2026, 8, 12, 8, 0, 0, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == first.agent_id

    def test_owner_holding_the_earliest_identical_bytes_is_withdrawn(self) -> None:
        """A deliberate widening of #670's equality rule, pinned as intentional.

        `_withdraw_equality` offers no same-owner alibi, because an exact-hash
        match with another owner survives every innocent explanation it knows how
        to check. Being earlier than *every* visible artifact carrying those
        bytes is a different argument, and a sound one: this operator shipped
        them before anyone else in the pool, so no one in the pool is their
        source.
        """
        own_first = _entry(
            agent_id=_id("3a3a3a3a"),
            composite=0.90,
            miner="5Owner",
            coldkey="5OwnerCold",
            sha256="ee" * 32,
            size_bytes=500000,
            first_seen=datetime(2026, 7, 5, 8, 0, 0, tzinfo=UTC),
        )
        later_other = _entry(
            agent_id=_id("3b3b3b3b"),
            composite=0.91,
            miner="5Other",
            coldkey="5OtherCold",
            sha256="ee" * 32,
            size_bytes=500000,
            first_seen=datetime(2026, 8, 5, 8, 0, 0, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("3c3c3c3c"),
            miner_hotkey="5Owner",
            miner_coldkey="5OwnerCold",
            sha256="ee" * 32,
            composite=0.92,
            size_bytes=500000,
            eligible=[later_other],
            eligible_history=[own_first, later_other],
            submitted_at=datetime(2026, 8, 12, 8, 0, 0, tzinfo=UTC),
        )
        assert decision.held is False
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "self_origin"
        assert withdrawal.signal == "exact_byte"
        assert withdrawal.source_agent_id == own_first.agent_id

    def test_padded_containment_match_withdraws_via_larger_earlier_self_lineage(
        self,
    ) -> None:
        """A larger earlier own generation covers a smaller later reference.

        When a candidate triggers copy-gate containment against a smaller
        third-party submission (``card(candidate) >= 1.15 * card(reference)``),
        testing whether an earlier own generation ``own`` covers ``reference``
        must evaluate ``_lexical_strength(own, reference)`` in the same
        covering direction rather than reversing the arguments.
        """
        shared = {f"shared{i:010x}" for i in range(44)}
        ref_extra = {f"ref{i:013x}" for i in range(1)}
        own_v1_extra = {f"own1_{i:011x}" for i in range(20)}
        own_v2_extra = {f"own2_{i:011x}" for i in range(10)}
        ref_fp = _lsk(shared | ref_extra)
        own_v1_fp = _lsk(shared | own_v1_extra)
        cand_fp = _lsk(shared | own_v1_extra | own_v2_extra)

        own_v1 = _entry(
            agent_id=_id("1a1a1a1a"),
            composite=0.70,
            miner="5OwnerLineage",
            coldkey="5OwnerCold",
            sha256="11" * 32,
            size_bytes=500000,
            content_fingerprint=own_v1_fp,
            first_seen=datetime(2026, 11, 29, 3, 42, 0, tzinfo=UTC),
        )
        later_other = _entry(
            agent_id=_id("1b1b1b1b"),
            composite=0.73,
            miner="5LaterOther",
            coldkey="5LaterCold",
            sha256="22" * 32,
            size_bytes=420000,
            content_fingerprint=ref_fp,
            first_seen=datetime(2026, 12, 1, 8, 16, 0, tzinfo=UTC),
        )

        decision = evaluate_duplicate_signals(
            agent_id=_id("1c1c1c1c"),
            miner_hotkey="5OwnerLineage",
            miner_coldkey="5OwnerCold",
            sha256="33" * 32,
            composite=0.83,
            size_bytes=560000,
            content_fingerprint=cand_fp,
            eligible=[later_other],
            eligible_history=[own_v1, later_other],
            submitted_at=datetime(2026, 12, 1, 10, 38, 0, tzinfo=UTC),
        )
        assert decision.held is False
        assert decision.duplicate_of is None
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "self_lineage"
        assert withdrawal.matched_agent_id == later_other.agent_id
        assert withdrawal.source_agent_id == own_v1.agent_id

    def test_padded_containment_attribution_reaches_larger_earlier_origin(
        self,
    ) -> None:
        """Earliest-source attribution keeps covering direction on containment.

        When a third-party candidate triggers containment against a smaller
        intermediate, a larger earlier artifact from another owner that already
        covered the intermediate is still recognized as the cluster origin.
        """
        shared = {f"shared{i:010x}" for i in range(44)}
        ref_extra = {f"ref{i:013x}" for i in range(1)}
        origin_extra = {f"orig{i:012x}" for i in range(20)}
        cand_extra = {f"cand{i:012x}" for i in range(10)}
        origin_fp = _lsk(shared | origin_extra)
        intermediate_fp = _lsk(shared | ref_extra)
        cand_fp = _lsk(shared | origin_extra | cand_extra)

        origin = _entry(
            agent_id=_id("4a4a4a4a"),
            composite=0.70,
            miner="5Origin",
            coldkey="5OriginCold",
            sha256="4a" * 32,
            size_bytes=500000,
            content_fingerprint=origin_fp,
            first_seen=datetime(2026, 11, 29, 3, 42, 0, tzinfo=UTC),
        )
        intermediate = _entry(
            agent_id=_id("4b4b4b4b"),
            composite=0.73,
            miner="5Intermediate",
            coldkey="5InterCold",
            sha256="4b" * 32,
            size_bytes=420000,
            content_fingerprint=intermediate_fp,
            first_seen=datetime(2026, 12, 1, 8, 16, 0, tzinfo=UTC),
        )

        decision = evaluate_duplicate_signals(
            agent_id=_id("4c4c4c4c"),
            miner_hotkey="5ThirdParty",
            miner_coldkey="5ThirdCold",
            sha256="4c" * 32,
            composite=0.83,
            size_bytes=560000,
            content_fingerprint=cand_fp,
            eligible=[intermediate],
            eligible_history=[origin, intermediate],
            submitted_at=datetime(2026, 12, 1, 10, 38, 0, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == origin.agent_id
        assert "earliest artifact in the matching cluster" in (decision.reason or "")

    def test_smaller_published_base_cannot_excuse_copied_private_additions(
        self,
    ) -> None:
        """A smaller public base does not cover a larger reference's private code.

        Reversing ``strength_to_reference`` treated ``reference`` being padded
        over ``base`` as if ``base`` covered ``reference`` at containment 1.0,
        which could falsely withdraw a padded copy of ``reference``'s private
        additions.
        """
        public_core = {f"pub{i:013x}" for i in range(40)}
        private_ext = {f"priv{i:012x}" for i in range(20)}
        copier_pad = {f"pad{i:013x}" for i in range(25)}

        base = _entry(
            agent_id=_id("5a5a5a5a"),
            composite=0.75,
            miner="5Base",
            coldkey="5BaseCold",
            sha256="5a" * 32,
            size_bytes=400000,
            content_fingerprint=_sk(public_core),
            first_seen=datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC),
        )
        private_fork = _entry(
            agent_id=_id("5b5b5b5b"),
            composite=0.82,
            miner="5Fork",
            coldkey="5ForkCold",
            sha256="5b" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(public_core | private_ext),
            first_seen=datetime(2026, 11, 20, 0, 0, 0, tzinfo=UTC),
        )
        released = _released(
            base, available_at=datetime(2026, 11, 5, 0, 0, 0, tzinfo=UTC)
        )

        decision = evaluate_duplicate_signals(
            agent_id=_id("5c5c5c5c"),
            miner_hotkey="5Copier",
            miner_coldkey="5CopierCold",
            sha256="5c" * 32,
            composite=0.83,
            size_bytes=600000,
            content_fingerprint=_sk(public_core | private_ext | copier_pad),
            eligible=[private_fork],
            eligible_history=[base, private_fork],
            public_source_releases=[released],
            submitted_at=datetime(2026, 11, 25, 0, 0, 0, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == private_fork.agent_id
        assert decision.no_copy_opportunity is None


class TestSameLineageExemption:
    """Same-owner continuous lineages must not hold against later peers.

    Covers three invariants:
    1. Same-lineage submissions on the same owner (same hotkey, coldkey, or
       attested link) are exempted when a predating clean generation already
       carried the shared surface — even across eras/statuses via
       ``owner_history`` or after normal lineage evolution reduces pairwise
       Jaccard/containment below the third-party match.
    2. True copies from another owner (no predating lineage carrying the shared
       surface, unrelated prior, or stealing novel additions from another
       owner's agent) are still held.
    3. Cross-owner submissions cannot use another owner's history or an
       intermediate same-owner copy to launder an earlier third-party origin.
    """

    def test_same_lineage_evolution_exempted_when_predating_prior_covers_overlap(
        self,
    ) -> None:
        """An evolving continuous lineage still predates a same-day peer."""
        shared = {f"core{i:012x}" for i in range(80)}
        old_surface = {f"old{i:013x}" for i in range(10)}
        other_surface = {f"oth{i:013x}" for i in range(5)}
        new_surface = {f"new{i:013x}" for i in range(6)}

        own_prior_fp = _sk(shared | old_surface)
        other_fp = _sk(shared | other_surface)
        candidate_fp = _sk(shared | new_surface)

        # Pairwise Jaccard(candidate, other) exceeds BOTH Jaccard(candidate, own_prior)
        # and Jaccard(own_prior, other), so ranked withdrawal and cluster attribution
        # alone fail even though own_prior already carried 100% of candidate ∩ other.
        assert (
            content_similarity(candidate_fp, other_fp)[0]
            > content_similarity(candidate_fp, own_prior_fp)[0]
        )
        assert (
            content_similarity(candidate_fp, other_fp)[0]
            > content_similarity(own_prior_fp, other_fp)[0]
        )

        own_prior = _entry(
            agent_id=_id("a1a1a1a1"),
            composite=0.78,
            miner="5OwnerLineageA",
            coldkey="5OwnerColdA",
            sha256="a1" * 32,
            size_bytes=500000,
            content_fingerprint=own_prior_fp,
            first_seen=datetime(2026, 11, 25, 10, 0, 0, tzinfo=UTC),
        )
        other_same_day = _entry(
            agent_id=_id("b1b1b1b1"),
            composite=0.80,
            miner="5OtherOwnerB",
            coldkey="5OtherColdB",
            sha256="b1" * 32,
            size_bytes=502000,
            content_fingerprint=other_fp,
            first_seen=datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC),
        )

        decision = evaluate_duplicate_signals(
            agent_id=_id("a2a2a2a2"),
            miner_hotkey="5OwnerLineageA",
            miner_coldkey="5OwnerColdA",
            sha256="a2" * 32,
            composite=0.82,
            size_bytes=504000,
            content_fingerprint=candidate_fp,
            eligible=[other_same_day],
            eligible_history=[own_prior, other_same_day],
            submitted_at=datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC),
        )
        assert decision.held is False
        assert decision.duplicate_of is None
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "self_lineage"
        assert withdrawal.signal == "lexical"
        assert withdrawal.matched_agent_id == other_same_day.agent_id
        assert withdrawal.source_agent_id == own_prior.agent_id

    def test_same_lineage_padded_containment_exempted_by_predating_prior(
        self,
    ) -> None:
        """Lineage growth triggering containment on a smaller peer still withdraws."""
        shared = {f"core{i:012x}" for i in range(45)}
        old_surface = {f"old{i:013x}" for i in range(15)}
        other_surface = {f"oth{i:013x}" for i in range(1)}
        new_surface = {f"new{i:013x}" for i in range(25)}

        own_prior = _entry(
            agent_id=_id("a3a3a3a3"),
            composite=0.75,
            miner="5OwnerLineageA",
            coldkey="5OwnerColdA",
            sha256="a3" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(shared | old_surface),
            first_seen=datetime(2026, 11, 20, 12, 0, 0, tzinfo=UTC),
        )
        other_same_day = _entry(
            agent_id=_id("b3b3b3b3"),
            composite=0.79,
            miner="5OtherOwnerB",
            coldkey="5OtherColdB",
            sha256="b3" * 32,
            size_bytes=450000,
            content_fingerprint=_sk(shared | other_surface),
            first_seen=datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC),
        )

        decision = evaluate_duplicate_signals(
            agent_id=_id("a4a4a4a4"),
            miner_hotkey="5OwnerLineageA",
            miner_coldkey="5OwnerColdA",
            sha256="a4" * 32,
            composite=0.84,
            size_bytes=580000,
            content_fingerprint=_sk(shared | new_surface),
            eligible=[other_same_day],
            eligible_history=[own_prior, other_same_day],
            submitted_at=datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC),
        )
        assert decision.held is False
        assert decision.duplicate_of is None
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "self_lineage"
        assert withdrawal.source_agent_id == own_prior.agent_id

    def test_same_lineage_line_channel_evolution_exempted_by_predating_prior(
        self,
    ) -> None:
        """A module-split line-channel match still withdraws via predating lineage."""
        shared = {f"line{i:012x}" for i in range(80)}
        own_prior = _entry(
            agent_id=_id("a5a5a5a5"),
            composite=0.75,
            miner="5OwnerLineageA",
            coldkey="5OwnerColdA",
            sha256="a5" * 32,
            size_bytes=500000,
            content_fingerprint=_lsk(shared | {f"ol{i:014x}" for i in range(10)}),
            first_seen=datetime(2026, 11, 20, 12, 0, 0, tzinfo=UTC),
        )
        other_same_day = _entry(
            agent_id=_id("b5b5b5b5"),
            composite=0.79,
            miner="5OtherOwnerB",
            coldkey="5OtherColdB",
            sha256="b5" * 32,
            size_bytes=501000,
            content_fingerprint=_lsk(shared | {f"ot{i:014x}" for i in range(5)}),
            first_seen=datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC),
        )

        decision = evaluate_duplicate_signals(
            agent_id=_id("a6a6a6a6"),
            miner_hotkey="5OwnerLineageA",
            miner_coldkey="5OwnerColdA",
            sha256="a6" * 32,
            composite=0.81,
            size_bytes=502000,
            content_fingerprint=_lsk(shared | {f"nw{i:014x}" for i in range(6)}),
            eligible=[other_same_day],
            eligible_history=[own_prior, other_same_day],
            submitted_at=datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC),
        )
        assert decision.held is False
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "self_lineage"
        assert withdrawal.source_agent_id == own_prior.agent_id

    def test_same_lineage_via_owner_history_row_exempts_cross_era_or_live_prior(
        self,
    ) -> None:
        """An earlier-era, live, or in-flight ``owner_history`` prior exempts."""
        shared = {f"core{i:012x}" for i in range(80)}
        own_prior_row = OwnerHistoryRow(
            agent_id=_id("a7a7a7a7"),
            miner_hotkey="5OwnerLineageA",
            miner_coldkey="5OwnerColdA",
            first_seen=datetime(2026, 11, 18, 9, 0, 0, tzinfo=UTC),
            sha256="a7" * 32,
            size_bytes=500000,
            status=AgentStatus.LIVE,
            content_fingerprint=_sk(shared | {f"old{i:013x}" for i in range(10)}),
        )
        other_same_day = _entry(
            agent_id=_id("b7b7b7b7"),
            composite=0.80,
            miner="5OtherOwnerB",
            coldkey="5OtherColdB",
            sha256="b7" * 32,
            size_bytes=502000,
            content_fingerprint=_sk(shared | {f"oth{i:013x}" for i in range(5)}),
            first_seen=datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC),
        )
        kwargs = {
            "agent_id": _id("a8a8a8a8"),
            "miner_hotkey": "5OwnerLineageA",
            "miner_coldkey": "5OwnerColdA",
            "sha256": "a8" * 32,
            "composite": 0.82,
            "size_bytes": 504000,
            "content_fingerprint": _sk(shared | {f"new{i:013x}" for i in range(6)}),
            "eligible": [other_same_day],
            "eligible_history": [other_same_day],
            "submitted_at": datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC),
        }

        # Without owner_history (same-era scored pool misses LIVE / earlier-era rows),
        # the new generation is held against the same-day peer.
        assert evaluate_duplicate_signals(**kwargs).held is True

        decision = evaluate_duplicate_signals(**kwargs, owner_history=[own_prior_row])
        assert decision.held is False
        assert decision.duplicate_of is None
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "self_lineage"
        assert withdrawal.source_agent_id == own_prior_row.agent_id

    def test_owner_history_exact_byte_origin_withdraws_as_self_origin(self) -> None:
        """An earlier-era exact-byte row in ``owner_history`` yields self_origin."""
        own_prior_row = OwnerHistoryRow(
            agent_id=_id("a9a9a9a9"),
            miner_hotkey="5OwnerLineageA",
            miner_coldkey="5OwnerColdA",
            first_seen=datetime(2026, 11, 18, 9, 0, 0, tzinfo=UTC),
            sha256="f0" * 32,
            size_bytes=500000,
            status=AgentStatus.SCORED,
        )
        other_same_day = _entry(
            agent_id=_id("b9b9b9b9"),
            composite=0.80,
            miner="5OtherOwnerB",
            coldkey="5OtherColdB",
            sha256="f0" * 32,
            size_bytes=500000,
            first_seen=datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("aaaaaaaa"),
            miner_hotkey="5OwnerLineageA",
            miner_coldkey="5OwnerColdA",
            sha256="f0" * 32,
            composite=0.81,
            size_bytes=500000,
            eligible=[other_same_day],
            eligible_history=[other_same_day],
            owner_history=[own_prior_row],
            submitted_at=datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC),
        )
        assert decision.held is False
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "self_origin"
        assert withdrawal.signal == "exact_byte"
        assert withdrawal.source_agent_id == own_prior_row.agent_id

    def test_true_copy_from_other_owner_with_unrelated_prior_is_still_held(
        self,
    ) -> None:
        """An earlier unrelated lineage on the same hotkey never excuses a copy."""
        own_unrelated = OwnerHistoryRow(
            agent_id=_id("c1c1c1c1"),
            miner_hotkey="5OwnerLineageA",
            miner_coldkey="5OwnerColdA",
            first_seen=datetime(2026, 11, 18, 9, 0, 0, tzinfo=UTC),
            sha256="c1" * 32,
            size_bytes=500000,
            status=AgentStatus.SCORED,
            content_fingerprint=_sk({f"mine{i:012x}" for i in range(80)}),
        )
        other_code = {f"othr{i:012x}" for i in range(80)}
        other_same_day = _entry(
            agent_id=_id("d1d1d1d1"),
            composite=0.85,
            miner="5OtherOwnerB",
            coldkey="5OtherColdB",
            sha256="d1" * 32,
            size_bytes=502000,
            content_fingerprint=_sk(other_code),
            first_seen=datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("c2c2c2c2"),
            miner_hotkey="5OwnerLineageA",
            miner_coldkey="5OwnerColdA",
            sha256="c2" * 32,
            composite=0.86,
            size_bytes=503000,
            content_fingerprint=_sk(
                {f"othr{i:012x}" for i in range(78)}
                | {f"twk{i:013x}" for i in range(4)}
            ),
            eligible=[other_same_day],
            eligible_history=[other_same_day],
            owner_history=[own_unrelated],
            submitted_at=datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == other_same_day.agent_id
        assert decision.no_copy_opportunity is None

    def test_true_copy_stealing_other_owners_novel_additions_is_still_held(
        self,
    ) -> None:
        """An earlier shared base never excuses copying a private delta."""
        shared_core = {f"core{i:012x}" for i in range(150)}
        other_private = {f"priv{i:012x}" for i in range(6)}

        own_base = OwnerHistoryRow(
            agent_id=_id("c3c3c3c3"),
            miner_hotkey="5OwnerLineageA",
            miner_coldkey="5OwnerColdA",
            first_seen=datetime(2026, 11, 18, 9, 0, 0, tzinfo=UTC),
            sha256="c3" * 32,
            size_bytes=500000,
            status=AgentStatus.SCORED,
            content_fingerprint=_sk(shared_core),
        )
        other_fork = _entry(
            agent_id=_id("d3d3d3d3"),
            composite=0.88,
            miner="5OtherOwnerB",
            coldkey="5OtherColdB",
            sha256="d3" * 32,
            size_bytes=510000,
            content_fingerprint=_sk(shared_core | other_private),
            first_seen=datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC),
        )
        # Candidate copies all 6 of other_fork's novel shingles on top of shared_core
        # with minimal edits: even though 150/156 (>95%) of the overlap is in
        # own_base, 100% of other_fork's novel surface appears in the candidate.
        decision = evaluate_duplicate_signals(
            agent_id=_id("c4c4c4c4"),
            miner_hotkey="5OwnerLineageA",
            miner_coldkey="5OwnerColdA",
            sha256="c4" * 32,
            composite=0.89,
            size_bytes=520000,
            content_fingerprint=_sk(
                shared_core | other_private | {f"pad{i:013x}" for i in range(2)}
            ),
            eligible=[other_fork],
            eligible_history=[other_fork],
            owner_history=[own_base],
            submitted_at=datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == other_fork.agent_id
        assert decision.no_copy_opportunity is None

    def test_cross_owner_submission_is_held_and_ignores_foreign_owner_history(
        self,
    ) -> None:
        """A different owner cannot be exempted by someone else's predating lineage."""
        shared = {f"core{i:012x}" for i in range(80)}
        foreign_prior = OwnerHistoryRow(
            agent_id=_id("e1e1e1e1"),
            miner_hotkey="5OwnerLineageA",
            miner_coldkey="5OwnerColdA",
            first_seen=datetime(2026, 11, 18, 9, 0, 0, tzinfo=UTC),
            sha256="e1" * 32,
            size_bytes=500000,
            status=AgentStatus.SCORED,
            content_fingerprint=_sk(shared | {f"old{i:013x}" for i in range(10)}),
        )
        other_same_day = _entry(
            agent_id=_id("e2e2e2e2"),
            composite=0.84,
            miner="5OtherOwnerB",
            coldkey="5OtherColdB",
            sha256="e2" * 32,
            size_bytes=502000,
            content_fingerprint=_sk(shared | {f"oth{i:013x}" for i in range(5)}),
            first_seen=datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("e3e3e3e3"),
            miner_hotkey="5CrossOwnerC",
            miner_coldkey="5CrossColdC",
            sha256="e3" * 32,
            composite=0.85,
            size_bytes=503000,
            content_fingerprint=_sk(shared | {f"new{i:013x}" for i in range(6)}),
            eligible=[other_same_day],
            eligible_history=[other_same_day],
            # Defensive: even if a foreign row were passed in owner_history,
            # _same_owner rejects it.
            owner_history=[foreign_prior],
            submitted_at=datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == other_same_day.agent_id
        assert decision.no_copy_opportunity is None

    def test_cross_owner_origin_cannot_be_laundered_via_intermediate_own_copy(
        self,
    ) -> None:
        """An own copy predating only a relay cannot excuse copying an origin."""
        shared = {f"core{i:012x}" for i in range(80)}
        third_party_origin = _entry(
            agent_id=_id("f1f1f1f1"),
            composite=0.80,
            miner="5OriginOwnerX",
            coldkey="5OriginColdX",
            sha256="f1" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(shared),
            first_seen=datetime(2026, 11, 10, 8, 0, 0, tzinfo=UTC),
        )
        own_copy_after_origin = OwnerHistoryRow(
            agent_id=_id("f2f2f2f2"),
            miner_hotkey="5CopierOwnerA",
            miner_coldkey="5CopierColdA",
            first_seen=datetime(2026, 11, 20, 8, 0, 0, tzinfo=UTC),
            sha256="f2" * 32,
            size_bytes=501000,
            status=AgentStatus.SCORED,
            content_fingerprint=_sk(shared | {f"mid{i:013x}" for i in range(10)}),
        )
        later_relay = _entry(
            agent_id=_id("f3f3f3f3"),
            composite=0.83,
            miner="5RelayOwnerB",
            coldkey="5RelayColdB",
            sha256="f3" * 32,
            size_bytes=502000,
            content_fingerprint=_sk(shared | {f"rel{i:013x}" for i in range(5)}),
            first_seen=datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("f4f4f4f4"),
            miner_hotkey="5CopierOwnerA",
            miner_coldkey="5CopierColdA",
            sha256="f4" * 32,
            composite=0.84,
            size_bytes=503000,
            content_fingerprint=_sk(shared | {f"cnd{i:013x}" for i in range(6)}),
            eligible=[later_relay],
            eligible_history=[third_party_origin, later_relay],
            owner_history=[own_copy_after_origin],
            submitted_at=datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == third_party_origin.agent_id
        assert decision.no_copy_opportunity is None

    def test_postdating_same_owner_copy_cannot_exempt_true_copy(self) -> None:
        """An own upload arriving AFTER the other owner's agent is never an alibi."""
        shared = {f"core{i:012x}" for i in range(80)}
        other_first = _entry(
            agent_id=_id("f5f5f5f5"),
            composite=0.84,
            miner="5OtherOwnerB",
            coldkey="5OtherColdB",
            sha256="f5" * 32,
            size_bytes=500000,
            content_fingerprint=_sk(shared),
            first_seen=datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC),
        )
        own_after = OwnerHistoryRow(
            agent_id=_id("f6f6f6f6"),
            miner_hotkey="5CopierOwnerA",
            miner_coldkey="5CopierColdA",
            first_seen=datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC),
            sha256="f6" * 32,
            size_bytes=500000,
            status=AgentStatus.EVALUATING,
            content_fingerprint=_sk(shared),
        )
        decision = evaluate_duplicate_signals(
            agent_id=_id("f7f7f7f7"),
            miner_hotkey="5CopierOwnerA",
            miner_coldkey="5CopierColdA",
            sha256="f7" * 32,
            composite=0.85,
            size_bytes=501000,
            content_fingerprint=_sk(shared | {f"twk{i:013x}" for i in range(3)}),
            eligible=[other_first],
            eligible_history=[other_first],
            owner_history=[own_after],
            submitted_at=datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == other_first.agent_id
        assert decision.no_copy_opportunity is None

    def test_cardless_kmv_sketches_use_sample_max_as_observability_bound(
        self,
    ) -> None:
        """A card-less bottom-k sketch is treated as sampled, never complete.

        When ``card`` is omitted from a sketch, ``_kmv_bound`` must return
        ``max(members)`` rather than ``None`` so ``_channel_overlap_covered``
        restricts comparisons to the common exact window ``<= tau``. Without
        that bound, novel hashes in ``reference`` beyond ``max(candidate.m)``
        (which ``candidate``'s bottom-k sample cannot observe) would inflate
        ``ref_novel`` and dilute ``novel_share`` into a false withdrawal.
        """
        from ditto.api_server.scoring_gate import _channel_overlap_covered

        shared_with_prior = [f"{i:016x}" for i in range(19)]
        copied_novel = f"{19:016x}"
        unobservable_ref_novel = [f"{i:016x}" for i in range(20, 24)]

        # Card-less sketches: candidate truncates at 0x13 (copied_novel), so
        # 0x14..0x17 in reference are unobservable in candidate. Bounding by
        # tau = max(cand.m) = 0x13 keeps ref_novel = {0x13} (novel_share = 1.0)
        # instead of {0x13..0x17} (novel_share = 0.20), so coverage fails closed.
        cand_members = sorted([*shared_with_prior, copied_novel])
        ref_members = sorted(
            [*shared_with_prior, copied_novel, *unobservable_ref_novel]
        )
        prior_members = sorted([*shared_with_prior, f"{24:016x}"])

        cand_sketch = {
            "v": _FP_VERSION,
            "k": 20,
            "m": cand_members,
        }
        ref_sketch = {
            "v": _FP_VERSION,
            "k": 24,
            "m": ref_members,
        }
        prior_sketch = {
            "v": _FP_VERSION,
            "k": 20,
            "m": prior_members,
        }
        assert _channel_overlap_covered(cand_sketch, ref_sketch, prior_sketch) is False

        # Contrast: when explicit ``card <= k`` proves all three sketches are
        # complete (untruncated), 0x14..0x17 are truly absent from candidate,
        # so novel_share = 1/5 < 0.25 and explained_ratio = 19/20 >= 0.95.
        assert (
            _channel_overlap_covered(
                {**cand_sketch, "card": len(cand_members)},
                {**ref_sketch, "card": len(ref_members)},
                {**prior_sketch, "card": len(prior_members)},
            )
            is True
        )


class TestPublicReleaseOverlapExemption:
    """Independent sibling forks of a publicly released base must not hold.

    Models the 2026-12-12 ``sakura`` / ``Zero`` / ``quartz-47 v4`` incident:
    ``P`` is publicly released, unreleased sibling ``U`` forks ``P`` with small
    novel additions (making ``card(P) < ceil(card(U) * 1.15)`` so ``_withdraw_ranked``
    cannot use the padded-containment arm for ``(P, U)``), and large independent
    fork ``C`` adds substantial original code to ``P`` — triggering padded
    containment against ``U`` without copying any of ``U``'s novel surface.
    """

    def test_sibling_fork_padded_containment_exempted_by_published_base(self) -> None:
        """Large independent fork of a released base withdraws against sibling."""
        from ditto.api_server.scoring_gate import (
            _DEFAULT_CONTAINMENT_TOL,
            _DEFAULT_JACCARD_TOL,
            _copy_residual_is_padded,
            _lexical_strength,
        )

        # Bottom-k = 128 so C's 200 novel shingles push tau_C below U's 30 high-hash
        # novel shingles, reproducing containment(C, U) = 1.000 while P is smaller
        # than U so _copy_residual_is_padded(P, U) is False and
        # _lexical_strength(P, U) < _lexical_strength(C, U).
        k = 128
        base_win = {f"0000{i:012x}" for i in range(80)}
        u_novel_win = {f"f000{i:012x}" for i in range(30)}
        c_novel_win = {f"0001{i:012x}" for i in range(200)}

        base_lines = {f"0000{i:012x}" for i in range(80)}
        u_novel_lines = {f"f000{i:012x}" for i in range(30)}
        c_novel_lines = {f"0001{i:012x}" for i in range(200)}

        def _full_sk(win: set[str], lines: set[str]) -> dict:
            return {
                **_sk(win, k=k),
                "lines": {
                    "v": _LINE_VERSION,
                    "k": k,
                    "card": len(lines),
                    "m": sorted(lines)[:k],
                },
            }

        p_fp = _full_sk(base_win, base_lines)
        u_fp = _full_sk(base_win | u_novel_win, base_lines | u_novel_lines)
        c_fp = _full_sk(base_win | c_novel_win, base_lines | c_novel_lines)

        # Verify the exact failure mode that defeated _withdraw_ranked:
        assert _copy_residual_is_padded(p_fp, u_fp) is False
        assert _copy_residual_is_padded(c_fp, u_fp) is True
        assert _lexical_strength(
            p_fp,
            u_fp,
            jaccard_tol=_DEFAULT_JACCARD_TOL,
            containment_tol=_DEFAULT_CONTAINMENT_TOL,
        ) < _lexical_strength(
            c_fp,
            u_fp,
            jaccard_tol=_DEFAULT_JACCARD_TOL,
            containment_tol=_DEFAULT_CONTAINMENT_TOL,
        )

        published_base = _entry(
            agent_id=_id("041b8cac"),
            composite=0.72,
            miner="5QuartzOwner",
            coldkey="5QuartzCold",
            sha256="04" * 32,
            size_bytes=420000,
            content_fingerprint=p_fp,
            first_seen=datetime(2026, 12, 10, 4, 0, 0, tzinfo=UTC),
        )
        unreleased_sibling = _entry(
            agent_id=_id("9d772752"),
            composite=0.74,
            miner="5ZeroOwner",
            coldkey="5ZeroCold",
            sha256="9d" * 32,
            size_bytes=440000,
            content_fingerprint=u_fp,
            first_seen=datetime(2026, 12, 12, 10, 17, 5, tzinfo=UTC),
        )
        released_at = datetime(2026, 12, 12, 4, 28, 3, tzinfo=UTC)

        decision = evaluate_duplicate_signals(
            agent_id=_id("1abcc42a"),
            miner_hotkey="5SakuraOwner",
            miner_coldkey="5SakuraCold",
            sha256="1a" * 32,
            composite=0.94,
            size_bytes=820000,
            content_fingerprint=c_fp,
            eligible=[unreleased_sibling],
            eligible_history=[published_base, unreleased_sibling],
            public_source_releases=[
                _released(published_base, available_at=released_at)
            ],
            submitted_at=datetime(2026, 12, 12, 21, 53, 10, tzinfo=UTC),
        )
        assert decision.held is False
        assert decision.duplicate_of is None
        assert decision.reason is None
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "public_release"
        assert withdrawal.signal == "lexical"
        assert withdrawal.matched_agent_id == unreleased_sibling.agent_id
        assert withdrawal.source_agent_id == published_base.agent_id
        assert withdrawal.source_available_at == released_at

    def test_sibling_fork_line_only_match_exempted_by_published_base(self) -> None:
        """Line-channel-only padded containment also withdraws via public base."""
        k = 128
        base_lines = {f"0000{i:012x}" for i in range(80)}
        u_novel_lines = {f"f000{i:012x}" for i in range(30)}
        c_novel_lines = {f"0001{i:012x}" for i in range(200)}

        published_base = _entry(
            agent_id=_id("041b8ca1"),
            composite=0.72,
            miner="5QuartzOwner",
            coldkey="5QuartzCold",
            sha256="14" * 32,
            size_bytes=420000,
            content_fingerprint=_lsk(base_lines, k=k),
            first_seen=datetime(2026, 12, 10, 4, 0, 0, tzinfo=UTC),
        )
        unreleased_sibling = _entry(
            agent_id=_id("9d772753"),
            composite=0.74,
            miner="5ZeroOwner",
            coldkey="5ZeroCold",
            sha256="9e" * 32,
            size_bytes=440000,
            content_fingerprint=_lsk(base_lines | u_novel_lines, k=k),
            first_seen=datetime(2026, 12, 12, 10, 17, 5, tzinfo=UTC),
        )
        released_at = datetime(2026, 12, 12, 4, 28, 3, tzinfo=UTC)

        # Passed via public_release_candidates (e.g. a LIVE or earlier-era king).
        decision = evaluate_duplicate_signals(
            agent_id=_id("1abcc42b"),
            miner_hotkey="5SakuraOwner",
            miner_coldkey="5SakuraCold",
            sha256="1b" * 32,
            composite=0.94,
            size_bytes=820000,
            content_fingerprint=_lsk(base_lines | c_novel_lines, k=k),
            eligible=[unreleased_sibling],
            eligible_history=[unreleased_sibling],
            public_release_candidates=[
                replace(published_base, status=AgentStatus.LIVE)
            ],
            public_source_releases=[
                _released(published_base, available_at=released_at)
            ],
            submitted_at=datetime(2026, 12, 12, 21, 53, 10, tzinfo=UTC),
        )
        assert decision.held is False
        withdrawal = decision.no_copy_opportunity
        assert withdrawal is not None
        assert withdrawal.kind == "public_release"
        assert withdrawal.signal == "lexical"
        assert withdrawal.matched_agent_id == unreleased_sibling.agent_id
        assert withdrawal.source_agent_id == published_base.agent_id
        assert withdrawal.source_available_at == released_at

    def test_sibling_fork_stealing_unreleased_novel_additions_is_still_held(
        self,
    ) -> None:
        """Stealing an unreleased sibling's private delta on top of P still holds."""
        base_shingles = {f"0000{i:012x}" for i in range(80)}
        u_private = {f"0001{i:012x}" for i in range(30)}
        c_extra = {f"0002{i:012x}" for i in range(80)}

        published_base = _entry(
            agent_id=_id("041b8ca2"),
            composite=0.72,
            miner="5QuartzOwner",
            coldkey="5QuartzCold",
            sha256="24" * 32,
            size_bytes=420000,
            content_fingerprint=_sk(base_shingles),
            first_seen=datetime(2026, 12, 10, 4, 0, 0, tzinfo=UTC),
        )
        unreleased_sibling = _entry(
            agent_id=_id("9d772754"),
            composite=0.78,
            miner="5ZeroOwner",
            coldkey="5ZeroCold",
            sha256="9f" * 32,
            size_bytes=450000,
            content_fingerprint=_sk(base_shingles | u_private),
            first_seen=datetime(2026, 12, 12, 10, 17, 5, tzinfo=UTC),
        )
        released_at = datetime(2026, 12, 12, 4, 28, 3, tzinfo=UTC)

        # Candidate copies U's private shingles in addition to P + extra.
        decision = evaluate_duplicate_signals(
            agent_id=_id("1abcc42c"),
            miner_hotkey="5CopierOwner",
            miner_coldkey="5CopierCold",
            sha256="1c" * 32,
            composite=0.88,
            size_bytes=700000,
            content_fingerprint=_sk(base_shingles | u_private | c_extra),
            eligible=[unreleased_sibling],
            eligible_history=[published_base, unreleased_sibling],
            public_source_releases=[
                _released(published_base, available_at=released_at)
            ],
            submitted_at=datetime(2026, 12, 12, 21, 53, 10, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == unreleased_sibling.agent_id
        assert decision.no_copy_opportunity is None

    def test_dual_absorption_of_published_and_unrelated_unreleased_is_still_held(
        self,
    ) -> None:
        """Absorbing published P cannot launder copying an unrelated unreleased U."""
        p_shingles = {f"pub0{i:012x}" for i in range(80)}
        u_shingles = {f"sec0{i:012x}" for i in range(60)}
        c_extra = {f"cnd0{i:012x}" for i in range(40)}

        published = _entry(
            agent_id=_id("041b8ca3"),
            composite=0.72,
            miner="5PublicOwner",
            coldkey="5PublicCold",
            sha256="34" * 32,
            size_bytes=420000,
            content_fingerprint=_sk(p_shingles),
            first_seen=datetime(2026, 12, 10, 4, 0, 0, tzinfo=UTC),
        )
        unreleased = _entry(
            agent_id=_id("9d772755"),
            composite=0.85,
            miner="5OwnerB",
            coldkey="5ColdB",
            sha256="a0" * 32,
            size_bytes=460000,
            content_fingerprint=_sk(u_shingles),
            first_seen=datetime(2026, 12, 12, 10, 17, 5, tzinfo=UTC),
        )
        released_at = datetime(2026, 12, 12, 4, 28, 3, tzinfo=UTC)

        decision = evaluate_duplicate_signals(
            agent_id=_id("1abcc42d"),
            miner_hotkey="5OwnerC",
            miner_coldkey="5ColdC",
            sha256="1d" * 32,
            composite=0.86,
            size_bytes=820000,
            content_fingerprint=_sk(p_shingles | u_shingles | c_extra),
            eligible=[published, unreleased],
            eligible_history=[published, unreleased],
            public_source_releases=[_released(published, available_at=released_at)],
            submitted_at=datetime(2026, 12, 12, 21, 53, 10, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == unreleased.agent_id
        assert decision.no_copy_opportunity is None

    def test_published_base_released_after_upload_is_still_held(self) -> None:
        """A base released AFTER candidate upload cannot excuse sibling overlap."""
        k = 128
        base_win = {f"0000{i:012x}" for i in range(80)}
        u_novel_win = {f"f000{i:012x}" for i in range(30)}
        c_novel_win = {f"0001{i:012x}" for i in range(200)}

        published_base = _entry(
            agent_id=_id("041b8ca4"),
            composite=0.72,
            miner="5QuartzOwner",
            coldkey="5QuartzCold",
            sha256="44" * 32,
            size_bytes=420000,
            content_fingerprint=_sk(base_win, k=k),
            first_seen=datetime(2026, 12, 10, 4, 0, 0, tzinfo=UTC),
        )
        unreleased_sibling = _entry(
            agent_id=_id("9d772756"),
            composite=0.74,
            miner="5ZeroOwner",
            coldkey="5ZeroCold",
            sha256="a1" * 32,
            size_bytes=440000,
            content_fingerprint=_sk(base_win | u_novel_win, k=k),
            first_seen=datetime(2026, 12, 12, 10, 17, 5, tzinfo=UTC),
        )
        # Released strictly AFTER candidate submission.
        released_after = datetime(2026, 12, 13, 4, 28, 3, tzinfo=UTC)

        decision = evaluate_duplicate_signals(
            agent_id=_id("1abcc42e"),
            miner_hotkey="5EarlyUploader",
            miner_coldkey="5EarlyCold",
            sha256="1e" * 32,
            composite=0.94,
            size_bytes=820000,
            content_fingerprint=_sk(base_win | c_novel_win, k=k),
            eligible=[unreleased_sibling],
            eligible_history=[published_base, unreleased_sibling],
            public_source_releases=[
                _released(published_base, available_at=released_after)
            ],
            submitted_at=datetime(2026, 12, 12, 21, 53, 10, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == unreleased_sibling.agent_id
        assert decision.no_copy_opportunity is None

    def test_window_and_line_both_fired_requires_both_channels_covered(self) -> None:
        """Covering only the window channel does not excuse stolen line shingles."""
        k = 128
        base_win = {f"0000{i:012x}" for i in range(80)}
        u_novel_win = {f"f000{i:012x}" for i in range(30)}
        c_novel_win = {f"0001{i:012x}" for i in range(200)}

        # On the line channel, C copies U's private lines (which sit in <= tau).
        base_lines = {f"0000{i:012x}" for i in range(80)}
        u_private_lines = {f"0000f{i:011x}" for i in range(30)}
        c_extra_lines = {f"0002{i:012x}" for i in range(80)}

        def _full_sk(win: set[str], lines: set[str]) -> dict:
            return {
                **_sk(win, k=k),
                "lines": {
                    "v": _LINE_VERSION,
                    "k": _MINHASH_K,
                    "card": len(lines),
                    "m": sorted(lines)[:_MINHASH_K],
                },
            }

        published_base = _entry(
            agent_id=_id("041b8ca5"),
            composite=0.72,
            miner="5QuartzOwner",
            coldkey="5QuartzCold",
            sha256="54" * 32,
            size_bytes=420000,
            content_fingerprint=_full_sk(base_win, base_lines),
            first_seen=datetime(2026, 12, 10, 4, 0, 0, tzinfo=UTC),
        )
        unreleased_sibling = _entry(
            agent_id=_id("9d772757"),
            composite=0.74,
            miner="5ZeroOwner",
            coldkey="5ZeroCold",
            sha256="a2" * 32,
            size_bytes=440000,
            content_fingerprint=_full_sk(
                base_win | u_novel_win, base_lines | u_private_lines
            ),
            first_seen=datetime(2026, 12, 12, 10, 17, 5, tzinfo=UTC),
        )
        released_at = datetime(2026, 12, 12, 4, 28, 3, tzinfo=UTC)

        decision = evaluate_duplicate_signals(
            agent_id=_id("1abcc42f"),
            miner_hotkey="5LineCopier",
            miner_coldkey="5LineCopierCold",
            sha256="1f" * 32,
            composite=0.94,
            size_bytes=820000,
            content_fingerprint=_full_sk(
                base_win | c_novel_win, base_lines | u_private_lines | c_extra_lines
            ),
            eligible=[unreleased_sibling],
            eligible_history=[published_base, unreleased_sibling],
            public_source_releases=[
                _released(published_base, available_at=released_at)
            ],
            submitted_at=datetime(2026, 12, 12, 21, 53, 10, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == unreleased_sibling.agent_id
        assert decision.no_copy_opportunity is None

    def test_small_private_delta_copy_on_published_base_still_holds(self) -> None:
        """A small private delta (<5% of U) still holds via the novel_share guard.

        Even though ``explained_ratio = 150/156 (>95%)`` and
        ``len(unexplained) = 6 (<=7)``, 100% of ``U``'s novel surface relative
        to ``P`` appears in ``C`` (``novel_share = 1.0 >= 0.25``), so public
        release overlap coverage must not withdraw the hold.
        """
        base_shingles = {f"0000{i:012x}" for i in range(150)}
        u_private = {f"0001{i:012x}" for i in range(6)}

        published_base = _entry(
            agent_id=_id("041b8ca6"),
            composite=0.72,
            miner="5QuartzOwner",
            coldkey="5QuartzCold",
            sha256="64" * 32,
            size_bytes=420000,
            content_fingerprint=_sk(base_shingles),
            first_seen=datetime(2026, 12, 10, 4, 0, 0, tzinfo=UTC),
        )
        unreleased_sibling = _entry(
            agent_id=_id("9d772758"),
            composite=0.80,
            miner="5ZeroOwner",
            coldkey="5ZeroCold",
            sha256="a3" * 32,
            size_bytes=430000,
            content_fingerprint=_sk(base_shingles | u_private),
            first_seen=datetime(2026, 12, 12, 10, 17, 5, tzinfo=UTC),
        )
        released_at = datetime(2026, 12, 12, 4, 28, 3, tzinfo=UTC)

        decision = evaluate_duplicate_signals(
            agent_id=_id("1abcc430"),
            miner_hotkey="5DeltaCopier",
            miner_coldkey="5DeltaCopierCold",
            sha256="20" * 32,
            composite=0.81,
            size_bytes=435000,
            content_fingerprint=_sk(
                base_shingles | u_private | {f"0002{i:012x}" for i in range(2)}
            ),
            eligible=[unreleased_sibling],
            eligible_history=[published_base, unreleased_sibling],
            public_source_releases=[
                _released(published_base, available_at=released_at)
            ],
            submitted_at=datetime(2026, 12, 12, 21, 53, 10, tzinfo=UTC),
        )
        assert decision.held is True
        assert decision.duplicate_of == unreleased_sibling.agent_id
        assert decision.no_copy_opportunity is None


class TestPartialHolds:
    """A partial fingerprint may raise a suspicion. It never excuses or clears."""

    _SHARED = frozenset(f"{i:016x}" for i in range(30))
    _CORPUS = reference_corpus_provenance()["corpus_id"]

    def _full(self, values: frozenset[str] = _SHARED) -> dict:
        return {**_sk(set(values)), "corpus": self._CORPUS}

    def _partial(self, values: frozenset[str] = _SHARED) -> dict:
        return {"partial": self._full(values), "languages": {}}

    def _decide(
        self, fingerprint: dict | None, *, on: bool = True, **kwargs: object
    ) -> ReviewDecision:
        return evaluate_duplicate_signals(
            **{
                "agent_id": uuid4(),
                "submitted_at": _CHALLENGER_SEEN,
                "miner_hotkey": "5Challenger",
                "sha256": "bb" * 32,
                "composite": 0.8,
                "size_bytes": 524288,
                "content_fingerprint": fingerprint,
                "partial_holds": on,
                **kwargs,
            }
        )

    def test_it_is_switched_off(self) -> None:
        assert PARTIAL_HOLDS_ENABLED is False

    @pytest.mark.parametrize("side", ["candidate", "reference", "both"])
    def test_a_match_holds_only_when_switched_on(self, side: str) -> None:
        candidate = self._full() if side == "reference" else self._partial()
        incumbent = _entry(
            composite=0.4,
            size_bytes=9_000_000,
            content_fingerprint=self._full()
            if side == "candidate"
            else self._partial(),
        )
        assert self._decide(candidate, on=False, eligible=[incumbent]).held is False
        decision = self._decide(candidate, eligible=[incumbent])
        assert decision.held is True
        assert decision.duplicate_of == incumbent.agent_id
        assert (decision.reason or "").endswith("; partial fingerprint")

    def test_a_partial_non_match_changes_nothing(self) -> None:
        other = frozenset(f"{i:016x}" for i in range(100, 130))
        incumbent = _entry(composite=0.4, content_fingerprint=self._full(other))
        for on in (False, True):
            decision = self._decide(self._partial(), on=on, eligible=[incumbent])
            assert decision == ReviewDecision(held=False)

    @pytest.mark.parametrize("alibi", ["public_release", "self_lineage"])
    @pytest.mark.parametrize("complete", [True, False])
    @pytest.mark.parametrize("candidate_partial", [True, False])
    def test_only_a_complete_fingerprint_excuses(
        self, alibi: str, complete: bool, candidate_partial: bool
    ) -> None:
        released = alibi == "public_release"
        excuse = _entry(
            miner="5Published" if released else "5Challenger",
            composite=0.1,
            size_bytes=1,
            content_fingerprint=self._full() if complete else self._partial(),
            first_seen=_FIRST_SEEN - timedelta(days=2),
        )
        incumbent = _entry(composite=0.4, content_fingerprint=self._full())
        decision = self._decide(
            self._partial() if candidate_partial else self._full(),
            eligible=[incumbent],
            eligible_history=[excuse],
            owner_history=[] if released else [excuse],
            public_release_candidates=[excuse] if released else [],
            public_source_releases=[
                PublicSourceRelease(agent_id=excuse.agent_id, available_at=_FIRST_SEEN)
            ]
            if released
            else [],
        )
        assert decision.held is not complete

    def test_the_hold_names_the_prompt_overlap(self) -> None:
        prompt = {**self._full(), "v": "p2"}
        incumbent = _entry(
            composite=0.4,
            content_fingerprint=self._partial(),
            prompt_fingerprint=prompt,
        )
        decision = self._decide(
            self._full(), eligible=[incumbent], prompt_fingerprint=prompt
        )
        assert "prompt jaccard 1.000" in (decision.reason or "")

    def test_a_complete_match_is_reported_first(self) -> None:
        partial = _entry(composite=0.4, content_fingerprint=self._partial())
        complete = _entry(
            composite=0.4,
            content_fingerprint=self._full(),
            first_seen=_FIRST_SEEN + timedelta(minutes=5),
        )
        decision = self._decide(self._full(), eligible=[partial, complete])
        assert decision.duplicate_of == complete.agent_id
        assert "partial" not in (decision.reason or "")

    def test_the_size_fallback_still_applies(self) -> None:
        incumbent = _entry(composite=0.8, content_fingerprint=self._partial())
        missing = _entry(composite=0.8, content_fingerprint=None)
        for on in (False, True):
            for reference in (incumbent, missing):
                decision = self._decide(None, on=on, eligible=[reference])
                assert decision.held is True
                assert (decision.reason or "").startswith("near-duplicate")
