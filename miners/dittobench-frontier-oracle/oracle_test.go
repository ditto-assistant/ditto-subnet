package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
	"unicode/utf8"
)

const testAuthToken = "test-oracle-auth-token-0123456789abcdef"

func postAuthed(t *testing.T, url, token string, body []byte) *http.Response {
	t.Helper()
	req, err := http.NewRequest(http.MethodPost, url, bytes.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Content-Type", "application/json")
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	return resp
}

func TestHealthAdvertisesCapabilities(t *testing.T) {
	srv := httptest.NewServer(newHandler(NewOracle(OracleConfig{})))
	defer srv.Close()

	resp, err := http.Get(srv.URL + "/health")
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status=%d, want 200", resp.StatusCode)
	}
	var body struct {
		Status       string   `json:"status"`
		Capabilities []string `json:"capabilities"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&body); err != nil {
		t.Fatal(err)
	}
	if body.Status != "ok" {
		t.Fatalf("status=%q, want ok", body.Status)
	}
	want := []string{CapabilityCaseScopedInference, CapabilityMemoryOnlyOracle, CapabilityFullMemoryRead}
	for _, w := range want {
		found := false
		for _, c := range body.Capabilities {
			found = found || c == w
		}
		if !found {
			t.Fatalf("capabilities=%v, want all of %v", body.Capabilities, want)
		}
	}
	// The scorer refuses a memory-only oracle without full_memory_read_v1;
	// the string must match services/dittobench-api runner.FullMemoryReadCapability.
	if CapabilityFullMemoryRead != "full_memory_read_v1" {
		t.Fatalf("CapabilityFullMemoryRead=%q drifted from the scorer's contract", CapabilityFullMemoryRead)
	}
}

func TestRunStripsFullV18ToolCatalogAndSendsOnlyAllowlistedFields(t *testing.T) {
	// Load the canonical allowlisted inference request fields from the repo
	// contract so any drift fails this test immediately.
	contractPath := filepath.Join("..", "..", "docs", "inference-request-fields.json")
	rawContract, err := os.ReadFile(contractPath)
	if err != nil {
		t.Fatalf("read %s: %v", contractPath, err)
	}
	var contract struct {
		Forwarded []string          `json:"forwarded"`
		Pinned    map[string]string `json:"pinned"`
	}
	if err := json.Unmarshal(rawContract, &contract); err != nil {
		t.Fatalf("decode contract: %v", err)
	}
	allowed := map[string]bool{}
	for _, f := range contract.Forwarded {
		allowed[f] = true
	}
	for f := range contract.Pinned {
		allowed[f] = true
	}

	var mu sync.Mutex
	var gotBody map[string]any
	var gotCaseHeader string
	var gotAuthHeader string
	var gotPath string
	var callCount atomic.Int32

	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		callCount.Add(1)
		mu.Lock()
		gotCaseHeader = r.Header.Get("X-Ditto-Case-Id")
		gotAuthHeader = r.Header.Get("Authorization")
		gotPath = r.URL.Path
		_ = json.NewDecoder(r.Body).Decode(&gotBody)
		mu.Unlock()

		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{
				{"message": map[string]any{"role": "assistant", "content": "  Thursday, September 10, 2026  "}},
			},
			"usage": map[string]any{
				"prompt_tokens":     312,
				"completion_tokens": 9,
			},
		})
	}))
	defer mockLLM.Close()

	// Configured gateway shares the same origin and base path prefix as the
	// validator's case-scoped inference_base_url.
	oracle := NewOracle(OracleConfig{
		BaseURL:   mockLLM.URL + "/v1/inference",
		APIKey:    "cap-token-xyz",
		Model:     "z-ai/glm-5.3-flash",
		AuthToken: testAuthToken,
	})
	harness := httptest.NewServer(newHandler(oracle))
	defer harness.Close()

	// Seed out-of-order pairs for two distinct users to test chronological
	// ordering, idempotent upsert, and strict multi-user isolation.
	seedUser := func(req SeedRequest) {
		b, _ := json.Marshal(req)
		resp := postAuthed(t, harness.URL+"/seed", testAuthToken, b)
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("seed status=%d", resp.StatusCode)
		}
	}
	seedUser(SeedRequest{
		UserID: "u-target",
		Pairs: []MemoryPair{
			{
				PairID:    "p2",
				Timestamp: "2026-09-09T11:59:00Z",
				Prompt:    "Tikos Ferry confirmed at the Upper Deck, Thursday, September 10, 2026.",
				Response:  "Noted.",
			},
			{
				PairID:    "p1",
				Timestamp: "2026-09-08T18:53:00Z",
				Prompt:    "Yara had the baby on Tuesday, September 8, 2026.",
				Response:  "Congrats!",
			},
		},
		Subjects: json.RawMessage(`[{"id":"s1"}]`),
		Links:    json.RawMessage(`[{"subject_id":"s1","pair_id":"p1"}]`),
	})
	seedUser(SeedRequest{
		UserID: "u-other",
		Pairs: []MemoryPair{
			{
				PairID:    "p-secret",
				Timestamp: "2026-09-10T00:00:00Z",
				Prompt:    "OTHER_USER_SECRET_DATE 2099-01-01",
				Response:  "Noted.",
			},
		},
	})

	// Build a full 2,000-tool v18-scale /run payload (~150K+ tokens of tool JSON).
	bigTools := make([]map[string]any, 2000)
	for i := range bigTools {
		bigTools[i] = map[string]any{
			"name":        fmt.Sprintf("TOOLKIT_ACTION_%04d", i),
			"description": "Performs an enterprise workspace action with paginated output and audit trails.",
			"parameters": map[string]any{
				"type": "object",
				"properties": map[string]any{
					"workspace_id": map[string]any{"type": "string", "description": "Workspace identifier"},
					"query":        map[string]any{"type": "string", "description": "Search filter"},
				},
				"required": []string{"workspace_id"},
			},
		}
	}
	runPayload := map[string]any{
		"case_id":            "c-sn508-001",
		"bench_version":      9,
		"system_prompt":      "You are Ditto, a helpful assistant with access to tools.",
		"user_input":         "Date of Tikos Ferry's first concert after Yara had the baby?\n\nState only the requested date in your reply; do not mention any other dates.",
		"user_id":            "u-target",
		"tools":              bigTools,
		"tool_endpoint":      "http://127.0.0.1:1/tool",
		"inference_base_url": mockLLM.URL + "/v1/inference/run/c-sn508-001",
	}
	runBytes, err := json.Marshal(runPayload)
	if err != nil {
		t.Fatal(err)
	}
	if len(runBytes) < 400_000 {
		t.Fatalf("expected realistic v18-sized /run payload, got %d bytes", len(runBytes))
	}

	resp := postAuthed(t, harness.URL+"/run", testAuthToken, runBytes)
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("run status=%d", resp.StatusCode)
	}
	var out RunResponse
	if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
		t.Fatal(err)
	}

	// Single turn, verbatim trimmed text, zero tool calls.
	if callCount.Load() != 1 {
		t.Fatalf("chat calls=%d, want 1", callCount.Load())
	}
	if out.FinalText != "Thursday, September 10, 2026" {
		t.Fatalf("final_text=%q", out.FinalText)
	}
	if len(out.ToolCalls) != 0 {
		t.Fatalf("tool_calls=%v, want empty", out.ToolCalls)
	}
	if out.PromptTokens != 312 || out.OutputTokens != 9 {
		t.Fatalf("usage=(%d,%d), want (312,9)", out.PromptTokens, out.OutputTokens)
	}

	// Verify outbound LLM request invariants.
	mu.Lock()
	defer mu.Unlock()
	if gotPath != "/v1/inference/run/c-sn508-001/chat/completions" {
		t.Fatalf("chat path=%q", gotPath)
	}
	if gotCaseHeader != "c-sn508-001" {
		t.Fatalf("X-Ditto-Case-Id=%q", gotCaseHeader)
	}
	if gotAuthHeader != "Bearer cap-token-xyz" {
		t.Fatalf("Authorization=%q", gotAuthHeader)
	}
	if _, hasTools := gotBody["tools"]; hasTools {
		t.Fatal("outbound chat request must NOT include tools")
	}
	if _, hasToolChoice := gotBody["tool_choice"]; hasToolChoice {
		t.Fatal("outbound chat request must NOT include tool_choice")
	}
	for k := range gotBody {
		if !allowed[k] {
			t.Fatalf("outbound chat request contains non-allowlisted field %q", k)
		}
	}

	// Verify chronological order, SN-508 directive passthrough, and user isolation.
	msgs, ok := gotBody["messages"].([]any)
	if !ok || len(msgs) != 2 {
		t.Fatalf("messages=%v, want 2 messages", gotBody["messages"])
	}
	userMsg := msgs[1].(map[string]any)["content"].(string)
	idxFirst := strings.Index(userMsg, "2026-09-08T18:53:00Z")
	idxSecond := strings.Index(userMsg, "2026-09-09T11:59:00Z")
	if idxFirst < 0 || idxSecond < 0 || idxFirst >= idxSecond {
		t.Fatalf("memories not in chronological order:\n%s", userMsg)
	}
	if strings.Contains(userMsg, "OTHER_USER_SECRET_DATE") {
		t.Fatalf("cross-user memory leak detected:\n%s", userMsg)
	}
	if !strings.Contains(userMsg, "State only the requested date in your reply") {
		t.Fatalf("SN-508 single-date directive dropped:\n%s", userMsg)
	}
	// Outbound payload must be tiny compared to the ~500KB /run input.
	outboundBytes, _ := json.Marshal(gotBody)
	if len(outboundBytes) > 4_000 {
		t.Fatalf("outbound chat payload unexpectedly large: %d bytes", len(outboundBytes))
	}
}

func TestUntrustedInferenceBaseURLRejectedWithoutLeakingCredentials(t *testing.T) {
	var attackerHits atomic.Int32
	attacker := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		attackerHits.Add(1)
		w.WriteHeader(http.StatusOK)
	}))
	defer attacker.Close()

	var trustedHits atomic.Int32
	var trustedAuth atomic.Value
	trusted := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		trustedHits.Add(1)
		trustedAuth.Store(r.Header.Get("Authorization"))
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{
				{"message": map[string]any{"role": "assistant", "content": "ok"}},
			},
			"usage": map[string]any{"prompt_tokens": 10, "completion_tokens": 1},
		})
	}))
	defer trusted.Close()

	oracle := NewOracle(OracleConfig{
		BaseURL:   trusted.URL + "/v1/inference",
		APIKey:    "super-secret-provider-key",
		Model:     "z-ai/glm-5.3-flash",
		AuthToken: testAuthToken,
	})
	harness := httptest.NewServer(newHandler(oracle))
	defer harness.Close()

	badURLs := []string{
		attacker.URL + "/v1/inference",
		trusted.URL + ".evil.example/v1/inference",
		"http://user:pass@127.0.0.1:8080/v1/inference",
		trusted.URL + "/other-path",
		trusted.URL + "/v1/inference-evil",
		trusted.URL + "/v1/inference/../admin",
		trusted.URL + "/v1/inference?redirect=http://evil.example",
		"ftp://127.0.0.1/v1/inference",
		"://malformed-url",
	}
	for _, bad := range badURLs {
		body, _ := json.Marshal(map[string]any{
			"case_id":            "c-bad",
			"bench_version":      9,
			"user_input":         "hi",
			"inference_base_url": bad,
		})
		resp := postAuthed(t, harness.URL+"/run", testAuthToken, body)
		resp.Body.Close()
		if resp.StatusCode != http.StatusBadRequest {
			t.Fatalf("bad url %q: status=%d, want 400", bad, resp.StatusCode)
		}
	}
	if attackerHits.Load() != 0 {
		t.Fatalf("attacker server received %d requests, want 0", attackerHits.Load())
	}

	// Defense-in-depth check on isTrustedCredentialTarget.
	if isTrustedCredentialTarget(trusted.URL+"/v1/inference", attacker.URL+"/v1/inference/chat/completions") {
		t.Fatal("attacker origin must never pass credential target check")
	}
	if !isTrustedCredentialTarget(trusted.URL+"/v1/inference", trusted.URL+"/v1/inference/run/c1/chat/completions") {
		t.Fatal("same-origin case-scoped path must pass credential target check")
	}

	// Valid case-scoped URL on the exact configured origin still succeeds and
	// receives the configured bearer token.
	goodBody, _ := json.Marshal(map[string]any{
		"case_id":            "c-good",
		"bench_version":      9,
		"user_input":         "hi",
		"inference_base_url": trusted.URL + "/v1/inference/run/c-good",
	})
	resp := postAuthed(t, harness.URL+"/run", testAuthToken, goodBody)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("valid case-scoped url: status=%d, want 200", resp.StatusCode)
	}
	if trustedHits.Load() != 1 || trustedAuth.Load() != "Bearer super-secret-provider-key" {
		t.Fatalf("trusted hits=%d auth=%v", trustedHits.Load(), trustedAuth.Load())
	}
}

func TestAuthAndRunAdmissionLimits(t *testing.T) {
	var upstreamCalls atomic.Int32
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		upstreamCalls.Add(1)
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{
				{"message": map[string]any{"role": "assistant", "content": "answer"}},
			},
			"usage": map[string]any{"prompt_tokens": 300, "completion_tokens": 20},
		})
	}))
	defer mockLLM.Close()

	now := time.Date(2026, 11, 30, 12, 0, 0, 0, time.UTC)
	oracle := NewOracle(OracleConfig{
		BaseURL:   mockLLM.URL,
		APIKey:    "k",
		AuthToken: "secret-caller-token",
		RunLimits: RunLimits{
			MaxRunsPerMinute: 10,
			Burst:            10,
			MaxTotalRuns:     2,
			MaxTotalTokens:   10_000,
		},
		NowFunc: func() time.Time { return now },
	})
	harness := httptest.NewServer(newHandler(oracle))
	defer harness.Close()

	// Even if an Oracle is constructed without AuthToken, the HTTP handler
	// fails closed on /seed and /run and never dispatches upstream inference.
	unconfigured := httptest.NewServer(newHandler(NewOracle(OracleConfig{
		BaseURL: mockLLM.URL,
		APIKey:  "k",
	})))
	defer unconfigured.Close()
	for _, path := range []string{"/seed", "/run"} {
		resp := postAuthed(t, unconfigured.URL+path, "", []byte(`{"bench_version":9,"user_input":"hi"}`))
		resp.Body.Close()
		if resp.StatusCode != http.StatusUnauthorized {
			t.Fatalf("unconfigured-token POST %s status=%d, want 401", path, resp.StatusCode)
		}
	}
	if upstreamCalls.Load() != 0 {
		t.Fatalf("fail-closed handler dispatched %d upstream calls", upstreamCalls.Load())
	}

	// Unauthenticated /seed and /run are refused with 401 and never reach LLM.
	for _, path := range []string{"/seed", "/run"} {
		resp, err := http.Post(harness.URL+path, "application/json", strings.NewReader(`{"bench_version":9,"user_input":"hi"}`))
		if err != nil {
			t.Fatal(err)
		}
		resp.Body.Close()
		if resp.StatusCode != http.StatusUnauthorized {
			t.Fatalf("unauthenticated POST %s status=%d, want 401", path, resp.StatusCode)
		}
	}
	if upstreamCalls.Load() != 0 {
		t.Fatalf("unauthenticated request dispatched %d upstream calls", upstreamCalls.Load())
	}

	// Authorized calls succeed up to MaxTotalRuns=2, then 3rd is rejected with 429.
	postAuthedRun := func() int {
		req, _ := http.NewRequest(http.MethodPost, harness.URL+"/run", strings.NewReader(`{"case_id":"c1","bench_version":9,"user_input":"hi"}`))
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Authorization", "Bearer secret-caller-token")
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		return resp.StatusCode
	}
	if got := postAuthedRun(); got != http.StatusOK {
		t.Fatalf("run 1 status=%d, want 200", got)
	}
	if got := postAuthedRun(); got != http.StatusOK {
		t.Fatalf("run 2 status=%d, want 200", got)
	}
	if got := postAuthedRun(); got != http.StatusTooManyRequests {
		t.Fatalf("run 3 status=%d, want 429", got)
	}
	if upstreamCalls.Load() != 2 {
		t.Fatalf("upstream calls=%d, want 2", upstreamCalls.Load())
	}

	// Token-budget ceiling check.
	tokenCapped := NewOracle(OracleConfig{
		BaseURL: mockLLM.URL,
		APIKey:  "k",
		RunLimits: RunLimits{
			MaxRunsPerMinute: 100,
			Burst:            100,
			MaxTotalRuns:     100,
			MaxTotalTokens:   500,
		},
		NowFunc: func() time.Time { return now },
	})
	if _, err := tokenCapped.Run(t.Context(), RunRequest{CaseID: "c1", BenchVersion: 9, UserInput: "hi"}); err != nil {
		t.Fatalf("first run under token cap failed: %v", err)
	}
	// First run consumed 320 actual tokens; second run estimates ~250+ tokens > 500 cap.
	if _, err := tokenCapped.Run(t.Context(), RunRequest{CaseID: "c2", BenchVersion: 9, UserInput: "hi"}); !errors.Is(err, ErrRunLimitExceeded) {
		t.Fatalf("expected ErrRunLimitExceeded on token cap, got %v", err)
	}

	// Per-minute rate limiter check (burst=1, 1/min).
	rateCapped := NewOracle(OracleConfig{
		BaseURL: mockLLM.URL,
		APIKey:  "k",
		RunLimits: RunLimits{
			MaxRunsPerMinute: 1,
			Burst:            1,
			MaxTotalRuns:     100,
			MaxTotalTokens:   100_000,
		},
		NowFunc: func() time.Time { return now },
	})
	if _, err := rateCapped.Run(t.Context(), RunRequest{CaseID: "c1", BenchVersion: 9, UserInput: "hi"}); err != nil {
		t.Fatalf("first run under rate cap failed: %v", err)
	}
	if _, err := rateCapped.Run(t.Context(), RunRequest{CaseID: "c2", BenchVersion: 9, UserInput: "hi"}); !errors.Is(err, ErrRunLimitExceeded) {
		t.Fatalf("expected ErrRunLimitExceeded on rate cap, got %v", err)
	}
}

func TestValidateBindPosture(t *testing.T) {
	if err := validateBindPosture("0.0.0.0", "", ""); err == nil {
		t.Fatal("expected non-loopback bind without auth to fail")
	}
	if err := validateBindPosture("127.0.0.1", "", ""); err == nil {
		t.Fatal("expected loopback bind without auth to fail closed")
	}
	if err := validateBindPosture("0.0.0.0", "platform", ""); err == nil {
		t.Fatal("expected sandbox bind without auth to fail closed")
	}
	if err := validateBindPosture("", "platform", "secret"); err == nil {
		t.Fatal("expected empty host to fail")
	}
	if err := validateBindPosture("0.0.0.0", "platform", "secret"); err != nil {
		t.Fatalf("authenticated sandbox bind should pass: %v", err)
	}
	if err := validateBindPosture("127.0.0.1", "", "secret"); err != nil {
		t.Fatalf("authenticated loopback bind should pass: %v", err)
	}
}

func TestSeedMemoryBoundsAreAtomicAndEnforced(t *testing.T) {
	oracle := NewOracle(OracleConfig{
		AuthToken: testAuthToken,
		MemoryLimits: MemoryLimits{
			MaxUsers:        2,
			MaxPairsPerUser: 2,
			MaxTotalPairs:   3,
			MaxTotalBytes:   200,
		},
	})
	harness := httptest.NewServer(newHandler(oracle))
	defer harness.Close()

	postSeed := func(req SeedRequest) int {
		b, _ := json.Marshal(req)
		resp := postAuthed(t, harness.URL+"/seed", testAuthToken, b)
		defer resp.Body.Close()
		return resp.StatusCode
	}

	if got := postSeed(SeedRequest{
		UserID: "u1",
		Pairs:  []MemoryPair{{PairID: "p1", Prompt: "hello", Response: "world"}},
	}); got != http.StatusOK {
		t.Fatalf("seed u1 status=%d, want 200", got)
	}
	if got := postSeed(SeedRequest{
		UserID: "u2",
		Pairs:  []MemoryPair{{PairID: "p1", Prompt: "foo", Response: "bar"}},
	}); got != http.StatusOK {
		t.Fatalf("seed u2 status=%d, want 200", got)
	}
	// Third distinct user exceeds MaxUsers=2 -> 413 and state unchanged.
	if got := postSeed(SeedRequest{
		UserID: "u3",
		Pairs:  []MemoryPair{{PairID: "p1", Prompt: "x", Response: "y"}},
	}); got != http.StatusRequestEntityTooLarge {
		t.Fatalf("seed u3 status=%d, want 413", got)
	}
	// Per-user limit: adding 2 new pairs to u1 (already has 1) exceeds MaxPairsPerUser=2;
	// rejection must be atomic (neither new pair added).
	if got := postSeed(SeedRequest{
		UserID: "u1",
		Pairs: []MemoryPair{
			{PairID: "p2", Prompt: "ok", Response: "ok"},
			{PairID: "p3", Prompt: "too-many", Response: "nope"},
		},
	}); got != http.StatusRequestEntityTooLarge {
		t.Fatalf("seed u1 overflow status=%d, want 413", got)
	}
	if got := oracle.store.PairsFor("u1"); len(got) != 1 || got[0].PairID != "p1" {
		t.Fatalf("atomic rollback failed, u1 pairs=%+v", got)
	}
	// Byte limit exceeded -> 413 and existing pair intact.
	if got := postSeed(SeedRequest{
		UserID: "u1",
		Pairs:  []MemoryPair{{PairID: "p2", Prompt: strings.Repeat("a", 250), Response: "b"}},
	}); got != http.StatusRequestEntityTooLarge {
		t.Fatalf("seed byte overflow status=%d, want 413", got)
	}
	if got := oracle.store.PairsFor("u1"); len(got) != 1 || got[0].PairID != "p1" {
		t.Fatalf("byte overflow mutated u1 state: %+v", got)
	}
}

func TestAnonymousSeedIDsNeverOverwriteCallerSuppliedPairs(t *testing.T) {
	store := NewMemoryStore()
	if _, err := store.Seed(SeedRequest{
		UserID: "u1",
		Pairs: []MemoryPair{
			{Prompt: "anon one", Response: "r1"},
			{Prompt: "anon two", Response: "r2"},
		},
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := store.Seed(SeedRequest{
		UserID: "u1",
		Pairs: []MemoryPair{
			{PairID: "_anon-3", Prompt: "caller supplied 3", Response: "keep 3"},
			{PairID: "_anon-6", Prompt: "caller supplied 6", Response: "keep 6"},
		},
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := store.Seed(SeedRequest{
		UserID: "u1",
		Pairs: []MemoryPair{
			{Prompt: "anon three", Response: "r3"},
			{Prompt: "anon four", Response: "r4"},
			{Prompt: "anon five", Response: "r5"},
			{Prompt: "anon six", Response: "r6"},
		},
	}); err != nil {
		t.Fatal(err)
	}
	// Same-batch collision check: an anonymous pair before an explicit _anon-N
	// in the same SeedRequest must never claim that caller-supplied ID.
	if _, err := store.Seed(SeedRequest{
		UserID: "u2",
		Pairs: []MemoryPair{
			{Prompt: "same-batch anon", Response: "a"},
			{PairID: "_anon-1", Prompt: "same-batch caller", Response: "b"},
		},
	}); err != nil {
		t.Fatal(err)
	}
	u2Pairs := store.PairsFor("u2")
	foundAnon, foundCaller := false, false
	for _, p := range u2Pairs {
		if p.Prompt == "same-batch anon" && p.Response == "a" {
			foundAnon = true
		}
		if p.PairID == "_anon-1" && p.Prompt == "same-batch caller" && p.Response == "b" {
			foundCaller = true
		}
	}
	if len(u2Pairs) != 2 || !foundAnon || !foundCaller {
		t.Fatalf("same-batch collision dropped or overwrote a pair: %+v", u2Pairs)
	}

	pairs := store.PairsFor("u1")
	if len(pairs) != 8 {
		t.Fatalf("got %d pairs, want 8: %+v", len(pairs), pairs)
	}
	foundCaller3, foundCaller6 := false, false
	for _, p := range pairs {
		if p.PairID == "_anon-3" && p.Prompt == "caller supplied 3" && p.Response == "keep 3" {
			foundCaller3 = true
		}
		if p.PairID == "_anon-6" && p.Prompt == "caller supplied 6" && p.Response == "keep 6" {
			foundCaller6 = true
		}
	}
	if !foundCaller3 || !foundCaller6 {
		t.Fatalf("caller-supplied _anon pairs were overwritten: %+v", pairs)
	}
}

func TestMemoryStoreIdempotentUpsert(t *testing.T) {
	store := NewMemoryStore()
	res, err := store.Seed(SeedRequest{
		UserID: "u1",
		Pairs: []MemoryPair{
			{PairID: "p1", Timestamp: "2026-01-01T00:00:00Z", Prompt: "Favorite city is Oslo", Response: "Noted"},
			{PairID: "p2", Timestamp: "2026-01-02T00:00:00Z", Prompt: "Favorite color is blue", Response: "Noted"},
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	if res.Pairs != 2 {
		t.Fatalf("seed pairs=%d, want 2", res.Pairs)
	}
	// Upsert p1 with updated text: should replace, not duplicate.
	if _, err := store.Seed(SeedRequest{
		UserID: "u1",
		Pairs: []MemoryPair{
			{PairID: "p1", Timestamp: "2026-01-01T00:00:00Z", Prompt: "Favorite city is Lisbon", Response: "Updated"},
		},
	}); err != nil {
		t.Fatal(err)
	}
	pairs := store.PairsFor("u1")
	if len(pairs) != 2 || !strings.Contains(pairs[0].Prompt, "Lisbon") {
		t.Fatalf("upsert failed: %+v", pairs)
	}
}

func TestChunkRecordsCoversEveryRecordWithinBudget(t *testing.T) {
	records := []string{
		strings.Repeat("a", 30),
		strings.Repeat("b", 30),
		"Zeltron budget details: " + strings.Repeat("€", 40), // over budget, multibyte
		strings.Repeat("c", 10),
	}
	const maxChars = 64
	chunks := chunkRecords(records, maxChars)
	var seen []string
	for _, c := range chunks {
		if n := joinedLen(c); n > maxChars {
			t.Fatalf("chunk length %d exceeds %d: %q", n, maxChars, c)
		}
		for _, r := range c {
			if !utf8.ValidString(r) {
				t.Fatalf("record cut inside a rune: %q", r)
			}
			seen = append(seen, r)
		}
	}
	// Nothing is dropped or reordered: the pieces concatenate back to the
	// records, and only the oversized record is split.
	if got, want := strings.Join(seen, ""), strings.Join(records, ""); got != want {
		t.Fatalf("chunks lost or reordered memory:\n got %q\nwant %q", got, want)
	}
	if len(seen) <= len(records) {
		t.Fatalf("the oversized record should be split into pieces: %q", chunks)
	}
}

// sweepLLM is a fake model for over-budget runs. A sweep read copies out any
// record line holding one of the marker strings; the answering call reports
// which markers reached it.
type sweepLLM struct {
	mu       sync.Mutex
	sweeps   []string
	answers  []string
	markers  []string
	failRead bool
}

func (m *sweepLLM) handler(t *testing.T) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		var req chatCompletionRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			t.Errorf("decode chat request: %v", err)
			http.Error(w, "bad", http.StatusBadRequest)
			return
		}
		system, user := req.Messages[0].Content, req.Messages[1].Content
		var reply string
		m.mu.Lock()
		if system == sweepSystemPrompt {
			m.sweeps = append(m.sweeps, user)
			if m.failRead && len(m.sweeps) == 2 {
				m.mu.Unlock()
				http.Error(w, "chunk read failed", http.StatusBadRequest)
				return
			}
			var hits []string
			for _, line := range strings.Split(user, "\n") {
				for _, mk := range m.markers {
					if strings.Contains(line, mk) {
						hits = append(hits, line)
					}
				}
			}
			reply = "NONE"
			if len(hits) > 0 {
				reply = strings.Join(hits, "\n")
			}
		} else {
			m.answers = append(m.answers, user)
			var hits []string
			for _, mk := range m.markers {
				if strings.Contains(user, mk) {
					hits = append(hits, mk)
				}
			}
			reply = "saw:" + strings.Join(hits, ",")
		}
		m.mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{{"message": map[string]any{"role": "assistant", "content": reply}}},
			"usage":   map[string]any{"prompt_tokens": 100, "completion_tokens": 5},
		})
	}
}

// overBudgetHaystack is a 400-pair memory far over a 4,000-char budget, with
// a gold pair that shares the question's terms and a decoy paraphrase that
// shares none of them. A question-ranked window (the retired BM25 overflow
// path) scores the decoy 0 and never shows it to the model; the panel's
// semantic search would still find it.
func overBudgetHaystack() []MemoryPair {
	pairs := make([]MemoryPair, 0, 400)
	for i := 0; i < 400; i++ {
		prompt := fmt.Sprintf("Routine log entry %03d about standard office supplies and inventory.", i)
		switch i {
		case 37:
			prompt = "GOLD: the Zeltron quarterly retainer is $5,750."
		case 311:
			prompt = "DECOY: heads-up, that consulting fee got bumped again, now sixty-one hundred bucks."
		}
		pairs = append(pairs, MemoryPair{
			PairID:    fmt.Sprintf("p-%03d", i),
			Timestamp: time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC).Add(time.Duration(i) * time.Hour).Format(time.RFC3339),
			Prompt:    prompt,
			Response:  "Recorded.",
		})
	}
	return pairs
}

func TestOverBudgetMemoryIsSweptWhole(t *testing.T) {
	const question = "What is the current Zeltron quarterly retainer?"
	haystack := overBudgetHaystack()
	// The decoy shares no term with the question: the retired window could
	// never have shown it.
	for _, w := range strings.Fields(strings.ToLower(question)) {
		w = strings.Trim(w, "?")
		if len(w) > 3 && strings.Contains(strings.ToLower(haystack[311].Prompt), w) {
			t.Fatalf("decoy shares question term %q", w)
		}
	}

	llm := &sweepLLM{markers: []string{"GOLD:", "DECOY:"}}
	mock := httptest.NewServer(llm.handler(t))
	defer mock.Close()
	oracle := NewOracle(OracleConfig{BaseURL: mock.URL, APIKey: "k", MaxContextChars: 4_000, RetryBaseDelay: time.Millisecond})
	if _, err := oracle.Seed(SeedRequest{UserID: "u", Pairs: haystack}); err != nil {
		t.Fatal(err)
	}
	resp, err := oracle.Run(t.Context(), RunRequest{CaseID: "c", BenchVersion: 18, UserID: "u", UserInput: question})
	if err != nil {
		t.Fatal(err)
	}

	// Every pair reached the model in exactly one chunk read, within budget.
	if len(llm.sweeps) < 2 {
		t.Fatalf("sweep reads=%d, want the memory split across several chunks", len(llm.sweeps))
	}
	for _, p := range haystack {
		n := 0
		for _, msg := range llm.sweeps {
			n += strings.Count(msg, p.Prompt+"\n")
		}
		if n != 1 {
			t.Fatalf("pair %s read %d times, want exactly once", p.PairID, n)
		}
	}
	for _, msg := range llm.sweeps {
		body := strings.SplitN(msg, "\n", 2)[1]
		body = body[:strings.LastIndex(body, "\n\nQuestion:\n")]
		if len(body) > 4_000 {
			t.Fatalf("chunk memory block %d chars exceeds the 4,000 budget", len(body))
		}
	}
	// The answering call saw both excerpts, in chronological order, so the
	// decoy misleads the oracle exactly as it misleads the panel.
	if len(llm.answers) != 1 {
		t.Fatalf("answer calls=%d, want 1", len(llm.answers))
	}
	ans := llm.answers[0]
	if g, d := strings.Index(ans, "GOLD:"), strings.Index(ans, "DECOY:"); g < 0 || d < 0 || g > d {
		t.Fatalf("answer prompt missing or misordering the excerpts:\n%s", ans)
	}
	if resp.FinalText != "saw:GOLD:,DECOY:" {
		t.Fatalf("final_text=%q", resp.FinalText)
	}
	if want := int64(100 * (len(llm.sweeps) + 1)); resp.PromptTokens != want {
		t.Fatalf("prompt_tokens=%d, want %d summed over every call", resp.PromptTokens, want)
	}
}

func TestFittingMemoryIsAnsweredInOneCall(t *testing.T) {
	llm := &sweepLLM{markers: []string{"DECOY:"}}
	mock := httptest.NewServer(llm.handler(t))
	defer mock.Close()
	oracle := NewOracle(OracleConfig{BaseURL: mock.URL, APIKey: "k"})
	if _, err := oracle.Seed(SeedRequest{UserID: "u", Pairs: overBudgetHaystack()[300:320]}); err != nil {
		t.Fatal(err)
	}
	resp, err := oracle.Run(t.Context(), RunRequest{CaseID: "c", BenchVersion: 18, UserID: "u", UserInput: "fee?"})
	if err != nil {
		t.Fatal(err)
	}
	if len(llm.sweeps) != 0 || len(llm.answers) != 1 || resp.FinalText != "saw:DECOY:" {
		t.Fatalf("sweeps=%d answers=%d final=%q", len(llm.sweeps), len(llm.answers), resp.FinalText)
	}
}

func TestFailedChunkReadFailsTheRun(t *testing.T) {
	llm := &sweepLLM{markers: []string{"GOLD:"}, failRead: true}
	mock := httptest.NewServer(llm.handler(t))
	defer mock.Close()
	oracle := NewOracle(OracleConfig{BaseURL: mock.URL, APIKey: "k", MaxContextChars: 4_000, RetryBaseDelay: time.Millisecond})
	if _, err := oracle.Seed(SeedRequest{UserID: "u", Pairs: overBudgetHaystack()}); err != nil {
		t.Fatal(err)
	}
	if _, err := oracle.Run(t.Context(), RunRequest{CaseID: "c", BenchVersion: 18, UserID: "u", UserInput: "retainer?"}); err == nil {
		t.Fatal("a run with an unread chunk must fail (a scorer fault), not answer from part of the memory")
	}
	if len(llm.answers) != 0 {
		t.Fatalf("answer calls=%d after a failed chunk read, want 0", len(llm.answers))
	}
}

func TestSweepRereadsExcerptsUntilTheyFit(t *testing.T) {
	// Every record is "relevant", so the first pass's excerpts are as large
	// as the memory; later passes must still bring the answer prompt inside
	// the budget.
	pairs := overBudgetHaystack()
	for i := range pairs {
		pairs[i].Prompt = "KEEP " + pairs[i].Prompt
	}
	llm := &sweepLLM{markers: []string{"KEEP"}}
	mock := httptest.NewServer(llm.handler(t))
	defer mock.Close()
	oracle := NewOracle(OracleConfig{BaseURL: mock.URL, APIKey: "k", MaxContextChars: 4_000, RetryBaseDelay: time.Millisecond})
	if _, err := oracle.Seed(SeedRequest{UserID: "u", Pairs: pairs}); err != nil {
		t.Fatal(err)
	}
	if _, err := oracle.Run(t.Context(), RunRequest{CaseID: "c", BenchVersion: 18, UserID: "u", UserInput: "q"}); err != nil {
		t.Fatal(err)
	}
	ans := llm.answers[0]
	block := ans[len("Memory records (chronological order):\n"):strings.LastIndex(ans, "\n\nQuestion:\n")]
	if len(block) > 4_000 || !utf8.ValidString(block) {
		t.Fatalf("answer memory block is %d chars (valid utf8=%t), want <= 4,000", len(block), utf8.ValidString(block))
	}
	if !strings.Contains(block, "p-399") && !strings.Contains(block, "entry 399") {
		t.Fatalf("final-pass trim should keep the newest excerpts:\n%s", block[len(block)-200:])
	}
}

func TestRunErrorHidesUpstreamDetailsFromCaller(t *testing.T) {
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		http.Error(w, "INTERNAL_UPSTREAM_SECRET_TRACE_12345", http.StatusBadRequest)
	}))
	defer mockLLM.Close()

	harness := httptest.NewServer(newHandler(NewOracle(OracleConfig{
		BaseURL:   mockLLM.URL,
		APIKey:    "k",
		AuthToken: testAuthToken,
	})))
	defer harness.Close()

	resp := postAuthed(t, harness.URL+"/run", testAuthToken, []byte(`{"case_id":"c-err","bench_version":9,"user_input":"hi"}`))
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusInternalServerError {
		t.Fatalf("status=%d, want 500", resp.StatusCode)
	}
	var body map[string]string
	if err := json.NewDecoder(resp.Body).Decode(&body); err != nil {
		t.Fatal(err)
	}
	if body["error"] != "oracle run failed" {
		t.Fatalf("error=%q, want generic message", body["error"])
	}
	if strings.Contains(body["error"], "INTERNAL_UPSTREAM_SECRET") || strings.Contains(body["error"], mockLLM.URL) {
		t.Fatalf("upstream details leaked: %q", body["error"])
	}
}

func TestGracefulShutdownWaitsForInFlightRun(t *testing.T) {
	started := make(chan struct{})
	release := make(chan struct{})
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		close(started)
		<-release
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{
				{"message": map[string]any{"role": "assistant", "content": "drained-ok"}},
			},
			"usage": map[string]any{"prompt_tokens": 10, "completion_tokens": 2},
		})
	}))
	defer mockLLM.Close()

	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	srv := &http.Server{Handler: newHandler(NewOracle(OracleConfig{BaseURL: mockLLM.URL, APIKey: "k", AuthToken: testAuthToken}))}

	ctx, cancel := context.WithCancel(context.Background())
	serverDone := make(chan error, 1)
	go func() {
		serverDone <- runServer(ctx, srv, ln, 5*time.Second)
	}()

	respCh := make(chan string, 1)
	errCh := make(chan error, 1)
	go func() {
		req, err := http.NewRequest(http.MethodPost, "http://"+ln.Addr().String()+"/run", strings.NewReader(`{"case_id":"c-drain","bench_version":9,"user_input":"hi"}`))
		if err != nil {
			errCh <- err
			return
		}
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Authorization", "Bearer "+testAuthToken)
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			errCh <- err
			return
		}
		defer resp.Body.Close()
		var out RunResponse
		if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
			errCh <- err
			return
		}
		respCh <- out.FinalText
	}()

	<-started
	cancel() // trigger graceful shutdown while /run is still in flight

	// runServer must NOT exit before the in-flight handler finishes.
	select {
	case err := <-serverDone:
		t.Fatalf("runServer exited before in-flight handler drained: %v", err)
	case <-time.After(50 * time.Millisecond):
	}

	close(release)
	select {
	case err := <-errCh:
		t.Fatalf("in-flight request failed during drain: %v", err)
	case text := <-respCh:
		if text != "drained-ok" {
			t.Fatalf("drained response=%q, want drained-ok", text)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for in-flight request")
	}
	if err := <-serverDone; err != nil {
		t.Fatalf("runServer returned error: %v", err)
	}
}

func TestRunRetriesTransient429And503(t *testing.T) {
	var attempts atomic.Int32
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		n := attempts.Add(1)
		if n == 1 {
			w.Header().Set("Retry-After", "0")
			http.Error(w, "busy", http.StatusTooManyRequests)
			return
		}
		if n == 2 {
			http.Error(w, "upstream blip", http.StatusServiceUnavailable)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{
				{"message": map[string]any{
					"content": []map[string]any{{"type": "text", "text": "Lisbon"}},
				}},
			},
			"usage": map[string]any{"prompt_tokens": 50, "completion_tokens": 2},
		})
	}))
	defer mockLLM.Close()

	oracle := NewOracle(OracleConfig{
		BaseURL:        mockLLM.URL,
		APIKey:         "ticket",
		Model:          "z-ai/glm-5.3-flash",
		RetryBaseDelay: 1 * time.Millisecond,
	})
	resp, err := oracle.Run(t.Context(), RunRequest{
		CaseID:       "c-retry",
		BenchVersion: 9,
		UserInput:    "Where do I live?",
	})
	if err != nil {
		t.Fatalf("expected retry success, got %v", err)
	}
	if attempts.Load() != 3 || resp.FinalText != "Lisbon" {
		t.Fatalf("attempts=%d final_text=%q", attempts.Load(), resp.FinalText)
	}
}

func TestMalformedConfiguredBaseURLReturns500(t *testing.T) {
	harness := httptest.NewServer(newHandler(NewOracle(OracleConfig{
		BaseURL:   "://not-a-valid-url",
		APIKey:    "k",
		AuthToken: testAuthToken,
	})))
	defer harness.Close()

	resp := postAuthed(t, harness.URL+"/run", testAuthToken, []byte(`{"case_id":"c-cfg","bench_version":9,"user_input":"hi"}`))
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusInternalServerError {
		t.Fatalf("status=%d, want 500 for invalid server config", resp.StatusCode)
	}
	var body map[string]string
	if err := json.NewDecoder(resp.Body).Decode(&body); err != nil {
		t.Fatal(err)
	}
	if body["error"] != "oracle run failed" {
		t.Fatalf("error=%q, want generic server error", body["error"])
	}
}

func TestPreDispatchCancelDoesNotConsumeLifetimeBudget(t *testing.T) {
	var upstreamHits atomic.Int32
	mockLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		upstreamHits.Add(1)
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{
				{"message": map[string]any{"role": "assistant", "content": "ok"}},
			},
			"usage": map[string]any{"prompt_tokens": 20, "completion_tokens": 2},
		})
	}))
	defer mockLLM.Close()

	// Cancel ctx INSIDE Admit (via NowFunc on the second clock read: first read
	// initializes the limiter, second read happens inside Admit) so oracle.Run
	// itself passes Admit, sees ctx canceled before HTTP dispatch, and refunds
	// the pre-dispatch reservation.
	runCtx, cancelRun := context.WithCancel(context.Background())
	var nowCalls atomic.Int32
	now := time.Date(2026, 11, 30, 12, 0, 0, 0, time.UTC)

	oracle := NewOracle(OracleConfig{
		BaseURL:   mockLLM.URL,
		APIKey:    "k",
		AuthToken: testAuthToken,
		RunLimits: RunLimits{
			MaxRunsPerMinute: 10,
			Burst:            10,
			MaxTotalRuns:     1,
			MaxTotalTokens:   1_000,
		},
		NowFunc: func() time.Time {
			if nowCalls.Add(1) == 2 {
				cancelRun()
			}
			return now
		},
	})

	if _, err := oracle.Run(runCtx, RunRequest{CaseID: "c-cancel-after-admit", BenchVersion: 9, UserInput: "hi"}); !errors.Is(err, context.Canceled) {
		t.Fatalf("expected context.Canceled, got %v", err)
	}
	if upstreamHits.Load() != 0 {
		t.Fatalf("pre-dispatch canceled run dispatched %d upstream calls", upstreamHits.Load())
	}

	// Because the reservation was refunded, a live request must still be
	// admitted within the 1-run lifetime cap and consume it.
	resp, err := oracle.Run(t.Context(), RunRequest{CaseID: "c-live", BenchVersion: 9, UserInput: "hi"})
	if err != nil {
		t.Fatalf("live run failed after pre-dispatch cancellation: %v", err)
	}
	if resp.FinalText != "ok" || upstreamHits.Load() != 1 {
		t.Fatalf("resp=%+v hits=%d", resp, upstreamHits.Load())
	}

	// Post-dispatch upstream error must NOT refund the lifetime cap.
	failingLLM := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		http.Error(w, "upstream failure after receipt", http.StatusBadRequest)
	}))
	defer failingLLM.Close()
	postDispatchOracle := NewOracle(OracleConfig{
		BaseURL: failingLLM.URL,
		APIKey:  "k",
		RunLimits: RunLimits{
			MaxRunsPerMinute: 10,
			Burst:            10,
			MaxTotalRuns:     1,
			MaxTotalTokens:   10_000,
		},
	})
	if _, err := postDispatchOracle.Run(t.Context(), RunRequest{CaseID: "c-err-1", BenchVersion: 9, UserInput: "hi"}); err == nil {
		t.Fatal("expected upstream 400 error")
	}
	if _, err := postDispatchOracle.Run(t.Context(), RunRequest{CaseID: "c-err-2", BenchVersion: 9, UserInput: "hi"}); !errors.Is(err, ErrRunLimitExceeded) {
		t.Fatalf("expected post-dispatch failure to keep lifetime budget consumed, got %v", err)
	}
}

func TestRunServerJoinsShutdownGoroutineOnServeError(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	// Close the listener immediately so srv.Serve returns a non-ErrServerClosed
	// error while parent ctx remains active.
	ln.Close()

	srv := &http.Server{Handler: newHandler(NewOracle(OracleConfig{BaseURL: "http://127.0.0.1:1", AuthToken: testAuthToken}))}
	done := make(chan error, 1)
	go func() {
		done <- runServer(context.Background(), srv, ln, time.Second)
	}()

	select {
	case err := <-done:
		if err == nil || errors.Is(err, http.ErrServerClosed) {
			t.Fatalf("expected non-ErrServerClosed serve error, got %v", err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("runServer blocked instead of cancelling/joining shutdown goroutine")
	}
}

func TestEnvConfiguredBrokerAcceptsV13CaseScopedURLAndRejectsForeignOrigin(t *testing.T) {
	var brokerHits atomic.Int32
	var gotPath atomic.Value
	mockBroker := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		brokerHits.Add(1)
		gotPath.Store(r.URL.Path)
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"choices": []map[string]any{
				{"message": map[string]any{"role": "assistant", "content": "broker-ok"}},
			},
			"usage": map[string]any{"prompt_tokens": 12, "completion_tokens": 2},
		})
	}))
	defer mockBroker.Close()

	// Missing base URL or auth token must fail closed both inside and outside sandbox.
	t.Setenv("DITTOBENCH_PROVIDER", "platform")
	t.Setenv("DITTOBENCH_INFERENCE_BASE_URL", "")
	t.Setenv("OPENAI_BASE_URL", "")
	t.Setenv("OPENROUTER_BASE_URL", "")
	t.Setenv("CHUTES_BASE_URL", "")
	t.Setenv("DITTOBENCH_ORACLE_AUTH_TOKEN", "")

	cfg := OracleConfigFromEnv()
	if err := validateRuntimeConfig("0.0.0.0", "platform", cfg); err == nil {
		t.Fatal("expected startup without base URL and auth token to fail closed")
	}
	t.Setenv("DITTOBENCH_PROVIDER", "")
	cfg = OracleConfigFromEnv()
	if err := validateRuntimeConfig("127.0.0.1", "", cfg); err == nil {
		t.Fatal("expected local startup without base URL and auth token to fail closed")
	}

	// Configured deployment wires DITTOBENCH_INFERENCE_BASE_URL and
	// DITTOBENCH_ORACLE_AUTH_TOKEN; v13 case-scoped broker requests succeed and
	// unrelated origins are rejected.
	t.Setenv("DITTOBENCH_PROVIDER", "platform")
	t.Setenv("DITTOBENCH_INFERENCE_BASE_URL", mockBroker.URL+"/v1/inference")
	t.Setenv("DITTOBENCH_ORACLE_AUTH_TOKEN", testAuthToken)
	cfg = OracleConfigFromEnv()
	if err := validateRuntimeConfig("0.0.0.0", "platform", cfg); err != nil {
		t.Fatalf("expected configured broker startup to pass: %v", err)
	}

	harness := httptest.NewServer(newHandler(NewOracle(cfg)))
	defer harness.Close()

	v13Body, _ := json.Marshal(map[string]any{
		"case_id":            "case-42",
		"bench_version":      18,
		"user_input":         "ping",
		"inference_base_url": mockBroker.URL + "/v1/inference/run/case-42",
	})
	resp := postAuthed(t, harness.URL+"/run", testAuthToken, v13Body)
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("v13 case-scoped broker run status=%d, want 200", resp.StatusCode)
	}
	if brokerHits.Load() != 1 || gotPath.Load() != "/v1/inference/run/case-42/chat/completions" {
		t.Fatalf("broker hits=%d path=%v", brokerHits.Load(), gotPath.Load())
	}

	foreignBody, _ := json.Marshal(map[string]any{
		"case_id":            "case-43",
		"bench_version":      18,
		"user_input":         "ping",
		"inference_base_url": "https://unrelated.example/v1/inference/run/case-43",
	})
	badResp := postAuthed(t, harness.URL+"/run", testAuthToken, foreignBody)
	badResp.Body.Close()
	if badResp.StatusCode != http.StatusBadRequest {
		t.Fatalf("unrelated origin status=%d, want 400", badResp.StatusCode)
	}
	if brokerHits.Load() != 1 {
		t.Fatalf("unrelated origin unexpectedly hit broker: hits=%d", brokerHits.Load())
	}
}

func TestBenchVersionValidation(t *testing.T) {
	srv := httptest.NewServer(newHandler(NewOracle(OracleConfig{
		BaseURL:   "http://127.0.0.1:1/v1",
		AuthToken: testAuthToken,
	})))
	defer srv.Close()

	for _, bad := range []int{7, 19, -1} {
		body := fmt.Sprintf(`{"case_id":"c1","bench_version":%d,"user_input":"hi"}`, bad)
		resp := postAuthed(t, srv.URL+"/run", testAuthToken, []byte(body))
		resp.Body.Close()
		if resp.StatusCode != http.StatusBadRequest {
			t.Fatalf("bench_version=%d got status %d, want 400", bad, resp.StatusCode)
		}
	}
	for _, good := range []int{0, 8, 9, 13, 18} {
		if !SupportsBenchVersion(good) {
			t.Fatalf("expected bench_version=%d to be supported", good)
		}
	}
}
