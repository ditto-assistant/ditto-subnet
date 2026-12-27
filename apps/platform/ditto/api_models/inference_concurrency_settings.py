"""Operator-tunable admission policy for the hosted v7 inference lanes.

This board governs the hosted lanes: chat completions and embeddings through
the platform proxy, plus the dark decision-model lane (``decision_lane``),
which is off by default and carries no score.

* The chat lane's **concurrency** and **request-per-minute** limits are live
  admission controls here. RPM used to be a boot-time rail so widening
  simultaneous work would not also widen provider bursts. That split made
  8-wide overlapping ``/run`` fail closed as ``inference_lane_saturated``
  while Backroom concurrency peaks looked idle: every ticket sat on the
  240/min boot cap, the scorer waited 12 seconds, and the run died. RPM
  belongs on the same board as concurrency because both gates return the
  same 503 and the operator has to see which one bound.
* The chat lane's **request and token budgets** are here because they are
  per-lease resource allowances, not rates. See ``chat_request_budget`` and
  ``chat_token_budget`` for why each moved.
* The **local Ollama** lane (bench_version 2-6, one container per validator
  host) is not reachable from here at all. dittobench-api #93 made v7 bypass it
  (``inference_broker.go``: ``if benchVersion < 7 { acquire b.embeddingSlots }``),
  and ``DITTOBENCH_MAX_CONCURRENT_MEMORY_PHASES`` still pins it at one. Nothing
  in this module can widen it.

Why the shipped defaults are much larger than the values they replace:

The old numbers (1 / 8 / 32) were sized when v7 embeddings still ran against
that local Ollama container -- a scarce, host-local, single-tenant resource. The
embedding route is now a hosted, network-bound provider call, so per-ticket
serialisation is protecting nothing. Embeddings are roughly 63% of a v7 run's
~1,067 inference requests (671 of them), and at ``per_ticket = 1`` every one of
them is strictly serial.

The defaults below are chosen so the **validator** is the binding limit, not the
platform: dittobench-api admits 8 concurrent embeddings per run, so a per-ticket
ceiling of 12 is pure headroom that is never reached in normal operation. That
ordering is intentional. A limit that binds at the platform costs a network
round trip to discover, while the same limit enforced in the broker is a local
semaphore -- and, until the fleet carries a capacity-aware build, a platform
decline is the more expensive way to find out.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_CHAT_PER_TICKET_CONCURRENCY = 16
DEFAULT_CHAT_PER_VALIDATOR_CONCURRENCY = 48
DEFAULT_CHAT_GLOBAL_CONCURRENCY = 96
MAX_CHAT_CONCURRENCY = 512

# The shipped values. Every one of these is a raise -- there is no configuration
# of this board that reproduces the old serialised behaviour by default, because
# a knob whose default is the old value is a knob nobody turns.
DEFAULT_EMBEDDING_PER_TICKET_CONCURRENCY = 12
DEFAULT_EMBEDDING_PER_VALIDATOR_CONCURRENCY = 48
DEFAULT_EMBEDDING_GLOBAL_CONCURRENCY = 96

# Ceilings, not recommendations. The active fleet now exposes up to eight
# benchmark slots per validator and can run several validators concurrently.
# A global ceiling of 128 can therefore bind before the operator-selected
# per-ticket and per-validator hierarchy does: eight tickets at 32 chat calls
# each already express 256 concurrent calls on one validator.
#
# Keep one shared 512 ceiling across both lanes. This is large enough for two
# fully occupied eight-slot validators at 32 calls per ticket, while remaining
# a finite guard that the Platform, Go relay, Backroom, and provider transport
# all enforce identically. The live policy remains the load-shedding control;
# raising this hard ceiling alone does not widen production admission.
MAX_EMBEDDING_PER_TICKET_CONCURRENCY = 512
MAX_EMBEDDING_PER_VALIDATOR_CONCURRENCY = 512
MAX_EMBEDDING_GLOBAL_CONCURRENCY = 512

# Chat request-per-minute defaults. 240/960/2880 were sized for serial and
# 4-wide tickets. 8 overlapping ``/run`` cases start ~240 hosted chat calls
# per minute per ticket and then sit on that rail: production 2026-08-24
# showed a hard 240/grant/min ceiling (24 grant-minutes at the cap in two
# hours) while concurrency peaks stayed 9/21/46 against 32/256/512. 1920 is
# 8x the old per-ticket cap (~32 starts/s), matching the live per-ticket
# concurrency of 32 turning over once a second, with validator/global 4x/12x
# above that so the ticket rail binds first.
DEFAULT_CHAT_PER_TICKET_REQUESTS_PER_MINUTE = 1920
DEFAULT_CHAT_PER_VALIDATOR_REQUESTS_PER_MINUTE = 7680
DEFAULT_CHAT_GLOBAL_REQUESTS_PER_MINUTE = 23040
DEFAULT_EMBEDDING_PER_TICKET_REQUESTS_PER_MINUTE = 10_000
DEFAULT_EMBEDDING_PER_VALIDATOR_REQUESTS_PER_MINUTE = 40_000
DEFAULT_EMBEDDING_GLOBAL_REQUESTS_PER_MINUTE = 100_000
MAX_REQUESTS_PER_MINUTE = 100_000

# The chat request budget, sized against the observed distribution rather than
# against the round number it replaces (1024, which was never justified against
# a real run).
#
#   * a typical v7 agent spends ~1.25 chat requests per check, ~355 per run
#   * Jupiter and KOTH_v7_1 spend ~3.85 per check, ~1090 per run
#   * a run is 279-283 checks depending on the dataset
#
# 1024 sat *below* the heaviest observed strategy, so those agents exhausted
# around check 266 and had every remaining call refused -- a resource limit
# behaving as a run failure. 16384 is ~46x the median run, ~15x the heaviest
# run observed, and ~58 requests per check at 283 checks. It doubles the 8192
# operating cap after 4-wide case concurrency made per-ticket chat volume grow.
DEFAULT_CHAT_REQUEST_BUDGET = 16384

# The ceiling is 2x the default, not unbounded. The request budget is not the
# only thing bounding a grant's spend -- ``chat_token_budget`` is the other, and
# the two are now deliberately sized so that neither is vestigial (see below).
# Keeping a finite request ceiling matters regardless: it is the bound that
# survives a pathological loop of tiny requests, which the token budget would
# absorb slowly and the concurrency board would not catch at all.
MAX_CHAT_REQUEST_BUDGET = 32768

# The chat *token* budget, which is what actually ended the runs #473 set out to
# save. #473 raised the request budget to 8192 and the same agents kept failing,
# because the request count was never the binding allowance:
#
#   * 1009 consecutive chat declines on one lease, every one of them the
#     unnamed 4100 -- never 4102 ("spent its request budget"), never 4101
#     ("revoked") -- with 1h21m still on the lease
#   * 1009 chat declines and *zero* embedding declines on the same grant, and
#     the token budget is the only per-lane quantity in the system (chat 4M vs
#     ``embedding_token_budget`` 1B)
#
# Sizing, and why this number is larger than it first looks. The old 4,000,000
# was never four million *real* tokens. Admission reserves ``max_tokens +
# len(body)`` and byte length is roughly 4x the token count of the same JSON, so
# a 4M allowance permitted only ~1M tokens an agent could actually spend. The
# reservation is honest as of the companion change, so this number is now a
# true token count and the two effects multiply.
#
# Against observed usage:
#
#   * a v7 run's chat traffic measures ~2,300 tokens per call (the calibration
#     fleet's own accounting: 92% prompt, 8% completion)
#   * the heaviest observed strategies (Jupiter, KOTH_v7_1) spend ~1090 calls,
#     so ~2.7-3.8M real tokens for a complete run
#
# 25,000,000 is therefore ~7x the heaviest run observed -- deliberately the same
# safety factor #473 chose on the request axis (8192 vs ~1090). The two
# allowances cross over at ~3,050 tokens a call: below that the request budget
# binds first, above it the token budget does. That crossover sits right at the
# observed median, which is the point -- at the old pairing (4M / 8192) the
# crossover was 488 tokens a call, so the token budget bound *everything* and
# the request budget was decoration.
DEFAULT_CHAT_TOKEN_BUDGET = 25_000_000

# Production v12 runs have exhausted a 75M grant around 58% of the dataset
# (Crown-v12-Final: 205/351 checks, ~128M projected for a full run). 150M is
# the intended operating cap for those heavy-context strategies. Keep a finite
# hard stop above that so the request budget, lease deadline, and this ceiling
# remain independent runaway guards. This is also the bound ``check_config``
# enforces at boot -- imported there rather than repeated, so a revision this
# board accepts can never be a value the next restart rejects.
MAX_CHAT_TOKEN_BUDGET = 200_000_000

# The per-run cost ceiling (#3271), in ledger micro-USD: receipted units times
# the list prices stamped on the grant, summed over every lane. ``None`` means
# no ceiling. The hard bound is $1,000 per run -- two orders of magnitude above
# a 200M-token chat run at today's list prices -- so a typo cannot disarm the
# guard by accident while the operator still sizes the live value from the
# ledger-cost distribution.
MAX_RUN_COST_CEILING_MICROUSD = 1_000_000_000
COST_CEILING_MODES = ("off", "shadow", "enforce")
CostCeilingMode = Literal["off", "shadow", "enforce"]
# Fields added after the whole-object board shipped. A pre-upgrade Backroom
# may omit them; the write endpoint preserves their current values instead of
# resetting them to the defaults.
ADDITIVE_SETTINGS_FIELDS = frozenset(
    (
        "benchmark_runtime",
        "decision_lane",
        "seed_lane",
        "scored_provider_routing",
        "danilabs_percent",
        "run_cost_ceiling_microusd",
        "cost_ceiling_mode",
        "case_cost_report_microusd",
    )
)
# The additive fields the cost-ceiling rules read.
ADDITIVE_COST_CEILING_FIELDS = frozenset(
    ("run_cost_ceiling_microusd", "cost_ceiling_mode", "case_cost_report_microusd")
)

DEFAULT_BENCHMARK_CASE_CONCURRENCY = 4
MAX_BENCHMARK_CASE_CONCURRENCY = 64
DEFAULT_RELAY_DELAY_FINGERPRINT_MIN_MS = 25
DEFAULT_RELAY_DELAY_FINGERPRINT_MAX_MS = 250
MAX_RELAY_DELAY_FINGERPRINT_MS = 5_000
# The harness memory cap every validator applies, issued on the lease so one
# host's DITTOBENCH_SANDBOX_MEMORY_LIMIT can no longer decide whether an agent
# scores. 6 GiB clears the v13 retrieval agents that were OOM-killed at the
# historical 3 GiB host default on two validators and scored on a third.
DEFAULT_SANDBOX_MEMORY_LIMIT_MIB = 6_144
MIN_SANDBOX_MEMORY_LIMIT_MIB = 512
MAX_SANDBOX_MEMORY_LIMIT_MIB = 32_768
# SN-500 step 2: the P95 harness-memory factor. Below the free allowance a run
# keeps its full composite; above it the factor falls linearly to the floor at
# the run's own cap. Shadow by default: recorded, never applied.
DEFAULT_MEMORY_FACTOR_FREE_MIB = 512
DEFAULT_MEMORY_FACTOR_FLOOR_BPS = 9_000
MIN_MEMORY_FACTOR_FLOOR_BPS = 5_000


class BenchmarkRuntimeSettings(BaseModel):
    """Per-ticket v10 execution controls delivered to capable validators.

    These defaults overlap four /run calls per ticket. Relay delay fingerprinting
    stays off. The object is additive on both the settings JSON and validator
    job wire. Backroom can raise case_concurrency up to 64 and sets the harness
    memory cap every validator applies (sandbox_memory_limit_mib).
    """

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    case_concurrency: Annotated[int, Field(ge=1, le=MAX_BENCHMARK_CASE_CONCURRENCY)] = (
        DEFAULT_BENCHMARK_CASE_CONCURRENCY
    )
    relay_delay_fingerprint_mode: Literal["off", "shadow"] = "off"
    relay_delay_fingerprint_min_ms: Annotated[
        int, Field(ge=0, le=MAX_RELAY_DELAY_FINGERPRINT_MS)
    ] = DEFAULT_RELAY_DELAY_FINGERPRINT_MIN_MS
    relay_delay_fingerprint_max_ms: Annotated[
        int, Field(ge=0, le=MAX_RELAY_DELAY_FINGERPRINT_MS)
    ] = DEFAULT_RELAY_DELAY_FINGERPRINT_MAX_MS
    sandbox_memory_limit_mib: Annotated[
        int,
        Field(ge=MIN_SANDBOX_MEMORY_LIMIT_MIB, le=MAX_SANDBOX_MEMORY_LIMIT_MIB),
    ] = DEFAULT_SANDBOX_MEMORY_LIMIT_MIB
    # SN-500 step 2. ``shadow`` records details.memory_factor on every v16+
    # score without touching the composite; ``enforce`` multiplies the factor
    # into the composite gate; ``off`` records nothing. Flip only at a season
    # boundary, and only once the fleet runs a release that reads it: a lease
    # stamps the posture, so one quorum never mixes postures.
    memory_factor_posture: Literal["off", "shadow", "enforce"] = "shadow"
    memory_factor_free_mib: Annotated[
        int, Field(ge=0, le=MAX_SANDBOX_MEMORY_LIMIT_MIB)
    ] = DEFAULT_MEMORY_FACTOR_FREE_MIB
    memory_factor_floor_bps: Annotated[
        int, Field(ge=MIN_MEMORY_FACTOR_FLOOR_BPS, le=10_000)
    ] = DEFAULT_MEMORY_FACTOR_FLOOR_BPS

    @model_validator(mode="after")
    def _delay_range_is_ordered(self) -> BenchmarkRuntimeSettings:
        if self.relay_delay_fingerprint_min_ms > self.relay_delay_fingerprint_max_ms:
            raise ValueError(
                "relay_delay_fingerprint_min_ms may not exceed "
                "relay_delay_fingerprint_max_ms"
            )
        return self


# Decision lane: TypeSafe Jev served by OpenRouter's System One endpoint
# (``typesafe/jev-1.14``, ``typesafe/jev-1.13``). Jev lists $0.042 per million
# input tokens and does not bill output, so the stamped price is micro-USD per
# million input tokens: 42_000. The walls are sized so a
# run cannot spend more than ~$1 on decisions at that price before the token
# wall binds, and the request wall survives a loop of tiny calls.
DEFAULT_DECISION_INPUT_MICROUSD_PER_MTOK = 42_000
MAX_DECISION_INPUT_MICROUSD_PER_MTOK = 100_000_000
DEFAULT_DECISION_REQUEST_BUDGET = 4_096
MAX_DECISION_REQUEST_BUDGET = 32_768
DEFAULT_DECISION_TOKEN_BUDGET = 25_000_000
MAX_DECISION_TOKEN_BUDGET = 200_000_000
DEFAULT_DECISION_PER_TICKET_CONCURRENCY = 8
DEFAULT_DECISION_PER_VALIDATOR_CONCURRENCY = 32
DEFAULT_DECISION_GLOBAL_CONCURRENCY = 64
MAX_DECISION_CONCURRENCY = 512
DEFAULT_DECISION_PER_TICKET_REQUESTS_PER_MINUTE = 600
DEFAULT_DECISION_PER_VALIDATOR_REQUESTS_PER_MINUTE = 2_400
DEFAULT_DECISION_GLOBAL_REQUESTS_PER_MINUTE = 6_000
DECISION_MODEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$"


class DecisionLaneSettings(BaseModel):
    """The operator knob for the dark decision-model lane. Off by default.

    ``enabled`` and ``model`` are read at grant mint: a grant minted while the
    lane is off carries no decision model and zero walls, which is the
    pre-lane grant exactly. ``model`` is ONE pinned OpenRouter model version
    chosen by the operator, e.g. ``typesafe/jev-1.14`` (there is no miner
    allow-list, and a floating ``-latest`` alias is refused); the relay sends
    it upstream and treats a different served version as an infrastructure
    failure. How a harness uses the lane is unrestricted: the controls are the
    pin, metering, the walls and this switch.

    The price and walls are stamped onto the grant at mint, so a later revision
    never changes a live lease. Concurrency and requests-per-minute are live
    admission rails, like the chat and embedding ones. ``enabled`` is also a
    live kill switch at the relay: turning it off refuses new decision calls
    fleet-wide within the settings refresh interval.

    This lane carries no score. Scored use folds into bench v15.
    """

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    enabled: bool = False
    model: Annotated[str, Field(pattern=DECISION_MODEL_PATTERN)] | None = None
    input_microusd_per_mtok: Annotated[
        int, Field(ge=0, le=MAX_DECISION_INPUT_MICROUSD_PER_MTOK)
    ] = DEFAULT_DECISION_INPUT_MICROUSD_PER_MTOK
    request_budget: Annotated[int, Field(ge=1, le=MAX_DECISION_REQUEST_BUDGET)] = (
        DEFAULT_DECISION_REQUEST_BUDGET
    )
    token_budget: Annotated[int, Field(ge=1, le=MAX_DECISION_TOKEN_BUDGET)] = (
        DEFAULT_DECISION_TOKEN_BUDGET
    )
    per_ticket_concurrency: Annotated[int, Field(ge=1, le=MAX_DECISION_CONCURRENCY)] = (
        DEFAULT_DECISION_PER_TICKET_CONCURRENCY
    )
    per_validator_concurrency: Annotated[
        int, Field(ge=1, le=MAX_DECISION_CONCURRENCY)
    ] = DEFAULT_DECISION_PER_VALIDATOR_CONCURRENCY
    global_concurrency: Annotated[int, Field(ge=1, le=MAX_DECISION_CONCURRENCY)] = (
        DEFAULT_DECISION_GLOBAL_CONCURRENCY
    )
    per_ticket_requests_per_minute: Annotated[
        int, Field(ge=1, le=MAX_REQUESTS_PER_MINUTE)
    ] = DEFAULT_DECISION_PER_TICKET_REQUESTS_PER_MINUTE
    per_validator_requests_per_minute: Annotated[
        int, Field(ge=1, le=MAX_REQUESTS_PER_MINUTE)
    ] = DEFAULT_DECISION_PER_VALIDATOR_REQUESTS_PER_MINUTE
    global_requests_per_minute: Annotated[
        int, Field(ge=1, le=MAX_REQUESTS_PER_MINUTE)
    ] = DEFAULT_DECISION_GLOBAL_REQUESTS_PER_MINUTE

    @model_validator(mode="after")
    def _coherent(self) -> DecisionLaneSettings:
        if self.enabled and self.model is None:
            raise ValueError("an enabled decision lane must pin a model version")
        if self.model is not None and self.model.endswith("latest"):
            raise ValueError(
                "pin an exact decision model version (e.g. typesafe/jev-1.14), "
                "never a floating -latest alias"
            )
        if not (
            self.per_ticket_concurrency
            <= self.per_validator_concurrency
            <= self.global_concurrency
        ):
            raise ValueError(
                "decision concurrency must satisfy per_ticket <= per_validator "
                "<= global"
            )
        if not (
            self.per_ticket_requests_per_minute
            <= self.per_validator_requests_per_minute
            <= self.global_requests_per_minute
        ):
            raise ValueError(
                "decision requests-per-minute must satisfy per_ticket <= "
                "per_validator <= global"
            )
        return self


# Dedicated seeding-phase chat lane (SN-508). Gives harnesses a stronger pinned
# model (z-ai/glm-5.3-flash) exclusively during POST /seed waves under its own
# hard dollar cap ($0.50/run), token wall (20M), request wall (4,096), and
# concurrency rails (16/ticket), while keeping live QA locked to gpt-oss-20b
# with untouched priced-cost-v2 and run-budget-v1 limits.
DEFAULT_SEED_MODEL = "z-ai/glm-5.3-flash"
DEFAULT_SEED_PROMPT_MICROUSD_PER_MTOK = 52_500
DEFAULT_SEED_COMPLETION_MICROUSD_PER_MTOK = 81_500
MAX_SEED_PRICE_MICROUSD_PER_MTOK = 100_000_000
DEFAULT_SEED_COST_CEILING_MICROUSD = 500_000
MAX_SEED_COST_CEILING_MICROUSD = 10_000_000
MAX_SEED_DAILY_CAP_MICROUSD = 1_000_000_000
SeedBillingMode = Literal["platform", "miner_ditto_balance"]
DEFAULT_SEED_BILLING_MODE: SeedBillingMode = "platform"
DEFAULT_SEED_REQUEST_BUDGET = 4_096
MAX_SEED_REQUEST_BUDGET = 32_768
DEFAULT_SEED_TOKEN_BUDGET = 20_000_000
MAX_SEED_TOKEN_BUDGET = 200_000_000
DEFAULT_SEED_PER_TICKET_CONCURRENCY = 16
DEFAULT_SEED_PER_VALIDATOR_CONCURRENCY = 64
DEFAULT_SEED_GLOBAL_CONCURRENCY = 256
MAX_SEED_CONCURRENCY = 512
DEFAULT_SEED_PER_TICKET_REQUESTS_PER_MINUTE = 960
DEFAULT_SEED_PER_VALIDATOR_REQUESTS_PER_MINUTE = 3_840
DEFAULT_SEED_GLOBAL_REQUESTS_PER_MINUTE = 15_360


class SeedLaneSettings(BaseModel):
    """Operator policy for the dedicated ``POST /seed`` inference lane (SN-508).

    ``enabled``, ``model``, prices, cost ceiling, and token/request walls are
    stamped onto each new ``bench_version >= 18`` grant at mint. Concurrency,
    RPM, and the ``enabled`` kill-switch are live admission rails at the relay.
    """

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    enabled: bool = True
    billing_mode: SeedBillingMode = DEFAULT_SEED_BILLING_MODE
    model: Annotated[str, Field(pattern=DECISION_MODEL_PATTERN)] | None = (
        DEFAULT_SEED_MODEL
    )
    prompt_microusd_per_mtok: Annotated[
        int, Field(ge=0, le=MAX_SEED_PRICE_MICROUSD_PER_MTOK)
    ] = DEFAULT_SEED_PROMPT_MICROUSD_PER_MTOK
    completion_microusd_per_mtok: Annotated[
        int, Field(ge=0, le=MAX_SEED_PRICE_MICROUSD_PER_MTOK)
    ] = DEFAULT_SEED_COMPLETION_MICROUSD_PER_MTOK
    cost_ceiling_microusd: Annotated[
        int, Field(ge=1, le=MAX_SEED_COST_CEILING_MICROUSD)
    ] = DEFAULT_SEED_COST_CEILING_MICROUSD
    request_budget: Annotated[int, Field(ge=1, le=MAX_SEED_REQUEST_BUDGET)] = (
        DEFAULT_SEED_REQUEST_BUDGET
    )
    token_budget: Annotated[int, Field(ge=1, le=MAX_SEED_TOKEN_BUDGET)] = (
        DEFAULT_SEED_TOKEN_BUDGET
    )
    per_ticket_concurrency: Annotated[int, Field(ge=1, le=MAX_SEED_CONCURRENCY)] = (
        DEFAULT_SEED_PER_TICKET_CONCURRENCY
    )
    per_validator_concurrency: Annotated[int, Field(ge=1, le=MAX_SEED_CONCURRENCY)] = (
        DEFAULT_SEED_PER_VALIDATOR_CONCURRENCY
    )
    global_concurrency: Annotated[int, Field(ge=1, le=MAX_SEED_CONCURRENCY)] = (
        DEFAULT_SEED_GLOBAL_CONCURRENCY
    )
    per_ticket_requests_per_minute: Annotated[
        int, Field(ge=1, le=MAX_REQUESTS_PER_MINUTE)
    ] = DEFAULT_SEED_PER_TICKET_REQUESTS_PER_MINUTE
    per_validator_requests_per_minute: Annotated[
        int, Field(ge=1, le=MAX_REQUESTS_PER_MINUTE)
    ] = DEFAULT_SEED_PER_VALIDATOR_REQUESTS_PER_MINUTE
    global_requests_per_minute: Annotated[
        int, Field(ge=1, le=MAX_REQUESTS_PER_MINUTE)
    ] = DEFAULT_SEED_GLOBAL_REQUESTS_PER_MINUTE

    @model_validator(mode="after")
    def _coherent(self) -> SeedLaneSettings:
        if self.enabled and self.model is None:
            raise ValueError("an enabled seed lane must pin a model version")
        if (
            self.enabled
            and self.prompt_microusd_per_mtok == 0
            and self.completion_microusd_per_mtok == 0
        ):
            raise ValueError(
                "an enabled seed lane must stamp a positive prompt or completion price"
            )
        if self.model is not None and self.model.endswith("latest"):
            raise ValueError(
                "pin an exact seed model version (e.g. z-ai/glm-5.3-flash), "
                "never a floating -latest alias"
            )
        if not (
            self.per_ticket_concurrency
            <= self.per_validator_concurrency
            <= self.global_concurrency
        ):
            raise ValueError(
                "seed concurrency must satisfy per_ticket <= per_validator <= global"
            )
        if not (
            self.per_ticket_requests_per_minute
            <= self.per_validator_requests_per_minute
            <= self.global_requests_per_minute
        ):
            raise ValueError(
                "seed requests-per-minute must satisfy per_ticket <= "
                "per_validator <= global"
            )
        return self


ScoredProviderRouting = Literal[
    "throughput", "bf16_price_order_canary", "bf16_price_order"
]


class InferenceConcurrencySettings(BaseModel):
    """The whole hosted-inference admission policy, stored as one object.

    Chat and embedding each have a strict hierarchy: one ticket may not exceed
    its validator's allowance, and no validator may exceed the fleet's.

    ``chat_request_budget`` and ``chat_token_budget`` stand apart from the
    concurrency controls. Neither is a rate and neither is enforced fleet-wide
    at admission -- each is *stamped onto a grant when the grant is minted* and
    thereafter read from the grant's own row. That is deliberate, and it is
    what makes both fields safe to sit on a live board: a revision changes what
    the **next** lease is issued, never what a running lease is already spending
    against. An operator cannot exhaust a run in flight by lowering either
    number, which is exactly the hazard that forced the embedding limits to grow a
    capacity-decline path.
    """

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    chat_request_budget: Annotated[int, Field(ge=1, le=MAX_CHAT_REQUEST_BUDGET)] = (
        DEFAULT_CHAT_REQUEST_BUDGET
    )
    """Chat completions one scoring ticket's grant may spend, in total.

    Raising this is the lever for "let a heavier strategy finish"; lowering it is
    the lever for "stop paying for a runaway". Neither takes effect on a lease
    that has already been minted -- see the class docstring.
    """

    chat_token_budget: Annotated[int, Field(ge=1, le=MAX_CHAT_TOKEN_BUDGET)] = (
        DEFAULT_CHAT_TOKEN_BUDGET
    )
    """Chat tokens (prompt + completion) one scoring ticket's grant may spend.

    The other half of "let a heavier strategy finish", and empirically the half
    that was actually binding: raising ``chat_request_budget`` alone left the
    heaviest agents failing in exactly the same place, because they were running
    out of tokens rather than out of calls.

    This is the number to move when a legitimate strategy stuffs large contexts.
    Note that it is a *cap*, not a spend: an agent is charged what it consumes,
    so raising the ceiling changes only which runs are permitted to finish.
    """

    chat_per_ticket_concurrency: Annotated[
        int, Field(ge=1, le=MAX_CHAT_CONCURRENCY)
    ] = DEFAULT_CHAT_PER_TICKET_CONCURRENCY
    """Concurrent hosted chat requests one scoring ticket may hold."""

    chat_per_validator_concurrency: Annotated[
        int, Field(ge=1, le=MAX_CHAT_CONCURRENCY)
    ] = DEFAULT_CHAT_PER_VALIDATOR_CONCURRENCY
    """Concurrent hosted chat requests summed over one validator's grants."""

    chat_global_concurrency: Annotated[int, Field(ge=1, le=MAX_CHAT_CONCURRENCY)] = (
        DEFAULT_CHAT_GLOBAL_CONCURRENCY
    )
    """Concurrent hosted chat requests across the fleet."""

    embedding_per_ticket_concurrency: Annotated[
        int, Field(ge=1, le=MAX_EMBEDDING_PER_TICKET_CONCURRENCY)
    ] = DEFAULT_EMBEDDING_PER_TICKET_CONCURRENCY
    """Concurrent hosted embedding requests one scoring ticket's grant may hold.

    This is the number the old ``1`` lived at, and the one an operator will
    actually turn. Lowering it is the emergency brake: it takes effect on the
    next admission fleet-wide, with no release and no restart.
    """

    embedding_per_validator_concurrency: Annotated[
        int, Field(ge=1, le=MAX_EMBEDDING_PER_VALIDATOR_CONCURRENCY)
    ] = DEFAULT_EMBEDDING_PER_VALIDATOR_CONCURRENCY
    """Concurrent hosted embedding requests summed over one validator's grants.

    Sized as four slots at the per-ticket allowance, which is the wire contract's
    practical ceiling on concurrent benchmark slots per host.
    """

    embedding_global_concurrency: Annotated[
        int, Field(ge=1, le=MAX_EMBEDDING_GLOBAL_CONCURRENCY)
    ] = DEFAULT_EMBEDDING_GLOBAL_CONCURRENCY
    """Concurrent hosted embedding requests across the whole fleet.

    The one number to move cautiously. It is enforced by a **cross-grant**
    aggregate over every in-flight request, so unlike the per-ticket limit it
    is best-effort under a simultaneous burst: concurrent admissions can
    overshoot it by at most the number of racers. Size it as a load-shedding
    backstop with headroom, not as an exact valve.
    """

    chat_per_ticket_requests_per_minute: Annotated[
        int, Field(ge=1, le=MAX_REQUESTS_PER_MINUTE)
    ] = DEFAULT_CHAT_PER_TICKET_REQUESTS_PER_MINUTE
    """Hosted chat starts one scoring ticket may begin in any rolling minute.

    This is the rail that actually bound 8-wide v11 runs. Admission answers
    it with the same 503 / 4103 as a full concurrency lane, so a scorer that
    cannot wait out the 60s window reports ``inference_lane_saturated`` even
    when in-flight chat is far under the concurrency caps. Live, not stamped.
    """

    chat_per_validator_requests_per_minute: Annotated[
        int, Field(ge=1, le=MAX_REQUESTS_PER_MINUTE)
    ] = DEFAULT_CHAT_PER_VALIDATOR_REQUESTS_PER_MINUTE
    """Hosted chat starts summed over one validator's grants per rolling minute."""

    chat_global_requests_per_minute: Annotated[
        int, Field(ge=1, le=MAX_REQUESTS_PER_MINUTE)
    ] = DEFAULT_CHAT_GLOBAL_REQUESTS_PER_MINUTE
    """Hosted chat starts across the fleet per rolling minute."""

    embedding_per_ticket_requests_per_minute: Annotated[
        int, Field(ge=1, le=MAX_REQUESTS_PER_MINUTE)
    ] = DEFAULT_EMBEDDING_PER_TICKET_REQUESTS_PER_MINUTE
    """Hosted embedding starts one scoring ticket may begin in any rolling minute."""

    embedding_per_validator_requests_per_minute: Annotated[
        int, Field(ge=1, le=MAX_REQUESTS_PER_MINUTE)
    ] = DEFAULT_EMBEDDING_PER_VALIDATOR_REQUESTS_PER_MINUTE
    """Hosted embedding starts summed over one validator's grants per rolling minute."""

    embedding_global_requests_per_minute: Annotated[
        int, Field(ge=1, le=MAX_REQUESTS_PER_MINUTE)
    ] = DEFAULT_EMBEDDING_GLOBAL_REQUESTS_PER_MINUTE
    """Hosted embedding starts across the fleet per rolling minute."""

    benchmark_runtime: BenchmarkRuntimeSettings = Field(
        default_factory=BenchmarkRuntimeSettings
    )
    """Safe, lease-stamped v10 case scheduling and delay-observation policy."""

    decision_lane: DecisionLaneSettings = Field(default_factory=DecisionLaneSettings)
    """The dark decision-model lane: pin, price, walls and rails. Off by default."""
    seed_lane: SeedLaneSettings = Field(default_factory=SeedLaneSettings)
    """Dedicated POST /seed chat lane: pin, price, $0.50 cap and rails (SN-508)."""
    run_cost_ceiling_microusd: (
        Annotated[int, Field(ge=1, le=MAX_RUN_COST_CEILING_MICROUSD)] | None
    ) = None
    """Ledger cost, in micro-USD, one scoring run's grant may settle (#3271).

    Ledger cost is receipted units times the list prices stamped on the grant
    at mint -- chat prompt/completion and embedding alike -- never the
    provider bill, so routing and aggregator cost reports cannot move it.
    ``None`` means no ceiling. Stamped onto the grant at mint like the chat
    budgets, so a revision changes only the next lease.
    """

    cost_ceiling_mode: CostCeilingMode = "off"
    """``off`` (default): no admission effect. ``shadow``: admit, but count
    every admission ``enforce`` would decline on the grant and in metrics.
    ``enforce``: the first admission after settled ledger cost reaches the
    ceiling is declined with 4110 and the grant is exhausted on both lanes.

    Rollout order: ship the 4110-aware scorer first (#3272), run ``shadow``
    until the validator fleet runs it, then ``enforce``. An old broker treats
    an unknown 4110 as platform fault and re-leases the run indefinitely.
    """

    case_cost_report_microusd: (
        Annotated[int, Field(ge=1, le=MAX_RUN_COST_CEILING_MICROUSD)] | None
    ) = None
    """Report-only per-case ledger-cost threshold. Never an admission input:
    case attribution is an advisory claim from the scorer."""

    scored_provider_routing: ScoredProviderRouting = "throughput"
    """OpenRouter provider preference for the aggregate scored chat route.

    ``throughput`` is the historical route: OpenRouter sorts every eligible ZDR
    provider (CoreWeave excluded) by throughput, which lands most traffic on
    Bedrock. ``bf16_price_order`` sends an explicit order -- DeepInfra bf16,
    then Bedrock, Groq and DekaLLM bf16 -- with ``only`` pinning that set,
    fallbacks on, ZDR and ``data_collection: deny`` unchanged.
    ``bf16_price_order_canary`` applies the price order to ``benchmark_canary``
    tickets only. The model, reasoning contract and route profile identity do
    not change, so no calibration or validator release is involved. Live
    within the relay's five-second refresh; set ``throughput`` to revert.
    """

    danilabs_percent: Annotated[int, Field(ge=0, le=100, strict=True)] = 0
    """Percentage of eligible GPT-OSS chat requests selected for the DaniLabs trial.

    Zero disables selection. The relay also requires a server-side credential and
    an unexpired free-trial deadline; ineligible requests use OpenRouter.
    """

    def _cost_ceiling_holds(self) -> None:
        if self.cost_ceiling_mode != "off" and self.run_cost_ceiling_microusd is None:
            raise ValueError(
                f"cost_ceiling_mode {self.cost_ceiling_mode!r} needs "
                "run_cost_ceiling_microusd: a mode with no ceiling would read "
                "as protected while bounding nothing"
            )
        if (
            self.case_cost_report_microusd is not None
            and self.run_cost_ceiling_microusd is not None
            and self.case_cost_report_microusd > self.run_cost_ceiling_microusd
        ):
            raise ValueError(
                "case_cost_report_microusd "
                f"({self.case_cost_report_microusd}) may not exceed "
                f"run_cost_ceiling_microusd ({self.run_cost_ceiling_microusd})"
            )

    @model_validator(mode="after")
    def _hierarchy_holds(self) -> InferenceConcurrencySettings:
        self._cost_ceiling_holds()
        if self.chat_per_ticket_concurrency > self.chat_per_validator_concurrency:
            raise ValueError(
                "chat_per_ticket_concurrency "
                f"({self.chat_per_ticket_concurrency}) may not exceed "
                "chat_per_validator_concurrency "
                f"({self.chat_per_validator_concurrency})"
            )
        if self.chat_per_validator_concurrency > self.chat_global_concurrency:
            raise ValueError(
                "chat_per_validator_concurrency "
                f"({self.chat_per_validator_concurrency}) may not exceed "
                f"chat_global_concurrency ({self.chat_global_concurrency})"
            )
        if (
            self.embedding_per_ticket_concurrency
            > self.embedding_per_validator_concurrency
        ):
            raise ValueError(
                "embedding_per_ticket_concurrency "
                f"({self.embedding_per_ticket_concurrency}) may not exceed "
                "embedding_per_validator_concurrency "
                f"({self.embedding_per_validator_concurrency}): a ticket cannot "
                "be allowed more concurrency than the validator hosting it"
            )
        if self.embedding_per_validator_concurrency > self.embedding_global_concurrency:
            raise ValueError(
                "embedding_per_validator_concurrency "
                f"({self.embedding_per_validator_concurrency}) may not exceed "
                f"embedding_global_concurrency ({self.embedding_global_concurrency}): "
                "a single validator cannot be allowed more concurrency than the fleet"
            )
        if (
            self.chat_per_ticket_requests_per_minute
            > self.chat_per_validator_requests_per_minute
        ):
            raise ValueError(
                "chat_per_ticket_requests_per_minute "
                f"({self.chat_per_ticket_requests_per_minute}) may not exceed "
                "chat_per_validator_requests_per_minute "
                f"({self.chat_per_validator_requests_per_minute})"
            )
        if (
            self.chat_per_validator_requests_per_minute
            > self.chat_global_requests_per_minute
        ):
            raise ValueError(
                "chat_per_validator_requests_per_minute "
                f"({self.chat_per_validator_requests_per_minute}) may not exceed "
                "chat_global_requests_per_minute "
                f"({self.chat_global_requests_per_minute})"
            )
        if (
            self.embedding_per_ticket_requests_per_minute
            > self.embedding_per_validator_requests_per_minute
        ):
            raise ValueError(
                "embedding_per_ticket_requests_per_minute "
                f"({self.embedding_per_ticket_requests_per_minute}) may not exceed "
                "embedding_per_validator_requests_per_minute "
                f"({self.embedding_per_validator_requests_per_minute})"
            )
        if (
            self.embedding_per_validator_requests_per_minute
            > self.embedding_global_requests_per_minute
        ):
            raise ValueError(
                "embedding_per_validator_requests_per_minute "
                f"({self.embedding_per_validator_requests_per_minute}) may not exceed "
                "embedding_global_requests_per_minute "
                f"({self.embedding_global_requests_per_minute})"
            )
        return self


class InferenceConcurrencySettingsWrite(InferenceConcurrencySettings):
    """The settings body of a write, which may omit ``ADDITIVE_SETTINGS_FIELDS``.

    The cost-ceiling rules read additive fields. When a write omits one, the
    endpoint overlays its current value and re-validates the merged policy as
    a plain :class:`InferenceConcurrencySettings`, so the rule is judged there
    rather than against a default the caller never sent. Every other rule, and
    every rule over fields the write did send, still runs here.
    """

    def _cost_ceiling_holds(self) -> None:
        if ADDITIVE_COST_CEILING_FIELDS.issubset(self.model_fields_set):
            super()._cost_ceiling_holds()


class InferenceConcurrencySettingsRevision(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    revision: int
    parent_revision: int
    scope: str
    settings: InferenceConcurrencySettings
    reason: str
    actor: str
    created_at: datetime
    checksum: str


class EffectiveInferenceConcurrencySettings(BaseModel):
    """What the admission path is enforcing right now, and where it came from."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    revision: int
    scope: str
    settings: InferenceConcurrencySettings
    checksum: str
    source: str
    """``"revision"`` when an operator revision governs, ``"default"`` otherwise."""


class AdminInferenceConcurrencySettingsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)

    scope: str = "*"
    expected_revision: Annotated[int, Field(ge=0)]
    settings: InferenceConcurrencySettingsWrite
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str

    @model_validator(mode="after")
    def _require_complete_policy(self) -> AdminInferenceConcurrencySettingsRequest:
        """Reject a partial policy on a whole-object store.

        Every field has a default, which is what makes an empty board behave
        like the shipped configuration. On a *write* that is a footgun: a
        revision stores the whole policy, so sending only
        ``{"embedding_global_concurrency": 512}`` would silently reset the two
        limits below it to their defaults while the operator believed they
        changed one number. ``expected_revision`` cannot catch that -- they hold
        the current revision, they just under-specified the body.
        """
        # ``benchmark_runtime``, ``decision_lane``, the provider-routing fields
        # and the cost-ceiling fields
        # were added after this whole-object board shipped. A pre-upgrade
        # Backroom may omit only those additive fields; the endpoint preserves
        # their current values instead of resetting them.
        missing = sorted(
            set(InferenceConcurrencySettings.model_fields)
            - ADDITIVE_SETTINGS_FIELDS
            - self.settings.model_fields_set
        )
        if missing:
            raise ValueError(
                "an inference concurrency revision stores the WHOLE policy, so "
                f"every field must be sent explicitly; missing {missing}. Read "
                "GET /admin/inference-concurrency-settings, change the fields "
                "you want, and send back the complete object."
            )
        return self


class AdminInferenceConcurrencySettingsResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    current: list[InferenceConcurrencySettingsRevision]
    history: list[InferenceConcurrencySettingsRevision]
    default: InferenceConcurrencySettings
    effective: EffectiveInferenceConcurrencySettings
