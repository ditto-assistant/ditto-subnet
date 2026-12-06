package grade

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func lessonCase(benchVersion int) protocol.MemoryCase {
	mc := lessonSafeSorry
	mc.BenchVersion = benchVersion
	return mc
}

func TestV14ClaimValueCueIsNotACorrection(t *testing.T) {
	for _, resp := range []protocol.RunResponse{
		{Answer: "safe; sorry", FinalText: "safe; sorry"},
		{FinalText: "safe; sorry"},
		{FinalText: "Safe. Sorry."},
	} {
		if v := Memory(lessonCase(protocol.BenchVersionV14), resp); v.Score != 1 {
			t.Fatalf("v14 %+v: score %v, want 1 (%v)", resp, v.Score, v.Notes)
		}
	}
}

func TestV14UnprotectedCorrectionStillRetracts(t *testing.T) {
	for _, bv := range []int{protocol.BenchVersionV13, protocol.BenchVersionV14} {
		v := Memory(lessonCase(bv), protocol.RunResponse{FinalText: "Safe. Actually, reckless."})
		if v.Score != 0 {
			t.Fatalf("v%d: a correction that is not a claim value must still retract the prior sentence; score %v (%v)", bv, v.Score, v.Notes)
		}
	}
}
