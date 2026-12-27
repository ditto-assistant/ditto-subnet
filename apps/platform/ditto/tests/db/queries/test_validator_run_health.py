"""Run health against peers on the same agents (ditto-subnet#2921), pure fold."""

from __future__ import annotations

from uuid import UUID, uuid4

from ditto.db.queries.validator_run_health import (
    DroppedLease,
    ScoredRun,
    counts_against_host,
    summarize_run_health,
)

_SLOW, _PEER_A, _PEER_B = "slow", "peer-a", "peer-b"


def _runs(agent: UUID, slow_seconds: float, peer_seconds: float) -> list[ScoredRun]:
    return [
        ScoredRun(_SLOW, agent, slow_seconds),
        ScoredRun(_PEER_A, agent, peer_seconds),
        ScoredRun(_PEER_B, agent, peer_seconds),
    ]


def test_a_host_twice_as_slow_on_the_same_agents_is_flagged() -> None:
    runs = [run for _ in range(6) for run in _runs(uuid4(), 1200.0, 600.0)]
    health = summarize_run_health(runs, [])
    assert health[_SLOW].median_peer_run_ratio == 2.0
    assert health[_SLOW].shared_agent_runs == 6
    assert health[_SLOW].reasons == ["slow_runs"]
    # Each peer's own peers are the slow host and the other peer: median 900.
    assert health[_PEER_A].median_peer_run_ratio == round(600 / 900, 3)
    assert health[_PEER_A].reasons == []


def test_below_the_minimum_sample_no_ratio_is_published() -> None:
    runs = [run for _ in range(4) for run in _runs(uuid4(), 3000.0, 600.0)]
    health = summarize_run_health(runs, [])
    assert health[_SLOW].shared_agent_runs == 4
    assert health[_SLOW].median_peer_run_ratio is None
    assert health[_SLOW].reasons == []


def test_a_heavy_agent_is_compared_with_itself() -> None:
    # Every validator takes an hour on one agent and ten minutes elsewhere:
    # nobody is slow, however long that one agent runs.
    runs = _runs(uuid4(), 3600.0, 3600.0)
    runs += [run for _ in range(5) for run in _runs(uuid4(), 600.0, 600.0)]
    health = summarize_run_health(runs, [])
    assert health[_SLOW].median_peer_run_ratio == 1.0
    assert health[_SLOW].reasons == []


def test_only_host_owned_drops_count_and_seed_stalls_are_named() -> None:
    runs = [run for _ in range(6) for run in _runs(uuid4(), 600.0, 600.0)]
    drops = [
        DroppedLease(_SLOW, uuid4(), "seed_deadline_exceeded"),
        DroppedLease(_SLOW, uuid4(), "seed_deadline_exceeded"),
        DroppedLease(_SLOW, uuid4(), None),
        DroppedLease(_SLOW, uuid4(), "model_relay_unavailable:provider_outage_parked"),
        DroppedLease(_SLOW, uuid4(), "harness_oom"),
    ]
    health = summarize_run_health(runs, drops)[_SLOW]
    assert health.dropped_leases == 3
    assert health.seed_deadline_expiries == 2
    assert health.drop_rate == round(3 / 9, 4)
    assert health.reasons == ["peer_scored_expiries", "seed_deadline_expiries"]


def test_a_single_drop_is_an_incident_not_a_reason() -> None:
    runs = [run for _ in range(2) for run in _runs(uuid4(), 600.0, 600.0)]
    health = summarize_run_health(
        runs, [DroppedLease(_SLOW, uuid4(), "seed_deadline_exceeded")]
    )[_SLOW]
    assert health.dropped_leases == 1
    assert health.reasons == []


def test_a_validator_with_only_drops_still_gets_a_row() -> None:
    drops = [DroppedLease(_SLOW, uuid4(), None) for _ in range(3)]
    health = summarize_run_health([], drops)[_SLOW]
    assert health.scored_runs == 0
    assert health.median_run_seconds is None
    assert health.drop_rate == 1.0
    assert health.reasons == ["peer_scored_expiries"]


def test_counts_against_host_matches_bare_and_prefixed_causes() -> None:
    assert counts_against_host(None)
    assert counts_against_host("seed_deadline_exceeded")
    assert counts_against_host("model_relay_unavailable")
    assert not counts_against_host("provider_outage_parked")
    assert not counts_against_host("model_relay_unavailable:inference_lane_saturated")
    assert not counts_against_host("inference_allowance_exhausted")


def test_suffixed_admission_refusals_are_never_the_hosts() -> None:
    # dittobench.py stores the dominant admission code as a suffix. The miner
    # codes are the agent's (retry_state's taxonomy); the rest are the
    # platform's own refusals. Neither is a host drop.
    for code in (
        "request_too_large",
        "invalid_json",
        "invalid_schema",
        "model_not_allowed",
        "stale_session",
        "grant_not_servable",
        "grant_rate_denied",
        "platform_capacity",
        "provider_failure",
    ):
        assert not counts_against_host(f"inference_request_rejected:{code}"), code
    assert not counts_against_host("inference_request_rejected")
    assert not counts_against_host("model_inference_required")
    assert not counts_against_host("harness_oom")


def test_platform_owned_no_fault_details_are_not_host_drops() -> None:
    assert not counts_against_host("embedding_provider_unavailable")
    assert not counts_against_host("route_proof_unavailable")
    # An embedding-route outage that hits several hosts flags none of them.
    runs = [run for _ in range(6) for run in _runs(uuid4(), 600.0, 600.0)]
    drops = [
        DroppedLease(hotkey, uuid4(), "embedding_provider_unavailable")
        for hotkey in (_SLOW, _PEER_A, _PEER_B)
        for _ in range(3)
    ]
    health = summarize_run_health(runs, drops)
    assert all(row.dropped_leases == 0 for row in health.values())
    assert all(row.reasons == [] for row in health.values())


def test_seed_stalls_read_the_same_spellings_as_host_drops() -> None:
    drops = [
        DroppedLease(_SLOW, uuid4(), "seed_deadline_exceeded"),
        DroppedLease(_SLOW, uuid4(), "scorer_failure:seed_deadline_exceeded"),
    ]
    health = summarize_run_health([], drops)[_SLOW]
    assert health.dropped_leases == 2
    assert health.seed_deadline_expiries == 2
    assert health.reasons == ["seed_deadline_expiries"]
