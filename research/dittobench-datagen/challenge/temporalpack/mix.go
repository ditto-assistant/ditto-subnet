package temporalpack

import (
	"fmt"
	"strings"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
)

// Step is one point of the waymark lineage: the dials and the families dealt.
type Step struct {
	Name     string
	Config   Config
	Families []Family
	// Variants, when set, are dealt one per family turn (cases i with the same
	// i / len(Families) share one), so over len(Families)*len(Variants) cases
	// every family meets every variant. Each changes a copy of Config for its
	// cases alone; look-alikes cycle through them too, so they keep looking
	// like the cases.
	Variants []Variant
}

// Variant is one per-case change to a step's Config.
type Variant struct {
	Name string
	Set  func(*Config)
}

// with returns cfg changed by v (cfg itself is not touched).
func (v Variant) with(cfg Config) Config {
	if v.Set != nil {
		v.Set(&cfg)
	}
	return cfg
}

// Build fills a Builder for the request with the step's families. Families are
// dealt in turn; themes rotate every full turn so each theme gets every
// family. After the cases, other cases' golds are declared as distractors,
// look-alikes and small talk fill the haystack to its budget, and the case
// order is shuffled so neighbouring cases do not share a family.
func Build(req challenge.GenerateRequest, s Step) (*Builder, []*Draft) {
	b := NewBuilder(req)
	cfg := s.Config
	b.Cfg = cfg
	order := b.Rng.Perm(len(themes))
	nt := cfg.Themes
	if nt <= 0 || nt > len(themes) {
		nt = len(themes)
	}
	ths := make([]*Theme, nt)
	for i := range ths {
		ths[i] = themes[order[i]]
	}
	var drafts []*Draft
	for i := 0; len(drafts) < req.Cases; i++ {
		fam := s.Families[i%len(s.Families)]
		// Turn r deals family f the theme r+f, so every family meets every
		// theme equally often.
		t := ths[(i/len(s.Families)+i%len(s.Families))%nt]
		var d *Draft
		if len(s.Variants) > 0 {
			v := s.Variants[(i/len(s.Families))%len(s.Variants)]
			vc := v.with(cfg)
			b.Cfg = vc
			d = fam(b, t, &vc, i)
			b.Cfg = cfg
			d.Variant = v.Name
		} else {
			d = fam(b, t, &cfg, i)
		}
		d.Case.ID = fmt.Sprintf("c%02d", len(drafts)+1)
		drafts = append(drafts, d)
	}
	if cfg.NoMarks {
		// Every item question, not only Trail's, so the wording names no family.
		r := strings.NewReplacer(
			"not its number or the lot it came from", "not its number, its lot or a mark on it",
			"not its number or its lot", "not its number, its lot or a mark on it",
			"not their numbers or lots", "not their numbers, lots or marks",
		)
		for _, d := range drafts {
			d.Case.Question = r.Replace(d.Case.Question)
		}
	}
	var own [][]string
	if cfg.CrossOnly {
		// Look-alike records stay in memory (they hold the search barrier), but
		// only other cases' golds are declared: a reply with one right item and
		// one look-alike then earns half credit instead of zero.
		own = make([][]string, len(drafts))
		for k, d := range drafts {
			if d.Fixed {
				continue
			}
			own[k] = d.Case.DistractorAnswers
			d.Case.DistractorAnswers = nil
		}
	}
	crossDistract(b, drafts, cfg.Cross)
	for k, d := range drafts {
		// A case with no other case of its theme and kind (small packs) keeps
		// one of its own declared values: the contract's memory-dump rule needs
		// a declared value that is itself in memory.
		if own != nil && len(d.Case.DistractorAnswers) == 0 && len(own[k]) > 0 {
			d.Case.DistractorAnswers = own[k][len(own[k])-1:]
		}
	}
	if cfg.Lookalikes > 0 {
		// Leave room for at least two chatter pairs per case.
		lookalikes(b, ths, cfg.Lookalikes*len(drafts), cfg.MaxPairs-2*len(drafts), s.Variants)
		b.Cfg = cfg
	}
	per := cfg.FactsPerMsg
	if per < 1 {
		per = 1
	}
	b.Flush(per, cfg.Bury)
	target := cfg.Chatter * len(drafts)
	for k := 0; k < target && b.Pairs() < cfg.MaxPairs && b.Chars < cfg.MaxChars; k++ {
		cb := cfg.ChatterBury
		if cb <= 0 {
			cb = cfg.Bury
		}
		b.Chatter(ths[k%nt], 1, cb)
	}
	perm := b.Rng.Perm(len(drafts))
	for _, i := range perm {
		b.Add(drafts[i].Case)
	}
	return b, drafts
}

// crossDistract declares up to n other cases' golds of the same theme and
// kind as distractors, preferring cases at the same site. Those values are in
// memory, attached to other things, so naming one is a wrong answer.
func crossDistract(b *Builder, drafts []*Draft, n int) {
	if n <= 0 {
		return
	}
	for _, d := range drafts {
		if d.Fixed {
			continue
		}
		var near, far []string
		for _, o := range drafts {
			if o == d || o.Theme != d.Theme || o.Kind != d.Kind {
				continue
			}
			if d.Site != "" && o.Site == d.Site {
				near = append(near, o.Golds...)
			} else {
				far = append(far, o.Golds...)
			}
		}
		b.Rng.Shuffle(len(near), func(i, j int) { near[i], near[j] = near[j], near[i] })
		b.Rng.Shuffle(len(far), func(i, j int) { far[i], far[j] = far[j], far[i] })
		cands := append(near, far...)
		added := 0
		for _, v := range cands {
			if added == n || len(d.Case.DistractorAnswers) >= challenge.MaxDistractors {
				break
			}
			d.Case.DistractorAnswers = append(d.Case.DistractorAnswers, v)
			added++
		}
	}
}
