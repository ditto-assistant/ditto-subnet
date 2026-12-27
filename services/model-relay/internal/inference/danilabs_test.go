package inference

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/ditto-assistant/model-relay/internal/config"
)

type countingJSON struct{ calls *int }

func (v countingJSON) MarshalJSON() ([]byte, error) {
	*v.calls++
	return []byte(`"value"`), nil
}

func TestDaniLabsSelectionSkipsMarshalingIneligibleRequests(t *testing.T) {
	now := time.Now()
	base := config.InferenceProxyConfig{RoutingMode: config.RoutingModeAggregateThroughput,
		DaniLabsAPIKey: "test", DaniLabsTrialUntil: now.Add(time.Hour).Format(time.RFC3339),
		DaniLabsTrialScope: "canary", DaniLabsPercent: 100, TimeoutSeconds: 90}
	expired := base
	expired.DaniLabsTrialUntil = now.Add(-time.Second).Format(time.RFC3339)
	noKey := base
	noKey.DaniLabsAPIKey = ""
	for _, tc := range []struct {
		name           string
		cfg            config.InferenceProxyConfig
		model, purpose string
		tokens         int
	}{
		{"other model", base, "other", "benchmark_canary", 64},
		{"other purpose", base, daniLabsModel, "scored", 64},
		{"expired", expired, daniLabsModel, "benchmark_canary", 64},
		{"no key", noKey, daniLabsModel, "benchmark_canary", 64},
		{"too many tokens", base, daniLabsModel, "benchmark_canary", 8193},
	} {
		t.Run(tc.name, func(t *testing.T) {
			calls := 0
			if selectDaniLabsForPayload(tc.cfg, tc.model, tc.purpose, map[string]any{"probe": countingJSON{&calls}}, tc.tokens, now) {
				t.Fatal("selected an ineligible request")
			}
			if calls != 0 {
				t.Fatalf("marshaled an ineligible request %d times", calls)
			}
		})
	}
	calls := 0
	if !selectDaniLabsForPayload(base, daniLabsModel, "benchmark_canary", map[string]any{"probe": countingJSON{&calls}}, 64, now) || calls != 1 {
		t.Fatalf("eligible request: expected selection and one marshal, got %d marshals", calls)
	}
}

func TestDaniLabsBodyLevelErrorIsProviderUnavailable(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"error":{"code":503,"message":"temporarily unavailable"}}`))
	}))
	defer srv.Close()
	cfg := config.InferenceProxyConfig{DaniLabsAPIKey: "test", ResponseBodyBytes: 1024, TimeoutSeconds: 5}
	_, exhausted := completeChatViaDaniLabsURL(context.Background(), srv.Client(), cfg,
		map[string]any{"model": daniLabsModel}, daniLabsModel, defaultSleep, srv.URL)
	if exhausted == nil || exhausted.terminalErrorCode != "provider_unavailable" {
		t.Fatalf("exhausted: %+v", exhausted)
	}
}

func TestDaniLabsMalformedResponseIsInvalid(t *testing.T) {
	for _, body := range []string{`not json`, `[]`} {
		t.Run(body, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { _, _ = w.Write([]byte(body)) }))
			defer srv.Close()
			cfg := config.InferenceProxyConfig{DaniLabsAPIKey: "test", ResponseBodyBytes: 1024, TimeoutSeconds: 5}
			_, exhausted := completeChatViaDaniLabsURL(context.Background(), srv.Client(), cfg,
				map[string]any{"model": daniLabsModel}, daniLabsModel, defaultSleep, srv.URL)
			if exhausted == nil || exhausted.terminalErrorCode != "invalid_provider_response" {
				t.Fatalf("exhausted: %+v", exhausted)
			}
		})
	}
}

func TestDaniLabsDoesNotFollowRedirects(t *testing.T) {
	forwarded := 0
	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { forwarded++ }))
	defer target.Close()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, target.URL, http.StatusTemporaryRedirect)
	}))
	defer server.Close()
	cfg := config.InferenceProxyConfig{DaniLabsAPIKey: "test", ResponseBodyBytes: 1024, TimeoutSeconds: 5}
	_, exhausted := completeChatViaDaniLabsURL(context.Background(), server.Client(), cfg, map[string]any{"model": daniLabsModel}, daniLabsModel, defaultSleep, server.URL)
	if forwarded != 0 || exhausted == nil || exhausted.terminalErrorCode != "upstream_http_307" {
		t.Fatalf("forwarded=%d exhausted=%+v", forwarded, exhausted)
	}
}
