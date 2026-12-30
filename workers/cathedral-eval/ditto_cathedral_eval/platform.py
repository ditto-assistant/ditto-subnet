"""Platform Cathedral eval endpoints.

``POST /api/v1/cathedral-eval/lease`` (204 = no work) returns::

    {"lease": <LeasePublic JSON>,
     "runner_policy": <RunnerPolicy JSON>,
     "room_input_b64": <base64 of the exact lease.json bytes for the room>}

``POST .../leases/{id}/result {"bundle": ...}`` and
``POST .../leases/{id}/failure {"code": ..., "detail": ...}`` resolve it.
Authentication: ``Authorization: Bearer <worker token>`` (read from a file)
plus ``X-Cathedral-Eval-Worker``, like the screener's service token.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import quote

import httpx

from ditto_cathedral_attestation import LeasePublic, RunnerPolicy, VerificationError

API: Final = "/api/v1/cathedral-eval"


class PlatformError(Exception):
    """A Platform call failed (transport or non-2xx)."""


class LeaseInvalid(Exception):
    """Platform issued a lease the worker cannot run (reported as a failure)."""

    def __init__(self, lease_id: str | None, detail: str) -> None:
        super().__init__(detail)
        self.lease_id = lease_id


@dataclass(frozen=True)
class IssuedLease:
    lease: LeasePublic
    policy: RunnerPolicy
    room_input: bytes


def parse_lease(body: object) -> IssuedLease:
    if not isinstance(body, dict):
        raise LeaseInvalid(None, "lease answer is not an object")
    raw_lease = body.get("lease")
    lease_id = raw_lease.get("lease_id") if isinstance(raw_lease, dict) else None
    lease_id = lease_id if isinstance(lease_id, str) else None
    try:
        lease = LeasePublic.from_json(raw_lease if isinstance(raw_lease, dict) else {})
        policy = RunnerPolicy.from_json(body.get("runner_policy") or {})
    except VerificationError as exc:
        raise LeaseInvalid(lease_id, f"{exc.code}: {exc.detail}") from exc
    if policy.digest() != lease.runner_policy_digest:
        raise LeaseInvalid(lease.lease_id, "runner policy digest mismatch")
    raw_room_input = body.get("room_input_b64")
    if not isinstance(raw_room_input, str) or not raw_room_input:
        raise LeaseInvalid(lease.lease_id, "room_input_b64 is not base64 JSON")
    try:
        room_input = base64.b64decode(raw_room_input, validate=True)
        room_obj = json.loads(room_input)
    except (ValueError, binascii.Error) as exc:
        raise LeaseInvalid(lease.lease_id, "room_input_b64 is not base64 JSON") from exc
    # The room reads the public fields from the same bytes; they must agree.
    try:
        room_lease = LeasePublic.from_json(
            room_obj if isinstance(room_obj, dict) else {}
        )
    except VerificationError as exc:
        raise LeaseInvalid(lease.lease_id, "room input has no lease fields") from exc
    if room_lease != lease:
        raise LeaseInvalid(lease.lease_id, "room input names another lease")
    return IssuedLease(lease=lease, policy=policy, room_input=room_input)


class PlatformClient:
    def __init__(
        self,
        base_url: str,
        read_token: Callable[[], str],
        client: httpx.AsyncClient,
        *,
        worker_id: str,
    ) -> None:
        self._base = base_url.rstrip("/") + API
        self._read_token = read_token
        self._client = client
        self._worker_id = worker_id

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._read_token()}",
            "X-Cathedral-Eval-Worker": self._worker_id,
        }

    async def _post(self, path: str, body: Any) -> httpx.Response:
        try:
            response = await self._client.post(
                self._base + path, headers=self._headers(), json=body, timeout=60.0
            )
        except httpx.HTTPError as exc:
            raise PlatformError(
                f"POST {API}{path.split('?')[0]} transport error ({type(exc).__name__})"
            ) from exc
        if response.status_code >= 300 and response.status_code != 204:
            raise PlatformError(
                f"POST {API}{path} answered HTTP {response.status_code}"
            )
        return response

    async def lease(self) -> IssuedLease | None:
        response = await self._post("/lease", {"worker_id": self._worker_id})
        if response.status_code == 204:
            return None
        try:
            body = response.json()
        except ValueError as exc:
            raise LeaseInvalid(None, "lease answer is not JSON") from exc
        return parse_lease(body)

    async def submit_result(self, lease_id: str, bundle: dict[str, Any]) -> None:
        await self._post(
            f"/leases/{quote(lease_id, safe='')}/result", {"bundle": bundle}
        )

    async def report_failure(self, lease_id: str, code: str, detail: str) -> None:
        await self._post(
            f"/leases/{quote(lease_id, safe='')}/failure",
            {"code": code, "detail": detail[:2000]},
        )
