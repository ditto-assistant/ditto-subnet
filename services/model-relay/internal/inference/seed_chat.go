package inference

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"

	"github.com/ditto-assistant/model-relay/internal/config"
	"github.com/ditto-assistant/model-relay/internal/metrics"
	"github.com/ditto-assistant/model-relay/internal/postgres"
	"github.com/ditto-assistant/model-relay/internal/relayhttp"
	"github.com/ditto-assistant/model-relay/internal/traces"
)

// handleSeedChatCompletions is POST /api/v1/inference/seed/chat/completions
// (SN-508): one non-streaming chat completion on the grant's pinned seeding
// model (default z-ai/glm-5.3-flash), metered against its own hard $0.50/run
// dollar ceiling, 20M token budget, 4,096 request budget, and 16/ticket
// concurrency rail.
//
// Strictly isolated from live QA (/api/v1/inference/chat/completions):
//   - uses OpenRouter aggregate ZDR routing directly and never touches QA
//     route observations or the QA OpenRouter outage circuit;
//   - books settled ledger spend into seed_cost_microusd only (never QA
//     ledger_cost_microusd / prompt_tokens / completion_tokens);
//   - hitting any seeding wall declines only seed_chat calls without marking
//     the grant exhausted, so live QA proceeds unaffected.
func (d *Deps) handleSeedChatCompletions(w http.ResponseWriter, r *http.Request) {
	headers, ok := parseProxyHeaders(r)
	if !ok {
		relayhttp.WriteValidationError(w, r)
		return
	}
	cfg := d.Cfg.Inference
	if !cfg.Enabled || cfg.OpenRouterAPIKey == "" {
		relayhttp.WriteHTTPError(w, r, http.StatusNotFound, "inference proxy is disabled", nil)
		return
	}
	admissionCfg := applySettings(cfg, d.Settings.Resolve())
	if !admissionCfg.SeedEnabled {
		relayhttp.WriteHTTPError(w, r, http.StatusNotFound, "Not Found", nil)
		return
	}
	if headers.anyMissing() {
		relayhttp.WriteHTTPError(w, r, http.StatusUnauthorized, "missing inference proof", nil)
		return
	}
	if !strings.HasPrefix(headers.authorization, "Bearer ") {
		relayhttp.WriteHTTPError(w, r, http.StatusUnauthorized, "invalid inference proof", nil)
		return
	}
	body, err := io.ReadAll(io.LimitReader(r.Body, cfg.RequestBodyBytes+1))
	if err != nil {
		relayhttp.WriteInternalError(w, r)
		return
	}
	if int64(len(body)) > cfg.RequestBodyBytes {
		relayhttp.WriteHTTPError(w, r, http.StatusRequestEntityTooLarge, "inference request is too large", nil)
		return
	}
	if absDuration(d.now().Sub(headers.requestedAt)) > proxyMaxAge {
		relayhttp.WriteHTTPError(w, r, http.StatusConflict, "inference request is stale", nil)
		return
	}
	dec := json.NewDecoder(bytes.NewReader(body))
	dec.UseNumber()
	var decoded any
	if err := dec.Decode(&decoded); err != nil || dec.More() {
		relayhttp.WriteHTTPError(w, r, http.StatusBadRequest, "invalid JSON request", nil)
		return
	}
	payload, isObject := decoded.(map[string]any)
	if !isObject {
		relayhttp.WriteHTTPError(w, r, http.StatusBadRequest, "inference request must be a JSON object", nil)
		return
	}
	if herr := validateRequestSchema(payload); herr != nil {
		writeHTTPError(w, r, herr)
		return
	}
	maxTokens, herr := outputTokenLimit(payload, cfg.MaxOutputTokens)
	if herr != nil {
		writeHTTPError(w, r, herr)
		return
	}

	ctx := context.WithoutCancel(r.Context())
	now := d.now()
	tx, err := d.Pool.Begin(ctx)
	if err != nil {
		d.Logger.Error("seed_chat: begin admission", slog.String("error", err.Error()))
		relayhttp.WriteInternalError(w, r)
		return
	}
	admissionOpen := true
	defer func() {
		if admissionOpen {
			_ = tx.Rollback(ctx)
		}
	}()
	q := d.Queries.WithTx(tx)

	grantSnapshot, err := q.GetInferenceGrant(ctx, pgUUID(headers.grant))
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		d.Logger.Error("seed_chat: grant snapshot", slog.String("error", err.Error()))
		relayhttp.WriteInternalError(w, r)
		return
	}
	if err != nil || !grantSnapshot.BrokerPublicKey.Valid || int64(grantSnapshot.Generation) != headers.generation {
		relayhttp.WriteHTTPError(w, r, http.StatusUnauthorized, "invalid inference proof", nil)
		return
	}
	if !verifyProxyProof(&grantSnapshot, headers, body) {
		relayhttp.WriteHTTPError(w, r, http.StatusUnauthorized, "invalid inference proof", nil)
		return
	}
	if grantSnapshot.BenchVersion < 18 || !grantSnapshot.SeedModel.Valid || grantSnapshot.SeedModel.String == "" ||
		(grantSnapshot.SeedCostCeilingMicrousd > 0 && grantSnapshot.SeedPromptMicrousdPerMtok <= 0 && grantSnapshot.SeedCompletionMicrousdPerMtok <= 0) {
		metrics.SeedRequests.WithLabelValues("declined_model_not_permitted").Inc()
		relayhttp.WriteDecline(w, r, relayhttp.DeclineModelNotPermitted, relayhttp.LaneInference)
		return
	}
	model := grantSnapshot.SeedModel.String
	if _, herr := benchmarkReasoningForRequest(payload, model, grantSnapshot.BenchVersion); herr != nil {
		writeHTTPError(w, r, herr)
		return
	}

	bearer := strings.TrimPrefix(headers.authorization, "Bearer ")
	// Miner-billed POST /seed (SN-508): require the Ditto Router seed lane
	// before admitting a request row — NEVER fall back to our OpenRouter key.
	// Only check after bearer verification so unauthenticated callers always
	// receive the anonymous 4100 refusal from beginInferenceRequest.
	if grantSnapshot.SeedBillingMode == seedBillingModeMinerDitto &&
		grantSnapshot.BearerDigest.Valid &&
		constantTimeEqual(grantSnapshot.BearerDigest.String, bearerDigest(bearer)) &&
		!d.Cfg.DittoRouter.RoutesLane(config.DittoRouterLaneSeed) {
		metrics.SeedRequests.WithLabelValues("miner_billing_upstream_unavailable").Inc()
		relayhttp.WriteHTTPError(w, r, http.StatusServiceUnavailable,
			"miner-billed seed inference upstream is unavailable", nil)
		return
	}

	result, decline, err := beginInferenceRequest(ctx, tx, q, beginParams{
		grantID:             headers.grant,
		nonce:               headers.nonce,
		bearer:              bearer,
		model:               model,
		tokenReservation:    int64(maxTokens) + estimatedTokens(body),
		maxChargeableTokens: maxChargeableTokens(body, int64(maxTokens)),
		now:                 now,
		kind:                kindSeedChat,
		timeoutSeconds:      admissionCfg.TimeoutSeconds,
		limits:              limitsForKind(admissionCfg, kindSeedChat),
	})
	if err != nil {
		d.Logger.Error("seed_chat: admission", slog.String("error", err.Error()))
		relayhttp.WriteInternalError(w, r)
		return
	}
	if decline != nil {
		metrics.SeedRequests.WithLabelValues("declined_" + decline.String()).Inc()
		d.traceDeclined(r, headers, traces.LaneInference, traces.KindSeedChat, body, now,
			traceInferenceGrant(&grantSnapshot, model), decline.String())
		if result != nil {
			setSeedCostHeaders(w, &result.grant)
		}
		lane := relayhttp.LaneInference
		if *decline == relayhttp.DeclineSeedBalanceExhausted {
			lane = relayhttp.LaneSeed
			w.Header().Set(headerSeedBalanceExhausted, "true")
		}
		relayhttp.WriteDecline(w, r, *decline, lane)
		return
	}
	if err := tx.Commit(ctx); err != nil {
		d.Logger.Error("seed_chat: commit admission", slog.String("error", err.Error()))
		relayhttp.WriteInternalError(w, r)
		return
	}
	admissionOpen = false
	result.recordAdmissionCommitted()

	reservedGrant := result.grant
	minerBilled := reservedGrant.SeedBillingMode == seedBillingModeMinerDitto
	onBehalfOf := result.seedOnBehalfOf
	// Keep aggregate ZDR throughput routing for the seed model (never apply
	// GPT-OSS-20B-specific bf16 provider preferences).
	cfg.ScoredProviderRouting = config.ScoredProviderRoutingThroughput
	ctx = withOpenRouterSession(ctx, cfg.OpenRouterSessionAffinity, headers.grant.String(), headers.generation, model)
	upstreamPayload, herr := lockedUpstreamPayload(payload, model, maxTokens, reservedGrant.BenchVersion)
	if herr != nil {
		writeHTTPError(w, r, herr)
		return
	}
	attachPlatformMiddleOut(upstreamPayload, len(body))

	outcome := &settleOutcome{
		status:            "failed",
		recordObservation: false,
	}
	started := time.Now()
	settled := false
	var deliverable bool
	var settledGrant *postgres.InferenceGrant
	var settleErr error
	settle := func() {
		if settled {
			return
		}
		settled = true
		outcome.elapsed = time.Since(started)
		deliverable, settledGrant, settleErr = d.settleRequest(ctx, headers, outcome)
		if settleErr != nil {
			d.Logger.Error("seed_chat: settle", slog.String("error", settleErr.Error()),
				slog.String("request_id", relayhttp.RequestID(r.Context())),
				slog.String("grant_id", headers.grant.String()),
				slog.String("nonce", headers.nonce.String()))
		}
	}
	defer settle()

	var recovered *chatCompletionResult
	var exhausted *chatProviderExhausted
	if minerBilled {
		// Strictly route miner-billed /seed through Ditto Router on behalf of
		// the miner's verified Ditto account — never fall back to OpenRouter.
		recovered, exhausted = completeChatViaDittoRouter(ctx, d.Upstream, cfg,
			d.Cfg.DittoRouter.SeedConfig(), upstreamPayload, model, onBehalfOf, d.sleep())
	} else {
		recovered, exhausted = completeChatWithRecovery(ctx, d.Upstream, cfg, upstreamPayload, model,
			"openrouter", "", nil, nil, d.sleep())
	}

	var raw []byte
	var providerFailure *httpError
	balanceExhausted := false
	if exhausted != nil {
		outcome.upstreamAttempts = exhausted.upstreamAttempts
		outcome.openrouterAttempts = exhausted.openrouterAttempts
		outcome.fallbackPhase = exhausted.fallbackPhase
		outcome.terminalErrorCode = textValue(exhausted.terminalErrorCode)
		outcome.timedOut = exhausted.timedOut
		if exhausted.upstreamProvider != "" {
			outcome.upstreamProvider = textValue(exhausted.upstreamProvider)
		}
		if minerBilled && exhausted.terminalErrorCode == "ditto_router_payment_required" {
			// Preserve HTTP 402 Payment Required directly (never translate to
			// 429) and stamp seed_balance_exhausted_at so naive harnesses
			// short-circuit locally without spamming Ditto Router or hurting QA.
			metrics.SeedRequests.WithLabelValues("declined_seed_balance_exhausted").Inc()
			outcome.markSeedBalanceExhausted = true
			balanceExhausted = true
		} else {
			metrics.SeedRequests.WithLabelValues("provider_unavailable").Inc()
			providerFailure = chatProviderFailure(exhausted)
		}
	} else {
		metrics.SeedRequests.WithLabelValues("completed").Inc()
		raw = recovered.raw
		outcome.status = "completed"
		outcome.usageAvailable = true
		outcome.promptTokens = recovered.promptTokens
		outcome.completionTokens = recovered.completionTokens
		outcome.costMicrousd = recovered.costMicrousd
		outcome.upstreamProvider = textValue(recovered.upstreamProvider)
		outcome.upstreamAttempts = recovered.upstreamAttempts
		outcome.openrouterAttempts = recovered.openrouterAttempts
		outcome.fallbackPhase = recovered.fallbackPhase
	}
	settle()
	if settleErr != nil {
		relayhttp.WriteInternalError(w, r)
		return
	}
	setSeedCostHeaders(w, settledGrant)
	if balanceExhausted {
		w.Header().Set(headerSeedBalanceExhausted, "true")
		relayhttp.WriteDecline(w, r, relayhttp.DeclineSeedBalanceExhausted, relayhttp.LaneSeed)
		return
	}
	if providerFailure != nil {
		writeHTTPError(w, r, providerFailure)
		return
	}
	if !deliverable || raw == nil {
		relayhttp.WriteHTTPError(w, r, http.StatusConflict, "inference grant is no longer live", nil)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(raw)
}
