"""Prometheus counters shared by the API server and its query layer.

``GET /metrics`` (:mod:`ditto.api_server.endpoints.metrics`) exposes the default
registry, so a call site only has to import a counter and increment it.

Counters live here, above both packages, when the same event can be detected in
either an endpoint or in :mod:`ditto.db.queries` and must land on one series —
``ditto.db`` must not import ``ditto.api_server``.
"""

from __future__ import annotations

from typing import Literal

from prometheus_client import Counter, Gauge, Histogram

# Fires whenever a *signed, authenticated* heartbeat kept its liveness columns
# (``seen_at`` / ``reported_at``) but had its work payload dropped because the
# payload could not be validated. A non-zero rate means the fleet is live but
# some validator's reported capacity/progress is not being believed — the
# opposite of a stale heartbeat, and it must be alerted on separately. ``stage``
# names the guard that degraded (see the call sites); ``reason`` is the
# exception class name, deliberately low-cardinality.
VALIDATOR_HEARTBEAT_PAYLOAD_DEGRADED = Counter(
    "ditto_validator_heartbeat_payload_degraded_total",
    "Signed heartbeats stored liveness-only after the work payload failed validation.",
    ("stage", "reason"),
)

DispatchDeclineReason = Literal[
    "allocator_busy",
    "not_accepting",
    "slot_not_healthy",
    "slot_ceiling",
    "disk_breaker",
    "slot_cap",
    "round_reservation",
    "validator_paused",
    "v13_scorer_cohort_pin",
    "inference_slot_cap",
    "provider_outage",
    "slot_occupied",
    "no_candidate",
]
"""Why a fully authenticated ``POST /validator/job`` poll left with no ticket.

Deliberately closed and low-cardinality -- one value per *gate*, never per
validator or slot (those go to the log line instead). The split that matters
operationally is the first six (dispatch refused to issue: an admission,
capacity, or policy decision the operator controls) against ``no_candidate``
(dispatch was willing but the candidate walk found no eligible row). An idle
fleet is one or the other, and telling them apart used to require
reconstructing the queue predicates as raw SQL against production.
"""

# Fires on every 204 from the validator job-dispatch path, labelled with the
# gate that turned the poll away. Observability only: nothing here participates
# in the dispatch decision, and a decline is normal traffic (k=3 means most
# polls get nothing), so alert on the *mix* shifting, never on the raw rate.
VALIDATOR_DISPATCH_DECLINED = Counter(
    "ditto_validator_dispatch_declined_total",
    "Validator job polls that were answered 204, by the gate that declined them.",
    ("reason",),
)

VALIDATOR_DISPATCH_FENCE_HOLD_SECONDS = Histogram(
    "ditto_validator_dispatch_fence_hold_seconds",
    "How long one validator job transaction held the allocator dispatch fence.",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
)
VALIDATOR_DISPATCH_FENCE_BUSY = Counter(
    "ditto_validator_dispatch_fence_busy_total",
    "Job polls answered allocator_busy, by whom the fence holder was: the same "
    "validator (a sibling slot), another validator, or an untracked holder.",
    ("collision",),
)

VALIDATOR_NONCE_JANITOR_RUNS = Counter(
    "ditto_validator_nonce_janitor_runs_total",
    "Bounded expired validator nonce sweeps, by outcome.",
    ("outcome",),
)
VALIDATOR_NONCE_JANITOR_DELETED = Counter(
    "ditto_validator_nonce_janitor_deleted_total",
    "Expired validator replay guards deleted by the periodic janitor.",
)
SCREENER_CAPACITY_EVENT_JANITOR_RUNS = Counter(
    "ditto_screener_capacity_event_janitor_runs_total",
    "Bounded screener capacity event retention sweeps, by outcome.",
    ("outcome",),
)
SCREENER_CAPACITY_EVENT_JANITOR_DELETED = Counter(
    "ditto_screener_capacity_event_janitor_deleted_total",
    "Expired screener capacity audit events deleted by the periodic janitor.",
)
SCREENER_CAPACITY_EVENT_JANITOR_DURATION_SECONDS = Histogram(
    "ditto_screener_capacity_event_janitor_duration_seconds",
    "Duration of screener capacity event retention sweeps.",
)
LEDGER_PIN_MATERIALIZATIONS = Counter(
    "ditto_ledger_pin_materializations_total",
    "Epoch-pinned validator ledger builds, by outcome "
    "(pinned, loaded, raced, db_error, error).",
    ("outcome",),
)
LEDGER_PIN_LOOP_RUNS = Counter(
    "ditto_ledger_pin_loop_runs_total",
    "Background ledger pin sweeps, by outcome (pinned, unavailable, disabled).",
    ("outcome",),
)
VALIDATOR_NONCE_JANITOR_DURATION_SECONDS = Histogram(
    "ditto_validator_nonce_janitor_duration_seconds",
    "Duration of bounded validator nonce janitor sweeps.",
)


# Fires whenever hosted-inference admission answers ``AT_CAPACITY`` — the
# retryable decline the endpoint turns into ``503`` + ``Retry-After``.
#
# This counter exists because the platform had no way to answer the one question
# an operator actually asks before turning a concurrency knob: *is this limit
# ever the binding constraint?* Every admission limit shares a single anonymous
# exit, so the only way to find out was to reconstruct in-flight intervals from
# ``inference_requests`` after the fact. That reconstruction is what showed the
# embedding ceiling had never bound at all — peak fleet-wide in-flight of 14
# against a ceiling of 128 — which is a fact that should have been a scrape away.
#
# ``lane`` is ``chat`` or ``embedding``. ``scope`` names which of the five
# admission gates tripped, all of which are otherwise indistinguishable to the
# caller: ``token_reservation`` (in-flight reservations, not spend, overflow the
# allowance), ``per_ticket`` / ``per_validator`` / ``global`` (concurrency), and
# ``per_ticket_rpm`` / ``per_validator_rpm`` / ``global_rpm`` (rate). Both labels
# are closed sets, so cardinality is bounded at 2 x 7.
#
# A zero rate on ``embedding``/``per_ticket`` is the positive signal that the
# operator-tunable emergency brake is open. A non-zero rate on it during a
# deliberate brake application is the confirmation that the brake engaged.
INFERENCE_ADMISSION_AT_CAPACITY = Counter(
    "ditto_inference_admission_at_capacity_total",
    "Hosted-inference admissions declined as retryable backpressure, by lane and gate.",
    ("lane", "scope"),
)

# Shadow-mode cost ceiling (#3271): admissions ``enforce`` would have declined
# with 4110 because settled ledger cost already met the grant's stamped
# ceiling. The grant row keeps the per-run count
# (``inference_grants.cost_ceiling_would_decline``); this is the fleet rate the
# operator watches before switching to ``enforce``.
INFERENCE_COST_CEILING_WOULD_DECLINE = Counter(
    "ditto_inference_cost_ceiling_would_decline_total",
    "Hosted-inference admissions a shadow cost ceiling would have declined, by lane.",
    ("lane",),
)

# Fires on every 429 from the per-client-IP rate limit on unauthenticated /
# wallet-signed routes (``DITTO_PUBLIC_RATE_LIMIT_PER_MINUTE`` and
# ``DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE``). ``route`` is the closed
# router label set from ``middleware/public_rate_limit.py``. The client address
# stays off the label so a flood cannot inflate cardinality. A steady non-zero
# rate on ``upload`` is worth a look: miners share that path.
PUBLIC_RATE_LIMITED = Counter(
    "ditto_public_rate_limited_total",
    "Unauthenticated requests refused by the per-client-IP rate limit, by router.",
    ("route",),
)
# The anonymous public-read admission gate (middleware/public_read_admission.py).
# A sustained shed rate means public load is past its share of the DB pool; the
# authenticated control plane is still served.
PUBLIC_READ_SHED = Counter(
    "ditto_public_read_shed_total",
    "Anonymous public reads answered 503 because their admission lane was full.",
    ("lane",),
)
DB_POOL_CHECKOUT_TIMEOUTS = Counter(
    "ditto_db_pool_checkout_timeouts_total",
    "Requests that waited the full pool timeout without getting a DB connection.",
    ("pool",),
)
PUBLIC_READ_IN_FLIGHT = Gauge(
    "ditto_public_read_in_flight",
    "Anonymous public reads currently admitted, by admission lane.",
    ("lane",),
)

# Fires on every PUT /validator/agent/{id}/transcript/{run_id} request,
# labelled with a closed low-cardinality outcome (stored, already_stored,
# invalid_signature, stale_signature, replay_nonce, invalid_payload,
# payload_too_large, missing_score, undeclared_digest, hash_mismatch).
VALIDATOR_TRANSCRIPT_UPLOADS = Counter(
    "ditto_validator_transcript_uploads_total",
    "Validator transcript upload attempts, by verification and storage outcome.",
    ("outcome",),
)

# Within-quorum composite spread (max - min) recorded at every quorum
# finalization (initial, rollout-era, and replacement). Observational only:
# never alters finalized scores, statuses, or weights.
VALIDATOR_QUORUM_SPREAD = Histogram(
    "ditto_validator_quorum_spread",
    "Within-quorum max-minus-min validator composite spread at finalization.",
    buckets=(0.0, 0.01, 0.02, 0.05, 0.1, 0.15, 0.2, 0.3, 0.5, 1.0),
)
VALIDATOR_QUORUM_EXTREME_SPREAD = Counter(
    "ditto_validator_quorum_extreme_spread_total",
    "Quorum finalizations where max-minus-min composite spread met or exceeded 0.15.",
)

SLA_AUTO_CREDIT_SWEEP_RUNS = Counter(
    "ditto_sla_auto_credit_sweep_runs_total",
    "Automated SLA upload-credit sweeps, by outcome "
    "(completed, disabled, busy, capped, error).",
    ("outcome",),
)
SLA_AUTO_CREDIT_GRANTED = Counter(
    "ditto_sla_auto_credit_granted_total",
    "Upload credits issued by the automated >SLA wait policy.",
)
SLA_AUTO_CREDIT_SKIPPED = Counter(
    "ditto_sla_auto_credit_skipped_total",
    "Eligible SLA candidates skipped by a policy guard, by reason.",
    ("reason",),
)
SLA_AUTO_CREDIT_SWEEP_DURATION_SECONDS = Histogram(
    "ditto_sla_auto_credit_sweep_duration_seconds",
    "Duration of automated SLA upload-credit sweep ticks.",
)
