"""Env-driven config for the validator worker.

Frozen dataclass + ``parse_validator_config_from_env`` builder, matching the
platform's config convention. The worker is a standalone process (systemd /
pm2) co-located with the API on the platform VM; it talks to the platform only
over the public ``/validator/*`` HTTP API and to ``dittobench-api`` over HTTP,
and writes weights via Pylon identity mode. Nothing here imports the DB.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from ipaddress import ip_address, ip_network
from urllib.parse import urlsplit
from uuid import UUID

from ditto.validator.errors import ValidatorConfigError
from ditto.validator.resource_gate import (
    ResourceCeilings,
    parse_resource_ceilings_from_env,
)
from ditto.validator.update_control import VALIDATOR_COMPATIBILITY_EPOCH
from ditto_screening_protocol.runtime_envelope import runtime_envelope

# --- Frozen consensus constants (KOTH + ATH gate) ---
# NOT env-tunable: every validator must fold the public ledger with byte-identical
# mechanism values or Yuma consensus clips the deviator, so these are pinned in
# code. Changing one is a coordinated network upgrade (roll every validator
# together), never a per-operator setting.
#
# Margin: the flat dethrone gate protects the incumbent from negligible gains,
# while the statistical band below separately protects against measurement noise.
# Keep this frozen across validators because it changes the deterministic KOTH fold.
KOTH_MARGIN = 0.007  # absolute composite-point dethrone hysteresis
# Bench v6 and later shrink the entire dethrone band smoothly as the incumbent
# approaches a perfect score. Legacy or mixed-version comparisons stay unchanged.
KOTH_BAND_DECAY_MIN_BENCH_VERSION = 6
KOTH_BAND_DECAY_START_COMPOSITE = 0.60
KOTH_BAND_DECAY_RATE = 2.0
# That decay is open-loop: it shrinks the band against an assumed perfect score
# of 1.0 without knowing what the challenger can actually reach. On a saturated
# benchmark it therefore still asks for more than the whole attainable
# remainder -- at a 0.997012 incumbent the decayed band is 0.00315 while only
# 0.00299 of score exists above it, so no agent can dethrone at any skill. From
# protocol 24 the band is additionally capped at this share of the score the
# challenger has left to gain, which keeps the required dethrone score strictly
# below the challenger's ceiling and the crown reachable by a perfect run.
# Half is the conservative choice: it binds only inside two band widths of the
# ceiling and never widens a band.
KOTH_CEILING_HEADROOM_SHARE = 0.5
KOTH_TAIL_SIZE = 4  # ranked runners-up after the champion
KOTH_RANK_SHARES = (0.65, 0.14, 0.10, 0.07, 0.04)
KOTH_DETHRONE_Z = 1.64  # statistical dethrone-band z-multiplier (~95% one-sided)
# Uncertainty may raise the bar above ``KOTH_MARGIN``, but a 3-seed paired
# outlier must not demand a 0.03 lead on a 0.92-vs-0.88 board. Cap the
# statistical term at this multiple of the flat margin before high-score decay.
KOTH_STATISTICAL_BAND_CAP_MULTIPLE = 2.0
KOTH_CONFIRMATION_SEEDS = 3  # CRN seeds a version-bump re-score dethrones on (median)
# Continual evidence targets a one-sided 95% uncertainty half-width no wider
# than KOTH_MARGIN. Eight is the minimum credible variance sample; 15 is the
# hard fleet-work stop when current variance would otherwise ask for more.
TOP5_MIN_CONFIRMATION_SEEDS = 8
TOP5_MAX_CONFIRMATION_SEEDS = 15
TOP5_CATCH_UP_RATE = 2
# Hard ceiling on the operator-requested continual retest cohort. Mirrors the
# platform's own cap so the two agree on what an operator may ask for.
TOP5_MAX_COHORT_SIZE = 25
# Fallback share of miner emission released through KOTH, used when the platform
# ledger carries no burn policy (an older platform) or serves one that fails
# validation. The live value is ``LedgerResponse.burn_share``, resolved by the
# platform so the whole fleet folds the same number without agreeing about
# clocks -- see ``weights.resolve_miner_emission_share``. Releasing everything is
# the right fallback precisely because it is what the subnet did before the field
# existed, so an omission is never a change. The burn destination is resolved
# from on-chain SubnetOwnerHotkey and the current subnet metagraph at each
# weight epoch, including the idle vector. UID 0 alone is not an owner signal.
MINER_EMISSION_SHARE = 1.0

# --- Competition-track emission split (scalable, retirable registry) ---
# The subnet is splitting from a single competition into several independent
# ones (memory, coding, router -- with room for more). The chain accepts exactly
# one weight vector per validator, so each track folds separately and the
# results are blended by per-track share into one ``put_weights`` (see
# ``weights.blend_track_weights`` / ``tracks.TrackRegistry``). Keeping the split
# in integer basis points -- not floats -- means every validator folds identical
# byte-for-byte shares with no rounding disagreement; matches the Go scorer's
# ``scoregates.BasisPointScale``.
BASIS_POINT_SCALE = 10_000
# Compiled fallback split. v1 ships memory at the full pool with coding and
# router at 0 bps (shadow), so a single-track registry reproduces today's fold
# byte-for-byte. The platform ``LedgerResponse.track_shares_bps`` field may later
# override this the same way ``burn_share`` overrides ``MINER_EMISSION_SHARE``
# (see ``weights.resolve_track_shares``); a missing or malformed field folds back
# to exactly this dict. The eligible sum must never exceed ``BASIS_POINT_SCALE``.
# The generator track is active from protocol 33 but absent here, so it folds at
# 0 bps until Platform governance serves it a share.
TRACK_SHARES_BPS = {"memory": BASIS_POINT_SCALE, "coding": 0, "router": 0}
# Router track rank shares: the relative emission slice each ranked router miner
# receives (champion first). Only ratios matter -- ``blend_track_weights``
# normalizes the router vector to the track's bps share -- so these need not sum
# to one. Inert while the router track is SHADOW / not weight-eligible.
ROUTER_RANK_SHARES = (0.65, 0.14, 0.10, 0.07, 0.04)
GENERATOR_RANK_SHARES = (0.40, 0.25, 0.15, 0.12, 0.08)
# The model_context (CPM) payout curve when the ledger serves none (contract
# ``docs/research/cpm/competition-v1.md`` section 5.2). Inert: the track ships
# SHADOW and not weight-eligible.
MODEL_CONTEXT_RANK_SHARES = (0.50, 0.20, 0.13, 0.10, 0.07)
MODEL_TRAINING_RANK_SHARES = (0.50, 0.20, 0.13, 0.10, 0.07)
_CODING_EXECUTOR_PRIVATE_NETWORKS = tuple(
    ip_network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


# --- Lease-derived run bounds (not env-tunable, not a consensus knob) ---
# The platform issues a scoring ticket with a deadline. A validator still
# holding that ticket when the deadline passes has said nothing about the
# agent, and the ledger cannot tell that apart from a validator that died: the
# ticket simply reads ``expired``. So the abort point is derived from the
# ticket's own deadline instead of from a constant that has to be manually kept
# below a TTL this repo does not control -- that TTL has already moved
# 30 -> 45 -> 90 minutes, and any of those moves could have inverted the
# relationship silently.
#
# The margin is what an abort keeps in hand to cancel the scorer run and land a
# signed ``POST /validator/job/fail``: a bounded cancel plus one signed round
# trip, with room to spare. It is also >= the platform's own two-minute
# freshness bound on a signed validator request, so a report prepared at the
# abort point is still acceptable when it arrives.
LEASE_REPORT_MARGIN_SECONDS = 120.0


def lease_budget_seconds(
    ticket_deadline: datetime, *, now: datetime | None = None
) -> float:
    """Seconds of work this lease can still fund while keeping the report margin.

    Negative means the lease cannot fund any more work *and* has already eaten
    into the margin; callers must stop and report immediately rather than start
    or continue anything.
    """
    reference = now if now is not None else datetime.now(UTC)
    remaining = (ticket_deadline - reference).total_seconds()
    return remaining - LEASE_REPORT_MARGIN_SECONDS


def run_budget_seconds(
    cap_seconds: float,
    ticket_deadline: datetime | None,
    *,
    now: datetime | None = None,
) -> float:
    """Wall-clock seconds a validator may still spend on one leased run.

    The smaller of the operator's harness cap and what the lease can fund. The
    minimum is the whole point: ``VALIDATOR_DITTOBENCH_TIMEOUT_SECONDS`` is an
    operator dial with a fixed default, so it is only ever an upper bound on
    effort — never a promise that the lease will still be alive when it fires.
    Keeping the two related by hand is what produced the original incident: a
    fixed harness cap looked safe against one ticket TTL only by arithmetic
    nobody re-checked when the TTL moved, and it measured from the wrong instant
    regardless.

    An unticketed run (no deadline) keeps the plain cap, which is all the bound
    that exists for it.
    """
    cap = float(cap_seconds)
    if ticket_deadline is None:
        return cap
    return min(cap, lease_budget_seconds(ticket_deadline, now=now))


def _is_local_subtensor_network(network: str) -> bool:
    """Return whether a Bittensor network alias or endpoint is local-only."""
    normalized = network.strip().lower()
    if normalized in {"local", "localhost", "127.0.0.1", "::1"}:
        return True

    hostname = urlsplit(normalized).hostname
    if hostname == "localhost":
        return True
    try:
        return ip_address(hostname or "").is_loopback
    except ValueError:
        return False


def _is_private_coding_executor_url(value: str) -> bool:
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError:
        return False
    if (
        parsed.scheme != "https"
        or port != 9443
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or not parsed.hostname
    ):
        return False
    try:
        address = ip_address(parsed.hostname)
    except ValueError:
        return False
    return any(address in network for network in _CODING_EXECUTOR_PRIVATE_NETWORKS)


@dataclass(frozen=True)
class ValidatorConfig:
    """Configuration for one validator worker instance."""

    # --- Platform API (HTTP-decoupled; the worker calls the platform, even on
    # localhost, like any external validator would) ---
    platform_api_url: str
    """Base URL of the platform API, e.g. ``http://localhost:8000``."""

    # --- Scoring engine ---
    dittobench_api_url: str
    """Base URL of the hosted dittobench-api (Cloud Run)."""

    dittobench_capabilities_timeout_seconds: float
    """Hard timeout for scorer runtime-capability discovery."""

    dittobench_control_token: str
    """Shared secret for the scorer's inference control plane.

    The scorer authorizes ``/v1/inference/session*`` for a loopback peer or a
    matching ``Authorization: Bearer``. It joins sandbox-docker's network
    namespace while this worker stays on the Compose bridge, so the validator
    is never a loopback peer and the bearer is the only path that works. Empty
    only for mock/local runs against a scorer that has no token configured.
    Sent to ``dittobench_api_url`` and nowhere else; never logged.
    """

    run_size: str
    """dittobench run size: ``small`` | ``medium`` | ``full``."""

    dittobench_mock: bool
    """When True, bypass dittobench-api and return a canned ScoreReport.

    For local end-to-end plumbing tests where no dittobench-api is available.
    Enabled via ``VALIDATOR_DITTOBENCH_MOCK``."""

    benchmark_capacity: int
    """Bounded concurrent scoring slots advertised by heartbeat v10+.

    Defaults to one for compatibility and is capped at eight by the wire
    contract. This must not exceed dittobench-api's full-run capacity.
    """

    longmem_capacity: int
    """Independent LongMemEval slots, bounded to half ordinary capacity.

    These slots never claim canonical benchmark tickets. Zero disables the
    optional lane; the shipped default is half ordinary capacity rounded up.
    """

    resource_ceilings: ResourceCeilings
    """Host-resource percentages at or above which this worker stops claiming.

    Set from ``VALIDATOR_{CPU,MEMORY,DISK}_PERCENT_CEILING``. See
    :mod:`ditto.validator.resource_gate` for why the defaults are high and why
    CPU ships disabled.
    """

    inference_proxy_required: bool
    """Fail closed when a ticket lacks its platform inference capability."""

    # --- Per-component stack-health probes (heartbeat v9) ---
    sandbox_docker_probe_url: str
    """Optional readiness probe URL for the sandbox-docker sidecar on the
    private Compose network (e.g. its Docker ``/_ping``). Empty disables the
    probe and the component reports ``unknown``. Never published."""

    pylon_probe_url: str
    """Pylon API readiness probe URL. Empty falls back to ``pylon_url``.
    Never published."""

    stack_probe_timeout_seconds: float
    """Hard per-probe timeout for the stack-health probes, so a failed sidecar
    cannot stall heartbeat cadence."""

    stack_health_cache_seconds: float
    """Seconds a sidecar probe snapshot may be reused before re-probing.
    ``0`` re-probes on every heartbeat."""

    # --- Identity / chain ---
    validator_hotkey: str
    """This validator's SS58 hotkey (must match the loaded signing keypair)."""

    wallet_name: str | None
    """bittensor wallet name to load the signing hotkey from (if used)."""

    wallet_hotkey: str | None
    """bittensor wallet hotkey name (paired with ``wallet_name``)."""

    netuid: int
    """Subnet netuid (118 for Ditto)."""

    pylon_url: str
    """Pylon base URL for chain reads + ``put_weights``."""

    pylon_identity_name: str
    """Pylon identity name (write access; required for ``put_weights``)."""

    pylon_token: str | None
    """The Pylon token (``PYLON_TOKEN``). One token guards both the open-access
    reads and the identity write, so the worker uses it for both the
    validator-permit self-check and ``put_weights``."""

    subtensor_network: str
    """Subtensor network identifier for the substrate event reads Pylon does not
    surface. A ``ws://`` endpoint targets a specific node."""

    # --- Incentive mechanism (KOTH + ATH gate). margin / tail_size /
    # rank_shares / dethrone_z / confirmation_seeds are all set from the frozen
    # KOTH_* module constants above, not from env. ---
    koth_margin: float
    """Absolute composite-point lead required to dethrone the incumbent.

    ``0.007`` means a challenger becomes champion only if its composite exceeds
    the incumbent's by more than 0.007 points. Ties + sub-margin gains keep the
    incumbent (first-seen wins), which is what makes a copy unprofitable without
    giving high-scoring incumbents a growing percentage-based moat."""

    koth_tail_size: int
    """How many runners-up (after the champion) split the participation tail."""

    koth_rank_shares: tuple[float, ...]
    """Frozen rank shares for champion then runners-up: 65/14/10/7/4."""

    koth_dethrone_z: float
    """z-multiplier for the **statistical** half of the dethroning band. A
    challenger must beat the incumbent by
    more than ``max(koth_margin, koth_dethrone_z * sqrt(se_c² +
    se_champ²))`` — the larger of the fixed composite-point hysteresis and the combined
    measurement uncertainty, when the ledger surfaces a per-entry
    ``composite_stderr``. A **consensus knob** (every validator must agree) like
    ``koth_margin``. Inert until the platform surfaces stderr — with no stderr the
    band is the fixed composite-point hysteresis. ``1.64`` ≈ one-sided
    95%; ``0`` disables the statistical half."""

    koth_confirmation_seeds: int
    """How many common CRN seeds the version-bump re-score sweep runs each stale
    champion/tail agent on. With ``K >= 2`` the validator submits the median
    composite over the K
    common seeds and attaches the per-seed list (``confirmation_composites``), so
    the dethrone comparison clears the MEDIAN over seeds and a crown flip must
    replicate across seeds instead of riding one lucky draw. A **consensus knob**
    like ``koth_margin`` (every validator must run the same K to derive the same
    seed set). ``1`` reproduces the single-seed pre-P4 sweep, byte-identical."""

    crn_block_binding_posture: str
    """How the validator-derived confirmation lanes (version-bump re-score
    sweep, contested dethrone) behave at a **binding** bench version
    (``crn_block_binding_active``) when the ledger carries no pinned
    finalized-block anchor for the reign they would hash:

    * ``observe`` (default, v13.0): log the missing pin and fall back to the
      legacy unbound family, exactly as every version below the floor derives.
      A Platform pin gap can then never stall the lanes.
    * ``enforce``: defer the lane until a pin lands. An unbound family at a
      binding version is one a miner could have precomputed from public ids.

    A **consensus knob** like ``koth_confirmation_seeds``: validators on
    different postures derive different seed sets for the same ledger. Read
    from ``VALIDATOR_CRN_BLOCK_BINDING_POSTURE``. The pin *mismatch* refusal
    (a bound seed that does not re-derive) is not a posture; it always
    refuses."""

    top5_max_confirmation_seeds: int
    """Hard ceiling on the variance-sized continual shared-seed target."""

    top5_catch_up_rate: int
    """Missing seeds a new top-five entrant may catch up per claimed round."""

    top5_max_cohort_size: int
    """Ceiling on the operator-requested continual retest cohort this validator
    will plan for. The depth itself is the platform operator's call, arriving on
    each ledger read as ``continual_retest_cohort_size``; this only bounds how
    far a validator will follow it, so a misconfigured or hostile platform
    cannot spend a validator's whole cycle on rescores. Not a consensus knob:
    membership is re-derived and enforced by the platform at lease time, and
    emissions are the top five at any cohort size."""

    miner_emission_share: float
    """Fallback share of miner emission released through KOTH; the remainder is
    burned. ``1.0`` releases all of it. The live share comes from the platform
    ledger's ``burn_share``; this is what the fold uses when that field is absent
    or invalid."""

    burn_hotkey: str | None
    """Local-network burn target, or None to resolve the registered owner each
    epoch on Finney. Never submit with an unresolved production destination."""

    min_stake_tao: float
    """Minimum stake (TAO) this validator expects on its own hotkey before it
    submits weights. ``0`` disables the check. A companion to the
    ``validator_permit`` self-check: on a real
    network a permit implies stake, but the stake read gives an early, explicit
    log line when the hotkey has demonstrably fallen below the threshold."""

    # --- Cadence / limits ---
    sweep_seconds: int
    """Seconds between scoring sweeps — how fast the ``evaluating`` queue drains.

    Decoupled from ``epoch_seconds`` so scoring latency isn't the (much longer)
    weight-set cadence: a submission is picked up within ~one sweep, while
    weights are still only pushed every ``epoch_seconds``. Keep this <=
    ``epoch_seconds``."""

    epoch_seconds: int
    """Minimum seconds between on-chain weight submissions (the weight-set
    cadence). Weights are recomputed from the durable ledger and pushed no more
    often than this. The worker also reads the subnet's on-chain
    ``weights_rate_limit`` each epoch and stretches the effective cadence to
    whichever is longer, so this value is a floor, not a promise — the loop
    never knowingly fights the chain's rate limiter."""

    queue_limit: int
    """Max agents to pull from ``/validator/job`` per sweep."""

    dittobench_poll_seconds: float
    """Interval between ``/v1/runs/{id}`` polls."""

    dittobench_timeout_seconds: float
    """Hard cap on a single agent's dittobench run (build is slow at full)."""

    http_timeout_seconds: float
    """Per-request timeout for platform + dittobench HTTP calls."""

    treasury_approval_file: str | None = None
    treasury_approved_policy_digest: str | None = None
    treasury_collector_policy_digest: str | None = None
    """Default-absent public proof and two immutable deployment pins; no signer."""

    scorer_require_binary_provenance: bool = False
    """Whether the pinned scorer revision must prove its identity from its binary.

    Committed next to the dittobench-api pin in ``docker-compose.yml`` and moved
    with it (``VALIDATOR_SCORER_REQUIRE_BINARY_PROVENANCE``). An environment
    variable states what an operator believes is running; only a value linked
    into the binary states what *is* running, and the two diverge precisely when
    a container is recreated against a cached image. Enable it for a pin whose
    scorer stamps its revision at build time; leave it off for an older pin,
    which could never satisfy it."""

    platform_inference_base_url: str = ""
    """Base URL the platform mints ticket inference URLs from.

    The platform serves its inference plane under its own public hostname
    (``DITTO_INFERENCE_PUBLIC_BASE_URL``), which need not equal the API host a
    validator posts jobs and scores to. When set, it joins ``platform_api_url``
    in a two-entry allowlist for a ticket's exchange URL, so a malicious ticket
    still cannot redirect a grant exchange to a host of its choosing. Empty
    means "same host as the API", which is the historical behaviour."""

    coding_shadow_enabled: bool = False
    """Run the separate shadow coding worker. Disabled by default."""

    coding_shadow_instance_id: str = ""
    """Stable, non-secret instance identity used by the exclusive claim ledger."""

    coding_shadow_run_id: UUID | None = None
    """Exact shadow run this worker instance is allowed to claim."""

    coding_shadow_poll_seconds: float = 10.0
    """Idle polling interval for the separate shadow coding queue."""

    coding_executor_remote_enabled: bool = False
    """Use the dedicated executor mTLS control plane. Disabled by default."""

    coding_executor_connectivity_canary_enabled: bool = False
    """Run one ticketless dedicated-executor readiness probe at startup."""

    coding_executor_base_url: str = ""
    """Exact private IPv4 HTTPS executor origin on fixed port 9443."""

    coding_executor_ca_path: str = ""
    """Absolute path to the dedicated executor CA certificate."""

    coding_executor_client_cert_path: str = ""
    """Absolute path to the validator client certificate."""

    coding_executor_client_key_path: str = ""
    """Absolute path to the validator client private key."""

    coding_executor_timeout_seconds: float = 30.0
    """Hard transport timeout for the dedicated executor mTLS client."""

    coding_canary_enabled: bool = False
    """Run the public certification canary after a score commit. Disabled by default."""

    coding_canary_poll_seconds: float = 10.0
    """Idle polling interval for the public certification canary worker."""

    # --- Cathedral Dedicated SEV-SNP enclave attestation verifier (Phase 1) ---
    cathedral_attestation_mode: str = "off"
    """``off`` (default), ``shadow`` (verify and log verdict without blocking),
    or ``enforce`` (fail closed on missing or invalid SEV-SNP attestation)."""

    cathedral_cert_bundle_path: str = ""
    """Absolute path to PEM bundle containing AMD ARK, ASK, and VCEK certs."""

    cathedral_approved_measurements_path: str = ""
    """Absolute path to signed ``cathedral_sealed_hotels_v1`` JSON release."""

    cathedral_measurements_pubkey_hex: str = (
        "fce2eb94433c0d0766be0c9c186de252e7fa99d6956ff1850f3159af6002e358"
    )
    """Pinned Ed25519 public key (hex) for Cathedral signed measurement releases."""

    cathedral_ark_sha256: str = (
        "4c6598d19c18719c5dfd4a7d335f674e5bfe1d8f800cea2cf270c10d103db2f1"
    )
    """Pinned SHA-256 fingerprint (DER) of the AMD Genoa ARK certificate."""

    cathedral_egress_policy_sha256: str = ""
    """Expected SHA-256 of the Dedicated Hotel egress policy bound in REPORT_DATA."""

    liveness_watchdog_seconds: float = 600.0
    """Exit the worker (code 70) after this long without a heartbeat attempt.

    Docker's ``restart: unless-stopped`` then recovers it. Keep this well under
    Platform's 15-minute treasury fleet freshness. ``0`` disables the watchdog.
    See :mod:`ditto.validator.liveness`."""

    # --- Competition-track split (scalable, retirable registry) ---
    track_shares_bps: dict[str, int] = field(
        default_factory=lambda: dict(TRACK_SHARES_BPS)
    )
    """Compiled fallback per-track emission split in basis points. The live split
    comes from the platform ledger's ``track_shares_bps``; this is what the fold
    uses when that field is absent or invalid (see
    ``weights.resolve_track_shares``). v1 ships memory at the full pool, coding
    and router at 0 — a single-track registry that reproduces today's fold
    byte-for-byte. Not env-tunable: a per-validator override would fork
    consensus, so the split moves only by shipping a release or by the
    platform serving the field to the whole fleet at once."""

    router_track_state: str = "shadow"
    """Lifecycle state of the router track (``shadow``/``active``/``retiring``/
    ``retired``). ``shadow`` (v1) folds and logs a router vector every cycle but
    contributes zero emission; promotion flips this to ``active``. Compiled-only
    for consensus safety."""

    router_weight_eligible: bool = False
    """Whether the router track may contribute emissions. ``False`` throughout the
    shadow rollout — nothing the router folds touches the chain until this and
    ``router_track_state`` are promoted together."""

    router_rank_shares: tuple[float, ...] = ROUTER_RANK_SHARES
    """Relative emission slice per ranked router miner (champion first). Only
    ratios matter — ``blend_track_weights`` normalizes the router vector to the
    track's bps share — so these need not sum to one. Inert while the router
    track is shadow / not eligible."""

    router_ledger_read_enabled: bool = False
    """Whether the worker reads the published router ledger from the platform.

    ``False`` (default) keeps the worker on :class:`EmptyRouterLedgerSource`, so
    the fold is byte-identical to folding no router track at all — the safe v1
    shadow default. Setting ``VALIDATOR_ROUTER_LEDGER_READ_ENABLED=true`` swaps in
    :class:`PlatformRouterLedgerSource`, which reads the shadow ledger the
    offloaded scorer publishes (via ``GET /scoring/router-ledger``) and folds it.
    This flips *reading* on only; the track stays shadow
    (``router_weight_eligible=False``), so a read ledger still contributes zero
    emission. It is intentionally env-tunable — unlike the consensus-critical
    ``router_track_state`` — because turning the read on changes no chain output,
    only which ledger the (already zero-weighted) router fold logs and measures."""

    generator_track_state: str = "active"
    """Lifecycle state of the generator-competition track. Compiled-only for
    consensus safety, like ``router_track_state``.

    ``active`` since protocol 33. That alone pays nothing: the track's share
    comes from the platform-governed ``track_shares_bps`` and the compiled
    default gives it 0 bps, and the fold pays only ledger entries Platform
    marked ``weight_eligible`` (which it does only under generator settings
    ``mode=enforce``). A generator share with no eligible entry falls back to
    the memory track (see ``Track.unclaimed_share_to``), so until an operator
    both serves a share and enforces the ledger the vector is byte-identical to
    the memory-only fold."""

    generator_weight_eligible: bool = True
    """Whether the generator track may contribute emissions. Promoted with
    ``generator_track_state`` in protocol 33; inert until Platform serves a
    nonzero generator share and weight-eligible ledger entries."""

    generator_rank_shares: tuple[float, ...] = GENERATOR_RANK_SHARES
    """Relative emission slice per ranked generator miner (best first). Flatter
    than the agent curve: discriminating cases are a shared good, and several
    generators finding different blind spots is the goal. Inert while shadow."""

    generator_ledger_read_enabled: bool = True
    """Whether the worker reads the generator ledger from the platform
    (``VALIDATOR_GENERATOR_LEDGER_READ_ENABLED``, default on since protocol 33).
    Required while the track is weight-eligible: a validator that does not read
    the ledger would fold an empty generator vector and pay a governed
    generator share to memory while the rest of the fleet pays generators."""

    model_context_track_state: str = "shadow"
    """Lifecycle state of the model_context (CPM) track. Compiled-only for
    consensus safety. ``shadow``: folded and logged every epoch, 0 emission.
    Paying it is a later owner step (contract section 7): add it to Platform's
    ``PAYABLE_TRACKS``, bump the heartbeat protocol with a gate, and set a
    share."""

    model_context_weight_eligible: bool = False
    """Whether the model_context track may contribute emissions. ``False``
    while the track is in shadow."""

    model_context_rank_shares: tuple[float, ...] = MODEL_CONTEXT_RANK_SHARES
    """Fallback payout curve when the ledger serves no usable ``rank_shares``.
    Inert while shadow."""

    model_context_ledger_read_enabled: bool = True
    """Whether the worker reads ``GET /scoring/model-context-ledger``
    (``VALIDATOR_MODEL_CONTEXT_LEDGER_READ_ENABLED``, default on). Reading
    changes no chain output while the track is shadow: a failed or disabled
    read folds an empty ledger."""

    model_training_track_state: str = "shadow"
    """Lifecycle state of the model_training (Data + Methodology + Weights)
    track. Ships ``shadow`` at 0 bps."""

    model_training_weight_eligible: bool = False
    """Whether model_training may contribute emissions. ``False`` in shadow."""

    model_training_rank_shares: tuple[float, ...] = MODEL_TRAINING_RANK_SHARES
    """Fallback payout curve when the ledger serves no usable ``rank_shares``."""

    model_training_ledger_read_enabled: bool = True
    """Whether the worker reads ``GET /scoring/model-training-ledger``
    (``VALIDATOR_MODEL_TRAINING_LEDGER_READ_ENABLED``, default on)."""

    def __post_init__(self) -> None:
        """Fail loud at boot on a genuinely misconfigured router split.

        ``compute_router_weights`` degrades malformed ``router_rank_shares`` to an
        empty vector at fold time (fail-closed on the consensus path, never a
        crash), which would silently zero the router track. To keep a real
        misconfiguration from hiding behind that runtime backstop, reject an
        empty or non-finite/≤0 share here — a boot-time ``ValidatorConfigError``
        is visible, a silently-inert track is not."""
        if not self.router_rank_shares:
            raise ValidatorConfigError("router_rank_shares must be non-empty")
        if any(
            not math.isfinite(share) or share <= 0.0
            for share in self.router_rank_shares
        ):
            raise ValidatorConfigError(
                "router_rank_shares must contain only finite positive values, got "
                f"{self.router_rank_shares!r}"
            )
        if not self.generator_rank_shares or any(
            not math.isfinite(share) or share <= 0.0
            for share in self.generator_rank_shares
        ):
            raise ValidatorConfigError(
                "generator_rank_shares must be non-empty finite positive values, "
                f"got {self.generator_rank_shares!r}"
            )
        if not self.model_context_rank_shares or any(
            not math.isfinite(share) or share <= 0.0
            for share in self.model_context_rank_shares
        ):
            raise ValidatorConfigError(
                "model_context_rank_shares must be non-empty finite positive "
                f"values, got {self.model_context_rank_shares!r}"
            )
        if self.generator_weight_eligible and not self.generator_ledger_read_enabled:
            # Eligibility without the ledger read would fold an empty ledger
            # and pay a governed generator share to memory while the rest of
            # the fleet pays generators: a consensus split, so refuse to boot.
            raise ValidatorConfigError(
                "generator_weight_eligible requires generator_ledger_read_enabled; "
                "unset VALIDATOR_GENERATOR_LEDGER_READ_ENABLED (default true)"
            )
        if (
            self.model_context_weight_eligible
            and not self.model_context_ledger_read_enabled
        ):
            # Same consensus-split hazard as the generator track: an eligible
            # model_context track that cannot read its ledger would fold
            # nothing while the rest of the fleet pays its share.
            raise ValidatorConfigError(
                "model_context_weight_eligible requires "
                "model_context_ledger_read_enabled; unset "
                "VALIDATOR_MODEL_CONTEXT_LEDGER_READ_ENABLED (default true)"
            )
        if not self.model_training_rank_shares or any(
            not math.isfinite(share) or share <= 0.0
            for share in self.model_training_rank_shares
        ):
            raise ValidatorConfigError(
                "model_training_rank_shares must be non-empty finite positive "
                f"values, got {self.model_training_rank_shares!r}"
            )
        if (
            self.model_training_weight_eligible
            and not self.model_training_ledger_read_enabled
        ):
            raise ValidatorConfigError(
                "model_training_weight_eligible requires "
                "model_training_ledger_read_enabled; unset "
                "VALIDATOR_MODEL_TRAINING_LEDGER_READ_ENABLED (default true)"
            )

    def signing_source_present(self) -> bool:
        """Whether a usable signing key source is configured (wallet files)."""
        return bool(self.wallet_name and self.wallet_hotkey)


def _require(name: str, value: str) -> str:
    if not value:
        raise ValidatorConfigError(f"{name} is required")
    return value


CRN_BLOCK_BINDING_POSTURES: frozenset[str] = frozenset({"observe", "enforce"})
"""Accepted ``VALIDATOR_CRN_BLOCK_BINDING_POSTURE`` values."""


def _parse_crn_block_binding_posture() -> str:
    """``observe`` unless the operator explicitly opts the validator into
    ``enforce``; anything else is a typed configuration error, not a silent
    fallback to either posture."""
    raw = os.environ.get("VALIDATOR_CRN_BLOCK_BINDING_POSTURE", "observe")
    posture = raw.strip().lower()
    if posture not in CRN_BLOCK_BINDING_POSTURES:
        raise ValidatorConfigError(
            "VALIDATOR_CRN_BLOCK_BINDING_POSTURE must be one of "
            f"{sorted(CRN_BLOCK_BINDING_POSTURES)}, got {raw!r}"
        )
    return posture


def _parse_float(name: str, default: str) -> float:
    """Parse a float env var into a typed ``ValidatorConfigError`` on garbage."""
    raw = os.environ.get(name, default)
    try:
        return float(raw)
    except ValueError as e:
        raise ValidatorConfigError(f"{name} must be a number, got {raw!r}") from e


def check_validator_compatibility_config(expected_epoch: str) -> None:
    """Fail closed when deployment and image compatibility epochs differ."""
    if expected_epoch != str(VALIDATOR_COMPATIBILITY_EPOCH):
        raise ValidatorConfigError(
            "validator compatibility epoch mismatch: image is "
            f"{VALIDATOR_COMPATIBILITY_EPOCH}, deployment expects {expected_epoch}"
        )


def parse_validator_config_from_env() -> ValidatorConfig:
    """Build a :class:`ValidatorConfig` from ``VALIDATOR_*`` / ``PYLON_*`` env.

    Raises:
        ValidatorConfigError: When a required value is missing, no signing
            source is configured, or ``run_size`` is invalid.
    """
    expected_compatibility_epoch = os.environ.get(
        "VALIDATOR_EXPECTED_COMPATIBILITY_EPOCH",
        str(VALIDATOR_COMPATIBILITY_EPOCH),
    )
    check_validator_compatibility_config(expected_compatibility_epoch)

    run_size = os.environ.get("VALIDATOR_RUN_SIZE", "full")
    if run_size not in {"small", "medium", "full"}:
        raise ValidatorConfigError(
            f"VALIDATOR_RUN_SIZE must be small|medium|full, got {run_size!r}"
        )

    # Mock mode bypasses dittobench-api, so its URL is optional (local
    # end-to-end plumbing without a scoring engine).
    _truthy = {"1", "true", "yes"}
    dittobench_mock = os.environ.get("VALIDATOR_DITTOBENCH_MOCK", "").lower() in _truthy

    # Every validator both scores and sets weights (the one-validator-type model),
    # so all of it is required: dittobench-api for scoring (unless mock) and the
    # Pylon identity + token for put_weights.
    dittobench_api_url = os.environ.get("VALIDATOR_DITTOBENCH_API_URL", "")
    if not dittobench_mock:
        _require("VALIDATOR_DITTOBENCH_API_URL", dittobench_api_url)
    stack_probe_timeout_seconds = _parse_float(
        "VALIDATOR_STACK_PROBE_TIMEOUT_SECONDS", "2"
    )
    if (
        not math.isfinite(stack_probe_timeout_seconds)
        or stack_probe_timeout_seconds <= 0
        or stack_probe_timeout_seconds > 10
    ):
        raise ValidatorConfigError(
            "VALIDATOR_STACK_PROBE_TIMEOUT_SECONDS must be in (0, 10]"
        )
    stack_health_cache_seconds = _parse_float(
        "VALIDATOR_STACK_HEALTH_CACHE_SECONDS", "60"
    )
    if (
        not math.isfinite(stack_health_cache_seconds)
        or stack_health_cache_seconds < 0
        or stack_health_cache_seconds > 3600
    ):
        raise ValidatorConfigError(
            "VALIDATOR_STACK_HEALTH_CACHE_SECONDS must be in [0, 3600]"
        )
    liveness_watchdog_seconds = _parse_float(
        "VALIDATOR_LIVENESS_WATCHDOG_SECONDS", "600"
    )
    if not math.isfinite(liveness_watchdog_seconds) or not (
        liveness_watchdog_seconds == 0 or 120 <= liveness_watchdog_seconds <= 840
    ):
        raise ValidatorConfigError(
            "VALIDATOR_LIVENESS_WATCHDOG_SECONDS must be 0 (disabled) or in [120, 840]"
        )
    capabilities_timeout_seconds = _parse_float(
        "VALIDATOR_DITTOBENCH_CAPABILITIES_TIMEOUT_SECONDS", "3"
    )
    if (
        not math.isfinite(capabilities_timeout_seconds)
        or capabilities_timeout_seconds <= 0
        or capabilities_timeout_seconds > 10
    ):
        raise ValidatorConfigError(
            "VALIDATOR_DITTOBENCH_CAPABILITIES_TIMEOUT_SECONDS must be in (0, 10]"
        )

    # Committed beside the dittobench-api pin, so it moves with the pin instead
    # of being an operator tuning knob.
    scorer_require_binary_provenance = (
        os.environ.get("VALIDATOR_SCORER_REQUIRE_BINARY_PROVENANCE", "").lower()
        in _truthy
    )

    # One Pylon token guards both the open-access reads and the identity write, so
    # the worker uses it for the permit self-check and for put_weights.
    pylon_identity_name = os.environ.get("PYLON_IDENTITY_NAME", "")
    pylon_token = os.environ.get("PYLON_TOKEN", "")
    _require("PYLON_IDENTITY_NAME", pylon_identity_name)
    _require("PYLON_TOKEN", pylon_token)

    validator_hotkey = _require(
        "VALIDATOR_HOTKEY", os.environ.get("VALIDATOR_HOTKEY", "")
    )
    subtensor_network = os.environ.get("SUBTENSOR_NETWORK", "finney")
    # Production owner hotkeys can rotate. Verify the chain's owner hotkey is in
    # the metagraph used to filter registered miners. Only explicit local aliases
    # or loopback endpoints self-target the local owner validator.
    burn_hotkey = (
        validator_hotkey if _is_local_subtensor_network(subtensor_network) else None
    )

    # All KOTH + ATH mechanism values are frozen (the KOTH_* module constants),
    # not env, so every validator folds identically.
    min_stake_tao = _parse_float("VALIDATOR_MIN_STAKE_TAO", "0")
    if not math.isfinite(min_stake_tao) or min_stake_tao < 0:
        raise ValidatorConfigError(
            f"VALIDATOR_MIN_STAKE_TAO must be a finite number >= 0, got {min_stake_tao}"
        )

    platform_api_url = _require(
        "VALIDATOR_PLATFORM_API_URL",
        os.environ.get("VALIDATOR_PLATFORM_API_URL", "http://localhost:8000"),
    )
    benchmark_capacity = int(os.environ.get("VALIDATOR_BENCHMARK_CAPACITY", "1"))
    # Compose passes an empty value when the operator sets none; treat it like
    # unset so a host sized below 7 slots derives a capacity it can accept.
    longmem_raw = os.environ.get("VALIDATOR_LONGMEM_CAPACITY", "").strip()
    longmem_capacity = (
        int(longmem_raw) if longmem_raw else (benchmark_capacity + 1) // 2
    )
    coding_shadow_enabled = (
        os.environ.get("VALIDATOR_CODING_SHADOW_ENABLED", "false").lower() in _truthy
    )
    coding_shadow_instance_id = os.environ.get(
        "VALIDATOR_CODING_SHADOW_INSTANCE_ID", ""
    ).strip()
    coding_shadow_run_id_raw = os.environ.get(
        "VALIDATOR_CODING_SHADOW_RUN_ID", ""
    ).strip()
    try:
        coding_shadow_run_id = (
            UUID(coding_shadow_run_id_raw) if coding_shadow_run_id_raw else None
        )
    except ValueError as error:
        raise ValidatorConfigError(
            "VALIDATOR_CODING_SHADOW_RUN_ID must be a UUID"
        ) from error
    if coding_shadow_run_id is not None and coding_shadow_run_id.int == 0:
        raise ValidatorConfigError("VALIDATOR_CODING_SHADOW_RUN_ID must not be nil")
    coding_shadow_poll_seconds = (
        _parse_float("VALIDATOR_CODING_SHADOW_POLL_SECONDS", "10")
        if coding_shadow_enabled
        else 10.0
    )
    coding_executor_remote_enabled = (
        os.environ.get("VALIDATOR_CODING_EXECUTOR_REMOTE_ENABLED", "false").lower()
        in _truthy
    )
    coding_executor_connectivity_canary_enabled = (
        os.environ.get(
            "VALIDATOR_CODING_EXECUTOR_CONNECTIVITY_CANARY_ENABLED", "false"
        ).lower()
        in _truthy
    )
    coding_executor_base_url = os.environ.get(
        "VALIDATOR_CODING_EXECUTOR_BASE_URL", ""
    ).strip()
    coding_executor_ca_path = os.environ.get(
        "VALIDATOR_CODING_EXECUTOR_CA_PATH", ""
    ).strip()
    coding_executor_client_cert_path = os.environ.get(
        "VALIDATOR_CODING_EXECUTOR_CLIENT_CERT_PATH", ""
    ).strip()
    coding_executor_client_key_path = os.environ.get(
        "VALIDATOR_CODING_EXECUTOR_CLIENT_KEY_PATH", ""
    ).strip()
    coding_executor_timeout_raw = os.environ.get(
        "VALIDATOR_CODING_EXECUTOR_TIMEOUT_SECONDS", ""
    ).strip()
    coding_executor_timeout_seconds = (
        _parse_float("VALIDATOR_CODING_EXECUTOR_TIMEOUT_SECONDS", "30")
        if (
            coding_executor_remote_enabled
            or coding_executor_connectivity_canary_enabled
        )
        else 30.0
    )
    coding_canary_enabled = (
        os.environ.get("VALIDATOR_CODING_CANARY_ENABLED", "false").lower() in _truthy
    )
    coding_canary_poll_seconds = (
        _parse_float("VALIDATOR_CODING_CANARY_POLL_SECONDS", "10")
        if coding_canary_enabled
        else 10.0
    )
    config = ValidatorConfig(
        treasury_approval_file=os.environ.get(
            "DITTO_TREASURY_SHADOW_APPROVAL_FILE", ""
        ).strip()
        or None,
        treasury_approved_policy_digest=os.environ.get(
            "DITTO_TREASURY_APPROVED_POLICY_DIGEST", ""
        ).strip()
        or None,
        treasury_collector_policy_digest=os.environ.get(
            "DITTO_TREASURY_COLLECTOR_POLICY_DIGEST", ""
        ).strip()
        or None,
        platform_api_url=platform_api_url,
        platform_inference_base_url=(
            os.environ.get("VALIDATOR_PLATFORM_INFERENCE_BASE_URL", "").strip()
            or platform_api_url
        ),
        dittobench_api_url=dittobench_api_url,
        dittobench_capabilities_timeout_seconds=capabilities_timeout_seconds,
        dittobench_control_token=os.environ.get(
            "VALIDATOR_DITTOBENCH_CONTROL_TOKEN", ""
        ).strip(),
        run_size=run_size,
        dittobench_mock=dittobench_mock,
        benchmark_capacity=benchmark_capacity,
        longmem_capacity=longmem_capacity,
        resource_ceilings=parse_resource_ceilings_from_env(),
        inference_proxy_required=(
            os.environ.get("VALIDATOR_INFERENCE_PROXY_REQUIRED", "false").lower()
            in _truthy
        ),
        sandbox_docker_probe_url=os.environ.get(
            "VALIDATOR_SANDBOX_DOCKER_PROBE_URL", ""
        ),
        pylon_probe_url=os.environ.get("VALIDATOR_PYLON_PROBE_URL", ""),
        stack_probe_timeout_seconds=stack_probe_timeout_seconds,
        stack_health_cache_seconds=stack_health_cache_seconds,
        liveness_watchdog_seconds=liveness_watchdog_seconds,
        validator_hotkey=validator_hotkey,
        wallet_name=os.environ.get("VALIDATOR_WALLET_NAME") or None,
        wallet_hotkey=os.environ.get("VALIDATOR_WALLET_HOTKEY") or None,
        netuid=int(os.environ.get("NETUID", "118")),
        pylon_url=os.environ.get("PYLON_URL", "http://localhost:8001"),
        pylon_identity_name=pylon_identity_name,
        pylon_token=pylon_token or None,
        subtensor_network=subtensor_network,
        koth_margin=KOTH_MARGIN,
        koth_tail_size=KOTH_TAIL_SIZE,
        koth_rank_shares=KOTH_RANK_SHARES,
        koth_dethrone_z=KOTH_DETHRONE_Z,
        koth_confirmation_seeds=KOTH_CONFIRMATION_SEEDS,
        crn_block_binding_posture=_parse_crn_block_binding_posture(),
        top5_max_confirmation_seeds=TOP5_MAX_CONFIRMATION_SEEDS,
        top5_catch_up_rate=TOP5_CATCH_UP_RATE,
        top5_max_cohort_size=TOP5_MAX_COHORT_SIZE,
        miner_emission_share=MINER_EMISSION_SHARE,
        burn_hotkey=burn_hotkey,
        min_stake_tao=min_stake_tao,
        sweep_seconds=int(os.environ.get("VALIDATOR_SWEEP_SECONDS", "30")),
        epoch_seconds=int(os.environ.get("VALIDATOR_EPOCH_SECONDS", "3600")),
        queue_limit=int(os.environ.get("VALIDATOR_QUEUE_LIMIT", "50")),
        dittobench_poll_seconds=float(
            os.environ.get("VALIDATOR_DITTOBENCH_POLL_SECONDS", "10")
        ),
        dittobench_timeout_seconds=float(
            os.environ.get(
                "VALIDATOR_DITTOBENCH_TIMEOUT_SECONDS",
                str(runtime_envelope().run_wall_seconds),
            )
        ),
        http_timeout_seconds=float(
            os.environ.get("VALIDATOR_HTTP_TIMEOUT_SECONDS", "30")
        ),
        scorer_require_binary_provenance=scorer_require_binary_provenance,
        coding_shadow_enabled=coding_shadow_enabled,
        coding_shadow_instance_id=coding_shadow_instance_id,
        coding_shadow_run_id=coding_shadow_run_id,
        coding_shadow_poll_seconds=coding_shadow_poll_seconds,
        coding_executor_remote_enabled=coding_executor_remote_enabled,
        coding_executor_connectivity_canary_enabled=(
            coding_executor_connectivity_canary_enabled
        ),
        coding_executor_base_url=coding_executor_base_url,
        coding_executor_ca_path=coding_executor_ca_path,
        coding_executor_client_cert_path=coding_executor_client_cert_path,
        coding_executor_client_key_path=coding_executor_client_key_path,
        coding_executor_timeout_seconds=coding_executor_timeout_seconds,
        coding_canary_enabled=coding_canary_enabled,
        coding_canary_poll_seconds=coding_canary_poll_seconds,
        cathedral_attestation_mode=os.environ.get(
            "VALIDATOR_CATHEDRAL_ATTESTATION_MODE", "off"
        )
        .strip()
        .lower(),
        cathedral_cert_bundle_path=os.environ.get(
            "VALIDATOR_CATHEDRAL_CERT_BUNDLE_PATH", ""
        ).strip(),
        cathedral_approved_measurements_path=os.environ.get(
            "VALIDATOR_CATHEDRAL_APPROVED_MEASUREMENTS_PATH", ""
        ).strip(),
        cathedral_measurements_pubkey_hex=os.environ.get(
            "VALIDATOR_CATHEDRAL_MEASUREMENTS_PUBKEY_HEX",
            "fce2eb94433c0d0766be0c9c186de252e7fa99d6956ff1850f3159af6002e358",
        )
        .strip()
        .lower(),
        cathedral_ark_sha256=os.environ.get(
            "VALIDATOR_CATHEDRAL_ARK_SHA256",
            "4c6598d19c18719c5dfd4a7d335f674e5bfe1d8f800cea2cf270c10d103db2f1",
        )
        .strip()
        .lower(),
        cathedral_egress_policy_sha256=os.environ.get(
            "VALIDATOR_CATHEDRAL_EGRESS_POLICY_SHA256", ""
        )
        .strip()
        .lower(),
        router_ledger_read_enabled=(
            os.environ.get("VALIDATOR_ROUTER_LEDGER_READ_ENABLED", "false").lower()
            in _truthy
        ),
        generator_ledger_read_enabled=(
            os.environ.get("VALIDATOR_GENERATOR_LEDGER_READ_ENABLED", "true").lower()
            in _truthy
        ),
        model_context_ledger_read_enabled=(
            os.environ.get(
                "VALIDATOR_MODEL_CONTEXT_LEDGER_READ_ENABLED", "true"
            ).lower()
            in _truthy
        ),
        model_training_ledger_read_enabled=(
            os.environ.get(
                "VALIDATOR_MODEL_TRAINING_LEDGER_READ_ENABLED", "true"
            ).lower()
            in _truthy
        ),
    )
    if not config.signing_source_present():
        raise ValidatorConfigError(
            "no signing key: set VALIDATOR_WALLET_NAME + VALIDATOR_WALLET_HOTKEY"
        )
    if not 1 <= config.benchmark_capacity <= 8:
        raise ValidatorConfigError("VALIDATOR_BENCHMARK_CAPACITY must be in [1, 8]")
    if not 0 <= config.longmem_capacity <= 4:
        raise ValidatorConfigError("VALIDATOR_LONGMEM_CAPACITY must be in [0, 4]")
    if config.longmem_capacity > (config.benchmark_capacity + 1) // 2:
        raise ValidatorConfigError(
            "VALIDATOR_LONGMEM_CAPACITY cannot exceed half rounded up of "
            "VALIDATOR_BENCHMARK_CAPACITY"
        )
    if config.coding_shadow_enabled and (
        not config.coding_shadow_instance_id
        or config.coding_shadow_run_id is None
        or len(config.coding_shadow_instance_id.encode()) > 128
        or any(
            character.isspace() or not character.isprintable()
            for character in config.coding_shadow_instance_id
        )
        or not 32 <= len(config.dittobench_control_token.encode()) <= 256
        or not all(
            character.isascii() and (character.isalnum() or character in "_-")
            for character in config.dittobench_control_token
        )
    ):
        raise ValidatorConfigError(
            "enabled shadow coding requires an exact run ID, stable instance ID, "
            "and control token"
        )
    if config.coding_shadow_enabled and (
        not math.isfinite(config.coding_shadow_poll_seconds)
        or not 1 <= config.coding_shadow_poll_seconds <= 300
    ):
        raise ValidatorConfigError(
            "VALIDATOR_CODING_SHADOW_POLL_SECONDS must be in [1, 300]"
        )
    coding_executor_paths = (
        config.coding_executor_ca_path,
        config.coding_executor_client_cert_path,
        config.coding_executor_client_key_path,
    )
    coding_executor_settings_present = bool(
        config.coding_executor_base_url
        or any(coding_executor_paths)
        or coding_executor_timeout_raw
    )
    coding_executor_profile_enabled = (
        config.coding_executor_remote_enabled
        or config.coding_executor_connectivity_canary_enabled
    )
    if not coding_executor_profile_enabled and coding_executor_settings_present:
        raise ValidatorConfigError(
            "coding executor settings require an explicit executor gate"
        )
    if coding_executor_profile_enabled and (
        not _is_private_coding_executor_url(config.coding_executor_base_url)
        or any(not path or not os.path.isabs(path) for path in coding_executor_paths)
        or len(set(coding_executor_paths)) != 3
        or not math.isfinite(config.coding_executor_timeout_seconds)
        or not 1 <= config.coding_executor_timeout_seconds <= 300
    ):
        raise ValidatorConfigError(
            "enabled coding executor profile requires one private :9443 origin, "
            "three distinct absolute mTLS paths, and timeout in [1, 300]"
        )
    if config.coding_executor_remote_enabled and not config.coding_shadow_enabled:
        raise ValidatorConfigError(
            "remote coding execution requires the shadow coding gate"
        )
    if config.coding_executor_connectivity_canary_enabled and (
        config.coding_executor_remote_enabled or config.coding_shadow_enabled
    ):
        raise ValidatorConfigError(
            "coding executor connectivity canary must be ticketless and exclusive"
        )
    if config.coding_canary_enabled and (
        not 32 <= len(config.dittobench_control_token.encode()) <= 256
        or not all(
            character.isascii() and (character.isalnum() or character in "_-")
            for character in config.dittobench_control_token
        )
        or not math.isfinite(config.coding_canary_poll_seconds)
        or not 1 <= config.coding_canary_poll_seconds <= 300
    ):
        raise ValidatorConfigError(
            "enabled coding canary requires a control token and poll in [1, 300]"
        )
    if config.cathedral_attestation_mode not in {"off", "shadow", "enforce"}:
        raise ValidatorConfigError(
            "VALIDATOR_CATHEDRAL_ATTESTATION_MODE must be off, shadow, or enforce"
        )
    if config.cathedral_attestation_mode != "off" and (
        not config.cathedral_cert_bundle_path
        or not os.path.isabs(config.cathedral_cert_bundle_path)
        or not config.cathedral_approved_measurements_path
        or not os.path.isabs(config.cathedral_approved_measurements_path)
        or len(config.cathedral_egress_policy_sha256) != 64
        or any(
            character not in "0123456789abcdef"
            for character in config.cathedral_egress_policy_sha256
        )
    ):
        raise ValidatorConfigError(
            "cathedral attestation verification requires absolute "
            "VALIDATOR_CATHEDRAL_CERT_BUNDLE_PATH and "
            "VALIDATOR_CATHEDRAL_APPROVED_MEASUREMENTS_PATH, and a "
            "64-hex VALIDATOR_CATHEDRAL_EGRESS_POLICY_SHA256"
        )
    return config
