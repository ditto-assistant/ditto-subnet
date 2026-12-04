package inference

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/ditto-assistant/model-relay/internal/config"
)

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(request *http.Request) (*http.Response, error) {
	return f(request)
}

func TestEmbeddingBackpressureFallsThroughToOpenRouter(t *testing.T) {
	var directCalls, routerCalls int
	direct := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		directCalls++
		w.Header().Set("Retry-After", "1")
		w.WriteHeader(http.StatusTooManyRequests)
		_, _ = w.Write([]byte(`{"error":{"code":429,"message":"rate limited","type":"request_rate_limit_exceeded"}}`))
	}))
	defer direct.Close()
	router := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		routerCalls++
		var payload map[string]any
		if err := json.NewDecoder(r.Body).Decode(&payload); err != nil {
			t.Fatalf("decode router payload: %v", err)
		}
		if payload["model"] != "perplexity/pplx-embed-v1-0.6b" {
			t.Fatalf("router model: %v", payload["model"])
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"object":"list","model":"perplexity/pplx-embed-v1-0.6b","data":[],"usage":{"prompt_tokens":0,"total_tokens":0}}`))
	}))
	defer router.Close()

	cfg := config.InferenceProxyConfig{
		OpenRouterAPIKey:           "router-key",
		PerplexityAPIKey:           "direct-key",
		EmbeddingFallbackURL:       direct.URL,
		EmbeddingUpstreamURL:       router.URL,
		EmbeddingModel:             "perplexity/pplx-embed-v1-0.6b",
		EmbeddingProvider:          "perplexity",
		EmbeddingDimensions:        768,
		EmbeddingResponseBodyBytes: 1024,
		TimeoutSeconds:             5,
	}
	result, callErr := postEmbeddingProvider(
		context.Background(), direct.Client(), cfg, []string{"memory"}, func(context.Context, time.Duration) {},
	)
	if callErr != nil || result == nil || result.direct || result.result.status != http.StatusOK {
		t.Fatalf("result=%v error=%v", result, callErr)
	}
	if result.attempts != 2 || result.fallbackPhase != 1 || len(result.phases) != 2 ||
		result.phases[0].route != "direct" || result.phases[0].result.status != http.StatusTooManyRequests ||
		result.phases[1].route != "openrouter" || result.phases[1].result.status != http.StatusOK {
		t.Fatalf("fallback provenance: %+v", result)
	}
	var directPayload, routerPayload map[string]any
	if err := json.Unmarshal(result.phases[0].payload, &directPayload); err != nil {
		t.Fatalf("decode direct trace payload: %v", err)
	}
	if err := json.Unmarshal(result.phases[1].payload, &routerPayload); err != nil {
		t.Fatalf("decode router trace payload: %v", err)
	}
	if directPayload["model"] != pplxEmbedResponseModel || directPayload["encoding_format"] != "base64_int8" || directPayload["provider"] != nil {
		t.Fatalf("direct trace payload: %v", directPayload)
	}
	provider, ok := routerPayload["provider"].(map[string]any)
	if routerPayload["model"] != cfg.EmbeddingModel || routerPayload["encoding_format"] != "float" || !ok || provider["allow_fallbacks"] != false {
		t.Fatalf("router trace payload: %v", routerPayload)
	}
	if directCalls != 1 || routerCalls != 1 {
		t.Fatalf("calls direct=%d router=%d", directCalls, routerCalls)
	}
}

func TestEmbeddingBackpressureFallbackTransportFailureKeepsProvenance(t *testing.T) {
	direct := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Retry-After", "1")
		w.WriteHeader(http.StatusTooManyRequests)
		_, _ = w.Write([]byte(`{"error":{"code":429,"message":"rate limited","type":"request_rate_limit_exceeded"}}`))
	}))
	defer direct.Close()

	client := direct.Client()
	client.Transport = roundTripFunc(func(request *http.Request) (*http.Response, error) {
		if request.URL.Host == strings.TrimPrefix(direct.URL, "http://") {
			return http.DefaultTransport.RoundTrip(request)
		}
		return nil, context.DeadlineExceeded
	})
	cfg := config.InferenceProxyConfig{
		OpenRouterAPIKey: "router-key", PerplexityAPIKey: "direct-key",
		EmbeddingFallbackURL: direct.URL, EmbeddingUpstreamURL: "http://router.invalid/embeddings",
		EmbeddingModel: "perplexity/pplx-embed-v1-0.6b", EmbeddingProvider: "perplexity",
		EmbeddingDimensions: 768, EmbeddingResponseBodyBytes: 1024, TimeoutSeconds: 5,
	}
	result, callErr := postEmbeddingProvider(
		context.Background(), client, cfg, []string{"memory"}, func(context.Context, time.Duration) {},
	)
	if callErr == nil || result == nil || result.result != nil {
		t.Fatalf("result=%v error=%v", result, callErr)
	}
	if result.attempts != 2 || result.fallbackPhase != 1 || len(result.phases) != 2 ||
		result.phases[0].result == nil || result.phases[1].callErr == nil {
		t.Fatalf("fallback provenance: %+v", result)
	}
}

func TestEmbeddingBackpressureWithReceiptEvidenceDoesNotFallback(t *testing.T) {
	var routerCalls int
	direct := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Retry-After", "1")
		w.WriteHeader(http.StatusTooManyRequests)
		_, _ = w.Write([]byte(`{"error":{"code":429,"message":"rate limited","type":"request_rate_limit_exceeded"},"usage":{"prompt_tokens":1}}`))
	}))
	defer direct.Close()
	router := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		routerCalls++
		w.WriteHeader(http.StatusOK)
	}))
	defer router.Close()
	cfg := config.InferenceProxyConfig{
		OpenRouterAPIKey: "router-key", PerplexityAPIKey: "direct-key",
		EmbeddingFallbackURL: direct.URL, EmbeddingUpstreamURL: router.URL,
		EmbeddingModel: "perplexity/pplx-embed-v1-0.6b", EmbeddingProvider: "perplexity",
		EmbeddingDimensions: 768, EmbeddingResponseBodyBytes: 1024, TimeoutSeconds: 5,
	}
	result, callErr := postEmbeddingProvider(
		context.Background(), direct.Client(), cfg, []string{"memory"}, func(context.Context, time.Duration) {},
	)
	if callErr != nil || result == nil || !result.direct || result.result.status != http.StatusTooManyRequests {
		t.Fatalf("result=%v error=%v", result, callErr)
	}
	if routerCalls != 0 {
		t.Fatalf("receipt-bearing response triggered %d fallback calls", routerCalls)
	}
}

func TestConfirmationReaderBackpressureDelay(t *testing.T) {
	tests := map[string]struct {
		retryAfter string
		want       time.Duration
	}{
		"missing defaults to ten seconds":    {want: 10 * time.Second},
		"invalid defaults to ten seconds":    {retryAfter: "later", want: 10 * time.Second},
		"plus sign defaults to ten seconds":  {retryAfter: "+1", want: 10 * time.Second},
		"underscore defaults to ten seconds": {retryAfter: "6_0", want: 10 * time.Second},
		"full width defaults to ten seconds": {retryAfter: "６０", want: 10 * time.Second},
		"zero defaults to ten seconds":       {retryAfter: "0", want: 10 * time.Second},
		"negative defaults to ten seconds":   {retryAfter: "-3", want: 10 * time.Second},
		"one second is honored":              {retryAfter: "1", want: time.Second},
		"sixty seconds is honored":           {retryAfter: "60", want: 60 * time.Second},
		"over sixty is clamped":              {retryAfter: "120", want: 60 * time.Second},
		"huge integer is clamped":            {retryAfter: "9223372036854775808", want: 60 * time.Second},
	}
	for name, tc := range tests {
		t.Run(name, func(t *testing.T) {
			header := make(http.Header)
			if tc.retryAfter != "" {
				header.Set("Retry-After", tc.retryAfter)
			}
			if got := confirmationBackpressureDelay(header); got != tc.want {
				t.Fatalf("delay: got %s want %s", got, tc.want)
			}
		})
	}
	multiple := make(http.Header)
	multiple.Add("Retry-After", "1")
	multiple.Add("Retry-After", "60")
	if got := confirmationBackpressureDelay(multiple); got != 10*time.Second {
		t.Fatalf("duplicate Retry-After: got %s want 10s", got)
	}
}

func TestConfirmationReaderBackpressureDoesNotWaitForRetryDeadline(t *testing.T) {
	var calls int
	var slept time.Duration
	client := &http.Client{Transport: roundTripFunc(func(request *http.Request) (*http.Response, error) {
		calls++
		return &http.Response{
			StatusCode: http.StatusTooManyRequests,
			Header:     http.Header{"Retry-After": []string{"60"}},
			Body: io.NopCloser(strings.NewReader(
				`{"error":{"code":429,"message":"rate limited"}}`,
			)),
			Request: request,
		}, nil
	})}
	const elapsedBudget = 30 * time.Second

	result, callErr := postProviderWithRetryPolicy(
		context.Background(),
		client,
		"https://provider.invalid/v1/chat/completions",
		map[string]any{"model": "fixed/model"},
		nil,
		1024,
		5,
		providerRetryPolicy{
			retryBackpressure:       true,
			backpressureMaxAttempts: confirmationBackpressureMaxAttempts,
			maxElapsed:              elapsedBudget,
		},
		func(_ context.Context, delay time.Duration) { slept = delay },
	)
	if result == nil || result.status != http.StatusTooManyRequests || callErr != nil {
		t.Fatalf("deadline result=%v error=%v", result, callErr)
	}
	if calls != 1 {
		t.Fatalf("deadline attempts: got %d want 1", calls)
	}
	if slept != 0 {
		t.Fatalf("single-shot provider call slept for %s", slept)
	}
}

func TestConfirmationReader503KeepsOrdinaryAttemptCap(t *testing.T) {
	var calls int
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		w.WriteHeader(http.StatusServiceUnavailable)
		_, _ = w.Write([]byte(`{"error":{"code":503,"message":"capacity"}}`))
	}))
	defer upstream.Close()

	result, callErr := postProviderWithRetryPolicy(
		context.Background(), upstream.Client(), upstream.URL,
		map[string]any{"model": "fixed/model"}, nil, 1024, 5,
		providerRetryPolicy{
			retryBackpressure:       true,
			backpressureMaxAttempts: confirmationBackpressureMaxAttempts,
			maxElapsed:              confirmationBackpressureMaxElapsed,
		},
		func(context.Context, time.Duration) {},
	)
	if callErr != nil || result == nil || result.status != http.StatusServiceUnavailable || result.attempts != providerMaxAttempts {
		t.Fatalf("503 result=%v error=%v", result, callErr)
	}
	if calls != providerMaxAttempts {
		t.Fatalf("503 attempts: got %d want %d", calls, providerMaxAttempts)
	}
}

func TestConfirmationReaderBackpressureDoesNotScheduleCancellationWait(t *testing.T) {
	var calls int
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		w.WriteHeader(http.StatusTooManyRequests)
		_, _ = w.Write([]byte(`{"error":{"code":429,"message":"capacity"}}`))
	}))
	defer upstream.Close()
	ctx, cancel := context.WithCancel(context.Background())

	result, callErr := postProviderWithRetryPolicy(
		ctx, upstream.Client(), upstream.URL,
		map[string]any{"model": "fixed/model"}, nil, 1024, 5,
		providerRetryPolicy{
			retryBackpressure:       true,
			backpressureMaxAttempts: confirmationBackpressureMaxAttempts,
			maxElapsed:              confirmationBackpressureMaxElapsed,
		},
		func(context.Context, time.Duration) { cancel() },
	)
	if result == nil || result.status != http.StatusTooManyRequests || callErr != nil {
		t.Fatalf("cancel result=%v error=%v", result, callErr)
	}
	if calls != 1 {
		t.Fatalf("cancel attempts: got %d want 1", calls)
	}
}

func TestProviderBackpressureReceiptProofFailsClosed(t *testing.T) {
	canonicalMetadata := `"openrouter_metadata":{
		"requested":"fixed/model","strategy":"direct","attempt":0,
		"endpoints":{"total":1,"available":[{
			"provider":"DeepInfra","model":"fixed/model","selected":false
		}]}
	}`
	tests := map[string]struct {
		body string
		want bool
	}{
		"string error is not canonical":    {body: `{"error":"rate limited"}`},
		"bare error without routing proof": {body: `{"error":{"code":429,"message":"rate limited"}}`},
		"canonical route metadata":         {body: `{"error":{"code":429,"message":"rate limited"},` + canonicalMetadata + `}`, want: true},
		"missing error":                    {body: `{}`},
		"malformed":                        {body: `{"error":`},
		"non-finite number":                {body: `{"error":{"code":429,"message":"rate limited"},"value":NaN}`},
		"positive infinity":                {body: `{"error":{"code":429,"message":"rate limited"},"value":Infinity}`},
		"negative infinity":                {body: `{"error":{"code":429,"message":"rate limited"},"value":-Infinity}`},
		"duplicate error":                  {body: `{"error":"first","error":"second"}`},
		"missing code":                     {body: `{"error":{"message":"rate limited"}}`},
		"mismatched code":                  {body: `{"error":{"code":503,"message":"rate limited"}}`},
		"missing message":                  {body: `{"error":{"code":429}}`},
		"empty message":                    {body: `{"error":{"code":429,"message":""}}`},
		"unknown error field":              {body: `{"error":{"code":429,"message":"rate limited","provider_name":"DeepInfra"}}`},
		"unknown billing object":           {body: `{"error":{"code":429,"message":"rate limited"},"billing":{"amount_microusd":0}}`},
		"unknown response id":              {body: `{"error":{"code":429,"message":"rate limited"},"response_id":"r"}`},
		"unknown token usage":              {body: `{"error":{"code":429,"message":"rate limited"},"token_usage":{}}`},
		"top level usage":                  {body: `{"error":{"code":429,"message":"rate limited"},"usage":{}}`},
		"nested usage":                     {body: `{"error":{"code":429,"message":"rate limited","metadata":{"usage":{}}}}`},
		"cost":                             {body: `{"error":{"code":429,"message":"rate limited"},"cost":0}`},
		"generation":                       {body: `{"error":{"code":429,"message":"rate limited"},"generation":"gen-1"}`},
		"generation id":                    {body: `{"error":{"code":429,"message":"rate limited"},"generation_id":"gen-1"}`},
		"provider":                         {body: `{"error":{"code":429,"message":"rate limited"},"provider":"DeepInfra"}`},
		"choices":                          {body: `{"error":{"code":429,"message":"rate limited"},"choices":[]}`},
		"receipt":                          {body: `{"error":{"code":429,"message":"rate limited"},"receipt":{"id":"r"}}`},
		"receipt id":                       {body: `{"error":{"code":429,"message":"rate limited"},"receipt_id":"r"}`},
		"billed flag":                      {body: `{"error":{"code":429,"message":"rate limited"},"billed":false}`},
		"nested charged flag":              {body: `{"error":{"code":429,"message":"rate limited","metadata":{"charged":false}}}`},
		"nested provider":                  {body: `{"error":{"code":429,"message":"rate limited","metadata":{"provider":"DeepInfra"}}}`},
		"nested cost in list":              {body: `{"error":{"code":429,"message":"rate limited","metadata":[{"cost":0}]}}`},
		"nested receipt":                   {body: `{"error":{"code":429,"message":"rate limited","metadata":{"receipt":"r"}}}`},
		"nested choices in list":           {body: `{"error":{"code":429,"message":"rate limited","metadata":[{"choices":[]}]}}`},
		"metadata attempt one":             {body: `{"error":{"code":429,"message":"rate limited"},` + strings.Replace(canonicalMetadata, `"attempt":0`, `"attempt":1`, 1) + `}`, want: true},
		"metadata attempt two":             {body: `{"error":{"code":429,"message":"rate limited"},` + strings.Replace(canonicalMetadata, `"attempt":0`, `"attempt":2`, 1) + `}`},
		"metadata negative zero attempt":   {body: `{"error":{"code":429,"message":"rate limited"},` + strings.Replace(canonicalMetadata, `"attempt":0`, `"attempt":-0`, 1) + `}`},
		"metadata attempts present":        {body: `{"error":{"code":429,"message":"rate limited"},` + strings.Replace(canonicalMetadata, `"attempt":0,`, `"attempt":0,"attempts":[],`, 1) + `}`},
		"metadata endpoint selected":       {body: `{"error":{"code":429,"message":"rate limited"},` + strings.Replace(canonicalMetadata, `"selected":false`, `"selected":true`, 1) + `}`},
		"metadata requested mismatch":      {body: `{"error":{"code":429,"message":"rate limited"},` + strings.Replace(canonicalMetadata, `"requested":"fixed/model"`, `"requested":"other/model"`, 1) + `}`},
		"metadata model mismatch":          {body: `{"error":{"code":429,"message":"rate limited"},` + strings.Replace(canonicalMetadata, `"model":"fixed/model"`, `"model":"other/model"`, 1) + `}`},
		"unselected other provider":        {body: `{"error":{"code":429,"message":"rate limited"},` + strings.Replace(canonicalMetadata, `"provider":"DeepInfra"`, `"provider":"Azure"`, 1) + `}`, want: true},
		"selected other provider":          {body: `{"error":{"code":429,"message":"rate limited"},` + strings.Replace(strings.Replace(canonicalMetadata, `"provider":"DeepInfra"`, `"provider":"Azure"`, 1), `"selected":false`, `"selected":true`, 1) + `}`},
		"metadata null":                    {body: `{"error":{"code":429,"message":"rate limited"},"openrouter_metadata":null}`},
	}
	for name, tc := range tests {
		t.Run(name, func(t *testing.T) {
			got := providerBackpressureIsReceiptFree(&providerHTTPResult{
				status: http.StatusTooManyRequests,
				body:   []byte(tc.body),
			}, "fixed/model")
			if got != tc.want {
				t.Fatalf("receipt-free classification: got %v want %v", got, tc.want)
			}
		})
	}
	if providerBackpressureIsReceiptFree(&providerHTTPResult{
		status: http.StatusInternalServerError,
		body:   []byte(`{"error":"boom"}`),
	}, "fixed/model") {
		t.Fatal("non-429/503 response was classified as receipt-free backpressure")
	}
}

func decodeProviderBody(t *testing.T, body string) map[string]any {
	t.Helper()
	decoded, ok := decodeJSONNumbers([]byte(body))
	if !ok {
		t.Fatalf("test body is not one JSON document")
	}
	payload, ok := decoded.(map[string]any)
	if !ok {
		t.Fatalf("test body is not a JSON object")
	}
	return payload
}

const providerBodyEmptyToolCalls = `{
	"id":"gen-1","object":"chat.completion","created":1755000000,
	"model":"openai/gpt-oss-20b",
	"choices":[{"index":0,"finish_reason":"stop","logprobs":null,
		"message":{"role":"assistant","content":"hi","tool_calls":[]}}],
	"usage":{"prompt_tokens":3,"completion_tokens":2}
}`

// Python's _public_provider_response emits "tool_calls": [] when the provider
// sent an empty (non-null) list, and omits the key only when the provider
// omitted it. A harness that branches on key presence must observe the same
// shape across the Python->Go cutover.
func TestPublicProviderResponseKeepsEmptyToolCallsArray(t *testing.T) {
	payload := decodeProviderBody(t, providerBodyEmptyToolCalls)
	public, herr := publicProviderResponse(payload, []byte(providerBodyEmptyToolCalls))
	if herr != nil {
		t.Fatalf("unexpected error: %v", herr.message)
	}
	raw, err := compactJSON(public)
	if err != nil {
		t.Fatalf("encode: %v", err)
	}
	if !strings.Contains(string(raw), `"tool_calls":[]`) {
		t.Fatalf("empty tool_calls array must survive sanitization: %s", raw)
	}

	// And the key stays ABSENT when the provider omitted it.
	withoutCalls := strings.Replace(providerBodyEmptyToolCalls, `,"tool_calls":[]`, "", 1)
	payload = decodeProviderBody(t, withoutCalls)
	public, herr = publicProviderResponse(payload, []byte(withoutCalls))
	if herr != nil {
		t.Fatalf("unexpected error: %v", herr.message)
	}
	raw, err = compactJSON(public)
	if err != nil {
		t.Fatalf("encode: %v", err)
	}
	if strings.Contains(string(raw), "tool_calls") {
		t.Fatalf("absent tool_calls must not materialize a key: %s", raw)
	}
}

// providerBodyReasoning is the provider body behind the shared golden relay
// response in testdata/public_response_reasoning_usage.json. Platform's
// Python mirror and the dittobench-api broker read the same file.
const providerBodyReasoning = `{
	"id":"gen-1","object":"chat.completion","created":1755000000,
	"model":"openai/gpt-oss-20b",
	"choices":[{"index":0,"finish_reason":"stop","logprobs":null,
		"message":{"role":"assistant","content":"hi"}}],
	"usage":{"prompt_tokens":10,"completion_tokens":1500,"cost":0.01,
		"completion_tokens_details":{"reasoning_tokens":1200,"audio_tokens":0}}
}`

// #2972: the v13 cost ledger books answer tokens as completion minus
// reasoning, so the relay passes the provider's reasoning count through. It is
// optional, so a missing or invalid count is left out rather than failing the
// call.
func TestPublicProviderResponseCarriesBoundedReasoningTokens(t *testing.T) {
	render := func(t *testing.T, body string) string {
		t.Helper()
		payload := decodeProviderBody(t, body)
		public, herr := publicProviderResponse(payload, []byte(body))
		if herr != nil {
			t.Fatalf("unexpected error: %v", herr.message)
		}
		raw, err := compactJSON(public)
		if err != nil {
			t.Fatalf("encode: %v", err)
		}
		return string(raw)
	}
	golden, err := os.ReadFile("testdata/public_response_reasoning_usage.json")
	if err != nil {
		t.Fatalf("read golden: %v", err)
	}
	if got, want := render(t, providerBodyReasoning), strings.TrimSpace(string(golden)); got != want {
		t.Fatalf("relay response = %s\nwant %s", got, want)
	}

	const plain = `"usage":{"prompt_tokens":10,"completion_tokens":1500,"total_tokens":1510}}`
	const reported = `"completion_tokens_details":{"reasoning_tokens":1200,"audio_tokens":0}`
	for _, details := range []string{
		`"no_details":true`,
		`"completion_tokens_details":null`,
		`"completion_tokens_details":{}`,
		`"completion_tokens_details":{"reasoning_tokens":null}`,
		`"completion_tokens_details":{"reasoning_tokens":-1}`,
		`"completion_tokens_details":{"reasoning_tokens":1501}`,
		`"completion_tokens_details":{"reasoning_tokens":12.0}`,
		`"completion_tokens_details":{"reasoning_tokens":true}`,
		`"completion_tokens_details":{"reasoning_tokens":"12"}`,
		`"completion_tokens_details":[1200]`,
	} {
		body := strings.Replace(providerBodyReasoning, reported, details, 1)
		if got := render(t, body); !strings.HasSuffix(got, plain) {
			t.Fatalf("details %s: usage must stay plain, got %s", details, got)
		}
	}
}

const structuredOutputFailureBody = `{"error":{"message":"Upstream error from Groq: Failed to validate JSON. Please adjust your prompt. See 'failed_generation' for more details.","code":502}}`
const unexpectedToolFailureBody = `{"error":{"message":"Upstream error from Groq: Tool choice is none, but model called a tool","code":502}}`
const undeclaredToolFailureBody = `{"error":{"message":"Upstream error from Groq: Tool call validation failed: tool call validation failed: attempted to call tool 'calendar_search_events' which was not in request.tools","code":502}}`
const invalidToolParametersFailureBody = "{\"error\":{\"message\":\"Upstream error from Groq: Tool call validation failed: tool call validation failed: parameters for tool create_workflow did not match schema: errors: [`/schedule`: expected string, but got null]\",\"code\":502}}"
const validAggregateChatBody = `{
	"id":"gen-1","object":"chat.completion","created":1755000000,
	"model":"openai/gpt-oss-20b","provider":"groq",
	"choices":[{"index":0,"finish_reason":"stop","logprobs":null,
		"message":{"role":"assistant","content":"hi"}}],
	"usage":{"prompt_tokens":3,"completion_tokens":2,"cost":0.0001}
}`

func aggregateChatConfig(upstreamURL string) config.InferenceProxyConfig {
	return config.InferenceProxyConfig{
		OpenRouterAPIKey:  "test-key",
		UpstreamURL:       upstreamURL,
		RoutingMode:       config.RoutingModeAggregateThroughput,
		ResponseBodyBytes: 1 << 20,
		TimeoutSeconds:    5,
	}
}

func TestAggregateProviderPreferencesKeepThroughputAndPrivacyWithBackups(t *testing.T) {
	aggregate := providerPreferences(config.RoutingModeAggregateThroughput, "openrouter", "", "")
	if aggregate["sort"] != "throughput" || aggregate["allow_fallbacks"] != true ||
		aggregate["data_collection"] != "deny" || aggregate["zdr"] != true {
		t.Fatalf("aggregate provider preferences: %v", aggregate)
	}
	ignored, ok := aggregate["ignore"].([]string)
	if !ok || len(ignored) != 1 || ignored[0] != "coreweave" {
		t.Fatalf("aggregate ignored providers: %v", aggregate["ignore"])
	}
	adaptive := providerPreferences(config.RoutingModeAdaptive, "deepinfra", "fp8", "")
	if adaptive["allow_fallbacks"] != false {
		t.Fatalf("adaptive provider unexpectedly gained fallbacks: %v", adaptive)
	}
}

func TestBF16PriceOrderPinsBF16ProvidersWithPrivacyAndFallbacks(t *testing.T) {
	preferences := providerPreferences(config.RoutingModeAggregateThroughput, "openrouter", "",
		config.ScoredProviderRoutingBF16PriceOrder)
	if _, sorted := preferences["sort"]; sorted {
		t.Fatalf("bf16 price order must not also sort: %v", preferences)
	}
	if preferences["allow_fallbacks"] != true || preferences["data_collection"] != "deny" ||
		preferences["zdr"] != true {
		t.Fatalf("bf16 price order lost fallbacks or privacy: %v", preferences)
	}
	want := "deepinfra,amazon-bedrock,groq,dekallm"
	for _, key := range []string{"order", "only"} {
		got, _ := preferences[key].([]string)
		if strings.Join(got, ",") != want {
			t.Fatalf("%s = %v, want %s", key, got, want)
		}
	}
	// Adaptive routing and the canary mode (resolved before this call) never
	// reach the price order.
	for _, routing := range []string{"", config.ScoredProviderRoutingThroughput, config.ScoredProviderRoutingBF16Canary} {
		if got := providerPreferences(config.RoutingModeAggregateThroughput, "openrouter", "", routing); got["sort"] != "throughput" {
			t.Fatalf("routing %q: %v", routing, got)
		}
	}
	adaptive := providerPreferences(config.RoutingModeAdaptive, "deepinfra", "bf16", config.ScoredProviderRoutingBF16PriceOrder)
	if only, _ := adaptive["only"].([]string); len(only) != 1 || only[0] != "deepinfra" {
		t.Fatalf("adaptive route changed: %v", adaptive)
	}
}

func TestGLM53FlashAggregateUsesPriceOrderedZDRAndIgnoresBF16Order(t *testing.T) {
	for _, routing := range []string{"", config.ScoredProviderRoutingThroughput, config.ScoredProviderRoutingBF16PriceOrder, config.ScoredProviderRoutingBF16Canary} {
		prefs := providerPreferencesForModel("z-ai/glm-5.3-flash", config.RoutingModeAggregateThroughput, "openrouter", "", routing)
		if prefs["sort"] != "price" || prefs["allow_fallbacks"] != true ||
			prefs["data_collection"] != "deny" || prefs["zdr"] != true {
			t.Fatalf("glm-5.3-flash routing %q preferences = %v", routing, prefs)
		}
		if _, hasOnly := prefs["only"]; hasOnly {
			t.Fatalf("glm-5.3-flash must not inherit gpt-oss-20b bf16 only list: %v", prefs)
		}
		ignored, ok := prefs["ignore"].([]string)
		if !ok || len(ignored) != 1 || ignored[0] != "coreweave" {
			t.Fatalf("glm-5.3-flash ignored = %v", prefs["ignore"])
		}
	}
	// GPT-OSS-20B keeps its existing throughput / bf16_price_order behavior.
	if got := providerPreferencesForModel("openai/gpt-oss-20b", config.RoutingModeAggregateThroughput, "openrouter", "", config.ScoredProviderRoutingBF16PriceOrder); got["sort"] != nil {
		t.Fatalf("gpt-oss-20b bf16 price order unexpectedly gained sort: %v", got)
	}
}

func TestProviderErrorEnvelopePrecedesIdentityValidation(t *testing.T) {
	var calls int
	var slept time.Duration
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		calls++
		_, _ = w.Write([]byte(structuredOutputFailureBody))
	}))
	defer upstream.Close()

	payload := map[string]any{
		"model": "openai/gpt-oss-20b",
		"messages": []any{
			map[string]any{"role": "user", "content": "answer exactly"},
		},
		"response_format": map[string]any{
			"type": "json_schema",
			"json_schema": map[string]any{
				"name":   "answer",
				"schema": map[string]any{"type": "object"},
				"strict": true,
			},
		},
	}
	completed, exhausted := completeChatWithRecovery(
		context.Background(), upstream.Client(), aggregateChatConfig(upstream.URL), payload,
		"openai/gpt-oss-20b", "openrouter", "", nil, nil,
		func(_ context.Context, delay time.Duration) { slept += delay },
	)
	if completed != nil || exhausted == nil {
		t.Fatalf("result=%v exhausted=%v", completed, exhausted)
	}
	if calls != 1 || exhausted.upstreamAttempts != 1 || exhausted.fallbackPhase != 0 {
		t.Fatalf("calls/attempts/phase=%d/%d/%d", calls, exhausted.upstreamAttempts, exhausted.fallbackPhase)
	}
	if slept != 0 {
		t.Fatalf("miner-owned generation error slept for %s", slept)
	}
	if exhausted.terminalErrorCode != providerGenerationInvalidCode {
		t.Fatalf("terminal code=%q want %s", exhausted.terminalErrorCode, providerGenerationInvalidCode)
	}
	if len(exhausted.phases) != 1 || exhausted.phases[0].errorCode != providerGenerationInvalidCode {
		t.Fatalf("phase trace=%+v", exhausted.phases)
	}
}

func TestRecoverableGenerationErrorRemainsMinerOwnedAtHTTP502(t *testing.T) {
	var calls int
	var slept time.Duration
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		calls++
		w.WriteHeader(http.StatusBadGateway)
		_, _ = w.Write([]byte(unexpectedToolFailureBody))
	}))
	defer upstream.Close()

	completed, exhausted := completeChatWithRecovery(
		context.Background(), upstream.Client(), aggregateChatConfig(upstream.URL),
		map[string]any{
			"model":    "openai/gpt-oss-20b",
			"messages": []any{map[string]any{"role": "user", "content": "hello"}},
		},
		"openai/gpt-oss-20b", "openrouter", "", nil, nil,
		func(_ context.Context, delay time.Duration) { slept += delay },
	)
	if completed != nil || exhausted == nil {
		t.Fatalf("result=%v exhausted=%v", completed, exhausted)
	}
	if calls != 1 || exhausted.upstreamAttempts != 1 || slept != 0 {
		t.Fatalf("calls/attempts/sleep=%d/%d/%s", calls, exhausted.upstreamAttempts, slept)
	}
	if exhausted.terminalErrorCode != providerGenerationInvalidCode {
		t.Fatalf("terminal code=%q want %s", exhausted.terminalErrorCode, providerGenerationInvalidCode)
	}
	if got := chatProviderFailure(exhausted).headers[minerRecoverableFailureHeader]; got != minerRecoverableGeneration {
		t.Fatalf("failure class=%q want %q", got, minerRecoverableGeneration)
	}
}

func TestGenerationErrorWithReceiptMetadataIsClassifiedWithoutReplay(t *testing.T) {
	for _, status := range []int{http.StatusOK, http.StatusBadGateway} {
		t.Run(strconv.Itoa(status), func(t *testing.T) {
			calls := 0
			body := `{"id":"gen-fixture","error":{"code":502,"message":"Upstream error from Groq: Tool choice is none, but model called a tool","metadata":{"provider_name":"Groq","raw":"private diagnostic"}}}`
			upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				calls++
				w.WriteHeader(status)
				_, _ = w.Write([]byte(body))
			}))
			defer upstream.Close()
			completed, exhausted := completeChatWithRecovery(
				context.Background(), upstream.Client(), aggregateChatConfig(upstream.URL),
				map[string]any{"model": "openai/gpt-oss-20b", "messages": []any{}},
				"openai/gpt-oss-20b", "openrouter", "", nil, nil,
				func(context.Context, time.Duration) { t.Fatal("must not sleep or replay") },
			)
			if completed != nil || exhausted == nil || calls != 1 {
				t.Fatalf("completion=%v exhausted=%v calls=%d", completed, exhausted, calls)
			}
			if exhausted.terminalErrorCode != providerGenerationInvalidCode {
				t.Fatalf("terminal code=%q", exhausted.terminalErrorCode)
			}
			if got := chatProviderFailure(exhausted).headers[minerRecoverableFailureHeader]; got != minerRecoverableGeneration {
				t.Fatalf("failure class=%q", got)
			}
			if providerFailureIsReceiptFree(&providerHTTPResult{status: status, body: []byte(body)}, "openai/gpt-oss-20b") {
				t.Fatal("receipt-bearing failure must never authorize replay")
			}
		})
	}
}

func TestDecoratedErrorEnvelopeRejectsCompletionAndMalformedMetadata(t *testing.T) {
	for _, extra := range []map[string]any{
		{"choices": []any{}}, {"usage": map[string]any{}}, {"model": "wrong-model"},
		{"id": 1},
	} {
		payload := map[string]any{"error": map[string]any{"code": json.Number("502"), "message": "failure"}}
		for key, value := range extra {
			payload[key] = value
		}
		if _, _, ok := providerErrorEnvelope(payload); ok {
			t.Fatalf("accepted mixed envelope: %v", extra)
		}
	}
	payload := map[string]any{"id": "gen-fixture", "error": map[string]any{
		"code": json.Number("502"), "message": "failure", "metadata": "not-an-object",
	}}
	if _, _, ok := providerErrorEnvelope(payload); ok {
		t.Fatal("accepted malformed metadata")
	}
}

func TestReceiptFree429RetriesOnceAndRecovers(t *testing.T) {
	var calls int
	var slept time.Duration
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		calls++
		if calls == 1 {
			w.Header().Set("Retry-After", "2")
			w.WriteHeader(http.StatusTooManyRequests)
			_, _ = w.Write([]byte(receiptFreeEnvelope(429, "openai/gpt-oss-20b")))
			return
		}
		_, _ = w.Write([]byte(validAggregateChatBody))
	}))
	defer upstream.Close()

	completed, exhausted := completeChatWithRecovery(
		context.Background(), upstream.Client(), aggregateChatConfig(upstream.URL),
		map[string]any{"model": "openai/gpt-oss-20b", "messages": []any{}},
		"openai/gpt-oss-20b", "openrouter", "", nil, nil,
		func(_ context.Context, delay time.Duration) { slept += delay },
	)
	if completed == nil || exhausted != nil {
		t.Fatalf("result=%v exhausted=%v", completed, exhausted)
	}
	if calls != providerSafeRetryMaxAttempts || completed.upstreamAttempts != providerSafeRetryMaxAttempts || slept != 2*time.Second {
		t.Fatalf("calls/attempts/sleep=%d/%d/%s", calls, completed.upstreamAttempts, slept)
	}
	if len(completed.phases) != providerSafeRetryMaxAttempts ||
		completed.phases[0].errorCode != "upstream_http_429" || completed.phases[1].errorCode != "" {
		t.Fatalf("phase trace=%+v", completed.phases)
	}
}

func TestReceiptFreeHTTP502RetriesOnceAndRecovers(t *testing.T) {
	var calls int
	var slept time.Duration
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		calls++
		if calls == 1 {
			w.WriteHeader(http.StatusBadGateway)
			_, _ = w.Write([]byte(receiptFreeEnvelope(502, "openai/gpt-oss-20b")))
			return
		}
		_, _ = w.Write([]byte(validAggregateChatBody))
	}))
	defer upstream.Close()

	completed, exhausted := completeChatWithRecovery(
		context.Background(), upstream.Client(), aggregateChatConfig(upstream.URL),
		map[string]any{"model": "openai/gpt-oss-20b", "messages": []any{}},
		"openai/gpt-oss-20b", "openrouter", "", nil, nil,
		func(_ context.Context, delay time.Duration) { slept += delay },
	)
	if completed == nil || exhausted != nil {
		t.Fatalf("result=%v exhausted=%v", completed, exhausted)
	}
	if calls != providerSafeRetryMaxAttempts || completed.upstreamAttempts != providerSafeRetryMaxAttempts || slept != providerGatewayRetryDelay {
		t.Fatalf("calls/attempts/sleep=%d/%d/%s", calls, completed.upstreamAttempts, slept)
	}
}

func TestReceiptBearing429And502RemainSingleShot(t *testing.T) {
	for _, status := range []int{http.StatusTooManyRequests, http.StatusBadGateway} {
		t.Run(http.StatusText(status), func(t *testing.T) {
			var calls int
			var slept time.Duration
			upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				calls++
				w.WriteHeader(status)
				_, _ = w.Write([]byte(`{"error":{"code":` + strconv.Itoa(status) + `,"message":"failed"},"usage":{"cost":0}}`))
			}))
			defer upstream.Close()

			completed, exhausted := completeChatWithRecovery(
				context.Background(), upstream.Client(), aggregateChatConfig(upstream.URL),
				map[string]any{"model": "openai/gpt-oss-20b", "messages": []any{}},
				"openai/gpt-oss-20b", "openrouter", "", nil, nil,
				func(_ context.Context, delay time.Duration) { slept += delay },
			)
			if completed != nil || exhausted == nil {
				t.Fatalf("result=%v exhausted=%v", completed, exhausted)
			}
			if calls != 1 || exhausted.upstreamAttempts != 1 || slept != 0 {
				t.Fatalf("calls/attempts/sleep=%d/%d/%s", calls, exhausted.upstreamAttempts, slept)
			}
		})
	}
}

func TestHTTP400ProviderRejectionRemainsSingleShot(t *testing.T) {
	var calls int
	var slept time.Duration
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		calls++
		w.WriteHeader(http.StatusBadRequest)
		_, _ = w.Write([]byte(`{"error":{"code":400,"message":"invalid request"}}`))
	}))
	defer upstream.Close()

	completed, exhausted := completeChatWithRecovery(
		context.Background(), upstream.Client(), aggregateChatConfig(upstream.URL),
		map[string]any{"model": "openai/gpt-oss-20b", "messages": []any{}},
		"openai/gpt-oss-20b", "openrouter", "", nil, nil,
		func(_ context.Context, delay time.Duration) { slept += delay },
	)
	if completed != nil || exhausted == nil {
		t.Fatalf("result=%v exhausted=%v", completed, exhausted)
	}
	if calls != 1 || exhausted.upstreamAttempts != 1 || slept != 0 {
		t.Fatalf("calls/attempts/sleep=%d/%d/%s", calls, exhausted.upstreamAttempts, slept)
	}
	if exhausted.terminalErrorCode != "upstream_http_400" {
		t.Fatalf("terminal code=%q", exhausted.terminalErrorCode)
	}
}

// The OpenRouter envelope a v18 harness got for sending ~1,500 tool
// definitions to gpt-oss-20b (2026-11-11, DITTO-2564), trimmed of request ids.
const contextLengthExceededBody = `{"error":{"message":"Provider returned error","code":400,"metadata":{"raw":"{\"message\":\"The model returned the following errors: ErrorEvent { error: APIError { type: \\\"BadRequestError\\\", code: Some(400), message: \\\"Input length (145769) exceeds model's maximum context length (131072).\\\", param: None } }\"}","provider_name":"Amazon Bedrock","is_byok":false,"previous_errors":[{"code":400,"message":"Provider returned error","provider_name":"Groq","raw":"{\"error\":{\"message\":\"'tools' : maximum number of items is 128\",\"type\":\"invalid_request_error\"}}\n"}]}},"user_id":"org_test"}`

func TestContextLengthExceededIsSingleShotAndPublic413(t *testing.T) {
	var calls int
	var slept time.Duration
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		calls++
		w.WriteHeader(http.StatusBadRequest)
		_, _ = w.Write([]byte(contextLengthExceededBody))
	}))
	defer upstream.Close()

	completed, exhausted := completeChatWithRecovery(
		context.Background(), upstream.Client(), aggregateChatConfig(upstream.URL),
		map[string]any{"model": "openai/gpt-oss-20b", "messages": []any{}},
		"openai/gpt-oss-20b", "openrouter", "", nil, nil,
		func(_ context.Context, delay time.Duration) { slept += delay },
	)
	if completed != nil || exhausted == nil {
		t.Fatalf("result=%v exhausted=%v", completed, exhausted)
	}
	if calls != 1 || exhausted.upstreamAttempts != 1 || slept != 0 {
		t.Fatalf("calls/attempts/sleep=%d/%d/%s", calls, exhausted.upstreamAttempts, slept)
	}
	if exhausted.terminalErrorCode != providerContextLengthExceededCode {
		t.Fatalf("terminal code=%q", exhausted.terminalErrorCode)
	}
	if exhausted.routeObservable || exhausted.timedOut {
		t.Fatalf("an oversized request must not mark the route: %+v", exhausted)
	}
	failure := chatProviderFailure(exhausted)
	if failure.status != http.StatusRequestEntityTooLarge ||
		failure.message != "request exceeds the model's maximum context length" || len(failure.headers) != 0 {
		t.Fatalf("public failure=%+v", failure)
	}
}

func TestContextLengthExceededRequiresExactProviderRejection(t *testing.T) {
	decode := func(body string) map[string]any {
		var response map[string]any
		decoder := json.NewDecoder(strings.NewReader(body))
		decoder.UseNumber()
		if err := decoder.Decode(&response); err != nil {
			t.Fatal(err)
		}
		return response
	}
	if !providerContextLengthExceeded(http.StatusBadRequest, decode(contextLengthExceededBody)) {
		t.Fatal("production envelope not recognized")
	}
	if !providerContextLengthExceeded(http.StatusBadRequest, decode(
		`{"error":{"code":400,"message":"This endpoint's maximum context length is 131072 tokens. However, you requested about 145769 tokens."}}`,
	)) {
		t.Fatal("OpenRouter's own context-window message not recognized")
	}
	if !providerContextLengthExceeded(http.StatusBadRequest, decode(
		`{"error":{"code":400,"message":"This model's maximum context length is 32768 tokens. However, you requested 38000 tokens (33000 in the messages, 5000 in the completion)."}}`,
	)) {
		t.Fatal("a split count whose input alone exceeds the limit was not recognized")
	}
	for _, message := range []string{
		"This endpoint's maximum context length is 32768 tokens. However, you requested about 38000 tokens (33000 in the messages, 5000 in the output).",
		"This endpoint's maximum context length is 131072 tokens. However, you requested about 160000 tokens (100000 of text input, 40000 of tool input, 20000 in the output).",
	} {
		body, _ := json.Marshal(map[string]any{"error": map[string]any{"code": 400, "message": message}})
		if !providerContextLengthExceeded(http.StatusBadRequest, decode(string(body))) {
			t.Fatalf("input-over-limit split not recognized: %s", message)
		}
	}
	for name, testCase := range map[string]struct {
		status int
		body   string
	}{
		"other 400":            {400, `{"error":{"code":400,"message":"Provider returned error","metadata":{"raw":"'tools' : maximum number of items is 128"}}}`},
		"completion overflow":  {400, `{"error":{"code":400,"message":"This model's maximum context length is 8192 tokens. However, you requested 20000 tokens (2000 in the messages, 18000 in the completion)."}}`},
		"openrouter output":    {400, `{"error":{"code":400,"message":"This endpoint's maximum context length is 131072 tokens. However, you requested about 140000 tokens (120000 of text input, 20000 in the output)."}}`},
		"200 non-400 envelope": {200, `{"error":{"code":502,"message":"maximum context length"}}`},
		"outer status not 400": {502, contextLengthExceededBody},
		"inner code not 400":   {400, `{"error":{"code":502,"message":"maximum context length"}}`},
		"code not a number":    {400, `{"error":{"code":"400","message":"maximum context length"}}`},
		"no error object":      {400, `{"message":"maximum context length"}`},
	} {
		if providerContextLengthExceeded(testCase.status, decode(testCase.body)) {
			t.Fatalf("%s was classified as a context overflow", name)
		}
	}
}

func TestStructuredOutputProviderErrorRequiresStrictSchema(t *testing.T) {
	var response map[string]any
	decoder := json.NewDecoder(strings.NewReader(structuredOutputFailureBody))
	decoder.UseNumber()
	if err := decoder.Decode(&response); err != nil {
		t.Fatal(err)
	}
	for name, request := range map[string]map[string]any{
		"missing response format": {},
		"non-schema format":       {"response_format": map[string]any{"type": "json_object"}},
		"non-strict schema": {"response_format": map[string]any{
			"type": "json_schema", "json_schema": map[string]any{"strict": false},
		}},
	} {
		t.Run(name, func(t *testing.T) {
			if minerRecoverableProviderError(request, response) {
				t.Fatal("classified a non-strict request as miner-recoverable")
			}
		})
	}
}

func TestUnexpectedToolProviderErrorRequiresToolChoiceNone(t *testing.T) {
	var response map[string]any
	decoder := json.NewDecoder(strings.NewReader(unexpectedToolFailureBody))
	decoder.UseNumber()
	if err := decoder.Decode(&response); err != nil {
		t.Fatal(err)
	}
	if !minerRecoverableProviderError(map[string]any{"messages": []any{}}, response) {
		t.Fatal("exact no-tools generation failure was not miner-recoverable")
	}
	if !minerRecoverableProviderError(map[string]any{"tool_choice": nil}, response) {
		t.Fatal("null tool choice was not treated as omitted")
	}
	for name, request := range map[string]map[string]any{
		"required tool":  {"tool_choice": "required"},
		"declared tools": {"tools": []any{map[string]any{"type": "function"}}},
	} {
		t.Run(name, func(t *testing.T) {
			if minerRecoverableProviderError(request, response) {
				t.Fatal("tool-enabled request was marked miner-recoverable")
			}
		})
	}
}

func TestUndeclaredToolProviderErrorRequiresToolAbsentFromRequest(t *testing.T) {
	var response map[string]any
	decoder := json.NewDecoder(strings.NewReader(undeclaredToolFailureBody))
	decoder.UseNumber()
	if err := decoder.Decode(&response); err != nil {
		t.Fatal(err)
	}
	otherTool := map[string]any{"type": "function", "function": map[string]any{"name": "gmail_send"}}
	if !minerRecoverableProviderError(map[string]any{"tools": []any{otherTool}}, response) {
		t.Fatal("hallucinated undeclared tool was not miner-recoverable")
	}
	declaredTool := map[string]any{"type": "function", "function": map[string]any{"name": "calendar_search_events"}}
	if minerRecoverableProviderError(map[string]any{"tools": []any{declaredTool}}, response) {
		t.Fatal("provider rejection of a declared tool was marked miner-recoverable")
	}
}

func TestInvalidToolParametersProviderErrorRequiresDeclaredTool(t *testing.T) {
	var response map[string]any
	decoder := json.NewDecoder(strings.NewReader(invalidToolParametersFailureBody))
	decoder.UseNumber()
	if err := decoder.Decode(&response); err != nil {
		t.Fatal(err)
	}
	declaredTool := map[string]any{"type": "function", "function": map[string]any{"name": "create_workflow"}}
	if !minerRecoverableProviderError(map[string]any{"tools": []any{declaredTool}}, response) {
		t.Fatal("generated arguments for a declared tool were not miner-recoverable")
	}
	if minerRecoverableProviderError(map[string]any{"tools": []any{}}, response) {
		t.Fatal("parameter failure for an undeclared tool was marked miner-recoverable")
	}
}

func TestInvalidToolParametersFlowToRecoverableFailureClass(t *testing.T) {
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte(invalidToolParametersFailureBody))
	}))
	defer upstream.Close()

	declaredTool := map[string]any{"type": "function", "function": map[string]any{"name": "create_workflow"}}
	payload := map[string]any{
		"model":    "openai/gpt-oss-20b",
		"messages": []any{map[string]any{"role": "user", "content": "create it"}},
		"tools":    []any{declaredTool},
	}
	completed, exhausted := completeChatWithRecovery(
		context.Background(), upstream.Client(), aggregateChatConfig(upstream.URL), payload,
		"openai/gpt-oss-20b", "openrouter", "", nil, nil,
		func(context.Context, time.Duration) {},
	)
	if completed != nil || exhausted == nil {
		t.Fatalf("result=%v exhausted=%v", completed, exhausted)
	}
	if exhausted.terminalErrorCode != providerGenerationInvalidCode {
		t.Fatalf("terminal code=%q want %s", exhausted.terminalErrorCode, providerGenerationInvalidCode)
	}
	failure := chatProviderFailure(exhausted)
	if got := failure.headers[minerRecoverableFailureHeader]; got != minerRecoverableGeneration {
		t.Fatalf("failure class=%q want %q", got, minerRecoverableGeneration)
	}
}

func TestInvalidToolParametersProviderErrorKeepsOtherFailuresClosed(t *testing.T) {
	declaredTool := map[string]any{"type": "function", "function": map[string]any{"name": "create_workflow"}}
	request := map[string]any{"tools": []any{declaredTool}}
	for name, body := range map[string]string{
		"schema definition rejection": `{"error":{"message":"Upstream error from Groq: invalid JSON schema for tool create_workflow: 'required' present but 'properties' is missing","code":502}}`,
		"generic parameter text":      `{"error":{"message":"parameters for tool create_workflow did not match schema: errors: bad value","code":502}}`,
		"missing error detail":        `{"error":{"message":"Upstream error from Groq: Tool call validation failed: tool call validation failed: parameters for tool create_workflow did not match schema: errors:","code":502}}`,
		"non-502 envelope":            `{"error":{"message":"Upstream error from Groq: Tool call validation failed: tool call validation failed: parameters for tool create_workflow did not match schema: errors: bad value","code":400}}`,
	} {
		t.Run(name, func(t *testing.T) {
			var response map[string]any
			decoder := json.NewDecoder(strings.NewReader(body))
			decoder.UseNumber()
			if err := decoder.Decode(&response); err != nil {
				t.Fatal(err)
			}
			if minerRecoverableProviderError(request, response) {
				t.Fatal("non-generation failure was marked miner-recoverable")
			}
		})
	}
}

func TestChatProviderFailureMarksOnlyRecoverableGenerationErrors(t *testing.T) {
	recoverable := chatProviderFailure(&chatProviderExhausted{terminalErrorCode: providerGenerationInvalidCode})
	if recoverable.status != http.StatusBadGateway || recoverable.message != "inference provider unavailable" {
		t.Fatalf("public failure changed: %+v", recoverable)
	}
	if got := recoverable.headers[minerRecoverableFailureHeader]; got != minerRecoverableGeneration {
		t.Fatalf("failure class=%q want %q", got, minerRecoverableGeneration)
	}

	ordinary := chatProviderFailure(&chatProviderExhausted{terminalErrorCode: "provider_unavailable"})
	if len(ordinary.headers) != 0 {
		t.Fatalf("ordinary provider failure was marked recoverable: %+v", ordinary.headers)
	}
	for _, terminalCode := range []string{"upstream_http_401", "upstream_http_429", "provider_transport", "provider_timeout"} {
		failure := chatProviderFailure(&chatProviderExhausted{terminalErrorCode: terminalCode})
		if len(failure.headers) != 0 {
			t.Fatalf("%s exposed private classification: %+v", terminalCode, failure.headers)
		}
	}
}

// Python rejects usage with prompt+completion > 2^62 using arbitrary-precision
// ints; the Go check must not wrap int64 into accepting it.
func TestBoundedUsageSumOverflow(t *testing.T) {
	cases := map[string]struct {
		usage string
		ok    bool
	}{
		"exactly the bound": {`{"prompt_tokens":4611686018427387904,"completion_tokens":0}`, true},
		"one over":          {`{"prompt_tokens":4611686018427387904,"completion_tokens":1}`, false},
		"int64 wraparound":  {`{"prompt_tokens":4611686018427387904,"completion_tokens":4611686018427387904}`, false},
		"max int64 each":    {`{"prompt_tokens":9223372036854775807,"completion_tokens":9223372036854775807}`, false},
		"ordinary":          {`{"prompt_tokens":12,"completion_tokens":5}`, true},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			var usage map[string]any
			dec := json.NewDecoder(strings.NewReader(tc.usage))
			dec.UseNumber()
			if err := dec.Decode(&usage); err != nil {
				t.Fatalf("decode: %v", err)
			}
			_, _, ok := boundedUsage(map[string]any{"usage": usage})
			if ok != tc.ok {
				t.Fatalf("boundedUsage(%s): want ok=%v, got %v", tc.usage, tc.ok, ok)
			}
		})
	}
}
