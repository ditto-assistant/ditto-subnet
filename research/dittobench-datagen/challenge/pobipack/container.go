package pobipack

import (
	"fmt"
	"math/rand/v2"
	"slices"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Implicit container state propagation (PoBI family 3:
// implicit-container-state-propagation).
//
// Things are placed into named holders (crates, cases, bags, jars, carriers)
// that reside at sites. Most subsequent events act on holders as a whole
// (Shift, Pour, Trade) without naming the items inside, while later container
// reuse creates temporal edge-aliasing.
//
// Unscripted history sampling is gated by 4 formal reader-slip oracles:
//   - overlooks-unnamed-moves
//   - ignores-when (timeless graph traversal)
//   - stops-on-arrival
//   - takes-the-newest-site
// plus exact leave-one-out ablation (ContainerNeeded) enforcing minimal chains.
//
// Council porting fixes applied:
//   1. Richer compositional natural phrasing across 6 everyday settings with
//      varied conversational replies (eliminating rigid regex-only templates).
//   2. Intra-tale dump_guard: prioritizes rival sites from the SAME tale
//      (other items' sites and slip-oracle sites, never the gold answer) before
//      adding cross-tale sites, so dumping one tale's sites is penalized.

// ContainerAct is one event type in the container simulator.
type ContainerAct byte

const (
	ContainerStow  ContainerAct = 's' // Thing goes into A.
	ContainerShift ContainerAct = 'm' // A moves to Site with everything inside.
	ContainerPour  ContainerAct = 'p' // Everything inside A moves into B; A is left empty.
	ContainerTrade ContainerAct = 't' // A and B exchange everything inside them.
)

// ContainerEvent uses compact integer handles for things, holders, and sites.
type ContainerEvent struct {
	Act        ContainerAct
	Thing      int
	A, B, Site int
}

// ContainerWorld tracks item->holder and holder->site mappings.
type ContainerWorld struct {
	In map[int]int
	At map[int]int
}

const containerUnknown = -1

func (w *ContainerWorld) relabel(f func(int) int) {
	for thing, holder := range w.In {
		w.In[thing] = f(holder)
	}
}

func (w *ContainerWorld) apply(e ContainerEvent) {
	switch e.Act {
	case ContainerStow:
		w.In[e.Thing] = e.A
	case ContainerShift:
		w.At[e.A] = e.Site
	case ContainerPour:
		w.relabel(func(h int) int {
			if h == e.A {
				return e.B
			}
			return h
		})
	case ContainerTrade:
		w.relabel(func(h int) int {
			switch h {
			case e.A:
				return e.B
			case e.B:
				return e.A
			}
			return h
		})
	}
}

// PlayContainer simulates events where use returns true (nil means all).
func PlayContainer(events []ContainerEvent, use func(int) bool) ContainerWorld {
	w := ContainerWorld{In: map[int]int{}, At: map[int]int{}}
	for i, e := range events {
		if use == nil || use(i) {
			w.apply(e)
		}
	}
	return w
}

// Site returns the current site of thing via its holder, or containerUnknown.
func (w ContainerWorld) Site(thing int) int {
	if h, ok := w.In[thing]; ok {
		if s, ok := w.At[h]; ok {
			return s
		}
	}
	return containerUnknown
}

// Count returns how many items currently reside in holder.
func (w ContainerWorld) Count(holder int) int {
	n := 0
	for _, h := range w.In {
		if h == holder {
			n++
		}
	}
	return n
}

// ContainerSlips evaluates all 4 formal careless-reader slip oracles.
func ContainerSlips(events []ContainerEvent, thing int) map[string]int {
	return map[string]int{
		"overlooks-unnamed-moves": containerNamedOnly(events, thing),
		"ignores-when":            containerTimeless(events, thing),
		"stops-on-arrival":        containerOnArrival(events, thing),
		"takes-the-newest-site":   containerNewestSite(events),
	}
}

func containerNamedOnly(events []ContainerEvent, thing int) int {
	return PlayContainer(events, func(i int) bool {
		return events[i].Act == ContainerStow || events[i].Act == ContainerShift
	}).Site(thing)
}

func containerTimeless(events []ContainerEvent, thing int) int {
	at := PlayContainer(events, nil).At
	holder, seen := containerUnknown, map[int]bool{}
	for _, e := range events {
		if e.Act == ContainerStow && e.Thing == thing {
			holder = e.A
		}
	}
	for !seen[holder] {
		seen[holder] = true
		next := holder
		for _, e := range events {
			switch {
			case (e.Act == ContainerPour || e.Act == ContainerTrade) && e.A == holder:
				next = e.B
			case e.Act == ContainerTrade && e.B == holder:
				next = e.A
			}
		}
		holder = next
	}
	if s, ok := at[holder]; ok {
		return s
	}
	return containerUnknown
}

func containerOnArrival(events []ContainerEvent, thing int) int {
	site, holder := containerUnknown, containerUnknown
	for n := range events {
		w := PlayContainer(events[:n+1], nil)
		if h, ok := w.In[thing]; ok && h != holder {
			holder, site = h, w.Site(thing)
		}
	}
	return site
}

func containerNewestSite(events []ContainerEvent) int {
	for i := len(events) - 1; i >= 0; i-- {
		if events[i].Act == ContainerShift {
			return events[i].Site
		}
	}
	return containerUnknown
}

// ContainerNeeded computes the exact leave-one-out minimal evidence indices.
func ContainerNeeded(events []ContainerEvent, thing int) []int {
	truth := PlayContainer(events, nil).Site(thing)
	var out []int
	keep := map[int]bool{}
	for i := range events {
		if PlayContainer(events, func(k int) bool { return k != i }).Site(thing) != truth {
			out = append(out, i)
			keep[i] = true
		}
	}
	if truth == containerUnknown || PlayContainer(events, func(k int) bool { return keep[k] }).Site(thing) != truth {
		return nil
	}
	return out
}

// ContainerFair checks that all 4 slip oracles differ from truth and that the
// leave-one-out minimal evidence set fits within maxNeeded.
func ContainerFair(events []ContainerEvent, thing, maxNeeded int) (int, []int, bool) {
	answer := PlayContainer(events, nil).Site(thing)
	if answer == containerUnknown {
		return answer, nil, false
	}
	for _, wrong := range ContainerSlips(events, thing) {
		if wrong == answer || wrong == containerUnknown {
			return answer, nil, false
		}
	}
	needed := ContainerNeeded(events, thing)
	return answer, needed, len(needed) > 0 && len(needed) <= maxNeeded
}

type containerPlan struct {
	events []ContainerEvent
	answer int
	needed []int
	slips  map[string]int
}

func makeContainerPlan(r *rand.Rand, holders, things, length, silent, maxNeeded int) (containerPlan, bool) {
	for try := 0; try < 60000; try++ {
		var ev []ContainerEvent
		sites := 0
		do := func(e ContainerEvent) { ev = append(ev, e) }
		shift := func(h int) {
			do(ContainerEvent{Act: ContainerShift, A: h, Site: sites})
			sites++
		}
		for h := 0; h < holders; h++ {
			shift(h)
		}
		do(ContainerEvent{Act: ContainerStow, Thing: 0, A: r.IntN(holders)})
		next, gotSilent := 1, 0
		aborted := false
		for len(ev) < holders+1+length {
			w, last := PlayContainer(ev, nil), ev[len(ev)-1]
			a, b := r.IntN(holders), r.IntN(holders-1)
			if b >= a {
				b++
			}
			inside := w.In[0] == a
			switch roll := r.IntN(100); {
			case roll < 34:
				if w.Count(a) == 0 {
					continue
				}
				do(ContainerEvent{Act: ContainerPour, A: a, B: b})
			case roll < 42:
				if w.Count(a) == 0 || w.Count(b) == 0 || last.Act == ContainerTrade {
					continue
				}
				do(ContainerEvent{Act: ContainerTrade, A: a, B: b})
				inside = inside || w.In[0] == b
			case roll < 62:
				if next == things {
					continue
				}
				do(ContainerEvent{Act: ContainerStow, Thing: next, A: a})
				next++
				inside = false
			default:
				if last.Act == ContainerShift && last.A == a {
					continue
				}
				shift(a)
				inside = false
			}
			if inside {
				gotSilent++
				if gotSilent > silent {
					aborted = true
					break
				}
			}
		}
		if aborted || gotSilent != silent {
			continue
		}
		ans, needed, ok := ContainerFair(ev, 0, maxNeeded)
		if ok && len(needed) == silent+2 {
			return containerPlan{
				events: ev,
				answer: ans,
				needed: needed,
				slips:  ContainerSlips(ev, 0),
			}, true
		}
	}
	return containerPlan{}, false
}

type containerSetting struct {
	key        string
	holder     string
	sites      []string // empty -> people sites
	things     []string
	peopleMode bool
}

func dealContainerNames(r *rand.Rand, stock map[string][]string, key string, from []string, k int) ([]string, error) {
	if _, ok := stock[key]; !ok {
		s := append([]string(nil), from...)
		shuffle(r, s)
		stock[key] = s
	}
	s := stock[key]
	if len(s) < k {
		// Refill with modifier-qualified names that are strictly distinct
		// from the remaining stock and from each other in this refill.
		seen := make(map[string]bool, len(s)+len(from)*len(containerAdjs))
		for _, v := range s {
			seen[v] = true
		}
		extra := make([]string, 0, len(from))
		for _, v := range from {
			var cands []string
			for _, adj := range containerAdjs {
				nm := adj + " " + v
				if !seen[nm] {
					cands = append(cands, nm)
				}
			}
			if len(cands) == 0 {
				continue
			}
			chosen := pick(r, cands)
			seen[chosen] = true
			extra = append(extra, chosen)
		}
		shuffle(r, extra)
		s = append(s, extra...)
		if len(s) < k {
			return nil, fmt.Errorf("container: stock %s exhausted (%d remaining, need %d)", key, len(s), k)
		}
	}
	stock[key] = s[k:]
	return s[:k], nil
}

func buildContainerChunk(seed, userID string, n int) ([]rawPair, []rawCase, error) {
	if n <= 0 {
		return nil, nil, nil
	}
	r := stream(seed, "container", userID)
	const holdersPerTale = 5
	const thingsPerTale = 4
	const length = 11
	silentLevels := []int{1, 2, 3}

	usedSite := map[string]bool{}
	stock := map[string][]string{}
	deal := func(key string, from []string, k int) ([]string, error) {
		return dealContainerNames(r, stock, key, from, k)
	}
	siteDecks := map[string][]string{}
	nextSite := func(sc containerSetting) (string, error) {
		deckKey := sc.key
		if len(sc.sites) == 0 {
			deckKey = ":people"
		}
		deck, ok := siteDecks[deckKey]
		if !ok {
			if len(sc.sites) > 0 {
				deck = make([]string, 0, len(containerSitePrefixes)*len(sc.sites))
				for _, p := range containerSitePrefixes {
					for _, s := range sc.sites {
						deck = append(deck, p+" "+s)
					}
				}
			} else {
				deck = make([]string, 0, len(containerGiven)*len(containerFamily))
				for _, g := range containerGiven {
					for _, f := range containerFamily {
						deck = append(deck, g+" "+f)
					}
				}
			}
			shuffle(r, deck)
		}
		for len(deck) > 0 {
			name := deck[len(deck)-1]
			deck = deck[:len(deck)-1]
			if !usedSite[name] {
				usedSite[name] = true
				siteDecks[deckKey] = deck
				return name, nil
			}
		}
		siteDecks[deckKey] = nil
		return "", fmt.Errorf("container: setting %s exhausted unique site names", sc.key)
	}

	type tale struct {
		plan     containerPlan
		lines    []string
		question string
		answer   string
		kind     string
		rivals   []string // intra-tale rival sites (other items + slip oracles)
		allSites []string
	}

	tales := make([]*tale, 0, n)
	turn, level := r.IntN(len(containerSettings)), r.IntN(len(silentLevels))
	for i := 0; i < n; i++ {
		sc := containerSettings[(turn+i)%len(containerSettings)]
		silent := silentLevels[(level+i+i/len(containerSettings))%len(silentLevels)]
		plan, ok := makeContainerPlan(r, holdersPerTale, thingsPerTale, length, silent, challenge.MaxEvidencePairs)
		if !ok {
			return nil, nil, fmt.Errorf("container: failed to sample plan for %s", sc.key)
		}
		rawThings, err := deal(sc.key+":things", sc.things, thingsPerTale)
		if err != nil {
			return nil, nil, err
		}
		things := make([]string, thingsPerTale)
		for k, th := range rawThings {
			if sc.peopleMode {
				things[k] = th + " " + pick(r, containerOwners)
			} else {
				things[k] = pick(r, containerGiven) + " " + pick(r, containerOwners) + "'s " + th
			}
		}
		holders, err := deal(sc.key+":holders", containerHolderNames, holdersPerTale)
		if err != nil {
			return nil, nil, err
		}
		called := func(idx int) string { return "the " + holders[idx] + " " + sc.holder }

		siteNames := map[int]string{}
		var allSites []string
		for _, e := range plan.events {
			if e.Act == ContainerShift {
				sn, err := nextSite(sc)
				if err != nil {
					return nil, nil, err
				}
				siteNames[e.Site] = sn
				allSites = append(allSites, sn)
			}
		}

		ans := siteNames[plan.answer]
		placed := map[int]bool{}
		lines := make([]string, 0, len(plan.events))
		for idx, e := range plan.events {
			var forms []string
			switch e.Act {
			case ContainerStow:
				forms = containerStowForms
				if sc.peopleMode {
					forms = containerBoardForms
				}
			case ContainerShift:
				if !placed[e.A] {
					placed[e.A] = true
					forms = containerFirstForms
					if len(sc.sites) == 0 {
						forms = containerFirstPeopleForms
					}
				} else if PlayContainer(plan.events[:idx], nil).Count(e.A) == 0 {
					forms = containerBareForms
					if len(sc.sites) == 0 {
						forms = containerBarePeopleForms
					}
				} else {
					forms = containerShiftForms
					if len(sc.sites) == 0 {
						forms = containerShiftPeopleForms
					}
				}
			case ContainerPour:
				forms = containerPourForms
				if sc.peopleMode {
					forms = containerMoveGroupForms
				}
			case ContainerTrade:
				forms = containerTradeForms
				if sc.peopleMode {
					forms = containerSwapGroupForms
				}
			}
			x, a, b, at := things[e.Thing], called(e.A), called(e.B), siteNames[e.Site]
			lines = append(lines, spinPick(r, forms, map[string]string{
				"x": x, "X": capFirst(x), "a": a, "A": capFirst(a), "b": b, "s": at,
			}))
		}

		// Collect intra-tale rivals: other items' final sites + slip oracle sites
		// (council fix #2: ensures intra-tale dump guards!).
		var rivals []string
		addRival := func(s string) {
			if s != "" && s != ans && !slices.Contains(rivals, s) {
				rivals = append(rivals, s)
			}
		}
		end := PlayContainer(plan.events, nil)
		for k := 1; k < thingsPerTale; k++ {
			addRival(siteNames[end.Site(k)])
		}
		for _, slipName := range []string{"overlooks-unnamed-moves", "ignores-when", "stops-on-arrival", "takes-the-newest-site"} {
			addRival(siteNames[plan.slips[slipName]])
		}
		for _, s := range allSites {
			addRival(s)
		}

		qForms := containerWherePlace
		if len(sc.sites) == 0 {
			qForms = containerWherePerson
		}
		qText := capFirst(spinPick(r, containerAskLeads, nil) + " " + spinPick(r, qForms, map[string]string{"x": things[0]}))
		tales = append(tales, &tale{
			plan:     plan,
			lines:    lines,
			question: qText,
			answer:   ans,
			kind:     sc.key,
			rivals:   rivals,
			allSites: allSites,
		})
	}

	// Interleave tales chronologically while preserving each tale's internal order.
	type pos struct{ ti, ei int }
	next := make([]int, len(tales))
	left := 0
	for _, t := range tales {
		left += len(t.lines)
	}
	order := make([]pos, 0, left)
	for ; left > 0; left-- {
		k := r.IntN(left)
		for ti, t := range tales {
			rem := len(t.lines) - next[ti]
			if k < rem {
				order = append(order, pos{ti, next[ti]})
				next[ti]++
				break
			}
			k -= rem
		}
	}

	clock := time.Date(2026, time.April, 6, 7, 30, 0, 0, time.UTC)
	pairIndices := make([][]int, len(tales))
	rawPairs := make([]rawPair, 0, len(order))
	for _, p := range order {
		clock = clock.Add(time.Duration(70+r.IntN(260)) * time.Minute)
		idx := len(rawPairs)
		pairIndices[p.ti] = append(pairIndices[p.ti], idx)
		line := tales[p.ti].lines[p.ei]
		if r.IntN(2) == 0 {
			line = spinPick(r, containerLeadTalk, nil) + " " + line
		}
		if r.IntN(3) == 0 {
			line = line + " " + spinPick(r, containerTailTalk, nil)
		}
		rawPairs = append(rawPairs, rawPair{
			timestamp: clock.Format(time.RFC3339),
			prompt:    line,
			response:  spinPick(r, containerReplies, nil),
			isStory:   true,
		})
	}

	cases := make([]rawCase, 0, len(tales))
	for ti, t := range tales {
		ev := make([]int, 0, len(t.plan.needed))
		for _, k := range t.plan.needed {
			ev = append(ev, pairIndices[ti][k])
		}
		// Council fix #2: fill dump_guard with intra-tale rivals first (up to 4)
		// and cross-tale rivals for the remaining slots up to 8.
		var guard []string
		for _, rv := range t.rivals {
			if len(guard) >= 4 {
				break
			}
			if rv != t.answer && !slices.Contains(guard, rv) {
				guard = append(guard, rv)
			}
		}
		for k := 1; k < len(tales) && len(guard) < challenge.MaxDistractors; k++ {
			other := tales[(ti+k)%len(tales)]
			for _, rv := range other.rivals {
				if len(guard) < challenge.MaxDistractors && rv != t.answer && !slices.Contains(guard, rv) {
					guard = append(guard, rv)
					break
				}
			}
		}
		for _, rv := range t.rivals {
			if len(guard) >= challenge.MaxDistractors {
				break
			}
			if rv != t.answer && !slices.Contains(guard, rv) {
				guard = append(guard, rv)
			}
		}

		cases = append(cases, rawCase{
			questionType: fmt.Sprintf("pobi-container-%s-s%d", t.kind, len(t.plan.needed)-2),
			question:     t.question,
			expected:     t.answer,
			answerKind:   protocol.AnswerValue,
			dumpGuard:    guard,
			evidenceIdx:  ev,
		})
	}
	return rawPairs, cases, nil
}

var containerSettings = []containerSetting{
	{key: "crates", holder: "crate", sites: []string{"Depot", "Barn", "Warehouse", "Annex"},
		things: []string{"brass compass", "tea caddy", "folding stool", "copper kettle", "lantern globe", "brass scales", "wooden plane", "magnifying glass", "stone mortar", "tin funnel", "sewing box", "inkwell", "oil can", "spirit level", "hand bell", "candle snuffer", "oak mallet", "wax seal", "brass padlock", "pocket barometer"}},
	{key: "trunks", holder: "trunk", sites: []string{"Station", "Lodge", "Hall", "Cottage"},
		things: []string{"wool blanket", "leather satchel", "fountain pen", "velvet cloak", "silver frame", "binoculars", "chess board", "sketchbook", "scarf bundle", "violin bow", "camera lens", "silk shawl", "quill case", "brass telescope", "linen tablecloth", "clockwork timer", "map tube", "enamel mug", "pocket watch", "leather journal"}},
	{key: "baskets", holder: "hamper", sites: []string{"Pantry", "Cellar", "Larder", "Kitchen"},
		things: []string{"honey jar", "plum jam", "cider vinegar", "dried figs", "spice tin", "tea caddy", "olive oil flask", "apricot chutney", "ginger syrup", "saffron vial", "lemon curd", "coffee beans", "cocoa tin", "vanilla pods", "walnut jar", "pickled pears", "maple bottle", "mustard pot", "barley sack", "quince jelly"}},
	{key: "folders", holder: "folio", sites: nil,
		things: []string{"deed copy", "floor plan", "tax receipt", "lease draft", "choir score", "sketch sheet", "grant letter", "patent note", "audit sheet", "site survey", "insurance card", "charter page", "payroll sheet", "shipping bill", "recipe card", "map print", "membership roll", "warranty slip", "wiring diagram", "press clipping"}},
	{key: "cases", holder: "flight case", sites: nil,
		things: []string{"ribbon mic", "delay pedal", "tuning fork", "drum key", "capo clip", "cable tester", "brass mute", "mouthpiece", "metronome", "reed box", "bow rosin", "slide tube", "patch cord", "di box", "clip tuner", "pop filter", "pick tin", "strap lock", "headphone amp", "footswitch"}},
	{key: "minibuses", holder: "minibus", sites: []string{"Camp", "Pier", "Meadow", "Pavilion"}, peopleMode: true,
		things: []string{"Robin", "Milo", "Tamsin", "Saffron", "Kieran", "Maren", "Callum", "Freya", "Ronan", "Pippa", "Orla", "Declan", "Imogen", "Ewan", "Esme", "Lachlan", "Niamh", "Soren", "Bryn", "Elodie"}},
}

var containerStowForms = []string{
	"I [packed|tucked|placed] {x} [inside|into] {a}.",
	"{X} [went into|got stowed in|was put inside] {a} [earlier|this afternoon|today].",
	"Put {x} away inside {a} so it [wouldn't get lost|stays safe|is easy to move].",
}
var containerBoardForms = []string{
	"{X} [hopped onto|boarded|got into] {a}.",
	"We seated {x} inside {a} [before heading off|at check-in|for the trip].",
	"{X} took a seat on {a}.",
}
var containerFirstForms = []string{
	"{A} is [currently sitting|starting out|kept] at {s}.",
	"[Right now|At the start], {a} is stationed at {s}.",
	"We left {a} [waiting|parked] at {s} to begin with.",
}
var containerFirstPeopleForms = []string{
	"{s} [currently has|is holding|is looking after] {a} to start with.",
	"At the outset, {a} is sitting with {s}.",
	"We left {a} in {s}'s care for now.",
}
var containerShiftForms = []string{
	"[Moved|Hauled|Took] {a} — [along with everything inside it|contents and all|just as it was] — over to {s}.",
	"{A} [got taken|was driven|went] across to {s}, [with whatever was inside|still loaded up].",
	"Relocated {a} [as a whole|complete with its contents] to {s}.",
}
var containerShiftPeopleForms = []string{
	"Handed {a} [over|across] to {s}, [with everything still inside|contents untouched].",
	"{s} [took custody of|picked up|collected] {a} [and everything inside it|as packed].",
	"{A} went to {s} [with all its current contents|still full].",
}
var containerBareForms = []string{
	"Took the empty {a} [back over|across] to {s}.",
	"{A} was empty, so I [moved|wheeled|carried] it over to {s}.",
	"Shifted {a} (nothing in it at the time) to {s}.",
}
var containerBarePeopleForms = []string{
	"Passed the empty {a} over to {s}.",
	"{s} took {a} while it was empty.",
	"Left {a} — empty at that point — with {s}.",
}
var containerPourForms = []string{
	"[Emptied|Tipped|Transferred] [everything out of|the whole contents of] {a} into {b}, leaving {a} empty.",
	"Moved [every single thing|everything] inside {a} across into {b}; {a} stayed behind empty.",
	"Cleared {a} straight into {b}, [so nothing remained in {a}|leaving {a} completely bare].",
}
var containerMoveGroupForms = []string{
	"Everyone riding in {a} [transferred over to|moved across onto|switched into] {b}, leaving {a} empty.",
	"We shifted the whole group from {a} onto {b}; {a} was left empty.",
	"Cleared everyone out of {a} and put them all into {b}.",
}
var containerTradeForms = []string{
	"[Swapped|Exchanged|Traded] the [entire contents|full loads] of {a} and {b} with each other.",
	"Everything in {a} went into {b}, and [everything|whatever was] in {b} went into {a}.",
	"We traded what was inside {a} for what was inside {b}, [piece for piece|the whole lot both ways].",
}
var containerSwapGroupForms = []string{
	"The people in {a} and the people in {b} [swapped vehicles|traded places completely].",
	"Everyone in {a} moved to {b} while everyone in {b} moved into {a}.",
	"We exchanged the full passenger lists of {a} and {b}.",
}

var containerAskLeads = []string{
	"[After all the shifting around|Following every move and transfer|Going by my notes], ",
	"[Quick check|Remind me|Looking at the full log]: ",
	"[Tracing everything through to the end|All told], ",
}
var containerWherePlace = []string{
	"[where is|which site is] {x} [at now|now]?",
	"where has {x} [ended up|wound up]?",
	"which place would I find {x} at [today|right now]?",
}
var containerWherePerson = []string{
	"[who has|who is holding] {x} now?",
	"which person ended up with {x}?",
	"who is looking after {x} [today|right now]?",
}

var containerLeadTalk = []string{
	"[Quick log entry|Just wrapping up|One more note]:",
	"[Before it slips my mind|While I remember|Got this sorted]:",
	"[Been reorganising all afternoon|Another round of packing done].",
}
var containerTailTalk = []string{
	"[Glad to have that out of the way|Hope the weather holds|My back is feeling it now].",
	"[Making tea next|That should keep things tidy|Will double-check the labels tomorrow].",
}
var containerReplies = []string{
	"[Got it|Noted|All logged], [I'll keep track of where that is|saved in your diary|recorded].",
	"[Understood|Fair enough|Sounds organised] — [noted|filed away|logged for you].",
	"[Thanks for the update|Good to know|Duly noted], [I've kept that in mind|everything is recorded].",
}

var containerHolderNames = []string{
	"cedar", "canvas", "wicker", "copper", "cobalt", "crimson", "ochre", "pewter",
	"walnut", "linen", "birch", "indigo", "russet", "olive", "slate", "brass",
	"amber", "ash", "spruce", "teal", "burgundy", "flax", "hazel", "mahogany",
	"maple", "saffron", "sienna", "terracotta", "umber", "verdigris", "willow", "zinc",
}
var containerAdjs = []string{
	"vintage", "spare", "folding", "heavy", "compact", "painted", "polished", "wrapped",
}
var containerSitePrefixes = []string{
	"Northgate", "Brampton", "Larkspur", "Whitby", "Kestrel", "Alder", "Cromer", "Dorking",
	"Evesham", "Falmouth", "Grantham", "Hexham", "Ilkley", "Kendal", "Ludlow", "Malvern",
	"Newark", "Oswestry", "Penrith", "Ripon", "Settle", "Tavistock", "Ulverston", "Wareham",
	"Bakewell", "Chard", "Diss", "Ely", "Frome", "Glaston", "Henley", "Kelso",
}
var containerGiven = []string{
	"Arthur", "Beryl", "Cedric", "Doris", "Edgar", "Flora", "Gordon", "Hilda",
	"Irving", "Joan", "Keith", "Lois", "Morris", "Nadia", "Oliver", "Pearl",
	"Ralph", "Sybil", "Trevor", "Una", "Vernon", "Wendy", "Albert", "Mavis",
}
var containerOwners = []string{
	"Barker", "Clarke", "Draper", "Fletcher", "Glover", "Harper", "Lister", "Mason",
	"Naylor", "Parker", "Quarry", "Sawyer", "Thatcher", "Turner", "Walker", "Weaver",
}
var containerFamily = []string{
	"Abbott", "Bennett", "Carter", "Dawson", "Ellis", "Foster", "Gibson", "Holmes",
	"Jennings", "Kemp", "Lawson", "Mitchell", "Newman", "Palmer", "Quinn", "Robson",
	"Spencer", "Taylor", "Vaughan", "Watson", "Young", "Barton", "Cross", "Field",
}
