package universe

import (
	"strings"
	"testing"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func boundedContains(text, phrase string) bool {
	for start := 0; ; {
		idx := strings.Index(text[start:], phrase)
		if idx < 0 {
			return false
		}
		idx += start
		end := idx + len(phrase)
		beforeOK := idx == 0 || !isWordByte(text[idx-1])
		afterOK := end == len(text) || !isWordByte(text[end])
		if beforeOK && afterOK {
			return true
		}
		start = idx + 1
	}
}

func isWordByte(b byte) bool {
	return (b >= 'a' && b <= 'z') || (b >= 'A' && b <= 'Z') || (b >= '0' && b <= '9')
}

func containsString(values []string, want string) bool {
	for _, v := range values {
		if v == want {
			return true
		}
	}
	return false
}

// TestV13ContractRecordTimestampsRespectAssertedDates: a record is never
// written before a day it reports as having happened, and a household note
// always precedes the plan date it schedules. The latest-event family asserts
// its three event dates (and the counterfactual's moved date) as past, so
// every one of its record timestamps lands after the latest of them; every
// other business group and every personal group mentions only plan dates,
// which all fall after the default record month.
func TestV13ContractRecordTimestampsRespectAssertedDates(t *testing.T) {
	parse := func(ts string) time.Time {
		at, err := time.Parse(time.RFC3339, ts)
		if err != nil {
			t.Fatalf("timestamp %q: %v", ts, err)
		}
		return at
	}
	for seed := int64(1); seed <= 40; seed++ {
		generated, err := GenerateV13Programs(seed, 28)
		if err != nil {
			t.Fatal(err)
		}
		d := newV13Draws(seed, "business", protocol.BenchVersionV13)
		for group := 0; group < len(V13Families); group++ {
			g := d.drawGroup(group)
			members := generated[group*4 : group*4+4]
			if members[0].Plan.Case.WritingProtected[0] != g.Alias {
				t.Fatalf("seed %d group %d: draw out of sync with generation (%q vs %q)", seed, group, members[0].Plan.Case.WritingProtected[0], g.Alias)
			}
			latest, asserted := v13LatestAssertedDate(g)
			for _, m := range members {
				for _, pair := range m.Pairs {
					at := parse(pair.Timestamp)
					if asserted {
						for _, past := range append([]v13Date{g.CounterDate}, g.Events[0].Date, g.Events[1].Date, g.Events[2].Date) {
							if !at.After(v13CalendarDate(seed, "business", group, past, true).AddDate(0, 0, 1)) {
								t.Fatalf("seed %d %s: record at %s precedes asserted event day %v (latest %v)", seed, g.Family, pair.Timestamp, past, latest)
							}
						}
						continue
					}
					if !at.Before(v13CalendarDate(seed, "business", group, g.Milestone, false)) {
						t.Fatalf("seed %d %s: record at %s is not before the planned milestone %v", seed, g.Family, pair.Timestamp, g.Milestone)
					}
				}
			}
		}
		personal, err := GenerateV13PersonalPrograms(seed, 24)
		if err != nil {
			t.Fatal(err)
		}
		pd := newV13Draws(seed, "personal", protocol.BenchVersionV13)
		domainPerm := v13Perm(seed, "personal-domains", len(V13PersonalDomains))
		for group := 0; group < 6; group++ {
			g := pd.drawPersonalGroup(group, V13PersonalDomains[domainPerm[group]])
			for _, m := range personal[group*4 : group*4+4] {
				for _, pair := range m.Pairs {
					at := parse(pair.Timestamp)
					for _, plan := range g.Dates {
						if !at.Before(v13CalendarDate(seed, "personal", group, plan, false)) {
							t.Fatalf("seed %d %s: household note at %s is not before the plan date %v", seed, g.Domain, pair.Timestamp, plan)
						}
					}
				}
			}
		}
	}
}
