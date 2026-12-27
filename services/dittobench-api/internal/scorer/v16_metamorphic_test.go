package scorer

import (
	"fmt"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// twinRun builds a run of `groups` two-member invariance twin groups, the
// first `split` of them split (one sibling right, one wrong).
func twinRun(groups, split int) []protocol.CaseScore {
	var out []protocol.CaseScore
	for g := 0; g < groups; g++ {
		id := fmt.Sprintf("twin-%d", g)
		out = append(out,
			protocol.CaseScore{Kind: protocol.KindMemory, TwinGroup: id, Correct: true, Score: 1},
			protocol.CaseScore{Kind: protocol.KindMemory, TwinGroup: id, Correct: g >= split, Score: 1},
		)
	}
	return out
}

func TestMetamorphicTierIsPublishedFromBench16(t *testing.T) {
	run := twinRun(5, 1)
	if got := MetamorphicTierForVersion(run, protocol.BenchVersionV15); got != nil {
		t.Fatalf("v15 tier = %+v", got)
	}
	got := MetamorphicTierForVersion(run, 16)
	if got == nil || got.Groups != 5 || got.SplitGroups != 1 || got.ReferenceGroups != 13 || got.Factor != compositeGateV7(run, 16) {
		t.Fatalf("v16 tier = %+v", got)
	}
	if MetamorphicTierForVersion(nil, 16) != nil {
		t.Fatal("tier without twins")
	}
}
