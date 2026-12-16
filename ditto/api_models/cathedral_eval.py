"""Validator-side wire models for the Cathedral eval attestation feed.

``docs/design/cathedral-eval-offload.md`` sections 4 and 8. Platform serves
every Cathedral eval bundle it ingested, with the public lease it issued and
the runner policy the lease ran under; validators verify each bundle locally
and report a verdict. The lease, policy and bundle stay plain JSON objects
here: :mod:`ditto_cathedral_attestation` parses them, so there is exactly one
parser for each and a schema drift surfaces as a rejection code, not as a
feed that fails to load.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_CODE_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"

CATHEDRAL_ATTESTATIONS_MAX_PAGE = 100
"""Upper bound on ``limit`` the validator asks for (bundles are 0.3-2 MB)."""


class CathedralAttestation(BaseModel):
    """One ingested bundle with the Platform lease record it must match."""

    model_config = ConfigDict(extra="ignore")

    lease: dict[str, Any]
    runner_policy: dict[str, Any]
    bundle: dict[str, Any]
    bundle_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    platform_verdict: str | None = None


class CathedralAttestationPage(BaseModel):
    """``GET /validator/cathedral-eval/attestations?after=&limit=``."""

    model_config = ConfigDict(extra="ignore")

    items: Annotated[
        list[CathedralAttestation],
        Field(validation_alias=AliasChoices("items", "attestations")),
    ] = Field(default_factory=list)
    next_cursor: str | None = None


class CathedralVerdictReport(BaseModel):
    """One element of ``POST /validator/cathedral-eval/verdicts``."""

    model_config = ConfigDict(extra="forbid")

    bundle_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    verdict: Literal["verified", "rejected"]
    code: Annotated[str | None, Field(default=None, pattern=_CODE_PATTERN)] = None
