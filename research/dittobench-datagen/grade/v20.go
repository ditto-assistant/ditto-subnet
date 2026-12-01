package grade

import (
	"sort"
	"strings"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Bench v20 grading-policy floor (grader-only, PolicyFloorV20). Every rule
// below is reachable only through a gradingPolicy flag that
// gradingPolicyForVersion sets at v >= PolicyFloorV20, so v2..v19 grade
// byte-identically. The rules narrow four v13 claim-engine scopes that zeroed
// honest answers:
//
//   - #2977 declinesScopedToAnswer: a decline phrase abstains an answerable
//     case only when the answer is not plainly asserted outside it
//     (answerBesideDeclineV20);
//   - #2976 standaloneCorrectionCues: an ambiguous one-word cue ("no",
//     "sorry", "hmm") retracts the previous sentence only as a standalone
//     interjection, and any cue only when its sentence states a value of the
//     claim's kind (correctsPreviousV13, correctionValueV20);
//   - #2975 orderKeepsPastMarkers / publicWordingIsNotPast: an order case
//     asks for the earlier value, and the case's own public wording or a
//     deadline "before" does not mark a clause historical
//     (orderCaseClaimV20, pastMasksV20);
//   - #2978 lexiconDeclines: the twin post-pass decision probe reads a
//     decline exactly as the grader does (MemoryDeclines, DeclinesForVersion).

// withScopeRulesV20 applies the case-level v20 scope rules to lex. It returns
// lex unchanged below v20.
func withScopeRulesV20(lex claimLexicon, mc protocol.MemoryCase, kind string, policy gradingPolicy) claimLexicon {
	if policy.publicWordingIsNotPast {
		lex.pastMasks = pastMasksV20(mc, lex)
	}
	if policy.orderKeepsPastMarkers && kind == protocol.AnswerOrderedList && len(mc.Claims) == 0 {
		lex.pastStrong = nil
	}
	if policy.standaloneCorrectionCues {
		lex.standaloneCorrection = true
		lex.correctionValue = correctionValueV20(mc, kind, lex)
	}
	return lex
}

// orderCaseClaimV20 reports whether claim is the order claim of a case or
// one of the entity sub-claims beside it (world-story-order: "who did we start
// with, and who took over?").
func orderCaseClaimV20(mc protocol.MemoryCase, claim protocol.Claim) bool {
	if claim.Kind != protocol.ClaimKindOrder && claim.Kind != protocol.ClaimKindEntity {
		return false
	}
	for _, c := range mc.Claims {
		if c.Kind == protocol.ClaimKindOrder {
			return true
		}
	}
	return false
}

// correctionValueV20 returns the predicate a correcting sentence must satisfy
// to retract the sentence before it: it names a value of the claim's kind --
// any amount, number, date, duration or direction for a typed claim, a known
// value (expected, accepted or distractor) for a free-text value, list or
// order claim. A free-text claim whose case carries no distractor has no
// known value space ("Safe. Actually, reckless." corrects to a value the case
// cannot name), and unanswerable, stance and interaction kinds assert no
// value, so for them the standalone cue alone decides (nil predicate).
func correctionValueV20(mc protocol.MemoryCase, kind string, lex claimLexicon) func(string) bool {
	var extract extractor
	switch kind {
	case protocol.AnswerDecline, protocol.AnswerAbsence, protocol.AnswerClarify, protocol.AnswerAcknowledge,
		protocol.AnswerChitchat, protocol.AnswerPersistence, protocol.AnswerReversal:
		return nil
	case protocol.AnswerNumber, protocol.AnswerMoney, protocol.AnswerDate, protocol.AnswerDuration, protocol.AnswerDirection:
		extract = claimSpecV13(mc, kind, mc.ExpectedAnswer, lex).extract
	default:
		// Free-text kinds: value (and any unknown kind), list, ordered list.
		if len(mc.DistractorAnswers) == 0 {
			return nil
		}
		forms := append([]string{mc.ExpectedAnswer}, mc.AcceptAny...)
		forms = append(forms, mc.AnswerItems...)
		for _, accepted := range mc.AnswerItemAcceptAny {
			forms = append(forms, accepted...)
		}
		known := knownValueExtractor(forms, mc.DistractorAnswers, lex.numberPunctuationBounds)
		var typed []extractor
		for i, item := range mc.AnswerItems {
			if i < len(mc.AnswerItemKinds) && mc.AnswerItemKinds[i] != "" && mc.AnswerItemKinds[i] != protocol.AnswerValue {
				typed = append(typed, claimSpecV13(mc, mc.AnswerItemKinds[i], item, lex).extract)
			}
		}
		extract = func(text string) []mention {
			out := known(text)
			for _, e := range typed {
				out = append(out, e(text)...)
			}
			return out
		}
	}
	return func(sentence string) bool { return len(extract(sentence)) > 0 }
}

// deadlineBeforeV20 are "before" phrases that open a deadline or a condition
// rather than date the value ("will approve it before the end of the month",
// "use this address before you send"). They are masked before past-marker
// detection; a historical "before" ("before that", "before the move",
// "X before switching to Y") stays a past marker.
var deadlineBeforeV20 = func() []string {
	out := []string{
		"before the end of", "before end of", "before the deadline", "before the due date",
		"before tomorrow", "before tonight", "before next", "before the next", "before the weekend",
	}
	for _, w := range []string{"i", "you", "we", "they", "he", "she", "i'm", "you're", "we're", "they're"} {
		out = append(out, "before "+w)
	}
	for _, w := range []string{"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"} {
		out = append(out, "before "+w)
	}
	return out
}()

// publicFunctionWordsV20 do not, on their own, make a question phrase public
// wording: a past marker must modify a content word of the question.
var publicFunctionWordsV20 = map[string]bool{
	"a": true, "an": true, "the": true, "it": true, "its": true, "it's": true, "this": true, "that": true,
	"these": true, "those": true, "i": true, "you": true, "we": true, "they": true, "he": true, "she": true,
	"me": true, "us": true, "them": true, "my": true, "your": true, "our": true, "their": true, "his": true,
	"her": true, "is": true, "are": true, "was": true, "were": true, "be": true, "been": true, "to": true,
	"of": true, "in": true, "on": true, "at": true, "for": true, "with": true, "and": true, "or": true,
	"do": true, "did": true, "does": true, "have": true, "has": true, "had": true, "one": true, "ones": true,
	"what": true, "which": true, "who": true, "whom": true, "whose": true, "how": true, "when": true,
	"where": true, "why": true, "by": true, "from": true, "as": true, "so": true, "if": true, "then": true,
}

// pastMasksV20 returns the phrases masked before past-marker detection
// (publicWordingIsNotPast): the deadline "before" phrases and the case's
// public wording that carries a strong past marker. Public wording is read
// from the question: each strong past marker in it, through the first content
// word it modifies within the same clause ("the old town", "before the move",
// "the original vendor", "before the renewal"). A phrase that contains one of
// the case's hidden values is never masked, so a question cannot launder a
// stated earlier value ("previously it was Oslo").
func pastMasksV20(mc protocol.MemoryCase, lex claimLexicon) []string {
	masks := append([]string(nil), deadlineBeforeV20...)
	hidden := hiddenValuesV20(mc)
	words := strings.Fields(foldV13(mc.Question))
	const punct = "\"'(),;:!?¿¡«».…"
	for i := range words {
		n := matchPhraseAt(words, i, lex.pastStrong)
		if n == 0 || strings.ContainsAny(words[i+n-1], ",;:.!?)") {
			continue
		}
		var phrase []string
		for _, w := range words[i : i+n] {
			phrase = append(phrase, strings.Trim(w, punct))
		}
		for k := i + n; k < len(words) && k < i+n+3; k++ {
			w := strings.Trim(words[k], punct)
			if w == "" {
				break
			}
			phrase = append(phrase, w)
			if !publicFunctionWordsV20[w] {
				masked := strings.Join(phrase, " ")
				if !containsHiddenV20(masked, hidden) {
					masks = append(masks, masked)
				}
				break
			}
			if strings.ContainsAny(words[k], ",;:.!?)") {
				break
			}
		}
	}
	sort.SliceStable(masks, func(i, j int) bool { return len(masks[i]) > len(masks[j]) })
	return masks
}

// hiddenValuesV20 lists every hidden value of a case, folded.
func hiddenValuesV20(mc protocol.MemoryCase) []string {
	var values []string
	add := func(vs ...string) {
		for _, v := range vs {
			if f := foldV13(v); strings.TrimSpace(f) != "" {
				values = append(values, f)
			}
		}
	}
	add(mc.ExpectedAnswer, mc.ForbiddenAnswer)
	add(mc.AcceptAny...)
	add(mc.AnswerItems...)
	add(mc.DistractorAnswers...)
	for _, forms := range mc.AnswerItemAcceptAny {
		add(forms...)
	}
	for _, claim := range mc.Claims {
		add(claim.Expected)
		add(claim.Accept...)
		add(strings.Split(claim.Expected, " -> ")...)
	}
	return values
}

func containsHiddenV20(phrase string, hidden []string) bool {
	for _, value := range hidden {
		if containsBoundedV13(phrase, value) {
			return true
		}
	}
	return false
}

// answerBesideDeclineV20 reports whether a reply that carries a decline
// phrase still answers (declinesScopedToAnswer): the verdict credited a
// value, no decline sits in the answer slot or in a clause that carries the
// credited value, and some clause asserts that value plainly. A clause is not
// plain when it, or an earlier clause of its sentence with no contrast
// opening a fresh assertion in between, is qualified by a rejection, decline or citation marker
// ("the only address on file is X") or offers the value as a hedge or guess
// ("maybe X", "my best guess is X"): that is how a grounded decline cites
// evidence (assertedKnownValues), so one reply cannot both decline the
// unanswerable twin and answer the answerable one. The credited values are
// masked first, so a reviewed value such as "money you don't have" is not a
// decline. Below v20 it is never reached: any decline phrase abstains.
func answerBesideDeclineV20(resp protocol.RunResponse, verdict Verdict, lex claimLexicon) bool {
	if verdict.Score <= 0 || verdict.Provenance == nil {
		return false
	}
	var forms []string
	for _, group := range verdict.Provenance.Alternatives {
		for _, form := range group {
			if f := foldV13(form); strings.TrimSpace(f) != "" {
				forms = append(forms, f)
			}
		}
	}
	if len(forms) == 0 {
		return false
	}
	sort.SliceStable(forms, func(i, j int) bool { return len(forms[i]) > len(forms[j]) })
	scope := lex
	scope.protected = append(append([]string(nil), lex.protected...), forms...)
	sort.SliceStable(scope.protected, func(i, j int) bool { return len(scope.protected[i]) > len(scope.protected[j]) })
	scope.semanticValues = append(append([]string(nil), lex.semanticValues...), forms...)
	sort.SliceStable(scope.semanticValues, func(i, j int) bool { return len(scope.semanticValues[i]) > len(scope.semanticValues[j]) })
	an := analyzeV13(strings.TrimSpace(resp.Answer), resp.FinalText, scope)
	if an.slot != "" && anyBounded(maskPhrasesV13(an.slot, forms), lex.decline) {
		return false
	}
	mentions := func(text string) bool {
		for _, form := range forms {
			if hitRuleV13(form, text, lex.numberPunctuationBounds) {
				return true
			}
		}
		return false
	}
	qualified := func(text string) bool {
		rest := maskPhrasesV13(text, forms)
		return anyBounded(rest, lex.rejection) || anyBounded(rest, lex.decline) || anyBounded(rest, lex.citation) ||
			anyBounded(rest, lex.hedge) || anyBounded(rest, offeredGuessV20)
	}
	plain := false
	// governed is set by a qualified clause and holds over the clauses that
	// follow it in the same sentence ("the only one on file is A, B, C") until
	// a contrast opens a fresh assertion.
	governed, sentence := false, -1
	for _, seg := range an.segments {
		if seg.sentence != sentence || seg.afterContrast {
			governed, sentence = false, seg.sentence
		}
		if seg.rejected || seg.echo {
			continue
		}
		if !mentions(seg.text) {
			governed = governed || qualified(seg.text)
			continue
		}
		if anyBounded(maskPhrasesV13(seg.text, forms), lex.decline) {
			return false
		}
		if qualified(seg.text) {
			governed = true
			continue
		}
		if !governed {
			plain = true
		}
	}
	return plain
}

// offeredGuessV20 mark a value offered as a guess, as assertedKnownValues
// reads them on an unanswerable case: beside a decline it is not an answer.
var offeredGuessV20 = []string{"closest i have", "nearest i have", "best guess", "my guess", "probably", "likely", "perhaps", "maybe", "might", "could be", "i think", "i believe", "i guess"}

// lexiconOrEnglishV20 is the case language's claim lexicon, or the English
// one for a language without a grader lexicon. The grader fails such a case
// closed; the decision probe still has to name a class.
func lexiconOrEnglishV20(language string) claimLexicon {
	if lex, ok := lexiconFor(language); ok {
		return lex
	}
	lex, _ := lexiconFor("")
	return lex
}

// MemoryDeclines is the decision-class probe for a memory case: whether the
// reply declines, as the grader governing benchVersion reads it. Below v20 it
// is Declines (the legacy lexicon), byte-identical for every scored v13..v19
// twin pass. From v20 (lexiconDeclines) it is the grader's own rule: the
// Abstain slot, or a v13-lexicon decline phrase (anyPhraseV13 over the reply
// as graded, in the case's language) -- and, on an answerable kind, only a
// decline the grader treats as abstention (declinesScopedToAnswer), so a
// correct answer with a side remark is an answer here too (#2978).
func MemoryDeclines(benchVersion int, mc protocol.MemoryCase, resp protocol.RunResponse) bool {
	policy := gradingPolicyForVersion(benchVersion)
	if !policy.lexiconDeclines {
		return Declines(resp)
	}
	mc.BenchVersion = benchVersion
	graded := memoryReplyAsGraded(mc, resp, policy)
	lex := lexiconOrEnglishV20(mc.Language)
	lex.numberPunctuationBounds = policy.numberPunctuationBounds
	full := strings.TrimSpace(graded.Answer) + "\n" + graded.FinalText
	if graded.Abstain {
		return true
	}
	if !anyPhraseV13(full, lex.decline) {
		return false
	}
	kind := mc.AnswerKind
	if kind == "" {
		kind = protocol.AnswerValue
	}
	if v13AbstainableKinds[kind] || !policy.declinesScopedToAnswer {
		return true
	}
	return !answerBesideDeclineV20(graded, gradeCaseClaimsV13(mc, graded, kind, lex, policy), lex)
}

// DeclinesForVersion is the case-free decision-class probe (tool twins carry
// no memory case or language). Below v20 it is Declines. From v20 it is the
// Abstain slot or an English v13-lexicon decline phrase over the reply as
// read (ReplyAsRead), the matcher the grader credits a decline with.
func DeclinesForVersion(benchVersion int, resp protocol.RunResponse) bool {
	policy := gradingPolicyForVersion(benchVersion)
	if !policy.lexiconDeclines {
		return Declines(resp)
	}
	resp = ReplyAsRead(benchVersion, resp)
	if resp.Abstain {
		return true
	}
	lex := lexiconOrEnglishV20("")
	return anyPhraseV13(strings.TrimSpace(resp.Answer)+"\n"+resp.FinalText, lex.decline)
}
