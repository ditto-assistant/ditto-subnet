"""Paid bounty claims: signed holds, simulated fees and refund-on-loss (#2942, P2).

Real PostgreSQL, real sr25519 signatures, the real GitHub link flow (with a
fake provider) and the real CLA signing flow. Only the chain is mocked.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import bittensor
import httpx
import pytest
from sqlalchemy import func, select

from ditto.api_models.bounty import (
    BountyClaimRequest,
    BountyFeeReceipt,
    bounty_claim_message,
    bounty_team_digest,
    simulated_fee_block_hash,
)
from ditto.api_server import bounty_claims
from ditto.api_server.bounty_claims import BountyFeeRejected, VerifiedBountyFee
from ditto.chain import ChainConnectionError
from ditto.db.models import (
    BountyActionNonce,
    BountyClaim,
    BountyClaimControl,
    BountyFeePayment,
    BountyObligation,
    BountySlot,
)
from ditto.tests.api_server.endpoints.test_admin_artifact_release_settings import (
    _HEADERS as _ADMIN_TOKEN,
)
from ditto.tests.api_server.endpoints.test_admin_artifact_release_settings import (
    _install as admin_install,
)
from ditto.tests.api_server.endpoints.test_bounties import TERMS
from ditto.tests.api_server.endpoints.test_bounties import preview as preview_bounty
from ditto.tests.api_server.endpoints.test_bounties import publish as publish_bounty
from ditto.tests.api_server.endpoints.test_contributor_cla import (
    publish as publish_cla,
)
from ditto.tests.api_server.endpoints.test_contributor_cla import signed as signed_cla
from ditto.tests.api_server.endpoints.test_miner_ditto_link import _sign_in
from ditto.tests.api_server.endpoints.test_miner_github_link import (
    browser_flow,
    signed_link,
)
from ditto.tests.api_server.endpoints.test_miner_github_link import (
    setup as github_setup,
)

pytestmark = pytest.mark.asyncio
_ACTOR = "operator-fixture@example.com"
_HEADERS = {**_ADMIN_TOKEN, "X-Admin-Actor": _ACTOR}
REPO = "ditto-assistant/ditto-subnet"
ISSUE = 2942
CLAIMS = "/api/v1/bounties/claims"


@dataclass(frozen=True)
class Person:
    hotkey: bittensor.Keypair
    coldkey: bittensor.Keypair
    login: str
    user_id: int


def person(name: str, user_id: int) -> Person:
    return Person(
        hotkey=bittensor.Keypair.create_from_uri(f"//{name}"),
        coldkey=bittensor.Keypair.create_from_uri(f"//{name}//cold"),
        login=f"{name.lower()}-dev",
        user_id=user_id,
    )


ALICE, BOB, CAROL, DAVE = (
    person("Alice", 101),
    person("Bob", 102),
    person("Carol", 103),
    person("Dave", 104),
)


class World:
    """The app, its GitHub fake, chain owners and the published bounty."""

    def __init__(self, app, client, maker):
        self.app, self.client, self.maker = app, client, maker
        self.provider = github_setup(app, maker)
        admin_install(app, maker)
        app.state.session_maker = maker
        self.owners: dict[str, str] = {}
        app.state.chain.get_coldkey_for_hotkey = AsyncMock(
            side_effect=lambda hotkey, *_args: self.owners[hotkey]
        )
        self.detail: dict = {}

    async def link(self, who: Person, *, sign_cla: bool = True) -> None:
        self.owners[who.hotkey.ss58_address] = who.coldkey.ss58_address
        self.provider.user_id, self.provider.login = who.user_id, who.login
        self.provider.accounts = {**self.provider.accounts, who.login: who.user_id}
        token = await _sign_in(self.client, who.hotkey)
        started, _, _ = await browser_flow(self.client, token)
        linked = await self.client.post(
            "/api/v1/me/github-link/confirm",
            headers={"authorization": f"Bearer {token}"},
            json=signed_link(
                who.hotkey, started["attempt_id"], user_id=who.user_id, login=who.login
            ),
        )
        assert linked.status_code == 200, linked.text
        if sign_cla:
            await self.sign_cla(who)

    async def sign_cla(self, who: Person) -> None:
        signed = await self.client.post(
            "/api/v1/cla/sign", json=signed_cla(who.hotkey, self.agreement)
        )
        assert signed.status_code == 200, signed.text

    async def start(self, *people: Person, **terms) -> None:
        self.agreement = await publish_cla(self.client)
        for who in people:
            await self.link(who)
        published = await publish_bounty(self.client, issue=ISSUE, terms=terms)
        assert published.status_code == 200, published.text
        await self.refresh()

    async def refresh(self) -> dict:
        board = (await self.client.get("/api/v1/public/bounties")).json()
        bounty_id = board["items"][0]["bounty_id"]
        self.detail = (
            await self.client.get(f"/api/v1/public/bounties/{bounty_id}")
        ).json()
        return self.detail

    def body(
        self,
        who: Person,
        *,
        kind: str = "hotkey",
        signer: bittensor.Keypair | None = None,
        issued: datetime | None = None,
        nonce: UUID | None = None,
        **over,
    ) -> dict:
        summary = self.detail["summary"]
        payee = over.get("payee_coldkey", who.coldkey.ss58_address)
        login = over.get("github_login", who.login)
        fields = {
            "netuid": 118,
            "repo": REPO,
            "issue": ISSUE,
            "revision": summary["current_revision"],
            "spec_digest": summary["spec_digest"],
            "hotkey": who.hotkey.ss58_address,
            "payee_coldkey": payee,
            "github_login": login,
            "team_digest": bounty_team_digest(
                payee_coldkey=payee, members=[(who.hotkey.ss58_address, login)]
            ),
            "nonce": nonce or uuid4(),
            "issued_at": issued or datetime.now(UTC),
        }
        fields.update(over)
        key = signer or (who.coldkey if kind == "coldkey" else who.hotkey)
        payload = bounty_claim_message(**fields, key_kind=kind, signer=key.ss58_address)
        return {
            **{k: str(v) if isinstance(v, UUID) else v for k, v in fields.items()},
            "issued_at": fields["issued_at"].isoformat(),
            "proof": {
                "key_kind": kind,
                "signer": key.ss58_address,
                "signature": key.sign(payload).hex(),
            },
        }

    async def hold(self, who: Person, **kwargs):
        return await self.client.post(CLAIMS, json=self.body(who, **kwargs))

    async def confirm(self, claim: dict, receipt: dict | None = None):
        return await self.client.post(
            f"{CLAIMS}/{claim['claim_id']}/confirm",
            json={"receipt": receipt or claim["simulated_receipt"]},
        )

    async def counts(self) -> dict[str, int]:
        async with self.maker() as session:
            return {
                model.__tablename__: int(
                    await session.scalar(select(func.count()).select_from(model))
                )
                for model in (
                    BountyActionNonce,
                    BountyClaim,
                    BountyFeePayment,
                    BountyObligation,
                    BountyClaimControl,
                )
            }


@pytest.fixture
async def world(app, client, session_maker):
    return World(app, client, session_maker)


def travel(monkeypatch, delta: timedelta) -> None:
    """Move the clock the claim engine and the public reads share."""
    monkeypatch.setattr(bounty_claims, "utcnow", lambda: datetime.now(UTC) + delta)


async def test_an_exact_receipt_retry_needs_no_chain_read(world):
    await world.start(ALICE, BOB)
    alice = (await world.hold(ALICE)).json()
    bob = (await world.hold(BOB)).json()
    paid = await world.confirm(alice)
    assert paid.status_code == 200, paid.text
    world.app.state.chain.get_finalized_block = AsyncMock(
        side_effect=ChainConnectionError("fixture outage")
    )
    # A recorded receipt returns its outcome while finalized ownership is down;
    # a receipt not yet recorded still needs it.
    again = await world.confirm(alice)
    assert again.status_code == 200 and again.json() == paid.json()
    unpaid = await world.confirm(bob)
    assert unpaid.status_code == 503 and "finalized ownership" in unpaid.text
    assert (await world.counts())["bounty_fee_payments"] == 1


async def test_concurrent_identical_holds_record_one_claim(world):
    await world.start(ALICE)
    body = world.body(ALICE)
    results = await asyncio.gather(
        *(world.client.post(CLAIMS, json=body) for _ in range(3))
    )
    assert {r.status_code for r in results} == {200}
    assert len({r.json()["claim_id"] for r in results}) == 1
    assert (await world.counts())["bounty_claims"] == 1


async def test_a_hold_that_loses_its_nonce_race_reads_the_winner_now(
    world, monkeypatch
):
    await world.start(ALICE)
    body = world.body(ALICE)
    first = await world.client.post(CLAIMS, json=body)
    assert first.status_code == 200, first.text
    base, late, lookups = datetime.now(UTC), False, 0
    real_retry, real_violation = bounty_claims._retry_of, bounty_claims.unique_violation

    async def racing_retry(session, request, *, now):
        # The first lookup runs before the winner commits, so finds nothing.
        nonlocal lookups
        lookups += 1
        return None if lookups == 1 else await real_retry(session, request, now=now)

    def violation(exc):
        # The winner's hold lapses while this request handles the conflict.
        nonlocal late
        late = True
        return real_violation(exc)

    monkeypatch.setattr(bounty_claims, "_retry_of", racing_retry)
    monkeypatch.setattr(bounty_claims, "unique_violation", violation)
    view = await bounty_claims.hold_claim(
        world.maker,
        chain=world.app.state.chain,
        github=world.app.state.github_link,
        body=BountyClaimRequest.model_validate(body),
        netuid=118,
        clock=lambda: base + (timedelta(minutes=31) if late else timedelta()),
    )
    assert (lookups, view.claim_id) == (2, UUID(first.json()["claim_id"]))
    assert view.state == "hold_expired"


async def test_a_coldkey_proof_is_signed_by_the_payee(world):
    await world.start(ALICE)
    held = await world.hold(ALICE, kind="coldkey")
    assert held.status_code == 200, held.text
    forged = await world.hold(ALICE, kind="coldkey", signer=BOB.coldkey)
    assert forged.status_code == 400 and "payee coldkey" in forged.text


async def test_a_revision_cannot_make_a_live_claimant_the_reviewer(world):
    # A claim is refused when its login is the reviewer's; a later revision
    # must not make the holder of a live claim the reviewer either.
    await world.start(ALICE, BOB)
    assert (await world.hold(ALICE)).status_code == 200
    renamed = {"reviewer_login": ALICE.login.upper()}
    shown = await preview_bounty(world.client, issue=ISSUE, expected=1, terms=renamed)
    assert any("holds a live claim" in refusal for refusal in shown["refusals"])
    refused = await publish_bounty(world.client, issue=ISSUE, expected=1, terms=renamed)
    assert refused.status_code == 409 and "holds a live claim" in refused.text
    assert (await world.refresh())["summary"]["current_revision"] == 1
    # Anyone without a live claim on the bounty may still be named.
    other = {"reviewer_login": BOB.login}
    named = await publish_bounty(world.client, issue=ISSUE, expected=1, terms=other)
    assert named.status_code == 200, named.text


@pytest.mark.parametrize(
    "case,status,message",
    [
        ("netuid", 400, "netuid"),
        ("team", 400, "solo"),
        ("signature", 400, "did not verify"),
        ("stale", 400, "expired"),
        ("digest", 409, "terms changed"),
        ("reviewer", 403, "reviewer cannot claim"),
        ("payee", 403, "Owner(hotkey)"),
        ("login", 403, "active verified link"),
        ("github", 503, "retry before claiming"),
        ("chain", 503, "finalized ownership unavailable"),
    ],
)
async def test_refused_claims_write_nothing(world, case, status, message):
    # GitHub logins are case-insensitive: any spelling of hers is the reviewer.
    reviewer = {"reviewer_login": ALICE.login.upper()} if case == "reviewer" else {}
    await world.start(ALICE, **reviewer)
    await world.link(BOB, sign_cla=False)
    who, over, body = ALICE, {}, None
    if case == "netuid":
        over = {"netuid": 119}
    elif case == "team":
        over = {"team_digest": "00" * 32}
    elif case == "stale":
        over = {"issued_at": datetime.now(UTC) - timedelta(days=2)}
    elif case == "revision":
        over = {"revision": 2}
    elif case == "digest":
        over = {"spec_digest": "00" * 32}
    elif case == "unknown":
        over = {"issue": 9999}
    elif case == "payee":
        over = {"payee_coldkey": BOB.coldkey.ss58_address}
    elif case == "unlinked":
        who = person("Eve", 105)
        world.owners[who.hotkey.ss58_address] = who.coldkey.ss58_address
    elif case == "login":
        over = {"github_login": BOB.login}
    elif case == "unsigned":
        who = BOB
    elif case == "github":
        world.provider.users_reply = lambda: httpx.Response(503)
    elif case == "chain":
        world.app.state.chain.get_finalized_block = AsyncMock(
            side_effect=ChainConnectionError("fixture outage")
        )
    body = world.body(who, **over)
    if case == "signature":
        body["proof"]["signature"] = "00" * 64
    refused = await world.client.post(CLAIMS, json=body)
    assert refused.status_code == status, refused.text
    assert message in refused.json()["message"]
    assert (await world.counts())["bounty_claims"] == 0
    assert (await world.counts())["bounty_action_nonces"] == 0


async def test_claims_need_the_cla_even_with_the_upload_gate_off(world):
    # The upload gate is seeded off; the bounty guard still refuses.
    await world.start(ALICE)
    await world.link(BOB, sign_cla=False)
    refused = await world.hold(BOB)
    assert refused.status_code == 403 and "cla sign" in refused.text
    await world.sign_cla(BOB)
    assert (await world.hold(BOB)).status_code == 200


async def test_a_lapsed_hold_reads_open_and_its_late_fee_is_refunded(
    world, monkeypatch
):
    await world.start(ALICE, BOB)
    claim = (await world.hold(ALICE)).json()
    travel(monkeypatch, timedelta(minutes=31))
    # Public reads never write: past the hold the slot reads open at once.
    detail = await world.refresh()
    async with world.maker() as session:
        assert (await session.get(BountySlot, UUID(claim["slot_id"]))).status == "held"
    assert detail["summary"]["slots"]["open"] == 3
    assert detail["slots"][0]["status"] == "open"
    assert detail["slots"][0]["claimant"] is None
    assert detail["slots"][0]["status_changed_at"] == claim["hold_expires_at"]
    # The claim's state is derived, so the lapsed, unpaid hold reads expired
    # without any write to the claim.
    lapsed = (await world.client.get(f"{CLAIMS}/{claim['claim_id']}")).json()
    assert (lapsed["state"], lapsed["slot_status"]) == ("hold_expired", "open")
    late = await world.confirm(claim)
    assert late.status_code == 200, late.text
    refund = late.json()
    assert refund["state"] == "refund_owed" and refund["slot_status"] == "open"
    assert [r["reason"] for r in refund["refunds"]] == ["hold_expired"]
    assert refund["refunds"][0]["amount_alpha_rao"] == TERMS["entry_fee_alpha_rao"]
    assert refund["refunds"][0]["payee_coldkey"] == ALICE.coldkey.ss58_address
    assert refund["refunds"][0]["simulated"] is True
    # The release is stamped at the hold's end, not when it was noticed.
    events = (await world.refresh())["events"]
    expired = next(e for e in events if e["kind"] == "hold_expired")
    assert expired["recorded_at"] == claim["hold_expires_at"]
    assert events[-1]["kind"] == "fee_refund_owed"
    # Resending the receipt returns the refund; it is never charged twice.
    again = await world.confirm(claim)
    assert again.status_code == 200 and again.json() == refund
    assert (await world.counts())["bounty_obligations"] == 1
    # The reopened slot is free for the next contributor.
    taken = await world.hold(BOB)
    assert taken.status_code == 200 and taken.json()["position"] == 1
    # Bob's hold is his own; Alice's claim still reads its released slot.
    mine = (await world.client.get(f"{CLAIMS}/{claim['claim_id']}")).json()
    assert (mine["state"], mine["slot_status"]) == ("refund_owed", "open")


async def test_a_lock_wait_past_the_hold_lapses_it(world, monkeypatch):
    await world.start(ALICE)
    clock = [datetime.now(UTC)]
    monkeypatch.setattr(bounty_claims, "utcnow", lambda: clock[0])
    claim = (await world.hold(ALICE)).json()
    locked = bounty_claims.locked_bounty

    async def slow_lock(session, bounty_id):
        held = await locked(session, bounty_id)
        clock[0] += timedelta(minutes=31)  # another transaction held the row
        return held

    monkeypatch.setattr(bounty_claims, "locked_bounty", slow_lock)
    late = (await world.confirm(claim)).json()
    assert late["state"] == "refund_owed"
    assert late["refunds"][0]["reason"] == "hold_expired"


@pytest.mark.parametrize("change", ["owner", "unlinked", "cla_resigned"])
async def test_an_identity_change_before_payment_refunds_and_releases(world, change):
    await world.start(ALICE, BOB)
    claim = (await world.hold(ALICE)).json()
    if change == "owner":
        world.owners[ALICE.hotkey.ss58_address] = BOB.coldkey.ss58_address
    elif change == "unlinked":
        # An operator revokes the link through the audited path.
        link = (
            await world.client.get(
                f"/api/v1/public/github-link/{ALICE.hotkey.ss58_address}"
            )
        ).json()["link"]
        route = f"/api/v1/admin/github-links/{link['link_id']}"
        control = (await world.client.get(route, headers=_HEADERS)).json()
        revoked = await world.client.post(
            f"{route}/revoke",
            headers=_HEADERS,
            json={
                "reason": "fixture hostile link",
                "confirmation": control["confirmation"],
            },
        )
        assert revoked.status_code == 200, revoked.text
    else:
        # A newer agreement takes effect before the fee arrives; signing it
        # is still not the consent the hold was made under.
        world.agreement = await publish_cla(world.client, 2)
        if change == "cla_resigned":
            await world.sign_cla(ALICE)
    changed = (await world.confirm(claim)).json()
    assert changed["state"] == "refund_owed"
    assert changed["refunds"][0]["reason"] == "identity_changed"
    detail = await world.refresh()
    assert detail["slots"][0]["status"] == "open"
    assert detail["events"][-2]["kind"] == "hold_released"


async def test_only_the_hold_response_carries_the_rehearsal_receipt(world):
    await world.start(ALICE)
    body = world.body(ALICE)
    claim = (await world.client.post(CLAIMS, json=body)).json()
    assert claim["simulated_receipt"] is not None
    # An exact retry is the signer's own request, so it carries it too.
    again = (await world.client.post(CLAIMS, json=body)).json()
    assert again["simulated_receipt"] == claim["simulated_receipt"]
    read = (await world.client.get(f"{CLAIMS}/{claim['claim_id']}")).json()
    assert read["state"] == "held" and read["simulated_receipt"] is None
    # The public board names the claim, but its id alone pays nothing.
    guessed = hashlib.sha256(
        f"ditto-bounty-simulated-fee:v1:{claim['claim_id']}".encode()
    ).hexdigest()
    forged = await world.confirm(
        claim, {"block_hash": f"0x{guessed}", "block_number": 0, "extrinsic_index": 0}
    )
    assert forged.status_code == 402 and "rehearsal fee receipt" in forged.text
    assert (await world.counts())["bounty_fee_payments"] == 0
    paid = await world.confirm(claim)
    assert paid.status_code == 200 and paid.json()["state"] == "claimed"
    assert paid.json()["simulated_receipt"] is None


async def test_receipts_are_bound_to_their_claim_and_charged_once(world):
    await world.start(ALICE, BOB)
    alice = (await world.hold(ALICE)).json()
    bob = (await world.hold(BOB)).json()
    # Under the simulated verifier a receipt pays exactly one claim's fee.
    wrong = await world.confirm(alice, bob["simulated_receipt"])
    assert wrong.status_code == 402 and "rehearsal fee receipt" in wrong.text

    class OneReceipt:
        """A verifier that accepts one shared receipt for every claim."""

        async def verify(self, receipt, *, claim):
            if receipt.block_hash != "0x" + "11" * 32:
                raise BountyFeeRejected("unknown receipt")
            return VerifiedBountyFee(
                block_hash=receipt.block_hash,
                block_number=receipt.block_number,
                extrinsic_index=receipt.extrinsic_index,
                payer_coldkey=claim.payee_coldkey,
                amount_alpha_rao=claim.fee_alpha_rao,
                simulated=True,
            )

    world.app.state.bounty_fee_verifier = OneReceipt()
    shared = {"block_hash": "0x" + "11" * 32, "block_number": 7, "extrinsic_index": 2}
    assert (await world.confirm(alice, shared)).json()["state"] == "claimed"
    reused = await world.confirm(bob, shared)
    assert reused.status_code == 409 and "already paid another claim" in reused.text
    assert (await world.counts())["bounty_fee_payments"] == 1


async def test_a_second_payment_for_a_claimed_slot_is_refunded(world):
    await world.start(ALICE)
    claim = (await world.hold(ALICE)).json()
    assert (await world.confirm(claim)).json()["state"] == "claimed"

    class AnyReceipt:
        async def verify(self, receipt, *, claim):
            return VerifiedBountyFee(
                block_hash=receipt.block_hash,
                block_number=receipt.block_number,
                extrinsic_index=receipt.extrinsic_index,
                payer_coldkey=claim.payee_coldkey,
                amount_alpha_rao=claim.fee_alpha_rao,
                simulated=True,
            )

    world.app.state.bounty_fee_verifier = AnyReceipt()
    second = {"block_hash": "0x" + "22" * 32, "block_number": 9, "extrinsic_index": 0}
    duplicate = (await world.confirm(claim, second)).json()
    assert duplicate["state"] == "claimed"
    assert [r["reason"] for r in duplicate["refunds"]] == ["duplicate_payment"]
    assert duplicate["refunds"][0]["receipt"] == second


async def test_a_receipt_for_another_amount_or_payer_is_refused(world):
    await world.start(ALICE)
    claim = (await world.hold(ALICE)).json()

    class Short:
        async def verify(self, receipt, *, claim):
            return VerifiedBountyFee(
                block_hash=receipt.block_hash,
                block_number=0,
                extrinsic_index=0,
                payer_coldkey=claim.payee_coldkey,
                amount_alpha_rao=claim.fee_alpha_rao - 1,
                simulated=True,
            )

    world.app.state.bounty_fee_verifier = Short()
    refused = await world.confirm(claim)
    assert refused.status_code == 402 and "exact fee" in refused.text
    assert (await world.counts())["bounty_fee_payments"] == 0


async def test_simulated_verifier_refuses_live_funding():
    claim = BountyClaim(
        claim_id=uuid4(),
        funding_mode="live",
        payee_coldkey=ALICE.coldkey.ss58_address,
        fee_alpha_rao=1,
        signature="ab" * 64,
    )
    receipt = BountyFeeReceipt(
        block_hash=simulated_fee_block_hash(claim.claim_id, claim.signature),
        block_number=0,
        extrinsic_index=0,
    )
    with pytest.raises(BountyFeeRejected, match="live fee verifier"):
        await bounty_claims.SimulatedBountyFeeVerifier().verify(receipt, claim=claim)
