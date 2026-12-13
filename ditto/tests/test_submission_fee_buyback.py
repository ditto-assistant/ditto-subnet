"""Unit and integration tests for the SN118 submission-fee buyback custody runner."""

from __future__ import annotations

import io
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from ditto.treasury.submission_fee_buyback import (
    BURN_EXTRINSIC_PERIOD,
    MAX_RECONCILE_SCAN_BLOCKS,
    MORTALITY_HEAD_BUFFER_BLOCKS,
    BittensorBuybackChain,
    BurnAction,
    BurnExecutionProof,
    BuybackChainError,
    BuybackPreflightError,
    PlatformBuybackClient,
    PoolSnapshot,
    ReceiptRecordingError,
    StakeBuyProof,
    build_arg_parser,
    compute_buyback_quote,
    execute_buyback_confirmation,
    load_persisted_receipt,
    main,
    parse_add_stake_burn_event,
    parse_alpha_burn_event,
    parse_stake_added_event,
    record_persisted_receipt_file,
    resume_pending_buy_file,
    run_buyback_sweep,
    tao_to_rao,
)

_DEPOSIT_CK = "5Ecr5EGwvg2Xue2MdeJeCVSMLYWYuGcFb7y41eo7rQy3mGDN"
_OWNER_CK = "5HGXqHbQjEmwnQsnnMa8pm13VUv9PP2jB4Vuv9nw7NwUYiAN"
_OWNER_HK = "5HEouuDaDASnWdqDwYtwQATS5z916W9DyDAtK6WyB2jPRReb"
_BUY_BLOCK_HASH = "0x" + "aa" * 32
_BUY_EXT_HASH = "0x" + "bb" * 32
_BURN_BLOCK_HASH = "0x" + "cc" * 32
_BURN_EXT_HASH = "0x" + "dd" * 32


def _preview_payload(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "generated_at": "2026-12-13T17:00:00Z",
        "policy_revision": 3,
        "mode": "enforce",
        "buyback_burn_bps": 5000,
        "buyback_burn_pct": 50.0,
        "burn_action": "burn_alpha",
        "target_netuid": 118,
        "deposit_address": _DEPOSIT_CK,
        "max_slippage_bps": 200,
        "pending_obligation_rao": 5_000_000_000,
        "sweep_amount_rao": 2_000_000_000,
        "remaining_obligation_rao": 3_000_000_000,
        "capped_by_max_sweep": True,
        "eligible_to_execute": True,
        "blocked_reason": None,
    }
    base.update(overrides)
    return base


@dataclass
class FakeChain:
    pool: PoolSnapshot = field(
        default_factory=lambda: PoolSnapshot(
            block_number=9_714_800,
            block_hash="0x" + "11" * 32,
            netuid=118,
            subnet_tao_rao=4_000_000_000_000,  # 4,000 TAO
            subnet_alpha_in_rao=1_600_000_000_000_000,  # 1.6M Alpha (0.0025 TAO/a)
            subnet_owner_coldkey=_OWNER_CK,
            subnet_owner_hotkey=_OWNER_HK,
        )
    )
    free_balance_rao: int = 25_000_000_000  # 25 TAO
    existential_deposit_rao: int = 500
    finalized_block_number: int = 9_714_801
    finalized_burns: list[BurnExecutionProof] = field(default_factory=list)
    sim_swap_alpha_rao: int | None = None
    fail_burn: bool = False
    crash_after_burn_finalized: bool = False
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def get_pool_snapshot(self, netuid: int) -> PoolSnapshot:
        assert netuid == self.pool.netuid
        return self.pool

    def get_free_balance_rao(self, coldkey_ss58: str) -> int:
        _ = coldkey_ss58
        return self.free_balance_rao

    def get_existential_deposit_rao(self) -> int:
        return self.existential_deposit_rao

    def get_finalized_block_number(self) -> int:
        return self.finalized_block_number

    def find_finalized_burn_proof(
        self,
        *,
        burn_action: BurnAction,
        netuid: int,
        executor_coldkey: str,
        stake_hotkey: str,
        alpha_rao: int,
        from_block: int,
        through_block: int,
    ) -> BurnExecutionProof | None:
        if through_block >= from_block:
            span = through_block - from_block + 1
            if span > MAX_RECONCILE_SCAN_BLOCKS:
                raise BuybackChainError(
                    f"scan span {span} exceeds {MAX_RECONCILE_SCAN_BLOCKS}"
                )
        for proof in self.finalized_burns:
            if (
                proof.burn_action == burn_action
                and proof.netuid == netuid
                and proof.executor_coldkey == executor_coldkey
                and proof.stake_hotkey == stake_hotkey
                and proof.alpha_burned_rao == alpha_rao
                and from_block <= proof.block_number <= through_block
            ):
                return proof
        return None

    def sim_swap_tao_to_alpha_rao(
        self, *, netuid: int, tao_rao: int, block_number: int
    ) -> int | None:
        _ = netuid, tao_rao, block_number
        return self.sim_swap_alpha_rao

    def execute_add_stake_limit(
        self,
        *,
        netuid: int,
        stake_hotkey: str,
        amount_rao: int,
        limit_price_rao: int,
        mev_protection: bool = False,
    ) -> StakeBuyProof:
        self.calls.append(
            (
                "add_stake_limit",
                {
                    "netuid": netuid,
                    "stake_hotkey": stake_hotkey,
                    "amount_rao": amount_rao,
                    "limit_price_rao": limit_price_rao,
                    "mev_protection": mev_protection,
                },
            )
        )
        alpha = (amount_rao * self.pool.subnet_alpha_in_rao) // (
            self.pool.subnet_tao_rao + amount_rao
        )
        return StakeBuyProof(
            netuid=netuid,
            executor_coldkey=_DEPOSIT_CK,
            stake_hotkey=stake_hotkey,
            tao_spent_rao=amount_rao,
            alpha_acquired_rao=alpha,
            tao_fee_rao=50_000,
            block_number=9_714_801,
            block_hash=_BUY_BLOCK_HASH,
            extrinsic_index=4,
            extrinsic_hash=_BUY_EXT_HASH,
        )

    def execute_alpha_burn_or_recycle(
        self,
        *,
        burn_action: BurnAction,
        netuid: int,
        stake_hotkey: str,
        alpha_rao: int,
        period: int = BURN_EXTRINSIC_PERIOD,
    ) -> BurnExecutionProof:
        self.calls.append(
            (
                burn_action,
                {
                    "netuid": netuid,
                    "stake_hotkey": stake_hotkey,
                    "alpha_rao": alpha_rao,
                    "period": period,
                },
            )
        )
        if self.fail_burn:
            raise RuntimeError("transient chain failure during burn")
        proof = BurnExecutionProof(
            burn_action=burn_action,
            netuid=netuid,
            executor_coldkey=_DEPOSIT_CK,
            stake_hotkey=stake_hotkey,
            alpha_burned_rao=alpha_rao,
            block_number=9_714_802,
            block_hash=_BURN_BLOCK_HASH,
            extrinsic_index=7,
            extrinsic_hash=_BURN_EXT_HASH,
        )
        self.finalized_burns.append(proof)
        self.finalized_block_number = max(
            self.finalized_block_number, proof.block_number
        )
        if self.crash_after_burn_finalized:
            raise RuntimeError(
                "simulated crash after burn finalized before receipt write"
            )
        return proof

    def execute_add_stake_burn(
        self,
        *,
        netuid: int,
        stake_hotkey: str,
        amount_rao: int,
        limit_price_rao: int,
        mev_protection: bool = False,
    ) -> BurnExecutionProof:
        self.calls.append(
            (
                "add_stake_burn",
                {
                    "netuid": netuid,
                    "stake_hotkey": stake_hotkey,
                    "amount_rao": amount_rao,
                    "limit_price_rao": limit_price_rao,
                    "mev_protection": mev_protection,
                },
            )
        )
        alpha = (amount_rao * self.pool.subnet_alpha_in_rao) // (
            self.pool.subnet_tao_rao + amount_rao
        )
        return BurnExecutionProof(
            burn_action="burn_alpha",
            netuid=netuid,
            executor_coldkey=_OWNER_CK,
            stake_hotkey=stake_hotkey,
            alpha_burned_rao=alpha,
            tao_spent_rao=amount_rao,
            block_number=9_714_805,
            block_hash=_BURN_BLOCK_HASH,
            extrinsic_index=3,
            extrinsic_hash=_BURN_EXT_HASH,
        )


def _mock_platform(
    *,
    preview: dict[str, Any],
    post_statuses: list[tuple[int, dict[str, Any]]] | None = None,
    recorded_posts: list[dict[str, Any]] | None = None,
) -> PlatformBuybackClient:
    statuses = list(post_statuses or [(201, {"execution_id": "exec-1"})])

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-admin-token"
        if request.method == "GET" and request.url.path.endswith("/preview"):
            return httpx.Response(200, json=preview)
        if request.method == "POST" and request.url.path.endswith("/receipts"):
            body = json.loads(request.content.decode())
            if recorded_posts is not None:
                recorded_posts.append(body)
            code, resp = statuses.pop(0) if len(statuses) > 1 else statuses[0]
            return httpx.Response(code, json=resp)
        return httpx.Response(404, json={"detail": "not found"})

    return PlatformBuybackClient(
        platform_url="https://api.example.test",
        admin_token="test-admin-token",
        transport=httpx.MockTransport(_handler),
    )


def test_dry_run_in_shadow_mode_reports_blocker_and_moves_zero_tao(
    tmp_path: Path,
) -> None:
    chain = FakeChain()
    platform = _mock_platform(
        preview=_preview_payload(
            mode="shadow",
            eligible_to_execute=False,
            blocked_reason="buyback_mode_shadow",
        )
    )
    outcome = run_buyback_sweep(
        platform=platform,
        chain=chain,
        executor_coldkey=_DEPOSIT_CK,
        max_tao_cap_rao=tao_to_rao("0.1"),
        execute=False,
        receipt_dir=tmp_path,
    )
    assert outcome.mode == "dry_run"
    assert outcome.preflight.ready_to_execute is False
    assert "platform_preview:buyback_mode_shadow" in outcome.preflight.blockers
    assert outcome.preflight.quote is not None
    assert outcome.preflight.quote["effective_sweep_rao"] == 100_000_000
    assert outcome.preflight.quote["capped_by_cli_max_tao"] is True
    assert chain.calls == []


def test_execute_refuses_slippage_above_limit(tmp_path: Path) -> None:
    # Tiny AMM pool (1 TAO) vs 0.5 TAO sweep => ~50% price impact >> 200 bps limit.
    chain = FakeChain(
        pool=PoolSnapshot(
            block_number=9_714_800,
            block_hash="0x" + "11" * 32,
            netuid=118,
            subnet_tao_rao=1_000_000_000,
            subnet_alpha_in_rao=400_000_000_000,
            subnet_owner_coldkey=_OWNER_CK,
            subnet_owner_hotkey=_OWNER_HK,
        )
    )
    platform = _mock_platform(preview=_preview_payload(sweep_amount_rao=500_000_000))
    conf = execute_buyback_confirmation(
        effective_sweep_rao=500_000_000,
        burn_action="burn_alpha",
        target_netuid=118,
    )
    with pytest.raises(BuybackPreflightError, match="slippage_exceeds_limit"):
        run_buyback_sweep(
            platform=platform,
            chain=chain,
            executor_coldkey=_DEPOSIT_CK,
            execute=True,
            confirm=conf,
            receipt_dir=tmp_path,
        )
    assert chain.calls == []


def test_execute_refuses_insufficient_balance_preserving_gas_reserve(
    tmp_path: Path,
) -> None:
    # Have 0.12 TAO, need 0.10 TAO + 0.05 TAO reserve = 0.15 TAO -> refuse.
    chain = FakeChain(free_balance_rao=120_000_000)
    platform = _mock_platform(preview=_preview_payload())
    conf = execute_buyback_confirmation(
        effective_sweep_rao=100_000_000,
        burn_action="burn_alpha",
        target_netuid=118,
    )
    with pytest.raises(BuybackPreflightError, match="insufficient_free_balance"):
        run_buyback_sweep(
            platform=platform,
            chain=chain,
            executor_coldkey=_DEPOSIT_CK,
            max_tao_cap_rao=100_000_000,
            gas_reserve_rao=50_000_000,
            execute=True,
            confirm=conf,
            receipt_dir=tmp_path,
        )
    assert chain.calls == []


def test_execute_refuses_missing_or_wrong_confirmation(tmp_path: Path) -> None:
    chain = FakeChain()
    platform = _mock_platform(preview=_preview_payload())
    with pytest.raises(
        BuybackPreflightError, match="exact confirmation phrase required"
    ):
        run_buyback_sweep(
            platform=platform,
            chain=chain,
            executor_coldkey=_DEPOSIT_CK,
            max_tao_cap_rao=100_000_000,
            execute=True,
            confirm="WRONG",
            receipt_dir=tmp_path,
        )
    assert chain.calls == []


@pytest.mark.parametrize("burn_action", ["burn_alpha", "recycle_alpha"])
def test_execute_two_step_succeeds_persists_and_records_receipt(
    tmp_path: Path, burn_action: BurnAction
) -> None:
    chain = FakeChain()
    posts: list[dict[str, Any]] = []
    platform = _mock_platform(
        preview=_preview_payload(burn_action=burn_action),
        recorded_posts=posts,
    )
    cap_rao = tao_to_rao("0.1")
    conf = execute_buyback_confirmation(
        effective_sweep_rao=cap_rao,
        burn_action=burn_action,
        target_netuid=118,
    )
    buf = io.StringIO()
    outcome = run_buyback_sweep(
        platform=platform,
        chain=chain,
        executor_coldkey=_DEPOSIT_CK,
        max_tao_cap_rao=cap_rao,
        execute=True,
        confirm=conf,
        receipt_dir=tmp_path,
        actor="peyton@omniaura.ai",
        emit_recoverable_receipt_stream=buf,
        retry_delay_seconds=0.0,
    )

    assert outcome.mode == "executed"
    assert outcome.receipt is not None
    assert outcome.receipt.burn_action == burn_action
    assert outcome.receipt.tao_spent_rao == cap_rao
    assert outcome.receipt.alpha_burned_rao > 0
    assert outcome.receipt.block_number == 9_714_802
    assert outcome.receipt.extrinsic_index == 7
    assert outcome.receipt.recorded_at is not None
    assert [c[0] for c in chain.calls] == ["add_stake_limit", burn_action]

    # Recoverable JSON was emitted BEFORE Platform POST and persisted to disk.
    emitted = json.loads(buf.getvalue().strip())
    assert emitted["event"] == "recoverable_buyback_receipt_saved"
    saved = load_persisted_receipt(Path(emitted["receipt_path"]))
    assert saved.alpha_burned_rao == outcome.receipt.alpha_burned_rao
    assert saved.recorded_at is not None

    # Platform POST included exact confirmation and verify_on_chain=True.
    assert len(posts) == 1
    assert posts[0]["verify_on_chain"] is True
    assert posts[0]["burn_action"] == burn_action
    assert posts[0]["confirmation"] == (
        f"RECORD SUBMISSION FEE BUYBACK RECEIPT {cap_rao} "
        f"{outcome.receipt.alpha_burned_rao} 9714802"
    )
    # Pending-buy checkpoint cleaned up once burn succeeded.
    assert list(tmp_path.glob("pending-buy-*.json")) == []


def test_execute_add_stake_burn_owner_path(tmp_path: Path) -> None:
    chain = FakeChain()
    posts: list[dict[str, Any]] = []
    platform = _mock_platform(
        preview=_preview_payload(deposit_address=_OWNER_CK),
        recorded_posts=posts,
    )
    cap_rao = tao_to_rao("0.1")
    conf = execute_buyback_confirmation(
        effective_sweep_rao=cap_rao,
        burn_action="burn_alpha",
        target_netuid=118,
    )
    outcome = run_buyback_sweep(
        platform=platform,
        chain=chain,
        executor_coldkey=_OWNER_CK,
        max_tao_cap_rao=cap_rao,
        execute=True,
        confirm=conf,
        use_add_stake_burn=True,
        receipt_dir=tmp_path,
        retry_delay_seconds=0.0,
    )
    assert outcome.mode == "executed"
    assert outcome.receipt is not None
    assert outcome.receipt.execution_mode == "add_stake_burn"
    assert [c[0] for c in chain.calls] == ["add_stake_burn"]
    assert len(posts) == 1


def test_execute_refuses_executor_coldkey_mismatch_with_deposit_address(
    tmp_path: Path,
) -> None:
    chain = FakeChain()
    platform = _mock_platform(preview=_preview_payload(deposit_address=_DEPOSIT_CK))
    cap_rao = tao_to_rao("0.1")
    conf = execute_buyback_confirmation(
        effective_sweep_rao=cap_rao,
        burn_action="burn_alpha",
        target_netuid=118,
    )
    with pytest.raises(
        BuybackPreflightError, match="executor_coldkey_is_not_deposit_address"
    ):
        run_buyback_sweep(
            platform=platform,
            chain=chain,
            executor_coldkey=_OWNER_CK,
            max_tao_cap_rao=cap_rao,
            execute=True,
            confirm=conf,
            receipt_dir=tmp_path,
        )
    assert chain.calls == []


def test_platform_failure_preserves_recoverable_receipt_and_retry_succeeds(
    tmp_path: Path,
) -> None:
    chain = FakeChain()
    failing_platform = _mock_platform(
        preview=_preview_payload(),
        post_statuses=[(502, {"detail": "bad gateway"})],
    )
    cap_rao = tao_to_rao("0.1")
    conf = execute_buyback_confirmation(
        effective_sweep_rao=cap_rao,
        burn_action="burn_alpha",
        target_netuid=118,
    )
    with pytest.raises(ReceiptRecordingError) as exc_info:
        run_buyback_sweep(
            platform=failing_platform,
            chain=chain,
            executor_coldkey=_DEPOSIT_CK,
            max_tao_cap_rao=cap_rao,
            execute=True,
            confirm=conf,
            receipt_dir=tmp_path,
            max_record_attempts=2,
            retry_delay_seconds=0.0,
        )

    receipt_path = exc_info.value.receipt_path
    assert receipt_path.exists()
    saved = load_persisted_receipt(receipt_path)
    assert saved.recorded_at is None
    assert saved.tao_spent_rao == cap_rao

    # Retry against healthy Platform -> succeeds!
    posts: list[dict[str, Any]] = []
    healthy_platform = _mock_platform(
        preview=_preview_payload(),
        post_statuses=[(201, {"execution_id": "exec-recovered"})],
        recorded_posts=posts,
    )
    rec, resp, already = record_persisted_receipt_file(
        platform=healthy_platform,
        receipt_path=receipt_path,
        retry_delay_seconds=0.0,
    )
    assert already is False
    assert resp == {"execution_id": "exec-recovered"}
    assert rec.recorded_at is not None

    # Idempotent replay on 409 already recorded -> succeeds cleanly.
    dup_platform = _mock_platform(
        preview=_preview_payload(),
        post_statuses=[
            (409, {"detail": "a buyback-and-burn receipt is already recorded"})
        ],
    )
    _, resp2, already2 = record_persisted_receipt_file(
        platform=dup_platform,
        receipt_path=receipt_path,
        retry_delay_seconds=0.0,
    )
    assert already2 is True
    assert resp2 is None


def test_partial_buy_failure_resumes_cleanly_without_rebuying(tmp_path: Path) -> None:
    chain = FakeChain(fail_burn=True)
    platform = _mock_platform(preview=_preview_payload())
    cap_rao = tao_to_rao("0.1")
    conf = execute_buyback_confirmation(
        effective_sweep_rao=cap_rao,
        burn_action="burn_alpha",
        target_netuid=118,
    )
    with pytest.raises(RuntimeError, match="transient chain failure"):
        run_buyback_sweep(
            platform=platform,
            chain=chain,
            executor_coldkey=_DEPOSIT_CK,
            max_tao_cap_rao=cap_rao,
            execute=True,
            confirm=conf,
            receipt_dir=tmp_path,
            retry_delay_seconds=0.0,
        )
    pending_files = list(tmp_path.glob("pending-buy-*.json"))
    assert len(pending_files) == 1

    # While still within the in-flight mortality window, resume MUST fail closed
    # and refuse to submit a second burn (preserving the pending file).
    chain.fail_burn = False
    chain.calls.clear()
    with pytest.raises(BuybackChainError, match="ambiguous outcome"):
        resume_pending_buy_file(
            platform=platform,
            chain=chain,
            pending_buy_path=pending_files[0],
            receipt_dir=tmp_path,
            retry_delay_seconds=0.0,
        )
    assert chain.calls == []
    assert pending_files[0].exists()

    # Once finalized chain advances past the prior attempt's mortality expiry
    # with no matching burn event, resume safely submits burn_alpha (no re-buy).
    chain.finalized_block_number = (
        9_714_801 + BURN_EXTRINSIC_PERIOD + MORTALITY_HEAD_BUFFER_BLOCKS + 1
    )
    rec, receipt_path, resp, already = resume_pending_buy_file(
        platform=platform,
        chain=chain,
        pending_buy_path=pending_files[0],
        receipt_dir=tmp_path,
        retry_delay_seconds=0.0,
    )
    assert [c[0] for c in chain.calls] == ["burn_alpha"]
    assert rec.tao_spent_rao == cap_rao
    assert receipt_path.exists()
    assert not pending_files[0].exists()
    assert already is False
    assert resp == {"execution_id": "exec-1"}


def test_crash_after_finalized_burn_reconciles_without_second_burn(
    tmp_path: Path,
) -> None:
    chain = FakeChain(crash_after_burn_finalized=True)
    posts: list[dict[str, Any]] = []
    platform = _mock_platform(preview=_preview_payload(), recorded_posts=posts)
    cap_rao = tao_to_rao("0.1")
    conf = execute_buyback_confirmation(
        effective_sweep_rao=cap_rao,
        burn_action="burn_alpha",
        target_netuid=118,
    )
    with pytest.raises(RuntimeError, match="simulated crash after burn finalized"):
        run_buyback_sweep(
            platform=platform,
            chain=chain,
            executor_coldkey=_DEPOSIT_CK,
            max_tao_cap_rao=cap_rao,
            execute=True,
            confirm=conf,
            receipt_dir=tmp_path,
            retry_delay_seconds=0.0,
        )
    pending_files = list(tmp_path.glob("pending-buy-*.json"))
    assert len(pending_files) == 1
    assert posts == []

    # Resume must reconcile the finalized burn from chain and NOT submit a 2nd burn.
    chain.crash_after_burn_finalized = False
    chain.calls.clear()
    rec, receipt_path, resp, already = resume_pending_buy_file(
        platform=platform,
        chain=chain,
        pending_buy_path=pending_files[0],
        receipt_dir=tmp_path,
        retry_delay_seconds=0.0,
    )
    assert chain.calls == []
    assert rec.tao_spent_rao == cap_rao
    assert rec.block_number == 9_714_802
    assert rec.extrinsic_index == 7
    assert receipt_path.exists()
    assert not pending_files[0].exists()
    assert already is False
    assert resp == {"execution_id": "exec-1"}
    assert len(posts) == 1


def test_cli_main_emits_json_error_on_unexpected_network_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _boom(self: PlatformBuybackClient) -> Any:
        _ = self
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(PlatformBuybackClient, "fetch_preview", _boom)
    code = main(
        [
            "--platform-url",
            "https://api.example.test",
            "--admin-token",
            "test-token",
        ]
    )
    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    parsed = json.loads(captured.err)
    assert "ConnectError" in parsed["error"]
    assert "connection refused" in parsed["error"]


def test_concurrent_resumes_cannot_submit_pending_burn_twice(tmp_path: Path) -> None:
    pending_path = tmp_path / "pending-buy-9714801-4.json"
    pending_path.write_text(
        json.dumps(
            {
                "saved_at": "2026-12-13T17:00:00Z",
                "burn_action": "burn_alpha",
                "policy_revision": 3,
                "actor": "custody_cli",
                "note": None,
                "buy_proof": {
                    "netuid": 118,
                    "executor_coldkey": _DEPOSIT_CK,
                    "stake_hotkey": _OWNER_HK,
                    "tao_spent_rao": 100_000_000,
                    "alpha_acquired_rao": 39_999_000_000,
                    "tao_fee_rao": 50_000,
                    "block_number": 9_714_801,
                    "block_hash": _BUY_BLOCK_HASH,
                    "extrinsic_index": 4,
                    "extrinsic_hash": _BUY_EXT_HASH,
                },
                "burn_attempt": None,
            }
        )
    )

    entered_burn = threading.Event()
    release_burn = threading.Event()

    class BlockingBurnChain(FakeChain):
        def execute_alpha_burn_or_recycle(
            self,
            *,
            burn_action: BurnAction,
            netuid: int,
            stake_hotkey: str,
            alpha_rao: int,
            period: int = BURN_EXTRINSIC_PERIOD,
        ) -> BurnExecutionProof:
            entered_burn.set()
            assert release_burn.wait(timeout=5.0)
            return super().execute_alpha_burn_or_recycle(
                burn_action=burn_action,
                netuid=netuid,
                stake_hotkey=stake_hotkey,
                alpha_rao=alpha_rao,
                period=period,
            )

    chain = BlockingBurnChain()
    platform = _mock_platform(preview=_preview_payload())
    results: list[Any] = []
    errors: list[Exception] = []

    def _run_first() -> None:
        try:
            results.append(
                resume_pending_buy_file(
                    platform=platform,
                    chain=chain,
                    pending_buy_path=pending_path,
                    receipt_dir=tmp_path,
                    retry_delay_seconds=0.0,
                )
            )
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(exc)

    t1 = threading.Thread(target=_run_first)
    t1.start()
    assert entered_burn.wait(timeout=5.0)

    # Second concurrent resume must fail closed while the first holds the lock
    # (via both resume_pending_buy_file and _execute_or_reconcile_pending_burn).
    with pytest.raises(BuybackChainError, match="already locked"):
        resume_pending_buy_file(
            platform=platform,
            chain=chain,
            pending_buy_path=pending_path,
            receipt_dir=tmp_path,
            retry_delay_seconds=0.0,
        )
    from ditto.treasury.submission_fee_buyback import _execute_or_reconcile_pending_burn

    with pytest.raises(BuybackChainError, match="already locked"):
        _execute_or_reconcile_pending_burn(
            chain=chain,
            pending_buy_path=pending_path,
            burn_action="burn_alpha",
            netuid=118,
            executor_coldkey=_DEPOSIT_CK,
            stake_hotkey=_OWNER_HK,
            alpha_rao=39_999_000_000,
            buy_block_number=9_714_801,
        )

    release_burn.set()
    t1.join(timeout=5.0)
    assert errors == []
    assert len(results) == 1
    assert [c[0] for c in chain.calls] == ["burn_alpha"]


def test_old_pending_buy_reconciles_across_more_than_256_blocks_without_reburning(
    tmp_path: Path,
) -> None:
    buy_block = 9_714_000
    burn_block = buy_block + 5
    finalized_head = buy_block + 600  # > 2 * MAX_RECONCILE_SCAN_BLOCKS
    alpha_rao = 39_999_000_000

    pending_path = tmp_path / f"pending-buy-{buy_block}-4.json"
    pending_path.write_text(
        json.dumps(
            {
                "saved_at": "2026-12-13T17:00:00Z",
                "burn_action": "burn_alpha",
                "policy_revision": 3,
                "actor": "custody_cli",
                "note": None,
                "buy_proof": {
                    "netuid": 118,
                    "executor_coldkey": _DEPOSIT_CK,
                    "stake_hotkey": _OWNER_HK,
                    "tao_spent_rao": 100_000_000,
                    "alpha_acquired_rao": alpha_rao,
                    "tao_fee_rao": 50_000,
                    "block_number": buy_block,
                    "block_hash": _BUY_BLOCK_HASH,
                    "extrinsic_index": 4,
                    "extrinsic_hash": _BUY_EXT_HASH,
                },
                "burn_attempt": None,
            }
        )
    )

    old_burn = BurnExecutionProof(
        burn_action="burn_alpha",
        netuid=118,
        executor_coldkey=_DEPOSIT_CK,
        stake_hotkey=_OWNER_HK,
        alpha_burned_rao=alpha_rao,
        block_number=burn_block,
        block_hash=_BURN_BLOCK_HASH,
        extrinsic_index=9,
        extrinsic_hash=_BURN_EXT_HASH,
    )
    chain = FakeChain(
        finalized_block_number=finalized_head,
        finalized_burns=[old_burn],
    )
    posts: list[dict[str, Any]] = []
    platform = _mock_platform(preview=_preview_payload(), recorded_posts=posts)

    rec, receipt_path, resp, already = resume_pending_buy_file(
        platform=platform,
        chain=chain,
        pending_buy_path=pending_path,
        receipt_dir=tmp_path,
        retry_delay_seconds=0.0,
    )
    assert chain.calls == []
    assert rec.block_number == burn_block
    assert rec.extrinsic_index == 9
    assert receipt_path.exists()
    assert not pending_path.exists()
    assert already is False
    assert resp == {"execution_id": "exec-1"}
    assert len(posts) == 1


def test_event_parsers_extract_exact_chain_amounts() -> None:
    stake_events = [
        {
            "phase": "ApplyExtrinsic",
            "extrinsic_idx": 14,
            "event": {
                "module_id": "SubtensorModule",
                "event_id": "StakeAdded",
                "attributes": (
                    _DEPOSIT_CK,
                    _OWNER_HK,
                    100_000_000,
                    38_209_965_310,
                    118,
                    50_354,
                ),
            },
        },
        {
            "phase": "ApplyExtrinsic",
            "extrinsic_idx": 14,
            "event": {
                "module_id": "System",
                "event_id": "ExtrinsicSuccess",
                "attributes": {},
            },
        },
    ]
    buy = parse_stake_added_event(
        events=stake_events,
        extrinsic_index=14,
        block_number=9_714_808,
        block_hash=_BUY_BLOCK_HASH,
        extrinsic_hash=_BUY_EXT_HASH,
        expected_coldkey=_DEPOSIT_CK,
        expected_hotkey=_OWNER_HK,
        expected_netuid=118,
    )
    assert buy.tao_spent_rao == 100_000_000
    assert buy.alpha_acquired_rao == 38_209_965_310
    assert buy.tao_fee_rao == 50_354

    burn_events = [
        {
            "phase": "ApplyExtrinsic",
            "extrinsic_idx": 5,
            "event": {
                "module_id": "SubtensorModule",
                "event_id": "AlphaBurned",
                "attributes": (_DEPOSIT_CK, _OWNER_HK, 38_209_965_310, 118),
            },
        },
        {
            "phase": "ApplyExtrinsic",
            "extrinsic_idx": 5,
            "event": {
                "module_id": "System",
                "event_id": "ExtrinsicSuccess",
                "attributes": {},
            },
        },
    ]
    burn = parse_alpha_burn_event(
        events=burn_events,
        extrinsic_index=5,
        block_number=9_714_809,
        block_hash=_BURN_BLOCK_HASH,
        extrinsic_hash=_BURN_EXT_HASH,
        burn_action="burn_alpha",
        expected_coldkey=_DEPOSIT_CK,
        expected_hotkey=_OWNER_HK,
        expected_netuid=118,
    )
    assert burn.alpha_burned_rao == 38_209_965_310

    asb_events = [
        {
            "phase": "ApplyExtrinsic",
            "extrinsic_idx": 2,
            "event": {
                "module_id": "SubtensorModule",
                "event_id": "AddStakeBurn",
                "attributes": {
                    "netuid": 118,
                    "hotkey": _OWNER_HK,
                    "amount": 100_000_000,
                    "alpha": 38_100_000_000,
                },
            },
        },
        {
            "phase": "ApplyExtrinsic",
            "extrinsic_idx": 2,
            "event": {
                "module_id": "System",
                "event_id": "ExtrinsicSuccess",
                "attributes": {},
            },
        },
    ]
    asb = parse_add_stake_burn_event(
        events=asb_events,
        extrinsic_index=2,
        block_number=9_714_810,
        block_hash=_BURN_BLOCK_HASH,
        extrinsic_hash=_BURN_EXT_HASH,
        expected_coldkey=_OWNER_CK,
        expected_hotkey=_OWNER_HK,
        expected_netuid=118,
    )
    assert asb.tao_spent_rao == 100_000_000
    assert asb.alpha_burned_rao == 38_100_000_000


def test_quote_computes_conservative_slippage_and_limit_price() -> None:
    pool = PoolSnapshot(
        block_number=9_714_800,
        block_hash="0x" + "11" * 32,
        netuid=118,
        subnet_tao_rao=3_879_121_140_147,
        subnet_alpha_in_rao=1_482_996_073_794_877,
        subnet_owner_coldkey=_OWNER_CK,
        subnet_owner_hotkey=_OWNER_HK,
    )
    quote = compute_buyback_quote(
        pool=pool,
        effective_sweep_rao=100_000_000,
        max_slippage_bps=200,
        sim_swap_alpha_rao=38_209_965_310,
    )
    assert quote.quote_source == "sim_swap"
    assert (
        quote.estimated_slippage_bps <= 15
    )  # ~0.05% fee + tiny impact on 3879 TAO pool
    assert quote.limit_price_rao_per_alpha > quote.spot_price_rao_per_alpha


def test_allow_non_deposit_executor_opt_in_surfaces_mismatch_and_executes(
    tmp_path: Path,
) -> None:
    test_coldkey = "5HGg1pCvtf7MxzSTRWpkR54rvdxipMJrbBmPbfqA1D6oHKAs"
    chain = FakeChain()
    posts: list[dict[str, Any]] = []
    platform = _mock_platform(
        preview=_preview_payload(deposit_address=_DEPOSIT_CK),
        recorded_posts=posts,
    )
    cap_rao = tao_to_rao("0.1")
    conf = execute_buyback_confirmation(
        effective_sweep_rao=cap_rao,
        burn_action="burn_alpha",
        target_netuid=118,
    )

    # Dry-run with opt-in flag still reports matches_deposit_address=False,
    # but removes the deposit-address blocker so bounded live tests can run.
    dry = run_buyback_sweep(
        platform=platform,
        chain=chain,
        executor_coldkey=test_coldkey,
        max_tao_cap_rao=cap_rao,
        execute=False,
        allow_non_deposit_executor=True,
        receipt_dir=tmp_path,
    )
    assert dry.preflight.matches_deposit_address is False
    assert dry.preflight.blockers == []
    assert dry.preflight.ready_to_execute is True

    # Execute with opt-in flag succeeds.
    outcome = run_buyback_sweep(
        platform=platform,
        chain=chain,
        executor_coldkey=test_coldkey,
        max_tao_cap_rao=cap_rao,
        execute=True,
        confirm=conf,
        allow_non_deposit_executor=True,
        receipt_dir=tmp_path,
        retry_delay_seconds=0.0,
    )
    assert outcome.mode == "executed"
    assert outcome.preflight.matches_deposit_address is False
    assert outcome.receipt is not None
    assert len(posts) == 1

    # CLI parser defaults to False and parses --allow-non-deposit-executor.
    parser = build_arg_parser()
    assert parser.parse_args([]).allow_non_deposit_executor is False
    assert (
        parser.parse_args(["--allow-non-deposit-executor"]).allow_non_deposit_executor
        is True
    )


def _stub_bittensor_chain(
    *,
    block_hashes: dict[int, str],
    events_by_hash: dict[str, list[dict[str, Any]]],
    blocks_by_hash: dict[str, dict[str, Any]],
) -> BittensorBuybackChain:
    substrate = SimpleNamespace(
        get_block_hash=lambda bn: block_hashes[bn],
        get_events=lambda block_hash: events_by_hash[block_hash],
        get_block=lambda block_hash: blocks_by_hash[block_hash],
    )
    chain = BittensorBuybackChain.__new__(BittensorBuybackChain)
    subtensor_stub: Any = SimpleNamespace(substrate=substrate)
    chain._subtensor = subtensor_stub
    chain._wallet = None
    return chain


def test_find_finalized_burn_proof_reconciles_finney_9715435_rounding() -> None:
    """Live Finney block 9715435:9 regression: call requested 37550719534 rao,
    Subtensor fixed-point share math burned 37550719533 rao (1 rao less)."""
    executor = "5HGg1pCvtf7MxzSTRWpkR54rvdxipMJrbBmPbfqA1D6oHKAs"
    block_hash = "0x12b15426d326cbe6f9b1e93e3560ff67eb73e9fec1c70f13754275db8dc715eb"
    ext_hash = "0xe19af21f2f02f1477f332bd69ac336416b318ca5b0b7c23df15e3272d2612839"

    decoded_ext = SimpleNamespace(
        extrinsic_hash=ext_hash,
        value={
            "extrinsic_hash": ext_hash,
            "address": executor,
            "call": {
                "call_module": "SubtensorModule",
                "call_function": "burn_alpha",
                "call_args": [
                    {"name": "hotkey", "type": "AccountId", "value": _OWNER_HK},
                    {"name": "amount", "type": "u64", "value": 37_550_719_534},
                    {"name": "netuid", "type": "u16", "value": 118},
                ],
            },
        },
    )
    extrinsics: list[Any] = [SimpleNamespace(extrinsic_hash="0x" + "00" * 32)] * 10
    extrinsics[9] = decoded_ext

    events = [
        {
            "phase": "ApplyExtrinsic",
            "extrinsic_idx": 9,
            "event": {
                "module_id": "SubtensorModule",
                "event_id": "AlphaBurned",
                "attributes": [executor, _OWNER_HK, 37_550_719_533, 118],
            },
        },
        {
            "phase": "ApplyExtrinsic",
            "extrinsic_idx": 9,
            "event": {
                "module_id": "System",
                "event_id": "ExtrinsicSuccess",
                "attributes": {},
            },
        },
    ]
    chain = _stub_bittensor_chain(
        block_hashes={9_715_435: block_hash},
        events_by_hash={block_hash: events},
        blocks_by_hash={block_hash: {"extrinsics": extrinsics}},
    )

    proof = chain.find_finalized_burn_proof(
        burn_action="burn_alpha",
        netuid=118,
        executor_coldkey=executor,
        stake_hotkey=_OWNER_HK,
        alpha_rao=37_550_719_534,
        from_block=9_715_435,
        through_block=9_715_435,
    )
    assert proof is not None
    assert proof.block_number == 9_715_435
    assert proof.extrinsic_index == 9
    assert proof.extrinsic_hash == ext_hash
    assert proof.alpha_burned_rao == 37_550_719_533

    # Fail closed if decoded call_args.amount does not match pending buy's alpha_rao.
    assert (
        chain.find_finalized_burn_proof(
            burn_action="burn_alpha",
            netuid=118,
            executor_coldkey=executor,
            stake_hotkey=_OWNER_HK,
            alpha_rao=37_550_719_533,
            from_block=9_715_435,
            through_block=9_715_435,
        )
        is None
    )


def test_find_finalized_burn_proof_minimal_mock_fallback_and_fail_closed() -> None:
    executor = "5HGg1pCvtf7MxzSTRWpkR54rvdxipMJrbBmPbfqA1D6oHKAs"
    block_hash = "0x" + "ab" * 32
    ext_hash = "0x" + "cd" * 32

    # Minimal mock extrinsic without decoded `call` metadata falls back ONLY to
    # exact proof.alpha_burned_rao == alpha_rao.
    minimal_ext = SimpleNamespace(extrinsic_hash=ext_hash)
    events = [
        {
            "phase": "ApplyExtrinsic",
            "extrinsic_idx": 0,
            "event": {
                "module_id": "SubtensorModule",
                "event_id": "AlphaBurned",
                "attributes": [executor, _OWNER_HK, 37_550_719_533, 118],
            },
        },
        {
            "phase": "ApplyExtrinsic",
            "extrinsic_idx": 0,
            "event": {
                "module_id": "System",
                "event_id": "ExtrinsicSuccess",
                "attributes": {},
            },
        },
    ]
    chain = _stub_bittensor_chain(
        block_hashes={100: block_hash},
        events_by_hash={block_hash: events},
        blocks_by_hash={block_hash: {"extrinsics": [minimal_ext]}},
    )
    assert (
        chain.find_finalized_burn_proof(
            burn_action="burn_alpha",
            netuid=118,
            executor_coldkey=executor,
            stake_hotkey=_OWNER_HK,
            alpha_rao=37_550_719_534,
            from_block=100,
            through_block=100,
        )
        is None
    )
    exact = chain.find_finalized_burn_proof(
        burn_action="burn_alpha",
        netuid=118,
        executor_coldkey=executor,
        stake_hotkey=_OWNER_HK,
        alpha_rao=37_550_719_533,
        from_block=100,
        through_block=100,
    )
    assert exact is not None
    assert exact.alpha_burned_rao == 37_550_719_533

    # Decoded call with event alpha > call amount fails closed.
    bad_ext = SimpleNamespace(
        extrinsic_hash=ext_hash,
        value={
            "extrinsic_hash": ext_hash,
            "call": {
                "call_module": "SubtensorModule",
                "call_function": "burn_alpha",
                "call_args": {
                    "hotkey": _OWNER_HK,
                    "amount": 37_550_719_532,
                    "netuid": 118,
                },
            },
        },
    )
    bad_chain = _stub_bittensor_chain(
        block_hashes={100: block_hash},
        events_by_hash={block_hash: events},
        blocks_by_hash={block_hash: {"extrinsics": [bad_ext]}},
    )
    assert (
        bad_chain.find_finalized_burn_proof(
            burn_action="burn_alpha",
            netuid=118,
            executor_coldkey=executor,
            stake_hotkey=_OWNER_HK,
            alpha_rao=37_550_719_532,
            from_block=100,
            through_block=100,
        )
        is None
    )
