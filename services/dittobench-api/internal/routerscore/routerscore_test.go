package routerscore

import (
	"math"
	"testing"
	"time"

	"github.com/ditto-assistant/dittobench-api/internal/efficiency"
	"github.com/ditto-assistant/dittobench-api/internal/routerharness"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// validBaseline builds a non-v7 efficiency baseline whose p90 allowance is
// allowanceTotal total tokens (split prompt/completion), matching
// efficiency.validBaseline's requirements.
func testBaseline(promptAllow, completionAllow uint64) *efficiency.Baseline {
	return &efficiency.Baseline{
		ID:                 "router-test-baseline",
		BenchVersion:       protocol.BenchVersionV5,
		RunSize:            "full",
		Provider:           "router",
		Model:              "router-upstream",
		PromptTokens:       promptAllow,
		CompletionTokens:   completionAllow,
		TotalTokens:        promptAllow + completionAllow,
		Samples:            20,
		Aggregation:        "nearest_rank_p90",
		StarterKitRevision: "router-test",
	}
}

// usage builds a complete, arithmetic-valid TokenUsage for one successful run.
func testUsage(prompt, completion uint64) protocol.TokenUsage {
	return protocol.TokenUsage{
		Status:           "complete",
		Successes:        1,
		UsageAvailable:   1,
		UsageUnavailable: 0,
		PromptTokens:     prompt,
		CompletionTokens: completion,
		TotalTokens:      prompt + completion,
	}
}

func TestFloorGateReviewVsEnforce(t *testing.T) {
	review := ShadowFloorGate()
	enforce := EnforceFloorGate()

	// Not operational never passes, in either mode.
	if review.FloorPass(false, true) {
		t.Error("review: non-operational passed")
	}
	if enforce.FloorPass(false, true) {
		t.Error("enforce: non-operational passed")
	}

	// Operational + floor observed clears in both modes.
	if !review.FloorPass(true, true) {
		t.Error("review: operational+floor did not clear")
	}
	if !enforce.FloorPass(true, true) {
		t.Error("enforce: operational+floor did not clear")
	}

	// The distinguishing case: operational but floor observation FAILED.
	// Shadow (REVIEW) observes without blocking -> clears; enforce blocks.
	if !review.FloorPass(true, false) {
		t.Error("review: floor-fail should still clear (observe-only)")
	}
	if enforce.FloorPass(true, false) {
		t.Error("enforce: floor-fail should block")
	}
}

func TestTokenDominantEffBlendCheaperOutscores(t *testing.T) {
	baseline := testBaseline(1000, 1000) // p90 allowance = 2000 total tokens
	weights := DefaultEffAxisWeights

	// Cheaper run: within the p90 budget -> token multiplier 1.
	cheapTok := TokenScore(testUsage(500, 500), baseline)
	// Pricier run: far above budget -> multiplier < 1.
	priceyTok := TokenScore(testUsage(6000, 6000), baseline)

	if cheapTok <= priceyTok {
		t.Fatalf("token score not monotonic: cheap=%v pricey=%v", cheapTok, priceyTok)
	}

	// With identical latency/retrieval axes, the cheaper run's blended eff must
	// strictly beat the pricier run's, and tokens must dominate the blend.
	cheapEff := weights.Blend(cheapTok, 0.5, 0.5)
	priceyEff := weights.Blend(priceyTok, 0.5, 0.5)
	if cheapEff <= priceyEff {
		t.Fatalf("cheaper run did not outscore pricier: cheap=%v pricey=%v", cheapEff, priceyEff)
	}
	for _, e := range []float64{cheapEff, priceyEff} {
		if e <= 0 || e > 1 {
			t.Fatalf("eff %v out of (0,1]", e)
		}
	}

	// Tokens dominant: a swing on the token axis moves eff more than the same
	// swing on latency.
	tokSwing := weights.Blend(1.0, 0.5, 0.5) - weights.Blend(0.0, 0.5, 0.5)
	latSwing := weights.Blend(0.5, 1.0, 0.5) - weights.Blend(0.5, 0.0, 0.5)
	if tokSwing <= latSwing {
		t.Fatalf("token axis not dominant: tokSwing=%v latSwing=%v", tokSwing, latSwing)
	}
}

func TestBlendClampsToUnitInterval(t *testing.T) {
	w := EffAxisWeights{Tokens: 1, Latency: 1, Retrieval: 1}
	if got := w.Blend(1, 1, 1); got != 1 {
		t.Errorf("Blend over-unity = %v, want clamp to 1", got)
	}
	if got := w.Blend(0, 0, 0); got <= 0 || got > 1 {
		t.Errorf("Blend zero = %v, want strictly in (0,1]", got)
	}
	if got := w.Blend(math.Inf(1), 0, 0); got <= 0 || got > 1 {
		t.Errorf("Blend inf = %v, want strictly in (0,1]", got)
	}
}

func TestCombineRangeAndBuildEntry(t *testing.T) {
	outcomes := []HarnessOutcome{
		{Harness: routerharness.HarnessClaudeCode, Operational: true, Floor: true, Efficiency: 0.8, UpstreamTokenCostMicros: 1200},
		{Harness: routerharness.HarnessCodex, Operational: true, Floor: true, Efficiency: 0.9, UpstreamTokenCostMicros: 900},
		{Harness: routerharness.HarnessOpencode, Operational: false, Floor: false, Efficiency: 0},
		{Harness: routerharness.HarnessGrok, Operational: true, Floor: false, Efficiency: 0.5},
	}
	score := Combine(DefaultHarnessWeights, outcomes)
	if score < 0 || score > 1 {
		t.Fatalf("combined score %v out of [0,1]", score)
	}
	// Only claude_code (0.40*0.8) and codex (0.30*0.9) count.
	want := 0.40*0.8 + 0.30*0.9
	if math.Abs(score-want) > 1e-9 {
		t.Fatalf("combined score = %v, want %v", score, want)
	}

	first := time.Date(2026, 9, 7, 12, 0, 0, 0, time.UTC)
	entry := BuildEntry("5Fhotkey", "0f7e3d2c-1111-4222-8333-444455556666", DefaultHarnessWeights, false, first, outcomes)
	if RouterContractVersion != 1 {
		t.Fatalf("RouterContractVersion const = %d, want 1", RouterContractVersion)
	}
	if entry.RouterContractVersion != RouterContractVersion {
		t.Fatalf("router_contract_version = %d, want %d", entry.RouterContractVersion, RouterContractVersion)
	}
	if entry.WeightEligible {
		t.Fatal("shadow entry must not be weight-eligible")
	}
	// Shadow invariant: the measured aggregate rides ShadowComposite while the
	// validator-folded CombinedScore stays 0 (no emission impact).
	if entry.CombinedScore != 0 {
		t.Fatalf("shadow entry combined score = %v, want 0 (never folded to weight)", entry.CombinedScore)
	}
	if math.Abs(entry.ShadowComposite-want) > 1e-9 {
		t.Fatalf("entry shadow composite = %v, want %v", entry.ShadowComposite, want)
	}
	if len(entry.Harnesses) != 4 {
		t.Fatalf("entry has %d harness results, want 4", len(entry.Harnesses))
	}

	// At promotion (weight-eligible) the same measured aggregate is adopted into
	// CombinedScore and both fields agree.
	promoted := BuildEntry("5Fhotkey", "0f7e3d2c-1111-4222-8333-444455556666", DefaultHarnessWeights, true, first, outcomes)
	if math.Abs(promoted.CombinedScore-want) > 1e-9 {
		t.Fatalf("promoted combined score = %v, want %v", promoted.CombinedScore, want)
	}
	if math.Abs(promoted.ShadowComposite-promoted.CombinedScore) > 1e-9 {
		t.Fatalf("promoted composite/combined disagree: %v vs %v", promoted.ShadowComposite, promoted.CombinedScore)
	}
}
