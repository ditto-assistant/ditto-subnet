package routerreplay

import (
	"math"
	"testing"

	"github.com/ditto-assistant/dittobench-api/internal/routerscore"
)

// TestReplayIsDeterministic confirms the same corpus yields an identical
// composite across repeated folds (offline, no provider variance).
func TestReplayIsDeterministic(t *testing.T) {
	c, err := Default()
	if err != nil {
		t.Fatalf("load: %v", err)
	}
	axis := routerscore.DefaultEffAxisWeights
	gate := routerscore.ShadowFloorGate()
	a := routerscore.Combine(routerscore.DefaultHarnessWeights, c.Outcomes(axis, gate))
	b := routerscore.Combine(routerscore.DefaultHarnessWeights, c.Outcomes(axis, gate))
	if math.Abs(a-b) > 0 {
		t.Fatalf("replay not deterministic: %v vs %v", a, b)
	}
}

// TestNonOperationalRecordForfeitsOnlyItsSlice confirms a forfeited harness drops
// only its own weight, matching the soft combine.
func TestNonOperationalRecordForfeitsOnlyItsSlice(t *testing.T) {
	c, err := Default()
	if err != nil {
		t.Fatalf("load: %v", err)
	}
	axis := routerscore.DefaultEffAxisWeights
	gate := routerscore.ShadowFloorGate()
	full := routerscore.Combine(routerscore.DefaultHarnessWeights, c.Outcomes(axis, gate))

	// Force the first harness non-operational and re-fold.
	degraded := c
	degraded.Harnesses = append([]Record(nil), c.Harnesses...)
	dropped := degraded.Harnesses[0]
	degraded.Harnesses[0].Operational = false
	partial := routerscore.Combine(routerscore.DefaultHarnessWeights, degraded.Outcomes(axis, gate))

	if partial >= full {
		t.Fatalf("forfeit did not reduce composite: full=%v partial=%v", full, partial)
	}
	// The drop is bounded by the harness weight (efficiency <= 1).
	lost := full - partial
	if lost > routerscore.DefaultHarnessWeights[dropped.Harness]+1e-9 {
		t.Fatalf("forfeit lost %v, more than harness weight %v", lost, routerscore.DefaultHarnessWeights[dropped.Harness])
	}
}
