package temporalpack

import (
	"fmt"
	"strings"
)

// VanRun asks which of our things an event still has. Half the gold is stated
// with the event's name. The other half goes "on that van": a multi-message
// episode run of lines a few minutes apart, opened by the one line that names
// the event. The run's first line after the opener signs one more thing out to
// a regular, someone named in many everyday notes; it comes home via a later
// return note (blanket, code, item, event, kind, head-noun, or paraphrased
// kind depending on cfg.VanBack). That returned thing is the case's only
// declared competitor.
//
// A reader that finds only the lines naming the event lists half the gold
// (0.5). One that reads the run without reconciling the return note names the
// regular's returned thing (0). One that reads both the episode run and the
// return note lists exactly the gold (1).
func VanRun(b *Builder, t *Theme, cfg *Config, i int) *Draft {
	b.ensureRegulars(cfg)
	var reg string
	if cfg.VanLadder {
		g := cfg.VanGroup
		reg = b.regulars[vanPerGroup*g+b.Deck.Deal(fmt.Sprintf("van.reg%d", g), vanPerGroup)]
	} else {
		reg = b.regulars[b.Deck.Deal("van.reg", len(b.regulars))]
	}
	var event string
	if cfg.VanBack == 4 || cfg.VanBack == 6 {
		event = b.newEventFor(reg)
	} else {
		event = b.newEvent()
	}
	site := t.Sites[b.Rng.Intn(len(t.Sites))]
	var items []string
	if cfg.VanBack == 5 {
		items = b.pickVanNoun(t, reg)
	} else {
		items = b.Pick(t.ItemPool(), 3)
	}
	b.trailItems(items...) // never in a look-alike arrival list
	plain, van, decoy := items[0], items[1], items[2]
	say := func(w int, text string) string { return b.Fact(t, w, i, text) }

	ev := []string{say(b.Rng.Intn(4), b.vanPlain(event, plain))}
	w := b.Rng.Intn(3) // every run comes before every return note (waves 4-5)
	open := say(w, b.vanOpen(t, event, site))
	code := ""
	if cfg.VanBack == 1 {
		code = b.Code(t)
	}
	dec := say(w, b.vanDecoy(reg, decoy, code))
	it := say(w, b.vanItem(van))
	b.Run(cfg.VanTight, open, dec, it)

	back := ""
	if cfg.VanBack == 0 {
		back = b.regularBack(t, reg)
	} else {
		back = say(4+b.Rng.Intn(2), b.vanBack(cfg.VanBack, reg, decoy, code, event))
	}
	ev = append(ev, open, dec, it, back)
	if cfg.VanLadder {
		for k := b.vanMentions(cfg); k > 0; k-- {
			b.mentionRegular(t, reg)
		}
	} else {
		for _, r := range b.regulars {
			b.mentionRegular(t, r)
		}
	}

	qv := []string{
		"Two of our {items} are still away with the {E} now. Which two?",
		"Which two of our {items} does the {E} still have now?",
		"The {E} has two of our {items} now. Which are they?",
	}
	question := fill(b.Deck.Pick("van.q", qv), "{items}", t.Items, "{E}", event)
	if cfg.BareReply {
		question += " " + reply
	}
	gold := []string{plain, van}
	if b.Rng.Intn(2) == 0 {
		gold[0], gold[1] = gold[1], gold[0]
	}
	return &Draft{
		Theme: t, Kind: "item", Site: site, Golds: gold, Fixed: true,
		Case: listCase(question, gold, []string{decoy}, ev),
	}
}

// eventPlaces name where an event is held: one word each, in no other pool
// (lot stems, sites, people), so an event's name is found only in its own
// case's lines.
var eventPlaces = []string{
	"Kingsmead", "Coldwell", "Fernhill", "Lindley", "Pennywell", "Sandford", "Hatherley", "Stanwick", "Greyfriars", "Owlpen",
	"Ridgeway", "Tollgate", "Upwood", "Westerleigh", "Yarnton", "Alderholt", "Birchwood", "Carrow", "Eastfield", "Foxley",
	"Heathcote", "Ivydene", "Kelmscott", "Larkrise", "Mapledurham", "Northcote", "Orchardleigh", "Pebworth", "Rookhope", "Shotley",
	"Tarrant", "Ulverley", "Vernham", "Whitstone", "Yatesbury", "Abbotsley", "Bourton", "Chilcombe", "Dinton", "Edgecote",
	"Farleigh", "Gorsley", "Ickford", "Kingstone", "Lockerley", "Marlcombe", "Nettlebed", "Ockley", "Puddletown", "Selsworth",
	"Tewin", "Wickhambrook", "Brockhurst", "Cheddleton", "Dorrington", "Fladbury", "Gittisham", "Hambleden", "Ixworth", "Kempsey",
	"Ludgvan", "Minstead", "Nuneham", "Oddington", "Poynings", "Quenington", "Rodmarton", "Slindon", "Tidmarsh", "Wolvercote",
	"Yattendon", "Ampney", "Bisley", "Clanfield", "Ditchling", "Ewelme", "Froxfield",
}

// eventKinds say what an event is; none shares a word with an item or room
// name, and none is a lot kind ("fete", "sale").
var eventKinds = []string{
	"scout camp", "school sports", "flower show", "harvest supper", "village picnic", "barn dance", "choir concert",
	"swimming gala", "pet show", "pantomime", "cider festival", "duck race", "carol service", "bake-off",
	"charity walk", "flower trail", "puppet show", "craft fair", "regatta", "talent show",
}

// newEvent names a fresh event: a place no other event of the pack uses,
// then, once places run out, a place and kind no other event uses.
func (b *Builder) newEvent() string {
	kind := eventKinds[b.Deck.Deal("van.kind", len(eventKinds))]
	for _, p := range b.Rng.Perm(len(eventPlaces)) {
		if b.Claim("event:" + eventPlaces[p]) {
			e := eventPlaces[p] + " " + kind
			b.Claim("event:" + e)
			return e
		}
	}
	for _, p := range b.Rng.Perm(len(eventPlaces)) {
		for _, k := range b.Rng.Perm(len(eventKinds)) {
			if e := eventPlaces[p] + " " + eventKinds[k]; b.Claim("event:" + e) {
				return e
			}
		}
	}
	panic("event names exhausted")
}

// newEventFor names a fresh event of a kind the regular has no other event of,
// so "back from the regatta" (or its paraphrase) points at one event of theirs.
func (b *Builder) newEventFor(reg string) string {
	start := b.Deck.Deal("van.kind", len(eventKinds))
	for k := range eventKinds {
		kind := eventKinds[(start+k)%len(eventKinds)]
		if b.Claim("regkind:" + reg + ":" + kind) {
			return b.newEventOf(kind)
		}
	}
	panic("no event kind left for " + reg)
}

// newEventOf names a fresh event of the given kind: a place no other event of
// the pack uses, then, once places run out, a place no event of that kind uses.
func (b *Builder) newEventOf(kind string) string {
	for _, p := range b.Rng.Perm(len(eventPlaces)) {
		if b.Claim("event:" + eventPlaces[p]) {
			e := eventPlaces[p] + " " + kind
			b.Claim("event:" + e)
			return e
		}
	}
	for _, p := range b.Rng.Perm(len(eventPlaces)) {
		if e := eventPlaces[p] + " " + kind; b.Claim("event:" + e) {
			return e
		}
	}
	panic("event names exhausted")
}

// kindInOtherWords says each event kind in words that share none with any
// kind's name, so a lexical search for the question's words does not reach the
// return note; a reader must recognize the paraphrase ("the marionette
// performance" for a puppet show).
var kindInOtherWords = map[string]string{
	"scout camp":     "cubs' weekend under canvas",
	"school sports":  "pupils' athletics afternoon",
	"flower show":    "blooms exhibition",
	"harvest supper": "autumn feast",
	"village picnic": "open-air lunch for the parish",
	"barn dance":     "ceilidh",
	"choir concert":  "choral recital",
	"swimming gala":  "pool relays",
	"pet show":       "animal parade",
	"pantomime":      "Christmas play",
	"cider festival": "scrumpy tasting",
	"duck race":      "river float derby",
	"carol service":  "candlelit hymns at the chapel",
	"bake-off":       "cake contest",
	"charity walk":   "sponsored ramble",
	"flower trail":   "blossom route",
	"puppet show":    "marionette performance",
	"craft fair":     "makers' market",
	"regatta":        "rowing day on the estuary",
	"talent show":    "variety night",
}

// eventKindOf is the kind part of an event's name ("regatta" in "Tidmarsh regatta").
func eventKindOf(event string) string {
	for _, k := range eventKinds {
		if strings.HasSuffix(event, " "+k) {
			return k
		}
	}
	return event
}

// pickVanNoun draws a case's three items so the regular's item (the last) has
// a head noun neither gold item has and no other item signed out to that
// regular has, so "the gramophone signed out to R" points at one item.
func (b *Builder) pickVanNoun(t *Theme, reg string) []string {
	for try := 0; try < 40; try++ {
		items := b.Pick(t.ItemPool(), 3)
		n := headNoun(items[2])
		if n != headNoun(items[0]) && n != headNoun(items[1]) && b.Claim("regnoun:"+reg+":"+n) {
			return items
		}
	}
	panic("no distinct head noun for " + reg)
}

// headNoun is how a note names a thing by its kind alone: the item's last word,
// with "bike" after the two bike words that read as adjectives alone.
func headNoun(item string) string {
	w := item[strings.LastIndex(item, " ")+1:]
	if w == "gravel" || w == "cyclocross" {
		return w + " bike"
	}
	return w
}

// regularCount is how many regulars a pack has (without VanLadder).
const regularCount = 3

// vanCrowd is, per regular group, how many everyday notes name the regular
// for each case of theirs when VanLadder is enabled and VanCrowd is zero.
var vanCrowd = []float64{8, 3, 0.5}

// vanPerGroup is how many regulars each VanLadder group has.
const vanPerGroup = 2

// ensureRegulars picks the pack's regulars the first time a VanRun case is built.
func (b *Builder) ensureRegulars(cfg *Config) {
	if b.regulars == nil {
		n := regularCount
		if cfg.VanLadder {
			n = vanPerGroup * len(vanCrowd)
		}
		b.regulars = b.Pick(people, n)
		b.regBack = map[string]string{}
	}
}

// vanMentions is how many everyday notes a VanLadder case adds for its
// regular: the group's rate (cfg.VanCrowd, else vanCrowd), the fraction dealt
// by chance.
func (b *Builder) vanMentions(cfg *Config) int {
	crowd := vanCrowd
	if cfg.VanCrowd != [3]float64{} {
		crowd = cfg.VanCrowd[:]
	}
	r := crowd[cfg.VanGroup]
	n := int(r)
	if b.Rng.Float64() < r-float64(n) {
		n++
	}
	return n
}

// mentionRegular seeds one everyday note naming a regular, in a random wave.
// It says nothing about things signed out or brought back, so it only crowds a
// search for the regular's name.
func (b *Builder) mentionRegular(t *Theme, reg string) {
	v := []string{
		"{R} came in to help sort the donations shelf at {site}.",
		"{R} asked whether we need a hand on Saturday mornings.",
		"{R} brought a tin of flapjacks in for {staff}.",
		"{R} spent ages chatting with {staff} about the newsletter.",
		"{R} offered to fix the sign by the door at {site}.",
		"{R} phoned to check our hours for next week.",
		"{R} told {staff} about a cheap paint supplier.",
		"{R} stayed on to help close up at {site}.",
		"{R} thinks we should put a bench outside {site}.",
		"{R} left a scarf at {site}, it's on the hook by the door.",
		"{R} was asking how the volunteer rota works.",
		"{R} recommended a plumber for the leak at {site}.",
		"{R} gave one of {staff} a lift home after the late shift.",
		"{R} said the bus out to {site} was late again.",
		"{R} wants to run a repair afternoon at {site}.",
		"{R} sent a postcard from their holiday, it's pinned up at {site}.",
	}
	s := fill(b.Deck.Pick("van.mention", v), "{R}", reg, "{staff}", t.Staff, "{site}", t.Sites[b.Rng.Intn(len(t.Sites))])
	b.Fact(t, b.Rng.Intn(Waves), -2000-b.nFacts, b.mentionLead()+" "+s)
}

// regularBack is a regular's one blanket return note, said in wave 4 or 5,
// after every run. It names the regular alone: no thing, no event.
func (b *Builder) regularBack(t *Theme, reg string) string {
	if h, ok := b.regBack[reg]; ok {
		return h
	}
	v := []string{
		"{R} came by and handed back every item signed out in their name, so nothing is out under {R} now.",
		"All of {R}'s sign-outs are back on our shelves, {R} returned the lot in one go.",
		"{R} cleared their card today: every item signed out to {R} has been checked back in.",
	}
	h := b.Fact(t, 4+b.Rng.Intn(2), -1000-len(b.regBack), fill(b.Deck.Pick("van.back", v), "{R}", reg))
	b.regBack[reg] = h
	return h
}

func (b *Builder) vanPlain(event, item string) string {
	v := []string{
		"Sent our {x} over for the {E}.",
		"The {E} borrowed the {x} from us.",
		"Our {x} has gone to the {E}.",
		"The {x} went off to the {E}, they asked for it specially.",
	}
	return fill(b.Deck.Pick("van.plain", v), "{x}", item, "{E}", event)
}

func (b *Builder) vanOpen(t *Theme, event, site string) string {
	v := []string{
		"Loading the van for the {E} at {site} now, they sent a list of what they need.",
		"The van for the {E} is being packed at {site}.",
		"Started packing the van for the {E} out at {site}.",
		"{Staff} are loading the {E} van at {site}.",
	}
	return fill(b.Deck.Pick("van.open", v), "{E}", event, "{site}", site, "{Staff}", capFirst(t.Staff))
}

func (b *Builder) vanDecoy(reg, item, code string) string {
	if code != "" {
		v := []string{
			"Signed the {x} ({C}) out to {R}, who is going along on that van.",
			"{R} is riding on that van and has our {x} ({C}), signed out in {R}'s name.",
			"Our {x}, {C} on its label, went on that van with {R}, signed out to {R}.",
			"{R} took the {x} ({C}) on that van, it's signed out under {R}'s name.",
		}
		return fill(b.Deck.Pick("van.decoy.code", v), "{x}", item, "{R}", reg, "{C}", code)
	}
	v := []string{
		"Signed the {x} out to {R}, who is going along on that van.",
		"{R} is riding on that van and has our {x}, signed out in {R}'s name.",
		"Our {x} went on that van with {R}, signed out to {R}.",
		"{R} took the {x} on that van, it's signed out under {R}'s name.",
	}
	return fill(b.Deck.Pick("van.decoy", v), "{x}", item, "{R}", reg)
}

// vanBack words the return of one regular's item for VanBack levels 1-6:
// by code (1), by item name (2), by full event (3), by event kind (4),
// by item head noun (5), or by paraphrased event kind (6).
func (b *Builder) vanBack(level int, reg, item, code, event string) string {
	var v []string
	switch level {
	case 1:
		v = []string{
			"{R} brought {C} back today, it's signed in again.",
			"{C} is back on our shelves, {R} returned it this morning.",
			"{R} dropped {C} off at the desk, signed back in.",
		}
	case 2:
		v = []string{
			"{R} brought our {x} back today, it's signed in again.",
			"The {x} is back on our shelves, {R} returned it this morning.",
			"{R} dropped our {x} off at the desk, signed back in.",
		}
	case 4:
		v = []string{
			"{R} is back from the {K} and has returned what was signed out to {R} for it.",
			"Back from the {K}, {R} handed in the thing signed out under {R}'s name.",
			"{R} returned their sign-out from the {K} today, it's checked back in.",
		}
	case 6:
		v = []string{
			"{R} is back from the {P} and has returned what was signed out to {R} for it.",
			"Back from the {P}, {R} handed in the thing signed out under {R}'s name.",
			"{R} returned their sign-out from the {P} today, it's checked back in.",
		}
	case 5:
		v = []string{
			"{R} brought back the {N} signed out to {R}, checked in again.",
			"Got the {N} back from {R} today, signed out under {R}'s name until now.",
			"{R} dropped the {N} off at the desk, signed back in.",
		}
	default:
		v = []string{
			"{R} is back from the {E} and has returned what was signed out in {R}'s name; nothing else has come back from the {E} yet.",
			"Back from the {E}, {R} handed in the one thing signed out under {R}'s name. The rest is still with the {E}.",
			"{R} returned their sign-out from the {E} today; our other things are still with the {E}.",
		}
	}
	return fill(b.Deck.Pick(fmt.Sprintf("van.back%d", level), v), "{R}", reg, "{x}", item, "{C}", code, "{E}", event, "{K}", eventKindOf(event), "{N}", headNoun(item), "{P}", kindInOtherWords[eventKindOf(event)])
}

func (b *Builder) vanItem(item string) string {
	v := []string{
		"The {x} went on that van as well.",
		"Also loaded our {x} onto that van.",
		"That van took the {x} too.",
		"Our {x} is on that van now.",
	}
	return fill(b.Deck.Pick("van.item", v), "{x}", item)
}
