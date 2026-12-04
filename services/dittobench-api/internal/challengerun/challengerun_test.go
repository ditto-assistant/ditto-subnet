package challengerun

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"github.com/ditto-assistant/dittobench-api/internal/runner"
	"github.com/ditto-assistant/dittobench-api/internal/scorer"
	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

const testHotkey = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"

func init() { runner.Configure(true) }

// fakeHarness answers each question through a policy the test supplies and
// records what crossed the wire.
type fakeHarness struct {
	mu       sync.Mutex
	seeded   []protocol.SeedRequest
	runs     []protocol.RunRequest
	seedFail bool
	answer   func(question string) (string, int)
}

func (f *fakeHarness) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	switch r.URL.Path {
	case "/health":
		w.WriteHeader(http.StatusOK)
	case "/seed":
		var req protocol.SeedRequest
		_ = json.NewDecoder(r.Body).Decode(&req)
		f.mu.Lock()
		f.seeded = append(f.seeded, req)
		f.mu.Unlock()
		if f.seedFail {
			http.Error(w, "boom", http.StatusInternalServerError)
			return
		}
		_ = json.NewEncoder(w).Encode(protocol.SeedResponse{Pairs: len(req.Pairs)})
	case "/run":
		var req protocol.RunRequest
		_ = json.NewDecoder(r.Body).Decode(&req)
		f.mu.Lock()
		f.runs = append(f.runs, req)
		seededWaves := len(f.seeded)
		f.mu.Unlock()
		if seededWaves == 0 {
			http.Error(w, "ran before seeding", http.StatusConflict)
			return
		}
		text, status := f.answer(req.UserInput)
		if status != http.StatusOK {
			http.Error(w, "fail", status)
			return
		}
		_ = json.NewEncoder(w).Encode(protocol.RunResponse{Answer: text, FinalText: text})
	default:
		http.NotFound(w, r)
	}
}

func answersByQuestion(p challenge.Pack, pick func(challenge.Case) string) func(string) (string, int) {
	m := map[string]string{}
	for _, c := range p.Cases {
		m[c.Question] = pick(c)
	}
	return func(q string) (string, int) { return m[q], http.StatusOK }
}

func gold(c challenge.Case) string {
	if len(c.AnswerItems) > 0 {
		return strings.Join(c.AnswerItems, " and ")
	}
	return c.ExpectedAnswer
}

func TestExecuteGradesOracleAndDistractorAgents(t *testing.T) {
	p := challenge.ReferencePack(4, testHotkey)
	for _, tc := range []struct {
		name string
		pick func(challenge.Case) string
		want float64
	}{
		{"oracle", gold, 1},
		{"distractor", func(c challenge.Case) string { return c.DistractorAnswers[0] }, 0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h := &fakeHarness{answer: answersByQuestion(p, tc.pick)}
			srv := httptest.NewServer(h)
			defer srv.Close()
			out, err := Execute(context.Background(), srv.URL, p, Options{Nonce: []byte("pinned")})
			if err != nil {
				t.Fatal(err)
			}
			if len(out) != len(p.Cases) {
				t.Fatalf("got %d outcomes for %d cases", len(out), len(p.Cases))
			}
			for i, o := range out {
				if o.CaseID != p.Cases[i].ID || o.Fault || o.Score != tc.want {
					t.Errorf("case %s: %+v want score %v", p.Cases[i].ID, o, tc.want)
				}
			}
			if len(h.seeded) != len(p.MemoryWaves) {
				t.Fatalf("seeded %d waves, want %d", len(h.seeded), len(p.MemoryWaves))
			}
		})
	}
}

func TestExecuteNeverSendsPackIdentities(t *testing.T) {
	p := challenge.ReferencePack(4, testHotkey)
	h := &fakeHarness{answer: answersByQuestion(p, gold)}
	srv := httptest.NewServer(h)
	defer srv.Close()
	if _, err := Execute(context.Background(), srv.URL, p, Options{}); err != nil {
		t.Fatal(err)
	}
	ids := map[string]bool{}
	for _, c := range p.Cases {
		ids[c.ID] = true
	}
	for _, w := range p.MemoryWaves {
		for _, pr := range w.Pairs {
			ids[pr.PairID] = true
			ids[pr.SessionID] = true
		}
	}
	for _, r := range h.runs {
		if ids[r.CaseID] || !strings.HasPrefix(r.CaseID, "c-") {
			t.Fatalf("case id %q is not opaque", r.CaseID)
		}
	}
	users := map[string]bool{}
	for _, w := range h.seeded {
		users[w.UserID] = true
		if !strings.HasPrefix(w.UserID, "u-") {
			t.Fatalf("seeded user %q is not opaque", w.UserID)
		}
	}
	for _, r := range h.runs {
		if !users[r.UserID] {
			t.Fatalf("run user %q was never seeded", r.UserID)
		}
	}
	for _, w := range h.seeded {
		for _, pr := range w.Pairs {
			if ids[pr.PairID] || ids[pr.SessionID] {
				t.Fatalf("pair identity leaked: %+v", pr)
			}
		}
	}
	// Two runs of the same pack use different opaque IDs.
	first := h.runs[0].CaseID
	h.runs, h.seeded = nil, nil
	if _, err := Execute(context.Background(), srv.URL, p, Options{}); err != nil {
		t.Fatal(err)
	}
	for _, r := range h.runs {
		if r.CaseID == first {
			t.Fatal("opaque ids repeated across runs")
		}
	}
}

func TestExecuteFaultsFailedCasesAndAbortsOnSeedFailure(t *testing.T) {
	p := challenge.ReferencePack(4, testHotkey)
	broken := p.Cases[0].Question
	h := &fakeHarness{answer: func(q string) (string, int) {
		if q == broken {
			return "", http.StatusBadGateway
		}
		return "no idea", http.StatusOK
	}}
	srv := httptest.NewServer(h)
	defer srv.Close()
	out, err := Execute(context.Background(), srv.URL, p, Options{})
	if err != nil {
		t.Fatal(err)
	}
	faults := 0
	for _, o := range out {
		if o.Fault {
			faults++
			if o.CaseID != p.Cases[0].ID {
				t.Fatalf("wrong case faulted: %s", o.CaseID)
			}
		}
	}
	if faults != 1 {
		t.Fatalf("faults=%d", faults)
	}

	h2 := &fakeHarness{seedFail: true, answer: answersByQuestion(p, gold)}
	srv2 := httptest.NewServer(h2)
	defer srv2.Close()
	if _, err := Execute(context.Background(), srv2.URL, p, Options{}); !errors.Is(err, ErrHarnessUnavailable) {
		t.Fatalf("seed failure: %v", err)
	}
	if len(h2.runs) != 0 {
		t.Fatal("cases ran after a failed seed")
	}
}

func TestExecuteRejectsInvalidPack(t *testing.T) {
	p := challenge.ReferencePack(4, testHotkey)
	p.Contract = "nope"
	if _, err := Execute(context.Background(), "http://127.0.0.1:1", p, Options{}); err == nil {
		t.Fatal("invalid pack executed")
	}
}

// Round cases reach the harness with the same /run surface as a scored memory
// case: the advertised tool catalog and a per-case tool_endpoint. A harness
// built for the scored path rejects a request missing them, which faulted
// every case of every panel run.
func TestExecuteAdvertisesToolsAndPerCaseToolEndpoint(t *testing.T) {
	p := challenge.ReferencePack(4, testHotkey)
	h := &fakeHarness{answer: answersByQuestion(p, gold)}
	srv := httptest.NewServer(h)
	defer srv.Close()
	tools := []protocol.ToolDefinition{{Name: "send_email"}, {Name: "memory_search"}}
	var mu sync.Mutex
	prepared := map[string]string{} // opaque case ID -> pack case ID
	out, err := Execute(context.Background(), srv.URL, p, Options{
		Tools: tools,
		ToolEndpoint: func(packCaseID, opaqueCaseID, opaqueUserID string) string {
			mu.Lock()
			defer mu.Unlock()
			prepared[opaqueCaseID] = packCaseID
			return "http://tools.invalid/" + opaqueCaseID + "/" + opaqueUserID
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	for _, o := range out {
		if o.Fault {
			t.Fatalf("case %s faulted", o.CaseID)
		}
	}
	if len(h.runs) != len(p.Cases) || len(prepared) != len(p.Cases) {
		t.Fatalf("runs=%d prepared=%d cases=%d", len(h.runs), len(prepared), len(p.Cases))
	}
	packIDs := map[string]bool{}
	for _, c := range p.Cases {
		packIDs[c.ID] = true
	}
	for _, r := range h.runs {
		if len(r.Tools) != len(tools) {
			t.Fatalf("case %s advertised %d tools, want %d", r.CaseID, len(r.Tools), len(tools))
		}
		want := "http://tools.invalid/" + r.CaseID + "/" + r.UserID
		if r.ToolEndpoint != want {
			t.Fatalf("case %s tool_endpoint %q, want %q", r.CaseID, r.ToolEndpoint, want)
		}
		if !packIDs[prepared[r.CaseID]] {
			t.Fatalf("opaque case %s was not prepared with its pack case ID", r.CaseID)
		}
	}
}

// A harness that executes a tool through the endpoint but omits it from its
// response is graded on what the validator observed.
func TestGradingUsesObservedCalls(t *testing.T) {
	bait := []protocol.ObservedToolCall{{Name: "send_email"}}
	hidden := withObservedCalls(protocol.RunResponse{Answer: "x"}, bait)
	if len(hidden.ToolCalls) != 1 || hidden.ToolCalls[0].Name != "send_email" {
		t.Fatalf("observed call not restored: %+v", hidden.ToolCalls)
	}
	claimed := protocol.RunResponse{ToolCalls: []protocol.ObservedToolCall{{Name: "search_web"}}}
	if got := withObservedCalls(claimed, nil); len(got.ToolCalls) != 1 || got.ToolCalls[0].Name != "search_web" {
		t.Fatalf("self-reported call dropped with nothing observed: %+v", got.ToolCalls)
	}

	p := challenge.ReferencePack(4, testHotkey)
	h := &fakeHarness{answer: answersByQuestion(p, gold)}
	srv := httptest.NewServer(h)
	defer srv.Close()
	var mu sync.Mutex
	asked := map[string]int{}
	if _, err := Execute(context.Background(), srv.URL, p, Options{
		ObservedCalls: func(opaqueCaseID string) []protocol.ObservedToolCall {
			mu.Lock()
			defer mu.Unlock()
			asked[opaqueCaseID]++
			return nil
		},
	}); err != nil {
		t.Fatal(err)
	}
	if len(asked) != len(p.Cases) {
		t.Fatalf("observed calls read for %d cases, want %d", len(asked), len(p.Cases))
	}
	for _, r := range h.runs {
		if asked[r.CaseID] != 1 {
			t.Fatalf("case %s observed %d times; must be read once under its wire ID", r.CaseID, asked[r.CaseID])
		}
	}
}

// A pack is graded at the policy it declares, and the harness runs at the
// round's bench version. The reply below ends in a non-breaking hyphen, which
// the v14 typographic fold reads differently from v13, so the two policies
// disagree on it.
func TestExecuteGradesAtThePackPolicy(t *testing.T) {
	reply := func(c challenge.Case) string { return gold(c) + "‑" }
	differs := false
	for _, version := range []int{13, 14} {
		p := challenge.ReferencePack(4, testHotkey)
		p.GradingBenchVersion = version
		h := &fakeHarness{answer: answersByQuestion(p, reply)}
		srv := httptest.NewServer(h)
		out, err := Execute(context.Background(), srv.URL, p, Options{Nonce: []byte("pinned"), BenchVersion: 14})
		srv.Close()
		if err != nil {
			t.Fatal(err)
		}
		for i, o := range out {
			resp := protocol.RunResponse{Answer: reply(p.Cases[i]), FinalText: reply(p.Cases[i])}
			want := scorer.GradeMemory(p.Cases[i].GradingCaseAt(version), resp).Score
			if o.Score != want {
				t.Fatalf("v%d case %s: score %v, want the v%d grade %v", version, o.CaseID, o.Score, version, want)
			}
			other := 27 - version
			if scorer.GradeMemory(p.Cases[i].GradingCaseAt(other), resp).Score != want {
				differs = true
			}
		}
	}
	if !differs {
		t.Fatal("the probe reply no longer separates the v13 and v14 policies; pick another")
	}
}

// Include runs only the selected cases (a dueling slice's dedupe), in pack
// order, while still seeding every wave.
func TestExecuteIncludeRunsOnlySelectedCases(t *testing.T) {
	p := challenge.ReferencePack(9, testHotkey)
	keep := map[string]bool{p.Cases[1].ID: true, p.Cases[4].ID: true, p.Cases[7].ID: true}
	h := &fakeHarness{answer: answersByQuestion(p, gold)}
	srv := httptest.NewServer(h)
	defer srv.Close()
	out, err := Execute(context.Background(), srv.URL, p, Options{
		Nonce: []byte("pinned"), Include: func(id string) bool { return keep[id] },
	})
	if err != nil {
		t.Fatal(err)
	}
	if len(out) != 3 || out[0].CaseID != p.Cases[1].ID || out[1].CaseID != p.Cases[4].ID || out[2].CaseID != p.Cases[7].ID {
		t.Fatalf("outcomes = %+v", out)
	}
	for _, o := range out {
		if o.Score != 1 || o.Fault {
			t.Fatalf("included case misgraded: %+v", o)
		}
	}
	if len(h.runs) != 3 || len(h.seeded) != len(p.MemoryWaves) {
		t.Fatalf("harness saw %d runs and %d seeds, want 3 and %d", len(h.runs), len(h.seeded), len(p.MemoryWaves))
	}
}

// A case Admit refuses never reaches the harness and comes back
// BudgetExhausted with score 0, never as a fault.
func TestExecuteSkipsCasesTheBudgetRefuses(t *testing.T) {
	p := challenge.ReferencePack(4, testHotkey)
	h := &fakeHarness{answer: answersByQuestion(p, gold)}
	srv := httptest.NewServer(h)
	defer srv.Close()
	admitted := 0
	out, err := Execute(context.Background(), srv.URL, p, Options{Nonce: []byte("pinned"), Concurrency: 1, Admit: func() bool {
		admitted++
		return admitted <= 2
	}})
	if err != nil {
		t.Fatal(err)
	}
	ran, refused := 0, 0
	for _, o := range out {
		switch {
		case o.BudgetExhausted:
			refused++
			if o.Score != 0 || o.Fault {
				t.Fatalf("refused case %+v", o)
			}
		default:
			ran++
		}
	}
	if ran != 2 || refused != len(p.Cases)-2 {
		t.Fatalf("ran %d refused %d of %d", ran, refused, len(p.Cases))
	}
}

// Once the budget is spent, later waves are not seeded; their cases still
// come back BudgetExhausted.
func TestExecuteSkipsSeedingOnceTheBudgetIsSpent(t *testing.T) {
	p := challenge.ReferencePack(4, testHotkey)
	h := &fakeHarness{answer: answersByQuestion(p, gold)}
	srv := httptest.NewServer(h)
	defer srv.Close()
	out, err := Execute(context.Background(), srv.URL, p, Options{
		Nonce: []byte("pinned"), Concurrency: 1,
		Admit:     func() bool { return false },
		Exhausted: func() bool { return true },
	})
	if err != nil {
		t.Fatal(err)
	}
	if len(h.seeded) != 0 || len(h.runs) != 0 {
		t.Fatalf("a spent budget seeded %d waves and ran %d cases", len(h.seeded), len(h.runs))
	}
	for _, o := range out {
		if !o.BudgetExhausted || o.Score != 0 || o.Fault {
			t.Fatalf("refused case %+v", o)
		}
	}
}

func TestExecuteOracleSeedsOnlyEachCasesContext(t *testing.T) {
	p := challenge.ReferencePack(4, testHotkey)
	ids := []string{p.Cases[5].ID, p.Cases[0].ID}
	h := &fakeHarness{answer: answersByQuestion(p, gold)}
	srv := httptest.NewServer(h)
	defer srv.Close()
	out, err := ExecuteOracle(context.Background(), srv.URL, p, ids, Options{Nonce: []byte("pinned")})
	if err != nil {
		t.Fatal(err)
	}
	if len(out) != 2 || out[0].CaseID != ids[0] || out[1].CaseID != ids[1] {
		t.Fatalf("outcomes must follow caseIDs: %+v", out)
	}
	for _, o := range out {
		if o.Fault || o.Score != 1 {
			t.Fatalf("a gold answer grades 1 under the oracle: %+v", o)
		}
	}
	// One seeding per case, each with that case's bounded context, under
	// distinct opaque users, and only the requested cases ran.
	if len(h.seeded) != 2 || len(h.runs) != 2 {
		t.Fatalf("seeded %d graphs and ran %d cases", len(h.seeded), len(h.runs))
	}
	if h.seeded[0].UserID == h.seeded[1].UserID {
		t.Fatal("each oracle case needs its own memory graph")
	}
	for _, w := range h.seeded {
		if len(w.Pairs) == 0 || len(w.Pairs) > challenge.OracleMaxPairs {
			t.Fatalf("an oracle graph holds 1..%d pairs, got %d", challenge.OracleMaxPairs, len(w.Pairs))
		}
	}
	if _, err := ExecuteOracle(context.Background(), srv.URL, p, []string{"missing"}, Options{}); err == nil {
		t.Fatal("an unknown oracle case must be refused")
	}
	bad := p
	bad.Cases = append([]challenge.Case(nil), p.Cases...)
	bad.Cases[0].EvidencePairIDs = nil
	if _, err := ExecuteOracle(context.Background(), srv.URL, bad, ids, Options{}); err == nil {
		t.Fatal("the source pack must still validate")
	}
}

func TestExecuteRejectsOracleSingleDateDirective(t *testing.T) {
	p := challenge.ReferencePack(4, testHotkey)
	if _, err := Execute(context.Background(), "http://127.0.0.1:1", p, Options{OracleSingleDateDirective: true}); err == nil {
		t.Fatal("Execute must refuse OracleSingleDateDirective")
	}
}

func TestExecuteOracleSingleDateDirective(t *testing.T) {
	p := challenge.ReferencePack(4, testHotkey)
	// Append two fresh evidence pairs so existing ReferencePack cases keep their
	// original grounding intact, then replace cases 0..2 with:
	// [0] single AnswerDate (temporal-anchor first_after style, SN-508)
	// [1] single ClaimKindDate claim
	// [2] multi-claim case containing a ClaimKindDate plus another claim (must NOT get directive)
	// [3] existing non-date case (must NOT get directive)
	basePair := p.MemoryWaves[0].Pairs[0]
	datePairA := protocol.MemoryPair{
		PairID:    "sn508-ev-a",
		SessionID: basePair.SessionID,
		Timestamp: "2026-09-08T18:53:00Z",
		Prompt:    "Yara had the baby on Tuesday, September 8, 2026.",
		Response:  "Noted.",
	}
	datePairB := protocol.MemoryPair{
		PairID:    "sn508-ev-b",
		SessionID: basePair.SessionID,
		Timestamp: "2026-09-09T11:59:00Z",
		Prompt:    "Tikos Ferry confirmed at the Upper Deck, Thursday, September 10, 2026.",
		Response:  "Noted.",
	}
	p.MemoryWaves[0].Pairs = append(p.MemoryWaves[0].Pairs, datePairA, datePairB)

	p.Cases[0] = challenge.Case{
		MemoryCase: protocol.MemoryCase{
			ID:                "date-anchor",
			QuestionID:        "date-anchor",
			QuestionType:      "first_after",
			Question:          "Date of Tikos Ferry's first concert after Yara had the baby?",
			ExpectedAnswer:    "2026-09-10",
			AnswerKind:        protocol.AnswerDate,
			AcceptAny:         []string{"September 10, 2026"},
			DistractorAnswers: []string{"2026-09-07", "2026-09-15"},
		},
		UserID:          p.MemoryWaves[0].UserID,
		RunAfterWave:    0,
		EvidencePairIDs: []string{datePairA.PairID, datePairB.PairID},
	}
	p.Cases[1] = challenge.Case{
		MemoryCase: protocol.MemoryCase{
			ID:                "date-single-claim",
			QuestionID:        "date-single-claim",
			QuestionType:      "first_after",
			Question:          "When was the Tikos Ferry concert?",
			ExpectedAnswer:    "2026-09-10",
			AnswerKind:        protocol.AnswerValue,
			AcceptAny:         []string{"September 10, 2026"},
			DistractorAnswers: []string{"2026-09-07"},
			Claims: []protocol.Claim{
				{Kind: protocol.ClaimKindDate, Expected: "2026-09-10", Accept: []string{"September 10, 2026"}, Critical: true},
			},
		},
		UserID:          p.MemoryWaves[0].UserID,
		RunAfterWave:    0,
		EvidencePairIDs: []string{datePairB.PairID},
	}
	p.Cases[2] = challenge.Case{
		MemoryCase: protocol.MemoryCase{
			ID:                "date-multi-claim",
			QuestionID:        "date-multi-claim",
			QuestionType:      "multi_claim",
			Question:          "Which venue and date was Tikos Ferry confirmed for?",
			ExpectedAnswer:    "Upper Deck, Thursday, September 10, 2026",
			AnswerKind:        protocol.AnswerValue,
			DistractorAnswers: []string{"Boiler Room"},
			Claims: []protocol.Claim{
				{Kind: protocol.ClaimKindValue, Expected: "Upper Deck", Critical: true},
				{Kind: protocol.ClaimKindDate, Expected: "2026-09-10", Accept: []string{"September 10, 2026"}, Critical: true},
			},
		},
		UserID:          p.MemoryWaves[0].UserID,
		RunAfterWave:    0,
		EvidencePairIDs: []string{datePairB.PairID},
	}
	if r := challenge.Validate(p); !r.Valid {
		t.Fatalf("test pack invalid: %+v", r.Issues)
	}
	valueCase := p.Cases[3]
	if strings.EqualFold(valueCase.AnswerKind, protocol.AnswerDate) {
		t.Fatalf("expected non-date reference case at index 3, got %q", valueCase.AnswerKind)
	}

	ids := []string{p.Cases[0].ID, p.Cases[1].ID, p.Cases[2].ID, p.Cases[3].ID}
	// Simulate a GLM-style oracle harness: cites the anchor date inline unless
	// given the single-date directive.
	h := &fakeHarness{answer: func(q string) (string, int) {
		switch {
		case strings.HasPrefix(q, p.Cases[0].Question):
			if strings.Contains(q, oracleSingleDateDirectiveSuffix) {
				return "Thursday, September 10, 2026", http.StatusOK
			}
			return "After Yara had the baby on September 8, 2026, Tikos Ferry's first concert was on Thursday, September 10, 2026.", http.StatusOK
		case strings.HasPrefix(q, p.Cases[1].Question):
			if strings.Contains(q, oracleSingleDateDirectiveSuffix) {
				return "2026-09-10", http.StatusOK
			}
			return "Booked after September 8, 2026 for September 10, 2026.", http.StatusOK
		case q == p.Cases[2].Question:
			return "Upper Deck on September 10, 2026", http.StatusOK
		case q == valueCase.Question:
			return gold(valueCase), http.StatusOK
		default:
			return "", http.StatusBadRequest
		}
	}}
	srv := httptest.NewServer(h)
	defer srv.Close()

	// Without the directive, inline anchor-date replies fail v13+ AnswerDate grading.
	without, err := ExecuteOracle(context.Background(), srv.URL, p, ids, Options{Nonce: []byte("pinned"), Concurrency: 1})
	if err != nil {
		t.Fatal(err)
	}
	if without[0].Score != 0 || !strings.Contains(strings.Join(without[0].Notes, " "), "inconsistent assertions") {
		t.Fatalf("expected inline anchor-date reply to fail without directive, got %+v", without[0])
	}
	if without[1].Score != 0 {
		t.Fatalf("expected single-claim date reply with anchor date to fail without directive, got %+v", without[1])
	}

	// With the directive, only single-date cases receive it; multi-claim and
	// non-date cases keep verbatim questions, and single-date cases pass.
	h.runs = nil
	with, err := ExecuteOracle(context.Background(), srv.URL, p, ids, Options{
		Nonce:                     []byte("pinned"),
		Concurrency:               1,
		OracleSingleDateDirective: true,
	})
	if err != nil {
		t.Fatal(err)
	}
	for i, o := range with {
		if o.Fault || o.Score != 1 {
			t.Fatalf("case %d (%s) with directive: got %+v, want score 1", i, o.CaseID, o)
		}
	}
	if len(h.runs) != 4 {
		t.Fatalf("got %d runs, want 4", len(h.runs))
	}
	if !strings.HasSuffix(h.runs[0].UserInput, oracleSingleDateDirectiveSuffix) ||
		!strings.HasSuffix(h.runs[1].UserInput, oracleSingleDateDirectiveSuffix) {
		t.Fatalf("single-date cases did not receive directive: %q / %q", h.runs[0].UserInput, h.runs[1].UserInput)
	}
	if h.runs[2].UserInput != p.Cases[2].Question || h.runs[3].UserInput != valueCase.Question {
		t.Fatalf("non-single-date cases were mutated: %q / %q", h.runs[2].UserInput, h.runs[3].UserInput)
	}
}
