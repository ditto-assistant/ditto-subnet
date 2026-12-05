package main

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/ditto-assistant/dittobench-api/internal/llm"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func callSeedChat(broker *inferenceBroker, source, waveToken, subpath, body string) *httptest.ResponseRecorder {
	rest := "seed/" + waveToken + "/" + strings.TrimLeft(subpath, "/")
	request := httptest.NewRequest(http.MethodPost, "/v1/inference/"+rest, strings.NewReader(body))
	request.RemoteAddr = source + ":4321"
	request.SetPathValue("rest", rest)
	recorder := httptest.NewRecorder()
	broker.handle(recorder, request)
	return recorder
}

func setupSeedBrokerSession(t *testing.T, broker *inferenceBroker, proxyURL, sourceIP string, benchVersion int, seedModel string) string {
	t.Helper()
	prepared := prepareBrokerSession(t, broker)
	activateBrokerSessionFor(t, broker, prepared, proxyURL, "openrouter", llm.V9AggregateProfileRevision, llm.HarnessModelForVersion(benchVersion))
	sessionID := prepared["session_id"]
	claimAndBindBrokerSession(t, broker, sessionID, sourceIP, benchVersion)
	broker.setHarnessBase(sessionID, "http://broker.local/v1/inference")
	broker.mu.RLock()
	session := broker.sessions[sessionID]
	broker.mu.RUnlock()
	session.mu.Lock()
	session.seedModel = seedModel
	session.seedCostCeilingMicrousd = 500_000
	session.seedRequestBudget = 4096
	session.seedTokenBudget = 20_000_000
	session.mu.Unlock()
	return sessionID
}

func TestV18SeedLaneWaveScopedCapabilityRevokesOnAckAndBlocksDuringRun(t *testing.T) {
	var calls atomic.Int64
	const seedBody = `{"model":"z-ai/glm-5.3-flash","messages":[{"role":"user","content":"extract KG"}],"max_tokens":256}`
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if r.Method != http.MethodPost || r.URL.Path != platformSeedChatAPIPath {
			t.Errorf("unexpected seed route %s %s", r.Method, r.URL.Path)
		}
		for _, header := range []string{"Authorization", "X-Ditto-Grant", "X-Ditto-Generation", "X-Ditto-Nonce", "X-Ditto-Requested-At", "X-Ditto-Proof"} {
			if r.Header.Get(header) == "" {
				t.Errorf("missing signed seed header %s", header)
			}
		}
		body, _ := io.ReadAll(r.Body)
		if string(body) != seedBody {
			t.Errorf("seed body was rewritten: %s", body)
		}
		w.Header().Set(headerSeedCostSpentMicrousd, "12500")
		w.Header().Set(headerSeedCostCeilingMicrousd, "500000")
		writeJSON(w, http.StatusOK, map[string]any{
			"id":    "gen-seed-ok",
			"model": "z-ai/glm-5.3-flash",
			"choices": []map[string]any{
				{"index": 0, "message": map[string]any{"role": "assistant", "content": `{"triples":[]}`}, "finish_reason": "stop"},
			},
			"usage": map[string]int{"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
		})
	}))
	defer upstream.Close()

	broker := newInferenceBroker(1)
	proxyURL := configureBrokerUpstream(broker, upstream)
	sessionID := setupSeedBrokerSession(t, broker, proxyURL, "192.0.2.81", protocol.BenchVersionV18, "z-ai/glm-5.3-flash")

	// Open a wave capability (as done immediately before POST /seed).
	seedBaseURL, revoke := broker.beginSeedWave(sessionID)
	const prefix = "http://broker.local/v1/inference/seed/"
	if !strings.HasPrefix(seedBaseURL, prefix) {
		t.Fatalf("unexpected seedBaseURL = %q", seedBaseURL)
	}
	waveToken := strings.TrimPrefix(seedBaseURL, prefix)

	// Valid call during active /seed wave succeeds and returns seed pacing headers.
	resp := callSeedChat(broker, "192.0.2.81", waveToken, "v1/chat/completions", seedBody)
	if resp.Code != http.StatusOK {
		t.Fatalf("active wave seed call status=%d body=%s", resp.Code, resp.Body.String())
	}
	if got := resp.Header().Get(headerSeedCostSpentMicrousd); got != "12500" {
		t.Fatalf("seed cost spent header = %q, want 12500", got)
	}
	if got := resp.Header().Get(headerSeedCostCeilingMicrousd); got != "500000" {
		t.Fatalf("seed cost ceiling header = %q, want 500000", got)
	}

	// Verify seed call NEVER touched QA token/cost/denial meters.
	broker.mu.RLock()
	session := broker.sessions[sessionID]
	broker.mu.RUnlock()
	session.mu.Lock()
	if session.promptTokens != 0 || session.completionTokens != 0 || session.ledgerCostMicrousd != 0 || session.grantDenials != 0 {
		t.Fatalf("seed call leaked into QA meters: prompt=%d comp=%d ledger=%d denials=%d",
			session.promptTokens, session.completionTokens, session.ledgerCostMicrousd, session.grantDenials)
	}
	// Simulate an active /run case while the wave token is still present: MUST be blocked 403!
	if session.runCases == nil {
		session.runCases = make(map[string]int)
	}
	session.runCases["case-1"] = 1
	session.mu.Unlock()

	duringRun := callSeedChat(broker, "192.0.2.81", waveToken, "chat/completions", seedBody)
	if duringRun.Code != http.StatusForbidden {
		t.Fatalf("seed call during /run status=%d, want 403; body=%s", duringRun.Code, duringRun.Body.String())
	}

	session.mu.Lock()
	delete(session.runCases, "case-1")
	session.mu.Unlock()

	// Immediately upon 2xx ack, revoke() kills the wave capability: MUST return 403!
	revoke()
	afterRevoke := callSeedChat(broker, "192.0.2.81", waveToken, "v1/chat/completions", seedBody)
	if afterRevoke.Code != http.StatusForbidden {
		t.Fatalf("seed call after revoke status=%d, want 403; body=%s", afterRevoke.Code, afterRevoke.Body.String())
	}
	if calls.Load() != 1 {
		t.Fatalf("blocked/revoked seed calls must never reach upstream; calls=%d", calls.Load())
	}
}

func TestV18SeedLaneCap4110PassesThroughWithoutFailingRunOrTouchingQA(t *testing.T) {
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set(headerSeedCostSpentMicrousd, "500100")
		w.Header().Set(headerSeedCostCeilingMicrousd, "500000")
		writeJSON(w, http.StatusTooManyRequests, map[string]any{
			"error_code": 4110,
			"message":    "inference grant has spent its cost ceiling",
		})
	}))
	defer upstream.Close()

	broker := newInferenceBroker(1)
	proxyURL := configureBrokerUpstream(broker, upstream)
	sessionID := setupSeedBrokerSession(t, broker, proxyURL, "192.0.2.82", protocol.BenchVersionV18, "z-ai/glm-5.3-flash")

	seedBaseURL, revoke := broker.beginSeedWave(sessionID)
	defer revoke()
	waveToken := strings.TrimPrefix(seedBaseURL, "http://broker.local/v1/inference/seed/")

	resp := callSeedChat(broker, "192.0.2.82", waveToken, "chat/completions", `{"model":"z-ai/glm-5.3-flash","messages":[{"role":"user","content":"hi"}]}`)
	if resp.Code != http.StatusTooManyRequests {
		t.Fatalf("seed 4110 status=%d, want 429; body=%s", resp.Code, resp.Body.String())
	}
	var payload map[string]any
	if err := json.Unmarshal(resp.Body.Bytes(), &payload); err != nil || payload["error_code"] != float64(4110) {
		t.Fatalf("expected 4110 pass-through, got %s", resp.Body.String())
	}

	broker.mu.RLock()
	session := broker.sessions[sessionID]
	broker.mu.RUnlock()
	session.mu.Lock()
	defer session.mu.Unlock()
	if session.grantDenials != 0 || session.grantAgentDeclines != 0 {
		t.Fatalf("seed 4110 must never increment QA denials: denials=%d agent=%d", session.grantDenials, session.grantAgentDeclines)
	}
}

func TestV18SeedLane402BalanceExhaustedPassesThroughWithoutTouchingQA(t *testing.T) {
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set(headerSeedCostSpentMicrousd, "125000")
		w.Header().Set(headerSeedCostCeilingMicrousd, "500000")
		w.Header().Set(headerSeedBalanceExhausted, "true")
		writeJSON(w, http.StatusPaymentRequired, map[string]any{
			"error_code": 4111,
			"message":    "seed balance exhausted; top up linked Ditto credits to resume",
		})
	}))
	defer upstream.Close()

	broker := newInferenceBroker(1)
	proxyURL := configureBrokerUpstream(broker, upstream)
	sessionID := setupSeedBrokerSession(t, broker, proxyURL, "192.0.2.86", protocol.BenchVersionV18, "z-ai/glm-5.3-flash")

	seedBaseURL, revoke := broker.beginSeedWave(sessionID)
	defer revoke()
	waveToken := strings.TrimPrefix(seedBaseURL, "http://broker.local/v1/inference/seed/")

	resp := callSeedChat(broker, "192.0.2.86", waveToken, "chat/completions", `{"model":"z-ai/glm-5.3-flash","messages":[{"role":"user","content":"hi"}]}`)
	if resp.Code != http.StatusPaymentRequired {
		t.Fatalf("seed 402 status=%d, want 402 Payment Required; body=%s", resp.Code, resp.Body.String())
	}
	if resp.Header().Get(headerSeedBalanceExhausted) != "true" {
		t.Fatalf("expected %s=true header to pass through", headerSeedBalanceExhausted)
	}
	var payload map[string]any
	if err := json.Unmarshal(resp.Body.Bytes(), &payload); err != nil || payload["error_code"] != float64(4111) {
		t.Fatalf("expected 4111 pass-through, got %s", resp.Body.String())
	}

	broker.mu.RLock()
	session := broker.sessions[sessionID]
	broker.mu.RUnlock()
	session.mu.Lock()
	defer session.mu.Unlock()
	if session.grantDenials != 0 || session.grantAgentDeclines != 0 {
		t.Fatalf("seed 402 must never increment QA denials: denials=%d agent=%d", session.grantDenials, session.grantAgentDeclines)
	}
}

func TestV18SeedLaneCancelsInFlightCallImmediatelyOnRevoke(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		close(entered)
		select {
		case <-r.Context().Done():
		case <-release:
		}
	}))
	defer upstream.Close()
	defer close(release)

	broker := newInferenceBroker(1)
	proxyURL := configureBrokerUpstream(broker, upstream)
	sessionID := setupSeedBrokerSession(t, broker, proxyURL, "192.0.2.83", protocol.BenchVersionV18, "z-ai/glm-5.3-flash")

	seedBaseURL, revoke := broker.beginSeedWave(sessionID)
	waveToken := strings.TrimPrefix(seedBaseURL, "http://broker.local/v1/inference/seed/")

	done := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		done <- callSeedChat(broker, "192.0.2.83", waveToken, "chat/completions", `{"model":"z-ai/glm-5.3-flash","messages":[{"role":"user","content":"slow"}]}`)
	}()
	select {
	case <-entered:
	case <-time.After(2 * time.Second):
		t.Fatal("in-flight seed call never reached upstream")
	}

	// Revoking on 2xx ack cancels any background goroutine's in-flight seed request immediately.
	revoke()
	select {
	case resp := <-done:
		if resp.Code != http.StatusForbidden {
			t.Fatalf("canceled in-flight seed call status=%d, want 403", resp.Code)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("revoke did not cancel in-flight seed request")
	}
}

func TestSeedLaneAbsentBelowV18AndWithoutSeedModel(t *testing.T) {
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusOK)
	}))
	defer upstream.Close()

	broker := newInferenceBroker(2)
	proxyURL := configureBrokerUpstream(broker, upstream)

	v17 := setupSeedBrokerSession(t, broker, proxyURL, "192.0.2.84", protocol.BenchVersionV17, "z-ai/glm-5.3-flash")
	if url, revoke := broker.beginSeedWave(v17); url != "" {
		revoke()
		t.Fatalf("v17 must not mint seed wave URL, got %q", url)
	}
	v18NoModel := setupSeedBrokerSession(t, broker, proxyURL, "192.0.2.85", protocol.BenchVersionV18, "")
	if url, revoke := broker.beginSeedWave(v18NoModel); url != "" {
		revoke()
		t.Fatalf("session without seedModel must not mint seed wave URL, got %q", url)
	}
}
