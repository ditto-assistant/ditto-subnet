"""Deterministic identity for the validator code installed in this process."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ditto import __version__

# v15 adds ``capabilities.scorer_benchmarks.probe``: the evidence behind the
# scorer status rather than the conclusion drawn from it. The signing bytes are
# unchanged (the v11 domain still applies and the field is omitted when absent),
# so the bump exists so the platform can tell a validator that cannot report
# probe evidence from one that reported none. The platform must ship v15
# awareness before validators send it: platforms predating forward-compatible
# JSON parsing reject the extra field before signature verification.
#
# v16 reports a slot from the moment it is claimed, with ``progress`` null until
# there is something to say. Through v15 the worker omitted such a slot from
# ``benchmark_capacity.active`` entirely, so the platform could not tell a slot
# that was seeding from a slot that was free -- and revoked live leases on the
# difference. The signing bytes are unchanged (``progress: null`` serializes
# canonically under the same v11 domain), so the bump exists purely so the
# platform can tell "this validator cannot report a bare claim" from "this
# validator reports none". Same ordering rule as v15, and it matters more here:
# a platform that has not shipped v16 awareness rejects the payload during
# request parsing, never refreshes ``seen_at``, and force-expires the very lease
# this is meant to protect.
# v17 reads the platform's authoritative lease roster off the heartbeat
# *response* and cancels any run whose lease it no longer lists. Nothing about
# the request changes -- the signing bytes are untouched again -- so the bump
# exists purely to negotiate: the platform sends a roster only to a reporter
# that declared 17, which is what keeps a v15 or v16 build on the same fleet
# behaving exactly as it does today. The ordering rule inverts relative to v15
# and v16: because the new field is on the response and the response model does
# not forbid extras, a v17 validator against a pre-v17 platform simply parses
# ``leases`` as absent -- "not answered" -- and cancels nothing. So this side
# can ship first, and the platform half can land whenever it is ready.
#
# v18 removed the validator-local inference sidecars and reports the resulting
# four-component stack identity.  The heartbeat signing domain remains v11.
#
# v19 consumes the optional ``LedgerEntry.efficiency_factor`` field: a bounded
# Bench-v9 multiplier in [0.85, 1.10]. Downside multiplies quality; upside
# closes only ``factor - 1`` of the remaining headroom to 1.0, so imperfect
# quality cannot collapse into a 1.0 tie plateau. The heartbeat request and
# signing bytes are unchanged; this is a capability-negotiation bump. Platform
# must not expose the factor until every recently-live weight-setting validator
# reports v19+, regardless of scorer capability, because an older validator
# still consumes the ledger and would otherwise disagree on KOTH and weights.
# Historical ``efficiency_bonus`` behavior is unchanged.
#
# v20 consumes ``LedgerResponse.tie_weighting_mode=pool`` and averages the
# frozen rank shares occupied by statistically tied recipients. The heartbeat
# signing bytes remain on the v11 domain. Platform must not expose the marker
# until every recently-live weight setter reports v20+, because a v19 validator
# ignores the additive field and would keep submitting the fixed rank vector.
#
# v21 changes the already-additive ``efficiency_factor`` interpretation from a
# continuous quality blend to a lexicographic order: authoritative quality is
# primary, and the adjusted efficiency projection breaks only exact quality
# ties. Platform withholds factors until every recently-live weight setter is
# v21+, preventing v19/v20 validators from applying the superseded ordering.
#
# v22 signs an independent ``confirmation_progress`` list for the bounded
# ``longmem-*`` slots. It is deliberately separate from benchmark capacity:
# LongMemEval and ablation work cannot consume or fabricate ordinary slots.
# Platform must understand v22 before validators emit it because the request
# model forbids unknown fields. The new v22 signing domain binds the complete
# privacy-safe list; v1-v21 signing bytes remain unchanged.
#
# v23 adds a signed, privacy-safe managed-updater status object. The validator
# reads only a read-only updater state mount; it never receives Docker/systemd
# access, W&B credentials, host paths, logs, environment values, or arbitrary
# error strings. The signing domain advances to v23 because the request gains a
# new signed token. Platform must ship the matching parser before validators.
#
# v24 consumes ``LedgerResponse.dethrone_band_mode=headroom_capped`` and caps the
# KOTH indifference band at ``KOTH_CEILING_HEADROOM_SHARE`` of the score the
# challenger can still gain. The heartbeat request and signing bytes are
# unchanged; this is a capability-negotiation bump. Platform must not expose the
# marker until every recently-live weight setter reports v24+, because a v23
# validator ignores the additive field and would keep defending the crown with
# the uncapped band -- a different champion, and so a different weight vector.
#
# v25 consumes unclamped curve-v4 ``efficiency_factor`` values and the
# asymptotic remaining-headroom transform. The heartbeat request and signing
# bytes are unchanged; this is a capability-negotiation bump. Platform must
# not expose a v4 factor until every recently-live weight setter reports
# v25+, because a v21-v24 validator still parses the field as ``[0.85, 1.10]``
# and applies the linear v3 projection -- a different rank order, and so a
# different weight vector. Frozen v3 snapshots stay on the v21 gate.
#
# v26 requires updater telemetry to say whether the separately installed
# checkout self-refresh timer is present, and reports the last successfully
# refreshed canonical revision when available. Older updater-status payloads
# remain valid and signature-compatible because the additive fields are
# nullable and omitted from their canonical JSON.
#
# v27 consumes ``LedgerResponse.crown_mode=incumbent`` and
# ``crown_incumbent_agent_id``: the KOTH fold opens its champion walk from the
# previous epoch pin's champion (resolved through its owner family) instead of
# the earliest lineage anchor, so a senior claimant sitting inside the dethrone
# band no longer retakes the crown on every read. Every other entry still has
# to clear the band over the running champion. The heartbeat request and
# signing bytes are unchanged; this is a capability-negotiation bump. Platform
# must not expose the marker until every recently-live weight setter reports
# v27+, because a v26 validator ignores the additive fields and would keep the
# earliest-lineage walk -- a different champion, and so a different weight
# vector, on exactly the epochs the marker exists to stabilize.
#
# v28 consumes ``LedgerResponse.provisional_incumbent``: under ``crown_mode:
# incumbent``, an epoch pin whose incumbent's artifact is withheld by the
# terminal-review emission gate serves that entry separately from the payable
# ``entries``. The fold adds it to the pool as the crown incumbent, computes
# champion, tail, tie pooling and the score-ceiling cohort exactly as before,
# then burns every share it allocated to that entry instead of renormalizing
# it onto other miners -- the held champion keeps the crown and its slot goes
# unpaid rather than reassigned. The heartbeat request and signing bytes are
# unchanged; this is a capability-negotiation bump. Platform must not filter a
# held incumbent out of the pool until every recently-live weight setter
# reports v28+, because a v27 validator ignores the additive field and would
# crown and pay the runner-up instead.
# v29 consumes ``LedgerResponse.statistical_band_mode=capped``. The marker
# caps paired tie/cohort comparisons and unpaired dethrone/contested bands at
# twice the KOTH margin. A v28 validator ignores the additive marker and folds
# the historical bands, so Platform must withhold it until every recently-live
# weight setter reports v29+. Heartbeat signing bytes are unchanged.
# v30 adds signed exact-policy treasury pin/queued-dispatch capability. Only
# a crypto-approved validator whose actual transport implements both guards
# advertises it. V1 shadow ledgers retain the historical weight fold.
# v31 consumes ``LedgerResponse.rank_shares``, the operator-set payout curve for
# the champion and tail (frozen default 65/14/10/7/4). A v30 validator ignores the
# additive field and folds the frozen curve, so Platform must withhold it until
# every recently-live weight setter reports v31+. Heartbeat signing bytes are
# unchanged.
# v32 announces ``host_specs``: logical/physical CPUs, total RAM, total root
# disk, and architecture, probed once per boot (the screener v6 block). Like the
# weights fold, it changes the signed bytes only when present, so a failed probe
# signs the v23/v27 domain. Platform must accept v32 before validators adopt it.
# v33 folds the ``generator`` track as a paying track. A governed
# ``LedgerResponse.track_shares_bps`` such as ``{memory: 9000, generator: 1000}``
# pays generator ledger entries Platform marked ``weight_eligible``; a generator
# share with no eligible entry falls back to memory instead of burning. A v32
# validator folds the generator track in shadow, so it would burn that share
# instead: Platform must withhold a map naming a nonzero generator share until
# every recently-live weight setter reports v33+ (``TRACK_SHARES_PROTOCOL`` in
# apps/platform/ditto/api_models/track_share_settings.py; the scoring ledger
# serves ``track_shares_bps`` only to a fully-v33 fleet and refuses a sub-33
# requester while a split is served or pinned). Until that Platform setting
# exists and is written, no split is served and v33 folds exactly as v32.
# Heartbeat signing bytes are unchanged.
# v34 consumes ``LedgerResponse.crown_gate``: a challenger dethrones only on the
# paired shared-seed statistic with at least ``min_dethrone_confirmations``
# seeds shared with the champion, and only an entry inside the top
# ``champion_standing_rank`` official places may hold or take the crown (an
# incumbent that falls out hands it to the best-qualified standing entry). A
# v33 validator ignores the additive marker and keeps the ungated walk -- a
# different champion, and so a different weight vector -- so Platform must
# withhold it until every recently-live weight setter reports v34+. Heartbeat
# signing bytes are unchanged.
# v35 consumes ``crown_gate.duel_window_pairs`` and ``LedgerEntry.duel_history``
# (docs/title-duels.md): two bench >= 16 rows dethrone on the sequential title
# duel, the newest pair-masked (season, seed) pairs across dueling seasons
# against a frozen boundary, instead of one season's capped fixed-z test. A
# v34 validator ignores both additive fields and keeps the single-season test
# -- a different champion -- so Platform withholds them until every
# recently-live weight setter reports v35+. v35 also verifies a
# ``seed_scope: "season"`` quorum lease (a dueling season's shared seed, so a
# rotation re-score doubles as duel evidence) by re-deriving its CRN binding;
# Platform issues those only to v35+ validators. Heartbeat signing bytes are
# unchanged.
# v36 consumes ``LedgerResponse.unpaid_fractions`` (#2911): a paid slot whose
# agent has not passed operator board review past its grace window pays
# ``share * (1 - f)`` and burns ``share * f`` after the service bucket is
# reserved, exactly as the protocol-28 provisional incumbent burns its whole
# slot. Crown, rank and the cohort are unchanged. A v35 validator ignores the
# additive field and pays every slot in full -- a different vector -- so
# Platform withholds it until every recently-live weight setter reports v36+.
# Heartbeat signing bytes are unchanged.
# v37 signs a payout receipt with every score (#2661): an additional
# ``SubmitScoreRequest.payout_signature`` over ``ditto-score-payout:v1:{netuid}:
# {validator_hotkey}:{agent_id}:{ticket_deadline}:{run_id}:{miner_hotkey}:{n}``,
# binding the hotkey the score pays and the case count it scored. The score
# signature and its bytes are unchanged, so every deployed reader still verifies
# it, and a v36 validator that sends no receipt is still accepted. Readers enforce
# receipts only from ``MIN_PAYOUT_RECEIPT_BENCH_VERSION`` (shipped unset), which
# an honest fold always satisfies, so Platform gates nothing on v37; it reports
# fleet readiness so the floor can be set once a version's scores all carry one.
# Heartbeat signing bytes are unchanged.
# v38 advertises the Cathedral eval verifier (docs/design/cathedral-eval-offload.md)
# and reports it as the additive ``cathedral_verifier`` heartbeat field
# ``{mode, verified, rejected_by_code, warned_by_code, last_bundle_sha256}``.
# The validator pulls ``GET /validator/cathedral-eval/attestations``, verifies
# every bundle offline against its release-pinned trust anchor
# (``ditto/validator/cathedral_trust.py``), and posts verdicts. Under
# ``VALIDATOR_CATHEDRAL_VERIFY_MODE=enforce`` a ledger entry carrying the
# additive ``cathedral_bundle_sha256s`` folds only if every named bundle
# verified locally for that agent; ``off`` and ``shadow`` fold exactly as v37.
# A v37 validator ignores the field and would pay an unverified Cathedral entry,
# so Platform must not serve Cathedral-scored entries (canary/cutover) until
# every recently-live weight setter reports v38 in enforce (``fleet_ready``).
# Heartbeat signing bytes are unchanged.
HEARTBEAT_PROTOCOL_VERSION = 38


@dataclass(frozen=True)
class ValidatorBuildInfo:
    software_version: str
    protocol_version: int
    code_digest: str


def source_digest(package_root: Path | None = None) -> str:
    """Hash installed Python paths and bytes in stable lexical order."""
    root = package_root or Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root).as_posix().encode()
        digest.update(relative)
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


@lru_cache(maxsize=1)
def validator_build_info() -> ValidatorBuildInfo:
    """Return the immutable identity reported for this running installation."""
    return ValidatorBuildInfo(
        software_version=__version__,
        protocol_version=HEARTBEAT_PROTOCOL_VERSION,
        code_digest=source_digest(),
    )
