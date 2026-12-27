package longmemeval

import (
	"testing"
)

func TestSelectionRejectsMalformedDataset(t *testing.T) {
	profile := loadTestProfile(t)
	valid := syntheticCases(profile.CasesPerCapability + 1)
	tests := map[string][]Case{
		"empty":        nil,
		"empty id":     append(valid, Case{QuestionType: "multi-session"}),
		"duplicate":    append(valid, valid[0]),
		"unknown type": append(valid, Case{QuestionID: "unknown", QuestionType: "secret-type"}),
	}
	for name, cases := range tests {
		t.Run(name, func(t *testing.T) {
			if _, err := Select(profile, cases); err == nil {
				t.Fatal("malformed dataset accepted")
			}
		})
	}
}

func TestSelectionRejectsEveryUnderfilledStratum(t *testing.T) {
	base := loadTestProfile(t)
	for _, missing := range Capabilities() {
		t.Run(string(missing), func(t *testing.T) {
			cases := syntheticCases(base.CasesPerCapability)
			filtered := make([]Case, 0, len(cases)-1)
			removed := false
			for _, item := range cases {
				capability, err := capabilityForCase(item)
				if err != nil {
					t.Fatal(err)
				}
				if capability == missing && !removed {
					removed = true
					continue
				}
				filtered = append(filtered, item)
			}
			if _, err := Select(base, filtered); err == nil {
				t.Fatal("underfilled stratum accepted")
			}
		})
	}
}
