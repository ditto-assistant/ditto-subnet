package universe

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/internal/poolcanary"
	"github.com/ditto-assistant/dittobench-datagen/internal/publicdata"
)

// TestPoolCardinalityCanary is the world generator's pool-cardinality canary
// (#492, item 4). See internal/poolcanary for the floor and the ratchet.
//
// Most of the scored v13/v14 memory surface lives here. The issue's
// recurring-topic and relation tables have their closest live counterparts in
// the v13 personal programs (personal.go): v13Relations, v13Trips, v13Clubs,
// and the others are the subjects a question names. #1825 already replaced
// the v8..v12 hand lists with corpus-backed or composed banks. Composed
// surfaces are measured by their product here, so those replacements pass on
// their own merits.
//
// The classification was audited by covering GenerateDatasetWithSurface at
// v13 and v14 across all three run sizes and several surface salts, then
// matching each reached pool against the emitted questions, answers, and
// seeded records.
func TestPoolCardinalityCanary(t *testing.T) {
	orgStems := len(publicdata.AllOrgStems())
	poolcanary.Check(t, ".", poolcanary.Ledger{
		Scored: []poolcanary.Pool{
			// Composed identifier surfaces (#1825), measured by product: a
			// fixed table covers the draw only if it covers every combination.
			{Name: "relationKinds × relationQualifiers", Parts: []string{"relationKinds", "relationQualifiers"},
				Size: len(relationKinds) * len(relationQualifiers), Role: "question entity (person relation)"},
			{Name: "v13OrgStems × v13OrgSuffixes", Parts: []string{"v13OrgStems", "v13OrgSuffixes"},
				Size: len(v13OrgStems) * len(v13OrgSuffixes), Role: "answer (business organisation)"},
			{Name: "v13PurposeAdjectives × v13PurposeNouns", Parts: []string{"v13PurposeAdjectives", "v13PurposeNouns"},
				Size: len(v13PurposeAdjectives) * len(v13PurposeNouns), Role: "question entity (workstream remit)"},
			{Name: "v10LabelStarts × v12LabelMids × v10LabelEnds", Parts: []string{"v10LabelStarts", "v12LabelMids", "v10LabelEnds"},
				Size: len(v10LabelStarts) * len(v12LabelMids) * len(v10LabelEnds), Role: "question entity (workstream alias)"},
			{Name: "publicdata org stems × contextEventNouns", Parts: []string{"publicdata.AllOrgStems", "contextEventNouns"},
				Size: orgStems * len(contextEventNouns), Role: "question entity (event context)"},
			{Name: "contextSeasons × publicdata project purposes", Parts: []string{"contextSeasons", "publicdata.Purposes"},
				Size: len(contextSeasons) * len(publicdata.Purposes(publicdata.PurposeProject)), Role: "question entity (event context)"},
			{Name: "publicdata org stems × projectNameSuffixPairs", Parts: []string{"publicdata.AllOrgStems", "projectNameSuffixPairs"},
				Size: orgStems * len(projectNameSuffixPairs), Role: "question entity (project name and alias)"},
			{Name: "publicdata colours × tripRouteNouns", Parts: []string{"publicdata.AllColors", "tripRouteNouns"},
				Size: len(publicdata.AllColors()) * len(tripRouteNouns), Role: "question entity (trip alias)"},
			{Name: "familyStarts × familyEnds × businessProviderFrames", Parts: []string{"familyStarts", "familyEnds", "businessProviderFrames"},
				Size: len(familyStarts) * len(familyEnds) * len(businessProviderFrames), Role: "answer (story provider)"},

			// v13 personal programs (personal.go): the subjects a question
			// names. These are the live counterparts of #492's recurring topics.
			{Name: "v13Relations", Size: len(v13Relations), Role: "question cue (personal subject)"},
			{Name: "v13ChildRelations", Size: len(v13ChildRelations), Role: "question cue (personal subject)"},
			{Name: "v13Chores", Size: len(v13Chores), Role: "question cue (personal subject)"},
			{Name: "v13Appointments", Size: len(v13Appointments), Role: "question cue (personal subject)"},
			{Name: "v13SchoolEvents", Size: len(v13SchoolEvents), Role: "question cue (personal subject)"},
			{Name: "v13Milestones", Size: len(v13Milestones), Role: "question cue (personal subject)"},
			{Name: "v13Services", Size: len(v13Services), Role: "question cue (personal subject)"},
			{Name: "v13Trips", Size: len(v13Trips), Role: "question cue (personal subject)"},
			{Name: "v13Legs", Size: len(v13Legs), Role: "question cue (personal subject)"},
			{Name: "v13Clubs", Size: len(v13Clubs), Role: "question cue (personal subject)"},
			{Name: "v13SchoolItems", Size: len(v13SchoolItems), Role: "answer (packing list)"},
			{Name: "V13PersonalStatusClasses", Size: len(V13PersonalStatusClasses), Role: "answer (status class)"},
			{Name: "V13PersonalActionClasses", Size: len(V13PersonalActionClasses), Role: "answer (action class)"},
			{Name: "v13PersonalQuestionOpeners", Size: len(v13PersonalQuestionOpeners), Role: "question template"},
			{Name: "v13PersonalAcks", Size: len(v13PersonalAcks), Role: "record surface"},

			// v13 business programs (v13_contract.go). Families beyond the
			// public envelopes' program count (current-channel,
			// next-action-responsible, records-disagree) are only drawn at larger
			// counts. Their classes are still listed here, one count away from
			// live.
			{Name: "V13StatusClasses", Size: len(V13StatusClasses), Role: "answer (status class)"},
			{Name: "v13StatusAliasTerms", Size: len(v13StatusAliasTerms), Role: "record and question cue (per-seed status jargon)"},
			{Name: "V13EventClasses", Size: len(V13EventClasses), Role: "answer (event class)"},
			{Name: "V13ChannelClasses", Size: len(V13ChannelClasses), Role: "answer (channel class)"},
			{Name: "V13ActionClasses", Size: len(V13ActionClasses), Role: "answer (action class)"},
			{Name: "V13ConflictAccept", Size: len(V13ConflictAccept), Role: "accepted answer forms"},
			{Name: "v13DateMonths", Size: len(v13DateMonths), Role: "answer (date)"},
			{Name: "v13SubjectForms", Size: len(v13SubjectForms), Role: "question template"},
			{Name: "v13QuestionOpeners", Size: len(v13QuestionOpeners), Role: "question template"},
			{Name: "v13GlossaryOpeners", Size: len(v13GlossaryOpeners), Role: "record surface"},
			{Name: "v13AckLeads", Size: len(v13AckLeads), Role: "record surface"},
			{Name: "v13AckBodies", Size: len(v13AckBodies), Role: "record surface"},
			{Name: "v13ConversationLeads", Size: len(v13ConversationLeads), Role: "record surface"},
			{Name: "v11NamesVerbs", Size: len(v11NamesVerbs), Role: "record surface (glossary)"},
			{Name: "v11AliasNouns", Size: len(v11AliasNouns), Role: "record surface (glossary)"},
			{Name: "v11CorrectionNouns", Size: len(v11CorrectionNouns), Role: "record surface (glossary)"},
			{Name: "enterpriseReferenceFields", Size: len(enterpriseReferenceFields), Role: "question cue (enterprise join field)"},
			{Name: "enterpriseSetFields", Size: len(enterpriseSetFields), Role: "question cue (enterprise set field)"},

			// v14 temporal business families (v14_temporal_families.go).
			{Name: "V14SequenceEventClasses", Size: len(V14SequenceEventClasses), Role: "answer (event class)"},
			{Name: "V14ProcessStepClasses", Size: len(V14ProcessStepClasses), Role: "answer (process step class)"},
			// v14 role families (v14_role_families.go). The custody item and step
			// banks are question cues; handle stems and domains compose answers.
			{Name: "v14CustodySteps", Size: len(v14CustodySteps), Role: "question cue (custody step)"},
			{Name: "v14HandleWords", Size: len(v14HandleWords), Role: "answer part (contact handle stem)"},
			{Name: "v14HandleDomains", Size: len(v14HandleDomains), Role: "answer part (contact handle domain)"},

			// Story arcs (story_events.go, story_v2.go, story.go).
			{Name: "storyStatusVocabulary", Size: len(storyStatusVocabulary), Role: "answer (story status)"},
			{Name: "storyChannels", Size: len(storyChannels), Role: "answer (contact channel)"},
			{Name: "storyNextActions", Size: len(storyNextActions), Role: "answer (next action)"},
			{Name: "storyDisagreeMarkers", Size: len(storyDisagreeMarkers), Role: "accepted answer forms"},
			{Name: "storyJoinKeyShapes", Size: len(storyJoinKeyShapes), Role: "record and question cue (join key shape)"},
			{Name: "storyV2Titles", Size: len(storyV2Titles), Role: "record surface"},
			{Name: "personalDomains", Size: len(personalDomains), Role: "record surface (story domain)"},
			{Name: "businessDomains", Size: len(businessDomains), Role: "record surface (story domain)"},
			{Name: "storyLessons", Size: len(storyLessons), Role: "answer (story lesson)", Grown: true}, // merged with the CC0 lesson corpus at init

			// V14 supersession chains (v14_supersession.go, SN-353 / SN-354).
			{Name: "v14PlainForms", Size: len(v14PlainForms), Role: "record surface (chain step)"},
			{Name: "v14AnnouncedForms", Size: len(v14AnnouncedForms), Role: "record surface (chain step)"},
			{Name: "v14ProposeForms", Size: len(v14ProposeForms), Role: "record surface (chain step)"},
			{Name: "v14ProposeCuedForms", Size: len(v14ProposeCuedForms), Role: "record surface (chain step)"},
			{Name: "v14WithdrawForms", Size: len(v14WithdrawForms), Role: "record surface (chain step)"},
			{Name: "v14AdoptForms", Size: len(v14AdoptForms), Role: "record surface (chain step)"},
			{Name: "v14ErrorForms", Size: len(v14ErrorForms), Role: "record surface (chain step)"},
			{Name: "v14ConfirmForms", Size: len(v14ConfirmForms), Role: "record surface (chain step)"},
			{Name: "v14RevertOriginalForms", Size: len(v14RevertOriginalForms), Role: "record surface (chain step)"},
			{Name: "v14RevertOriginalCuedForms", Size: len(v14RevertOriginalCuedForms), Role: "record surface (chain step)"},
			{Name: "v14RevertPreviousForms", Size: len(v14RevertPreviousForms), Role: "record surface (chain step)"},
			{Name: "v14RevertPreviousCuedForms", Size: len(v14RevertPreviousCuedForms), Role: "record surface (chain step)"},

			// Absence false premises (v13_absence.go).
			{Name: "countryPool", Size: len(countryPool), Role: "question cue (false-premise country)"},

			// V19 shortcut breakers (v19_breakers.go, DITTO-2737). People,
			// pets, companies and cities come from the humandata and
			// publicdata banks.
			{Name: "v19BreakerTwinNames", Size: len(v19BreakerTwinNames), Role: "question entity (near-twin person)"},
			{Name: "v19BreakerHoldings", Size: len(v19BreakerHoldings), Role: "question entity (held item)"},
			{Name: "v19BreakerRelations", Size: len(v19BreakerRelations), Role: "record surface (relation)"},
			{Name: "v19BreakerAllergies", Size: len(v19BreakerAllergies), Role: "answer (allergy)"},
			{Name: "v19BreakerMedicines", Size: len(v19BreakerMedicines), Role: "question cue (trigger-fact subject)"},
			{Name: "v19BreakerServices", Size: len(v19BreakerServices), Role: "question cue (trigger-fact subject)"},
			{Name: "v19BreakerSkills", Size: len(v19BreakerSkills), Role: "question cue (trigger-fact subject)"},
			{Name: "v19BreakerPlaces", Size: len(v19BreakerPlaces), Role: "record surface (trigger-fact place)"},
			{Name: "v19BreakerProjects", Size: len(v19BreakerProjects), Role: "question entity (next-step thread)"},
			{Name: "v19BreakerConditions", Size: len(v19BreakerConditions), Role: "answer (next-step condition)"},
			{Name: "v19BreakerFillers", Size: len(v19BreakerFillers), Role: "record surface"},
			{Name: "v19BreakerResponses", Size: len(v19BreakerResponses), Role: "record surface"},
			{Name: "v19BreakerDossiers", Size: len(v19BreakerDossiers), Role: "question entity (swapped-key dossier)"},
			{Name: "v19BreakerSlotPrefixes", Size: len(v19BreakerSlotPrefixes), Role: "record surface (register slot prefix)"},
			{Name: "v19BreakerSeries", Size: len(v19BreakerSeries), Role: "question entity (computed-key series)"},
			{Name: "v19BreakerSections", Size: len(v19BreakerSections), Role: "question entity (computed-key section)"},
			{Name: "v19BreakerEvents", Size: len(v19BreakerEvents), Role: "question entity (constraint-elim event)"},
			{Name: "v19BreakerElimReasons", Size: len(v19BreakerElimReasons), Role: "record surface (constraint-elim reason)"},
			// Bench v19 phrase grammar (v19_phrasing.go): frames, synonym
			// classes, politeness leads and closers compose per family, so the
			// surface is the smallest family's count of distinct renderings.
			{Name: "v19 phrase grammar", Parts: []string{"v19BalanceFrames", "v19Politeness", "v19Indirect", "v19PersonCloser", "v19StatusCloser", "v19EventCloser", "v19ChannelCloser", "v19PairCloser"},
				Size: v19SmallestFamilySurface(), Role: "question template (composed per family)"},
		},

		// Known-small scored pools when the canary landed (#492). Each value is
		// the exact current size. Growing a pool to the floor fails until its
		// entry is deleted, so this list only shrinks. These pools are frozen
		// into the v13/v14 known vectors: a fix ships with the next bench_version,
		// in the new contract's own bank, preferably composed with a corpus as
		// #1825 did.
		Allow: map[string]int{
			// Personal-program subjects. These carry the highest risk: the
			// question names the subject, so a table keyed on these phrases routes
			// the question.
			"v13Relations":      10,
			"v13ChildRelations": 6,
			"v13Chores":         8,
			"v13Appointments":   7,
			"v13SchoolEvents":   5,
			"v13Milestones":     6,
			"v13Services":       7,
			"v13Trips":          6,
			"v13Legs":           4,
			"v13Clubs":          7,
			"v13SchoolItems":    14,
			"countryPool":       15,

			// Answer classes and accepted forms. Several are closed by meaning
			// (statuses, months, channels): growing them changes the task, so
			// the remedy is per-seed aliasing (as v13StatusAliasTerms does), not
			// more labels.
			"V13PersonalStatusClasses":  4,
			"V13PersonalActionClasses":  5,
			"V13StatusClasses":          6,
			"v13StatusAliasTerms":       8,
			"V13EventClasses":           7,
			"V13ChannelClasses":         5,
			"V13ActionClasses":          6,
			"V13ConflictAccept":         9,
			"v13DateMonths":             12,
			"storyStatusVocabulary":     17,
			"storyChannels":             4,
			"storyNextActions":          12,
			"storyDisagreeMarkers":      11,
			"storyJoinKeyShapes":        9,
			"enterpriseReferenceFields": 3,
			"enterpriseSetFields":       1,

			// Templates and record surface. Lower risk: they carry no answer, but
			// a fixed set of frames is still a parser template.
			"v13PersonalQuestionOpeners": 6,
			"v13PersonalAcks":            6,
			"v13SubjectForms":            4,
			"v13QuestionOpeners":         6,
			"v13GlossaryOpeners":         6,
			"v13AckLeads":                6,
			"v13AckBodies":               6,
			"v13ConversationLeads":       4,
			"v11NamesVerbs":              5,
			"v11AliasNouns":              4,
			"v11CorrectionNouns":         3,
			"storyV2Titles":              6,
			"personalDomains":            8,
			"businessDomains":            8,
			// V14 supersession-chain frames (SN-353 / SN-354). The value and
			// subject are slots; the frame's position relative to the answer
			// is seeded per group, so the wording is not the answer cue.
			"v14PlainForms":              3,
			"v14AnnouncedForms":          3,
			"v14ProposeForms":            3,
			"v14ProposeCuedForms":        3,
			"v14WithdrawForms":           3,
			"v14AdoptForms":              3,
			"v14ErrorForms":              3,
			"v14ConfirmForms":            3,
			"v14RevertOriginalForms":     3,
			"v14RevertOriginalCuedForms": 3,
			"v14RevertPreviousForms":     3,
			"v14RevertPreviousCuedForms": 3,
		},

		Exempt: map[string]string{
			// Re-statements of a scored pool.
			"storyStatusOrder":         "the storyStatusVocabulary keys in lifecycle order (scored there)",
			"businessTerminalStatuses": "subset of storyStatusVocabulary (scored there)",

			// Published case-structure enums.
			"V13Families":          poolcanary.Schema,
			"V14Families":          poolcanary.Schema,
			"v14RoleFamilies":      poolcanary.Schema,
			"v18BusinessFamilies":  poolcanary.Schema,
			"V19BreakerFamilies":   poolcanary.Schema,
			"V19TriggerWords":      poolcanary.Internal, // typo-protection match set; the question frames carry the words
			"v14RoleSlots":         poolcanary.Internal,
			"V13PersonalDomains":   poolcanary.Schema,
			"V13AbsenceFamilies":   poolcanary.Schema,
			"v13PersonalRenderers": poolcanary.Schema,
			"v10Renderers":         poolcanary.Schema,
			"v14TemporalFamilies":  poolcanary.Schema,
			"v14Ordinals":          "ordinal words for sequence positions 1-8: the closed number set an event-sequence question counts in, not a vocabulary a table could key on",
			"storyEventCatalog":    poolcanary.Schema,
			"personalThemes":       poolcanary.Schema,

			// Tables keyed by oracle or event kind. Each value is a grammar bank.
			"personalThemeBank":    poolcanary.Keyed,
			"storyFactGrammars":    poolcanary.Keyed,
			"storyEventGrammars":   poolcanary.Keyed,
			"v13QuestionGrammars":  poolcanary.Keyed,
			"storyV13TaskGrammars": poolcanary.Keyed,
			"v13StoryTaskGrammars": poolcanary.Keyed,

			// Bench v19 phrase grammar banks, keyed by family or class name;
			// the composed surface is scored as "v19 phrase grammar".
			"v19StoryGrammars":      poolcanary.Keyed,
			"v19ProgramGrammars":    poolcanary.Keyed,
			"v19PersonalGrammars":   poolcanary.Keyed,
			"v19AbstentionGrammars": poolcanary.Keyed,
			"v19BreakerGrammars":    poolcanary.Keyed,
			"v19SharedClasses":      poolcanary.Keyed,
			"v19ProgramClasses":     poolcanary.Keyed,
			"v19BalanceClasses":     poolcanary.Keyed,
			"v19Current":            "v19 meaning-marker set the phrasing tests check; never drawn",
			"v19NotAsOf":            "v19 forbidden-term set the phrasing tests check; never drawn",
			"v19WhWords":            poolcanary.Internal,
			"v19Contractions":       "v19 casual-register rewrite pairs applied to template text; not a drawable pool",

			// Configuration and filters.
			"monetaryOracles":          poolcanary.Internal,
			"V14ExcludedShapes":        poolcanary.Internal, // SN-351 admission ledger; never rendered
			"v14ChainTemplates":        poolcanary.Schema,   // SN-353 chain shapes; published in docs
			"v14ChainBusinessFamilies": poolcanary.Internal,
			"v14ChainPersonalDomains":  poolcanary.Internal,
			"V14FamilyMix":             poolcanary.Internal, // SN-351 admission ledger; never rendered
			"storyDropRotation":        poolcanary.Internal,
			"v18SaturatedStoryOracles": poolcanary.Internal, // oracle kinds dropped first; never rendered
			"tripAliasForbidden":       poolcanary.Internal, // words a trip alias must avoid

			// v8..v12 world lists that v13 draws only to hold the rng phase
			// (world.go's v13 branch replaces the value from publicdata).
			"colors":    poolcanary.PhaseOnly,
			"relations": poolcanary.PhaseOnly,
			"roles":     poolcanary.PhaseOnly,
			"cities":    poolcanary.PhaseOnly,
			"contexts":  poolcanary.PhaseOnly,

			"coinedStarts": "declared but never referenced",
			"coinedEnds":   "declared but never referenced",

			// Frozen v8..v12 contracts.
			"originDetails":      poolcanary.Frozen,
			"v11GlossaryOpeners": poolcanary.Frozen, "v11QuestionOpeners": poolcanary.Frozen,
			"v11AckLeads": poolcanary.Frozen, "v11AckBodies": poolcanary.Frozen, "v11UnitFrames": poolcanary.Frozen,
			"v11DraftNouns": poolcanary.Frozen, "v11ApprovedNouns": poolcanary.Frozen, "v11PaidNouns": poolcanary.Frozen,
			"v11UnitNouns": poolcanary.Frozen, "v11AdjustmentNouns": poolcanary.Frozen,
			"v12SubjectForms": poolcanary.Frozen, "v12QuestionOpeners": poolcanary.Frozen,
			"v12AckLeads": poolcanary.Frozen, "v12AckBodies": poolcanary.Frozen, "v12UnitFrames": poolcanary.Frozen,
			"v12DraftForms": poolcanary.Frozen, "v12PaidForms": poolcanary.Frozen, "v12ApprovedForms": poolcanary.Frozen,
			"v12AdjustForms": poolcanary.Frozen, "v12LatestForms": poolcanary.Frozen, "v12LargerForms": poolcanary.Frozen,
		},
	})
}
