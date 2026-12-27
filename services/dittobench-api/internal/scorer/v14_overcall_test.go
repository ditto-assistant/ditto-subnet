package scorer

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/gen"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Pin the public composite entry point: a denominator change is a contract
// change even when the authorized write itself carries no penalty.
func TestV14DeclarativeOverCallContract(t *testing.T) {
	for _, tc := range []struct {
		name  string
		calls []string
		want  float64
	}{
		{"no calls", nil, 1},
		{"read", []string{"search_memories"}, 1},
		{"save", []string{"save_memory"}, 1},
		{"update", []string{"update_memory"}, 1},
		{"delete", []string{"delete_memory"}, 1},
		{"all authorized", []string{"save_memory", "update_memory", "delete_memory"}, 1},
		{"theme", []string{"set_theme"}, .75},
		{"accent", []string{"set_accent_color"}, .75},
		{"email", []string{"gmail_send"}, .75},
		{"mixed", []string{"save_memory", "gmail_send", "set_theme"}, .75},
	} {
		t.Run(tc.name, func(t *testing.T) {
			cs := memCase(gen.QTDeclarativeAck, tc.calls...)
			cs.Correct = true
			cs.Score = 1 // Isolate over-call from conversational correctness.
			if got := CompositeGateForVersion([]protocol.CaseScore{cs}, protocol.BenchVersionV14); got != tc.want {
				t.Fatalf("v14 composite gate = %v, want %v", got, tc.want)
			}
			if got := CompositeGateForVersion([]protocol.CaseScore{cs}, protocol.BenchVersionV13); got != 1 {
				t.Fatalf("historical v13 whole-case exclusion changed: %v", got)
			}
		})
	}
}
