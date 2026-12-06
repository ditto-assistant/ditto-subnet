package scorer

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestAggregateMemoryOnly(t *testing.T) {
	r := Aggregate("run", []protocol.CaseScore{
		{Kind: protocol.KindMemory, Score: 1.0, Category: "x"},
	})
	if r.ToolMean != 0 || r.MemoryMean != 1.0 || r.Composite != 1.0 {
		t.Fatalf("memory-only: tool=%v mem=%v comp=%v", r.ToolMean, r.MemoryMean, r.Composite)
	}
}

func TestCompositeStderrCombinesHalves(t *testing.T) {
	perCase := []protocol.CaseScore{
		{Kind: protocol.KindTool, Category: "web_search", Score: 1.0},
		{Kind: protocol.KindTool, Category: "web_search", Score: 0.0},
		{Kind: protocol.KindTool, Category: "web_search", Score: 0.5},
		{Kind: protocol.KindMemory, Category: "single-session-recall", Score: 0.9},
		{Kind: protocol.KindMemory, Category: "single-session-recall", Score: 0.2},
		{Kind: protocol.KindMemory, Category: "single-session-recall", Score: 0.6},
	}
	rep := Aggregate("run", perCase)
	if rep.CompositeStderr <= 0 {
		t.Fatalf("expected a positive composite stderr, got %v", rep.CompositeStderr)
	}
	flat := []protocol.CaseScore{
		{Kind: protocol.KindTool, Category: "web_search", Score: 0.5},
		{Kind: protocol.KindTool, Category: "web_search", Score: 0.5},
		{Kind: protocol.KindMemory, Category: "single-session-recall", Score: 0.5},
		{Kind: protocol.KindMemory, Category: "single-session-recall", Score: 0.5},
	}
	if se := Aggregate("run", flat).CompositeStderr; se != 0 {
		t.Fatalf("zero-spread run should have 0 stderr, got %v", se)
	}
}
