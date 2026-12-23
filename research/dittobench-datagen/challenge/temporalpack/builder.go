package temporalpack

import (
	"fmt"
	"math/rand"
	"sort"
	"strings"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Waves is the number of seeding waves. Every fact whose order matters is
// stated in a strictly later wave than the fact it changes, because pairs are
// shuffled inside a wave when the pack is assembled.
const Waves = 6

type pair struct {
	handle   string
	prompt   string
	response string
}

// Builder accumulates a pack's haystack, temporal scheduling constraints, and
// cases. Families register logical facts and constraints (Pin, PinLink, Run);
// Pack lays out calendar-dated sessions, remaps fact handles to final pair IDs,
// resolves post-scheduling date/weekday/as-of placeholders, and rewrites
// time-of-day wording to agree with each message's timestamp.
type Builder struct {
	Rng      *rand.Rand
	waves    [Waves][]pair
	cases    []challenge.Case
	nPairs   int
	used     map[string]bool
	epoch    time.Time
	Deck     *Deck
	Cfg      Config
	Chars    int
	facts    []fact
	nFacts   int
	factPair map[string]string
	pins     []pin
	asof     map[string]string // AsOf: placement fact handle -> trade fact handle
	trail    map[string]bool   // Trail/VanRun items kept out of look-alike arrival lists
	runs     []run             // facts said together on one day, in order (VanRun)
	regulars []string          // VanRun: people named in many everyday notes
	regBack  map[string]string // VanRun: regular -> their one return note
}

// run is a group of facts said on one day in the order given, all in one
// wave. A tight run is said in one stretch, each fact a few minutes after the
// one before; a loose run spreads its facts over the day with other messages
// in between.
type run struct {
	facts []string // fact handles, in order
	tight bool
}

// Run records that facts are said on one day, in order.
func (b *Builder) Run(tight bool, facts ...string) {
	b.runs = append(b.runs, run{facts: facts, tight: tight})
}

// pin ties two facts to consecutive days (or earlier on the same day): before
// is said before after, both in one wave. Pins of one theme never share a day,
// so "the lot that came in yesterday" names exactly one lot.
type pin struct {
	before, after string // fact handles
	theme         string
	sameDay       bool // before and after on one day, before first (Link 3)
}

// Pin records that fact before must be said the day before fact after.
func (b *Builder) Pin(t *Theme, before, after string) {
	b.pins = append(b.pins, pin{before: before, after: after, theme: t.Key})
}

// PinLink pins a run line to its arrival or drop-off according to link: the day
// before for links 0-2, earlier the same day for link 3.
func (b *Builder) PinLink(t *Theme, before, after string, link int) {
	b.pins = append(b.pins, pin{before: before, after: after, theme: t.Key, sameDay: link == 3})
}

// dayOfToken in a fact's text becomes the date ("30 September") or weekday
// ("Tuesday") of the message carrying the fact whose handle follows.
const dayOfToken = "{{DAYOF:"

func dayOf(h, mode string) string { return dayOfToken + h + ":" + mode + "}}" }

// whenWords is how a run line names the day of its arrival or drop-off h:
// a possessive ("yesterday's") and an adverb ("yesterday").
func whenWords(link int, h string) (poss, adv string) {
	switch link {
	case 1:
		return "the " + dayOf(h, "date"), "on " + dayOf(h, "date")
	case 2:
		return dayOf(h, "wd") + "'s", "on " + dayOf(h, "wd")
	case 3:
		return "today's", "earlier today"
	}
	return "yesterday's", "yesterday"
}

// NewBuilder returns an empty builder seeded from req.
func NewBuilder(req challenge.GenerateRequest) *Builder {
	b := &Builder{
		Rng:      req.Rand(),
		used:     map[string]bool{},
		epoch:    time.Date(2025, time.September, 1, 8, 0, 0, 0, time.UTC),
		factPair: map[string]string{},
	}
	b.Deck = NewDeck(b.Rng)
	return b
}

// Say seeds one conversation pair in a wave and returns its handle. Handles
// become pair IDs when the pack is assembled.
func (b *Builder) Say(wave int, prompt, response string) string {
	b.nPairs++
	h := fmt.Sprintf("h%05d", b.nPairs)
	b.waves[wave] = append(b.waves[wave], pair{handle: h, prompt: prompt, response: response})
	b.Chars += len(prompt) + len(response)
	return h
}

// Pairs is the number of pairs seeded so far.
func (b *Builder) Pairs() int { return b.nPairs }

// Add appends a case. Cases run after the last wave so every fact is seeded.
func (b *Builder) Add(c challenge.Case) {
	c.RunAfterWave = Waves - 1
	b.cases = append(b.cases, c)
}

// Claim marks a value as used and reports whether it was free.
func (b *Builder) Claim(v string) bool {
	k := strings.ToLower(v)
	if b.used[k] {
		return false
	}
	b.used[k] = true
	return true
}

// Pick draws n distinct values from pool that nothing earlier has used.
func (b *Builder) Pick(pool []string, n int) []string {
	var out []string
	for _, i := range b.Rng.Perm(len(pool)) {
		if len(out) == n {
			break
		}
		if b.Claim(pool[i]) {
			out = append(out, pool[i])
		}
	}
	if len(out) < n {
		panic(fmt.Sprintf("value pool exhausted: need %d more distinct values", n-len(out)))
	}
	return out
}

// Len is the number of cases added so far.
func (b *Builder) Len() int { return len(b.cases) }

// Pack assembles the challenge pack bound to the request. When temporal pins
// or episode runs were registered, Pack delegates to packDated (one session
// per calendar day); otherwise each wave's pairs are shuffled into sessions
// stamped roughly 25-55 minutes apart with a day between sessions.
func (b *Builder) Pack(req challenge.GenerateRequest, name, version string) challenge.Pack {
	if len(b.pins) > 0 || len(b.runs) > 0 {
		return b.packDated(req, name, version)
	}
	ids := map[string]string{}
	waves := make([]protocol.SeedRequest, 0, Waves)
	at := b.epoch
	n := 0
	for w := 0; w < Waves; w++ {
		ps := b.waves[w]
		order := b.Rng.Perm(len(ps))
		sr := protocol.SeedRequest{Wave: w}
		session, left := 0, 0
		for _, i := range order {
			p := ps[i]
			if left == 0 {
				session++
				left = 6 + b.Rng.Intn(9)
				at = at.Add(time.Duration(18+b.Rng.Intn(10)) * time.Hour)
			}
			left--
			n++
			id := fmt.Sprintf("p%04d", n)
			ids[p.handle] = id
			sr.Pairs = append(sr.Pairs, protocol.MemoryPair{
				PairID:    id,
				SessionID: fmt.Sprintf("s%d-%02d", w, session),
				Timestamp: at.Format(time.RFC3339),
				Prompt:    p.prompt,
				Response:  p.response,
			})
			at = at.Add(time.Duration(25+b.Rng.Intn(30)) * time.Minute)
		}
		waves = append(waves, sr)
		at = at.Add(72 * time.Hour)
	}
	return b.assemble(req, name, version, waves, ids)
}

// assemble resolves post-scheduling placeholders, rewrites time words when
// enabled, maps case evidence handles to final pair IDs, and builds the pack.
func (b *Builder) assemble(req challenge.GenerateRequest, name, version string, waves []protocol.SeedRequest, ids map[string]string) challenge.Pack {
	stamp := map[string]time.Time{}
	for wi := range waves {
		for pi := range waves[wi].Pairs {
			pr := &waves[wi].Pairs[pi]
			at, err := time.Parse(time.RFC3339, pr.Timestamp)
			if err != nil {
				panic(err)
			}
			stamp[pr.PairID] = at
			pr.Prompt = strings.ReplaceAll(pr.Prompt, wdToken, at.Weekday().String())
		}
	}
	for wi := range waves {
		for pi := range waves[wi].Pairs {
			pr := &waves[wi].Pairs[pi]
			for strings.Contains(pr.Prompt, dayOfToken) {
				i := strings.Index(pr.Prompt, dayOfToken)
				j := i + strings.Index(pr.Prompt[i:], "}}")
				parts := strings.SplitN(pr.Prompt[i+len(dayOfToken):j], ":", 2)
				h := parts[0]
				if fh, ok := b.factPair[h]; ok {
					h = fh
				}
				at, ok := stamp[ids[h]]
				if !ok {
					panic("DAYOF: no stamp for " + parts[0])
				}
				word := at.Weekday().String()
				if parts[1] == "date" {
					word = at.Format("2 January")
				}
				pr.Prompt = pr.Prompt[:i] + word + pr.Prompt[j+2:]
			}
		}
	}
	if b.Cfg.TimeWords {
		for wi := range waves {
			for pi := range waves[wi].Pairs {
				pr := &waves[wi].Pairs[pi]
				if at, err := time.Parse(time.RFC3339, pr.Timestamp); err == nil {
					pr.Prompt = timeWords(pr.Prompt, at)
				}
			}
		}
	}
	pairOf := func(h string) time.Time {
		if fh, ok := b.factPair[h]; ok {
			h = fh
		}
		return stamp[ids[h]]
	}
	cases := make([]challenge.Case, len(b.cases))
	for i, c := range b.cases {
		c.Question = b.resolveAsOf(c.Question, pairOf)
		ev := make([]string, 0, len(c.EvidencePairIDs))
		for _, h := range c.EvidencePairIDs {
			if fh, ok := b.factPair[h]; ok {
				h = fh
			}
			ev = append(ev, ids[h])
		}
		sort.Strings(ev)
		c.EvidencePairIDs = ev
		cases[i] = c
	}
	return challenge.Pack{
		Contract:            challenge.ContractV1,
		GradingBenchVersion: req.GradingBenchVersion,
		MinerHotkey:         req.MinerHotkey,
		Generator:           challenge.Generator{Name: name, Version: version, Seed: req.Seed},
		MemoryWaves:         waves,
		Cases:               cases,
	}
}

// packDated lays each wave out one session per calendar day, so "yesterday"
// in a record means the session before it. Pinned pairs are placed first:
// for each theme, every pin gets its own day j (its after pair) and j-1 (its
// before pair) inside its wave, so no two pins of a theme share a day. The
// remaining pairs fill the days at random. Pairs are stamped 15-30 minutes
// apart from about 8am (or 1-4 minutes apart inside a tight Run); a wave ends
// three days before the next begins.
func (b *Builder) packDated(req challenge.GenerateRequest, name, version string) challenge.Pack {
	type role struct {
		pin   int
		after bool
	}
	roles := map[string]role{}
	for i, p := range b.pins {
		roles[b.factPair[p.before]] = role{i, false}
		roles[b.factPair[p.after]] = role{i, true}
	}
	// Runs: each run's pairs leave the free pool and are laid on one day of
	// their wave, in order.
	type runPlace struct {
		pairs []string // pair handles, in order
		tight bool
	}
	runPair := map[string]bool{}
	tightNext := map[string]bool{} // a tight run's pair said minutes after the one before it
	runsByWave := map[int][]runPlace{}
	if len(b.runs) > 0 {
		waveOf := map[string]int{}
		for w := 0; w < Waves; w++ {
			for _, p := range b.waves[w] {
				waveOf[p.handle] = w
			}
		}
		for _, r := range b.runs {
			rp := runPlace{tight: r.tight}
			w := -1
			for k, f := range r.facts {
				h, ok := b.factPair[f]
				if !ok {
					panic("run fact without a pair: " + f)
				}
				if w >= 0 && waveOf[h] != w {
					panic("run facts in different waves")
				}
				w = waveOf[h]
				if _, pinned := roles[h]; pinned || runPair[h] {
					panic("run pair pinned or in two runs")
				}
				runPair[h] = true
				if r.tight && k > 0 {
					tightNext[h] = true
				}
				rp.pairs = append(rp.pairs, h)
			}
			runsByWave[w] = append(runsByWave[w], rp)
		}
	}
	ids := map[string]string{}
	waves := make([]protocol.SeedRequest, 0, Waves)
	day := b.epoch
	n := 0
	for w := 0; w < Waves; w++ {
		ps := b.waves[w]
		var free []pair
		pinPairs := map[int][2]pair{}
		perTheme := map[string][]int{}
		runPairs := map[string]pair{}
		for _, p := range ps {
			if runPair[p.handle] {
				runPairs[p.handle] = p
				continue
			}
			r, ok := roles[p.handle]
			if !ok {
				free = append(free, p)
				continue
			}
			pp := pinPairs[r.pin]
			if r.after {
				pp[1] = p
			} else {
				pp[0] = p
				perTheme[b.pins[r.pin].theme] = append(perTheme[b.pins[r.pin].theme], r.pin)
			}
			pinPairs[r.pin] = pp
		}
		days := (len(free) + 6) / 7
		if days < 1 {
			days = 1
		}
		var themes []string
		spaced := map[string]bool{} // themes with a same-day pin: pins two days apart
		for t, list := range perTheme {
			themes = append(themes, t)
			need := len(list) + 1
			for _, pi := range list {
				if b.pins[pi].sameDay {
					spaced[t] = true
				}
			}
			if spaced[t] {
				need = 2*len(list) + 1
			}
			if need > days {
				days = need
			}
		}
		sort.Strings(themes)
		sessions := make([][]pair, days)
		for _, i := range b.Rng.Perm(len(free)) {
			d := b.Rng.Intn(days)
			sessions[d] = append(sessions[d], free[i])
		}
		for _, t := range themes {
			list := perTheme[t]
			sort.Ints(list)
			if spaced[t] {
				// Every pin gets days 2k and 2k+1 alone, so a same-day pin's day
				// carries no other arrival or drop-off of this theme.
				slots := b.Rng.Perm(days / 2)
				for k, pi := range list {
					j := 1 + 2*slots[k]
					pp := pinPairs[pi]
					if pp[0].handle == "" || pp[1].handle == "" {
						panic("pinned facts in different waves")
					}
					if b.pins[pi].sameDay {
						sessions[j] = append(sessions[j], pp[0], pp[1])
					} else {
						sessions[j-1] = append(sessions[j-1], pp[0])
						sessions[j] = append(sessions[j], pp[1])
					}
				}
				continue
			}
			slots := b.Rng.Perm(days - 1)
			for k, pi := range list {
				j := 1 + slots[k]
				pp := pinPairs[pi]
				if pp[0].handle == "" || pp[1].handle == "" {
					panic("pinned facts in different waves")
				}
				sessions[j-1] = append(sessions[j-1], pp[0])
				sessions[j] = append(sessions[j], pp[1])
			}
		}
		dayRuns := map[int][]runPlace{}
		if rs := runsByWave[w]; len(rs) > 0 {
			// Each run gets a day of its own while days last, so a line that
			// leans on the run's opener ("that van") can only mean that one.
			order := b.Rng.Perm(days)
			for k, rp := range rs {
				d := order[k%days]
				dayRuns[d] = append(dayRuns[d], rp)
			}
		}
		sr := protocol.SeedRequest{Wave: w}
		for d, sess := range sessions {
			b.Rng.Shuffle(len(sess), func(i, j int) { sess[i], sess[j] = sess[j], sess[i] })
			// A same-day pin's arrival or drop-off comes before its run line.
			pos := map[string]int{}
			for k, p := range sess {
				pos[p.handle] = k
			}
			for pi := range b.pins {
				pp, ok := pinPairs[pi]
				if !ok {
					continue
				}
				bi, okb := pos[pp[0].handle]
				ai, oka := pos[pp[1].handle]
				if okb && oka && bi > ai {
					sess[bi], sess[ai] = sess[ai], sess[bi]
					pos[pp[0].handle], pos[pp[1].handle] = ai, bi
				}
			}
			for _, rp := range dayRuns[d] {
				sess = b.layRun(sess, rp.pairs, runPairs, rp.tight, tightNext)
			}
			at := day.AddDate(0, 0, d).Add(time.Duration(b.Rng.Intn(90)) * time.Minute)
			for k, p := range sess {
				n++
				id := fmt.Sprintf("p%04d", n)
				ids[p.handle] = id
				sr.Pairs = append(sr.Pairs, protocol.MemoryPair{
					PairID:    id,
					SessionID: fmt.Sprintf("s%d-%02d", w, d+1),
					Timestamp: at.Format(time.RFC3339),
					Prompt:    p.prompt,
					Response:  p.response,
				})
				gap := 15 + b.Rng.Intn(16)
				if k+1 < len(sess) && tightNext[sess[k+1].handle] {
					gap = 1 + gap%4 // a tight run: the next line follows within minutes
				}
				at = at.Add(time.Duration(gap) * time.Minute)
			}
		}
		waves = append(waves, sr)
		day = day.AddDate(0, 0, days+3)
	}
	return b.assemble(req, name, version, waves, ids)
}

// layRun puts a run's pairs into one day's session, in order. A tight run
// goes in as one block at a random place; a loose run's pairs go to distinct
// places in order, so other messages fall between them when the day has any.
// Nothing goes inside a tight run already laid there (cont marks the pairs
// that continue one), so a tight run's lines stay one stretch.
func (b *Builder) layRun(sess []pair, handles []string, byHandle map[string]pair, tight bool, cont map[string]bool) []pair {
	rp := make([]pair, len(handles))
	for k, h := range handles {
		p, ok := byHandle[h]
		if !ok {
			panic("run pair missing from its wave: " + h)
		}
		rp[k] = p
	}
	var places []int // a run pair may go before sess[i], or at the end
	for i := 0; i <= len(sess); i++ {
		if i == len(sess) || !cont[sess[i].handle] {
			places = append(places, i)
		}
	}
	out := make([]pair, 0, len(sess)+len(rp))
	if tight {
		at := places[b.Rng.Intn(len(places))]
		out = append(out, sess[:at]...)
		out = append(out, rp...)
		return append(out, sess[at:]...)
	}
	cuts := map[int]int{} // position in sess -> how many run pairs go before it
	if len(places) >= len(rp) {
		for _, c := range b.Rng.Perm(len(places))[:len(rp)] {
			cuts[places[c]]++
		}
	} else {
		for k := range rp {
			cuts[places[k%len(places)]]++
		}
	}
	next := 0
	for i := 0; i <= len(sess); i++ {
		for c := cuts[i]; c > 0; c-- {
			out = append(out, rp[next])
			next++
		}
		if i < len(sess) {
			out = append(out, sess[i])
		}
	}
	return out
}

// timeWords makes a message's time words agree with its own timestamp, so a
// reader checking dates never meets "this afternoon" at 09:56 or "late on
// Friday" written on a Friday morning. Only wording changes: which day an
// event happened on never depends on these phrases (runs and drop-offs say
// "today" and "yesterday", and sessions fall between 08:00 and 17:00).
func timeWords(s string, at time.Time) string {
	h, wd := at.Hour(), at.Weekday()
	r := []string{"Evening! Lots going on.", "Hi! Lots going on.", "got the next ", "got "}
	if h >= 12 {
		r = append(r, "Morning, quick brain dump.", "Afternoon, quick brain dump.")
	}
	if h < 12 {
		r = append(r, "this afternoon", "this morning")
	}
	if h < 13 {
		r = append(r, "After lunch ", "Earlier ")
	}
	if wd == time.Tuesday {
		r = append(r, "On Tuesday ", "Last Tuesday ")
	}
	if wd == time.Friday {
		r = append(r, "Late on Friday ", "Late last Friday ")
	}
	if wd == time.Saturday || wd == time.Sunday {
		r = append(r, "Over the weekend ", "Earlier this weekend ")
	}
	return strings.NewReplacer(r...).Replace(s)
}

// wdToken in a fact's text becomes the weekday of the message that carries it.
const wdToken = "{{WD}}"

// asOfToken marks an AsOf question: the placement fact handle follows the
// prefix. At assembly it becomes the weekday one or two days after the
// placement, chosen so that day falls before the trade.
const asOfToken = "{{ASOF:"

func (b *Builder) resolveAsOf(q string, at func(h string) time.Time) string {
	i := strings.Index(q, asOfToken)
	if i < 0 {
		return q
	}
	j := strings.Index(q[i:], "}}")
	ph := q[i+len(asOfToken) : i+j]
	p, sw := at(ph), at(b.asof[ph])
	day := func(t time.Time) time.Time { return time.Date(t.Year(), t.Month(), t.Day(), 0, 0, 0, 0, time.UTC) }
	d := 2
	if !day(p).AddDate(0, 0, d).Before(day(sw)) {
		d = 1
	}
	if !day(p).AddDate(0, 0, d).Before(day(sw)) {
		panic("AsOf: the trade is less than two days after the placement")
	}
	return q[:i] + day(p).AddDate(0, 0, d).Weekday().String() + q[i+j+2:]
}
