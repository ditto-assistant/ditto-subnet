"""SN91 Ephemeris adapter. No wallet access. One bounded forecast per call."""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass

HOST = "api.cascade.industries"
PATH = "/api/v1/forecast"
PUBLISHER = "5FcCsoB2R5M55RdrNrvPQv7xmLJRFzs7R7C73UUSxgUCyfsw"
HOURS = 24
WEEK = HOURS * 7


@dataclass(frozen=True)
class Forecast:
    source: str
    median_usd: float
    stress_usd: float
    request_id: str = ""


def _day(values: list) -> list[float]:
    if not isinstance(values, list) or len(values) != HOURS:
        raise ValueError("expected 24 hourly predictions")
    if any(type(x) not in (int, float) or not math.isfinite(x) for x in values):
        raise ValueError("invalid prediction")
    # Foundation models can predict negative spend near zero.
    return [max(0.0, x) for x in values]


def parse(response: dict) -> Forecast:
    (row,) = response["forecasts"]
    q = row["quantiles"]
    mid, high = _day(q["0.5"]), _day(q["0.9"])
    if any(a > b for a, b in zip(mid, high, strict=True)):
        raise ValueError("crossed quantiles")
    # A sum of hourly p90s is a stress scenario, not a daily p90.
    meta = response["meta"]
    request_id = meta.get("gateway_request_id") or meta["request_id"]
    if not isinstance(request_id, str) or not request_id:
        raise ValueError("missing request ID")
    return Forecast("sn91", sum(mid), sum(high), request_id)


def payload(history: list[float]) -> bytes:
    if len(history) < WEEK:
        raise ValueError("require a week of hourly demand")
    return json.dumps(
        {
            "mode": "ensemble",
            "series": [{"values": history[-WEEK:], "freq": "h"}],
            "context_len": WEEK,
            "horizon": HOURS,
            "quantiles": [0.5, 0.9],
        },
        allow_nan=False,
        separators=(",", ":"),
    ).encode()


def _headers(body: bytes, signer: str | None) -> dict[str, str]:
    if signer is None:
        return {"Authorization": "Bearer " + os.environ["EPHEMERIS_API_KEY"]}

    # Dedicated spending hotkey only. The external signer receives the
    # exact btauth/1 challenge on stdin and returns one hex signature.
    if not os.path.isabs(signer):
        raise ValueError("expected an absolute signer path")
    hotkey = os.environ["SN91_SPENDING_HOTKEY"]
    if not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{48}", hotkey):
        raise ValueError("invalid hotkey")
    nonce = str(time.time_ns())
    lines = [
        "btauth/1",
        "sr25519",
        "POST",
        PATH,
        hashlib.sha256(body).hexdigest(),
        nonce,
        hotkey,
        PUBLISHER,
    ]
    signature = subprocess.run(
        [signer],
        input="\n".join(lines),
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    ).stdout.strip()
    if not re.fullmatch(r"0x[0-9a-fA-F]{128}", signature):
        raise ValueError("invalid signer response")
    return {
        "X-Bittensor-Version": "1",
        "X-Bittensor-Hotkey": hotkey,
        "X-Bittensor-Receiver": PUBLISHER,
        "X-Bittensor-Nonce": nonce,
        "X-Bittensor-Signature": signature,
    }


def forecast(
    history: list[float],
    *,
    cutoff: str,
    signer: str | None,
    recordings: dict | None = None,
) -> Forecast:
    body = payload(history)
    headers = _headers(body, signer)
    headers["Content-Type"] = "application/json"
    headers["Idempotency-Key"] = hashlib.sha256(cutoff.encode() + body).hexdigest()
    conn = http.client.HTTPSConnection(HOST, timeout=15)
    try:
        conn.request("POST", PATH, body, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"Ephemeris HTTP {response.status}")
        data = json.loads(response.read(65537))
        result = parse(data)
        if recordings is not None:
            q = data["forecasts"][0]["quantiles"]
            recordings[cutoff] = {
                "sha256": hashlib.sha256(body).hexdigest(),
                "response": {
                    "forecasts": [{"quantiles": {k: q[k] for k in ("0.5", "0.9")}}],
                    "meta": {"request_id": result.request_id},
                },
            }
        return result
    finally:
        conn.close()


Predict = Callable[[list[float], str], Forecast]
