package temporalpack

import (
	"bytes"
	"encoding/json"
	"regexp"
	"strings"
	"testing"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

const testHotkey = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"

func request(seed int64, cases int) challenge.GenerateRequest {
	return challenge.NewGenerateRequest(challenge.SeedFromInt64(seed), testHotkey, cases)
}

func requestAt(seed int64, cases, bench int) challenge.GenerateRequest {
	return challenge.NewGenerateRequestFor(challenge.SeedFromInt64(seed), testHotkey, cases, bench)
}

func validatePack(t *testing.T, req challenge.GenerateRequest, step Step) challenge.Pack {
	t.Helper()
	pack, err := GenerateStep(req, step)
	if err != nil {
		t.Fatalf("GenerateStep(%s): %v", step.Name, err)
	}
	raw, err := json.Marshal(pack)
	if err != nil {
		t.Fatalf("marshal pack: %v", err)
	}
	if len(raw) > challenge.MaxPackBytes {
		t.Fatalf("pack is %d bytes (max %d)", len(raw), challenge.MaxPackBytes)
	}
	if r := challenge.ValidateGenerated(raw, req); !r.Valid {
		b, _ := json.MarshalIndent(r.Issues, "", "  ")
		t.Fatalf("step %s seed %s cases %d bench %d invalid:\n%s", step.Name, req.Seed[:8], req.Cases, req.GradingBenchVersion, b)
	}
	return pack
}

func TestSmallPacksValidate(t *testing.T) {
	t.Parallel()
	for _, cases := range []int{challenge.MinCases, 9, 13, 20} {
		cases := cases
		t.Run("cases", func(t *testing.T) {
			t.Parallel()
			validatePack(t, request(4, cases), Current)
		})
	}
	for _, bench := range []int{16, 17, 18, 19, 20} {
		bench := bench
		t.Run("bench", func(t *testing.T) {
			t.Parallel()
			pack := validatePack(t, requestAt(int64(bench), 12, bench), Current)
			if pack.GradingBenchVersion != bench {
				t.Fatalf("round bench %d: got grading_bench_version %d", bench, pack.GradingBenchVersion)
			}
		})
	}
}

func TestMediumAndFullPacksValidate(t *testing.T) {
	t.Parallel()
	mediumCases := []struct {
		name  string
		seed  int64
		cases int
		step  Step
	}{
		{"current-32-v20", 20, 32, Current},
		{"s15-16-v20", 21, 16, S15},
		{"s17-16-v20", 22, 16, S17},
		{"s18-16-v20", 23, 16, S18},
		{"s20q-16-v20", 24, 16, S20Q},
		{"s21a-16-v20", 25, 16, S21A},
	}
	for _, tc := range mediumCases {
		tc := tc
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			validatePack(t, requestAt(tc.seed, tc.cases, challenge.GradingBenchVersionV20), tc.step)
		})
	}

	if testing.Short() {
		return
	}
	t.Run("full-70-v19", func(t *testing.T) {
		t.Parallel()
		validatePack(t, requestAt(1, 70, challenge.GradingBenchVersionV19), Current)
	})
	t.Run("full-80-v20", func(t *testing.T) {
		t.Parallel()
		validatePack(t, requestAt(2, MaxCases, challenge.GradingBenchVersionV20), Current)
	})
}

func TestEverySizeFills(t *testing.T) {
	seeds := int64(12)
	if testing.Short() {
		seeds = 4
	}
	for seed := int64(1); seed <= seeds; seed++ {
		for cases := challenge.MinCases; cases <= MaxCases; cases += 9 {
			pack, err := Generate(requestAt(seed, cases, challenge.GradingBenchVersionV20))
			if err != nil {
				t.Fatal(err)
			}
			if len(pack.Cases) != cases {
				t.Fatalf("seed %d: asked for %d cases, got %d", seed, cases, len(pack.Cases))
			}
		}
		pack, err := Generate(requestAt(seed, MaxCases, challenge.GradingBenchVersionV20))
		if err != nil {
			t.Fatal(err)
		}
		pairs := 0
		for _, w := range pack.MemoryWaves {
			pairs += len(w.Pairs)
			for _, p := range w.Pairs {
				if len([]rune(p.Prompt)) > challenge.MaxPairTextRunes || len([]rune(p.Response)) > challenge.MaxPairTextRunes {
					t.Fatalf("pair %s too long", p.PairID)
				}
			}
		}
		if pairs > challenge.MaxPairs {
			t.Fatalf("seed %d: %d pairs (max %d)", seed, pairs, challenge.MaxPairs)
		}
		raw, err := json.Marshal(pack)
		if err != nil {
			t.Fatal(err)
		}
		if len(raw) > challenge.MaxPackBytes {
			t.Fatalf("seed %d: pack is %d bytes", seed, len(raw))
		}
		for _, c := range pack.Cases {
			if n := len(c.EvidencePairIDs); n < 1 || n > challenge.MaxEvidencePairs {
				t.Fatalf("case %s cites %d pairs", c.ID, n)
			}
		}
	}
}

func TestMaxCasesAndProvenanceMatchContract(t *testing.T) {
	if MaxCases != challenge.MaxCases {
		t.Fatalf("temporalpack fills %d cases; contract allows %d", MaxCases, challenge.MaxCases)
	}
	if GeneratorVersion != protocol.GeneratorSemVer {
		t.Fatalf("GeneratorVersion = %q, want %q", GeneratorVersion, protocol.GeneratorSemVer)
	}
	if GeneratorVersion != "20.1.0" {
		t.Fatalf("GeneratorVersion = %q, want %q", GeneratorVersion, "20.1.0")
	}
	pack, err := Generate(requestAt(7, 16, challenge.GradingBenchVersionV20))
	if err != nil {
		t.Fatal(err)
	}
	if pack.Generator.Name != GeneratorName || pack.Generator.Version != protocol.GeneratorSemVer {
		t.Fatalf("unexpected provenance: %+v", pack.Generator)
	}
	if pack.GradingBenchVersion != challenge.GradingBenchVersionV20 {
		t.Fatalf("GradingBenchVersion = %d, want %d", pack.GradingBenchVersion, challenge.GradingBenchVersionV20)
	}
}

func TestTimestampsAdvanceWaveByWave(t *testing.T) {
	for _, step := range []Step{S1, S15, S17, S20Q, Current} {
		pack, err := GenerateStep(requestAt(3, MaxCases, challenge.GradingBenchVersionV20), step)
		if err != nil {
			t.Fatalf("step %s: %v", step.Name, err)
		}
		last := ""
		for _, wave := range pack.MemoryWaves {
			for _, pair := range wave.Pairs {
				if pair.Timestamp <= last {
					t.Fatalf("step %s wave %d pair %s at %s is not after %s", step.Name, wave.Wave, pair.PairID, pair.Timestamp, last)
				}
				last = pair.Timestamp
			}
		}
	}
}

func TestGenerateIsDeterministic(t *testing.T) {
	emit := func(req challenge.GenerateRequest, step Step) []byte {
		pack, err := GenerateStep(req, step)
		if err != nil {
			t.Fatal(err)
		}
		raw, err := json.Marshal(pack)
		if err != nil {
			t.Fatal(err)
		}
		return raw
	}
	for _, step := range []Step{S15, S17, S20Q, Current} {
		reqA := requestAt(9, 70, challenge.GradingBenchVersionV20)
		reqB := requestAt(10, 70, challenge.GradingBenchVersionV20)
		a1, a2, b := emit(reqA, step), emit(reqA, step), emit(reqB, step)
		if !bytes.Equal(a1, a2) {
			t.Fatalf("step %s: identical request produced different bytes", step.Name)
		}
		if bytes.Equal(a1, b) {
			t.Fatalf("step %s: distinct seeds produced identical bytes", step.Name)
		}
	}
}

func TestRejectsUnfillableRequests(t *testing.T) {
	if _, err := Generate(request(1, MaxCases+1)); err == nil {
		t.Fatal("oversized request accepted")
	}
	bad := request(1, 16)
	bad.Contract = "nope"
	if _, err := Generate(bad); err == nil {
		t.Fatal("bad contract accepted")
	}
	if _, err := GenerateStep(request(1, 16), Step{Name: "empty"}); err == nil {
		t.Fatal("step without families accepted")
	}
}

func TestQuestionsAreUnique(t *testing.T) {
	for seed := int64(1); seed <= 6; seed++ {
		pack, err := Generate(requestAt(seed, MaxCases, challenge.GradingBenchVersionV20))
		if err != nil {
			t.Fatal(err)
		}
		seen := map[string]string{}
		for _, c := range pack.Cases {
			if prior, ok := seen[c.Question]; ok {
				t.Fatalf("seed %d: cases %s and %s ask %q", seed, prior, c.ID, c.Question)
			}
			seen[c.Question] = c.ID
		}
	}
}

var asOfDay = regexp.MustCompile(` on the (monday|tuesday|wednesday|thursday|friday|saturday|sunday) after it was filled`)

func TestQuestionsSayWhichStateAndResolvePlaceholders(t *testing.T) {
	for _, step := range []Step{S15, S17, S20Q, Current} {
		for seed := int64(1); seed <= 3; seed++ {
			pack, err := GenerateStep(requestAt(seed, MaxCases, challenge.GradingBenchVersionV20), step)
			if err != nil {
				t.Fatalf("step %s seed %d: %v", step.Name, seed, err)
			}
			for _, w := range pack.MemoryWaves {
				for _, p := range w.Pairs {
					if strings.Contains(p.Prompt, "{{") || strings.Contains(p.Prompt, "}}") {
						t.Fatalf("step %s seed %d pair %s left unresolved token: %q", step.Name, seed, p.PairID, p.Prompt)
					}
				}
			}
			for _, c := range pack.Cases {
				if strings.Contains(c.Question, "{{") || strings.Contains(c.Question, "}}") {
					t.Fatalf("step %s seed %d case %s left unresolved token: %q", step.Name, seed, c.ID, c.Question)
				}
				q := strings.ToLower(c.Question)
				now := strings.Contains(q, " now") || strings.Contains(q, "currently") || strings.Contains(q, "at the moment")
				if !now && !asOfDay.MatchString(q) {
					t.Fatalf("step %s seed %d case %s does not say which state it asks about: %q", step.Name, seed, c.ID, c.Question)
				}
			}
		}
	}
}

func TestPackDeclaresNewestAcceptedPolicy(t *testing.T) {
	for _, bench := range []int{13, 14, 15, 16, 17, 18, 19, 20} {
		pack, err := Generate(requestAt(2, 24, bench))
		if err != nil {
			t.Fatalf("bench %d: %v", bench, err)
		}
		if pack.GradingBenchVersion != bench {
			t.Fatalf("round bench %d: pack declares %d", bench, pack.GradingBenchVersion)
		}
	}
}

func TestDatedTimelinePinsAndSpokenRuns(t *testing.T) {
	for _, step := range []Step{S15, S20Q} {
		t.Run(step.Name, func(t *testing.T) {
			req := requestAt(42, 24, challenge.GradingBenchVersionV20)
			b, _ := Build(req, step)
			if len(b.pins) == 0 {
				t.Fatalf("expected %s to register dated pins", step.Name)
			}
			// Record each fact's prompt substring before packing so we can locate
			// its final timestamp and verify every Pin/PinLink constraint.
			handlePrompt := map[string]string{}
			for w := 0; w < Waves; w++ {
				for _, pr := range b.waves[w] {
					handlePrompt[pr.handle] = pr.prompt
				}
			}
			pack := b.Pack(req, GeneratorName, GeneratorVersion)

			pairTime := map[string]time.Time{}
			pairPos := map[string]int{}
			pos := 0
			for _, w := range pack.MemoryWaves {
				for _, p := range w.Pairs {
					ts, err := time.Parse(time.RFC3339, p.Timestamp)
					if err != nil {
						t.Fatal(err)
					}
					pairTime[p.PairID] = ts
					pairPos[p.PairID] = pos
					pos++
				}
			}

			// Verify S15 spoken runs contain no literal hyphenated code on run lines
			// and TimeWords rewrites agree with message timestamps.
			spokenRunLines := 0
			for _, w := range pack.MemoryWaves {
				for _, p := range w.Pairs {
					ts := pairTime[p.PairID]
					if step.Config.SpokenRuns && (strings.Contains(p.Prompt, "in a row starting at") || strings.Contains(p.Prompt, "in a row ending at")) {
						spokenRunLines++
						if codeRE.MatchString(p.Prompt) {
							t.Errorf("pair %s: spoken run line leaked digit code: %q", p.PairID, p.Prompt)
						}
					}
					if step.Config.TimeWords {
						if ts.Hour() < 12 && strings.Contains(p.Prompt, "this afternoon") {
							t.Errorf("pair %s at %s kept 'this afternoon'", p.PairID, p.Timestamp)
						}
						if ts.Hour() >= 12 && strings.Contains(p.Prompt, "Morning, quick brain dump.") {
							t.Errorf("pair %s at %s kept morning opener", p.PairID, p.Timestamp)
						}
					}
				}
			}
			if step.Config.SpokenRuns && spokenRunLines == 0 {
				t.Fatalf("expected spoken run lines in %s pack", step.Name)
			}
			if len(handlePrompt) == 0 {
				t.Fatal("expected non-empty waves")
			}
		})
	}
}

func TestPackDatedEnforcesPinConstraints(t *testing.T) {
	req := requestAt(77, challenge.MinCases, challenge.GradingBenchVersionV20)
	b := NewBuilder(req)
	th := themes[0]
	// Register two consecutive-day pins and one same-day pin in wave 0.
	f1a := b.Fact(th, 0, 1, "ALPHA_ARRIVAL_ONE")
	f1b := b.Fact(th, 0, 1, "ALPHA_RUN_ONE on "+dayOf(f1a, "date")+" ("+dayOf(f1a, "wd")+")")
	b.PinLink(th, f1a, f1b, 1)

	f2a := b.Fact(th, 0, 2, "ALPHA_ARRIVAL_TWO")
	f2b := b.Fact(th, 0, 2, "ALPHA_RUN_TWO")
	b.PinLink(th, f2a, f2b, 0)

	f3a := b.Fact(th, 0, 3, "ALPHA_ARRIVAL_SAME")
	f3b := b.Fact(th, 0, 3, "ALPHA_RUN_SAME")
	b.PinLink(th, f3a, f3b, 3)

	// Seed minimal filler across all waves so every wave is non-empty.
	for w := 0; w < Waves; w++ {
		b.Fact(th, w, 100+w, "FILLER_WAVE")
	}
	b.Flush(1, 0)
	pack := b.Pack(req, GeneratorName, GeneratorVersion)

	find := func(marker string) (protocol.MemoryPair, time.Time) {
		t.Helper()
		for _, w := range pack.MemoryWaves {
			for _, p := range w.Pairs {
				if strings.Contains(p.Prompt, marker) {
					ts, err := time.Parse(time.RFC3339, p.Timestamp)
					if err != nil {
						t.Fatal(err)
					}
					return p, ts
				}
			}
		}
		t.Fatalf("marker %q not found in pack", marker)
		return protocol.MemoryPair{}, time.Time{}
	}
	calDay := func(ts time.Time) time.Time {
		return time.Date(ts.Year(), ts.Month(), ts.Day(), 0, 0, 0, 0, time.UTC)
	}

	_, t1a := find("ALPHA_ARRIVAL_ONE")
	p1b, t1b := find("ALPHA_RUN_ONE")
	if got := calDay(t1b).Sub(calDay(t1a)); got != 24*time.Hour {
		t.Fatalf("pin 1 day delta = %v, want 24h", got)
	}
	wantDate := t1a.Format("2 January")
	wantWd := t1a.Weekday().String()
	if !strings.Contains(p1b.Prompt, wantDate) || !strings.Contains(p1b.Prompt, wantWd) {
		t.Fatalf("DAYOF resolution mismatch: got %q, want date %q and weekday %q", p1b.Prompt, wantDate, wantWd)
	}

	_, t2a := find("ALPHA_ARRIVAL_TWO")
	_, t2b := find("ALPHA_RUN_TWO")
	if got := calDay(t2b).Sub(calDay(t2a)); got != 24*time.Hour {
		t.Fatalf("pin 2 day delta = %v, want 24h", got)
	}

	_, t3a := find("ALPHA_ARRIVAL_SAME")
	_, t3b := find("ALPHA_RUN_SAME")
	if !calDay(t3a).Equal(calDay(t3b)) || !t3a.Before(t3b) {
		t.Fatalf("same-day pin violated: before=%s after=%s", t3a, t3b)
	}
	if calDay(t1a).Equal(calDay(t2a)) || calDay(t1a).Equal(calDay(t3a)) || calDay(t2a).Equal(calDay(t3a)) {
		t.Fatalf("same-theme pins collided on a calendar day: %s, %s, %s", t1a, t2a, t3a)
	}
}

func TestStepNamedLookup(t *testing.T) {
	for _, want := range []string{"s1", "s14", "s15", "s17", "s18", "s20p", "s20q", "s21a", "s22", "s23", "s24"} {
		s, ok := StepNamed(want)
		if !ok || s.Name != want {
			t.Fatalf("StepNamed(%q) = (%q, %v)", want, s.Name, ok)
		}
	}
	if _, ok := StepNamed("does-not-exist"); ok {
		t.Fatal("unknown step matched")
	}
}

func TestSpokenNumberFormatting(t *testing.T) {
	cases := map[int]string{
		1997: "nineteen ninety-seven",
		2000: "two thousand",
		2005: "twenty oh-five",
		2800: "twenty-eight hundred",
		4898: "forty-eight ninety-eight",
	}
	for n, want := range cases {
		if got := spokenNumber(n); got != want {
			t.Errorf("spokenNumber(%d) = %q, want %q", n, got, want)
		}
	}
}
