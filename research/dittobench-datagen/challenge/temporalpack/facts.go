package temporalpack

import (
	"fmt"
	"strconv"
	"strings"
)

// A fact is one sentence a family needs in memory. Families register facts
// with a wave and the case they belong to; Flush packs them into user
// messages, a few unrelated facts per message among small talk, never two
// facts of the same case together. Evidence names facts; Pack resolves each
// fact to the pair it landed in.

type fact struct {
	handle   string
	wave     int
	owner    int // case key; facts with the same owner never share a message
	text     string
	theme    *Theme
	hint     string // said after the fact, once per message per hint kind
	hintKind string
}

// Fact registers a sentence for a wave and returns its logical handle.
func (b *Builder) Fact(t *Theme, wave, owner int, text string) string {
	b.nFacts++
	h := fmt.Sprintf("f%05d", b.nFacts)
	b.facts = append(b.facts, fact{handle: h, wave: wave, owner: owner, text: text, theme: t})
	return h
}

// FactHint is Fact with a general remark said right after it. A message
// carrying several facts with hints of one kind says the remark only once,
// after the first of them.
func (b *Builder) FactHint(t *Theme, wave, owner int, text, kind, hint string) string {
	h := b.Fact(t, wave, owner, text)
	f := &b.facts[len(b.facts)-1]
	f.hint, f.hintKind = hint, kind
	return h
}

// Flush turns registered facts into pairs. perMsg is the most facts one
// message carries; bury is the small talk around each fact.
func (b *Builder) Flush(perMsg, bury int) {
	byWave := make([][]fact, Waves)
	for _, f := range b.facts {
		byWave[f.wave] = append(byWave[f.wave], f)
	}
	b.facts = nil
	for w := 0; w < Waves; w++ {
		fs := byWave[w]
		b.Rng.Shuffle(len(fs), func(i, j int) { fs[i], fs[j] = fs[j], fs[i] })
		for len(fs) > 0 {
			k := 1 + b.Rng.Intn(perMsg)
			var group []fact
			var rest []fact
			owners := map[int]bool{}
			for _, f := range fs {
				if len(group) < k && !owners[f.owner] && (len(group) == 0 || f.theme == group[0].theme) {
					group = append(group, f)
					owners[f.owner] = true
				} else {
					rest = append(rest, f)
				}
			}
			fs = rest
			var texts []string
			hinted := map[string]bool{}
			for _, f := range group {
				text := f.text
				if f.hint != "" && !hinted[f.hintKind] {
					hinted[f.hintKind] = true
					text += " " + f.hint
				}
				texts = append(texts, text)
			}
			p, r := b.compose(group[0].theme, bury, texts)
			h := b.Say(w, p, r)
			for _, f := range group {
				b.factPair[f.handle] = h
			}
		}
	}
}

// compose writes one message: an opener, small talk, each fact with
// small talk around it, and a closing request; the reply answers the request.
func (b *Builder) compose(t *Theme, bury int, facts []string) (string, string) {
	if bury <= 0 {
		return strings.Join(facts, " "), b.Deck.Pick("ack", acks)
	}
	var lines []string
	lines = append(lines, openers[b.Rng.Intn(len(openers))])
	fresh := b.freshLines(t)
	for _, f := range facts {
		for i := b.Rng.Intn(bury + 1); i > 0; i-- {
			lines = append(lines, fresh())
		}
		lines = append(lines, f)
	}
	for i := 1 + b.Rng.Intn(bury); i > 0; i-- {
		lines = append(lines, fresh())
	}
	ask := b.Rng.Intn(len(t.Asks))
	lines = append(lines, t.Asks[ask])
	return strings.Join(lines, " "), t.Replies[ask]
}

// freshLines returns a source of small-talk lines that never repeats a line
// within one message.
func (b *Builder) freshLines(t *Theme) func() string {
	seen := map[string]bool{}
	return func() string {
		s := b.chatLine(t)
		for k := 0; k < 8 && seen[s]; k++ {
			s = b.chatLine(t)
		}
		seen[s] = true
		return s
	}
}

// chatLine is one line of small talk: mostly built from parts, so lines
// rarely repeat across a pack, sometimes one of the fixed lines.
func (b *Builder) chatLine(t *Theme) string {
	switch b.Rng.Intn(5) {
	case 0:
		return b.small(t)
	case 1:
		return commonSmall[b.Rng.Intn(len(commonSmall))]
	default:
		who := staffNames[b.Rng.Intn(len(staffNames))]
		site := t.Sites[b.Rng.Intn(len(t.Sites))]
		act := chatActs[b.Rng.Intn(len(chatActs))]
		when := chatWhen[b.Rng.Intn(len(chatWhen))]
		s := fill(act, "{who}", who, "{site}", site, "{slot}", t.Slot, "{n}", strconv.Itoa(2+b.Rng.Intn(78)),
			"{items}", t.Items, "{item}", t.Item, "{staff}", t.Staff)
		return capFirst(when) + " " + s
	}
}

// Mention seeds a harmless line naming a phrase (a slot or a room) inside
// small talk: it says nothing about what the place holds, so it can only
// crowd a search for that phrase.
func (b *Builder) Mention(t *Theme, wave, owner int, phrase string) {
	v := []string{
		"the door of {p} sticks again, someone should oil it.",
		"{who} gave {p} a proper clean.",
		"the label on {p} has faded, we need a new one.",
		"{who} asked whether {p} is the one with the wobbly shelf.",
		"there's a draught coming in near {p}.",
		"{who} took a photo of {p} for the newsletter.",
		"the light over {p} keeps flickering.",
		"{who} measured {p} to see if a bigger rack would fit.",
		"someone left a mug next to {p} again.",
		"{who} swept around {p} before closing.",
	}
	who := staffNames[b.Rng.Intn(len(staffNames))]
	s := fill(b.Deck.Pick("mention", v), "{p}", phrase, "{who}", who)
	b.Fact(t, wave, owner, b.mentionLead()+" "+s)
}

// MentionPerson seeds a harmless line naming a person: it says nothing about
// what they borrowed, so it can only crowd a search for the name.
func (b *Builder) MentionPerson(t *Theme, wave, owner int, name string) {
	v := []string{
		"{p} popped in to say hello and stayed for a cup of tea.",
		"{p} asked whether we need more volunteers on Saturdays.",
		"{p} dropped off a tin of biscuits for {staff}.",
		"{p} was asking about the open day.",
		"{p} recommended a good cafe near {site}.",
		"{p} said they might help with the newsletter.",
		"{p} left an umbrella behind at {site} again.",
		"{p} phoned to ask about the opening hours.",
	}
	s := fill(b.Deck.Pick("mentionp", v), "{p}", name, "{staff}", t.Staff, "{site}", t.Sites[b.Rng.Intn(len(t.Sites))])
	b.Fact(t, wave, owner, b.mentionLead()+" "+s)
}

var staffNames = []string{
	"Bea", "Col", "Dot", "Fran", "Gus", "Hal", "Jo", "Kit", "Lou", "Mags", "Ned", "Pip", "Ros", "Sal", "Ted", "Viv",
	"Wes", "Abe", "Cass", "Del", "Effie", "Flo", "Gil", "Hetty", "Ike", "Jem", "Lottie", "Monty", "Nan", "Ollie",
}

// mentionLead opens a place or person mention. Mentions mix present and past
// tense ("the light over X keeps flickering"), so with TimeWords they get an
// opener that fits either instead of a past time ("Yesterday ... keeps").
func (b *Builder) mentionLead() string {
	if b.Cfg.TimeWords {
		return mentionLeads[b.Rng.Intn(len(mentionLeads))]
	}
	return capFirst(chatWhen[b.Rng.Intn(len(chatWhen))])
}

var mentionLeads = []string{"Also,", "By the way,", "Side note:", "FYI,", "Oh, and", "One more thing:", "Quick one:", "Before I forget,"}

var chatWhen = []string{
	"this morning", "yesterday", "on Tuesday", "late on Friday", "after lunch", "first thing", "over the weekend",
	"at closing time", "during the rain", "while I was out", "just before the meeting", "on the early shift",
}

var chatActs = []string{
	"{who} reorganised the noticeboard at {site} and it actually looks good.",
	"{who} spilled tea all over the sign-in book at {site}.",
	"{who} spent an hour on the phone with the insurers about {site}.",
	"{who} found a spare set of keys behind the radiator at {site}.",
	"{who} gave a short tour of {site} to some new volunteers.",
	"{who} complained that the car park at {site} was full again.",
	"{who} fixed the wobbly bench by {slot} {n} at {site}.",
	"{who} brought cake to {site} for no particular reason.",
	"{who} started a rota for tidying {site}, we'll see if it lasts.",
	"{who} said the alarm at {site} went off twice for no reason.",
	"{who} wants to repaint the front of {site} in a brighter colour.",
	"{who} counted the chairs at {site} and we are three short.",
	"{who} cleaned the windows at {site}, which was overdue.",
	"{who} asked if we could open {site} an hour later on Sundays.",
	"{who} labelled every shelf near {slot} {n} at {site}.",
	"{who} said the wifi at {site} is slower than ever.",
	"{who} brought a radio to {site} and now we have music all day.",
	"{who} has been teaching the new volunteers at {site} how to fill in forms.",
	"{who} thinks {staff} need a proper break room.",
	"{who} wrote a long email about the bins at {site}.",
	"{who} noticed a crack in the floor near {slot} {n} at {site}.",
	"{who} wants a second kettle for {site}.",
	"{who} sorted the lost property box at {site}, mostly gloves.",
	"{who} suggested a summer open day at {site}.",
	"{who} asked about borrowing the trolley from {site} for the weekend.",
	"{who} was on the early shift at {site} and saw a fox outside.",
	"{who} spent the afternoon at {site} chasing a missing invoice.",
	"{who} rearranged the cupboard at {site} and now nobody can find anything.",
	"{who} told me {staff} at {site} are short of hands on Thursdays.",
	"{who} put up a poster at {site} about the quiz night.",
}
