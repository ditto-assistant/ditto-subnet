"""On-demand routing of SN118 emission into SN117 (EveryFrame) gamma.

The subnet owner can give up to 10% of SN118 alpha emission as a *gamma
share* to a whitelisted subnet (``AdminUtils.sudo_set_subnet_emission_weights_v2``,
slot ``Gamma { netuid: 117 }``). At each SN118 epoch the chain sells that alpha,
buys and burns SN117 alpha and credits SN117 gamma (1 gamma = 1 USD) to the SN118
owner hotkey's deposit on SN117, which Ditto then spends at EveryFrame.

This package decides *how much* to route so the reserve covers Ditto's own video
spend without overpaying. It is pure and read-only: it never signs, holds a key
or submits an extrinsic. A decision is at most an unsigned signing request that
a human signs through the protected apply path (see
``docs/design/sn117-gamma-route.md``).
"""

from ditto.chain_gamma_route.apply_path import (
    ApplyPathUnavailable,
    ProtectedApplyPath,
    RefusingApplyPath,
    SigningRequest,
    build_signing_request,
)
from ditto.chain_gamma_route.controller import (
    ControllerInputs,
    ControllerParams,
    Decision,
    UsageSample,
    accrual_usd_per_hour_per_bps,
    decide,
    estimate_spend_usd_per_hour,
)
from ditto.chain_gamma_route.split import (
    EMISSION_WEIGHT_ONE,
    MAX_GAMMA_SHARE_BPS,
    EmissionSplit,
    SplitError,
    bps_to_parts,
    parts_to_bps,
    route_split,
)

__all__ = [
    "EMISSION_WEIGHT_ONE",
    "MAX_GAMMA_SHARE_BPS",
    "ApplyPathUnavailable",
    "ControllerInputs",
    "ControllerParams",
    "Decision",
    "EmissionSplit",
    "ProtectedApplyPath",
    "RefusingApplyPath",
    "SigningRequest",
    "SplitError",
    "UsageSample",
    "accrual_usd_per_hour_per_bps",
    "bps_to_parts",
    "build_signing_request",
    "decide",
    "estimate_spend_usd_per_hour",
    "parts_to_bps",
    "route_split",
]
