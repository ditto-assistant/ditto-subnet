// Real-Postgres tests for the dedicated POST /seed inference lane (SN-508).
package inference

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	schnorrkel "github.com/ChainSafe/go-schnorrkel"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgtype"

	"github.com/ditto-assistant/model-relay/internal/postgres"
	"github.com/ditto-assistant/model-relay/internal/relayhttp"
	"github.com/ditto-assistant/model-relay/internal/testutil"
	"github.com/ditto-assistant/model-relay/internal/traces"
)

const (
	seedModelPin = "z-ai/glm-5.3-flash"
	seedChatBody = `{"model":"openai/gpt-oss-20b","messages":[{"role":"user","content":"extract entities"}],"max_tokens":512}`
)

func seedChatUpstream(t *testing.T, promptTokens, completionTokens int, providerCostUSD float64, calls *atomic.Int32, capturedModel *string) *httptest.Server {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		var payload map[string]any
		_ = json.NewDecoder(r.Body).Decode(&payload)
		if capturedModel != nil {
			if m, ok := payload["model"].(string); ok {
				*capturedModel = m
			}
		}
		resp := map[string]any{
			"id":       "gen-seed-1",
			"object":   "chat.completion",
			"created":  1755000000,
			"model":    seedModelPin,
			"provider": "OpenRouter",
			"choices": []map[string]any{
				{"index": 0, "message": map[string]any{"role": "assistant", "content": `{"triples":[]}`, "refusal": nil}, "finish_reason": "stop", "logprobs": nil},
			},
			"usage": map[string]any{
				"prompt_tokens":     promptTokens,
				"completion_tokens": completionTokens,
				"total_tokens":      promptTokens + completionTokens,
				"cost":              providerCostUSD,
			},
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(resp)
	}))
	t.Cleanup(srv.Close)
	return srv
}

func seedFixture(t *testing.T, upstreamURL string, ceilingMicrousd int64, benchVersion int, enableLane bool) *pgFixture {
	t.Helper()
	cfg := testConfig(t, map[string]string{
		"DITTO_INFERENCE_TIMEOUT_SECONDS": "5",
	})
	cfg.Inference.UpstreamURL = upstreamURL
	f := newPGFixture(t, cfg)
	// Replace the default v9 ticket+grant with a benchVersion ticket+grant (FK includes bench_version).
	testutil.SeedSQL(t, f.pool,
		`UPDATE validator_tickets SET status = 'expired' WHERE agent_id = $1 AND bench_version = 9`,
		f.agentID)
	testutil.SeedSQL(t, f.pool,
		`INSERT INTO validator_tickets (agent_id, validator_hotkey, slot_id, status, deadline, bench_version, attempt_count)
		 VALUES ($1, $2, 'slot-0', 'issued', $3, $4, 1)`,
		f.agentID, pgTestHotkey, f.deadline, benchVersion)
	testutil.SeedSQL(t, f.pool,
		`UPDATE inference_grants
		    SET bench_version = $2,
		        seed_model = $3,
		        seed_prompt_microusd_per_mtok = 52500,
		        seed_completion_microusd_per_mtok = 81500,
		        seed_cost_ceiling_microusd = $4,
		        seed_request_budget = 4096,
		        seed_token_budget = 20000000
		  WHERE grant_id = $1`,
		f.grantID, benchVersion, seedModelPin, ceilingMicrousd)
	if enableLane {
		testutil.SeedSQL(t, f.pool,
			`INSERT INTO inference_concurrency_settings_revisions
			    (parent_revision, scope, settings, checksum, reason, actor)
			 VALUES (0, '*', '{"seed_lane":{"enabled":true,"model":"z-ai/glm-5.3-flash"}}'::jsonb,
			         $1, 'enable seed lane for test', 'test-operator')`,
			strings.Repeat("cd", 32))
	}
	if err := f.deps.Settings.Refresh(t.Context()); err != nil {
		t.Fatalf("refresh settings: %v", err)
	}
	return f
}

func postSeedChat(f *pgFixture, nonce uuid.UUID) *httptest.ResponseRecorder {
	body := []byte(seedChatBody)
	return serve(f.deps, proxyRequest("/api/v1/inference/seed/chat/completions", seedChatBody, f.signedProxyHeaders(1, nonce, body)))
}

func TestSeedChatLanePinsModelMetersSeparatelyAndEnforcesCapWithoutKillingQA(t *testing.T) {
	var calls atomic.Int32
	var capturedModel string
	// Each call: 50 prompt @ 52500 + 200 completion @ 81500 = 18.925 -> 19 microusd stamped.
	// Provider bill is $0.000010 = 10 microusd (< 19 stamped), so stamped 19 wins.
	// With ceiling = 15 microusd: 1st call crosses ceiling and completes; 2nd call declines 4110.
	upstream := seedChatUpstream(t, 50, 200, 0.000010, &calls, &capturedModel)
	f := seedFixture(t, upstream.URL, 15, 18, true)

	w := postSeedChat(f, uuid.New())
	if w.Code != http.StatusOK {
		t.Fatalf("first seed call status = %d, body = %s", w.Code, w.Body.String())
	}
	if capturedModel != seedModelPin {
		t.Fatalf("seed lane must force pinned model %q, got %q", seedModelPin, capturedModel)
	}
	if got := w.Header().Get(headerSeedCostSpentMicrousd); got != "19" {
		t.Fatalf("seed cost spent header = %q, want 19", got)
	}
	if got := w.Header().Get(headerSeedCostCeilingMicrousd); got != "15" {
		t.Fatalf("seed cost ceiling header = %q, want 15", got)
	}

	// Verify QA grant counters & status remain completely untouched!
	var status string
	var qaPrompt, qaComp, qaLedger, seedPrompt, seedComp, seedCost int64
	err := f.pool.QueryRow(t.Context(),
		`SELECT status, prompt_tokens, completion_tokens, ledger_cost_microusd,
		        seed_prompt_tokens, seed_completion_tokens, seed_cost_microusd
		   FROM inference_grants WHERE grant_id = $1`, f.grantID).
		Scan(&status, &qaPrompt, &qaComp, &qaLedger, &seedPrompt, &seedComp, &seedCost)
	if err != nil {
		t.Fatalf("read grant: %v", err)
	}
	if status != "active" {
		t.Fatalf("seed spend must never exhaust grant for QA; status = %q", status)
	}
	if qaPrompt != 0 || qaComp != 0 || qaLedger != 0 {
		t.Fatalf("seed spend leaked into QA counters: prompt=%d comp=%d ledger=%d", qaPrompt, qaComp, qaLedger)
	}
	if seedPrompt != 50 || seedComp != 200 || seedCost != 19 {
		t.Fatalf("seed counters mismatch: prompt=%d comp=%d cost=%d", seedPrompt, seedComp, seedCost)
	}

	// Second seed call must decline 4110 (cost_ceiling_exhausted) WITHOUT hitting upstream or exhausting grant.
	w2 := postSeedChat(f, uuid.New())
	if w2.Code != http.StatusTooManyRequests {
		t.Fatalf("second seed call status = %d, want 429; body = %s", w2.Code, w2.Body.String())
	}
	if !strings.Contains(w2.Body.String(), "4110") {
		t.Fatalf("expected 4110 cost ceiling decline, got %s", w2.Body.String())
	}
	if calls.Load() != 1 {
		t.Fatalf("declined seed call must not hit upstream; calls = %d", calls.Load())
	}
	if err := f.pool.QueryRow(t.Context(), `SELECT status FROM inference_grants WHERE grant_id = $1`, f.grantID).Scan(&status); err != nil {
		t.Fatalf("read status: %v", err)
	}
	if status != "active" {
		t.Fatalf("seed 4110 must leave grant active for QA; got %q", status)
	}
}

func TestSeedChatLaneProviderCostProtectsCapAndZeroRatesFailClosed(t *testing.T) {
	var calls atomic.Int32
	// Provider bill is $0.000050 = 50 microusd (> 19 stamped), so 50 microusd must be booked.
	upstream := seedChatUpstream(t, 50, 200, 0.000050, &calls, nil)
	f := seedFixture(t, upstream.URL, 40, 18, true)

	w := postSeedChat(f, uuid.New())
	if w.Code != http.StatusOK {
		t.Fatalf("seed call status = %d, body = %s", w.Code, w.Body.String())
	}
	if got := w.Header().Get(headerSeedCostSpentMicrousd); got != "50" {
		t.Fatalf("expected higher provider bill (50) to govern cap, got %q", got)
	}
	// Next call declines 4110 because 50 >= 40.
	w2 := postSeedChat(f, uuid.New())
	if w2.Code != http.StatusTooManyRequests || !strings.Contains(w2.Body.String(), "4110") {
		t.Fatalf("expected 4110 after provider cost exceeded cap, got %d %s", w2.Code, w2.Body.String())
	}

	// A capped grant with both stamped prices zero must fail closed at admission.
	fZero := seedFixture(t, upstream.URL, 500_000, 18, true)
	testutil.SeedSQL(t, fZero.pool,
		`UPDATE inference_grants
		    SET seed_prompt_microusd_per_mtok = 0, seed_completion_microusd_per_mtok = 0
		  WHERE grant_id = $1`, fZero.grantID)
	wZero := postSeedChat(fZero, uuid.New())
	if wZero.Code != http.StatusTooManyRequests || !strings.Contains(wZero.Body.String(), "4107") {
		t.Fatalf("zero-priced capped seed grant must decline 4107, got %d %s", wZero.Code, wZero.Body.String())
	}
}

func TestSeedChatLaneProceedsWhenQAGrantIsExhausted(t *testing.T) {
	var calls atomic.Int32
	upstream := seedChatUpstream(t, 50, 200, 0.000010, &calls, nil)
	f := seedFixture(t, upstream.URL, 15, 18, true)
	// Exhaust the grant on the QA lane while seed allowance is still unspent.
	testutil.SeedSQL(t, f.pool,
		`UPDATE inference_grants SET status = 'exhausted' WHERE grant_id = $1`, f.grantID)

	w := postSeedChat(f, uuid.New())
	if w.Code != http.StatusOK {
		t.Fatalf("seed call with unspent seed budget must succeed even when QA exhausted grant; got %d %s", w.Code, w.Body.String())
	}
	// Once seed's own ceiling is crossed (19 >= 15), the next seed call still declines 4110.
	w2 := postSeedChat(f, uuid.New())
	if w2.Code != http.StatusTooManyRequests || !strings.Contains(w2.Body.String(), "4110") {
		t.Fatalf("expected 4110 once seed ceiling reached, got %d %s", w2.Code, w2.Body.String())
	}
}

func TestSeedChatLaneKillSwitchReturns404(t *testing.T) {
	var calls atomic.Int32
	upstream := seedChatUpstream(t, 100, 50, 0.000010, &calls, nil)
	f := seedFixture(t, upstream.URL, 500_000, 18, false)
	testutil.SeedSQL(t, f.pool,
		`INSERT INTO inference_concurrency_settings_revisions
		    (parent_revision, scope, settings, checksum, reason, actor)
		 VALUES (0, '*', '{"seed_lane":{"enabled":false,"model":"z-ai/glm-5.3-flash"}}'::jsonb,
		         $1, 'disable seed lane via kill switch', 'test-operator')`,
		strings.Repeat("ef", 32))
	if err := f.deps.Settings.Refresh(t.Context()); err != nil {
		t.Fatalf("refresh settings: %v", err)
	}
	w := postSeedChat(f, uuid.New())
	expectEnvelope(t, w, http.StatusNotFound, relayhttp.CodeHTTPException, "Not Found")
	if calls.Load() != 0 {
		t.Fatalf("disabled seed lane must not call upstream")
	}
}

func TestSeedLaneSettingsDefaultsAndValidation(t *testing.T) {
	s, err := parseConcurrencySettings([]byte(`{}`))
	if err != nil {
		t.Fatalf("empty settings: %v", err)
	}
	if !s.Seed.Enabled || s.Seed.PerTicketConcurrency != 16 || s.Seed.PerValidatorConcurrency != 64 || s.Seed.GlobalConcurrency != 256 {
		t.Fatalf("unexpected default seed lane settings: %+v", s.Seed)
	}
	if _, err := parseConcurrencySettings([]byte(`{"seed_lane":{"enabled":true,"per_ticket_concurrency":100,"per_validator_concurrency":64,"global_concurrency":256}}`)); err == nil {
		t.Fatalf("expected hierarchy error")
	}
}

func TestExchangeSeedFieldsPositiveAndNonpositiveOmission(t *testing.T) {
	// Unit parity check: nonpositive seed limits are omitted independently even
	// if an in-memory/legacy grant row has seed_model set with 0 limits.
	var partial exchangeResponse
	populateSeedExchangeFields(&partial, &postgres.InferenceGrant{
		SeedModel:               pgtype.Text{String: seedModelPin, Valid: true},
		SeedCostCeilingMicrousd: 0,
		SeedRequestBudget:       0,
		SeedTokenBudget:         20_000_000,
	})
	partialBytes, err := compactJSON(partial)
	if err != nil {
		t.Fatalf("marshal: %v", err)
	}
	var partialRaw map[string]json.RawMessage
	if err := json.Unmarshal(partialBytes, &partialRaw); err != nil {
		t.Fatalf("decode: %v", err)
	}
	if string(partialRaw["seed_model"]) != `"`+seedModelPin+`"` {
		t.Fatalf("expected seed_model %q, got %s", seedModelPin, string(partialBytes))
	}
	if _, exists := partialRaw["seed_cost_ceiling_microusd"]; exists {
		t.Fatalf("zero seed_cost_ceiling_microusd must be omitted: %s", string(partialBytes))
	}
	if _, exists := partialRaw["seed_request_budget"]; exists {
		t.Fatalf("zero seed_request_budget must be omitted: %s", string(partialBytes))
	}
	if string(partialRaw["seed_token_budget"]) != "20000000" {
		t.Fatalf("positive seed_token_budget must be preserved: %s", string(partialBytes))
	}

	// Real-Postgres exchange check for a stamped seed grant.
	secret, pub, err := schnorrkel.GenerateKeypair()
	if err != nil {
		t.Fatalf("keypair: %v", err)
	}
	hotkey := ss58Encode(pub.Encode())
	upstream := fakeChatUpstream(t, nil)
	t.Cleanup(upstream.Close)
	f := newPGFixtureWithHotkey(t, chatTestConfig(t, upstream.URL), hotkey)
	testutil.SeedSQL(t, f.pool,
		`UPDATE inference_grants
		    SET status = 'pending', bearer_digest = NULL, broker_public_key = NULL, generation = 0,
		        seed_model = $2, seed_cost_ceiling_microusd = 500000, seed_request_budget = 4096, seed_token_budget = 20000000
		  WHERE grant_id = $1`,
		f.grantID, seedModelPin)

	brokerPub, _, _ := ed25519.GenerateKey(nil)
	brokerKey := base64.URLEncoding.EncodeToString(brokerPub)
	nonce := uuid.New()
	requestedAt := time.Now().UTC().Truncate(time.Microsecond)
	sig, err := secret.Sign(schnorrkel.NewSigningContext([]byte("substrate"),
		exchangeMessage(hotkey, f.grantID, brokerKey, nonce, requestedAt)))
	if err != nil {
		t.Fatalf("sign: %v", err)
	}
	encoded := sig.Encode()
	body, _ := json.Marshal(map[string]any{
		"validator_hotkey":  hotkey,
		"grant_id":          f.grantID.String(),
		"broker_public_key": brokerKey,
		"nonce":             nonce.String(),
		"requested_at":      isoformatMicro(requestedAt),
		"signature":         hex.EncodeToString(encoded[:]),
	})
	w := postExchange(f.deps, string(body), hotkey)
	if w.Code != http.StatusOK {
		t.Fatalf("exchange: %d %s", w.Code, w.Body.String())
	}
	var raw map[string]json.RawMessage
	if err := json.Unmarshal(w.Body.Bytes(), &raw); err != nil {
		t.Fatalf("decode: %v", err)
	}
	if string(raw["seed_model"]) != `"`+seedModelPin+`"` ||
		string(raw["seed_cost_ceiling_microusd"]) != "500000" ||
		string(raw["seed_request_budget"]) != "4096" ||
		string(raw["seed_token_budget"]) != "20000000" {
		t.Fatalf("unexpected exchange seed fields: %s", w.Body.String())
	}
}

// A seed call books its spend into seed_cost_microusd and, like every request,
// stores it in its own row's ledger_cost_microusd, but it never reaches the run
// ledger (SN-508). The settle outcome the #3271 trace fields come from must
// therefore report no run-ledger cost for it.
func TestSeedChatSettleReportsNoRunLedgerCost(t *testing.T) {
	f := seedFixture(t, "http://127.0.0.1:1", 1_000_000, 18, true)
	nonce := uuid.New()
	testutil.SeedSQL(t, f.pool,
		`INSERT INTO inference_requests (grant_id, nonce, generation, status, request_kind, model,
		    reserved_tokens, max_chargeable_tokens, prompt_tokens, completion_tokens, cost_microusd, started_at)
		 VALUES ($1, $2, 1, 'started', 'seed_chat', $3, 4096, 4096, 0, 0, 0, now())`,
		f.grantID, nonce, seedModelPin)
	testutil.SeedSQL(t, f.pool,
		`UPDATE inference_grants SET seed_active_requests = 1, seed_request_count = 1 WHERE grant_id = $1`, f.grantID)

	outcome := &settleOutcome{
		status: "completed", usageAvailable: true,
		promptTokens: 50, completionTokens: 200, costMicrousd: 10,
	}
	if _, _, err := f.deps.settleRequest(t.Context(),
		&proxyHeaders{grant: f.grantID, generation: 1, nonce: nonce}, outcome); err != nil {
		t.Fatalf("settle: %v", err)
	}
	var rowLedger, seedCost, qaLedger int64
	if err := f.pool.QueryRow(t.Context(),
		`SELECT r.ledger_cost_microusd, g.seed_cost_microusd, g.ledger_cost_microusd
		   FROM inference_requests r JOIN inference_grants g USING (grant_id)
		  WHERE r.grant_id = $1 AND r.nonce = $2`, f.grantID, nonce).
		Scan(&rowLedger, &seedCost, &qaLedger); err != nil {
		t.Fatalf("read: %v", err)
	}
	if rowLedger != 19 || seedCost != 19 || qaLedger != 0 {
		t.Fatalf("seed settle: row=%d seed=%d run ledger=%d", rowLedger, seedCost, qaLedger)
	}
	if outcome.ledgerCostMicrousd != nil || outcome.ledgerCostAfter != nil {
		t.Fatalf("seed call must report no run-ledger cost: booked=%v after=%v",
			outcome.ledgerCostMicrousd, outcome.ledgerCostAfter)
	}
}

// The seed lane stores its requests as request_kind 'seed_chat', the same
// string as traces.KindSeedChat, which is what the trace backfill keys on to
// keep seed spend out of the exported run-ledger cost (#3271).
func TestSeedChatStoresSeedChatRequestKind(t *testing.T) {
	var calls atomic.Int32
	upstream := seedChatUpstream(t, 50, 200, 0.000010, &calls, nil)
	f := seedFixture(t, upstream.URL, 1_000_000, 18, true)
	if w := postSeedChat(f, uuid.New()); w.Code != http.StatusOK {
		t.Fatalf("seed call status = %d, body = %s", w.Code, w.Body.String())
	}
	var kind string
	var ledger int64
	if err := f.pool.QueryRow(t.Context(),
		`SELECT request_kind, ledger_cost_microusd FROM inference_requests WHERE grant_id = $1`,
		f.grantID).Scan(&kind, &ledger); err != nil {
		t.Fatalf("read request: %v", err)
	}
	if kind != traces.KindSeedChat || ledger != 19 {
		t.Fatalf("stored seed request: kind=%q ledger=%d", kind, ledger)
	}
}
