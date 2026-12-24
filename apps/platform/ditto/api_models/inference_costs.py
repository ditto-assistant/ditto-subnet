"""Recorded lease costs; deliberately distinct from provider-period billing."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class InferenceGrantCostGroup(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    purpose: str
    classification_basis: str
    bench_version: int
    grants: int
    chat_calls: int
    prompt_tokens: int
    completion_tokens: int
    chat_cost_microusd: int
    embedding_calls: int
    embedding_tokens: int
    embedding_cost_microusd: int
    decision_calls: int = 0
    decision_tokens: int = 0
    decision_cost_microusd: int = 0
    seed_calls: int = 0
    seed_prompt_tokens: int = 0
    seed_completion_tokens: int = 0
    seed_cost_microusd: int = 0
    platform_seed_cost_microusd: int = 0
    miner_seed_cost_microusd: int = 0
    platform_actual_cost_microusd: int = 0
    ledger_cost_microusd: int = 0


class InferenceGrantCostSnapshot(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    observed_at: datetime
    window_start: datetime
    window_end: datetime
    aggregation_basis: Literal["grant_created_at_full_lifetime"] = (
        "grant_created_at_full_lifetime"
    )
    provider_bill_reconciled: Literal[False] = False
    groups: list[InferenceGrantCostGroup]
    total_cost_microusd: int
    unclassified_cost_microusd: int
    chat_cost_microusd: int = 0
    embedding_cost_microusd: int = 0
    decision_cost_microusd: int = 0
    platform_seed_cost_microusd: int = 0
    miner_billed_seed_cost_microusd: int = 0
    platform_actual_cost_microusd: int = 0
    ledger_cost_microusd: int = 0
    unclassified_ledger_cost_microusd: int = 0
    grants: int
    unclassified_grants: int
