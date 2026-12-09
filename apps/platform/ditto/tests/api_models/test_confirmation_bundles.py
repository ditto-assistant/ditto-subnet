"""Wire-contract tests for Bench v9 confirmation bundle controls."""

from __future__ import annotations

import json
from datetime import date

import pytest
from pydantic import ValidationError

from ditto.api_models.confirmation_bundles import (
    ConfirmationBundleSettings,
    ConfirmationDailyBudgetView,
)

_PROFILE_SHA = "a" * 64


def active_settings(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "mode": "shadow",
        "top_n": 5,
        "daily_bundle_cap": 10,
        "daily_dollar_cap_microusd": 1_000_000,
        "per_bundle_request_cap": 100,
        "per_bundle_token_cap": 10_000,
        "profile_revision": "v9-launch-1",
        "profile_checksum": _PROFILE_SHA,
        "challenger_z": 1.64,
    }
    payload.update(overrides)
    return payload


class TestConfirmationBundleSettings:
    @pytest.mark.parametrize(
        "mode",
        [
            "shadow",
        ],
    )
    def test_active_mode_rejects_unconfigured_profile(self, mode: str) -> None:
        with pytest.raises(ValidationError, match="confirmation_profile"):
            ConfirmationBundleSettings.model_validate_json(
                json.dumps(
                    active_settings(
                        mode=mode,
                        profile_revision=None,
                        profile_checksum=None,
                    )
                )
            )

    @pytest.mark.parametrize(
        ("revision", "checksum"),
        [("profile", None)],
    )
    def test_profile_identity_is_all_or_nothing(
        self, revision: str | None, checksum: str | None
    ) -> None:
        with pytest.raises(ValidationError, match="configured together"):
            ConfirmationBundleSettings.model_validate_json(
                json.dumps(
                    active_settings(
                        mode="off",
                        profile_revision=revision,
                        profile_checksum=checksum,
                    )
                )
            )


class TestAdminWriteContracts:
    def request_payload(self, **overrides: object) -> dict[str, object]:
        payload: dict[str, object] = {
            "scope": "*",
            "expected_revision": 0,
            "settings": active_settings(),
            "reason": "operator approved the bounded confirmation policy",
            "actor": "operator@example.com",
            "confirmation": "APPLY V9 CONFIRMATION MODE SHADOW",
        }
        payload.update(overrides)
        return payload


class TestBudgetWireModel:
    def test_budget_committed_cost_includes_reserved_and_settled(self) -> None:
        budget = ConfirmationDailyBudgetView(
            utc_day=date(2026, 8, 8),
            revision=3,
            issued_attempts=2,
            outstanding_reserved_microusd=25_000,
            settled_microusd=75_000,
        )
        assert budget.committed_microusd == 100_000
