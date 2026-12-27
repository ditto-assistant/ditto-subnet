"""Ticket-scoped platform inference wire contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ditto.api_models.upload import _SIGNATURE_HEX_PATTERN, _SS58_PATTERN


class InferenceGrantOffer(BaseModel):
    model_config = ConfigDict(extra="ignore")

    grant_id: UUID
    exchange_url: str
    proxy_url: str
    allowed_models: Annotated[list[str], Field(min_length=1, max_length=4)]
    request_budget: Annotated[int, Field(ge=1)]
    token_budget: Annotated[int, Field(ge=1)]
    expires_at: datetime
    provider: Annotated[str, Field(min_length=1, max_length=128)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    profile_revision: Annotated[str, Field(min_length=1, max_length=128)] | None = (
        Field(default=None, exclude_if=lambda value: value is None)
    )

    @field_validator("expires_at")
    @classmethod
    def expires_at_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("expires_at must include a timezone")
        return value


class InferenceExchangeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    validator_hotkey: Annotated[str, Field(pattern=_SS58_PATTERN)]
    grant_id: UUID
    broker_public_key: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}=?$")]
    nonce: UUID
    requested_at: datetime
    signature: Annotated[str, Field(pattern=_SIGNATURE_HEX_PATTERN)]

    @field_validator("requested_at")
    @classmethod
    def requested_at_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("requested_at must include a timezone")
        return value


class InferenceExchangeResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    grant_id: UUID
    bearer: Annotated[str, Field(min_length=32, max_length=128)]
    proxy_url: str
    expires_at: datetime
    generation: Annotated[int, Field(ge=1)]
    provider: Annotated[str, Field(min_length=1, max_length=128)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    profile_revision: Annotated[str, Field(min_length=1, max_length=128)] | None = (
        Field(default=None, exclude_if=lambda value: value is None)
    )
    model: Annotated[str, Field(min_length=1, max_length=128)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    request_budget: Annotated[int, Field(ge=1)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    token_budget: Annotated[int, Field(ge=1)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    embedding_request_budget: Annotated[int, Field(ge=1)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    embedding_token_budget: Annotated[int, Field(ge=1)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    max_output_tokens: Annotated[int, Field(ge=1)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # Decision-lane evidence, present only when the grant was minted with the
    # lane on. Absent otherwise, so a lane-off exchange is byte-identical.
    decision_model: Annotated[str, Field(min_length=1, max_length=128)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    decision_request_budget: Annotated[int, Field(ge=1)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    decision_token_budget: Annotated[int, Field(ge=1)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # Dedicated POST /seed lane evidence (SN-508). Present only when the grant
    # was minted with the seed lane active, so pre-lane grants stay byte-identical.
    seed_model: Annotated[str, Field(min_length=1, max_length=128)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    seed_cost_ceiling_microusd: Annotated[int, Field(ge=1)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    seed_request_budget: Annotated[int, Field(ge=1)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    seed_token_budget: Annotated[int, Field(ge=1)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # The run's ledger-cost ceiling (#3271). Present only when the grant has a
    # stamped ceiling in shadow or enforce mode; omitted means no ceiling, so
    # an off-mode exchange is byte-identical to one from before the ceiling.
    cost_ceiling_microusd: Annotated[int, Field(ge=1)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    cost_ceiling_mode: Literal["off", "shadow", "enforce"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @field_validator("expires_at")
    @classmethod
    def expires_at_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("expires_at must include a timezone")
        return value
