package longmemeval

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
	"github.com/google/uuid"
)

func TestPairProjectionPreservesIrregularChronology(t *testing.T) {
	entry := DatasetCase{
		QuestionID:         "private-irregular",
		QuestionType:       "multi-session",
		Question:           "What did I say?",
		QuestionDate:       "2026/01/02 (Fri) 12:00",
		HaystackSessionIDs: []string{"origin-role-label"},
		HaystackDates:      []string{"2025/02/02 (Sun) 11:00"},
		HaystackSessions: [][]DatasetTurn{{
			{Role: "assistant", Content: "assistant first"},
			{Role: "user", Content: "first user"},
			{Role: "user", Content: "second user"},
			{Role: "assistant", Content: "paired answer"},
			{Role: "assistant", Content: "assistant adjacent"},
			{Role: "user", Content: "last user"},
		}},
	}
	pairs, err := projectPairs(entry, fixtureProjectionKey, strings.Repeat("a", 64))
	if err != nil {
		t.Fatal(err)
	}
	want := [][2]string{
		{"", "assistant first"},
		{"first user", ""},
		{"second user", "paired answer"},
		{"", "assistant adjacent"},
		{"last user", ""},
	}
	if len(pairs) != len(want) {
		t.Fatalf("pairs=%d want=%d", len(pairs), len(want))
	}
	for index, pair := range pairs {
		if got := [2]string{pair.Prompt, pair.Response}; got != want[index] {
			t.Fatalf("pair %d=%q want=%q", index, got, want[index])
		}
		if pair.Timestamp != "2025-02-02T11:00:00Z" {
			t.Fatalf("timestamp=%q", pair.Timestamp)
		}
	}
}

func TestPairProjectionDropsContentlessAndUsesLastWriteWins(t *testing.T) {
	entry := DatasetCase{
		QuestionID:         "private-repeat",
		QuestionType:       "multi-session",
		Question:           "What survived?",
		QuestionDate:       "2026/01/02 (Fri) 12:00",
		HaystackSessionIDs: []string{"same", "same", "empty"},
		HaystackDates:      []string{"2025/01/01 (Wed) 10:00", "2025/01/01 (Wed) 10:00", "2025/01/01 (Wed) 10:00"},
		HaystackSessions: [][]DatasetTurn{
			{{Role: "user", Content: "first"}, {Role: "assistant", Content: "old"}},
			{{Role: "user", Content: "second"}, {Role: "assistant", Content: "new"}},
			{{Role: "user", Content: ""}, {Role: "assistant", Content: ""}},
		},
	}
	pairs, err := projectPairs(entry, fixtureProjectionKey, strings.Repeat("a", 64))
	if err != nil {
		t.Fatal(err)
	}
	if len(pairs) != 1 || pairs[0].Prompt != "second" || pairs[0].Response != "new" {
		t.Fatalf("last-write-wins pairs=%#v", pairs)
	}
}

func TestPairProjectionRejectsBadTimestampAndRole(t *testing.T) {
	base := runtimeDatasetCases()[0]
	badTimestamp := cloneDatasetCase(base)
	badTimestamp.HaystackDates[0] = "2025-01-01"
	if _, err := projectPairs(badTimestamp, fixtureProjectionKey, strings.Repeat("a", 64)); err == nil {
		t.Fatal("bad timestamp accepted")
	}
	badRole := cloneDatasetCase(base)
	badRole.HaystackSessions[0][0].Role = "system"
	if _, err := projectPairs(badRole, fixtureProjectionKey, strings.Repeat("a", 64)); err == nil {
		t.Fatal("bad role accepted")
	}
}

func TestProjectionRejectsWeakKeysBadBatchesAndTamperedDataset(t *testing.T) {
	_, _, dataset := runtimeFixture(t)
	if _, err := ProjectSelectedCases(dataset, []byte("weak"), 64); err == nil {
		t.Fatal("weak projection key accepted")
	}
	if _, err := ProjectSelectedCases(dataset, fixtureProjectionKey, 0); err == nil {
		t.Fatal("zero seed batch accepted")
	}
	tampered := dataset
	tampered.SHA256 = strings.Repeat("f", 64)
	if _, err := ProjectSelectedCases(tampered, fixtureProjectionKey, 64); err == nil {
		t.Fatal("tampered loaded dataset accepted")
	}
	missing := dataset
	missing.selected = make(map[string]DatasetCase)
	if _, err := ProjectSelectedCases(missing, fixtureProjectionKey, 64); err == nil {
		t.Fatal("missing selected rows accepted")
	}
}

func TestHTTPHarnessRejectsInvalidConstructionAndResponses(t *testing.T) {
	for _, baseURL := range []string{"", "ftp://example.com", "http://user:pass@example.com", "http://example.com?q=1"} {
		if _, err := NewHTTPHarness(baseURL, http.DefaultClient); err == nil {
			t.Fatalf("invalid URL %q accepted", baseURL)
		}
	}
	if _, err := NewHTTPHarness("http://example.com", nil); err == nil {
		t.Fatal("nil HTTP client accepted")
	}

	tests := map[string]struct {
		handler http.HandlerFunc
		kind    string
		status  int
	}{
		"status": {
			handler: func(writer http.ResponseWriter, _ *http.Request) {
				writer.WriteHeader(http.StatusBadGateway)
				_, _ = writer.Write([]byte(`{"error":"private submitted detail"}`))
			},
			kind: "http_status", status: http.StatusBadGateway,
		},
		"bad json": {
			handler: func(writer http.ResponseWriter, _ *http.Request) { _, _ = writer.Write([]byte(`{`)) },
			kind:    "malformed_json", status: http.StatusOK,
		},
		"missing final": {
			handler: func(writer http.ResponseWriter, _ *http.Request) { _, _ = writer.Write([]byte(`{"tool_calls":[]}`)) },
			kind:    "missing_final_text",
		},
	}
	for name, testCase := range tests {
		t.Run(name, func(t *testing.T) {
			server := httptest.NewServer(testCase.handler)
			defer server.Close()
			harness, err := NewHTTPHarness(server.URL, server.Client())
			if err != nil {
				t.Fatal(err)
			}
			_, err = harness.Run(context.Background(), protocol.RunRequest{Tools: []protocol.ToolDefinition{}})
			var failure *HarnessCaseFailure
			if !errors.As(err, &failure) {
				t.Fatal("invalid run response accepted")
			}
			if failure.Kind != testCase.kind || failure.StatusCode != testCase.status {
				t.Fatalf("failure=%#v", failure)
			}
			if strings.Contains(err.Error(), "private submitted detail") {
				t.Fatalf("private response body leaked: %v", err)
			}
		})
	}
}

func TestHTTPHarnessSeedReceivedFailuresRemainFatal(t *testing.T) {
	tests := map[string]http.HandlerFunc{
		"status": func(writer http.ResponseWriter, _ *http.Request) {
			writer.WriteHeader(http.StatusBadGateway)
			_, _ = writer.Write([]byte(`{"error":"private submitted detail"}`))
		},
		"malformed json": func(writer http.ResponseWriter, _ *http.Request) {
			_, _ = writer.Write([]byte(`{`))
		},
	}
	for name, handler := range tests {
		t.Run(name, func(t *testing.T) {
			server := httptest.NewServer(handler)
			defer server.Close()
			harness, err := NewHTTPHarness(server.URL, server.Client())
			if err != nil {
				t.Fatal(err)
			}
			_, err = harness.Seed(context.Background(), protocol.SeedRequest{
				Pairs: []protocol.MemoryPair{}, Subjects: []protocol.Subject{}, Links: []protocol.SubjectLink{},
			})
			var failure *HarnessCaseFailure
			if err == nil || errors.As(err, &failure) {
				t.Fatalf("seed response failure was attributed to a scored case: %v", err)
			}
			if strings.Contains(err.Error(), "private submitted detail") {
				t.Fatalf("private response body leaked: %v", err)
			}
		})
	}
}

func TestHTTPHarnessTransportFailureIsNotAttributedToSubmittedCase(t *testing.T) {
	requests := 0
	client := &http.Client{Transport: roundTripFunc(func(*http.Request) (*http.Response, error) {
		requests++
		return nil, errors.New("network path failed")
	})}
	harness, err := NewHTTPHarness("http://harness.invalid", client)
	if err != nil {
		t.Fatal(err)
	}
	_, err = harness.Run(context.Background(), protocol.RunRequest{Tools: []protocol.ToolDefinition{}})
	var failure *HarnessCaseFailure
	if err == nil || errors.As(err, &failure) || requests != 1 {
		t.Fatalf("run transport failure was retried or attributed to submitted response: requests=%d err=%v", requests, err)
	}
}

func TestHTTPHarnessOversizeAndBodyReadFailuresRemainInfrastructureFatal(t *testing.T) {
	t.Run("oversize", func(t *testing.T) {
		server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, _ *http.Request) {
			_, _ = writer.Write([]byte(strings.Repeat("x", maxHarnessResponseBytes+1)))
		}))
		defer server.Close()
		harness, err := NewHTTPHarness(server.URL, server.Client())
		if err != nil {
			t.Fatal(err)
		}
		_, err = harness.Run(context.Background(), protocol.RunRequest{Tools: []protocol.ToolDefinition{}})
		var failure *HarnessCaseFailure
		if err == nil || errors.As(err, &failure) || !strings.Contains(err.Error(), "size bound") {
			t.Fatalf("oversize response was not fatal: %v", err)
		}
	})

	t.Run("body read", func(t *testing.T) {
		client := &http.Client{Transport: roundTripFunc(func(request *http.Request) (*http.Response, error) {
			return &http.Response{
				StatusCode: http.StatusOK,
				Body:       io.NopCloser(errorReader{}),
				Header:     make(http.Header),
				Request:    request,
			}, nil
		})}
		harness, err := NewHTTPHarness("http://harness.invalid", client)
		if err != nil {
			t.Fatal(err)
		}
		_, err = harness.Run(context.Background(), protocol.RunRequest{Tools: []protocol.ToolDefinition{}})
		var failure *HarnessCaseFailure
		if err == nil || errors.As(err, &failure) || !strings.Contains(err.Error(), "read LongMemEval") {
			t.Fatalf("body read failure was not fatal: %v", err)
		}
	})
}

type errorReader struct{}

func (errorReader) Read([]byte) (int, error) { return 0, errors.New("read failed") }

type roundTripFunc func(*http.Request) (*http.Response, error)

func (fn roundTripFunc) RoundTrip(request *http.Request) (*http.Response, error) {
	return fn(request)
}

func TestHTTPHarnessRejectsIncompleteSeedAcknowledgement(t *testing.T) {
	requests := 0
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, _ *http.Request) {
		requests++
		_, _ = writer.Write([]byte(`{"pairs":0,"subjects":0,"links":0}`))
	}))
	defer server.Close()
	harness, err := NewHTTPHarness(server.URL, server.Client())
	if err != nil {
		t.Fatal(err)
	}
	_, err = harness.Seed(context.Background(), protocol.SeedRequest{
		UserID:   uuid.NewString(),
		Pairs:    []protocol.MemoryPair{{PairID: uuid.NewString(), SessionID: uuid.NewString(), Prompt: "x"}},
		Subjects: []protocol.Subject{}, Links: []protocol.SubjectLink{},
	})
	if err == nil || requests != 1 {
		t.Fatalf("incomplete seed acknowledgement accepted or retried: requests=%d err=%v", requests, err)
	}
	diagnostic, ok := FailureDiagnostic(err)
	if !ok || diagnostic != (HarnessFailureDiagnostic{Operation: "seed", Kind: "incomplete_ack"}) {
		t.Fatalf("diagnostic = %#v, %v", diagnostic, ok)
	}
}

func TestHTTPHarnessSeedFailureDiagnosticsAreBoundedAndBodyFree(t *testing.T) {
	testCases := []struct {
		name       string
		statusCode int
		body       string
		wantKind   string
		wantStatus int
	}{
		{
			name:       "received status",
			statusCode: http.StatusUnprocessableEntity,
			body:       `{"error":"private submitted detail and credential-material"}`,
			wantKind:   "http_status",
			wantStatus: http.StatusUnprocessableEntity,
		},
		{
			name:       "malformed acknowledgement",
			statusCode: http.StatusOK,
			body:       `{"pairs":1,"private":"credential-material"`,
			wantKind:   "malformed_json",
			wantStatus: http.StatusOK,
		},
	}
	for _, testCase := range testCases {
		t.Run(testCase.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, _ *http.Request) {
				writer.WriteHeader(testCase.statusCode)
				_, _ = writer.Write([]byte(testCase.body))
			}))
			defer server.Close()
			harness, err := NewHTTPHarness(server.URL, server.Client())
			if err != nil {
				t.Fatal(err)
			}
			_, err = harness.Seed(context.Background(), protocol.SeedRequest{
				UserID: uuid.NewString(), Pairs: []protocol.MemoryPair{},
				Subjects: []protocol.Subject{}, Links: []protocol.SubjectLink{},
			})
			diagnostic, ok := FailureDiagnostic(err)
			want := HarnessFailureDiagnostic{
				Operation: "seed", Kind: testCase.wantKind, StatusCode: testCase.wantStatus,
			}
			if !ok || diagnostic != want {
				t.Fatalf("diagnostic = %#v, %v; want %#v, true", diagnostic, ok, want)
			}
			for _, forbidden := range []string{"private", "credential-material"} {
				if strings.Contains(err.Error(), forbidden) {
					t.Fatalf("seed failure leaked %q: %v", forbidden, err)
				}
			}
		})
	}
}

func TestFailureDiagnosticRejectsNonAllowlistedFields(t *testing.T) {
	testCases := []error{
		&HarnessCaseFailure{Kind: "private submitted detail"},
		&HarnessCaseFailure{Kind: "http_status", StatusCode: 999},
	}
	for _, operationErr := range testCases {
		if diagnostic, ok := FailureDiagnostic(operationErr); ok {
			t.Fatalf("non-allowlisted diagnostic accepted: %#v", diagnostic)
		}
	}
}

func TestBindTrustedCaseInferenceActivityOnlyBindsReceivedCaseFailure(t *testing.T) {
	private := errors.New("private transport detail")
	if got := BindTrustedCaseInferenceActivity(private, TrustedCaseInferenceActivity{EmbeddingAttempts: 1}); got != private {
		t.Fatalf("non-case error changed: %v", got)
	}
	unsealed := &HarnessCaseFailure{Kind: "http_status", StatusCode: http.StatusInternalServerError}
	if got := BindTrustedCaseInferenceActivity(unsealed, TrustedCaseInferenceActivity{EmbeddingAttempts: 1}); got != unsealed {
		t.Fatalf("unsealed case error changed: %v", got)
	}

	original := &HarnessCaseFailure{Kind: "http_status", StatusCode: http.StatusInternalServerError, received: true}
	bound := BindTrustedCaseInferenceActivity(original, TrustedCaseInferenceActivity{
		EmbeddingAttempts: 1, EmbeddingDispatches: 1, EmbeddingDelivered: 1,
	})
	var failure *HarnessCaseFailure
	if !errors.As(bound, &failure) || failure == original || failure.activity == nil || failure.activity.EmbeddingDelivered != 1 {
		t.Fatalf("trusted activity was not privately bound: %#v", failure)
	}
	diagnostic, ok := FailureDiagnostic(bound)
	if !ok || diagnostic != (HarnessFailureDiagnostic{
		Operation: "run", Kind: "http_status", StatusCode: http.StatusInternalServerError,
	}) {
		t.Fatalf("safe diagnostic changed: %#v, %v", diagnostic, ok)
	}
	encoded, err := json.Marshal(failure)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(encoded), "Embedding") || strings.Contains(string(encoded), "activity") {
		t.Fatalf("private trusted activity serialized: %s", encoded)
	}
}

func visibleIDs(values []ProjectedCase) map[string]struct{} {
	result := make(map[string]struct{})
	for _, item := range values {
		result[item.RunRequest.CaseID] = struct{}{}
		result[item.RunRequest.UserID] = struct{}{}
		for _, seed := range item.SeedRequests {
			for _, pair := range seed.Pairs {
				result[pair.PairID] = struct{}{}
				result[pair.SessionID] = struct{}{}
			}
		}
	}
	return result
}
