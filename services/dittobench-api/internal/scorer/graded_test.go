package scorer

import (
	"math"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func approx(a, b float64) bool { return math.Abs(a-b) < 1e-9 }

// The grading logic itself is tested in the public dittobench-datagen/grade
// module; these tests pin the CaseScore wiring around it.

func TestGradeMemoryEmptyResponse(t *testing.T) {
	cs := GradeMemory(protocol.MemoryCase{ID: "m", QuestionType: "multi-session", ExpectedAnswer: "x"},
		protocol.RunResponse{FinalText: "   "})
	if cs.Score != 0 || cs.Correct {
		t.Fatalf("empty response should score 0: %+v", cs)
	}
}
