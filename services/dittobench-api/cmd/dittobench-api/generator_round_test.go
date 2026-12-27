package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-api/internal/frontieroracle"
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
		BuiltinOracleVersion:  frontieroracle.Version,
	}
	if err := validatePrivateDatasetRequest(oracle, false, true); err != nil {
		t.Fatalf("valid oracle request refused: %v", err)
	}
	if validatePrivateDatasetRequest(oracle, true, false) == nil {
		t.Fatal("an oracle run needs the round capability")
	}
	for name, edit := range map[string]func(*submitRequest){
		"no cases":        func(r *submitRequest) { r.OracleCaseIDs = nil },
		"a harness image": func(r *submitRequest) { r.ScreenedImageURL = "https://x.example/i.tar" },
		"a harness url":   func(r *submitRequest) { r.HarnessURL = "http://x.example" },
		// The caller records the version with the answers. A caller that names
		// none is asking for the retired uploaded-agent oracle.
		"no version":       func(r *submitRequest) { r.BuiltinOracleVersion = 0 },
		"another version":  func(r *submitRequest) { r.BuiltinOracleVersion++ },
		"version on panel": func(r *submitRequest) { r.PrivateDatasetMode, r.OracleCaseIDs = generatorRoundMode, nil },
		"version on public": func(r *submitRequest) {
			r.PrivateDatasetMode, r.PrivateDatasetBytes, r.OracleCaseIDs = "", nil, nil
		},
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
