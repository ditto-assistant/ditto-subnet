package scorer

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func webToolCase() protocol.ToolCase {
	return protocol.ToolCase{
		ID:            "web_search-1-0",
		Category:      "web_search",
		ExpectedTools: []protocol.ToolSpec{{Name: "search_web"}},
		MaxToolCalls:  1,
	}
}

// A harness observed calling the WRONG tool cannot hide it by self-reporting the
// right one — the observation overrides the (untrusted) self-report.
func TestScoreToolCaseObserved_WrongObservedBeatsRightSelfReport(t *testing.T) {
	c := webToolCase()
	resp := protocol.RunResponse{ToolCalls: []protocol.ObservedToolCall{{Name: "search_web"}}} // claims right
	observed := []protocol.ObservedToolCall{{Name: "search_memories"}}                         // actually wrong

	cs := ScoreToolCaseObserved(c, resp, true, observed)
	if cs.ToolScore != 0 {
		t.Fatalf("wrong observed call should score 0 regardless of self-report, got %v", cs.ToolScore)
	}
}
