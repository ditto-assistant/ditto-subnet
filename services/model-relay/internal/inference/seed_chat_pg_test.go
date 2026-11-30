// Real-Postgres tests for the dedicated POST /seed inference lane (SN-508).
package inference

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"

	"github.com/google/uuid"

	"github.com/ditto-assistant/model-relay/internal/relayhttp"
	"github.com/ditto-assistant/model-relay/internal/testutil"
)

const (
	seedModelPin = "z-ai/glm-5.3-flash"
	seedChatBody = `{"model":"openai/gpt-oss-20b","messages":[{"role":"user","content":"extract entities"}],"max_tokens":512}`
)

func seedChatUpstream(t *testing.T, promptTokens, completionTokens int, calls *atomic.Int32, capturedModel *string) *httptest.Server {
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
				"cost":              0.001,
			},
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(resp)
	}))
	t.Cleanup(srv.Close)
	return srv
}

func seedFixture(t *testing.T, upstreamURL string, ceilingMicrousd int64, benchVersion int) *pgFixture {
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
	// Each call: 50 prompt @ 52500 + 200 completion @ 81500 = 18,925,000 / 1e6 -> ceil = 19 microusd.
	// With ceiling = 15 microusd: 1st call crosses ceiling and completes; 2nd call declines 4110.
	upstream := seedChatUpstream(t, 50, 200, &calls, &capturedModel)
	f := seedFixture(t, upstream.URL, 15, 18)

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

func TestSeedChatLaneKillSwitchReturns404(t *testing.T) {
	var calls atomic.Int32
	upstream := seedChatUpstream(t, 100, 50, &calls, nil)
	f := seedFixture(t, upstream.URL, 500_000, 18)
	testutil.SeedSQL(t, f.pool,
		`INSERT INTO inference_concurrency_settings_revisions
		    (parent_revision, scope, settings, checksum, reason, actor)
		 VALUES (0, '*', '{"seed_lane":{"enabled":false,"model":"z-ai/glm-5.3-flash"}}'::jsonb,
		         $1, 'disable seed lane', 'test-operator')`,
		strings.Repeat("ab", 32))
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
