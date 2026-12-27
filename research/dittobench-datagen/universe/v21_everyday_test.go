package universe

import (
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// TestV21PeopleNeverShareAnAnswer sweeps enough seeds that a drawn first name
// used to land on an answer ("Olive" the person, "Olive" the puppy), which
// leaked the answer in the question or made generation fail for that seed.
func TestV21PeopleNeverShareAnAnswer(t *testing.T) {
	world := GenerateForVersion(1, 3, protocol.BenchVersionV21)
	failed := 0
	for seed := int64(1); seed <= 3000; seed++ {
		cases, err := GenerateV21Everyday(seed, world, 42)
		if err != nil {
			failed++
			if failed <= 3 {
				t.Errorf("seed %d: %v", seed, err)
			}
			continue
		}
		for _, c := range cases {
			// Constraints end with the two people; the values come first.
			n := len(c.Plan.Constraints)
			for _, person := range c.Plan.Constraints[n-2:] {
				for _, value := range c.Plan.Constraints[:n-2] {
					if strings.EqualFold(person, value) {
						failed++
						if failed <= 3 {
							t.Errorf("seed %d %s: %q is both a person and a value", seed, c.Family, person)
						}
					}
				}
			}
		}
	}
	if failed > 0 {
		t.Fatalf("%d collisions in 3000 seeds", failed)
	}
}
