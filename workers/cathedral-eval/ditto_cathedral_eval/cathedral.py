"""Cathedral sandbox API client for eval rooms.

Adapted from the screener's sealed-build client
(``workers/screener/ditto_screener/cathedral_build.py``, PR #3708): the same
request discipline (Idempotency-Key on every write, retried reads and create,
error text that names only the route and status), confirmed delete, and paged
evidence merged until it ends in a terminal delete. It is copied rather than
imported because workers do not import across components.

Every action on a room becomes a signed guest receipt, and the verifier accepts
exactly ``create -> file_put -> exec -> file_get x2 -> delete``. This client
therefore offers no extra reads of room files and no terminal.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

EVIDENCE_SCHEMA: Final = "cathedral_sandbox_evidence_v1"
_RETRYABLE_STATUS: Final = frozenset({502, 503, 504})
_GET_ATTEMPTS: Final = 4
_MAX_EVIDENCE_PAGES: Final = 10_000
_ID: Final = re.compile(r"[A-Za-z0-9_-]{1,128}")
_EXEC_POST_PATH: Final = re.compile(r"^/v1/sandboxes/[^/]+/execs$")
_USER_AGENT: Final = "ditto-cathedral-eval/1.0"


class CathedralError(Exception):
    """Cathedral, the transport, or the room failed. Never the miner's fault."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class CathedralExecFailed(CathedralError):
    """The canonical command ran and exited non-zero (no statement written)."""

    def __init__(self, exit_code: object, stdout_tail: str) -> None:
        super().__init__(f"room command exited {exit_code!r}")
        self.exit_code = exit_code
        self.stdout_tail = stdout_tail


def evidence_has_terminal_delete(evidence: object) -> bool:
    """True when the evidence records the room's closure on both sides.

    Cathedral must have logged ``sandbox.delete`` and the guest chain must end
    in a ``delete`` receipt with no "still runs" note; otherwise the receipt
    chain is not closed and the verifier rejects it as incomplete.
    """
    if not isinstance(evidence, dict):
        return False
    cathedral = evidence.get("cathedral_receipts")
    if not isinstance(cathedral, dict) or not isinstance(
        cathedral.get("receipts"), list
    ):
        return False
    if not any(
        isinstance(entry, dict) and entry.get("action") == "sandbox.delete"
        for entry in cathedral["receipts"]
    ):
        return False
    guest = evidence.get("guest_receipts")
    if not isinstance(guest, dict) or guest.get("capture") != "full":
        return False
    note = guest.get("capture_note")
    if isinstance(note, str) and "still runs" in note.lower():
        return False
    entries = guest.get("receipts")
    if not isinstance(entries, list) or not entries:
        return False
    last = entries[-1]
    return isinstance(last, dict) and (
        last.get("event") == "delete" or last.get("action") == "delete"
    )


async def merge_evidence_pages(
    fetch: Callable[[int, int], Awaitable[dict[str, Any]]], sandbox_id: str
) -> dict[str, Any]:
    """Merge paged ``/evidence`` into one bundle (ctcli ``merge_pages``)."""

    def check(page: object) -> dict[str, Any]:
        if (
            not isinstance(page, dict)
            or page.get("schema") != EVIDENCE_SCHEMA
            or not isinstance(page.get("cathedral_receipts"), dict)
        ):
            raise CathedralError("evidence is not a sandbox bundle")
        if page.get("sandbox_id") != sandbox_id:
            raise CathedralError("evidence is for another sandbox")
        return page

    def guest_of(page: dict[str, Any]) -> dict[str, Any]:
        value = page.get("guest_receipts")
        return value if isinstance(value, dict) else {}

    def guest_key(entry: object) -> object:
        if isinstance(entry, dict) and isinstance(entry.get("hotel_receipt_b64"), str):
            return ("header", entry["hotel_receipt_b64"])
        return (
            "id",
            entry.get("receipt_id") if isinstance(entry, dict) else repr(entry),
        )

    bundle = check(await fetch(0, 0))
    guest = guest_of(bundle) or None
    receipts = list(bundle["cathedral_receipts"].get("receipts") or [])
    guest_receipts = list(guest.get("receipts") or []) if guest else []
    page = bundle
    for _ in range(_MAX_EVIDENCE_PAGES):
        if (
            page["cathedral_receipts"].get("next_after") is None
            and guest_of(page).get("next_offset") is None
        ):
            break
        last_n = (
            receipts[-1].get("n", 0)
            if receipts and isinstance(receipts[-1], dict)
            else 0
        )
        page = check(await fetch(last_n, len(guest_receipts)))
        new = [
            r
            for r in page["cathedral_receipts"].get("receipts") or []
            if isinstance(r, dict) and isinstance(r.get("n"), int) and r["n"] > last_n
        ]
        if guest is None and guest_of(page):
            guest = guest_of(page)
        held = {guest_key(r) for r in guest_receipts}
        more = [
            r for r in guest_of(page).get("receipts") or [] if guest_key(r) not in held
        ]
        receipts += new
        guest_receipts += more
        if not new and not more:
            raise CathedralError("evidence pages did not move forward")
    else:
        raise CathedralError("evidence has too many pages")
    merged = dict(bundle)
    merged["cathedral_receipts"] = {
        **bundle["cathedral_receipts"],
        "receipts": receipts,
        "after": 0,
        "next_after": None,
        "head": page["cathedral_receipts"].get("head"),
    }
    if guest is not None:
        last_guest = guest_of(page) or guest
        merged["guest_receipts"] = {
            **guest,
            **{k: v for k, v in last_guest.items() if k in ("capture", "capture_note")},
            "receipts": guest_receipts,
            "offset": 0,
            "next_offset": None,
            "count": max(int(last_guest.get("count") or 0), len(guest_receipts)),
        }
    merged["complete"] = True
    return merged


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    stdout_tail: str


class CathedralClient:
    """One Cathedral API origin with one API key (read per call from a file)."""

    def __init__(
        self,
        api_url: str,
        read_key: Callable[[], str],
        client: httpx.AsyncClient,
        *,
        team_id: str | None = None,
        retry_delay: float = 2.0,
        poll_interval: float = 3.0,
        delete_timeout: float = 180.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._api_url = api_url.rstrip("/")
        self._read_key = read_key
        self._client = client
        self._team_id = team_id.strip() if team_id and team_id.strip() else None
        self._retry_delay = retry_delay
        self._poll_interval = poll_interval
        self._delete_timeout = delete_timeout
        self._sleep = sleep

    async def _call(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        content: bytes | None = None,
        idempotency: str | None = None,
        timeout: float = 60.0,
    ) -> httpx.Response:
        if method in {"POST", "PUT", "DELETE"} and idempotency is None:
            raise CathedralError(f"{method} needs an Idempotency-Key")
        headers = {
            "Authorization": f"Bearer {self._read_key()}",
            "User-Agent": _USER_AGENT,
        }
        if self._team_id is not None:
            headers["X-Cathedral-Team"] = self._team_id
        if idempotency is not None:
            headers["Idempotency-Key"] = idempotency
        if content is not None:
            headers["Content-Type"] = "application/octet-stream"
        route = path.split("?")[0]
        # Reads and idempotent create/exec writes are retried so a lost answer
        # or transient gateway error cannot strand a paid room or abort a run.
        attempts = (
            _GET_ATTEMPTS
            if method == "GET"
            or (
                method == "POST"
                and (route == "/v1/sandboxes" or _EXEC_POST_PATH.fullmatch(route))
            )
            else 1
        )
        response: httpx.Response | None = None
        for attempt in range(1, attempts + 1):
            try:
                response = await self._client.request(
                    method,
                    self._api_url + path,
                    headers=headers,
                    json=json_body,
                    content=content,
                    timeout=httpx.Timeout(timeout, connect=10.0),
                )
            except httpx.HTTPError as error:
                if attempt < attempts:
                    await self._sleep(self._retry_delay * attempt)
                    continue
                # Exception text can carry the request; name only its type.
                raise CathedralError(
                    f"{method} {route} transport error ({type(error).__name__})"
                ) from error
            if response.status_code in _RETRYABLE_STATUS and attempt < attempts:
                await self._sleep(self._retry_delay * attempt)
                continue
            break
        assert response is not None
        if response.status_code >= 300:
            raise CathedralError(
                f"{method} {route} answered HTTP {response.status_code}",
                status_code=response.status_code,
            )
        return response

    @staticmethod
    def _json(response: httpx.Response, what: str) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError as error:
            raise CathedralError(f"{what} did not answer JSON") from error
        if not isinstance(body, dict):
            raise CathedralError(f"{what} did not answer an object")
        return body

    # -- room lifecycle --------------------------------------------------------

    async def create_room(
        self,
        *,
        key: str,
        template: str,
        image: str,
        lifetime_seconds: int,
        max_spend_usd: float,
        hotel_id: str | None,
    ) -> str:
        body: dict[str, Any] = {
            "required_hardware": "amd_sev_snp",
            "template": template,
            "image": image,
            "network": "internet",
            "lifetime_seconds": lifetime_seconds,
            "max_spend_usd": max_spend_usd,
        }
        if hotel_id:
            body["tenancy"] = "dedicated"
            body["dedicated_hotel"] = hotel_id
        response = await self._call(
            "POST", "/v1/sandboxes", json_body=body, idempotency=key
        )
        sandbox_id = self._json(response, "create room").get("id")
        if not isinstance(sandbox_id, str) or not _ID.fullmatch(sandbox_id):
            raise CathedralError("create room returned no usable id")
        return sandbox_id

    async def wait_running(
        self, sandbox_id: str, *, image_digest: str, timeout: float = 600.0
    ) -> None:
        give_up = time.monotonic() + timeout
        while True:
            response = await self._call(
                "GET", f"/v1/sandboxes/{sandbox_id}", timeout=30.0
            )
            room = self._json(response, "room state")
            state = room.get("state")
            if state == "running":
                if room.get("image_digest") != image_digest:
                    raise CathedralError(
                        f"room image digest {room.get('image_digest')!r} is not "
                        f"the pinned {image_digest}"
                    )
                return
            if state in {"failed", "deleted", "deleting"}:
                raise CathedralError(f"room ended before use ({state})")
            if time.monotonic() >= give_up:
                raise CathedralError("room did not become ready in time")
            await self._sleep(self._poll_interval)

    async def put_file(
        self,
        sandbox_id: str,
        path: str,
        content: bytes,
        *,
        key: str,
        mode: str = "384",
    ) -> None:
        # Cathedral validates `mode` as decimal 0..0o777 (511) and formats it
        # back to octal on the hotel bridge, so mode 0o600 is sent as "384".
        await self._call(
            "PUT",
            f"/v1/sandboxes/{sandbox_id}/files?mode={mode}&path={quote(path, safe='')}",
            content=content,
            idempotency=key,
            timeout=300.0,
        )

    async def run_exec(
        self, sandbox_id: str, command: list[str], *, timeout_seconds: int, key: str
    ) -> ExecResult:
        response = await self._call(
            "POST",
            f"/v1/sandboxes/{sandbox_id}/execs",
            json_body={"command": command, "timeout_seconds": timeout_seconds},
            idempotency=key,
        )
        exec_id = self._json(response, "start exec").get("exec_id")
        if not isinstance(exec_id, str) or not _ID.fullmatch(exec_id):
            raise CathedralError("start exec returned no usable id")
        give_up = time.monotonic() + timeout_seconds + 120
        while True:
            response = await self._call(
                "GET",
                f"/v1/sandboxes/{sandbox_id}/execs/{quote(exec_id)}?wait=25",
                timeout=60.0,
            )
            status = self._json(response, "exec status")
            if status.get("state") != "running":
                break
            if time.monotonic() >= give_up:
                raise CathedralError("exec did not finish in time")
        stdout = status.get("stdout")
        tail = stdout[-2000:] if isinstance(stdout, str) else ""
        exit_code = status.get("exit_code")
        if not isinstance(exit_code, int) or isinstance(exit_code, bool):
            raise CathedralError(
                f"exec status has no usable exit code (state={status.get('state')!r})"
            )
        if exit_code != 0:
            raise CathedralExecFailed(exit_code, tail)
        return ExecResult(exit_code=0, stdout_tail=tail)

    async def get_file(self, sandbox_id: str, path: str, *, max_bytes: int) -> bytes:
        response = await self._call(
            "GET",
            f"/v1/sandboxes/{sandbox_id}/files?max_bytes={max_bytes}"
            f"&path={quote(path, safe='')}",
            timeout=300.0,
        )
        return response.content

    async def delete_room(self, sandbox_id: str, *, key: str) -> bool:
        """Delete and wait for ``deleted``. Never raises; False if unconfirmed.

        The DELETE is re-sent (same key) until it is accepted: one gateway error
        must not leave a paid room running to the end of its lifetime.
        """
        path = f"/v1/sandboxes/{sandbox_id}"
        give_up = time.monotonic() + self._delete_timeout
        accepted = False
        while True:
            if not accepted:
                try:
                    await self._call("DELETE", path, idempotency=key)
                    accepted = True
                except CathedralError as error:
                    if error.status_code == 404:
                        accepted = True
                    else:
                        logger.warning(
                            "cathedral room %s delete failed: %s", sandbox_id, error
                        )
            try:
                response = await self._call("GET", path, timeout=30.0)
                if self._json(response, "room state").get("state") == "deleted":
                    return True
            except CathedralError as error:
                if error.status_code == 404:
                    return True
                logger.warning(
                    "cathedral room %s state check failed: %s", sandbox_id, error
                )
            if time.monotonic() >= give_up:
                logger.warning(
                    "cathedral room %s was not confirmed deleted", sandbox_id
                )
                return False
            await self._sleep(self._poll_interval)

    async def closed_evidence(
        self, sandbox_id: str, *, attempts: int = 5
    ) -> dict[str, Any]:
        """Fetch merged evidence until it ends in a terminal delete."""

        async def fetch(after: int, offset: int) -> dict[str, Any]:
            response = await self._call(
                "GET",
                f"/v1/sandboxes/{sandbox_id}/evidence?after={after}&room_offset={offset}",
                timeout=180.0,
            )
            return self._json(response, "evidence")

        for attempt in range(1, attempts + 1):
            evidence = await merge_evidence_pages(fetch, sandbox_id)
            if evidence_has_terminal_delete(evidence):
                return evidence
            if attempt < attempts:
                await self._sleep(self._retry_delay * attempt)
        raise CathedralError(
            f"evidence still lacked a terminal delete after {attempts} attempts"
        )
