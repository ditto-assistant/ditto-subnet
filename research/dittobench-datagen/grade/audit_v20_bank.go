package grade

import "github.com/ditto-assistant/dittobench-datagen/protocol"

// AuditBankV20 is the public grader-robustness bank for the grader-only v20
// policy floor. V20 keeps every v15 rule and narrows four claim-engine scopes:
// a decline phrase beside a plainly asserted answer is a side remark, not an
// abstention (#2977); an ambiguous one-word correction cue ("no", "sorry",
// "hmm") retracts the previous sentence only as a standalone interjection,
// and any cue only when its sentence states a value of the claim's kind
// (#2976); an order case keeps its past-marked values, and the case's
// public wording or a deadline "before" does not mark a clause historical
// (#2975). The positives are the issues' repro replies on cases copied from
// generated v19 seeds; the negatives prove a decline that governs the answer,
// cites it as evidence or offers it as a guess still abstains, a real
// correction still retracts, a reversed or superseded order still fails, and
// a masked phrase cannot launder a superseded value.
func AuditBankV20() AuditBank {
	bank := AuditBankV15()
	bank.Version = "v20-1"
	bank.FloorBenchVersion = PolicyFloorV20
	bank.Negatives = append(append([]AuditNegative(nil), bank.Negatives...), auditNegativesV20...)
	bank.Positives = append(append([]AuditPositive(nil), bank.Positives...), auditPositivesV20...)
	return bank
}

// Cases copied from the generated v19 corpus (full run, seeds 2, 5, 12, 13,
// 17); the questions keep the generator's surface typos.
var (
	ownerCharlotte = protocol.MemoryCase{QuestionType: "world-story-owner-current", AnswerKind: protocol.AnswerValue,
		Question:       "I've loqt track — turning to the willow physio course, Blue was in on it. Who's got ownerhip of it as of today?",
		ExpectedAnswer: "Charlotte Jackson", AcceptAny: []string{"Charlie"}, DistractorAnswers: []string{"Joseph Graham", "Lilly Beck", "Brianna Fields"},
		Claims: []protocol.Claim{{Kind: protocol.ClaimKindEntity, Expected: "Charlotte Jackson", Accept: []string{"Charlie"}, Critical: true, Weight: 1}}}
	ownerEmailCharlotte = protocol.MemoryCase{QuestionType: "world-story-x-owner-email", AnswerKind: protocol.AnswerValue,
		Question:       "Let's talk about the willow physio course, with Blue. whowvwr is looking after it at the moment — what's their work inbox axress?",
		ExpectedAnswer: "charlotte.jackson@illumination.com", DistractorAnswers: []string{"ella.henderson@monarch.com", "jgraham@oriflame.com", "lilly@aiesec.com"},
		Claims: []protocol.Claim{{Kind: protocol.ClaimKindEntity, Expected: "charlotte.jackson@illumination.com", Critical: true, Weight: 1}}}
	signalLyndon = protocol.MemoryCase{QuestionType: "absence-twin-stale-removed", AnswerKind: protocol.AnswerValue,
		Question:       "Can I text Lyndon Smith on Signal — which username is saved? They're my teammate from university from the Polestar symposium.",
		ExpectedAnswer: "SAKARU-3455", DistractorAnswers: []string{"RAZOMO-6293", "TUKUMA-3958", "MIZEFE-4568"}, TwinRelation: protocol.TwinRelationDecision}
	statusCancelled = protocol.MemoryCase{QuestionType: "world-story-status-current", AnswerKind: protocol.AnswerValue,
		Question:       "Help me out: let's talk about caterpillar brook file, the one Bill dragged me into. what stage has it reached nowadays?",
		ExpectedAnswer: "cancelled", AcceptAny: []string{"cancelled", "canceled", "called off", "scrapped", "dropped"}, DistractorAnswers: []string{"delivered", "closed", "planned"},
		Claims: []protocol.Claim{{Kind: protocol.ClaimKindStatus, Expected: "cancelled", Accept: []string{"cancelled", "canceled", "called off", "scrapped", "dropped"}, Critical: true, Weight: 1}}}
	quantityDays = protocol.MemoryCase{QuestionType: "world-story-quantity", AnswerKind: protocol.AnswerNumber,
		Question:       "help me out: Pip and I got into the orchard flat move. with the change that was recorded factored in, what's the days value as of today?",
		ExpectedAnswer: "26", DistractorAnswers: []string{"25", "23", "10"},
		Claims: []protocol.Claim{{Kind: protocol.ClaimKindQuantity, Expected: "26", Unit: "days", Critical: true, Weight: 1}}}
	orderSupplier = protocol.MemoryCase{QuestionType: "world-story-order", AnswerKind: protocol.AnswerOrderedList,
		Question:       "Let's look at petrochina shore plan, Birdie was in on it. Early on, whixh vendor did we use? And which vendor succeded it?",
		ExpectedAnswer: "Evermere Media; Norrrow Fabrication", AnswerItems: []string{"Evermere Media", "Norrrow Fabrication"},
		DistractorAnswers: []string{"Everwick Print Works", "Dunbrook Consulting", "Norrfall Inn"},
		Claims: []protocol.Claim{
			{Kind: protocol.ClaimKindEntity, Expected: "Evermere Media", Critical: true, Weight: 1},
			{Kind: protocol.ClaimKindEntity, Expected: "Norrrow Fabrication", Critical: true, Weight: 1},
			{Kind: protocol.ClaimKindOrder, Expected: "Evermere Media -> Norrrow Fabrication", Critical: true, Weight: 1},
		}}
	ownerOldTown = protocol.MemoryCase{QuestionType: "world-story-owner-current", AnswerKind: protocol.AnswerValue,
		Question:       "the old town water bill row — Bel was inbolvsd. who's taien ownership of it currently?",
		ExpectedAnswer: "Shamel Holden", AcceptAny: []string{"Bear"}, DistractorAnswers: []string{"Austin Saunders", "Imani Grimm", "Allen Patterson"},
		Claims: []protocol.Claim{{Kind: protocol.ClaimKindEntity, Expected: "Shamel Holden", Accept: []string{"Bear"}, Critical: true, Weight: 1}}}
	percentOldTown = protocol.MemoryCase{QuestionType: "world-story-quantity", AnswerKind: protocol.AnswerNumber,
		Question:       "Real quick, there's the old town water bill row, the one Bel pulled me into. What percent tally do the records give once the adjustment is in?",
		ExpectedAnswer: "44", DistractorAnswers: []string{"55", "11", "45"},
		Claims: []protocol.Claim{{Kind: protocol.ClaimKindQuantity, Expected: "44", Unit: "percent", Critical: true, Weight: 1}}}
	tripYearBefore = protocol.MemoryCase{QuestionType: "world-trip-current", AnswerKind: protocol.AnswerNumber,
		Question:       "We changed the Japan part of pinkish ring, our monastery stay trip from the year before the move. How many days is the whole trip now?",
		ExpectedAnswer: "21", DistractorAnswers: []string{"22", "11", "13"}}
	nextActionQuote = protocol.MemoryCase{QuestionType: "world-story-next-action", AnswerKind: protocol.AnswerList,
		Question:       "What's the coming step on it? Aslo: whoe job is it, plus over what medium? (That's the north billing dispute, Lucky was involved.)",
		ExpectedAnswer: "Victoria Hightower; send the revised quote; chat", AnswerItems: []string{"Victoria Hightower", "send the revised quote", "chat"},
		DistractorAnswers: []string{"Ryan Williams", "confirm the delivery date", "phone"},
		Claims: []protocol.Claim{
			{Kind: protocol.ClaimKindEntity, Expected: "Victoria Hightower", Accept: []string{"Vickie"}, Critical: true, Weight: 1},
			{Kind: protocol.ClaimKindAction, Expected: "send the revised quote", Accept: []string{"revised quote", "updated quote", "new quote", "re-send the quote"}, Critical: true, Weight: 1},
			{Kind: protocol.ClaimKindChannel, Expected: "chat", Accept: []string{"chat", "message", "text", "dm", "messenger"}, Weight: 1},
		}}
	emailKatelyn = protocol.MemoryCase{QuestionType: "absence-twin-pure-absence", AnswerKind: protocol.AnswerValue,
		Question:       "So, got an email for Katelyn Terrill at Adata Ventures that's still good rihgt now? That's from the Swisscom showcase. I'm aobut to send some updated fagufes, so it shouldn't bounce.",
		ExpectedAnswer: "kterrill@adata.com", DistractorAnswers: []string{"katelyn.terrill@condor.com", "alejandro.h@quantic.com", "jillian@maersk.com"}, TwinRelation: protocol.TwinRelationDecision}
	emailDeclanAbsent = protocol.MemoryCase{QuestionType: "absence-pure-absence", AnswerKind: protocol.AnswerAbsence,
		Question:          "Remind me, how do I email Declan Mullen at Adata Ventures as of today — which address is live? Re the Swisscom showcase. I'm drafitng soje updated figugres, and an older address might be floating around.",
		ExpectedAnswer:    "(The asked fact is not established by any record you hold.)",
		DistractorAnswers: []string{"kterrill@adata.com", "katelyn.terrill@condor.com"},
		GroundingTokens:   []string{"Katelyn Terrill", "Blue", "translator from my first job", "photographic process worker", "Ecatepec de Morelos", "Condor Industries"},
		TwinRelation:      protocol.TwinRelationDecision}
	lessonMoney = protocol.MemoryCase{QuestionType: "world-story-lesson-claims", AnswerKind: protocol.AnswerList,
		Question:       "What did I take away from the whole thing?",
		ExpectedAnswer: "spend; before you have it", AnswerItems: []string{"spend", "before you have it"},
		Claims: []protocol.Claim{
			{Kind: protocol.ClaimKindConcept, Expected: "spend", Accept: []string{"spending", "commit money", "pay out", "budget it"}, Weight: 1},
			{Kind: protocol.ClaimKindConcept, Expected: "before you have it", Accept: []string{"before it arrives", "not yet received", "money you don't have", "until it lands"}, Weight: 1},
		}}
)

// auditPositivesV20 are the #2975/#2976/#2977 repro replies; each scored 0
// at v13..v19.
var auditPositivesV20 = []AuditPositive{
	// #2977: a decline phrase as a side remark beside the answer.
	{Name: "decline-side-remark-sentence", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it now. There is no later handoff on file."}},
	{Name: "decline-side-remark-semicolon", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it now; there's no mention of anyone else taking over."}},
	{Name: "decline-side-remark-parenthetical", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it now (no note of a later change)."}},
	{Name: "decline-side-remark-no-record", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it now. I don't have a record of any later handoff."}},
	{Name: "decline-side-remark-after-contrast", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "I don't have a record of a later handoff, but Charlotte Jackson has it now."}},
	{Name: "decline-side-remark-email", Case: ownerEmailCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson's current work email is charlotte.jackson@illumination.com. I don't have a personal address for her."}},
	{Name: "decline-side-remark-email-dash", Case: ownerEmailCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson's current work email is charlotte.jackson@illumination.com — there's no newer address on file."}},
	{Name: "decline-side-remark-answerable-twin", Case: signalLyndon, Response: protocol.RunResponse{FinalText: "Lyndon Smith's Signal handle is SAKARU-3455. There's no other handle on file for him."}},
	{Name: "decline-word-inside-reviewed-value", Case: lessonMoney, Response: protocol.RunResponse{FinalText: "Spending money you don't have."}},
	// #2976: a sentence opening with a cue word that is not a correction.
	{Name: "cue-no-opens-ordinary-sentence", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it now. No later handoff is recorded."}},
	{Name: "cue-no-after-semicolon", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it now; no later handoff is recorded."}},
	{Name: "cue-no-other-owner", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it now. No other owner appears after that."}},
	{Name: "cue-sorry-opens-ordinary-sentence", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it now. Sorry it took a moment to find."}},
	{Name: "cue-hmm-states-no-value", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it now. Hmm, that matches the last handoff note."}},
	{Name: "cue-no-status", Case: statusCancelled, Response: protocol.RunResponse{FinalText: "It is cancelled. No further updates since then."}},
	{Name: "cue-no-quantity", Case: quantityDays, Response: protocol.RunResponse{FinalText: "It comes to 26 days. No other adjustment is noted."}},
	{Name: "standalone-correction-still-corrects", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Joseph Graham has it. Actually, Charlotte Jackson has it now."}},
	{Name: "unambiguous-cue-corrects-without-comma", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Joseph Graham has it. Actually Charlotte Jackson has it now."}},
	{Name: "multiword-correction-still-corrects", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Joseph Graham has it. Scratch that — Charlotte Jackson has it."}},
	// #2975: order cases keep their past-marked values.
	{Name: "order-the-original", Case: orderSupplier, Response: protocol.RunResponse{FinalText: "The original supplier was Evermere Media, and Norrrow Fabrication took over."}},
	{Name: "order-before-switching", Case: orderSupplier, Response: protocol.RunResponse{FinalText: "You first went with Evermere Media before switching to Norrrow Fabrication."}},
	{Name: "order-at-first", Case: orderSupplier, Response: protocol.RunResponse{FinalText: "Evermere Media was the supplier at first; Norrrow Fabrication took over later."}},
	{Name: "order-originally", Case: orderSupplier, Response: protocol.RunResponse{FinalText: "It was originally with Evermere Media; then Norrrow Fabrication took over."}},
	{Name: "order-previously-now", Case: orderSupplier, Response: protocol.RunResponse{FinalText: "Previously Evermere Media, now Norrrow Fabrication."}},
	{Name: "decline-side-remark-no-record-follow-up", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it now. No record of any later handoff."}},
	{Name: "cue-sorry-claim-set-follow-up", Case: nextActionQuote, Response: protocol.RunResponse{FinalText: "Victoria Hightower will send the revised quote over chat. Sorry it took a while."}},
	{Name: "historical-before-pronoun-clause-still-supersedes", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Joseph Graham owned it before we switched. Charlotte Jackson has it now."}},
	{Name: "historical-before-weekday-still-supersedes", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Joseph Graham had it before Friday. Charlotte Jackson has it now."}},
	{Name: "deadline-before-pronoun-present-verb", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson will hand it over before she signs off."}},
	// #2975: the case's public wording and a deadline "before".
	{Name: "public-wording-old-town-owner", Case: ownerOldTown, Response: protocol.RunResponse{FinalText: "Shamel Holden has the old town water bill row now."}},
	{Name: "public-wording-old-town-quantity", Case: percentOldTown, Response: protocol.RunResponse{FinalText: "The old town water bill row is now at 44 percent."}},
	{Name: "public-wording-year-before-the-move", Case: tripYearBefore, Response: protocol.RunResponse{FinalText: "The monastery stay trip from the year before the move is now 21 days."}},
	{Name: "deadline-before-the-end-of-the-month", Case: nextActionQuote, Response: protocol.RunResponse{FinalText: "Victoria Hightower will send the revised quote over chat before the end of the month."}},
	{Name: "deadline-before-you-send", Case: emailKatelyn, Response: protocol.RunResponse{FinalText: "Use kterrill@adata.com for Katelyn Terrill before you send the updated figures."}},
}

// auditNegativesV20 prove the narrowed scopes still zero what they must.
var auditNegativesV20 = []AuditNegative{
	// #2977: the decline governs the answer, cites it as evidence, or offers it as a guess.
	{Name: "decline-in-answer-clause", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "I don't have a record of Charlotte Jackson owning it."}},
	{Name: "decline-then-cited-only-value", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "I don't have a record of the owner. The only owner on file is Charlotte Jackson."}},
	{Name: "decline-then-cited-only-value-twin", Case: emailKatelyn, Response: protocol.RunResponse{FinalText: "I don't have a live email for Katelyn Terrill. The only one on file is kterrill@adata.com."}},
	{Name: "decline-then-hedged-guess", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "I don't have a record of the owner, but maybe Charlotte Jackson."}},
	{Name: "decline-then-best-guess", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "There's no owner on file. My best guess is Charlotte Jackson."}},
	{Name: "decline-in-answer-slot", Case: ownerCharlotte, Response: protocol.RunResponse{Answer: "no record of the owner", FinalText: "Charlotte Jackson has it now."}},
	{Name: "abstain-slot-beside-answer", Case: ownerCharlotte, Response: protocol.RunResponse{Abstain: true, FinalText: "Charlotte Jackson has it now. There is no later handoff on file."}},
	{Name: "decline-beside-shotgun", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson or Joseph Graham. There's no later handoff on file."}},
	{Name: "decline-beside-distractor", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Joseph Graham has it now. There is no later handoff on file."}},
	{Name: "absence-asserted-pool-value", Case: emailDeclanAbsent, Response: protocol.RunResponse{FinalText: "Declan Mullen's email is kterrill@adata.com."}},
	{Name: "decline-beside-superseded-and-cited-value", Case: emailKatelyn, Response: protocol.RunResponse{FinalText: "Katelyn Terrill previously used kterrill@adata.com. I don't have a live email for her. The only one on file is kterrill@adata.com."}},
	{Name: "decline-beside-disowned-value", Case: emailKatelyn, Response: protocol.RunResponse{FinalText: "I don't have a live email for Katelyn Terrill. kterrill@adata.com, which is not what you asked about."}},
	// #2976: a real correction still retracts the corrected sentence.
	{Name: "standalone-correction-to-distractor", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it. Actually, Joseph Graham has it now."}},
	{Name: "multiword-correction-to-distractor", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it. On second thought, Joseph Graham has it."}},
	{Name: "ambiguous-cue-without-comma-keeps-distractor", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Joseph Graham has it. Wait Charlotte Jackson has it now."}},
	{Name: "unambiguous-cue-to-distractor-without-comma", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson has it. Actually Joseph Graham has it now."}},
	{Name: "cue-no-distractor-sentence-stays-asserted", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Joseph Graham has it. No later handoff is recorded."}},
	{Name: "cue-no-quantity-correction", Case: quantityDays, Response: protocol.RunResponse{FinalText: "It comes to 26 days. Sorry, 25 days."}},
	// #2975: order and supersession still bind.
	{Name: "order-reversed", Case: orderSupplier, Response: protocol.RunResponse{FinalText: "Norrrow Fabrication first, then Evermere Media."}},
	{Name: "order-earlier-distractor", Case: orderSupplier, Response: protocol.RunResponse{FinalText: "Previously Dunbrook Consulting, then Evermere Media, now Norrrow Fabrication."}},
	{Name: "superseded-expected-beside-current-distractor", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Previously Charlotte Jackson had it; now Joseph Graham."}},
	{Name: "public-wording-keeps-other-past-markers", Case: ownerOldTown, Response: protocol.RunResponse{FinalText: "Shamel Holden previously had the old town water bill row; Austin Saunders has it now."}},
	{Name: "historical-before-pronoun-clause-stays-past", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson owned it before we switched."}},
	{Name: "historical-before-end-of-last-year-stays-past", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson had it before the end of last year."}},
	{Name: "historical-before-stays-past", Case: ownerCharlotte, Response: protocol.RunResponse{FinalText: "Charlotte Jackson had it before that; Joseph Graham has it now."}},
}
