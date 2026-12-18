package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"github.com/ditto-assistant/dittobench-api/internal/challengerun"
	"github.com/ditto-assistant/dittobench-api/internal/runner"
	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestGeneratorRoundAdmission(t *testing.T) {
	valid := submitRequest{
		BenchVersion:          13,
		PrivateDatasetMode:    generatorRoundMode,
		PrivateDatasetBytes:   []byte(`{"contract":"x"}`),
		ExpectedDatasetSHA256: strings.Repeat("a", 64),
	}
	// Round admission follows its own gate, never the private V13 one.
	if err := validatePrivateDatasetRequest(valid, false, true); err != nil {
		t.Fatalf("valid round request refused: %v", err)
	}
	if validatePrivateDatasetRequest(valid, true, false) == nil {
		t.Fatal("disabled round mode admitted")
	}
	// A round runs at every supported pack grading policy.
	v14 := valid
	v14.BenchVersion = 14
	if err := validatePrivateDatasetRequest(v14, false, true); err != nil {
		t.Fatalf("v14 round request refused: %v", err)
	}
	for _, edit := range []func(*submitRequest){
		func(r *submitRequest) { r.BenchVersion = 12 },
		func(r *submitRequest) { r.BenchVersion = 21 },
		func(r *submitRequest) { r.PrivateDatasetBytes = nil },
		func(r *submitRequest) { r.ExpectedDatasetSHA256 = "ABC" },
		func(r *submitRequest) { r.PrivateDatasetBytes = make([]byte, challenge.MaxRoundDatasetBytes+1) },
	} {
		r := valid
		edit(&r)
		if validatePrivateDatasetRequest(r, true, true) == nil {
			t.Fatalf("invalid round request admitted: %+v", r.BenchVersion)
		}
	}
}

// The validator parses this feature into generator_round_max_cases, and
// Platform leases a round only when it covers the round's column size; the
// spelling and the number are a cross-component contract.
func TestGeneratorRoundMaxCasesFeatureNamesThePackContractBound(t *testing.T) {
	if got := generatorRoundMaxCasesFeature(); got != "generator-round-max-cases-80" || challenge.MaxCases != 80 {
		t.Fatalf("feature %q for challenge.MaxCases %d", got, challenge.MaxCases)
	}
}

// The validator parses these features into generator_round_bench_versions,
// and Platform leases a round frozen at version n only to a scorer that
// advertises n: the spelling is a cross-component contract.
func TestGeneratorRoundBenchFeaturesNameEverySupportedPolicy(t *testing.T) {
	got := generatorRoundBenchFeatures()
	want := []string{"generator-round-bench-13", "generator-round-bench-14", "generator-round-bench-15", "generator-round-bench-16", "generator-round-bench-17", "generator-round-bench-18", "generator-round-bench-19", "generator-round-bench-20"}
	if strings.Join(got, ",") != strings.Join(want, ",") {
		t.Fatalf("features %v, want %v", got, want)
	}
	for _, v := range challenge.SupportedGradingBenchVersions() {
		if !runsGeneratorRoundAt(v) {
			t.Fatalf("v%d is a pack policy but not a round version", v)
		}
	}
	if runsGeneratorRoundAt(12) || runsGeneratorRoundAt(21) {
		t.Fatal("round versions outside the pack policies")
	}
}

func TestGeneratorRoundReportExcludesFaultsFromTheMean(t *testing.T) {
	req := submitRequest{BenchVersion: 13, RunSize: "full", ExpectedDatasetSHA256: strings.Repeat("b", 64)}
	perCase := []protocol.CaseScore{
		{CaseID: "c0/a", Category: challenge.RoundCaseCategory, Kind: "memory", Score: 1},
		{CaseID: "c0/b", Category: challenge.RoundCaseCategory, Kind: "memory", Score: 0.5},
		{CaseID: "c1/a", Category: challenge.RoundFaultCategory, Kind: "memory"},
	}
	r := generatorRoundReport("run-1", 9, req, perCase, protocol.TokenUsage{})
	if r.MemoryMean != 0.75 || r.Composite != 0.75 || len(r.PerCase) != 3 || r.Seed != 9 {
		t.Fatalf("report: %+v", r)
	}
	if r.Details == nil || r.Details.BenchVersion != 13 || r.Details.DatasetSHA256 != req.ExpectedDatasetSHA256 {
		t.Fatalf("details: %+v", r.Details)
	}
}

func TestGeneratorFrontierOracleAdmission(t *testing.T) {
	oracle := submitRequest{
		BenchVersion:          14,
		PrivateDatasetMode:    generatorFrontierOracleMode,
		PrivateDatasetBytes:   []byte(`{"contract":"x"}`),
		ExpectedDatasetSHA256: strings.Repeat("a", 64),
		OracleCaseIDs:         []string{"c0/a", "c1/b"},
		InferenceSessionID:    "s-oracle",
	}
	if err := validatePrivateDatasetRequest(oracle, false, true); err != nil {
		t.Fatalf("valid oracle request refused: %v", err)
	}
	if validatePrivateDatasetRequest(oracle, true, false) == nil {
		t.Fatal("an oracle run needs the round capability")
	}
	for name, edit := range map[string]func(*submitRequest){
		"no cases": func(r *submitRequest) { r.OracleCaseIDs = nil },
		// The oracle answers only on its ticket grant's pinned route; a
		// sessionless run would answer on the contract model (SN-496).
		"no session":    func(r *submitRequest) { r.InferenceSessionID = "" },
		"repeated case": func(r *submitRequest) { r.OracleCaseIDs = []string{"c0/a", "c0/a"} },
		"empty case":    func(r *submitRequest) { r.OracleCaseIDs = []string{""} },
		"too many": func(r *submitRequest) {
			r.OracleCaseIDs = make([]string, challenge.MaxRoundColumns*challenge.MaxCases+1)
		},
		"cases on panel":  func(r *submitRequest) { r.PrivateDatasetMode = generatorRoundMode },
		"cases on public": func(r *submitRequest) { r.PrivateDatasetMode, r.PrivateDatasetBytes = "", nil },
	} {
		r := oracle
		edit(&r)
		if validatePrivateDatasetRequest(r, true, true) == nil {
			t.Fatalf("%s: invalid oracle request admitted", name)
		}
	}
	// An oracle run is a round run: it never carries or requires a slice.
	v16 := oracle
	v16.BenchVersion = 16
	if requiresDuelingSlice(v16) {
		t.Fatal("an oracle run at a dueling version must not require a slice")
	}
}

func TestOracleCasesByColumn(t *testing.T) {
	const hotkey = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
	cols := []challenge.RoundColumnPack{
		{ColumnID: "c0", Pack: challenge.ReferencePack(1, hotkey)},
		{ColumnID: "c1", Pack: challenge.ReferencePack(2, hotkey)},
	}
	a, b := cols[0].Pack.Cases[2].ID, cols[1].Pack.Cases[0].ID
	got, err := oracleCasesByColumn(cols, []string{"c1/" + b, "c0/" + a})
	if err != nil {
		t.Fatal(err)
	}
	if len(got["c0"]) != 1 || got["c0"][0] != a || len(got["c1"]) != 1 || got["c1"][0] != b {
		t.Fatalf("grouping: %+v", got)
	}
	if _, err := oracleCasesByColumn(cols, []string{"c9/" + a}); err == nil {
		t.Fatal("a case outside the dataset must be refused")
	}
}

// oracle_case_ids select the frontier oracle mode, which practice never runs:
// they are refused there rather than silently ignored.
func TestPracticeRefusesOracleCaseIDs(t *testing.T) {
	rr := submitOn(newPracticeTestServer(), `{"bench_version":15,"run_size":"small","harness_url":"http://127.0.0.1:9","oracle_case_ids":["c0/k1"]}`)
	if rr.Code != 400 || !strings.Contains(rr.Body.String(), "not accepted on practice") {
		t.Fatalf("practice with oracle_case_ids = %d %s", rr.Code, rr.Body.String())
	}
}

func TestOracleChallengeOptionsEnablesSingleDateDirective(t *testing.T) {
	base := challengerun.Options{
		Concurrency:  4,
		BenchVersion: protocol.BenchVersionV18,
		Tools:        []protocol.ToolDefinition{{Name: "send_email"}},
		ToolEndpoint: func(_, _, _ string) string { return "http://tools.invalid" },
		ObservedCalls: func(string) []protocol.ObservedToolCall {
			return nil
		},
	}
	got := oracleChallengeOptions(base)
	if !got.OracleSingleDateDirective {
		t.Fatal("oracleChallengeOptions must enable OracleSingleDateDirective")
	}
	if len(got.Tools) != 1 || got.ToolEndpoint == nil || got.ObservedCalls == nil {
		t.Fatal("oracleChallengeOptions must retain tools for legacy/general oracle harnesses")
	}
	if base.OracleSingleDateDirective {
		t.Fatal("oracleChallengeOptions must not mutate panel options")
	}

	memOnly := oracleMemoryOnlyChallengeOptions(got)
	if !memOnly.OracleSingleDateDirective {
		t.Fatal("oracleMemoryOnlyChallengeOptions must preserve OracleSingleDateDirective")
	}
	if len(memOnly.Tools) != 0 || memOnly.ToolEndpoint != nil || memOnly.ObservedCalls != nil {
		t.Fatalf("oracleMemoryOnlyChallengeOptions must strip tool fields: %+v", memOnly)
	}
	if len(base.Tools) != 1 || base.ToolEndpoint == nil || base.ObservedCalls == nil {
		t.Fatal("oracleMemoryOnlyChallengeOptions must not mutate panel options")
	}
}

func TestWindowedOracleHarnessIsRefused(t *testing.T) {
	cases := []struct {
		caps []string
		want bool
	}{
		{[]string{"case_scoped_inference_v1", runner.MemoryOnlyOracleCapability}, true},
		{[]string{runner.MemoryOnlyOracleCapability, runner.FullMemoryReadCapability}, false},
		{[]string{"case_scoped_inference_v1"}, false}, // a general harness retrieves like the panel
		{nil, false},
	}
	for _, c := range cases {
		if got := windowedOracleHarness(c.caps); got != c.want {
			t.Fatalf("windowedOracleHarness(%v)=%t, want %t", c.caps, got, c.want)
		}
	}
}

func TestExecuteOracleMemoryOnlySendsZeroToolsAndZeroToolEndpoint(t *testing.T) {
	const hotkey = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
	pack := challenge.ReferencePack(4, hotkey)
	answers := map[string]string{}
	for _, c := range pack.Cases {
		if len(c.AnswerItems) > 0 {
			answers[c.Question] = strings.Join(c.AnswerItems, " and ")
		} else {
			answers[c.Question] = c.ExpectedAnswer
		}
	}
	const expectedToken = "test-oracle-auth-token"
	var mu sync.Mutex
	var runs []protocol.RunRequest
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/health":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"status":       "ok",
				"capabilities": []string{"case_scoped_inference_v1", runner.MemoryOnlyOracleCapability},
			})
		case "/seed":
			if r.Header.Get("Authorization") != "Bearer "+expectedToken {
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			var req protocol.SeedRequest
			_ = json.NewDecoder(r.Body).Decode(&req)
			_ = json.NewEncoder(w).Encode(protocol.SeedResponse{Pairs: len(req.Pairs)})
		case "/run":
			if r.Header.Get("Authorization") != "Bearer "+expectedToken {
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			var req protocol.RunRequest
			_ = json.NewDecoder(r.Body).Decode(&req)
			mu.Lock()
			runs = append(runs, req)
			mu.Unlock()
			q := strings.Split(req.UserInput, "\n\nState only the requested date")[0]
			ans := answers[q]
			_ = json.NewEncoder(w).Encode(protocol.RunResponse{FinalText: ans, Answer: ans})
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	ctx := runner.WithAuthToken(runner.TrustSandbox(context.Background()), expectedToken)
	caps, err := runner.HealthCapabilities(ctx, srv.URL)
	if err != nil {
		t.Fatal(err)
	}
	if len(caps) != 2 || caps[1] != runner.MemoryOnlyOracleCapability {
		t.Fatalf("caps=%v", caps)
	}

	const gateway = "http://cap.host.docker.internal:11436/v1/inference"
	panelOpts := challengerun.Options{
		Concurrency:  2,
		BenchVersion: protocol.BenchVersionV18,
		InferenceBaseURL: func(opaqueCaseID string) string {
			return v13CaseInferenceBaseURL(protocol.BenchVersionV18, gateway, opaqueCaseID)
		},
		Tools:        []protocol.ToolDefinition{{Name: "send_email"}, {Name: "search_web"}},
		ToolEndpoint: func(_, _, _ string) string { return "http://tools.invalid" },
	}
	oracleOpts := oracleMemoryOnlyChallengeOptions(oracleChallengeOptions(panelOpts))
	ids := []string{pack.Cases[0].ID, pack.Cases[1].ID}
	outcomes, err := challengerun.ExecuteOracle(ctx, srv.URL, pack, ids, oracleOpts)
	if err != nil {
		t.Fatal(err)
	}
	if len(outcomes) != 2 {
		t.Fatalf("got %d outcomes, want 2", len(outcomes))
	}
	for _, o := range outcomes {
		if o.Fault || o.Score != 1 {
			t.Fatalf("memory-only oracle outcome failed: %+v", o)
		}
	}
	for _, r := range runs {
		if len(r.Tools) != 0 || r.ToolEndpoint != "" {
			t.Fatalf("memory-only oracle /run carried tools=%d endpoint=%q, want 0 and empty", len(r.Tools), r.ToolEndpoint)
		}
		if !strings.HasPrefix(r.InferenceBaseURL, gateway+"/run/") {
			t.Fatalf("expected v13 case-scoped inference_base_url under %s/run/, got %q", gateway, r.InferenceBaseURL)
		}
	}
}

func TestDirectHarnessNeverReceivesProcessOracleAuthToken(t *testing.T) {
	t.Setenv("DITTOBENCH_ORACLE_AUTH_TOKEN", "shared-host-secret-must-not-leak")
	if !lockedEnvKeys["DITTOBENCH_ORACLE_AUTH_TOKEN"] {
		t.Fatal("DITTOBENCH_ORACLE_AUTH_TOKEN must be locked against caller req.Env override")
	}
	tokA, err := mintHarnessAuthToken()
	if err != nil {
		t.Fatal(err)
	}
	tokB, err := mintHarnessAuthToken()
	if err != nil {
		t.Fatal(err)
	}
	if len(tokA) != 64 || tokA == tokB {
		t.Fatalf("mintHarnessAuthToken must return unique 64-hex tokens, got %q and %q", tokA, tokB)
	}

	var seenAuth []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seenAuth = append(seenAuth, r.Header.Get("Authorization"))
		switch r.URL.Path {
		case "/seed":
			_ = json.NewEncoder(w).Encode(protocol.SeedResponse{Pairs: 1})
		case "/run":
			_ = json.NewEncoder(w).Encode(protocol.RunResponse{FinalText: "ok"})
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	// Direct (non-sandbox) context without WithAuthToken must send no Authorization header.
	directCtx := runner.TrustSandbox(context.Background())
	if _, err := runner.SeedForVersion(directCtx, srv.URL, protocol.SeedRequest{UserID: "u1"}, protocol.BenchVersionV18); err != nil {
		t.Fatalf("direct /seed failed: %v", err)
	}
	if _, err := runner.RunCase(directCtx, srv.URL, "c1", "q", nil, runner.CaseOptions{BenchVersion: protocol.BenchVersionV18}); err != nil {
		t.Fatalf("direct /run failed: %v", err)
	}
	if len(seenAuth) != 2 || seenAuth[0] != "" || seenAuth[1] != "" {
		t.Fatalf("direct harness unexpectedly received Authorization headers: %q", seenAuth)
	}

	// Sandboxed context with minted per-run token attaches Bearer <tokA>.
	sandboxCtx := runner.WithAuthToken(directCtx, tokA)
	if _, err := runner.RunCase(sandboxCtx, srv.URL, "c2", "q", nil, runner.CaseOptions{BenchVersion: protocol.BenchVersionV18}); err != nil {
		t.Fatalf("sandboxed /run failed: %v", err)
	}
	if got := seenAuth[2]; got != "Bearer "+tokA {
		t.Fatalf("sandboxed /run Authorization=%q, want %q", got, "Bearer "+tokA)
	}
}
