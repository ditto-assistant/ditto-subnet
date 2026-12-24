"""``ditto generator``: signing wire format, packaging, rehearsal, upload flow."""

from __future__ import annotations

import argparse
import hashlib
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import bittensor
import pytest

from ditto.miner_cli.commands import generator as gen_cmd
from ditto.miner_cli.errors import (
    ApiResponseError,
    GeneratorPaymentRejectedError,
    MinerCliError,
)
from ditto.miner_cli.models import PaymentReceipt
from ditto.miner_cli.preferences import (
    GENERATOR_PAYMENTS_BUCKET,
    load_pending_payment,
)

_KEY = bittensor.Keypair.create_from_uri("//Bob")
_KIT = (
    Path(__file__).resolve().parents[4] / "miners" / "dittobench-generator-starter-kit"
)
_HAS_GO = shutil.which("go") is not None


def _starter_tree() -> dict[Path, tuple[str, str]]:
    snapshot: dict[Path, tuple[str, str]] = {}
    for path in _KIT.rglob("*"):
        if path.is_symlink():
            entry = ("symlink", str(path.readlink()))
        elif path.is_file():
            entry = ("file", hashlib.sha256(path.read_bytes()).hexdigest())
        else:
            entry = ("directory", "")
        snapshot[path.relative_to(_KIT)] = entry
    return snapshot


@pytest.fixture(autouse=True)
def _isolated_cli_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Saved payment proofs go to a per-test config, never the real one."""
    monkeypatch.setenv("DITTO_CLI_CONFIG_PATH", str(tmp_path / "config.json"))


@pytest.mark.skipif(not _HAS_GO, reason="needs the Go toolchain")
def test_package_and_rehearse_the_starter_kit(tmp_path: Path) -> None:
    archive = tmp_path / "kit.tar.gz"
    before = _starter_tree()
    gen_cmd.package_dir(_KIT, archive, explicit=None)
    info = gen_cmd.inspect_archive(archive, explicit=None)
    assert info["sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    assert info["vendored"] is True and info["module"].endswith("starter-kit")
    # Packaging never writes into the miner's checkout.
    assert _starter_tree() == before

    proc = gen_cmd.run_tool(
        [
            "rehearse",
            "-archive",
            str(archive),
            "-hotkey",
            _KEY.ss58_address,
            "-seeds",
            "1",
            "-cases",
            "8",
        ],
        explicit=None,
        capture=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "deterministic" in proc.stdout


def test_missing_tool_is_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gen_cmd.shutil, "which", lambda _name: None)
    with pytest.raises(gen_cmd.GeneratorToolError, match="no generator tool"):
        gen_cmd.run_tool(["inspect", "/x"], explicit=None)


class _FakeClient:
    posted: list[dict[str, Any]] = []
    # None models an older Platform with no terms endpoint.
    terms: dict[str, Any] | None = None
    # None models a Platform without per-competition submission terms.
    submission_terms: dict[str, Any] | None = None
    reject: Exception | None = None
    malformed = False
    terms_queries: list[dict[str, Any]] = []

    def __init__(self, **_kwargs: Any) -> None:
        pass

    def get_submission_terms(self, competition: str) -> dict[str, Any] | None:
        assert competition == "generator"
        return _FakeClient.submission_terms

    def get_generator_upload_terms(self, **query: Any) -> dict[str, Any] | None:
        assert set(query) == {"hotkey", "source_sha256", "name"}
        _FakeClient.terms_queries.append(query)
        return _FakeClient.terms

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def post_generator_submission(self, body: dict[str, Any]) -> dict[str, Any]:
        _FakeClient.posted.append(body)
        if _FakeClient.reject is not None:
            raise _FakeClient.reject
        if _FakeClient.malformed:
            return {"status": "active"}
        return {
            "submission_id": "00000000-0000-4000-8000-000000000001",
            "status": "active",
            "source_sha256": body["source_sha256"],
            "tree_sha256": "cd" * 32,
            "superseded": [],
            "name": body.get("name"),
        }


def _upload_args(
    archive: Path | None, directory: Path | None = None
) -> argparse.Namespace:
    return argparse.Namespace(
        network="local",
        generator_command="upload",
        archive=archive,
        dir=directory,
        challenge_bin=None,
        coldkey_name="cold",
        hotkey_name="hot",
        yes=True,
    )


def _install_wallet(monkeypatch: pytest.MonkeyPatch, key: bittensor.Keypair) -> None:
    handle = SimpleNamespace(hotkey_ss58=key.ss58_address)
    wallet = SimpleNamespace(hotkey=key)
    monkeypatch.setattr(gen_cmd, "load_wallet", lambda **_kw: (handle, wallet))
    monkeypatch.setattr(gen_cmd, "ApiClient", _FakeClient)
    _FakeClient.posted = []
    _FakeClient.terms = None
    _FakeClient.reject = None
    _FakeClient.malformed = False
    _FakeClient.terms_queries = []


def test_upload_refuses_an_archive_the_contract_rejects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_wallet(monkeypatch, _KEY)
    archive = tmp_path / "gen.tar.gz"
    archive.write_bytes(b"bytes")

    def _reject(_path: Path, **_kw: object) -> dict:
        raise gen_cmd.GeneratorToolError("archive rejected: no go.mod")

    monkeypatch.setattr(gen_cmd, "inspect_archive", _reject)
    _FakeClient.posted.clear()
    with pytest.raises(gen_cmd.GeneratorToolError, match="no go.mod"):
        gen_cmd.run(_upload_args(archive))
    assert _FakeClient.posted == []


def test_upload_sends_the_trimmed_name_to_terms_and_upload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_wallet(monkeypatch, _KEY)
    archive = _fake_archive(tmp_path, monkeypatch)
    _FakeClient.terms = {**_FEE_TERMS, "payment_required": False}
    args = _upload_args(archive)
    args.name = "  Needle Forge "
    assert gen_cmd.run(args) == 0
    assert _FakeClient.terms_queries[0]["name"] == "Needle Forge"
    assert _FakeClient.posted[0]["name"] == "Needle Forge"
    assert "generator 'Needle Forge' active" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["", "   ", "x" * 65, "bad\tname", "zero\u200bwidth"])
def test_an_invalid_name_is_refused_before_paying(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_wallet(monkeypatch, _KEY)
    calls = _install_payment(monkeypatch)
    archive = _fake_archive(tmp_path, monkeypatch)
    _FakeClient.terms = dict(_FEE_TERMS)
    args = _upload_args(archive)
    args.name = name
    with pytest.raises(MinerCliError, match="--name"):
        gen_cmd.run(args)
    assert calls == [] and _FakeClient.posted == []
    assert _FakeClient.terms_queries == []


def test_upload_needs_exactly_one_source(tmp_path: Path) -> None:
    with pytest.raises(gen_cmd.GeneratorToolError, match="exactly one"):
        gen_cmd.run(_upload_args(None))
    with pytest.raises(gen_cmd.GeneratorToolError, match="exactly one"):
        gen_cmd.run(_upload_args(tmp_path / "a", tmp_path))


_BLOCK = "0x" + "ef" * 32
_FEE_TERMS = {
    "accepting": True,
    "payment_required": True,
    "payment_amount_rao": 40_000_000,
    "payment_send_address": "5FeeAddress",
    "upload_cooldown_seconds": 3600,
    "retry_at": None,
    "blockers": [],
}


def _fake_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    raw = b"\x1f\x8b generator bytes"
    archive = tmp_path / "gen.tar.gz"
    archive.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(
        gen_cmd,
        "inspect_archive",
        lambda _path, **_kw: {"sha256": digest, "files": 2, "module": "m"},
    )
    return archive


def _install_payment(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        gen_cmd,
        "preflight_payment_signer",
        lambda **kw: calls.append({"preflight": kw}),
    )
    monkeypatch.setattr(
        gen_cmd, "confirm_payment", lambda **kw: calls.append({"confirm": kw})
    )

    def _pay(**kw: Any) -> PaymentReceipt:
        calls.append({"pay": kw})
        return PaymentReceipt(block_hash=_BLOCK, block_number=77, extrinsic_index=3)

    monkeypatch.setattr(gen_cmd, "submit_eval_payment", _pay)
    return calls


def test_upload_pays_nothing_when_the_fee_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_wallet(monkeypatch, _KEY)
    calls = _install_payment(monkeypatch)
    archive = _fake_archive(tmp_path, monkeypatch)
    for terms in (None, {**_FEE_TERMS, "payment_required": False}):
        _FakeClient.terms = terms
        _FakeClient.posted = []
        assert gen_cmd.run(_upload_args(archive)) == 0
        assert "payment_block_hash" not in _FakeClient.posted[0]
    assert calls == []


def test_upload_refuses_before_paying_when_platform_would_refuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_wallet(monkeypatch, _KEY)
    calls = _install_payment(monkeypatch)
    archive = _fake_archive(tmp_path, monkeypatch)
    _FakeClient.terms = {**_FEE_TERMS, "blockers": ["generator upload cooldown"]}
    with pytest.raises(MinerCliError, match="no payment was sent.*cooldown"):
        gen_cmd.run(_upload_args(archive))
    assert calls == []
    assert _FakeClient.posted == []


def test_upload_pays_the_generator_competition_price(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A per-competition price is paid as quoted, never the agent fee."""
    _install_wallet(monkeypatch, _KEY)
    calls = _install_payment(monkeypatch)
    archive = _fake_archive(tmp_path, monkeypatch)
    _FakeClient.terms = {
        **_FEE_TERMS,
        "competition": "generator",
        "payment_amount_rao": 500_000_000,
        "payment_amount_source": "override",
    }
    _FakeClient.posted = []
    assert gen_cmd.run(_upload_args(archive)) == 0
    confirm = next(c["confirm"] for c in calls if "confirm" in c)
    assert confirm["amount_rao"] == 500_000_000
    assert confirm["purpose"] == "generator competition upload fee (generator price)"
    pay = next(c["pay"] for c in calls if "pay" in c)
    assert pay["amount_rao"] == 500_000_000


@pytest.mark.parametrize(
    "terms",
    [
        {**_FEE_TERMS, "competition": "memory"},
        {**_FEE_TERMS, "payment_amount_rao": True},
        {**_FEE_TERMS, "payment_amount_rao": 0},
    ],
)
def test_upload_refuses_a_quote_that_is_not_a_generator_fee(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, terms: dict[str, Any]
) -> None:
    _install_wallet(monkeypatch, _KEY)
    calls = _install_payment(monkeypatch)
    archive = _fake_archive(tmp_path, monkeypatch)
    _FakeClient.terms = terms
    _FakeClient.posted = []
    with pytest.raises(MinerCliError):
        gen_cmd.run(_upload_args(archive))
    assert calls == []
    assert _FakeClient.posted == []


def test_a_malformed_success_keeps_the_saved_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_wallet(monkeypatch, _KEY)
    calls = _install_payment(monkeypatch)
    archive = _fake_archive(tmp_path, monkeypatch)
    _FakeClient.terms = dict(_FEE_TERMS)
    _FakeClient.malformed = True
    with pytest.raises(KeyError):
        gen_cmd.run(_upload_args(archive))
    _FakeClient.malformed = False
    _FakeClient.posted = []
    assert gen_cmd.run(_upload_args(archive)) == 0
    assert len(calls) == 3  # paid once; the rerun reused the saved proof
    assert _FakeClient.posted[0]["payment_block_hash"] == _BLOCK


def test_a_definitively_refused_proof_is_forgotten_and_repaid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_wallet(monkeypatch, _KEY)
    calls = _install_payment(monkeypatch)
    archive = _fake_archive(tmp_path, monkeypatch)
    _FakeClient.terms = dict(_FEE_TERMS)
    _FakeClient.reject = GeneratorPaymentRejectedError(
        "generator upload failed: HTTP 402 code=3208 payment recovery expired"
    )
    with pytest.raises(GeneratorPaymentRejectedError):
        gen_cmd.run(_upload_args(archive))
    assert "removed from local storage" in capsys.readouterr().err
    # The rerun reads the terms and pays again rather than resending the proof.
    _FakeClient.reject = None
    assert gen_cmd.run(_upload_args(archive)) == 0
    assert [next(iter(c)) for c in calls] == ["preflight", "confirm", "pay"] * 2


def test_recovery_flags_reuse_a_proof_without_paying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_wallet(monkeypatch, _KEY)
    calls = _install_payment(monkeypatch)
    archive = _fake_archive(tmp_path, monkeypatch)
    _FakeClient.terms = dict(_FEE_TERMS)
    args = _upload_args(archive)
    args.payment_block_hash = _BLOCK
    args.payment_block_number = 77
    args.payment_extrinsic_index = 3
    assert gen_cmd.run(args) == 0
    assert calls == []
    assert _FakeClient.posted[0]["payment_extrinsic_index"] == 3

    args.payment_block_number = None
    with pytest.raises(MinerCliError, match="together"):
        gen_cmd.run(args)


def _saved_generator_proof(archive: Path) -> PaymentReceipt | None:
    return load_pending_payment(
        network="local",
        hotkey=_KEY.ss58_address,
        name=gen_cmd.PENDING_PAYMENT_NAME,
        sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
        bucket=GENERATOR_PAYMENTS_BUCKET,
    )


@pytest.mark.parametrize("saved_first", [True, False])
def test_a_recovery_upload_clears_whatever_is_saved_for_the_archive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    saved_first: bool,
) -> None:
    _install_wallet(monkeypatch, _KEY)
    calls = _install_payment(monkeypatch)
    archive = _fake_archive(tmp_path, monkeypatch)
    _FakeClient.terms = dict(_FEE_TERMS)
    if saved_first:
        # A first attempt paid (proof _BLOCK, saved) and failed in transit.
        _FakeClient.reject = ApiResponseError("generator upload failed: HTTP 503")
        with pytest.raises(ApiResponseError):
            gen_cmd.run(_upload_args(archive))
        _FakeClient.reject = None
        assert _saved_generator_proof(archive) is not None
    capsys.readouterr()
    paid = len(calls)

    # The miner then recovers with a different proof passed explicitly.
    other = "0x" + "aa" * 32
    args = _upload_args(archive)
    args.payment_block_hash = other
    args.payment_block_number = 90
    args.payment_extrinsic_index = 1
    assert gen_cmd.run(args) == 0
    assert len(calls) == paid
    assert _saved_generator_proof(archive) is None
    err = capsys.readouterr().err
    if saved_first:
        # The removed proof may be unspent, so its flags are printed.
        assert f"--payment-block-hash {_BLOCK}" in err
    else:
        assert "removed a different saved payment proof" not in err


_SUB_WAIT = "1e5a9d7b-1eee-4b55-b848-f8bb34a81bf8"
_SUB_FLIGHT = "2f6b0e8c-2fff-4c66-a959-a9cc45b92ca9"
_SUB_SCORED = "3a7c1f9d-3000-4d77-ba6a-badd56ca3db0"


_SAMPLE_QUEUE: dict[str, Any] = {
    "schedule": {
        "mode": "enforce",
        "epochs_per_round": 4,
        "current_round": 26300,
        "next_round_epoch": 26304,
    },
    "challenger_columns": 2,
    "aging_interval_hours": 12,
    "waiting_count": 1,
    "in_flight_count": 1,
    "awaiting_qualification": 1,
    "entries": [
        {
            "queue_position": 1,
            "submission_id": _SUB_WAIT,
            "miner_hotkey": _KEY.ss58_address,
            "name": "permit-history-generator",
            "version": 2,
            "qualified_at": "2026-12-13T18:25:00+00:00",
            "family_position": 2,
            "age_steps": 3,
            "effective_position": -1,
            "status": "challenger",
            "in_flight_round": None,
        },
        {
            "queue_position": None,
            "submission_id": _SUB_FLIGHT,
            "miner_hotkey": "5" + "Z" * 47,
            "name": "other-gen",
            "version": 1,
            "qualified_at": "2026-12-15T10:00:00+00:00",
            "family_position": 0,
            "age_steps": 0,
            "effective_position": None,
            "status": "in_flight",
            "in_flight_round": 26300,
        },
    ],
    "generated_at": "2026-12-20T04:00:00+00:00",
}


class _ObservabilityFakeClient:
    queue: dict[str, Any] = _SAMPLE_QUEUE
    queue_error: Exception | None = None
    submission_detail: dict[str, Any] = {
        "submission": {
            "submission_id": _SUB_SCORED,
            "miner_hotkey": _KEY.ss58_address,
            "name": "scored-gen",
            "version": 1,
            "status": "active",
            "submitted_at": "2026-12-10T12:00:00+00:00",
            "qualified_at": "2026-12-10T12:15:00+00:00",
            "round_score": 0.6125,
        },
        "versions": [],
        "rounds": [
            {
                "round_index": 26299,
                "scored_at": "2026-12-19T20:00:00+00:00",
                "column_id": "c0",
                "counted": True,
                "score": 0.6125,
                "rank": 1,
                "columns": 5,
                "discriminating": 12,
                "trivial": 3,
                "unsolved": 1,
                "duplicate": 0,
                "panel_size": 5,
            }
        ],
    }
    submissions_list: dict[str, Any] = {
        "submissions": [
            {
                "submission_id": _SUB_WAIT,
                "miner_hotkey": _KEY.ss58_address,
                "name": "permit-history-generator",
                "version": 2,
                "status": "active",
                "submitted_at": "2026-12-13T18:00:00+00:00",
                "qualified_at": "2026-12-13T18:25:00+00:00",
                "round_score": None,
            },
            {
                "submission_id": _SUB_SCORED,
                "miner_hotkey": _KEY.ss58_address,
                "name": "scored-gen",
                "version": 1,
                "status": "active",
                "submitted_at": "2026-12-10T12:00:00+00:00",
                "qualified_at": "2026-12-10T12:15:00+00:00",
                "round_score": 0.6125,
            },
        ]
    }
    rounds_list: dict[str, Any] = {
        "schedule": _SAMPLE_QUEUE["schedule"],
        "rounds": [
            {
                "round_index": 26300,
                "status": "running",
                "column_count": 7,
                "panel_size": 5,
                "results": 5,
                "answered_results": 3,
                "opened_at": "2026-12-20T01:00:00+00:00",
                "scored_at": None,
            }
        ],
    }
    round_detail: dict[str, Any] = {
        "summary": rounds_list["rounds"][0],
        "columns": [
            {
                "column_id": "c0",
                "submission_id": _SUB_SCORED,
                "name": "scored-gen",
                "version": 1,
                "counted": True,
                "public_default": False,
                "score": 0.6125,
                "discriminating": 12,
                "trivial": 3,
                "unsolved": 1,
                "duplicate": 0,
            }
        ],
        "standings": [
            {
                "rank": 1,
                "agent_id": "aaaa1111-1111-4111-8111-111111111111",
                "agent_name": "quartz-47",
                "pairwise_score": 0.875,
                "wins": 4,
                "ties": 0,
                "losses": 0,
                "common_mean": 0.81,
            }
        ],
    }
    board: dict[str, Any] = {
        "mode": "enforce",
        "window_days": 7,
        "count": 1,
        "entries": [
            {
                "submission_id": _SUB_SCORED,
                "miner_hotkey": _KEY.ss58_address,
                "name": "scored-gen",
                "version": 1,
                "score": 0.6125,
                "discriminating_cases": 12,
                "rounds_in_window": 3,
                "weight_eligible": True,
            }
        ],
    }

    def __init__(self, **_kwargs: Any) -> None:
        pass

    def __enter__(self) -> _ObservabilityFakeClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def get_generator_queue(self) -> dict[str, Any]:
        if _ObservabilityFakeClient.queue_error is not None:
            raise _ObservabilityFakeClient.queue_error
        return _ObservabilityFakeClient.queue

    def get_generator_submission(self, *, submission_id: str) -> dict[str, Any]:
        assert submission_id
        return _ObservabilityFakeClient.submission_detail

    def list_generator_submissions(
        self, *, hotkey: str, limit: int = 25
    ) -> dict[str, Any]:
        assert hotkey
        assert limit > 0
        return _ObservabilityFakeClient.submissions_list

    def list_generator_rounds(
        self, *, limit: int = 10, offset: int = 0
    ) -> dict[str, Any]:
        assert limit >= 1 and offset == 0
        return _ObservabilityFakeClient.rounds_list

    def get_generator_round(self, *, round_index: int) -> dict[str, Any]:
        assert round_index == 26300
        return _ObservabilityFakeClient.round_detail

    def get_generator_board(self) -> dict[str, Any]:
        return _ObservabilityFakeClient.board


def _parse_generator_args(*argv: str) -> argparse.Namespace:
    from ditto.miner_cli.__main__ import _build_parser

    return _build_parser().parse_args(["--network", "local", "generator", *argv])


def test_generator_queue_table_filter_and_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(gen_cmd, "ApiClient", _ObservabilityFakeClient)
    _ObservabilityFakeClient.queue_error = None

    assert gen_cmd.run(_parse_generator_args("queue")) == 0
    out = capsys.readouterr().out
    assert "Challenger queue: 1 waiting, 1 in flight, 1 awaiting qualification" in out
    assert "permit-history-generator v2" in out
    assert "Round 26300" in out
    assert "Rounds paused" not in out

    # A paused competition says so instead of implying the queue is moving.
    monkeypatch.setattr(
        _ObservabilityFakeClient,
        "queue",
        {**_SAMPLE_QUEUE, "rounds_paused_reason": "single_pass_generator_gate_active"},
    )
    assert gen_cmd.run(_parse_generator_args("queue")) == 0
    out = capsys.readouterr().out
    assert "Rounds paused (single_pass_generator_gate_active)" in out
    monkeypatch.setattr(_ObservabilityFakeClient, "queue", _SAMPLE_QUEUE)

    # Filter by short UUID prefix.
    assert gen_cmd.run(_parse_generator_args("queue", "1e5a9d7b")) == 0
    out = capsys.readouterr().out
    assert f"Match: {_SUB_WAIT}" in out
    assert "#1 of 1 waiting" in out
    assert "other-gen" not in out

    # JSON output preserves global counts while filtering entries.
    import json as _json

    assert gen_cmd.run(_parse_generator_args("queue", "1e5a9d7b", "--json")) == 0
    parsed = _json.loads(capsys.readouterr().out)
    assert parsed["waiting_count"] == 1
    assert len(parsed["entries"]) == 1
    assert parsed["entries"][0]["submission_id"] == _SUB_WAIT

    # Already-scored full UUID not in queue explains why via submission lookup.
    assert gen_cmd.run(_parse_generator_args("queue", _SUB_SCORED)) == 0
    out = capsys.readouterr().out
    assert "not in the challenger queue" in out
    assert "already scored (Round 26299" in out


def test_generator_status_by_id_and_by_hotkey(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(gen_cmd, "ApiClient", _ObservabilityFakeClient)
    _ObservabilityFakeClient.queue_error = None

    assert (
        gen_cmd.run(_parse_generator_args("status", "--ss58", _KEY.ss58_address)) == 0
    )
    out = capsys.readouterr().out
    assert "#1/1 (challenger)" in out
    assert "0.6125" in out

    assert gen_cmd.run(_parse_generator_args("status", _SUB_SCORED)) == 0
    out = capsys.readouterr().out
    assert f"Submission: {_SUB_SCORED}" in out
    assert "26299" in out
    assert "0.6125" in out

    # Older Platform without /queue (HTTP 404) still renders status cleanly.
    _ObservabilityFakeClient.queue_error = ApiResponseError(
        "generator queue failed: HTTP 404 code=3002 Not Found"
    )
    assert (
        gen_cmd.run(_parse_generator_args("status", "--ss58", _KEY.ss58_address)) == 0
    )
    out = capsys.readouterr().out
    assert "permit-history-generator v2" in out

    # Non-404 API failures (e.g. 500) must propagate instead of silently disappearing.
    _ObservabilityFakeClient.queue_error = ApiResponseError(
        "generator queue failed: HTTP 500 Internal Server Error"
    )
    with pytest.raises(ApiResponseError, match="HTTP 500"):
        gen_cmd.run(_parse_generator_args("status", "--ss58", _KEY.ss58_address))
    _ObservabilityFakeClient.queue_error = None


def test_generator_rounds_and_board(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(gen_cmd, "ApiClient", _ObservabilityFakeClient)

    assert gen_cmd.run(_parse_generator_args("rounds")) == 0
    out = capsys.readouterr().out
    assert "26300" in out
    assert "running" in out

    assert gen_cmd.run(_parse_generator_args("rounds", "26300")) == 0
    out = capsys.readouterr().out
    assert "Round 26300: status=running" in out
    assert "scored-gen v1" in out
    assert "quartz-47" in out

    # Unscored columns with None counts render '-' rather than literal 'None'.
    orig_cols = _ObservabilityFakeClient.round_detail["columns"]
    try:
        _ObservabilityFakeClient.round_detail["columns"] = [
            {
                "column_id": "c7",
                "submission_id": _SUB_WAIT,
                "name": "permit-history-generator",
                "version": 6,
                "counted": False,
                "public_default": False,
                "score": None,
                "discriminating": None,
                "trivial": None,
                "unsolved": None,
                "duplicate": None,
            }
        ]
        assert gen_cmd.run(_parse_generator_args("rounds", "26300")) == 0
        out = capsys.readouterr().out
        assert "None" not in out
        assert "permit-history-generator v6" in out
    finally:
        _ObservabilityFakeClient.round_detail["columns"] = orig_cols

    assert gen_cmd.run(_parse_generator_args("board")) == 0
    out = capsys.readouterr().out
    assert "Generator board: mode=enforce" in out
    assert "scored-gen v1" in out
    assert "0.6125" in out


def test_shared_flags_accepted_after_nested_subcommands() -> None:
    from ditto.miner_cli.__main__ import _build_parser

    parser = _build_parser()
    for argv in (
        ["generator", "queue", "--network", "test", "-v"],
        ["generator", "rounds", "26300", "--network", "local"],
        ["name", "list", "--network", "test"],
        ["avatar", "clear", "--network", "test"],
        ["model-context", "board", "--network", "test"],
        ["model-training", "board", "--network", "test"],
        ["login", "status", "--network", "test"],
    ):
        ns = parser.parse_args(argv)
        assert ns.network in ("test", "local")


def test_paused_uploads_send_no_payment_and_no_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_wallet(monkeypatch, _KEY)
    archive = tmp_path / "gen.tar.gz"
    archive.write_bytes(b"bytes")
    digest = hashlib.sha256(b"bytes").hexdigest()
    monkeypatch.setattr(
        gen_cmd, "inspect_archive", lambda *_a, **_kw: {"sha256": digest}
    )
    monkeypatch.setattr(gen_cmd, "load_pending_payment", lambda **_kw: None)

    def _pay(**_kw: Any) -> None:
        raise AssertionError("a paused lane must never be paid")

    monkeypatch.setattr(gen_cmd, "submit_eval_payment", _pay)
    _FakeClient.terms = {
        "accepting": False,
        "payment_required": False,
        "blockers": ["new generator uploads are paused; do not send a fee"],
    }
    with pytest.raises(gen_cmd.MinerCliError, match="uploads are paused"):
        gen_cmd.run(_upload_args(archive))
    assert _FakeClient.posted == []
