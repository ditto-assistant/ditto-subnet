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

// fakeOracle is a fakeHarness asked in process, as the built-in oracle is.
type fakeOracle struct{ *fakeHarness }

func (f fakeOracle) Seed(_ context.Context, wave protocol.SeedRequest) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.seeded = append(f.seeded, wave)
	return nil
}

func (f fakeOracle) Answer(_ context.Context, caseID, userID, question string) (string, error) {
	f.mu.Lock()
	f.runs = append(f.runs, protocol.RunRequest{CaseID: caseID, UserID: userID, UserInput: question})
	f.mu.Unlock()
	text, status := f.answer(question)
	if status != http.StatusOK {
		return "", errors.New("no answer")
	}
	return text, nil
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

func TestExecuteCallsOnCaseDonePerIncludedCase(t *testing.T) {
	p := challenge.ReferencePack(4, testHotkey)
	h := &fakeHarness{answer: answersByQuestion(p, gold)}
	srv := httptest.NewServer(h)
	defer srv.Close()

	var mu sync.Mutex
	calls := 0
	out, err := Execute(context.Background(), srv.URL, p, Options{
		Concurrency: 4,
		OnCaseDone: func() {
			mu.Lock()
			calls++
			mu.Unlock()
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	if calls != len(out) || calls != len(p.Cases) {
		t.Fatalf("OnCaseDone calls=%d want %d", calls, len(p.Cases))
	}

	// Filtered Include + partial Admit refusal must still report every included case.
	calls = 0
	admitted := 0
	wantIDs := map[string]bool{p.Cases[0].ID: true, p.Cases[1].ID: true, p.Cases[2].ID: true}
	out2, err := Execute(context.Background(), srv.URL, p, Options{
		Concurrency: 2,
		Include:     func(id string) bool { return wantIDs[id] },
		Admit: func() bool {
			admitted++
			return admitted <= 2
		},
		OnCaseDone: func() {
			mu.Lock()
			calls++
			mu.Unlock()
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	if len(out2) != len(wantIDs) || calls != len(wantIDs) {
		t.Fatalf("filtered OnCaseDone calls=%d out=%d want %d", calls, len(out2), len(wantIDs))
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

func TestExecuteOracleSeedsThePanelsWholeMemory(t *testing.T) {
	p := challenge.ReferencePack(4, testHotkey)
	ids := []string{p.Cases[5].ID, p.Cases[0].ID}
	h := &fakeHarness{answer: answersByQuestion(p, gold)}
	out, err := ExecuteOracle(context.Background(), fakeOracle{h}, p, ids, Options{Nonce: []byte("pinned")})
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
	// The oracle seeds every source wave with every pair, exactly as a panel
	// run does, and only the requested cases run.
	if len(h.runs) != 2 {
		t.Fatalf("ran %d cases, want 2", len(h.runs))
	}
	panel := &fakeHarness{answer: answersByQuestion(p, gold)}
	panelSrv := httptest.NewServer(panel)
	defer panelSrv.Close()
	if _, err := Execute(context.Background(), panelSrv.URL, p, Options{Nonce: []byte("pinned")}); err != nil {
		t.Fatal(err)
	}
	if len(h.seeded) != len(panel.seeded) {
		t.Fatalf("oracle seeded %d waves, the panel %d", len(h.seeded), len(panel.seeded))
	}
	for i := range h.seeded {
		if len(h.seeded[i].Pairs) != len(panel.seeded[i].Pairs) || h.seeded[i].UserID != panel.seeded[i].UserID {
			t.Fatalf("oracle wave %d differs from the panel's", i)
		}
		for j := range h.seeded[i].Pairs {
			if h.seeded[i].Pairs[j] != panel.seeded[i].Pairs[j] {
				t.Fatalf("oracle wave %d pair %d differs from the panel's", i, j)
			}
		}
	}
	if _, err := ExecuteOracle(context.Background(), fakeOracle{h}, p, []string{"missing"}, Options{}); err == nil {
		t.Fatal("an unknown oracle case must be refused")
	}
	bad := p
	bad.Cases = append([]challenge.Case(nil), p.Cases...)
	bad.Cases[0].EvidencePairIDs = nil
	if _, err := ExecuteOracle(context.Background(), fakeOracle{h}, bad, ids, Options{}); err == nil {
		t.Fatal("the source pack must still validate")
	}
	// An oracle that could not answer is a fault, never a wrong answer.
	h.answer = func(string) (string, int) { return "", http.StatusBadGateway }
	out, err = ExecuteOracle(context.Background(), fakeOracle{h}, p, ids, Options{})
	if err != nil || !out[0].Fault || !out[1].Fault {
		t.Fatalf("unanswered cases: %+v, %v", out, err)
	}
}

// TestExecuteOracleSeedsTheDecoyTheRetiredWindowHid is the round 26244
// regression at the scorer layer. The generator plants an undeclared decoy for
// a case, worded to share no term with the question or the cited evidence, so
// the retired v1 oracle window (evidence, declared competitors, BM25 against
// the question plus evidence) never contained it. The fake harness is misled
// whenever the decoy is seeded, so this proves one thing: ExecuteOracle seeds
// the decoy, and the oracle's memory no longer omits what the panel saw.
//
// That the built-in oracle then shows its model the whole memory is covered by
// frontieroracle's TestOverBudgetMemoryIsSweptWhole.
func TestExecuteOracleSeedsTheDecoyTheRetiredWindowHid(t *testing.T) {
	p := challenge.ReferencePack(7, testHotkey)
	c := p.Cases[0]
	const decoyAnswer = "Zzdecoyville"
	steered := p
	steered.MemoryWaves = append([]protocol.SeedRequest(nil), p.MemoryWaves...)
	planted := false
	for wi := range steered.MemoryWaves {
		w := steered.MemoryWaves[wi]
		if planted || w.UserID != c.UserID || wi > c.RunAfterWave {
			continue
		}
		w.Pairs = append(append([]protocol.MemoryPair(nil), w.Pairs...), protocol.MemoryPair{
			PairID: "decoy-hidden", SessionID: "decoy", Timestamp: w.Pairs[len(w.Pairs)-1].Timestamp,
			Prompt: "Quick aside, zxqv kplm.", Response: decoyAnswer + " qwfp",
		})
		steered.MemoryWaves[wi] = w
		planted = true
	}
	if !planted {
		t.Fatal("test setup: case has no visible wave")
	}
	if r := challenge.Validate(steered); !r.Valid {
		t.Fatalf("the steered pack must be valid: %+v", r.Issues)
	}
	h := &fakeHarness{}
	// Answers the gold unless the decoy was seeded into its memory.
	h.answer = func(q string) (string, int) {
		h.mu.Lock()
		defer h.mu.Unlock()
		for _, w := range h.seeded {
			for _, pr := range w.Pairs {
				if strings.Contains(pr.Response, decoyAnswer) {
					return decoyAnswer, http.StatusOK
				}
			}
		}
		return gold(c), http.StatusOK
	}
	out, err := ExecuteOracle(context.Background(), fakeOracle{h}, steered, []string{c.ID}, Options{Nonce: []byte("pinned")})
	if err != nil {
		t.Fatal(err)
	}
	if len(out) != 1 || out[0].Fault {
		t.Fatalf("oracle outcome: %+v", out)
	}
	if out[0].Score >= 0.5 {
		t.Fatalf("an oracle misled by the hidden decoy must not pass (score %.2f): the case would be attested frontier", out[0].Score)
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
	// Asked exactly as the panel is, the model's inline anchor date fails the
	// v13+ AnswerDate grading. Only single-date cases carry the directive;
	// multi-claim and non-date cases keep their questions verbatim.
	srv := httptest.NewServer(h)
	defer srv.Close()
	panel, err := Execute(context.Background(), srv.URL, p, Options{Include: func(id string) bool { return id == ids[0] || id == ids[1] }})
	if err != nil {
		t.Fatal(err)
	}
	if panel[0].Score != 0 || panel[1].Score != 0 || !strings.Contains(strings.Join(panel[0].Notes, " "), "inconsistent assertions") {
		t.Fatalf("a panel run got the oracle's directive: %+v", panel)
	}
	h.runs = nil
	with, err := ExecuteOracle(context.Background(), fakeOracle{h}, p, ids, Options{Nonce: []byte("pinned"), Concurrency: 1})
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
