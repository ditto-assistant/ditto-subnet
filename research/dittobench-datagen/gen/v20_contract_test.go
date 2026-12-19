package gen

import (
	"regexp"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
	"github.com/ditto-assistant/dittobench-datagen/universe"
)

// v20KnownVectorWant is the v20 datagen-half vector (seed 123456789, full
// profile, public surface salt 0).
const v20KnownVectorWant = "bedd51e8cf0569e0919435edeea78b31c1787efcec48cfbeed8ea9fa6e39a142"

func TestV20KnownVector(t *testing.T) {
	if !protocol.SupportedBenchVersion(protocol.BenchVersionV20) || protocol.StagedBenchVersion(protocol.BenchVersionV20) {
		t.Fatal("v20 must be supported and no longer staged")
	}
	if protocol.CurrentBenchVersion != protocol.BenchVersionV8 {
		t.Fatal("supporting v20 must not move the preactivation default")
	}
	for _, runSize := range []string{"small", "medium", "full"} {
		v19, ok19 := ProfileForVersion(runSize, protocol.BenchVersionV19)
		v20, ok20 := ProfileForVersion(runSize, protocol.BenchVersionV20)
		if !ok19 || !ok20 || v19 != v20 {
			t.Fatalf("%s: v20 profile %+v (ok %v) differs from v19 %+v (ok %v)", runSize, v20, ok20, v19, ok19)
		}
	}
	prof, _ := ProfileForVersion("full", protocol.BenchVersionV20)
	a, err := GenerateDataset(123456789, prof, protocol.BenchVersionV20)
	if err != nil {
		t.Fatal(err)
	}
	digest, _, err := a.SHA256Hex()
	if err != nil {
		t.Fatal(err)
	}
	if a.BenchVersion != 20 || a.GeneratedAt != "2027-12-01T00:00:00Z" {
		t.Fatalf("v20 envelope: version=%d epoch=%s", a.BenchVersion, a.GeneratedAt)
	}
	if len(a.ToolCases) != 50 || len(a.MemoryCases) != 125 {
		t.Fatalf("v20 datagen half: %d tool + %d memory cases, want 50 + 125", len(a.ToolCases), len(a.MemoryCases))
	}
	if digest != v20KnownVectorWant {
		t.Fatalf("v20 known vector: got %s, want %s", digest, v20KnownVectorWant)
	}
	for _, doc := range []string{"../docs/bench-versions.md", "../README.md"} {
		if !strings.Contains(readFile(t, doc), v20KnownVectorWant) {
			t.Fatalf("%s does not publish the pinned v20 vector", doc)
		}
	}
}

// TestV20BreakersAvoidTop5CueRegexes proves that the four v20 Top-5 breaker
// families omit the closed cue-word regex triggers found in the live v19
// Top-5 audit (quartz-47 TAKES_BACK/REPLACES/STANDS_IN/TIES_NAME, marram
// handles.py, focus.py logged semicolons) while remaining 100% oracle-solvable
// and failing naive recency/first-mention shortcuts.
func TestV20BreakersAvoidTop5CueRegexes(t *testing.T) {
	takesBackRe := regexp.MustCompile(`(?i)\b(?:correcti(?:on|ng)|mistaken|my mistake|mix(?:-| )?up|scratch (?:what|that)|misspoke|strike that|was wrong)\b`)
	replacesRe := regexp.MustCompile(`(?i)\breplac\w+`)
	standsInRe := regexp.MustCompile(`(?i)\b(?:taken over|covering|covers|covered|minding|minds|minded)\b`)
	handlesRe := regexp.MustCompile(`(?i)\b(?:answers? to|goes? by|known as|nicknamed|dubbed|everyone calls|a\.k\.a\.?|aka|filed under|trading as)\b`)

	for _, seed := range []int64{101, 202, 303, 404, 505} {
		scale, _ := v8WorldProfile(V20FullEnvelope.Total())
		world := universe.GenerateForVersion(seed, scale, protocol.BenchVersionV20)
		cases, err := universe.GenerateV20Breakers(seed, world, V20FullEnvelope.V20Breakers)
		if err != nil {
			t.Fatalf("seed %d: %v", seed, err)
		}
		if len(cases) != V20FullEnvelope.V20Breakers {
			t.Fatalf("seed %d: got %d breakers, want %d", seed, len(cases), V20FullEnvelope.V20Breakers)
		}
		for _, c := range cases {
			mc := c.Plan.Case
			// Oracle answer passes the production grader.
			res := grade.Memory(mc, v19Reply(mc.ExpectedAnswer))
			if res.Score < 1.0 {
				t.Fatalf("seed %d %s: oracle scored %v (%v)", seed, c.Family, res.Score, res.Notes)
			}
			// Every distractor fails the production grader.
			for _, d := range mc.DistractorAnswers {
				if dr := grade.Memory(mc, v19Reply(d)); dr.Score >= 0.5 {
					t.Fatalf("seed %d %s: distractor %q passed with %v", seed, c.Family, d, dr.Score)
				}
			}
			// Separate sessions prevent SessionID grouping.
			seenSess := map[string]bool{}
			for _, pr := range c.Pairs {
				if seenSess[pr.SessionID] {
					t.Fatalf("seed %d %s: duplicate session_id %s", seed, c.Family, pr.SessionID)
				}
				seenSess[pr.SessionID] = true
				if strings.Count(pr.Prompt, ";") >= 3 {
					t.Fatalf("seed %d %s: note triggers semicolon heuristic: %q", seed, c.Family, pr.Prompt)
				}
				switch c.Family {
				case universe.V20BreakerImplicitRetraction:
					if takesBackRe.MatchString(pr.Prompt) || replacesRe.MatchString(pr.Prompt) {
						t.Fatalf("seed %d %s: leaked TAKES_BACK/REPLACES cue in %q", seed, c.Family, pr.Prompt)
					}
				case universe.V20BreakerImplicitAlias:
					if handlesRe.MatchString(pr.Prompt) {
						t.Fatalf("seed %d %s: leaked handles/TIES_NAME cue in %q", seed, c.Family, pr.Prompt)
					}
				case universe.V20BreakerImplicitCover:
					if standsInRe.MatchString(pr.Prompt) {
						t.Fatalf("seed %d %s: leaked STANDS_IN cue in %q", seed, c.Family, pr.Prompt)
					}
				}
			}
		}
	}
}

func TestV20MixAuditGate(t *testing.T) {
	gate := MixGateForVersion(protocol.BenchVersionV20)
	prof, _ := ProfileForVersion("full", protocol.BenchVersionV20)
	for _, seed := range []int64{1001, 2002, 3003, 4004, 5005} {
		a, err := GenerateDataset(seed, prof, protocol.BenchVersionV20)
		if err != nil {
			t.Fatalf("seed %d: %v", seed, err)
		}
		audit, err := AuditMix(a)
		if err != nil {
			t.Fatalf("seed %d audit: %v", seed, err)
		}
		if v := audit.Summarize(gate).Violations; len(v) > 0 {
			t.Fatalf("seed %d mix gate failed: %v", seed, v)
		}
		for _, slot := range V13SlotOrder {
			if audit.Slots[slot] != V20FullEnvelope.slot(slot) {
				t.Fatalf("seed %d slot %s: %d, want %d", seed, slot, audit.Slots[slot], V20FullEnvelope.slot(slot))
			}
		}
	}
}
