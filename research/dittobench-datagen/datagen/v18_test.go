package datagen

import (
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// v18ToolMix counts the v18 tool families of one generated full half.
func v18ToolMix(t *testing.T, seed int64) map[string]int {
	t.Helper()
	ds, err := GenerateForVersion(seed, V18FullToolHalf, protocol.BenchVersionV18)
	if err != nil {
		t.Fatalf("seed %d: %v", seed, err)
	}
	cases := ds.ToolCases
	if len(cases) != V18FullToolHalf {
		t.Fatalf("seed %d: %d tool cases", seed, len(cases))
	}
	mix := map[string]int{}
	for _, tc := range cases {
		switch {
		case IsV13Restraint(tc.Category):
			mix["restraint"]++
		case v13DiscoveryFamily(tc.Category):
			mix["discovery"]++
		case v13IsUnexpectedFamily(tc.Category):
			mix["unexpected"]++
		case IsDecoyCorrect(tc.Category):
			mix["decoy"]++
		case IsV16ConnectorCase(tc.Category):
			mix[tc.Category]++
		case strings.HasPrefix(tc.Category, "world_"):
			mix["world"]++
		}
	}
	return mix
}
