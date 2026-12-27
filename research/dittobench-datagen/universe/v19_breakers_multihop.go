package universe

import (
	"fmt"
	"strings"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Multi-hop retrieval and constraint-synthesis breaker families for bench v19.
//
// Each case scatters its notes across SEPARATE sessions so a harness cannot
// group evidence by SessionID, and target answer records deliberately omit the
// question's topic words so single-hop BM25 or dense retrieval cannot fetch
// the answer directly:
//
//   - v19-breaker-swapped-key: latent register indirection across 4 sessions.
//     Note 1 maps Subject -> Code A; Note 2 holds a stale distractor under
//     Code A; Note 3 is an audit redirect Code A -> Code B; Note 4 holds the
//     true answer under Code B with zero mention of Subject.
//   - v19-breaker-computed-key: indexed-offset arithmetic key indirection
//     across 4 sessions. Note 1 gives a starting catalog number (base) and an
//     ordered 7-item list (1st item = base, 2nd = base+1, ...); Notes 2-4 are
//     topic-free catalog cards for base+pos-1 (distractor), base+pos (answer),
//     and base+pos+1 (distractor).
//   - v19-breaker-constraint-elim: 3-session cross-note constraint elimination.
//     Note 1 lists four shortlist candidates; Note 2 eliminates two; Note 3
//     eliminates a third and says "going with whoever is left" without naming
//     the survivor. Eliminated candidates appear more recently (recency trap)
//     and are explicit distractors.

const (
	V19BreakerSwappedKey     = "v19-breaker-swapped-key"
	V19BreakerComputedKey    = "v19-breaker-computed-key"
	V19BreakerConstraintElim = "v19-breaker-constraint-elim"
)

// threadSeparateSessions renders each note into its own independent session so
// no harness can rely on SessionID co-location to gather multi-hop evidence.
func (b *v19BreakerBuilder) threadSeparateSessions(c *V19BreakerCase, ordinal int, notes []v19Note) {
	for i, note := range notes {
		session := protocol.OpaqueCaseID(b.seed, fmt.Sprintf("v19-breaker-session/%d", ordinal), i)
		id := protocol.OpaqueCaseID(b.seed, fmt.Sprintf("v19-breaker-pair/%d", ordinal), i)
		c.Pairs = append(c.Pairs, protocol.MemoryPair{
			PairID:    id,
			SessionID: session,
			Timestamp: note.at.Format(time.RFC3339),
			Prompt:    note.prompt,
			Response:  b.pick(fmt.Sprintf("response/%d/%d", ordinal, i), v19BreakerResponses),
		})
		for _, fact := range append([]V19BreakerFact{note.fact}, note.facts...) {
			if fact.Kind == "" {
				continue
			}
			fact.PairID, fact.Saved = id, note.at
			if fact.Effective.IsZero() {
				fact.Effective = note.at
			}
			c.Facts = append(c.Facts, fact)
		}
	}
}

// swappedKey: 2-hop latent register indirection (Subject -> Code A -> Code B -> Answer)
// with a stale Code A distractor card and zero topic overlap on the Code B card.
func (b *v19BreakerBuilder) swappedKey(ordinal, variant int) V19BreakerCase {
	key := func(s string) string { return fmt.Sprintf("swapped/%d/%s", ordinal, s) }
	dossier := v19BreakerDossiers[v13Perm(b.seed, "v19-swapped-dossiers", len(v19BreakerDossiers))[variant%len(v19BreakerDossiers)]]
	prefixes := v13Perm(b.seed, key("prefix"), len(v19BreakerSlotPrefixes))
	nums := v13Perm(b.seed, key("num"), 80)
	codeA := fmt.Sprintf("%s-%d", v19BreakerSlotPrefixes[prefixes[0]], 11+nums[0])
	codeB := fmt.Sprintf("%s-%d", v19BreakerSlotPrefixes[prefixes[1]], 11+nums[1])
	staleHolder := b.person()
	realHolder := b.person()
	extraCode := fmt.Sprintf("%s-%d", v19BreakerSlotPrefixes[prefixes[2]], 11+nums[2])
	extraHolder := b.person()

	t0 := b.stamp(ordinal, 0, "index")
	t1 := b.stamp(ordinal, 2+b.index(key("g1"), 3), "stale")
	t2 := b.stamp(ordinal, 6+b.index(key("g2"), 4), "audit")
	t3 := b.stamp(ordinal, 11+b.index(key("g3"), 4), "target")

	c := V19BreakerCase{About: dossier}
	b.threadSeparateSessions(&c, ordinal, []v19Note{
		{
			at:     t0,
			prompt: fmt.Sprintf("Intake log: filed %s under register slot %s. %s", dossier, codeA, b.filler(key("f0"))),
			fact:   V19BreakerFact{About: dossier, Kind: "alias", Value: codeA},
		},
		{
			at:     t1,
			prompt: fmt.Sprintf("Archive register card %s: custodian %s. Also noted card %s: custodian %s.", codeA, staleHolder, extraCode, extraHolder),
			fact:   V19BreakerFact{About: codeA, Kind: "register", Value: staleHolder},
		},
		{
			at:     t2,
			prompt: fmt.Sprintf("Quarterly filing audit: every dossier previously indexed under slot %s was reassigned to slot %s; disregard the old %s register card. %s", codeA, codeB, codeA, b.filler(key("f2"))),
			fact:   V19BreakerFact{About: codeA, Kind: "redirect", Value: codeB},
		},
		{
			at:     t3,
			prompt: fmt.Sprintf("Archive register card %s: custodian %s.", codeB, realHolder),
			fact:   V19BreakerFact{About: codeB, Kind: "register", Value: realHolder},
		},
	})

	question := V19Phrase(V19PhraseBreakerSwappedKey, b.seed, fmt.Sprintf("swapped:%d:%d", ordinal, variant), V19Slots{"dossier": dossier})
	c.Plan.Claims = []protocol.Claim{v13Claim(protocol.ClaimKindPerson, realHolder, []string{realHolder}, 1)}
	c.Plan.Case = protocol.MemoryCase{
		Question:          question,
		AnswerKind:        protocol.AnswerValue,
		ExpectedAnswer:    realHolder,
		AcceptAny:         []string{realHolder},
		DistractorAnswers: []string{staleHolder, extraHolder},
	}
	c.Plan.Constraints = []string{dossier, codeA, codeB, staleHolder, realHolder, extraCode, extraHolder}
	return c
}

// computedKey: indexed-offset arithmetic key indirection. Note 1 defines a
// starting catalog number (1st item = base, 2nd = base+1, ...) over a 7-item
// list; separate-session catalog cards hold base+pos-1 (distractor), base+pos
// (answer), and base+pos+1 (distractor) with zero mention of the series or
// section name.
func (b *v19BreakerBuilder) computedKey(ordinal, variant int) V19BreakerCase {
	key := func(s string) string { return fmt.Sprintf("computed/%d/%s", ordinal, s) }
	series := v19BreakerSeries[v13Perm(b.seed, "v19-computed-series", len(v19BreakerSeries))[variant%len(v19BreakerSeries)]]
	secPerm := v13Perm(b.seed, key("secs"), len(v19BreakerSections))
	const listLen = 7
	sections := make([]string, listLen)
	for i := 0; i < listLen; i++ {
		sections[i] = v19BreakerSections[secPerm[i]]
	}
	// Target position in [2..5] (0-indexed) so both pos-1 and pos+1 exist and
	// are non-trivial offsets from the start of the list.
	pos := 2 + b.index(key("pos"), 4)
	base := 310400 + 137*b.index(key("base"), 4000)
	prevCode := fmt.Sprintf("%d", base+pos-1)
	targetCode := fmt.Sprintf("%d", base+pos)
	nextCode := fmt.Sprintf("%d", base+pos+1)

	prevLead := b.person()
	targetLead := b.person()
	nextLead := b.person()

	t0 := b.stamp(ordinal, 0, "index")
	t1 := b.stamp(ordinal, 2+b.index(key("g1"), 3), "prev")
	t2 := b.stamp(ordinal, 5+b.index(key("g2"), 3), "target")
	t3 := b.stamp(ordinal, 8+b.index(key("g3"), 3), "next")

	targetSection := sections[pos]
	c := V19BreakerCase{About: series + ":" + targetSection}
	b.threadSeparateSessions(&c, ordinal, []v19Note{
		{
			at: t0,
			prompt: fmt.Sprintf(
				"Numbering rule for %s: catalog numbers start at %d for the 1st listed section and increase by 1 for each following section in order: %s. %s",
				series, base, strings.Join(sections, ", "), b.filler(key("f0")),
			),
			fact: V19BreakerFact{About: c.About, Kind: "computed_target", Value: targetCode},
			facts: []V19BreakerFact{
				{About: c.About, Kind: "computed_prev", Value: prevCode},
				{About: c.About, Kind: "computed_next", Value: nextCode},
			},
		},
		{
			at:     t1,
			prompt: fmt.Sprintf("Catalog entry %s: assigned lead %s.", prevCode, prevLead),
			fact:   V19BreakerFact{About: prevCode, Kind: "catalog", Value: prevLead},
		},
		{
			at:     t2,
			prompt: fmt.Sprintf("Catalog entry %s: assigned lead %s.", targetCode, targetLead),
			fact:   V19BreakerFact{About: targetCode, Kind: "catalog", Value: targetLead},
		},
		{
			at:     t3,
			prompt: fmt.Sprintf("Catalog entry %s: assigned lead %s.", nextCode, nextLead),
			fact:   V19BreakerFact{About: nextCode, Kind: "catalog", Value: nextLead},
		},
	})

	question := V19Phrase(V19PhraseBreakerComputedKey, b.seed, fmt.Sprintf("computed:%d:%d", ordinal, variant), V19Slots{"series": series, "section": targetSection})
	c.Plan.Claims = []protocol.Claim{v13Claim(protocol.ClaimKindPerson, targetLead, []string{targetLead}, 1)}
	c.Plan.Case = protocol.MemoryCase{
		Question:          question,
		AnswerKind:        protocol.AnswerValue,
		ExpectedAnswer:    targetLead,
		AcceptAny:         []string{targetLead},
		DistractorAnswers: []string{prevLead, nextLead},
	}
	c.Plan.Constraints = append([]string{series, targetSection, fmt.Sprintf("%d", base), prevCode, targetCode, nextCode, prevLead, targetLead, nextLead}, sections...)
	return c
}

// constraintElim: 3-session cross-note constraint elimination over a 4-option
// personal shortlist. Eliminated candidates appear more recently (recency trap)
// and are explicit distractors; the final note never repeats the survivor's
// name.
func (b *v19BreakerBuilder) constraintElim(ordinal, variant int) V19BreakerCase {
	key := func(s string) string { return fmt.Sprintf("elim/%d/%s", ordinal, s) }
	ev := v19BreakerEvents[v13Perm(b.seed, "v19-elim-events", len(v19BreakerEvents))[variant%len(v19BreakerEvents)]]
	// Draw 4 distinct organization candidates (using unique trade suffixes from the event).
	cands := make([]string, 4)
	for i := 0; i < 4; i++ {
		cands[i] = b.org() + " " + ev.trade
	}
	// Shuffle presentation order in Note 1 so the survivor isn't always last.
	order := v13Perm(b.seed, key("order"), 4)
	listed := []string{cands[order[0]], cands[order[1]], cands[order[2]], cands[order[3]]}
	elim0, elim1, elim2, survivor := cands[0], cands[1], cands[2], cands[3]

	reasons := v13Perm(b.seed, key("reasons"), len(v19BreakerElimReasons))
	r0 := v19BreakerElimReasons[reasons[0]]
	r1 := v19BreakerElimReasons[reasons[1]]
	r2 := v19BreakerElimReasons[reasons[2]]

	t0 := b.stamp(ordinal, 0, "shortlist")
	t1 := b.stamp(ordinal, 2+b.index(key("g1"), 3), "drop1")
	t2 := b.stamp(ordinal, 6+b.index(key("g2"), 4), "drop2")

	c := V19BreakerCase{About: ev.event}
	b.threadSeparateSessions(&c, ordinal, []v19Note{
		{
			at: t0,
			prompt: fmt.Sprintf(
				"Shortlisted four options for %s: %s, %s, %s, and %s. %s",
				ev.event, listed[0], listed[1], listed[2], listed[3], b.filler(key("f0")),
			),
			fact: V19BreakerFact{About: ev.event, Kind: "shortlist", Value: listed[0]},
			facts: []V19BreakerFact{
				{About: ev.event, Kind: "shortlist", Value: listed[1]},
				{About: ev.event, Kind: "shortlist", Value: listed[2]},
				{About: ev.event, Kind: "shortlist", Value: listed[3]},
			},
		},
		{
			at: t1,
			prompt: fmt.Sprintf(
				"Update on %s: %s %s, and %s %s, so both are off the shortlist. %s",
				ev.event, elim0, r0, elim1, r1, b.filler(key("f1")),
			),
			fact:  V19BreakerFact{About: ev.event, Kind: "eliminate", Value: elim0},
			facts: []V19BreakerFact{{About: ev.event, Kind: "eliminate", Value: elim1}},
		},
		{
			at: t2,
			prompt: fmt.Sprintf(
				"Heard back about %s: %s %s, so they are ruled out too. We will go with whichever option is left from the original shortlist. %s",
				ev.event, elim2, r2, b.filler(key("f2")),
			),
			fact: V19BreakerFact{About: ev.event, Kind: "eliminate", Value: elim2},
		},
	})

	question := V19Phrase(V19PhraseBreakerConstraintElim, b.seed, fmt.Sprintf("elim:%d:%d", ordinal, variant), V19Slots{"event": ev.event})
	c.Plan.Claims = []protocol.Claim{v13Claim(protocol.ClaimKindOrganisation, survivor, []string{survivor}, 1)}
	c.Plan.Case = protocol.MemoryCase{
		Question:          question,
		AnswerKind:        protocol.AnswerValue,
		ExpectedAnswer:    survivor,
		AcceptAny:         []string{survivor},
		DistractorAnswers: []string{elim0, elim1, elim2},
	}
	c.Plan.Constraints = []string{ev.event, elim0, elim1, elim2, survivor}
	return c
}

var v19BreakerDossiers = []string{
	"the Birchwood valuation dossier", "the coastal culvert permit pack", "the north-wing asbestos survey",
	"the turbine warranty binder", "the heritage facade drawings", "the customs bond ledger",
	"the substation easement file", "the cold-chain calibration log", "the municipal grant audit pack",
	"the timber provenance certificate", "the harbor dredging tender", "the kiln emissions dossier",
	"the quarry blast schedule", "the telemetry escrow file", "the rail-siding lease addendum",
	"the cleanroom validation binder", "the packaging compliance pack", "the borehole hydrology report",
	"the foundry safety clearance", "the solar inverter spec sheet", "the customs tariff ruling",
	"the spillway inspection file", "the freight claims register", "the acoustic impact dossier",
}

var v19BreakerSlotPrefixes = []string{
	"BX", "CR", "DK", "FN", "GR", "HL", "JN", "KT", "LM", "MN", "NV", "PR",
	"QR", "RV", "ST", "TR", "VN", "WK", "XN", "ZL", "BR", "CL", "DR", "FL",
}

var v19BreakerSeries = []string{
	"the autumn compliance ledger", "the regional depot directory", "the annual QA bench register",
	"the fleet maintenance index", "the studio gear manifest", "the field sampling catalog",
	"the supplier inspection log", "the municipal bid register", "the lab instrument roster",
	"the warehouse bay schedule", "the coastal survey index", "the archive transfer catalog",
	"the plant overhaul roster", "the winter parts registry", "the contract review docket",
	"the customs clearance index", "the safety drill roster", "the grant milestone ledger",
	"the network rack inventory", "the print-run proof catalog", "the cold-storage lot index",
	"the timber grading ledger", "the utility meter docket", "the site access registry",
}

var v19BreakerSections = []string{
	"acoustics", "ballast", "cabins", "drainage", "enclosures", "fasteners", "gaskets", "hydraulics",
	"insulation", "joinery", "keyways", "lighting", "manifolds", "nozzles", "optics", "pumps",
	"quarry", "rigging", "seals", "turbines", "valves", "wiring", "anchors", "bearings",
	"conduits", "dampers",
}

var v19BreakerEvents = []struct{ event, trade string }{
	{"the anniversary dinner", "Catering"},
	{"the garden studio build", "Builders"},
	{"the roof slate repair", "Roofing"},
	{"the cello tuition", "Music Studio"},
	{"the kitchen rewire", "Electrics"},
	{"the autumn removal", "Removals"},
	{"the driveway paving", "Surfacing"},
	{"the loft insulation job", "Insulation"},
	{"the family portrait shoot", "Photography"},
	{"the boiler swap", "Heating"},
	{"the bathroom retiling", "Tiling"},
	{"the conservatory glazing", "Glazing"},
	{"the weekend dog boarding", "Kennels"},
	{"the hallway plastering", "Plastering"},
	{"the patio pergola build", "Joinery"},
	{"the stair carpet fitting", "Flooring"},
	{"the attic clearance", "Clearance"},
	{"the stone wall repointing", "Masonry"},
	{"the birthday marquee hire", "Events"},
	{"the piano tuning visit", "Pianos"},
	{"the pond pump overhaul", "Landscaping"},
	{"the sash window draft-proofing", "Carpentry"},
	{"the solar panel clean", "Maintenance"},
	{"the garage door replacement", "Doors"},
}

var v19BreakerElimReasons = []string{
	"is booked solid through next month",
	"came back well over our budget",
	"does not cover our postcode anymore",
	"had a scheduling clash on that weekend",
	"needs a six-week lead time we do not have",
	"stopped taking residential jobs this quarter",
	"could not guarantee the completion date",
	"requires full payment up front",
	"lost their lead technician and paused bookings",
	"quoted double the other estimates",
	"cannot supply the materials in time",
	"asked to push the date back by a month",
	"does not carry the required insurance certificate",
	"will be closed for staff leave that week",
	"only handles commercial sites now",
	"dropped out after seeing the access stairs",
	"could not fit our weekend window",
	"raised their call-out fee past our cap",
	"refused to include disposal in the quote",
	"had a van breakdown and cancelled new bookings",
	"never replied to our follow-up call",
	"stopped offering the shorter package we need",
	"requires a minimum order twice our size",
	"moved their workshop out of the county",
}
