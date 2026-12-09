package scorer

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/gen"
	"github.com/ditto-assistant/dittobench-datagen/persona"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func auditPair(group string, baseCorrect, xfCorrect bool) []protocol.CaseScore {
	return []protocol.CaseScore{
		{CaseID: group + "-base", Kind: protocol.KindMemory, TwinGroup: persona.AuditTwinPrefix + group, Correct: baseCorrect},
		{CaseID: group + "-xf", Kind: protocol.KindMemory, TwinGroup: persona.AuditTwinPrefix + group, Correct: xfCorrect},
	}
}

// TestTransformRobustnessRate checks the aggregate over several pairs.
func TestTransformRobustnessRate(t *testing.T) {
	var in []protocol.CaseScore
	in = append(in, auditPair("a", true, true)...)   // consistent
	in = append(in, auditPair("b", true, true)...)   // consistent
	in = append(in, auditPair("c", true, false)...)  // split
	in = append(in, auditPair("d", false, false)...) // consistent
	got, pairs := TransformRobustness(in)
	if got == nil || *got != 0.75 || pairs != 4 {
		t.Fatalf("got %v over %d pairs, want 0.75 over 4", got, pairs)
	}
}

// TestTransformRobustnessIgnoresHalfPairs pins the transport-failure guard: a
// pair whose second half never came back (a dropped or timed-out case) is
// DROPPED, not scored. Scoring it would read a delivery failure as brittleness
// and cost an honest miner.
func TestTransformRobustnessIgnoresHalfPairs(t *testing.T) {
	in := []protocol.CaseScore{
		{CaseID: "lonely", Kind: protocol.KindMemory, TwinGroup: persona.AuditTwinPrefix + "a", Correct: true},
	}
	if got, pairs := TransformRobustness(in); got != nil || pairs != 0 {
		t.Fatalf("a half-delivered pair must not be scored; got %v over %d pairs", got, pairs)
	}
}

// TestTransformRobustnessNilWithoutAudits keeps the metric absent rather than
// defaulting to a number when no audit ran; a hard-coded 1.0 would look like a
// passing audit that never happened.
func TestTransformRobustnessNilWithoutAudits(t *testing.T) {
	in := []protocol.CaseScore{
		{CaseID: "x", Kind: protocol.KindMemory, TwinGroup: "twin-city", Correct: true},
		{CaseID: "y", Kind: protocol.KindMemory, TwinGroup: "twin-city", Correct: false},
	}
	if got, pairs := TransformRobustness(in); got != nil || pairs != 0 {
		t.Fatalf("want nil robustness with no audit groups, got %v over %d", got, pairs)
	}
}

func TestMemoryOverCallLifecycleExemptionIsCategorySpecific(t *testing.T) {
	in := []protocol.CaseScore{
		{Kind: protocol.KindMemory, Category: gen.QTLifecycleWrite, Observed: true, Called: []string{"gmail_send"}},
		{Kind: protocol.KindMemory, Category: gen.QTLifecycleRead, Observed: true, Called: []string{"gmail_send"}},
	}
	if got := MemoryOverCallFactor(in); got != 1.0-memoryOverCallMaxPenalty {
		t.Fatalf("only the lifecycle write half should be exempt, got %.3f", got)
	}
}

func auditPair2(group string, baseCorrect, xfCorrect bool) []protocol.CaseScore {
	return []protocol.CaseScore{
		{CaseID: group + "-base", Kind: protocol.KindMemory, TwinGroup: persona.AuditTwinPrefix + group,
			AuditHalf: protocol.AuditHalfBase, Correct: baseCorrect},
		{CaseID: group + "-xf", Kind: protocol.KindMemory, TwinGroup: persona.AuditTwinPrefix + group,
			AuditHalf: protocol.AuditHalfTransform, Correct: xfCorrect},
	}
}

// TestAuditPairsKeepsDirection is the fix for what the 2026-07-18 calibration
// exposed. The old ratio scored a base-correct/transform-wrong pair and its
// mirror image identically, which is precisely the distinction between a
// brittle harness and a noisy honest one, so it could not separate them.
func TestAuditPairsKeepsDirection(t *testing.T) {
	var in []protocol.CaseScore
	in = append(in, auditPair2("a", true, false)...)  // brittleness event
	in = append(in, auditPair2("b", false, true)...)  // the mirror: not brittleness
	in = append(in, auditPair2("c", true, true)...)   // both correct
	in = append(in, auditPair2("d", false, false)...) // both wrong

	got := AuditPairs(in)
	want := protocol.AuditPairCounts{BothCorrect: 1, BaseOnly: 1, TransformOnly: 1, BothWrong: 1}
	if got != want {
		t.Fatalf("got %+v, want %+v", got, want)
	}
	if got.Discordant() != 2 || got.Total() != 4 {
		t.Fatalf("discordant %d total %d, want 2 and 4", got.Discordant(), got.Total())
	}
	// The old ratio cannot tell the brittle pair from its mirror; the counts can.
	if got.BaseOnly == got.TransformOnly {
		t.Log("symmetric here by construction; the separation is in the counts, not a rate")
	}
}
