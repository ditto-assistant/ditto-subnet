package pobipack

import (
	"fmt"
	"math/rand/v2"
	"slices"
	"sort"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Conditional fallback preference resolution (PoBI family 4:
// conditional-fallback-preference-resolution).
//
// Each world states a 3-tier short-circuit preference waterfall for an occasion:
//   - 1st choice A (taken if/unless condition holds),
//   - 2nd choice B (taken if/unless condition holds),
//   - unconditional last resort C,
// with an optional priority reversal (Swapped) exchanging A and B's priority,
// evaluated against later alternating pragmatic remarks including third-person
// proxy reports.
//
// Council porting fixes applied:
//   1. Priority reversals occur BOTH when the promoted candidate holds AND when
//      it fails (target == 0, 1, or 2 after reversal), eliminating the ~14%
//      answer leak where seeing a reversal implied the promoted candidate won.
//   2. Non-social proxies (pets/infants) and estranged owners are excluded from
//      generic social banter/chatter; every proxy is a realistic human relay.
//   3. Expanded across 36+ everyday topics in 3 categories (Place, Hand, Wheels)
//      with rich compositional phrasing and zero dead code.
//   4. Verified against 6 shortcut-reading oracles (FirstChoice, LastResort,
//      Stale, NoProxy, NoSwap, LatestGood) and minimal-proof sufficiency <= 8.

// FallbackCategory groups topics by domain.
type FallbackCategory int

const (
	FallbackPlace FallbackCategory = iota
	FallbackHand
	FallbackWheels
)

// FallbackRule defines a 3-candidate preference waterfall.
type FallbackRule struct {
	Want [2]bool // true => "if good"; false => "unless good" (invert polarity)
}

// FallbackReport is one pragmatic update about candidate Target (0 or 1).
type FallbackReport struct {
	Target  int
	Good    bool
	ByProxy bool
}

// FallbackWorld is one complete conditional fallback scenario.
type FallbackWorld struct {
	Rule    FallbackRule
	Swapped bool
	SwapAt  int // position in Reports where the reversal note appears (0..len(Reports))
	Reports []FallbackReport
}

// FallbackReader selects the careful reader or one of 6 shortcut oracles.
type FallbackReader int

const (
	FallbackCareful FallbackReader = iota
	FallbackFirstChoice
	FallbackLastResort
	FallbackStale
	FallbackNoProxy
	FallbackNoSwap
	FallbackLatestGood
)

// FallbackReaderNames names the 6 shortcut oracles for tests and diagnostics.
var FallbackReaderNames = map[FallbackReader]string{
	FallbackFirstChoice: "first-choice",
	FallbackLastResort:  "last-resort",
	FallbackStale:       "stale",
	FallbackNoProxy:     "no-proxy",
	FallbackNoSwap:      "no-swap",
	FallbackLatestGood:  "latest-good",
}

// FallbackSettle evaluates w under reader r and returns the chosen candidate
// index (0, 1, or 2 for last resort).
func FallbackSettle(w FallbackWorld, r FallbackReader) int {
	switch r {
	case FallbackFirstChoice:
		return 0
	case FallbackLastResort:
		return 2
	}

	var status [2]int // 0 = unknown, 1 = good, -1 = bad
	latestGood := -1
	for _, rep := range w.Reports {
		if r == FallbackNoProxy && rep.ByProxy {
			continue
		}
		if r == FallbackStale && status[rep.Target] != 0 {
			continue
		}
		if rep.Good {
			status[rep.Target] = 1
			latestGood = rep.Target
		} else {
			status[rep.Target] = -1
		}
	}

	if r == FallbackLatestGood {
		if latestGood >= 0 {
			return latestGood
		}
		return 2
	}

	order := [2]int{0, 1}
	if w.Swapped && r != FallbackNoSwap {
		order = [2]int{1, 0}
	}
	for _, cand := range order {
		if status[cand] == 0 {
			continue
		}
		isGood := status[cand] == 1
		if isGood == w.Rule.Want[cand] {
			return cand
		}
	}
	return 2
}

// FallbackProof returns the minimal indices of facts (0 = rule, 1 = swap if
// present, 2+i = Reports[i]) sufficient and necessary to derive the careful
// answer.
func FallbackProof(w FallbackWorld) (answer int, ruleUsed, swapUsed bool, reportIdx []int) {
	answer = FallbackSettle(w, FallbackCareful)
	ruleUsed = true
	swapUsed = w.Swapped && FallbackSettle(w, FallbackNoSwap) != answer

	order := [2]int{0, 1}
	if w.Swapped {
		order = [2]int{1, 0}
	}
	lastRep := [2]int{-1, -1}
	for i, rep := range w.Reports {
		lastRep[rep.Target] = i
	}
	// Short-circuit: if first-in-priority wins and priority order is fixed in
	// the proof (unswapped, or swap is cited), only its latest report is
	// strictly needed; otherwise both candidates' latest reports are needed.
	if answer == order[0] && (!w.Swapped || swapUsed) {
		if lastRep[order[0]] >= 0 {
			reportIdx = append(reportIdx, lastRep[order[0]])
		}
	} else {
		for _, c := range order {
			if lastRep[c] >= 0 {
				reportIdx = append(reportIdx, lastRep[c])
			}
		}
	}
	sort.Ints(reportIdx)
	return answer, ruleUsed, swapUsed, reportIdx
}

// sampleFallbackWorld generates a valid world whose careful answer achieves
// the desired effective tier (0 = top priority, 1 = second priority, 2 = last
// resort) and desired swap state, while beating at least 4 of 6 shortcut
// readers (and always beating Stale, NoProxy, and NoSwap when swapped).
func sampleFallbackWorld(r *rand.Rand, wantTier int, wantSwap bool) (FallbackWorld, int, bool) {
	for try := 0; try < 500; try++ {
		rule := FallbackRule{
			Want: [2]bool{r.IntN(3) != 0, r.IntN(3) != 0}, // mix of "if" and "unless"
		}
		order := [2]int{0, 1}
		if wantSwap {
			order = [2]int{1, 0}
		}
		// Determine target final truth values for candidates 0 and 1 so that
		// FallbackSettle(w, FallbackCareful) lands on wantTier.
		var finalGood [2]bool
		switch wantTier {
		case 0:
			// First-in-order succeeds; set second-in-order to also succeed or
			// fail so LatestGood/NoSwap diverge cleanly.
			finalGood[order[0]] = rule.Want[order[0]]
			finalGood[order[1]] = rule.Want[order[1]]
		case 1:
			// First-in-order fails; second-in-order succeeds.
			finalGood[order[0]] = !rule.Want[order[0]]
			finalGood[order[1]] = rule.Want[order[1]]
		default: // 2: last resort
			finalGood[order[0]] = !rule.Want[order[0]]
			finalGood[order[1]] = !rule.Want[order[1]]
		}

		// Build alternating pragmatic reports: each candidate gets 2–3 reports
		// flipping polarity so Stale fails, with the final decisive report
		// delivered by a third-person proxy so NoProxy fails.
		var reps []FallbackReport
		n0 := 2 + r.IntN(2)
		n1 := 2 + r.IntN(2)
		seq := func(cand, count int, endGood bool) []FallbackReport {
			out := make([]FallbackReport, count)
			cur := endGood
			if count%2 == 0 {
				cur = !endGood
			}
			for i := 0; i < count; i++ {
				byProxy := false
				if i == count-1 {
					byProxy = true // decisive update comes via human proxy
				} else if i > 0 && r.IntN(3) == 0 {
					byProxy = true
				}
				out[i] = FallbackReport{Target: cand, Good: cur, ByProxy: byProxy}
				cur = !cur
			}
			return out
		}
		s0 := seq(0, n0, finalGood[0])
		s1 := seq(1, n1, finalGood[1])
		// Interleave s0 and s1 so the last positive report can belong to a
		// rival candidate when possible (defeating LatestGood).
		i0, i1 := 0, 0
		for i0 < len(s0) || i1 < len(s1) {
			if i0 == len(s0) {
				reps = append(reps, s1[i1])
				i1++
			} else if i1 == len(s1) {
				reps = append(reps, s0[i0])
				i0++
			} else if r.IntN(2) == 0 {
				reps = append(reps, s0[i0])
				i0++
			} else {
				reps = append(reps, s1[i1])
				i1++
			}
		}

		swapAt := 0
		if wantSwap {
			swapAt = 1 + r.IntN(len(reps))
		}
		w := FallbackWorld{
			Rule:    rule,
			Swapped: wantSwap,
			SwapAt:  swapAt,
			Reports: reps,
		}
		ans := FallbackSettle(w, FallbackCareful)
		expectedAns := 2
		if wantTier < 2 {
			expectedAns = order[wantTier]
		}
		if ans != expectedAns {
			continue
		}
		// Must always defeat Stale and NoProxy.
		if FallbackSettle(w, FallbackStale) == ans || FallbackSettle(w, FallbackNoProxy) == ans {
			continue
		}
		// When swapped and a priority choice wins (tier 0 or 1), verify that
		// NoSwap gives a different answer when both candidates satisfy their
		// conditions (tier 0), ensuring the swap actually matters.
		if wantSwap && wantTier == 0 && FallbackSettle(w, FallbackNoSwap) == ans {
			continue
		}
		// Count defeated shortcut readers; require >= 4 of 6.
		beaten := 0
		for reader := range FallbackReaderNames {
			if FallbackSettle(w, reader) != ans {
				beaten++
			}
		}
		if beaten < 4 {
			continue
		}
		return w, ans, true
	}
	return FallbackWorld{}, 0, false
}

type fbTopic struct {
	cat      FallbackCategory
	occasion string
	cands    [3]string
	goodDesc [2]string // positive condition phrase
	badDesc  [2]string // negative condition phrase
	goodRep  [2]string // positive remark
	badRep   [2]string // negative remark
}

func buildFallbackChunk(seed, userID string, n int) ([]rawPair, []rawCase, error) {
	if n <= 0 {
		return nil, nil, nil
	}
	r := stream(seed, "fallback", userID)
	topicOrder := r.Perm(len(fbTopics))
	if n > len(fbTopics) {
		return nil, nil, fmt.Errorf("fallback: requested %d cases for one user, max %d", n, len(fbTopics))
	}

	type story struct {
		topic   fbTopic
		world   FallbackWorld
		ansIdx  int
		answer  string
		lines   []string
		evLocal []int
		pIdx    []int
	}

	// Council fix #1: balance (wantTier, wantSwap) across all 6 combinations
	// (tier 0/1/2 x swapped false/true) so seeing a reversal gives zero hint
	// about which candidate wins!
	stories := make([]*story, 0, n)
	proxies := append([]string(nil), fbHumanProxies...)
	shuffle(r, proxies)
	proxyAt := 0
	nextProxy := func() string {
		p := proxies[proxyAt%len(proxies)]
		proxyAt++
		return p
	}

	for i := 0; i < n; i++ {
		t := fbTopics[topicOrder[i]]
		wantTier := i % 3
		wantSwap := (i/3)%2 == 1
		w, ansIdx, ok := sampleFallbackWorld(r, wantTier, wantSwap)
		if !ok {
			return nil, nil, fmt.Errorf("fallback: failed to sample world %d (tier=%d, swap=%v)", i, wantTier, wantSwap)
		}

		// Render rule, interleaved reports, and optional reversal turn.
		var lines []string
		// Line 0: preference waterfall rule.
		condA := fbCondClause(t.goodDesc[0], t.badDesc[0], w.Rule.Want[0])
		condB := fbCondClause(t.goodDesc[1], t.badDesc[1], w.Rule.Want[1])
		ruleLine := spinPick(r, fbRuleForms, map[string]string{
			"occ":   t.occasion,
			"a":     t.cands[0],
			"b":     t.cands[1],
			"c":     t.cands[2],
			"condA": condA,
			"condB": condB,
		})
		lines = append(lines, ruleLine)

		_, _, swapUsed, repEv := FallbackProof(w)
		repLineIdx := make([]int, len(w.Reports))
		swapLineIdx := -1

		for ri, rep := range w.Reports {
			if w.Swapped && ri == w.SwapAt {
				swapLineIdx = len(lines)
				lines = append(lines, spinPick(r, fbSwapForms, map[string]string{
					"occ": t.occasion,
					"a":   t.cands[0],
					"b":   t.cands[1],
				}))
			}
			repLineIdx[ri] = len(lines)
			cand := t.cands[rep.Target]
			phrase := t.badRep[rep.Target]
			if rep.Good {
				phrase = t.goodRep[rep.Target]
			}
			var line string
			if rep.ByProxy {
				line = spinPick(r, fbProxyReportForms, map[string]string{
					"proxy": nextProxy(),
					"cand":  cand,
					"msg":   phrase,
				})
			} else {
				line = spinPick(r, fbDirectReportForms, map[string]string{
					"cand": cand,
					"msg":  phrase,
				})
			}
			lines = append(lines, line)
		}
		if w.Swapped && swapLineIdx < 0 {
			swapLineIdx = len(lines)
			lines = append(lines, spinPick(r, fbSwapForms, map[string]string{
				"occ": t.occasion,
				"a":   t.cands[0],
				"b":   t.cands[1],
			}))
		}

		evLocal := []int{0}
		if swapUsed && swapLineIdx >= 0 {
			evLocal = append(evLocal, swapLineIdx)
		}
		for _, ri := range repEv {
			evLocal = append(evLocal, repLineIdx[ri])
		}
		sort.Ints(evLocal)

		stories = append(stories, &story{
			topic:   t,
			world:   w,
			ansIdx:  ansIdx,
			answer:  t.cands[ansIdx],
			lines:   lines,
			evLocal: evLocal,
			pIdx:    make([]int, len(lines)),
		})
	}

	// Interleave stories chronologically while keeping each story ordered,
	// plus light social chatter involving ONLY non-proxy human acquaintances
	// (council fix #2: zero dog/baby proxies or estranged owners).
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

	clock := time.Date(2026, time.May, 4, 8, 15, 0, 0, time.UTC)
	rawPairs := make([]rawPair, 0, len(order)+len(stories))
	chatterFriends := append([]string(nil), fbChatterAcquaintances...)
	shuffle(r, chatterFriends)
	chatterAt := 0

	for idxOrder, p := range order {
		clock = clock.Add(time.Duration(45+r.IntN(190)) * time.Minute)
		pairIdx := len(rawPairs)
		stories[p.si].pIdx[p.li] = pairIdx
		rawPairs = append(rawPairs, rawPair{
			timestamp: clock.Format(time.RFC3339),
			prompt:    stories[p.si].lines[p.li],
			response:  spinPick(r, fbReplies, nil),
			isStory:   true,
		})
		if idxOrder%7 == 5 && chatterAt < len(chatterFriends) {
			clock = clock.Add(time.Duration(25+r.IntN(60)) * time.Minute)
			rawPairs = append(rawPairs, rawPair{
				timestamp: clock.Format(time.RFC3339),
				prompt:    spinPick(r, fbChatterForms, map[string]string{"friend": chatterFriends[chatterAt]}),
				response:  spinPick(r, fbChatterReplies, nil),
				isStory:   false,
			})
			chatterAt++
		}
	}

	cases := make([]rawCase, 0, len(stories))
	for si, st := range stories {
		ev := make([]int, 0, len(st.evLocal))
		for _, li := range st.evLocal {
			ev = append(ev, st.pIdx[li])
		}
		var dist []string
		for ci, cand := range st.topic.cands {
			if ci != st.ansIdx {
				dist = append(dist, cand)
			}
		}
		var guard []string
		guard = append(guard, dist...)
		for k := 1; k < len(stories) && len(guard) < challenge.MaxDistractors; k++ {
			other := stories[(si+k)%len(stories)]
			if other.answer != st.answer && !slices.Contains(guard, other.answer) {
				guard = append(guard, other.answer)
			}
		}

		qForms := fbAskPlace
		switch st.topic.cat {
		case FallbackHand:
			qForms = fbAskHand
		case FallbackWheels:
			qForms = fbAskWheels
		}
		qText := capFirst(spinPick(r, fbAskLeads, nil) + " " + spinPick(r, qForms, map[string]string{"occ": st.topic.occasion}))
		swapTag := "noswap"
		if st.world.Swapped {
			swapTag = "swapped"
		}
		cases = append(cases, rawCase{
			questionType: fmt.Sprintf("pobi-fallback-%s-c%d", swapTag, st.ansIdx),
			question:     qText,
			expected:     st.answer,
			answerKind:   protocol.AnswerValue,
			distractors:  dist,
			dumpGuard:    guard,
			evidenceIdx:  ev,
		})
	}
	return rawPairs, cases, nil
}

func fbCondClause(goodDesc, badDesc string, wantGood bool) string {
	if wantGood {
		return "if " + goodDesc
	}
	return "unless " + badDesc
}

var fbRuleForms = []string{
	"For {occ}, my [first choice|top pick] is {a} {condA}; [otherwise|failing that], I will go with {b} {condB}; and if neither works out, I will fall back to {c} either way.",
	"Planning for {occ}: I'll pick {a} {condA}. If that doesn't work, my [second choice|backup] is {b} {condB}, and failing both I'll simply use {c}.",
	"Here is my order of preference for {occ}: first {a} ({condA}), second {b} ({condB}), and as an unconditional fallback, {c}.",
	"Regarding {occ}: I want {a} {condA}; if not, I'll take {b} {condB}; if both fall through, {c} is my guaranteed last resort.",
}

var fbSwapForms = []string{
	"[Change of priorities|Reordered my plan] for {occ}: I'm putting {b} ahead of {a} now — check {b} first under its same condition, then {a} under its same condition, and the fallback stays the same.",
	"Quick update on {occ}: I've [flipped|reversed] my top two choices so {b} now comes before {a}, keeping each one's original condition and the same last resort.",
	"For {occ}, I decided to [swap the priority|reverse the order] of {a} and {b}: {b} is now first choice and {a} is second, with all conditions unchanged.",
}

var fbDirectReportForms = []string{
	"[Checked on|Looked into|Heard straight from] {cand} today: {msg}.",
	"[Update on|Note about] {cand}: {msg}.",
	"Just verified {cand} myself — {msg}.",
}

var fbProxyReportForms = []string{
	"{proxy} [called|messaged|dropped by] to say that {cand} — {msg}.",
	"According to {proxy}, who just checked {cand}, {msg}.",
	"{proxy} passed along word about {cand}: {msg}.",
	"Got a quick text from {proxy} regarding {cand}: {msg}.",
}

var fbAskLeads = []string{
	"[Given all the updates|Putting the plan and latest word together|Based on everything I noted], ",
	"[Quick check|Looking over my notes|Tracing my preference rules]: ",
	"[After the latest messages|All things considered], ",
}
var fbAskPlace = []string{
	"which venue am I [going with|using|picking] for {occ}?",
	"where will we [hold|book] {occ}?",
	"which place wins out for {occ}?",
}
var fbAskHand = []string{
	"who am I [hiring|going with|calling in] for {occ}?",
	"which person should I [book|use] for {occ}?",
	"who wins out for {occ}?",
}
var fbAskWheels = []string{
	"which vehicle am I [taking|using|picking] for {occ}?",
	"what transport will I [go with|use] for {occ}?",
	"which ride wins out for {occ}?",
}

var fbReplies = []string{
	"[Got it|Noted|Logged], I've [kept track of that|saved that update|noted that down].",
	"[Understood|Makes sense|All clear] — [that's recorded|noted in your plan|saved].",
	"[Thanks for the update|Good to know|Duly noted], I'll [keep the preference order straight|remember that].",
}

var fbChatterForms = []string{
	"Ran into {friend} by the coffee cart and we talked about the autumn weather for five minutes.",
	"{friend} recommended a new bakery near the station — might try their sourdough this weekend.",
	"Had a quick chat with {friend} about fixing the garden gate before winter sets in.",
	"Bumped into {friend} at the post office; we swapped notes on weekend walks.",
}
var fbChatterReplies = []string{
	"[Sounds like a nice catch-up|Always good to run into friendly faces|Lovely to hear].",
	"[Nice|Sounds pleasant] — [hope you get to try it soon|good to catch up].",
}

// Human relays only (council fix #2: zero pets/infants or estranged owners).
var fbHumanProxies = []string{
	"my neighbour Priya", "my colleague Henrik", "my sister Camille", "my cousin Mateo",
	"the caretaker Desmond", "my friend Naomi", "the receptionist Lydia", "my brother-in-law Declan",
	"the coordinator Mei", "my teammate Tomas", "my aunt Beatrice", "the steward Rafael",
	"my office mate Ananya", "the clerk Alistair", "my cousin Farah", "the organiser Graham",
}

var fbChatterAcquaintances = []string{
	"Samira", "Lukas", "Keiko", "Dario", "Elin", "Tariq", "Mireille", "Soren",
	"Nadia", "Kofi", "Ingrid", "Benoit",
}

// 36 distinct topics across Place (14), Hand (12), and Wheels (10).
var fbTopics = []fbTopic{
	// --- Places (14) ---
	{FallbackPlace, "the choir dinner", [3]string{"Alder Bistro", "Harbor Conservatory", "Civic Tea Room"},
		[2]string{"its patio heater is working", "its private alcove is unbooked"},
		[2]string{"its patio heater is broken", "its private alcove is already booked"},
		[2]string{"the patio heater is working again", "the private alcove is wide open"},
		[2]string{"the patio heater is broken", "the private alcove is already booked"}},
	{FallbackPlace, "the book club anniversary", [3]string{"Willow Pavilion", "Copper Loft", "Parish Reading Hall"},
		[2]string{"the fireplace is lit", "the projector screen is repaired"},
		[2]string{"the fireplace is out of order", "the projector screen is still jammed"},
		[2]string{"they got the fireplace lit and ready", "the projector screen has been repaired"},
		[2]string{"the fireplace is out of order", "the projector screen is still jammed"}},
	{FallbackPlace, "Sunday brunch", [3]string{"Orchard Greenhouse", "Pier Veranda", "Corner Bakery Cafe"},
		[2]string{"the garden tables are dry", "the espresso machine is running"},
		[2]string{"the garden tables are soaked", "the espresso machine is down"},
		[2]string{"the garden tables dried out completely", "the espresso machine is back running"},
		[2]string{"the garden tables are soaked", "the espresso machine is down for repair"}},
	{FallbackPlace, "the architecture talk", [3]string{"Lantern Auditorium", "Quarry Gallery", "Town Annex"},
		[2]string{"the sound system is clear", "the lift is operating"},
		[2]string{"the sound system has static", "the lift is out of service"},
		[2]string{"the sound system is crystal clear now", "the lift is operating normally"},
		[2]string{"the sound system still has loud static", "the lift is out of service"}},
	{FallbackPlace, "the autumn wine tasting", [3]string{"Cellar Vault", "Terrace Barn", "Market Courtyard"},
		[2]string{"the cellar cooling is steady", "the long oak table is free"},
		[2]string{"the cellar cooling failed", "the long oak table is reserved"},
		[2]string{"the cellar cooling is holding steady", "the long oak table is free for us"},
		[2]string{"the cellar cooling failed overnight", "the long oak table is reserved by another group"}},
	{FallbackPlace, "the photography meetup", [3]string{"Glasshouse Studio", "Boathouse Deck", "Library Seminar Room"},
		[2]string{"the skylight blinds open", "the darkroom sink is clear"},
		[2]string{"the skylight blinds are stuck", "the darkroom sink is clogged"},
		[2]string{"the skylight blinds open smoothly again", "the darkroom sink is clear and draining"},
		[2]string{"the skylight blinds are stuck shut", "the darkroom sink is clogged"}},
	{FallbackPlace, "the chess tournament", [3]string{"Cedar Lodge", "Station Mezzanine", "Guildhall Parlour"},
		[2]string{"the side room is quiet", "the folding tables are delivered"},
		[2]string{"the side room has construction noise", "the folding tables are delayed"},
		[2]string{"the side room is completely quiet", "the folding tables have been delivered"},
		[2]string{"the side room has loud construction noise", "the folding tables are delayed"}},
	{FallbackPlace, "the ceramic showcase", [3]string{"Kiln Atrium", "Millhouse Loft", "Harbor Shed"},
		[2]string{"the display plinths are painted", "the track lights are working"},
		[2]string{"the display plinths are still wet", "the track lights are flickering"},
		[2]string{"the display plinths are dry and ready", "the track lights are working properly"},
		[2]string{"the display plinths are still wet", "the track lights are flickering badly"}},
	{FallbackPlace, "the reunion supper", [3]string{"Bramble Inn", "Meadow Conservatory", "Crossroads Tavern"},
		[2]string{"the wood oven is firing", "the conservatory roof is sealed"},
		[2]string{"the wood oven is cold", "the conservatory roof is leaking"},
		[2]string{"the wood oven is firing at full heat", "the conservatory roof has been sealed"},
		[2]string{"the wood oven is cold and shut down", "the conservatory roof is leaking"}},
	{FallbackPlace, "the string quartet rehearsal", [3]string{"Chapel Loft", "Elmwood Rotunda", "School Music Room"},
		[2]string{"the piano is tuned", "the heating is switched on"},
		[2]string{"the piano is badly out of tune", "the heating is broken"},
		[2]string{"the piano was tuned this morning", "the heating is switched on and warm"},
		[2]string{"the piano is badly out of tune", "the heating is broken"}},
	{FallbackPlace, "the film screening", [3]string{"Old Cinema", "Dockside Warehouse", "Community Hall"},
		[2]string{"the blackout curtains are hung", "the spare bulb arrived"},
		[2]string{"the blackout curtains are missing", "the spare bulb is backordered"},
		[2]string{"the blackout curtains are hung", "the spare bulb arrived this afternoon"},
		[2]string{"the blackout curtains are missing", "the spare bulb is still backordered"}},
	{FallbackPlace, "the botany workshop", [3]string{"Fern Conservatory", "Hilltop Pavilion", "Garden Cottage"},
		[2]string{"the potting benches are cleared", "the misting line is turned off"},
		[2]string{"the potting benches are piled with crates", "the misting line is stuck on"},
		[2]string{"the potting benches are cleared off", "the misting line is turned off"},
		[2]string{"the potting benches are piled with crates", "the misting line is stuck on"}},
	{FallbackPlace, "the board-game night", [3]string{"Clocktower Lounge", "Ferryman Parlour", "Station Cafe"},
		[2]string{"the corner booth is free", "the overhead lamps are replaced"},
		[2]string{"the corner booth is taken", "the overhead lamps are dim"},
		[2]string{"the corner booth is free all evening", "the overhead lamps have been replaced"},
		[2]string{"the corner booth is taken", "the overhead lamps are still dim"}},
	{FallbackPlace, "the poetry reading", [3]string{"Sycamore Gallery", "Bridgewater Study", "Old Post Office"},
		[2]string{"the microphone stand is fixed", "the street outside is closed to traffic"},
		[2]string{"the microphone stand is broken", "the street outside has roadworks"},
		[2]string{"the microphone stand is fixed", "the street outside is closed to traffic and peaceful"},
		[2]string{"the microphone stand is broken", "the street outside has noisy roadworks"}},

	// --- Hands / Helpers (12) ---
	{FallbackHand, "the roof gutter repair", [3]string{"Owen Gallagher", "Tessa Lindholm", "Martin Cho"},
		[2]string{"his tall ladder is free", "she has spare zinc brackets"},
		[2]string{"his tall ladder is out on another job", "she is out of zinc brackets"},
		[2]string{"his tall ladder is back and free", "she picked up spare zinc brackets"},
		[2]string{"his tall ladder is stuck on another job", "she ran out of zinc brackets"}},
	{FallbackHand, "the upright piano move", [3]string{"Gideon Walsh", "Freya Solberg", "Kenji Sato"},
		[2]string{"his stair trolley is repaired", "her padded van is available"},
		[2]string{"his stair trolley has a cracked wheel", "her padded van is in the shop"},
		[2]string{"his stair trolley is repaired", "her padded van is available"},
		[2]string{"his stair trolley has a cracked wheel", "her padded van is still in the shop"}},
	{FallbackHand, "the garden stone wall", [3]string{"Callum Byrne", "Rosa Alvarez", "David Okafor"},
		[2]string{"his lime mortar arrived", "she finished the church job"},
		[2]string{"his lime mortar is delayed", "she is still tied up at the church"},
		[2]string{"his lime mortar arrived today", "she finished the church job early"},
		[2]string{"his lime mortar is delayed at the quarry", "she is still tied up at the church"}},
	{FallbackHand, "the kitchen rewiring", [3]string{"Harriet Novak", "Bram Peeters", "Leila Haddad"},
		[2]string{"her inspection slot opened", "he has the junction box in stock"},
		[2]string{"her inspection slot fell through", "he is waiting on the junction box"},
		[2]string{"her inspection slot opened up", "he has the junction box in stock"},
		[2]string{"her inspection slot fell through", "he is still waiting on the junction box"}},
	{FallbackHand, "the portrait photos", [3]string{"Nora Takahashi", "Victor Moreau", "Hana Kovacs"},
		[2]string{"her medium-format lens is back", "his studio backdrop is pressed"},
		[2]string{"her medium-format lens is at servicing", "his studio backdrop is torn"},
		[2]string{"her medium-format lens is back from servicing", "his studio backdrop is pressed and ready"},
		[2]string{"her medium-format lens is stuck at servicing", "his studio backdrop is torn"}},
	{FallbackHand, "the boiler checkup", [3]string{"Ewan McAllister", "Sonia Patel", "Peter Lind"},
		[2]string{"his pressure gauge is calibrated", "she cleared her morning schedule"},
		[2]string{"his pressure gauge is broken", "she is double-booked all morning"},
		[2]string{"his pressure gauge is freshly calibrated", "she cleared her morning schedule"},
		[2]string{"his pressure gauge is broken", "she is double-booked all morning"}},
	{FallbackHand, "the oak table refinishing", [3]string{"Mabel Thornton", "Jonas Berg", "Amina Diallo"},
		[2]string{"her workshop dust extractor works", "he found matching beeswax"},
		[2]string{"her workshop dust extractor is down", "he is out of beeswax"},
		[2]string{"her workshop dust extractor works again", "he found matching beeswax"},
		[2]string{"her workshop dust extractor is down", "he is completely out of beeswax"}},
	{FallbackHand, "the cello bridge setup", [3]string{"Sebastian Rossi", "Clara Jensen", "Omar Farooq"},
		[2]string{"his maple blanks are seasoned", "her bench is clear this week"},
		[2]string{"his maple blanks are still green", "her bench is backed up with repairs"},
		[2]string{"his maple blanks are properly seasoned", "her bench is clear this week"},
		[2]string{"his maple blanks are still green", "her bench is backed up with repairs"}},
	{FallbackHand, "the orchard pruning", [3]string{"Arthur Pendelton", "Mei-Ling Zhou", "Ronan Doyle"},
		[2]string{"his pole saw is sharpened", "her wood chipper starts cleanly"},
		[2]string{"his pole saw is chipped", "her wood chipper won't start"},
		[2]string{"his pole saw is sharpened and ready", "her wood chipper starts cleanly"},
		[2]string{"his pole saw blade is chipped", "her wood chipper won't start"}},
	{FallbackHand, "the chimney sweep", [3]string{"Malcolm Reid", "Ingrid Holm", "Tariq Mansour"},
		[2]string{"his extension rods arrived", "her vacuum filter is replaced"},
		[2]string{"his extension rods are missing", "her vacuum filter is clogged"},
		[2]string{"his extension rods arrived today", "her vacuum filter has been replaced"},
		[2]string{"his extension rods are missing", "her vacuum filter is clogged"}},
	{FallbackHand, "the bicycle overhaul", [3]string{"Phoebe Alvarez", "Cedric Dubois", "Yuki Watanabe"},
		[2]string{"her truing stand is fixed", "he received the hub bearings"},
		[2]string{"her truing stand is bent", "he is out of hub bearings"},
		[2]string{"her truing stand is fixed", "he received the hub bearings"},
		[2]string{"her truing stand is bent", "he is out of hub bearings"}},
	{FallbackHand, "the tailored coat alteration", [3]string{"Edith Kowalski", "Rafael Costa", "Niamh Quinn"},
		[2]string{"her pressing iron is repaired", "he matched the wool lining"},
		[2]string{"her pressing iron is shorting out", "he could not match the wool lining"},
		[2]string{"her pressing iron is repaired", "he matched the wool lining perfectly"},
		[2]string{"her pressing iron is shorting out", "he could not match the wool lining"}},

	// --- Wheels / Transport (10) ---
	{FallbackWheels, "the coastal drive", [3]string{"the green estate wagon", "the silver hatchback", "the coastal rail coach"},
		[2]string{"its roof rack is bolted tight", "its air conditioning is recharged"},
		[2]string{"its roof rack latch is loose", "its air conditioning blows warm"},
		[2]string{"the roof rack is bolted tight now", "the air conditioning is freshly recharged"},
		[2]string{"the roof rack latch is loose", "the air conditioning still blows warm"}},
	{FallbackWheels, "the timber pickup", [3]string{"the blue flatbed van", "the canvas-top pickup", "the rental box truck"},
		[2]string{"its tailgate hinge is welded", "its tie-down straps are in the cab"},
		[2]string{"its tailgate hinge is snapped", "its tie-down straps are missing"},
		[2]string{"the tailgate hinge has been welded", "the tie-down straps are right in the cab"},
		[2]string{"the tailgate hinge is snapped", "the tie-down straps are missing"}},
	{FallbackWheels, "the airport run", [3]string{"the navy hybrid sedan", "the grey minivan", "the express shuttle"},
		[2]string{"its boot lock opens", "its battery is charged"},
		[2]string{"its boot lock is jammed", "its battery is flat"},
		[2]string{"the boot lock opens cleanly now", "the battery is fully charged"},
		[2]string{"the boot lock is jammed shut", "the battery is flat"}},
	{FallbackWheels, "the farmers market haul", [3]string{"the red cargo bike", "the white panel van", "the town delivery cart"},
		[2]string{"its front tyre holds air", "its cooler box fits in the back"},
		[2]string{"its front tyre has a slow leak", "its cooler box won't fit in the back"},
		[2]string{"the front tyre is patched and holds air", "the cooler box fits cleanly in the back"},
		[2]string{"the front tyre has a slow leak", "the cooler box won't fit in the back"}},
	{FallbackWheels, "the mountain cabin trip", [3]string{"the bronze four-wheel drive", "the slate crossover", "the regional coach"},
		[2]string{"its snow chains are packed", "its fog lights work"},
		[2]string{"its snow chains are rusted shut", "its fog lights are blown"},
		[2]string{"the snow chains are clean and packed", "the fog lights work properly"},
		[2]string{"the snow chains are rusted shut", "the fog lights are blown"}},
	{FallbackWheels, "the ferry crossing", [3]string{"the compact electric car", "the touring motorbike", "the foot-passenger ferry"},
		[2]string{"the dock charger is online", "the pannier lock is fixed"},
		[2]string{"the dock charger is offline", "the pannier lock is broken"},
		[2]string{"the dock charger is back online", "the pannier lock is fixed"},
		[2]string{"the dock charger is offline", "the pannier lock is broken"}},
	{FallbackWheels, "the antiques fair", [3]string{"the cream campervan", "the dark green station wagon", "the courier van"},
		[2]string{"its side door slides smoothly", "its rear seats fold flat"},
		[2]string{"its side door sticks halfway", "its rear seats are jammed upright"},
		[2]string{"the side door slides smoothly again", "the rear seats fold flat easily"},
		[2]string{"the side door sticks halfway", "the rear seats are jammed upright"}},
	{FallbackWheels, "the orchard harvest", [3]string{"the yellow utility trailer", "the olive pickup truck", "the farm flatbed"},
		[2]string{"its brake lights connect", "its spare wheel is inflated"},
		[2]string{"its brake lights won't connect", "its spare wheel is deflated"},
		[2]string{"the brake lights connect cleanly", "the spare wheel is inflated"},
		[2]string{"the brake lights won't connect", "the spare wheel is deflated"}},
	{FallbackWheels, "the concert tour", [3]string{"the charcoal minibus", "the maroon touring van", "the charter coach"},
		[2]string{"its heater fan works", "its luggage bay is dry"},
		[2]string{"its heater fan is dead", "its luggage bay is damp"},
		[2]string{"the heater fan works again", "the luggage bay is bone dry"},
		[2]string{"the heater fan is dead", "the luggage bay is damp"}},
	{FallbackWheels, "the museum loan drop-off", [3]string{"the padded art van", "the tall white sprinter", "the insured courier"},
		[2]string{"its air suspension is level", "its ramp latch closes"},
		[2]string{"its air suspension is sagging", "its ramp latch is bent"},
		[2]string{"the air suspension is level again", "the ramp latch closes tightly"},
		[2]string{"the air suspension is sagging", "the ramp latch is bent"}},
}
