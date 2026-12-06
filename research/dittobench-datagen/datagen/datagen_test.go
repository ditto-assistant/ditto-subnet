package datagen

import (
	"reflect"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestGenerateForVersionUsesExplicitV9Stream(t *testing.T) {
	const seed = int64(424242)
	v8, err := GenerateForVersion(seed, 30, protocol.BenchVersionV8)
	if err != nil {
		t.Fatal(err)
	}
	v9, err := GenerateForVersion(seed, 30, protocol.BenchVersionV9)
	if err != nil {
		t.Fatal(err)
	}
	v9Again, err := GenerateForVersion(seed, 30, protocol.BenchVersionV9)
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(v9, v9Again) {
		t.Fatal("v9 generation is not deterministic")
	}
	if reflect.DeepEqual(v8, v9) {
		t.Fatal("v8 and v9 generation streams unexpectedly match")
	}
	v9Epoch, _ := protocol.DatasetEpochForVersion(protocol.BenchVersionV9)
	if v9.GeneratedAt != v9Epoch.Format("2006-01-02T15:04:05Z07:00") {
		t.Fatalf("v9 epoch = %q, want %q", v9.GeneratedAt, v9Epoch)
	}
	if _, err := GenerateForVersion(seed, 30, protocol.NewestGeneratableBenchVersion()+1); err == nil {
		t.Fatal("unsupported benchmark version accepted")
	}
}

// TestClampAndShape: n is clamped and cases are well-formed.
func TestClampAndShape(t *testing.T) {
	if got := len(Generate(7, 0).ToolCases); got != 1 {
		t.Fatalf("n=0 should clamp to 1, got %d", got)
	}
	if got := len(Generate(7, 500).ToolCases); got != 200 {
		t.Fatalf("n=500 should clamp to 200, got %d", got)
	}

	ds := Generate(99, 60)
	for _, c := range ds.ToolCases {
		if c.ID == "" || c.Category == "" || c.Prompt == "" {
			t.Fatalf("malformed case: %+v", c)
		}
		// no-tool categories (chit-chat, abstention, missing-arg) must expect no tools
		noTool := c.Category == "no_tool" || c.Category == "abstention" || c.Category == "arg_hallucination"
		if noTool && len(c.ExpectedTools) != 0 {
			t.Fatalf("category %s should expect no tools: %+v", c.Category, c)
		}
		// tool categories expect >=1 tool, and MaxToolCalls tracks the sequence
		// length (1 for single-hop, >1 for multi-hop trajectories).
		if !noTool {
			if len(c.ExpectedTools) < 1 {
				t.Fatalf("category %s should expect a tool: %+v", c.Category, c)
			}
			if c.MaxToolCalls != len(c.ExpectedTools) {
				t.Fatalf("category %s: MaxToolCalls %d != len(ExpectedTools) %d", c.Category, c.MaxToolCalls, len(c.ExpectedTools))
			}
		}
	}
}

// TestCoversCategories: across a decent n, multiple categories appear.
func TestCoversCategories(t *testing.T) {
	ds := Generate(123, 120)
	seen := map[string]bool{}
	for _, c := range ds.ToolCases {
		seen[c.Category] = true
	}
	if len(seen) < 5 {
		t.Fatalf("expected variety of categories, only saw %d: %v", len(seen), seen)
	}
}
