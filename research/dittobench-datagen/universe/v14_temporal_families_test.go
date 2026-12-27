package universe

import (
	"regexp"
	"sort"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// v14TemporalGroups replays the v14 business draw for seed and returns each
// group with its rendered base and counterfactual members, in generation
// order. renderV13Member draws no names, so a fresh draw state reproduces the
// generator's groups exactly.
type v14RenderedGroup struct {
	group         int
	g             v13Group
	base, counter v13Member
}

func v14TemporalGroups(t *testing.T, seed int64, groups int) []v14RenderedGroup {
	t.Helper()
	schema := generateV13Schema(seed)
	d := newV13Draws(seed, "business", protocol.BenchVersionV14)
	out := make([]v14RenderedGroup, 0, groups)
	for group := 0; group < groups; group++ {
		g := d.drawGroup(group)
		out = append(out, v14RenderedGroup{
			group:   group,
			g:       g,
			base:    renderV13Member(d, schema, group, 0, g, false),
			counter: renderV13Member(d, schema, group, 0, g, true),
		})
	}
	return out
}

// v14GradeMember grades reply text against a member as a v14 case.
func v14GradeMember(m v13Member, reply string) float64 {
	mc := protocol.MemoryCase{
		BenchVersion:      protocol.BenchVersionV14,
		QuestionType:      V13ProgramQuestionType,
		Question:          m.Question,
		ExpectedAnswer:    m.Expected,
		AnswerKind:        m.Kind,
		AcceptAny:         m.AcceptAny,
		AnswerItems:       m.Items,
		AnswerItemKinds:   m.ItemKinds,
		DistractorAnswers: m.Distractors,
		Claims:            m.Claims,
	}
	if len(m.ItemAccept) > 0 {
		mc.AnswerItemAcceptAny = m.ItemAccept
	}
	return v14GradeMemberCase(mc, reply)
}

// v14GradeMemberCase grades reply text against a memory case.
func v14GradeMemberCase(mc protocol.MemoryCase, reply string) float64 {
	return grade.Memory(mc, protocol.RunResponse{FinalText: reply}).Score
}

func v14AllRecords(m v13Member) []string {
	return append(append([]string(nil), m.Records[:]...), m.Extra...)
}

var v14RelativeDate = regexp.MustCompile(`(\d+) days (after|before) the ([a-z -]+?)[.]`)

func indexOf(list []string, v string) int {
	for i, x := range list {
		if x == v {
			return i
		}
	}
	return -1
}

// v14OracleEventOrder reads every event record of a member, resolves the
// relative dates, and returns the event names in date order.
func v14OracleEventOrder(t *testing.T, seed int64, m v13Member, s *v14Sequence) []string {
	t.Helper()
	type ev struct {
		name   string
		at     time.Time
		rel    string
		offset int
	}
	var events []ev
	for _, rec := range v14AllRecords(m) {
		name := v14RecordEvent(rec, s)
		if name == "" {
			continue
		}
		if mt := v14RelativeDate.FindStringSubmatch(rec); mt != nil {
			days, _ := strconv.Atoi(mt[1])
			if days < 1 || days > 27 {
				t.Fatalf("seed %d: relative gap %d days is outside one month: %q", seed, days, rec)
			}
			if mt[2] == "before" {
				days = -days
			}
			events = append(events, ev{name: name, rel: mt[3], offset: days})
			continue
		}
		at, ok := v14ParseRecordDate(rec)
		if !ok {
			t.Fatalf("seed %d: no date in %q", seed, rec)
		}
		events = append(events, ev{name: name, at: at})
	}
	if len(events) != len(s.Classes) {
		t.Fatalf("seed %d: parsed %d events, want %d: %q", seed, len(events), len(s.Classes), v14AllRecords(m))
	}
	for i := range events {
		if events[i].rel == "" {
			continue
		}
		found := false
		for _, a := range events {
			if a.name == events[i].rel && a.rel == "" {
				events[i].at = a.at.AddDate(0, 0, events[i].offset)
				found = true
			}
		}
		if !found {
			t.Fatalf("seed %d: relative anchor %q is not an absolutely dated event", seed, events[i].rel)
		}
	}
	sort.Slice(events, func(i, j int) bool { return events[i].at.Before(events[j].at) })
	out := make([]string, len(events))
	for i, e := range events {
		if i > 0 && !events[i-1].at.Before(e.at) {
			t.Fatalf("seed %d: two events share %s", seed, e.at.Format("2006-01-02"))
		}
		out[i] = e.name
	}
	return out
}

// v14RecordEvent returns the event a sequence record logs (not the anchor a
// relative record names), or "" for a record that logs none.
func v14RecordEvent(rec string, s *v14Sequence) string {
	for i := range s.Classes {
		c := V14SequenceEventClasses[s.Classes[i]].Canonical
		for _, form := range []string{"— " + c + " —", ": " + c + ".", "reads " + c + ".", ": " + c + ",", "reads " + c + ","} {
			if strings.Contains(rec, form) {
				return c
			}
		}
	}
	return ""
}

// v14ParseRecordDate finds the one calendar day a record states, in any of
// the year-bearing forms v14DayProse renders.
func v14ParseRecordDate(rec string) (time.Time, bool) {
	for _, re := range []struct {
		re     *regexp.Regexp
		layout func([]string) string
		form   string
	}{
		{regexp.MustCompile(`\d{4}-\d{2}-\d{2}`), func(m []string) string { return m[0] }, "2006-01-02"},
		{regexp.MustCompile(`([A-Z][a-z]+) (\d{1,2}), (\d{4})`), func(m []string) string { return m[1][:3] + " " + m[2] + " " + m[3] }, "Jan 2 2006"},
		{regexp.MustCompile(`(\d{1,2}) ([A-Z][a-z]+) (\d{4})`), func(m []string) string { return m[2][:3] + " " + m[1] + " " + m[3] }, "Jan 2 2006"},
	} {
		if m := re.re.FindStringSubmatch(rec); m != nil {
			at, err := time.Parse(re.form, re.layout(m))
			if err == nil {
				return at, true
			}
		}
	}
	return time.Time{}, false
}

// TestV14EventSequenceVariesCaseLength: the v13 business layout always had six
// pairs; v14 event-sequence cases carry one record per event, so the pair
// count varies with the seed.
func TestV14EventSequenceVariesCaseLength(t *testing.T) {
	sizes := map[int]bool{}
	for seed := int64(1); seed <= 60; seed++ {
		cases, err := GenerateV13ProgramsForVersion(seed, 28, protocol.BenchVersionV14)
		if err != nil {
			t.Fatal(err)
		}
		for i, c := range cases {
			if V14FamilyOf(seed, i) == V13FamilyLatestEvent {
				sizes[len(c.Pairs)] = true
				if len(c.Pairs) != len(c.Plan.RequiredPairIDs) {
					t.Fatalf("seed %d case %d: %d pairs but %d required ids", seed, i, len(c.Pairs), len(c.Plan.RequiredPairIDs))
				}
			}
		}
	}
	if len(sizes) < 3 {
		t.Fatalf("event-sequence pair counts %v do not vary", sizes)
	}
}
