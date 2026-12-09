package universe

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestStoryQuestionQuotaIsStableAcrossSeeds(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		scale int
		count int
		want  int
	}{{2, 77, 42}, {3, 229, 91}} {
		for seed := int64(101); seed <= 120; seed++ {
			plans, err := Generate(seed, tc.scale).QuestionPlans(tc.count)
			if err != nil {
				t.Fatalf("scale %d seed %d: %v", tc.scale, seed, err)
			}
			got := 0
			for _, plan := range plans {
				if isStoryOracle(plan.oracleKind) {
					got++
				}
			}
			if got != tc.want {
				t.Fatalf("scale %d seed %d story cases=%d, want %d", tc.scale, seed, got, tc.want)
			}
		}
	}
}

func storyPairMap(w World) map[string]protocol.MemoryPair {
	out := make(map[string]protocol.MemoryPair, len(w.Stories))
	for _, pair := range w.Pairs {
		out[pair.PairID] = pair
	}
	return out
}

func storyByPair(w World, pairID string) (Story, bool) {
	for _, story := range w.Stories {
		if story.PairID == pairID {
			return story, true
		}
	}
	return Story{}, false
}
