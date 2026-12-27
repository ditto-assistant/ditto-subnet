package temporalpack

import (
	"math/rand"
	"strconv"
	"strings"
)

// Deck deals wording variants so each is used about equally inside one pack
// and the order differs from seed to seed. Its maps are lookups only; nothing
// iterates them into the output.
type Deck struct {
	rng   *rand.Rand
	order map[string][]int
	pos   map[string]int
}

// NewDeck returns an empty deck drawing from rng.
func NewDeck(rng *rand.Rand) *Deck {
	return &Deck{rng: rng, order: map[string][]int{}, pos: map[string]int{}}
}

// Deal returns the next variant index in [0, n) for key.
func (d *Deck) Deal(key string, n int) int {
	k := key + "/" + strconv.Itoa(n)
	if d.pos[k] >= len(d.order[k]) {
		d.order[k] = d.rng.Perm(n)
		d.pos[k] = 0
	}
	i := d.order[k][d.pos[k]]
	d.pos[k]++
	return i
}

// Pick deals one of the variants for key.
func (d *Deck) Pick(key string, variants []string) string {
	return variants[d.Deal(key, len(variants))]
}

// small returns one line of small talk for a theme, with its placeholders
// filled from the theme's own sites and slot numbers.
func (b *Builder) small(t *Theme) string {
	if b.Rng.Intn(3) == 0 {
		return commonSmall[b.Rng.Intn(len(commonSmall))]
	}
	s := t.Small[b.Rng.Intn(len(t.Small))]
	return fill(s,
		"{site}", t.Sites[b.Rng.Intn(len(t.Sites))],
		"{slot}", t.Slot,
		"{n}", strconv.Itoa(2+b.Rng.Intn(78)),
	)
}

// Message writes one user message that carries facts. With bury > 0 the
// facts sit inside that many lines of small talk on each side, at a random
// position, and the message ends with an unrelated request; the reply answers
// the request and restates nothing. With bury == 0 the facts are the whole
// message and the reply is a short acknowledgement.
func (b *Builder) Message(t *Theme, bury int, facts ...string) (string, string) {
	if bury <= 0 {
		return strings.Join(facts, " "), b.Deck.Pick("ack", acks)
	}
	var lines []string
	lines = append(lines, openers[b.Rng.Intn(len(openers))])
	before := 1 + b.Rng.Intn(bury)
	after := 1 + b.Rng.Intn(bury)
	seen := map[string]bool{}
	add := func(n int) {
		for i := 0; i < n; i++ {
			s := b.small(t)
			for tries := 0; seen[s] && tries < 6; tries++ {
				s = b.small(t)
			}
			seen[s] = true
			lines = append(lines, s)
		}
	}
	add(before)
	lines = append(lines, facts...)
	add(after)
	ask := b.Rng.Intn(len(t.Asks))
	lines = append(lines, t.Asks[ask])
	return strings.Join(lines, " "), t.Replies[ask]
}

// Chatter seeds n pairs of small talk with no facts in them, spread over the
// waves, so a theme's sites and slots are mentioned far more often than any
// one case mentions them.
func (b *Builder) Chatter(t *Theme, n, bury int) {
	for i := 0; i < n; i++ {
		var lines []string
		lines = append(lines, openers[b.Rng.Intn(len(openers))])
		k := 2 + b.Rng.Intn(2*bury+2)
		fresh := b.freshLines(t)
		for j := 0; j < k; j++ {
			lines = append(lines, fresh())
		}
		ask := b.Rng.Intn(len(t.Asks))
		lines = append(lines, t.Asks[ask])
		b.Say(b.Rng.Intn(Waves), strings.Join(lines, " "), t.Replies[ask])
	}
}

var acks = []string{
	"Got it, noted.", "Thanks, I've written that down.", "Okay, logged.", "Noted.",
	"Understood, I'll remember that.", "Thanks for the update.", "Okay, saved.", "Got it.",
}
