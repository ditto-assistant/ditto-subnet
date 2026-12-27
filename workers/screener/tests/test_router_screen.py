"""Tests for the shadow router-track source-screen orchestration seam.

``build_signed_router_source_screen`` is the one production call the screener
worker makes: it ties the pure ``screen_router_submission`` to the screener's
hotkey signature. These tests pin the shadow invariants (never weight-eligible,
benign default, graded when a sample is present) and that the signature is bound
to the canonical, content-addressed evidence.
"""

from __future__ import annotations

_HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
_ARTIFACT = "aa" * 32
_IMAGE = "bb" * 32


class _FakeKeypair:
    def __init__(self) -> None:
        self.signed: bytes | None = None

    def sign(self, message: bytes) -> bytes:
        self.signed = message
        return b"\xcd" * 64
