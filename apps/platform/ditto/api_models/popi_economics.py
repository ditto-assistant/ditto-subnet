"""Pydantic wire models for SN118 PoPI unit economics and fixed infra cost schedules."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ditto.api_models.inference_costs import InferenceGrantCostGroup
from ditto.api_models.popi import PopiMode

INFRA_COST_CONFIRMATION: Final = "APPLY INFRA COSTS"
_INFRA_KEY_PATTERN: Final = r"^[a-z0-9][a-z0-9_-]{0,63}$"

PopiEconomicsWindow = Literal[
    "since_popi_enforce",
    "7h",
    "24h",
    "7d",
    "30d",
    "custom",
]
TaoUsdSource = Literal["operator_override", "live_spot", "unavailable"]
InfraCostCategory = Literal[
    "platform",
    "inference_relay",
    "screener",
    "validator",
    "challenge_scorer",
    "cathedral",
    "storage",
    "database",
    "other",
]


class InfraCostItem(BaseModel):
    """One recurring monthly fixed infrastructure line item."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    key: Annotated[str, Field(pattern=_INFRA_KEY_PATTERN, max_length=64)]
    label: Annotated[str, Field(min_length=1, max_length=120)]
    category: InfraCostCategory = "other"
    monthly_usd_micros: Annotated[int, Field(ge=0, le=1_000_000_000_000)]
    notes: Annotated[str | None, Field(default=None, max_length=500)] = None
    active: bool = True


class Sn118InfraCostRevisionRow(BaseModel):
    """Audit history row for ``sn118_infra_cost_revisions``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    revision: int
    parent_revision: int
    configured: bool
    monthly_total_usd_micros: int
    item_count: int
    reason: str
    actor: str
    created_at: datetime


class Sn118InfraCostScheduleView(BaseModel):
    """Current CAS-versioned fixed infrastructure cost schedule."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    revision: int = 0
    configured: bool = False
    monthly_total_usd_micros: int = 0
    items: list[InfraCostItem] = Field(default_factory=list)
    updated_by: str | None = None
    updated_at: datetime | None = None
    confirmation_hint: str = INFRA_COST_CONFIRMATION
    recent_revisions: list[Sn118InfraCostRevisionRow] = Field(default_factory=list)


class Sn118InfraCostUpdateRequest(BaseModel):
    """CAS-guarded update request for ``PUT /api/v1/admin/popi/infra-costs``."""

    model_config = ConfigDict(extra="ignore")

    expected_revision: Annotated[int, Field(ge=0)]
    items: Annotated[list[InfraCostItem], Field(max_length=100)]
    configured: bool = True
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=128)]

    @model_validator(mode="after")
    def _unique_item_keys(self) -> Sn118InfraCostUpdateRequest:
        seen: set[str] = set()
        for item in self.items:
            if item.key in seen:
                raise ValueError(f"duplicate infra cost item key: {item.key!r}")
            seen.add(item.key)
        return self


class PopiFeeRevenueBreakdown(BaseModel):
    """Exact on-chain submission fee revenue and buyback-burn deduction."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    total_fees_rao: int
    total_fees_tao: float
    total_fees_usd_micros: int | None = None
    agent_uploads_count: int
    agent_uploads_rao: int
    generator_uploads_count: int
    generator_uploads_rao: int
    readmissions_count: int
    readmissions_rao: int
    other_count: int = 0
    other_rao: int = 0
    buyback_obligation_rao: int
    buyback_obligation_usd_micros: int | None = None
    net_retained_fees_rao: int
    net_retained_fees_tao: float
    net_retained_fees_usd_micros: int | None = None


class PopiHostedInferenceCostBreakdown(BaseModel):
    """Lane-by-lane hosted inference grant spend in the selected window."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    grants_count: int
    chat_calls: int
    chat_prompt_tokens: int
    chat_completion_tokens: int
    chat_cost_microusd: int
    embedding_calls: int
    embedding_tokens: int
    embedding_cost_microusd: int
    decision_calls: int
    decision_tokens: int
    decision_cost_microusd: int
    seed_chat_platform_calls: int
    seed_chat_platform_tokens: int
    seed_chat_platform_cost_microusd: int
    seed_chat_miner_paid_calls: int
    seed_chat_miner_paid_tokens: int
    seed_chat_miner_paid_cost_microusd: int
    platform_actual_cost_microusd: int
    miner_paid_seed_cost_microusd: int
    ledger_cost_microusd: int
    by_purpose: list[InferenceGrantCostGroup] = Field(default_factory=list)


class PopiCouncilBillingModeCost(BaseModel):
    """Council LLM usage and cost grouped by billing mode."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    billing_mode: str
    votes: int
    metered_votes: int
    unmetered_votes: int
    prompt_tokens: int
    completion_tokens: int
    reasoning_tokens: int
    total_cost_microusd: int
    cash_cost_microusd: int


class PopiCouncilModelFamilyCost(BaseModel):
    """Council LLM usage and cost grouped by model family."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    model_family: str
    votes: int
    metered_votes: int
    unmetered_votes: int
    prompt_tokens: int
    completion_tokens: int
    reasoning_tokens: int
    total_cost_microusd: int
    cash_cost_microusd: int


class PopiCouncilCostBreakdown(BaseModel):
    """PoPI Multi-Model Council LLM usage, cash spend, and unmetered coverage."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    evaluations_count: int
    total_votes: int
    metered_votes: int
    unmetered_votes: int
    prompt_tokens: int
    completion_tokens: int
    reasoning_tokens: int
    total_cost_microusd: int
    cash_cost_microusd: int
    by_billing_mode: list[PopiCouncilBillingModeCost] = Field(default_factory=list)
    by_model_family: list[PopiCouncilModelFamilyCost] = Field(default_factory=list)


class PopiCathedralCostBreakdown(BaseModel):
    """Cathedral evaluation attestation cost in the selected window."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    bundles_count: int
    accepted_bundles_count: int
    unmetered_bundles_count: int
    total_cost_microusd: int


class PopiVariableCostBreakdown(BaseModel):
    """Unified variable costs across hosted inference, council LLM, and Cathedral."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    hosted_inference: PopiHostedInferenceCostBreakdown
    council_llm: PopiCouncilCostBreakdown
    cathedral_eval: PopiCathedralCostBreakdown
    total_variable_cost_actual_microusd: int
    total_variable_cost_ledger_microusd: int


class PopiProfitMetrics(BaseModel):
    """Variable profit and margin (basis points) on actual and ledger bases."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    variable_profit_actual_usd_micros: int | None = None
    variable_margin_actual_bps: int | None = None
    variable_profit_ledger_usd_micros: int | None = None
    variable_margin_ledger_bps: int | None = None


class PopiFixedInfraCostBreakdown(BaseModel):
    """Operator fixed infrastructure cost prorated to the selected window."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    revision: int
    configured: bool
    monthly_total_usd_micros: int
    prorated_window_usd_micros: int
    items: list[InfraCostItem] = Field(default_factory=list)


class PopiNetProfitMetrics(BaseModel):
    """Fully-loaded net profit after prorated fixed infrastructure costs."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    excludes_unconfigured_fixed_infra: bool
    net_profit_actual_usd_micros: int | None = None
    net_margin_actual_bps: int | None = None
    net_profit_ledger_usd_micros: int | None = None
    net_margin_ledger_bps: int | None = None


class PopiDeferredScoringLiability(BaseModel):
    """Estimated remaining inference liability for paid-but-unscored submissions."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    paid_unscored_agents_count: int
    paid_unscored_generators_count: int
    agent_median_cost_microusd: int
    generator_median_cost_microusd: int
    estimated_agent_liability_microusd: int
    estimated_generator_liability_microusd: int
    total_estimated_liability_microusd: int
    basis_note: str


class PopiDailyRunRate(BaseModel):
    """Daily run-rate figures over one comparison period."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    window_start: datetime
    window_end: datetime
    window_hours: float
    daily_fees_rao: int
    daily_fees_usd_micros: int | None = None
    daily_hosted_inference_actual_microusd: int
    daily_hosted_inference_ledger_microusd: int


class PopiPrePostComparison(BaseModel):
    """Trailing 7d pre-PoPI vs post-PoPI daily run-rate comparison."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    available: bool
    pre_popi: PopiDailyRunRate | None = None
    post_popi: PopiDailyRunRate | None = None
    daily_fees_pct_change: float | None = None
    daily_hosted_inference_actual_pct_change: float | None = None
    daily_hosted_inference_ledger_pct_change: float | None = None


class PopiEmissionsContext(BaseModel):
    """Current PoPI mode, dynamic burn, and active receipt counts."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: PopiMode
    effective_burn_bps: int
    active_agent_receipts: int
    active_generator_receipts: int
    active_security_receipts: int
    gate_slice_active_submissions: int
    council_loop_enabled: bool


class PopiEconomicsSnapshot(BaseModel):
    """Authoritative Postgres-backed SN118 & PoPI unit-economics report."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    window: PopiEconomicsWindow
    window_start: datetime
    window_end: datetime
    window_hours: float
    popi_enforced_at: datetime | None = None
    tao_usd: float | None = None
    tao_usd_source: TaoUsdSource
    tao_usd_observed_at: datetime | None = None
    fee_revenue: PopiFeeRevenueBreakdown
    variable_costs: PopiVariableCostBreakdown
    variable_profit: PopiProfitMetrics
    fixed_infra: PopiFixedInfraCostBreakdown
    net_profit: PopiNetProfitMetrics
    deferred_liability: PopiDeferredScoringLiability
    pre_vs_post_popi: PopiPrePostComparison
    popi_context: PopiEmissionsContext
