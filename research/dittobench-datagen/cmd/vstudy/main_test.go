package main

import (
	"math"
	"reflect"
	"strconv"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/datagen"
	"github.com/ditto-assistant/dittobench-datagen/gen"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// TestEvalSeedDeterministic pins that scoring one generated dataset twice
// yields identical per-strategy results — the study's noise floor is zero, so
// every reported spread is dataset + modeled-agent variance, not tooling noise.
func TestEvalSeedDeterministic(t *testing.T) {
	prof, _ := gen.ProfileForVersion("full", protocol.BenchVersionV7)
	a, err := gen.GenerateDataset(42, prof, protocol.BenchVersionV7)
	if err != nil {
		t.Fatal(err)
	}
	mk := func() *versionResult {
		vr := &versionResult{
			Runs: map[string][]seedResult{}, Cases: map[string][][]caseScore{},
			PairB: map[string][]float64{}, Exp: map[string][]float64{}, ExpFlat: map[string][]float64{},
		}
		vr.Seeds = []int64{42}
		evalSeed(vr, a, protocol.BenchVersionV7, 42)
		return vr
	}
	v1, v2 := mk(), mk()
	if !reflect.DeepEqual(v1.Runs, v2.Runs) || !reflect.DeepEqual(v1.PairB, v2.PairB) || !reflect.DeepEqual(v1.Exp, v2.Exp) {
		t.Fatal("evalSeed is not deterministic across identical inputs")
	}
	// The oracle strategy must score a clean 1.0 composite: the study's ceiling
	// rides the same answer-key sufficiency invariant as TestV7OracleSolvable.
	if v1.OracleFailures != 0 {
		t.Fatalf("oracle failed %d cases", v1.OracleFailures)
	}
	or := v1.Runs["oracle"][0]
	if or.Composite != 1 || or.MemMean != 1 || or.ToolMean != 1 {
		t.Fatalf("oracle composite %v", or)
	}
	// The strong tier sits between the naive tiers and the oracle — the
	// decision-boundary regime the study models.
	st := v1.Runs["strong"][0].Composite
	if st <= v1.Runs["overlap"][0].Composite || st >= 1 {
		t.Fatalf("strong composite %.3f is not in the mid tier", st)
	}
	// Expected (structural) composite is within Bernoulli reach of the realized
	// one: |realized - expected| under 10 SDs of the ~250-case binomial.
	if math.Abs(st-v1.Exp["strong"][0]) > 0.15 {
		t.Fatalf("strong realized %.3f vs expected %.3f", st, v1.Exp["strong"][0])
	}
	// The champion anchors order correctly on the deepened suite: weak below
	// strong, both below the legacy mid tier and above the naive tiers.
	cs, cw := v1.Runs["champS"][0].Composite, v1.Runs["champW"][0].Composite
	if !(cw < cs && cs < st) {
		t.Fatalf("champion ordering broken: champW=%.3f champS=%.3f strong=%.3f", cw, cs, st)
	}
}

// TestSeedsForMath pins the confirmation-seed formula against a hand-computed
// value: n = ceil(((z_a+z_b)*sd/gap)^2).
func TestSeedsForMath(t *testing.T) {
	if got := seedsFor(0.0279, 0.01, 1.645, 1.645); got != 85 {
		t.Errorf("seedsFor(0.0279, 0.01, 95%% power) = %d, want 85", got)
	}
	if got := seedsFor(0.0259, 0.005, 1.645, 0); got != 73 {
		t.Errorf("seedsFor(0.0259, 0.005, detect) = %d, want 73", got)
	}
	if got := seedsFor(0.001, 0.5, 1.645, 1.645); got != 1 {
		t.Errorf("tiny sd must floor at 1 seed, got %d", got)
	}
}

func TestParseBenchVersions(t *testing.T) {
	got, err := parseBenchVersions(" 8,9,10,8 ")
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(got, []int{protocol.BenchVersionV8, protocol.BenchVersionV9, protocol.BenchVersionV10}) {
		t.Fatalf("versions=%v, want [8 9 10]", got)
	}
	for _, raw := range []string{"", ",", "9,garbage", strconv.Itoa(protocol.NewestSupportedBenchVersion() + 1)} {
		if _, err := parseBenchVersions(raw); err == nil {
			t.Errorf("parseBenchVersions(%q) unexpectedly succeeded", raw)
		}
	}
}

func TestV9StudyRunReportsFinalFamilyMix(t *testing.T) {
	if testing.Short() {
		t.Skip("generates several full datasets")
	}
	result := runVersion(protocol.BenchVersionV9, "full", 1, 3, "", false)
	tool := summarizeFamilyMix(result.ToolMixes)
	memory := summarizeFamilyMix(result.MemoryMixes)
	if tool.Runs != 3 || len(tool.Families) != 53 || tool.DistinctHistograms < 2 {
		t.Errorf("tool mix summary=%+v", tool)
	}
	if memory.Runs != 3 || len(memory.Families) != 22 || memory.DistinctHistograms < 2 {
		t.Errorf("memory mix summary=%+v", memory)
	}
	for _, entry := range tool.Families {
		if entry.Min < 1 || entry.RunsPresent != 3 {
			t.Errorf("tool family lacks full-run floor: %+v", entry)
		}
	}
	summary := result.summarize(0.007)
	if _, ok := summary["strategies"]; ok {
		t.Fatal("uncalibrated v9 study published simulated strategy evidence")
	}
	calibration := summary["score_calibration"].(map[string]string)
	if calibration["status"] != "pending" || !strings.Contains(calibration["reason"], "explicit measured rate") {
		t.Fatalf("v9 calibration warning=%v", calibration)
	}
	contract := summary["final_distribution_contract"].(map[string]any)
	worldCounts := contract["world_action_counts"].(CountDistribution)
	composedCounts := contract["composed_case_counts"].(CountDistribution)
	if worldCounts.Min < datagen.V9FullWorldActionMinimum || worldCounts.Max > datagen.V9FullWorldActionTarget {
		t.Errorf("world counts=%+v", worldCounts)
	}
	if composedCounts.Min < datagen.V9FullComposedCaseMinimum {
		t.Errorf("composed counts=%+v", composedCounts)
	}
}
