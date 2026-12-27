package universe

import (
	"regexp"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// ── SN-356: multi-step process ──────────────────────────────────────────────

var v14PlanStep = regexp.MustCompile(`\((\d)\) (.+?), \S+ ([A-Z][^;.]+)`)

// v14ProcessOracle folds the rendered records of a process member: it reads
// the ordered plan, applies every closure, early finish, reopen and
// reassignment in story order, and returns the first open step and its owner.
func v14ProcessOracle(t *testing.T, m v13Member, p *v14Process) (string, string) {
	t.Helper()
	records := v14AllRecords(m)
	type step struct{ name, owner, done string }
	var steps []step
	for _, mt := range v14PlanStep.FindAllStringSubmatch(records[0], -1) {
		steps = append(steps, step{name: mt[2], owner: strings.TrimSpace(mt[3])})
	}
	if len(steps) != len(p.Steps) {
		t.Fatalf("plan record lists %d steps, want %d: %q", len(steps), len(p.Steps), records[0])
	}
	for i := range steps {
		for _, c := range V14ProcessStepClasses {
			if c.Canonical == steps[i].name {
				steps[i].done = c.Done
			}
		}
	}
	closed := make([]bool, len(steps))
	for _, rec := range records[1:] {
		for i, s := range steps {
			switch {
			case strings.Contains(rec, "is under way") || strings.Contains(rec, "has started to"):
				// Started but still open: no state change.
			case strings.Contains(rec, s.done):
				closed[i] = true
			case strings.Contains(rec, "step to "+s.name) && (strings.Contains(rec, "reopened") || strings.Contains(rec, "open again")):
				closed[i] = false
			case strings.Contains(rec, "step to "+s.name) && (strings.Contains(rec, "dropped") || strings.Contains(rec, "skipping")):
				closed[i] = true
			case strings.Contains(rec, "step to "+s.name) && (strings.Contains(rec, "takes over") || strings.Contains(rec, "is now")):
				for _, name := range []string{p.ReassignTo} {
					if strings.Contains(rec, name) {
						steps[i].owner = name
					}
				}
			}
		}
	}
	for i, s := range steps {
		if !closed[i] {
			return s.name, s.owner
		}
	}
	t.Fatalf("no open step: %q", records)
	return "", ""
}

func v14ProcessGroups(t *testing.T, seeds int) []v14RenderedGroup {
	t.Helper()
	var out []v14RenderedGroup
	for seed := int64(1); seed <= int64(seeds); seed++ {
		for _, rg := range v14TemporalGroups(t, seed, len(V13Families)) {
			if rg.g.Family == V13FamilyNextActionResponsible {
				out = append(out, rg)
			}
		}
	}
	return out
}

// ── SN-357: membership fold ─────────────────────────────────────────────────

func v14SchoolGroups(t *testing.T, seeds int) []struct {
	g             v13PersonalGroup
	base, counter v13Member
} {
	t.Helper()
	var out []struct {
		g             v13PersonalGroup
		base, counter v13Member
	}
	for seed := int64(1); seed <= int64(seeds); seed++ {
		d := newV13Draws(seed, "personal", protocol.BenchVersionV14)
		for group, domain := range V13PersonalDomains {
			g := d.drawPersonalGroup(group, domain)
			if domain != V13PersonalSchool {
				continue
			}
			out = append(out, struct {
				g             v13PersonalGroup
				base, counter v13Member
			}{g, renderV13PersonalMember(d, group, 0, g, false), renderV13PersonalMember(d, group, 0, g, true)})
		}
	}
	return out
}

// v14MembershipOracle folds the rendered records: the first list, then every
// removal, re-add, replacement and addition in story order. A no-op removal of
// an item never on the list changes nothing.
func v14MembershipOracle(t *testing.T, m v13Member, g v13PersonalGroup) []string {
	t.Helper()
	set := map[string]bool{}
	var order []string
	add := func(item string) {
		if _, seen := set[item]; !seen {
			order = append(order, item)
		}
		set[item] = true
	}
	records := v14AllRecords(m)
	for _, item := range g.Items[:4] {
		if !strings.Contains(records[0], item) {
			t.Fatalf("first list misses %q: %q", item, records[0])
		}
		add(item)
	}
	s := g.T14Set
	for _, rec := range records[1:] {
		switch {
		case strings.Contains(rec, "back on the list") || strings.Contains(rec, "after all"):
			add(g.Items[s.Removed])
		case strings.Contains(rec, "swap the") || strings.Contains(rec, "instead of"):
			for _, item := range g.Items[:4] {
				if strings.Contains(rec, "the "+item) {
					set[item] = false
				}
			}
			add(s.Swap)
		case strings.Contains(rec, "never"):
			// no-op
		case strings.Contains(rec, "took the") || strings.Contains(rec, "needed any more"):
			set[g.Items[s.Removed]] = false
		case strings.Contains(rec, "too") || strings.Contains(rec, "added a"):
			add(s.Added)
		}
	}
	var out []string
	for _, item := range order {
		if set[item] {
			out = append(out, item)
		}
	}
	return out
}

func v14PersonalCase(m v13Member) protocol.MemoryCase {
	return protocol.MemoryCase{BenchVersion: protocol.BenchVersionV14, QuestionType: V13PersonalQuestionType, Question: m.Question,
		ExpectedAnswer: m.Expected, AnswerKind: m.Kind, AnswerItems: m.Items, AnswerItemKinds: m.ItemKinds,
		DistractorAnswers: m.Distractors, Claims: m.Claims}
}
