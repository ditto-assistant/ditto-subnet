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

// Retroactive errata propagation ledger (PoBI family 2:
// retroactive-errata-propagation-ledger).
//
// A journal records Put, Join (point-in-time snapshot), and Amend (NewValue,
// NewSubject, Void) entries. Replay first settles all amendments to past
// records and then executes the settled journal forward, propagating the
// retroactive revision through 1–2 point-in-time joins to an unmentioned asked
// subject while surviving later solo moves.
//
// Verified by 3 misreading oracles (ignores-corrections, follows-forever,
// skips-indirect) plus leave-one-out minimal evidence replay.
//
// Council porting fixes applied:
//   1. Negative-control / no-effect-errata cases (~25% of cases): an amendment
//      is filed in the same journal, but revises an unrelated spare record
//      rather than the asked subject's join hub, so the reader cannot blindly
//      assume every correction applies to the asked chain (still separated from
//      follows-forever and skips-indirect).
//   2. Richer compositional wording across 8 scenes (band-room, workshop,
//      archive, camp-kit, loans, boarding, studio, clubhouse).
//   3. Own-journal rival values are always prioritized into dump_guard before
//      cross-journal rivals, blocking single-journal value dumps.

// ErrataKind classifies a journal entry.
type ErrataKind int

const (
	ErrataPut ErrataKind = iota
	ErrataJoin
	ErrataAmend
)

// ErrataOp specifies how an ErrataAmend modifies an earlier entry.
type ErrataOp int

const (
	ErrataNewValue ErrataOp = iota
	ErrataNewSubject
	ErrataVoid
	ErrataNoEffect // control case: amend targets an unrelated spare record
)

// ErrataEntry is one record in an ErrataJournal.
type ErrataEntry struct {
	Kind    ErrataKind
	Subject string
	Target  string
	Value   string
	Of      int
	Op      ErrataOp
}

// ErrataJournal is a sequence of journal entries in filing order.
type ErrataJournal []ErrataEntry

// ErrataReading selects a careful (zero value) or flawed interpretation.
type ErrataReading struct {
	IgnoreAmends bool
	LiveJoins    bool
	IgnoreJoins  bool
}

// ErrataMisreadings are the three named misreading oracles.
var ErrataMisreadings = map[string]ErrataReading{
	"ignores-corrections": {IgnoreAmends: true},
	"follows-forever":     {LiveJoins: true},
	"skips-indirect":      {IgnoreJoins: true},
}

func (j ErrataJournal) settle(r ErrataReading, keep func(int) bool) []ErrataEntry {
	out := make([]ErrataEntry, len(j))
	live := make([]bool, len(j))
	for i, e := range j {
		out[i], live[i] = e, keep(i) && e.Kind != ErrataAmend
	}
	for i, e := range j {
		if e.Kind != ErrataAmend || r.IgnoreAmends || !keep(i) || e.Of < 0 || e.Of >= i {
			continue
		}
		switch e.Op {
		case ErrataNewValue:
			out[e.Of].Value = e.Value
		case ErrataNewSubject:
			out[e.Of].Subject = e.Subject
		case ErrataVoid:
			live[e.Of] = false
		}
	}
	kept := out[:0]
	for i := range out {
		if live[i] {
			kept = append(kept, out[i])
		}
	}
	return kept
}

func (j ErrataJournal) run(r ErrataReading, keep func(int) bool) map[string]string {
	at, follows := map[string]string{}, map[string]string{}
	for _, e := range j.settle(r, keep) {
		switch e.Kind {
		case ErrataPut:
			at[e.Subject] = e.Value
			delete(follows, e.Subject)
		case ErrataJoin:
			if r.IgnoreJoins {
				continue
			}
			if r.LiveJoins {
				follows[e.Subject] = e.Target
			} else if v, ok := at[e.Target]; ok {
				at[e.Subject] = v
			} else {
				delete(at, e.Subject)
			}
		}
	}
	for s := range follows {
		t := s
		for n := 0; follows[t] != "" && n <= len(follows); n++ {
			t = follows[t]
		}
		at[s] = at[t]
	}
	return at
}

// State evaluates where every subject ends up under reading r.
func (j ErrataJournal) State(r ErrataReading) map[string]string {
	return j.run(r, func(int) bool { return true })
}

// Evidence computes the exact leave-one-out minimal evidence set for subject.
func (j ErrataJournal) Evidence(subject string) []int {
	truth := j.State(ErrataReading{})[subject]
	var need []int
	in := map[int]bool{}
	for i := range j {
		if j.run(ErrataReading{}, func(k int) bool { return k != i })[subject] != truth {
			need = append(need, i)
			in[i] = true
		}
	}
	if truth == "" || j.run(ErrataReading{}, func(k int) bool { return in[k] })[subject] != truth {
		return nil
	}
	return need
}

// ErrataCheck verifies that a journal separates the careful reading from the
// required misreading oracles, never names the asked subject in any correction,
// and has a valid minimal leave-one-out evidence set within maxEvidence.
func ErrataCheck(j ErrataJournal, subject string, control bool, maxEvidence int) (string, []int, bool) {
	answer := j.State(ErrataReading{})[subject]
	if answer == "" {
		return "", nil, false
	}
	for name, r := range ErrataMisreadings {
		if control && name == "ignores-corrections" {
			// In a negative-control case, the correction targets an unrelated
			// spare item, so ignoring corrections yields the same answer by design.
			if j.State(r)[subject] != answer {
				return "", nil, false
			}
			continue
		}
		if v := j.State(r)[subject]; v == "" || v == answer {
			return "", nil, false
		}
	}
	for _, e := range j {
		if e.Kind == ErrataAmend && (e.Subject == subject || j[e.Of].Subject == subject) {
			return "", nil, false
		}
	}
	ev := j.Evidence(subject)
	return answer, ev, len(ev) > 0 && len(ev) <= maxEvidence
}

type errataFound struct {
	journal  ErrataJournal
	ask      string
	answer   string
	evidence []int
	op       ErrataOp
	hops     int
	control  bool
	rivals   []string
}

func searchErrata(r *rand.Rand, subjects, values []string, control bool) (errataFound, bool) {
	for try := 0; try < 250; try++ {
		hops := 1 + r.IntN(2) // 1 or 2 snapshot joins
		chain, spare := subjects[:hops+1], subjects[hops+1:]
		hub, next := chain[0], 0
		fresh := func() string {
			v := values[next]
			next++
			return v
		}
		var j ErrataJournal
		put := func(s string) int {
			j = append(j, ErrataEntry{Kind: ErrataPut, Subject: s, Value: fresh()})
			return len(j) - 1
		}
		noise := func() {
			if r.IntN(3) > 0 {
				put(spare[r.IntN(len(spare))])
			}
		}
		for _, k := range r.Perm(len(subjects)) {
			put(subjects[k])
		}
		if r.IntN(2) == 0 {
			put(hub)
		}
		hubMove := put(hub)
		spareMove := put(spare[0])

		var op ErrataOp
		var fix ErrataEntry
		if control {
			op = ErrataNoEffect
			realOp := []ErrataOp{ErrataNewValue, ErrataVoid}[r.IntN(2)]
			fix = ErrataEntry{Kind: ErrataAmend, Of: spareMove, Op: realOp}
			if realOp == ErrataNewValue {
				fix.Value = fresh()
			}
		} else {
			op = []ErrataOp{ErrataNewValue, ErrataNewValue, ErrataNewSubject, ErrataVoid}[r.IntN(4)]
			fix = ErrataEntry{Kind: ErrataAmend, Of: hubMove, Op: op}
			switch op {
			case ErrataNewValue:
				fix.Value = fresh()
			case ErrataNewSubject:
				fix.Subject = spare[0]
			}
		}

		when := 1 + r.IntN(hops)
		for h := 1; h <= hops; h++ {
			j = append(j, ErrataEntry{Kind: ErrataJoin, Subject: chain[h], Target: chain[h-1]})
			if h == when {
				noise()
				j = append(j, fix)
			}
		}
		put(hub)
		if hops > 1 && r.IntN(2) == 0 {
			put(chain[1])
		}
		noise()

		ask := chain[hops]
		answer, ev, ok := ErrataCheck(j, ask, control, challenge.MaxEvidencePairs)
		if !ok {
			continue
		}
		// Collect own-journal rival values (misreading answers + other subjects' final values).
		var rivals []string
		addRival := func(v string) {
			if v != "" && v != answer && !slices.Contains(rivals, v) {
				rivals = append(rivals, v)
			}
		}
		for _, mrName := range []string{"ignores-corrections", "follows-forever", "skips-indirect"} {
			addRival(j.State(ErrataMisreadings[mrName])[ask])
		}
		st := j.State(ErrataReading{})
		for _, s := range subjects {
			if s != ask {
				addRival(st[s])
			}
		}
		return errataFound{
			journal:  j,
			ask:      ask,
			answer:   answer,
			evidence: ev,
			op:       op,
			hops:     hops,
			control:  control,
			rivals:   rivals,
		}, true
	}
	return errataFound{}, false
}

type errataScene struct {
	name  string
	nouns []string
	kinds []string // non-empty -> places; empty -> people
	looks []string
	held  bool
}

func buildErrataChunk(seed, userID string, n int) ([]rawPair, []rawCase, error) {
	if n <= 0 {
		return nil, nil, nil
	}
	r := stream(seed, "errata", userID)
	const subjectsPerStory = 5
	const daysSpan = 68

	type story struct {
		errataFound
		sc    errataScene
		full  map[string]string
		short map[string]string
		notes []string
		days  []int
		pIdx  []int
	}

	nouns := map[string][]string{}
	takenVals := map[string]bool{}
	order := r.Perm(len(errataScenes))
	stories := make([]*story, 0, n)

	for i := 0; i < n; i++ {
		sc := errataScenes[order[i%len(errataScenes)]]
		if nouns[sc.name] == nil {
			bag := append([]string(nil), sc.nouns...)
			shuffle(r, bag)
			nouns[sc.name] = bag
		}
		if len(nouns[sc.name]) < subjectsPerStory {
			return nil, nil, fmt.Errorf("errata: scene %s exhausted nouns at story %d", sc.name, i)
		}
		subjs := nouns[sc.name][:subjectsPerStory]
		nouns[sc.name] = nouns[sc.name][subjectsPerStory:]

		full, short := map[string]string{}, map[string]string{}
		looks := sc.looks
		if len(looks) == 0 {
			looks = errataColours
		}
		for _, s := range subjs {
			c := pick(r, looks)
			owner := pick(r, errataOwners)
			full[s] = owner + "'s " + c + " " + s
			short[s] = "the " + c + " " + s
		}
		values := make([]string, 0, 16)
		var candidates []string
		if sc.held {
			for _, first := range errataFirstNames {
				for _, last := range errataLastNames {
					v := first + " " + last
					if !takenVals[v] {
						candidates = append(candidates, v)
					}
				}
			}
		} else {
			for _, place := range errataPlaceNames {
				for _, kind := range sc.kinds {
					v := place + " " + kind
					if !takenVals[v] {
						candidates = append(candidates, v)
					}
				}
			}
		}
		if len(candidates) < 16 {
			return nil, nil, fmt.Errorf("errata: scene %s exhausted values at story %d", sc.name, i)
		}
		shuffle(r, candidates)
		for _, v := range candidates[:16] {
			takenVals[v] = true
			values = append(values, v)
		}

		// ~25% negative-control cases (amend targets an unrelated spare item).
		control := i%4 == 3
		f, ok := searchErrata(r, subjs, values, control)
		if !ok {
			return nil, nil, fmt.Errorf("errata: no valid journal for scene %s (control=%v)", sc.name, control)
		}
		days := r.Perm(daysSpan)[:len(f.journal)]
		sort.Ints(days)

		notes := renderErrataNotes(r, sc, f.journal, full, short)
		stories = append(stories, &story{
			errataFound: f,
			sc:          sc,
			full:        full,
			short:       short,
			notes:       notes,
			days:        days,
			pIdx:        make([]int, len(f.journal)),
		})
	}

	type slot struct {
		si, ei, day, tie int
	}
	var slots []slot
	for si, st := range stories {
		for ei, d := range st.days {
			slots = append(slots, slot{si, ei, d, r.Int()})
		}
	}
	sort.Slice(slots, func(a, b int) bool {
		if slots[a].day != slots[b].day {
			return slots[a].day < slots[b].day
		}
		return slots[a].tie < slots[b].tie
	})

	begin := time.Date(2026, time.March, 2, 8, 0, 0, 0, time.UTC)
	rawPairs := make([]rawPair, 0, len(slots))
	minute, today := 0, -1
	for _, sl := range slots {
		if sl.day != today {
			minute, today = 0, sl.day
		}
		minute += 5 + r.IntN(20)
		idx := len(rawPairs)
		stories[sl.si].pIdx[sl.ei] = idx
		prompt := dressErrataNote(r, stories[sl.si].notes[sl.ei])
		rawPairs = append(rawPairs, rawPair{
			timestamp: begin.AddDate(0, 0, sl.day).Add(time.Duration(minute) * time.Minute).Format(time.RFC3339),
			prompt:    prompt,
			response:  spinPick(r, errataReplies, nil),
			isStory:   true,
		})
	}

	opLabels := map[ErrataOp]string{
		ErrataNewValue:   "value",
		ErrataNewSubject: "subject",
		ErrataVoid:       "void",
		ErrataNoEffect:   "control",
	}
	cases := make([]rawCase, 0, len(stories))
	for si, st := range stories {
		ev := make([]int, 0, len(st.evidence))
		for _, e := range st.evidence {
			ev = append(ev, st.pIdx[e])
		}
		// Council fix #3: prioritize own-journal rival values into dump_guard
		// first, then top up with sibling journals' final values up to 8.
		var guard []string
		for _, rv := range st.rivals {
			if len(guard) < challenge.MaxDistractors && rv != st.answer && !slices.Contains(guard, rv) {
				guard = append(guard, rv)
			}
		}
		for k := 1; k < len(stories) && len(guard) < challenge.MaxDistractors; k++ {
			other := stories[(si+k)%len(stories)]
			for _, rv := range other.rivals {
				if len(guard) < challenge.MaxDistractors && rv != st.answer && !slices.Contains(guard, rv) {
					guard = append(guard, rv)
					break
				}
			}
			if len(guard) < challenge.MaxDistractors && other.answer != st.answer && !slices.Contains(guard, other.answer) {
				guard = append(guard, other.answer)
			}
		}

		qForms := errataAskPlaced
		if st.sc.held {
			qForms = errataAskHeld
		}
		qText := capFirst(spinPick(r, errataAskLeads, nil) + " " + spinPick(r, qForms, map[string]string{"s": st.full[st.ask]}))
		cases = append(cases, rawCase{
			questionType: fmt.Sprintf("pobi-errata-%s-hop%d", opLabels[st.op], st.hops),
			question:     qText,
			expected:     st.answer,
			answerKind:   protocol.AnswerValue,
			dumpGuard:    guard,
			evidenceIdx:  ev,
		})
	}
	return rawPairs, cases, nil
}

func renderErrataNotes(r *rand.Rand, sc errataScene, j ErrataJournal, full, short map[string]string) []string {
	out := make([]string, len(j))
	seen, company := map[string]bool{}, map[string]bool{}
	mention := func(subj string, forceFull bool) string {
		if forceFull || r.IntN(5) < 3 {
			return full[subj]
		}
		return short[subj]
	}
	for i, e := range j {
		switch e.Kind {
		case ErrataPut:
			forms := errataMovePlaced
			if sc.held {
				forms = errataMoveHeld
			}
			forceFull := false
			if !seen[e.Subject] {
				forceFull = true
				forms = errataStartPlaced
				if sc.held {
					forms = errataStartHeld
				}
			} else if company[e.Subject] {
				forms = errataAlonePlaced
				if sc.held {
					forms = errataAloneHeld
				}
			}
			seen[e.Subject] = true
			s := mention(e.Subject, forceFull)
			out[i] = spinPick(r, forms, map[string]string{"s": s, "S": capFirst(s), "v": e.Value})
		case ErrataJoin:
			company[e.Subject], company[e.Target] = true, true
			forms := errataJoinPlaced
			if sc.held {
				forms = errataJoinHeld
			}
			s, t := mention(e.Subject, false), mention(e.Target, false)
			out[i] = spinPick(r, forms, map[string]string{"s": s, "S": capFirst(s), "t": t})
		case ErrataAmend:
			of := j[e.Of]
			var forms []string
			switch e.Op {
			case ErrataNewValue:
				forms = errataFixValPlaced
				if sc.held {
					forms = errataFixValHeld
				}
			case ErrataNewSubject:
				forms = errataFixSubjPlaced
				if sc.held {
					forms = errataFixSubjHeld
				}
			case ErrataVoid:
				forms = errataFixVoidPlaced
				if sc.held {
					forms = errataFixVoidHeld
				}
			}
			s := mention(of.Subject, false)
			o := ""
			if e.Subject != "" {
				o = mention(e.Subject, false)
			}
			out[i] = spinPick(r, forms, map[string]string{
				"s": s, "S": capFirst(s), "o": o, "O": capFirst(o), "w": of.Value, "v": e.Value,
			})
		}
	}
	return out
}

func dressErrataNote(r *rand.Rand, note string) string {
	switch r.IntN(4) {
	case 0:
		return spinPick(r, errataOpeners, nil) + " " + note
	case 1:
		return note + " " + spinPick(r, errataAsides, nil)
	case 2:
		return spinPick(r, errataOpeners, nil) + " " + note + " " + spinPick(r, errataAsides, nil)
	default:
		return spinPick(r, errataAsides, nil) + " " + note
	}
}

var errataScenes = []errataScene{
	{name: "band-room", kinds: []string{"Hall", "Studio", "Rehearsal Room"},
		nouns: []string{"cello", "trombone", "keyboard", "amplifier", "drum case", "music stand", "banjo", "clarinet", "tuba", "microphone box", "accordion", "harp", "viola", "mandolin", "xylophone", "oboe", "saxophone", "metronome", "bassoon", "ukulele", "mixing desk", "bugle"}},
	{name: "workshop", kinds: []string{"Workshop", "Shed", "Garage"},
		nouns: []string{"drill", "sander", "ladder", "toolbox", "generator", "workbench", "chainsaw", "wheelbarrow", "pressure washer", "lathe", "vice", "tile cutter", "paint sprayer", "soldering iron", "air compressor", "hand plane", "jigsaw", "nail gun", "extension reel", "sawhorse", "belt grinder", "spirit level"}},
	{name: "archive", kinds: []string{"Cabinet", "Archive", "Reading Room"},
		nouns: []string{"lease folder", "survey map", "photo album", "guest book", "minute book", "blueprint roll", "visitor log", "deed envelope", "press binder", "recipe file", "postcard album", "tax folder", "logbook", "certificate case", "scrapbook", "stamp album", "sketch portfolio", "letter bundle", "atlas", "parish register", "slide carousel", "choir ledger"}},
	{name: "camp-kit", kinds: []string{"Locker", "Storage Unit", "Boathouse"},
		nouns: []string{"tent", "camp stove", "cool box", "sleeping bag", "canoe", "lantern", "hammock", "rucksack", "life jacket", "folding table", "water tank", "awning", "paddle", "tarpaulin", "kayak", "first aid kit", "gas bottle", "camp bed", "fishing rod", "dinghy", "windbreak", "picnic hamper"}},
	{name: "loans", held: true,
		nouns: []string{"sewing machine", "projector", "camera", "bread maker", "telescope", "typewriter", "record player", "baby monitor", "carpet cleaner", "ice cream maker", "suitcase", "board game", "fondue set", "tripod", "label printer", "karaoke machine", "steam iron", "globe", "chess set", "violin case", "heater", "juicer"}},
	{name: "boarding", held: true, looks: []string{"brown", "black", "white", "grey", "golden", "speckled", "striped", "sleepy", "elderly", "young", "tiny", "chubby"},
		nouns: []string{"parrot", "tortoise", "rabbit", "hamster", "gecko", "ferret", "canary", "guinea pig", "goldfish", "budgie", "chinchilla", "terrapin", "cockatoo", "hedgehog", "iguana", "gerbil", "corn snake", "finch", "axolotl", "stick insect", "newt", "tree frog"}},
	{name: "studio", kinds: []string{"Kiln Room", "Loft", "Bay"},
		nouns: []string{"easel", "pottery wheel", "clay tub", "glaze bucket", "drying rack", "etching press", "light box", "stretcher frame", "portfolio case", "stone plinth", "carving mallet", "spray booth", "turntable", "roller tray", "ink slab", "brayer set", "plaster mould", "paper chest", "canvas roll", "trimming mat"}},
	{name: "clubhouse", held: true,
		nouns: []string{"scoreboard", "loudhailer", "line marker", "stopclock", "tackle bag", "wicket set", "net reel", "ball pump", "kit hamper", "flags bundle", "whistle lanyard", "cones crate", "bibs sack", "chalk bucket", "measuring tape", "bell", "trophy case", "match book", "raffle drum", "tea urn"}},
}

var errataStartPlaced = []string{
	"{S} is [currently sitting|kept|parked] in {v} [at the moment|for now|right now].",
	"[For the record|Just so we know|Starting off], {s} is [in|stored at|housed in] {v}.",
	"We have {s} [stowed|tucked away|placed] in {v} for now.",
}
var errataMovePlaced = []string{
	"[Moved|Brought|Shifted] {s} [over|across|down] to {v}.",
	"{S} [went over|got taken|was carried] to {v} today.",
	"[Cleared some room and|After wrapping up,|Earlier today] I moved {s} into {v}.",
}
var errataAlonePlaced = []string{
	"Moved [only|just] {s} to {v}; [everything else stayed where it was|nothing else moved with it].",
	"{S} went to {v} [by itself|on its own], [nothing else came along|leaving the rest behind].",
	"Took {s} [alone|solo] over to {v} and left everything else untouched.",
}
var errataJoinPlaced = []string{
	"[Carried|Brought|Took] {s} to [the place where|wherever] {t} was [then|at that moment] and left it there.",
	"[Dropped|Set|Put] {s} down [right beside|next to|alongside] {t}, in the same spot.",
	"{S} [got stowed|was placed|was parked] in the same place that {t} was sitting in.",
}
var errataFixValPlaced = []string{
	"[Correction|Quick fix|Erratum] about {s}: I wrote that it went to {w}, but on that trip it [really|actually] went to {v}.",
	"I [noted|jotted] {s} down wrongly — that move ended at {v}, [not|rather than] at {w}.",
	"[Checked my receipt again|Double-checked my note]: when I logged {s} going to {w}, it had actually gone to {v}.",
}
var errataFixSubjPlaced = []string{
	"[Correction|Fix to my log]: the item that went to {w} was {o}, not {s}. {S} had not been moved at all that day.",
	"I [mixed two things up|got the items backwards]: it was {o} that went to {w}; {s} did not go anywhere that day.",
	"[Wrong item in my notes|Looking back, I miswrote]: {o} is what went to {w}, while {s} stayed where it already was that day.",
}
var errataFixVoidPlaced = []string{
	"[Correction|Scratch that note]: {s} never went to {w}. That trip [was called off|fell through] and it stayed where it already was.",
	"It turns out the move of {s} to {w} [never happened|was cancelled]; it had not left its earlier place.",
	"[Cross out|Ignore] my note about {s} going to {w}. Nobody moved it that day, it stayed put.",
}

var errataStartHeld = []string{
	"{S} is [with|being kept by|in the care of] {v} [at the moment|for now].",
	"[For the record|Just to note], {v} [currently has|is holding|is looking after] {s}.",
	"Starting out, {v} is the one looking after {s}.",
}
var errataMoveHeld = []string{
	"[Handed|Passed|Lent] {s} over to {v}.",
	"{v} [took over|picked up|collected] {s} today.",
	"{S} [went across|got passed|was handed] to {v} today.",
}
var errataAloneHeld = []string{
	"Handed [only|just] {s} over to {v}; [nothing else changed hands|everything else stayed put].",
	"{v} took {s} [and nothing else|on its own], while the rest stayed where it was.",
	"{S} went to {v} [by itself|alone]; everyone else kept what they already had.",
}
var errataJoinHeld = []string{
	"[Gave|Handed|Lent] {s} to [the person who had|whoever was holding] {t} at that point.",
	"Whoever was [looking after|holding] {t} that day got {s} from me as well.",
	"Left {s} with the [same person|very person] who had {t} then.",
}
var errataFixValHeld = []string{
	"[Correction|Quick fix] about {s}: I wrote that {w} got it, but that time it [really|actually] went to {v}.",
	"I [noted|logged] {s} down wrongly — the person who took it that day was {v}, not {w}.",
	"[Checked again|Double-checked]: when I said {w} took {s}, it had actually gone to {v}.",
}
var errataFixSubjHeld = []string{
	"[Correction|Fix to my notes]: what {w} got was {o}, not {s}. {S} had not changed hands at all that day.",
	"I [mixed two things up|swapped the items in my note]: it was {o} that went to {w}; {s} stayed with its earlier keeper.",
	"[Wrong item in my log|Looking back]: {o} is what {w} took, while {s} stayed with the person who already had it.",
}
var errataFixVoidHeld = []string{
	"[Correction|Scratch that note]: {s} never went to {w}. That handover [fell through|was called off] and it stayed with the person who already had it.",
	"It turns out {w} never got {s}; it had not changed hands that day.",
	"[Ignore|Cross out] my note about {s} going to {w}. That handover never happened, so the earlier person still had it.",
}

var errataAskLeads = []string{
	"[Going by|Reading|Checking] my notes, ",
	"[After all the updates and fixes|All things considered|Taking my corrections into account], ",
	"[Quick question|Remind me|Can you check]: ",
	"[Looking across everything I logged|Tracing it all through], ",
}
var errataAskPlaced = []string{
	"[where is|which place holds] {s} now?",
	"where would I find {s} [today|right now]?",
	"where has {s} [ended up|wound up]?",
}
var errataAskHeld = []string{
	"[who has|who is looking after] {s} now?",
	"which person [holds|has] {s} [today|right now]?",
	"who [ended up|wound up] with {s}?",
}

var errataOpeners = []string{
	"[Quick update|Note for the log|Just jotting this down|Before I forget]:",
	"[Busy morning here|Just got back in|Finally caught up with the list].",
	"[Had a spare minute|While it's fresh in my head|Sorting out my records]:",
}
var errataAsides = []string{
	"[The rain has finally eased off|I still need to make tea|Traffic was slow on the bridge].",
	"[I'll tidy the bench later|The kettle is boiling|Got a stack of post to sort next].",
	"[Hoping for a quiet evening|Need to grab milk on the way back|Left my umbrella by the door].",
}
var errataReplies = []string{
	"[Got it|Noted|Logged], I've [updated the record|saved that note|kept track of that].",
	"[Understood|All clear|Thanks], [that's down in your notebook|I'll keep that straight|recorded].",
	"[Makes sense|Fair enough|Good to know] — [I've filed that update|noted alongside the earlier entries|saved].",
}

var errataOwners = []string{
	"Clara", "Bram", "Tessa", "Owen", "Nora", "Hugh", "Mabel", "Gideon",
	"Vera", "Caleb", "Ruth", "Felix", "Iris", "Simon", "Edith", "Miles",
	"Phoebe", "Arthur", "Hazel", "Jonah", "Agnes", "Victor", "June", "Darius",
}
var errataColours = []string{
	"brass", "crimson", "cobalt", "amber", "slate", "cedar", "ivory", "olive",
	"ochre", "pewter", "russet", "indigo", "walnut", "copper", "teal", "burgundy",
}
var errataPlaceNames = []string{
	"Alder", "Bramble", "Cairn", "Dovecote", "Elmwood", "Fern", "Gorse", "Hawthorn",
	"Juniper", "Kestrel", "Larch", "Meadow", "Nettle", "Orchard", "Pebble", "Quarry",
	"Rowan", "Sorrel", "Thistle", "Upland", "Vetch", "Willow", "Yarrow", "Barrow",
	"Chalk", "Drift", "Fen", "Gable", "Heath", "Ingle", "Knoll", "Linden",
	"Moor", "Nook", "Oakhill", "Plover", "Quince", "Reed", "Shale", "Tarn",
}
var errataFirstNames = []string{
	"Alistair", "Beatrice", "Callum", "Daphne", "Ewan", "Fiona", "Gareth", "Helena",
	"Ivor", "Josephine", "Kenneth", "Lydia", "Malcolm", "Naomi", "Oswald", "Prudence",
	"Quentin", "Rosalind", "Sebastian", "Tabitha", "Ulysses", "Valerie", "Walter", "Xenia",
}
var errataLastNames = []string{
	"Aldridge", "Bramwell", "Caldwell", "Davenport", "Ellsworth", "Fairfax", "Galloway", "Hartwell",
	"Ingram", "Jarvis", "Kensington", "Langley", "Mercer", "Northrup", "Osgood", "Prescott",
	"Redmond", "Sinclair", "Thornton", "Underwood", "Vance", "Whitmore", "Yardley", "Balfour",
}
