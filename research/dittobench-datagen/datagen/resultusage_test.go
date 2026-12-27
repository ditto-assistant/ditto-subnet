package datagen

import (
	"math/rand"
	"testing"
)

// Determinism: result-usage prompt (needle subject) is fixed by the seed.
func TestResultUsageDeterministic(t *testing.T) {
	const seed = 99
	a := GenerateCases(rand.New(rand.NewSource(seed)), seed, len(categories)*2)
	b := GenerateCases(rand.New(rand.NewSource(seed)), seed, len(categories)*2)
	for i := range a {
		if a[i].Prompt != b[i].Prompt || a[i].ID != b[i].ID {
			t.Fatalf("case %d not deterministic: %q vs %q", i, a[i].Prompt, b[i].Prompt)
		}
	}
}
