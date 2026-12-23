package temporalpack

import (
	"regexp"
	"sort"
	"strings"
	"testing"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
)

// TestVanRunShape checks every VanRun case of a production-size pack: the run
// is opener, regular's thing, van thing, minutes apart in one stretch; the
// return note comes after the run and names only what its VanBack level allows;
// only the regular's thing is declared; the run lines after the opener never
// name the event; the gold things are never said to come back.
func TestVanRunShape(t *testing.T) {
	for _, step := range []Step{S21B, S22P, S22, S23, Current} {
		t.Run(step.Name, func(t *testing.T) {
			req := challenge.NewGenerateRequestFor(challenge.SeedFromInt64(11), testHotkey, 70, challenge.GradingBenchVersionV20)
			b, drafts := Build(req, step)
			pack := b.Pack(req, GeneratorName, GeneratorVersion)
			type seen struct {
				at     time.Time
				prompt string
				pos    int
			}
			pairs := map[string]seen{}
			pos := 0
			for _, w := range pack.MemoryWaves {
				for _, p := range w.Pairs {
					at, err := time.Parse(time.RFC3339, p.Timestamp)
					if err != nil {
						t.Fatal(err)
					}
					pairs[p.PairID] = seen{at, p.Prompt, pos}
					pos++
				}
			}
			byQ := map[string]challenge.Case{}
			for _, c := range pack.Cases {
				byQ[c.Question] = c
			}
			n := 0
			for _, d := range drafts {
				if !d.Fixed {
					continue
				}
				n++
				c, ok := byQ[d.Case.Question]
				if !ok {
					t.Fatalf("draft %s not in pack", d.Case.ID)
				}
				event := eventOf(t, c.Question)
				decl := c.DistractorAnswers
				if len(decl) != 1 {
					t.Fatalf("%s: declared %v, want the regular's thing only", c.ID, decl)
				}
				gold := c.AnswerItems
				var evs []seen
				for _, id := range c.EvidencePairIDs {
					evs = append(evs, pairs[id])
				}
				sort.Slice(evs, func(i, j int) bool { return evs[i].pos < evs[j].pos })
				back := evs[len(evs)-1]
				var open, dec, it, plain []seen
				for _, s := range evs[:len(evs)-1] {
					hasGold := strings.Contains(s.prompt, gold[0]) || strings.Contains(s.prompt, gold[1])
					switch {
					case strings.Contains(s.prompt, decl[0]):
						dec = append(dec, s)
					case strings.Contains(s.prompt, event) && hasGold:
						plain = append(plain, s)
					case strings.Contains(s.prompt, event):
						open = append(open, s)
					case hasGold:
						it = append(it, s)
					}
				}
				if len(open) != 1 || len(dec) != 1 || len(it) != 1 || len(plain) != 1 {
					t.Fatalf("%s: evidence roles open %d decoy %d item %d plain %d", c.ID, len(open), len(dec), len(it), len(plain))
				}
				if dec[0].pos != open[0].pos+1 || it[0].pos != dec[0].pos+1 {
					t.Errorf("%s: run not one stretch (%d %d %d)", c.ID, open[0].pos, dec[0].pos, it[0].pos)
				}
				for _, g := range []time.Duration{dec[0].at.Sub(open[0].at), it[0].at.Sub(dec[0].at)} {
					if g < time.Minute || g > 4*time.Minute {
						t.Errorf("%s: run gap %v", c.ID, g)
					}
				}
				if !back.at.After(it[0].at) {
					t.Errorf("%s: return note before the run", c.ID)
				}
				for _, s := range []seen{dec[0], it[0]} {
					if strings.Contains(s.prompt, event) {
						t.Errorf("%s: a run line names the event", c.ID)
					}
				}
				if strings.Contains(back.prompt, gold[0]) || strings.Contains(back.prompt, gold[1]) {
					t.Errorf("%s: return note names a gold thing: %q", c.ID, back.prompt)
				}
				code := codeRE.FindString(dec[0].prompt)
				names, hasEvent := strings.Contains(back.prompt, decl[0]), strings.Contains(back.prompt, event)
				switch d.Variant {
				case "back-code":
					if code == "" || !strings.Contains(back.prompt, code) || names || hasEvent {
						t.Errorf("%s (%s): run line %q, return note %q", c.ID, d.Variant, dec[0].prompt, back.prompt)
					}
				case "back-item":
					if !names || hasEvent || code != "" {
						t.Errorf("%s (%s): return note %q", c.ID, d.Variant, back.prompt)
					}
				case "back-event":
					if names || !hasEvent || code != "" {
						t.Errorf("%s (%s): return note %q", c.ID, d.Variant, back.prompt)
					}
				case "back-kind":
					if names || hasEvent || code != "" || !strings.Contains(back.prompt, " "+eventKindOf(event)) {
						t.Errorf("%s (%s): return note %q", c.ID, d.Variant, back.prompt)
					}
				case "back-para", "back-para-b":
					k := eventKindOf(event)
					if names || hasEvent || code != "" || strings.Contains(back.prompt, k) || !strings.Contains(back.prompt, kindInOtherWords[k]) {
						t.Errorf("%s (%s): return note %q", c.ID, d.Variant, back.prompt)
					}
				case "back-noun", "back-noun-b":
					hn := headNoun(decl[0])
					if names || hasEvent || code != "" || !strings.Contains(strings.ToLower(back.prompt), "the "+hn) ||
						headNoun(gold[0]) == hn || headNoun(gold[1]) == hn {
						t.Errorf("%s (%s): return note %q, gold %v", c.ID, d.Variant, back.prompt, gold)
					}
				default:
					if names || hasEvent || code != "" || !strings.Contains(back.prompt, "sign") {
						t.Errorf("%s (%s): return note %q", c.ID, d.Variant, back.prompt)
					}
				}
			}
			if n != 70 {
				t.Errorf("%d VanRun cases in 70, want 70", n)
			}
		})
	}
}

// codeRE finds a thing's code ("KN-4412") in a run line.
var codeRE = regexp.MustCompile(`\b[A-Z][A-Z0-9]*-[0-9]{4}\b`)

func eventOf(t *testing.T, q string) string {
	t.Helper()
	for _, k := range eventKinds {
		if i := strings.Index(q, " "+k); i > 0 {
			j := strings.LastIndex(strings.ToLower(q[:i]), "the ")
			if j >= 0 {
				return q[j+4 : i+1+len(k)]
			}
		}
	}
	t.Fatalf("no event in %q", q)
	return ""
}

// TestEventWordsAreOwn checks no event place word is in any other pool's text.
func TestEventWordsAreOwn(t *testing.T) {
	var others []string
	for _, th := range themes {
		others = append(others, th.Sites...)
		others = append(others, th.Rooms...)
		others = append(others, th.Mods...)
		others = append(others, th.Bases...)
	}
	others = append(others, lotStems...)
	others = append(others, people...)
	others = append(others, staffNames...)
	all := strings.ToLower(strings.Join(others, " | "))
	for _, p := range eventPlaces {
		for _, w := range strings.Fields(p) {
			if strings.Contains(all, strings.ToLower(w)) {
				t.Errorf("event place word %q is in another pool", w)
			}
		}
	}
}

// TestVanLadderCrowding checks the regular groups on S22 and Current (S24):
// each group has its own two regulars, mention counts match the configured
// crowding bands, and every regular's return note comes after every run line
// that signs an item out to them.
func TestVanLadderCrowding(t *testing.T) {
	for _, step := range []Step{S22, Current} {
		t.Run(step.Name, func(t *testing.T) {
			req := challenge.NewGenerateRequestFor(challenge.SeedFromInt64(11), testHotkey, 70, challenge.GradingBenchVersionV20)
			b, drafts := Build(req, step)
			pack := b.Pack(req, GeneratorName, GeneratorVersion)
			if len(b.regulars) != vanPerGroup*len(vanCrowd) {
				t.Fatalf("%d regulars, want %d", len(b.regulars), vanPerGroup*len(vanCrowd))
			}
			type note struct {
				at     time.Time
				prompt string
			}
			var notes []note
			byID := map[string]note{}
			for _, w := range pack.MemoryWaves {
				for _, p := range w.Pairs {
					at, err := time.Parse(time.RFC3339, p.Timestamp)
					if err != nil {
						t.Fatal(err)
					}
					n := note{at, p.Prompt}
					notes = append(notes, n)
					byID[p.PairID] = n
				}
			}
			named := map[string]*regexp.Regexp{}
			for _, r := range b.regulars {
				named[r] = regexp.MustCompile(`\b` + regexp.QuoteMeta(r) + `\b`)
			}
			byQ := map[string]challenge.Case{}
			for _, c := range pack.Cases {
				byQ[c.Question] = c
			}
			groupOf := map[string]string{}
			lastRun := map[string]time.Time{}
			backAt := map[string]time.Time{}
			for _, d := range drafts {
				if !d.Fixed {
					continue
				}
				c := byQ[d.Case.Question]
				var reg string
				var run, back time.Time
				for _, id := range c.EvidencePairIDs {
					n := byID[id]
					if n.at.After(back) {
						back = n.at
					}
					if !strings.Contains(n.prompt, c.DistractorAnswers[0]) {
						continue
					}
					for r, re := range named {
						if re.MatchString(n.prompt) {
							reg, run = r, n.at
						}
					}
				}
				if reg == "" {
					t.Fatalf("%s: no regular in the run line", c.ID)
				}
				if g, ok := groupOf[reg]; ok && g != d.Variant {
					t.Errorf("regular %s in groups %s and %s", reg, g, d.Variant)
				}
				groupOf[reg] = d.Variant
				if run.After(lastRun[reg]) {
					lastRun[reg] = run
				}
				if !strings.HasPrefix(d.Variant, "back-") || d.Variant == "back-blanket" {
					if at, ok := backAt[reg]; ok && !at.Equal(back) {
						t.Errorf("regular %s: two return notes (%v, %v)", reg, at, back)
					}
					backAt[reg] = back
				}
			}
			perGroup := map[string][]int{}
			for _, r := range b.regulars {
				g, ok := groupOf[r]
				if !ok {
					t.Errorf("regular %s has no case", r)
					continue
				}
				n := 0
				for _, x := range notes {
					if named[r].MatchString(x.prompt) {
						n++
					}
				}
				perGroup[g] = append(perGroup[g], n)
				if at, ok := backAt[r]; ok && !at.After(lastRun[r]) {
					t.Errorf("regular %s: return note at %v, last run line at %v", r, at, lastRun[r])
				}
			}
			want := map[string][2]int{
				"crowd-busy":     {80, 140},
				"crowd-middling": {30, 70},
				"crowd-quiet":    {8, 30},
				"back-kind":      {30, 70},
				"back-noun":      {30, 70},
				"back-noun-b":    {30, 70},
				"back-para":      {30, 70},
				"back-para-b":    {30, 70},
			}
			for g, ns := range perGroup {
				if len(ns) != vanPerGroup {
					t.Errorf("group %s has %d regulars, want %d", g, len(ns), vanPerGroup)
				}
				for _, n := range ns {
					if n < want[g][0] || n > want[g][1] {
						t.Errorf("group %s: a regular is named in %d notes, want %d-%d", g, n, want[g][0], want[g][1])
					}
				}
			}
		})
	}
}

// linkWords are the small words a search drops; they may appear anywhere.
var linkWords = map[string]bool{"a": true, "an": true, "the": true, "of": true, "for": true, "at": true, "on": true, "in": true, "under": true}

// TestKindsInOtherWordsShareNoWord checks every event kind has paraphrased
// wording that shares no content word (nor prefix) with any kind's name.
func TestKindsInOtherWordsShareNoWord(t *testing.T) {
	var kindWords []string
	for _, k := range eventKinds {
		kindWords = append(kindWords, strings.Fields(strings.ReplaceAll(k, "-", " "))...)
	}
	for _, k := range eventKinds {
		p, ok := kindInOtherWords[k]
		if !ok {
			t.Errorf("kind %q has no other words", k)
			continue
		}
		for _, w := range strings.Fields(strings.ReplaceAll(strings.ToLower(p), "-", " ")) {
			w = strings.TrimSuffix(strings.TrimSuffix(w, "'s"), "'")
			if linkWords[w] {
				continue
			}
			for _, kw := range kindWords {
				if w == kw || strings.HasPrefix(w, kw) || strings.HasPrefix(kw, w) {
					t.Errorf("kind %q: %q shares %q with a kind", k, p, kw)
				}
			}
		}
	}
}
