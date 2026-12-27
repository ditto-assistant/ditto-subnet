package main

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"github.com/google/uuid"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Dedicated POST /seed inference lane at the harness boundary (SN-508).
//
// From bench_version 18, each scored POST /seed wave carries an additive
// optional `seed_inference_base_url` pointing to a wave-scoped capability
// minted by the broker:
//
//	$DITTOBENCH_INFERENCE_BASE_URL/seed/<waveToken>
//
// The harness appends `/chat/completions` or `/v1/chat/completions` and talks
// OpenAI-compatible JSON. The relay forces the grant's pinned seeding model
// (default z-ai/glm-5.3-flash) and meters it against its own $0.50/run cap,
// completely separate from live QA (POST /run stays openai/gpt-oss-20b, 5m/case,
// 8-wide, existing QA priced-cost-v2 and run-budget-v1).
//
// Phase-isolation invariants enforced here:
//   - waveToken is minted immediately before POST /seed and revoked immediately
//     when POST /seed returns (2xx ack or error), canceling any in-flight wave
//     requests so background goroutines cannot keep using the seed model.
//   - Calls are rejected with 403 Forbidden if waveToken is missing/revoked OR
//     if any /run case is currently in flight on the session.
//   - Seed calls NEVER touch QA token counters, QA ledger cost, QA grant denial
//     counters, or terminal agent failure hooks: hitting the $0.50 seed cap
//     returns the relay's 429 (4110) directly so the harness can finish /seed
//     cleanly and proceed to live QA.

const (
	platformSeedChatAPIPath = "/api/v1/inference/seed/chat/completions"
	// seedRequestLimit and seedResponseLimit bound relayed /seed chat bodies;
	// the relay enforces its own configured request_body_bytes limit.
	seedRequestLimit  = 4 << 20
	seedResponseLimit = 4 << 20
	// seedInFlightPerSession mirrors the relay's 16/ticket seed concurrency cap.
	seedInFlightPerSession = 16
	// Seed cost pacing headers passed back verbatim from model-relay.
	headerSeedCostSpentMicrousd   = "X-Ditto-Seed-Cost-Spent-Microusd"
	headerSeedCostCeilingMicrousd = "X-Ditto-Seed-Cost-Ceiling-Microusd"
	headerSeedBalanceExhausted    = "X-Ditto-Seed-Balance-Exhausted"
)

// usesSeedLane reports whether a bench version admits the dedicated /seed lane.
func usesSeedLane(benchVersion int) bool {
	return benchVersion >= protocol.BenchVersionV18
}

func platformSeedChatURL(chatProxyURL string) (string, error) {
	parsed, err := url.Parse(chatProxyURL)
	if err != nil || parsed.Scheme == "" || parsed.Host == "" || parsed.RawQuery != "" || parsed.Fragment != "" ||
		parsed.Path != platformInferenceAPIPath {
		return "", fmt.Errorf("invalid platform inference route")
	}
	parsed.Path = platformSeedChatAPIPath
	return parsed.String(), nil
}

// beginSeedWave mints a wave-scoped /seed capability URL for the session and
// returns a revoke closure that MUST be deferred around the /seed call.
// Returns ("", noop) when the session does not carry a seed lane (bench < 18,
// confirmation/ablation, frontier oracle, or disabled seed lane).
func (b *inferenceBroker) beginSeedWave(sessionID string) (string, func()) {
	noop := func() {}
	if b == nil || sessionID == "" {
		return "", noop
	}
	b.mu.RLock()
	session := b.sessions[sessionID]
	b.mu.RUnlock()
	if session == nil {
		return "", noop
	}
	token, err := randomToken(16)
	if err != nil {
		return "", noop
	}
	waveCtx, waveCancel := context.WithCancel(context.Background())

	session.mu.Lock()
	if !usesSeedLane(session.benchVersion) || session.confirmationSession || session.ablation != nil ||
		session.seedModel == "" || session.harnessBase == "" || !session.activeLocked(time.Now()) {
		session.mu.Unlock()
		waveCancel()
		return "", noop
	}
	if session.seedWaveContexts == nil {
		session.seedWaveContexts = make(map[string]context.Context)
	}
	if session.seedWaveCancels == nil {
		session.seedWaveCancels = make(map[string]context.CancelFunc)
	}
	session.seedWaveContexts[token] = waveCtx
	session.seedWaveCancels[token] = waveCancel
	base := strings.TrimRight(session.harnessBase, "/") + "/seed/" + token
	session.mu.Unlock()

	var once sync.Once
	revoke := func() {
		once.Do(func() {
			session.mu.Lock()
			delete(session.seedWaveContexts, token)
			delete(session.seedWaveCancels, token)
			session.mu.Unlock()
			waveCancel()
		})
	}
	return base, revoke
}

// handleSeedRoute serves POST .../seed/<waveToken>/[v1/]chat/completions.
func (b *inferenceBroker) handleSeedRoute(w http.ResponseWriter, r *http.Request, lease brokerSourceLease, tail string) {
	parts := strings.SplitN(tail, "/", 2)
	if len(parts) != 2 || parts[0] == "" {
		writeError(w, http.StatusNotFound, "inference route not found")
		return
	}
	waveToken := parts[0]
	subpath := "/" + strings.TrimLeft(parts[1], "/")
	if (subpath != "/chat/completions" && subpath != "/v1/chat/completions") || r.Method != http.MethodPost {
		writeError(w, http.StatusNotFound, "inference route not found")
		return
	}

	session := lease.session
	session.mu.Lock()
	if !usesSeedLane(session.benchVersion) || session.confirmationSession || session.ablation != nil || session.seedModel == "" {
		session.mu.Unlock()
		writeError(w, http.StatusNotFound, "inference route not found")
		return
	}
	if session.sourceEpoch != lease.epoch || session.expectedSourceIP != lease.sourceIP ||
		!session.activeLocked(time.Now()) {
		session.mu.Unlock()
		writeError(w, http.StatusUnauthorized, "inference session unavailable")
		return
	}
	waveCtx, waveActive := session.seedWaveContexts[waveToken]
	if !waveActive || len(session.runCases) > 0 {
		session.mu.Unlock()
		writeError(w, http.StatusForbidden, "seed inference capability is only valid during an active /seed wave")
		return
	}
	if session.seedInFlight >= seedInFlightPerSession {
		session.mu.Unlock()
		w.Header().Set("Retry-After", "1")
		writeError(w, http.StatusTooManyRequests, "seed inference lane is at capacity")
		return
	}
	session.seedInFlight++
	requestCtx, cancel := context.WithCancel(r.Context())
	stopWaveCancel := context.AfterFunc(waveCtx, cancel)
	cancelID := uuid.NewString()
	if session.cancels == nil {
		session.cancels = make(map[string]context.CancelFunc)
	}
	session.cancels[cancelID] = cancel
	grantID, bearer, proxyURL, generation := session.grantID, session.bearer, session.proxyURL, session.generation
	privateKey := append(ed25519.PrivateKey(nil), session.privateKey...)
	traceCtx := traceContextLocked(session, 0, "", "", "")
	session.mu.Unlock()
	defer func() {
		stopWaveCancel()
		cancel()
		session.mu.Lock()
		session.seedInFlight--
		delete(session.cancels, cancelID)
		session.mu.Unlock()
	}()

	body, err := io.ReadAll(io.LimitReader(r.Body, seedRequestLimit+1))
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid seed inference request")
		return
	}
	if len(body) > seedRequestLimit {
		writeError(w, http.StatusRequestEntityTooLarge, "seed inference request is too large")
		return
	}
	endpoint, err := platformSeedChatURL(proxyURL)
	if err != nil {
		writeError(w, http.StatusBadGateway, "seed inference lane unavailable")
		return
	}
	nonce := uuid.NewString()
	requested := time.Now().UTC().Format("2006-01-02T15:04:05.000000+00:00")
	digest := sha256.Sum256(body)
	message := fmt.Sprintf("ditto-inference:v1:%s:%d:%s:%s:%s", grantID, generation, nonce, requested, hex.EncodeToString(digest[:]))
	proof := base64.RawURLEncoding.EncodeToString(ed25519.Sign(privateKey, []byte(message)))
	upstream, err := http.NewRequestWithContext(requestCtx, http.MethodPost, endpoint, bytes.NewReader(body))
	if err != nil {
		writeError(w, http.StatusBadGateway, "seed inference lane unavailable")
		return
	}
	upstream.Header.Set("Content-Type", "application/json")
	upstream.Header.Set("Authorization", "Bearer "+bearer)
	upstream.Header.Set("X-Ditto-Grant", grantID)
	upstream.Header.Set("X-Ditto-Generation", fmt.Sprint(generation))
	upstream.Header.Set("X-Ditto-Nonce", nonce)
	upstream.Header.Set("X-Ditto-Requested-At", requested)
	upstream.Header.Set("X-Ditto-Proof", proof)
	if traceCtx != "" {
		upstream.Header.Set(traceContextHeader, traceCtx)
	}

	session.mu.Lock()
	session.seedDispatches++
	session.mu.Unlock()

	response, err := b.client.Do(upstream)
	if err != nil {
		// If the wave was revoked mid-flight (2xx ack already returned), surface
		// 403 rather than 502 so background goroutines see capability revocation.
		if waveCtx.Err() != nil {
			writeError(w, http.StatusForbidden, "seed inference capability revoked")
			return
		}
		writeError(w, http.StatusBadGateway, "seed inference lane unavailable")
		return
	}
	defer response.Body.Close()
	responseBody, err := io.ReadAll(io.LimitReader(response.Body, seedResponseLimit+1))
	if err != nil || len(responseBody) > seedResponseLimit {
		writeError(w, http.StatusBadGateway, "seed inference lane unavailable")
		return
	}
	// Pass seed pacing headers and relay status/body verbatim (including 429
	// 4110 when the $0.50 seed cap is exhausted) WITHOUT touching QA counters,
	// QA priced-cost-v2, QA run-budget-v1, or terminal agent failure hooks.
	if retryAfter := response.Header.Get("Retry-After"); retryAfter != "" {
		w.Header().Set("Retry-After", retryAfter)
	}
	if spent := response.Header.Get(headerSeedCostSpentMicrousd); spent != "" {
		w.Header().Set(headerSeedCostSpentMicrousd, spent)
	}
	if ceiling := response.Header.Get(headerSeedCostCeilingMicrousd); ceiling != "" {
		w.Header().Set(headerSeedCostCeilingMicrousd, ceiling)
	}
	if balanceExhausted := response.Header.Get(headerSeedBalanceExhausted); balanceExhausted != "" {
		w.Header().Set(headerSeedBalanceExhausted, balanceExhausted)
	}
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(response.StatusCode)
	_, _ = w.Write(responseBody)
}
