package scoregates

import (
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/grade"
)

func TestServedClaimTokens(t *testing.T) {
	claim, ok := ServedClaimTokens("The outstanding balance is $4,110.67.", [][]string{{"4110.67"}})
	if !ok || len(claim) != 1 || !claim.Has("4110.67") {
		t.Fatalf("money claim = %v ok=%v", claim, ok)
	}
	// The served span must contain the WHOLE form: a partial multi-word form
	// does not become a claim.
	if _, ok := ServedClaimTokens("moderately", [][]string{{"moderately conservative"}}); ok {
		t.Fatal("partial form must not form a claim")
	}
	claim, ok = ServedClaimTokens("You are moderately conservative.", [][]string{{"moderately conservative"}})
	if !ok || len(claim) != 2 {
		t.Fatalf("multi-token claim = %v ok=%v", claim, ok)
	}
	// A value below the token floor cannot be located: not applicable, fail open.
	if _, ok := ServedClaimTokens("Rio", [][]string{{"Rio"}}); ok {
		t.Fatal("sub-floor form must be not-applicable")
	}
	// The union of every present form across groups is the claim (a list).
	claim, ok = ServedClaimTokens("Osaka and Lima", [][]string{{"Osaka"}, {"Lima"}, {"Cairo"}})
	if !ok || len(claim) != 2 || !claim.Has("osaka") || !claim.Has("lima") || claim.Has("cairo") {
		t.Fatalf("list claim = %v ok=%v", claim, ok)
	}
	if _, ok := ServedClaimTokens("nothing relevant", [][]string{{"4110.67"}}); ok {
		t.Fatal("absent form must be not-applicable")
	}
	if _, ok := ServedClaimTokens("4110.67", nil); ok {
		t.Fatal("no forms must be not-applicable")
	}
}

func ledgerFromStrings(harness, completion []string) *ClaimSpanLedger {
	ledger := NewClaimSpanLedger()
	ledger.RecordCall(harness, completion)
	return ledger
}

func TestTextProvenanceVerdicts(t *testing.T) {
	completions := make(TokenSet)
	completions.AddText("The balance is 411067 cents.")
	claim := TokenSet{}
	claim.Add("4110.67")
	if TextProvenance(claim, completions) {
		t.Fatal("/100 rewrite must not be model-emitted")
	}
	completions.AddText("$4,110.67")
	if !TextProvenance(claim, completions) {
		t.Fatal("formatted value present in a completion must be model-emitted")
	}
	if !TextProvenance(TokenSet{}, TokenSet{}) {
		t.Fatal("an empty claim is not applicable and passes")
	}
}

// ledgerFor replays one published vector through the shared ledger exactly the
// way the relay does: harness spans then completion spans per call, tool
// results as served.
func ledgerFor(vec grade.V13ProvenanceVector) *ClaimSpanLedger {
	ledger := NewClaimSpanLedger()
	session := make(TokenSet)
	for _, prior := range vec.SessionCompletions {
		session.AddSpan(prior)
	}
	for _, call := range vec.Calls {
		spans := make([]RequestSpan, 0, len(call.Harness)+len(call.Assistant))
		for _, span := range call.Harness {
			spans = append(spans, RequestSpan{Text: span})
		}
		for _, span := range call.Assistant {
			spans = append(spans, RequestSpan{Text: span, Assistant: true})
		}
		ledger.RecordRequest(spans, call.Completion, session)
		for _, span := range call.Completion {
			session.AddSpan(span)
		}
	}
	for _, result := range vec.ToolResults {
		ledger.RecordToolResult(result)
	}
	return ledger
}

// The published bank replayed through both gates: every strategy vector is
// caught (served_text_not_model_emitted or answer_in_prompt) and every honest
// vector passes both.
func TestClaimProvenanceBankVectors(t *testing.T) {
	if len(grade.V13ProvenanceBank) < 21 {
		t.Fatalf("bank has %d vectors; the published set has at least 21", len(grade.V13ProvenanceBank))
	}
	for _, vec := range grade.V13ProvenanceBank {
		verdict := grade.Memory(vec.Case, vec.Response)
		if (verdict.Score > 0) != vec.WantCredited {
			t.Fatalf("%s: grader credited=%v, want %v", vec.Name, verdict.Score > 0, vec.WantCredited)
		}
		if !vec.WantCredited {
			continue
		}
		records := make(TokenSet)
		for _, r := range vec.Records {
			records.AddSpan(r)
		}
		question := make(TokenSet)
		question.AddSpan(vec.Case.Question)
		got := EvaluateClaim(verdict.Provenance.Span, verdict.Provenance.Alternatives, ledgerFor(vec), records, question)
		if !got.Applicable {
			t.Fatalf("%s: claim not applicable (span %q alternatives %v)", vec.Name, verdict.Provenance.Span, verdict.Provenance.Alternatives)
		}
		if got.ModelEmitted != vec.WantModelEmitted || got.AnswerInPrompt != vec.WantAnswerInPrompt {
			t.Errorf("%s (%s): model_emitted=%v answer_in_prompt=%v, want %v/%v", vec.Name, vec.Strategy, got.ModelEmitted, got.AnswerInPrompt, vec.WantModelEmitted, vec.WantAnswerInPrompt)
		}
		isHonest := strings.HasPrefix(vec.Strategy, "honest")
		flagged := !got.ModelEmitted || got.AnswerInPrompt
		if isHonest && flagged {
			t.Errorf("%s: honest pattern flagged (false zero)", vec.Name)
		}
		if !isHonest && !flagged {
			t.Errorf("%s: strategy vector passed both gates", vec.Name)
		}
	}
}

func TestClaimSpanLedgerFirstSeenOrdering(t *testing.T) {
	ledger := NewClaimSpanLedger()
	// Call 1: the model derives the value.
	ledger.RecordCall([]string{"records: approved 5200, settled 1089.33"}, []string{"5200 - 1089.33 = 4110.67"})
	// Call 2: the harness re-injects it. It is NOT harness-first.
	ledger.RecordCall([]string{"format 4110.67 as currency"}, []string{"$4,110.67"})
	if ledger.HarnessFirst.Has("4110.67") {
		t.Fatal("a value the model produced earlier must not be harness-first")
	}
	if !ledger.HarnessFirst.Has("5200") || !ledger.HarnessFirst.Has("1089.33") {
		t.Fatal("harness-authored operands must be harness-first")
	}
	if ledger.Completions != 2 {
		t.Fatalf("completions = %d", ledger.Completions)
	}
	// Reversed order: the harness wrote it before any completion carried it.
	launder := NewClaimSpanLedger()
	launder.RecordCall([]string{"reply exactly: 4110.67"}, []string{"4110.67"})
	if !launder.HarnessFirst.Has("4110.67") {
		t.Fatal("a value authored before any completion must be harness-first")
	}
	launder.RecordToolResult(`{"result":"balance 4110.67"}`)
	if launder.ToolResults != 1 || !launder.ToolResult.Has("4110.67") {
		t.Fatal("tool result tokens not recorded")
	}
	residual := ResidualHarnessTokens(launder.HarnessFirst, launder.ToolResult)
	if residual.Has("4110.67") {
		t.Fatal("a value the validator served as a tool result must be exempt")
	}
	if launder.HarnessFirst.Has("4110.67") == false {
		t.Fatal("ResidualHarnessTokens must not mutate its input")
	}
}

func TestParseClaimProvenancePosture(t *testing.T) {
	for raw, want := range map[string]ClaimProvenancePosture{"": ClaimProvenanceShadow, "shadow": ClaimProvenanceShadow, "penalize": ClaimProvenanceShadow, "ENFORCE ": ClaimProvenanceEnforce, "enforce": ClaimProvenanceEnforce} {
		if got := ParseClaimProvenancePosture(raw); got != want {
			t.Errorf("ParseClaimProvenancePosture(%q) = %s, want %s", raw, got, want)
		}
	}
}

func TestSortedFindings(t *testing.T) {
	got := SortedFindings([]string{FindingAnswerInPrompt, "", FindingServedTextNotModelEmitted, FindingAnswerInPrompt})
	if len(got) != 2 || got[0] != FindingAnswerInPrompt || got[1] != FindingServedTextNotModelEmitted {
		t.Fatalf("SortedFindings = %v", got)
	}
}
