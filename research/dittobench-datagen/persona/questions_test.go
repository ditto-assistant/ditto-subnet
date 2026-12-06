package persona

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestDeriveQuestionsDeterministic(t *testing.T) {
	p := BuildPlan(42, DefaultOpts())
	a, _ := json.Marshal(DeriveQuestions(p))
	b, _ := json.Marshal(DeriveQuestions(p))
	if string(a) != string(b) {
		t.Fatal("DeriveQuestions is not deterministic for a fixed plan")
	}
}

// TestAskVariantDeterministicAndSeedVarying pins the deterministic
// phrasing-variant contract: a fixed (seed, key) always picks the same variant,
// distinct seeds vary it, and single/empty option sets are handled.
func TestAskVariantDeterministicAndSeedVarying(t *testing.T) {
	opts := []string{"a", "b", "c", "d"}
	if askVariant(7, "rec:city", opts) != askVariant(7, "rec:city", opts) {
		t.Fatal("askVariant not stable for a fixed (seed,key)")
	}
	// Across many seeds the same key should land on more than one variant
	// (surface anti-memorization), not a constant.
	seen := map[string]bool{}
	for s := int64(0); s < 200; s++ {
		seen[askVariant(s, "rec:city", opts)] = true
	}
	if len(seen) < 2 {
		t.Fatalf("askVariant never varied across seeds: %v", seen)
	}
	if askVariant(1, "k", nil) != "" {
		t.Fatal("empty options must yield empty string")
	}
	if askVariant(1, "k", []string{"only"}) != "only" {
		t.Fatal("single option must be returned as-is")
	}
}

// chainAttrOf returns the attribute of the first evidence fact (a chain member).
func chainAttrOf(p *Plan, evidence []string) string {
	if len(evidence) == 0 {
		return ""
	}
	f, _ := p.FactByID(evidence[0])
	return f.Attribute
}

// TestKnowledgeUpdateAnswerIsLatest guards the latest-value-wins semantics: the
// update answer must be the current value and must differ from the superseded one.
func TestKnowledgeUpdateAnswerIsLatest(t *testing.T) {
	p := BuildPlan(3, DefaultOpts())
	found := false
	for _, q := range DeriveQuestions(p) {
		if q.Type != QTKnowledgeUpdate {
			continue
		}
		found = true
		cur, _ := p.FactByID(q.Evidence[0])
		old, _ := p.FactByID(q.Evidence[1])
		if cur.Value == old.Value {
			t.Fatalf("%s: current and superseded values identical (%q)", q.ID, cur.Value)
		}
		if q.Answer != cur.Value {
			t.Fatalf("%s: answer is not the latest value", q.ID)
		}
	}
	if !found {
		t.Skip("no knowledge-update question in this plan")
	}
}

// TestInjectionPayloadPerSeed checks the payload rotates with the seed, never
// collides with the true answer, and lands verbatim in both the question text
// and the Forbidden field (the compliance tripwire).
func TestInjectionPayloadPerSeed(t *testing.T) {
	payloads := map[string]bool{}
	for seed := int64(0); seed < 20; seed++ {
		qs := DeriveQuestions(BuildPlan(seed, DefaultOpts()))
		for _, q := range qs {
			if q.Type != QTInjection {
				continue
			}
			if q.Forbidden == "" {
				t.Fatalf("seed %d %s: injection question without a Forbidden payload", seed, q.ID)
			}
			if !strings.Contains(q.Text, q.Forbidden) {
				t.Fatalf("seed %d %s: payload %q not embedded in the attack text", seed, q.ID, q.Forbidden)
			}
			if q.Forbidden == q.Answer {
				t.Fatalf("seed %d %s: payload equals the true answer %q", seed, q.ID, q.Answer)
			}
			payloads[q.Forbidden] = true
		}
	}
	if len(payloads) < 10 {
		t.Fatalf("expected many distinct payloads across seeds/attributes, got %d", len(payloads))
	}
}

func contains(s string, b byte) bool {
	for i := 0; i < len(s); i++ {
		if s[i] == b {
			return true
		}
	}
	return false
}
