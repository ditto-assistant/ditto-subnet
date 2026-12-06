"""Release-asset tests for the production Bench v9 confirmation profile."""

from __future__ import annotations

import json

import pytest

from ditto.api_server.confirmation_profile_installation import (
    ConfirmationProfileInstallationError,
    decode_confirmation_verification_profile,
    installed_confirmation_verification_profiles,
)


def _installed_payload() -> dict[str, object]:
    registry = installed_confirmation_verification_profiles()
    assert len(registry) == 1
    profile = next(iter(registry.values()))
    return {**profile.payload(), "checksum": profile.checksum()}


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: payload.update(checksum="0" * 64),
        lambda payload: payload["provider_lanes"][0].update(max_requests=49),
        lambda payload: payload["composite"].update(checksum="0" * 64),
    ],
)
def test_decoder_rejects_drift_and_bad_checksums(
    mutate,
) -> None:
    payload = _installed_payload()
    mutate(payload)
    with pytest.raises(ConfirmationProfileInstallationError):
        decode_confirmation_verification_profile(json.dumps(payload).encode())
