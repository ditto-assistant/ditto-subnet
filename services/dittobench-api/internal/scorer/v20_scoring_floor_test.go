package scorer

import (
	"slices"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestMarkToolUndeliveredOnlyFromTheV20Floor(t *testing.T) {
	timedOut := protocol.CaseScore{CaseID: "t", Kind: protocol.KindTool, Score: 0}
	for _, version := range []int{protocol.BenchVersionV13, protocol.BenchVersionV18, V20ScoringFloor - 1} {
		if got := MarkToolUndeliveredForVersion(version, timedOut, false); got.Undelivered || len(got.Notes) != 0 {
			t.Fatalf("v%d: a scored contract changed: %+v", version, got)
		}
	}
	got := MarkToolUndeliveredForVersion(V20ScoringFloor, timedOut, false)
	if !got.Undelivered || !slices.Equal(got.Notes, []string{UndeliveredNote}) || got.Score != 0 {
		t.Fatalf("v20 timed-out tool case not marked: %+v", got)
	}
	if got := MarkToolUndeliveredForVersion(V20ScoringFloor, timedOut, true); got.Undelivered || len(got.Notes) != 0 {
		t.Fatalf("a delivered case was marked: %+v", got)
	}
	// The real scorers already note a failed call; the mark must not repeat it.
	c := protocol.ToolCase{ID: "t", Category: "restraint", Prompt: "p"}
	scored := ScoreToolCaseObservedForVersion(c, protocol.RunResponse{}, false, nil, ScopeScored, V20ScoringFloor)
	if !slices.Contains(scored.Notes, UndeliveredNote) {
		t.Fatalf("precondition: the v13 scorer no longer notes a failed call: %+v", scored.Notes)
	}
	marked := MarkToolUndeliveredForVersion(V20ScoringFloor, scored, false)
	if !marked.Undelivered || len(marked.Notes) != len(scored.Notes) {
		t.Fatalf("the harness-failure note was duplicated: %+v", marked.Notes)
	}
}

// TestTimedOutToolTwinIsNotADecision is the #2960 repro: sibling A of a
// decision twin answered correctly, sibling B timed out and was scored with an
// empty reply, which classifies as "answer". Through v19 B reads as a
// delivered answer: observe counts a concordant group and enforce zeroes A.
// From the v20 floor B is undelivered and the group drops out.
func TestTimedOutToolTwinIsNotADecision(t *testing.T) {
	answered := protocol.CaseScore{CaseID: "a", Kind: protocol.KindTool, Category: "restraint", Score: 1, ToolScore: 1}
	timedOut := protocol.CaseScore{CaseID: "b", Kind: protocol.KindTool, Category: "restraint", Score: 0}
	evidence := map[string]TwinEvidence{
		"a": {TwinGroup: "pair", TwinRelation: protocol.TwinRelationDecision, Decision: DecisionAnswer},
		"b": {TwinGroup: "pair", TwinRelation: protocol.TwinRelationDecision,
			Decision: ClassifyDecision(protocol.RunResponse{}, nil)},
	}
	if evidence["b"].Decision != DecisionAnswer {
		t.Fatalf("an empty reply classifies as %q; the repro assumes answer", evidence["b"].Decision)
	}
	run := func(version int, cfg TwinPostPassConfig) ([]protocol.CaseScore, *protocol.TwinPostPassSummary) {
		perCase := []protocol.CaseScore{
			MarkToolUndeliveredForVersion(version, answered, true),
			MarkToolUndeliveredForVersion(version, timedOut, false),
		}
		return ApplyV13TwinPostPass(perCase, evidence, cfg, version)
	}

	_, observe := run(V20ScoringFloor-1, DefaultTwinPostPassConfig())
	if observe.TwinGroups != 1 || observe.TwinGroupsConcordant != 1 {
		t.Fatalf("v19 telemetry changed: %+v", observe)
	}
	out, _ := run(V20ScoringFloor-1, enforceConfig(TwinRuleConcordantZero))
	if out[0].Score != 0 {
		t.Fatalf("v19 enforce no longer zeroes A (the scored defect): %+v", out[0])
	}

	_, observe = run(V20ScoringFloor, DefaultTwinPostPassConfig())
	if observe.TwinGroups != 0 || observe.TwinGroupsConcordant != 0 || observe.CasesAffected != 0 {
		t.Fatalf("v20 counted a timeout as a decision: %+v", observe)
	}
	out, _ = run(V20ScoringFloor, enforceConfig(TwinRuleConcordantZero))
	if out[0].Score != 1 || out[1].Score != 0 || !out[1].Undelivered {
		t.Fatalf("v20 enforce moved the answering sibling: %+v", out)
	}
}

// TestInvalidIdentityPlaceholderIsNotAnOverCall is #2961: a memory case zeroed
// for an invalid v9 identity carries only the placeholder in Called. Through
// v19 the gate reads it as a non-memory over-call; from the v20 floor the case
// is outside the gate, so its zero is the whole penalty.
func TestInvalidIdentityPlaceholderIsNotAnOverCall(t *testing.T) {
	invalid := memCase("single-session-user", InvalidV9IdentityCapabilityTool)
	clean := make([]protocol.CaseScore, 0, 50)
	clean = append(clean, invalid)
	for i := 0; i < 49; i++ {
		clean = append(clean, memCase("single-session-user", "search_memories"))
	}
	for _, tc := range []struct {
		name string
		in   []protocol.CaseScore
		v19  float64
		v20  float64
	}{
		{name: "alone", in: []protocol.CaseScore{invalid}, v19: 0.75, v20: 1.0},
		{name: "with 49 clean siblings", in: clean, v19: 0.995, v20: 1.0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got, _ := MemoryOverCallFactorForVersion(tc.in, V20ScoringFloor-1); got != tc.v19 {
				t.Fatalf("v19 gate changed: got %.6f want %.6f", got, tc.v19)
			}
			if got, _ := MemoryOverCallFactorForVersion(tc.in, V20ScoringFloor); got != tc.v20 {
				t.Fatalf("v20 gate: got %.6f want %.6f", got, tc.v20)
			}
		})
	}
	// A real non-memory call beside the placeholder is still an over-call:
	// only a Called list that is nothing but the marker leaves the gate.
	mixed := []protocol.CaseScore{memCase("single-session-user", InvalidV9IdentityCapabilityTool, "search_web")}
	if got, _ := MemoryOverCallFactorForVersion(mixed, V20ScoringFloor); got != 0.75 {
		t.Fatalf("a real non-memory call escaped the v20 gate: %.6f", got)
	}
}
