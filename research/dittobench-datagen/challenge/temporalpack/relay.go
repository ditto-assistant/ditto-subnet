package temporalpack

import (
	"fmt"
	"strings"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Config holds the dials a generator step turns. Each step of the waymark
// lineage is one Config plus the families it deals.
type Config struct {
	Bury          int        // small-talk lines on each side of a fact; 0 states facts bare
	Chatter       int        // fact-free pairs per case
	Cross         int        // other cases' gold values declared as distractors
	MaxPairs      int        // haystack cap
	MaxChars      int        // haystack text cap (pack bytes stay under 4 MiB)
	PeopleTalk    bool       // small talk names people from the person pool
	Themes        int        // how many themes one pack deals
	Swap          bool       // derived-key families trade one code out by code alone (stale value declared)
	FactsPerMsg   int        // most facts one message carries (1 = one fact per message)
	Mentions      int        // harmless lines naming each question's slot or room
	DecoyLots     int        // unrelated lots or owners per case, for look-alikes
	CodeNoise     int        // harmless lines naming a case's codes (labels, cleaning)
	Ordinals      bool       // arrival lists name every position ("first, second, third")
	RangeForms    int        // how many ways a range is written (1: both ends; 2: start and count; 3: end and count)
	PrefixSafe    bool       // ranges written from one end only and straddling a hundred, away from the code a case uses
	AskNames      bool       // item questions ask for the items themselves, not their codes
	SwapSays      bool       // a trade names where both codes went (both holders), not codes alone
	RunHint       bool       // each placement adds how codes work (one run per lot or owner), naming no run
	ChatterBury   int        // small-talk length of fact-free messages (0: same as Bury)
	BareReply     bool       // each question ends by asking for the two answers alone, nothing else
	SpokenRuns    bool       // run lines say their end code the way it is spoken ("MC nineteen ninety-seven"), not "MC-1997"
	DatedRuns     bool       // a lot's run line names no lot, only "yesterday's lot"; its arrival list is pinned to the day before
	Lookalikes    int        // pairs per case of lot and owner records that belong to no case, written like a case's own
	DatedOwners   bool       // an owner's run line names no owner, only "yesterday's drop-off"; the drop-off, with the name, is pinned to the day before
	RoomStems     bool       // no two named rooms of a theme share a first word ("Transom pontoon", "Transom mooring")
	IssuedNoise   bool       // a filler line names a code only after the line that issues it (waves 2+), never as long-standing
	TimeWords     bool       // time words agree with the message's timestamp; place mentions use tense-neutral openers
	LookalikeFill bool       // once the person pool runs out, further look-alikes are lots
	NoMarks       bool       // item questions also rule out naming an item by its mark
	TrailDepth    int        // Trail cases: hops from the slot to its items (1 by name, 2 by mark, 3 + container emptied, 4 + giver; 5 deals 3 and 4)
	DirectTags    bool       // arrival lists give each item its own code, said aloud, so no position counting
	CrossOnly     bool       // declare only other cases' golds (Cross) as distractors, not the case's own look-alikes
	Link          int        // with DatedRuns/DatedOwners, how a run line names its arrival or drop-off: 0 "yesterday's", 1 date, 2 weekday, 3 same day
	OwnerLink     int        // with DatedOwners, Link for owner run lines alone (0: same as Link)
	VanTight      bool       // VanRun: a van run's lines come minutes apart in one stretch (else spread over its day)
	VanBack       int        // VanRun: how the regular's thing comes back (0 blanket, 1 code, 2 item, 3 event, 4 kind, 5 head noun, 6 paraphrased kind)
	VanLadder     bool       // VanRun: regulars come in groups named in more or fewer everyday notes
	VanGroup      int        // VanRun with VanLadder: the case's regular group, 0 busiest .. len(vanCrowd)-1 quietest
	VanCrowd      [3]float64 // VanRun with VanLadder: everyday notes per case for each group's regular (all zero: default vanCrowd)
	AsOf          int        // one slot case in AsOf asks what the slot held on a weekday between its filling and the trade (0: never)
}

// Draft is a case before the pack-level passes run.
type Draft struct {
	Case    challenge.Case
	Variant string // the Step variant the case was built with ("" when the step has none)
	Theme   *Theme
	Kind    string // what the gold values are: "item", "room", "person"
	Site    string
	Golds   []string
	Fixed   bool // its declared distractors are final: the pack-level passes add or remove none
}

// Family builds one draft.
type Family func(b *Builder, t *Theme, cfg *Config, i int) *Draft

func capFirst(s string) string {
	if s == "" {
		return s
	}
	return strings.ToUpper(s[:1]) + s[1:]
}

func and2(a, c string) string { return a + " and " + c }

// SwapRelay: a numbered slot is filled with two claim codes; each code names
// an item in a separate message; later two codes trade places by code alone.
// The question names only the slot. The stale reading (before the trade)
// answers with the item that left, which is a declared distractor, so a
// tracker that misses the trade scores 0 rather than half.
func SwapRelay(b *Builder, t *Theme, cfg *Config, i int) *Draft {
	site := t.Sites[b.Rng.Intn(len(t.Sites))]
	p, q := b.SlotAt(t, site), b.SlotAt(t, site)
	items := b.Pick(t.ItemPool(), 4)
	codes := []string{b.Code(t), b.Code(t), b.Code(t), b.Code(t)}
	// codes[0], codes[2] start in p; codes[1], codes[3] start in q;
	// codes[2] and codes[1] trade places, so p ends with items 0 and 1.
	wa, wb := b.Rng.Intn(3), b.Rng.Intn(3)
	assign := func(slot, c1, c2 string) string {
		v := []string{
			"Sorted out {slot} today: it now holds {tags} {a} and {b}.",
			"{Slot} is holding {tags} {a} and {b} for now.",
			"For the record, {tags} {a} and {b} were put in {slot}.",
			"{a} and {b} are the two {tags} that went into {slot}.",
		}
		return fill(b.Deck.Pick("relay.assign", v), "{slot}", slot, "{Slot}", capFirst(slot), "{tags}", t.Tags, "{a}", c1, "{b}", c2)
	}
	ap, apr := b.Message(t, cfg.Bury, assign(p, codes[0], codes[2]))
	evAssign := b.Say(wa, ap, apr)
	aq, aqr := b.Message(t, cfg.Bury, assign(q, codes[3], codes[1]))
	b.Say(wb, aq, aqr)
	checkin := func(item, code string) string {
		v := []string{
			"By the way, the {item} went in under {tag} {c}.",
			"Note to self: {tag} {c} is the {item}.",
			"We booked the {item} in on {tag} {c}.",
			"The {item} is the one on {tag} {c}.",
		}
		return fill(b.Deck.Pick("relay.checkin", v), "{item}", item, "{tag}", t.Tag, "{c}", code)
	}
	var ev []string
	for k := 0; k < 4; k++ {
		m, r := b.Message(t, cfg.Bury, checkin(items[k], codes[k]))
		h := b.Say(b.Rng.Intn(4), m, r)
		if k < 2 {
			ev = append(ev, h)
		}
	}
	swap := []string{
		"{x} and {y} swapped places today, each went where the other had been.",
		"{Staff} traded {x} and {y} between their {slots}, so each now sits where the other was.",
		"Small change: {y} and {x} have swapped {slots} with each other.",
		"We switched {x} with {y} this afternoon, each one moved into the other's spot.",
	}
	sw := fill(b.Deck.Pick("relay.swap", swap), "{x}", codes[2], "{y}", codes[1], "{Staff}", capFirst(t.Staff), "{slots}", t.Slots)
	ws := 1 + maxInt(wa, wb) + b.Rng.Intn(Waves-1-maxInt(wa, wb))
	m, r := b.Message(t, cfg.Bury, sw)
	evSwap := b.Say(ws, m, r)
	qv := []string{
		"Which two {items} are in {slot} now?",
		"What are the two {items} currently kept in {slot}?",
		"Name the two {items} sitting in {slot} at the moment.",
	}
	question := fill(b.Deck.Pick("relay.q", qv), "{items}", t.Items, "{slot}", p)
	gold := []string{items[0], items[1]}
	return &Draft{
		Theme: t, Kind: "item", Site: site, Golds: gold,
		Case: challenge.Case{
			MemoryCase: protocol.MemoryCase{
				ID:                fmt.Sprintf("relay-%d", i),
				QuestionType:      "multi-hop",
				Question:          question,
				ExpectedAnswer:    and2(gold[0], gold[1]),
				AnswerKind:        protocol.AnswerList,
				AnswerItems:       gold,
				DistractorAnswers: []string{items[2], items[3]},
			},
			EvidencePairIDs: append([]string{evAssign, evSwap}, ev...),
		},
	}
}

// Reroute: a person drops off two items under two claim codes; a later
// message says where each code was put; later still, everything under one
// code moves on, by code alone. The question names only the person. A second
// person's drop-off at the same time is the look-alike chain.
func Reroute(b *Builder, t *Theme, cfg *Config, i int) *Draft {
	who := b.Pick(people, 2)
	rooms := b.Pick(t.RoomPool(), 5)
	codes := []string{b.Code(t), b.Code(t), b.Code(t), b.Code(t)}
	drop := func(name, c1, c2 string) string {
		v := []string{
			"{who} dropped off two {items} today, on {tags} {a} and {b}.",
			"{who} left two {items} with us, {tags} {a} and {b}.",
			"Two {items} came in from {who}: {tags} {a} and {b}.",
			"We took in a pair of {items} for {who}, booked as {a} and {b}.",
		}
		return fill(b.Deck.Pick("reroute.drop", v), "{who}", name, "{items}", t.Items, "{tags}", t.Tags, "{a}", c1, "{b}", c2)
	}
	place := func(c1, r1, c2, r2 string) string {
		v := []string{
			"{a} went to the {r1} and {b} went to the {r2}.",
			"{Staff} put {a} in the {r1} and {b} in the {r2}.",
			"Shelving update: {a} is in the {r1}, {b} is in the {r2}.",
			"{b} ended up in the {r2}, and {a} in the {r1}.",
		}
		return fill(b.Deck.Pick("reroute.place", v), "{a}", c1, "{b}", c2, "{r1}", r1, "{r2}", r2, "{Staff}", capFirst(t.Staff))
	}
	wd := b.Rng.Intn(2)
	m, r := b.Message(t, cfg.Bury, drop(who[0], codes[0], codes[1]))
	evDrop := b.Say(wd, m, r)
	wp := 2 + b.Rng.Intn(2)
	m, r = b.Message(t, cfg.Bury, place(codes[0], rooms[0], codes[1], rooms[1]))
	evPlace := b.Say(wp, m, r)
	move := []string{
		"Everything under {c} moved from the {from} to the {to}.",
		"{Staff} shifted {c} out of the {from} and into the {to}.",
		"{c} is no longer in the {from}; it's in the {to} now.",
		"We moved {c} across to the {to}, it was in the {from} before.",
	}
	mv := fill(b.Deck.Pick("reroute.move", move), "{c}", codes[1], "{from}", rooms[1], "{to}", rooms[2], "{Staff}", capFirst(t.Staff))
	m, r = b.Message(t, cfg.Bury, mv)
	evMove := b.Say(4+b.Rng.Intn(2), m, r)
	// The look-alike: another person's pair of items, placed but never moved.
	m, r = b.Message(t, cfg.Bury, drop(who[1], codes[2], codes[3]))
	b.Say(b.Rng.Intn(2), m, r)
	m, r = b.Message(t, cfg.Bury, place(codes[2], rooms[3], codes[3], rooms[4]))
	b.Say(2+b.Rng.Intn(2), m, r)
	qv := []string{
		"Which two {rw}s are {who}'s {items} in now?",
		"Which two {rw}s hold the {items} {who} dropped off, as things stand now?",
		"Where are {who}'s two {items} now? Name both {rw}s.",
	}
	question := fill(b.Deck.Pick("reroute.q", qv), "{rw}", t.RoomWord, "{who}", who[0], "{items}", t.Items)
	gold := []string{rooms[0], rooms[2]}
	return &Draft{
		Theme: t, Kind: "room", Golds: gold,
		Case: challenge.Case{
			MemoryCase: protocol.MemoryCase{
				ID:                fmt.Sprintf("reroute-%d", i),
				QuestionType:      "multi-hop",
				Question:          question,
				ExpectedAnswer:    and2(gold[0], gold[1]),
				AnswerKind:        protocol.AnswerList,
				AnswerItems:       gold,
				DistractorAnswers: []string{rooms[1], rooms[3], rooms[4]},
			},
			EvidencePairIDs: []string{evDrop, evPlace, evMove},
		},
	}
}

func maxInt(a, b int) int {
	if a > b {
		return a
	}
	return b
}

// people is the person pool: first names that appear in no other pool.
var people = []string{
	"Aldous", "Bettina", "Caspian", "Delphine", "Evander", "Fenella", "Gideon", "Honora", "Ignatius", "Jocasta",
	"Kitson", "Leocadia", "Magnus", "Nerys", "Oswin", "Philippa", "Quentin", "Rosamund", "Septimus", "Tabitha",
	"Ulric", "Verity", "Wystan", "Xanthe", "Yorick", "Zenobia", "Ambrose", "Blythe", "Cosmo", "Dorcas",
	"Ezra", "Florian", "Greer", "Hamish", "Ingrid", "Jethro", "Kezia", "Lysander", "Marisol", "Niamh",
	"Orla", "Percival", "Ravi", "Saoirse", "Tobias", "Una", "Valentin", "Wilhelmina", "Yusuf", "Zora",
	"Anselm", "Bronwen", "Cedric", "Dagny", "Emrys", "Faustina", "Gwilym", "Hester", "Isolde", "Jasper",
	"Kerensa", "Lorcan", "Mireille", "Noor", "Odette", "Piran", "Ruadh", "Signe", "Tamsin", "Uriel",
	"Vesna", "Wendell", "Ximena", "Yannick", "Zelda", "Alaric", "Brigid", "Corin", "Dashiell", "Elowen",
	"Fergus", "Gaia", "Hollis", "Ilse", "Jarvis", "Kasimir", "Linnea", "Mungo", "Nell", "Osric",
	"Peregrine", "Rhian", "Silas", "Thea", "Ulla", "Vivienne", "Wolfram", "Yara", "Zephyr", "Agatha",
	"Barnaby", "Clementine", "Dmitri", "Esme", "Fintan", "Gisela", "Horatio", "Ione", "Jolyon", "Katya",
	"Leopold", "Maud", "Nikolai", "Ottilie", "Pascoe", "Rufus", "Sabine", "Torin", "Ursula", "Viggo",
	"Winifred", "Yvette", "Zachary", "Anouk", "Benedikt", "Cressey", "Dunstan", "Eilidh", "Fabian", "Grainne",
	"Hugo", "Inigo", "Juno", "Konrad", "Lettice", "Malachy", "Nadia", "Olwen", "Pruett", "Romilly",
	"Solveig", "Tancred", "Undine", "Vashti", "Warrick", "Yestin", "Zuzana", "Arvid", "Briony", "Cormac",
	"Dervla", "Eamon", "Freya", "Gethin", "Henrike", "Idris", "Jessamy", "Kilian", "Loveday", "Morwenna",
	"Nye", "Oona", "Padraig", "Rowena", "Sorcha", "Teodor", "Ulf", "Vanya", "Wynn", "Yelena",
	"Aurelio", "Bathsheba", "Crispin", "Dorian", "Edda", "Fiametta", "Gunnar", "Halcyon", "Ivo", "Jory",
	"Adair", "Bellamy", "Calloway", "Dacre", "Elspeth", "Fenrir", "Galen", "Hadley", "Imelda", "Jensen",
	"Kendrick", "Lavender", "Merrick", "Nolwenn", "Oriel", "Prosper", "Radley", "Sefton", "Tirzah", "Ulyana",
	"Vidar", "Waldo", "Xavia", "Ysolde", "Zaccheus", "Alvar", "Benedetta", "Cyprian", "Domenica", "Eustace",
	"Flavia", "Godfrey", "Hildegard", "Isadora", "Jerome", "Kalinda", "Leander", "Mabyn", "Nerina", "Octavian",
	"Pomeroy", "Quilla", "Reinhold", "Seraphina", "Thaddeus", "Ulrika", "Vincenzo", "Wilfred", "Yolanda", "Zebedee",
	"Anwen", "Bartholomew", "Cosima", "Desmond", "Eleanora", "Faramond", "Genevieve", "Hartley", "Ignatia", "Jareth",
	"Kestrin", "Ludovica", "Melchior", "Nicasia", "Ormond", "Petronella", "Roderick", "Sidonie", "Tobin", "Valeska",
	"Wenonah", "Yardley", "Zinnia", "Amadeus", "Berenice", "Caradoc", "Delmar", "Evadne", "Fitzroy", "Griselda",
	"Hephzibah", "Isambard", "Jacinta", "Konstantin", "Lucasta", "Marcellus", "Nanette", "Obadiah", "Philomena", "Rainier",
	"Sabrina", "Tertius", "Ottoline", "Valerian", "Willa", "Zuleika", "Alastair", "Briar", "Clovis", "Dulcie",
	"Emmeline", "Ferdinand", "Gwendolen", "Hollace", "Iolanthe", "Jethra", "Kingsley", "Lorelei", "Mordecai", "Norberta",
	"Oberon", "Perpetua", "Rosalba", "Sylvester", "Tallulah", "Ulysses", "Verena", "Wolcott", "Yseult", "Zenas",
}
