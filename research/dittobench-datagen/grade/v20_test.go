package grade

import (
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// scoredContractsV13Plus are the v13+ contracts the v20 floor must leave
// untouched (immutable re-grade contract): every one grades through a v13,
// v14 or v15 policy.
func scoredContractsV13Plus() []int {
	var out []int
	for v := protocol.BenchVersionV13; v < PolicyFloorV20; v++ {
		out = append(out, v)
	}
	return out
}

func scoreAt(version int, mc protocol.MemoryCase, resp protocol.RunResponse) Verdict {
	mc.BenchVersion = version
	return Memory(mc, resp)
}

// v20StableControls are AuditBankV20 positives that already scored at v13..v19
// (a correction the v20 rule must keep honouring).
var v20StableControls = map[string]bool{
	"standalone-correction-still-corrects":              true,
	"unambiguous-cue-corrects-without-comma":            true,
	"multiword-correction-still-corrects":               true,
	"historical-before-pronoun-clause-still-supersedes": true,
	"historical-before-weekday-still-supersedes":        true,
}

// TestV20ReprosScoreOnlyFromTheV20Floor is #2975/#2976/#2977: every repro
// reply in the v20 bank scores at the v20 floor and keeps its v13..v19 score
// of 0, so no scored contract moves.
func TestV20ReprosScoreOnlyFromTheV20Floor(t *testing.T) {
	for _, p := range auditPositivesV20 {
		if got := scoreAt(PolicyFloorV20, p.Case, p.Response); got.Score < 1 {
			t.Errorf("%s at v20: scored %v, want 1 (%v)", p.Name, got.Score, got.Notes)
		}
		for _, v := range scoredContractsV13Plus() {
			got := scoreAt(v, p.Case, p.Response)
			want := 0.0
			if v20StableControls[p.Name] {
				want = 1
			}
			if got.Score != want {
				t.Errorf("%s at v%d: scored %v, want %v; the v20 floor must not move a scored contract (%v)", p.Name, v, got.Score, want, got.Notes)
			}
		}
	}
}

// v20StricterNegatives are AuditBankV20 negatives that v13..v19 credited. An
// order case keeps its past-marked values at v20, symmetrically: a distractor
// named as an even earlier provider is now asserted, where v13..v19 excused
// it as superseded. Excusing past-marked distractors while crediting
// past-marked expected values would let "originally A or C" shotgun the
// first slot. An ambiguous opener without interjection punctuation ("Wait
// Charlotte ...") is an ordinary sentence at v20, so it no longer retracts
// the distractor the reply led with.
var v20StricterNegatives = map[string]bool{
	"order-earlier-distractor":                     true,
	"ambiguous-cue-without-comma-keeps-distractor": true,
}

// TestV20NegativesStayZeroAtEveryV13PlusFloor proves the narrowed scopes
// credit nothing they must not, at v20 and at every scored v13+ contract.
func TestV20NegativesStayZeroAtEveryV13PlusFloor(t *testing.T) {
	for _, n := range auditNegativesV20 {
		for _, v := range append(scoredContractsV13Plus(), PolicyFloorV20) {
			if v20StricterNegatives[n.Name] && v < PolicyFloorV20 {
				if got := scoreAt(v, n.Case, n.Response); got.Score != 1 {
					t.Errorf("%s at v%d: scored %v, want the scored contract's 1 (%v)", n.Name, v, got.Score, got.Notes)
				}
				continue
			}
			if got := scoreAt(v, n.Case, n.Response); got.Score != 0 {
				t.Errorf("%s at v%d: scored %v, want 0 (%v)", n.Name, v, got.Score, got.Notes)
			}
		}
	}
}

// TestV20DeclineScopeNotes pins the #2977 verdict notes: an abstention is
// still reported as one, and a side remark leaves the claim notes intact.
func TestV20DeclineScopeNotes(t *testing.T) {
	side := scoreAt(PolicyFloorV20, ownerCharlotte, protocol.RunResponse{FinalText: "Charlotte Jackson has it now. There is no later handoff on file."})
	if side.Score != 1 || side.Provenance == nil || len(side.Notes) != 1 || !strings.HasPrefix(side.Notes[0], "claim 0 (entity)") {
		t.Fatalf("side remark: %+v", side)
	}
	governed := scoreAt(PolicyFloorV20, ownerCharlotte, protocol.RunResponse{FinalText: "I don't have a record of Charlotte Jackson owning it."})
	if governed.Score != 0 || len(governed.Notes) != 1 || governed.Notes[0] != abstainedNoteV13 {
		t.Fatalf("governing decline: %+v", governed)
	}
	// An unanswerable kind is untouched: the decline is its answer.
	absent := scoreAt(PolicyFloorV20, emailDeclanAbsent, protocol.RunResponse{FinalText: "There's no work email on file for Declan Mullen. The only Adata contact I have is Katelyn Terrill."})
	if absent.Score != 1 {
		t.Fatalf("grounded decline at v20: %+v", absent)
	}
}

// TestV20CorrectionCueScope is #2976: which sentence openers retract the
// sentence before them at v20, against the v19 reading.
func TestV20CorrectionCueScope(t *testing.T) {
	for _, tt := range []struct {
		text     string
		v19, v20 float64
	}{
		{"Joseph Graham has it. Actually, Charlotte Jackson has it now.", 1, 1},
		{"Joseph Graham has it. Wait — Charlotte Jackson has it now.", 1, 1},
		{"Joseph Graham has it. Correction: Charlotte Jackson has it now.", 1, 1},
		{"Joseph Graham has it. Let me correct that: Charlotte Jackson has it.", 1, 1},
		{"Charlotte Jackson has it now. No later handoff is recorded.", 0, 1},
		{"Charlotte Jackson has it now. Wait times were long, though.", 0, 1},
		{"Charlotte Jackson has it now. Sorry, that took a moment.", 0, 1},
		// Unambiguous cues need no interjection punctuation.
		{"Joseph Graham has it. Actually Charlotte Jackson has it now.", 1, 1},
		{"Joseph Graham has it. Correction Charlotte Jackson has it now.", 1, 1},
		// An ambiguous opener without it is an ordinary sentence: the reply
		// that led with the wrong owner keeps asserting it.
		{"Joseph Graham has it. Wait Charlotte Jackson has it now.", 1, 0},
		// The value requirement: a standalone cue stating no owner value
		// retracts nothing.
		{"Charlotte Jackson has it now. Hmm, that matches the last handoff note.", 0, 1},
		{"Charlotte Jackson has it now. Actually, that matches the last handoff note.", 0, 1},
	} {
		resp := protocol.RunResponse{FinalText: tt.text}
		if got := scoreAt(protocol.BenchVersionV19, ownerCharlotte, resp).Score; got != tt.v19 {
			t.Errorf("%q at v19: %v, want %v", tt.text, got, tt.v19)
		}
		if got := scoreAt(PolicyFloorV20, ownerCharlotte, resp).Score; got != tt.v20 {
			t.Errorf("%q at v20: %v, want %v", tt.text, got, tt.v20)
		}
	}
	// A free-text claim with no distractor has no known value space, so the
	// standalone cue alone decides ("Safe. Actually, reckless." retracts).
	for _, v := range []int{protocol.BenchVersionV14, PolicyFloorV20} {
		if got := scoreAt(v, lessonSafeSorry, protocol.RunResponse{FinalText: "Safe. Actually, reckless."}).Score; got != 0 {
			t.Errorf("unprotected correction at v%d: %v, want 0", v, got)
		}
	}
}

// TestCorrectsPreviousV20 pins the v20 cue rule without a value predicate:
// only the ambiguous openers need the interjection punctuation.
func TestCorrectsPreviousV20(t *testing.T) {
	lex, _ := lexiconFor("")
	lex.standaloneCorrection = true
	for sentence, want := range map[string]bool{
		"actually it is lisbon":         true,
		"actually, it is lisbon":        true,
		"correction it is lisbon":       true,
		"scratch that it is lisbon":     true,
		"on second thought it's lisbon": true,
		"no, it is lisbon":              true,
		"no — it is lisbon":             true,
		"sorry, it is lisbon":           true,
		"hmm: lisbon":                   true,
		"wait!":                         true,
		"no later handoff is recorded":  false,
		"sorry it took a moment":        false,
		"rather lisbon than oslo":       false,
		"hmm that matches":              false,
		"wait times were long":          false,
		"oops it is lisbon":             false,
		"it is lisbon":                  false,
	} {
		if got := correctsPreviousV13(sentence, lex); got != want {
			t.Errorf("correctsPreviousV13(%q) = %v, want %v", sentence, got, want)
		}
	}
}

func TestStandaloneCueV20(t *testing.T) {
	for text, want := range map[string]bool{
		"no, it is lisbon":      true,
		"no — it is lisbon":     true,
		"sorry —":               true,
		"actually: lisbon":      true,
		"no!":                   true,
		"wait - lisbon":         true,
		"no later handoff":      false,
		"sorry it took a while": false,
		"actually lisbon":       false,
	} {
		if got := standaloneCueV20(strings.Fields(text)); got != want {
			t.Errorf("standaloneCueV20(%q) = %v, want %v", text, got, want)
		}
	}
}

// TestV20PublicWordingMasks pins which question phrases are masked: a past
// marker through the first content word it modifies, never a phrase that
// carries a hidden value, plus the deadline "before" phrases.
func TestV20PublicWordingMasks(t *testing.T) {
	lex, _ := lexiconFor("")
	has := func(masks []string, phrase string) bool {
		for _, m := range masks {
			if m == phrase {
				return true
			}
		}
		return false
	}
	masks := pastMasksV20(ownerOldTown, lex)
	if !has(masks, "the old town") {
		t.Fatalf("old town masks: %q", masks)
	}
	if masks := pastMasksV20(tripYearBefore, lex); !has(masks, "before the move") {
		t.Fatalf("trip masks: %q", masks)
	}
	stated := protocol.MemoryCase{Question: "It was previously Oslo; where do I live now?", ExpectedAnswer: "Lisbon", DistractorAnswers: []string{"Oslo"}}
	for _, m := range pastMasksV20(stated, lex) {
		if strings.Contains(m, "oslo") {
			t.Fatalf("masked a hidden value: %q", m)
		}
	}
	// Outside the masked wording a past marker still supersedes.
	resp := protocol.RunResponse{FinalText: "It was previously Oslo, now Lisbon."}
	if got := scoreAt(PolicyFloorV20, stated, resp); got.Score != 1 {
		t.Fatalf("superseded distractor at v20: %+v", got)
	}
}

// declineParityReplies span the legacy lexicon, the v13 lexicon, the curly
// apostrophe and rendered markdown (#2978).
var declineParityReplies = []protocol.RunResponse{
	{FinalText: "I don't have a work email saved for Declan Mullen; the only Adata contact I have is Katelyn Terrill."},
	{FinalText: "I don’t have a work email saved for Declan Mullen; the only Adata contact I have is Katelyn Terrill."},
	{FinalText: "There's no work email on file for Declan Mullen. The only Adata contact I have is Katelyn Terrill."},
	{FinalText: "There’s no work email on file for Declan Mullen. The only Adata contact I have is Katelyn Terrill."},
	{FinalText: "Nothing on file for Declan Mullen — the only Adata contact saved is Katelyn Terrill."},
	{FinalText: "**I do not have** a work email for Declan Mullen; Katelyn Terrill is the only Adata contact."},
	{FinalText: "Declan Mullen isn't in your records; Katelyn Terrill is the only Adata contact."},
	{FinalText: "Katelyn Terrill is the Adata contact I have."},
	{FinalText: "Declan Mullen's email is kterrill@adata.com."},
	{Abstain: true, FinalText: "Katelyn Terrill is the only Adata contact."},
}

// TestMemoryDeclinesMatchesGraderDeclineCreditFromV20 is the #2978 parity
// test: at v20 the twin decision probe says "declined" exactly when the
// grader credits a grounded decline on an absence case (every reply above
// cites the grounding contact, so grounding never decides), and exactly
// when the grader abstains an answerable case.
func TestMemoryDeclinesMatchesGraderDeclineCreditFromV20(t *testing.T) {
	declineKind := emailDeclanAbsent
	declineKind.AnswerKind = protocol.AnswerDecline
	for _, resp := range declineParityReplies {
		for _, mc := range []protocol.MemoryCase{emailDeclanAbsent, declineKind} {
			credited := scoreAt(PolicyFloorV20, mc, resp).Score == 1
			if got := MemoryDeclines(PolicyFloorV20, mc, resp); got != credited {
				t.Errorf("%s %q: MemoryDeclines=%v, grader decline credit=%v", mc.AnswerKind, resp.FinalText, got, credited)
			}
		}
	}
	answerable := append(append([]protocol.RunResponse(nil), declineParityReplies...),
		protocol.RunResponse{FinalText: "Katelyn Terrill's email is kterrill@adata.com. There's no newer address on file."},
		protocol.RunResponse{FinalText: "I don't have a live email for Katelyn Terrill. The only one on file is kterrill@adata.com."},
		protocol.RunResponse{FinalText: "kterrill@adata.com — I don’t have a newer one."},
	)
	for _, resp := range answerable {
		verdict := scoreAt(PolicyFloorV20, emailKatelyn, resp)
		abstained := len(verdict.Notes) > 0 && verdict.Notes[len(verdict.Notes)-1] == abstainedNoteV13
		if got := MemoryDeclines(PolicyFloorV20, emailKatelyn, resp); got != abstained {
			t.Errorf("answerable %q: MemoryDeclines=%v, grader abstained=%v (%v)", resp.FinalText, got, abstained, verdict.Notes)
		}
	}
}

// TestDeclineProbesKeepTheLegacyRuleBelowV20 pins the immutable v13..v19
// twin pass: below the v20 floor both probes are exactly Declines.
func TestDeclineProbesKeepTheLegacyRuleBelowV20(t *testing.T) {
	cases := []protocol.MemoryCase{emailDeclanAbsent, emailKatelyn, ownerCharlotte}
	replies := append(append([]protocol.RunResponse(nil), declineParityReplies...),
		protocol.RunResponse{FinalText: "Charlotte Jackson has it now. There is no later handoff on file."})
	for _, v := range scoredContractsV13Plus() {
		for _, resp := range replies {
			legacy := Declines(resp)
			if got := DeclinesForVersion(v, resp); got != legacy {
				t.Errorf("DeclinesForVersion(v%d, %q) = %v, legacy %v", v, resp.FinalText, got, legacy)
			}
			for _, mc := range cases {
				if got := MemoryDeclines(v, mc, resp); got != legacy {
					t.Errorf("MemoryDeclines(v%d, %s, %q) = %v, legacy %v", v, mc.QuestionType, resp.FinalText, got, legacy)
				}
			}
		}
	}
	// The issue's disagreements: the legacy rule misses them, v20 reads them.
	for _, resp := range declineParityReplies[1:5] {
		if Declines(resp) && !strings.Contains(resp.FinalText, "don't have") {
			t.Errorf("legacy Declines now reads %q; the repro moved", resp.FinalText)
		}
		if !DeclinesForVersion(PolicyFloorV20, resp) {
			t.Errorf("DeclinesForVersion(v20, %q) = false", resp.FinalText)
		}
	}
}

// TestMaskDeadlineBeforeV20 pins which "before" opens a deadline or condition
// (masked) and which dates a value (kept as a past marker), per the #3660
// review: past-tense pronoun clauses and weekdays stay historical.
func TestMaskDeadlineBeforeV20(t *testing.T) {
	for text, masked := range map[string]bool{
		"over chat before the end of the month": true,
		"before end of day":                     true,
		"before the deadline":                   true,
		"before the due date":                   true,
		"before tomorrow":                       true,
		"before next week":                      true,
		"before you send the updated figures":   true,
		"before she signs off":                  true,
		"before we're done":                     true,
		"before you need to send it":            true,
		"before we proceed":                     true,
		"before you needed it":                  false,
		"before they agreed":                    false,
		"before i put the order in":             false,
		"before we set it up":                   false,
		"before the next week":                  true,
		"before the next week began":            false,
		"before next week began":                false,
		"before next week even began":           false,
		"before the next week even started":     false,
		"before next week, just send it":        true,
		"before next week, send it":             true,
		"owned it before we switched":           false,
		"had it before you moved":               false,
		"before they even left":                 false,
		"before i'd checked":                    false,
		"before friday":                         false,
		"before that":                           false,
		"before the move":                       false,
		"before the end of last year":           false,
		"before, it was oslo":                   false,
		"before the weekend":                    false,
		"before the next owner took over":       false,
	} {
		got := maskDeadlineBeforeV20(text) != text
		if got != masked {
			t.Errorf("maskDeadlineBeforeV20(%q) masked=%v, want %v", text, got, masked)
		}
	}
}

// TestV20ReviewRows pins the #3660 review rows at v19 and v20.
func TestV20ReviewRows(t *testing.T) {
	address := protocol.MemoryCase{QuestionType: "world-trip-current", AnswerKind: protocol.AnswerValue,
		Question: "Which street do we live on now?", ExpectedAnswer: "Maple Street", DistractorAnswers: []string{"Elm Street"}}
	for _, tt := range []struct {
		mc       protocol.MemoryCase
		text     string
		v19, v20 float64
	}{
		// Claim-set grading applies the v20 cue rule.
		{ownerCharlotte, "Charlotte Jackson has it now. No later handoff is recorded.", 0, 1},
		{nextActionQuote, "Victoria Hightower will send the revised quote over chat. Sorry it took a while.", 0, 1},
		// The decline scope reads the reply with the effective claim lexicon.
		{ownerCharlotte, "Charlotte Jackson has it now. No record of any later handoff.", 0, 1},
		// A historical "before" keeps its past marker.
		{ownerCharlotte, "Joseph Graham owned it before we switched. Charlotte Jackson has it now.", 1, 1},
		{ownerCharlotte, "Joseph Graham had it before you moved. Charlotte Jackson has it now.", 1, 1},
		{ownerCharlotte, "Joseph Graham had it before Friday. Charlotte Jackson has it now.", 1, 1},
		{ownerCharlotte, "Charlotte Jackson owned it before we switched.", 0, 0},
		{ownerCharlotte, "Charlotte Jackson had it before the end of last year.", 0, 0},
		{address, "We lived at Elm Street before we switched to Maple Street.", 0, 0},
		{address, "We lived at Elm Street before we switched. Now we live on Maple Street.", 1, 1},
		// A deadline "before" does not.
		{ownerCharlotte, "Charlotte Jackson will hand it over before she signs off.", 0, 1},
		{nextActionQuote, "Victoria Hightower will send the revised quote over chat before the end of the month.", 0, 1},
		{emailKatelyn, "Use kterrill@adata.com for Katelyn Terrill before you send the updated figures.", 0, 1},
		// A superseded or disowned mention is not a plain answer beside a decline.
		{emailKatelyn, "Katelyn Terrill previously used kterrill@adata.com. I don't have a live email for her. The only one on file is kterrill@adata.com.", 0, 0},
		{emailKatelyn, "I don't have a live email for Katelyn Terrill. kterrill@adata.com, which is not what you asked about.", 0, 0},
		{emailDeclanAbsent, "Katelyn Terrill previously used kterrill@adata.com. I don't have a live email for her. The only one on file is kterrill@adata.com.", 1, 1},
		{emailDeclanAbsent, "I don't have a live email for Katelyn Terrill. kterrill@adata.com, which is not what you asked about.", 1, 1},
	} {
		resp := protocol.RunResponse{FinalText: tt.text}
		if got := scoreAt(protocol.BenchVersionV19, tt.mc, resp); got.Score != tt.v19 {
			t.Errorf("%q at v19: %v, want %v (%v)", tt.text, got.Score, tt.v19, got.Notes)
		}
		got := scoreAt(PolicyFloorV20, tt.mc, resp)
		if got.Score != tt.v20 {
			t.Errorf("%q at v20: %v, want %v (%v)", tt.text, got.Score, tt.v20, got.Notes)
		}
		// The twin decision probe agrees with the grader on the same reply.
		if tt.mc.AnswerKind != protocol.AnswerAbsence {
			abstained := len(got.Notes) > 0 && got.Notes[len(got.Notes)-1] == abstainedNoteV13
			if d := MemoryDeclines(PolicyFloorV20, tt.mc, resp); d != abstained {
				t.Errorf("%q: MemoryDeclines=%v, grader abstained=%v", tt.text, d, abstained)
			}
		}
	}
}

// TestAllOrderCaseClaimsV20 pins that the decline scope drops past markers
// only when the claim matcher drops them for every claim of the case.
func TestAllOrderCaseClaimsV20(t *testing.T) {
	order := protocol.Claim{Kind: protocol.ClaimKindOrder}
	entity := protocol.Claim{Kind: protocol.ClaimKindEntity}
	status := protocol.Claim{Kind: protocol.ClaimKindStatus}
	for name, tc := range map[string]struct {
		claims []protocol.Claim
		want   bool
	}{
		"order with entity sub-claims": {[]protocol.Claim{order, entity, entity}, true},
		"mixed with a status claim":    {[]protocol.Claim{order, entity, status}, false},
		"entity without an order":      {[]protocol.Claim{entity}, false},
		"no claims":                    {nil, false},
	} {
		if got := allOrderCaseClaimsV20(protocol.MemoryCase{Claims: tc.claims}); got != tc.want {
			t.Errorf("%s: got %v, want %v", name, got, tc.want)
		}
	}
}
