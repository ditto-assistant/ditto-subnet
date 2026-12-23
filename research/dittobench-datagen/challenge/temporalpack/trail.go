package temporalpack

import (
	"fmt"
	"strings"
)

// Trail asks a slot question whose answer items never share a word with the
// line that says they are in the slot. The slot is filled by reference:
//
//   - by mark: "Tied a plaited tassel to the walnut cello" and later "The one
//     with the plaited tassel went into locker 9";
//   - by giver: "Orla handed me the walnut cello at the Pemberton wedding",
//     then "Tied a plaited tassel to the instrument Orla gave me at the
//     Pemberton wedding";
//   - by container: "Emptied locker 9 into locker 17", so whatever locker 9
//     held is in locker 17 now;
//   - and the slot once held a third item that was taken out again (the
//     stale answer, declared).
//
// TrailDepth sets how many hops: 1 places both items by name, 2 places one by
// mark, 3 adds the container, 4 adds the giver; 5 deals 3 and 4 in turn.
func Trail(b *Builder, t *Theme, cfg *Config, i int) *Draft {
	depth := cfg.TrailDepth
	if depth >= 5 {
		depth = 3 + b.Deck.Deal("trail.depth", 2)
	}
	if depth < 1 {
		depth = 1
	}
	site := t.Sites[b.Rng.Intn(len(t.Sites))]
	h := b.SlotAt(t, site)
	items := b.Pick(t.ItemPool(), 3)
	x, y, s := items[0], items[1], items[2]
	b.trailItems(x, y, s)
	say := func(w int, text string) string { return b.Fact(t, w, i, text) }
	var ev []string
	declared := []string{s}

	// The stale item: in the slot early, taken out before the slot is filled
	// for good (wave 3), so "everything ever put in the slot" names it.
	k := b.SlotAt(t, site)
	ev = append(ev, say(1+b.Rng.Intn(2), b.trailPut(t, s, h)))
	ev = append(ev, say(3, b.trailOut(s, h, k)))

	switch depth {
	case 1:
		ev = append(ev, say(pickWave(b, 2, 4), b.trailPut(t, x, h)), say(pickWave(b, 2, 4), b.trailPut(t, y, h)))
	case 2:
		mx := b.trailMark()
		ev = append(ev, say(b.Rng.Intn(2), b.markLine(x, mx)), say(pickWave(b, 2, 4), b.putByMark(t, mx, h)))
		ev = append(ev, say(pickWave(b, 2, 4), b.trailPut(t, y, h)))
		declared = append(declared, b.trailDecoy(t, i, site, mx))
	default:
		g := b.SlotAt(t, site)
		mx, my := b.trailMark(), b.trailMark()
		if depth >= 4 {
			who := b.Pick(people, 2)
			occ := b.occasions(2)
			ev = append(ev, say(0, b.giftLine(who[0], x, occ[0])))
			ev = append(ev, say(1, b.markByGiver(t, who[0], occ[0], mx)))
			// Look-alike gifts: the same giver at another occasion, and another
			// giver at the same occasion. Neither ever goes near the slots.
			zw := b.Pick(t.ItemPool(), 2)
			b.trailItems(zw...)
			say(0, b.giftLine(who[0], zw[0], occ[1]))
			say(0, b.giftLine(who[1], zw[1], occ[0]))
			declared = append(declared, zw...)
		} else {
			ev = append(ev, say(b.Rng.Intn(2), b.markLine(x, mx)))
		}
		ev = append(ev, say(2, b.putByMark(t, mx, g)))
		if depth >= 4 {
			ev = append(ev, say(b.Rng.Intn(2), b.markLine(y, my)), say(2, b.putByMark(t, my, g)))
		} else {
			ev = append(ev, say(2, b.trailPut(t, y, g)))
		}
		b.Fact(t, 3, i, b.stillThere(t, g, mx))
		ev = append(ev, say(4+b.Rng.Intn(2), b.emptyLine(g, h)))
		declared = append(declared, b.trailDecoy(t, i, site, mx))
		for m := 0; m < cfg.Mentions; m++ {
			b.Mention(t, b.Rng.Intn(Waves), i, g)
		}
	}
	for m := 0; m < cfg.Mentions; m++ {
		b.Mention(t, b.Rng.Intn(Waves), i, h)
	}
	qv := []string{
		"Which two {items} are in {h} now? Name each {item} itself, not its number or the lot it came from.",
		"What are the two {items} currently kept in {h}? I want each {item} itself, not its number or its lot.",
		"Name the two {items} sitting in {h} at the moment: the {items} themselves, not their numbers or lots.",
	}
	question := fill(b.Deck.Pick("trail.q", qv), "{items}", t.Items, "{item}", t.Item, "{h}", h)
	if cfg.BareReply {
		question += " " + reply
	}
	gold := []string{x, y}
	return &Draft{
		Theme: t, Kind: "item", Site: site, Golds: gold,
		Case: listCase(question, gold, declared, ev),
	}
}

// pickWave returns lo or hi at random.
func pickWave(b *Builder, lo, hi int) int {
	if b.Rng.Intn(2) == 0 {
		return lo
	}
	return hi
}

// trailItems keeps a Trail or VanRun item out of look-alike arrival lists: a
// list that named "the walnut cello" would make "the walnut cello" ambiguous.
func (b *Builder) trailItems(items ...string) {
	if b.trail == nil {
		b.trail = map[string]bool{}
	}
	for _, it := range items {
		b.trail[it] = true
	}
}

func (b *Builder) trailPut(t *Theme, item, slot string) string {
	v := []string{
		"Put the {x} into {s}.",
		"The {x} went into {s}.",
		"{S} has the {x} in it now.",
	}
	return fill(b.Deck.Pick("trail.put", v), "{x}", item, "{s}", slot, "{S}", capFirst(slot))
}

func (b *Builder) trailOut(item, from, to string) string {
	v := []string{
		"Took the {x} out of {f}, it's in {t} now.",
		"Moved the {x} from {f} to {t}.",
		"The {x} left {f} for {t}.",
	}
	return fill(b.Deck.Pick("trail.out", v), "{x}", item, "{f}", from, "{t}", to)
}

func (b *Builder) markLine(item, mark string) string {
	v := []string{
		"Tied {am} to the {x} so it's easy to spot.",
		"The {x} has {am} on it now.",
		"Put {am} on the {x} to tell it apart.",
	}
	return fill(b.Deck.Pick("trail.mark", v), "{x}", item, "{am}", article(mark))
}

func (b *Builder) putByMark(t *Theme, mark, slot string) string {
	v := []string{
		"The one with the {m} went into {s}.",
		"Put the {item} with the {m} into {s}.",
		"{S} got the {item} with the {m}.",
	}
	return fill(b.Deck.Pick("trail.putm", v), "{m}", mark, "{s}", slot, "{S}", capFirst(slot), "{item}", t.Item)
}

func (b *Builder) giftLine(who, item, occ string) string {
	v := []string{
		"{p} handed me the {x} at the {o}.",
		"At the {o}, {p} gave me the {x} to look after.",
		"{p} passed the {x} on to me at the {o}.",
	}
	return fill(b.Deck.Pick("trail.gift", v), "{p}", who, "{x}", item, "{o}", occ)
}

func (b *Builder) markByGiver(t *Theme, who, occ, mark string) string {
	v := []string{
		"Tied {am} to the {item} {p} gave me at the {o}.",
		"The {item} {p} handed over at the {o} has {am} on it now.",
		"Put {am} on the {item} I got from {p} at the {o}.",
	}
	return fill(b.Deck.Pick("trail.markg", v), "{am}", article(mark), "{p}", who, "{o}", occ, "{item}", t.Item)
}

func (b *Builder) emptyLine(from, to string) string {
	v := []string{
		"Emptied {f} into {t}, so everything that was in {f} is in {t} now.",
		"Cleared out {f} and moved all of it into {t}.",
		"The whole of {f} went across into {t}.",
	}
	return fill(b.Deck.Pick("trail.empty", v), "{f}", from, "{t}", to)
}

func (b *Builder) stillThere(t *Theme, slot, mark string) string {
	v := []string{
		"Checked {s}: the one with the {m} is still there.",
		"{S} still has the {item} with the {m} in it.",
	}
	return fill(b.Deck.Pick("trail.still", v), "{s}", slot, "{S}", capFirst(slot), "{m}", mark, "{item}", t.Item)
}

// trailDecoy seeds an item whose mark is one word away from mark (same
// pattern, other object, or the other way round), put by that mark into
// another slot at the site. It returns the item, a declared distractor: a
// reader who confuses the two marks names it.
func (b *Builder) trailDecoy(t *Theme, owner int, site, mark string) string {
	adj, obj, _ := strings.Cut(mark, " ")
	var dm string
	for try := 0; try < 200 && dm == ""; try++ {
		var cand string
		if b.Rng.Intn(2) == 0 {
			cand = adj + " " + markObjects[b.Rng.Intn(len(markObjects))]
		} else {
			cand = markAdjs[b.Rng.Intn(len(markAdjs))] + " " + obj
		}
		if b.Claim("mark:" + cand) {
			dm = cand
		}
	}
	if dm == "" {
		dm = b.trailMark()
	}
	v := b.Pick(t.ItemPool(), 1)[0]
	b.trailItems(v)
	b.Fact(t, b.Rng.Intn(2), owner, b.markLine(v, dm))
	b.Fact(t, 2, owner, b.putByMark(t, dm, b.SlotAt(t, site)))
	return v
}

// article puts "a" or "an" before a phrase.
func article(s string) string {
	if strings.ContainsRune("aeiou", rune(s[0])) {
		return "an " + s
	}
	return "a " + s
}

// trailMark draws a mark no other line of the pack uses.
func (b *Builder) trailMark() string {
	for try := 0; try < 2000; try++ {
		m := markAdjs[b.Rng.Intn(len(markAdjs))] + " " + markObjects[b.Rng.Intn(len(markObjects))]
		if b.Claim("mark:" + m) {
			return m
		}
	}
	panic("marks exhausted")
}

// occasions draws n occasions ("the Pemberton wedding") with distinct family
// names, no occasion used before in the pack. A family name can recur across
// cases with another event ("the Pemberton reunion"), never within one case.
func (b *Builder) occasions(n int) []string {
	var out []string
	names := map[string]bool{}
	for try := 0; try < 5000 && len(out) < n; try++ {
		name := occasionNames[b.Rng.Intn(len(occasionNames))]
		if names[name] {
			continue
		}
		occ := name + " " + occasionKinds[b.Rng.Intn(len(occasionKinds))]
		if !b.Claim("occasion:" + occ) {
			continue
		}
		names[name] = true
		out = append(out, occ)
	}
	if len(out) < n {
		panic(fmt.Sprintf("occasions exhausted: need %d more", n-len(out)))
	}
	return out
}

// Marks are a pattern and an object. No word is a colour or a material: item
// names in the boat and bike themes are colours, in the props and kitchen
// themes materials, so a mark never shares a word with an item.
var markAdjs = []string{
	"striped", "spotted", "knotted", "tartan", "paisley", "plaited", "chequered", "frayed", "beaded", "woven",
	"dotted", "zigzag", "braided", "quilted", "fringed", "embroidered", "crocheted", "felted", "gingham", "herringbone",
}

var markObjects = []string{
	"ribbon", "cord", "tassel", "bow", "patch", "band", "thread", "charm", "strap", "scarf", "sash", "loop", "pompom", "rosette",
}

// occasionNames are family names that appear in no other pool (people, staff,
// lot stems, rooms, sites).
var occasionNames = []string{
	"Pemberton", "Ashworth", "Tregarthen", "Fairbairn", "Holloway", "Kingsmill", "Lockwood", "Merryweather", "Nettleford", "Oakeshott",
	"Pennington", "Quartermaine", "Rainsford", "Sackville", "Thistlewood", "Underwood", "Vosper", "Wetherby", "Yelverton", "Abernethy",
	"Blackwood", "Chalmers", "Drummond", "Ellery", "Fotheringham", "Gainsborough", "Hawksworth", "Inglewood", "Jellicoe", "Kettlewell",
	"Lindqvist", "Montague", "Northcott", "Ormerod", "Prideaux", "Ravenscroft", "Spurling", "Treharne", "Whitlock", "Ashdown",
	"Beresford", "Carmichael", "Dalrymple", "Ellingham", "Fanshawe", "Grimshaw", "Hollingworth", "Iredale", "Kenyon", "Lascelles",
	"Mortimer", "Nightingale", "Ogilvie", "Postlethwaite", "Rutherford", "Strickland", "Tremayne", "Vavasour", "Wainwright", "Ainsworth",
}

var occasionKinds = []string{"wedding", "reunion", "house move", "retirement party", "christening", "garden party", "leaving do", "birthday lunch"}
