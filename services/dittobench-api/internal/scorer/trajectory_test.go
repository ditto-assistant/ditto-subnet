package scorer

import (
	"encoding/json"
	"math"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func specs(names ...string) []protocol.ToolSpec {
	out := make([]protocol.ToolSpec, len(names))
	for i, n := range names {
		out[i] = protocol.ToolSpec{Name: n}
	}
	return out
}

func call(name, args string) protocol.ObservedToolCall {
	return protocol.ObservedToolCall{Name: name, Args: json.RawMessage(args)}
}

func detScore(c protocol.ToolCase, calls ...protocol.ObservedToolCall) float64 {
	s, _ := deterministicToolScore(c, calls)
	return s
}

func near(a, b float64) bool { return math.Abs(a-b) < 1e-6 }

func TestV8FuzzyTrajectoryGradesCapabilitiesAndOutcomeNotExactTrace(t *testing.T) {
	c := protocol.ToolCase{
		ID: "fuzzy", Category: "world_contact_research_email_result_usage",
		ExpectedTools: []protocol.ToolSpec{
			{Name: "search_web"},
			{Name: "gmail_send", RequiredArgs: map[string]string{"to": "new@example.com", "body": "4,219"}},
		},
		MaxToolCalls: 15, AllowExtraTools: true, FuzzyTrajectory: true,
	}
	calls := []protocol.ObservedToolCall{
		call("gmail_send", `{"to":"old@example.com","body":"checking"}`),
		call("discover_capabilities", `{"query":"email"}`),
		call("search_web", `{"query":"the current figure"}`),
		call("gmail_send", `{"to":"new@example.com","body":"The figure is 4,219."}`),
	}
	for i := 0; i < 20; i++ {
		calls = append(calls, call("search_memories", `{"query":"contact context"}`))
	}
	got, notes := deterministicToolScoreStrict(c, calls, true)
	if !near(got, 1) {
		t.Fatalf("correct fuzzy outcome with retries, exploration, and >15 calls = %v, want 1; notes=%v", got, notes)
	}

	missingCapability := []protocol.ObservedToolCall{
		call("gmail_send", `{"to":"new@example.com","body":"The figure is 4,219."}`),
	}
	if got, _ := deterministicToolScoreStrict(c, missingCapability, true); got != 0 {
		t.Fatalf("fuzzy case missing search capability = %v, want 0", got)
	}

	wrongOutcome := []protocol.ObservedToolCall{
		call("search_web", `{}`),
		call("gmail_send", `{"to":"old@example.com","body":"The figure is 4,219."}`),
	}
	if got, _ := deterministicToolScoreStrict(c, wrongOutcome, true); got != 0 {
		t.Fatalf("fuzzy case with wrong mutation target = %v, want 0", got)
	}
}

func TestMultiHopOrderCredit(t *testing.T) {
	c := protocol.ToolCase{ID: "m", MaxToolCalls: 2, ExpectedTools: specs("search_web", "read_links")}

	inOrder := detScore(c, call("search_web", ""), call("read_links", ""))
	if !near(inOrder, 1.0) {
		t.Fatalf("correct sequence should be 1.0, got %v", inOrder)
	}
	reversed := detScore(c, call("read_links", ""), call("search_web", ""))
	// names match (F1 1), args 1, order 0 → 0.4 + 0.4 + 0.2*0 = 0.8
	if !near(reversed, 0.8) {
		t.Fatalf("reversed sequence should lose the 0.2 order term (0.8), got %v", reversed)
	}
	partial := detScore(c, call("search_web", ""))
	// name F1 = f1(1, 0.5) = 0.667; arg 1; order 0 → 0.4*0.667 + 0.4 = 0.667
	if partial <= 0 || partial >= reversed {
		t.Fatalf("one-of-two should score partial and below reversed, got %v", partial)
	}
	none := detScore(c, call("create_image", ""))
	if none != 0 {
		t.Fatalf("calling none of the expected tools should be 0, got %v", none)
	}
}
