package inference

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgtype"

	"github.com/ditto-assistant/model-relay/internal/config"
	"github.com/ditto-assistant/model-relay/internal/metrics"
	"github.com/ditto-assistant/model-relay/internal/postgres"
	"github.com/ditto-assistant/model-relay/internal/relayhttp"
)

// Request kinds (inference_requests.request_kind).
const (
	kindChat      = "chat"
	kindEmbedding = "embedding"
	kindDecision  = "decision"
	kindSeedChat  = "seed_chat"
)

// laneLimits are the admission rails for one lane, selected from the
// (possibly settings-overlaid) proxy config.
type laneLimits struct {
	perTicketConcurrency    int
	perValidatorConcurrency int
	globalConcurrency       int
	perTicketRPM            int
	perValidatorRPM         int
	globalRPM               int
}

func limitsForKind(cfg config.InferenceProxyConfig, kind string) laneLimits {
	if kind == kindSeedChat {
		return laneLimits{
			perTicketConcurrency:    cfg.SeedTicketConcurrency,
			perValidatorConcurrency: cfg.SeedValidatorConcurrency,
			globalConcurrency:       cfg.SeedGlobalConcurrency,
			perTicketRPM:            cfg.SeedTicketRPM,
			perValidatorRPM:         cfg.SeedValidatorRPM,
			globalRPM:               cfg.SeedGlobalRPM,
		}
	}
	if kind == kindDecision {
		return laneLimits{
			perTicketConcurrency:    cfg.DecisionTicketConcurrency,
			perValidatorConcurrency: cfg.DecisionValidatorConcurrency,
			globalConcurrency:       cfg.DecisionGlobalConcurrency,
			perTicketRPM:            cfg.DecisionTicketRPM,
			perValidatorRPM:         cfg.DecisionValidatorRPM,
			globalRPM:               cfg.DecisionGlobalRPM,
		}
	}
	if kind == kindEmbedding {
		return laneLimits{
			perTicketConcurrency:    cfg.EmbeddingTicketConcurrency,
			perValidatorConcurrency: cfg.EmbeddingValidatorConcurrency,
			globalConcurrency:       cfg.EmbeddingGlobalConcurrency,
			perTicketRPM:            cfg.EmbeddingTicketRPM,
			perValidatorRPM:         cfg.EmbeddingValidatorRPM,
			globalRPM:               cfg.EmbeddingGlobalRPM,
		}
	}
	return laneLimits{
		perTicketConcurrency:    cfg.TicketConcurrency,
		perValidatorConcurrency: cfg.ValidatorConcurrency,
		globalConcurrency:       cfg.GlobalConcurrency,
		perTicketRPM:            cfg.TicketRPM,
		perValidatorRPM:         cfg.ValidatorRPM,
		globalRPM:               cfg.GlobalRPM,
	}
}

func pgUUID(id uuid.UUID) pgtype.UUID       { return pgtype.UUID{Bytes: id, Valid: true} }
func pgTime(t time.Time) pgtype.Timestamptz { return pgtype.Timestamptz{Time: t, Valid: true} }

func isUniqueViolation(err error) bool {
	var pgErr *pgconn.PgError
	return errors.As(err, &pgErr) && pgErr.Code == "23505"
}

// allowedModels parses the grant's allowed_models JSONB array.
// Grant inference modes (inference_grants.inference_mode). InferenceModeChat
// is every grant minted before the no-inference mode; InferenceModeNoChat
// refuses chat as model_not_permitted and keeps embeddings and decisions.
const (
	InferenceModeChat   = "chat"
	InferenceModeNoChat = "no_chat"
)

func allowedModels(grant *postgres.InferenceGrant) []string {
	var models []string
	if err := json.Unmarshal(grant.AllowedModels, &models); err != nil {
		return nil
	}
	return models
}

// beginParams are the inputs of begin_inference_request.
type beginParams struct {
	grantID             uuid.UUID
	nonce               uuid.UUID
	bearer              string
	model               string
	tokenReservation    int64
	maxChargeableTokens int64
	now                 time.Time
	kind                string
	timeoutSeconds      int
	limits              laneLimits
}

// beginResult is the successful admission: the LOCKED grant row (with the
// in-transaction mutations applied to the in-memory copy) and the inserted
// request row. On an AUTHENTICATED decline (past the bearer gate, and not the
// deliberately anonymous 4100) beginInferenceRequest also returns a result
// carrying only the locked grant, so the endpoint can attach the settled
// ledger evidence (X-Ditto-Ledger-Cost-Microusd, #3271); request is zero.
type beginResult struct {
	grant   postgres.InferenceGrant
	request postgres.InferenceRequest
	// ticketPurpose is the locked ticket's purpose ("" when the row was
	// missing). It selects only the scored provider-routing canary.
	ticketPurpose string
	// seedOnBehalfOf is the verified Ditto user id for miner-billed seed_chat.
	seedOnBehalfOf string
	// costCeilingWouldDecline: a shadow cost ceiling would have refused this
	// admission. The grant counter rides the admission transaction; the
	// Prometheus counter is published by recordAdmissionCommitted only after
	// that transaction commits, so a later gate's decline or a failed commit
	// cannot leave the two counts apart.
	costCeilingWouldDecline bool
	kind                    string
}

// recordAdmissionCommitted publishes the metrics that must agree with the
// committed admission transaction. Call it right after tx.Commit succeeds.
func (r *beginResult) recordAdmissionCommitted() {
	if r != nil && r.costCeilingWouldDecline {
		metrics.CostCeilingWouldDecline.WithLabelValues(r.kind).Inc()
	}
}

// ticketPurposeBenchmarkCanary mirrors TicketPurpose.BENCHMARK_CANARY.
const ticketPurposeBenchmarkCanary = "benchmark_canary"

// atCapacity records which admission gate declined (metric label), then
// answers the one wire value.
func atCapacity(kind, scope string) relayhttp.Decline {
	metrics.AdmissionAtCapacity.WithLabelValues(kind, scope).Inc()
	return relayhttp.DeclineAtCapacity
}

// beginInferenceRequest reproduces ditto/db/queries/inference.py::
// begin_inference_request statement-for-statement inside the caller's
// transaction. It returns (result, nil, nil) on success and
// (nil, &decline, nil) on a refusal. The caller (the endpoint) must ROLL
// BACK the transaction on a decline — the mutations the decline paths make
// (stale reclamation, revoked/exhausted status writes) are discarded on the
// relay endpoints, matching the deployed Python transaction boundary
// (DB contract section 5.3).
//
// Lock order: validator_tickets (rank 1) -> inference_grants (rank 2) ->
// inference_requests (rank 3). Never deviate.
func beginInferenceRequest(ctx context.Context, tx pgx.Tx, q *postgres.Queries, p beginParams) (*beginResult, *relayhttp.Decline, error) {
	var grant postgres.InferenceGrant
	authenticated := false
	decline := func(d relayhttp.Decline) (*beginResult, *relayhttp.Decline, error) {
		if authenticated && d != relayhttp.DeclineUnattributed {
			return &beginResult{grant: grant}, &d, nil
		}
		return nil, &d, nil
	}
	// Step 1: request-kind gate (no SQL).
	if p.kind != kindChat && p.kind != kindEmbedding && p.kind != kindDecision && p.kind != kindSeedChat {
		return decline(relayhttp.DeclineUnattributed)
	}
	// Step 2: unlocked snapshot, only to learn the owning ticket PK.
	snapshot, err := q.GetInferenceGrant(ctx, pgUUID(p.grantID))
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return decline(relayhttp.DeclineUnattributed)
		}
		return nil, nil, err
	}
	// Step 3: ticket FOR SHARE (lock rank 1; Python takes FOR UPDATE, which
	// is stricter and safe to mix). A missing ticket is legal
	// here; the liveness gate below fails closed.
	var ticket *postgres.ValidatorTicket
	ticketRow, err := q.GetValidatorTicketForShare(ctx, postgres.GetValidatorTicketForShareParams{
		AgentID:         snapshot.AgentID,
		BenchVersion:    snapshot.BenchVersion,
		ValidatorHotkey: snapshot.ValidatorHotkey,
	})
	if err == nil {
		ticket = &ticketRow
	} else if !errors.Is(err, pgx.ErrNoRows) {
		return nil, nil, err
	}
	// Step 4: grant FOR UPDATE (lock rank 2). Every gate below uses ONLY
	// this row's values (the populate_existing re-read equivalent).
	grant, err = q.GetInferenceGrantForUpdate(ctx, pgUUID(p.grantID))
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return decline(relayhttp.DeclineUnattributed)
		}
		return nil, nil, err
	}
	// Step 5: THE authentication gate. Nothing above this line may name a
	// reason; everything below it may.
	if !grant.BearerDigest.Valid || !constantTimeEqual(grant.BearerDigest.String, bearerDigest(p.bearer)) {
		return decline(relayhttp.DeclineUnattributed)
	}
	authenticated = true
	// Step 6: lease expiry.
	if !grant.ExpiresAt.Time.After(p.now) {
		return decline(relayhttp.DeclineLeaseExpired)
	}
	// Step 7: model gate. A no-chat grant (docs/no-inference-mode.md)
	// permits no chat model at all; embeddings and the decision lane keep
	// their own gates below.
	if p.kind == kindChat {
		if grant.InferenceMode == InferenceModeNoChat {
			return decline(relayhttp.DeclineModelNotPermitted)
		}
		permitted := false
		for _, m := range allowedModels(&grant) {
			if m == p.model {
				permitted = true
				break
			}
		}
		if !permitted {
			return decline(relayhttp.DeclineModelNotPermitted)
		}
	} else if p.kind == kindDecision {
		// The decision pin is stamped at mint; a grant minted with the lane
		// off has none and every decision call is 4107.
		if grant.BenchVersion < 7 || !grant.DecisionModel.Valid || p.model != grant.DecisionModel.String {
			return decline(relayhttp.DeclineModelNotPermitted)
		}
	} else if p.kind == kindSeedChat {
		// Dedicated POST /seed chat pin (SN-508): stamped at mint on bench
		// v18+ harness leases, strictly separate from the locked QA model.
		// Fail closed if a capped grant was stamped with zero rates on both
		// sides so a paid model can never run with a permanently zero meter.
		if grant.BenchVersion < 18 || !grant.SeedModel.Valid || p.model != grant.SeedModel.String ||
			(grant.SeedCostCeilingMicrousd > 0 && grant.SeedPromptMicrousdPerMtok <= 0 && grant.SeedCompletionMicrousdPerMtok <= 0) {
			return decline(relayhttp.DeclineModelNotPermitted)
		}
	} else if grant.BenchVersion < 7 || p.model != grant.EmbeddingModel {
		return decline(relayhttp.DeclineModelNotPermitted)
	}
	// Step 8: status gate (persistent terminals). "exhausted" re-derives
	// which allowance is spent from settled usage, not a reservation estimate.
	// Dedicated seed_chat has strictly separate budgets and dollar ceiling, so
	// QA exhaustion must not block seed waves whose own allowance remains.
	if grant.Status != "active" && !(grant.Status == "exhausted" && p.kind == kindSeedChat) {
		switch grant.Status {
		case "exhausted":
			// The run's enforced cost ceiling is checked FIRST and answers
			// on BOTH lanes (#3271): a run that spent its dollar allowance
			// must not decay into the token or request wall on later calls.
			if costCeilingEnforcedAndReached(&grant) {
				return decline(relayhttp.DeclineCostCeilingExhausted)
			}
			if p.kind == kindChat && grant.PromptTokens+grant.CompletionTokens >= grant.TokenBudget {
				return decline(relayhttp.DeclineTokenBudgetExhausted)
			}
			return decline(relayhttp.DeclineBudgetExhausted)
		case "revoked":
			return decline(relayhttp.DeclineGrantRevoked)
		default: // "pending" — minted but never exchanged.
			return decline(relayhttp.DeclineGrantNotExchanged)
		}
	}
	// Step 9: stale reclamation (this grant + lane, rank 3 locks). Canceled
	// requests that never saw a provider receipt charge zero tokens; the
	// lane counter is then RECOUNTED. The reservation estimate is not spend.
	staleCutoff := p.now.Add(-2 * time.Duration(p.timeoutSeconds) * time.Second)
	stale, err := q.ListStaleStartedInferenceRequestsForUpdate(ctx, postgres.ListStaleStartedInferenceRequestsForUpdateParams{
		GrantID:     pgUUID(p.grantID),
		RequestKind: p.kind,
		Cutoff:      pgTime(staleCutoff),
	})
	if err != nil {
		return nil, nil, err
	}
	for _, req := range stale {
		if err := q.CancelInferenceRequestChargingReservation(ctx, postgres.CancelInferenceRequestChargingReservationParams{
			Now:     pgTime(p.now),
			GrantID: req.GrantID,
			Nonce:   req.Nonce,
		}); err != nil {
			return nil, nil, err
		}
	}
	if len(stale) > 0 {
		activeCount, err := q.CountStartedInferenceRequests(ctx, postgres.CountStartedInferenceRequestsParams{
			GrantID:     pgUUID(p.grantID),
			RequestKind: p.kind,
		})
		if err != nil {
			return nil, nil, err
		}
		if p.kind == kindChat {
			if err := q.SetGrantChatActiveRequests(ctx, postgres.SetGrantChatActiveRequestsParams{
				ActiveRequests: int32(activeCount),
				Now:            pgTime(p.now),
				GrantID:        pgUUID(p.grantID),
			}); err != nil {
				return nil, nil, err
			}
			grant.ActiveRequests = int32(activeCount)
		} else if p.kind == kindDecision {
			if err := q.SetGrantDecisionActiveRequests(ctx, postgres.SetGrantDecisionActiveRequestsParams{
				DecisionActiveRequests: int32(activeCount),
				Now:                    pgTime(p.now),
				GrantID:                pgUUID(p.grantID),
			}); err != nil {
				return nil, nil, err
			}
			grant.DecisionActiveRequests = int32(activeCount)
		} else if p.kind == kindSeedChat {
			if err := q.SetGrantSeedActiveRequests(ctx, postgres.SetGrantSeedActiveRequestsParams{
				SeedActiveRequests: int32(activeCount),
				Now:                pgTime(p.now),
				GrantID:            pgUUID(p.grantID),
			}); err != nil {
				return nil, nil, err
			}
			grant.SeedActiveRequests = int32(activeCount)
		} else {
			if err := q.SetGrantEmbeddingActiveRequests(ctx, postgres.SetGrantEmbeddingActiveRequestsParams{
				EmbeddingActiveRequests: int32(activeCount),
				Now:                     pgTime(p.now),
				GrantID:                 pgUUID(p.grantID),
			}); err != nil {
				return nil, nil, err
			}
			grant.EmbeddingActiveRequests = int32(activeCount)
		}
	}
	// Step 10: ticket liveness. Failure revokes the grant (a write the
	// endpoint's decline rollback discards).
	if ticket == nil ||
		ticket.Status != postgres.TicketstatusIssued ||
		!ticket.Deadline.Time.Equal(grant.TicketDeadline.Time) ||
		!ticket.Deadline.Time.After(p.now) {
		if err := q.RevokeInferenceGrant(ctx, postgres.RevokeInferenceGrantParams{
			Now:     pgTime(p.now),
			GrantID: pgUUID(p.grantID),
		}); err != nil {
			return nil, nil, err
		}
		return decline(relayhttp.DeclineGrantRevoked)
	}
	// Step 11: request-count budgets. Chat marks the grant exhausted;
	// embedding deliberately does NOT (the chat lane must survive).
	if p.kind == kindChat && int64(grant.RequestCount) >= int64(grant.RequestBudget) {
		if err := q.MarkInferenceGrantExhausted(ctx, postgres.MarkInferenceGrantExhaustedParams{
			Now:     pgTime(p.now),
			GrantID: pgUUID(p.grantID),
		}); err != nil {
			return nil, nil, err
		}
		return decline(relayhttp.DeclineBudgetExhausted)
	}
	if p.kind == kindEmbedding && int64(grant.EmbeddingRequestCount) >= int64(grant.EmbeddingRequestBudget) {
		return decline(relayhttp.DeclineBudgetExhausted)
	}
	// The decision walls never mark the grant exhausted either.
	if p.kind == kindDecision && int64(grant.DecisionRequestCount) >= int64(grant.DecisionRequestBudget) {
		return decline(relayhttp.DeclineBudgetExhausted)
	}
	// The dedicated seeding lane walls never mark the grant exhausted so live
	// QA always survives even after seeding spends its full allowance (SN-508).
	if p.kind == kindSeedChat && int64(grant.SeedRequestCount) >= int64(grant.SeedRequestBudget) {
		return decline(relayhttp.DeclineBudgetExhausted)
	}
	// Step 12: caller-shape reservation gate. The reservation is stored on
	// the request row for untrusted-receipt clamping; it is not spend.
	if p.tokenReservation < 1 {
		return decline(relayhttp.DeclineUnattributed)
	}
	// Step 13: token budget from settled receipts only. The request that
	// crosses the wall is allowed to finish; the next one sees spent already
	// at or past the budget and gets 4104. Body-byte + max_output ceilings
	// must not admit-gate.
	spent := grant.PromptTokens + grant.CompletionTokens
	tokenBudget := grant.TokenBudget
	if p.kind == kindEmbedding {
		spent = grant.EmbeddingTokens
		tokenBudget = grant.EmbeddingTokenBudget
	} else if p.kind == kindDecision {
		spent = grant.DecisionTokens
		tokenBudget = grant.DecisionTokenBudget
	} else if p.kind == kindSeedChat {
		spent = grant.SeedPromptTokens + grant.SeedCompletionTokens
		tokenBudget = grant.SeedTokenBudget
	}
	if spent >= tokenBudget {
		if p.kind == kindChat {
			if err := q.MarkInferenceGrantExhausted(ctx, postgres.MarkInferenceGrantExhaustedParams{
				Now:     pgTime(p.now),
				GrantID: pgUUID(p.grantID),
			}); err != nil {
				return nil, nil, err
			}
		}
		return decline(relayhttp.DeclineTokenBudgetExhausted)
	}
	// Step 13a: dedicated seeding-lane hard dollar cap ($0.50/run, SN-508),
	// miner balance exhaustion short-circuit (HTTP 402 / 4111), live link &
	// spend-consent check, and rolling 24h miner daily spend cap. Never
	// exhausts the grant for live QA.
	var seedOnBehalfOf string
	if p.kind == kindSeedChat {
		if grant.SeedBalanceExhaustedAt.Valid {
			return decline(relayhttp.DeclineSeedBalanceExhausted)
		}
		if seedCostCeilingReached(&grant) {
			return decline(relayhttp.DeclineCostCeilingExhausted)
		}
		if grant.SeedBillingMode == seedBillingModeMinerDitto {
			if !grant.SeedBillingDittoUserID.Valid || grant.SeedBillingDittoUserID.String == "" {
				return decline(relayhttp.DeclineSeedBalanceExhausted)
			}
			link, lerr := q.GetActiveMinerDittoLinkForAgent(ctx, grant.AgentID)
			if lerr != nil && !errors.Is(lerr, pgx.ErrNoRows) {
				return nil, nil, lerr
			}
			if lerr != nil || link.DittoUserID != grant.SeedBillingDittoUserID.String || !link.CreditsSpendEnabled {
				return decline(relayhttp.DeclineSeedBalanceExhausted)
			}
			seedOnBehalfOf = link.DittoUserID
			settings, serr := q.GetMinerSeedBillingSettings(ctx, seedOnBehalfOf)
			if serr != nil && !errors.Is(serr, pgx.ErrNoRows) {
				return nil, nil, serr
			}
			if serr == nil {
				if settings.PerRunCapMicrousd <= 0 {
					return decline(relayhttp.DeclineCostCeilingExhausted)
				}
				if settings.DailyCapMicrousd.Valid {
					if settings.DailyCapMicrousd.Int64 <= 0 {
						return decline(relayhttp.DeclineCostCeilingExhausted)
					}
					spent24h, spErr := q.SumMinerBilledSeedSpendSince(ctx, postgres.SumMinerBilledSeedSpendSinceParams{
						DittoUserID: seedOnBehalfOf,
						Since:       pgTime(p.now.Add(-24 * time.Hour)),
					})
					if spErr != nil {
						return nil, nil, spErr
					}
					if spent24h >= settings.DailyCapMicrousd.Int64 {
						return decline(relayhttp.DeclineCostCeilingExhausted)
					}
				}
			}
		}
	}
	// Step 13b: the run's cost ceiling (#3271), over QA lanes, from settled
	// ledger cost only: the call that crossed it was allowed to finish and is
	// billed; this is the next one. Dedicated seed_chat calls are exempt from
	// QA cost ceilings (they use Step 13a above).
	wouldDecline := false
	if p.kind != kindSeedChat && costCeilingReached(&grant) {
		if grant.CostCeilingMode == costCeilingModeEnforce {
			if err := q.MarkInferenceGrantExhausted(ctx, postgres.MarkInferenceGrantExhaustedParams{
				Now:     pgTime(p.now),
				GrantID: pgUUID(p.grantID),
			}); err != nil {
				return nil, nil, err
			}
			return decline(relayhttp.DeclineCostCeilingExhausted)
		}
		if err := q.IncrementGrantCostCeilingWouldDecline(ctx, postgres.IncrementGrantCostCeilingWouldDeclineParams{
			Now:     pgTime(p.now),
			GrantID: pgUUID(p.grantID),
		}); err != nil {
			return nil, nil, err
		}
		grant.CostCeilingWouldDecline++
		wouldDecline = true
	}
	// Step 14: exact per-ticket concurrency (protected by the grant row
	// lock).
	activeRequests := grant.ActiveRequests
	if p.kind == kindEmbedding {
		activeRequests = grant.EmbeddingActiveRequests
	} else if p.kind == kindDecision {
		activeRequests = grant.DecisionActiveRequests
	} else if p.kind == kindSeedChat {
		activeRequests = grant.SeedActiveRequests
	}
	if int(activeRequests) >= p.limits.perTicketConcurrency {
		return decline(atCapacity(p.kind, metrics.ScopePerTicket))
	}
	// Step 15: fast nonce-replay check.
	if _, err := q.GetInferenceRequest(ctx, postgres.GetInferenceRequestParams{
		GrantID: pgUUID(p.grantID),
		Nonce:   pgUUID(p.nonce),
	}); err == nil {
		return decline(relayhttp.DeclineNonceReplayed)
	} else if !errors.Is(err, pgx.ErrNoRows) {
		return nil, nil, err
	}
	// Step 16: cross-grant best-effort rails (deliberately unlocked; a burst
	// may overshoot by at most the number of racers — do NOT add locks).
	//
	// These rails count the authoritative fresh request rows
	// (status='started', this lane, started_at >= the same recovery cutoff as
	// step 9, joined to active grants) instead of summing the denormalized
	// grant counters. A ghost *_active_requests value left behind on an
	// otherwise-active grant by an older cleanup path must not starve
	// unrelated leases; the per-grant row-locked counter (step 14) remains the
	// exact ticket rail.
	validatorLaneActive, err := q.CountFreshValidatorActiveRequests(ctx, postgres.CountFreshValidatorActiveRequestsParams{
		RequestKind:     p.kind,
		StaleCutoff:     pgTime(staleCutoff),
		ValidatorHotkey: grant.ValidatorHotkey,
	})
	if err != nil {
		return nil, nil, err
	}
	globalLaneActive, err := q.CountFreshGlobalActiveRequests(ctx, postgres.CountFreshGlobalActiveRequestsParams{
		RequestKind: p.kind,
		StaleCutoff: pgTime(staleCutoff),
	})
	if err != nil {
		return nil, nil, err
	}
	minuteStart := p.now.Add(-time.Minute)
	validatorRecent, err := q.CountRecentValidatorRequests(ctx, postgres.CountRecentValidatorRequestsParams{
		ValidatorHotkey: grant.ValidatorHotkey,
		RequestKind:     p.kind,
		Since:           pgTime(minuteStart),
	})
	if err != nil {
		return nil, nil, err
	}
	ticketRecent, err := q.CountRecentGrantRequests(ctx, postgres.CountRecentGrantRequestsParams{
		GrantID:     pgUUID(p.grantID),
		RequestKind: p.kind,
		Since:       pgTime(minuteStart),
	})
	if err != nil {
		return nil, nil, err
	}
	globalRecent, err := q.CountRecentGlobalRequests(ctx, postgres.CountRecentGlobalRequestsParams{
		RequestKind: p.kind,
		Since:       pgTime(minuteStart),
	})
	if err != nil {
		return nil, nil, err
	}
	// Narrowest-to-widest; the FIRST at-limit gate names the metric scope.
	type gate struct {
		scope    string
		observed int64
		limit    int64
	}
	for _, g := range []gate{
		{metrics.ScopePerValidator, validatorLaneActive, int64(p.limits.perValidatorConcurrency)},
		{metrics.ScopeGlobal, globalLaneActive, int64(p.limits.globalConcurrency)},
		{metrics.ScopePerTicketRPM, ticketRecent, int64(p.limits.perTicketRPM)},
		{metrics.ScopePerValidatorRPM, validatorRecent, int64(p.limits.perValidatorRPM)},
		{metrics.ScopeGlobalRPM, globalRecent, int64(p.limits.globalRPM)},
	} {
		if g.observed >= g.limit {
			return decline(atCapacity(p.kind, g.scope))
		}
	}
	// Step 17: the admission INSERT inside a savepoint; a PK violation on
	// (grant_id, nonce) is the distributed replay guard.
	maxChargeable := p.tokenReservation
	if p.maxChargeableTokens > maxChargeable {
		maxChargeable = p.maxChargeableTokens
	}
	sp, err := tx.Begin(ctx)
	if err != nil {
		return nil, nil, err
	}
	request, err := q.WithTx(sp).InsertInferenceRequest(ctx, postgres.InsertInferenceRequestParams{
		GrantID:             pgUUID(p.grantID),
		Nonce:               pgUUID(p.nonce),
		Generation:          grant.Generation,
		RequestKind:         p.kind,
		Model:               p.model,
		ReservedTokens:      p.tokenReservation,
		MaxChargeableTokens: maxChargeable,
		StartedAt:           pgTime(p.now),
	})
	if err != nil {
		_ = sp.Rollback(ctx)
		if isUniqueViolation(err) {
			return decline(relayhttp.DeclineNonceReplayed)
		}
		return nil, nil, err
	}
	if err := sp.Commit(ctx); err != nil {
		return nil, nil, err
	}
	// Step 18: lane counters.
	if p.kind == kindChat {
		if err := q.IncrementGrantChatAdmission(ctx, postgres.IncrementGrantChatAdmissionParams{
			Now:     pgTime(p.now),
			GrantID: pgUUID(p.grantID),
		}); err != nil {
			return nil, nil, err
		}
		grant.RequestCount++
		grant.ActiveRequests++
	} else if p.kind == kindDecision {
		if err := q.IncrementGrantDecisionAdmission(ctx, postgres.IncrementGrantDecisionAdmissionParams{
			Now:     pgTime(p.now),
			GrantID: pgUUID(p.grantID),
		}); err != nil {
			return nil, nil, err
		}
		grant.DecisionRequestCount++
		grant.DecisionActiveRequests++
	} else if p.kind == kindSeedChat {
		if err := q.IncrementGrantSeedAdmission(ctx, postgres.IncrementGrantSeedAdmissionParams{
			Now:     pgTime(p.now),
			GrantID: pgUUID(p.grantID),
		}); err != nil {
			return nil, nil, err
		}
		grant.SeedRequestCount++
		grant.SeedActiveRequests++
	} else {
		if err := q.IncrementGrantEmbeddingAdmission(ctx, postgres.IncrementGrantEmbeddingAdmissionParams{
			Now:     pgTime(p.now),
			GrantID: pgUUID(p.grantID),
		}); err != nil {
			return nil, nil, err
		}
		grant.EmbeddingRequestCount++
		grant.EmbeddingActiveRequests++
	}
	grant.UpdatedAt = pgTime(p.now)
	purpose := ""
	if ticket != nil {
		purpose = ticket.Purpose
	}
	return &beginResult{
		grant: grant, request: request, ticketPurpose: purpose,
		seedOnBehalfOf:          seedOnBehalfOf,
		costCeilingWouldDecline: wouldDecline, kind: p.kind,
	}, nil, nil
}
