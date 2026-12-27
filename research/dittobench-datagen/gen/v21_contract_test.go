package gen

import (
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/datagen"
	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
	"github.com/ditto-assistant/dittobench-datagen/universe"
)

// v21KnownVectorWant is the staged v21 datagen-half vector (seed 123456789,
// full profile, public surface salt 0).
const v21KnownVectorWant = "13eeca64d2cfbf533fb1299096b78a1235efde6177171065418e22ad850af3bf"

func TestV21KnownVector(t *testing.T) {
	if protocol.SupportedBenchVersion(protocol.BenchVersionV21) || !protocol.StagedBenchVersion(protocol.BenchVersionV21) {
		t.Fatal("v21 must stay staged: generatable, never scored")
	}
	prof, _ := ProfileForVersion("full", protocol.BenchVersionV21)
	a, err := GenerateDataset(123456789, prof, protocol.BenchVersionV21)
	if err != nil {
		t.Fatal(err)
	}
	digest, _, err := a.SHA256Hex()
	if err != nil {
		t.Fatal(err)
	}
	if len(a.ToolCases) != 50 || len(a.MemoryCases) != 125 {
		t.Fatalf("v21: %d tool + %d memory cases, want 50 + 125", len(a.ToolCases), len(a.MemoryCases))
	}
	if digest != v21KnownVectorWant {
		t.Fatalf("v21 known vector: got %s, want %s", digest, v21KnownVectorWant)
	}
	if !strings.Contains(readFile(t, "../docs/bench-v21-everyday-use.md"), v21KnownVectorWant) {
		t.Fatal("the v21 doc does not publish the pinned vector")
	}
}

// TestV21EverydayCasesGradeHonestly runs every topic through the production
// grader: the right answer passes, the look-alike and a non-answer fail, and
// the question gives nothing away.
func TestV21EverydayCasesGradeHonestly(t *testing.T) {
	const everyTopic = 42
	for seed := int64(1); seed <= 25; seed++ {
		scale, _ := v8WorldProfile(V21FullEnvelope.Total())
		world := universe.GenerateForVersion(seed, scale, protocol.BenchVersionV21)
		cases, err := universe.GenerateV21Everyday(seed, world, everyTopic)
		if err != nil {
			t.Fatalf("seed %d: %v", seed, err)
		}
		ids, asked := map[string]bool{}, map[string]bool{}
		for _, c := range cases {
			mc := c.Plan.Case
			if ids[mc.ID] || asked[mc.Question] {
				t.Fatalf("seed %d: repeated case %q", seed, mc.Question)
			}
			ids[mc.ID], asked[mc.Question] = true, true
			if got := grade.Memory(mc, v19Reply(mc.ExpectedAnswer)); got.Score < 1 {
				t.Fatalf("seed %d %s: right answer %q scored %v (%v)", seed, c.Family, mc.ExpectedAnswer, got.Score, got.Notes)
			}
			for _, wrong := range append([]string{"I don't have that saved"}, mc.DistractorAnswers...) {
				if got := grade.Memory(mc, v19Reply(wrong)); got.Score >= 0.5 {
					t.Fatalf("seed %d %s: %q passed with %v", seed, c.Family, wrong, got.Score)
				}
			}
			for _, pair := range c.Pairs {
				if strings.ContainsAny(pair.Prompt+pair.Response+mc.Question, "{}") {
					t.Fatalf("seed %d %s: unfilled template in %q", seed, c.Family, pair.Prompt)
				}
			}
			if c.Family == universe.V21EverydayYouSaid {
				for _, pair := range c.Pairs {
					if strings.Contains(pair.Prompt, mc.ExpectedAnswer) {
						t.Fatalf("seed %d: you-said answer %q is in the user's own words", seed, mc.ExpectedAnswer)
					}
				}
			}
		}
	}
}

func TestV21MixAndToolQuotas(t *testing.T) {
	gate := MixGateForVersion(protocol.BenchVersionV21)
	prof, _ := ProfileForVersion("full", protocol.BenchVersionV21)
	for _, seed := range []int64{1001, 2002, 3003, 4004, 5005, 6006, 7007, 8008} {
		a, err := GenerateDataset(seed, prof, protocol.BenchVersionV21)
		if err != nil {
			t.Fatalf("seed %d: %v", seed, err)
		}
		audit, err := AuditMix(a)
		if err != nil {
			t.Fatalf("seed %d audit: %v", seed, err)
		}
		if v := audit.Summarize(gate).Violations; len(v) > 0 {
			t.Errorf("seed %d mix gate: %v", seed, v)
		}
		for _, slot := range V13SlotOrder {
			if audit.Slots[slot] != V21FullEnvelope.slot(slot) {
				t.Errorf("seed %d slot %s: %d, want %d", seed, slot, audit.Slots[slot], V21FullEnvelope.slot(slot))
			}
		}
		everyday, prompts, ids := 0, map[string]bool{}, map[string]bool{}
		for _, tc := range a.ToolCases {
			if ids[tc.ID] {
				t.Errorf("seed %d: duplicate tool case id", seed)
			}
			ids[tc.ID] = true
			if datagen.IsV21Everyday(tc.Category) {
				everyday++
				if prompts[tc.Prompt] {
					t.Errorf("seed %d: repeated everyday request %q", seed, tc.Prompt)
				}
				prompts[tc.Prompt] = true
			}
		}
		if everyday != datagen.V21EverydayToolCases {
			t.Errorf("seed %d: %d everyday tool cases, want %d", seed, everyday, datagen.V21EverydayToolCases)
		}
	}
}

func TestV20HasNoEverydayCases(t *testing.T) {
	if V20FullEnvelope.Everyday != 0 {
		t.Fatal("the everyday slot must stay empty through v20")
	}
}
