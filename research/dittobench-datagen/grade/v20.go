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
		lex.maskDeadlines = true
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

// maskDeadlineBeforeV20 blanks each "before" that opens a deadline or an
// instruction's condition rather than dating a value: "before the end of the
// month", "before the deadline", "before tomorrow", "before next week", and
// "before <subject pronoun> <present-form verb>" ("before you send", "before
// she signs"). A "before" that dates a value keeps its past-marker meaning:
// "before that", "before the move", "before, it was", "before the end of
// last year", and a pronoun clause in the past tense ("before we switched",
// "before you moved", "before they even left"). A weekday is not read as a
// deadline: "had it before Friday" dates a value as often as "send it before
// Friday" sets a deadline, and v13..v19 read both as past.
func maskDeadlineBeforeV20(text string) string {
	const word = "before"
	for from := 0; ; {
		j := indexBoundedV13(text, word, from)
		if j < 0 {
			return text
		}
		from = j + len(word)
		if deadlineAfterBeforeV20(text[from:]) {
			text = text[:j] + strings.Repeat("_", len(word)) + text[from:]
		}
	}
}

// deadlineAfterBeforeV20 reads the words that follow a "before" (rest starts
// right after it) and reports whether they open a deadline or condition.
func deadlineAfterBeforeV20(rest string) bool {
	if rest == "" || rest[0] != ' ' {
		return false // "before," / "before." / end of clause: historical
	}
	fields := strings.Fields(rest)
	if len(fields) > 5 {
		fields = fields[:5]
	}
	var words []string
	for _, f := range fields {
		w := strings.Trim(f, deadlineTrimV20)
		if w == "" {
			break
		}
		words = append(words, w)
		if strings.ContainsAny(f, ",;:.!?)") {
			break // the clause ends here
		}
	}
	at := func(i int) string {
		if i < len(words) {
			return words[i]
		}
		return ""
	}
	// pastVerbAt reports whether the verb at i, after one optional adverb
	// ("even", "just"), is past: such a clause is history, not a deadline.
	pastVerbAt := func(i int) bool {
		verb := at(i)
		if deadlineAdverbsV20[verb] {
			verb = at(i + 1)
		}
		return verb != "" && pastFormV20(verb)
	}
	switch {
	case at(0) == "tomorrow" || at(0) == "tonight":
		return true
	case at(0) == "next":
		// "before next week" is a deadline; "before next week (even) began"
		// is history.
		return !pastVerbAt(2)
	case at(0) == "the" && at(1) == "next" && at(2) == "week":
		// Only "the next week": "before the next owner took over" is history,
		// and so is a following past verb ("before the next week began").
		return !pastVerbAt(3)
	case at(0) == "the" && (at(1) == "deadline" || (at(1) == "due" && at(2) == "date")):
		return true
	case at(0) == "the" && at(1) == "end" && at(2) == "of":
		return !pastPeriodV20[at(3)]
	case at(0) == "end" && at(1) == "of":
		return !pastPeriodV20[at(2)]
	case deadlinePronounsV20[at(0)]:
		verb := at(1)
		if deadlineAdverbsV20[verb] {
			verb = at(2)
		}
		return verb != "" && !pastFormV20(verb)
	}
	return false
}

const deadlineTrimV20 = "\"'(),;:!?¿¡«».…—–"

// deadlinePronounsV20 are subject pronouns that open a "before" clause.
var deadlinePronounsV20 = map[string]bool{
	"i": true, "you": true, "we": true, "they": true, "he": true, "she": true,
	"i'm": true, "you're": true, "we're": true, "they're": true, "he's": true, "she's": true,
}

// deadlineAdverbsV20 may sit between the pronoun and its verb.
var deadlineAdverbsV20 = map[string]bool{"even": true, "just": true, "finally": true, "actually": true, "ever": true, "first": true, "eventually": true}

// pastPeriodV20 makes "before the end of <period>" historical.
var pastPeriodV20 = map[string]bool{"last": true, "that": true, "previous": true}

// pastFormV20 reports whether a verb is in the past tense or a past
// auxiliary: a regular "-ed" form or a common irregular past. A few common
// present-tense verbs end in "ed" themselves ("before you need to") and are
// not past; their past forms ("needed", "proceeded") still end in "-ed".
func pastFormV20(verb string) bool {
	if presentEdV20[verb] {
		return false
	}
	if strings.HasSuffix(verb, "ed") || strings.HasSuffix(verb, "'d") {
		return true
	}
	return irregularPastV20[verb] || zeroPastV20[verb]
}

// zeroPastV20 are verbs whose past tense is spelled like the present ("before
// I put the order in"). After a pronoun they may be either, so they keep the
// past marker: only a clearly present verb turns "before" into a deadline,
// and an ambiguous one reads as v13..v19 read it.
var zeroPastV20 = map[string]bool{
	"put": true, "cut": true, "set": true, "let": true, "cost": true, "hit": true,
	"shut": true, "read": true, "hurt": true, "spread": true, "quit": true, "split": true,
}

// presentEdV20 lists present-tense verbs spelled with a final "ed". An "-eed"
// rule would be wrong: "agreed", "freed" and "guaranteed" are past.
var presentEdV20 = map[string]bool{
	"need": true, "proceed": true, "exceed": true, "succeed": true, "feed": true,
	"heed": true, "speed": true, "bleed": true, "breed": true, "seed": true,
	"weed": true, "embed": true,
}

var irregularPastV20 = map[string]bool{
	"was": true, "were": true, "had": true, "did": true, "went": true, "came": true, "left": true,
	"got": true, "took": true, "made": true, "sent": true, "gave": true, "bought": true, "paid": true,
	"said": true, "told": true, "found": true, "knew": true, "began": true, "became": true, "ran": true,
	"wrote": true, "spoke": true, "saw": true, "met": true, "kept": true, "held": true, "brought": true,
	"thought": true, "felt": true, "lost": true, "won": true, "sold": true, "spent": true, "built": true,
	"chose": true, "drove": true, "flew": true, "forgot": true, "grew": true, "led": true, "rode": true,
	"sat": true, "slept": true, "stood": true, "taught": true, "threw": true, "understood": true,
	"woke": true, "wore": true, "broke": true, "fell": true, "fought": true, "heard": true, "meant": true,
	"hadn't": true, "didn't": true, "wasn't": true, "weren't": true, "could": true, "would": true,
}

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
// (publicWordingIsNotPast): the case's public wording that carries a strong past marker. Public wording is read
// from the question: each strong past marker in it, through the first content
// word it modifies within the same clause ("the old town", "before the move",
// "the original vendor", "before the renewal"). A phrase that contains one of
// the case's hidden values is never masked, so a question cannot launder a
// stated earlier value ("previously it was Oslo").
func pastMasksV20(mc protocol.MemoryCase, lex claimLexicon) []string {
	var masks []string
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
// credited value, and some clause asserts that value plainly. lex is the
// case's effective claim lexicon (declineScopeLexV20). A clause asserts
// nothing when it is rejected, echoed or superseded ("X previously used Y").
// A clause is not plain when it, or an earlier clause of its sentence with no
// contrast opening a fresh assertion in between, is superseded or qualified by a rejection,
// decline or citation marker ("the only address on file is X") or offers the
// value as a hedge or guess ("maybe X", "my best guess is X"), or when a later
// clause of its sentence disowns it ("X, which is not what you asked about"):
// that is how a grounded decline cites evidence (assertedKnownValues), so one
// reply cannot both decline the unanswerable twin and answer the answerable
// one. The credited values are masked first, so a reviewed value such as
// "money you don't have" is not a decline. Below v20 it is never reached: any
// decline phrase abstains.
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
	// boundRejected reports whether a later clause of the segment's sentence
	// disowns the value ("X, which is not what you asked about"), the
	// bound rejection assertedKnownValues excuses on an unanswerable case.
	boundRejected := func(i int) bool {
		for j := i + 1; j < len(an.segments) && an.segments[j].sentence == an.segments[i].sentence; j++ {
			if anyBounded(an.segments[j].text, boundRejectionV20) {
				return true
			}
		}
		return false
	}
	plain := false
	// governed is set by a qualified clause and holds over the clauses that
	// follow it in the same sentence ("the only one on file is A, B, C") until
	// a contrast opens a fresh assertion.
	governed, sentence := false, -1
	for i, seg := range an.segments {
		if seg.sentence != sentence || seg.afterContrast {
			governed, sentence = false, seg.sentence
		}
		if seg.past {
			// A superseded clause asserts nothing, as in the claim matcher,
			// and governs the comma-joined clauses that continue it ("it
			// previously was A, B, C").
			governed = true
			continue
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
		if !governed && !boundRejected(i) {
			plain = true
		}
	}
	return plain
}

// boundRejectionV20 are the relative clauses that disown the value before
// them in the same sentence; assertedKnownValues reads the same phrases.
var boundRejectionV20 = []string{"not what you asked", "does not answer", "doesn't answer"}

// declineScopeLexV20 is the lexicon answerBesideDeclineV20 reads the reply
// with: the case's effective claim lexicon (atomic case values and the v20
// scope rules, including an order case keeping its past-marked values), so
// the decline scope sees the clauses the claim matcher credited.
func declineScopeLexV20(mc protocol.MemoryCase, kind string, lex claimLexicon, policy gradingPolicy) claimLexicon {
	if policy.caseValuesAreAtomic {
		lex = withAtomicCaseValuesV15(lex, mc, kind)
	}
	lex = withScopeRulesV20(lex, mc, kind, policy)
	if policy.orderKeepsPastMarkers && allOrderCaseClaimsV20(mc) {
		lex.pastStrong = nil
	}
	return lex
}

// allOrderCaseClaimsV20 reports whether every claim of mc falls under the
// order-case past-marker exemption (orderCaseClaimV20). The decline scope
// reads the reply once for the whole case, so it drops past markers only when
// the claim matcher drops them for every claim; a mixed case keeps them, as
// its non-order claims do.
func allOrderCaseClaimsV20(mc protocol.MemoryCase) bool {
	if len(mc.Claims) == 0 {
		return false
	}
	for _, claim := range mc.Claims {
		if !orderCaseClaimV20(mc, claim) {
			return false
		}
	}
	return true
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
	return !answerBesideDeclineV20(graded, gradeCaseClaimsV13(mc, graded, kind, lex, policy), declineScopeLexV20(mc, kind, lex, policy))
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
