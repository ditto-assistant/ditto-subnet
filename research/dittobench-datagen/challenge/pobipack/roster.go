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

// Ordered-list cross-record state joins (PoBI family 6:
// ordered-list-cross-record-state-joins).
//
// Models ordered sign-up rosters coupled with named roles (jobs):
//   - RosterSignUp appends a person to an ordered roster on a recorded day.
//   - RosterRemoval deletes a member via indirect non-lexical pointers:
//     ByName, ByNewest (most recent signup), ByEntryDay (whoever signed up on
//     a given day), or ByJob (whoever currently holds a named role), shifting
//     every subsequent ordinal rank forward.
//   - RosterHandover transfers a role to whoever currently holds ordinal rank K
//     on a roster (bidirectional point-in-time cross-record join).
//   - RosterRefusedOffer and RosterEnquiry add inert look-alike decoys that
//     mention people and roles/rosters without changing state.
//
// Unified RosterProve computes exact leave-one-out minimal evidence (<= 8) and
// verifies single-slip counterfactual rivals (no-removals, no-handovers,
// naive-offer, raw-signup-order).
//
// Council porting fixes applied:
//   1. Varied rank offsets (0, 1, and 2 removals ahead of the queried rank) so
//      place K is never trivially "sign-up K+1".
//   2. Richer compositional phrasing across 6 community-club scenes.
//   3. Strict v20 capitalization hygiene across all rendered lines and questions.

// RosterKind classifies an entry in a RosterLedger.
type RosterKind int

const (
	RosterAssign RosterKind = iota
	RosterSignUp
	RosterRemoval
	RosterHandover
	RosterRefusedOffer
	RosterEnquiry
)

// RosterRemovalMode specifies how a removal identifies its target.
type RosterRemovalMode int

const (
	RemovalByName RosterRemovalMode = iota
	RemovalByNewest
	RemovalByEntryDay
	RemovalByJob
)

// RosterEntry is one recorded event in a RosterLedger.
type RosterEntry struct {
	Kind   RosterKind
	List   string
	Job    string
	Person string
	Day    string
	Place  int // 1-indexed ordinal rank for Handover.Place
	Mode   RosterRemovalMode
}

// RosterLedger is a chronological sequence of roster and role entries.
type RosterLedger []RosterEntry

// RosterQuery asks either who holds a Job (Job != "") or who sits at 1-indexed
// ordinal rank Place on List (List != "").
type RosterQuery struct {
	List  string
	Place int
	Job   string
}

// RosterSlip selects the careful interpreter or a single-slip counterfactual.
type RosterSlip int

const (
	RosterCareful RosterSlip = iota
	RosterNoRemovals
	RosterNoHandovers
	RosterAcceptRefused
	RosterNoIndirectRemovals
)

type rosterSignupRec struct {
	person string
	day    string
}

func (l RosterLedger) eval(slip RosterSlip, keep func(int) bool) (map[string][]rosterSignupRec, map[string]string) {
	lists := map[string][]rosterSignupRec{}
	jobs := map[string]string{}

	removeAt := func(listName string, idx int) {
		cur := lists[listName]
		if idx < 0 || idx >= len(cur) {
			return
		}
		lists[listName] = append(cur[:idx], cur[idx+1:]...)
	}

	for i, e := range l {
		if keep != nil && !keep(i) {
			continue
		}
		switch e.Kind {
		case RosterAssign:
			jobs[e.Job] = e.Person
		case RosterSignUp:
			lists[e.List] = append(lists[e.List], rosterSignupRec{person: e.Person, day: e.Day})
		case RosterRefusedOffer:
			if slip == RosterAcceptRefused {
				jobs[e.Job] = e.Person
			}
		case RosterEnquiry:
			// Inert look-alike decoy: asking about a list does not sign up.
		case RosterHandover:
			if slip == RosterNoHandovers {
				continue
			}
			if e.Place > 0 {
				cur := lists[e.List]
				if e.Place <= len(cur) {
					jobs[e.Job] = cur[e.Place-1].person
				}
			} else if e.Person != "" {
				jobs[e.Job] = e.Person
			}
		case RosterRemoval:
			if slip == RosterNoRemovals {
				continue
			}
			if slip == RosterNoIndirectRemovals && e.Mode != RemovalByName {
				continue
			}
			cur := lists[e.List]
			switch e.Mode {
			case RemovalByName:
				for idx, rec := range cur {
					if rec.person == e.Person {
						removeAt(e.List, idx)
						break
					}
				}
			case RemovalByNewest:
				if len(cur) > 0 {
					removeAt(e.List, len(cur)-1)
				}
			case RemovalByEntryDay:
				for idx, rec := range cur {
					if rec.day == e.Day {
						removeAt(e.List, idx)
						break
					}
				}
			case RemovalByJob:
				holder := jobs[e.Job]
				if holder != "" {
					for idx, rec := range cur {
						if rec.person == holder {
							removeAt(e.List, idx)
							break
						}
					}
				}
			}
		}
	}
	return lists, jobs
}

// Answer evaluates q against the ledger under the given slip mode.
func (l RosterLedger) Answer(q RosterQuery, slip RosterSlip, keep func(int) bool) string {
	lists, jobs := l.eval(slip, keep)
	if q.Job != "" {
		return jobs[q.Job]
	}
	cur := lists[q.List]
	if q.Place >= 1 && q.Place <= len(cur) {
		return cur[q.Place-1].person
	}
	return ""
}

// RosterProve computes the careful answer, exact leave-one-out minimal evidence
// set (<= maxEvidence), and distinct single-slip counterfactual rivals.
func RosterProve(l RosterLedger, q RosterQuery, maxEvidence int) (answer string, evidence []int, rivals []string, ok bool) {
	answer = l.Answer(q, RosterCareful, nil)
	if answer == "" {
		return "", nil, nil, false
	}

	var need []int
	in := map[int]bool{}
	for i := range l {
		if l.Answer(q, RosterCareful, func(k int) bool { return k != i }) != answer {
			need = append(need, i)
			in[i] = true
		}
	}
	if len(need) == 0 || len(need) > maxEvidence {
		return "", nil, nil, false
	}
	if l.Answer(q, RosterCareful, func(k int) bool { return in[k] }) != answer {
		return "", nil, nil, false
	}

	for _, slip := range []RosterSlip{
		RosterNoRemovals,
		RosterNoHandovers,
		RosterAcceptRefused,
		RosterNoIndirectRemovals,
	} {
		v := l.Answer(q, slip, nil)
		if v != "" && v != answer && !slices.Contains(rivals, v) {
			rivals = append(rivals, v)
		}
	}
	return answer, need, rivals, len(rivals) >= 2
}

type rosterScene struct {
	name      string
	listA     string
	listB     string
	jobA      string
	jobB      string
	days      []string
	listNoun  string
	roleVerb  string
}

type rosterBuilt struct {
	ledger     RosterLedger
	query      RosterQuery
	answer     string
	evidence   []int
	rivals     []string
	rankOffset int // 0, 1, or 2 removals ahead of queried/joined rank
	scene      rosterScene
	people     []string
	lines      []string
	pIdx       []int
}

func sampleRosterScenario(r *rand.Rand, sc rosterScene, people []string, targetOffset int) (rosterBuilt, bool) {
	// We need 7 distinct people: p0..p4 for sign-ups, p5 for initial jobA/refused, p6 for enquiry decoy.
	if len(people) < 7 {
		return rosterBuilt{}, false
	}
	days := sample(r, sc.days, 5)
	p := people

	for try := 0; try < 40; try++ {
		var l RosterLedger
		var q RosterQuery
		switch targetOffset {
		case 0:
			// Zero removals ahead of the queried rank on listA, combined with:
			//   - a RemovalByJob on listA that removes someone AFTER rank 1 or
			//     a HandoverByPlace on listA -> jobA -> RemovalByJob on listB ->
			//     HandoverByPlace on listB -> jobB, plus a RefusedOffer decoy!
			// That way queried rank 1 on listA has offset 0 (no removal ahead
			// of rank 1), yet full cross-record joins + removals + refused-offer
			// decoys still separate >= 2 counterfactual rivals cleanly.
			l = RosterLedger{
				{Kind: RosterAssign, Job: sc.jobA, Person: p[5]},
				{Kind: RosterSignUp, List: sc.listA, Person: p[0], Day: days[0]},
				{Kind: RosterSignUp, List: sc.listA, Person: p[1], Day: days[1]},
				{Kind: RosterEnquiry, List: sc.listA, Person: p[6]},
				{Kind: RosterHandover, Job: sc.jobA, List: sc.listA, Place: 1}, // rank 1 (offset 0!) -> p[0]
				{Kind: RosterSignUp, List: sc.listB, Person: p[0], Day: days[2]},
				{Kind: RosterSignUp, List: sc.listB, Person: p[2], Day: days[3]},
				{Kind: RosterSignUp, List: sc.listB, Person: p[3], Day: days[4]},
				{Kind: RosterRemoval, List: sc.listB, Mode: RemovalByJob, Job: sc.jobA}, // removes p[0] from listB
				{Kind: RosterHandover, Job: sc.jobB, List: sc.listB, Place: 1},          // p[2]
				{Kind: RosterRefusedOffer, Job: sc.jobB, Person: p[4]},
			}
			q = RosterQuery{Job: sc.jobB}

		case 1:
			// Exactly 1 removal strictly ahead of queried rank (rank 1 or 2)
			// using an indirect pointer (ByEntryDay, ByJob, or ByNewest).
			mode := []RosterRemovalMode{RemovalByJob, RemovalByEntryDay, RemovalByNewest}[r.IntN(3)]
			switch mode {
			case RemovalByJob:
				l = RosterLedger{
					{Kind: RosterAssign, Job: sc.jobA, Person: p[0]},
					{Kind: RosterSignUp, List: sc.listA, Person: p[0], Day: days[0]},
					{Kind: RosterSignUp, List: sc.listA, Person: p[1], Day: days[1]},
					{Kind: RosterSignUp, List: sc.listA, Person: p[2], Day: days[2]},
					{Kind: RosterEnquiry, List: sc.listA, Person: p[6]},
					{Kind: RosterRemoval, List: sc.listA, Mode: RemovalByJob, Job: sc.jobA}, // removes p[0] -> offset 1
					{Kind: RosterHandover, Job: sc.jobB, List: sc.listA, Place: 2},          // p[2]
					{Kind: RosterRefusedOffer, Job: sc.jobB, Person: p[5]},
				}
				q = RosterQuery{Job: sc.jobB}
			case RemovalByEntryDay:
				l = RosterLedger{
					{Kind: RosterAssign, Job: sc.jobB, Person: p[5]},
					{Kind: RosterSignUp, List: sc.listA, Person: p[0], Day: days[0]},
					{Kind: RosterSignUp, List: sc.listA, Person: p[1], Day: days[1]},
					{Kind: RosterSignUp, List: sc.listA, Person: p[2], Day: days[2]},
					{Kind: RosterSignUp, List: sc.listA, Person: p[3], Day: days[3]},
					{Kind: RosterEnquiry, List: sc.listA, Person: p[6]},
					{Kind: RosterRemoval, List: sc.listA, Mode: RemovalByEntryDay, Day: days[0]}, // removes p[0] -> offset 1
					{Kind: RosterHandover, Job: sc.jobB, List: sc.listA, Place: 2},               // p[2]
					{Kind: RosterRefusedOffer, Job: sc.jobB, Person: p[4]},
				}
				q = RosterQuery{Job: sc.jobB}
			default: // RemovalByNewest followed by another signup -> shifts subsequent rank by 1
				l = RosterLedger{
					{Kind: RosterAssign, Job: sc.jobB, Person: p[5]},
					{Kind: RosterSignUp, List: sc.listA, Person: p[0], Day: days[0]},
					{Kind: RosterSignUp, List: sc.listA, Person: p[1], Day: days[1]},
					{Kind: RosterRemoval, List: sc.listA, Mode: RemovalByNewest}, // removes p[1]
					{Kind: RosterSignUp, List: sc.listA, Person: p[2], Day: days[2]},
					{Kind: RosterSignUp, List: sc.listA, Person: p[3], Day: days[3]},
					{Kind: RosterEnquiry, List: sc.listA, Person: p[6]},
					{Kind: RosterHandover, Job: sc.jobB, List: sc.listA, Place: 2}, // p[2] (1 removal ahead)
					{Kind: RosterRefusedOffer, Job: sc.jobB, Person: p[4]},
				}
				q = RosterQuery{Job: sc.jobB}
			}

		default: // targetOffset == 2: TWO removals strictly ahead of queried rank!
			l = RosterLedger{
				{Kind: RosterAssign, Job: sc.jobA, Person: p[0]},
				{Kind: RosterSignUp, List: sc.listA, Person: p[0], Day: days[0]},
				{Kind: RosterSignUp, List: sc.listA, Person: p[1], Day: days[1]},
				{Kind: RosterSignUp, List: sc.listA, Person: p[2], Day: days[2]},
				{Kind: RosterSignUp, List: sc.listA, Person: p[3], Day: days[3]},
				{Kind: RosterEnquiry, List: sc.listA, Person: p[6]},
				{Kind: RosterRemoval, List: sc.listA, Mode: RemovalByJob, Job: sc.jobA},      // removes p[0]
				{Kind: RosterRemoval, List: sc.listA, Mode: RemovalByEntryDay, Day: days[1]}, // removes p[1]
				{Kind: RosterHandover, Job: sc.jobB, List: sc.listA, Place: 1},               // now p[2] (2 removals ahead!)
				{Kind: RosterRefusedOffer, Job: sc.jobB, Person: p[5]},
			}
			// Alternate between querying the resulting job and querying rank 2 directly.
			if r.IntN(2) == 0 {
				q = RosterQuery{Job: sc.jobB}
			} else {
				q = RosterQuery{List: sc.listA, Place: 2} // p[3] (2 removals ahead!)
			}
		}

		ans, ev, rivals, ok := RosterProve(l, q, challenge.MaxEvidencePairs)
		if !ok {
			continue
		}
		lines := make([]string, len(l))
		for idx, e := range l {
			lines[idx] = renderRosterEntry(r, e)
		}
		return rosterBuilt{
			ledger:     l,
			query:      q,
			answer:     ans,
			evidence:   ev,
			rivals:     rivals,
			rankOffset: targetOffset,
			scene:      sc,
			people:     p[:7],
			lines:      lines,
			pIdx:       make([]int, len(l)),
		}, true
	}
	return rosterBuilt{}, false
}

func renderRosterEntry(r *rand.Rand, e RosterEntry) string {
	switch e.Kind {
	case RosterAssign:
		return capFirst(spinPick(r, rosterAssignForms, map[string]string{
			"p": e.Person, "j": e.Job,
		}))
	case RosterSignUp:
		return capFirst(spinPick(r, rosterSignUpForms, map[string]string{
			"p": e.Person, "l": e.List, "d": e.Day,
		}))
	case RosterEnquiry:
		return capFirst(spinPick(r, rosterEnquiryForms, map[string]string{
			"p": e.Person, "l": e.List,
		}))
	case RosterRefusedOffer:
		return capFirst(spinPick(r, rosterRefusedForms, map[string]string{
			"p": e.Person, "j": e.Job,
		}))
	case RosterHandover:
		return capFirst(spinPick(r, rosterHandoverForms, map[string]string{
			"j": e.Job, "l": e.List, "ord": rosterOrdinal(e.Place),
		}))
	case RosterRemoval:
		switch e.Mode {
		case RemovalByName:
			return capFirst(spinPick(r, rosterRemNameForms, map[string]string{
				"p": e.Person, "l": e.List,
			}))
		case RemovalByNewest:
			return capFirst(spinPick(r, rosterRemNewestForms, map[string]string{
				"l": e.List,
			}))
		case RemovalByEntryDay:
			return capFirst(spinPick(r, rosterRemDayForms, map[string]string{
				"l": e.List, "d": e.Day,
			}))
		case RemovalByJob:
			return capFirst(spinPick(r, rosterRemJobForms, map[string]string{
				"l": e.List, "j": e.Job,
			}))
		}
	}
	return ""
}

func rosterOrdinal(k int) string {
	switch k {
	case 1:
		return "first"
	case 2:
		return "second"
	case 3:
		return "third"
	default:
		return fmt.Sprintf("%dth", k)
	}
}

func buildRosterChunk(seed, userID string, n int) ([]rawPair, []rawCase, error) {
	if n <= 0 {
		return nil, nil, nil
	}
	r := stream(seed, "roster", userID)
	sceneOrder := r.Perm(len(rosterScenes))

	// Draw completely fresh distinct person names per scenario (no collision with errata).
	usedNames := map[string]bool{}
	drawNames := func(k int) []string {
		out := make([]string, 0, k)
		for len(out) < k {
			nm := pick(r, rosterFirstNames) + " " + pick(r, rosterLastNames)
			if !usedNames[nm] {
				usedNames[nm] = true
				out = append(out, nm)
			}
		}
		return out
	}

	stories := make([]*rosterBuilt, 0, n)
	for i := 0; i < n; i++ {
		sc := rosterScenes[sceneOrder[i%len(rosterScenes)]]
		// If wrapping past len(rosterScenes), qualify list/job names so every
		// story has unique roster & role labels within a user.
		if i >= len(rosterScenes) {
			block := i / len(rosterScenes)
			tag := fmt.Sprintf("%s %d", rosterSeasonTags[(block-1)%len(rosterSeasonTags)], block)
			sc.listA = tag + " " + sc.listA
			sc.listB = tag + " " + sc.listB
			sc.jobA = tag + " " + sc.jobA
			sc.jobB = tag + " " + sc.jobB
		}
		targetOffset := i % 3 // cycles 0, 1, 2 (council fix #1)
		b, ok := sampleRosterScenario(r, sc, drawNames(7), targetOffset)
		if !ok {
			return nil, nil, fmt.Errorf("roster: failed to sample scenario %d (offset=%d)", i, targetOffset)
		}
		stories = append(stories, &b)
	}

	// Interleave stories while preserving each story's internal filing order.
	type pos struct{ si, ei int }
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

	clock := time.Date(2026, time.July, 1, 8, 30, 0, 0, time.UTC)
	rawPairs := make([]rawPair, 0, len(order))
	for _, p := range order {
		clock = clock.Add(time.Duration(55+r.IntN(210)) * time.Minute)
		idx := len(rawPairs)
		stories[p.si].pIdx[p.ei] = idx
		rawPairs = append(rawPairs, rawPair{
			timestamp: clock.Format(time.RFC3339),
			prompt:    stories[p.si].lines[p.ei],
			response:  spinPick(r, rosterReplies, nil),
			isStory:   true,
		})
	}

	cases := make([]rawCase, 0, len(stories))
	for si, st := range stories {
		ev := make([]int, 0, len(st.evidence))
		for _, ei := range st.evidence {
			ev = append(ev, st.pIdx[ei])
		}
		sort.Ints(ev)

		var guard []string
		for _, rv := range st.rivals {
			if len(guard) < challenge.MaxDistractors && rv != st.answer && !slices.Contains(guard, rv) {
				guard = append(guard, rv)
			}
		}
		for _, person := range st.people {
			if len(guard) < challenge.MaxDistractors && person != st.answer && !slices.Contains(guard, person) {
				guard = append(guard, person)
			}
		}
		for k := 1; k < len(stories) && len(guard) < challenge.MaxDistractors; k++ {
			other := stories[(si+k)%len(stories)]
			if other.answer != st.answer && !slices.Contains(guard, other.answer) {
				guard = append(guard, other.answer)
			}
		}

		var qText string
		if st.query.Job != "" {
			qText = capFirst(spinPick(r, rosterAskLeads, nil) + " " + spinPick(r, rosterAskJobForms, map[string]string{
				"j": st.query.Job,
			}))
		} else {
			qText = capFirst(spinPick(r, rosterAskLeads, nil) + " " + spinPick(r, rosterAskPlaceForms, map[string]string{
				"l":   st.query.List,
				"ord": rosterOrdinal(st.query.Place),
			}))
		}

		cases = append(cases, rawCase{
			questionType: fmt.Sprintf("pobi-roster-off%d", st.rankOffset),
			question:     qText,
			expected:     st.answer,
			answerKind:   protocol.AnswerValue,
			distractors:  st.rivals,
			dumpGuard:    guard,
			evidenceIdx:  ev,
		})
	}
	return rawPairs, cases, nil
}

var rosterScenes = []rosterScene{
	{name: "orchestra", listA: "chamber rehearsal waitlist", listB: "soloist standby roster", jobA: "concertmaster deputy", jobB: "librarian steward",
		days: []string{"Monday morning", "Tuesday afternoon", "Wednesday evening", "Thursday noon", "Friday morning"}},
	{name: "rowing", listA: "river sculling queue", listB: "regatta coxswain roster", jobA: "boathouse captain", jobB: "launch driver",
		days: []string{"April 2", "April 5", "April 9", "April 12", "April 16"}},
	{name: "allotment", listA: "north plot waitlist", listB: "greenhouse key roster", jobA: "compost warden", jobB: "tool shed keeper",
		days: []string{"May 3", "May 7", "May 11", "May 14", "May 19"}},
	{name: "bookshop-coop", listA: "weekend shift roster", listB: "rare-books desk queue", jobA: "inventory coordinator", jobB: "closing keyholder",
		days: []string{"June 1", "June 4", "June 8", "June 12", "June 15"}},
	{name: "theatre", listA: "stagehand call sheet", listB: "lighting booth waitlist", jobA: "props lead", jobB: "front-of-house manager",
		days: []string{"July 2", "July 6", "July 9", "July 13", "July 18"}},
	{name: "fire-brigade", listA: "auxiliary drill roster", listB: "hydrant inspection queue", jobA: "pump quartermaster", jobB: "dispatch liaison",
		days: []string{"August 1", "August 4", "August 7", "August 11", "August 15"}},
	{name: "sailing", listA: "mooring berth waitlist", listB: "safety-boat crew roster", jobA: "harbour secretary", jobB: "race timer",
		days: []string{"September 2", "September 5", "September 9", "September 13", "September 17"}},
	{name: "bakery-guild", listA: "oven-slot waitlist", listB: "flour-delivery roster", jobA: "starter custodian", jobB: "market stall lead",
		days: []string{"October 3", "October 6", "October 10", "October 14", "October 18"}},
}

var rosterSeasonTags = []string{"autumn", "winter", "spring", "summer"}

var rosterAssignForms = []string{
	"[At the start of the term|Initially|For the record], {p} holds the role of {j}.",
	"Starting out, {p} is serving as {j}.",
	"We have {p} down as our current {j}.",
}
var rosterSignUpForms = []string{
	"On {d}, {p} signed up at the end of the {l}.",
	"{p} joined the bottom of the {l} on {d}.",
	"Added {p} to the next open slot on the {l} ({d}).",
}
var rosterEnquiryForms = []string{
	"{p} wrote in to ask how the {l} works, though they did not put their name down.",
	"Had a quick email from {p} asking about the {l}, without signing up.",
	"{p} enquired about waiting times on the {l}, but held off on joining.",
}
var rosterRefusedForms = []string{
	"We offered the {j} role to {p}, who politely declined.",
	"{p} turned down an offer to take over as {j}, so the role did not change hands.",
	"Asked {p} about stepping in as {j}, but {p} passed on it.",
}
var rosterHandoverForms = []string{
	"We handed the {j} role over to whoever currently stood {ord} on the {l}.",
	"The {j} post passed directly to the person holding {ord} place on the {l} at that point.",
	"Whoever was sitting {ord} on the {l} just took over as {j}.",
}
var rosterRemNameForms = []string{
	"{p} withdrew from the {l}, moving everyone behind them up one spot.",
	"Took {p} off the {l}; everyone further down shifted up.",
}
var rosterRemNewestForms = []string{
	"The most recent sign-up on the {l} dropped out, so we crossed the newest entry off.",
	"Whoever had joined the {l} most recently cancelled and was removed from the list.",
}
var rosterRemDayForms = []string{
	"The person who signed up for the {l} on {d} withdrew, shifting later names forward.",
	"We struck off the {d} sign-up from the {l}; everyone behind moved up a place.",
}
var rosterRemJobForms = []string{
	"Whoever currently serves as {j} came off the {l}, shifting everyone below them up.",
	"Because they hold the {j} post, that person was removed from the {l} and the remaining names moved up.",
}

var rosterAskLeads = []string{
	"[After all the sign-ups, withdrawals, and handovers|Tracing the rosters and role changes through|Going by my club notes], ",
	"[Quick check|Remind me|Looking over the latest register]: ",
	"[Putting the roster updates together|All told], ",
}
var rosterAskJobForms = []string{
	"who currently holds the {j} role?",
	"who ended up serving as {j}?",
	"which person is now our {j}?",
}
var rosterAskPlaceForms = []string{
	"who currently sits {ord} on the {l}?",
	"which person is now in {ord} place on the {l}?",
	"who stands {ord} on the {l} right now?",
}

var rosterReplies = []string{
	"[Got it|Noted|Logged], I've [updated the roster notes|recorded that change|kept the order straight].",
	"[Understood|All clear|Thanks] — [saved in your club log|noted].",
	"[Duly noted|Recorded|Fair enough], [I'll track the queue positions from here|filed away].",
}

// Disjoint from errataFirstNames/errataLastNames/errataOwners!
var rosterFirstNames = []string{
	"Anders", "Brigitte", "Caspar", "Delia", "Emile", "Freida", "Gregor", "Hester",
	"Ignacio", "Jolanda", "Kieran", "Linnea", "Matteo", "Narelle", "Orlaith", "Piers",
	"Quirina", "Rafferty", "Sigrid", "Thaddeus", "Ulrika", "Vesper", "Willem", "Yolanda",
	"Zavier", "Anika", "Bastian", "Celine", "Declan", "Esmeralda", "Fabian", "Greta",
}
var rosterLastNames = []string{
	"Alverez", "Bouchard", "Carlisle", "Delacroix", "Ericson", "Fontaine", "Gruber", "Haldane",
	"Iversen", "Janssen", "Kowalewski", "Lindqvist", "Marchetti", "Nystrom", "Olsen", "Pellegrini",
	"Quintero", "Rasmussen", "Sorensen", "Toussaint", "Ullmann", "Vermeer", "Westergaard", "Ziegler",
	"Abernathy", "Bergstrom", "Castellano", "Donovan", "Edelman", "Ferraro", "Giacometti", "Hofmann",
}
