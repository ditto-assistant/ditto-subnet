"""Tests for deterministic validator build identification."""

from ditto import __version__
from ditto.validator.build_info import validator_build_info


def test_build_info_has_public_protocol_identity() -> None:
    info = validator_build_info()
    assert info.software_version == __version__
    assert info.protocol_version == 36
    assert len(info.code_digest) == 64
