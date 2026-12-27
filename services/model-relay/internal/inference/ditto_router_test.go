package inference

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/ditto-assistant/model-relay/internal/config"
)

func dittoRouterTestConfig(url string) (config.InferenceProxyConfig, config.DittoRouterConfig) {
	return config.InferenceProxyConfig{ResponseBodyBytes: 1 << 20, TimeoutSeconds: 5},
		config.DittoRouterConfig{Enabled: true, URL: url, APIKey: "dk_test", OnBehalfOfHeader: "X-Ditto-On-Behalf-Of",
			Lanes: []string{config.DittoRouterLaneCompetition}, CompetitionAck: config.CompetitionAckValue}
}

// dittoRouterCompletion is a Router reply carrying additive keys the harness
// contract does not include.
func dittoRouterCompletion(model string) string {
	return `{"id":"chatcmpl-1","object":"chat.completion","created":1755000000,"model":"` + model + `",` +
		`"provider":"router-picked","ditto_routing":{"tier":"x"},` +
		`"choices":[{"index":0,"finish_reason":"stop","logprobs":null,` +
		`"message":{"role":"assistant","content":"hi","reasoning":"private chain of thought"}}],` +
		`"usage":{"prompt_tokens":12,"completion_tokens":3,"total_tokens":15,"cost":0.0004}}`
}

func TestCompleteChatViaDittoRouterRefusesAnotherModel(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(dittoRouterCompletion("some/other-model")))
	}))
	defer srv.Close()
	cfg, router := dittoRouterTestConfig(srv.URL)
	result, exhausted := completeChatViaDittoRouter(context.Background(), srv.Client(), cfg, router,
		map[string]any{"model": "dittobench-competition"}, "dittobench-competition", "u", func(context.Context, time.Duration) {})
	if result != nil || exhausted == nil || exhausted.terminalErrorCode != "provider_identity_mismatch" {
		t.Fatalf("a reply from an unlocked model must be refused: %+v / %+v", result, exhausted)
	}
}

func TestCompleteChatViaDittoRouterRefusesAnOffContractReply(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// Usage is valid but the choice has no finish_reason or index.
		_, _ = w.Write([]byte(`{"id":"chatcmpl-1","object":"chat.completion","created":1,"model":"m",` +
			`"choices":[{"message":{"role":"assistant","content":"hi"}}],"usage":{"prompt_tokens":1,"completion_tokens":1}}`))
	}))
	defer srv.Close()
	cfg, router := dittoRouterTestConfig(srv.URL)
	_, exhausted := completeChatViaDittoRouter(context.Background(), srv.Client(), cfg, router,
		map[string]any{"model": "m"}, "m", "u", func(context.Context, time.Duration) {})
	if exhausted == nil || exhausted.terminalErrorCode != "invalid_provider_response" {
		t.Fatalf("exhausted: %+v", exhausted)
	}
}

func TestCompleteChatViaDittoRouterClassifiesContextOverflow(t *testing.T) {
	overflow := `{"error":{"code":400,"message":"Input length (145769) exceeds model's maximum context length (131072)."}}`
	for name, testCase := range map[string]struct {
		status int
		body   string
		code   string
	}{
		"http 400":           {http.StatusBadRequest, overflow, providerContextLengthExceededCode},
		"200 envelope":       {http.StatusOK, overflow, providerContextLengthExceededCode},
		"unrelated 400":      {http.StatusBadRequest, `{"error":{"code":400,"message":"invalid request"}}`, "upstream_http_400"},
		"unrelated envelope": {http.StatusOK, `{"error":{"code":502,"message":"maximum context length"}}`, "provider_unavailable"},
	} {
		t.Run(name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.WriteHeader(testCase.status)
				_, _ = w.Write([]byte(testCase.body))
			}))
			defer srv.Close()
			cfg, router := dittoRouterTestConfig(srv.URL)
			_, exhausted := completeChatViaDittoRouter(context.Background(), srv.Client(), cfg, router,
				map[string]any{"model": "m"}, "m", "u", func(context.Context, time.Duration) {})
			if exhausted == nil || exhausted.terminalErrorCode != testCase.code {
				t.Fatalf("exhausted: %+v", exhausted)
			}
			want := http.StatusBadGateway
			if testCase.code == providerContextLengthExceededCode {
				want = http.StatusRequestEntityTooLarge
				if exhausted.routeObservable {
					t.Fatalf("an oversized request must not mark the route: %+v", exhausted)
				}
			}
			if got := chatProviderFailure(exhausted).status; got != want {
				t.Fatalf("public status=%d want %d", got, want)
			}
		})
	}
}

func TestCompleteChatViaDittoRouterRejectsAResponseWithoutUsage(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"model":"m","choices":[]}`))
	}))
	defer srv.Close()
	cfg, router := dittoRouterTestConfig(srv.URL)
	_, exhausted := completeChatViaDittoRouter(context.Background(), srv.Client(), cfg, router,
		map[string]any{"model": "m"}, "m", "u", func(context.Context, time.Duration) {})
	if exhausted == nil || exhausted.terminalErrorCode != "invalid_provider_response" {
		t.Fatalf("exhausted: %+v", exhausted)
	}
}
