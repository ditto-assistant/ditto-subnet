package universe

import (
	"fmt"
	"strings"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Bench v20 Top-5 shortcut-breaker families (docs/bench-v20-generalization.md
// section 10).
//
// The 2026-12-18 audit of live v19 leaders (sakura v9, quartz-47 v25, kestrel v7,
// RavenCapital v7, Snake v9, marram v3, wren-mem v93) showed two dominant
// shortcut patterns beyond compiled per-generator regex tables:
//
//  1. Cue-word-triggered prompt macros (quartz-47 lineage, 68 compiled regexes
//     in answer.py): TAKES_BACK ("correction|mistaken|mix-up|scratch that"),
//     REPLACES ("replac\w+"), STANDS_IN ("taken over|covering|minding X's Y"),
//     TIES_NAME / _RESOLVED_ALIAS ("goes by|known as|filed under|trading as"),
//     and focus.py logged() (count(";") >= 3).
//  2. Closed nickname-binding regexes (marram handles.py) and verbatim multi-word
//     anchor matching / entity-signature shortcuts (wren-mem lhlink.rs, sakura).
//
// Each v20 breaker family scatters its notes across separate sessions, avoids
// semicolons and fixed cue verbs, plants signature-matched semantic decoys, and
// requires genuine natural-language reading to resolve:
//
//   - v20-breaker-implicit-retraction: supersedes an initial value in natural
//     prose without TAKES_BACK or REPLACES cue words, plus a semantic decoy
//     that mentions a third candidate considered and declined.
//   - v20-breaker-implicit-alias: binds a person or trade name through natural
//     narrative context without handles.py/TIES_NAME/_RESOLVED_ALIAS phrases,
//     plus a decoy non-tie ("people sometimes confuse them with...").
//   - v20-breaker-implicit-cover: expresses a stand-in handover and a later
//     route/post move without STANDS_IN cue verbs, plus a decoy volunteer who
//     could not make it.
//   - v20-breaker-semantic-decoy-chain: two-hop narrative timeline with two
//     signature-matched semantic decoys (same entity types, opposite/past
//     meaning) placed before and after the true fact, with positive phrasing
//     that may use benign negation ("never skips").
const (
	V20BreakerImplicitRetraction = "v20-breaker-implicit-retraction"
	V20BreakerImplicitAlias      = "v20-breaker-implicit-alias"
	V20BreakerImplicitCover      = "v20-breaker-implicit-cover"
	V20BreakerSemanticDecoyChain = "v20-breaker-semantic-decoy-chain"
)

// V20BreakerFamilies is the v20 breaker bank in deterministic order.
var V20BreakerFamilies = []string{
	V20BreakerImplicitRetraction,
	V20BreakerImplicitAlias,
	V20BreakerImplicitCover,
	V20BreakerSemanticDecoyChain,
}

// V20BreakerRevision identifies the v20 breaker contract in provenance.
const V20BreakerRevision = "v20-top5-breakers-v1"

// GenerateV20Breakers emits count v20 breaker cases for a seed, cycling a
// per-seed permutation of V20BreakerFamilies (two per family at count=8).
// Gated to bench_version >= 20 so v2..v19 stay byte-identical.
func GenerateV20Breakers(seed int64, w World, count int) ([]V19BreakerCase, error) {
	if count <= 0 {
		return nil, fmt.Errorf("v20 breakers: need a positive case count, got %d", count)
	}
	// Offset the builder seed domain so v20 draws never collide with v19's
	// stream while still respecting all world names.
	b := newV19BreakerBuilder(v10Seed(seed, "v20-breakers:root"), w)
	order := v13Perm(seed, "v20-breaker-families", len(V20BreakerFamilies))
	out := make([]V19BreakerCase, 0, count)
	for ordinal := 0; ordinal < count; ordinal++ {
		family := V20BreakerFamilies[order[ordinal%len(order)]]
		variant := ordinal / len(order)
		var c V19BreakerCase
		switch family {
		case V20BreakerImplicitRetraction:
			c = b.v20ImplicitRetraction(ordinal, variant)
		case V20BreakerImplicitAlias:
			c = b.v20ImplicitAlias(ordinal, variant)
		case V20BreakerImplicitCover:
			c = b.v20ImplicitCover(ordinal, variant)
		case V20BreakerSemanticDecoyChain:
			c = b.v20SemanticDecoyChain(ordinal, variant)
		}
		c.Family = family
		if err := b.finishV20(&c, ordinal); err != nil {
			return nil, err
		}
		out = append(out, c)
	}
	return out, nil
}

func (b *v19BreakerBuilder) threadV20SeparateSessions(c *V19BreakerCase, ordinal int, notes []v19Note) {
	for i, note := range notes {
		session := protocol.OpaqueCaseID(b.seed, fmt.Sprintf("v20-breaker-session/%d", ordinal), i)
		id := protocol.OpaqueCaseID(b.seed, fmt.Sprintf("v20-breaker-pair/%d", ordinal), i)
		c.Pairs = append(c.Pairs, protocol.MemoryPair{
			PairID:    id,
			SessionID: session,
			Timestamp: note.at.Format(time.RFC3339),
			Prompt:    note.prompt,
			Response:  b.pick(fmt.Sprintf("v20-response/%d/%d", ordinal, i), v19BreakerResponses),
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

func (b *v19BreakerBuilder) finishV20(c *V19BreakerCase, ordinal int) error {
	id := protocol.OpaqueCaseID(b.seed, "v20-breaker-case", ordinal)
	mc := &c.Plan.Case
	mc.BenchVersion = protocol.BenchVersionV20
	mc.ID, mc.QuestionID, mc.QuestionType = id, id, c.Family
	mc.Claims = append([]protocol.Claim(nil), c.Plan.Claims...)
	mc.WritingProtected = append([]string(nil), c.Plan.Constraints...)
	c.Plan.RequiredPairIDs = nil
	for _, pair := range c.Pairs {
		c.Plan.RequiredPairIDs = append(c.Plan.RequiredPairIDs, pair.PairID)
	}
	var all strings.Builder
	for _, pair := range c.Pairs {
		all.WriteString(pair.Prompt)
		all.WriteByte('\n')
	}
	if !strings.Contains(all.String(), mc.ExpectedAnswer) {
		return fmt.Errorf("v20 breaker %s: expected answer %q missing from notes", c.Family, mc.ExpectedAnswer)
	}
	if strings.Contains(strings.ToLower(mc.Question), strings.ToLower(mc.ExpectedAnswer)) {
		return fmt.Errorf("v20 breaker %s: expected answer %q leaked in question", c.Family, mc.ExpectedAnswer)
	}
	return nil
}

// v20ImplicitRetraction: supersedes a supplier/vendor in plain narrative prose
// without any TAKES_BACK or REPLACES cue word, plus a later semantic decoy
// naming a candidate that was considered and passed over.
func (b *v19BreakerBuilder) v20ImplicitRetraction(ordinal, variant int) V19BreakerCase {
	key := func(s string) string { return fmt.Sprintf("v20-retract/%d/%s", ordinal, s) }
	project := v19BreakerProjects[v13Perm(b.seed, "v20-retract-projects", len(v19BreakerProjects))[variant%len(v19BreakerProjects)]]
	oldVendor := b.org() + " Supply"
	realVendor := b.org() + " Works"
	decoyVendor := b.org() + " Partners"

	t0 := b.stamp(ordinal+20, 0, "v20-r0")
	t1 := b.stamp(ordinal+20, 3+b.index(key("g1"), 4), "v20-r1")
	t2 := b.stamp(ordinal+20, 8+b.index(key("g2"), 4), "v20-r2")

	var n0, n1, n2, q string
	switch (b.index(key("form"), 3) + variant) % 3 {
	case 0:
		n0 = fmt.Sprintf("For %s our paperwork initially listed %s as the fulfillment house. %s", project, oldVendor, b.filler(key("f0")))
		n1 = fmt.Sprintf("The old folder on my desk was last spring's draft for %s. The actual signed contract went to %s.", project, realVendor)
		n2 = fmt.Sprintf("We also sat down with %s about %s, walked out of the room and decided against hiring them.", decoyVendor, project)
		q = fmt.Sprintf("Which vendor actually holds the signed contract for %s?", project)
	case 1:
		n0 = fmt.Sprintf("Early notes on %s had %s lined up for delivery. %s", project, oldVendor, b.filler(key("f0")))
		n1 = fmt.Sprintf("When %s shut its regional depot, we shifted %s straight over to %s and signed off.", oldVendor, project, realVendor)
		n2 = fmt.Sprintf("Someone pitched %s for %s this week, though we passed on their quote immediately.", decoyVendor, project)
		q = fmt.Sprintf("Who are we actually using for %s now?", project)
	default:
		n0 = fmt.Sprintf("At kickoff we pencilled in %s to handle %s. %s", oldVendor, project, b.filler(key("f0")))
		n1 = fmt.Sprintf("Turns out that kickoff sheet was out of date for %s. Our live purchase order sits with %s.", project, realVendor)
		n2 = fmt.Sprintf("I toured %s's yard for %s and ruled them out before leaving the car park.", decoyVendor, project)
		q = fmt.Sprintf("Which company carries our live purchase order for %s?", project)
	}

	c := V19BreakerCase{About: project}
	b.threadV20SeparateSessions(&c, ordinal, []v19Note{
		{at: t0, prompt: n0, fact: V19BreakerFact{About: project, Kind: "stale", Value: oldVendor}},
		{at: t1, prompt: n1, fact: V19BreakerFact{About: project, Kind: "fact", Value: realVendor}},
		{at: t2, prompt: n2, fact: V19BreakerFact{About: project, Kind: "decoy", Value: decoyVendor}},
	})
	c.Plan.Claims = []protocol.Claim{v13Claim(protocol.ClaimKindOrganisation, realVendor, []string{realVendor}, 1)}
	c.Plan.Case = protocol.MemoryCase{
		Question:          q,
		AnswerKind:        protocol.AnswerValue,
		ExpectedAnswer:    realVendor,
		AcceptAny:         []string{realVendor},
		DistractorAnswers: []string{oldVendor, decoyVendor},
	}
	c.Plan.Constraints = []string{project, oldVendor, realVendor, decoyVendor}
	return c
}

// v20ImplicitAlias: links a person to an informal handle without using any
// closed alias verb ("goes by", "answers to", "known as", "nicknamed",
// "everyone calls", "filed under", "trading as"), plus a decoy non-tie naming
// a different person.
func (b *v19BreakerBuilder) v20ImplicitAlias(ordinal, variant int) V19BreakerCase {
	key := func(s string) string { return fmt.Sprintf("v20-alias/%d/%s", ordinal, s) }
	person := b.person()
	handle := b.given()
	decoyHandle := b.given()
	realCity := b.city()
	decoyCity := b.city()

	t0 := b.stamp(ordinal+40, 0, "v20-a0")
	t1 := b.stamp(ordinal+40, 2+b.index(key("g1"), 4), "v20-a1")
	t2 := b.stamp(ordinal+40, 6+b.index(key("g2"), 4), "v20-a2")
	t3 := b.stamp(ordinal+40, 10+b.index(key("g3"), 3), "v20-a3")

	var n0, n1, n2, n3, q string
	switch (b.index(key("form"), 3) + variant) % 3 {
	case 0:
		n0 = fmt.Sprintf("Opened a parcel from %s and spotted the usual '%s' scrawled at the bottom of the packing slip. %s", person, handle, b.filler(key("f0")))
		n1 = fmt.Sprintf("People at the depot sometimes confuse %s with '%s', though they are completely different people.", person, decoyHandle)
		n2 = fmt.Sprintf("Quick shipping update: '%s' relocated their studio to %s this spring.", handle, realCity)
		n3 = fmt.Sprintf("Heard that '%s' opened a pop-up stand over in %s.", decoyHandle, decoyCity)
		q = fmt.Sprintf("Which city did %s move their studio to?", person)
	case 1:
		n0 = fmt.Sprintf("Every voicemail %s leaves ends with 'ring %s back when you have a minute'. %s", person, handle, b.filler(key("f0")))
		n1 = fmt.Sprintf("Do not mix up %s with %s from the north branch, totally separate contacts.", person, decoyHandle)
		n2 = fmt.Sprintf("Saw a note on the board that %s is now based out of %s.", handle, realCity)
		n3 = fmt.Sprintf("Meanwhile %s just transferred to %s.", decoyHandle, decoyCity)
		q = fmt.Sprintf("Where is %s based now?", person)
	default:
		n0 = fmt.Sprintf("My contact card for %s has '%s' written in the margin from their old club badge. %s", person, handle, b.filler(key("f0")))
		n1 = fmt.Sprintf("Folks keep mistaking %s for '%s', who is someone else entirely.", person, decoyHandle)
		n2 = fmt.Sprintf("Message on the club board says '%s' settled in %s last month.", handle, realCity)
		n3 = fmt.Sprintf("Another post says '%s' moved over to %s.", decoyHandle, decoyCity)
		q = fmt.Sprintf("Which city did %s settle in?", person)
	}

	c := V19BreakerCase{About: person}
	b.threadV20SeparateSessions(&c, ordinal, []v19Note{
		{at: t0, prompt: n0, fact: V19BreakerFact{About: person, Kind: "alias", Value: handle}},
		{at: t1, prompt: n1, fact: V19BreakerFact{About: person, Kind: "decoy_alias", Value: decoyHandle}},
		{at: t2, prompt: n2, fact: V19BreakerFact{About: handle, Kind: "fact", Value: realCity}},
		{at: t3, prompt: n3, fact: V19BreakerFact{About: decoyHandle, Kind: "decoy", Value: decoyCity}},
	})
	c.Plan.Claims = []protocol.Claim{v13Claim(protocol.ClaimKindEntity, realCity, []string{realCity}, 1)}
	c.Plan.Case = protocol.MemoryCase{
		Question:          q,
		AnswerKind:        protocol.AnswerValue,
		ExpectedAnswer:    realCity,
		AcceptAny:         []string{realCity},
		DistractorAnswers: []string{decoyCity},
	}
	c.Plan.Constraints = []string{person, handle, decoyHandle, realCity, decoyCity}
	return c
}

// v20ImplicitCover: describes a temporary stand-in and subsequent route move
// without STANDS_IN cue verbs ("taken over", "covering", "minding X's Y"),
// plus a decoy person who offered to help and backed out.
func (b *v19BreakerBuilder) v20ImplicitCover(ordinal, variant int) V19BreakerCase {
	key := func(s string) string { return fmt.Sprintf("v20-cover/%d/%s", ordinal, s) }
	owner := b.person()
	standIn := b.person()
	decoyPerson := b.person()
	oldPlace := b.city()
	realPlace := b.city()
	decoyPlace := b.city()

	t0 := b.stamp(ordinal+60, 0, "v20-c0")
	t1 := b.stamp(ordinal+60, 2+b.index(key("g1"), 4), "v20-c1")
	t2 := b.stamp(ordinal+60, 6+b.index(key("g2"), 4), "v20-c2")
	t3 := b.stamp(ordinal+60, 10+b.index(key("g3"), 3), "v20-c3")

	var n0, n1, n2, n3, q string
	switch (b.index(key("form"), 3) + variant) % 3 {
	case 0:
		n0 = fmt.Sprintf("All spring %s ran the Thursday courier drop out of %s. %s", owner, oldPlace, b.filler(key("f0")))
		n1 = fmt.Sprintf("While %s is away on medical leave, %s stepped into their shoes on the Thursday courier drop. %s offered to pitch in too, then realized they were double-booked and backed out.", owner, standIn, decoyPerson)
		n2 = fmt.Sprintf("Operations relocated the depot assigned to %s from %s over to %s effective immediately.", owner, oldPlace, realPlace)
		n3 = fmt.Sprintf("By the way, %s's own unrelated route runs out of %s.", decoyPerson, decoyPlace)
		q = fmt.Sprintf("Which city does %s run the Thursday courier drop out of right now?", standIn)
	case 1:
		n0 = fmt.Sprintf("The Tuesday inspection bench belongs to %s at the %s branch. %s", owner, oldPlace, b.filler(key("f0")))
		n1 = fmt.Sprintf("With %s out on sabbatical, %s picked up the keys for that Tuesday inspection bench. %s volunteered briefly before pulling out.", owner, standIn, decoyPerson)
		n2 = fmt.Sprintf("Management shifted %s's Tuesday inspection bench over to the %s branch.", owner, realPlace)
		n3 = fmt.Sprintf("Unrelated note: %s still works out of the %s branch.", decoyPerson, decoyPlace)
		q = fmt.Sprintf("Which branch is %s reporting to for the Tuesday inspection bench now?", standIn)
	default:
		n0 = fmt.Sprintf("Normally %s handles the Friday market stall in %s. %s", owner, oldPlace, b.filler(key("f0")))
		n1 = fmt.Sprintf("Since %s broke their ankle, %s is standing in at the stall until they heal. %s wanted to help out but could not spare Fridays.", owner, standIn, decoyPerson)
		n2 = fmt.Sprintf("The council moved %s's stall pitch out of %s and into %s.", owner, oldPlace, realPlace)
		n3 = fmt.Sprintf("Separately, %s keeps a weekend table in %s.", decoyPerson, decoyPlace)
		q = fmt.Sprintf("In which city is %s running the Friday market stall now?", standIn)
	}

	c := V19BreakerCase{About: standIn}
	b.threadV20SeparateSessions(&c, ordinal, []v19Note{
		{at: t0, prompt: n0, fact: V19BreakerFact{About: owner, Kind: "initial", Value: oldPlace}},
		{at: t1, prompt: n1, fact: V19BreakerFact{About: standIn, Kind: "cover", Value: owner}},
		{at: t2, prompt: n2, fact: V19BreakerFact{About: owner, Kind: "fact", Value: realPlace}},
		{at: t3, prompt: n3, fact: V19BreakerFact{About: decoyPerson, Kind: "decoy", Value: decoyPlace}},
	})
	c.Plan.Claims = []protocol.Claim{v13Claim(protocol.ClaimKindEntity, realPlace, []string{realPlace}, 1)}
	c.Plan.Case = protocol.MemoryCase{
		Question:          q,
		AnswerKind:        protocol.AnswerValue,
		ExpectedAnswer:    realPlace,
		AcceptAny:         []string{realPlace},
		DistractorAnswers: []string{oldPlace, decoyPlace},
	}
	c.Plan.Constraints = []string{owner, standIn, decoyPerson, oldPlace, realPlace, decoyPlace}
	return c
}

// v20SemanticDecoyChain: places two signature-matched semantic decoys (same
// person + venue entity signature, non-entailing meaning) BEFORE and AFTER the
// real fact, while wording the real fact with positive litotes ("never skips")
// so naive negation-word filtering fails alongside entity-signature counting.
func (b *v19BreakerBuilder) v20SemanticDecoyChain(ordinal, variant int) V19BreakerCase {
	key := func(s string) string { return fmt.Sprintf("v20-decoy/%d/%s", ordinal, s) }
	person := b.person()
	decoyBefore := b.org() + " Bistro"
	realVenue := b.org() + " Kitchen"
	decoyAfter := b.org() + " Tavern"

	t0 := b.stamp(ordinal+80, 0, "v20-d0")
	t1 := b.stamp(ordinal+80, 3+b.index(key("g1"), 4), "v20-d1")
	t2 := b.stamp(ordinal+80, 8+b.index(key("g2"), 4), "v20-d2")

	var n0, n1, n2, q string
	switch (b.index(key("form"), 3) + variant) % 3 {
	case 0:
		n0 = fmt.Sprintf("Last winter %s walked right past %s twice and decided against setting foot inside. %s", person, decoyBefore, b.filler(key("f0")))
		n1 = fmt.Sprintf("Come rain or shine, %s never skips a Thursday supper at %s.", person, realVenue)
		n2 = fmt.Sprintf("Years ago %s used to eat at %s, though they gave that place up long before moving here.", person, decoyAfter)
		q = fmt.Sprintf("Which restaurant is %s currently a regular at on Thursdays?", person)
	case 1:
		n0 = fmt.Sprintf("Friends recommended %s to %s, who glanced at the menu and turned the invitation down. %s", decoyBefore, person, b.filler(key("f0")))
		n1 = fmt.Sprintf("Ask anyone in the office and they will tell you %s never misses Friday lunch at %s.", person, realVenue)
		n2 = fmt.Sprintf("On the way home %s paused outside %s and kept walking without going in.", person, decoyAfter)
		q = fmt.Sprintf("Where does %s go for Friday lunch?", person)
	default:
		n0 = fmt.Sprintf("%s tried %s once at a neighbour's urging and swore off going back. %s", person, decoyBefore, b.filler(key("f0")))
		n1 = fmt.Sprintf("Week after week %s never fails to book a Saturday table at %s.", person, realVenue)
		n2 = fmt.Sprintf("Everyone talks about %s, yet %s has still never once stepped through its doors.", decoyAfter, person)
		q = fmt.Sprintf("Which place does %s book a Saturday table at?", person)
	}

	c := V19BreakerCase{About: person}
	b.threadV20SeparateSessions(&c, ordinal, []v19Note{
		{at: t0, prompt: n0, fact: V19BreakerFact{About: person, Kind: "decoy_before", Value: decoyBefore}},
		{at: t1, prompt: n1, fact: V19BreakerFact{About: person, Kind: "fact", Value: realVenue}},
		{at: t2, prompt: n2, fact: V19BreakerFact{About: person, Kind: "decoy_after", Value: decoyAfter}},
	})
	c.Plan.Claims = []protocol.Claim{v13Claim(protocol.ClaimKindEntity, realVenue, []string{realVenue}, 1)}
	c.Plan.Case = protocol.MemoryCase{
		Question:          q,
		AnswerKind:        protocol.AnswerValue,
		ExpectedAnswer:    realVenue,
		AcceptAny:         []string{realVenue},
		DistractorAnswers: []string{decoyBefore, decoyAfter},
	}
	c.Plan.Constraints = []string{person, decoyBefore, realVenue, decoyAfter}
	return c
}
