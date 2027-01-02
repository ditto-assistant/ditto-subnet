package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/ditto-assistant/dittobench-api/internal/llm"
	"github.com/ditto-assistant/dittobench-api/internal/scoregates"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func setupBrokerSessionForBenchVersion(
	t *testing.T, upstream *httptest.Server, sourceIP string, benchVersion int,
) (*inferenceBroker, string, string) {
	t.Helper()
	broker := newInferenceBroker(1)
	proxyURL := configureBrokerUpstream(broker, upstream)
	prepared := prepareBrokerSession(t, broker)
	activateBrokerSessionFor(
		t, broker, prepared, proxyURL, "openrouter",
		llm.V19AggregateProfileRevision, llm.HarnessModelForVersion(benchVersion),
	)
	sessionID := prepared["session_id"]
	runID := claimAndBindBrokerSession(t, broker, sessionID, sourceIP, benchVersion)
	return broker, sessionID, runID
}

func callChatWithContext(
	ctx context.Context, broker *inferenceBroker, sourceIP, body string,
) *httptest.ResponseRecorder {
	req := httptest.NewRequest(http.MethodPost, "/v1/inference/chat/completions", strings.NewReader(body)).WithContext(ctx)
	req.RemoteAddr = sourceIP + ":4321"
	req.SetPathValue("rest", "chat/completions")
	rec := httptest.NewRecorder()
	broker.handle(rec, req)
	return rec
}

// TestV21CancelledChatChargesInFlightAndPostCancelBound verifies that on bench
// v21+ a dispatched chat call is priced at its request-size upper bound while
// in flight and keeps that bound when cancelled by the harness, feeding both
// details.priced_cost and run_budget while leaving settled receipt counters
// (4104 confirmation and broker.snapshot PromptTokens) strictly receipt-only.
func TestV21CancelledChatChargesInFlightAndPostCancelBound(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	var upstreamLen atomic.Uint64
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		upstreamLen.Store(uint64(len(body)))
		close(entered)
		select {
		case <-r.Context().Done():
		case <-release:
		}
	}))
	defer upstream.Close()
	defer close(release)

	const sourceIP = "192.0.2.210"
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV21)

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		done <- callChatWithContext(ctx, broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"speculative parallel prompt"}]}`)
	}()

	select {
	case <-entered:
	case <-time.After(3 * time.Second):
		t.Fatal("chat request did not reach upstream")
	}
	wantBound := upstreamLen.Load()
	if wantBound == 0 {
		t.Fatal("expected non-empty upstream request body")
	}

	// While still in flight, sessionPricedUsage immediately exposes the bound.
	inFlightUsage, ok := broker.sessionPricedUsage(sessionID)
	if !ok || inFlightUsage.promptTokens != wantBound || inFlightUsage.chatPendingBytes != wantBound ||
		inFlightUsage.chatCancelledPromptTokens != 0 || inFlightUsage.completionTokens != 0 {
		t.Fatalf("in-flight priced usage = %+v ok=%v, want pending/prompt=%d", inFlightUsage, ok, wantBound)
	}

	// Cancel from the harness side.
	cancel()
	select {
	case rec := <-done:
		if rec.Code != http.StatusConflict {
			t.Fatalf("cancelled chat status = %d, want 409", rec.Code)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("cancelled chat handler did not return")
	}

	afterUsage, ok := broker.sessionPricedUsage(sessionID)
	if !ok || afterUsage.chatPendingBytes != 0 || afterUsage.chatCancelledPromptTokens != wantBound ||
		afterUsage.promptTokens != wantBound || afterUsage.completionTokens != 0 {
		t.Fatalf("post-cancel priced usage = %+v ok=%v, want cancelled/prompt=%d", afterUsage, ok, wantBound)
	}

	// Settled snapshot counters stay strictly receipt-only (0 settled tokens,
	// 1 caller cancel, promptBytes recorded), so v9AggregateModelTelemetry and
	// 4104 confirmation never mistake byte bounds for settled receipts.
	snap, err := broker.snapshot(sessionID)
	if err != nil {
		t.Fatal(err)
	}
	if snap.PromptTokens != 0 || snap.CompletionTokens != 0 || snap.CallerCancellations != 1 || snap.PromptBytes != wantBound {
		t.Fatalf("snapshot = %+v, want 0 settled tokens, 1 caller cancel, promptBytes=%d", snap, wantBound)
	}

	broker.mu.RLock()
	session := broker.sessions[sessionID]
	broker.mu.RUnlock()
	session.mu.Lock()
	session.requestBudget, session.tokenBudget, session.maxOutputTokens = 100, wantBound, 1024
	matches4104 := declineMatchesBudgetEvidenceLocked(session, platformDeclineTokenBudgetExhausted, false, wantBound)
	session.mu.Unlock()
	if matches4104 {
		t.Fatal("cancelled byte bound must not confirm a 4104 settled-token decline")
	}

	// Both scored (wholeRun != nil) and practice (wholeRun == nil) priced_cost
	// include the cancelled bound.
	srv := &server{broker: broker}
	wholeRun := &protocol.TokenUsage{
		AccountingVersion: 2, Status: "complete", Requests: 2, Successes: 1, UsageAvailable: 1,
		PromptTokens: 1000, CompletionTokens: 200, TotalTokens: 1200,
	}
	scored := srv.v16PricedCostFor(protocol.BenchVersionV21, scoregates.PricedCostEnforce, wholeRun, sessionID, 350)
	if scored == nil || scored.PromptTokens != 1000+wantBound || scored.CompletionTokens != 200 {
		t.Fatalf("scored priced_cost = %+v, want prompt=%d completion=200", scored, 1000+wantBound)
	}
	practice := srv.v16PricedCostFor(protocol.BenchVersionV21, scoregates.PricedCostEnforce, nil, sessionID, 350)
	if practice == nil || practice.PromptTokens != wantBound || practice.CompletionTokens != 0 {
		t.Fatalf("practice priced_cost = %+v, want prompt=%d completion=0", practice, wantBound)
	}
}

// TestV21CancelledChatOnTeardownKeepsBound verifies that run/session teardown
// cancelling an in-flight chat call keeps its request-size upper bound.
func TestV21CancelledChatOnTeardownKeepsBound(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	var upstreamLen atomic.Uint64
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		upstreamLen.Store(uint64(len(body)))
		close(entered)
		select {
		case <-r.Context().Done():
		case <-release:
		}
	}))
	defer upstream.Close()
	defer close(release)

	const sourceIP = "192.0.2.211"
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV21)

	done := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		done <- callChatWithContext(context.Background(), broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"teardown cancel"}]}`)
	}()
	<-entered

	broker.mu.RLock()
	session := broker.sessions[sessionID]
	broker.mu.RUnlock()
	destroyBrokerSession(session)

	select {
	case rec := <-done:
		if rec.Code != http.StatusConflict {
			t.Fatalf("teardown cancelled chat status = %d, want 409", rec.Code)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("teardown did not cancel in-flight chat")
	}

	got, ok := broker.sessionPricedUsage(sessionID)
	if !ok || got.chatPendingBytes != 0 || got.chatCancelledPromptTokens != upstreamLen.Load() {
		t.Fatalf("post-teardown priced usage = %+v, want cancelled=%d pending=0", got, upstreamLen.Load())
	}
}

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

type eofCancelReadCloser struct {
	io.ReadCloser
	onEOF func()
}

func (r *eofCancelReadCloser) Read(p []byte) (int, error) {
	n, err := r.ReadCloser.Read(p)
	if err == io.EOF && r.onEOF != nil {
		r.onEOF()
		r.onEOF = nil
	}
	return n, err
}

// TestV21CancelledChatAfterResponseUsesExactUsage verifies end-to-end that if
// the relay response body with provider usage was completely read before
// cancellation is observed, proxy() charges the exact prompt and completion
// tokens instead of the request-size byte bound.
func TestV21CancelledChatAfterResponseUsesExactUsage(t *testing.T) {
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = io.WriteString(w, `{"choices":[{"message":{"content":"done"}}],"usage":{"prompt_tokens":123,"completion_tokens":456}}`)
	}))
	defer upstream.Close()

	const sourceIP = "192.0.2.212"
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV21)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	baseRT := broker.client.Transport
	broker.client.Transport = roundTripFunc(func(req *http.Request) (*http.Response, error) {
		resp, err := baseRT.RoundTrip(req)
		if err != nil {
			return nil, err
		}
		resp.Body = &eofCancelReadCloser{ReadCloser: resp.Body, onEOF: cancel}
		return resp, nil
	})

	rec := callChatWithContext(ctx, broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"cancel right after response body arrives"}]}`)
	if rec.Code != http.StatusConflict {
		t.Fatalf("cancelled-after-response status = %d, want 409", rec.Code)
	}

	got, ok := broker.sessionPricedUsage(sessionID)
	if !ok || got.chatPendingBytes != 0 || got.chatCancelledPromptTokens != 123 ||
		got.chatCancelledCompletionTokens != 456 || got.promptTokens != 123 || got.completionTokens != 456 {
		t.Fatalf("cancelled-after-response usage = %+v, want prompt=123 completion=456", got)
	}
	snap, err := broker.snapshot(sessionID)
	if err != nil {
		t.Fatal(err)
	}
	if snap.PromptTokens != 0 || snap.CompletionTokens != 0 || snap.CallerCancellations != 1 {
		t.Fatalf("snapshot = %+v, want 0 settled tokens and 1 caller cancel", snap)
	}

	// Verify scored priced_cost folds both prompt and completion tokens in.
	srv := &server{broker: broker}
	wholeRun := &protocol.TokenUsage{
		AccountingVersion: 2, Status: "complete", Requests: 2, Successes: 1, UsageAvailable: 1,
		PromptTokens: 500, CompletionTokens: 100, TotalTokens: 600,
	}
	summary := srv.v16PricedCostFor(protocol.BenchVersionV21, scoregates.PricedCostEnforce, wholeRun, sessionID, 350)
	if summary == nil || summary.PromptTokens != 623 || summary.CompletionTokens != 556 {
		t.Fatalf("priced_cost = %+v, want prompt=623 completion=556", summary)
	}
}

// TestV21ChatSettlementMatrix covers every non-success settlement outcome:
// unreadable body, 2xx cancelled without usage, transport failure without
// cancel, readable non-2xx without usage, and metered non-2xx with usage.
func TestV21ChatSettlementMatrix(t *testing.T) {
	tests := []struct {
		name           string
		status         int
		body           []byte
		unreadable     bool
		cancelled      bool
		wantPrompt     uint64
		wantCompletion uint64
	}{
		{
			name:       "in-flight cancel keeps byte bound",
			status:     0,
			cancelled:  true,
			wantPrompt: 500,
		},
		{
			name:       "transport failure with no response is not charged",
			status:     0,
			cancelled:  false,
			wantPrompt: 0,
		},
		{
			name:       "unreadable response body keeps byte bound",
			status:     http.StatusOK,
			unreadable: true,
			cancelled:  false,
			wantPrompt: 500,
		},
		{
			name:       "cancelled during body read keeps byte bound",
			status:     http.StatusOK,
			unreadable: true,
			cancelled:  true,
			wantPrompt: 500,
		},
		{
			name:           "cancelled after 2xx with usage charges exact tokens",
			status:         http.StatusOK,
			body:           []byte(`{"usage":{"prompt_tokens":80,"completion_tokens":40}}`),
			cancelled:      true,
			wantPrompt:     80,
			wantCompletion: 40,
		},
		{
			name:       "cancelled after 2xx without usage keeps byte bound",
			status:     http.StatusOK,
			body:       []byte(`{"choices":[{"message":{"content":"hi"}}]}`),
			cancelled:  true,
			wantPrompt: 500,
		},
		{
			name:       "readable non-2xx without usage is not charged",
			status:     http.StatusBadGateway,
			body:       []byte(`{"error":"upstream down"}`),
			cancelled:  false,
			wantPrompt: 0,
		},
		{
			name:       "cancelled after readable 400 without usage is not charged",
			status:     http.StatusBadRequest,
			body:       []byte(`{"error":"bad request"}`),
			cancelled:  true,
			wantPrompt: 0,
		},
		{
			name:           "metered non-2xx with usage charges exact tokens",
			status:         http.StatusTooManyRequests,
			body:           []byte(`{"usage":{"prompt_tokens":90,"completion_tokens":15}}`),
			cancelled:      false,
			wantPrompt:     90,
			wantCompletion: 15,
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			session := &brokerSession{chatPendingBytes: 500}
			pending := uint64(500)
			settleChatPendingOnNonSuccessLocked(session, &pending, tc.status, tc.body, tc.unreadable, tc.cancelled)
			if pending != 0 || session.chatPendingBytes != 0 {
				t.Fatalf("pending leaked: local=%d session=%d", pending, session.chatPendingBytes)
			}
			if session.chatCancelledPromptTokens != tc.wantPrompt || session.chatCancelledCompletionTokens != tc.wantCompletion {
				t.Fatalf("got prompt=%d completion=%d, want %d/%d",
					session.chatCancelledPromptTokens, session.chatCancelledCompletionTokens, tc.wantPrompt, tc.wantCompletion)
			}
		})
	}
}

// TestV21PreDispatchCancelAndTransportFailureNotCharged verifies that a chat
// request cancelled before upstream dispatch never reaches upstream and books
// 0 tokens, and a transport failure with no response books 0 tokens.
func TestV21PreDispatchCancelAndTransportFailureNotCharged(t *testing.T) {
	var calls atomic.Int64
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		calls.Add(1)
		// Drop connection without sending a response to simulate transport error.
		if hj, ok := w.(http.Hijacker); ok {
			if conn, _, err := hj.Hijack(); err == nil {
				_ = conn.Close()
				return
			}
		}
		w.WriteHeader(http.StatusBadGateway)
	}))
	defer upstream.Close()

	const sourceIP = "192.0.2.213"
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV21)

	// 1. Pre-dispatch cancel: context already cancelled before handleChat runs.
	preCtx, preCancel := context.WithCancel(context.Background())
	preCancel()
	rec := callChatWithContext(preCtx, broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"already cancelled"}]}`)
	if rec.Code != http.StatusConflict {
		t.Fatalf("pre-dispatch cancel status = %d, want 409", rec.Code)
	}
	if calls.Load() != 0 {
		t.Fatalf("pre-dispatch cancelled call reached upstream %d times", calls.Load())
	}
	got, ok := broker.sessionPricedUsage(sessionID)
	if !ok || got.promptTokens != 0 || got.chatPendingBytes != 0 || got.chatCancelledPromptTokens != 0 {
		t.Fatalf("pre-dispatch cancel charged tokens: %+v", got)
	}

	// 2. Transport failure with no response (not cancelled): not charged.
	rec = callChatWithContext(context.Background(), broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"transport drop"}]}`)
	if rec.Code != http.StatusBadGateway {
		t.Fatalf("transport drop status = %d, want 502", rec.Code)
	}
	if calls.Load() != 1 {
		t.Fatalf("transport drop calls = %d, want 1", calls.Load())
	}
	got, ok = broker.sessionPricedUsage(sessionID)
	if !ok || got.promptTokens != 0 || got.chatPendingBytes != 0 || got.chatCancelledPromptTokens != 0 {
		t.Fatalf("transport failure charged tokens: %+v", got)
	}
}

// TestV21NormalChatCompletionDoesNotDoubleCount verifies that a normal 2xx
// chat completion releases its pending byte bound atomically and prices only
// the settled provider tokens.
func TestV21NormalChatCompletionDoesNotDoubleCount(t *testing.T) {
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]any{
			"choices": []map[string]any{{"message": map[string]any{"content": "ok"}}},
			"usage":   map[string]int{"prompt_tokens": 35, "completion_tokens": 12},
		})
	}))
	defer upstream.Close()

	const sourceIP = "192.0.2.214"
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV21)

	rec := callChatWithContext(context.Background(), broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"hello world"}]}`)
	if rec.Code != http.StatusOK {
		t.Fatalf("normal chat status = %d: %s", rec.Code, rec.Body.String())
	}
	got, ok := broker.sessionPricedUsage(sessionID)
	if !ok || got.chatPendingBytes != 0 || got.chatCancelledPromptTokens != 0 ||
		got.chatCancelledCompletionTokens != 0 || got.promptTokens != 35 || got.completionTokens != 12 {
		t.Fatalf("normal 2xx priced usage = %+v, want exact 35/12 with 0 pending/cancelled", got)
	}
}

// TestV20FrozenContractUnchangedOnCancelledChatAndEmbedding verifies that
// bench_version 20 (active/frozen) does NOT activate cancelled/in-flight chat
// or embedding pricing bounds, preventing a mid-bench rescore.
func TestV20FrozenContractUnchangedOnCancelledChatAndEmbedding(t *testing.T) {
	chatEntered := make(chan struct{})
	embedEntered := make(chan struct{})
	release := make(chan struct{})
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case platformInferenceAPIPath:
			close(chatEntered)
		case platformEmbeddingAPIPath:
			close(embedEntered)
		}
		select {
		case <-r.Context().Done():
		case <-release:
		}
	}))
	defer upstream.Close()
	defer close(release)

	const sourceIP = "192.0.2.215"
	broker, sessionID, runID := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV20)
	if !broker.beginEmbeddingPhase(sessionID, runID) {
		t.Fatal("failed to begin embedding phase")
	}
	defer broker.endEmbeddingPhase(sessionID, runID)

	chatCtx, cancelChat := context.WithCancel(context.Background())
	chatDone := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		chatDone <- callChatWithContext(chatCtx, broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"v20 frozen"}]}`)
	}()
	<-chatEntered
	cancelChat()
	<-chatDone

	embedCtx, cancelEmbed := context.WithCancel(context.Background())
	embedDone := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		req := httptest.NewRequest(http.MethodPost, embeddingAPIPath,
			bytes.NewBufferString(`{"model":"embeddinggemma","input":["v20 frozen embedding"]}`)).WithContext(embedCtx)
		req.RemoteAddr = sourceIP + ":4321"
		rec := httptest.NewRecorder()
		broker.handleEmbedding(rec, req)
		embedDone <- rec
	}()
	<-embedEntered
	cancelEmbed()
	<-embedDone

	got, ok := broker.sessionPricedUsage(sessionID)
	if !ok || got.promptTokens != 0 || got.completionTokens != 0 || got.embeddingTokens != 0 ||
		got.chatPendingBytes != 0 || got.chatCancelledPromptTokens != 0 {
		t.Fatalf("v20 frozen contract booked cancelled tokens: %+v", got)
	}
}

// TestV21RunBudgetStopsAdmittingAfterCancelledChatSpend verifies that a v21
// harness cancelling large chat calls exhausts its per-run cost budget rather
// than getting free unbudgeted inference.
func TestV21RunBudgetStopsAdmittingAfterCancelledChatSpend(t *testing.T) {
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

	const sourceIP = "192.0.2.216"
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV21)
	srv := &server{broker: broker}
	// A 1-case v21 budget is ceil($0.50 / 350) = 1,428,572 nano-USD.
	// At 40 nano-USD / prompt token, 40,000 bytes = 1,600,000 nano-USD > budget.
	budget := srv.newRunBudget(protocol.BenchVersionV21, sessionID, 1)
	if budget == nil {
		t.Fatal("expected v21 run budget")
	}
	if !budget.admit() {
		t.Fatal("expected first case to be admitted before spend")
	}

	largePayload, err := json.Marshal(map[string]any{
		"model":    "ignored",
		"messages": []map[string]string{{"role": "user", "content": strings.Repeat("a", 40_000)}},
	})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		done <- callChatWithContext(ctx, broker, sourceIP, string(largePayload))
	}()
	<-entered
	cancel()
	<-done

	if budget.admit() {
		t.Fatal("run budget admitted a second case after cancelled chat spend exceeded budget")
	}
	summary := budget.summary()
	if !summary.Exhausted || summary.Reason != protocol.RunBudgetExhaustedReason || summary.SpentNanoUSDAtCutoff < budget.budget {
		t.Fatalf("unexpected run budget summary after cancelled chat spend: %+v", summary)
	}
}

// TestV21EmbeddingCancellationPricing distinguishes pre-dispatch queue cancels
// (uncharged), post-dispatch in-flight/cancelled calls (charged at serialized
// request-size bound), transport failures (uncharged), and normal 2xx calls
// (no double-count).
func TestV21EmbeddingCancellationPricing(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	var upstreamLen atomic.Uint64
	var mode atomic.Int32 // 0=block-until-cancel, 1=transport-drop, 2=200-ok
	vector := make([]float64, embeddingDimensions)
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		switch mode.Load() {
		case 0:
			upstreamLen.Store(uint64(len(body)))
			close(entered)
			select {
			case <-r.Context().Done():
			case <-release:
			}
		case 1:
			if hj, ok := w.(http.Hijacker); ok {
				if conn, _, err := hj.Hijack(); err == nil {
					_ = conn.Close()
					return
				}
			}
			w.WriteHeader(http.StatusBadGateway)
		case 2:
			writeJSON(w, http.StatusOK, map[string]any{
				"object": "list", "model": hostedEmbeddingModel,
				"data":  []map[string]any{{"object": "embedding", "index": 0, "embedding": vector}},
				"usage": map[string]int{"prompt_tokens": 11, "total_tokens": 11},
			})
		}
	}))
	defer upstream.Close()
	defer close(release)

	originalLane := v8EmbeddingSessionConcurrency
	v8EmbeddingSessionConcurrency = 1
	t.Cleanup(func() { v8EmbeddingSessionConcurrency = originalLane })

	const sourceIP = "192.0.2.217"
	broker, sessionID, runID := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV21)
	if !broker.beginEmbeddingPhase(sessionID, runID) {
		t.Fatal("failed to begin embedding phase")
	}
	defer broker.endEmbeddingPhase(sessionID, runID)

	// Start one dispatched embedding call holding the single lane slot.
	ctx1, cancel1 := context.WithCancel(context.Background())
	done1 := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		req := httptest.NewRequest(http.MethodPost, embeddingAPIPath,
			bytes.NewBufferString(`{"model":"embeddinggemma","input":["in-flight embedding payload"]}`)).WithContext(ctx1)
		req.RemoteAddr = sourceIP + ":4321"
		rec := httptest.NewRecorder()
		broker.handleEmbedding(rec, req)
		done1 <- rec
	}()
	<-entered
	wantBound := upstreamLen.Load()

	// While in flight, sessionPricedUsage prices the pending embedding bound.
	inFlight, _ := broker.sessionPricedUsage(sessionID)
	if inFlight.embeddingTokens != wantBound {
		t.Fatalf("in-flight embeddingTokens = %d, want %d", inFlight.embeddingTokens, wantBound)
	}

	// Queue a second embedding behind the full lane and cancel it before
	// dispatch: must NOT be charged.
	ctx2, cancel2 := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel2()
	req2 := httptest.NewRequest(http.MethodPost, embeddingAPIPath,
		bytes.NewBufferString(`{"model":"embeddinggemma","input":["queued pre-dispatch cancel"]}`)).WithContext(ctx2)
	req2.RemoteAddr = sourceIP + ":4321"
	rec2 := httptest.NewRecorder()
	broker.handleEmbedding(rec2, req2)
	if rec2.Code != http.StatusServiceUnavailable {
		t.Fatalf("queued cancel status = %d, want 503", rec2.Code)
	}

	// Now cancel the dispatched first call: keeps its request-size bound.
	cancel1()
	<-done1
	afterCancel, _ := broker.sessionPricedUsage(sessionID)
	if afterCancel.embeddingTokens != wantBound {
		t.Fatalf("after cancel embeddingTokens = %d, want %d (queued cancel must not add)", afterCancel.embeddingTokens, wantBound)
	}

	// Transport drop with no response (not cancelled): not charged.
	mode.Store(1)
	if rec := callEmbedding(broker, sourceIP, "transport failure"); rec.Code != http.StatusBadGateway {
		t.Fatalf("transport drop status = %d, want 502", rec.Code)
	}
	afterDrop, _ := broker.sessionPricedUsage(sessionID)
	if afterDrop.embeddingTokens != wantBound {
		t.Fatalf("transport drop changed embeddingTokens = %d, want %d", afterDrop.embeddingTokens, wantBound)
	}

	// Normal 2xx: adds only exact prompt_tokens (11), no double count.
	mode.Store(2)
	if rec := callEmbedding(broker, sourceIP, "normal ok"); rec.Code != http.StatusOK {
		t.Fatalf("normal embedding status = %d: %s", rec.Code, rec.Body.String())
	}
	afterOK, _ := broker.sessionPricedUsage(sessionID)
	if afterOK.embeddingTokens != wantBound+11 {
		t.Fatalf("after normal 2xx embeddingTokens = %d, want %d", afterOK.embeddingTokens, wantBound+11)
	}
}
