package pobipack

import (
	"fmt"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Multi-hop relational chain (PoBI family 5:
// multi-hop-relational-chain-and-deep-padding).
//
// Constructs parameterized 2-to-8-hop possessive relational chains across a
// personal-memory social graph ending in a typed terminal attribute (pet,
// sailboat, cottage, violin, bookstore, orchard, café, bicycle, ceramic
// studio, observatory), with:
//   - Deterministic largest-remainder difficulty planning (PlanCounts) across
//     hop depths 2..8.
//   - Cycle prevention and token/word-overlap prevention (`mhOverlaps`) plus
//     substring-disjoint entity and terminal value pools.
//   - Gender-consistent name partitioning (M/F/U) with structural chain rules
//     (no sibling past hop 1, no spouse-after-spouse).
//   - Penultimate-hop and alternate-branch near-miss distractors in the same
//     terminal category, plus same-category declared distractors and dump guards.
//   - Decoupled-RNG deep-history padding lives in deeppad.go so padding scales
//     conversation length toward ~1,990 turns without perturbing chain logic.

// MultiHopRelation models one directed social edge between two people.
type MultiHopRelation struct {
	Label      string
	TargetSex  byte // 'M', 'F', or 'U' (any)
	IsSibling  bool
	IsSpouse   bool
	LinkPhrase []string
}

type mhPerson struct {
	name string
	sex  byte // 'M' or 'F'
}

type mhAttrSpec struct {
	kind      string
	noun      string
	factForms []string
	askForms  []string
	values    []string
}

// mhOverlaps reports whether two strings share any normalized word (>= 3 chars)
// or whether one is a case-insensitive substring of the other.
func mhOverlaps(a, b string) bool {
	la, lb := strings.ToLower(strings.TrimSpace(a)), strings.ToLower(strings.TrimSpace(b))
	if la == "" || lb == "" {
		return false
	}
	if strings.Contains(la, lb) || strings.Contains(lb, la) {
		return true
	}
	wa := mhSignificantWords(la)
	wb := mhSignificantWords(lb)
	for _, x := range wa {
		for _, y := range wb {
			if x == y || (len(x) >= 4 && len(y) >= 4 && (strings.Contains(x, y) || strings.Contains(y, x))) {
				return true
			}
		}
	}
	return false
}

func mhSignificantWords(s string) []string {
	clean := strings.Map(func(r rune) rune {
		if (r >= 'a' && r <= 'z') || (r >= '0' && r <= '9') {
			return r
		}
		return ' '
	}, s)
	var out []string
	for _, w := range strings.Fields(clean) {
		if len(w) >= 3 && !mhStopwords[w] {
			out = append(out, w)
		}
	}
	return out
}

var mhStopwords = map[string]bool{
	"the": true, "and": true, "for": true, "with": true, "from": true,
	"near": true, "old": true, "new": true, "little": true, "house": true,
}

func mhOverlapsAny(cand string, existing []string) bool {
	for _, e := range existing {
		if mhOverlaps(cand, e) {
			return true
		}
	}
	return false
}

// MultiHopDepthPlan returns the deterministic largest-remainder distribution of
// n cases across hop depths [2, 3, 4, 5, 6, 7, 8].
func MultiHopDepthPlan(n int) []int {
	// Weight schedule gently emphasizing mid-to-deep hops (2..8).
	weights := []int{2, 2, 3, 3, 3, 2, 2}
	counts := PlanCounts(weights, n)
	depths := make([]int, 0, n)
	for i, c := range counts {
		hop := i + 2
		for k := 0; k < c; k++ {
			depths = append(depths, hop)
		}
	}
	return depths
}

func buildMultiHopChunk(seed, userID string, n int) ([]rawPair, []rawCase, error) {
	if n <= 0 {
		return nil, nil, nil
	}
	r := stream(seed, "multihop", userID)
	depths := MultiHopDepthPlan(n)
	shuffle(r, depths)

	// Build shuffled gender-partitioned pools of people.
	males := append([]mhPerson(nil), mhMalePeople...)
	females := append([]mhPerson(nil), mhFemalePeople...)
	shuffle(r, males)
	shuffle(r, females)
	var allPeople []mhPerson
	for i := 0; i < len(males) || i < len(females); i++ {
		if i < len(males) {
			allPeople = append(allPeople, males[i])
		}
		if i < len(females) {
			allPeople = append(allPeople, females[i])
		}
	}

	usedPeople := map[string]bool{}
	usedValues := map[string]bool{}
	var allUsedNames []string

	// Build deterministic fallback first-name and surname pools: handcrafted
	// extra names first, followed by shuffled compound names so even the
	// maximum single-user allocation (up to MaxCases=80, ~560+ people) stays
	// globally substring-disjoint without exhausting the pool.
	extraMaleFirst := append([]string(nil), mhExtraMaleFirst...)
	shuffle(r, extraMaleFirst)
	synthMale := mhBuildCompoundNames(mhSynthMaleStems, mhSynthMaleCodas)
	shuffle(r, synthMale)
	extraMaleFirst = append(extraMaleFirst, synthMale...)

	extraFemaleFirst := append([]string(nil), mhExtraFemaleFirst...)
	shuffle(r, extraFemaleFirst)
	synthFemale := mhBuildCompoundNames(mhSynthFemaleStems, mhSynthFemaleCodas)
	shuffle(r, synthFemale)
	extraFemaleFirst = append(extraFemaleFirst, synthFemale...)

	extraSurnames := append([]string(nil), mhExtraSurnames...)
	shuffle(r, extraSurnames)
	synthSur := mhBuildCompoundNames(mhSynthSurnamePrefixes, mhSynthSurnameSuffixes)
	shuffle(r, synthSur)
	extraSurnames = append(extraSurnames, synthSur...)

	usedFirst := map[string]bool{}
	usedSurname := map[string]bool{}
	maleFirstPos := 0
	femaleFirstPos := 0
	surnamePos := 0

	pickFallbackToken := func(pool []string, cursor *int, used map[string]bool, forbidden []string, extraBan string) (string, bool) {
		for *cursor < len(pool) {
			tok := pool[*cursor]
			if used[tok] || mhOverlapsAny(tok, allUsedNames) {
				*cursor++
				continue
			}
			break
		}
		for i := *cursor; i < len(pool); i++ {
			tok := pool[i]
			if used[tok] || mhOverlapsAny(tok, allUsedNames) || mhOverlapsAny(tok, forbidden) {
				continue
			}
			if extraBan != "" && mhOverlaps(tok, extraBan) {
				continue
			}
			return tok, true
		}
		return "", false
	}

	drawPerson := func(wantSex byte, chainNames []string) (mhPerson, bool) {
		for _, p := range allPeople {
			if usedPeople[p.name] {
				continue
			}
			if wantSex != 'U' && p.sex != wantSex {
				continue
			}
			if mhOverlapsAny(p.name, chainNames) || mhOverlapsAny(p.name, allUsedNames) {
				continue
			}
			usedPeople[p.name] = true
			allUsedNames = append(allUsedNames, p.name)
			return p, true
		}
		// Fallback when primary pool is exhausted on large/skewed single-user
		// allocations: combine fresh disjoint first names and surnames.
		var sexOrder []byte
		switch wantSex {
		case 'M':
			sexOrder = []byte{'M'}
		case 'F':
			sexOrder = []byte{'F'}
		default:
			if r.IntN(2) == 0 {
				sexOrder = []byte{'M', 'F'}
			} else {
				sexOrder = []byte{'F', 'M'}
			}
		}
		for _, sex := range sexOrder {
			pool := extraFemaleFirst
			cursor := &femaleFirstPos
			if sex == 'M' {
				pool = extraMaleFirst
				cursor = &maleFirstPos
			}
			first, ok := pickFallbackToken(pool, cursor, usedFirst, chainNames, "")
			if !ok {
				continue
			}
			surname, ok := pickFallbackToken(extraSurnames, &surnamePos, usedSurname, chainNames, first)
			if !ok {
				return mhPerson{}, false
			}
			cand := first + " " + surname
			if usedPeople[cand] || mhOverlapsAny(cand, chainNames) || mhOverlapsAny(cand, allUsedNames) {
				continue
			}
			usedFirst[first] = true
			usedSurname[surname] = true
			usedPeople[cand] = true
			allUsedNames = append(allUsedNames, cand)
			return mhPerson{name: cand, sex: sex}, true
		}
		return mhPerson{}, false
	}

	drawValue := func(spec mhAttrSpec, forbidden []string) (string, bool) {
		perm := r.Perm(len(spec.values))
		for _, idx := range perm {
			v := spec.values[idx]
			if usedValues[v] || mhOverlapsAny(v, forbidden) {
				continue
			}
			usedValues[v] = true
			return v, true
		}
		// Synthesize a distinct modifier-prefixed value if exhausted on huge single-family packs.
		total := len(mhValueQualifiers) * len(spec.values)
		for _, idx := range r.Perm(total) {
			v := mhValueQualifiers[idx/len(spec.values)] + " " + spec.values[idx%len(spec.values)]
			if usedValues[v] || mhOverlapsAny(v, forbidden) {
				continue
			}
			usedValues[v] = true
			return v, true
		}
		return "", false
	}

	type mhStory struct {
		hops        int
		spec        mhAttrSpec
		people      []mhPerson
		rels        []MultiHopRelation
		goldValue   string
		distractors []string
		lines       []string
		evLocal     []int
		pIdx        []int
	}

	stories := make([]*mhStory, 0, n)
	attrPerm := r.Perm(len(mhAttributes))

	for i := 0; i < n; i++ {
		hops := depths[i]
		spec := mhAttributes[attrPerm[i%len(mhAttributes)]]

		var chain []mhPerson
		var chainNames []string
		var rels []MultiHopRelation

		root, ok := drawPerson('U', nil)
		if !ok {
			return nil, nil, fmt.Errorf("multihop: exhausted people pool at case %d", i)
		}
		chain = append(chain, root)
		chainNames = append(chainNames, root.name)

		usedRel := map[string]bool{}
		for h := 0; h < hops; h++ {
			var candidates []MultiHopRelation
			for _, rel := range mhRelations {
				if usedRel[rel.Label] {
					continue
				}
				// Structural rules: no sibling past hop 1, no spouse-after-spouse.
				if h >= 1 && rel.IsSibling {
					continue
				}
				if h > 0 && rels[h-1].IsSpouse && rel.IsSpouse {
					continue
				}
				candidates = append(candidates, rel)
			}
			if len(candidates) == 0 {
				return nil, nil, fmt.Errorf("multihop: no eligible relation at hop %d", h)
			}
			rel := pick(r, candidates)
			nextP, ok := drawPerson(rel.TargetSex, chainNames)
			if !ok {
				return nil, nil, fmt.Errorf("multihop: exhausted people pool at hop %d", h)
			}
			usedRel[rel.Label] = true
			rels = append(rels, rel)
			chain = append(chain, nextP)
			chainNames = append(chainNames, nextP.name)
		}

		goldVal, ok := drawValue(spec, chainNames)
		if !ok {
			return nil, nil, fmt.Errorf("multihop: exhausted %s values at case %d", spec.kind, i)
		}

		// Build 3 same-category distractors:
		//   1. Penultimate-hop near-miss (attached to chain[hops-1]).
		//   2. Mid-chain or root near-miss (attached to chain[max(0, hops-2)]).
		//   3. Alternate-branch near-miss (same final relation off penultimate or earlier person -> cousin/colleague decoy).
		forbidden := append(append([]string(nil), chainNames...), goldVal)
		var distVals []string
		for d := 0; d < 3; d++ {
			dv, ok := drawValue(spec, forbidden)
			if !ok {
				break
			}
			distVals = append(distVals, dv)
			forbidden = append(forbidden, dv)
		}

		// Render edge lines + terminal fact line + distractor lines.
		edgeLines := make([]string, hops)
		for h := 0; h < hops; h++ {
			edgeLines[h] = spinPick(r, rels[h].LinkPhrase, map[string]string{
				"a": chain[h].name,
				"b": chain[h+1].name,
			})
		}
		termLine := spinPick(r, spec.factForms, map[string]string{
			"p": chain[hops].name,
			"v": goldVal,
		})

		// Keep evidence count <= challenge.MaxEvidencePairs (8).
		// For hops 2..7: hops+1 <= 8 so every hop + terminal fact is its own pair.
		// For hops == 8: combine two consecutive intermediate hops into one
		// natural two-sentence conversational turn -> 8 pairs total!
		var lines []string
		var evLocal []int
		if hops <= challenge.MaxEvidencePairs-1 {
			for _, el := range edgeLines {
				evLocal = append(evLocal, len(lines))
				lines = append(lines, el)
			}
		} else {
			mergeAt := 2 + r.IntN(hops-3)
			for h := 0; h < hops; h++ {
				if h == mergeAt {
					evLocal = append(evLocal, len(lines))
					lines = append(lines, edgeLines[h]+" Also, "+edgeLines[h+1])
					h++
					continue
				}
				evLocal = append(evLocal, len(lines))
				lines = append(lines, edgeLines[h])
			}
		}
		evLocal = append(evLocal, len(lines))
		lines = append(lines, termLine)

		// Add penultimate-hop and earlier-hop near-miss distractor turns (not in evidence).
		if len(distVals) >= 1 {
			lines = append(lines, spinPick(r, spec.factForms, map[string]string{
				"p": chain[hops-1].name,
				"v": distVals[0],
			}))
		}
		if len(distVals) >= 2 {
			anchor := chain[max(0, hops-2)].name
			lines = append(lines, spinPick(r, spec.factForms, map[string]string{
				"p": anchor,
				"v": distVals[1],
			}))
		}
		if len(distVals) >= 3 {
			// Alternate-branch decoy person sharing a nearby relation.
			decoyP, ok := drawPerson('U', forbidden)
			if ok {
				lines = append(lines, spinPick(r, mhDecoyLinkForms, map[string]string{
					"a": chain[max(0, hops-1)].name,
					"b": decoyP.name,
				})+" "+spinPick(r, spec.factForms, map[string]string{
					"p": decoyP.name,
					"v": distVals[2],
				}))
			} else {
				lines = append(lines, spinPick(r, spec.factForms, map[string]string{
					"p": chain[0].name,
					"v": distVals[2],
				}))
			}
		}

		// Permute the story's own fact turns so chain order isn't trivially chronological!
		perm := r.Perm(len(lines))
		shuffledLines := make([]string, len(lines))
		invPerm := make([]int, len(lines))
		for newPos, oldPos := range perm {
			shuffledLines[newPos] = lines[oldPos]
			invPerm[oldPos] = newPos
		}
		shuffledEv := make([]int, len(evLocal))
		for k, oldIdx := range evLocal {
			shuffledEv[k] = invPerm[oldIdx]
		}
		sort.Ints(shuffledEv)

		stories = append(stories, &mhStory{
			hops:        hops,
			spec:        spec,
			people:      chain,
			rels:        rels,
			goldValue:   goldVal,
			distractors: distVals,
			lines:       shuffledLines,
			evLocal:     shuffledEv,
			pIdx:        make([]int, len(shuffledLines)),
		})
	}

	// Interleave stories across the timeline.
	type pos struct{ si, li int }
	next := make([]int, len(stories))
	left := 0
	for _, st := range stories {
		left += len(st.lines)
	}
	order := make([]pos, 0, left)
	for ; left > 0; left-- {
		k := r.IntN(left)
		for si, st := range stories {
			rem := len(st.lines) - next[si]
			if k < rem {
				order = append(order, pos{si, next[si]})
				next[si]++
				break
			}
			k -= rem
		}
	}

	clock := time.Date(2026, time.June, 1, 9, 0, 0, 0, time.UTC)
	rawPairs := make([]rawPair, 0, len(order))
	// Seed-scoped compositional style subset so cross-seed template coverage
	// stays well below the v20 seed-sensitivity ceiling (<= 0.85).
	leadPool := sample(r, mhTurnLeads, 6)
	tailPool := sample(r, mhTurnTails, 6)
	for _, p := range order {
		clock = clock.Add(time.Duration(35+r.IntN(160)) * time.Minute)
		idx := len(rawPairs)
		stories[p.si].pIdx[p.li] = idx
		line := stories[p.si].lines[p.li]
		switch r.IntN(3) {
		case 0:
			line = spin(r, pick(r, leadPool), nil) + " " + line
		case 1:
			line = line + " " + spin(r, pick(r, tailPool), nil)
		default:
			line = spin(r, pick(r, leadPool), nil) + " " + line + " " + spin(r, pick(r, tailPool), nil)
		}
		rawPairs = append(rawPairs, rawPair{
			timestamp: clock.Format(time.RFC3339),
			prompt:    line,
			response:  spinPick(r, mhReplies, nil),
			isStory:   true,
		})
	}

	cases := make([]rawCase, 0, len(stories))
	for si, st := range stories {
		ev := make([]int, 0, len(st.evLocal))
		for _, li := range st.evLocal {
			ev = append(ev, st.pIdx[li])
		}
		sort.Ints(ev)

		// Build possessive chain: "Root's rel0's rel1's ...'s rel_{k-1}"
		var chainBuf strings.Builder
		chainBuf.WriteString(st.people[0].name)
		for _, rel := range st.rels {
			chainBuf.WriteString("'s ")
			chainBuf.WriteString(rel.Label)
		}
		qText := capFirst(spinPick(r, mhAskLeads, nil) + " " + spinPick(r, st.spec.askForms, map[string]string{
			"chain": chainBuf.String(),
		}))

		var guard []string
		guard = append(guard, st.distractors...)
		for k := 1; k < len(stories) && len(guard) < challenge.MaxDistractors; k++ {
			other := stories[(si+k)%len(stories)]
			if other.goldValue != st.goldValue && !mhOverlaps(other.goldValue, st.goldValue) && !slices.Contains(guard, other.goldValue) {
				guard = append(guard, other.goldValue)
			}
		}

		cases = append(cases, rawCase{
			questionType: fmt.Sprintf("pobi-multihop-h%d-%s", st.hops, st.spec.kind),
			question:     qText,
			expected:     st.goldValue,
			answerKind:   protocol.AnswerValue,
			distractors:  st.distractors,
			dumpGuard:    guard,
			evidenceIdx:  ev,
		})
	}
	return rawPairs, cases, nil
}

var mhRelations = []MultiHopRelation{
	{Label: "brother", TargetSex: 'M', IsSibling: true, LinkPhrase: []string{
		"{a}'s [brother|older brother|younger brother] is {b}.",
		"{b} is the brother of {a}.",
		"Just a family note: {a} has a brother named {b}.",
	}},
	{Label: "sister", TargetSex: 'F', IsSibling: true, LinkPhrase: []string{
		"{a}'s [sister|older sister|younger sister] is {b}.",
		"{b} is the sister of {a}.",
		"Family detail: {a} has a sister named {b}.",
	}},
	{Label: "uncle", TargetSex: 'M', LinkPhrase: []string{
		"{a}'s uncle is {b}.",
		"{b} is the uncle of {a}.",
		"Remembering the family tree: {a}'s uncle is {b}.",
	}},
	{Label: "aunt", TargetSex: 'F', LinkPhrase: []string{
		"{a}'s aunt is {b}.",
		"{b} is the aunt of {a}.",
		"Family tree note: {a}'s aunt is {b}.",
	}},
	{Label: "husband", TargetSex: 'M', IsSpouse: true, LinkPhrase: []string{
		"{a}'s husband is {b}.",
		"{a} is married to {b}, who is {a}'s husband.",
		"For the contact list, {a}'s husband is {b}.",
	}},
	{Label: "wife", TargetSex: 'F', IsSpouse: true, LinkPhrase: []string{
		"{a}'s wife is {b}.",
		"{b} is {a}'s wife.",
		"For the address book, {a}'s wife is {b}.",
	}},
	{Label: "mentor", TargetSex: 'U', LinkPhrase: []string{
		"{a}'s [mentor|longtime mentor] is {b}.",
		"{b} serves as {a}'s mentor.",
		"When {a} needs career advice, {a}'s mentor is {b}.",
	}},
	{Label: "neighbour", TargetSex: 'U', LinkPhrase: []string{
		"{a}'s next-door neighbour is {b}.",
		"{b} lives right next door as {a}'s neighbour.",
		"Quick note: {a}'s neighbour is {b}.",
	}},
	{Label: "colleague", TargetSex: 'U', LinkPhrase: []string{
		"{a}'s closest colleague at work is {b}.",
		"{b} works alongside {a} as {a}'s colleague.",
		"At the office, {a}'s colleague is {b}.",
	}},
	{Label: "business partner", TargetSex: 'U', LinkPhrase: []string{
		"{a}'s business partner is {b}.",
		"{b} co-founded a venture as {a}'s business partner.",
		"Noting for the directory: {a}'s business partner is {b}.",
	}},
	{Label: "chess partner", TargetSex: 'U', LinkPhrase: []string{
		"{a}'s regular chess partner is {b}.",
		"{b} plays every Thursday as {a}'s chess partner.",
		"At the club, {a}'s chess partner is {b}.",
	}},
	{Label: "violin teacher", TargetSex: 'U', LinkPhrase: []string{
		"{a}'s violin teacher is {b}.",
		"{b} gives lessons as {a}'s violin teacher.",
		"Music note: {a}'s violin teacher is {b}.",
	}},
	{Label: "rowing coach", TargetSex: 'U', LinkPhrase: []string{
		"{a}'s rowing coach is {b}.",
		"{b} trains the crew as {a}'s rowing coach.",
		"Down at the boathouse, {a}'s rowing coach is {b}.",
	}},
	{Label: "godfather", TargetSex: 'M', LinkPhrase: []string{
		"{a}'s godfather is {b}.",
		"{b} is the godfather of {a}.",
	}},
	{Label: "godmother", TargetSex: 'F', LinkPhrase: []string{
		"{a}'s godmother is {b}.",
		"{b} is the godmother of {a}.",
	}},
}

var mhDecoyLinkForms = []string{
	"By the way, {a} also met an acquaintance named {b} at a charity auction.",
	"Separately, {a} once took a weekend pottery workshop with {b}.",
	"On another occasion, {a} bumped into an old classmate named {b}.",
}

var mhAskLeads = []string{
	"[Tracing the connections in my notes|Following the relationships I logged|Checking my social notes], ",
	"[Quick question|Remind me|Looking back at what I told you]: ",
	"[Putting all those people together|Going step by step], ",
}

var mhReplies = []string{
	"[Got it|Noted|Logged], I'll [keep that connection straight|remember that detail|save that to your notes].",
	"[Thanks for sharing|Good to know|All noted] — [saved in your directory|I've got that down].",
	"[Understood|Recorded|Noted], [happy to keep track of everyone|that's in your notes now].",
}

var mhTurnLeads = []string{
	"[Before it slips my mind|While I'm updating my address book|Quick catch-up note]:",
	"[Jotting down a detail from dinner|From our weekend phone call|Putting this in my contacts]:",
	"[Ran into folks downtown earlier|Caught up over coffee today|Updating my circle notes].",
	"[Sorting out invitations for autumn|Organising my holiday card list|Going through my notebook]:",
	"[A small detail from yesterday's gathering|Making sure I don't mix anyone up|Just heard back by email]:",
	"[While the names are fresh|Tidying up my personal directory|Another quick note for the file]:",
	"[From the club newsletter tonight|After chatting at the station|Looking over old postcards]:",
	"[Adding a branch to the family tree|Before I close my planner|Saving a quick reminder]:",
	"[Over tea this afternoon|Walking back from the square|Checking off my weekend messages]:",
	"[Putting faces to names again|Writing this down before supper|Quick line for the diary]:",
	"[Just remembered this detail|Heard this at the market stall|From last night's conversation]:",
	"[Keeping everyone straight for the reunion|Updating my little notebook|Before tomorrow gets busy]:",
}

var mhTurnTails = []string{
	"[They promised to drop by next month|Always glad to keep everyone straight|Hope to catch up with them soon].",
	"[We laughed about how small this town feels|I should send them a postcard soon|Funny how those circles overlap].",
	"[The rain finally cleared just as we finished talking|Still need to grab groceries before dusk|Time to put the kettle on].",
	"[I keep mixing up cousins unless I write it down|Makes planning the summer picnic much easier|Nice to have that settled].",
	"[Must remember to pick up stamps tomorrow|The street outside is remarkably quiet tonight|Looking forward to the weekend].",
	"[Saved me flipping back through old emails|Glad I caught that before sending invites|One less detail to guess later].",
	"[They seemed in great spirits this week|We spent ages trading book recommendations|Really ought to visit their neighbourhood].",
	"[The evenings are drawing in early now|Need to water the balcony herbs next|Should wrap up my errands before five].",
	"[That explains why the surname rang a bell|Always fun piecing together who knows whom|Good to have it on paper].",
	"[Might bake a loaf of rye bread tonight|The bus was running right on time for once|Heading out for a short walk shortly].",
	"[Everyone's calendar is filling up fast|Hoping the weather holds for Saturday|Glad to have my notes tidy again].",
	"[I'll double-check the phone numbers later|Nice having all those threads connected|Worth keeping in the back of my mind].",
}

var mhAttributes = []mhAttrSpec{
	{
		kind: "sailboat", noun: "sailboat",
		factForms: []string{
			"{p} sails a wooden sailboat called {v}.",
			"Down at the marina, {p}'s sailboat is named {v}.",
			"{p} owns a classic sailboat named {v}.",
		},
		askForms: []string{
			"what is the name of {chain}'s sailboat?",
			"which sailboat belongs to {chain}?",
		},
		values: []string{
			"Kestrel Dawn", "Silver Osprey", "Tidewater Wren", "Bramble Star",
			"Marigold Drift", "Northwind Teal", "Amber Tern", "Copper Gull",
			"Juniper Breeze", "Solstice Swan", "Larkspur Spray", "Cedar Albatross",
			"Saffron Crest", "Gorse Petrel", "Thistle Gale", "Moorhen Song",
		},
	},
	{
		kind: "pet", noun: "hound",
		factForms: []string{
			"{p} has a lively hound named {v}.",
			"{p}'s hound is called {v}.",
			"Whenever {p} goes walking, {p}'s hound {v} tags along.",
		},
		askForms: []string{
			"what is the name of {chain}'s hound?",
			"what is {chain}'s hound called?",
		},
		values: []string{
			"Biscuit", "Pippin", "Bracken", "Waffle", "Nutmeg", "Pebble",
			"Sorrel", "Truffle", "Clover", "Barley", "Fennel", "Pickles",
			"Marmalade", "Cinnamon", "Sprout", "Thimble",
		},
	},
	{
		kind: "cottage", noun: "cottage",
		factForms: []string{
			"{p}'s weekend cottage is called {v}.",
			"{p} spends summers at a stone cottage named {v}.",
			"Out in the hills, {p} owns a cottage called {v}.",
		},
		askForms: []string{
			"what is the name of {chain}'s cottage?",
			"which cottage does {chain} own?",
		},
		values: []string{
			"Foxglove Nook", "Heather Croft", "Wren Hollow", "Birch Knoll",
			"Dovecote Rise", "Sloeberry Garth", "Linden Dell", "Quince Stead",
			"Rowan Brow", "Pebblefold", "Alderwick", "Cairnside",
			"Swallowbank", "Mossglen", "Fernridge", "Vetchfield",
		},
	},
	{
		kind: "bookshop", noun: "bookshop",
		factForms: []string{
			"{p} runs an independent bookshop called {v}.",
			"On the high street, {p}'s bookshop is named {v}.",
			"{p} is the proprietor of a secondhand bookshop called {v}.",
		},
		askForms: []string{
			"what is the name of {chain}'s bookshop?",
			"which bookshop does {chain} run?",
		},
		values: []string{
			"Folio Press", "Gilded Spine", "Lantern Pages", "Inkwell Corner",
			"Quill & Margin", "Vellum Press", "Bookmark Arcade", "Tome & Bindery",
			"Paperback Loft", "Chapter Seven", "Endpaper Row", "Colophon Rooms",
			"Broadsheet Mill", "Octavo Shelf", "Parchment Alley", "Typecase Books",
		},
	},
	{
		kind: "bakery", noun: "bakery",
		factForms: []string{
			"{p} bakes sourdough at a neighborhood bakery called {v}.",
			"{p}'s bakery is named {v}.",
			"Everyone buys rye loaves from {p}'s bakery, {v}.",
		},
		askForms: []string{
			"what is the name of {chain}'s bakery?",
			"which bakery does {chain} run?",
		},
		values: []string{
			"Hearthstone Crumb", "Golden Brioche", "Spelt & Rye", "Saffron Oven",
			"Cardamom Knot", "Millstone Loaf", "Warm Levain", "Banneton Bakehouse",
			"Crust & Crackle", "Oatcake Kiln", "Poppyseed Parlour", "Honeycomb Hearth",
			"Ryegrass Bakes", "Stoneground Kitchen", "Butterflake Counter", "Wheatfield Crust",
		},
	},
	{
		kind: "studio", noun: "ceramic studio",
		factForms: []string{
			"{p} fires stoneware at a ceramic studio called {v}.",
			"{p}'s ceramic studio is named {v}.",
			"{p} teaches wheel-throwing at {v}, {p}'s ceramic studio.",
		},
		askForms: []string{
			"what is the name of {chain}'s ceramic studio?",
			"which ceramic studio belongs to {chain}?",
		},
		values: []string{
			"Celadon Kiln", "Ochre Slip", "Raku Yard", "Terracotta Bench",
			"Cobalt Glaze", "Sienna Wheel", "Kaolin Loft", "Ashglaze Works",
			"Grog & Chamotte", "Earthenware Bay", "Porcelain Well", "Umber Clayworks",
			"Feldspar Room", "Majolica Shed", "Slipware Forge", "Bisque Corner",
		},
	},
}

var mhMalePeople = []mhPerson{
	{"Gavin Alcott", 'M'}, {"Nolan Breckenridge", 'M'}, {"Trevor Calloway", 'M'}, {"Hector Dalziel", 'M'},
	{"Bramwell Edison", 'M'}, {"Dorian Fawcett", 'M'}, {"Conrad Grimshaw", 'M'}, {"Leland Holbrook", 'M'},
	{"Sterling Irvin", 'M'}, {"Emmett Jagger", 'M'}, {"Quincy Kestrel", 'M'}, {"Winston Loxley", 'M'},
	{"Preston Merrick", 'M'}, {"Roderick Niven", 'M'}, {"Warren Oakley", 'M'}, {"Clifford Padgett", 'M'},
	{"Rupert Quentin", 'M'}, {"Sheldon Radford", 'M'}, {"Gideon Saxton", 'M'}, {"Tobias Telford", 'M'},
	{"Vaughn Updike", 'M'}, {"Alvin Verney", 'M'}, {"Benson Waverly", 'M'}, {"Chester Yardley", 'M'},
	{"Desmond Ainsworth", 'M'}, {"Franklin Braddock", 'M'}, {"Gregory Carmody", 'M'}, {"Harvey Denham", 'M'},
	{"Julian Endicott", 'M'}, {"Kenneth Fairbairn", 'M'}, {"Lawrence Gresham", 'M'}, {"Milton Hargreaves", 'M'},
}

var mhFemalePeople = []mhPerson{
	{"Adeline Ashby", 'F'}, {"Bridget Beauchamp", 'F'}, {"Corinne Chadwell", 'F'}, {"Delilah Dunstan", 'F'},
	{"Evelyn Ellery", 'F'}, {"Francesca Fenwick", 'F'}, {"Genevieve Gadsby", 'F'}, {"Harriet Halstead", 'F'},
	{"Imogen Iveson", 'F'}, {"Jocelyn Jepson", 'F'}, {"Katrina Kingsley", 'F'}, {"Lorraine Linwood", 'F'},
	{"Miriam Melford", 'F'}, {"Nadine Norcross", 'F'}, {"Ophelia Ormond", 'F'}, {"Penelope Pelham", 'F'},
	{"Rosamund Renshaw", 'F'}, {"Serena Selby", 'F'}, {"Tabitha Trelawney", 'F'}, {"Ursula Underhill", 'F'},
	{"Vivienne Venable", 'F'}, {"Winifred Wycherly", 'F'}, {"Yvette Yarrow", 'F'}, {"Zelda Zimmerman", 'F'},
	{"Audrey Arbuthnot", 'F'}, {"Beatrix Bouverie", 'F'}, {"Camilla Crichton", 'F'}, {"Daphne Dalrymple", 'F'},
	{"Eleanor Etheridge", 'F'}, {"Felicity Frobisher", 'F'}, {"Georgina Glanville", 'F'}, {"Honora Haverford", 'F'},
}

var mhExtraMaleFirst = []string{
	"Alden", "Byron", "Cyrus", "Dante", "Eldon", "Floyd", "Garth", "Hiram",
	"Idris", "Jethro", "Kelton", "Lionel", "Myron", "Nigel", "Orson", "Percy",
	"Alaric", "Barton", "Casper", "Declan", "Emrys", "Fintan", "Gareth", "Hadrian",
	"Ignatius", "Jocelyn", "Kieran", "Leander", "Magnus", "Neville", "Osric", "Phineas",
	"Rafferty", "Stellan", "Thaddeus", "Ulric", "Viggo", "Willem", "Xander", "Yorick",
	"Zane", "Anselm", "Bertram", "Cormac", "Duncan", "Eamon", "Fergus", "Godfrey",
}
var mhExtraFemaleFirst = []string{
	"Agatha", "Beryl", "Celeste", "Doreen", "Estelle", "Flora", "Greta", "Helga",
	"Irma", "Jolene", "Kirsten", "Leona", "Maxine", "Noreen", "Odette", "Pauline",
	"Ariadne", "Bianca", "Clarissa", "Deirdre", "Eloise", "Freya", "Gwendolyn", "Helena",
	"Isolde", "Juliet", "Kendra", "Linnea", "Margot", "Nadia", "Octavia", "Philippa",
	"Rowena", "Sylvia", "Tamsin", "Valerie", "Wanda", "Xenia", "Yolanda", "Zora",
	"Astrid", "Brianna", "Colette", "Dahlia", "Enid", "Fionna", "Giselle", "Hester",
}
var mhExtraSurnames = []string{
	"Ackerman", "Bickford", "Craven", "Drummond", "Eckhart", "Finley", "Gifford", "Huxley",
	"Islington", "Jardine", "Kavanagh", "Lathrop", "Montague", "Newcomb", "Ostrander", "Pemberton",
	"Quimby", "Rutherford", "Strickland", "Taggart", "Upton", "Vickers", "Whittaker", "Yates",
	"Alderton", "Bellingham", "Chambers", "Davenport", "Ellsworth", "Fairfax", "Gallagher", "Hawkins",
	"Ingram", "Jennings", "Kensington", "Langley", "MacLeod", "Northrup", "Oakhurst", "Pendleton",
	"Quigley", "Redmond", "Sinclair", "Thornton", "Underwood", "Vance", "Westbrook", "Ziegler",
	"Armitage", "Blackwood", "Caldwell", "Delaney", "Everett", "Fitzgerald", "Galloway", "Hartwell",
	"Ironside", "Jarvis", "Kilpatrick", "Livingston", "Mercer", "Nolan", "Osgood", "Prescott",
	"Radcliffe", "Sanderson", "Treadwell", "Umberland", "Vaughan", "Whitmore", "Yarborough", "Balfour",
	"Carlisle", "Donovan", "Eastwood", "Fletcher", "Grantham", "Harrington", "Iverson", "Jansen",
	"Kowalski", "Lindholm", "Marchetti", "Nystrom", "Olsen", "Pellegrini", "Rasmussen", "Sorensen",
	"Toussaint", "Vermeer", "Westergaard", "Abernathy", "Bergstrom", "Castellano", "Fontaine", "Haldane",
}
var mhValueQualifiers = []string{
	"Old", "Little", "Upper", "Lower", "West", "East", "North", "South",
}

func mhBuildCompoundNames(prefixes, suffixes []string) []string {
	out := make([]string, 0, len(prefixes)*len(suffixes))
	for _, p := range prefixes {
		for _, s := range suffixes {
			out = append(out, p+s)
		}
	}
	return out
}

// Disjoint syllable tables for high-capacity fallback name synthesis (720 male
// firsts, 720 female firsts, 1,428 surnames), supporting up to MaxCases=80
// MultiHop cases on a single user while keeping every name globally disjoint.
var mhSynthMaleStems = []string{
	"Aldr", "Bram", "Cald", "Dorn", "Elvr", "Fenn", "Garr", "Hald", "Jorv", "Keld",
	"Lorv", "Marv", "Nord", "Orlv", "Perr", "Quor", "Rald", "Sorn", "Talv", "Ulvr",
	"Varn", "Weld", "Yorv", "Zald", "Brev", "Corv", "Drav", "Fald", "Golv", "Korn",
}
var mhSynthMaleCodas = []string{
	"ic", "en", "on", "an", "in", "or", "ar", "er", "is", "us", "al", "el",
	"ol", "ak", "ek", "ok", "ik", "am", "em", "im", "om", "as", "es", "os",
}

var mhSynthFemaleStems = []string{
	"Alin", "Brel", "Celn", "Delv", "Elan", "Fior", "Galn", "Heln", "Iren", "Joln",
	"Kaln", "Lyrn", "Meln", "Noln", "Orin", "Peln", "Quin", "Roln", "Seln", "Toln",
	"Ulin", "Veln", "Wyln", "Yeln", "Zeln", "Bryn", "Cral", "Drel", "Frel", "Grel",
}
var mhSynthFemaleCodas = []string{
	"ina", "ela", "ora", "ara", "isa", "ena", "ona", "ala", "ira", "ura", "ana", "ima",
	"ema", "oma", "ila", "ola", "ula", "ita", "eta", "ota", "iva", "eva", "ova", "ida",
}

var mhSynthSurnamePrefixes = []string{
	"Alst", "Balk", "Bran", "Calv", "Colt", "Denv", "Dors", "Elst", "Falt", "Fens",
	"Gars", "Glan", "Halv", "Hens", "Jerv", "Kelv", "Kens", "Lant", "Lest", "Malv",
	"Mers", "Norv", "Orst", "Palt", "Pens", "Quen", "Ralt", "Rens", "Salv", "Sens",
	"Talt", "Tens", "Ulms", "Vald", "Vens", "Walv", "Wens", "Yarv", "Yens", "Zalt",
	"Zens", "Bens",
}
var mhSynthSurnameSuffixes = []string{
	"ford", "mere", "shaw", "burn", "gate", "holm", "beck", "dale", "dene", "fell",
	"gill", "hope", "land", "mead", "more", "vale", "burg", "wold", "wood", "port",
	"ward", "kirk", "hall", "hill", "hart", "horn", "helm", "holt", "wick", "mont",
	"hurst", "combe", "thorp", "cliff",
}
