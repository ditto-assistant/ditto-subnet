"""The Cathedral trust anchor this validator release pins.

``docs/design/cathedral-eval-offload.md`` sections 4 and 5. Platform serves
the runner policy each lease ran under, but a validator never takes its roots
from Platform: the AMD ARK, the TCB floor, the room image, the guest
measurements and the runner/scorer images are pinned here and ship with the
validator release. A served policy is used only if it agrees with these pins
(:func:`check_policy`), and a verified bundle counts only if the measurement
it actually reports is pinned here too (:func:`check_measurement`).

Changing any value in this file is a validator release. In particular a new
Cathedral measurement, a raised TCB floor or a new scorer image does not reach
weights until the fleet runs a release that pins it (fail closed).

SHADOW PINS. The values below are what Cathedral's production hotels and our
proof runs show today (build receipt 16 from #3708, hotel c46-sealed-2,
2026-11-19; ``packages/ditto-cathedral-attestation/testdata``). They are good
enough to verify shadow bundles. Before cutover a release must (a) re-confirm
the measurement against Cathedral's signed measurement list, (b) raise the
TCB floor to the owner-approved value (design §11), and (c) add the exact
runner and scorer image digests Platform's cutover policy names, since the
image allowlist ships empty and enforce rejects every image not on it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from ditto_cathedral_attestation import RunnerPolicy, VerificationError
from ditto_cathedral_attestation.snp import TcbVersion

# SHA-256 of AMD's Genoa ARK (DER). Matches AMD KDS and the ARK inside
# Cathedral's production evidence.
PINNED_ARK_SHA256: Final = (
    "4c6598d19c18719c5dfd4a7d335f674e5bfe1d8f800cea2cf270c10d103db2f1"
)

# Shadow floor: what production Genoa hotels report today (bl 12, tee 0,
# snp 28, ucode 88). Raise in a release before cutover.
PINNED_TCB_FLOOR: Final = TcbVersion(boot_loader=12, tee=0, snp=28, microcode=88)

# The room image every Cathedral eval room is created from: docker:27-dind,
# by digest, as recorded in build receipt 16.
PINNED_ROOM_IMAGE_DIGEST: Final = (
    "sha256:d2dc198f7d839eae26b5a9cb0e7cdc4e2c97d9cb4ea66dbeb0a4c0c7f0b165f8"
)

# Cathedral sealed-hotel guest measurements we accept (48-byte launch digest,
# lowercase hex). Shadow pins from committed production proof receipts:
# - c46-sealed-2: docs/cathedral-proof/01-0656fea4.json & 16-736d566.json
#   (AMD Genoa, SNP SVN 28)
# - nc-sealed-3: docs/cathedral-proof/13-d0c20a70.json
#   (AMD Genoa, SNP SVN 27 in that Nov 19 proof run)
# Before `enforce` cutover, confirm the full dedicated-hotel measurement list
# (including nc-sealed-2 and any new hosts) against Cathedral's signed list,
# agree the production PINNED_TCB_FLOOR against AMD SEV-SNP bulletins, and pin
# exact PINNED_RUNNER_IMAGES / PINNED_SCORER_IMAGES digests below.
PINNED_MEASUREMENTS: Final[frozenset[str]] = frozenset(
    {
        # c46-sealed-2 (docs/cathedral-proof/01-0656fea4.json, 16-736d566.json)
        "0ddab9e82891d5384eda9f3835de1f2e41b2674bf613865a6235fddefaf3d86c"
        "9b10da13bebf008efcfcaad54a50efe4",
        # nc-sealed-3 (docs/cathedral-proof/13-d0c20a70.json)
        "4a621219e56a8fa7c4bba3d50afc4b5a008eaeeadf974c01ad7a9ca3ef53a564"
        "e973a42c60b93a8d6eaf105212e0e074",
    }
)

# ``repo@sha256:<digest>`` references of runner (validator) images allowed to
# run the in-room driver. Empty until the cutover release pins them; shadow
# accepts any image with a ``warned_by_code`` entry, enforce rejects.
PINNED_RUNNER_IMAGES: Final[frozenset[str]] = frozenset()

# ``repo@sha256:<digest>`` references of DittoBench scorer images allowed to
# score in a room. Same rule as the runner images.
PINNED_SCORER_IMAGES: Final[frozenset[str]] = frozenset()

# A served policy may tighten the receipt clock skew, never widen it past this.
MAX_RECEIPT_SKEW_SECONDS: Final = 300

# Shadow-only warning codes: what enforce would reject, recorded in shadow.
WARN_RUNNER_IMAGE_UNPINNED: Final = "runner_image_unpinned"
WARN_SCORER_IMAGE_UNPINNED: Final = "scorer_image_unpinned"


@dataclass(frozen=True)
class CathedralTrustAnchor:
    """Local pins. The default instance is the one this release ships."""

    ark_sha256: str = PINNED_ARK_SHA256
    tcb_floor: TcbVersion = PINNED_TCB_FLOOR
    room_image_digest: str = PINNED_ROOM_IMAGE_DIGEST
    measurements: frozenset[str] = PINNED_MEASUREMENTS
    runner_images: frozenset[str] = PINNED_RUNNER_IMAGES
    scorer_images: frozenset[str] = PINNED_SCORER_IMAGES
    max_receipt_skew_seconds: int = MAX_RECEIPT_SKEW_SECONDS

    def check_policy(self, policy: RunnerPolicy, *, enforce: bool) -> list[str]:
        """Accept ``policy`` only if its anchor fields agree with the pins.

        Raises :class:`VerificationError` on any anchor disagreement. Returns
        shadow warning codes: in shadow an image outside the local allowlist is
        accepted and reported; in enforce it is rejected.
        """
        if policy.pinned_ark_sha256 != self.ark_sha256:
            raise VerificationError("policy_mismatch", "policy pins another ARK")
        if policy.tcb_floor != self.tcb_floor:
            raise VerificationError(
                "policy_mismatch", "policy TCB floor differs from the local pin"
            )
        if _digest(policy.room_image_digest) != _digest(self.room_image_digest):
            raise VerificationError(
                "room_image_not_allowed", "policy names another room image"
            )
        if not 0 <= policy.receipt_skew_seconds <= self.max_receipt_skew_seconds:
            raise VerificationError(
                "policy_mismatch", "policy widens the receipt clock skew"
            )
        warnings: list[str] = []
        if policy.runner_image not in self.runner_images:
            if enforce:
                raise VerificationError(
                    "policy_mismatch", "runner image is not pinned locally"
                )
            warnings.append(WARN_RUNNER_IMAGE_UNPINNED)
        if policy.scorer_image not in self.scorer_images:
            if enforce:
                raise VerificationError(
                    "scorer_not_allowed", "scorer image is not pinned locally"
                )
            warnings.append(WARN_SCORER_IMAGE_UNPINNED)
        return warnings

    def check_measurement(self, measurement: str) -> None:
        """The verified report's measurement must be pinned here as well.

        The served policy's allowlist is checked by ``verify_bundle``; this is
        the local half, so Platform cannot widen the set of accepted guests.
        """
        if measurement not in self.measurements:
            raise VerificationError("measurement_not_allowed", measurement)


def _digest(ref: str) -> str:
    return "sha256:" + ref.removeprefix("sha256:")


DEFAULT_TRUST_ANCHOR: Final = CathedralTrustAnchor()
