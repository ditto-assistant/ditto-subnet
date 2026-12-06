package datagen

import (
	"math/rand"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func v13FullCases(t *testing.T, seed int64) []protocol.ToolCase {
	t.Helper()
	return v13CasesForSize(t, seed, V9FullToolCaseCount)
}

// v13CasesForSize returns the v13 tool cases for (seed, n), generated once per
// test binary and shared read-only (see toolcase_cache_test.go).
func v13CasesForSize(t *testing.T, seed int64, n int) []protocol.ToolCase {
	t.Helper()
	cases, err := cachedV13Cases(seed, n)
	if err != nil {
		t.Fatal(err)
	}
	return cases
}

func pairText(tc protocol.ToolCase) string {
	var sb strings.Builder
	for _, pair := range tc.PrerequisitePairs {
		sb.WriteString(strings.ToLower(pair.Prompt))
		sb.WriteString(" ")
		sb.WriteString(strings.ToLower(pair.Response))
		sb.WriteString(" ")
	}
	return sb.String()
}

// v13CasesBeforeRestraint regenerates a v13 run and returns the cases as they
// stood before applyV13ToolSemantics, so a test can see which source case each
// restraint slot replaced. It re-runs the v9/v10 passes exactly as
// GenerateCasesWithFillersForVersion does.
func v13CasesBeforeRestraint(t *testing.T, seed int64, n int) []protocol.ToolCase {
	t.Helper()
	rotated, err := protocol.RotateSeedForVersion(seed, protocol.BenchVersionV13)
	if err != nil {
		t.Fatal(err)
	}
	after := v13CasesForSize(t, seed, n)
	// Every pass before v13 is deterministic in (seed, n, version); the v13
	// pass only REPLACES cases in place, so the pre-v13 category of a slot is
	// recoverable by generating with the v13 pass disabled.
	cases, _ := generateCasesWithFillersForVersionSkippingV13(rand.New(rand.NewSource(rotated)), seed, n)
	if len(cases) != len(after) {
		t.Fatalf("pre-v13 regeneration produced %d cases, want %d", len(cases), len(after))
	}
	for i := range cases {
		if cases[i].ID != after[i].ID {
			t.Fatalf("pre-v13 regeneration misaligned at %d: %s vs %s", i, cases[i].ID, after[i].ID)
		}
	}
	return cases
}

func generateCasesWithFillersForVersionSkippingV13(r *rand.Rand, seed int64, n int) ([]protocol.ToolCase, []string) {
	v13SkipToolSemantics = true
	defer func() { v13SkipToolSemantics = false }()
	return GenerateCasesWithFillersForVersion(r, seed, n, protocol.BenchVersionV13)
}
