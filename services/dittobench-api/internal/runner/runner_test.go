package runner

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func sandboxContext() context.Context { return TrustSandbox(context.Background()) }

func TestSandboxContextAllowsLoopbackWithoutRelaxingExternalURLs(t *testing.T) {
	Configure(false)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	if err := Health(context.Background(), srv.URL); err == nil || !strings.Contains(err.Error(), "blocked connection") {
		t.Fatalf("external loopback URL must remain blocked, got %v", err)
	}
	if err := Health(sandboxContext(), srv.URL); err != nil {
		t.Fatalf("validator-owned sandbox URL should be reachable: %v", err)
	}
}

func TestHealthBad(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusServiceUnavailable)
	}))
	defer srv.Close()

	if err := Health(sandboxContext(), srv.URL); err == nil {
		t.Fatalf("expected error for 503 health")
	}
}

func TestHealthCapabilities(t *testing.T) {
	t.Run("json capabilities", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path != "/health" {
				w.WriteHeader(http.StatusNotFound)
				return
			}
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"status":"ok","capabilities":["case_scoped_inference_v1","memory_only_oracle_v1"]}`))
		}))
		defer srv.Close()

		caps, err := HealthCapabilities(sandboxContext(), srv.URL)
		if err != nil {
			t.Fatalf("unexpected error: %v", err)
		}
		if len(caps) != 2 || caps[0] != "case_scoped_inference_v1" || caps[1] != MemoryOnlyOracleCapability {
			t.Fatalf("capabilities=%v", caps)
		}
	})

	t.Run("legacy plain text 200", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			_, _ = w.Write([]byte("ok"))
		}))
		defer srv.Close()

		caps, err := HealthCapabilities(sandboxContext(), srv.URL)
		if err != nil || len(caps) != 0 {
			t.Fatalf("caps=%v err=%v, want empty,nil", caps, err)
		}
	})

	t.Run("non-2xx fails", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			w.WriteHeader(http.StatusServiceUnavailable)
		}))
		defer srv.Close()

		if _, err := HealthCapabilities(sandboxContext(), srv.URL); err == nil {
			t.Fatal("expected error for 503 health")
		}
	})
}

func TestWithAuthTokenSendsBearerOnSeedAndRun(t *testing.T) {
	const token = "oracle-per-run-token-xyz"
	var seedAuth, runAuth string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/seed":
			seedAuth = r.Header.Get("Authorization")
			if seedAuth != "Bearer "+token {
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			_ = json.NewEncoder(w).Encode(protocol.SeedResponse{Pairs: 1})
		case "/run":
			runAuth = r.Header.Get("Authorization")
			if runAuth != "Bearer "+token {
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			_ = json.NewEncoder(w).Encode(protocol.RunResponse{FinalText: "ok"})
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	// Without token, authenticated harness rejects with 401.
	if _, err := SeedForVersion(sandboxContext(), srv.URL, protocol.SeedRequest{UserID: "u1"}, protocol.BenchVersionV18); err == nil {
		t.Fatal("expected unauthenticated /seed to fail")
	}
	if _, err := RunCase(sandboxContext(), srv.URL, "c1", "q", nil, CaseOptions{BenchVersion: protocol.BenchVersionV18}); err == nil {
		t.Fatal("expected unauthenticated /run to fail")
	}

	// With token, both /seed and /run send Bearer <token> and succeed.
	authedCtx := WithAuthToken(sandboxContext(), token)
	if _, err := SeedForVersion(authedCtx, srv.URL, protocol.SeedRequest{UserID: "u1"}, protocol.BenchVersionV18); err != nil {
		t.Fatalf("authenticated /seed failed: %v", err)
	}
	if resp, err := RunCase(authedCtx, srv.URL, "c1", "q", nil, CaseOptions{BenchVersion: protocol.BenchVersionV18}); err != nil || resp.FinalText != "ok" {
		t.Fatalf("authenticated /run resp=%+v err=%v", resp, err)
	}
	if seedAuth != "Bearer "+token || runAuth != "Bearer "+token {
		t.Fatalf("auth headers: seed=%q run=%q", seedAuth, runAuth)
	}
}

func TestRunHarnessEchoesTool(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/run" {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		var req protocol.RunRequest
		json.NewDecoder(r.Body).Decode(&req)
		resp := protocol.RunResponse{
			FinalText: "ok",
			ToolCalls: []protocol.ObservedToolCall{{Name: "search_web"}},
			LatencyMs: 5,
		}
		json.NewEncoder(w).Encode(resp)
	}))
	defer srv.Close()

	ds := protocol.Dataset{ToolCases: []protocol.ToolCase{
		{ID: "c1", Category: "web_search", Prompt: "search foo"},
	}}
	out, err := RunHarness(sandboxContext(), srv.URL, ds, nil)
	if err != nil {
		t.Fatalf("RunHarness error: %v", err)
	}
	got, ok := out["c1"]
	if !ok {
		t.Fatalf("missing case c1 in output")
	}
	if len(got.ToolCalls) != 1 || got.ToolCalls[0].Name != "search_web" {
		t.Fatalf("unexpected response: %+v", got)
	}
}

func TestRunHarnessPerCaseFailureIsEmpty(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusInternalServerError)
	}))
	defer srv.Close()

	ds := protocol.Dataset{ToolCases: []protocol.ToolCase{{ID: "c1", Prompt: "x"}}}
	out, err := RunHarness(sandboxContext(), srv.URL, ds, nil)
	if err != nil {
		t.Fatalf("RunHarness should not abort on per-case failure: %v", err)
	}
	if got, ok := out["c1"]; !ok || len(got.ToolCalls) != 0 {
		t.Fatalf("failed case should be present and empty, got ok=%v %+v", ok, got)
	}
}

func TestSeedError(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusInternalServerError)
	}))
	defer srv.Close()
	if _, err := Seed(sandboxContext(), srv.URL, protocol.SeedRequest{}); err == nil {
		t.Fatal("expected error for 500 /seed")
	}
}

func TestSeedStoreLockTimeoutIsTypedOnlyForExact503Contract(t *testing.T) {
	tests := []struct {
		name   string
		status int
		body   string
		typed  bool
	}{
		{"exact", http.StatusServiceUnavailable, `{"error":"seed exceeded 600s, aborted to release the store lock"}`, true},
		{"wrong status", http.StatusBadGateway, `{"error":"seed exceeded 600s, aborted to release the store lock"}`, false},
		{"wrong duration", http.StatusServiceUnavailable, `{"error":"seed exceeded 599s, aborted to release the store lock"}`, false},
		{"prose only", http.StatusServiceUnavailable, `seed exceeded 600s, aborted to release the store lock`, false},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				w.WriteHeader(test.status)
				_, _ = w.Write([]byte(test.body))
			}))
			defer srv.Close()

			_, err := SeedForVersion(sandboxContext(), srv.URL, protocol.SeedRequest{}, 8)
			if err == nil {
				t.Fatal("expected /seed failure")
			}
			if got := errors.Is(err, ErrSeedStoreLockTimeout); got != test.typed {
				t.Fatalf("errors.Is(store timeout) = %v, want %v: %v", got, test.typed, err)
			}
		})
	}
}

func TestSeedDeadlineIsTypedOnlyWhenTheSeedOwnDeadlineFires(t *testing.T) {
	previousBase, previousV7 := seedTimeout, v7SeedTimeout
	seedTimeout, v7SeedTimeout = 20*time.Millisecond, 50*time.Millisecond
	t.Cleanup(func() { seedTimeout, v7SeedTimeout = previousBase, previousV7 })

	release := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		select {
		case <-release:
		case <-r.Context().Done():
		}
	}))
	t.Cleanup(func() {
		close(release)
		srv.Close()
	})

	t.Run("own deadline", func(t *testing.T) {
		_, err := SeedForVersion(sandboxContext(), srv.URL, protocol.SeedRequest{}, 13)
		if !errors.Is(err, ErrSeedDeadlineExceeded) {
			t.Fatalf("errors.Is(seed deadline) = false: %v", err)
		}
		if !errors.Is(err, context.DeadlineExceeded) {
			t.Fatalf("typed error dropped the transport cause: %v", err)
		}
	})
	t.Run("caller cancelled", func(t *testing.T) {
		ctx, cancel := context.WithCancel(sandboxContext())
		time.AfterFunc(10*time.Millisecond, cancel)
		_, err := SeedForVersion(ctx, srv.URL, protocol.SeedRequest{}, 13)
		if err == nil || errors.Is(err, ErrSeedDeadlineExceeded) {
			t.Fatalf("a cancelled run was typed as a seed deadline: %v", err)
		}
	})
	t.Run("outer deadline first", func(t *testing.T) {
		ctx, cancel := context.WithTimeout(sandboxContext(), 10*time.Millisecond)
		defer cancel()
		_, err := SeedForVersion(ctx, srv.URL, protocol.SeedRequest{}, 13)
		if err == nil || errors.Is(err, ErrSeedDeadlineExceeded) {
			t.Fatalf("an outer run deadline was typed as a seed deadline: %v", err)
		}
	})
	t.Run("ordinary failure", func(t *testing.T) {
		failing := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			w.WriteHeader(http.StatusInternalServerError)
		}))
		defer failing.Close()
		_, err := SeedForVersion(sandboxContext(), failing.URL, protocol.SeedRequest{}, 13)
		if err == nil || errors.Is(err, ErrSeedDeadlineExceeded) {
			t.Fatalf("a non-deadline failure was typed as a seed deadline: %v", err)
		}
	})
}

// liveDeadlineContext reports a deadline without having expired yet: the
// window in which a child sharing that deadline can fire first.
type liveDeadlineContext struct {
	context.Context
	deadline time.Time
}

func (c liveDeadlineContext) Deadline() (time.Time, bool) { return c.deadline, true }

func TestSeedDeadlineIsNotTypedWhenItMatchesTheCallerDeadline(t *testing.T) {
	deadline := time.Now().Add(-time.Millisecond)
	expired, cancel := context.WithDeadline(context.Background(), deadline)
	defer cancel()
	cause := fmt.Errorf("post /seed: %w", context.DeadlineExceeded)

	equal := liveDeadlineContext{Context: context.Background(), deadline: deadline}
	if err := seedDeadlineError(equal, expired, time.Minute, cause); errors.Is(err, ErrSeedDeadlineExceeded) {
		t.Fatalf("a caller deadline equal to the seed deadline was typed as the seed's: %v", err)
	}
	later := liveDeadlineContext{Context: context.Background(), deadline: deadline.Add(time.Second)}
	if err := seedDeadlineError(later, expired, time.Minute, cause); !errors.Is(err, ErrSeedDeadlineExceeded) {
		t.Fatalf("a seed deadline strictly before the caller's was not typed: %v", err)
	}
	if err := seedDeadlineError(context.Background(), expired, time.Minute, cause); !errors.Is(err, ErrSeedDeadlineExceeded) {
		t.Fatalf("a caller without a deadline lost the seed classification: %v", err)
	}
}

func TestRunCaseSendsPublicHarnessBenchVersion(t *testing.T) {
	versions := make(chan int, 5)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var req protocol.RunRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			t.Errorf("decode request: %v", err)
		}
		versions <- req.BenchVersion
		json.NewEncoder(w).Encode(protocol.RunResponse{FinalText: "ok"})
	}))
	defer srv.Close()

	for _, version := range []int{
		6, 7, protocol.BenchVersionV10, protocol.BenchVersionV11, protocol.BenchVersionV12,
	} {
		if _, err := RunCase(
			sandboxContext(), srv.URL, "m1", "question", nil,
			CaseOptions{BenchVersion: version},
		); err != nil {
			t.Fatalf("v%d RunCase: %v", version, err)
		}
	}
	if got := <-versions; got != 0 {
		t.Fatalf("v6 wire bench_version = %d, want omitted/zero", got)
	}
	if got := <-versions; got != 7 {
		t.Fatalf("v7 wire bench_version = %d, want 7", got)
	}
	if got := <-versions; got != protocol.BenchVersionV9 {
		t.Fatalf("private v10 wire bench_version = %d, want public v9 contract", got)
	}
	// v11 and v12 are pinned individually: the previous equality form masked only
	// v10, so every later private contract leaked its real number to the harness
	// and failed a conforming supported-version check. A future bump that forgets
	// the mask fails here instead of on the live board.
	if got := <-versions; got != protocol.BenchVersionV9 {
		t.Fatalf("private v11 wire bench_version = %d, want public v9 contract", got)
	}
	if got := <-versions; got != protocol.BenchVersionV9 {
		t.Fatalf("private v12 wire bench_version = %d, want public v9 contract", got)
	}
}

func TestRunCaseParksTransientFailureWithoutRetry(t *testing.T) {
	var calls int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&calls, 1)
		w.WriteHeader(http.StatusTooManyRequests)
	}))
	defer srv.Close()

	_, err := RunCase(sandboxContext(), srv.URL, "c1", "hi", nil, CaseOptions{})
	if err == nil {
		t.Fatal("RunCase unexpectedly recovered without an operator retry")
	}
	if got := atomic.LoadInt32(&calls); got != 1 {
		t.Fatalf("expected one attempt, got %d", got)
	}
}

func TestRunCaseTelemetryClassifiesTimeout(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		time.Sleep(100 * time.Millisecond)
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	ctx, cancel := context.WithTimeout(sandboxContext(), 10*time.Millisecond)
	defer cancel()
	_, execution, err := RunCaseWithTelemetry(ctx, srv.URL, "c1", "hi", nil, CaseOptions{})
	if err == nil {
		t.Fatal("expected deadline error")
	}
	if !execution.TimedOut || execution.Cancelled || execution.TerminalOutcome != "timeout" {
		t.Fatalf("timeout classification = %+v", execution)
	}
	if len(execution.Attempts) != 1 || execution.Attempts[0].Outcome != "timeout" {
		t.Fatalf("attempt telemetry = %+v", execution.Attempts)
	}
}
