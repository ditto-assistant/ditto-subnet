package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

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
	hasCaseScoped := false
	hasMemOnly := false
	for _, c := range body.Capabilities {
		if c == CapabilityCaseScopedInference {
			hasCaseScoped = true
		}
		if c == CapabilityMemoryOnlyOracle {
			hasMemOnly = true
		}
	}
	if !hasCaseScoped || !hasMemOnly {
		t.Fatalf("capabilities=%v, want both %s and %s", body.Capabilities, CapabilityCaseScopedInference, CapabilityMemoryOnlyOracle)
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

	oracle := NewOracle(OracleConfig{
		BaseURL: "http://127.0.0.1:1/should-be-overridden",
		APIKey:  "cap-token-xyz",
		Model:   "z-ai/glm-5.3-flash",
	})
	harness := httptest.NewServer(newHandler(oracle))
	defer harness.Close()

	// Seed out-of-order pairs for two distinct users to test chronological
	// ordering, idempotent upsert, and strict multi-user isolation.
	seedUser := func(req SeedRequest) {
		b, _ := json.Marshal(req)
		resp, err := http.Post(harness.URL+"/seed", "application/json", bytes.NewReader(b))
		if err != nil {
			t.Fatal(err)
		}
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

	resp, err := http.Post(harness.URL+"/run", "application/json", bytes.NewReader(runBytes))
	if err != nil {
		t.Fatal(err)
	}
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

func TestMemoryStoreIdempotentUpsertAndBM25OverflowFallback(t *testing.T) {
	store := NewMemoryStore()
	res := store.Seed(SeedRequest{
		UserID: "u1",
		Pairs: []MemoryPair{
			{PairID: "p1", Timestamp: "2026-01-01T00:00:00Z", Prompt: "Favorite city is Oslo", Response: "Noted"},
			{PairID: "p2", Timestamp: "2026-01-02T00:00:00Z", Prompt: "Favorite color is blue", Response: "Noted"},
		},
	})
	if res.Pairs != 2 {
		t.Fatalf("seed pairs=%d, want 2", res.Pairs)
	}
	// Upsert p1 with updated text: should replace, not duplicate.
	store.Seed(SeedRequest{
		UserID: "u1",
		Pairs: []MemoryPair{
			{PairID: "p1", Timestamp: "2026-01-01T00:00:00Z", Prompt: "Favorite city is Lisbon", Response: "Updated"},
		},
	})
	pairs := store.PairsFor("u1")
	if len(pairs) != 2 || !strings.Contains(pairs[0].Prompt, "Lisbon") {
		t.Fatalf("upsert failed: %+v", pairs)
	}

	// Build an oversized haystack (500 pairs) and verify BM25 fallback keeps
	// the needle pairs while staying under maxChars and preserving chronological order.
	big := make([]MemoryPair, 0, 500)
	for i := 0; i < 500; i++ {
		ts := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC).Add(time.Duration(i) * time.Hour).Format(time.RFC3339)
		prompt := fmt.Sprintf("Routine log entry %03d about standard office supplies and quarterly inventory.", i)
		if i == 100 {
			prompt = "Zeltron quarterly retainer was initially $4,200."
		}
		if i == 420 {
			prompt = "Update: Zeltron quarterly retainer increased to $5,750."
		}
		big = append(big, MemoryPair{
			PairID:    fmt.Sprintf("big-%03d", i),
			Timestamp: ts,
			Prompt:    prompt,
			Response:  "Recorded.",
		})
	}
	formatted := formatMemories(big, "What is the current Zeltron quarterly retainer?", 1_200)
	if len(formatted) > 1_200 {
		t.Fatalf("formatted length %d exceeded budget 1200", len(formatted))
	}
	idxOld := strings.Index(formatted, "$4,200")
	idxNew := strings.Index(formatted, "$5,750")
	if idxOld < 0 || idxNew < 0 || idxOld >= idxNew {
		t.Fatalf("BM25 fallback missed or misordered Zeltron pairs:\n%s", formatted)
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

func TestBenchVersionValidation(t *testing.T) {
	srv := httptest.NewServer(newHandler(NewOracle(OracleConfig{})))
	defer srv.Close()

	for _, bad := range []int{7, 19, -1} {
		body := fmt.Sprintf(`{"case_id":"c1","bench_version":%d,"user_input":"hi"}`, bad)
		resp, err := http.Post(srv.URL+"/run", "application/json", strings.NewReader(body))
		if err != nil {
			t.Fatal(err)
		}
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
