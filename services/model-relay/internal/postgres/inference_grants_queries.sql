-- Inference grants: LOCK RANK 2. The grant row FOR UPDATE is THE
-- serialization point for every per-grant budget invariant; all
-- money-critical checks must be evaluated against the values returned by the
-- locked read (GetInferenceGrantForUpdate), NEVER against an earlier
-- unlocked snapshot (the Python populate_existing re-read is load-bearing —
-- see test_reservations_on_one_grant_serialize_and_respect_the_budget).
--
-- updated_at is application-maintained (no DB trigger); every UPDATE here
-- sets it explicitly from the caller's clock, matching the ORM onupdate.

-- name: GetInferenceGrant :one
-- Unlocked snapshot by grant id. Used only to learn the owning ticket PK (so
-- the ticket can be locked FIRST, at rank 1) and for post-settle reads.
-- Never evaluate budget gates against this row.
SELECT * FROM inference_grants
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: GetInferenceGrantForUpdate :one
-- Locked re-read (rank 2, after the ticket lock). All gate evaluation uses
-- ONLY the values this returns.
SELECT * FROM inference_grants
WHERE grant_id = sqlc.arg(grant_id)::uuid
FOR UPDATE;

-- name: RevokeInferenceGrant :exec
-- Mid-lease revocation writer. Called by activate_inference_grant's validity
-- gate (COMMITS via /exchange) and by begin_inference_request's
-- ticket-liveness gate (rolls back on the relay endpoints, where declines
-- abort the admission transaction). The platform reads status='revoked'
-- deadline-scoped via ticket_inference_revoked_mid_lease.
UPDATE inference_grants
SET status = 'revoked',
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: MarkInferenceGrantExhausted :exec
-- Terminal budget exhaustion. The committed writer in relay practice is the
-- settle transaction (finish_inference_request).
UPDATE inference_grants
SET status = 'exhausted',
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: ActivateInferenceGrant :exec
-- The /exchange rotation write: store the bearer digest (hex sha256 of the
-- opaque bearer, which is returned once and never stored in clear), the
-- broker public key (base64url with trailing '=' stripped by the caller),
-- bump the generation, adopt the ticket's slot and deadline, and zero both
-- lane active counters. Runs only after the caller validated the grant
-- against the LOCKED ticket and grant rows.
UPDATE inference_grants
SET bearer_digest = sqlc.arg(bearer_digest)::text,
    broker_public_key = sqlc.arg(broker_public_key)::text,
    generation = generation + 1,
    status = 'active',
    slot_id = sqlc.arg(slot_id)::text,
    expires_at = sqlc.arg(expires_at)::timestamptz,
    active_requests = 0,
    embedding_active_requests = 0,
    decision_active_requests = 0,
    seed_active_requests = 0,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: AddReclaimedChatTokens :exec
-- Kept for schema compatibility. Admission no longer charges the
-- reservation estimate onto the grant; token spend is receipted usage only.
UPDATE inference_grants
SET prompt_tokens = prompt_tokens + sqlc.arg(reserved_tokens)::bigint,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: AddReclaimedEmbeddingTokens :exec
-- Embedding-lane twin of AddReclaimedChatTokens.
UPDATE inference_grants
SET embedding_tokens = embedding_tokens + sqlc.arg(reserved_tokens)::bigint,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: SetGrantChatActiveRequests :exec
-- Post-reclamation lane recount (COUNT of still-started rows, computed by
-- the caller via CountStartedInferenceRequests — a recount, not a
-- decrement).
UPDATE inference_grants
SET active_requests = sqlc.arg(active_requests)::integer,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: SetGrantEmbeddingActiveRequests :exec
-- Embedding-lane twin of SetGrantChatActiveRequests.
UPDATE inference_grants
SET embedding_active_requests = sqlc.arg(embedding_active_requests)::integer,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: SetGrantDecisionActiveRequests :exec
-- Decision-lane twin of SetGrantChatActiveRequests.
UPDATE inference_grants
SET decision_active_requests = sqlc.arg(decision_active_requests)::integer,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: SetGrantSeedActiveRequests :exec
-- Seed-lane twin of SetGrantChatActiveRequests (SN-508).
UPDATE inference_grants
SET seed_active_requests = sqlc.arg(seed_active_requests)::integer,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: IncrementGrantChatAdmission :exec
-- Admission bookkeeping after the request row INSERT: one more chat request
-- admitted and in flight. Grant row is locked by the caller.
UPDATE inference_grants
SET request_count = request_count + 1,
    active_requests = active_requests + 1,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: IncrementGrantEmbeddingAdmission :exec
-- Embedding-lane twin of IncrementGrantChatAdmission.
UPDATE inference_grants
SET embedding_request_count = embedding_request_count + 1,
    embedding_active_requests = embedding_active_requests + 1,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: IncrementGrantDecisionAdmission :exec
-- Decision-lane twin of IncrementGrantChatAdmission.
UPDATE inference_grants
SET decision_request_count = decision_request_count + 1,
    decision_active_requests = decision_active_requests + 1,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: IncrementGrantSeedAdmission :exec
-- Seed-lane twin of IncrementGrantChatAdmission (SN-508).
UPDATE inference_grants
SET seed_request_count = seed_request_count + 1,
    seed_active_requests = seed_active_requests + 1,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: ApplyGrantChatSettlement :one
-- Settle-transaction grant accounting for the chat lane. active_requests is
-- an ABSOLUTE value: the caller computes max(0, active_requests-1) from the
-- locked row (the clamp lives in the application, matching Python, so the
-- CHECK constraint never aborts the transaction). Spend columns are deltas.
-- Returns the updated row so the caller can apply the chat token-budget
-- exhaustion rule (prompt+completion >= token_budget -> exhausted) without
-- re-reading.
UPDATE inference_grants
SET active_requests = sqlc.arg(active_requests)::integer,
    prompt_tokens = prompt_tokens + sqlc.arg(prompt_tokens)::bigint,
    completion_tokens = completion_tokens + sqlc.arg(completion_tokens)::bigint,
    cost_microusd = cost_microusd + sqlc.arg(cost_microusd)::bigint,
    ledger_cost_microusd = ledger_cost_microusd + sqlc.arg(ledger_cost_microusd)::bigint,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid
RETURNING *;

-- name: ApplyGrantEmbeddingSettlement :one
-- Embedding-lane settle accounting. No token exhaustion rule on this lane
-- (killing the grant would take the chat lane down with it); only the run's
-- enforced cost ceiling, applied by the caller, ends both lanes.
-- ledger_cost_microusd is the lane-agnostic list-price total (#3271): any lane
-- joins the cost ceiling purely by adding to it here.
UPDATE inference_grants
SET embedding_active_requests = sqlc.arg(embedding_active_requests)::integer,
    embedding_tokens = embedding_tokens + sqlc.arg(embedding_tokens)::bigint,
    embedding_cost_microusd = embedding_cost_microusd + sqlc.arg(embedding_cost_microusd)::bigint,
    ledger_cost_microusd = ledger_cost_microusd + sqlc.arg(ledger_cost_microusd)::bigint,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid
RETURNING *;

-- name: ApplyGrantDecisionSettlement :one
-- Decision-lane settle accounting. decision_cost_microusd is LEDGER cost
-- (receipted input tokens x the grant-stamped price), never the provider
-- bill, so the per-run cost ceiling (#3271) sums it with the other lanes
-- through ledger_cost_microusd. No decision-wall exhaustion rule: a spent
-- decision wall must not take chat down with it. Only the run's cost ceiling,
-- which spans every lane, may exhaust the grant from here (settle.go).
UPDATE inference_grants
SET decision_active_requests = sqlc.arg(decision_active_requests)::integer,
    decision_tokens = decision_tokens + sqlc.arg(decision_tokens)::bigint,
    decision_cost_microusd = decision_cost_microusd + sqlc.arg(decision_cost_microusd)::bigint,
    ledger_cost_microusd = ledger_cost_microusd + sqlc.arg(ledger_cost_microusd)::bigint,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid
RETURNING *;

-- name: ApplyGrantSeedSettlement :one
-- Seed-lane settle accounting (SN-508). Strictly isolated from QA
-- ledger_cost_microusd, prompt_tokens, completion_tokens, and cost_microusd so
-- seeding spend is exempt from QA priced-cost-v2, run-budget-v1, and QA cost
-- ceilings, and hitting the seed cap never exhausts the grant for live QA.
UPDATE inference_grants
SET seed_active_requests = sqlc.arg(seed_active_requests)::integer,
    seed_prompt_tokens = seed_prompt_tokens + sqlc.arg(seed_prompt_tokens)::bigint,
    seed_completion_tokens = seed_completion_tokens + sqlc.arg(seed_completion_tokens)::bigint,
    seed_cost_microusd = seed_cost_microusd + sqlc.arg(seed_cost_microusd)::bigint,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid
RETURNING *;

-- name: MarkGrantSeedBalanceExhausted :one
-- Records that Ditto Router returned HTTP 402 for this miner-billed grant's
-- POST /seed lane so subsequent seed calls short-circuit locally with HTTP 402
-- without hitting Ditto Router or exhausting the grant for live QA.
UPDATE inference_grants
SET seed_balance_exhausted_at = COALESCE(seed_balance_exhausted_at, sqlc.arg(now)::timestamptz),
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid
RETURNING *;

-- name: SumMinerBilledSeedSpendSince :one
-- Rolling 24h miner-billed POST /seed spend across all grants for a Ditto user.
SELECT COALESCE(SUM(seed_cost_microusd), 0)::bigint AS spent_microusd
FROM inference_grants
WHERE seed_billing_ditto_user_id = sqlc.arg(ditto_user_id)::text
  AND created_at >= sqlc.arg(since)::timestamptz;

-- name: IncrementGrantCostCeilingWouldDecline :exec
-- Shadow-mode cost ceiling (#3271): one more admission that enforce mode
-- would have declined with 4110. Runs inside the (committing) admission
-- transaction of an admitted request, on the caller-locked grant row.
UPDATE inference_grants
SET cost_ceiling_would_decline = cost_ceiling_would_decline + 1,
    updated_at = sqlc.arg(now)::timestamptz
WHERE grant_id = sqlc.arg(grant_id)::uuid;

-- name: CountFreshValidatorActiveRequests :one
-- Cross-grant per-validator concurrency rail (PR #735). Aggregates the
-- authoritative request rows, not the denormalized grant counters: a
-- validator ticket can expire before its scorer finishes the request, and
-- older cleanup paths left the corresponding *_active_requests value behind
-- on an otherwise-active grant — one such ghost permanently consumed a fleet
-- concurrency slot. Only fresh 'started' rows (started_at >= the same
-- 2*timeout recovery cutoff the stale sweep uses) on active grants count.
-- DELIBERATELY unlocked and best-effort: a burst may overshoot by at most the
-- number of racers. Do NOT add locks (a global advisory lock was removed
-- because it capped horizontal scaling).
SELECT COUNT(*)::bigint
FROM inference_requests r
JOIN inference_grants g ON g.grant_id = r.grant_id
WHERE g.status = 'active'
  AND r.status = 'started'
  AND r.request_kind = sqlc.arg(request_kind)::text
  AND r.started_at >= sqlc.arg(stale_cutoff)::timestamptz
  AND g.validator_hotkey = sqlc.arg(validator_hotkey)::text;

-- name: CountFreshGlobalActiveRequests :one
-- Cross-grant global concurrency rail; same fresh-row, best-effort semantics
-- as CountFreshValidatorActiveRequests.
SELECT COUNT(*)::bigint
FROM inference_requests r
JOIN inference_grants g ON g.grant_id = r.grant_id
WHERE g.status = 'active'
  AND r.status = 'started'
  AND r.request_kind = sqlc.arg(request_kind)::text
  AND r.started_at >= sqlc.arg(stale_cutoff)::timestamptz;
