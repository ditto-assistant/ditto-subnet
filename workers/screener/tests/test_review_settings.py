"""Dynamic review settings validation, caching, and fail-safe behavior."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import replace
from uuid import UUID

import httpx
import pytest
from pydantic import ValidationError

from ditto_screener.errors import PlatformError
from ditto_screener.platform import PlatformClient
from ditto_screener.review_settings import (
    _POST_CHECKSUM_FIELDS,
    CachedReviewSettings,
    EffectiveReviewSettings,
    ReviewSettingsCache,
    ShadowReviewObservationRequest,
    ShadowReviewUsage,
    bootstrap_review_settings,
)


def _shadow_observation(*, stages: int) -> ShadowReviewObservationRequest:
    return ShadowReviewObservationRequest(
        attempt_id=UUID("96af45fd-65da-4f59-87f8-8ddf5d57f88c"),
        artifact_sha256="ab" * 32,
        settings_revision=1,
        settings_scope="*",
        settings_checksum="cd" * 32,
        disposition="safe",
        risk_level="low",
        response_models=tuple(f"model-{index}" for index in range(stages)),
        response_providers=tuple(f"provider-{index}" for index in range(stages)),
        usage=ShadowReviewUsage(
            input_tokens=1,
            output_tokens=1,
            cached_input_tokens=0,
            reasoning_tokens=0,
            estimated_cost_usd=0,
        ),
    )


def test_shadow_observation_rejects_more_than_fifty_provider_stages() -> None:
    with pytest.raises(ValidationError, match="too many provider stages"):
        _shadow_observation(stages=51)


@pytest.mark.asyncio
async def test_platform_settings_are_cached_and_apply_every_budget(
    make_config, tmp_path
) -> None:
    config = make_config(
        review_settings_cache_file=str(tmp_path / "settings.json"),
        l2_review_mode="off",
    )
    baseline = bootstrap_review_settings(config)
    body = baseline.model_copy(
        update={
            "revision": 42,
            "scope": "ditto-screener-prod",
            "settings": baseline.settings.model_copy(
                update={
                    "mode": "shadow",
                    "l3_enabled": False,
                    "max_steps": 9,
                    "max_cost_usd": 0.75,
                    "critic_reasoning_effort": "low",
                }
            ),
        }
    )
    # model_copy does not rerun checksum validation; bind the changed payload.
    serialized = body.settings.model_dump(mode="json")
    checksum = hashlib.sha256(
        json.dumps(serialized, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    body = body.model_copy(update={"checksum": checksum})
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=body.model_dump(mode="json"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = PlatformClient(config, http)
        first = await client.get_review_settings("ditto-screener-prod")
        second = await client.get_review_settings("ditto-screener-prod")

    assert calls == 1
    assert first == second
    runtime = first.apply_to(config)
    assert runtime.l2_review_mode == "shadow"
    assert runtime.l3_review_enabled is False
    assert runtime.l2_max_steps == 9
    assert runtime.l2_max_cost_usd == 0.75
    assert runtime.l2_critic_reasoning_effort == "low"
    assert ReviewSettingsCache(config.review_settings_cache_file).load() is not None


def _introduced_from(name: str) -> tuple[str, ...]:
    """Every control introduced at or after ``name``, newest included.

    A checksum minted when ``name`` was the newest control cannot carry that
    control or any later one. Deriving the tail from the real ordering keeps
    these back-compat tests honest as controls are added: spelling the list
    out by hand meant every new setting silently narrowed what they proved,
    and had to be maintained in four places to stay passing at all.
    """
    return _POST_CHECKSUM_FIELDS[_POST_CHECKSUM_FIELDS.index(name) :]


def _legacy_payload(config, dropped: tuple[str, ...]) -> dict:
    baseline = bootstrap_review_settings(config)
    payload = baseline.model_dump()
    legacy = baseline.settings.model_dump(mode="json")
    legacy.pop("adjudicator_max_completion_tokens", None)
    # Every legacy revision predates the probe battery.
    legacy.pop("probe_battery_mode", None)
    legacy.pop("probe_battery_timeout_seconds", None)
    legacy.pop("probe_review_mode", None)
    legacy.pop("probe_review_timeout_seconds", None)
    legacy.pop("probe_review_max_cost_usd", None)
    for name in dropped:
        legacy.pop(name, None)
    payload["checksum"] = hashlib.sha256(
        json.dumps(legacy, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return payload


@pytest.mark.parametrize(("mode", "profile"), (("shadow", "l1"), ("enforce", "l1_l2")))
def test_pre_manifest_checksum_infers_legacy_profile(
    make_config, mode, profile
) -> None:
    config = make_config(l2_review_mode=mode, source_review_timeout_seconds=1_800)
    payload = _legacy_payload(
        config, ("policy_manifest_profile", "policy_manifest_rotation_id")
    )
    compatible = EffectiveReviewSettings.model_validate(payload)
    assert compatible.settings.policy_manifest_profile == profile


def _platform_shaped_payload(config, **updates: object) -> dict:
    """Checksum exactly as Platform's ``review_settings_checksum`` mints it."""
    baseline = bootstrap_review_settings(config)
    payload = baseline.model_dump(mode="json")
    payload["settings"].update(updates)
    hashed = dict(payload["settings"])
    if hashed["adjudicator_max_completion_tokens"] is None:
        hashed.pop("adjudicator_max_completion_tokens")
    if hashed["fanout_shadow_mode"] == "off":
        for name in _POST_CHECKSUM_FIELDS[
            _POST_CHECKSUM_FIELDS.index(
                "fanout_shadow_mode"
            ) : _POST_CHECKSUM_FIELDS.index("fanout_shadow_reserved_targon_slots") + 1
        ]:
            hashed.pop(name)
    if not hashed["l2_always_escalate"]:
        hashed.pop("l2_always_escalate")
    if hashed["probe_battery_mode"] == "off":
        hashed.pop("probe_battery_mode")
        hashed.pop("probe_battery_timeout_seconds")
    if hashed["probe_review_mode"] == "off":
        for name in (
            "probe_review_mode",
            "probe_review_timeout_seconds",
            "probe_review_max_cost_usd",
        ):
            hashed.pop(name)
    payload["checksum"] = hashlib.sha256(
        json.dumps(hashed, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return payload


@pytest.mark.parametrize("fanout_mode", ("off", "shadow"))
@pytest.mark.parametrize("always_escalate", (False, True))
def test_always_escalate_posture_checksum_verifies(
    make_config, fanout_mode, always_escalate
) -> None:
    config = make_config(source_review_timeout_seconds=1_800)
    payload = _platform_shaped_payload(
        config,
        fanout_shadow_mode=fanout_mode,
        fanout_shadow_image_source_sha="1" * 40,
        l2_always_escalate=always_escalate,
    )
    verified = EffectiveReviewSettings.model_validate(payload)
    assert verified.settings.l2_always_escalate is always_escalate


@pytest.mark.parametrize(
    ("env_escalates", "posture_escalates", "expected"),
    ((False, False, False), (False, True, True), (True, False, True)),
)
def test_posture_can_add_but_never_remove_escalation(
    make_config, env_escalates, posture_escalates, expected
) -> None:
    config = make_config(
        source_review_timeout_seconds=1_800, l2_always_escalate=env_escalates
    )
    effective = EffectiveReviewSettings.model_validate(
        _platform_shaped_payload(config, l2_always_escalate=posture_escalates)
    )
    assert effective.apply_to(config).l2_always_escalate is expected


@pytest.mark.asyncio
async def test_expired_enforce_cache_refuses_new_claims(make_config, tmp_path) -> None:
    config = make_config(
        review_settings_cache_file=str(tmp_path / "settings.json"),
        review_settings_max_stale_seconds=60,
    )
    baseline = bootstrap_review_settings(replace(config, l2_review_mode="enforce"))
    cache = ReviewSettingsCache(config.review_settings_cache_file)
    cache.store(baseline)
    stored = cache.load()
    assert stored is not None
    (tmp_path / "settings.json").write_text(
        CachedReviewSettings(
            cached_at=int(time.time()) - 61,
            effective=stored.effective,
        ).model_dump_json(),
        encoding="utf-8",
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("platform unavailable")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = PlatformClient(config, http)
        with pytest.raises(PlatformError, match="expired"):
            await client.get_review_settings("ditto-screener-prod")


@pytest.mark.asyncio
async def test_invalid_remote_checksum_falls_back_to_local_off(
    make_config, tmp_path
) -> None:
    config = make_config(
        review_settings_cache_file=str(tmp_path / "settings.json"),
        l2_review_mode="off",
    )
    body = bootstrap_review_settings(config).model_dump(mode="json")
    body["checksum"] = "0" * 64

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = PlatformClient(config, http)
        result = await client.get_review_settings("ditto-screener-prod")
    assert result.scope == "bootstrap"
    assert result.settings.mode == "off"
