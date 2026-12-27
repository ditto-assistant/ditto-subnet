"""Tests for ``ditto popi`` CLI subcommands and API client methods."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from ditto.miner_cli.__main__ import main as cli_main
from ditto.miner_cli.api_client import ApiClient
from ditto.miner_cli.commands import popi as popi_cmd
from ditto.miner_cli.errors import ApiResponseError

_SAMPLE_LEADERBOARD: dict[str, Any] = {
    "mode": "hybrid",
    "as_of": "2026-12-20T15:00:00Z",
    "taper_curve": "power_law",
    "taper_tau_days": 30.0,
    "taper_power_p": 1.5,
    "taper_half_life_days": 45.0,
    "bucket_shares_bps": {
        "agent_popi": 6400,
        "generator_pobi": 1600,
        "security_popi": 800,
        "gate_slice": 1200,
    },
    "burn_fraction": 0.42,
    "effective_burn_bps": 4200,
    "bucket_utilization": {
        "agent_popi": {
            "active_load": 6.0,
            "target": 10.0,
            "utilization": 0.6,
            "paid_bps": 3840,
            "burned_bps": 2560,
        },
        "generator_pobi": {
            "active_load": 2.0,
            "target": 4.0,
            "utilization": 0.5,
            "paid_bps": 800,
            "burned_bps": 800,
        },
        "security_popi": {
            "active_load": 2.0,
            "target": 4.0,
            "utilization": 0.5,
            "paid_bps": 400,
            "burned_bps": 400,
        },
        "gate_slice": {
            "active_load": 3.0,
            "target": 5.0,
            "utilization": 0.6,
            "paid_bps": 720,
            "burned_bps": 480,
        },
    },
    "tier_credits": {"T1": 1.0, "T2": 3.0, "T3": 8.0},
    "entries": [
        {
            "miner_hotkey": "5HotkeyTest0000000000000000000000000000000000001",
            "miner_coldkey": "5ColdkeyTest000000000000000000000000000000000001",
            "agent_popi_weight": 0.384,
            "generator_pobi_weight": 0.08,
            "security_popi_weight": 0.04,
            "gate_slice_weight": 0.072,
            "total_weight": 0.576,
            "active_agent_receipts": 1,
            "active_generator_receipts": 0,
            "active_security_receipts": 1,
            "gate_slice_submissions": 1,
        }
    ],
    "total_active_receipts": 1,
    "total_capabilities": 2,
}

_SAMPLE_CAPABILITIES: dict[str, Any] = {
    "items": [
        {
            "slug": "episodic-memory-rerank",
            "title": "Episodic Memory Reranker",
            "summary": "Hybrid temporal-semantic reranking.",
            "blog_post_url": "https://heyditto.ai/blog/episodic-memory-rerank",
            "track": "agent",
            "shipped_at": "2026-12-10T12:00:00Z",
            "created_by": "backroom",
            "created_at": "2026-12-10T12:05:00Z",
        }
    ],
    "count": 1,
    "limit": 100,
    "offset": 0,
}

_SAMPLE_EVALUATIONS: dict[str, Any] = {
    "items": [
        {
            "evaluation_id": "22222222-2222-2222-2222-222222222222",
            "track": "agent",
            "submission_id": "sub-42",
            "miner_coldkey": "5ColdkeyTest000000000000000000000000000000000001",
            "miner_hotkey": "5HotkeyTest0000000000000000000000000000000000001",
            "source_sha256": "c" * 64,
            "stage1_gate_passed": True,
            "stage1_score": 0.8125,
            "council_status": "rejected",
            "recommended_tier": None,
            "council_votes": [
                {
                    "model_family": "anthropic",
                    "model_id": "claude-opus-4-6",
                    "verdict": "reject",
                    "novelty": 2,
                    "generalizability": 4,
                    "product_fit": 3,
                    "impact_tier": None,
                    "rationale": "Already shipped in HeyDitto.",
                }
            ],
            "rejection_code": "ALREADY_SHIPPED_IN_PRODUCT",
            "public_rationale": "Duplicate of episodic-memory-rerank.",
            "cited_blog_url": "https://heyditto.ai/blog/episodic-memory-rerank",
            "cited_submission_id": "sub-1",
            "gate_slice_eligible": True,
            "recorded_by": "council",
            "evaluated_at": "2026-12-19T10:00:00Z",
        }
    ],
    "count": 1,
    "limit": 50,
    "offset": 0,
}


class _FakePopiClient:
    calls: list[tuple[str, dict[str, Any]]] = []
    leaderboard_payload: dict[str, Any] = _SAMPLE_LEADERBOARD
    capabilities_payload: dict[str, Any] = _SAMPLE_CAPABILITIES
    evaluations_payload: dict[str, Any] = _SAMPLE_EVALUATIONS

    def __init__(self, **_kwargs: Any) -> None:
        pass

    def __enter__(self) -> _FakePopiClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def get_popi_leaderboard(self, *, limit: int = 100) -> dict[str, Any]:
        _FakePopiClient.calls.append(("leaderboard", {"limit": limit}))
        return _FakePopiClient.leaderboard_payload

    def get_popi_capabilities(
        self, *, track: str | None = None, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]:
        _FakePopiClient.calls.append(
            ("capabilities", {"track": track, "limit": limit, "offset": offset})
        )
        return _FakePopiClient.capabilities_payload

    def get_popi_receipts(
        self, *, track: str | None = None, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]:
        _FakePopiClient.calls.append(
            ("receipts", {"track": track, "limit": limit, "offset": offset})
        )
        return {
            "items": [
                {
                    "track": "agent",
                    "feature_slug": "feature-a",
                    "impact_tier": "T2",
                    "current_effective_credit": 1.5,
                    "impact": {
                        "outcome": "not_measured",
                        "label": "Impact not measured",
                    },
                    "impact_override": True,
                    "impact_override_reason": "Owner approved early",
                },
                {
                    "track": "generator",
                    "feature_slug": "pack-b",
                    "impact_tier": "T1",
                    "impact": None,
                },
            ],
            "count": 2,
        }

    def get_popi_evaluations(
        self, *, submission_id: str, limit: int = 50, offset: int = 0
    ) -> dict[str, Any]:
        _FakePopiClient.calls.append(
            (
                "evaluations",
                {"submission_id": submission_id, "limit": limit, "offset": offset},
            )
        )
        return _FakePopiClient.evaluations_payload


@pytest.fixture(autouse=True)
def _reset_fake_client(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakePopiClient.calls = []
    _FakePopiClient.leaderboard_payload = _SAMPLE_LEADERBOARD
    _FakePopiClient.capabilities_payload = _SAMPLE_CAPABILITIES
    _FakePopiClient.evaluations_payload = _SAMPLE_EVALUATIONS
    monkeypatch.setattr(popi_cmd, "ApiClient", _FakePopiClient)


def test_popi_leaderboard_table_and_limit(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["popi", "leaderboard", "--limit", "10"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "mode=hybrid" in out
    assert "effective_burn=42.0% (4200 bps)" in out
    assert "Agent PoPI" in out
    assert "Mac Runner Security" in out
    assert "5HotkeyT...000001" in out
    assert "57.6%" in out
    assert _FakePopiClient.calls == [("leaderboard", {"limit": 10})]


def test_popi_leaderboard_json_and_off_mode(capsys: pytest.CaptureFixture[str]) -> None:
    _FakePopiClient.leaderboard_payload = {
        **_SAMPLE_LEADERBOARD,
        "mode": "off",
        "entries": [],
    }
    rc = cli_main(["popi", "leaderboard"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "preview / migration prep (mode=off)" in out
    assert "(no active PoPI entries)" in out

    rc_json = cli_main(["popi", "leaderboard", "--json"])
    assert rc_json == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["mode"] == "off"


def test_popi_capabilities_filter_and_json(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["popi", "capabilities", "--track", "agent"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "PoPI Capabilities (track=agent): 1 total" in out
    assert "episodic-memory-rerank" in out
    assert "https://heyditto.ai/blog/episodic-memory-rerank" in out
    assert _FakePopiClient.calls == [
        ("capabilities", {"track": "agent", "limit": 100, "offset": 0})
    ]

    rc_json = cli_main(["popi", "capabilities", "--track", "generator", "--json"])
    assert rc_json == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["count"] == 1


def test_popi_status_renders_gate_council_rejection_and_blog(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli_main(["popi", "status", "sub-42"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "PoPI Evaluation Status for sub-42: 1 record(s)" in out
    assert "Stage-1 Gate: PASSED (score=0.8125, gate_slice_eligible=yes)" in out
    assert "Council Verdict: rejected" in out
    assert "Rejection Code: ALREADY_SHIPPED_IN_PRODUCT" in out
    assert "Rationale: Duplicate of episodic-memory-rerank." in out
    assert "Cited Blog: https://heyditto.ai/blog/episodic-memory-rerank" in out
    assert "claude-opus-4-6" in out
    assert _FakePopiClient.calls == [
        ("evaluations", {"submission_id": "sub-42", "limit": 50, "offset": 0})
    ]


def test_popi_status_empty_and_json(capsys: pytest.CaptureFixture[str]) -> None:
    _FakePopiClient.evaluations_payload = {
        "items": [],
        "count": 0,
        "limit": 50,
        "offset": 0,
    }
    rc = cli_main(["popi", "status", "sub-unknown"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "(no PoPI evaluations found for sub-unknown)" in out

    rc_json = cli_main(["popi", "status", "sub-unknown", "--json"])
    assert rc_json == 0
    assert json.loads(capsys.readouterr().out)["items"] == []


def test_api_client_popi_methods_http_transport() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url)))
        if request.url.path == "/api/v1/public/popi/leaderboard":
            return httpx.Response(200, json=_SAMPLE_LEADERBOARD)
        if request.url.path == "/api/v1/public/popi/capabilities":
            return httpx.Response(200, json=_SAMPLE_CAPABILITIES)
        if request.url.raw_path.startswith(b"/api/v1/public/popi/evaluations/sub%2F42"):
            return httpx.Response(200, json=_SAMPLE_EVALUATIONS)
        return httpx.Response(500, json={"error_code": "ERR", "message": "boom"})

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(base_url="https://api.example.test", transport=transport)
    with ApiClient(base_url="https://api.example.test", client=http_client) as client:
        lb = client.get_popi_leaderboard(limit=15)
        assert lb["effective_burn_bps"] == 4200

        caps = client.get_popi_capabilities(track="agent", limit=50)
        assert caps["count"] == 1

        evals = client.get_popi_evaluations(submission_id="sub/42")
        assert evals["items"][0]["rejection_code"] == "ALREADY_SHIPPED_IN_PRODUCT"

        with pytest.raises(ApiResponseError, match="popi evaluations failed: HTTP 500"):
            client.get_popi_evaluations(submission_id="bad")

    assert seen[0] == (
        "GET",
        "https://api.example.test/api/v1/public/popi/leaderboard?limit=15",
    )
    assert seen[1] == (
        "GET",
        "https://api.example.test/api/v1/public/popi/capabilities?limit=50&offset=0&include_unshipped=true&track=agent",
    )
    assert seen[2] == (
        "GET",
        "https://api.example.test/api/v1/public/popi/evaluations/sub%2F42?limit=50&offset=0",
    )


def test_popi_cli_mac_runner_security_capabilities_and_status(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _FakePopiClient.capabilities_payload = {
        "items": [
            {
                "slug": "mac-runner-pf-lockdown",
                "title": "pf NAT Isolation Hardening",
                "summary": "Prevents VM egress bypass.",
                "blog_post_url": "https://heyditto.ai/security/pf-lockdown",
                "track": "mac_runner_security",
                "shipped_at": "2026-12-21T12:00:00Z",
                "created_by": "backroom",
                "created_at": "2026-12-21T12:00:00Z",
            }
        ],
        "count": 1,
        "limit": 100,
        "offset": 0,
    }
    rc = cli_main(["popi", "capabilities", "--track", "mac_runner_security"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Mac Runner Security & Pentest Track (mac_runner_security)" in out
    assert "T1 (1 credit)" in out
    assert "T2 (3 credits)" in out
    assert "T3 (8 credits)" in out
    assert "private_advisory_or_encrypted_submission" in out
    assert "mac-runner-pf-lockdown" in out

    _FakePopiClient.evaluations_payload = {
        "items": [
            {
                **_SAMPLE_EVALUATIONS["items"][0],
                "track": "mac_runner_security",
                "submission_id": "sec-sub-1",
                "council_status": "accepted",
                "recommended_tier": "T3",
                "rejection_code": None,
                "disclosure_channel": "private_advisory_or_encrypted_submission",
                "reproducible_poc_required": True,
                "target_repo": "ditto-assistant/mac-runner",
                "fix_merged": False,
                "redacted_for_responsible_disclosure": True,
                "public_rationale": (
                    "Private security evaluation withheld until fix merges."
                ),
            }
        ],
        "count": 1,
        "limit": 50,
        "offset": 0,
    }
    rc_st = cli_main(["popi", "status", "sec-sub-1"])
    assert rc_st == 0
    st_out = capsys.readouterr().out
    assert "mac_runner_security (Mac Runner Security & Pentest)" in st_out
    assert "private_advisory_or_encrypted_submission" in st_out
    assert "ditto-assistant/mac-runner" in st_out
    assert "withheld until a fix merges" in st_out


def test_popi_receipts_show_impact_label_and_override(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli_main(["popi", "receipts", "--track", "agent"]) == 0
    out = capsys.readouterr().out
    assert _FakePopiClient.calls == [
        ("receipts", {"track": "agent", "limit": 100, "offset": 0})
    ]
    assert "Impact not measured (override)" in out
    assert "Override for feature-a: Owner approved early" in out
    generator_line = next(line for line in out.splitlines() if "pack-b" in line)
    assert "measured" not in generator_line


def test_popi_status_shows_impact_for_accepted_agent_work(
    capsys: pytest.CaptureFixture[str],
) -> None:
    accepted = {**_SAMPLE_EVALUATIONS["items"][0], "council_status": "accepted"}
    _FakePopiClient.evaluations_payload = {"items": [accepted]}
    assert cli_main(["popi", "status", "sub-42"]) == 0
    assert "Impact: Impact not measured" in capsys.readouterr().out

    accepted["impact"] = [{"outcome": "gain", "label": "Measured gain"}]
    assert cli_main(["popi", "status", "sub-42"]) == 0
    assert "Impact: Measured gain" in capsys.readouterr().out

    accepted["not_rewarded"] = [{"label": "Not rewarded", "public_reason": "No gain."}]
    assert cli_main(["popi", "status", "sub-42"]) == 0
    assert "Not rewarded: No gain." in capsys.readouterr().out
