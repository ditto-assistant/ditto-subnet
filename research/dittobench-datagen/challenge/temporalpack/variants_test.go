package temporalpack

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
)

// TestVariantsDealEvenlyAndStayOrthogonal checks every variant step deals
// variants evenly across cases and leaves the step's base Config untouched.
func TestVariantsDealEvenlyAndStayOrthogonal(t *testing.T) {
	variantSteps := []Step{S20P, S20Q, S22P, S22, S23, Current}
	for _, step := range variantSteps {
		t.Run(step.Name, func(t *testing.T) {
			before := step.Config
			req := challenge.NewGenerateRequestFor(challenge.SeedFromInt64(19), testHotkey, 60, challenge.GradingBenchVersionV20)
			b, drafts := Build(req, step)
			n := map[string]int{}
			for _, d := range drafts {
				n[d.Variant]++
			}
			for _, v := range step.Variants {
				minExpected := len(drafts)/len(step.Variants) - len(step.Families)
				if n[v.Name] < minExpected {
					t.Errorf("step %s variant %s got %d of %d cases (min %d)", step.Name, v.Name, n[v.Name], len(drafts), minExpected)
				}
			}
			if step.Config != before || b.Cfg != before {
				t.Errorf("step %s: a variant mutated base Config", step.Name)
			}
		})
	}
}
