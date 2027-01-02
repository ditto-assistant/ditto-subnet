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

// TestV20CancelledChatChargesInFlightAndPostCancelBound verifies that on bench
// v20+ a dispatched chat call is priced at its request-size upper bound while
// in flight and keeps that bound when cancelled by the harness, feeding both
// details.priced_cost and run_budget while leaving settled receipt counters
// (4104 confirmation and broker.snapshot PromptTokens) strictly receipt-only.
func TestV20CancelledChatChargesInFlightAndPostCancelBound(t *testing.T) {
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
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV20)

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
	scored := srv.v16PricedCostFor(protocol.BenchVersionV20, scoregates.PricedCostEnforce, wholeRun, sessionID, 350)
	if scored == nil || scored.PromptTokens != 1000+wantBound || scored.CompletionTokens != 200 {
		t.Fatalf("scored priced_cost = %+v, want prompt=%d completion=200", scored, 1000+wantBound)
	}
	practice := srv.v16PricedCostFor(protocol.BenchVersionV20, scoregates.PricedCostEnforce, nil, sessionID, 350)
	if practice == nil || practice.PromptTokens != wantBound || practice.CompletionTokens != 0 {
		t.Fatalf("practice priced_cost = %+v, want prompt=%d completion=0", practice, wantBound)
	}
}

// TestV20CancelledChatOnTeardownKeepsBound verifies that run/session teardown
// cancelling an in-flight chat call keeps its request-size upper bound.
func TestV20CancelledChatOnTeardownKeepsBound(t *testing.T) {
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
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV20)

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

// TestV20CancelledChatAfterResponseUsesExactUsage verifies end-to-end that if
// the relay response body with provider usage was completely read before
// cancellation is observed, proxy() charges the exact prompt and completion
// tokens instead of the request-size byte bound, and that scored wholeRun
// (constructed via broker.snapshot + relayUsageSince) neither double-counts
// nor drops those tokens.
func TestV20CancelledChatAfterResponseUsesExactUsage(t *testing.T) {
	var callNum atomic.Int32
	enteredInFlight := make(chan struct{})
	releaseInFlight := make(chan struct{})
	var inFlightLen atomic.Uint64
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		switch callNum.Add(1) {
		case 1:
			w.Header().Set("Content-Type", "application/json")
			_, _ = io.WriteString(w, `{"choices":[{"message":{"content":"normal"}}],"usage":{"prompt_tokens":500,"completion_tokens":100}}`)
		case 2:
			w.Header().Set("Content-Type", "application/json")
			_, _ = io.WriteString(w, `{"choices":[{"message":{"content":"done"}}],"usage":{"prompt_tokens":123,"completion_tokens":456}}`)
		default:
			inFlightLen.Store(uint64(len(body)))
			close(enteredInFlight)
			select {
			case <-r.Context().Done():
			case <-releaseInFlight:
			}
		}
	}))
	defer upstream.Close()
	defer close(releaseInFlight)

	const sourceIP = "192.0.2.212"
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV20)

	startSnap, err := broker.snapshot(sessionID)
	if err != nil {
		t.Fatal(err)
	}

	// Call 1: normal 200 completion (500 prompt, 100 completion).
	rec1 := callChatWithContext(context.Background(), broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"normal call"}]}`)
	if rec1.Code != http.StatusOK {
		t.Fatalf("normal call status = %d, want 200", rec1.Code)
	}

	// Call 2: 200 with usage, cancelled right at EOF of response body read.
	ctx2, cancel2 := context.WithCancel(context.Background())
	defer cancel2()
	baseRT := broker.client.Transport
	broker.client.Transport = roundTripFunc(func(req *http.Request) (*http.Response, error) {
		resp, rtErr := baseRT.RoundTrip(req)
		if rtErr != nil {
			return nil, rtErr
		}
		if callNum.Load() == 2 {
			resp.Body = &eofCancelReadCloser{ReadCloser: resp.Body, onEOF: cancel2}
		}
		return resp, nil
	})
	rec2 := callChatWithContext(ctx2, broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"cancel right after response body arrives"}]}`)
	if rec2.Code != http.StatusConflict {
		t.Fatalf("cancelled-after-response status = %d, want 409", rec2.Code)
	}

	// Call 3: cancelled in flight before any response arrives (keeps byte bound).
	ctx3, cancel3 := context.WithCancel(context.Background())
	done3 := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		done3 <- callChatWithContext(ctx3, broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"cancelled in flight before response"}]}`)
	}()
	<-enteredInFlight
	cancel3()
	if rec3 := <-done3; rec3.Code != http.StatusConflict {
		t.Fatalf("in-flight cancel status = %d, want 409", rec3.Code)
	}
	wantBound := inFlightLen.Load()

	// Construct wholeRun via the exact scored production path (broker.snapshot
	// + relayUsageSince): it carries ONLY call 1's settled 2xx receipt (500/100).
	endSnap, err := broker.snapshot(sessionID)
	if err != nil {
		t.Fatal(err)
	}
	if endSnap.PromptTokens != 500 || endSnap.CompletionTokens != 100 || endSnap.CallerCancellations != 2 {
		t.Fatalf("end snapshot = %+v, want 500/100 settled tokens and 2 caller cancels", endSnap)
	}
	wholeRun, err := relayUsageSince(startSnap, endSnap)
	if err != nil {
		t.Fatal(err)
	}
	if wholeRun.PromptTokens != 500 || wholeRun.CompletionTokens != 100 {
		t.Fatalf("wholeRun = %+v, want strictly settled 500/100", wholeRun)
	}

	// sessionPricedUsage (used by run_budget and practice priced_cost) and
	// scored v16PricedCostFor(..., &wholeRun, ...) agree identically:
	// 500 (normal) + 123 (cancelled after 200 read) + wantBound (in-flight cancel),
	// and 100 + 456 completion tokens, with zero double-counting.
	wantPrompt := 500 + 123 + wantBound
	wantCompletion := uint64(100 + 456)
	sessionUsage, ok := broker.sessionPricedUsage(sessionID)
	if !ok || sessionUsage.chatPendingBytes != 0 ||
		sessionUsage.promptTokens != wantPrompt || sessionUsage.completionTokens != wantCompletion {
		t.Fatalf("sessionPricedUsage = %+v, want prompt=%d completion=%d", sessionUsage, wantPrompt, wantCompletion)
	}

	srv := &server{broker: broker}
	scored := srv.v16PricedCostFor(protocol.BenchVersionV20, scoregates.PricedCostEnforce, &wholeRun, sessionID, 350)
	if scored == nil || scored.PromptTokens != wantPrompt || scored.CompletionTokens != wantCompletion {
		t.Fatalf("scored priced_cost = %+v, want prompt=%d completion=%d", scored, wantPrompt, wantCompletion)
	}
	practice := srv.v16PricedCostFor(protocol.BenchVersionV20, scoregates.PricedCostEnforce, nil, sessionID, 350)
	if practice == nil || practice.PromptTokens != wantPrompt || practice.CompletionTokens != wantCompletion {
		t.Fatalf("practice priced_cost = %+v, want prompt=%d completion=%d", practice, wantPrompt, wantCompletion)
	}
}

// TestV20ChatSettlementMatrix covers every non-success settlement outcome:
// unreadable body, readable empty 2xx, 2xx without usage, transport failure
// without cancel, readable non-2xx without usage, and metered non-2xx with usage.
func TestV20ChatSettlementMatrix(t *testing.T) {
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
			name:       "readable empty 2xx keeps byte bound",
			status:     http.StatusOK,
			body:       nil,
			unreadable: false,
			cancelled:  false,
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
			name:       "readable empty non-2xx is not charged",
			status:     http.StatusBadGateway,
			body:       nil,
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

// TestV20ReadableEmpty2xxChatKeepsBoundWhileTransportDropChargesZero exercises
// proxy() end-to-end for a readable empty 200 response vs a transport failure
// with no response.
func TestV20ReadableEmpty2xxChatKeepsBoundWhileTransportDropChargesZero(t *testing.T) {
	var mode atomic.Int32 // 0=empty-200, 1=transport-drop
	var empty200Len atomic.Uint64
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		if mode.Load() == 0 {
			empty200Len.Store(uint64(len(body)))
			w.WriteHeader(http.StatusOK)
			return
		}
		if hj, ok := w.(http.Hijacker); ok {
			if conn, _, err := hj.Hijack(); err == nil {
				_ = conn.Close()
				return
			}
		}
		w.WriteHeader(http.StatusBadGateway)
	}))
	defer upstream.Close()

	const sourceIP = "192.0.2.218"
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV20)

	// 1. Readable empty 200 retains the request-size byte bound.
	rec := callChatWithContext(context.Background(), broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"empty 200 response"}]}`)
	if rec.Code != http.StatusBadGateway {
		t.Fatalf("empty 200 status = %d, want 502", rec.Code)
	}
	wantBound := empty200Len.Load()
	got, ok := broker.sessionPricedUsage(sessionID)
	if !ok || got.chatPendingBytes != 0 || got.chatCancelledPromptTokens != wantBound || got.promptTokens != wantBound {
		t.Fatalf("empty 200 priced usage = %+v, want bound=%d", got, wantBound)
	}

	// 2. Transport failure with no response adds 0.
	mode.Store(1)
	rec = callChatWithContext(context.Background(), broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"transport drop no response"}]}`)
	if rec.Code != http.StatusBadGateway {
		t.Fatalf("transport drop status = %d, want 502", rec.Code)
	}
	got, ok = broker.sessionPricedUsage(sessionID)
	if !ok || got.chatPendingBytes != 0 || got.chatCancelledPromptTokens != wantBound || got.promptTokens != wantBound {
		t.Fatalf("transport drop changed priced usage = %+v, want unchanged bound=%d", got, wantBound)
	}
}

// TestV20PreDispatchCancelAndTransportFailureNotCharged verifies that a chat
// request cancelled before upstream dispatch never reaches upstream and books
// 0 tokens, and a transport failure with no response books 0 tokens.
func TestV20PreDispatchCancelAndTransportFailureNotCharged(t *testing.T) {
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
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV20)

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

// TestV20NormalChatCompletionDoesNotDoubleCount verifies that a normal 2xx
// chat completion releases its pending byte bound atomically and prices only
// the settled provider tokens.
func TestV20NormalChatCompletionDoesNotDoubleCount(t *testing.T) {
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]any{
			"choices": []map[string]any{{"message": map[string]any{"content": "ok"}}},
			"usage":   map[string]int{"prompt_tokens": 35, "completion_tokens": 12},
		})
	}))
	defer upstream.Close()

	const sourceIP = "192.0.2.214"
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV20)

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

// TestV20Uncancelled2xxWithoutUsageKeepsBound verifies proxy() end-to-end when
// an uncancelled, readable non-empty 2xx chat response omits valid provider
// usage: the pending byte bound is booked into the unsettled prompt-token bound
// rather than dropped, while settled receipt counters stay receipt-only and
// usageUnavailable still records the missing receipt.
func TestV20Uncancelled2xxWithoutUsageKeepsBound(t *testing.T) {
	var upstreamLen atomic.Uint64
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		upstreamLen.Store(uint64(len(body)))
		writeJSON(w, http.StatusOK, map[string]any{
			"choices": []map[string]any{{"message": map[string]any{"content": "ok without usage"}}},
		})
	}))
	defer upstream.Close()

	const sourceIP = "192.0.2.220"
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV20)

	rec := callChatWithContext(context.Background(), broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"200 without usage"}]}`)
	if rec.Code != http.StatusOK {
		t.Fatalf("uncancelled 200 without usage status = %d: %s", rec.Code, rec.Body.String())
	}
	wantBound := upstreamLen.Load()
	if wantBound == 0 {
		t.Fatal("expected non-empty upstream request body")
	}
	got, ok := broker.sessionPricedUsage(sessionID)
	if !ok || got.chatPendingBytes != 0 || got.chatCancelledPromptTokens != wantBound ||
		got.chatCancelledCompletionTokens != 0 || got.promptTokens != wantBound ||
		got.completionTokens != 0 || got.usageUnavailable != 1 {
		t.Fatalf("uncancelled 2xx without usage priced usage = %+v, want bound=%d usageUnavailable=1", got, wantBound)
	}
	snap, err := broker.snapshot(sessionID)
	if err != nil {
		t.Fatal(err)
	}
	if snap.Successes != 1 || snap.UsageUnavailable != 1 || snap.PromptTokens != 0 || snap.CompletionTokens != 0 {
		t.Fatalf("snapshot = %+v, want 1 success, 1 usageUnavailable, 0 settled tokens", snap)
	}
	srv := &server{broker: broker}
	practice := srv.v16PricedCostFor(protocol.BenchVersionV20, scoregates.PricedCostEnforce, nil, sessionID, 350)
	if practice == nil || practice.PromptTokens != wantBound || practice.CompletionTokens != 0 {
		t.Fatalf("practice priced_cost = %+v, want prompt=%d completion=0", practice, wantBound)
	}
}

// TestV19FrozenContractUnchangedOnCancelledChatAndEmbedding verifies that
// bench_version 19 (frozen) does NOT activate cancelled/in-flight chat or
// embedding pricing bounds, while bench_version 20 does.
func TestV19FrozenContractUnchangedOnCancelledChatAndEmbedding(t *testing.T) {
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
	broker, sessionID, runID := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV19)
	if !broker.beginEmbeddingPhase(sessionID, runID) {
		t.Fatal("failed to begin embedding phase")
	}
	defer broker.endEmbeddingPhase(sessionID, runID)

	chatCtx, cancelChat := context.WithCancel(context.Background())
	chatDone := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		chatDone <- callChatWithContext(chatCtx, broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"v19 frozen"}]}`)
	}()
	<-chatEntered
	cancelChat()
	<-chatDone

	embedCtx, cancelEmbed := context.WithCancel(context.Background())
	embedDone := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		req := httptest.NewRequest(http.MethodPost, embeddingAPIPath,
			bytes.NewBufferString(`{"model":"embeddinggemma","input":["v19 frozen embedding"]}`)).WithContext(embedCtx)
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
		t.Fatalf("v19 frozen contract booked cancelled tokens: %+v", got)
	}
}

// TestV20RunBudgetStopsAdmittingAfterCancelledChatSpend verifies that a v20
// harness cancelling large chat calls exhausts its per-run cost budget rather
// than getting free unbudgeted inference.
func TestV20RunBudgetStopsAdmittingAfterCancelledChatSpend(t *testing.T) {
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
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV20)
	srv := &server{broker: broker}
	// A 1-case v20 budget is ceil($0.50 / 350) = 1,428,572 nano-USD.
	// At 40 nano-USD / prompt token, 40,000 bytes = 1,600,000 nano-USD > budget.
	budget := srv.newRunBudget(protocol.BenchVersionV20, sessionID, 1)
	if budget == nil {
		t.Fatal("expected v20 run budget")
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

// TestV20EmbeddingCancellationPricing distinguishes pre-dispatch queue cancels
// (uncharged), post-dispatch in-flight/cancelled calls (charged at serialized
// request-size bound), transport failures (uncharged), and normal 2xx calls
// (no double-count).
func TestV20EmbeddingCancellationPricing(t *testing.T) {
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
	broker, sessionID, runID := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV20)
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

type manualDeadlineContext struct {
	context.Context
	done chan struct{}
	err  atomic.Pointer[error]
}

func newManualDeadlineContext(parent context.Context) (*manualDeadlineContext, func()) {
	c := &manualDeadlineContext{
		Context: parent,
		done:    make(chan struct{}),
	}
	return c, func() {
		err := context.DeadlineExceeded
		if c.err.CompareAndSwap(nil, &err) {
			close(c.done)
		}
	}
}

func (c *manualDeadlineContext) Done() <-chan struct{} { return c.done }
func (c *manualDeadlineContext) Err() error {
	if ep := c.err.Load(); ep != nil {
		return *ep
	}
	return c.Context.Err()
}

// TestV20EmbeddingDeadlineRetainsPendingBoundWhileStayingFailClosed verifies
// that a post-dispatch context.DeadlineExceeded retains the serialized request
// size bound in priced_cost / run_budget while still classifying as an
// infrastructure failure (NOT a caller cancellation) via embeddingRequestCanceled.
func TestV20EmbeddingDeadlineRetainsPendingBoundWhileStayingFailClosed(t *testing.T) {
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

	const sourceIP = "192.0.2.219"
	broker, sessionID, runID := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV20)
	if !broker.beginEmbeddingPhase(sessionID, runID) {
		t.Fatal("failed to begin embedding phase")
	}
	defer broker.endEmbeddingPhase(sessionID, runID)

	ctx, expire := newManualDeadlineContext(context.Background())
	defer expire()
	done := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		req := httptest.NewRequest(http.MethodPost, embeddingAPIPath,
			bytes.NewBufferString(`{"model":"embeddinggemma","input":["deadline exceeded embedding payload"]}`)).WithContext(ctx)
		req.RemoteAddr = sourceIP + ":4321"
		rec := httptest.NewRecorder()
		broker.handleEmbedding(rec, req)
		done <- rec
	}()
	select {
	case <-entered:
	case <-time.After(3 * time.Second):
		t.Fatal("embedding request did not reach upstream")
	}
	expire()

	select {
	case rec := <-done:
		if rec.Code != http.StatusBadGateway {
			t.Fatalf("deadline embedding status = %d, want 502", rec.Code)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("deadline embedding handler did not return")
	}

	wantBound := upstreamLen.Load()
	if wantBound == 0 {
		t.Fatal("expected non-empty upstream embedding payload")
	}
	got, ok := broker.sessionPricedUsage(sessionID)
	if !ok || got.embeddingTokens != wantBound {
		t.Fatalf("deadline embedding priced usage = %+v, want embeddingTokens=%d", got, wantBound)
	}
	// Cancellation attribution remains fail-closed: deadline is a failure, not callerCancels.
	snap, err := broker.snapshot(sessionID)
	if err != nil {
		t.Fatal(err)
	}
	if snap.CallerCancellations != 0 || snap.InfrastructureFailures != 1 {
		t.Fatalf("deadline snapshot = %+v, want CallerCancellations=0 InfrastructureFailures=1", snap)
	}
}

// TestV20ScoredPricedCostCoherentSnapshotDoesNotDropBetweenReads reproduces
// the race where a pending chat call settles normally AFTER wholeRun is
// snapshotted by broker.snapshot and BEFORE v16PricedCostForSnapshot runs.
// Because broker.snapshot captures PricedUsage under the same session.mu lock
// as wholeRun's settled counters, the call is counted exactly once (at its
// in-flight bound for the pre-settlement snapshot, and at its exact settled
// usage for a post-settlement snapshot) and is never dropped or double-counted.
func TestV20ScoredPricedCostCoherentSnapshotDoesNotDropBetweenReads(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	var upstreamLen atomic.Uint64
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		upstreamLen.Store(uint64(len(body)))
		close(entered)
		<-release
		writeJSON(w, http.StatusOK, map[string]any{
			"choices": []map[string]any{{"message": map[string]any{"content": "settled"}}},
			"usage":   map[string]int{"prompt_tokens": 150, "completion_tokens": 40},
		})
	}))
	defer upstream.Close()

	const sourceIP = "192.0.2.221"
	broker, sessionID, _ := setupBrokerSessionForBenchVersion(t, upstream, sourceIP, protocol.BenchVersionV20)
	startSnap, err := broker.snapshot(sessionID)
	if err != nil {
		t.Fatal(err)
	}

	// Dispatch a chat call and pause it in flight.
	done := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		done <- callChatWithContext(context.Background(), broker, sourceIP, `{"model":"ignored","messages":[{"role":"user","content":"settles between snapshot and pricing"}]}`)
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

	// Snapshot wholeRun while the call is still in flight (as relayRunInterval does).
	endSnapInFlight, err := broker.snapshot(sessionID)
	if err != nil {
		t.Fatal(err)
	}
	wholeRunInFlight, err := relayUsageSince(startSnap, endSnapInFlight)
	if err != nil {
		t.Fatal(err)
	}
	wholeRunPricedInFlight := pricedUsageSince(startSnap.PricedUsage, endSnapInFlight.PricedUsage)
	if wholeRunInFlight.PromptTokens != 0 || wholeRunPricedInFlight == nil || wholeRunPricedInFlight.chatPendingBytes != wantBound {
		t.Fatalf("in-flight snapshot mismatch: wholeRun=%+v priced=%+v", wholeRunInFlight, wholeRunPricedInFlight)
	}

	// Now let the pending chat call settle normally BEFORE pricing runs.
	close(release)
	select {
	case rec := <-done:
		if rec.Code != http.StatusOK {
			t.Fatalf("chat status = %d, want 200", rec.Code)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("chat handler did not finish")
	}
	liveAfterSettle, ok := broker.sessionPricedUsage(sessionID)
	if !ok || liveAfterSettle.chatPendingBytes != 0 || liveAfterSettle.promptTokens != 150 || liveAfterSettle.completionTokens != 40 {
		t.Fatalf("live post-settlement usage = %+v, want pending=0 prompt=150 completion=40", liveAfterSettle)
	}

	// Pricing with the coherent in-flight snapshot still counts the call once
	// at its in-flight bound (never dropped to 0 despite live pending now 0).
	srv := &server{broker: broker}
	summaryInFlight := srv.v16PricedCostForSnapshot(
		protocol.BenchVersionV20, scoregates.PricedCostEnforce,
		&wholeRunInFlight, wholeRunPricedInFlight, sessionID, 350,
	)
	if summaryInFlight == nil || summaryInFlight.PromptTokens != wantBound || summaryInFlight.CompletionTokens != 0 {
		t.Fatalf("coherent in-flight priced_cost = %+v, want prompt=%d completion=0", summaryInFlight, wantBound)
	}

	// A snapshot taken after settlement counts exact settled tokens once (never double-counted).
	endSnapSettled, err := broker.snapshot(sessionID)
	if err != nil {
		t.Fatal(err)
	}
	wholeRunSettled, err := relayUsageSince(startSnap, endSnapSettled)
	if err != nil {
		t.Fatal(err)
	}
	wholeRunPricedSettled := pricedUsageSince(startSnap.PricedUsage, endSnapSettled.PricedUsage)
	summarySettled := srv.v16PricedCostForSnapshot(
		protocol.BenchVersionV20, scoregates.PricedCostEnforce,
		&wholeRunSettled, wholeRunPricedSettled, sessionID, 350,
	)
	if summarySettled == nil || summarySettled.PromptTokens != 150 || summarySettled.CompletionTokens != 40 {
		t.Fatalf("coherent post-settlement priced_cost = %+v, want prompt=150 completion=40", summarySettled)
	}

	// pricedUsageSince also excludes pre-run cancelled chat tokens (e.g. from a route probe).
	preRun := &brokerPricedUsage{chatCancelledPromptTokens: 25, chatCancelledCompletionTokens: 5}
	postRun := &brokerPricedUsage{chatCancelledPromptTokens: 75, chatCancelledCompletionTokens: 15, chatPendingBytes: 100}
	interval := pricedUsageSince(preRun, postRun)
	if interval == nil || interval.chatCancelledPromptTokens != 50 || interval.chatCancelledCompletionTokens != 10 || interval.chatPendingBytes != 100 {
		t.Fatalf("pricedUsageSince = %+v, want cancelled 50/10 pending 100", interval)
	}
}
