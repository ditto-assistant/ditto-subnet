package datagen

import (
	"math"
	"math/rand"
	"sort"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestV9SamplerRejectsEmptyBudgets(t *testing.T) {
	r := rand.New(rand.NewSource(1))
	for _, tc := range []struct {
		n       int
		weights []int
	}{{0, []int{1}}, {-1, []int{1}}, {3, nil}} {
		if got := sampledCategoryOrderV9(r, tc.n, tc.weights, 0); len(got) != 0 {
			t.Fatalf("n=%d weights=%v returned %v", tc.n, tc.weights, got)
		}
	}
}

func TestV9SamplerFullCatalogFloorAndMandatoryCase(t *testing.T) {
	weights := []int{0, -5, 1, 2, 8, 3}
	got := sampledCategoryOrderV9(rand.New(rand.NewSource(9)), 24, weights, 1)
	if len(got) != 24 {
		t.Fatalf("len=%d, want 24", len(got))
	}
	counts := histogram(got)
	for i := range weights {
		if counts[i] < 1 {
			t.Errorf("family %d has no floor: %v", i, counts)
		}
	}
	if counts[1] < 1 {
		t.Fatal("mandatory family disappeared")
	}
}

func TestV9SamplerResidualMatchesPublishedWeights(t *testing.T) {
	weights := []int{1, 3, 9}
	const (
		seeds = 5_000
		n     = 29
	)
	totals := make([]int, len(weights))
	for seed := int64(1); seed <= seeds; seed++ {
		counts := histogram(sampledCategoryOrderV9(rand.New(rand.NewSource(seed)), n, weights, -1))
		for family := range weights {
			// Remove the one-per-family floor. Only the residual must follow the
			// weighted multinomial expectation.
			totals[family] += counts[family] - 1
		}
	}
	residualPerSeed := n - len(weights)
	totalWeight := 0
	for _, weight := range weights {
		totalWeight += weight
	}
	for family, weight := range weights {
		expected := float64(seeds*residualPerSeed*weight) / float64(totalWeight)
		// Six binomial standard deviations plus one count is deterministic and
		// tight enough to catch an unweighted or index-biased allocator.
		p := float64(weight) / float64(totalWeight)
		sigma := math.Sqrt(float64(seeds*residualPerSeed) * p * (1 - p))
		if delta := math.Abs(float64(totals[family]) - expected); delta > 6*sigma+1 {
			t.Errorf("family %d total=%d expected=%.1f delta=%.1f limit=%.1f", family, totals[family], expected, delta, 6*sigma+1)
		}
	}
}

func TestV9FinalSemanticFamilyFloorAcrossFortySeeds(t *testing.T) {
	t.Parallel()
	expected := expectedV9SemanticFamilies()
	if len(expected) != 53 {
		t.Fatalf("expected final semantic inventory has %d families, want 53: %v", len(expected), sortedKeys(expected))
	}
	seenHistograms := map[string]bool{}
	for seed := int64(1); seed <= 40; seed++ {
		renderRNG, err := protocol.RotateSeedForVersion(seed, protocol.BenchVersionV9)
		if err != nil {
			t.Fatal(err)
		}
		cases, _ := GenerateCasesWithFillersForVersion(rand.New(rand.NewSource(renderRNG)), seed, 100, protocol.BenchVersionV9)
		counts := map[string]int{}
		for _, tc := range cases {
			counts[tc.Category]++
		}
		if len(cases) != 100 {
			t.Fatalf("seed %d emitted %d cases, want 100", seed, len(cases))
		}
		if counts["set_effort"] < 1 {
			t.Errorf("seed %d omitted set_effort", seed)
		}
		worldCases, composedCases := v9DistributionCounts(counts)
		if worldCases < V9FullWorldActionMinimum || worldCases > V9FullWorldActionTarget {
			t.Errorf("seed %d world cases=%d, want [%d,%d]", seed, worldCases, V9FullWorldActionMinimum, V9FullWorldActionTarget)
		}
		if composedCases < V9FullComposedCaseMinimum {
			t.Errorf("seed %d composed cases=%d, want at least %d", seed, composedCases, V9FullComposedCaseMinimum)
		}
		for family := range expected {
			if counts[family] < 1 {
				t.Errorf("seed %d omitted final semantic family %q", seed, family)
			}
		}
		for family := range counts {
			if !expected[family] {
				t.Errorf("seed %d emitted unexpected/retired family %q", seed, family)
			}
		}
		seenHistograms[histogramKey(counts)] = true
	}
	if len(seenHistograms) < 35 {
		t.Fatalf("only %d distinct final histograms across 40 seeds", len(seenHistograms))
	}
}

func TestV9SetEffortIsMandatoryInEveryPublicProfile(t *testing.T) {
	t.Parallel()
	for _, profile := range []struct {
		name string
		n    int
	}{{"small", 6}, {"medium", 48}, {"full", 100}} {
		for seed := int64(1); seed <= 20; seed++ {
			rotated, err := protocol.RotateSeedForVersion(seed, protocol.BenchVersionV9)
			if err != nil {
				t.Fatal(err)
			}
			cases, _ := GenerateCasesWithFillersForVersion(rand.New(rand.NewSource(rotated)), seed, profile.n, protocol.BenchVersionV9)
			found := false
			for _, tc := range cases {
				found = found || tc.Category == "set_effort"
			}
			if !found {
				t.Errorf("%s seed %d omitted set_effort", profile.name, seed)
			}
		}
	}
}

func histogram(order []int) map[int]int {
	out := map[int]int{}
	for _, family := range order {
		out[family]++
	}
	return out
}

func expectedV9SemanticFamilies() map[string]bool {
	retired := map[string]bool{
		"email_send": true, "memory_delete": true, "memory_update": true, "link_read": true,
		"multi_job_status": true, "job_chain_result_usage": true, "job_chain_recovery_result_usage": true,
	}
	out := map[string]bool{}
	for _, c := range categoriesForVersion(protocol.BenchVersionV9) {
		if !retired[c.name] {
			out[c.name] = true
		}
	}
	for _, family := range []string{
		"world_agent_job_dispatch", "world_business_workflow", "world_contact_research_email_result_usage",
		"world_link_chain_result_usage", "world_memory_delete", "world_memory_update", "world_theme_discover_set",
	} {
		out[family] = true
	}
	return out
}

func histogramKey(counts map[string]int) string {
	keys := sortedKeys(counts)
	key := ""
	for _, family := range keys {
		key += family + "=" + string(rune(counts[family])) + ";"
	}
	return key
}

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for key := range m {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	return keys
}

type observedDistribution struct {
	Mean     float64
	Variance float64
	Min      int
	Max      int
}

func distributionStats(values []int) observedDistribution {
	if len(values) == 0 {
		return observedDistribution{}
	}
	stats := observedDistribution{Min: values[0], Max: values[0]}
	total := 0
	for _, value := range values {
		total += value
		if value < stats.Min {
			stats.Min = value
		}
		if value > stats.Max {
			stats.Max = value
		}
	}
	stats.Mean = float64(total) / float64(len(values))
	for _, value := range values {
		delta := float64(value) - stats.Mean
		stats.Variance += delta * delta
	}
	stats.Variance /= float64(len(values))
	return stats
}

func v9DistributionCounts(counts map[string]int) (world, composed int) {
	for family, count := range counts {
		if v9WorldFamily(family) {
			world += count
		}
		if v9ComposedFamily(family) {
			composed += count
		}
	}
	return world, composed
}
