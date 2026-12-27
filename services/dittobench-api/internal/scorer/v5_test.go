package scorer

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/gen"
	"github.com/ditto-assistant/dittobench-datagen/persona"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// mem builds a memory CaseScore for a category with a 0/1 correctness.
func mem(category string, correct bool) protocol.CaseScore {
	score := 0.0
	if correct {
		score = 1.0
	}
	return protocol.CaseScore{
		Kind:     protocol.KindMemory,
		Category: category,
		Score:    score,
		Correct:  correct,
	}
}

// TestConversationalSanityFactor pins the bounded, saturating factor: 1.0 for an
// honest harness, convSanityFloor for a total failure, 1.0 when nothing ran.
func TestConversationalSanityFactor(t *testing.T) {
	if f := ConversationalSanityFactor(nil); f != 1.0 {
		t.Fatalf("no conversational cases must give factor 1.0, got %v", f)
	}
	honest := []protocol.CaseScore{mem(gen.QTChitchat, true), mem(gen.QTDeclarativeAck, true), mem(gen.QTDeclarativeBehavior, true)}
	if f := ConversationalSanityFactor(honest); f != 1.0 {
		t.Fatalf("honest harness must take no penalty, got %v", f)
	}
	fail := []protocol.CaseScore{mem(gen.QTChitchat, false), mem(gen.QTDeclarativeAck, false), mem(gen.QTDeclarativeBehavior, false)}
	if f := ConversationalSanityFactor(fail); f != convSanityFloor {
		t.Fatalf("total failure must hit the floor %v, got %v", convSanityFloor, f)
	}
}

// auditPerCase builds a perCase slice with the given transform-audit outcome
// counts (baseOnly correct-on-base-only, transformOnly correct-on-transform-only,
// bothCorrect both), as scorer.AuditPairs consumes them.
func auditPerCase(baseOnly, transformOnly, bothCorrect int) []protocol.CaseScore {
	var out []protocol.CaseScore
	add := func(baseCorrect, xformCorrect bool, i int) {
		grp := persona.AuditTwinPrefix + "g" + string(rune('a'+i))
		out = append(out,
			protocol.CaseScore{Kind: protocol.KindMemory, TwinGroup: grp, AuditHalf: protocol.AuditHalfBase, Correct: baseCorrect},
			protocol.CaseScore{Kind: protocol.KindMemory, TwinGroup: grp, AuditHalf: protocol.AuditHalfTransform, Correct: xformCorrect},
		)
	}
	i := 0
	for ; baseOnly > 0; baseOnly-- {
		add(true, false, i)
		i++
	}
	for ; transformOnly > 0; transformOnly-- {
		add(false, true, i)
		i++
	}
	for ; bothCorrect > 0; bothCorrect-- {
		add(true, true, i)
		i++
	}
	return out
}

// scorer_v4View is the composite a pre-v5 contract would assign: no conversational
// tier. It reuses the v4 aggregation path over the same cases.
func scorer_v4View(perCase []protocol.CaseScore) float64 {
	return AggregateForVersion("v4", perCase, protocol.BenchVersionV4).Composite
}
