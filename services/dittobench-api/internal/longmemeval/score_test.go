package longmemeval

import (
	"testing"
)

func TestAggregateRejectsBadOutcomeCardinality(t *testing.T) {
	profile, selection := selectFixture(t)
	valid := balancedOutcomes(selection, profile.CasesPerCapability/2)
	tests := map[string][]Outcome{
		"missing":    valid[:len(valid)-1],
		"duplicate":  append(append([]Outcome(nil), valid...), valid[0]),
		"unexpected": append(append([]Outcome(nil), valid...), Outcome{QuestionID: "unexpected"}),
	}
	for name, outcomes := range tests {
		t.Run(name, func(t *testing.T) {
			if _, err := Aggregate(selection, outcomes); err == nil {
				t.Fatal("bad outcomes accepted")
			}
		})
	}
}

func TestAggregateRejectsMalformedSelection(t *testing.T) {
	profile, selection := selectFixture(t)
	outcomes := balancedOutcomes(selection, profile.CasesPerCapability/2)
	tests := map[string]func(*Selection){
		"empty":          func(s *Selection) { s.Cases = nil },
		"invalid digest": func(s *Selection) { s.CaseSetDigest = "bad" },
		"duplicate case": func(s *Selection) { s.Cases[1].QuestionID = s.Cases[0].QuestionID },
		"missing capability": func(s *Selection) {
			for index := range s.Cases {
				if s.Cases[index].Capability == CapabilityAbstention {
					s.Cases[index].Capability = CapabilityPreference
				}
			}
		},
	}
	for name, mutate := range tests {
		t.Run(name, func(t *testing.T) {
			changed := selection
			changed.Cases = append([]SelectedCase(nil), selection.Cases...)
			mutate(&changed)
			if _, err := Aggregate(changed, outcomes); err == nil {
				t.Fatal("malformed selection accepted")
			}
		})
	}
}
