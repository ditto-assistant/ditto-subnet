package universe

import (
	"fmt"
	"regexp"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// v14ChainedMember is one rendered chained member with the oracle answer the
// chain fold produced.
type v14ChainedMember struct {
	label  string
	plan   v14ChainPlan
	steps  []v14ChainStep
	member v13Member
}

func collectV14ChainedMembers(t *testing.T, seeds int) []v14ChainedMember {
	t.Helper()
	var out []v14ChainedMember
	for seed := int64(1); seed <= int64(seeds); seed++ {
		schema := generateV13Schema(seed)
		d := newV13Draws(seed, "business", protocol.BenchVersionV14)
		for group := 0; group < len(V13Families); group++ {
			g := d.drawGroup(group)
			if !v14ChainBusinessFamilies[g.Family] {
				continue
			}
			plan := drawV14ChainPlan(seed, "business", group, 4)
			for _, counter := range []bool{false, true} {
				m := renderV13Member(d, schema, group, 0, g, counter)
				out = append(out, v14ChainedMember{fmt.Sprintf("seed %d %s counter=%v", seed, g.Family, counter), plan, v14ChainSteps(plan, counter), m})
			}
		}
		pd := newV13Draws(seed, "personal", protocol.BenchVersionV14)
		for group, domain := range V13PersonalDomains {
			g := pd.drawPersonalGroup(group, domain)
			if !v14ChainPersonalDomains[domain] {
				continue
			}
			maxValues := 4
			if domain == V13PersonalMilestones {
				maxValues = 3
			}
			plan := drawV14ChainPlan(seed, "personal", group, maxValues)
			for _, counter := range []bool{false, true} {
				m := renderV13PersonalMember(pd, group, 0, g, counter)
				out = append(out, v14ChainedMember{fmt.Sprintf("seed %d %s counter=%v", seed, domain, counter), plan, v14ChainSteps(plan, counter), m})
			}
		}
	}
	return out
}

// v14CueWords are the supersession cues v13 records carry and SN-354 says
// must stop identifying the governing record.
var v14CueWords = regexp.MustCompile(`(?i)\b(now|replacing|replaces|replaced|instead|newest|governs|no longer|from now on|superseding|update|updated|revised|switched|moved to|took over|changed hands)\b`)
