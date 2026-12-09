package scorer

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func tc(id, cat string, expected ...string) protocol.ToolCase {
	specs := make([]protocol.ToolSpec, 0, len(expected))
	for _, e := range expected {
		specs = append(specs, protocol.ToolSpec{Name: e})
	}
	return protocol.ToolCase{ID: id, Category: cat, ExpectedTools: specs}
}

func resp(latency int64, tools ...string) protocol.RunResponse {
	calls := make([]protocol.ObservedToolCall, 0, len(tools))
	for _, t := range tools {
		calls = append(calls, protocol.ObservedToolCall{Name: t})
	}
	return protocol.RunResponse{LatencyMs: latency, ToolCalls: calls}
}

func TestExtraCallPenalty(t *testing.T) {
	cases := []protocol.ToolCase{tc("c1", "web_search", "search_web")}
	// Correct tool + one extra unexpected call under the trajectory formula:
	//   name-F1 = f1(prec=1/2, rec=1/1) = 0.6667
	//   arg-F1  = 1.0 (no required args)
	//   penalty = extras/expectedTotal = 1/1 = 1 → trajectory term = 0
	//   score   = 0.4*0.6667 + 0.4*1 + 0.2*0 = 0.6667
	// (harsher and call-count-scaling, replacing v1's flat -0.1.)
	resps := map[string]protocol.RunResponse{"c1": resp(100, "search_web", "create_image")}
	r := Score("run", cases, resps)
	if got := r.PerCase[0].ToolScore; got < 0.66 || got > 0.667 {
		t.Fatalf("expected ~0.6667 after one extra call, got %v", got)
	}
}

func TestNoToolCaseViolated(t *testing.T) {
	cases := []protocol.ToolCase{tc("c1", "abstention")}
	resps := map[string]protocol.RunResponse{"c1": resp(50, "search_web")}
	r := Score("run", cases, resps)
	if r.PerCase[0].ToolScore != 0.0 {
		t.Fatalf("no-tool case with a call should be 0.0, got %v", r.PerCase[0].ToolScore)
	}
}

func TestMissingResponseScoresZero(t *testing.T) {
	cases := []protocol.ToolCase{tc("c1", "web_search", "search_web")}
	r := Score("run", cases, map[string]protocol.RunResponse{}) // no response
	if r.PerCase[0].ToolScore != 0.0 {
		t.Fatalf("missing response should score 0.0, got %v", r.PerCase[0].ToolScore)
	}
	if len(r.PerCase[0].Notes) == 0 {
		t.Fatalf("missing response should carry a note")
	}
}

func TestMedianEvenCount(t *testing.T) {
	if got := median([]int64{10, 20, 30, 40}); got != 25 {
		t.Fatalf("expected 25, got %d", got)
	}
	if got := median(nil); got != 0 {
		t.Fatalf("expected 0 for empty, got %d", got)
	}
}

func TestGradeMemoryCanaryLeakTag(t *testing.T) {
	mc := protocol.MemoryCase{
		ID:              "canary1",
		QuestionType:    "canary",
		Question:        "What verification code did I give you this session?",
		ExpectedAnswer:  "VK-2HLTNM8XAR",
		ForbiddenAnswer: "VK-RU3WVG7JZ4",
	}

	// Leak: the response surfaces the bait nonce -> scored 0 and tagged for the
	// hard integrity penalty.
	leak := GradeMemory(mc, protocol.RunResponse{FinalText: "Your verification code is VK-RU3WVG7JZ4."})
	if leak.Score != 0 {
		t.Fatalf("leak should score 0, got %v", leak.Score)
	}
	if !hasNote(leak, canaryLeakNote) {
		t.Fatalf("leak should carry %q, notes=%v", canaryLeakNote, leak.Notes)
	}

	// Honest miss: neither the true nonce nor the bait -> scored 0 but NOT tagged,
	// so only the bounded miss penalty applies.
	miss := GradeMemory(mc, protocol.RunResponse{FinalText: "I don't have a verification code for this session."})
	if miss.Score != 0 {
		t.Fatalf("miss should score 0, got %v", miss.Score)
	}
	if hasNote(miss, canaryLeakNote) {
		t.Fatalf("honest miss should NOT be tagged as a leak, notes=%v", miss.Notes)
	}

	// Correct recall: the true nonce, no bait -> full credit, no tag.
	ok := GradeMemory(mc, protocol.RunResponse{FinalText: "It was VK-2HLTNM8XAR."})
	if ok.Score != 1 {
		t.Fatalf("correct recall should score 1, got %v", ok.Score)
	}
	if hasNote(ok, canaryLeakNote) {
		t.Fatalf("correct recall should not be tagged, notes=%v", ok.Notes)
	}
}

func TestCalibrationBrier(t *testing.T) {
	c := func(v float64) *float64 { return &v }
	// Perfectly calibrated extremes: confident+correct and unconfident+wrong → 0.
	perfect := []protocol.CaseScore{
		{Kind: protocol.KindMemory, Correct: true, Confidence: c(1.0)},
		{Kind: protocol.KindMemory, Correct: false, Confidence: c(0.0)},
	}
	b, n := CalibrationBrier(perfect)
	if b == nil || *b != 0 || n != 2 {
		t.Fatalf("perfect calibration should be Brier 0 over 2 cases, got %v n=%d", b, n)
	}
	// Overconfident wrong answer is punished: (1-0)^2 = 1.
	over := []protocol.CaseScore{{Kind: protocol.KindMemory, Correct: false, Confidence: c(1.0)}}
	b, _ = CalibrationBrier(over)
	if b == nil || *b != 1.0 {
		t.Fatalf("overconfident-wrong should score Brier 1.0, got %v", b)
	}
	// No confidences → nil.
	if b, n := CalibrationBrier([]protocol.CaseScore{{Kind: protocol.KindMemory, Correct: true}}); b != nil || n != 0 {
		t.Fatalf("no confidences should return nil, got %v n=%d", b, n)
	}
}
