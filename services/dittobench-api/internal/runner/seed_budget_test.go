package runner

import (
	"context"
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

func TestNewSeedBudgetNilForNonPositive(t *testing.T) {
	if b := NewSeedBudget(0); b != nil {
		t.Fatalf("expected nil budget for 0, got %+v", b)
	}
	ctx := context.Background()
	if ctx.Err() != nil {
		t.Fatal("unexpected ctx err")
	}
}
