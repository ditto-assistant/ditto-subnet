package temporalpack

import (
	"fmt"
	"strings"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Derived-key families. A slot or room is filled by claim code, and nothing
// else in memory states that code: the code is only covered by a range
// ("the Ashby lot is LT-4821 through LT-4824, in the order it arrived"), so
// the link from the code to its item or owner is a count, not a lookup.

// lotStems are place names a lot can come from; lotKinds say how it came.
// A stem is used once per theme, so every lot has its own name.
var lotStems = []string{
	"Ashby", "Brindle", "Corran", "Dovetail", "Elstow", "Farrowby", "Gorsefield", "Hallam", "Ivybridge", "Juniper Lane",
	"Kettering", "Lowther", "Marchmont", "Netherby", "Orchard Row", "Pellow", "Quarry Hill", "Rendle", "Saltash", "Thornbury",
	"Upcott", "Vellacott", "Wexcombe", "Yarrow", "Zennor", "Abbotsford", "Bramwell", "Calder", "Dunmore", "Embleton",
	"Fairlight", "Glenrock", "Harrowgate", "Inchmore", "Jesmond", "Kilbride", "Lindale", "Moorcroft", "Northam", "Oakhurst",
	"Penhallow", "Quantock", "Rosebank", "Stanegate", "Trelawne", "Underhill", "Westerdale", "Yealand", "Ashcombe", "Brackenridge",
	"Coldharbour", "Dunsford", "Elmstead", "Foxholes", "Greystoke", "Hartland", "Ingleby", "Kelsall", "Lanark", "Merriott",
	"Alderley", "Barnsdale", "Carrbridge", "Denholme", "Eskdale", "Fenstanton", "Glaisdale", "Heddon", "Ilkley Moor", "Kirkstall",
	"Langdale", "Mallerstang", "Nantwich", "Ottery", "Penrith Road", "Ravensworth", "Skelwith", "Tebay", "Ulverscroft", "Wansford",
	"Amberley", "Bosworth", "Chiltern", "Deepdale", "Exmoor Lane", "Fowey", "Grasmere", "Haworth", "Ickworth", "Kirkby",
	"Lydford", "Middleham", "Nidderdale", "Ormesby", "Pickering", "Richmond Hill", "Sedbergh", "Tintagel", "Uffington", "Whitby Road",
	"Arncliffe", "Blakeney", "Cartmel", "Dentdale", "Egremont", "Fylingdales", "Goathland", "Hawes", "Ingleton", "Keld",
	"Lealholm", "Muker", "Newbiggin", "Osmotherley", "Patterdale", "Reeth", "Swaledale", "Thwaite", "Ulpha", "Wasdale",
}

var lotKinds = []string{"estate", "donation", "auction", "bequest", "clearance", "fete", "sale", "raffle", "legacy", "flea market"}

// lotName draws a lot name whose stem no other lot of the theme uses and
// whose full name no other lot in the pack uses.
func (b *Builder) lotName(t *Theme) string {
	name, ok := b.freeLotName(t)
	if !ok {
		panic("lot names exhausted")
	}
	return name
}

// freeLotName is lotName that reports exhaustion instead of panicking.
func (b *Builder) freeLotName(t *Theme) (string, bool) {
	for _, i := range b.Rng.Perm(len(lotStems)) {
		if b.used["stem:"+strings.ToLower(t.Key+":"+lotStems[i])] {
			continue
		}
		for _, k := range b.Rng.Perm(len(lotKinds)) {
			name := lotStems[i] + " " + lotKinds[k]
			if b.Claim("lot:" + name) {
				b.Claim("stem:" + t.Key + ":" + lotStems[i])
				return name, true
			}
		}
	}
	return "", false
}

var ordinals = []string{"first", "second", "third", "fourth", "fifth", "sixth"}

// lot is one numbered run of items.
type lot struct {
	arrive string // fact handle of the arrival list (DatedRuns)
	name   string
	items  []string
	start  int // first code number
	theme  *Theme
	form   int // 0: written by both ends; 1: by its first code and count; 2: by its last code and count
	m      int // under PrefixSafe, the index of the first code past the hundred the run straddles
}

func (l lot) code(k int) string { return fmt.Sprintf("%s-%d", l.theme.Prefix, l.start+k) }

// pick chooses the position whose code the case uses: never the first or the
// last (only those are ever written out), and under PrefixSafe on the far
// side of the hundred from the end that is written, so no written code shares
// even two leading digits with it.
func (l lot) pick(b *Builder) int { return pickIn(b, len(l.items), l.form, l.m) }

func pickIn(b *Builder, n, form, m int) int {
	switch {
	case m > 0 && form == 1 && m <= n-2:
		return m + b.Rng.Intn(n-1-m)
	case m > 0 && form == 2 && m >= 2:
		return 1 + b.Rng.Intn(m-1)
	}
	return interior(b, n)
}

// claimRun reserves n consecutive free codes with one free number on each
// side. With straddle (and PrefixSafe), the run crosses a hundred: codes
// 0..m-1 sit below it and m..n-1 above. It returns the start, the form the
// range is written in, and m (0 when the run does not straddle).
func (b *Builder) claimRun(t *Theme, n int, straddle bool) (int, int, int) {
	free := func(start int) bool {
		if start < 1000 || start+n > 9999 {
			return false
		}
		for k := -1; k <= n; k++ {
			if b.used[strings.ToLower(fmt.Sprintf("code:%s-%d", t.Prefix, start+k))] {
				return false
			}
		}
		return true
	}
	claim := func(start int) {
		for k := 0; k < n; k++ {
			b.Claim(fmt.Sprintf("code:%s-%d", t.Prefix, start+k))
		}
	}
	form := 0
	if b.Cfg.PrefixSafe {
		form = 1 + b.Deck.Deal("range.form", 2)
		if straddle && n >= 4 {
			for try := 0; try < 400; try++ {
				m := 2 + b.Rng.Intn(n-3)
				start := (11+b.Rng.Intn(88))*100 - m
				if free(start) {
					claim(start)
					return start, form, m
				}
			}
		}
	}
	for {
		start := 1000 + b.Rng.Intn(8990)
		if free(start) {
			claim(start)
			return start, form, 0
		}
	}
}

// newLot claims a source name, n items and n consecutive free codes.
func (b *Builder) newLot(t *Theme, n int) lot { return b.newLotS(t, n, false) }

func (b *Builder) newLotS(t *Theme, n int, straddle bool) lot {
	name := b.lotName(t)
	items := b.Pick(t.ItemPool(), n)
	start, form, m := b.claimRun(t, n, straddle)
	return lot{name: name, items: items, start: start, theme: t, form: form, m: m}
}

// orderLine states the lot's arrival order with ordinals.
func (b *Builder) orderLine(l lot) string {
	t := l.theme
	var parts []string
	for k, it := range l.items {
		if b.Cfg.DirectTags {
			// Each item carries its own code, said aloud: a reader maps it at
			// once, a digit search ("MC-2098", "2098") never lands here.
			it += " on " + t.Prefix + " " + spokenNumber(l.start+k)
		}
		switch {
		case b.Cfg.Ordinals && k == len(l.items)-1:
			parts = append(parts, "and "+ordinals[k]+" the "+it)
		case b.Cfg.Ordinals:
			parts = append(parts, ordinals[k]+" the "+it)
		case k == 0:
			parts = append(parts, "first the "+it)
		case k == len(l.items)-1:
			parts = append(parts, "and last the "+it)
		default:
			parts = append(parts, "then the "+it)
		}
	}
	seq := strings.Join(parts, ", ")
	v := []string{
		"The {lot} {items} came in today, in this order: {seq}.",
		"Unpacked the {lot} {items}, which arrived in this order: {seq}.",
		"For the record, the {lot} {items} arrived {seq}.",
		"The {lot} lot turned up this morning: {seq}.",
	}
	if b.Cfg.DatedRuns {
		// Every arrival says it is a lot, and of which items, so "yesterday's
		// lot of boats" can only mean one record.
		v = []string{
			"The {lot} lot of {items} came in today, in this order: {seq}.",
			"Unpacked the {lot} lot of {items}, which arrived in this order: {seq}.",
			"For the record, the {lot} lot of {items} arrived today, {seq}.",
			"The {lot} lot of {items} turned up this morning: {seq}.",
		}
		return fill(b.Deck.Pick("lot.order.dated", v), "{lot}", l.name, "{items}", t.Items, "{seq}", seq)
	}
	return fill(b.Deck.Pick("lot.order", v), "{lot}", l.name, "{items}", t.Items, "{seq}", seq)
}

// rangeLine states which codes the lot got.
func (b *Builder) rangeLine(l lot) string {
	t := l.theme
	if l.form > 0 && b.Cfg.DatedRuns {
		v := []string{
			"Tagged {poss} lot of {items}: {n} {tags} in a row starting at {a}, one each in arrival order.",
			"The lot of {items} that came in {adv} got the next {n} {tags} in a row, starting from {a}, in the order they arrived.",
			"{Poss} lot of {items} was tagged in arrival order, {n} {tags} in a row from {a} upward.",
		}
		key := "lot.range.start.dated"
		if l.form == 2 {
			v = []string{
				"Tagged {poss} lot of {items}: {n} {tags} in a row up to and including {z}, in arrival order.",
				"The lot of {items} that came in {adv} took {n} consecutive {tags} ending at {z}, numbered in the order they came in.",
				"In arrival order, {poss} lot of {items} got {n} {tags} in a row, the last one {z}.",
			}
			key = "lot.range.end.dated"
		}
		poss, adv := whenWords(b.Cfg.Link, l.arrive)
		return fill(b.Deck.Pick(key, v), "{n}", numWord(len(l.items)), "{items}", t.Items, "{tags}", t.Tags,
			"{a}", b.runEnd(t, l.start), "{z}", b.runEnd(t, l.start+len(l.items)-1),
			"{poss}", poss, "{Poss}", capFirst(poss), "{adv}", adv)
	}
	if l.form > 0 {
		v := []string{
			"The {lot} lot took {n} {tags} in a row starting at {a}, one each in arrival order.",
			"Starting from {a}, the {lot} {items} got the next {n} {tags} in a row, in the order they arrived.",
			"The {lot} {items} were tagged in arrival order, {n} {tags} in a row from {a} upward.",
		}
		key := "lot.range.start"
		if l.form == 2 {
			v = []string{
				"The {lot} {items} used the {n} {tags} in a row up to and including {z}, in arrival order.",
				"The {lot} lot took {n} consecutive {tags} ending at {z}, numbered in the order they came in.",
				"In arrival order, the {lot} {items} got {n} {tags} in a row, the last one {z}.",
			}
			key = "lot.range.end"
		}
		return fill(b.Deck.Pick(key, v), "{n}", numWord(len(l.items)), "{lot}", l.name, "{items}", t.Items, "{tags}", t.Tags,
			"{a}", b.runEnd(t, l.start), "{z}", b.runEnd(t, l.start+len(l.items)-1))
	}
	v := []string{
		"The {lot} {items} are on {tags} {a} through {z}, numbered in the order they arrived.",
		"We put the {lot} lot on {tags} {a} to {z}, one each in arrival order.",
		"{Tags} {a} through {z} went to the {lot} {items}, in the order they came in.",
		"The {lot} lot got consecutive {tags}, {a} to {z}, in arrival order.",
	}
	if b.Cfg.RangeForms >= 2 {
		v = append(v,
			"The {lot} lot took {n} {tags} in a row starting at {a}, one each in arrival order.",
			"Starting from {a}, the {lot} {items} got the next {n} {tags} in a row, in the order they arrived.",
		)
	}
	if b.Cfg.RangeForms >= 3 {
		v = append(v,
			"The {lot} {items} used the {n} {tags} in a row up to and including {z}, in arrival order.",
		)
	}
	return fill(b.Deck.Pick(fmt.Sprintf("lot.range%d", len(v)), v), "{n}", numWord(len(l.items)), "{lot}", l.name, "{items}", t.Items, "{tags}", t.Tags,
		"{Tags}", capFirst(t.Tags), "{a}", l.code(0), "{z}", l.code(len(l.items)-1))
}

// LotPair: a numbered slot holds two codes, each covered only by a lot's
// range; each lot's arrival order is a separate message. Optionally (Swap)
// the slot first held a different code, traded out later by code alone, and
// the traded-out item is declared. Neighbours in each lot are declared too: a
// count that is off by one names one of them.
func LotPair(b *Builder, t *Theme, cfg *Config, i int) *Draft { return lotCase(b, t, cfg, i, false) }

// Borrow is LotPair with a person in place of the slot: the question asks
// which two items someone has out on loan, the loan line names two codes, and
// the trade is between two borrowers, by code alone.
func Borrow(b *Builder, t *Theme, cfg *Config, i int) *Draft { return lotCase(b, t, cfg, i, true) }

func lotCase(b *Builder, t *Theme, cfg *Config, i int, person bool) *Draft {
	site := t.Sites[b.Rng.Intn(len(t.Sites))]
	var holder, other string
	if person {
		site = ""
		ps := b.Pick(people, 2)
		holder, other = ps[0], ps[1]
	} else {
		holder, other = b.SlotAt(t, site), b.SlotAt(t, site)
	}
	la, lb := b.newLotS(t, 4+b.Rng.Intn(2), true), b.newLotS(t, 4+b.Rng.Intn(2), true)
	ka, kb := la.pick(b), lb.pick(b)
	var ev []string
	say := func(w int, text string) string { return b.Fact(t, w, i, text) }
	sayPlace := func(w int, text string) string {
		if !cfg.RunHint {
			return say(w, text)
		}
		return b.FactHint(t, w, i, text, "lot", b.runHint(t, false))
	}
	// Lots arrive in waves 0-1, codes are placed in waves 2-3, the trade
	// happens in waves 4-5.
	lotLines := func(l lot) (string, string) {
		if !cfg.DatedRuns {
			return say(b.Rng.Intn(2), b.orderLine(l)), say(b.Rng.Intn(2), b.rangeLine(l))
		}
		w := b.Rng.Intn(2)
		o := say(w, b.orderLine(l))
		l.arrive = o
		r := say(w, b.rangeLine(l))
		b.PinLink(t, o, r, cfg.Link)
		return o, r
	}
	oa, ra := lotLines(la)
	ob, rb := lotLines(lb)
	ev = append(ev, oa, ra, ob, rb)
	declared := neighbours(la, ka)
	declared = append(declared, neighbours(lb, kb)...)
	place := func(h, c1, c2 string) string {
		v := []string{
			"{H} has {tags} {a} and {b} in it now.",
			"Put {tags} {a} and {b} into {h}.",
			"{H} is down as holding {a} and {b}.",
			"Filled {h} with {a} and {b} this afternoon.",
		}
		key := "lot.place"
		if person {
			v = []string{
				"{H} took home {tags} {a} and {b}.",
				"{H} has {a} and {b} out on loan.",
				"Lent {h} {tags} {a} and {b} today.",
				"{H} signed out {a} and {b}.",
			}
			key = "borrow.place"
		}
		return fill(b.Deck.Pick(key, v), "{H}", capFirst(h), "{h}", h, "{tags}", t.Tags, "{a}", c1, "{b}", c2)
	}
	gold := []string{la.items[ka], lb.items[kb]}
	codesSeen := []lot{la, lb}
	var asOf bool
	var placed, swapped string
	if cfg.Swap {
		// The holder first had la[ka] and a stale code from a third lot; the
		// stale code later trades places with lb[kb], which the other holder had.
		lc := b.newLot(t, 4)
		kc := lc.pick(b)
		codesSeen = append(codesSeen, lc)
		oc, rc := lotLines(lc)
		asOf = cfg.AsOf > 0 && !person && b.Deck.Deal("lot.asof", cfg.AsOf) == 0
		pw := 2 + b.Rng.Intn(2)
		placeText := place(holder, la.code(ka), lc.code(kc))
		if asOf {
			placeText = fill(b.Deck.Pick("lot.place.wd", []string{
				"On {wd} I put {tags} {a} and {b} into {h}.",
				"{Wd}'s job: filled {h} with {tags} {a} and {b}.",
				"It's {wd}, and {h} now has {tags} {a} and {b} in it.",
			}), "{wd}", wdToken, "{Wd}", wdToken, "{tags}", t.Tags, "{a}", la.code(ka), "{b}", lc.code(kc), "{h}", holder)
		}
		placed = sayPlace(pw, placeText)
		ev = append(ev, placed)
		if asOf {
			// Asked as of a day before the trade: the gold is the pre-trade
			// pair, whose lots are lc and la; lb's lines are not evidence.
			ev = []string{oa, ra, oc, rc, placed}
		}
		sayPlace(2+b.Rng.Intn(2), place(other, lb.code(kb), b.Code(t)))
		sw := []string{
			"{x} and {y} swapped places today, each went where the other had been.",
			"{Staff} traded {x} and {y} between their {slots}, so each now sits where the other was.",
			"Small change: {y} and {x} have swapped {slots} with each other.",
			"We switched {x} with {y} this afternoon, each one moved into the other's spot.",
		}
		key := "lot.swap"
		if person {
			sw = []string{
				"{x} and {y} swapped borrowers today, each went to whoever had the other.",
				"Two loans traded over: {x} and {y} changed hands, each borrower took the other one.",
				"Small change: {y} and {x} have swapped borrowers with each other.",
				"We switched {x} with {y} between their borrowers this afternoon.",
			}
			key = "borrow.swap"
		}
		if cfg.SwapSays {
			// Both slots are at one site: name it once, then the slots alone.
			sw = []string{
				"Swapped two {tags} at {site} today: {x} moved from {hs} to {os}, and {y} moved from {os} to {hs}.",
				"{Staff} switched {x} and {y} at {site}, so {y} is in {hs} now and {x} is in {os}.",
				"Small change at {site}: {x} and {y} swapped places, {y} went into {hs} and {x} went into {os}.",
				"We swapped {y} and {x} at {site} this afternoon: {y} came from {os} into {hs}, and {x} went from {hs} to {os}.",
			}
			key = "lot.swaps"
			if person {
				sw = []string{
					"{H} and {o} swapped loans today: {h} has {y} now and {o} has {x}.",
					"Two loans swapped over: {h} handed {x} to {o} and took {y} from {o} in its place.",
					"Small change: {x} and {y} swapped borrowers, so {y} is with {h} now and {x} is with {o}.",
					"We switched {y} and {x} this afternoon: {y} went from {o} to {h}, and {x} went from {h} to {o}.",
				}
				key = "borrow.swaps"
			}
		}
		swapped = say(4+b.Rng.Intn(2), fill(b.Deck.Pick(key, sw), "{x}", lc.code(kc), "{y}", lb.code(kb),
			"{Staff}", capFirst(t.Staff), "{slots}", t.Slots, "{tags}", t.Tags,
			"{H}", capFirst(holder), "{h}", holder, "{o}", other,
			"{site}", site, "{hs}", strings.SplitN(holder, " at ", 2)[0], "{os}", strings.SplitN(other, " at ", 2)[0]))
		ev = append(ev, swapped)
		declared = append([]string{lc.items[kc]}, declared...)
		if asOf {
			// Before the trade the slot held la[ka] and lc[kc]; the item the
			// trade brought in is the declared stale-in-reverse answer.
			gold = []string{la.items[ka], lc.items[kc]}
			declared = append([]string{lb.items[kb]}, neighbours(la, ka)...)
			declared = append(declared, neighbours(lc, kc)...)
			if b.asof == nil {
				b.asof = map[string]string{}
			}
			b.asof[placed] = swapped
		}
	} else {
		ev = append(ev, sayPlace(2+b.Rng.Intn(4), place(holder, la.code(ka), lb.code(kb))))
	}
	for k := 0; k < cfg.Mentions; k++ {
		if person {
			b.MentionPerson(t, b.Rng.Intn(Waves), i, holder)
		} else {
			b.Mention(t, b.Rng.Intn(Waves), i, holder)
		}
	}
	for k := 0; k < cfg.DecoyLots; k++ {
		ld := b.newLot(t, 4+b.Rng.Intn(2))
		codesSeen = append(codesSeen, ld)
		lotLines(ld)
	}
	var pool []string
	for _, l := range codesSeen {
		for k := range l.items {
			pool = append(pool, l.code(k))
		}
	}
	b.codeNoise(t, i, cfg.CodeNoise, pool)
	qv := []string{
		"Which two {items} are in {h} now?",
		"What are the two {items} currently kept in {h}?",
		"Name the two {items} sitting in {h} at the moment.",
	}
	key := "lot.q"
	if person {
		qv = []string{
			"Which two {items} does {h} have out on loan now?",
			"What are the two {items} {h} is borrowing at the moment?",
			"Name the two {items} {h} currently has on loan.",
		}
		key = "borrow.q"
	}
	if cfg.AskNames {
		qv = []string{
			"Which two {items} are in {h} now? Name each {item} itself, not its number or the lot it came from.",
			"What are the two {items} currently kept in {h}? I want each {item} itself, not its number or its lot.",
			"Name the two {items} sitting in {h} at the moment: the {items} themselves, not their numbers or lots.",
		}
		key = "lot.qn"
		if person {
			qv = []string{
				"Which two {items} does {h} have out on loan now? Name each {item} itself, not its number or the lot it came from.",
				"What are the two {items} {h} is borrowing at the moment? I want each {item} itself, not its number or its lot.",
				"Name the two {items} {h} currently has on loan: the {items} themselves, not their numbers or lots.",
			}
			key = "borrow.qn"
		}
	}
	if asOf {
		qv = []string{
			"Which two {items} were in {h} on the {when} after it was filled? Name each {item} itself, not its number or the lot it came from.",
			"What were the two {items} kept in {h} on the {when} after it was filled? I want each {item} itself, not its number or its lot.",
			"Name the two {items} that sat in {h} on the {when} after it was filled: the {items} themselves, not their numbers or lots.",
		}
		key = "lot.q.asof"
	}
	question := fill(b.Deck.Pick(key, qv), "{items}", t.Items, "{item}", t.Item, "{h}", holder, "{tags}", t.Tags, "{tag}", t.Tag,
		"{when}", asOfToken+placed+"}}")
	if cfg.BareReply {
		question += " " + reply
	}
	return &Draft{
		Theme: t, Kind: "item", Site: site, Golds: gold,
		Case: listCase(question, gold, declared, ev),
	}
}

// reply closes a question when cfg.BareReply is set so models do not recite
// declared distractors while explaining their reasoning.
const reply = "Reply with only the two names, nothing else."

// runHint says how codes work, next to a placement: each lot (or owner)
// has one unbroken run, so a code's number tells its lot (or owner).
func (b *Builder) runHint(t *Theme, owners bool) string {
	v := []string{
		"{Tags} go out in numbered runs, one run per lot, so the number says which lot an item came from.",
		"As always, each lot got one unbroken run of {tags}, so the number tells you the lot.",
		"Each lot is tagged as one run of {tags}, in arrival order.",
		"Every lot has its own run of {tags}, one per item in arrival order.",
	}
	key := "hint.lot"
	if owners {
		v = []string{
			"Each person's {items} were tagged as one run, so the number tells you whose it is.",
			"As always, every owner's things got one unbroken run of {tags}.",
			"Everyone's {items} are on one run of {tags}, so the number tells you the owner.",
			"Each owner has their own run of {tags}, one per item.",
		}
		key = "hint.owner"
	}
	return fill(b.Deck.Pick(key, v), "{Tags}", capFirst(t.Tags), "{tags}", t.Tags, "{items}", t.Items)
}

// codeNoise seeds n harmless lines that name codes (a fresh label, a clean),
// so a search for a code also returns lines that say nothing about where the
// code is or whose it is.
func (b *Builder) codeNoise(t *Theme, owner, n int, pool []string) {
	v := []string{
		"{who} printed a fresh label for {c}.",
		"{who} gave {c} a wipe down, it was dusty.",
		"{who} asked about {c} but didn't leave a name.",
		"{c} came back from a quick check, all fine.",
		"{who} noted a small scuff on {c}.",
		"the sticker on {c} started peeling at the corner.",
		"{who} took a photo of {c} for the catalogue.",
		"{who} booked {c} in for its yearly once-over.",
	}
	key := "noise"
	if b.Cfg.IssuedNoise {
		v = v[:len(v)-1] // "yearly once-over" implies a code in use long before it was issued
		key = "noise.issued"
	}
	for k := 0; k < n && len(pool) > 0; k++ {
		c := pool[b.Rng.Intn(len(pool))]
		who := staffNames[b.Rng.Intn(len(staffNames))]
		s := fill(b.Deck.Pick(key, v), "{c}", c, "{who}", who)
		when := chatWhen[b.Rng.Intn(len(chatWhen))]
		w := b.Rng.Intn(Waves)
		if b.Cfg.IssuedNoise {
			// Every pooled code is issued in wave 0 or 1 (lot and owner run lines),
			// so a later wave never mentions a code before it exists.
			w = 2 + b.Rng.Intn(Waves-2)
		}
		b.Fact(t, w, owner, capFirst(when)+" "+s)
	}
}

// interior picks a position that is neither the first nor the last of a run
// of n, so its code is never written out anywhere: only the run's ends are.
func interior(b *Builder, n int) int { return 1 + b.Rng.Intn(n-2) }

// neighbours returns the items next to position k in a lot.
func neighbours(l lot, k int) []string {
	var out []string
	if k > 0 {
		out = append(out, l.items[k-1])
	}
	if k+1 < len(l.items) {
		out = append(out, l.items[k+1])
	}
	return out
}

// owner is one person's numbered run of items.
type owner struct {
	name  string
	n     int
	start int
	theme *Theme
	form  int
	m     int
}

func (o owner) code(k int) string { return fmt.Sprintf("%s-%d", o.theme.Prefix, o.start+k) }

func (o owner) pick(b *Builder) int { return pickIn(b, o.n, o.form, o.m) }

func (b *Builder) newOwner(t *Theme) owner { return b.newOwnerS(t, false) }

func (b *Builder) newOwnerS(t *Theme, straddle bool) owner {
	name := b.Pick(people, 1)[0]
	n := 3 + b.Rng.Intn(3)
	if b.Cfg.PrefixSafe {
		n = 4 + b.Rng.Intn(2)
	}
	start, form, m := b.claimRun(t, n, straddle)
	return owner{name: name, n: n, start: start, theme: t, form: form, m: m}
}

func (b *Builder) ownerLine(o owner) string {
	t := o.theme
	if o.form > 0 {
		v := []string{
			"{who} left {n} {items}, on the {n} {tags} in a row starting at {a}.",
			"{who}'s {n} {items} went on consecutive {tags} beginning with {a}.",
			"Booked {who}'s {n} {items} in on {n} {tags} in a row from {a} upward.",
		}
		key := "owner.range.start"
		if o.form == 2 {
			v = []string{
				"{who} has {n} {items} with us, on the {n} {tags} in a row ending at {z}.",
				"{who} brought in {n} {items} today, booked on consecutive {tags} up to {z}.",
				"The {n} {tags} in a row up to and including {z} are {who}'s.",
			}
			key = "owner.range.end"
		}
		return fill(b.noDropToday(b.Deck.Pick(key, v)), "{who}", o.name, "{n}", numWord(o.n), "{items}", t.Items, "{tags}", t.Tags,
			"{a}", b.runEnd(t, o.start), "{z}", b.runEnd(t, o.start+o.n-1))
	}
	v := []string{
		"{who} brought in {n} {items} today, booked as {a} through {z}.",
		"{who} left {n} {items} with us, on {tags} {a} to {z}.",
		"{Tags} {a} through {z} are {who}'s, {n} {items} in all.",
		"Booked {who}'s {n} {items} in as {a} to {z}.",
	}
	if b.Cfg.RangeForms >= 2 {
		v = append(v,
			"{who} left {n} {items}, on the {n} {tags} in a row starting at {a}.",
			"{who}'s {n} {items} went on consecutive {tags} beginning with {a}.",
		)
	}
	if b.Cfg.RangeForms >= 3 {
		v = append(v, "{who} has {n} {items} with us, on the {n} {tags} in a row ending at {z}.")
	}
	return fill(b.noDropToday(b.Deck.Pick(fmt.Sprintf("owner.range%d", len(v)), v)), "{who}", o.name, "{n}", numWord(o.n), "{items}", t.Items,
		"{tags}", t.Tags, "{Tags}", capFirst(t.Tags), "{a}", o.code(0), "{z}", o.code(o.n-1))
}

// noDropToday rewords a named owner line that reads as a drop-off today when
// owner run lines link by the same day (Link 3): "today's drop-off of five
// pans" must have exactly one drop-off of pans on its day to point at.
func (b *Builder) noDropToday(tpl string) string {
	if !b.Cfg.DatedOwners || b.ownerLink() != 3 {
		return tpl
	}
	return strings.ReplaceAll(tpl, "{who} brought in {n} {items} today, booked", "{who}'s {n} {items} are booked")
}

// pickRoom draws a named room no case has used. Under RoomStems it also
// skips any room whose first word another room of the theme already has.
func (b *Builder) pickRoom(t *Theme) string {
	if !b.Cfg.RoomStems {
		return b.Pick(t.RoomPool(), 1)[0]
	}
	pool := t.RoomPool()
	for _, i := range b.Rng.Perm(len(pool)) {
		stem := "roomstem:" + t.Key + ":" + strings.SplitN(pool[i], " ", 2)[0]
		if b.used[strings.ToLower(stem)] {
			continue
		}
		if b.Claim(pool[i]) {
			b.Claim(stem)
			return pool[i]
		}
	}
	panic("room names exhausted")
}

// datedOwner says an owner's run as two records pinned to consecutive days in
// wave w: on the first day the owner drops items off ("Waldo dropped off five
// props today"), and on the next the run line names no owner, only
// "yesterday's drop-off". It returns the two fact handles.
func (b *Builder) datedOwner(t *Theme, o owner, w, own int) (string, string) {
	d := b.Fact(t, w, own, b.dropLine(o))
	r := b.Fact(t, w, own, b.dropRunLine(o, d))
	b.PinLink(t, d, r, b.ownerLink())
	return d, r
}

// ownerLink is the Link owner run lines use.
func (b *Builder) ownerLink() int {
	if b.Cfg.OwnerLink > 0 {
		return b.Cfg.OwnerLink
	}
	return b.Cfg.Link
}

func (b *Builder) dropLine(o owner) string {
	v := []string{
		"{who} dropped off {n} {items} today.",
		"{who} brought in {n} {items} today.",
		"Took in {n} {items} from {who} today.",
		"{who} left {n} {items} with us this morning.",
	}
	return fill(b.Deck.Pick("owner.drop", v), "{who}", o.name, "{n}", numWord(o.n), "{items}", o.theme.Items)
}

func (b *Builder) dropRunLine(o owner, drop string) string {
	t := o.theme
	v := []string{
		"Booked {poss} drop-off of {n} {items} in on {n} {tags} in a row starting at {a}.",
		"The {n} {items} dropped off {adv} went on consecutive {tags} beginning with {a}.",
		"{Poss} drop-off of {items} took {n} {tags} in a row from {a} upward.",
	}
	key := "owner.drop.start"
	if o.form == 2 {
		v = []string{
			"{Poss} drop-off of {n} {items} is on the {n} {tags} in a row ending at {z}.",
			"Booked the {n} {items} dropped off {adv} on consecutive {tags} up to {z}.",
			"The {n} {tags} in a row up to and including {z} went to {poss} drop-off of {items}.",
		}
		key = "owner.drop.end"
	}
	poss, adv := whenWords(b.ownerLink(), drop)
	return fill(b.Deck.Pick(key, v), "{n}", numWord(o.n), "{items}", t.Items, "{tags}", t.Tags,
		"{a}", b.runEnd(t, o.start), "{z}", b.runEnd(t, o.start+o.n-1),
		"{poss}", poss, "{Poss}", capFirst(poss), "{adv}", adv)
}

// runEnd writes the code a run line names. With cfg.SpokenRuns it is spoken
// aloud ("MC nineteen ninety-seven" for MC-1997, "MC twenty oh-five" for
// MC-2005, "MC twenty-eight hundred" for MC-2800, "MC two thousand" for
// MC-2000) so no digits remain for literal prefix or neighbour searches.
func (b *Builder) runEnd(t *Theme, n int) string {
	if !b.Cfg.SpokenRuns {
		return fmt.Sprintf("%s-%d", t.Prefix, n)
	}
	return t.Prefix + " " + spokenNumber(n)
}

var (
	unitWords = []string{"zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
		"ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"}
	tensWords = []string{"", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"}
)

// under100 says 1..99 in words ("ninety-seven").
func under100(n int) string {
	if n < 20 {
		return unitWords[n]
	}
	if n%10 == 0 {
		return tensWords[n/10]
	}
	return tensWords[n/10] + "-" + unitWords[n%10]
}

// spokenNumber says a four-digit code number in pairs, as one reads a year.
func spokenNumber(n int) string {
	hi, lo := n/100, n%100
	switch {
	case lo == 0 && hi%10 == 0:
		return unitWords[hi/10] + " thousand"
	case lo == 0:
		return under100(hi) + " hundred"
	case lo < 10:
		return under100(hi) + " oh-" + unitWords[lo]
	}
	return under100(hi) + " " + under100(lo)
}

func numWord(n int) string {
	return []string{"zero", "one", "two", "three", "four", "five", "six"}[n]
}

// OwnerPair: a named room holds two codes, each covered only by a person's
// booked range; the question asks whose items are there. Optionally (Swap)
// the room first held a third person's code, traded out later by code alone,
// and that person is declared. People whose ranges sit right next to a gold
// range are declared too.
func OwnerPair(b *Builder, t *Theme, cfg *Config, i int) *Draft {
	room := b.pickRoom(t)
	oa, ob := b.newOwnerS(t, true), b.newOwnerS(t, true)
	ka, kb := oa.pick(b), ob.pick(b)
	say := func(w int, text string) string { return b.Fact(t, w, i, text) }
	sayPlace := func(w int, text string) string {
		if !cfg.RunHint {
			return say(w, text)
		}
		return b.FactHint(t, w, i, text, "owner", b.runHint(t, true))
	}
	var ev []string
	if cfg.DatedOwners {
		for _, o := range []owner{oa, ob} {
			d, r := b.datedOwner(t, o, b.Rng.Intn(2), i)
			ev = append(ev, d, r)
		}
	} else {
		ev = append(ev, say(b.Rng.Intn(2), b.ownerLine(oa)), say(b.Rng.Intn(2), b.ownerLine(ob)))
	}
	var declared []string
	// Range neighbours: someone booked just before or after a gold range.
	for _, o := range []owner{oa, ob} {
		nb := owner{name: b.Pick(people, 1)[0], n: 3, start: o.start + o.n + 1, theme: t}
		if b.Rng.Intn(2) == 0 && o.start-4 > 1000 {
			nb.start = o.start - 4
		}
		if b.Claim(fmt.Sprintf("code:%s-%d", t.Prefix, nb.start)) && b.Claim(fmt.Sprintf("code:%s-%d", t.Prefix, nb.start+1)) && b.Claim(fmt.Sprintf("code:%s-%d", t.Prefix, nb.start+2)) {
			say(b.Rng.Intn(2), b.ownerLine(nb))
			declared = append(declared, nb.name)
		}
	}
	place := func(r, c1, c2 string) string {
		v := []string{
			"The {room} has {a} and {b} in it now.",
			"{Staff} put {a} and {b} in the {room}.",
			"The {room} is holding {a} and {b}.",
			"{a} and {b} are the two in the {room}.",
		}
		return fill(b.Deck.Pick("owner.place", v), "{room}", r, "{a}", c1, "{b}", c2, "{Staff}", capFirst(t.Staff))
	}
	if cfg.Swap {
		oc := b.newOwner(t)
		kc := oc.pick(b)
		other := b.pickRoom(t)
		if cfg.DatedOwners {
			b.datedOwner(t, oc, b.Rng.Intn(2), i)
		} else {
			say(b.Rng.Intn(2), b.ownerLine(oc))
		}
		ev = append(ev, sayPlace(2+b.Rng.Intn(2), place(room, oa.code(ka), oc.code(kc))))
		sayPlace(2+b.Rng.Intn(2), place(other, ob.code(kb), b.Code(t)))
		sw := []string{
			"{x} and {y} swapped {rooms} today, each went where the other had been.",
			"{Staff} traded {x} and {y} between their {rooms}, so each now sits where the other was.",
			"Small change: {y} and {x} have swapped {rooms} with each other.",
			"We switched {x} with {y} this afternoon, each one moved into the other's {room}.",
		}
		key := "owner.swap"
		if cfg.SwapSays {
			sw = []string{
				"Swapped two {tags} today: {x} moved from the {r} to the {o}, and {y} moved from the {o} to the {r}.",
				"{Staff} switched {x} and {y}, so {y} is in the {r} now and {x} is in the {o}.",
				"Small change: {x} and {y} swapped {rooms}, {y} went into the {r} and {x} went into the {o}.",
				"We swapped {y} and {x} this afternoon: {y} came from the {o} into the {r}, and {x} went from the {r} to the {o}.",
			}
			key = "owner.swaps"
		}
		ev = append(ev, say(4+b.Rng.Intn(2), fill(b.Deck.Pick(key, sw), "{x}", oc.code(kc), "{y}", ob.code(kb),
			"{Staff}", capFirst(t.Staff), "{rooms}", t.RoomWord+"s", "{room}", t.RoomWord,
			"{tags}", t.Tags, "{r}", room, "{o}", other)))
		declared = append([]string{oc.name}, declared...)
	} else {
		ev = append(ev, sayPlace(2+b.Rng.Intn(4), place(room, oa.code(ka), ob.code(kb))))
	}
	for k := 0; k < cfg.Mentions; k++ {
		b.Mention(t, b.Rng.Intn(Waves), i, "the "+room)
	}
	var pool []string
	for _, o := range []owner{oa, ob} {
		for k := 0; k < o.n; k++ {
			pool = append(pool, o.code(k))
		}
	}
	for k := 0; k < cfg.DecoyLots; k++ {
		od := b.newOwner(t)
		if cfg.DatedOwners {
			b.datedOwner(t, od, b.Rng.Intn(2), i)
		} else {
			say(b.Rng.Intn(2), b.ownerLine(od))
		}
		for c := 0; c < od.n; c++ {
			pool = append(pool, od.code(c))
		}
	}
	b.codeNoise(t, i, cfg.CodeNoise, pool)
	qv := []string{
		"Whose {items} are in the {room} now? Name both owners.",
		"Which two people own the {items} sitting in the {room} now?",
		"The {room} has two {items} in it now. Whose are they?",
	}
	question := fill(b.Deck.Pick("owner.q", qv), "{items}", t.Items, "{room}", room)
	if cfg.BareReply {
		question += " " + reply
	}
	gold := []string{oa.name, ob.name}
	return &Draft{
		Theme: t, Kind: "person", Golds: gold,
		Case: listCase(question, gold, declared, ev),
	}
}

func listCase(question string, gold, declared, ev []string) challenge.Case {
	if len(declared) > challenge.MaxDistractors {
		declared = declared[:challenge.MaxDistractors]
	}
	return challenge.Case{
		MemoryCase: protocol.MemoryCase{
			QuestionType:      "multi-hop",
			Question:          question,
			ExpectedAnswer:    and2(gold[0], gold[1]),
			AnswerKind:        protocol.AnswerList,
			AnswerItems:       gold,
			DistractorAnswers: declared,
		},
		EvidencePairIDs: ev,
	}
}

// lookalikes seeds n pairs of lot and owner records that belong to no case,
// spread over the themes and waves, while the pack holds fewer than limit
// fact pairs. Each is written like a case's own record (a lot's arrival list
// and run line, or an owner's drop-off and run line, straddling a hundred).
func lookalikes(b *Builder, ths []*Theme, n, limit int, variants []Variant) {
	added := 0
	base := b.Cfg
	peopleOut, lotMiss := false, 0
	for k := 0; added < n && len(b.facts)+2 <= limit; k++ {
		if len(variants) > 0 {
			// Look-alikes take the variants in turn, so each form of case has
			// look-alike records written the same way.
			b.Cfg = variants[k%len(variants)].with(base)
		}
		t := ths[k%len(ths)]
		own := -1 - k
		w := b.Rng.Intn(Waves)
		// Two lots for every owner, in every theme.
		if (k/len(ths))%3 != 2 || peopleOut {
			if name, ok := b.freeLotName(t); ok {
				pool := t.ItemPool()
				size := 4 + b.Rng.Intn(2)
				var items []string
				for _, i := range b.Rng.Perm(len(pool)) {
					if len(items) == size {
						break
					}
					if !b.trail[pool[i]] {
						items = append(items, pool[i])
					}
				}
				start, form, m := b.claimRun(t, size, true)
				l := lot{name: name, items: items, start: start, theme: t, form: form, m: m}
				o := b.Fact(t, w, own, b.orderLine(l))
				l.arrive = o
				r := b.Fact(t, w, own, b.rangeLine(l))
				if b.Cfg.DatedRuns {
					b.PinLink(t, o, r, b.Cfg.Link)
				}
				added += 2
				lotMiss = 0
				continue
			}
			if peopleOut {
				if lotMiss++; lotMiss >= len(ths) {
					return
				}
				continue
			}
		}
		name, ok := b.freePick(people)
		if !ok {
			if b.Cfg.LookalikeFill && !peopleOut {
				peopleOut = true
				continue
			}
			return
		}
		size := 4 + b.Rng.Intn(2)
		start, form, m := b.claimRun(t, size, true)
		o := owner{name: name, n: size, start: start, theme: t, form: form, m: m}
		if b.Cfg.DatedOwners {
			b.datedOwner(t, o, w, own)
			added += 2
			continue
		}
		b.Fact(t, w, own, b.ownerLine(o))
		added++
	}
}

// freePick draws one value from pool that nothing earlier has used.
func (b *Builder) freePick(pool []string) (string, bool) {
	for _, i := range b.Rng.Perm(len(pool)) {
		if b.Claim(pool[i]) {
			return pool[i], true
		}
	}
	return "", false
}
