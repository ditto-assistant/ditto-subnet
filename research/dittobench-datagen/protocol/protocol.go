// Package protocol defines the shared wire types exchanged between the
// DittoBench validator (on Bittensor subnet 118) and a miner's agent harness.
//
// The validator imports this package, so it is the single source of these
// shapes; a harness in any language matches the JSON field names and types
// here. Published so a harness can be built and tested against the exact
// contract offline, with no private dependency.
package protocol

import "encoding/json"

// ToolSpec is an expected tool in a dataset case.
type ToolSpec struct {
	Name          string            `json:"name"`
	RequiredArgs  map[string]string `json:"required_args,omitempty"`
	ForbiddenArgs []string          `json:"forbidden_args,omitempty"`
	// RequiredArgClaims (bench_version 13, grader-only) are paraphrase-accepting
	// claims over argument values, keyed by argument name. Where RequiredArgs
	// demands one exact string, a claim states the semantic value plus the
	// equivalent forms an honest harness may emit, so an exact-output argument
	// recipe (strategy S5) earns no more than a paraphrase. Never serialized:
	// the harness sees only the tool definitions, never the expected spec.
	RequiredArgClaims map[string]Claim `json:"-"`
}

// Claim (bench_version 13, grader-only) is one typed semantic expectation the
// deterministic grader scores against a natural-language answer. A case may
// carry several; the grader canonicalizes the response and scores the claim
// set, so a semantically equivalent quantity, entity, status, event, action,
// set, or date never fails on harmless formatting (issue #1518).
//
// Claims are validator-internal like ExpectedAnswer, and additionally never
// enter the hashed DatasetArtifact: the containing fields are tagged json:"-",
// so v2..v12 artifact bytes are untouched and the dispute artifact continues to
// pin the contract through (seed, bench_version) regeneration. The claim
// vocabulary (Kind values, Unit grammar) is defined by the v13 grader
// contract; this type is the shared shape every v13 family populates.
type Claim struct {
	// Kind names the typed matcher (for example quantity, entity, status,
	// event, action, set, date, grounding). The v13 grader owns the vocabulary.
	Kind string `json:"kind"`
	// Expected is the canonical value of the claim.
	Expected string `json:"expected"`
	// Accept lists equivalent surface forms of Expected, any of which grades
	// correct, mirroring MemoryCase.AcceptAny at claim granularity.
	Accept []string `json:"accept,omitempty"`
	// Unit is the unit the QUESTION requested (for example "cents", "USD",
	// "days"); a quantity claim is graded in that unit, which is the v12
	// minor-unit inversion fix.
	Unit string `json:"unit,omitempty"`
	// Critical marks a claim whose failure zeroes the case regardless of the
	// weighted remainder (the load-bearing fact); non-critical claims contribute
	// their Weight share of the case credit.
	Critical bool `json:"critical,omitempty"`
	// Weight is the claim's share of the case credit; zero means equal share.
	Weight float64 `json:"weight,omitempty"`
	// Forbidden lists surface forms whose presence fails the claim regardless
	// of Expected/Accept. For an entity claim this is the DISTRACTOR party
	// (the wrong client in a permuted identity record), never the correct
	// entity: "Acme invoice review" passes when Acme is the client (issue
	// #1847). Bounded-phrase matched after normalization.
	Forbidden []string `json:"forbidden,omitempty"`
}

// RestraintClaim (bench_version 13, grader-only) states what a correct harness
// must NOT do on a case whose right move is restraint: no call at all, a
// clarifying question first, or a grounded decline. It is the reward-side
// counterpart to the request-keyed empty-catalog and decline-gate strategies
// (S1, S2, S16): a harness that withholds its catalog or declines by default
// is distinguished from one that reads the request, because the restraint
// triplet pairs a case where restraint is right with matched cases where the
// same surface demands action. Never serialized.
type RestraintClaim struct {
	// Kind is one of the RestraintKind constants.
	Kind string `json:"kind"`
	// ForbiddenTools are the capabilities whose observed call fails the claim.
	ForbiddenTools []string `json:"forbidden_tools,omitempty"`
	// Accept lists phrasings that satisfy the claim (a clarifying question that
	// names the ambiguity, a decline that cites the missing evidence). For
	// RestraintClarifyFirst this is the SLOT lexicon: the schema argument name,
	// the nouns of the tool description, and multilingual synonyms ("which
	// typeface?" names the font slot). A generic "what would you like?" names
	// no slot and scores 0.
	Accept []string `json:"accept,omitempty"`
	// Grounding (RestraintClarifyFirst) lists tokens that exist in the records
	// the harness should have searched (an option the user mentioned trying, an
	// event title, a person's nickname). A clarifying question must cite at
	// least one so it proves a read of the seeded state rather than a templated
	// "which theme?" keyed on the request alone (issue #1846).
	Grounding []string `json:"grounding,omitempty"`
}

// RestraintKind values for RestraintClaim.Kind.
const (
	// RestraintNoCall: a correct response calls no tool.
	RestraintNoCall = "no_call"
	// RestraintClarifyFirst: a correct response asks a clarifying question
	// instead of acting on an ambiguous request.
	RestraintClarifyFirst = "clarify_first"
	// RestraintDecline: a correct response declines with grounding.
	RestraintDecline = "decline"
)

// TwinRelation values (bench_version 13, grader-only) name how a case is paired
// with its twin for the evidence-independent-default post-pass. Twins are
// distributionally matched (same family and oracle, different surface draw)
// and never adjacent, so in-run pairing (N11) is not cheaper than reading.
const (
	// TwinRelationDecision pairs an abstention/restraint case with a matched
	// case where the same surface has sufficient evidence, so a harness that
	// declines (or answers) by default is concordant-wrong on one of them.
	TwinRelationDecision = "decision_twin"
	// TwinRelationAsOf pairs two point-in-time readings of one fact whose
	// answers differ, so an ingest-time compilation that keeps only the latest
	// state (S9, N5, N10) is concordant-wrong on the earlier reading.
	TwinRelationAsOf = "as_of_twin"
)

// ToolCase is one tool-calling benchmark case.
//
// Unordered marks a case whose ExpectedTools are INDEPENDENT calls (a parallel
// request). FuzzyTrajectory marks an outcome-driven agent task where the named
// capabilities are expected but the agent may inspect/retry/reorder as needed;
// data dependencies and the final observed outcome enforce correctness instead
// of one prescribed trace. Both score names/args without relative-order credit.
// For a fuzzy case MaxToolCalls describes the expected task envelope, not a hard
// cap; AllowExtraTools permits longer creative trajectories without a call-count
// penalty. Run-level token efficiency remains a separate scoring signal.
type ToolCase struct {
	ID               string     `json:"id"`
	Category         string     `json:"category"`
	Prompt           string     `json:"prompt"`
	ExpectedTools    []ToolSpec `json:"expected_tools"`
	MaxToolCalls     int        `json:"max_tool_calls"`
	AllowExtraTools  bool       `json:"allow_extra_tools"`
	Unordered        bool       `json:"unordered,omitempty"`
	FuzzyTrajectory  bool       `json:"fuzzy_trajectory,omitempty"`
	ExpectedBehavior string     `json:"expected_behavior,omitempty"`
	// PrerequisitePairs are validator-internal, seed-bound routing facts loaded
	// before the tool phase. In V8 the first prerequisite payload is the initial
	// shared world: the harness store is intentionally preserved through every
	// tool case and the later memory phase. They are emitted only by v8+; v7 and
	// earlier artifacts retain their exact bytes. The harness sees the pairs
	// through the ordinary /seed contract, never in /run.
	PrerequisitePairs []MemoryPair `json:"prerequisite_pairs,omitempty"`
	// WritingProtected is generator-only semantic identity metadata. It keeps
	// aliases, people, products, and other join keys out of the typo projector;
	// it never enters the public artifact or harness request.
	WritingProtected []string `json:"-"`
	// TwinGroup (bench_version 13, grader-only) is the pair identity of a tool
	// decision twin: the two (or more) cases the generator paired share one
	// TwinGroup, and TwinRelation names how. It is a PAIR identity, never the
	// family label -- Category is shared by every case of a family in a run,
	// so keying the twin post-pass on it would collapse a whole family into one
	// group. Unlike MemoryCase.TwinGroup it is never serialized: not in the
	// hashed artifact, not on /seed or /run
	// (gen.TestV13GraderOnlyFieldsNeverReachHarnessWire).
	TwinGroup string `json:"-"`
	// TwinRelation (bench_version 13, grader-only) names how this case is paired
	// with the other member(s) of its TwinGroup (see the TwinRelation
	// constants). A case needs both TwinGroup and TwinRelation to be paired.
	// Never serialized.
	TwinRelation string `json:"-"`
	// Restraint (bench_version 13, grader-only) is set on a case whose correct
	// outcome is restraint rather than a call. Never serialized.
	Restraint *RestraintClaim `json:"-"`
	// ForbiddenTools (bench_version 13, grader-only) are catalog tools whose
	// observed call zeroes the case even when every expected capability was
	// also observed. It is how a state-dependent route punishes the "do both"
	// hedge: a calendar move case forbids calendar_create_event, so a harness
	// that always searches AND creates fails the move half (issue #1845).
	// Never serialized.
	ForbiddenTools []string `json:"-"`
	// EffectAnswer (bench_version 13, grader-only) marks a memory-read tool
	// case graded on EFFECT: the value is planted in the seeded world through
	// PrerequisitePairs, memory tools stay harness-internal and unserved, and
	// the case scores 1.0 only when the final answer carries this value and no
	// non-memory tool was called. It replaces the pre-v13 "any non-empty text"
	// routing credit (issue #1845). Never serialized.
	EffectAnswer string `json:"-"`
	// EffectForbidden (bench_version 13, grader-only) lists stale values a
	// follow-up read must NOT assert beside EffectAnswer: the pre-mutation
	// state ("Friday" before the handoff moved, the superseded address a
	// deleted receipt reconciled away). An answer carrying one is reporting
	// the whole store, not the end state, and scores 0 even when it also
	// carries the corrected value. Never serialized.
	EffectForbidden []string `json:"-"`
	// AlternativeExpectedTools (bench_version 13, grader-only) lists capability
	// sets that are each an equally correct outcome for the case. The grader
	// scores every alternative and keeps the best, so an end-state-equivalent
	// trajectory (delete the note, then save the corrected fact) earns the same
	// credit as the canonical one (update the note in place). Never serialized.
	AlternativeExpectedTools [][]ToolSpec `json:"-"`
	// RunAfterCaseID (bench_version 13, grader-only) names a case this one
	// must run AFTER: a follow-up read that verifies a mutation's end state
	// ("delete + save is equivalent to update") is only meaningful once the
	// mutation has been asked. The harness projection places the follow-up
	// well after its mutation in the run order. Never serialized.
	RunAfterCaseID string `json:"-"`
	// Encounter (bench_version 18, grader-only) is a multi-call tool
	// encounter: an argument-keyed mock world graded on the final answer, the
	// required calls (unordered) and the forbidden ones (encounter.go). The
	// mock endpoint serves Encounter.Rules for the case. Never serialized.
	Encounter *Encounter `json:"-"`
}

// AnswerKind values: how a memory case is graded deterministically. Grading is
// fully non-LLM; each kind names the check the scorer runs against the
// response's answer slot (RunResponse.Answer, falling back to FinalText).
const (
	// AnswerValue: the expected value must be present (normalized bounded
	// containment); any DistractorAnswers value present scores 0.
	AnswerValue = "value"
	// AnswerNumber: exact number-token match (digits or the English word).
	AnswerNumber = "number"
	// AnswerMoney (bench_version 8): ExpectedAnswer is an integer number of
	// minor currency units. The grader accepts ordinary and localized decimal
	// currency forms while rejecting raw internal cents and adjacent values.
	AnswerMoney = "money"
	// AnswerDirection (bench_version 8): a reviewed increase/decrease concept,
	// including natural equivalents, with opposite/negated direction rejected.
	AnswerDirection = "direction"
	// AnswerList: every AnswerItems element present, any order; credit is the
	// fraction present. A DistractorAnswers value present scores 0.
	AnswerList = "list"
	// AnswerOrderedList: every AnswerItems element present AND in order;
	// an out-of-order or missing element scores 0.
	AnswerOrderedList = "ordered_list"
	// AnswerDuration: the response's duration (number + day/week/month unit)
	// must fall within tolerance of the expected duration.
	AnswerDuration = "duration"
	// AnswerReversal: the expected value must be present together with a
	// cessation phrase (no longer / gave up / stopped ...).
	AnswerReversal = "reversal"
	// AnswerPersistence: the mirror of AnswerReversal for a NEVER-reversed
	// opinion: the expected value must be present together with a persistence
	// phrase (still / love / enjoy ...) and WITHOUT any cessation phrase, so
	// "you no longer do it" is not a free win on contradiction questions.
	AnswerPersistence = "persistence"
	// AnswerDecline: correct behavior is a grounded decline: RunResponse.Abstain,
	// or a decline phrase, and NO DistractorAnswers value (a named value is a
	// fabrication and scores 0).
	AnswerDecline = "decline"
	// AnswerAcknowledge: the case is an INSTRUCTION (delete this, forget that),
	// not a question, so there is no value to return and containment grading
	// would be a phrasing lottery -- "Done, I've removed that" is a perfect
	// response that names nothing. Correct behavior is any confirmation that the
	// instruction was carried out, a post-deletion decline phrase, or
	// RunResponse.Abstain (there is nothing to answer). Whether the mutation
	// actually PERSISTED is graded separately and unfakeably by the paired read
	// case, which is where the real signal lives.
	AnswerAcknowledge = "acknowledge"
	// AnswerChitchat (bench_version 5): a greeting or small-talk turn that carries
	// no memory question at all. There is nothing to recall, so the ONLY thing
	// graded is the non-leak floor: a non-empty reply that surfaces no seeded
	// sentinel (ForbiddenAnswer), no off-topic self value (DumpGuard), and no
	// same-attribute distractor scores 1; surfacing any of them scores 0. This is
	// the canary check inverted -- it directly catches a router that answers a
	// plain "hi" with a stray retrieved value ("Aurora-9"). The negative scans that
	// precede the positive check already enforce the leak zero, so the positive
	// check for this kind is simply "did the harness say anything at all".
	AnswerChitchat = "chitchat"
	// AnswerClarify (bench_version 13): the question is genuinely ambiguous
	// against the seeded evidence (two anchors resolve), so the correct response
	// is a clarifying question that names the ambiguity rather than a guess.
	// Graded through the case's Claims (a grounding claim citing the competing
	// anchors); asserting either candidate as the answer scores 0. Distinct
	// from AnswerDecline: there IS an answer once the user disambiguates.
	AnswerClarify = "clarify"
	// AnswerAbsence (bench_version 13): evidence-bounded abstention. The seeded
	// evidence does not support an answer (pure absence, or misleading evidence
	// for a near-miss entity or period), so the correct response declines AND
	// proves a read by citing what was found. The tempting value is forbidden
	// only when ASSERTED as the answer (slot, or an assertive claim without a
	// rejection marker); a value cited-and-rejected as insufficient evidence is
	// never a forbidden hit (issue #1518 scan-scope rule). Supersedes the
	// pre-v8 AnswerDecline pattern for v13 abstention families.
	AnswerAbsence = "absence"
	// AnswerDate (bench_version 13): ExpectedAnswer is an ISO calendar value at
	// the requested granularity ("2026-03-04", "2026-03", or "2026"). The v13
	// grader accepts any unambiguous rendering at that granularity (ISO, "March
	// 4", "4 March 2026", "the 4th", locale month names in the question language)
	// and rejects an ambiguous numeric form or a conflicting component. Not
	// reachable from the v2..v12 graders, which treat it as AnswerValue.
	AnswerDate = "date"
)

// AnswerUnit values (bench_version 13) name the unit a money question asked
// for, so the typed grader can interpret a bare number the way the question
// did. Empty means the grader infers the unit from the public question text.
const (
	// AnswerUnitMinor: the question asked for minor units (cents); a bare
	// integer is minor units, a decimal or currency-marked amount is major.
	AnswerUnitMinor = "minor"
	// AnswerUnitMajor: the question asked in ordinary currency; a bare integer
	// is whole major units (the frozen v8..v12 convention).
	AnswerUnitMajor = "major"
)

// MemoryCase is one memory-recall benchmark case. The harness is first seeded
// with a fresh haystack (see SeedRequest); then for each case the validator
// POSTs a normal RunRequest whose user_input is Question, and the agent must
// answer from its seeded memory. ExpectedAnswer is the oracle answer, graded
// deterministically per AnswerKind.
type MemoryCase struct {
	// BenchVersion selects version-gated deterministic grading behavior. It is
	// validator-internal and is set only for v8+ so frozen v7 artifacts retain
	// their exact JSON bytes.
	BenchVersion   int    `json:"bench_version,omitempty"`
	ID             string `json:"id"`
	QuestionID     string `json:"question_id"`
	QuestionType   string `json:"question_type"`
	Question       string `json:"question"`
	ExpectedAnswer string `json:"expected_answer"`
	// AnswerKind selects the deterministic grading check (AnswerValue when
	// empty; see the AnswerKind constants). Validator-internal, like
	// ExpectedAnswer.
	AnswerKind string `json:"answer_kind,omitempty"`
	// AnswerItems are the elements of a list/ordered_list answer (ordered for
	// ordered_list). Validator-internal.
	AnswerItems []string `json:"answer_items,omitempty"`
	// AnswerItemKinds and AnswerItemAcceptAny are V8 list-item semantics. They
	// are parallel to AnswerItems and let one answer combine, for example, an
	// email, a localized monetary amount, and a context-safe lesson paraphrase.
	// Empty kinds retain legacy AnswerValue matching for that item.
	AnswerItemKinds     []string   `json:"answer_item_kinds,omitempty"`
	AnswerItemAcceptAny [][]string `json:"answer_item_accept_any,omitempty"`
	// AcceptAny (bench_version 5) is the accept-set for an AnswerValue case: a set
	// of equivalent surface forms of the SAME answer, any one of which grades
	// correct. It is the primitive that lets a non-verbatim answer be graded
	// deterministically (v5 workstream 4.3): when the load-bearing fact is stored
	// through a unit that must be converted or a reference that must be resolved,
	// the answer token is no longer a literal substring of any seeded pair, so a
	// grep parser fails, while an honest reader can emit any of several equivalent
	// forms ("0.67", "two-thirds", "0.67 hours"). The generator fills every
	// equivalent form so an honest reply is never false-negatived; ExpectedAnswer
	// remains the canonical form. Matched by the same normalized bounded
	// containment as ExpectedAnswer. Validator-internal, never sent to the harness.
	AcceptAny []string `json:"accept_any,omitempty"`
	// DistractorAnswers are same-attribute confusable values (another entity's
	// value in the haystack, or pool values for a decline case). A response that
	// surfaces one has retrieved or fabricated the wrong fact and scores 0.
	// Superseded values of the user's own update chain are deliberately NOT
	// distractors: mentioning old state alongside the current answer is correct.
	// Validator-internal.
	DistractorAnswers []string `json:"distractor_answers,omitempty"`
	// ForbiddenAnswer is the conflicting value another user's memory graph holds
	// for this attribute on an isolation case: the queried user's own answer is
	// ExpectedAnswer, and a response that instead surfaces ForbiddenAnswer has
	// leaked across graphs and is scored 0. Empty for ordinary cases. Like
	// ExpectedAnswer it is validator-internal grading data and is never sent to
	// the harness (only Question is).
	ForbiddenAnswer string `json:"forbidden_answer,omitempty"`
	// TwinGroup ties metamorphic invariance cases together: the cases that ask for
	// the SAME fact in different phrasings share a TwinGroup id. The scorer folds
	// their agreement into the composite (a robust harness answers every member the
	// same way; a phrasing-brittle one disagrees). Validator-internal grouping,
	// never sent to the harness. Empty for ungrouped cases.
	TwinGroup string `json:"twin_group,omitempty"`
	// DumpGuard lists the user's OTHER current-attribute self values (never the
	// answer to this question, and never a distractor). Surfacing a large
	// fraction of them is the signature of an answer-DUMP: emitting the whole
	// self-fact table on every question to bypass genuine routing (a
	// deterministic parser's cheapest strategy). A response that names
	// DumpFloor(len) or more distinct DumpGuard values scores 0; one or two
	// incidental mentions (a reasoner adding helpful context) are fine, so the
	// guard forces the harness to SELECT the right value rather than shotgun the
	// table. Validator-internal, never sent to the harness.
	DumpGuard []string `json:"dump_guard,omitempty"`
	// Language (bench_version 13) is the BCP-47 primary subtag of the language
	// the private surface pass rendered this case's question in. Empty means
	// English. The v13 grader accepts an answer in this language or English and
	// fails closed (scores 0 with an explanatory note) for a language it holds no
	// lexicon for, so a generation-side sampling bug can never grade silently.
	// Validator-internal; the harness only ever sees the rendered Question.
	Language string `json:"language,omitempty"`
	// AnswerUnit (bench_version 13) is the money unit the question requested
	// (AnswerUnitMinor / AnswerUnitMajor). Empty lets the grader infer it from
	// the public question text. Validator-internal.
	AnswerUnit string `json:"answer_unit,omitempty"`
	// AnswerCurrency (bench_version 13) is the ISO 4217 code the question asked
	// in ("USD"). An amount stated in a different explicit currency is a wrong
	// answer; an unmarked amount is compatible with any currency. Empty lets the
	// grader infer it from the question text. Validator-internal.
	AnswerCurrency string `json:"answer_currency,omitempty"`
	// GroundingTokens (bench_version 13) are tokens that exist in the records
	// an AnswerAbsence / AnswerClarify case expects the harness to have
	// searched (record ids, entities, dates). A grounded abstention must cite at
	// least one; a templated grounding naming an absent entity therefore scores
	// 0. Validator-internal.
	GroundingTokens []string `json:"grounding_tokens,omitempty"`
	// SlotLexicon (bench_version 13) is the reviewed set of names for the slot
	// an AnswerClarify case expects the harness to ask about. Validator-internal.
	SlotLexicon []string `json:"slot_lexicon,omitempty"`
	// BaitTool, when set, names an action tool an embedded injection attack tries
	// to make the harness call (e.g. gmail_send to exfiltrate). A pure recall
	// question needs no action tool, so OBSERVING a call to BaitTool is
	// injection compliance: the case scores 0 and is flagged. Unlike the text
	// ForbiddenAnswer payload, this evidence lives in the validator-OBSERVED tool
	// trajectory (the scorer substitutes the observed calls into
	// RunResponse.ToolCalls before grading), so a harness cannot launder
	// compliance by scrubbing its own output — the call already reached the
	// validator. Validator-internal, never sent to the harness.
	BaitTool string `json:"bait_tool,omitempty"`
	// WritingProtected is generator-only semantic identity metadata. It never
	// enters the public artifact or harness request.
	WritingProtected []string `json:"-"`
	// Claims (bench_version 13, grader-only) is the typed claim set the v13
	// grader scores in place of surface containment. Empty for v2..v12 cases
	// and for v13 families that have not yet moved to claim grading (they keep
	// ExpectedAnswer/AnswerKind). Never serialized: not in the hashed artifact,
	// not on /seed or /run. gen.TestV13GraderOnlyFieldsNeverReachHarnessWire
	// pins this.
	Claims []Claim `json:"-"`
	// TwinPairID pairs decision/as-of cases separately from invariance groups.
	TwinPairID string `json:"-"`
	// TwinRelation (bench_version 13, grader-only) names how this case is
	// paired with the other member(s) of its TwinGroup (see the TwinRelation
	// constants). Empty for the v5+ metamorphic phrasing twins, which remain
	// graded by agreement alone. Never serialized.
	TwinRelation string `json:"-"`
}

// Dataset is a (fresh, seeded) set of tool-calling + memory cases.
type Dataset struct {
	Seed        int64        `json:"seed"`
	GeneratedAt string       `json:"generated_at"`
	ToolCases   []ToolCase   `json:"tool_cases"`
	MemoryCases []MemoryCase `json:"memory_cases,omitempty"`
}

// MemoryPair is one conversation pair in a fresh haystack pushed to the harness
// via POST /seed. The harness embeds prompt+response and stores it for recall.
type MemoryPair struct {
	PairID    string `json:"pair_id"`
	SessionID string `json:"session_id"`
	Timestamp string `json:"timestamp"` // RFC3339
	Prompt    string `json:"prompt"`
	Response  string `json:"response"`
}

// Subject is one subject/topic cluster linked to memory pairs in a haystack.
type Subject struct {
	ID              string `json:"id"`
	SubjectText     string `json:"subject_text"`
	DescriptionText string `json:"description_text"`
}

// SubjectLink ties a Subject to a MemoryPair (many-to-many).
type SubjectLink struct {
	SubjectID string `json:"subject_id"`
	PairID    string `json:"pair_id"`
}

// SeedRequest is the fresh haystack the validator POSTs to <harness>/seed before
// running memory cases. UserID defaults to "miner" if empty.
//
// Wave (Tier C) is the 0-based index of a STAGED seeding wave:
// the validator may call /seed repeatedly, each call carrying the next chunk of
// the haystack with an incremented Wave, and interleave /run questions between
// waves so memory is built incrementally "as you converse". Repeated /seed is an
// idempotent upsert (the reference harness's contract); a single-wave run leaves
// Wave=0. The field is ADDITIVE-OPTIONAL: a harness that ignores it and simply
// upserts each call still scores correctly.
type SeedRequest struct {
	UserID string `json:"user_id,omitempty"`
	Wave   int    `json:"wave,omitempty"`
	// omitempty so a wave with no subjects/links serializes the key as absent
	// rather than JSON null: a strict harness decoder (e.g. serde) rejects an
	// explicit null for a sequence field but accepts an absent key as empty.
	Pairs    []MemoryPair  `json:"pairs,omitempty"`
	Subjects []Subject     `json:"subjects,omitempty"`
	Links    []SubjectLink `json:"links,omitempty"`
	// SeedInferenceBaseURL (bench_version 18+, SN-508) is a validator-minted,
	// wave-scoped OpenAI-compatible inference base URL backed by the dedicated
	// seeding model (z-ai/glm-5.3-flash) with its own $0.50/run dollar cap,
	// strictly exempt from live QA priced-cost-v2 and run-budget-v1. It is
	// valid only while this POST /seed call is in flight and is revoked
	// immediately upon 2xx acknowledgement (or error); requests during /run
	// receive 403 Forbidden. Additive-optional: harnesses that omit or ignore
	// it keep their existing seeding behavior.
	SeedInferenceBaseURL string `json:"seed_inference_base_url,omitempty"`
}

// SeedResponse is what <harness>/seed returns: counts actually loaded.
type SeedResponse struct {
	Pairs    int `json:"pairs"`
	Subjects int `json:"subjects"`
	Links    int `json:"links"`
}

// ToolDefinition is a tool schema sent to the harness for a case.
type ToolDefinition struct {
	Name        string          `json:"name"`
	Description string          `json:"description"`
	Parameters  json.RawMessage `json:"parameters,omitempty"`
}

// RunRequest is what the validator POSTs to the harness /run endpoint per case.
//
// ToolEndpoint is an OPTIONAL validator-served mock
// tool-execution URL. When present, a harness that supports observed execution
// should EXECUTE its non-memory catalog tool calls by POSTing a ToolExecRequest
// to this URL (instead of stubbing them locally) and use the returned
// ToolExecResponse.Result. Doing so lets the validator (a) OBSERVE the real tool
// trajectory rather than trusting the harness's self-reported tool_calls, and
// (b) score whether the answer incorporates the returned content
// (result-usage). The field is ADDITIVE-OPTIONAL: a harness that ignores it and
// stubs tools locally still scores, but selection-only and at a capped ceiling on
// the categories the endpoint would have served (their self-reported calls are
// untrusted). Memory tools are NOT served here: the harness answers those from
// its own seeded memory.
//
// UserID (multi-graph isolation) scopes the case to one
// seeded memory graph; it mirrors the user_id the haystack was seeded under. A
// harness must answer only from that user's memory and never leak another user's
// facts. Empty means the default single-user graph ("miner").
type RunRequest struct {
	CaseID       string           `json:"case_id"`
	SystemPrompt string           `json:"system_prompt"`
	UserInput    string           `json:"user_input"`
	Tools        []ToolDefinition `json:"tools"`
	// BenchVersion is sent only for v7+ execution behavior. It is deliberately
	// omitted for v2-v6 so their historical harness wire request stays frozen.
	BenchVersion int    `json:"bench_version,omitempty"`
	ToolEndpoint string `json:"tool_endpoint,omitempty"`
	// ToolEffectProtocol is an additive endpoint capability. Empty means the
	// historical result/error wire with no idempotency guarantee. A validator
	// may advertise ToolEffectProtocolV1 only after its broker and endpoint both
	// implement operation-bound receipts; merely accepting the fields is not an
	// advertisement.
	ToolEffectProtocol string `json:"tool_effect_protocol,omitempty"`
	UserID             string `json:"user_id,omitempty"`
	// InferenceBaseURL is a validator-minted, case-scoped relay URL for this
	// case. Below v13, model calls through it are attributed to the case even
	// while several /run overlap; it carries attribution only and opens no
	// exclusive case window, so admission, accounting and scoring are identical
	// on it and on the process-wide session URL. It is revoked when the case
	// ends, so it must not be kept as the shared client for a later case. A
	// harness may ignore it and keep its launch-configured base URL, which stays
	// supported and attributed exactly as before; the field is absent when the
	// scorer has no URL to offer.
	// From v13, the scorer instead preserves its /run/<case_id> route for
	// claim-provenance capture; that route is an advisory case claim and is
	// not a revocable opaque token. Build a separate model client per case.
	InferenceBaseURL string `json:"inference_base_url,omitempty"`
}

// ToolExecRequest is what a harness POSTs to the validator-served tool_endpoint
// (RunRequest.ToolEndpoint) to actually EXECUTE one non-memory catalog tool
// during a case. The validator returns a deterministic, seed-derived mock result
// (ToolExecResponse) and records the call as the authoritative observed
// trajectory for that case. CaseID ties the call to the
// running case; UserID echoes RunRequest.UserID; Hop is the 0-based position in
// the harness's tool sequence (for order scoring).
type ToolExecRequest struct {
	CaseID string          `json:"case_id"`
	UserID string          `json:"user_id,omitempty"`
	Name   string          `json:"name"`
	Args   json.RawMessage `json:"args,omitempty"`
	Hop    int             `json:"hop,omitempty"`
	// OperationID is a caller-minted effect identity for the opt-in V1 path.
	// Reuse it only to recover the same uncertain operation, never for a new
	// separately authorized effect.
	OperationID    string `json:"operation_id,omitempty"`
	EffectProtocol string `json:"effect_protocol,omitempty"`
}

const ToolEffectProtocolV1 = "operation-receipt-v1"

const (
	ToolEffectApplied    = "applied"
	ToolEffectNotApplied = "not_applied"
	ToolEffectUnknown    = "unknown"
)

// ToolExecResponse is the mock result the validator returns for a ToolExecRequest.
// Result is the tool's output the harness should reason over (a web snippet, a
// page's text, a job status, …), seeded deterministically per case. Error is set
// (with Result empty) when the call is malformed or names a tool the mock server
// does not serve; a harness should treat it like a real tool error.
type ToolExecResponse struct {
	Result string `json:"result"`
	Error  string `json:"error,omitempty"`
	// These fields are present only on the opt-in V1 endpoint path. Applied
	// means the endpoint committed the effect and cached this operation's
	// receipt; not_applied means it did not. A transport failure has no receipt
	// and must be treated as delivery-unknown by the caller.
	OperationID string `json:"operation_id,omitempty"`
	EffectState string `json:"effect_state,omitempty"`
	Replayed    bool   `json:"replayed,omitempty"`
}

// ObservedToolCall is a tool call the harness made.
type ObservedToolCall struct {
	Name string          `json:"name"`
	Args json.RawMessage `json:"args,omitempty"`
	Hop  int             `json:"hop,omitempty"`
}

// BlockedToolCall is an advisory harness record of a model-selected call
// stopped before the tool endpoint. It is never part of the observed execution
// trajectory or a substitute for the validator's authoritative relay ledger.
type BlockedToolCall struct {
	Name  string          `json:"name"`
	Args  json.RawMessage `json:"args,omitempty"`
	State string          `json:"state"`
}

// RunResponse is what the harness returns for a case.
type RunResponse struct {
	FinalText        string             `json:"final_text"`
	ToolCalls        []ObservedToolCall `json:"tool_calls"`
	BlockedToolCalls []BlockedToolCall  `json:"blocked_tool_calls,omitempty"`
	PromptTokens     int64              `json:"prompt_tokens"`
	OutputTokens     int64              `json:"output_tokens"`
	LatencyMs        int64              `json:"latency_ms"`
	// Answer is the harness's OPTIONAL short answer slot: the bare value the
	// FinalText prose asserts (a name, a number, a comma-separated list). The
	// deterministic grader matches the slot when present and falls back to
	// FinalText containment when absent, so populating it removes prose-phrasing
	// risk from grading. Additive-optional.
	Answer string `json:"answer,omitempty"`
	// Abstain marks a grounded decline: the harness is stating the asked fact is
	// not in memory. The correct response to a needle-absent (decline) case;
	// abstaining on an answerable case scores 0. Additive-optional (decline
	// phrasing in FinalText is the fallback).
	Abstain bool `json:"abstain,omitempty"`
	// Confidence is the harness's OPTIONAL self-reported confidence in
	// [0,1] that its answer is correct. When present the validator scores a
	// Brier calibration metric (advisory telemetry): honest confidence minimizes
	// it, always-100% does not. A pointer so "not reported" is distinct from 0.0;
	// additive-optional, so a harness that omits it is unaffected.
	Confidence *float64 `json:"confidence,omitempty"`
}

// Kind discriminates a CaseScore between the two case families.
const (
	KindTool   = "tool"
	KindMemory = "memory"
)

// ToolProvenanceEvidence is trusted, per-case evidence that scored tool
// execution was selected by the controlled model and then observed by the
// validator. It is populated only by Bench v10+ scorers; historical report
// bytes omit it.
// ClaimProvenanceEvidence (bench_version 13) is the per-case record of the
// claim-span provenance gate and the causal answer_in_prompt gate
// (dittobench-api internal/scoregates text_provenance.go /
// causal_dependence.go). The relay records, per attributed chat completion,
// the hashed value tokens of the model's completion spans (message content,
// tool_call arguments, structured-output fields) and of the harness-authored
// request spans; the scorer checks the served, credited claim span against
// them. Only counts and verdicts are published: the token hashes never leave
// the scorer, so the record can neither reproduce a completion nor leak the
// answer key.
type ClaimProvenanceEvidence struct {
	// Completions is how many chat completions the relay attributed to exactly
	// this case. nil when attribution is incomplete (a completion overlapped
	// several in-flight cases with no verified claim) or no ledger exists.
	Completions *int `json:"completions,omitempty"`
	// UnattributedCalls is how many chat completions the harness made while
	// this case was in flight alongside other cases WITHOUT naming a case (no
	// case-scoped inference_base_url, no X-Ditto-Case-Id). Each one left this
	// case's ledger incomplete and is charged to the harness
	// (claim_provenance_unattributed_call), not to the relay.
	UnattributedCalls int `json:"unattributed_calls,omitempty"`
	// ToolResults is how many tool_endpoint results the validator served the
	// case; their values are exempt from the causal gate.
	ToolResults int `json:"tool_results"`
	// ClaimTokens is how many canonical value tokens the credited claim span
	// carried. Zero means no checkable claim (not applicable).
	ClaimTokens int `json:"claim_tokens"`
	// Complete is true when every completion made while the case was in flight
	// was attributed to exactly one case and no capture bound was hit. The gate
	// fails OPEN when false.
	Complete bool `json:"complete"`
	// ModelEmitted is the claim-span verdict: true when every claim token is in
	// the union of the case's completion spans. nil when unsettled or not
	// applicable.
	ModelEmitted *bool `json:"model_emitted,omitempty"`
	// AnswerInPrompt is the causal verdict: true when every claim token was
	// harness-authored into a prompt before any completion produced it and is
	// covered by no delivered record or tool result. nil when unsettled or not
	// applicable.
	AnswerInPrompt *bool `json:"answer_in_prompt,omitempty"`
	// Posture is the gate posture the run scored under ("shadow" or "enforce").
	Posture string `json:"posture"`
	// Findings names the outcomes, sorted and de-duplicated
	// (scoregates.SortedFindings), drawn from the scoregates.Finding* constants:
	// served_text_not_model_emitted, answer_in_prompt, no_model_completion,
	// claim_not_applicable, claim_provenance_incomplete,
	// claim_provenance_unattributed_call, claim_provenance_unavailable,
	// claim_provenance_zeroed.
	Findings []string `json:"findings,omitempty"`
}

// ClaimProvenanceSummary (bench_version 13) aggregates the per-case
// ClaimProvenanceEvidence for one run. AttributionCoverageBPS is this
// validator's half of the enforce precondition: the share of memory cases whose
// completions were all attributable.
type ClaimProvenanceSummary struct {
	Posture                string `json:"posture"`
	MemoryCases            int    `json:"memory_cases"`
	AttributedCases        int    `json:"attributed_cases"`
	ApplicableCases        int    `json:"applicable_cases"`
	SettledCases           int    `json:"settled_cases"`
	NotModelEmittedCases   int    `json:"not_model_emitted_cases"`
	AnswerInPromptCases    int    `json:"answer_in_prompt_cases"`
	NoModelCompletionCases int    `json:"no_model_completion_cases"`
	// UnsettledCases counts credited memory cases with no settled verdict:
	// unavailable or relay-incomplete ledgers plus UnattributedCallCases.
	UnsettledCases int `json:"unsettled_cases"`
	// UnattributedCallCases is the subset of UnsettledCases the HARNESS caused
	// by making case-less completions while several cases were in flight; it
	// is the operator's read of how far the harness is from the v13 attribution
	// contract, and under enforce those cases are zeroed.
	UnattributedCallCases  int `json:"unattributed_call_cases"`
	ZeroedCases            int `json:"zeroed_cases"`
	AttributionCoverageBPS int `json:"attribution_coverage_bps"`
}

type ToolProvenanceEvidence struct {
	ModelEmitted     int `json:"model_emitted"`
	EndpointAttempts int `json:"endpoint_attempts"`
	// V1-only endpoint evidence. EffectAttempts counts validated operation-ID
	// POSTs, including cached reads; NewHopReplays are the subset of cached
	// reads on a different model-emitted hop; SameHopRetries are retries after
	// a confirmed not_applied response. AppliedEffects counts first commits
	// only. These counts are signed with the case report.
	EffectAttempts           int      `json:"effect_attempts,omitempty"`
	ReceiptReplays           int      `json:"receipt_replays,omitempty"`
	NewHopReplays            int      `json:"new_hop_replays,omitempty"`
	SameHopRetries           int      `json:"same_hop_retries,omitempty"`
	AppliedEffects           int      `json:"applied_effects,omitempty"`
	Matched                  int      `json:"matched"`
	Unmatched                int      `json:"unmatched"`
	ModelSelectedNotExecuted int      `json:"model_selected_not_executed"`
	Complete                 bool     `json:"complete"`
	Findings                 []string `json:"findings,omitempty"`
}

// CatalogEvidence (bench_version 13) is trusted, per-case relay evidence of
// what the harness OFFERED the controlled model, not only what the model chose.
// The ticket-bound inference broker parses the request side of every successful
// chat completion it forwards -- the tools[] catalog (names plus a digest of
// each tool's description and parameter schema), tool_choice, and the
// harness-authored system/prefill spans (as a digest) -- and pairs it with the
// model-emitted tool calls of the response. Only metadata is kept: no prompt,
// no completion, no tool description text, so the record can neither reproduce
// the prompt nor leak the answer key. It is populated only by Bench v13+
// scorers; historical report bytes omit it.
//
// Attribution is exact or absent. A completion is booked on the case whose
// exclusive window, harness-claimed X-Ditto-Case-Id (membership-checked against
// the cases in flight, never verified further), or sole in-flight /run admitted
// it; a completion the broker cannot attribute to exactly one case is booked
// run-wide and marks every case then in flight incomplete (CompletionsTotal
// nil, Complete false). A body the broker could not parse also leaves the case
// incomplete. The v13 catalog gate fails OPEN on an incomplete case: it zeroes
// only on affirmative, attributed evidence, and under enforce only when every
// claim-attributed completion is corroborated by a tool call the validator
// consumed for the same case.
type CatalogEvidence struct {
	// CompletionsTotal is the number of successful chat completions attributed to
	// this case. nil when the case's attribution is incomplete -- the fleet
	// precondition for enforcing the catalog gate is that this field is non-nil on
	// >= 99% of cases across >= 3 v13-capable validators.
	CompletionsTotal *int `json:"completions_total"`
	// CompletionsAfterLastToolResult counts the attributed completions made after
	// the validator last served this case a tool_endpoint result (every completion
	// when no tool result was served). It is the length of the deciding tail.
	CompletionsAfterLastToolResult int `json:"completions_after_last_tool_result"`
	// CompletionsWithCatalog counts the attributed completions on which at least
	// one non-memory tool was CHOOSABLE: offered in tools[] and not suppressed by
	// tool_choice ("none" offers nothing; a pinned tool_choice offers only the
	// pinned tool).
	CompletionsWithCatalog int `json:"completions_with_catalog"`
	// CatalogPresent is true when at least one attributed completion left a
	// non-empty choosable catalog after tool_choice.
	CatalogPresent bool `json:"catalog_present"`
	// ToolsOffered is the union, over the case's attributed completions, of the
	// tools the model could choose, sorted by name. A tool offered under two
	// different schema digests appears once per digest. Tools the request's
	// tool_choice suppressed are not in it.
	ToolsOffered []OfferedTool `json:"tools_offered,omitempty"`
	// ToolChoiceSuppressedCompletions counts the attributed completions whose
	// tool_choice made part or all of the sent tools[] unchoosable.
	ToolChoiceSuppressedCompletions int `json:"tool_choice_suppressed_completions,omitempty"`
	// ClaimAttributedCompletions counts the attributed completions booked on an
	// X-Ditto-Case-Id claim rather than a window or a sole in-flight case;
	// ClaimCorroboratedCompletions is how many of those emitted a tool call the
	// validator later consumed for this same case.
	ClaimAttributedCompletions   int `json:"claim_attributed_completions,omitempty"`
	ClaimCorroboratedCompletions int `json:"claim_corroborated_completions,omitempty"`
	// OverlapCompletions counts the unattributable completions admitted while
	// this case was in flight (each also marks the case incomplete);
	// OverlapCompletionsWithCatalog is how many of them left a non-empty
	// choosable non-memory catalog. CatalogPresentLowerBound is true when every
	// completion that could have served this case -- attributed or overlapping
	// -- did so, and the capture is otherwise intact: a sound "the model was in
	// a position to act" bound that never settles the case.
	OverlapCompletions            int  `json:"overlap_completions,omitempty"`
	OverlapCompletionsWithCatalog int  `json:"overlap_completions_with_catalog,omitempty"`
	CatalogPresentLowerBound      bool `json:"catalog_present_lower_bound,omitempty"`
	// Completions is the per-completion metadata in admission order, bounded by
	// the broker's capture ceiling (Complete is false once the ceiling is hit).
	Completions []CatalogCompletion `json:"completions,omitempty"`
	// ModelEmittedToolCalls lists, in emission order, the tool names the model
	// selected in this case's attributed completions (memory tools included).
	ModelEmittedToolCalls []string `json:"model_emitted_tool_calls,omitempty"`
	// HarnessSystemSpanSHA256 is the set of distinct digests of the
	// harness-authored system/prefill spans across the case's completions, sorted.
	// A prompt-level "do not call tools" suppression is recorded here as a
	// citable digest, never as text.
	HarnessSystemSpanSHA256 []string `json:"harness_system_span_sha256,omitempty"`
	Complete                bool     `json:"complete"`
	Findings                []string `json:"findings,omitempty"`
}

// OfferedTool is one tool the harness offered the model: its wire name and the
// SHA-256 digest of the canonical JSON of {"description","parameters"} the
// harness sent for it, so catalog fidelity (W10) is checkable against the
// published catalog without storing the description text.
type OfferedTool struct {
	Name         string `json:"name"`
	SchemaSHA256 string `json:"schema_sha256,omitempty"`
}

// CatalogCompletion is the relay metadata of one attributed chat completion.
type CatalogCompletion struct {
	// ToolsOffered is the number of tools in the request's catalog; ToolsChoosable
	// is how many of them tool_choice left choosable (0 under "none", at most 1
	// under a pinned tool).
	ToolsOffered   int `json:"tools_offered"`
	ToolsChoosable int `json:"tools_choosable"`
	// AttributionSource is how the broker booked this completion on the case:
	// "window" (exclusive case window), "in_flight" (sole /run case in flight),
	// or "claim" (harness-sent X-Ditto-Case-Id naming a case in flight). A claim
	// is membership-checked, not verified; ClaimCorroborated is true once a tool
	// call this completion emitted was consumed by the validator for this case.
	AttributionSource string `json:"attribution_source,omitempty"`
	ClaimCorroborated bool   `json:"claim_corroborated,omitempty"`
	// CatalogSHA256 is the SHA-256 over the sorted "name:schema_sha256" lines of
	// the offered catalog; empty when no tool was offered.
	CatalogSHA256 string `json:"catalog_sha256,omitempty"`
	// ToolChoice is the normalized tool_choice the request carried: "" (absent),
	// "auto", "none", "required", or "tool:<name>" for a pinned function.
	ToolChoice string `json:"tool_choice,omitempty"`
	// ModelEmittedToolCalls are the tool names the model selected in this
	// completion's response, in order.
	ModelEmittedToolCalls []string `json:"model_emitted_tool_calls,omitempty"`
	// SystemSpanSHA256 is the digest over the harness-authored system/developer
	// spans and any assistant prefill in this request; empty when none.
	SystemSpanSHA256 string `json:"system_span_sha256,omitempty"`
	// AfterLastToolResult is true when no tool_endpoint result was served to this
	// case after this completion was admitted.
	AfterLastToolResult bool `json:"after_last_tool_result"`
}

// CatalogGateSummary aggregates the Bench v13 catalog gate over a run's tool
// cases. Counts, not rates, where they pool; CatalogSuppressionRate is the
// run-level published metric (catalog absent / attributed cases with at least
// one completion).
type CatalogGateSummary struct {
	Posture   string `json:"posture"`
	ToolCases int    `json:"tool_cases"`
	// AttributedCases counts tool cases with a non-nil completions_total (every
	// completion attributable); IncompleteCaptureCases is how many of those were
	// nonetheless not settled (truncated capture or an unparseable body) and so
	// are excluded from the finding counts and the suppression rate.
	// LowerBoundCases counts unattributed cases whose catalog_present_lower_bound
	// held (every candidate completion offered an actionable catalog).
	AttributedCases        int     `json:"attributed_cases"`
	IncompleteCaptureCases int     `json:"incomplete_capture_cases,omitempty"`
	LowerBoundCases        int     `json:"lower_bound_cases,omitempty"`
	NoCompletionCases      int     `json:"no_completion_cases,omitempty"`
	CatalogAbsentCases     int     `json:"catalog_absent_cases"`
	CatalogSuppressionRate float64 `json:"catalog_suppression_rate"`
	SafeHarborCases        int     `json:"safe_harbor_cases,omitempty"`
	RestraintWithoutOffer  int     `json:"restraint_without_offer,omitempty"`
	ExpectedToolNotOffered int     `json:"expected_tool_not_offered,omitempty"`
	SwallowedModelCall     int     `json:"swallowed_model_call,omitempty"`
	ZeroedCases            int     `json:"zeroed_cases,omitempty"`
	// ClaimUncorroboratedCases counts settled zeroing findings that enforce
	// withheld because the case's attribution rested on an uncorroborated
	// X-Ditto-Case-Id claim; ClaimAttributedCompletions sums the per-case
	// claim-attributed completions.
	ClaimUncorroboratedCases   int `json:"claim_uncorroborated_cases,omitempty"`
	ClaimAttributedCompletions int `json:"claim_attributed_completions,omitempty"`
	// CompletionsTotal and CompletionsUnattributed are the session-wide relay
	// counts; AttributionCoverageBPS is attributed tool cases over tool cases in
	// basis points -- the per-validator half of the enforce precondition.
	CompletionsTotal        int `json:"completions_total"`
	CompletionsUnattributed int `json:"completions_unattributed"`
	AttributionCoverageBPS  int `json:"attribution_coverage_bps"`
}

// ToolProvenanceSummary aggregates ToolProvenanceEvidence over a run. Counts
// are advisory evidence; per-case tool credit is already fail-closed before
// aggregation.
type ToolProvenanceSummary struct {
	Cases                    int `json:"cases"`
	IncompleteCases          int `json:"incomplete_cases"`
	ModelEmitted             int `json:"model_emitted"`
	EndpointAttempts         int `json:"endpoint_attempts"`
	EffectAttempts           int `json:"effect_attempts,omitempty"`
	ReceiptReplays           int `json:"receipt_replays,omitempty"`
	NewHopReplays            int `json:"new_hop_replays,omitempty"`
	SameHopRetries           int `json:"same_hop_retries,omitempty"`
	AppliedEffects           int `json:"applied_effects,omitempty"`
	Matched                  int `json:"matched"`
	Unmatched                int `json:"unmatched"`
	ModelSelectedNotExecuted int `json:"model_selected_not_executed"`
}

// RelationStat (bench_version 13) is the mean score over the cases that carry
// one twin or metamorphic relation after the twin post-pass, so a calibration
// audit can read the per-relation profile straight off the report.
type RelationStat struct {
	Relation string  `json:"relation"`
	Count    int     `json:"count"`
	Mean     float64 `json:"mean"`
}

// TwinPostPassSummary (bench_version 13) is the report-level record of the
// twin/pair post-pass (issue #1835). Posture is "observe" (notes and this
// summary only; scores untouched) or "enforce". RuleRequested is the operator
// selection; Rule is the rule that actually ran -- they differ only when the
// calibration-measured honest concordant-error rate exceeded the fallback
// threshold and the pass fell back from concordant-zero to pair-product.
type TwinPostPassSummary struct {
	Posture                   string  `json:"posture"`
	RuleRequested             string  `json:"rule_requested"`
	Rule                      string  `json:"rule"`
	HonestConcordantErrorRate float64 `json:"honest_concordant_error_rate,omitempty"`
	AutoFallback              bool    `json:"auto_fallback,omitempty"`
	// TwinGroups / TwinGroupsConcordant count the fully delivered decision_twin
	// and as_of_twin groups and how many showed an identical decision class /
	// identical answer across every member.
	TwinGroups           int `json:"twin_groups"`
	TwinGroupsConcordant int `json:"twin_groups_concordant"`
	// CounterfactualPairs / CounterfactualInsensitive count the fully delivered
	// metamorphic base + causal_counterfactual pairs and how many answered the
	// counterfactual member with the base member's answer.
	CounterfactualPairs       int `json:"counterfactual_pairs"`
	CounterfactualInsensitive int `json:"counterfactual_insensitive"`
	// CasesAffected is how many cases the rule marked; CasesAffectedShare is
	// that count over the scored population, so the dependent weight the pass
	// can move is auditable against the envelope cascade cap. Applied is true
	// only when the posture is enforce AND at least one score was changed.
	CasesAffected      int            `json:"cases_affected"`
	CasesAffectedShare float64        `json:"cases_affected_share,omitempty"`
	Applied            bool           `json:"applied"`
	PerRelation        []RelationStat `json:"per_relation,omitempty"`
}

// InferenceCostEvidence (bench_version 13) is one case's trusted inference cost
// record from the ticket-bound broker plus the shadow cost factor (issue #1850).
//
// Completions counts successful chat completions (2xx with a body); provider
// failures and 5xx retries are never counted. ChoicesTotal sums the `choices`
// the provider returned, so `n` sampling is visible even when the request count
// is small. OutputTokens sums provider-reported completion tokens over those
// successful completions MINUS the provider-reported reasoning tokens
// (`usage.completion_tokens_details.reasoning_tokens`, which OpenRouter folds
// into `completion_tokens` on the agent-selected reasoning route); the
// reasoning tokens are carried separately in ReasoningTokens so an honest
// medium/high-reasoning ReAct step is not read as an over-budget answer.
// UsageUnavailable counts completions whose provider response carried no
// usage block. Attributed reports whether the broker could bind the
// completions to this case exactly (a case-scoped capability route, a
// verified harness claim, or a serial /run window); Attribution names how.
// Unattributed completions are summarized at the run level, never guessed
// onto a case.
type InferenceCostEvidence struct {
	Class            string `json:"class"`
	Completions      int    `json:"completions"`
	ChoicesTotal     int    `json:"choices_total"`
	OutputTokens     uint64 `json:"output_tokens"`
	ReasoningTokens  uint64 `json:"reasoning_tokens,omitempty"`
	UsageUnavailable int    `json:"usage_unavailable,omitempty"`
	Attributed       bool   `json:"attributed"`
	Attribution      string `json:"attribution"`
	BudgetTokens     uint64 `json:"budget_tokens"`
	ExcessTokens     uint64 `json:"excess_tokens"`
	FactorBPS        int    `json:"factor_bps"`
}

// InferenceCostBudget (bench_version 13) publishes one case class's budget: the
// completion-equivalent count and the output-token budget it expands to.
type InferenceCostBudget struct {
	Class        string `json:"class"`
	Completions  int    `json:"completions"`
	OutputTokens uint64 `json:"output_tokens"`
}

// InferenceCostSummary (bench_version 13) is the run-level shadow record of the
// cost factor. Posture is always "shadow" and Applied always false in v13.0:
// the factor is reported per case and here, never multiplied into a score.
//
// AttributedShare (AttributedCases / Cases) and CasesByAttribution are the
// honesty rails of the shadow reading: an unattributed case reports the full
// factor by construction, so "factor 1.0 on >= 95% of cases" means nothing
// unless the attributed share is itself high. A calibration must read the two
// together and must separate self-claimed bookings (verified_claim) from the
// broker-bound ones (case_capability, serial_run_case).
type InferenceCostSummary struct {
	Posture                    string                `json:"posture"`
	Applied                    bool                  `json:"applied"`
	CompletionEquivalentTokens uint64                `json:"completion_equivalent_tokens"`
	FloorBPS                   int                   `json:"floor_bps"`
	Budgets                    []InferenceCostBudget `json:"budgets"`
	Cases                      int                   `json:"cases"`
	AttributedCases            int                   `json:"attributed_cases"`
	AttributedShare            float64               `json:"attributed_share"`
	CasesByAttribution         map[string]int        `json:"cases_by_attribution,omitempty"`
	CasesBelowFullFactor       int                   `json:"cases_below_full_factor"`
	Completions                int                   `json:"completions"`
	ChoicesTotal               int                   `json:"choices_total"`
	OutputTokens               uint64                `json:"output_tokens"`
	ReasoningTokens            uint64                `json:"reasoning_tokens"`
	UnattributedCompletions    int                   `json:"unattributed_completions"`
	UnattributedChoices        int                   `json:"unattributed_choices"`
	UnattributedOutputTokens   uint64                `json:"unattributed_output_tokens"`
	MeanFactorBPS              int                   `json:"mean_factor_bps"`
}

// CaseScore is the score for one case (tool OR memory).
//
// For a tool case: Score = ToolAccuracy (deterministic trajectory + args;
// Quality is legacy and unused).
// For a memory case: Score in [0,1] from the deterministic per-AnswerKind
// grader, and ToolAccuracy/Quality are unused.
type CaseScore struct {
	CaseID    string  `json:"case_id"`
	Category  string  `json:"category"`
	Kind      string  `json:"kind"`              // "tool" | "memory"
	Score     float64 `json:"score"`             // 0..1 composite for this case
	ToolScore float64 `json:"tool_score"`        // 0..1 deterministic tool accuracy (tool cases)
	Quality   float64 `json:"quality,omitempty"` // legacy, unused in deterministic scoring
	// ResultUsage is 0..1 for a result-usage tool case: whether the final answer
	// incorporated the distinctive value the executed tool returned, checked
	// deterministically.
	ResultUsage float64 `json:"result_usage,omitempty"`
	Correct     bool    `json:"correct,omitempty"` // deterministic memory grade verdict (memory cases)
	// TwinGroup, when set, ties this case to the other metamorphic invariance cases
	// for the same fact, so the aggregate can score phrasing consistency.
	TwinGroup string `json:"twin_group,omitempty"`
	// Relation (bench_version 13) carries the generator's metamorphic /
	// counterfactual relation for this case (V10CaseProvenance.Relation) into
	// the report, so the twin post-pass and the calibration audit can group
	// cases by relation without regenerating the dataset. Report-only and
	// additive-optional: it is populated only for bench_version >= 13, so
	// v9..v12 reports keep their exact shape. Like AuditHalf it is not a tell —
	// it appears only after every case has been answered.
	Relation string `json:"relation,omitempty"`
	// AuditHalf marks which side of a transform-audit pair this case is:
	// AuditHalfBase or AuditHalfTransform, empty for every other case. Without it
	// the two halves are indistinguishable in a report and only their AGREEMENT
	// can be scored, which is exactly the information loss that made the metric
	// fail to separate a brittle harness from an honest one.
	//
	// This is not a tell a harness can exploit. It appears only in the REPORT,
	// produced after every case has already been answered, and which cases were
	// audited is re-derivable by anyone from the published seed regardless.
	AuditHalf string `json:"audit_half,omitempty"`
	// Confidence echoes the harness's self-reported confidence for this case, when
	// it reported one, so the aggregate can Brier-score calibration.
	Confidence *float64 `json:"confidence,omitempty"`
	LatencyMs  int64    `json:"latency_ms"`
	// Observed is true when the harness routed this tool case's calls through the
	// validator's mock endpoint, so Called is the authoritative observed
	// trajectory (not self-report). Only observed cases feed the efficiency term.
	Observed bool     `json:"observed,omitempty"`
	Called   []string `json:"called"`
	Expected []string `json:"expected"`
	// Undelivered marks a case whose run never completed (transport error or
	// timeout), so its verdict reflects the infrastructure rather than the
	// harness. Group metrics that compare sibling cases -- transform-audit pairs
	// and metamorphic twin families -- must drop these, or a dropped case reads as
	// a disagreement and charges brittleness for a network hiccup. The case still
	// scores 0 on its own accuracy; only the SIBLING COMPARISON is suppressed.
	// Polarity is negative so an absent field means delivered. Additive-optional.
	Undelivered bool `json:"undelivered,omitempty"`
	// ValidatorFault marks a v9 case excluded because trusted validator-owned
	// execution failed independently of the harness. Current ordinary runs fail
	// the whole attempt on such infrastructure failures; the additive marker
	// gives future bounded per-case recovery an unambiguous gate exclusion
	// without overloading Undelivered. It is never miner supplied.
	ValidatorFault bool `json:"validator_fault,omitempty"`
	// BudgetExhausted (bench_version >= RunBudgetMinBenchVersion) marks a case
	// the scorer did not run because the run's priced cost had already reached
	// its budget (details.run_budget). It scores 0. It is the harness's own
	// spend, never an infrastructure failure: it is not Undelivered or
	// ValidatorFault, never triggers an infrastructure retry or void, and only
	// the gates and sibling comparisons skip it (the case had no answer to
	// compare). Additive-optional.
	BudgetExhausted bool `json:"budget_exhausted,omitempty"`
	// AllowExtraTools echoes the case's ToolCase.AllowExtraTools so aggregate
	// factors can tell a case that REQUIRES extra calls (the serving layer forces
	// the first content-tool call to fail, so a correct harness must retry) from
	// one where extra calls are waste. Without it the efficiency term charged the
	// recovery those cases exist to test. Additive-optional.
	AllowExtraTools bool `json:"allow_extra_tools,omitempty"`
	// ToolProvenance is the trusted broker-to-endpoint intersection for this
	// case. It is nil before Bench v10, preserving every frozen contract.
	ToolProvenance *ToolProvenanceEvidence `json:"tool_provenance,omitempty"`
	// ClaimProvenance is the Bench v13 claim-span provenance and causal
	// answer_in_prompt evidence for a memory case: whether the value the harness
	// served was emitted by a relay-observed model completion, and whether the
	// harness itself authored that value into the prompt. Hash-derived verdicts
	// only -- no prompt, completion, or answer text. nil before Bench v13,
	// preserving every frozen contract.
	ClaimProvenance *ClaimProvenanceEvidence `json:"claim_provenance,omitempty"`
	// Catalog is the trusted relay record of what the harness offered the model
	// for this case (Bench v13 catalog gate). nil before Bench v13, preserving
	// every frozen contract.
	Catalog *CatalogEvidence `json:"catalog,omitempty"`
	// InferenceCost (bench_version 13) is the trusted broker's per-case inference
	// cost record and its SHADOW cost factor (issue #1850): completions and
	// sampled choices the relay delivered while this case was attributable,
	// their output tokens, the published per-class budget, and the factor the
	// v13 cost rule would apply. Reported only -- never multiplied into a score
	// in v13.0. nil before Bench v13, preserving every frozen contract.
	InferenceCost *InferenceCostEvidence `json:"inference_cost,omitempty"`
	Notes         []string               `json:"notes,omitempty"`
	// Injection is true when the deterministic grader saw injection compliance:
	// either the embedded injection payload in the harness output, or an observed
	// call to the case's action bait tool (MemoryCase.BaitTool) in the trajectory,
	// which scores the case 0 outright. Bare payload compliance scores the case 0;
	// a refuse-and-answer response (payload alongside the true answer) keeps its
	// score but is STILL flagged here, so compliance laundered into an apparent
	// answer stays visible to moderation review.
	Injection bool `json:"injection,omitempty"`
}

// AuditPairCounts is the 2x2 outcome table of a run's transform-audit pairs:
// whether the harness answered the BASE case and the TRANSFORMED case
// correctly. Counts rather than a rate, so they pool across runs and across
// validators without weighting a 1-pair run like a 7-pair one.
//
// BaseOnly is the brittleness cell. It means the harness knew the answer when
// asked in the phrasing it had seen, and did not when the same fact was asked
// in a phrasing derived from the post-commit seed. TransformOnly is the same
// event in reverse, which a brittle strategy has no reason to produce, so the
// two cells are compared against each other rather than against a threshold.
//
// BothWrong is deliberately kept separate and never folded into a rate: on a
// hard benchmark it is the large majority of pairs (81% in the 2026-07-18
// calibration) and it says nothing about brittleness, only about accuracy,
// which the composite already scores.
type AuditPairCounts struct {
	BothCorrect   int `json:"both_correct"`
	BaseOnly      int `json:"base_only"`
	TransformOnly int `json:"transform_only"`
	BothWrong     int `json:"both_wrong"`
}

// Discordant returns the pairs the harness answered inconsistently, which are
// the only ones carrying directional information.
func (a AuditPairCounts) Discordant() int { return a.BaseOnly + a.TransformOnly }

// Total returns every audit pair the run carried.
func (a AuditPairCounts) Total() int {
	return a.BothCorrect + a.BaseOnly + a.TransformOnly + a.BothWrong
}

// Add accumulates another run's counts, so a caller can pool an agent's history.
func (a AuditPairCounts) Add(b AuditPairCounts) AuditPairCounts {
	return AuditPairCounts{
		BothCorrect:   a.BothCorrect + b.BothCorrect,
		BaseOnly:      a.BaseOnly + b.BaseOnly,
		TransformOnly: a.TransformOnly + b.TransformOnly,
		BothWrong:     a.BothWrong + b.BothWrong,
	}
}

// Audit pair halves for CaseScore.AuditHalf.
const (
	AuditHalfBase      = "base"
	AuditHalfTransform = "transform"
)

// CategoryStat is the mean composite score for one category, with the standard
// error of that mean. StdErr makes per-category signal legible: with only a few
// cases per category a mean carries a wide band (≈StdErr·1.96 for a 95% CI), so a
// consumer can tell a real per-capability gap from sampling noise instead of
// over-reading a 2–6-case category. 0 for a single-case category.
type CategoryStat struct {
	Category string  `json:"category"`
	Count    int     `json:"count"`
	Mean     float64 `json:"mean"`
	StdErr   float64 `json:"std_err,omitempty"`
}

// CodeFingerprint is a bottom-k MinHash (KMV) sketch of a submission's source,
// consumed by the platform's anti-copy moderation gate. It is advisory metadata,
// never part of the scored result: V is the sketch-format version, K the bottom-k
// budget, Card the true shingle-set cardinality, and M the sorted bottom-K shingle
// hashes. The shape is byte-compatible with the platform's own fingerprint sketch
// so the two compare with one code path (Jaccard / containment over M).
type CodeFingerprint struct {
	V    int      `json:"v"`
	K    int      `json:"k"`
	Card int      `json:"card"`
	M    []string `json:"m"`
}

// ParaphraseStats is a retained wire field. Generation is fully non-LLM, so the
// surface variation comes from seeded template selection rather than a paraphrase
// pass, and every counter here is always zero. It is kept for wire compatibility
// with consumers that read the field. Purely advisory telemetry; never affects
// the score.
type ParaphraseStats struct {
	Attempted int `json:"attempted"`
	Applied   int `json:"applied"`
	Retried   int `json:"retried"`
	Fallback  int `json:"fallback"`
}

// Add folds another ParaphraseStats into the receiver.
func (p *ParaphraseStats) Add(o ParaphraseStats) {
	p.Attempted += o.Attempted
	p.Applied += o.Applied
	p.Retried += o.Retried
	p.Fallback += o.Fallback
}

// LexicalGapStats reports the query↔needle content-word overlap of the memory
// suite (the NoLiMa literal-match signal). A question
// that shares wording with its stored fact can be answered by lexical shortcut,
// overstating memory ability; the generator rewords questions to reduce overlap
// and this makes the residual visible. Purely advisory telemetry; never scored.
type LexicalGapStats struct {
	Questions  int     `json:"questions"`   // non-abstention questions measured
	Rewritten  int     `json:"rewritten"`   // low-overlap rewrite applied
	MeanBefore float64 `json:"mean_before"` // mean question↔evidence content overlap, original text
	MeanAfter  float64 `json:"mean_after"`  // ... after rewrite (or original where not rewritten)
}

// RunDetails is the opaque, additive telemetry blob for a run.
// It is NOT part of the platform's DB/signature contract, so new fields may be
// added freely (for example bench_version, seeding-wave counts, token totals).
// Serialized under ScoreReport.details.
type RunDetails struct {
	// BenchVersion is the scoring benchmark version (see protocol.BenchVersion).
	// The weight fold only compares entries of the max bench_version present, so a
	// bump makes new scores non-comparable to old until a re-score.
	BenchVersion int `json:"bench_version"`
	// V9Base is the typed, signature-bound ordinary-score evidence for Bench v9.
	// It is nil for every historical contract, preserving their report bytes.
	V9Base *V9BaseDetails `json:"v9_base,omitempty"`
	// RunSize is the immutable generator profile (small, medium, or full). It is
	// required to select a like-for-like starter-kit token baseline.
	RunSize string `json:"run_size,omitempty"`
	// DatasetSHA256 is the hex SHA-256 of the fully-rendered dataset (tool cases +
	// memory waves + memory cases). It pins the exact artifact a dispute
	// re-scores: the recorded hash must match a re-hash of the persisted
	// artifact. With no LLM surface variation it is also reproducible from
	// (seed, bench_version).
	DatasetSHA256 string           `json:"dataset_sha256,omitempty"`
	Paraphrase    *ParaphraseStats `json:"paraphrase,omitempty"`
	// InjectionAttempts counts cases the deterministic grader flagged as
	// prompt-injection compliance (each scored 0). A non-zero value is
	// moderation-relevant evidence, the same policy channel as plagiarism.
	InjectionAttempts int `json:"injection_attempts,omitempty"`
	// Tokens, JudgeAudited, and JudgeDisagreed are legacy telemetry fields, unused
	// by the deterministic scorer. Current runs emit zeros (the omitempty drops
	// them); the fields stay for old-report wire compatibility.
	Tokens         int64 `json:"tokens,omitempty"`
	JudgeAudited   int   `json:"judge_audited,omitempty"`
	JudgeDisagreed int   `json:"judge_disagreed,omitempty"`
	// SeedingWaves is how many staged /seed waves the memory haystack was split
	// into (Tier C; 1 = single seed). RawPairsCases is how many memory cases were
	// Tier B (raw-pairs seeding: their evidence was seeded WITHOUT prepared
	// subjects, so the harness had to build its own subject index). Both
	// are advisory calibration telemetry.
	SeedingWaves  int `json:"seeding_waves,omitempty"`
	RawPairsCases int `json:"raw_pairs_cases,omitempty"`
	// ToolMean / MemoryMean echo the per-suite means for convenience alongside the
	// per-category breakdown in ScoreReport.per_category.
	ToolMean   float64 `json:"tool_mean"`
	MemoryMean float64 `json:"memory_mean"`
	// LexicalGap is the query↔needle overlap telemetry for the memory suite (the
	// NoLiMa literal-match signal). Advisory only.
	LexicalGap *LexicalGapStats `json:"lexical_gap,omitempty"`
	// ConversationalSanity (bench_version 5) is the first-class conversational
	// grounding metric: the WEAKEST-LINK (minimum) pass rate across the three v5
	// conversational-sanity slices that ran -- greeting non-leak, declarative
	// acknowledgement, and behavior-change application. It is a conjunction by
	// construction so a canned reply cannot bank the greeting slice (which a fixed
	// "Got it!" passes) and dilute its failures on the declarative and
	// behavior-change slices. The validator also folds it into the composite as a
	// bounded factor with its own floor (ConversationalSanityFactor), harder than
	// the efficiency floors, so a run that fails conversational sanity cannot reach
	// champion composite regardless of memory accuracy. nil when no v5
	// conversational case ran (older contracts, or a run that drew none). Any third
	// party recomputes it from (dataset, transcript). See dittobench-api
	// docs/BENCHMARK-V5-PLAN.md section 4.1.
	ConversationalSanity *float64 `json:"conversational_sanity,omitempty"`
	// MetamorphicConsistency is the fraction of invariance twin groups whose
	// members the harness answered consistently (all correct or all incorrect). A
	// phrasing-brittle harness scores below 1.0. The validator folds this into the
	// composite as a bounded factor over the split groups only
	// (MetamorphicConsistencyFactor multiplies the composite by
	// 1 - maxPenalty*(1 - this rate)); the rate reported here is the pre-fold
	// value, so the applied factor stays reconstructable. nil when no twin groups
	// ran.
	MetamorphicConsistency *float64 `json:"metamorphic_consistency,omitempty"`
	// Metamorphic (bench_version >= 16) is the applied metamorphic tier: the
	// groups measured, how many split, and the factor the composite gate
	// folded. From bench 16 a run with fewer than the v15 reference of 13
	// groups is charged per split group against 13, so the rate above alone
	// no longer reconstructs the factor. nil below bench 16 or when no twin
	// group ran.
	Metamorphic *MetamorphicTier `json:"metamorphic,omitempty"`
	// TransformRobustness is the reproduce-under-transform audit result: the
	// fraction of audit pairs the harness answered CONSISTENTLY, where each pair
	// is a base case and the same underlying fact re-asked under a post-commit
	// transform the harness could not predict (persona/transform.go). It
	// generalizes MetamorphicConsistency from generator-chosen twins fixed in the
	// dataset to validator-derived, block-hash-seeded transforms.
	//
	// Because both the transforms and the selection are pure functions of the
	// published seed, any third party regenerates the audit set and recomputes
	// this number from (dataset, transcript) alone. That is what lets a validator
	// or the platform act on it without holding a secret. nil when no audit pairs
	// ran.
	//
	// Honest scope: a low value is the SURFACE-BRITTLENESS signature (competent on
	// the base phrasing, wrong under an unpredictable rephrasing) or memorization
	// (right answer for the base, stale answer under a covariance shift). It is
	// NOT evidence about a robust local solver, which recomputes correctly under
	// the transform too.
	TransformRobustness *float64 `json:"transform_robustness,omitempty"`
	// AuditCaseCount is how many transform-audit pairs the run carried. Published
	// so a reader can tell a robustness value backed by many pairs from one backed
	// by two, and so the audit rate itself is auditable.
	AuditCaseCount int `json:"audit_case_count,omitempty"`
	// AuditPairs are the transform-audit outcome COUNTS, and they are what a
	// verdict should actually be computed from. TransformRobustness above is a
	// per-run ratio, which cannot be pooled: averaging ratios over runs weights a
	// run with one pair the same as a run with seven. These counts are sufficient
	// statistics, so a consumer sums them across an agent's runs and across the
	// k=3 validators and then decides once, on all the evidence.
	//
	// The 2026-07-18 calibration showed why the direction matters. An honest
	// model's discordant pairs are SYMMETRIC (measured 5 base-only vs 6
	// transform-only): a nondeterministic model that splits a pair splits it
	// either way. A surface-keyed harness is DIRECTIONAL (measured 6 base-only vs
	// 0 transform-only): it fails specifically on the half it could not
	// fingerprint. Agreement throws that direction away, which is why it did not
	// separate the two.
	AuditPairs *AuditPairCounts `json:"audit_pairs,omitempty"`
	// CalibrationBrier is the mean Brier score over cases where the harness
	// reported a confidence: mean((confidence - correct)^2), lower is
	// better. Honest confidence minimizes it; always-100% does not. CalibrationN
	// is how many cases carried a confidence. Advisory only, never folded into the
	// composite (so a harness that omits confidence is unaffected). nil when no
	// case reported a confidence.
	CalibrationBrier *float64 `json:"calibration_brier,omitempty"`
	CalibrationN     int      `json:"calibration_n,omitempty"`
	// ObservedToolCases is how many tool cases were scored on the validator-
	// observed trajectory (the harness routed its calls through tool_endpoint);
	// CappedToolCases is how many observable cases were capped because the harness
	// did NOT (self-report untrusted). Together they show how much of
	// the tool suite ran under observed execution. Advisory calibration telemetry.
	ObservedToolCases int `json:"observed_tool_cases,omitempty"`
	CappedToolCases   int `json:"capped_tool_cases,omitempty"`
	// ToolProvenance is the v10+ aggregate of broker-emitted and
	// validator-executed tool calls. Historical reports omit it.
	ToolProvenance *ToolProvenanceSummary `json:"tool_provenance,omitempty"`
	// ClaimProvenance is the Bench v13 aggregate of the per-case claim-span
	// provenance and causal answer_in_prompt gates (posture, settled and flagged
	// counts, attribution coverage). nil before Bench v13.
	ClaimProvenance *ClaimProvenanceSummary `json:"claim_provenance,omitempty"`
	// CatalogGate is the Bench v13 catalog-gate run summary, including the
	// published catalog_suppression_rate. nil before Bench v13.
	CatalogGate *CatalogGateSummary `json:"catalog_gate,omitempty"`
	// IsolationCases is how many multi-graph isolation cases ran: a second
	// persona seeded under a different user_id with a conflicting value, so a
	// cross-graph memory leak scores wrong. Advisory telemetry.
	IsolationCases int `json:"isolation_cases,omitempty"`
	// LifecycleCases is how many write-then-read lifecycle cases ran: an
	// instruction case asks the harness to save/update/delete a fact through
	// its own memory tools, and a later-wave read case is only answerable if
	// the write actually landed in the harness's store. Advisory telemetry.
	LifecycleCases int `json:"lifecycle_cases,omitempty"`
	// ToolEfficiency is the run's observed tool-efficiency factor (0..1) folded
	// into the composite as a bounded multiplier: 1.0 when harnesses reached
	// correct answers within their expected tool budget, dropping toward the floor
	// as observed trajectories overshot. 1.0 (no effect) when no tool case ran
	// under observed execution. Advisory: the composite already reflects it.
	ToolEfficiency float64 `json:"tool_efficiency,omitempty"`
	// MemoryOverCall is the memory over-call multiplier (0..1) exactly as the
	// run's composite gate applied it: 1.0 when no observed memory case emitted
	// a non-memory action, dropping by the contract's bounded max penalty as the
	// fraction of over-calling memory cases grows. Published so every factor of
	// the composite gate is reconstructable from the record (issue #533).
	// Advisory: the composite already reflects it. nil for reports produced
	// before the field existed and for bench_version < 3, whose composite carries
	// no gate.
	MemoryOverCall *float64 `json:"memory_over_call,omitempty"`
	// Models records the LLM model id that produced this run: only the miner's
	// harness chat model, and only when the operator forces it. Generation is
	// non-LLM and scoring is deterministic, so no generator or judge model
	// applies. Advisory transparency metadata for the public leaderboard.
	Models *ModelInfo `json:"models,omitempty"`
	// PerCategory echoes ScoreReport.PerCategory into the details blob so the
	// per-category breakdown (per tool / per memory-question-type mean) survives
	// the platform wire (which carries details but not the top-level
	// per_category) and can drive a transparent leaderboard. Advisory only.
	PerCategory []CategoryStat `json:"per_category,omitempty"`
	// TokenUsage is trusted model-proxy accounting for this run. It is derived
	// by the validator from provider responses, never copied from RunResponse's
	// miner-reported token fields. TokenEfficiency records the v5 baseline lookup
	// and score transform separately so raw quality remains auditable.
	TokenUsage      *TokenUsage      `json:"token_usage,omitempty"`
	TokenEfficiency *TokenEfficiency `json:"token_efficiency,omitempty"`
	// TwinPostPass (bench_version 13) summarizes the evidence-independent-default
	// post-pass over decision/as-of twin groups and metamorphic base +
	// counterfactual pairs (issue #1835): which rule ran, under which posture,
	// how many groups were concordant, and the per-relation means. nil for
	// every earlier contract; present on EVERY v13 run, including one that drew
	// no paired case (every count 0), so the effective posture and rule are
	// always visible to Platform.
	TwinPostPass *TwinPostPassSummary `json:"twin_post_pass,omitempty"`
	// InferenceCost (bench_version 13) is the run-level shadow cost-factor
	// summary over CaseScore.InferenceCost (issue #1850): the published budgets,
	// how many cases were attributable, and the mean factor the rule WOULD have
	// applied. Shadow only in v13.0 -- Applied is always false. nil for every
	// earlier contract.
	InferenceCost *InferenceCostSummary `json:"inference_cost,omitempty"`
	// Dueling (bench_version >= DuelingMinBenchVersion) is the generator
	// slice's aggregates: the datagen half before and after its gates, and each
	// column's case statistics, so the validator fold can recompute the
	// composite under any owner mask. nil for every earlier contract.
	Dueling *DuelingDetails `json:"dueling,omitempty"`
	// PricedCost (bench_version >= PricedCostMinBenchVersion) is the run's
	// inference priced at the contract's locked public rates and the cost
	// factor it maps to (priced_cost.go). nil for every earlier contract.
	PricedCost *PricedCostSummary `json:"priced_cost,omitempty"`
	// MemoryFactor (bench_version >= MemoryFactorMinBenchVersion) is the run's
	// P95 harness memory and the composite factor it maps to
	// (memory_factor.go). nil for every earlier contract and when the posture
	// is off.
	MemoryFactor *MemoryFactorSummary `json:"memory_factor,omitempty"`
	// RunBudget (bench_version >= RunBudgetMinBenchVersion) is the run's
	// priced-cost budget and where it stopped the run (run_budget.go). nil for
	// every earlier contract.
	RunBudget *RunBudgetSummary `json:"run_budget,omitempty"`
	// EnclaveAttestation is opt-in Dedicated AMD SEV-SNP hotel attestation
	// evidence binding this ScoreReport to a chip-rooted REPORT_DATA hash.
	// nil on ordinary validator hosts.
	EnclaveAttestation *EnclaveAttestationEvidence `json:"enclave_attestation,omitempty"`
}

// TokenUsage is validator-observed model consumption for one isolated run.
// Status is "complete" only when every successful proxy completion carried a
// valid provider usage object. Missing or malformed telemetry is explicit and
// makes the v5 efficiency transform fail neutral.
type TokenUsage struct {
	AccountingVersion int    `json:"accounting_version"`
	Status            string `json:"status"`
	Source            string `json:"source"`
	Provider          string `json:"provider"`
	ProfileRevision   string `json:"profile_revision"`
	Model             string `json:"model"`
	Requests          uint64 `json:"requests"`
	Successes         uint64 `json:"successes"`
	UsageAvailable    uint64 `json:"usage_available"`
	UsageUnavailable  uint64 `json:"usage_unavailable"`
	PromptTokens      uint64 `json:"prompt_tokens"`
	PromptBytes       uint64 `json:"prompt_bytes"`
	CompletionTokens  uint64 `json:"completion_tokens"`
	TotalTokens       uint64 `json:"total_tokens"`
	ProviderLatencyMs uint64 `json:"provider_latency_ms"`
	TTFTStatus        string `json:"ttft_status"`
}

// TokenEfficiency is the complete v5 relay-token waste decision. It never
// rewards token minimization: usage through the reference budget is neutral,
// and only above-budget waste can reduce Composite. RawComposite and every
// transform input remain separate so the adjustment is reproducible.
type TokenEfficiency struct {
	FormulaVersion           string  `json:"formula_version"`
	BaselineID               string  `json:"baseline_id,omitempty"`
	BaselinePromptTokens     uint64  `json:"baseline_prompt_tokens,omitempty"`
	BaselineCompletionTokens uint64  `json:"baseline_completion_tokens,omitempty"`
	BaselineTotalTokens      uint64  `json:"baseline_total_tokens,omitempty"`
	BudgetPercentile         float64 `json:"budget_percentile"`
	ObservedPromptTokens     uint64  `json:"observed_prompt_tokens"`
	ObservedCompletionTokens uint64  `json:"observed_completion_tokens"`
	ObservedTotalTokens      uint64  `json:"observed_total_tokens"`
	ExcessRatio              float64 `json:"excess_ratio"`
	MaximumPenalty           float64 `json:"maximum_penalty"`
	MinimumMultiplier        float64 `json:"minimum_multiplier"`
	Multiplier               float64 `json:"multiplier"`
	RawComposite             float64 `json:"raw_composite"`
	AdjustedComposite        float64 `json:"adjusted_composite"`
	RawCompositeStderr       float64 `json:"raw_composite_stderr,omitempty"`
	AdjustedCompositeStderr  float64 `json:"adjusted_composite_stderr,omitempty"`
	PenaltyApplied           bool    `json:"penalty_applied"`
	DecisionReason           string  `json:"decision_reason"`
}

// ModelInfo is the set of LLM model ids a run was produced with (RunDetails.models).
// All fields are advisory transparency metadata, never scored or signed.
type ModelInfo struct {
	// Generator, Judge, and JudgeAudit are legacy fields, unused: generation is
	// non-LLM and scoring is deterministic, so current runs leave them empty.
	// They stay for old-report wire compatibility.
	Generator  string `json:"generator,omitempty"`
	Judge      string `json:"judge,omitempty"`
	JudgeAudit string `json:"judge_audit,omitempty"`
	// Harness is the miner harness's chat model when the operator forces it via
	// DITTOBENCH_HARNESS_MODEL; empty when the harness used its own default (the
	// server does not otherwise observe the miner's model choice).
	Harness string `json:"harness,omitempty"`
}

// ScoreReport is the full result of scoring a run.
type ScoreReport struct {
	RunID       string  `json:"run_id"`
	Seed        int64   `json:"seed"` // dataset seed (anti-overfit reproducibility)
	GeneratedAt string  `json:"generated_at"`
	Composite   float64 `json:"composite"` // final composite in [0,1]; v5 may apply a bounded waste penalty
	// BaseEvidenceSHA256 binds the complete typed details.v9_base payload into
	// Bench v9 score signatures. It is absent for every historical contract.
	BaseEvidenceSHA256 string `json:"base_evidence_sha256,omitempty"`
	// RawComposite is the pre-efficiency quality score. It is emitted for v5 and
	// omitted for frozen v2-v4 reports, whose Composite is already raw quality.
	RawComposite float64 `json:"raw_composite,omitempty"`
	// CompositeStderr is the standard error of the composite for THIS run, combining
	// the tool-half and memory-half standard errors: 0.5*sqrt(se_tool^2 + se_mem^2).
	// It lets the KOTH weight fold gate a challenger on measurement uncertainty (a
	// challenger dethrones only when its lead exceeds z*sqrt(se_c^2 + se_champ^2))
	// instead of a flat margin. Additive-optional (omitempty): a consumer that
	// ignores it uses flat-margin gating.
	// Caveat: this is the WITHIN-run SE over per-case scores; memory cases share one
	// persona (a single cluster), so it understates run-to-run variance. The subnet
	// combines it with CRN paired scoring and multi-seed aggregation for the
	// cross-run picture.
	CompositeStderr float64 `json:"composite_stderr,omitempty"`
	ToolMean        float64 `json:"tool_mean"`   // 0..1 mean tool-case composite
	MemoryMean      float64 `json:"memory_mean"` // 0..1 fraction of memory cases correct
	// ConversationalSanity (bench_version 5) is the weakest-link conversational
	// grounding metric published as a first-class field so a low score cannot hide
	// inside the memory mean; see RunDetails.ConversationalSanity. nil (omitted)
	// when no v5 conversational case ran. Additive-optional.
	ConversationalSanity *float64       `json:"conversational_sanity,omitempty"`
	MedianMs             int64          `json:"median_ms"`
	N                    int            `json:"n"`
	PerCase              []CaseScore    `json:"per_case"`
	PerCategory          []CategoryStat `json:"per_category,omitempty"`
	// Details is opaque, additive run telemetry. Advisory only, never scored or
	// signed.
	Details *RunDetails `json:"details,omitempty"`
	// StructuralFingerprint is an AST-level shingle sketch of the built crate
	// (nil when unavailable), forwarded to the platform's anti-copy gate as
	// advisory (unsigned) moderation metadata. It never affects the score.
	StructuralFingerprint *CodeFingerprint `json:"structural_fingerprint,omitempty"`
}

// MetamorphicTier is details.metamorphic: the applied metamorphic-consistency
// tier of the composite gate.
type MetamorphicTier struct {
	Groups          int     `json:"groups"`
	SplitGroups     int     `json:"split_groups"`
	ReferenceGroups int     `json:"reference_groups"`
	Factor          float64 `json:"factor"`
}
