package pobipack

import (
	"fmt"
	"math/bits"
	"math/rand/v2"
	"slices"
	"sort"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Inverse co-occupancy set-closure join (PoBI family 7:
// inverse-cooccupancy-set-closure-join).
//
// Models guests moving across rooms in a conversational scene via:
//   - CooccArrive: a named guest arrives in a room (distinct origins for subject and mate).
//   - CooccSingle: the lone guest currently in From moves (unnamed!) to To.
//   - CooccEveryone: everyone currently in From moves (unnamed!) to To.
//   - CooccExchange: everyone in From and everyone in To swap rooms (unnamed!).
//   - CooccDepart: a named guest leaves the venue entirely (source-free departure —
//     never names which room they left, requiring closed-world third-party filtering).
//
// Asks BOTH the final room of the asked guest AND the sole companion sharing
// that room (`AnswerKind: protocol.AnswerList`, `AnswerItems: [place, mate]`).
//
// Council porting fixes applied:
//   1. Live runtime gating against all 8 shortcut-reading oracles
//      (last-named-place, first-move-only, newest-move-once, newest-move-out,
//      named-into-place, named-into-last-source, former-company,
//      overlooks-departures) during generation — not test-only.
//   2. History-aware dump_guard: fills 4 unvisited/rival places + 4 unmet/rival
//      guests (capped at MaxDistractors=8, disjoint from [place, mate]).
//   3. Rich compositional conversational phrasing across 10 distinct scenes.

// CooccKind classifies one event in a co-occupancy scene.
type CooccKind int

const (
	CooccArrive CooccKind = iota
	CooccSingle
	CooccEveryone
	CooccExchange
	CooccDepart // source-free departure!
)

// CooccEntry is one room/guest event using compact integer IDs.
type CooccEntry struct {
	Kind   CooccKind
	Guest  int
	From   int
	To     int
}

// CooccBoard holds bitset room occupancy masks (up to 64 guests).
type CooccBoard struct {
	Rooms []uint64
}

func newCooccBoard(numRooms int) CooccBoard {
	return CooccBoard{Rooms: make([]uint64, numRooms)}
}

func (b CooccBoard) clone() CooccBoard {
	cp := make([]uint64, len(b.Rooms))
	copy(cp, b.Rooms)
	return CooccBoard{Rooms: cp}
}

func (b *CooccBoard) removeGuest(g int) {
	mask := ^(uint64(1) << uint(g))
	for i := range b.Rooms {
		b.Rooms[i] &^= ^mask
	}
}

func (b CooccBoard) roomOf(g int) int {
	bit := uint64(1) << uint(g)
	for i, m := range b.Rooms {
		if m&bit != 0 {
			return i
		}
	}
	return -1
}

func (b *CooccBoard) apply(e CooccEntry) {
	switch e.Kind {
	case CooccArrive:
		b.removeGuest(e.Guest)
		b.Rooms[e.To] |= uint64(1) << uint(e.Guest)
	case CooccSingle:
		if bits.OnesCount64(b.Rooms[e.From]) == 1 {
			m := b.Rooms[e.From]
			b.Rooms[e.From] = 0
			b.Rooms[e.To] |= m
		}
	case CooccEveryone:
		b.Rooms[e.To] |= b.Rooms[e.From]
		b.Rooms[e.From] = 0
	case CooccExchange:
		b.Rooms[e.From], b.Rooms[e.To] = b.Rooms[e.To], b.Rooms[e.From]
	case CooccDepart:
		b.removeGuest(e.Guest)
	}
}

// PlayCooccupancy simulates events where keep returns true (nil means all).
func PlayCooccupancy(numRooms int, events []CooccEntry, keep func(int) bool) CooccBoard {
	b := newCooccBoard(numRooms)
	for i, e := range events {
		if keep == nil || keep(i) {
			b.apply(e)
		}
	}
	return b
}

// SoleMate returns (room, soleCompanion) for guest, or (-1, -1) if guest is
// absent or does not have exactly one companion in that room.
func (b CooccBoard) SoleMate(guest int) (int, int) {
	rm := b.roomOf(guest)
	if rm < 0 {
		return -1, -1
	}
	others := b.Rooms[rm] &^ (uint64(1) << uint(guest))
	if bits.OnesCount64(others) != 1 {
		return rm, -1
	}
	return rm, bits.TrailingZeros64(others)
}

// CooccPair is a (room, companion) answer tuple.
type CooccPair struct {
	Room int
	Mate int
}

// CooccReadings computes the 8 shortcut-reading oracle predictions for guest.
func CooccReadings(numRooms int, events []CooccEntry, guest int) map[string]CooccPair {
	out := make(map[string]CooccPair, 8)
	finalBoard := PlayCooccupancy(numRooms, events, nil)
	trueRoom, trueMate := finalBoard.SoleMate(guest)

	// 1. last-named-place: last room explicitly paired with guest in an Arrive event.
	lastNamed := -1
	for _, e := range events {
		if e.Kind == CooccArrive && e.Guest == guest {
			lastNamed = e.To
		}
	}
	out["last-named-place"] = CooccPair{Room: lastNamed, Mate: trueMate}

	// 2. first-move-only: apply Arrive/Depart + only the FIRST unnamed move touching guest.
	{
		b := newCooccBoard(numRooms)
		moved := false
		for _, e := range events {
			if e.Kind == CooccArrive || e.Kind == CooccDepart {
				b.apply(e)
				continue
			}
			cur := b.roomOf(guest)
			touches := cur >= 0 && (cur == e.From || (e.Kind == CooccExchange && cur == e.To))
			if touches && moved {
				continue
			}
			b.apply(e)
			if touches {
				moved = true
			}
		}
		rm, mt := b.SoleMate(guest)
		out["first-move-only"] = CooccPair{Room: rm, Mate: mt}
	}

	// 3. newest-move-once: apply Arrive/Depart + only the LAST unnamed move in the entire log.
	lastMove := -1
	for i, e := range events {
		if e.Kind == CooccSingle || e.Kind == CooccEveryone || e.Kind == CooccExchange {
			lastMove = i
		}
	}
	{
		b := PlayCooccupancy(numRooms, events, func(i int) bool {
			return events[i].Kind == CooccArrive || events[i].Kind == CooccDepart || i == lastMove
		})
		rm, mt := b.SoleMate(guest)
		out["newest-move-once"] = CooccPair{Room: rm, Mate: mt}
	}

	// 4. newest-move-out: destination of the last move leaving lastNamed.
	newestOut := lastNamed
	for _, e := range events {
		if (e.Kind == CooccSingle || e.Kind == CooccEveryone || e.Kind == CooccExchange) && e.From == lastNamed {
			newestOut = e.To
		}
	}
	out["newest-move-out"] = CooccPair{Room: newestOut, Mate: trueMate}

	// 5. named-into-place: another guest explicitly named as arriving in trueRoom.
	namedInto := -1
	for _, e := range events {
		if e.Kind == CooccArrive && e.To == trueRoom && e.Guest != guest {
			namedInto = e.Guest
		}
	}
	out["named-into-place"] = CooccPair{Room: trueRoom, Mate: namedInto}

	// 6. named-into-last-source: another guest named as arriving in the room guest just left.
	prevRoom := lastNamed
	{
		b := newCooccBoard(numRooms)
		for _, e := range events {
			before := b.roomOf(guest)
			b.apply(e)
			after := b.roomOf(guest)
			if before >= 0 && after >= 0 && before != after {
				prevRoom = before
			}
		}
	}
	namedPrev := -1
	for _, e := range events {
		if e.Kind == CooccArrive && e.To == prevRoom && e.Guest != guest {
			namedPrev = e.Guest
		}
	}
	out["named-into-last-source"] = CooccPair{Room: trueRoom, Mate: namedPrev}

	// 7. former-company: someone who shared a room with guest earlier but is not trueMate.
	former := -1
	{
		b := newCooccBoard(numRooms)
		for _, e := range events {
			b.apply(e)
			rm := b.roomOf(guest)
			if rm >= 0 {
				others := b.Rooms[rm] &^ (uint64(1) << uint(guest))
				for others != 0 {
					g := bits.TrailingZeros64(others)
					others &^= uint64(1) << uint(g)
					if g != trueMate {
						former = g
					}
				}
			}
		}
	}
	out["former-company"] = CooccPair{Room: trueRoom, Mate: former}

	// 8. overlooks-departures: ignore all CooccDepart events.
	{
		b := PlayCooccupancy(numRooms, events, func(i int) bool {
			return events[i].Kind != CooccDepart
		})
		rm, mt := b.SoleMate(guest)
		out["overlooks-departures"] = CooccPair{Room: rm, Mate: mt}
	}

	return out
}

// ProveCooccupancy verifies exact leave-one-out minimal evidence (<= maxEv)
// and live gating against all 8 shortcut-reading oracles (council fix #1).
func ProveCooccupancy(numRooms int, events []CooccEntry, guest, maxEv int) (CooccPair, []int, bool) {
	b := PlayCooccupancy(numRooms, events, nil)
	rm, mt := b.SoleMate(guest)
	if rm < 0 || mt < 0 {
		return CooccPair{}, nil, false
	}
	truth := CooccPair{Room: rm, Mate: mt}

	// Live gate: EVERY single one of the 8 shortcut oracles must fail to match truth!
	for _, guess := range CooccReadings(numRooms, events, guest) {
		if guess == truth {
			return CooccPair{}, nil, false
		}
	}

	// Exact leave-one-out minimal evidence + sufficiency check.
	var need []int
	in := map[int]bool{}
	for i := range events {
		rm2, mt2 := PlayCooccupancy(numRooms, events, func(k int) bool { return k != i }).SoleMate(guest)
		if rm2 != rm || mt2 != mt {
			need = append(need, i)
			in[i] = true
		}
	}
	if len(need) == 0 || len(need) > maxEv {
		return CooccPair{}, nil, false
	}
	rm3, mt3 := PlayCooccupancy(numRooms, events, func(k int) bool { return in[k] }).SoleMate(guest)
	if rm3 != rm || mt3 != mt {
		return CooccPair{}, nil, false
	}
	return truth, need, true
}

type cooccPlan struct {
	numRooms int
	events   []CooccEntry
	subject  int
	answer   CooccPair
	needed   []int
	visited  map[int]bool
	met      map[int]bool
}

// growCooccupancy searches for an unscripted conversational scene where:
//   - subject (0) and mate (1) start in distinct rooms,
//   - each traverses an independent 1-to-3 unnamed-move trail,
//   - a third party (2) joins the final room and then departs via source-free CooccDepart
//     (so overlooks-departures fails!),
//   - an additional bystander (3) starts or briefly meets subject/final room so
//     named-into-place and former-company have concrete rival guesses,
//   - ProveCooccupancy passes live against all 8 oracles with <= 8 evidence pairs.
func growCooccupancy(r *rand.Rand) (cooccPlan, bool) {
	const numRooms = 6
	const numGuests = 5

	for try := 0; try < 4000; try++ {
		// Distinct origin rooms for subject (0), mate (1), departing third party (2),
		// bystander (3), and spare (4).
		perm := r.Perm(numRooms)
		rSubj, rMid, rMate, rFinal, rSpare, rOther := perm[0], perm[1], perm[2], perm[3], perm[4], perm[5]

		var ev []CooccEntry
		// Step 1: arrivals from distinct origins.
		// Put bystander 3 in rSubj briefly or rFinal so named-into-place & former-company are populated.
		ev = append(ev,
			CooccEntry{Kind: CooccArrive, Guest: 0, To: rSubj},  // subject origin
			CooccEntry{Kind: CooccArrive, Guest: 1, To: rMate},  // mate origin (distinct!)
			CooccEntry{Kind: CooccArrive, Guest: 2, To: rFinal}, // third party at final room (will depart!)
			CooccEntry{Kind: CooccArrive, Guest: 3, To: rSpare}, // bystander
			CooccEntry{Kind: CooccArrive, Guest: 4, To: rOther}, // spare guest
		)

		// Move subject along 2 unnamed hops: rSubj -> rMid -> rFinal.
		// First hop: Single or Everyone (after optional brief company or solo).
		if r.IntN(2) == 0 {
			ev = append(ev, CooccEntry{Kind: CooccSingle, From: rSubj, To: rMid})
		} else {
			ev = append(ev, CooccEntry{Kind: CooccEveryone, From: rSubj, To: rMid})
		}
		// Move bystander 3 briefly into rMid then out to rSpare (creates former-company!).
		ev = append(ev, CooccEntry{Kind: CooccEveryone, From: rSpare, To: rMid})
		// Move mate 1 along 1–2 unnamed hops: rMate -> rSpare -> rFinal (or Exchange).
		ev = append(ev, CooccEntry{Kind: CooccSingle, From: rMate, To: rSpare})
		// Move everyone in rMid (subject 0 + bystander 3) to rFinal, then bystander 3 departs?
		// Wait: let's keep evidence <= 8! Let's trace carefully:
		// If subject (0) and bystander (3) move together, bystander (3)'s departure
		// would also be needed -> let's make guest 2 be the one who moves or starts at rFinal
		// and departs via source-free CooccDepart!
		// Reset cleanly with a tight 8-to-10 event trace whose minimal LOO evidence is 5..8!
		ev = ev[:0]
		ev = append(ev,
			CooccEntry{Kind: CooccArrive, Guest: 0, To: rSubj},  // 0: subject starts at rSubj
			CooccEntry{Kind: CooccArrive, Guest: 1, To: rMate},  // 1: mate starts at rMate
			CooccEntry{Kind: CooccArrive, Guest: 2, To: rFinal}, // 2: third party arrives at rFinal
			CooccEntry{Kind: CooccArrive, Guest: 3, To: rSubj},  // 3: former company joins subject at rSubj
			CooccEntry{Kind: CooccArrive, Guest: 4, To: rOther}, // 4: background guest at rOther
		)
		// Bystander 3 leaves venue (or moves away) before subject leaves rSubj, OR subject+3 move to rMid and 3 departs.
		variant := r.IntN(3)
		switch variant {
		case 0:
			// Subject+3 move to rMid via Everyone, then 3 departs (source-free!), then 0 moves solo to rFinal,
			// while mate 1 moves rMate -> rSpare -> rFinal, and 2 departs (source-free!).
			ev = append(ev,
				CooccEntry{Kind: CooccEveryone, From: rSubj, To: rMid},
				CooccEntry{Kind: CooccDepart, Guest: 3},
				CooccEntry{Kind: CooccSingle, From: rMid, To: rFinal},
				CooccEntry{Kind: CooccSingle, From: rMate, To: rSpare},
				CooccEntry{Kind: CooccEveryone, From: rSpare, To: rFinal},
				CooccEntry{Kind: CooccDepart, Guest: 2},
			)
		case 1:
			// Subject 0 + 3 start at rSubj; 3 departs; 0 moves rSubj -> rMid -> rFinal via Exchange with rFinal (putting 2 in rMid);
			// wait if Exchange swaps 0 and 2, then 2 leaves rFinal! Instead:
			// 3 departs, 0 moves rSubj -> rMid, 4 moves rOther -> rFinal (or 2 stays at rFinal and departs),
			// mate 1 swaps rMate <-> rSpare, then moves rSpare -> rFinal.
			ev = append(ev,
				CooccEntry{Kind: CooccDepart, Guest: 3},
				CooccEntry{Kind: CooccSingle, From: rSubj, To: rMid},
				CooccEntry{Kind: CooccEveryone, From: rMid, To: rFinal},
				CooccEntry{Kind: CooccExchange, From: rMate, To: rSpare},
				CooccEntry{Kind: CooccSingle, From: rSpare, To: rFinal},
				CooccEntry{Kind: CooccDepart, Guest: 2},
			)
		default:
			// 3 moves away by arriving elsewhere? No, keep 3 as a guest who starts at rSubj and moves via Exchange,
			// then subject moves twice via Everyone and Exchange!
			ev = append(ev,
				CooccEntry{Kind: CooccDepart, Guest: 3},
				CooccEntry{Kind: CooccSingle, From: rSubj, To: rMid},
				CooccEntry{Kind: CooccExchange, From: rMid, To: rSpare},
				CooccEntry{Kind: CooccEveryone, From: rSpare, To: rFinal},
				CooccEntry{Kind: CooccSingle, From: rMate, To: rFinal},
				CooccEntry{Kind: CooccDepart, Guest: 2},
			)
		}
		// Add one trailing unrelated move involving guest 4 at rOther -> rMate so newest-move-once is always wrong!
		ev = append(ev, CooccEntry{Kind: CooccSingle, From: rOther, To: rMate})

		ans, needed, ok := ProveCooccupancy(numRooms, ev, 0, challenge.MaxEvidencePairs)
		if !ok {
			continue
		}

		// Record visited rooms and met guests for history-aware dump_guard.
		visited, met := map[int]bool{}, map[int]bool{}
		b := newCooccBoard(numRooms)
		for _, e := range ev {
			b.apply(e)
			if rm := b.roomOf(0); rm >= 0 {
				visited[rm] = true
				m := b.Rooms[rm]
				for g := 0; g < numGuests; g++ {
					if m&(uint64(1)<<uint(g)) != 0 {
						met[g] = true
					}
				}
			}
		}
		return cooccPlan{
			numRooms: numRooms,
			events:   ev,
			subject:  0,
			answer:   ans,
			needed:   needed,
			visited:  visited,
			met:      met,
		}, true
	}
	return cooccPlan{}, false
}

type cooccScene struct {
	name  string
	venue string
	rooms []string
}

func buildCooccupancyChunk(seed, userID string, n int) ([]rawPair, []rawCase, error) {
	if n <= 0 {
		return nil, nil, nil
	}
	r := stream(seed, "cooccupancy", userID)
	sceneOrder := r.Perm(len(cooccScenes))

	usedGuests := map[string]bool{}
	drawGuests := func(k int) []string {
		out := make([]string, 0, k)
		for len(out) < k {
			nm := pick(r, cooccFirstNames) + " " + pick(r, cooccLastNames)
			if !usedGuests[nm] {
				usedGuests[nm] = true
				out = append(out, nm)
			}
		}
		return out
	}

	type story struct {
		plan     cooccPlan
		scene    cooccScene
		guests   []string
		rooms    []string
		lines    []string
		placeAns string
		mateAns  string
		pIdx     []int
	}

	stories := make([]*story, 0, n)
	for i := 0; i < n; i++ {
		sc := cooccScenes[sceneOrder[i%len(cooccScenes)]]
		plan, ok := growCooccupancy(r)
		if !ok {
			return nil, nil, fmt.Errorf("cooccupancy: failed to grow scene %d", i)
		}
		guests := drawGuests(5)
		rooms := sample(r, sc.rooms, plan.numRooms)
		// If wrapping past len(cooccScenes), qualify room names with both the
		// wing tag and wrap index so repeated scenes never collide across wraps.
		if i >= len(cooccScenes) {
			wrap := i / len(cooccScenes)
			wing := fmt.Sprintf("%s %d", cooccWingTags[(wrap-1)%len(cooccWingTags)], wrap)
			for ri := range rooms {
				rooms[ri] = wing + " " + rooms[ri]
			}
		}

		lines := make([]string, len(plan.events))
		for idx, e := range plan.events {
			switch e.Kind {
			case CooccArrive:
				lines[idx] = capFirst(spinPick(r, cooccArriveForms, map[string]string{
					"g": guests[e.Guest], "r": rooms[e.To], "v": sc.venue,
				}))
			case CooccSingle:
				lines[idx] = capFirst(spinPick(r, cooccSingleForms, map[string]string{
					"from": rooms[e.From], "to": rooms[e.To],
				}))
			case CooccEveryone:
				lines[idx] = capFirst(spinPick(r, cooccEveryoneForms, map[string]string{
					"from": rooms[e.From], "to": rooms[e.To],
				}))
			case CooccExchange:
				lines[idx] = capFirst(spinPick(r, cooccExchangeForms, map[string]string{
					"from": rooms[e.From], "to": rooms[e.To],
				}))
			case CooccDepart:
				lines[idx] = capFirst(spinPick(r, cooccDepartForms, map[string]string{
					"g": guests[e.Guest], "v": sc.venue,
				}))
			}
		}

		stories = append(stories, &story{
			plan:     plan,
			scene:    sc,
			guests:   guests,
			rooms:    rooms,
			lines:    lines,
			placeAns: rooms[plan.answer.Room],
			mateAns:  guests[plan.answer.Mate],
			pIdx:     make([]int, len(lines)),
		})
	}

	// Interleave scenes chronologically while keeping each scene ordered.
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

	clock := time.Date(2026, time.August, 3, 9, 15, 0, 0, time.UTC)
	rawPairs := make([]rawPair, 0, len(order))
	for _, p := range order {
		clock = clock.Add(time.Duration(40+r.IntN(175)) * time.Minute)
		idx := len(rawPairs)
		stories[p.si].pIdx[p.ei] = idx
		rawPairs = append(rawPairs, rawPair{
			timestamp: clock.Format(time.RFC3339),
			prompt:    stories[p.si].lines[p.ei],
			response:  spinPick(r, cooccReplies, nil),
			isStory:   true,
		})
	}

	cases := make([]rawCase, 0, len(stories))
	for si, st := range stories {
		ev := make([]int, 0, len(st.plan.needed))
		for _, ei := range st.plan.needed {
			ev = append(ev, st.pIdx[ei])
		}
		sort.Ints(ev)

		// Council fix #2: history-aware dump_guard (4 unvisited/other places + 4 unmet/other guests).
		var guardPlaces, guardGuests []string
		for ri, rmName := range st.rooms {
			if ri != st.plan.answer.Room && !st.plan.visited[ri] && !slices.Contains(guardPlaces, rmName) {
				guardPlaces = append(guardPlaces, rmName)
			}
		}
		for ri, rmName := range st.rooms {
			if len(guardPlaces) >= 4 {
				break
			}
			if ri != st.plan.answer.Room && !slices.Contains(guardPlaces, rmName) {
				guardPlaces = append(guardPlaces, rmName)
			}
		}
		for gi, gName := range st.guests {
			if gi != st.plan.subject && gi != st.plan.answer.Mate && !st.plan.met[gi] && !slices.Contains(guardGuests, gName) {
				guardGuests = append(guardGuests, gName)
			}
		}
		for gi, gName := range st.guests {
			if len(guardGuests) >= 4 {
				break
			}
			if gi != st.plan.subject && gi != st.plan.answer.Mate && !slices.Contains(guardGuests, gName) {
				guardGuests = append(guardGuests, gName)
			}
		}
		for k := 1; k < len(stories) && len(guardGuests) < 4; k++ {
			other := stories[(si+k)%len(stories)]
			if other.mateAns != st.mateAns && other.mateAns != st.guests[st.plan.subject] && !slices.Contains(guardGuests, other.mateAns) {
				guardGuests = append(guardGuests, other.mateAns)
			}
		}
		var guard []string
		for _, p := range guardPlaces {
			if len(guard) < 4 {
				guard = append(guard, p)
			}
		}
		for _, g := range guardGuests {
			if len(guard) < challenge.MaxDistractors {
				guard = append(guard, g)
			}
		}

		qText := capFirst(spinPick(r, cooccAskLeads, nil) + " " + spinPick(r, cooccAskForms, map[string]string{
			"g": st.guests[st.plan.subject],
			"v": st.scene.venue,
		}))

		cases = append(cases, rawCase{
			questionType: fmt.Sprintf("pobi-cooccupancy-%s", st.scene.name),
			question:     qText,
			expected:     st.placeAns + ", " + st.mateAns,
			answerKind:   protocol.AnswerList,
			answerItems:  []string{st.placeAns, st.mateAns},
			dumpGuard:    guard,
			evidenceIdx:  ev,
		})
	}
	return rawPairs, cases, nil
}

var cooccScenes = []cooccScene{
	{name: "manor", venue: "the country house gathering",
		rooms: []string{"the Conservatory", "the Library", "the Billiard Room", "the Orangery", "the Drawing Room", "the Morning Parlour", "the Terrace"}},
	{name: "museum", venue: "the evening museum tour",
		rooms: []string{"the Sculpture Court", "the Tapestry Wing", "the Print Cabinet", "the Maritime Gallery", "the Rotunda", "the Porcelain Hall", "the Map Alcove"}},
	{name: "train", venue: "the sleeper train trip",
		rooms: []string{"the Dining Car", "the Observation Deck", "Carriage Alpha", "Carriage Bravo", "the Quiet Lounge", "the Tea Compartment", "the Guard Van"}},
	{name: "botanical", venue: "the botanical garden day",
		rooms: []string{"the Palm House", "the Fern Grotto", "the Orchid Pavilion", "the Alpine Frame", "the Rose Pergola", "the Seed Dome", "the Waterlily Deck"}},
	{name: "camp", venue: "the lakeside retreat",
		rooms: []string{"the Mess Hall", "the Boathouse", "the Craft Cabin", "the Cedar Lodge", "the Archery Lawn", "the Map Tent", "the Lookout Porch"}},
	{name: "conference", venue: "the autumn symposium",
		rooms: []string{"the Plenary Hall", "the Poster Atrium", "the Seminar Room", "the Press Lounge", "the Courtyard Patio", "the Reading Gallery", "the Mezzanine"}},
	{name: "festival", venue: "the arts festival",
		rooms: []string{"the Print Tent", "the Acoustic Stage", "the Kiln Pavilion", "the Lantern Courtyard", "the Folk Marquee", "the Weaving Barn", "the Sketch Loft"}},
	{name: "sailing", venue: "the regatta weekend",
		rooms: []string{"the Chart Room", "the Slipway Deck", "the Rigging Loft", "the Signal Tower", "the Wardroom", "the Spar Shed", "the Breakwater Patio"}},
	{name: "culinary", venue: "the cooking school open day",
		rooms: []string{"the Pastry Kitchen", "the Spice Pantry", "the Hearth Room", "the Tasting Counter", "the Fermentation Cellar", "the Herb Veranda", "the Bread Studio"}},
	{name: "bookfair", venue: "the antiquarian book fair",
		rooms: []string{"the Folio Stand", "the Bindery Corner", "the Atlas Pavilion", "the Auction Room", "the Mezzanine Cafe", "the Print Gallery", "the Collectors Parlour"}},
}

var cooccWingTags = []string{"Upper", "Lower", "East", "West"}

var cooccArriveForms = []string{
	"At {v}, {g} [arrived in|settled into|turned up in] {r}.",
	"{g} [started out in|dropped into|checked into] {r} during {v}.",
	"Spotted {g} arriving in {r} at {v}.",
}
var cooccSingleForms = []string{
	"The [lone person|sole guest] in {from} [walked over|headed across|moved] to {to}.",
	"Whoever was alone in {from} [left for|crossed over to|strolled into] {to}.",
	"The single guest sitting in {from} relocated to {to}.",
}
var cooccEveryoneForms = []string{
	"Everyone in {from} [moved over|headed together|trooped across] to {to}, leaving {from} empty.",
	"The whole group in {from} [shifted into|relocated to] {to}.",
	"All guests in {from} cleared out and went straight to {to}.",
}
var cooccExchangeForms = []string{
	"Everyone in {from} and everyone in {to} [swapped rooms|traded places completely].",
	"The people in {from} moved to {to} while the people in {to} moved into {from}.",
	"Both rooms exchanged groups: {from} and {to} swapped everyone inside.",
}
var cooccDepartForms = []string{
	"{g} [said goodbye and left|headed home from|departed] {v} altogether.",
	"{g} called it a day and left {v} completely.",
	"Just heard that {g} signed out and left {v} for the evening.",
}

var cooccAskLeads = []string{
	"[Following all the room changes and departures|Tracing everyone's movements|Going by my notes], ",
	"[Quick check|Remind me|Looking over everything from the event]: ",
	"[Putting every move together|At the end of the evening], ",
}
var cooccAskForms = []string{
	"where at {v} is {g} now, and who is the sole companion sharing that room with them? List both.",
	"which room is {g} in now at {v}, and who else is in that same room with them? Give both.",
	"at {v}, what room did {g} end up in, and who is the one other person with them there?",
}

var cooccReplies = []string{
	"[Got it|Noted|Logged], I'll [keep track of everyone's whereabouts|save that movement|record that].",
	"[Understood|All clear|Thanks] — [noted in the event log|kept straight].",
	"[Duly noted|Recorded|Makes sense], [I've updated the room map|saved].",
}

// Disjoint from container.go names!
var cooccFirstNames = []string{
	"Alistair", "Beatrix", "Caleb", "Daphne", "Eleanor", "Finley", "Gemma", "Hugo",
	"Iris", "Jasper", "Keira", "Leander", "Margot", "Nico", "Ophelia", "Phineas",
	"Quinn", "Rosalie", "Silas", "Thea", "Uriel", "Violet", "Weston", "Xander",
	"Yasmin", "Zane", "Amara", "Bram", "Clara", "Darius", "Evie", "Felix",
}
var cooccLastNames = []string{
	"Ashford", "Bellamy", "Corbin", "Dunbar", "Everett", "Fairchild", "Garrison", "Hawthorne",
	"Ingersoll", "Jarrett", "Kingsley", "Langston", "Merriweather", "Northcott", "Oakhurst", "Pendleton",
	"Quimby", "Radcliffe", "Sinclair", "Treadwell", "Underwood", "Vance", "Whitaker", "Yarborough",
	"Alden", "Bradshaw", "Caldwell", "Davenport", "Ellington", "Fitzroy", "Galloway", "Hargrove",
}
