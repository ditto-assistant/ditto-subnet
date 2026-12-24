package main

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/ditto-assistant/dittobench-api/internal/frontieroracle"
	"github.com/ditto-assistant/dittobench-api/internal/llm"
	"github.com/ditto-assistant/dittobench-api/internal/store"
	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// oracleUpstream is Platform's inference API with a model that answers from
// gold (keyed by question) and refuses every other question.
type oracleUpstream struct {
	gold map[string]string

	mu       sync.Mutex
	requests []map[string]any
}

func (u *oracleUpstream) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path == platformEmbeddingAPIPath {
		writeJSON(w, http.StatusOK, map[string]any{
			"object": "list", "model": hostedEmbeddingModel,
			"data":  []map[string]any{{"object": "embedding", "index": 0, "embedding": make([]float64, embeddingDimensions)}},
			"usage": map[string]int{"prompt_tokens": 3, "total_tokens": 3},
		})
		return
	}
	raw, _ := io.ReadAll(r.Body)
	var body map[string]any
	_ = json.Unmarshal(raw, &body)
	messages := body["messages"].([]any)
	content := messages[len(messages)-1].(map[string]any)["content"].(string)
	answer := "OK"
	if _, question, ok := strings.Cut(content, "\n\nQuestion:\n"); ok {
		question, _, _ = strings.Cut(question, "\n\nState only")
		u.mu.Lock()
		u.requests = append(u.requests, body)
		u.mu.Unlock()
		if answer, ok = u.gold[question]; !ok {
			http.Error(w, "no answer", http.StatusBadRequest)
			return
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"usage":   map[string]int{"prompt_tokens": 100, "completion_tokens": 5},
		"choices": []map[string]any{{"message": map[string]string{"content": answer}}},
	})
}

func builtinOracleServer(t *testing.T, upstream http.Handler, model, profile string) (*server, submitRequest, challenge.Pack) {
	t.Helper()
	platform := httptest.NewTLSServer(upstream)
	t.Cleanup(platform.Close)
	broker := newInferenceBroker(1)
	proxyURL := configureBrokerUpstream(broker, platform)
	prepared := prepareBrokerSession(t, broker)
	activateBrokerSessionFor(t, broker, prepared, proxyURL, "openrouter", profile, model)
	broker.mu.RLock()
	session := broker.sessions[prepared["session_id"]]
	broker.mu.RUnlock()
	session.mu.Lock()
	session.ticketDeadline = time.Now().Add(time.Hour)
	session.expiresAt = session.ticketDeadline
	req := submitRequest{
		BenchVersion: protocol.BenchVersionV14, RunSize: "full", Seed: 7,
		PrivateDatasetMode: generatorFrontierOracleMode, BuiltinOracleVersion: frontieroracle.Version,
		InferenceSessionID: prepared["session_id"], InferenceGrantID: session.grantID,
		InferenceAgentID: session.ticketAgentID, InferenceSlotID: session.ticketSlotID,
		InferenceTicketDeadline: session.ticketDeadline,
	}
	session.mu.Unlock()
	pack := challenge.ReferencePack(4, "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY")
	seed := strings.Repeat("ab", 32)
	pack.Generator.Seed = challenge.RoundColumnSeed(seed, "c0")
	encoded, err := json.Marshal(pack)
	if err != nil {
		t.Fatal(err)
	}
	req.PrivateDatasetBytes, req.ExpectedDatasetSHA256, err = challenge.EncodeRoundDataset(
		3, seed, map[string][]byte{"c0": encoded},
	)
	if err != nil {
		t.Fatal(err)
	}
	return &server{
		store: store.New(), broker: broker, runSlots: make(chan struct{}, 1),
		allowGeneratorRounds: true, allowPrivate: true,
	}, req, pack
}

func scoreOnOracle(t *testing.T, s *server, req submitRequest) store.Job {
	t.Helper()
	body, err := json.Marshal(req)
	if err != nil {
		t.Fatal(err)
	}
	recorder := httptest.NewRecorder()
	s.handleScoreRequest(recorder, httptest.NewRequest(http.MethodPost, "/v2/score", strings.NewReader(string(body))))
	if recorder.Code != http.StatusAccepted {
		t.Fatalf("score = %d %s", recorder.Code, recorder.Body.String())
	}
	var accepted acceptedResponse
	_ = json.Unmarshal(recorder.Body.Bytes(), &accepted)
	for range 500 {
		if job, ok := s.store.Get(accepted.RunID); ok && (job.Status == store.StatusDone || job.Status == store.StatusFailed) {
			return job
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("the oracle run never finished")
	return store.Job{}
}

// The built-in oracle runs with no sandbox at all: s.sandbox is nil here, so
// any attempt to build or start a harness would crash the run.
func TestBuiltinOracleAnswersInProcessWithNoHarness(t *testing.T) {
	upstream := &oracleUpstream{gold: map[string]string{}}
	s, req, pack := builtinOracleServer(t, upstream, llm.FrontierOracleModel, llm.FrontierOracleProfileRevision)
	solved, wrong, unanswered := pack.Cases[0], pack.Cases[1], pack.Cases[2]
	upstream.gold[solved.Question] = solved.ExpectedAnswer
	if len(solved.AnswerItems) > 0 {
		upstream.gold[solved.Question] = strings.Join(solved.AnswerItems, " and ")
	}
	upstream.gold[wrong.Question] = "I do not know."
	req.OracleCaseIDs = []string{"c0/" + solved.ID, "c0/" + wrong.ID, "c0/" + unanswered.ID}

	job := scoreOnOracle(t, s, req)
	if job.Status != store.StatusDone {
		t.Fatalf("run = %s: %s", job.Status, job.Error)
	}
	want := []protocol.CaseScore{
		{CaseID: "c0/" + solved.ID, Category: challenge.RoundCaseCategory, Kind: "memory", Score: 1},
		{CaseID: "c0/" + wrong.ID, Category: challenge.RoundCaseCategory, Kind: "memory"},
		// A refused model call answers nothing: a fault, not a wrong answer.
		{CaseID: "c0/" + unanswered.ID, Category: challenge.RoundFaultCategory, Kind: "memory"},
	}
	for i, got := range job.Report.PerCase {
		if got.CaseID != want[i].CaseID || got.Category != want[i].Category || got.Score != want[i].Score {
			t.Fatalf("case %d = %+v, want %+v", i, got, want[i])
		}
	}
	if len(job.Report.PerCase) != 3 || job.Report.Details.TokenUsage.PromptTokens != 200 {
		t.Fatalf("report = %+v", job.Report)
	}
	for _, r := range upstream.requests {
		if r["model"] != llm.FrontierOracleModel || r["tools"] != nil {
			t.Fatalf("the oracle asked %v with tools %v", r["model"], r["tools"])
		}
	}
	// Its session is closed to everything else once the run is over.
	if resp, err := s.broker.inProcessChat(t.Context(), req.InferenceSessionID, "x", []byte(`{}`)); err == nil && resp.StatusCode < 400 {
		t.Fatal("the oracle's session outlived its run")
	}
}

func TestBuiltinOracleRefusesAnotherModel(t *testing.T) {
	s, req, pack := builtinOracleServer(t, &oracleUpstream{}, llm.V7HarnessModel, llm.V9AggregateProfileRevision)
	req.OracleCaseIDs = []string{"c0/" + pack.Cases[0].ID}
	if job := scoreOnOracle(t, s, req); job.Status != store.StatusFailed || !strings.Contains(job.Error, llm.FrontierOracleModel) {
		t.Fatalf("run = %s: %s", job.Status, job.Error)
	}
}

func TestOracleStopsAnsweringAtItsDeadline(t *testing.T) {
	oracle := untilDeadline{
		Oracle: frontieroracle.New(frontieroracle.Config{Chat: nil}), deadline: time.Now().Add(-time.Second),
	}
	if _, err := oracle.Answer(t.Context(), "c", "u", "q"); err == nil {
		t.Fatalf("an expired run answered: %v", err)
	}
}

// The validator parses this feature into generator_frontier_oracle_builtin and
// Platform leases on it: the spelling and number are a cross-component
// contract (ditto/tests/test_bench_version_pins.py pins the number).
func TestScorerAdvertisesItsBuiltinOracle(t *testing.T) {
	if got := (&server{allowGeneratorRounds: true}).datasetFeatures(); !slices.Contains(got, "generator-frontier-oracle-builtin-1") {
		t.Fatalf("features = %v", got)
	}
	if got := (&server{}).datasetFeatures(); slices.Contains(got, builtinOracleFeature()) {
		t.Fatal("a scorer without generator rounds advertised the oracle")
	}
}
