from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from prometheus_client import REGISTRY
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.generator import FRONTIER_ORACLE_MODEL
from ditto.api_models.inference_concurrency_settings import (
    DecisionLaneSettings,
    InferenceConcurrencySettings,
)
from ditto.api_models.ticket_status import TicketStatus
from ditto.api_server.config import InferenceProxyConfig
from ditto.api_server.inference_concurrency_settings import apply_settings
from ditto.api_server.inference_routing import (
    aggregate_profile_revision,
    benchmark_model,
    benchmark_reasoning,
)
from ditto.db.models import (
    Agent,
    AgentStatus,
    InferenceGrant,
    InferenceProviderRoute,
    InferenceRoutingPolicy,
    ValidatorTicket,
)
from ditto.db.queries.inference import (
    CHAT_MODE,
    NO_CHAT_MODE,
    USAGE_ACCOUNTING_VERSION,
    InferenceDecline,
    activate_inference_grant,
    begin_inference_request,
    ensure_inference_grant,
    finish_inference_request,
    get_lease_model_usage,
    revoke_ticket_inference,
    ticket_inference_grant_spent_allowance,
)

# The era every ticket below is leased for. Nothing in this file is about a
# benchmark version -- these are budget, concurrency and revocation rules -- and
# the value used to be 5 purely as a placeholder. The ``validator_tickets``
# floor trigger refuses to create a lease beneath
# MIN_SCOREABLE_BENCH_VERSION, so the placeholder is the live era, and the live
# era brings its model and its route requirement with it (see
# ``_seed_calibrated_route``).
_BENCH_VERSION = 7
_CHAT_MODEL = benchmark_model(_BENCH_VERSION)


async def _seed_calibrated_route(session: AsyncSession, now: datetime) -> None:
    """The dynamic route a v7 grant is bound to at mint time.

    From v7 on, ``ensure_inference_grant`` refuses to mint without a calibrated,
    eligible route for the benchmark's model -- there is no static provider any
    more. That is a precondition of every grant in this file now, not a thing
    any of these tests assert, so it is seeded once here rather than restated.

    Idempotent, because several tests mint a second grant for a second validator
    and the route is fleet-wide, not per-grant.
    """
    if await session.get(InferenceRoutingPolicy, _CHAT_MODEL) is not None:
        return
    session.add(
        InferenceRoutingPolicy(
            model=_CHAT_MODEL,
            enabled=True,
            speed_weight=0.65,
            cost_weight=0.25,
            exploration_weight=0.10,
            exploration_ticket_budget=3,
            min_tool_accuracy=0.55,
            min_composite=0.15,
            min_calibration_samples=20,
            max_error_rate=0.25,
            max_timeout_rate=0.15,
            cooldown_seconds=30,
            ewma_alpha=0.20,
            updated_at=now,
        )
    )
    session.add(
        InferenceProviderRoute(
            model=_CHAT_MODEL,
            provider="calibrated-provider",
            profile_revision="openrouter-route-fixture-v1",
            status="healthy",
            calibration_status="eligible",
            prompt_price_per_token=0.00000003,
            completion_price_per_token=0.00000013,
            ewma_tokens_per_second=150,
            ewma_latency_ms=900,
            ewma_error_rate=0,
            ewma_timeout_rate=0,
            calibration_tool_accuracy=0.65,
            calibration_composite=0.20,
            calibration_sample_count=60,
            calibration_manifest_sha256="ab" * 32,
            sample_count=20,
            discovered_at=now,
        )
    )


def _config() -> InferenceProxyConfig:
    return InferenceProxyConfig(
        enabled=True,
        required=False,
        public_base_url="https://platform.example",
        openrouter_api_key="test-key",
        perplexity_api_key=None,
        upstream_url="https://openrouter.ai/api/v1/chat/completions",
        allowed_models=(_CHAT_MODEL,),
        provider="nebius",
        routing_mode="adaptive",
        request_budget=2,
        token_budget=100,
        embedding_upstream_url="https://openrouter.ai/api/v1/embeddings",
        embedding_fallback_url="https://api.perplexity.ai/v1/embeddings",
        embedding_model="perplexity/pplx-embed-v1-0.6b",
        embedding_profile="dittobench-v7-openrouter-pplx-embed-v1-0.6b-768-v1",
        embedding_provider="Perplexity",
        embedding_dimensions=768,
        embedding_request_budget=100_000,
        embedding_token_budget=1_000_000_000,
        embedding_per_ticket_concurrency=1,
        embedding_per_validator_concurrency=8,
        embedding_global_concurrency=32,
        embedding_per_ticket_requests_per_minute=10_000,
        embedding_per_validator_requests_per_minute=40_000,
        embedding_global_requests_per_minute=100_000,
        embedding_request_body_bytes=1 << 20,
        embedding_response_body_bytes=16 << 20,
        per_ticket_concurrency=1,
        per_validator_concurrency=1,
        global_concurrency=1,
        per_ticket_requests_per_minute=2,
        per_validator_requests_per_minute=2,
        global_requests_per_minute=2,
        request_body_bytes=1024,
        response_body_bytes=1024,
        timeout_seconds=10,
        max_output_tokens=32,
    )


async def _live_grant(
    session: AsyncSession,
    config: InferenceProxyConfig | None = None,
    validator_hotkey: str = "validator",
):
    """Mint and activate one live grant.

    ``config`` is threaded through because the budgets that bind admission are
    the ones *stamped onto the grant row* at mint time, not the ones in the
    config handed to ``begin_inference_request``. A test that raises a budget
    only on the admission call is testing nothing -- see
    ``test_the_operator_budget_is_stamped_onto_the_new_grant``.
    """
    config = config if config is not None else _config()
    now = datetime.now(UTC)
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="miner",
        name="parallel-inference",
        sha256="ab" * 32,
        status=AgentStatus.EVALUATING,
        created_at=now,
    )
    ticket = ValidatorTicket(
        agent_id=agent.agent_id,
        validator_hotkey=validator_hotkey,
        slot_id="slot-0",
        status=TicketStatus.ISSUED,
        issued_at=now,
        deadline=now + timedelta(minutes=20),
        bench_version=_BENCH_VERSION,
        attempt_count=1,
    )
    session.add_all([agent, ticket])
    await _seed_calibrated_route(session, now)
    await session.flush()
    grant = await ensure_inference_grant(session, ticket=ticket, config=config)
    assert grant is not None
    assert (
        await activate_inference_grant(
            session,
            grant_id=grant.grant_id,
            validator_hotkey="wrong-validator",
            broker_public_key="broker-key",
            now=now,
            config=config,
        )
        is None
    )
    activated = await activate_inference_grant(
        session,
        grant_id=grant.grant_id,
        validator_hotkey=validator_hotkey,
        broker_public_key="broker-key",
        now=now,
        config=config,
    )
    assert activated is not None
    return ticket, activated[0], activated[1], now


@pytest.mark.asyncio
async def test_v7_grant_requires_and_binds_one_calibrated_dynamic_route(
    session: AsyncSession,
) -> None:
    now = datetime.now(UTC)
    config = _config()
    async with session.begin():
        agent = Agent(
            agent_id=uuid4(),
            miner_hotkey="miner-v7",
            name="adaptive-route",
            sha256="cd" * 32,
            status=AgentStatus.EVALUATING,
            created_at=now,
        )
        ticket = ValidatorTicket(
            agent_id=agent.agent_id,
            validator_hotkey="validator-v7",
            slot_id="slot-0",
            status=TicketStatus.ISSUED,
            issued_at=now,
            deadline=now + timedelta(minutes=20),
            bench_version=_BENCH_VERSION,
            attempt_count=1,
        )
        session.add_all([agent, ticket])
        await session.flush()
        assert (
            await ensure_inference_grant(session, ticket=ticket, config=config) is None
        )

        route = InferenceProviderRoute(
            model="openai/gpt-oss-20b",
            provider="discovered-provider",
            profile_revision="openrouter-route-test-v1",
            status="healthy",
            calibration_status="eligible",
            prompt_price_per_token=0.00000003,
            completion_price_per_token=0.00000013,
            ewma_tokens_per_second=150,
            ewma_latency_ms=900,
            ewma_error_rate=0,
            ewma_timeout_rate=0,
            calibration_tool_accuracy=0.65,
            calibration_composite=0.20,
            calibration_sample_count=60,
            calibration_manifest_sha256="ab" * 32,
            sample_count=20,
            discovered_at=now,
        )
        session.add(route)
        session.add(
            InferenceRoutingPolicy(
                model="openai/gpt-oss-20b",
                enabled=True,
                speed_weight=0.65,
                cost_weight=0.25,
                exploration_weight=0.10,
                exploration_ticket_budget=3,
                min_tool_accuracy=0.55,
                min_composite=0.15,
                min_calibration_samples=20,
                max_error_rate=0.25,
                max_timeout_rate=0.15,
                cooldown_seconds=30,
                ewma_alpha=0.20,
                updated_at=now,
            )
        )
        await session.flush()
        grant = await ensure_inference_grant(session, ticket=ticket, config=config)
        assert grant is not None
        assert grant.allowed_models == ["openai/gpt-oss-20b"]
        assert grant.route_provider == "discovered-provider"
        assert grant.route_profile == "openrouter-route-test-v1"
        assert route.selected_ticket_count == 1
        assert route.exploration_ticket_count == 1
        activated = await activate_inference_grant(
            session,
            grant_id=grant.grant_id,
            validator_hotkey=ticket.validator_hotkey,
            broker_public_key="broker-key",
            now=now,
            config=config,
        )
        assert activated is not None
        bearer = activated[1]
        nonce = uuid4()
        started = await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=nonce,
            bearer=bearer,
            model=config.embedding_model,
            token_reservation=1_000_000,
            now=now,
            config=config,
            request_kind="embedding",
        )
        assert isinstance(started, tuple)
        request = started[1]
        assert await finish_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=nonce,
            generation=grant.generation,
            status="completed",
            prompt_tokens=250_000,
            completion_tokens=0,
            cost_microusd=1_000,
            usage_available=True,
            now=now,
            upstream_provider=config.embedding_provider,
            upstream_attempts=3,
        )
        assert grant.embedding_request_count == 1
        assert grant.embedding_tokens == 250_000
        assert grant.embedding_cost_microusd == 1_000
        assert grant.request_count == 0
        assert grant.prompt_tokens == 0
        assert request.upstream_attempts == 3


@pytest.mark.asyncio
async def test_grant_rejects_wrong_bearer_model_budget_and_replay(
    session: AsyncSession,
) -> None:
    async with session.begin():
        _ticket, grant, bearer, now = await _live_grant(session)
        assert (
            await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=uuid4(),
                bearer="stolen-sibling-bearer",
                model=_CHAT_MODEL,
                token_reservation=10,
                now=now,
                config=_config(),
            )
            is InferenceDecline.UNATTRIBUTED
        )
        assert (
            await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=uuid4(),
                bearer=bearer,
                model="not-allowed",
                token_reservation=10,
                now=now,
                config=_config(),
            )
            is InferenceDecline.MODEL_NOT_PERMITTED
        )
        # An oversized *estimate* is not a refusal. Token spend is counted
        # from the provider receipt after the call; body+max_output is not
        # an admission gate.
        assert grant.status == "active"
        nonce = uuid4()
        accepted = await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=nonce,
            bearer=bearer,
            model=_CHAT_MODEL,
            token_reservation=10,
            now=now,
            config=_config(),
        )
        assert accepted is not None
        await finish_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=nonce,
            generation=grant.generation,
            status="completed",
            prompt_tokens=3,
            completion_tokens=4,
            cost_microusd=5,
            usage_available=True,
            now=now,
        )
        assert (
            await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=nonce,
                bearer=bearer,
                model=_CHAT_MODEL,
                token_reservation=10,
                now=now,
                config=_config(),
            )
            is InferenceDecline.NONCE_REPLAYED
        )


@pytest.mark.asyncio
async def test_a_no_chat_grant_refuses_chat_and_keeps_embeddings(
    session: AsyncSession,
) -> None:
    """The no-inference mode (docs/no-inference-mode.md) disables chat per grant.

    A ``no_chat`` grant answers every chat call ``model_not_permitted`` even for
    the model it lists, and keeps its embedding lane. The decision lane is
    served by the relay alone. The CHECK refuses a no-chat grant without a
    decision pin, which could otherwise only embed.
    """
    config = replace(_config(), embedding_per_ticket_concurrency=8)
    async with session.begin():
        _ticket, grant, bearer, now = await _live_v7_embedding_grant(session, config)
        grant.decision_model = "typesafe/jev-1.14"
        grant.decision_request_budget = 10
        grant.decision_token_budget = 1_000
        grant.inference_mode = NO_CHAT_MODE
        await session.flush()
        assert (
            await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=uuid4(),
                bearer=bearer,
                model=_CHAT_MODEL,
                token_reservation=10,
                now=now,
                config=config,
            )
            is InferenceDecline.MODEL_NOT_PERMITTED
        )
        accepted = await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=uuid4(),
            bearer=bearer,
            model=config.embedding_model,
            token_reservation=10,
            now=now,
            config=config,
            request_kind="embedding",
        )
        assert not isinstance(accepted, InferenceDecline)
        assert grant.request_count == 0 and grant.status == "active"


@pytest.mark.asyncio
async def test_a_no_chat_grant_requires_a_decision_pin(session: AsyncSession) -> None:
    with pytest.raises(IntegrityError, match="inference_mode"):
        async with session.begin():
            _ticket, grant, _bearer, _now = await _live_v7_embedding_grant(
                session, _config()
            )
            assert grant.inference_mode == CHAT_MODE
            grant.inference_mode = NO_CHAT_MODE
            await session.flush()


@pytest.mark.asyncio
async def test_canceled_or_expired_ticket_revokes_capability(
    session: AsyncSession,
) -> None:
    async with session.begin():
        ticket, grant, bearer, now = await _live_grant(session)
        await revoke_ticket_inference(session, ticket=ticket, now=now)
        ticket.status = TicketStatus.EXPIRED
        # Named, not anonymous: a dead lease is the one refusal a broker must
        # never retry, so it is the one that most needs to be tellable apart
        # from a lane that is merely full.
        assert (
            await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=uuid4(),
                bearer=bearer,
                model=_CHAT_MODEL,
                token_reservation=10,
                now=now,
                config=_config(),
            )
            is InferenceDecline.GRANT_REVOKED
        )


@pytest.mark.asyncio
async def test_fresh_lease_revokes_abandoned_deadline_grant(
    session: AsyncSession,
) -> None:
    """A reclaimed stateless run gets one grant for its new lease identity."""
    async with session.begin():
        ticket, old_grant, _bearer, now = await _live_grant(session)
        old_deadline = ticket.deadline
        ticket.issued_at = now + timedelta(minutes=5)
        ticket.deadline = now + timedelta(minutes=95)
        await session.flush()

        new_grant = await ensure_inference_grant(
            session,
            ticket=ticket,
            config=_config(),
        )

        assert new_grant is not None
        assert new_grant.grant_id != old_grant.grant_id
        assert new_grant.ticket_deadline == ticket.deadline
        assert old_grant.ticket_deadline == old_deadline
        assert old_grant.status == "revoked"


@pytest.mark.asyncio
async def test_revocation_cancels_inflight_and_missing_usage_charges_nothing(
    session: AsyncSession,
) -> None:
    async with session.begin():
        ticket, grant, bearer, now = await _live_grant(session)
        nonce = uuid4()
        assert await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=nonce,
            bearer=bearer,
            model=_CHAT_MODEL,
            token_reservation=10,
            now=now,
            config=_config(),
        )
        await revoke_ticket_inference(session, ticket=ticket, now=now)
        ticket.status = TicketStatus.EXPIRED
        assert not await finish_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=nonce,
            generation=grant.generation,
            status="completed",
            prompt_tokens=0,
            completion_tokens=0,
            cost_microusd=0,
            usage_available=False,
            now=now,
        )

    async with session.begin():
        _ticket, grant, bearer, now = await _live_grant(session)
        nonce = uuid4()
        assert await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=nonce,
            bearer=bearer,
            model=_CHAT_MODEL,
            token_reservation=10,
            now=now,
            config=_config(),
        )
        assert not await finish_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=nonce,
            generation=grant.generation,
            status="completed",
            prompt_tokens=0,
            completion_tokens=0,
            cost_microusd=0,
            usage_available=False,
            now=now,
        )
        assert grant.prompt_tokens == 0


@pytest.mark.asyncio
async def test_ticket_request_rate_is_bounded_after_requests_finish(
    session: AsyncSession,
) -> None:
    config = replace(
        _config(),
        request_budget=10,
        per_ticket_requests_per_minute=1,
        per_validator_requests_per_minute=10,
        global_requests_per_minute=10,
    )
    async with session.begin():
        _ticket, grant, bearer, now = await _live_grant(session)
        first_nonce = uuid4()
        assert await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=first_nonce,
            bearer=bearer,
            model=_CHAT_MODEL,
            token_reservation=10,
            now=now,
            config=config,
        )
        assert await finish_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=first_nonce,
            generation=grant.generation,
            status="completed",
            prompt_tokens=2,
            completion_tokens=1,
            cost_microusd=0,
            usage_available=True,
            now=now,
        )
        # A per-minute rate ceiling on a perfectly healthy lease. This is the
        # exact event that used to be indistinguishable from a revoked grant,
        # and the reason `banblackycat` died with its lease still live.
        assert (
            await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=uuid4(),
                bearer=bearer,
                model=_CHAT_MODEL,
                token_reservation=10,
                now=now,
                config=config,
            )
            is InferenceDecline.AT_CAPACITY
        )


async def _live_v7_embedding_grant(session: AsyncSession, config: InferenceProxyConfig):
    """A live v7 grant whose embedding lane is admissible.

    The grant row is written directly rather than through
    ``ensure_inference_grant``, which for v7 additionally requires a calibrated
    ``InferenceProviderRoute``. The classifier under test never reads the route
    -- it reads the ticket's liveness and the lane's counters -- so that fixture
    would be setup no assertion here depends on.
    """
    now = datetime.now(UTC)
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="miner-embedding",
        name="embedding-lane",
        sha256="ef" * 32,
        status=AgentStatus.EVALUATING,
        created_at=now,
    )
    ticket = ValidatorTicket(
        agent_id=agent.agent_id,
        validator_hotkey="validator-embedding",
        slot_id="slot-0",
        status=TicketStatus.ISSUED,
        issued_at=now,
        deadline=now + timedelta(minutes=20),
        bench_version=_BENCH_VERSION,
        attempt_count=1,
    )
    session.add_all([agent, ticket])
    await session.flush()
    grant = InferenceGrant(
        grant_id=uuid4(),
        agent_id=agent.agent_id,
        bench_version=_BENCH_VERSION,
        validator_hotkey=ticket.validator_hotkey,
        slot_id=ticket.slot_id,
        ticket_deadline=ticket.deadline,
        status="pending",
        bearer_digest=None,
        broker_public_key=None,
        generation=0,
        allowed_models=[_CHAT_MODEL],
        route_provider="test-provider",
        route_profile="openrouter-route-test-v1",
        request_budget=config.request_budget,
        token_budget=config.token_budget,
        embedding_model=config.embedding_model,
        embedding_profile=config.embedding_profile,
        embedding_provider=config.embedding_provider,
        embedding_dimensions=config.embedding_dimensions,
        embedding_request_budget=config.embedding_request_budget,
        embedding_token_budget=config.embedding_token_budget,
        embedding_request_count=0,
        embedding_tokens=0,
        embedding_cost_microusd=0,
        embedding_active_requests=0,
        request_count=0,
        prompt_tokens=0,
        completion_tokens=0,
        cost_microusd=0,
        active_requests=0,
        expires_at=ticket.deadline,
    )
    session.add(grant)
    await session.flush()
    activated = await activate_inference_grant(
        session,
        grant_id=grant.grant_id,
        validator_hotkey=ticket.validator_hotkey,
        broker_public_key="broker-key",
        now=now,
        config=config,
    )
    assert activated is not None
    return ticket, activated[0], activated[1], now


@pytest.mark.asyncio
async def test_revoked_lease_still_fails_closed_on_the_embedding_lane(
    session: AsyncSession,
) -> None:
    """A dead ticket is still fatal on the embedding lane -- and now says so.

    The refusal moved from an anonymous ``None`` to a named ``GRANT_REVOKED``.
    What did *not* move is which class it belongs to: this is still terminal,
    still answered with ``429``, and still must never be retried. Naming a
    refusal is not the same as softening it.
    """
    config = replace(_config(), embedding_per_ticket_concurrency=8)
    async with session.begin():
        ticket, grant, bearer, now = await _live_v7_embedding_grant(session, config)
        ticket.status = TicketStatus.EXPIRED
        await session.flush()
        declined = await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=uuid4(),
            bearer=bearer,
            model=config.embedding_model,
            token_reservation=10,
            now=now,
            config=config,
            request_kind="embedding",
        )
        assert declined is InferenceDecline.GRANT_REVOKED


@pytest.mark.asyncio
async def test_raised_per_ticket_limit_actually_admits_concurrent_embeddings(
    session: AsyncSession,
) -> None:
    """The point of the whole change, asserted end to end on the admission path.

    Embeddings are ~63% of a v7 run's inference requests and were admitted one
    at a time. This is the assertion that the limit is what was serialising
    them, and that raising it is not a no-op.
    """
    config = replace(_config(), embedding_per_ticket_concurrency=8)
    async with session.begin():
        _ticket, grant, bearer, now = await _live_v7_embedding_grant(session, config)
        admitted = 0
        for _ in range(8):
            reserved = await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=uuid4(),
                bearer=bearer,
                model=config.embedding_model,
                token_reservation=10,
                now=now,
                config=config,
                request_kind="embedding",
            )
            if isinstance(reserved, tuple):
                admitted += 1
        assert admitted == 8
        assert grant.embedding_active_requests == 8

        # And the ceiling still holds at the ninth.
        assert (
            await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=uuid4(),
                bearer=bearer,
                model=config.embedding_model,
                token_reservation=10,
                now=now,
                config=config,
                request_kind="embedding",
            )
            is InferenceDecline.AT_CAPACITY
        )


# A grant minted by `_live_grant` carries `_config().request_budget`, i.e. two
# chat requests. Admission reads that stamped column and not the config handed
# to it, so this is the number the budget tests below exhaust.
_LIVE_GRANT_REQUEST_BUDGET = 2


def _budget_only_config() -> InferenceProxyConfig:
    """A config where the *request budget* is the only limit that can bind.

    ``_config`` deliberately pins every rail to 1-2 so the capacity tests can
    trip them cheaply. That makes it useless for asserting anything about the
    budget, which is checked before them -- the lane would answer AT_CAPACITY
    on the second call and never reach the budget at all.

    Note what raising ``request_budget`` here would *not* do: nothing. The value
    that binds was copied onto the grant row at mint time.
    """
    return replace(
        _config(),
        request_budget=999,
        token_budget=10_000,
        per_ticket_concurrency=64,
        per_validator_concurrency=64,
        global_concurrency=64,
        per_ticket_requests_per_minute=1000,
        per_validator_requests_per_minute=1000,
        global_requests_per_minute=1000,
    )


@pytest.mark.asyncio
async def test_spent_budget_is_named_and_stays_named(session: AsyncSession) -> None:
    """Exhaustion is terminal, distinguishable, and *persistent*.

    Persistence is the half that is easy to miss. The refusal that trips the
    budget sets ``status = "exhausted"``, so every later call in the run takes
    the early status gate instead. If that gate did not also name the reason,
    the signal would exist for exactly one request and the entire tail of the
    run -- the part where a harness still has time to wind down and submit --
    would see an anonymous refusal again.
    """
    config = _budget_only_config()
    async with session.begin():
        _ticket, grant, bearer, now = await _live_grant(session)
        for _ in range(_LIVE_GRANT_REQUEST_BUDGET):
            assert isinstance(
                await begin_inference_request(
                    session,
                    grant_id=grant.grant_id,
                    nonce=uuid4(),
                    bearer=bearer,
                    model=_CHAT_MODEL,
                    token_reservation=10,
                    now=now,
                    config=config,
                ),
                tuple,
            )
        for _ in range(3):
            assert (
                await begin_inference_request(
                    session,
                    grant_id=grant.grant_id,
                    nonce=uuid4(),
                    bearer=bearer,
                    model=_CHAT_MODEL,
                    token_reservation=10,
                    now=now,
                    config=config,
                )
                is InferenceDecline.BUDGET_EXHAUSTED
            )
        assert grant.status == "exhausted"


@pytest.mark.asyncio
async def test_a_bad_bearer_learns_nothing_about_the_grant(
    session: AsyncSession,
) -> None:
    """Why the reason is named *after* the bearer comparison, never before.

    The status of a grant is information about somebody else's lease. A caller
    that cannot prove it holds this grant's bearer gets the anonymous refusal
    and learns nothing -- not that the grant exists, not that it was revoked,
    not that it ran out of budget. Ordering is what enforces that, so this test
    exists to fail if the status gate is ever hoisted above the digest check.
    """
    config = _budget_only_config()
    async with session.begin():
        _ticket, grant, bearer, now = await _live_grant(session)
        for _ in range(_LIVE_GRANT_REQUEST_BUDGET):
            assert isinstance(
                await begin_inference_request(
                    session,
                    grant_id=grant.grant_id,
                    nonce=uuid4(),
                    bearer=bearer,
                    model=_CHAT_MODEL,
                    token_reservation=10,
                    now=now,
                    config=config,
                ),
                tuple,
            )
        # The holder is told the budget is spent...
        assert (
            await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=uuid4(),
                bearer=bearer,
                model=_CHAT_MODEL,
                token_reservation=10,
                now=now,
                config=config,
            )
            is InferenceDecline.BUDGET_EXHAUSTED
        )
        # ...and an impostor is told nothing at all.
        assert (
            await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=uuid4(),
                bearer="not-the-bearer",
                model=_CHAT_MODEL,
                token_reservation=10,
                now=now,
                config=config,
            )
            is InferenceDecline.UNATTRIBUTED
        )


@pytest.mark.asyncio
async def test_the_operator_budget_is_stamped_onto_the_new_grant(
    session: AsyncSession,
) -> None:
    """The board reaches a lease through the mint, not through admission.

    This is the whole mechanism behind ``chat_request_budget`` being safe to
    change under a live subnet: the number is copied onto the grant row once,
    when the lease is created, and admission thereafter reads the row. A
    revision therefore governs the next lease and can never retroactively
    exhaust one already running.
    """
    now = datetime.now(UTC)
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="miner",
        name="budget-stamp",
        sha256="cd" * 32,
        status=AgentStatus.EVALUATING,
        created_at=now,
    )
    ticket = ValidatorTicket(
        agent_id=agent.agent_id,
        validator_hotkey="validator",
        slot_id="slot-0",
        status=TicketStatus.ISSUED,
        issued_at=now,
        deadline=now + timedelta(minutes=20),
        bench_version=_BENCH_VERSION,
        attempt_count=1,
    )
    session.add_all([agent, ticket])
    await _seed_calibrated_route(session, now)
    await session.flush()
    board = apply_settings(
        _config(),
        InferenceConcurrencySettings(chat_request_budget=7, chat_token_budget=7_000),
    )
    grant = await ensure_inference_grant(session, ticket=ticket, config=board)
    assert grant is not None
    assert grant.request_budget == 7
    # Both allowances travel the same way. The token budget is the one that was
    # boot-time-only until now, which is why raising the request budget from
    # backroom did not save the runs it was meant to save.
    assert grant.token_budget == 7_000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "bench_version"),
    [(False, 15), (True, 15), (True, 14), (True, _BENCH_VERSION)],
)
async def test_the_decision_lane_is_stamped_only_while_the_operator_pins_it(
    session: AsyncSession, enabled: bool, bench_version: int
) -> None:
    """Lane off mints the pre-lane grant exactly; lane on stamps pin and walls.

    Only v15+ leases carry the lane: a v14-or-earlier lease minted while the
    board is on is byte-identical to a pre-lane grant.
    """
    now = datetime.now(UTC)
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="miner",
        name="decision-stamp",
        sha256="de" * 32,
        status=AgentStatus.EVALUATING,
        created_at=now,
    )
    ticket = ValidatorTicket(
        agent_id=agent.agent_id,
        validator_hotkey="validator",
        slot_id="slot-0",
        status=TicketStatus.ISSUED,
        issued_at=now,
        deadline=now + timedelta(minutes=20),
        bench_version=bench_version,
        attempt_count=1,
    )
    session.add_all([agent, ticket])
    await _seed_calibrated_route(session, now)
    await session.flush()
    lane = (
        DecisionLaneSettings(
            enabled=True,
            model="typesafe/jev-1.14",
            request_budget=9,
            token_budget=9_000,
        )
        if enabled
        else DecisionLaneSettings(model="typesafe/jev-1.14")
    )
    board = apply_settings(_config(), InferenceConcurrencySettings(decision_lane=lane))
    grant = await ensure_inference_grant(session, ticket=ticket, config=board)
    assert grant is not None
    await session.refresh(grant)
    stamps = (
        grant.decision_model,
        grant.decision_input_microusd_per_mtok,
        grant.decision_request_budget,
        grant.decision_token_budget,
    )
    expected = (
        ("typesafe/jev-1.14", 42_000, 9, 9_000)
        if enabled and bench_version >= 15
        else (None, 0, 0, 0)
    )
    assert stamps == expected
    assert (grant.decision_tokens, grant.decision_cost_microusd) == (0, 0)


def _token_budget_config(token_budget: int) -> InferenceProxyConfig:
    """A config where the *token* budget is the only limit that can bind.

    Rails wide, request budget effectively unbounded, so that reaching a refusal
    proves something about the token allowance and nothing else.
    """
    return replace(
        _config(),
        request_budget=1_000_000,
        token_budget=token_budget,
        per_ticket_concurrency=8,
        per_validator_concurrency=64,
        global_concurrency=64,
        per_ticket_requests_per_minute=1_000_000,
        per_validator_requests_per_minute=1_000_000,
        global_requests_per_minute=1_000_000,
    )


@pytest.mark.asyncio
async def test_a_spent_token_budget_is_named_terminal_and_persistent(
    session: AsyncSession,
) -> None:
    """The request that crosses the token wall is allowed to finish.

    Token spend is receipted after the call. An in-flight estimate must not
    4104 a grant whose settled spend is still under the budget. Once settled
    spend is at or past the wall, later calls are named 4104 and stay named.
    """
    config = _token_budget_config(1_000)
    async with session.begin():
        _ticket, grant, bearer, now = await _live_grant(session, config)
        for _ in range(4):
            accepted = await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=(nonce := uuid4()),
                bearer=bearer,
                model=_CHAT_MODEL,
                token_reservation=250,
                now=now,
                config=config,
            )
            assert isinstance(accepted, tuple)
            await finish_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=nonce,
                generation=grant.generation,
                status="completed",
                prompt_tokens=200,
                completion_tokens=25,
                cost_microusd=1,
                usage_available=True,
                now=now,
            )
        # 900 booked against a 1,000 budget. A 250-token *estimate* used to
        # 4104 here even though settled spend was still under the wall. The
        # crossing request is allowed to finish; the next one is refused.
        assert grant.prompt_tokens + grant.completion_tokens == 900
        assert grant.status == "active"
        crossing = await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=(nonce := uuid4()),
            bearer=bearer,
            model=_CHAT_MODEL,
            token_reservation=250,
            now=now,
            config=config,
        )
        assert isinstance(crossing, tuple)
        await finish_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=nonce,
            generation=grant.generation,
            status="completed",
            prompt_tokens=200,
            completion_tokens=25,
            cost_microusd=1,
            usage_available=True,
            now=now,
        )
        assert grant.prompt_tokens + grant.completion_tokens == 1_125
        assert grant.status == "exhausted"
        # And it stays named -- as the *token* wall, not the request wall -- for
        # the whole tail of the run, which is the window in which a harness can
        # still wind down and submit what it has.
        for _ in range(3):
            assert (
                await begin_inference_request(
                    session,
                    grant_id=grant.grant_id,
                    nonce=uuid4(),
                    bearer=bearer,
                    model=_CHAT_MODEL,
                    token_reservation=250,
                    now=now,
                    config=config,
                )
                is InferenceDecline.TOKEN_BUDGET_EXHAUSTED
            )


@pytest.mark.asyncio
async def test_in_flight_reservations_do_not_spend_the_token_budget(
    session: AsyncSession,
) -> None:
    """Nothing settled, so the token wall has not been hit.

    In-flight body+max_output estimates used to 503 (or worse, 4104) a grant
    that had spent zero tokens. Concurrent calls are bounded by the ticket
    concurrency rail, not by summing reservation ceilings.
    """
    config = _token_budget_config(1_000)
    async with session.begin():
        _ticket, grant, bearer, now = await _live_grant(session, config)
        for _ in range(4):
            assert isinstance(
                await begin_inference_request(
                    session,
                    grant_id=grant.grant_id,
                    nonce=uuid4(),
                    bearer=bearer,
                    model=_CHAT_MODEL,
                    token_reservation=300,
                    now=now,
                    config=config,
                ),
                tuple,
            )
        assert grant.prompt_tokens + grant.completion_tokens == 0
        assert grant.status == "active"


@pytest.mark.asyncio
async def test_a_failed_request_without_usage_does_not_charge_the_estimate(
    session: AsyncSession,
) -> None:
    """No receipt, no spend.

    Timeouts and upstream failures used to book ``reserved_tokens`` onto the
    grant. That is the estimate, not consumption, and it is how a run that
    never saw 75M of real tokens still died as inference_allowance_exhausted.
    """
    config = _token_budget_config(1_000_000)
    async with session.begin():
        _ticket, grant, bearer, now = await _live_grant(session, config)
        nonce = uuid4()
        byte_bound, estimate = 8_192, 2_048
        assert isinstance(
            await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=nonce,
                bearer=bearer,
                model=_CHAT_MODEL,
                token_reservation=estimate,
                max_chargeable_tokens=byte_bound,
                now=now,
                config=config,
            ),
            tuple,
        )
        await finish_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=nonce,
            generation=grant.generation,
            status="failed",
            prompt_tokens=0,
            completion_tokens=0,
            cost_microusd=0,
            usage_available=False,
            now=now,
        )
        assert grant.prompt_tokens == 0
        assert grant.completion_tokens == 0


@pytest.mark.asyncio
async def test_real_usage_above_the_estimate_is_still_deliverable(
    session: AsyncSession,
) -> None:
    """The half of this change that would break v7 if it were got wrong.

    ``finish_inference_request`` marks a request non-deliverable when reported
    usage exceeds its bound, and the endpoint turns that into a 409. Once the
    reservation is an estimate, ordinary token-dense prompts land above it --
    so clamping there would 409 a large share of perfectly good calls.

    The clamp therefore reads ``max_chargeable_tokens``, which is still the
    byte-derived true bound. Usage between the estimate and the ceiling is
    booked exactly as reported.
    """
    config = _token_budget_config(1_000_000)
    async with session.begin():
        _ticket, grant, bearer, now = await _live_grant(session, config)
        nonce = uuid4()
        estimate, ceiling = 2_048, 8_192
        assert isinstance(
            await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=nonce,
                bearer=bearer,
                model=_CHAT_MODEL,
                token_reservation=estimate,
                max_chargeable_tokens=ceiling,
                now=now,
                config=config,
            ),
            tuple,
        )
        # 2,600 real tokens: over the estimate, well under the ceiling.
        assert await finish_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=nonce,
            generation=grant.generation,
            status="completed",
            prompt_tokens=2_400,
            completion_tokens=200,
            cost_microusd=7,
            usage_available=True,
            now=now,
        )
        assert grant.prompt_tokens == 2_400
        assert grant.completion_tokens == 200

    async with session.begin():
        # ...and a provider claiming more than the byte ceiling is still clamped.
        _ticket, grant, bearer, now = await _live_grant(
            session, config, validator_hotkey="validator-liar"
        )
        nonce = uuid4()
        assert isinstance(
            await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=nonce,
                bearer=bearer,
                model=_CHAT_MODEL,
                token_reservation=2_048,
                max_chargeable_tokens=8_192,
                now=now,
                config=config,
            ),
            tuple,
        )
        assert not await finish_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=nonce,
            generation=grant.generation,
            status="completed",
            prompt_tokens=9_000_000,
            completion_tokens=0,
            cost_microusd=1,
            usage_available=True,
            now=now,
        )
        assert grant.prompt_tokens == 8_192


@pytest.mark.asyncio
async def test_spent_allowance_is_settled_wall_not_exhausted_status(
    session: AsyncSession,
) -> None:
    """An exhausted row is not enough. Crown-v11 sat at a few percent of 75M.

    Only receipted tokens or request-count at the stamped budget, under the
    v2 meter, may reclassify a broker's budget_evidence_absent report.
    """
    async with session.begin():
        ticket, grant, _bearer, _now = await _live_grant(session)
        identity = {
            "agent_id": ticket.agent_id,
            "bench_version": ticket.bench_version,
            "validator_hotkey": ticket.validator_hotkey,
            "ticket_deadline": ticket.deadline,
        }
        grant.status = "exhausted"
        grant.prompt_tokens = 3
        grant.completion_tokens = 1
        await session.flush()
        assert (
            await ticket_inference_grant_spent_allowance(session, **identity) is False
        )
        grant.prompt_tokens = grant.token_budget
        grant.completion_tokens = 0
        await session.flush()
        assert await ticket_inference_grant_spent_allowance(session, **identity) is True
        grant.prompt_tokens = 0
        grant.request_count = grant.request_budget
        await session.flush()
        assert await ticket_inference_grant_spent_allowance(session, **identity) is True
        grant.usage_accounting_version = 1
        await session.flush()
        assert (
            await ticket_inference_grant_spent_allowance(session, **identity) is False
        )


def _at_capacity_count(lane: str, scope: str) -> float:
    """Current value of the admission backpressure counter for one gate.

    Counters are process-global and every test in the session shares them, so
    callers must diff around the action under test rather than assert absolute
    values.
    """
    return (
        REGISTRY.get_sample_value(
            "ditto_inference_admission_at_capacity_total",
            {"lane": lane, "scope": scope},
        )
        or 0.0
    )


@pytest.mark.asyncio
async def test_emergency_brake_records_which_gate_declined(
    session: AsyncSession,
) -> None:
    """Lowering the per-ticket ceiling must be *visible*, not just effective.

    The brake already worked; nothing exported the fact that it had engaged.
    That is how the embedding ceiling spent months suspected of throttling v7
    runs while never once binding -- the only way to check was to reconstruct
    in-flight intervals from ``inference_requests`` after the fact. An operator
    applying the brake should be able to watch it take hold on a scrape, and an
    operator wondering whether a ceiling is the problem should be able to see a
    flat zero and stop wondering.
    """
    config = replace(_config(), embedding_per_ticket_concurrency=1)
    before = _at_capacity_count("embedding", "per_ticket")
    async with session.begin():
        _ticket, grant, bearer, now = await _live_v7_embedding_grant(session, config)
        admitted = await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=uuid4(),
            bearer=bearer,
            model=config.embedding_model,
            token_reservation=10,
            now=now,
            config=config,
            request_kind="embedding",
        )
        assert isinstance(admitted, tuple)

        declined = await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=uuid4(),
            bearer=bearer,
            model=config.embedding_model,
            token_reservation=10,
            now=now,
            config=config,
            request_kind="embedding",
        )

    # The wire contract is unchanged: still one undifferentiated AT_CAPACITY,
    # because a broker's correct response to every gate is identical.
    assert declined is InferenceDecline.AT_CAPACITY
    # The operator's view is the one that gained resolution.
    assert _at_capacity_count("embedding", "per_ticket") == before + 1


@pytest.mark.asyncio
async def test_capacity_metric_separates_the_two_lanes(
    session: AsyncSession,
) -> None:
    """A chat decline must never be counted against the embedding ceiling.

    Both lanes share one admission function and one decline value, so without
    the ``lane`` label the counter would answer "is the embedding ceiling
    binding?" with chat's backpressure -- which is exactly the conflation that
    made the original diagnosis wrong.
    """
    config = replace(_config(), per_ticket_concurrency=1)
    before_chat = _at_capacity_count("chat", "per_ticket")
    before_embedding = _at_capacity_count("embedding", "per_ticket")
    async with session.begin():
        _ticket, grant, bearer, now = await _live_grant(session, config)
        admitted = await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=uuid4(),
            bearer=bearer,
            model=_CHAT_MODEL,
            token_reservation=1,
            now=now,
            config=config,
        )
        assert isinstance(admitted, tuple)
        declined = await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=uuid4(),
            bearer=bearer,
            model=_CHAT_MODEL,
            token_reservation=1,
            now=now,
            config=config,
        )

    assert declined is InferenceDecline.AT_CAPACITY
    assert _at_capacity_count("chat", "per_ticket") == before_chat + 1
    assert _at_capacity_count("embedding", "per_ticket") == before_embedding


@pytest.mark.asyncio
async def test_global_ceiling_is_reported_as_global_not_as_per_ticket(
    session: AsyncSession,
) -> None:
    """The five wide gates used to share one anonymous ``or``.

    "The lane is full" and "the FLEET ceiling is full" are the same event to a
    validator and completely different events to the operator deciding which
    number to move. With a per-ticket allowance well above the global one, the
    global gate is the only one that can trip, and it has to say so.
    """
    config = replace(
        _config(),
        embedding_per_ticket_concurrency=8,
        embedding_per_validator_concurrency=8,
        embedding_global_concurrency=2,
    )
    before_global = _at_capacity_count("embedding", "global")
    before_per_ticket = _at_capacity_count("embedding", "per_ticket")
    async with session.begin():
        _ticket, grant, bearer, now = await _live_v7_embedding_grant(session, config)
        for _ in range(2):
            admitted = await begin_inference_request(
                session,
                grant_id=grant.grant_id,
                nonce=uuid4(),
                bearer=bearer,
                model=config.embedding_model,
                token_reservation=10,
                now=now,
                config=config,
                request_kind="embedding",
            )
            assert isinstance(admitted, tuple)

        declined = await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=uuid4(),
            bearer=bearer,
            model=config.embedding_model,
            token_reservation=10,
            now=now,
            config=config,
            request_kind="embedding",
        )

    assert declined is InferenceDecline.AT_CAPACITY
    assert _at_capacity_count("embedding", "global") == before_global + 1
    assert _at_capacity_count("embedding", "per_ticket") == before_per_ticket


@pytest.mark.asyncio
async def test_stale_grant_counter_cannot_consume_global_embedding_capacity(
    session: AsyncSession,
) -> None:
    """An expired lease's denormalized counter is not provider work.

    Production had two expired grants stuck at one active embedding each.  A
    global limit of three therefore admitted only one real request forever,
    even though neither grant had a started request.  Cross-grant admission is
    derived from fresh request rows now, so the ghost counters cannot starve a
    new lease.
    """
    config = replace(
        _config(),
        embedding_per_ticket_concurrency=1,
        embedding_per_validator_concurrency=1,
        embedding_global_concurrency=1,
    )
    async with session.begin():
        ghost_ticket, ghost_grant, _ghost_bearer, now = await _live_grant(
            session, config, validator_hotkey="ghost-validator"
        )
        ghost_ticket.status = TicketStatus.EXPIRED
        ghost_grant.embedding_active_requests = 1
        await session.flush()

        _ticket, grant, bearer, _ = await _live_grant(
            session, config, validator_hotkey="current-validator"
        )
        admitted = await begin_inference_request(
            session,
            grant_id=grant.grant_id,
            nonce=uuid4(),
            bearer=bearer,
            model=config.embedding_model,
            token_reservation=10,
            now=now,
            config=config,
            request_kind="embedding",
        )

    assert isinstance(admitted, tuple)


@pytest.mark.asyncio
async def test_lease_model_usage_reads_the_grant_bound_to_that_exact_lease(
    session: AsyncSession,
) -> None:
    """Usage resolves by lease identity, not by time proximity.

    The retrospective join people reach for -- newest grant for
    (agent, validator, bench_version) -- silently attributes a *later* run's
    spend to an earlier score. Keying on ticket_deadline as well makes the
    lookup exact.
    """
    async with session.begin():
        ticket, grant, _bearer, _now = await _live_grant(session)
        grant.request_count = 431
        grant.prompt_tokens = 1_160_122
        grant.completion_tokens = 92_400
        await session.flush()

        usage = await get_lease_model_usage(session, ticket=ticket)

    assert usage is not None
    assert usage.chat_calls == 431
    assert usage.prompt_tokens == 1_160_122
    assert usage.completion_tokens == 92_400
    assert usage.total_tokens == 1_252_522
    assert usage.accounting_version == USAGE_ACCOUNTING_VERSION


@pytest.mark.asyncio
async def test_lease_model_usage_is_none_when_no_grant_exists(
    session: AsyncSession,
) -> None:
    """No grant means *unknown*, never *unused*.

    A lease that ran with the inference proxy disabled produced no grant. It
    must not be reported as an agent that declined to call the model.
    """
    now = datetime.now(UTC)
    async with session.begin():
        agent = Agent(
            agent_id=uuid4(),
            miner_hotkey="miner-ungranted",
            name="no-proxy",
            sha256="ef" * 32,
            status=AgentStatus.EVALUATING,
            created_at=now,
        )
        ticket = ValidatorTicket(
            agent_id=agent.agent_id,
            validator_hotkey="validator",
            slot_id="slot-0",
            status=TicketStatus.ISSUED,
            issued_at=now,
            deadline=now + timedelta(minutes=20),
            bench_version=7,
            attempt_count=1,
        )
        session.add_all([agent, ticket])
        await session.flush()

        assert await get_lease_model_usage(session, ticket=ticket) is None


@pytest.mark.asyncio
async def test_lease_model_usage_excludes_embedding_spend(
    session: AsyncSession,
) -> None:
    """Embeddings are retrieval, not model use.

    A retrieval-only agent embeds heavily -- production shows ~200 embedding
    calls against a single 74-token chat call. Folding embeddings into the
    total would erase precisely the signal this measurement exists to expose.
    """
    async with session.begin():
        ticket, grant, _bearer, _now = await _live_grant(session)
        grant.request_count = 1
        grant.prompt_tokens = 74
        grant.completion_tokens = 1
        grant.embedding_request_count = 204
        grant.embedding_tokens = 812_000
        await session.flush()

        usage = await get_lease_model_usage(session, ticket=ticket)

    assert usage is not None
    assert usage.total_tokens == 75


async def test_an_oracle_lease_grant_pins_its_own_model_on_the_aggregate_route(
    session: AsyncSession,
) -> None:
    # SN-496: the frontier oracle answers on FRONTIER_ORACLE_MODEL, not the
    # bench contract's harness model, on that model's aggregate route.
    now = datetime.now(UTC)
    contract_only = replace(_config(), routing_mode="aggregate_throughput")
    both = replace(contract_only, allowed_models=(_CHAT_MODEL, FRONTIER_ORACLE_MODEL))
    async with session.begin():
        agent = Agent(
            agent_id=uuid4(),
            miner_hotkey="miner-oracle",
            name="oracle",
            sha256="ef" * 32,
            status=AgentStatus.SCORED,
            created_at=now,
        )
        ticket = ValidatorTicket(
            agent_id=agent.agent_id,
            validator_hotkey="validator-oracle",
            slot_id="slot-0",
            status=TicketStatus.ISSUED,
            issued_at=now,
            deadline=now + timedelta(minutes=20),
            bench_version=18,
            attempt_count=1,
        )
        session.add_all([agent, ticket])
        session.add(
            InferenceRoutingPolicy(
                model=FRONTIER_ORACLE_MODEL,
                enabled=False,
                speed_weight=0.65,
                cost_weight=0.25,
                exploration_weight=0.10,
                exploration_ticket_budget=3,
                min_tool_accuracy=0.55,
                min_composite=0.15,
                min_calibration_samples=20,
                max_error_rate=0.25,
                max_timeout_rate=0.15,
                cooldown_seconds=30,
                ewma_alpha=0.20,
                updated_at=now,
            )
        )
        profile = aggregate_profile_revision(FRONTIER_ORACLE_MODEL, bench_version=18)
        # The scorer pins exactly this identity (FrontierOracleProfileRevision).
        assert profile == "openrouter-route-7186def4bbdafe7e-v1"
        session.add(
            InferenceProviderRoute(
                model=FRONTIER_ORACLE_MODEL,
                provider="openrouter",
                profile_revision=profile,
                status="discovered",
                calibration_status="shadow",
                sample_count=0,
                discovered_at=now,
            )
        )
        await session.flush()
        # A model the inference config does not allow mints nothing.
        assert (
            await ensure_inference_grant(
                session,
                ticket=ticket,
                config=contract_only,
                model=FRONTIER_ORACLE_MODEL,
            )
            is None
        )
        grant = await ensure_inference_grant(
            session, ticket=ticket, config=both, model=FRONTIER_ORACLE_MODEL
        )
        assert grant is not None
        assert grant.allowed_models == [FRONTIER_ORACLE_MODEL]
        assert grant.route_provider == "openrouter"
        assert grant.route_profile == profile
        # The lease keeps its grant: a later call without the override returns
        # the same one rather than re-minting on the contract model.
        again = await ensure_inference_grant(session, ticket=ticket, config=both)
        assert again is not None and again.grant_id == grant.grant_id
    # The oracle model carries the same pinned reasoning contract.
    assert benchmark_reasoning(FRONTIER_ORACLE_MODEL) == {
        "effort": "medium",
        "exclude": True,
    }


@pytest.mark.asyncio
async def test_finish_seed_chat_isolated_and_deliverable_on_qa_exhaustion(
    session_maker,
) -> None:
    """Python settlement mirrors Go for seed_chat on QA-exhausted grants."""
    from ditto.db.models import InferenceRequest

    now = datetime.now(UTC)
    deadline = now + timedelta(minutes=30)
    agent_id = uuid4()
    grant_id = uuid4()
    nonce = uuid4()

    async with session_maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey="miner-seed-settle",
                name="seed-settle-agent",
                sha256="a" * 64,
                status=AgentStatus.EVALUATING,
            )
        )
        await session.flush()
        session.add(
            ValidatorTicket(
                agent_id=agent_id,
                bench_version=18,
                validator_hotkey="val-seed-settle",
                slot_id="slot-0",
                status=TicketStatus.ISSUED,
                deadline=deadline,
                attempt_count=1,
            )
        )
        await session.flush()
        session.add(
            InferenceGrant(
                grant_id=grant_id,
                agent_id=agent_id,
                bench_version=18,
                validator_hotkey="val-seed-settle",
                slot_id="slot-0",
                ticket_deadline=deadline,
                status="exhausted",
                generation=1,
                allowed_models=["openai/gpt-oss-20b"],
                route_provider="openrouter",
                route_profile="openrouter-route-test",
                request_budget=8192,
                token_budget=25_000_000,
                embedding_model="thenlper/gte-base",
                embedding_profile="embedding-test-v1",
                embedding_provider="openrouter",
                embedding_dimensions=768,
                embedding_request_budget=100_000,
                embedding_token_budget=100_000_000,
                expires_at=deadline,
                usage_accounting_version=USAGE_ACCOUNTING_VERSION,
                seed_model="z-ai/glm-5.3-flash",
                seed_prompt_microusd_per_mtok=52_500,
                seed_completion_microusd_per_mtok=81_500,
                seed_cost_ceiling_microusd=500_000,
                seed_request_budget=4_096,
                seed_token_budget=20_000_000,
                seed_active_requests=1,
            )
        )
        await session.flush()
        session.add(
            InferenceRequest(
                grant_id=grant_id,
                nonce=nonce,
                generation=1,
                request_kind="seed_chat",
                model="z-ai/glm-5.3-flash",
                status="started",
                reserved_tokens=512,
                max_chargeable_tokens=2_000_000,
                started_at=now,
            )
        )

    async with session_maker() as session, session.begin():
        deliverable = await finish_inference_request(
            session,
            grant_id=grant_id,
            nonce=nonce,
            generation=1,
            status="completed",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            cost_microusd=100_000,
            usage_available=True,
            now=now + timedelta(seconds=1),
        )
        assert deliverable is True
        grant = await session.get(InferenceGrant, grant_id)
        assert grant is not None
        assert grant.seed_active_requests == 0
        assert grant.seed_prompt_tokens == 1_000_000
        assert grant.seed_completion_tokens == 1_000_000
        assert grant.seed_cost_microusd == 52_500 + 81_500
        assert grant.prompt_tokens == 0
        assert grant.completion_tokens == 0
        assert grant.embedding_tokens == 0
        assert grant.embedding_active_requests == 0
        assert grant.ledger_cost_microusd == 0
