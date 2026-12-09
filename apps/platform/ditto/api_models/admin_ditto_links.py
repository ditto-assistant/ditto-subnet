"""Admin wire models for Ditto account ↔ miner hotkey/coldkey link visibility."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from ditto.api_models.miner_ditto_link import DittoLinkClient


class AdminDittoLinkConfigStatus(BaseModel):
    """Live ``DITTO_LINK_*`` activation and configuration posture.

    Never exposes ``DITTO_LINK_CLIENT_ID``, ``DITTO_LINK_CLIENT_SECRET``,
    or ``DITTO_CALLBACK_CHALLENGE_TOKEN`` values.
    """

    model_config = ConfigDict(extra="ignore")

    enabled: bool
    issuer: str
    redirect_url: str
    return_url: str
    allow_spend_scope: bool
    client_id_configured: bool
    client_secret_configured: bool
    callback_challenge_configured: bool


class AdminDittoLinkCounts(BaseModel):
    """Aggregate active link and in-flight attempt counts."""

    model_config = ConfigDict(extra="ignore")

    miner_hotkey_links_active: int
    coldkey_links_active: int
    credits_spend_enabled_count: int
    pending_attempts: int


class AdminMinerDittoLinkRow(BaseModel):
    """One active hotkey ↔ Ditto account link row (no email PII)."""

    model_config = ConfigDict(extra="ignore")

    miner_hotkey: str
    ditto_user_id: str
    granted_scopes: list[str] = Field(default_factory=list)
    credits_spend_enabled: bool = False
    bound_coldkey: str | None = None
    linked_via: DittoLinkClient
    linked_at: datetime
    updated_at: datetime


class AdminColdkeyDittoLinkRow(BaseModel):
    """One active coldkey ↔ Ditto account link row (no email PII)."""

    model_config = ConfigDict(extra="ignore")

    miner_coldkey: str
    ditto_user_id: str
    granted_scopes: list[str] = Field(default_factory=list)
    credits_spend_enabled: bool = False
    linked_via: DittoLinkClient
    linked_at: datetime
    updated_at: datetime


class AdminDittoLinksResponse(BaseModel):
    """Read-only Backroom view of Ditto account linking state and active rows."""

    model_config = ConfigDict(extra="ignore")

    config: AdminDittoLinkConfigStatus
    counts: AdminDittoLinkCounts
    limit: int
    miner_ditto_links: list[AdminMinerDittoLinkRow] = Field(default_factory=list)
    coldkey_ditto_links: list[AdminColdkeyDittoLinkRow] = Field(default_factory=list)
    miner_ditto_links_truncated: bool = False
    coldkey_ditto_links_truncated: bool = False
