"""Commit identity, effective-stake bounds and completed payout controls."""

from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from ditto.chain.models import (
    ChainMinerEarning,
    ChainMinerEmissionReceipt,
    ChainWeight,
    ChainWeightVector,
)
from ditto.chain.source_emission_verifier import (
    AUDITED_RUNTIME_CODE_HASHES,
    SourceEmissionReadCache,
    VotingStake,
    WinnerBacking,
    evaluate_winner_payout,
    read_source_emission_block,
)

A = UUID(int=1)
B = UUID(int=2)


def receipt() -> ChainMinerEmissionReceipt:
    return ChainMinerEmissionReceipt(
        118,
        100,
        "h100",
        1200,
        10,
        80,
        "owner",
        (ChainMinerEarning(1, "miner", 65), ChainMinerEarning(2, "tail", 35)),
        (),
        (),
        (),
    )


def backing(hotkey: str, agent: UUID = A) -> WinnerBacking:
    return WinnerBacking(
        hotkey, agent, str(agent), "miner", f"receipt-{agent}", "vector"
    )


def test_same_hotkey_submissions_cannot_share_one_payout_or_vote() -> None:
    stake = (
        VotingStake(0, "v1", 40000, True, True),
        VotingStake(1, "v2", 25535, True, True),
    )
    split = evaluate_winner_payout(
        receipt=receipt(), stake=stake, backings=(backing("v1", A), backing("v2", B))
    )
    assert split.agent_id is None
    duplicate = evaluate_winner_payout(
        receipt=receipt(), stake=stake, backings=(backing("v1", A), backing("v1", B))
    )
    assert duplicate.blocked_reason == "ambiguous_validator_backing"


def test_tail_only_rejected_tied_winner_allowed() -> None:
    stake = (VotingStake(0, "v1", 65535, True, True),)
    tied = replace(
        receipt(),
        earnings=(ChainMinerEarning(1, "miner", 50), ChainMinerEarning(2, "tail", 50)),
    )
    assert (
        evaluate_winner_payout(
            receipt=tied, stake=stake, backings=(backing("v1"),)
        ).agent_id
        == A
    )
    tail = replace(
        receipt(),
        earnings=(ChainMinerEarning(1, "miner", 10), ChainMinerEarning(2, "tail", 90)),
    )
    assert (
        evaluate_winner_payout(
            receipt=tail, stake=stake, backings=(backing("v1"),)
        ).blocked_reason
        == "winner_did_not_receive_maximal_miner_payout"
    )


def _vec(uid: int, hotkey: str, *weights: tuple[int, str, int]) -> ChainWeightVector:
    return ChainWeightVector(
        uid,
        hotkey,
        tuple(
            ChainWeight(dest_uid, dest_hk, val) for dest_uid, dest_hk, val in weights
        ),
    )


def test_majority_attributed_stake_with_onchain_corroborators_confirms() -> None:
    """61.67% signed receipts (>1/2) + weight copiers (>2/3 combined) confirms."""
    stake = (
        VotingStake(0, "d0", 30000, True, True),
        VotingStake(71, "d71", 5350, True, True),
        VotingStake(54, "d54", 3330, True, True),
        VotingStake(70, "d70", 715, True, True),
        VotingStake(139, "d139", 819, True, True),
        # External weight copiers with no Platform receipts (~38.33% stake).
        VotingStake(28, "ext28", 16276, True, True),
        VotingStake(249, "ext249", 5100, True, True),
        VotingStake(34, "ext34", 2340, True, True),
        VotingStake(99, "ext99", 1275, True, True),
    )
    backings = tuple(backing(hk, A) for hk in ("d0", "d71", "d54", "d70", "d139"))
    # Weight copiers have perturbed/lagged tail weights (different vector_digest),
    # yet place unique maximal non-owner weight on the winning miner hotkey.
    payout = replace(
        receipt(),
        vectors=(
            _vec(0, "d0", (1, "miner", 65535), (2, "tail", 26214)),
            _vec(28, "ext28", (1, "miner", 65535), (2, "tail", 26219)),
            _vec(
                249,
                "ext249",
                (0, "owner", 65535),
                (1, "miner", 13107),
                (2, "tail", 5000),
            ),
            _vec(34, "ext34", (1, "miner", 65535), (2, "tail", 20000)),
            # ext99 lagged onto a different miner and must not corroborate.
            _vec(99, "ext99", (2, "tail", 65535), (1, "miner", 10000)),
        ),
    )
    decision = evaluate_winner_payout(receipt=payout, stake=stake, backings=backings)
    assert decision.agent_id == A
    assert decision.blocked_reason is None
    assert decision.attributed_lower > decision.attributed_other_upper
    assert decision.attributed_lower <= 2 * decision.attributed_other_upper
    assert decision.support_lower > 2 * decision.other_upper
    assert decision.corroborated_hotkeys == ("ext249", "ext28", "ext34")


def test_minority_attributed_stake_cannot_piggyback_on_weight_copiers() -> None:
    """<=1/2 signed receipts must fail closed even when copiers push total >2/3."""
    stake = (
        VotingStake(0, "rogue", 29500, True, True),  # 45.0%
        VotingStake(1, "honest", 10500, True, True),  # 16.0%
        VotingStake(28, "copier", 25535, True, True),  # 39.0%
    )
    payout = replace(
        receipt(),
        vectors=(_vec(28, "copier", (1, "miner", 65535), (2, "tail", 10000)),),
    )
    decision = evaluate_winner_payout(
        receipt=payout,
        stake=stake,
        backings=(backing("rogue", B), backing("honest", A)),
    )
    assert decision.agent_id is None
    assert decision.blocked_reason == "insufficient_attributed_stake"

    # Quantization boundary: 32768 vs 32767 is not provably >1/2 under q +/- 1.
    edge_stake = (
        VotingStake(0, "v1", 32768, True, True),
        VotingStake(28, "copier", 32767, True, True),
    )
    edge = evaluate_winner_payout(
        receipt=payout, stake=edge_stake, backings=(backing("v1", A),)
    )
    assert edge.agent_id is None
    assert edge.blocked_reason == "insufficient_attributed_stake"


def test_explicit_dissenting_receipt_never_corroborates_same_hotkey_winner() -> None:
    """A validator with a verified backing for B cannot corroborate A via its vector."""
    stake = (
        VotingStake(0, "v1", 40000, True, True),
        VotingStake(1, "v2", 25535, True, True),
    )
    payout = replace(
        receipt(),
        vectors=(
            _vec(0, "v1", (1, "miner", 65535)),
            _vec(1, "v2", (1, "miner", 65535)),
        ),
    )
    decision = evaluate_winner_payout(
        receipt=payout,
        stake=stake,
        backings=(backing("v1", A), backing("v2", B)),
    )
    assert decision.agent_id is None
    assert decision.blocked_reason == "insufficient_attributed_stake"


@pytest.mark.parametrize(
    "copier_vector",
    [
        # Uniform / padded tie with a non-winning miner.
        _vec(28, "copier", (1, "miner", 100), (2, "tail", 100)),
        # Lagging copier still puts max weight on another miner.
        _vec(28, "copier", (2, "tail", 65535), (1, "miner", 30000)),
        # 100% owner burn (no non-owner miner weights).
        _vec(28, "copier", (0, "owner", 65535)),
        # Wrong validator UID on the vector.
        _vec(999, "copier", (1, "miner", 65535)),
        # Duplicate destination hotkey in vector.
        _vec(28, "copier", (1, "miner", 65535), (1, "miner", 65535)),
    ],
    ids=[
        "uniform-tie",
        "lagging-other-miner",
        "owner-burn-only",
        "wrong-uid",
        "dup-dest",
    ],
)
def test_non_corroborating_external_vectors_are_rejected(
    copier_vector: ChainWeightVector,
) -> None:
    stake = (
        VotingStake(0, "v1", 40000, True, True),
        VotingStake(28, "copier", 25535, True, True),
    )
    payout = replace(receipt(), vectors=(copier_vector,))
    decision = evaluate_winner_payout(
        receipt=payout, stake=stake, backings=(backing("v1", A),)
    )
    assert decision.agent_id is None
    assert decision.blocked_reason == "insufficient_attributed_stake"


def test_corroboration_tie_non_maximal_and_dup_vectors() -> None:
    stake = (
        VotingStake(0, "v1", 40000, True, True),
        VotingStake(28, "copier", 25535, True, True),
    )
    tied = replace(
        receipt(),
        earnings=(ChainMinerEarning(1, "miner", 50), ChainMinerEarning(2, "tail", 50)),
        vectors=(_vec(28, "copier", (1, "miner", 65535), (2, "tail", 65535)),),
    )
    decision = evaluate_winner_payout(
        receipt=tied, stake=stake, backings=(backing("v1", A),)
    )
    assert decision.agent_id == A
    assert decision.corroborated_hotkeys == ("copier",)

    non_maximal = replace(
        receipt(),
        earnings=(ChainMinerEarning(1, "miner", 10), ChainMinerEarning(2, "tail", 90)),
        vectors=(_vec(28, "copier", (1, "miner", 65535)),),
    )
    assert (
        evaluate_winner_payout(
            receipt=non_maximal, stake=stake, backings=(backing("v1", A),)
        ).blocked_reason
        == "winner_did_not_receive_maximal_miner_payout"
    )

    dup_vectors = replace(
        receipt(),
        vectors=(
            _vec(28, "copier", (1, "miner", 65535)),
            _vec(28, "copier", (1, "miner", 65535)),
        ),
    )
    assert (
        evaluate_winner_payout(
            receipt=dup_vectors, stake=stake, backings=(backing("v1", A),)
        ).blocked_reason
        == "ambiguous_validator_vector"
    )


def event(
    name: str,
    values: list[Any] | tuple[Any, ...] | dict[str, Any],
    phase: str = "Initialization",
) -> dict:
    return {
        "module_id": "SubtensorModule",
        "event_id": name,
        "phase": phase,
        "event": {"attributes": values},
    }


# Substrate event attributes arrive as a SCALE tuple; JSON transports deliver
# a list. Only the tests of attribute parsing itself sweep both containers
# (BOTH_CONTAINERS); every other test reads the production tuple shape.
BOTH_CONTAINERS = pytest.mark.parametrize(
    "chain", [list, tuple], ids=["json-list", "scale-tuple"], indirect=True
)


@pytest.fixture
def chain(request: pytest.FixtureRequest) -> tuple[AsyncMock, dict]:
    container = getattr(request, "param", tuple)
    substrate = AsyncMock()
    state: dict[str, Any] = {
        "runtime": sorted(AUDITED_RUNTIME_CODE_HASHES)[0],
        "events": [
            event("WeightsSet", container([118, 0])),
            event("TimelockedWeightsRevealed", container([118, "v1"])),
        ],
        "pending": [(9, [("v1", 80, "0x010203", 100)])],
        "keys": [(0, "v1"), (1, "miner"), (2, "tail")],
        "weights": [(0, [(1, 65535), (2, 35288)])],
        "step": 80,
    }
    substrate.get_chain_finalised_head.return_value = "h120"
    substrate.get_block_header.return_value = {"header": {"number": 120}}
    substrate.get_block_hash.side_effect = lambda n: f"h{n}"

    async def rpc(method: str, params: list) -> dict:
        assert method == "state_getStorageHash"
        if params[-1] in state.get("code_at", {}):
            return {"result": state["code_at"][params[-1]]}
        return {
            "result": state.get("post_runtime", state["runtime"])
            if params[-1] == "h100"
            else state["runtime"]
        }

    substrate.rpc_request.side_effect = rpc

    async def query(**kw: Any) -> Any:
        return {
            "MechanismCountCurrent": 1,
            "CommitRevealWeightsEnabled": True,
            "Events": state["events"],
            "LastMechansimStepBlock": state["step"],
            "StakeWeight": [65535, 0, 0],
            "Active": [True, True, True],
            "ValidatorPermit": [True, False, False],
            "SubnetOwnerHotkey": "owner",
            "SubnetEpochConsensus": state.get("consensus", {}).get(
                kw["block_hash"], state.get("consensus_default", "Yuma")
            ),
        }[kw["storage_function"]]

    substrate.query.side_effect = query

    async def mapping(**kw: Any) -> Any:
        kind = kw["storage_function"]
        data = {
            "Keys": state["keys"],
            "Weights": state["weights"],
            "TimelockedWeightCommits": state["pending"],
        }[kind]
        if kind == "Keys" and kw["block_hash"] == "h100":
            data = state.get("post_keys", data)

        async def rows() -> Any:
            for pair in data:
                yield pair

        return rows()

    substrate.query_map.side_effect = mapping
    return substrate, state


async def test_finalized_block_from_the_scanner_still_bounds_the_read(
    chain: tuple,
) -> None:
    substrate, _ = chain
    with pytest.raises(ValueError, match="not finalized"):
        await read_source_emission_block(
            substrate, netuid=118, block=100, finalized_block=99
        )
    substrate.get_chain_finalised_head.assert_not_called()


@pytest.mark.parametrize(
    "case", ["two_pending", "two_successes", "extrinsic_write", "unknown_write"]
)
async def test_ambiguous_or_unknown_write_invalidates_even_equal_vector(
    chain: tuple, case: str
) -> None:
    substrate, state = chain
    if case == "two_pending":
        state["pending"][0][1].append(("v1", 81, "0x040506", 101))
    if case == "two_successes":
        state["events"] *= 2
    if case == "extrinsic_write":
        state["events"].append(event("WeightsSet", [118, 0], "ApplyExtrinsic"))
    if case == "unknown_write":
        state["events"] = [event("WeightsSet", [118, 0], "ApplyExtrinsic")]
    block = await read_source_emission_block(substrate, netuid=118, block=100)
    assert len(block.updates) == 1
    assert block.updates[0].commit_ciphertext_hash is None


async def test_uid_reuse_resets_all_provenance(chain: tuple) -> None:
    substrate, state = chain
    state["post_keys"] = [(0, "v1"), (1, "new-miner"), (2, "tail")]
    block = await read_source_emission_block(substrate, netuid=118, block=100)
    assert block.reset_reason == "uid_mapping_changed"
    assert set(block.invalidated_hotkeys) == {"miner", "new-miner", "v1"}
    assert block.updates == () and not block.is_payout


@pytest.fixture
def commit_chain(chain: tuple) -> tuple:
    import hashlib
    from types import SimpleNamespace

    substrate, state = chain
    attribute_type = type(state["events"][0]["event"]["attributes"])
    raw = "0x123456"
    ciphertext = "0x010203"
    digest = hashlib.blake2b(bytes.fromhex(ciphertext[2:]), digest_size=32).hexdigest()
    attempt = SimpleNamespace(
        commit_block=100,
        commit_block_hash="h100",
        extrinsic_index=0,
        extrinsic_hash="0x"
        + hashlib.blake2b(bytes.fromhex(raw[2:]), digest_size=32).hexdigest(),
        ciphertext_hash=digest,
        reveal_round=100,
    )
    claim = SimpleNamespace(
        attempt=attempt, validator_hotkey="v1", netuid=118, mechanism_id=0
    )
    state["events"] = [
        event("ExtrinsicSuccess", [], "ApplyExtrinsic"),
        event(
            "TimelockedWeightsCommitted",
            attribute_type(["v1", 118, "0x" + digest, 100]),
            "ApplyExtrinsic",
        ),
    ]
    state["events"][0]["module_id"] = "System"
    for row in state["events"]:
        row["extrinsic_idx"] = 0
    state["extrinsic"] = {
        "address": "v1",
        "call": {
            "call_module": "SubtensorModule",
            "call_function": "commit_timelocked_mechanism_weights",
            "call_args": [
                {"name": k, "value": v}
                for k, v in {
                    "netuid": 118,
                    "mecid": 0,
                    "commit": ciphertext,
                    "reveal_round": 100,
                    "commit_reveal_version": 4,
                }.items()
            ],
        },
    }

    async def rpc(method: str, params: list) -> dict:
        if method == "chain_getBlock":
            return {"result": {"block": {"extrinsics": [raw]}}}
        return {"result": state.get("code_at", {}).get(params[-1], state["runtime"])}

    substrate.rpc_request.side_effect = rpc

    async def decoded(**_kwargs: Any) -> dict:
        return {"extrinsics": [state["extrinsic"]]}

    substrate.get_block.side_effect = decoded
    return substrate, state, claim


@BOTH_CONTAINERS
async def test_exact_finalized_commit_inclusion(commit_chain: tuple) -> None:
    from ditto.chain.source_emission_verifier import verify_finalized_weight_commit

    substrate, _, claim = commit_chain
    await verify_finalized_weight_commit(substrate, claim)


@pytest.mark.parametrize("values", [(118,), (118, 0, 1), {"netuid": 118}, "118,0"])
@BOTH_CONTAINERS
async def test_malformed_event_attributes_still_fail_closed(
    chain: tuple, values: Any
) -> None:
    substrate, state = chain
    state["events"][0]["event"]["attributes"] = values
    with pytest.raises(ValueError, match="unsupported event schema"):
        await read_source_emission_block(substrate, netuid=118, block=100)


@pytest.mark.parametrize(
    "failure", ["failed", "hash", "signer", "ciphertext", "round", "event", "block"]
)
async def test_finalized_commit_claim_cannot_replace_chain_proof(
    commit_chain: tuple, failure: str
) -> None:
    from ditto.chain.source_emission_verifier import verify_finalized_weight_commit

    substrate, state, claim = commit_chain
    if failure == "failed":
        state["events"][0]["event_id"] = "ExtrinsicFailed"
    if failure == "hash":
        claim.attempt.extrinsic_hash = "0xwrong"
    if failure == "signer":
        state["extrinsic"]["address"] = "other"
    if failure == "ciphertext":
        claim.attempt.ciphertext_hash = "aa" * 32
    if failure == "round":
        claim.attempt.reveal_round = 101
    if failure == "event":
        state["events"].pop()
    if failure == "block":
        claim.attempt.commit_block_hash = "hwrong"
    with pytest.raises(ValueError):
        await verify_finalized_weight_commit(substrate, claim)


@pytest.mark.parametrize(
    "missing", ["hash", "runtime", "raw", "decoded", "events", "behind"]
)
async def test_unavailable_historical_commit_proof_retries_archive(
    commit_chain: tuple, missing: str
) -> None:
    from ditto.chain.errors import ChainConnectionError
    from ditto.chain.source_emission_verifier import verify_finalized_weight_commit

    substrate, state, claim = commit_chain
    if missing == "hash":
        substrate.get_block_hash.side_effect = lambda _block: None
    elif missing == "runtime":
        state["runtime"] = None
    elif missing == "raw":
        original = substrate.rpc_request.side_effect

        async def rpc(method: str, params: list) -> dict:
            if method == "chain_getBlock":
                return {"result": None}
            return await original(method, params)

        substrate.rpc_request.side_effect = rpc
    elif missing == "decoded":
        substrate.get_block.side_effect = None
        substrate.get_block.return_value = None
    elif missing == "events":
        state["events"] = None
    elif missing == "behind":
        substrate.get_block_header.return_value = {"header": {"number": 99}}
    with pytest.raises(ChainConnectionError):
        await verify_finalized_weight_commit(substrate, claim)


_V475 = "0x557634c8c31bc639ea6552e297dcfb781cd7d9bdd491a5352c151305db33d3a0"


@pytest.mark.parametrize("at", ["h99", "h100"])
async def test_null_epoch_consensus_fails_closed(chain: tuple, at: str) -> None:
    substrate, state = chain
    state["runtime"] = _V475
    state["consensus"] = {at: "Null"}
    with pytest.raises(ValueError, match="unsupported epoch consensus"):
        await read_source_emission_block(substrate, netuid=118, block=100)


def _library_decodes_with_the_writer(substrate: AsyncMock, state: dict) -> None:
    """Fail SubnetEpochConsensus where the state's writer predates v475."""
    query = substrate.query.side_effect

    async def strict(**kw: Any) -> Any:
        number = int(kw["block_hash"][1:])
        writer = state.get("code_at", {}).get(f"h{number - 1}", state["runtime"])
        if kw["storage_function"] == "SubnetEpochConsensus" and writer != _V475:
            raise ValueError('Storage function "SubnetEpochConsensus" not found')
        return await query(**kw)

    substrate.query.side_effect = strict


async def test_first_block_after_the_v475_upgrade_block_is_read(chain: tuple) -> None:
    # h99 stores v475's code but was written by the previous runtime, whose
    # metadata has no SubnetEpochConsensus (Finney block 9233781).
    substrate, state = chain
    state["runtime"] = _V475
    state["code_at"] = {"h98": sorted(AUDITED_RUNTIME_CODE_HASHES)[0]}
    _library_decodes_with_the_writer(substrate, state)
    block = await read_source_emission_block(substrate, netuid=118, block=100)
    assert block.runtime_code_hash == _V475
    assert block.updates


async def test_commit_right_after_the_v475_upgrade_block_is_verified(
    commit_chain: tuple,
) -> None:
    from ditto.chain.source_emission_verifier import verify_finalized_weight_commit

    substrate, state, claim = commit_chain
    state["runtime"] = _V475
    state["code_at"] = {"h98": sorted(AUDITED_RUNTIME_CODE_HASHES)[0]}
    _library_decodes_with_the_writer(substrate, state)
    await verify_finalized_weight_commit(substrate, claim)


@pytest.mark.parametrize(
    ("mode", "accepted"), [("Yuma", True), ("Null", False)], ids=["yuma", "null"]
)
async def test_v475_commit_inclusion_requires_yuma(
    commit_chain: tuple, mode: str, accepted: bool
) -> None:
    from ditto.chain.source_emission_verifier import verify_finalized_weight_commit

    substrate, state, claim = commit_chain
    state["runtime"] = _V475
    state["consensus_default"] = mode
    if accepted:
        await verify_finalized_weight_commit(substrate, claim)
    else:
        with pytest.raises(ValueError, match="commit epoch consensus"):
            await verify_finalized_weight_commit(substrate, claim)


_UNTAGGED = "0x" + "ab" * 32


@pytest.fixture
def interface_admission(monkeypatch: pytest.MonkeyPatch):
    """Admit runtimes whose synthetic consumed interface is pinned as audited."""

    from ditto.chain import audited_runtime_interfaces, source_emission_verifier
    from ditto.chain.runtime_interface import runtime_interface
    from ditto.tests.chain.runtime_metadata import metadata

    pinned = {}
    for epoch in (False, True):
        interface = runtime_interface(metadata(epoch_consensus=epoch))
        pinned[interface.digest] = ("vTest", interface)
    monkeypatch.setattr(
        audited_runtime_interfaces, "AUDITED_RUNTIME_INTERFACES", pinned
    )
    monkeypatch.setattr(source_emission_verifier, "_INTERFACE_ADMISSIONS", {})

    def install(substrate: AsyncMock, *, epoch_consensus: bool) -> None:
        substrate.get_block_metadata.return_value = metadata(
            epoch_consensus=epoch_consensus
        )

    return install


async def test_upgrade_boundary_into_admitted_runtime_resets_provenance(
    chain: tuple, interface_admission
) -> None:
    substrate, state = chain
    state["post_runtime"] = _UNTAGGED
    interface_admission(substrate, epoch_consensus=False)
    block = await read_source_emission_block(substrate, netuid=118, block=100)
    assert block.reset_reason == "runtime_changed"
    assert block.runtime_code_hash == _UNTAGGED


async def test_configured_interface_admitted_runtime_reads_on_first_call(
    chain: tuple, interface_admission
) -> None:
    """A fresh process has no cached admission; configuring it must not refuse."""
    substrate, state = chain
    state["runtime"] = _UNTAGGED
    interface_admission(substrate, epoch_consensus=False)
    block = await read_source_emission_block(
        substrate, netuid=118, block=100, expected_runtime_code_hash=_UNTAGGED
    )
    assert block.runtime_code_hash == _UNTAGGED


async def test_configured_fingerprint_must_match_the_observed_runtime(
    chain: tuple, interface_admission
) -> None:
    substrate, _ = chain
    interface_admission(substrate, epoch_consensus=False)
    with pytest.raises(ValueError, match="not audited"):
        await read_source_emission_block(
            substrate, netuid=118, block=100, expected_runtime_code_hash=_UNTAGGED
        )


async def test_read_cache_waiter_retries_a_failed_load_and_cancels_alone() -> None:
    import asyncio

    cache = SourceEmissionReadCache()
    release = asyncio.Event()
    attempts = []

    async def load() -> str:
        attempts.append(1)
        await release.wait()
        if len(attempts) == 1:
            raise ConnectionError("provider dropped")
        return "state"

    owner = asyncio.ensure_future(cache.get(("Keys", "h1"), load))
    waiter = asyncio.ensure_future(cache.get(("Keys", "h1"), load))
    cancelled = asyncio.ensure_future(cache.get(("Keys", "h1"), load))
    await asyncio.sleep(0)
    cancelled.cancel()  # one reader giving up leaves the load running
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(ConnectionError):
        await owner
    assert await waiter == "state"  # the waiter retried the failed load itself
    assert len(attempts) == 2
    with pytest.raises(asyncio.CancelledError):
        await cancelled
