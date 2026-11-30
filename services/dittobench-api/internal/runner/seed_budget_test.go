package runner

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestSeedBudgetEnforcesCumulativeCapAcrossWaves(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		time.Sleep(40 * time.Millisecond)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"pairs":1,"subjects":0,"links":0}`))
	}))
	t.Cleanup(srv.Close)

	budget := NewSeedBudget(70 * time.Millisecond)
	// First wave (~40ms) succeeds within the 70ms cumulative cap.
	if _, err := SeedForVersionWithBudget(sandboxContext(), srv.URL, protocol.SeedRequest{UserID: "u1"}, protocol.BenchVersionV18, budget); err != nil {
		t.Fatalf("first wave failed unexpectedly: %v", err)
	}
	// Second wave (~40ms) exceeds the remaining ~30ms cumulative cap and fails as ErrSeedDeadlineExceeded.
	_, err := SeedForVersionWithBudget(sandboxContext(), srv.URL, protocol.SeedRequest{UserID: "u1"}, protocol.BenchVersionV18, budget)
	if !errors.Is(err, ErrSeedDeadlineExceeded) {
		t.Fatalf("second wave err = %v, want ErrSeedDeadlineExceeded", err)
	}
	// Third wave with zero remaining fails immediately without calling the harness.
	_, err = SeedForVersionWithBudget(sandboxContext(), srv.URL, protocol.SeedRequest{UserID: "u1"}, protocol.BenchVersionV18, budget)
	if !errors.Is(err, ErrSeedDeadlineExceeded) {
		t.Fatalf("exhausted budget err = %v, want ErrSeedDeadlineExceeded", err)
	}
}

func TestMarshalSeedRequestCarriesSeedInferenceBaseURLOnlyWhenSet(t *testing.T) {
	base := protocol.SeedRequest{
		UserID: "u1",
		Pairs:  []protocol.MemoryPair{{PairID: "p1", SessionID: "s1", Timestamp: "2026-11-30T00:00:00Z", Prompt: "q", Response: "a"}},
	}
	withoutURL, err := marshalSeedRequest(base, protocol.BenchVersionV18)
	if err != nil {
		t.Fatalf("marshal without url: %v", err)
	}
	var decodedWithout map[string]any
	if err := json.Unmarshal(withoutURL, &decodedWithout); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if _, exists := decodedWithout["seed_inference_base_url"]; exists {
		t.Fatalf("empty seed_inference_base_url must be omitted: %s", string(withoutURL))
	}

	withURLReq := base
	withURLReq.SeedInferenceBaseURL = "http://broker.local/v1/source/cap/seed/tok123"
	withURL, err := marshalSeedRequest(withURLReq, protocol.BenchVersionV18)
	if err != nil {
		t.Fatalf("marshal with url: %v", err)
	}
	var decodedWith map[string]any
	if err := json.Unmarshal(withURL, &decodedWith); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if got := decodedWith["seed_inference_base_url"]; got != withURLReq.SeedInferenceBaseURL {
		t.Fatalf("seed_inference_base_url = %v, want %q", got, withURLReq.SeedInferenceBaseURL)
	}
}

func TestNewSeedBudgetNilForNonPositive(t *testing.T) {
	if b := NewSeedBudget(0); b != nil {
		t.Fatalf("expected nil budget for 0, got %+v", b)
	}
	ctx := context.Background()
	if ctx.Err() != nil {
		t.Fatal("unexpected ctx err")
	}
}
