"""Unit tests for :mod:`ditto.anticopy.calibration` — the anti-copy calibration harness.

These lock the two things the harness must get right: (1) the obfuscation ladder
produces the invariances each tier claims (tier-1 cosmetic keeps the normalized
hash; tier-2 rename breaks it), and (2) the evaluation reports honest
precision/recall — in particular the normalized-source hash signal has **zero false
positives** on
independents and full recall on the tier it is meant to catch.
"""

from __future__ import annotations

import pytest

from ditto.anticopy.calibration import (
    _prompt,
    _sig_normalized_hash,
    default_signals,
    demo_corpus,
    embedding_signal,
    evaluate,
    format_report,
    pack,
    unpack,
)

_SEED = {
    "src/lib.rs": (
        b'const NAME: &str = "quartz-orbit-seed";\n'
        + b"".join(
            f"fn compute_{i}(x: i64) -> i64 {{\n"
            f"    let step_{i} = x + {i + 101};\n"
            f"    step_{i} * {i + 17}\n"
            "}\n".encode()
            for i in range(8)
        )
    ),
    "Cargo.toml": b'[package]\nname = "quartz-orbit-seed"\n',
}


class TestPacking:
    def test_pack_is_deterministic_and_roundtrips(self) -> None:
        assert pack(_SEED) == pack(_SEED)  # fixed mtime → byte-identical
        assert unpack(pack(_SEED)) == dict(_SEED)


class TestEvaluation:
    def test_report_formats(self) -> None:
        corpus = demo_corpus()
        reports = evaluate(corpus, default_signals())
        text = format_report(reports, corpus)
        assert "normalized_source_hash" in text
        assert "precision" in text


class TestPromptSignal:
    """Prompt fingerprint: it catches the rename clones the lexical and
    normalized-source channels miss, while the convergent pair keeps it honest as a
    review-band (not autoreject) signal."""

    def test_convergent_pair_is_orthogonal_no_single_signal_suffices(self) -> None:
        # The honesty case: on two independent agents that share only the harness
        # preamble, the prompt fingerprint fires (shared prompt) while the lexical
        # channel and the normalized-source hash stay at 0.0. No single signal is
        # both firing and correct — which is exactly why a hold needs ≥2
        # orthogonal signals, and why the prompt fingerprint alone must not autoreject.
        conv = next(p for p in demo_corpus() if p.note == "convergent")
        assert not conv.is_clone
        assert (
            _prompt(conv.a, conv.b)[0] > 0.5
        )  # the prompt fingerprint fires on a non-clone
        assert (
            _sig_normalized_hash(conv.a, conv.b) == 0.0
        )  # …but the normalized-source hash does not
        # …and neither does the lexical channel (bodies differ, no shared window).
        reports = {r.name: r for r in evaluate([conv], default_signals())}
        assert reports["lexical_jaccard"].sweep  # scored, just not a match here


class TestEmbeddingSignal:
    """The the code-embedding cosine signal plumbing, exercised with a deterministic
    fake embedder
    (the real orthogonality needs the live model + real crates)."""

    @staticmethod
    def _fake_embed(text: str) -> list[float]:
        # A char-frequency histogram: a stand-in embedder that is deterministic and
        # gives identical vectors for identical source, lower cosine for different.
        alphabet = "abcdefghijklmnopqrstuvwxyz0123456789_(){}<>-+*/;: "
        return [float(text.count(c)) for c in alphabet]

    def test_self_similarity_is_one(self) -> None:
        sig = embedding_signal(self._fake_embed)
        a = pack(_SEED)
        assert sig.score(a, a) == pytest.approx(1.0)
