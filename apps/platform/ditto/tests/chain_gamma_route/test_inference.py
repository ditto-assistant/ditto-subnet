"""Offline tests. No keys, forecast charges or chain writes."""

import hashlib
import json
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from ditto.chain_gamma_route import ephemeris, inference
from ditto.chain_gamma_route.split import EMISSION_WEIGHT_ONE, bps_to_parts

NOW = datetime(2026, 1, 8, tzinfo=UTC)


def snapshot():
    owner, validator = bps_to_parts(1800), bps_to_parts(4800)
    video = bps_to_parts(50)
    return {
        "start_utc": "2026-01-01T00:00:00Z",
        "hourly_usd": [1.0] * 168,
        "weights": [
            0,
            0,
            owner,
            validator,
            EMISSION_WEIGHT_ONE - owner - validator - video,
        ],
        "gamma": [[117, video]],
        "owner_floor_bps": 1500,
        "routes": {
            k: {
                "eligible": True,
                "traffic_bps": 5000,
                "credit_usd": 0,
                "gamma": 0,
                "usd_per_gamma": 1,
                "cap_bps": 100,
                "usd_per_bps_day": 1,
            }
            for k in ("28", "53")
        },
    }


def response():
    return {
        "forecasts": [{"quantiles": {"0.5": [2] * 24, "0.9": [3] * 24}}],
        "meta": {"request_id": "fixture"},
    }


def test_reserve_and_joint_owner_budget():
    data = snapshot()
    data["routes"]["28"].update(gamma=10, credit_usd=5)
    data["routes"]["53"].update(credit_usd=100)
    row = inference.simulate(data, now=NOW)["days"][0]
    assert row["routes"]["28"]["target_bps"] == 33
    assert row["routes"]["53"]["target_bps"] == 0
    assert row["owner_bps"] == 1767
    data["owner_floor_bps"] = 1700
    with pytest.raises(ValueError, match="owner floor"):
        inference.simulate(data, now=NOW)


def test_replay_uses_past_only_and_accounts_for_shortfall():
    data = snapshot()
    data["hourly_usd"] += [10] * 24 + [0] * 24
    data["routes"]["53"]["cap_bps"] = 5
    past = []

    def predict(history, cutoff):
        past.append(history.copy())
        return inference.baseline(history, cutoff)

    rows = inference.simulate(
        data, predict, replay=True, now=datetime(2026, 1, 10, tzinfo=UTC)
    )["days"]
    assert past[0] == [1] * 168
    assert past[1][-24:] == [10] * 24
    r = rows[0]["routes"]["53"]
    assert r["target_bps"] == 5 and r["cap_insufficient"]
    assert r["fallback_usd"] - r["end_usd"] == pytest.approx(115)
    assert rows[1]["routes"]["53"]["reserve_usd"] == r["end_usd"]


@pytest.mark.parametrize("bad", [None, -1, True, float("inf"), float("nan")])
def test_bad_usage_never_calls_provider(bad):
    data = snapshot()
    data["hourly_usd"][0] = bad
    remote = Mock()
    with pytest.raises(ValueError):
        inference.simulate(data, remote, now=NOW)
    remote.assert_not_called()


def test_stale_or_ineligible_never_calls_provider():
    data = snapshot()
    remote = Mock()
    with pytest.raises(ValueError):
        inference.simulate(data, remote, now=datetime(2026, 1, 9, tzinfo=UTC))
    data["routes"]["28"]["eligible"] = False
    with pytest.raises(ValueError):
        inference.simulate(data, remote, now=NOW)
    remote.assert_not_called()


def test_gamma_signs_exact_request_and_fails_closed(monkeypatch):
    conn = Mock()
    result = conn.getresponse.return_value
    result.status = 200
    result.read.return_value = json.dumps(response()).encode()
    monkeypatch.setattr(
        ephemeris.http.client, "HTTPSConnection", lambda *_a, **_kw: conn
    )
    signer = Mock()
    signer.return_value.stdout = "0x" + "ab" * 64
    monkeypatch.setattr(ephemeris.subprocess, "run", signer)
    monkeypatch.setenv("SN91_SPENDING_HOTKEY", "5" + "A" * 47)

    for path in ("signer", "./signer", "../signer"):
        with pytest.raises(ValueError, match="absolute signer path"):
            ephemeris.forecast([1.0] * 168, cutoff=NOW.isoformat(), signer=path)
    signer.assert_not_called()
    conn.request.assert_not_called()
    recordings = {}

    def predict(history, cutoff):
        return ephemeris.forecast(
            history, cutoff=cutoff, signer="/fixture", recordings=recordings
        )

    row = inference.simulate(snapshot(), predict, now=NOW)["days"][0]
    assert recordings[NOW.isoformat()]["response"] == response()
    method, path, body, headers = conn.request.call_args.args
    assert method == "POST" and path == "/api/v1/forecast"
    assert "Authorization" not in headers
    assert set(json.loads(body)) == {
        "series",
        "mode",
        "horizon",
        "quantiles",
        "context_len",
    }
    assert signer.call_args.kwargs["input"].splitlines() == [
        "btauth/1",
        "sr25519",
        method,
        path,
        hashlib.sha256(body).hexdigest(),
        headers["X-Bittensor-Nonce"],
        "5" + "A" * 47,
        ephemeris.PUBLISHER,
    ]
    assert row["forecast"]["median_usd"] == 48
    assert row["routes"]["28"]["target_bps"] == 96
    result.status = 402
    with pytest.raises(ValueError, match="402"):
        inference.simulate(snapshot(), predict, now=NOW)
    assert conn.request.call_count == 2


def test_malformed_quantiles():
    data = response()
    data["forecasts"][0]["quantiles"]["0.9"][0] = 1
    with pytest.raises(ValueError, match="crossed"):
        ephemeris.parse(data)


def test_recording_pinned_to_history(monkeypatch, capsys):
    import io
    import sys

    data = snapshot()
    data["hourly_usd"] += [2] * 24
    data["recordings"] = {
        NOW.isoformat(): {
            "sha256": hashlib.sha256(ephemeris.payload([1.0] * 168)).hexdigest(),
            "response": response(),
        }
    }
    monkeypatch.setattr(sys, "argv", ["inference", "--recorded", "--replay"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
    inference.main()
    assert (
        json.loads(capsys.readouterr().out)["days"][0]["forecast"]["source"] == "sn91"
    )
    data["hourly_usd"][0] = 2
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
    with pytest.raises(SystemExit):
        inference.main()
