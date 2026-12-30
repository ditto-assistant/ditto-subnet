"""Protocol 38: local Cathedral attestation verification and the enforce fold.

``docs/design/cathedral-eval-offload.md`` sections 4, 5 and 8. Every bundle is
a fully signed synthetic one from ``ditto_cathedral_attestation.testing``; the
fake hotel's ARK, measurement and images are pinned in a test trust anchor.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from ditto.api_models.cathedral_eval import (
    CathedralAttestation,
    CathedralAttestationPage,
    CathedralVerdictReport,
)
from ditto.api_models.validator import (
    LedgerEntry,
    LedgerResponse,
    ValidatorHeartbeatRequest,
)
from ditto.tests.validator.test_worker import _config, _entry, _platform_with_ledger
from ditto.validator.cathedral_trust import (
    DEFAULT_TRUST_ANCHOR,
    PINNED_ARK_SHA256,
    PINNED_MEASUREMENTS,
    PINNED_ROOM_IMAGE_DIGEST,
    PINNED_TCB_FLOOR,
    WARN_SCORER_IMAGE_UNPINNED,
    CathedralTrustAnchor,
)
from ditto.validator.cathedral_verify import CathedralVerifier
from ditto.validator.config import ValidatorConfigError
from ditto.validator.errors import PlatformError
from ditto.validator.weights import (
    cathedral_fold_dropped,
    compute_weights,
    filter_cathedral_verified,
)
from ditto.validator.worker import ValidatorWorker
from ditto_cathedral_attestation import bundle_sha256
from ditto_cathedral_attestation.canonical import canonical_json
from ditto_cathedral_attestation.snp import (
    AMD_GENOA_ARK_SHA256,
    GENOA_TCB_FLOOR,
    TcbVersion,
)
from ditto_cathedral_attestation.testing import (
    MEASUREMENT,
    ROOM_IMAGE_DIGEST,
    RUNNER_IMAGE,
    SCORER_IMAGE,
    T0,
    FakeCathedral,
    Scenario,
    build_scenario,
    tampered,
)

_RECEIPT_16 = (
    Path(__file__).resolve().parents[3]
    / "packages/ditto-cathedral-attestation/testdata/cathedral-build-receipt-16.json"
)
_RECEIPT_13 = (
    Path(__file__).resolve().parents[3] / "docs/cathedral-proof/13-d0c20a70.json"
)
_HOTEL = FakeCathedral()
_NOW = datetime.fromtimestamp(T0 + 3600, UTC)


def _anchor(**overrides: Any) -> CathedralTrustAnchor:
    base = CathedralTrustAnchor(
        ark_sha256=_HOTEL.ark_sha256,
        tcb_floor=GENOA_TCB_FLOOR,
        room_image_digest=ROOM_IMAGE_DIGEST,
        measurements=frozenset({MEASUREMENT}),
        runner_images=frozenset({RUNNER_IMAGE}),
        scorer_images=frozenset({SCORER_IMAGE}),
    )
    return replace(base, **overrides)


def _verifier(mode: str = "enforce", **anchor: Any) -> CathedralVerifier:
    return CathedralVerifier(
        mode,  # type: ignore[arg-type]
        anchor=_anchor(**anchor),
        clock=lambda: _NOW,
    )


def _scenario(
    agent_id: UUID,
    miner: str,
    *,
    nonce: str = "5e",
    weight_eligible: bool = True,
    **kwargs: Any,
) -> Scenario:
    lease = {
        "lease_id": f"lease-{agent_id}-{nonce}",
        "nonce_hex": nonce * 32,
        "agent_id": str(agent_id),
        "miner_hotkey": miner,
        "weight_eligible": weight_eligible,
        **kwargs.pop("lease_overrides", {}),
    }
    return build_scenario(hotel=_HOTEL, lease_overrides=lease, **kwargs)


def _item(s: Scenario, bundle: dict[str, Any] | None = None) -> CathedralAttestation:
    b = bundle if bundle is not None else s.bundle
    return CathedralAttestation(
        lease=s.lease.to_json(),
        runner_policy=s.policy.to_json(),
        bundle=b,
        bundle_sha256=bundle_sha256(b),
        platform_verdict="verified",
    )


def _cathedral_entry(
    miner: str, composite: float, agent_id: UUID, *shas: str
) -> LedgerEntry:
    return _entry(miner, composite, agent_id=agent_id).model_copy(
        update={"cathedral_bundle_sha256s": list(shas)}
    )


def _check(verifier: CathedralVerifier) -> Callable[[LedgerEntry, str], bool]:
    def check(entry: LedgerEntry, sha: str) -> bool:
        return verifier.bundle_supports(
            sha,
            agent_id=str(entry.agent_id),
            miner_hotkey=entry.miner_hotkey,
            bench_version=entry.bench_version,
        )

    return check


def _edit_b64(bundle: dict[str, Any], key: str, fn: Callable[[bytes], bytes]) -> None:
    bundle[key] = base64.b64encode(fn(base64.b64decode(bundle[key]))).decode()


# --- the shipped trust anchor ------------------------------------------------


def test_shipped_anchor_pins_production_evidence() -> None:
    for path in (_RECEIPT_16, _RECEIPT_13):
        receipt = json.loads(path.read_text())
        binding = receipt["evidence"]["attestation"]["binding"]
        assert binding["measurement"] in PINNED_MEASUREMENTS
    assert PINNED_ARK_SHA256 == AMD_GENOA_ARK_SHA256
    assert PINNED_TCB_FLOOR == GENOA_TCB_FLOOR
    assert PINNED_ROOM_IMAGE_DIGEST == (
        "sha256:d2dc198f7d839eae26b5a9cb0e7cdc4e2c97d9cb4ea66dbeb0a4c0c7f0b165f8"
    )
    # No runner/scorer image is pinned yet, so enforce fails closed.
    assert not DEFAULT_TRUST_ANCHOR.runner_images
    assert not DEFAULT_TRUST_ANCHOR.scorer_images


# --- verification ------------------------------------------------------------


def test_valid_bundle_verifies_and_binds_its_agent() -> None:
    agent = uuid4()
    s = _scenario(agent, "5Miner")
    verifier = _verifier()
    verdict = verifier.verify_and_record(_item(s))
    assert verdict.verified and verdict.code is None
    sha = bundle_sha256(s.bundle)
    assert verifier.bundle_supports(
        sha, agent_id=str(agent), miner_hotkey="5Miner", bench_version=19
    )
    # The same bundle never vouches for another agent, miner or version.
    assert not verifier.bundle_supports(
        sha, agent_id=str(uuid4()), miner_hotkey="5Miner", bench_version=None
    )
    assert not verifier.bundle_supports(
        sha, agent_id=str(agent), miner_hotkey="5Other", bench_version=None
    )
    assert not verifier.bundle_supports(
        sha, agent_id=str(agent), miner_hotkey="5Miner", bench_version=18
    )
    status = verifier.status()
    assert (status.mode, status.verified, status.last_bundle_sha256) == (
        "enforce",
        1,
        sha,
    )


def test_shadow_lease_is_verified_but_never_weight_bearing() -> None:
    agent = uuid4()
    s = _scenario(agent, "5Miner", weight_eligible=False)
    verifier = _verifier()
    assert verifier.verify_and_record(_item(s)).verified
    assert not verifier.bundle_supports(
        bundle_sha256(s.bundle),
        agent_id=str(agent),
        miner_hotkey="5Miner",
        bench_version=None,
    )


def _tampered_statement(s: Scenario) -> dict[str, Any]:
    b = tampered(s.bundle)

    def bump(raw: bytes) -> bytes:
        obj = json.loads(raw)
        obj["composite_micros"] += 1
        return canonical_json(obj)

    _edit_b64(b, "statement_b64", bump)
    return b


def _tampered_report(s: Scenario) -> dict[str, Any]:
    b = tampered(s.bundle)
    att = b["evidence"]["attestation"]

    def flip(raw: bytes) -> bytes:
        body = bytearray(raw)
        body[0x2A0] ^= 1  # first byte of the report signature
        return bytes(body)

    _edit_b64(att, "report_b64", flip)
    return b


_STALE_LEASE = {"issued_at": T0 + 1200, "deadline": T0 + 4000}


def _dataset_edit(st: dict[str, Any]) -> None:
    st["dataset_sha256"] = "ee" * 32


# (case, code, scenario kwargs, bundle tamper, local anchor overrides)
NEGATIVE_CASES: list[
    tuple[
        str,
        str,
        dict[str, Any],
        Callable[[Scenario], dict[str, Any]] | None,
        dict[str, Any],
    ]
] = [
    ("tampered_statement", "output_hash_mismatch", {}, _tampered_statement, {}),
    ("tampered_report", "report_signature_invalid", {}, _tampered_report, {}),
    (
        "measurement_not_in_local_anchor",
        "measurement_not_allowed",
        {},
        None,
        {"measurements": frozenset({"cd" * 48})},
    ),
    (
        "stale_attestation",
        "stale_attestation",
        {"lease_overrides": _STALE_LEASE},
        None,
        {},
    ),
    (
        "dataset_hash_mismatch",
        "dataset_hash_mismatch",
        {"statement_edit": _dataset_edit},
        None,
        {},
    ),
    (
        "policy_ark_differs_from_local_pin",
        "policy_mismatch",
        {},
        None,
        {"ark_sha256": "00" * 32},
    ),
    (
        "policy_tcb_floor_differs_from_local_pin",
        "policy_mismatch",
        {},
        None,
        {"tcb_floor": TcbVersion(12, 0, 30, 88)},
    ),
    (
        "policy_room_image_differs_from_local_pin",
        "room_image_not_allowed",
        {},
        None,
        {"room_image_digest": "sha256:" + "0f" * 32},
    ),
    (
        "scorer_image_not_allowlisted_under_enforce",
        "scorer_not_allowed",
        {},
        None,
        {"scorer_images": frozenset()},
    ),
    (
        "runner_image_not_allowlisted_under_enforce",
        "policy_mismatch",
        {},
        None,
        {"runner_images": frozenset()},
    ),
]


@pytest.mark.parametrize(
    ("name", "code", "scenario_kwargs", "tamper", "anchor"),
    NEGATIVE_CASES,
    ids=[c[0] for c in NEGATIVE_CASES],
)
def test_negative_bundle_is_rejected_with_its_code_and_never_folded(
    name: str,
    code: str,
    scenario_kwargs: dict[str, Any],
    tamper: Callable[[Scenario], dict[str, Any]] | None,
    anchor: dict[str, Any],
) -> None:
    agent = uuid4()
    miner = "5Cathedral" + "x" * 38
    s = _scenario(agent, miner, **scenario_kwargs)
    item = _item(s, tamper(s) if tamper is not None else None)
    verifier = _verifier(**anchor)
    verdict = verifier.verify_and_record(item)
    assert (verdict.verified, verdict.code) == (False, code), name
    assert verifier.status().rejected_by_code == {code: 1}
    entry = _cathedral_entry(miner, 0.9, agent, item.bundle_sha256)
    assert cathedral_fold_dropped([entry], _check(verifier)) == [entry]
    assert filter_cathedral_verified([entry], _check(verifier)) == []


def test_replayed_nonce_is_rejected() -> None:
    agent = uuid4()
    verifier = _verifier()
    first = _scenario(agent, "5Miner")
    assert verifier.verify_and_record(_item(first)).verified
    # A second, honestly signed room run under the same lease nonce.
    replay = _scenario(
        agent, "5Miner", statement_edit=lambda st: st.update(run_id="run-2")
    )
    assert bundle_sha256(replay.bundle) != bundle_sha256(first.bundle)
    verdict = verifier.verify_and_record(_item(replay))
    assert (verdict.verified, verdict.code) == (False, "nonce_replayed")
    # Re-reading the first bundle is not a replay.
    assert verifier.evaluate(_item(first)).verified


def test_served_sha_must_hash_the_bundle() -> None:
    s = _scenario(uuid4(), "5Miner")
    item = _item(s).model_copy(update={"bundle_sha256": "ab" * 32})
    verdict = _verifier().verify_and_record(item)
    assert (verdict.verified, verdict.code) == (False, "bundle_malformed")


def test_shadow_accepts_unpinned_scorer_with_a_warning() -> None:
    s = _scenario(uuid4(), "5Miner")
    verifier = _verifier("shadow", scorer_images=frozenset())
    verdict = verifier.verify_and_record(_item(s))
    assert verdict.verified
    assert verdict.warnings == (WARN_SCORER_IMAGE_UNPINNED,)
    assert verifier.status().warned_by_code == {WARN_SCORER_IMAGE_UNPINNED: 1}


def test_cache_is_bounded() -> None:
    verifier = CathedralVerifier(
        "shadow", anchor=_anchor(), clock=lambda: _NOW, max_cached=2
    )
    shas = []
    for nonce in ("a1", "a2", "a3"):
        s = _scenario(uuid4(), "5Miner", nonce=nonce)
        verifier.verify_and_record(_item(s))
        shas.append(bundle_sha256(s.bundle))
    assert verifier.verdict_for(shas[0]) is None
    assert verifier.verdict_for(shas[2]) is not None
    assert verifier.status().verified == 3


# --- the feed ------------------------------------------------------------------


class _Feed:
    def __init__(self, items: list[CathedralAttestation], page: int = 2) -> None:
        self.items = items
        self.page = page
        self.posted: list[CathedralVerdictReport] = []
        self.fail = False
        self.fail_post = False

    async def get_cathedral_attestations(
        self, *, after: str | None, limit: int
    ) -> CathedralAttestationPage:
        if self.fail:
            raise PlatformError("feed down")
        start = int(after or 0)
        chunk = self.items[start : start + min(limit, self.page)]
        return CathedralAttestationPage(
            items=chunk, next_cursor=str(start + len(chunk))
        )

    async def post_cathedral_verdicts(
        self, verdicts: Sequence[CathedralVerdictReport]
    ) -> None:
        if self.fail_post:
            raise PlatformError("post failed")
        self.posted.extend(verdicts)


async def test_failed_verdict_post_is_retried_on_next_refresh() -> None:
    good = _scenario(uuid4(), "5Miner", nonce="b3")
    bad = _scenario(uuid4(), "5Miner", nonce="b4")
    items = [_item(good), _item(bad, _tampered_statement(bad))]
    feed = _Feed(items, page=2)
    feed.fail_post = True
    verifier = CathedralVerifier("shadow", anchor=_anchor(), clock=lambda: _NOW)
    # First refresh verifies both bundles, advances cursor, and POST fails.
    assert await verifier.refresh(feed) is True
    assert feed.posted == []
    # Next refresh sees no new feed items, but retries the unsent verdict reports.
    feed.fail_post = False
    assert await verifier.refresh(feed) is True
    assert [(r.verdict, r.code) for r in feed.posted] == [
        ("verified", None),
        ("rejected", "output_hash_mismatch"),
    ]
    # Once acknowledged, a subsequent refresh does not resend them.
    assert await verifier.refresh(feed) is True
    assert len(feed.posted) == 2


async def test_refresh_reads_incrementally_and_posts_each_verdict_once() -> None:
    good = _scenario(uuid4(), "5Miner", nonce="b1")
    bad = _scenario(uuid4(), "5Miner", nonce="b2")
    items = [_item(good), _item(bad, _tampered_statement(bad))]
    feed = _Feed(items, page=1)
    verifier = CathedralVerifier(
        "shadow", anchor=_anchor(), clock=lambda: _NOW, page_limit=1
    )
    assert await verifier.refresh(feed) is True
    assert [(r.verdict, r.code) for r in feed.posted] == [
        ("verified", None),
        ("rejected", "output_hash_mismatch"),
    ]
    # Nothing new: no re-verification, no re-post.
    assert await verifier.refresh(feed) is True
    assert len(feed.posted) == 2
    feed.fail = True
    assert await verifier.refresh(feed) is False


async def test_off_mode_reads_nothing() -> None:
    feed = _Feed([])
    feed.get_cathedral_attestations = AsyncMock()  # type: ignore[method-assign]
    verifier = CathedralVerifier("off")
    assert await verifier.refresh(feed) is True
    feed.get_cathedral_attestations.assert_not_awaited()


def test_config_parses_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    from ditto.validator import config as config_mod

    monkeypatch.setenv("VALIDATOR_CATHEDRAL_VERIFY_MODE", "Enforce")
    assert config_mod._parse_cathedral_verify_mode() == "enforce"
    monkeypatch.delenv("VALIDATOR_CATHEDRAL_VERIFY_MODE")
    assert config_mod._parse_cathedral_verify_mode() == "off"
    monkeypatch.setenv("VALIDATOR_CATHEDRAL_VERIFY_MODE", "on")
    with pytest.raises(ValidatorConfigError):
        config_mod._parse_cathedral_verify_mode()


# --- the worker fold -----------------------------------------------------------

_CHAMP = "5Champ" + "x" * 42
_OTHER = "5Other" + "x" * 42
_CHAMP_ID = UUID(int=1)


async def _fold(
    verifier: CathedralVerifier,
    ledger: list[LedgerEntry],
    feed: list[CathedralAttestation],
    *,
    feed_down: bool = False,
) -> Any:
    platform = MagicMock()
    platform.get_ledger = AsyncMock(
        return_value=LedgerResponse(entries=ledger, count=len(ledger))
    )
    source = _Feed(feed, page=25)
    source.fail = feed_down
    platform.get_cathedral_attestations = source.get_cathedral_attestations
    platform.post_cathedral_verdicts = AsyncMock()
    worker = ValidatorWorker(
        config=_config(),
        platform=platform,
        dittobench=MagicMock(),
        chain=MagicMock(),
        keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        cathedral_verifier=verifier,
    )
    worker._registered_ledger_entries = AsyncMock(  # type: ignore[method-assign]
        side_effect=lambda entries: list(entries)
    )
    worker._validator_permitted = AsyncMock(return_value=True)  # type: ignore[method-assign]
    worker._stake_sufficient = AsyncMock(return_value=True)  # type: ignore[method-assign]
    worker._log_commit_reveal_mode = AsyncMock()  # type: ignore[method-assign]
    worker._put_weights_with_retry = AsyncMock(return_value=True)  # type: ignore[method-assign]
    return await worker._update_weights()


def _ledger_and_feed(
    *,
    champ_bundle: str = "good",
    champ: str = _CHAMP,
    champ_id: UUID = _CHAMP_ID,
    nonce: str = "c1",
) -> tuple[list[LedgerEntry], list[CathedralAttestation]]:
    s = _scenario(champ_id, champ, nonce=nonce)
    feed: list[CathedralAttestation] = []
    if champ_bundle == "good":
        item = _item(s)
        feed.append(item)
    elif champ_bundle == "rejected":
        item = _item(s, _tampered_statement(s))
        feed.append(item)
    else:  # missing: the ledger names a bundle Platform never served
        item = _item(s)
    ledger = [
        _cathedral_entry(champ, 0.9, champ_id, item.bundle_sha256),
        _entry(_OTHER, 0.8, agent_id=UUID(int=2)),
    ]
    return ledger, feed


async def test_enforce_folds_a_verified_entry() -> None:
    ledger, feed = _ledger_and_feed(champ_bundle="good")
    outcome = await _fold(_verifier(), ledger, feed)
    assert outcome.submitted
    assert outcome.weights[_CHAMP] > outcome.weights[_OTHER] > 0


@pytest.mark.parametrize("champ_bundle", ["rejected", "missing"])
async def test_enforce_drops_an_entry_without_a_verified_bundle(
    champ_bundle: str, caplog: pytest.LogCaptureFixture
) -> None:
    ledger, feed = _ledger_and_feed(champ_bundle=champ_bundle)
    outcome = await _fold(_verifier(), ledger, feed)
    assert outcome.submitted
    assert _CHAMP not in outcome.weights
    assert outcome.weights[_OTHER] > 0
    assert "dropped 1 Cathedral-scored ledger row" in caplog.text


async def test_enforce_keeps_last_vector_when_the_feed_is_unreadable() -> None:
    ledger, feed = _ledger_and_feed(champ_bundle="good")
    outcome = await _fold(_verifier(), ledger, feed, feed_down=True)
    assert not outcome.submitted
    assert outcome.weights == {}


async def test_enforce_rescans_when_referenced_bundle_was_evicted() -> None:
    ledger, feed = _ledger_and_feed(champ_bundle="good", nonce="e0")
    extra = [_item(_scenario(uuid4(), "5Miner", nonce=f"e{i}")) for i in (1, 2)]
    verifier = CathedralVerifier(
        "enforce", anchor=_anchor(), clock=lambda: _NOW, max_cached=2
    )
    # Prime the verifier with champ's bundle plus 2 newer ones so champ's
    # bundle gets evicted from the size-2 cache.
    full_feed = [*feed, *extra]
    src = _Feed(full_feed, page=10)
    assert await verifier.refresh(src) is True
    champ_sha = feed[0].bundle_sha256
    assert verifier.verdict_for(champ_sha) is None
    assert verifier.was_evicted(champ_sha)
    # Folding now must rescan the full feed and keep champ instead of dropping
    # it, even though the feed has more bundles than max_cached.
    outcome = await _fold(verifier, ledger, full_feed)
    assert outcome.submitted
    assert outcome.weights[_CHAMP] > outcome.weights[_OTHER] > 0


async def test_shadow_fold_is_identical_to_today() -> None:
    ledger, feed = _ledger_and_feed(champ_bundle="rejected")
    plain = [e.model_copy(update={"cathedral_bundle_sha256s": None}) for e in ledger]
    off = await _fold(CathedralVerifier("off"), plain, [])
    shadow = await _fold(_verifier("shadow"), ledger, feed)
    assert shadow.weights == off.weights
    assert shadow.weights[_CHAMP] > 0


async def test_two_validators_fold_identical_weights() -> None:
    ledger, feed = _ledger_and_feed(champ_bundle="good")
    rejected_ledger, rejected_feed = _ledger_and_feed(
        champ_bundle="rejected",
        champ="5Third" + "x" * 43,
        champ_id=UUID(int=4),
        nonce="c4",
    )
    ledger = [*ledger, rejected_ledger[0]]
    feed = [*feed, *rejected_feed]
    # Two independent validators: separate verifiers and clocks, same inputs.
    a = await _fold(_verifier(), ledger, feed)
    b = await _fold(_verifier(), list(ledger), list(feed))
    assert a.submitted and b.submitted
    assert a.weights == b.weights
    assert "5Third" + "x" * 43 not in a.weights
    assert a.weights[_CHAMP] > 0


def test_entries_without_the_field_fold_as_before() -> None:
    entries = [_entry(_CHAMP, 0.9), _entry(_OTHER, 0.8)]
    verifier = _verifier()
    assert filter_cathedral_verified(entries, _check(verifier)) == entries
    assert compute_weights(
        filter_cathedral_verified(entries, _check(verifier)),
        margin=0.01,
        tail_size=4,
        rank_shares=(0.65, 0.14, 0.10, 0.07, 0.04),
    ) == compute_weights(
        entries,
        margin=0.01,
        tail_size=4,
        rank_shares=(0.65, 0.14, 0.10, 0.07, 0.04),
    )
    # An entry that claims Cathedral scoring with no bundle fails closed.
    empty = _cathedral_entry(_CHAMP, 0.9, UUID(int=3))
    assert cathedral_fold_dropped([empty], _check(verifier)) == [empty]


# --- heartbeat -----------------------------------------------------------------


async def test_heartbeat_reports_the_verifier() -> None:
    platform = _platform_with_ledger(jobs=[], ledger=[])
    verifier = _verifier("shadow")
    verifier.verify_and_record(_item(_scenario(uuid4(), "5Miner", nonce="d1")))
    worker = ValidatorWorker(
        config=_config(),
        platform=platform,
        dittobench=MagicMock(),
        chain=MagicMock(),
        keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        cathedral_verifier=verifier,
    )
    assert await worker._report_heartbeat("idle") is True
    heartbeat: ValidatorHeartbeatRequest = platform.submit_heartbeat.await_args.args[0]
    assert heartbeat.protocol_version == 38
    assert heartbeat.cathedral_verifier is not None
    assert heartbeat.cathedral_verifier.mode == "shadow"
    assert heartbeat.cathedral_verifier.verified == 1


def test_heartbeat_field_requires_protocol_38() -> None:
    raw = {
        "mode": "off",
        "verified": 0,
        "rejected_by_code": {},
        "last_bundle_sha256": None,
    }
    fields = ValidatorHeartbeatRequest.model_fields
    assert "cathedral_verifier" in fields
    with pytest.raises(ValueError, match="protocol v38"):
        ValidatorHeartbeatRequest.model_validate(
            {
                "validator_hotkey": "5" + "F" * 47,
                "software_version": "0.1.0",
                "protocol_version": 6,
                "code_digest": "ab" * 32,
                "state": "idle",
                "cathedral_verifier": raw,
                "timestamp": 1,
                "signature": "ab" * 64,
            }
        )
