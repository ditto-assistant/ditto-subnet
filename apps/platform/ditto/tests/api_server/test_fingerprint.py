"""Unit tests for the content fingerprint :mod:`ditto.api_server.fingerprint`."""

from __future__ import annotations

import gzip
import io
import tarfile
from array import array

import pytest

import ditto.api_server.fingerprint as fingerprint_module
from ditto.api_server.fingerprint import (
    _FP_VERSION,
    _MAX_MEMBERS,
    _MINHASH_K,
    _extract_string_literals,
    _file_shingles,
    _line_shingles,
    _normalized_source_shingles,
    _prompt_shingles,
    compute_content_fingerprint,
    compute_embedding_input,
    compute_normalized_source_hash,
    compute_prompt_fingerprint,
    content_similarity,
    partial_sketch,
    to_current_corpus,
)

# A substantial prompt (>= _PROMPT_MIN_WORDS words) so it qualifies as prompt-like.
_PROMPT = (
    "You are a helpful memory assistant. Always search the user's stored notes "
    "before answering, cite the source note id, and never fabricate a fact that "
    "is not present in the retrieved context."
)


def _agent_src(prompt: str, prefix: str = "f", n_fns: int = 6) -> bytes:
    """A Rust file that embeds ``prompt`` as a raw-string const plus some code."""
    return (
        b'const SYSTEM_PROMPT: &str = r#"'
        + prompt.encode()
        + b'"#;\n'
        + _rust_file(n_fns, prefix)
    )


def _tar_gz(files: dict[str, bytes]) -> bytes:
    """Pack ``{name: bytes}`` into a gzipped tar and return the bytes."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _rust_file(n_fns: int, prefix: str = "f") -> bytes:
    """A plausibly-sized Rust source file with ``n_fns`` small functions."""
    body = "\n".join(
        f"fn {prefix}{i}(x: i64) -> i64 {{\n    let y = x + {i};\n    y * 2\n}}"
        for i in range(n_fns)
    )
    return body.encode()


def _jaccard(a: dict | None, b: dict | None) -> float:
    return content_similarity(a, b)[0]


def _containment(a: dict | None, b: dict | None) -> float:
    return content_similarity(a, b)[1]


def _reference_array(shingles: set[str]) -> array[int]:
    return array("Q", sorted(int(shingle, 16) for shingle in shingles))


def _install_reference_fixture(
    monkeypatch: pytest.MonkeyPatch, baseline: bytes
) -> None:
    references = {
        "lexical": _reference_array(set(_file_shingles(baseline))),
        "normalized": _reference_array(set(_normalized_source_shingles(baseline))),
        "prompt": _reference_array(set(_prompt_shingles(baseline))),
        "line": _reference_array(set(_line_shingles(baseline))),
    }
    monkeypatch.setattr(
        fingerprint_module, "_reference_shingles", references.__getitem__
    )


class TestNormalizedSourceHash:
    """exact-repack hash: cosmetic repackaging normalizes to the same hash,
    genuinely different source does not, and string literals are preserved."""

    def test_only_regular_files_and_empty_none(self) -> None:
        assert compute_normalized_source_hash(b"not a tarball") is None
        assert compute_normalized_source_hash(_tar_gz({})) is None
        # a tar of only comments/whitespace normalizes to empty -> None
        only_comment = _tar_gz({"x.rs": b"// just a comment\n"})
        assert compute_normalized_source_hash(only_comment) is None


class TestComputeContentFingerprint:
    def test_member_flood_is_bounded(self) -> None:
        # One member past the limit proves the CPU-DoS guard trips at its boundary;
        # generating substantially more headers only makes the test itself slow.
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for i in range(_MAX_MEMBERS + 1):
                di = tarfile.TarInfo(name=f"d{i}/")
                di.type = tarfile.DIRTYPE
                tar.addfile(di)
        assert compute_content_fingerprint(buf.getvalue()) is None

    def test_unreadable_or_empty_returns_none(self) -> None:
        assert compute_content_fingerprint(b"not a tarball") is None
        assert compute_content_fingerprint(gzip.compress(b"plain gzip, no tar")) is None
        assert compute_content_fingerprint(_tar_gz({})) is None
        assert compute_content_fingerprint(_tar_gz({"blank": b"\n  \n\t\n"})) is None


class TestLineSubSketch:
    """The ``lines`` sub-sketch survives a module split that breaks 4-line windows.

    Production 2026-10-03: ira-1 ``4d44841b`` was lets_638 ``8d3208ad`` split
    from one file into ~30 modules with every call rewritten as
    ``_mod.name(``. The window channel measured 0.55 / 0.73; exact line
    Jaccard was 0.908.
    """

    @staticmethod
    def _monolith(n: int = 60) -> dict[str, bytes]:
        body = "\n".join(
            f"def handler_{i}(payload, context):\n"
            f"    value = normalize_payload_field(payload, 'field_{i}')\n"
            f"    return compose_response_for(context, value, weight={i})\n"
            for i in range(n)
        )
        return {"agent.py": body.encode()}

    @staticmethod
    def _split(n: int = 60, modules: int = 6) -> dict[str, bytes]:
        files: dict[str, list[str]] = {}
        for i in range(n):
            mod = f"pkg/part_{i % modules}.py"
            lines = files.setdefault(
                mod,
                [
                    "import pkg.normalize as _normalize",
                    "import pkg.compose as _compose",
                ],
            )
            lines += [
                f"def handler_{i}(payload, context):",
                "    # moved from agent.py",
                f"    value = _normalize.normalize_payload_field(payload, 'field_{i}')",
                f"    return _compose.compose_response_for(context, value, weight={i})",
                "",
            ]
        return {name: "\n".join(body).encode() for name, body in files.items()}

    def test_line_cap_keeps_the_window_sketch(self, monkeypatch) -> None:
        # 60 distinct lines make 57 four-line windows: only the line set overflows.
        monkeypatch.setattr(fingerprint_module, "_MAX_SHINGLES", 58)
        many_lines = b"\n".join(b"x" * 40 + str(i).encode() for i in range(60))
        fp = compute_content_fingerprint(_tar_gz({"a.py": many_lines}))
        assert fp is not None
        assert fp["card"] > 0
        assert fp["lines"]["m"] == [] and fp["lines"]["card"] == 0


class TestReferenceAwareFingerprints:
    _BASELINE_PROMPT = (
        "Follow the common starter workflow, load the supplied inputs, validate "
        "each required field, and return the standard structured response safely."
    )
    _CUSTOM_A_PROMPT = (
        "Rank memories using lunar distance and retain only evidence tied to the "
        "current conversation before composing a concise grounded answer."
    )
    _CUSTOM_B_PROMPT = (
        "Build a graph of recent entities, traverse verified relationships twice, "
        "then summarize the strongest supported path without adding assumptions."
    )

    @staticmethod
    def _source(tag: str, prompt: str) -> bytes:
        lines = "\n".join(
            f"{tag}_operation_{i} produces_{tag}_{i} from_{tag}_{i + 1}"
            for i in range(80)
        )
        return f'const PROMPT: &str = r#"{prompt}"#;\n{lines}\n'.encode()


class TestContentSimilarity:
    def _sk(self, vals: set[str]) -> dict:
        return {
            "v": _FP_VERSION,
            "k": _MINHASH_K,
            "card": len(vals),
            "m": sorted(vals)[:_MINHASH_K],
        }


class TestExtractStringLiterals:
    def test_escaped_quote_does_not_end_literal(self) -> None:
        assert list(_extract_string_literals(r'"a\"b"')) == ['a"b']


class TestComputePromptFingerprint:
    def test_prompt_sketch_never_matches_lexical(self) -> None:
        # Distinct channels: a prompt sketch and a content sketch must not compare
        # (different ``v``), even by accident.
        tar = _tar_gz({"src/lib.rs": _agent_src(_PROMPT)})
        prompt = compute_prompt_fingerprint(tar)
        lexical = compute_content_fingerprint(tar)
        assert content_similarity(prompt, lexical) == (0.0, 0.0)

    def test_empty_and_unreadable_yield_none(self) -> None:
        assert compute_prompt_fingerprint(_tar_gz({})) is None
        assert compute_prompt_fingerprint(b"not a tarball") is None


class TestComputeEmbeddingInput:
    def test_empty_and_unreadable_yield_none(self) -> None:
        assert compute_embedding_input(_tar_gz({})) is None
        assert compute_embedding_input(b"not a tarball") is None
        only_comment = _tar_gz({"x.rs": b"// only a comment\n"})
        assert compute_embedding_input(only_comment) is None


class TestToCurrentCorpus:
    """An older sketch, minus what became public, is the recomputed sketch."""

    @staticmethod
    def _use_reference(
        monkeypatch: pytest.MonkeyPatch, corpus: str, public: set[str]
    ) -> None:
        values = array("Q", sorted(int(h, 16) for h in public))
        monkeypatch.setattr(
            fingerprint_module, "_reference_shingles", lambda _c: values
        )
        monkeypatch.setattr(fingerprint_module, "_reference_corpus_id", lambda: corpus)

    @pytest.mark.parametrize("n_fns", [20, 400])
    def test_matches_a_recompute_after_the_kit_grew(
        self, monkeypatch: pytest.MonkeyPatch, n_fns: int
    ) -> None:
        shipped = _rust_file(n_fns, "authored")
        kit_file = _rust_file(n_fns // 4, "kit")
        tar = _tar_gz({"a.rs": shipped, "b.rs": kit_file})
        self._use_reference(monkeypatch, "old", set())
        before = compute_content_fingerprint(tar)
        public = set(_file_shingles(kit_file)) | set(_line_shingles(kit_file))
        self._use_reference(monkeypatch, "new", public)
        after = compute_content_fingerprint(tar)
        assert before is not None and after is not None
        assert before["m"] != after["m"]

        for converted, recomputed in (
            (to_current_corpus(before), after),
            (to_current_corpus(before["lines"]), after["lines"]),
        ):
            assert converted is not None and converted["corpus"] == "new"
            assert converted["m"] == recomputed["m"][: len(converted["m"])]
            assert abs(converted["card"] - recomputed["card"]) <= (
                0 if before["card"] <= _MINHASH_K else recomputed["card"] * 0.1
            )
        assert content_similarity(before, after) == (1.0, 1.0)
        # The nested line sketch travels with its parent.
        assert (to_current_corpus(before) or {})["lines"]["corpus"] == "new"

    def test_current_and_unknown_sketches_are_returned_unchanged(self) -> None:
        corpus = fingerprint_module._reference_corpus_id()
        current = {"v": _FP_VERSION, "corpus": corpus, "k": 256, "card": 1, "m": []}
        unknown = {"v": "zz", "corpus": "old", "k": 256, "card": 1, "m": ["0" * 16]}
        assert to_current_corpus(current) is current
        assert to_current_corpus(unknown) is unknown
        assert to_current_corpus(None) is None

    def test_a_sketch_that_was_nearly_all_kit_is_not_compared(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hashes = [f"{i:016x}" for i in range(20)]
        old = {"v": _FP_VERSION, "corpus": "old", "k": 256, "card": 20, "m": hashes}
        self._use_reference(monkeypatch, "new", set(hashes[:15]))
        converted = to_current_corpus(old)
        assert converted is not None
        assert (converted["card"], converted["m"]) == (5, [])
        assert content_similarity(old, old | {"corpus": "older"}) == (0.0, 0.0)


class TestPartialFingerprint:
    """An archive over a work guard is described in part, and only on request."""

    @pytest.fixture(autouse=True)
    def _small_guards(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(fingerprint_module, "_MAX_FILE_BYTES", 20_000)
        monkeypatch.setattr(fingerprint_module, "_MAX_TOTAL_BYTES", 40_000)

    def test_one_large_file_does_not_hide_the_rest(self) -> None:
        source = _rust_file(40, "authored")
        plain = compute_content_fingerprint(_tar_gz({"a.rs": source}))
        assert plain is not None and plain["m"]
        for files in (
            {"a.rs": source, "big.bin": b"x" * 30_000},
            {"big.bin": b"x" * 30_000, "a.rs": source},
        ):
            stored = compute_content_fingerprint(_tar_gz(files))
            sketch = partial_sketch(stored)
            assert sketch is not None
            assert sketch["m"] == plain["m"]
            assert sketch["lines"]["m"] == plain["lines"]["m"]

    def test_the_smallest_files_are_kept_when_the_total_is_exceeded(self) -> None:
        source = _rust_file(40, "authored")
        filler = {f"{i}.txt": bytes([65 + i]) * 15_000 for i in range(5)}
        stored = compute_content_fingerprint(_tar_gz({**filler, "z.rs": source}))
        sketch = partial_sketch(stored)
        plain = compute_content_fingerprint(_tar_gz({"z.rs": source}))
        assert sketch is not None and plain is not None
        assert set(plain["lines"]["m"]) <= set(sketch["lines"]["m"])

    def test_scanning_stops_before_an_archive_expands_without_bound(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(fingerprint_module, "_MAX_SCAN_BYTES", 50_000)
        archive = _tar_gz(
            {"bomb": b"\0" * 200_000, "after.rs": _rust_file(40, "authored")}
        )
        assert compute_content_fingerprint(archive) is None

    def test_a_file_across_the_scan_limit_is_not_read(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = _rust_file(40, "authored")
        archive = _tar_gz(
            {
                "a.rs": first,
                "across.rs": _rust_file(40, "beyond"),
                "big.bin": b"x" * 30_000,
            }
        )
        monkeypatch.setattr(fingerprint_module, "_MAX_SCAN_BYTES", len(first) + 2_000)
        sketch = partial_sketch(compute_content_fingerprint(archive))
        plain = compute_content_fingerprint(_tar_gz({"a.rs": first}))
        assert sketch is not None and plain is not None
        assert sketch["lines"]["m"] == plain["lines"]["m"]

    def test_other_readers_see_no_fingerprint(self) -> None:
        source = _rust_file(40, "authored")
        stored = compute_content_fingerprint(
            _tar_gz({"a.rs": source, "big.bin": b"x" * 30_000})
        )
        plain = compute_content_fingerprint(_tar_gz({"a.rs": source}))
        assert stored is not None
        assert not {"v", "m", "corpus", "card", "lines"} & set(stored)
        assert content_similarity(stored, plain) == (0.0, 0.0)
        assert content_similarity(stored, stored) == (0.0, 0.0)
        assert partial_sketch(plain) is None and partial_sketch(None) is None
