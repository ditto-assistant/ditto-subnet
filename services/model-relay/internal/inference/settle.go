package inference

import (
	"context"
	"errors"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgtype"

	"github.com/ditto-assistant/model-relay/internal/postgres"
)

// finishParams are the inputs of finish_inference_request.
type finishParams struct {
	grantID                  uuid.UUID
	nonce                    uuid.UUID
	generation               int64
	status                   string // "completed" | "failed"
	promptTokens             int64
	completionTokens         int64
	costMicrousd             int64
	usageAvailable           bool
	now                      time.Time
	upstreamProvider         pgtype.Text
	timedOut                 bool
	latencyMs                int32
	upstreamAttempts         int32
	openrouterAttempts       int32
	fallbackPhase            int32
	terminalErrorCode        pgtype.Text
	markSeedBalanceExhausted bool
	// bookedLedger, when set, receives the ledger cost this call booked on
	// the run ledger (#3271). It is written only once the request settles
	// here, so a replayed or already-reclaimed request, and a seed call,
	// leave it untouched.
	bookedLedger *int64
}

// finishInferenceRequest reproduces ditto/db/queries/inference.py::
// finish_inference_request inside the caller's (settle) transaction. Lock
// order matches begin: unlocked grant snapshot -> ticket FOR UPDATE ->
// grant FOR UPDATE -> request FOR UPDATE. Returns deliverable and the grant
// row as it stands after this settlement (nil when the grant is gone), whose
// ledger_cost_microusd is the X-Ditto-Ledger-Cost-Microusd evidence (#3271).
func finishInferenceRequest(ctx context.Context, q *postgres.Queries, p finishParams) (bool, *postgres.InferenceGrant, error) {
	snapshot, err := q.GetInferenceGrant(ctx, pgUUID(p.grantID))
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return false, nil, nil
		}
		return false, nil, err
	}
	var ticket *postgres.ValidatorTicket
	ticketRow, err := q.GetValidatorTicketForUpdate(ctx, postgres.GetValidatorTicketForUpdateParams{
		AgentID:         snapshot.AgentID,
		BenchVersion:    snapshot.BenchVersion,
		ValidatorHotkey: snapshot.ValidatorHotkey,
	})
	if err == nil {
		ticket = &ticketRow
	} else if !errors.Is(err, pgx.ErrNoRows) {
		return false, nil, err
	}
	grant, err := q.GetInferenceGrantForUpdate(ctx, pgUUID(p.grantID))
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return false, nil, nil
		}
		return false, nil, err
	}
	request, err := q.GetInferenceRequestForUpdate(ctx, postgres.GetInferenceRequestForUpdateParams{
		GrantID: pgUUID(p.grantID),
		Nonce:   pgUUID(p.nonce),
	})
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return false, &grant, nil
		}
		return false, nil, err
	}
	if (request.Status != "started" && request.Status != "canceled") ||
		int64(request.Generation) != p.generation {
		return false, &grant, nil
	}
	wasStarted := request.Status == "started"
	if !wasStarted && (request.PromptTokens > 0 || request.CompletionTokens > 0 ||
		request.CostMicrousd > 0 || request.LedgerCostMicrousd > 0) {
		// Already charged by a reclamation path: double-settle guard.
		return false, &grant, nil
	}
	deliverable := p.status == "completed" &&
		p.usageAvailable &&
		(grant.Status == "active" || exhaustedOnlyByCostCeiling(&grant) || (request.RequestKind == kindSeedChat && grant.Status == "exhausted")) &&
		int64(grant.Generation) == p.generation &&
		wasStarted &&
		grant.ExpiresAt.Time.After(p.now) &&
		ticket != nil &&
		ticket.Status == postgres.TicketstatusIssued &&
		ticket.Deadline.Time.Equal(grant.TicketDeadline.Time) &&
		ticket.Deadline.Time.After(p.now)

	promptTokens := max64(0, p.promptTokens)
	completionTokens := max64(0, p.completionTokens)
	costMicrousd := max64(0, p.costMicrousd)
	usageClamped := false
	if !p.usageAvailable {
		// No receipt, no spend. Charging the reservation estimate booked
		// megatokens against grants that never saw provider usage.
		promptTokens = 0
		completionTokens = 0
	} else if promptTokens > request.MaxChargeableTokens-completionTokens {
		// Overflow-safe form of promptTokens+completionTokens >
		// MaxChargeableTokens (Python compares with arbitrary-precision
		// ints; both operands here are already clamped non-negative).
		// Untrusted provider accounting is clamped against
		// max_chargeable_tokens, NOT reserved_tokens, and the call becomes
		// non-deliverable.
		promptTokens = request.MaxChargeableTokens
		completionTokens = 0
		deliverable = false
		usageClamped = true
	}
	// Ledger cost (#3271): settled units at the grant-stamped list price. The
	// provider bill is an input only for a chat grant minted with no list
	// price, and only when the receipt was trusted.
	trustedProviderCost := int64(0)
	if p.usageAvailable && !usageClamped {
		trustedProviderCost = costMicrousd
	}
	ledgerCost := ledgerCostMicrousd(&grant, request.RequestKind, promptTokens, completionTokens, trustedProviderCost)
	newStatus := "canceled"
	if wasStarted && (deliverable || p.status != "completed") {
		newStatus = p.status
	}
	if err := q.SettleInferenceRequest(ctx, postgres.SettleInferenceRequestParams{
		Status:             newStatus,
		PromptTokens:       promptTokens,
		CompletionTokens:   completionTokens,
		CostMicrousd:       costMicrousd,
		LedgerCostMicrousd: ledgerCost,
		UpstreamProvider:   p.upstreamProvider,
		UpstreamAttempts:   max32(0, p.upstreamAttempts),
		OpenrouterAttempts: max32(0, p.openrouterAttempts),
		FallbackPhase:      clamp32(p.fallbackPhase, 0, 1),
		TerminalErrorCode:  p.terminalErrorCode,
		TimedOut:           p.timedOut,
		LatencyMs:          pgtype.Int4{Int32: p.latencyMs, Valid: true},
		CompletedAt:        pgTime(p.now),
		GrantID:            pgUUID(p.grantID),
		Nonce:              pgUUID(p.nonce),
	}); err != nil {
		return false, nil, err
	}
	// A seed call books into seed_cost_microusd, never the run ledger
	// (SN-508), so it reports nothing here even though its request row
	// stores the figure in ledger_cost_microusd.
	if p.bookedLedger != nil && request.RequestKind != kindSeedChat {
		*p.bookedLedger = ledgerCost
	}
	var updated postgres.InferenceGrant
	if request.RequestKind == kindChat {
		active := grant.ActiveRequests
		if wasStarted {
			active = max32(0, active-1)
		}
		updated, err = q.ApplyGrantChatSettlement(ctx, postgres.ApplyGrantChatSettlementParams{
			ActiveRequests:     active,
			PromptTokens:       promptTokens,
			CompletionTokens:   completionTokens,
			CostMicrousd:       costMicrousd,
			LedgerCostMicrousd: ledgerCost,
			Now:                pgTime(p.now),
			GrantID:            pgUUID(p.grantID),
		})
		if err != nil {
			return false, nil, err
		}
		if updated.PromptTokens+updated.CompletionTokens >= updated.TokenBudget {
			if err := q.MarkInferenceGrantExhausted(ctx, postgres.MarkInferenceGrantExhaustedParams{
				Now:     pgTime(p.now),
				GrantID: pgUUID(p.grantID),
			}); err != nil {
				return false, nil, err
			}
			updated.Status = "exhausted"
		}
	} else if request.RequestKind == kindDecision {
		active := grant.DecisionActiveRequests
		if wasStarted {
			active = max32(0, active-1)
		}
		// The lane's own meter books the settled figure the run ledger books:
		// both price the clamped tokens, so untrusted provider accounting
		// cannot make decision_cost_microusd outrun ledger_cost_microusd.
		updated, err = q.ApplyGrantDecisionSettlement(ctx, postgres.ApplyGrantDecisionSettlementParams{
			DecisionActiveRequests: active,
			DecisionTokens:         promptTokens,
			DecisionCostMicrousd:   ledgerCost,
			LedgerCostMicrousd:     ledgerCost,
			Now:                    pgTime(p.now),
			GrantID:                pgUUID(p.grantID),
		})
		if err != nil {
			return false, nil, err
		}
	} else if request.RequestKind == kindSeedChat {
		active := grant.SeedActiveRequests
		if wasStarted {
			active = max32(0, active-1)
		}
		// Strictly isolated from QA ledger_cost_microusd and grant exhaustion
		// so seeding spend is exempt from QA priced-cost-v2 / run-budget-v1
		// and exhausting the $0.50 seed cap never kills live QA (SN-508).
		updated, err = q.ApplyGrantSeedSettlement(ctx, postgres.ApplyGrantSeedSettlementParams{
			SeedActiveRequests:   active,
			SeedPromptTokens:     promptTokens,
			SeedCompletionTokens: completionTokens,
			SeedCostMicrousd:     ledgerCost,
			Now:                  pgTime(p.now),
			GrantID:              pgUUID(p.grantID),
		})
		if err != nil {
			return false, nil, err
		}
		if p.markSeedBalanceExhausted {
			updated, err = q.MarkGrantSeedBalanceExhausted(ctx, postgres.MarkGrantSeedBalanceExhaustedParams{
				Now:     pgTime(p.now),
				GrantID: pgUUID(p.grantID),
			})
			if err != nil {
				return false, nil, err
			}
		}
	} else {
		active := grant.EmbeddingActiveRequests
		if wasStarted {
			active = max32(0, active-1)
		}
		updated, err = q.ApplyGrantEmbeddingSettlement(ctx, postgres.ApplyGrantEmbeddingSettlementParams{
			EmbeddingActiveRequests: active,
			EmbeddingTokens:         promptTokens,
			EmbeddingCostMicrousd:   costMicrousd,
			LedgerCostMicrousd:      ledgerCost,
			Now:                     pgTime(p.now),
			GrantID:                 pgUUID(p.grantID),
		})
		if err != nil {
			return false, nil, err
		}
	}
	// The committed writer for the cost wall: once settled ledger cost meets
	// an ENFORCED ceiling the grant is exhausted, on whichever lane crossed
	// it, and admission refuses both lanes with 4110 from then on. Only an
	// active grant moves (a revoked lease stays revoked).
	if request.RequestKind != kindSeedChat && updated.Status == "active" && costCeilingEnforcedAndReached(&updated) {
		if err := q.MarkInferenceGrantExhausted(ctx, postgres.MarkInferenceGrantExhaustedParams{
			Now:     pgTime(p.now),
			GrantID: pgUUID(p.grantID),
		}); err != nil {
			return false, nil, err
		}
		updated.Status = "exhausted"
	}
	return deliverable, &updated, nil
}

// recordRouteObservation reproduces inference_routing.py::
// record_route_observation in the settle transaction (chat lane only).
// Route/policy rows sit outside the hot-table lock chain and are locked
// singly after it.
func recordRouteObservation(ctx context.Context, q *postgres.Queries, grant *postgres.InferenceGrant,
	success bool, latencyMs float64, completionTokens int64, costMicrousd int64, timedOut bool, now time.Time) error {
	if !grant.RouteProvider.Valid || grant.RouteProvider.String == "" {
		return nil
	}
	if !grant.RouteProfile.Valid || grant.RouteProfile.String == "" {
		return nil
	}
	models := allowedModels(grant)
	if len(models) == 0 {
		return nil
	}
	route, err := q.GetInferenceProviderRouteForUpdate(ctx, postgres.GetInferenceProviderRouteForUpdateParams{
		Model:           models[0],
		Provider:        grant.RouteProvider.String,
		ProfileRevision: grant.RouteProfile.String,
	})
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return nil
		}
		return err
	}
	policy, err := q.GetInferenceRoutingPolicy(ctx, models[0])
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return nil
		}
		return err
	}
	alpha := policy.EwmaAlpha
	ewma := func(previous pgtype.Float8, observed float64) float64 {
		if !previous.Valid {
			return observed
		}
		return alpha*observed + (1-alpha)*previous.Float64
	}
	ewmaPlain := func(previous float64, observed float64) float64 {
		return alpha*observed + (1-alpha)*previous
	}

	latency := latencyMs
	if latency < 0 {
		latency = 0
	}
	newLatency := pgtype.Float8{Float64: ewma(route.EwmaLatencyMs, latency), Valid: true}
	newTokensPerSecond := route.EwmaTokensPerSecond
	if success && latencyMs > 0 && completionTokens > 0 {
		newTokensPerSecond = pgtype.Float8{
			Float64: ewma(route.EwmaTokensPerSecond, float64(completionTokens)/(latencyMs/1000)),
			Valid:   true,
		}
	}
	errObserved := 1.0
	if success {
		errObserved = 0.0
	}
	timeoutObserved := 0.0
	if timedOut {
		timeoutObserved = 1.0
	}
	newCost := route.EwmaCostMicrousd
	if costMicrousd >= 0 {
		newCost = pgtype.Float8{Float64: ewma(route.EwmaCostMicrousd, float64(costMicrousd)), Valid: true}
	}
	status := "degraded"
	cooldown := pgtype.Timestamptz{}
	if success {
		status = "healthy"
	} else {
		cooldown = pgTime(now.Add(time.Duration(policy.CooldownSeconds) * time.Second))
	}
	return q.UpdateInferenceProviderRouteObservation(ctx, postgres.UpdateInferenceProviderRouteObservationParams{
		SampleCount:         route.SampleCount + 1,
		EwmaLatencyMs:       newLatency,
		EwmaTokensPerSecond: newTokensPerSecond,
		EwmaErrorRate:       ewmaPlain(route.EwmaErrorRate, errObserved),
		EwmaTimeoutRate:     ewmaPlain(route.EwmaTimeoutRate, timeoutObserved),
		EwmaCostMicrousd:    newCost,
		Status:              status,
		CooldownUntil:       cooldown,
		LastObservedAt:      pgTime(now),
		Now:                 pgTime(now),
		Model:               models[0],
		Provider:            grant.RouteProvider.String,
		ProfileRevision:     grant.RouteProfile.String,
	})
}

func max64(a, b int64) int64 {
	if a > b {
		return a
	}
	return b
}

func max32(a, b int32) int32 {
	if a > b {
		return a
	}
	return b
}

func clamp32(v, lo, hi int32) int32 {
	if v < lo {
		return lo
	}
	if v > hi {
		return hi
	}
	return v
}
