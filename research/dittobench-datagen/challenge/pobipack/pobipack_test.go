package pobipack

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"regexp"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

const testHotkey = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"

func seedHex(n int) string {
	sum := sha256.Sum256([]byte(fmt.Sprintf("pobipack-test-seed-%d", n)))
	return hex.EncodeToString(sum[:])
}

func requestAt(seed, cases, policy int) challenge.GenerateRequest {
	return challenge.NewGenerateRequestFor(challenge.SeedFromInt64(int64(seed)), testHotkey, cases, policy)
}

func mustMarshal(t *testing.T, p challenge.Pack) []byte {
	t.Helper()
	raw, err := json.Marshal(p)
	if err != nil {
		t.Fatalf("json.Marshal pack: %v", err)
	}
	return raw
}

func TestGenerateValidatesAllSizesAndPolicies(t *testing.T) {
	if got, want := GeneratorVersion, protocol.GeneratorSemVer; got != want {
		t.Fatalf("GeneratorVersion = %q, want protocol.GeneratorSemVer %q", got, want)
	}
	if got := GeneratorVersion; got != "20.2.0" {
		t.Fatalf("GeneratorVersion = %q, want %q", got, "20.2.0")
	}

	for _, cases := range []int{8, 16, 24, 40, 70, 80} {
		req := requestAt(cases, cases, challenge.GradingBenchVersionV20)
		pack, err := Generate(req)
		if err != nil {
			t.Fatalf("Generate(cases=%d): %v", cases, err)
		}
		raw := mustMarshal(t, pack)
		rep := challenge.ValidateGenerated(raw, req)
		if !rep.Valid {
			t.Fatalf("Generate(cases=%d) invalid (%d issues): %+v", cases, len(rep.Issues), rep.Issues[:min(5, len(rep.Issues))])
		}
		if rep.CaseCount != cases {
			t.Fatalf("cases=%d: got %d", cases, rep.CaseCount)
		}
		if rep.PairCount > challenge.MaxPairs {
			t.Fatalf("cases=%d: pairs=%d > MaxPairs=%d", cases, rep.PairCount, challenge.MaxPairs)
		}
		if len(raw) > challenge.MaxPackBytes {
			t.Fatalf("cases=%d: size=%d > MaxPackBytes=%d", cases, len(raw), challenge.MaxPackBytes)
		}
		if pack.Generator.Name != GeneratorName || pack.Generator.Version != protocol.GeneratorSemVer {
			t.Fatalf("unexpected provenance: %+v", pack.Generator)
		}
		// Verify all 8 families are represented whenever cases >= 8.
		seenPrefixes := map[string]bool{}
		for _, c := range pack.Cases {
			parts := strings.SplitN(c.QuestionType, "-", 3)
			if len(parts) >= 2 {
				seenPrefixes[parts[0]+"-"+parts[1]] = true
			}
		}
		if len(seenPrefixes) != 8 {
			t.Fatalf("cases=%d: expected all 8 family prefixes, got %d (%v)", cases, len(seenPrefixes), seenPrefixes)
		}
	}

	// Verify compatibility across every supported grading policy (v13..v20).
	for _, policy := range SupportedGradingBenchVersions() {
		req := requestAt(100+policy, 24, policy)
		pack, err := Generate(req)
		if err != nil {
			t.Fatalf("Generate(policy=%d): %v", policy, err)
		}
		if pack.GradingBenchVersion != policy {
			t.Fatalf("policy=%d: got GradingBenchVersion=%d", policy, pack.GradingBenchVersion)
		}
		raw := mustMarshal(t, pack)
		rep := challenge.ValidateGenerated(raw, req)
		if !rep.Valid {
			t.Fatalf("policy=%d invalid: %+v", policy, rep.Issues[:min(5, len(rep.Issues))])
		}
	}
}

func TestEveryFamilyValidatesStandalone(t *testing.T) {
	for fi, fam := range AllFamilies() {
		fam := fam
		t.Run(string(fam), func(t *testing.T) {
			for _, cases := range []int{12, 24, 80} {
				req := requestAt(200+fi*10+cases, cases, challenge.GradingBenchVersionV20)
				pack, err := GenerateFamily(req, fam)
				if err != nil {
					t.Fatalf("GenerateFamily(%s, cases=%d): %v", fam, cases, err)
				}
				raw := mustMarshal(t, pack)
				rep := challenge.ValidateGenerated(raw, req)
				if !rep.Valid {
					t.Fatalf("GenerateFamily(%s, cases=%d) invalid (%d issues): %+v",
						fam, cases, len(rep.Issues), rep.Issues[:min(5, len(rep.Issues))])
				}
				if rep.CaseCount != cases {
					t.Fatalf("%s cases=%d: got %d", fam, cases, rep.CaseCount)
				}
			}
		})
	}
}

func TestV20SeedSensitivity(t *testing.T) {
	// Unified 8-family pack across 3 seeds.
	var packs []challenge.Pack
	for s := 1; s <= 3; s++ {
		p, err := Generate(requestAt(300+s, 40, challenge.GradingBenchVersionV20))
		if err != nil {
			t.Fatalf("Generate seed %d: %v", s, err)
		}
		packs = append(packs, p)
	}
	rep, issues := challenge.ValidateV20SeedSensitivity(packs)
	if len(issues) > 0 {
		t.Fatalf("unified v20 seed sensitivity failed (rep=%+v): %+v", rep, issues)
	}

	// Each individual family must also pass v20 seed sensitivity!
	for fi, fam := range AllFamilies() {
		var fp []challenge.Pack
		for s := 1; s <= 3; s++ {
			p, err := GenerateFamily(requestAt(400+fi*10+s, 24, challenge.GradingBenchVersionV20), fam)
			if err != nil {
				t.Fatalf("GenerateFamily(%s, seed=%d): %v", fam, s, err)
			}
			fp = append(fp, p)
		}
		if famRep, famIssues := challenge.ValidateV20SeedSensitivity(fp); len(famIssues) > 0 {
			t.Fatalf("family %s failed v20 seed sensitivity (rep=%+v): %+v", fam, famRep, famIssues)
		}
	}
}

func TestDeterminismAndSeedDistinctness(t *testing.T) {
	reqA := requestAt(501, 32, challenge.GradingBenchVersionV20)
	reqB := requestAt(502, 32, challenge.GradingBenchVersionV20)

	p1, err := Generate(reqA)
	if err != nil {
		t.Fatal(err)
	}
	p2, err := Generate(reqA)
	if err != nil {
		t.Fatal(err)
	}
	b1, b2 := mustMarshal(t, p1), mustMarshal(t, p2)
	if !bytes.Equal(b1, b2) {
		t.Fatal("Generate is not byte-for-byte deterministic for identical seed")
	}

	p3, err := Generate(reqB)
	if err != nil {
		t.Fatal(err)
	}
	if bytes.Equal(b1, mustMarshal(t, p3)) {
		t.Fatal("Generate produced identical bytes for different seeds")
	}

	// Verify every individual family is also byte-for-byte deterministic.
	for fi, fam := range AllFamilies() {
		req := requestAt(510+fi, 16, challenge.GradingBenchVersionV20)
		fa, err := GenerateFamily(req, fam)
		if err != nil {
			t.Fatalf("GenerateFamily(%s) #1: %v", fam, err)
		}
		fb, err := GenerateFamily(req, fam)
		if err != nil {
			t.Fatalf("GenerateFamily(%s) #2: %v", fam, err)
		}
		if !bytes.Equal(mustMarshal(t, fa), mustMarshal(t, fb)) {
			t.Fatalf("family %s is not byte-for-byte deterministic", fam)
		}
	}

	// Deep-padded determinism.
	cfg := DefaultConfig()
	cfg.DeepPad = DeepPadConfig{Enabled: true, TargetPairs: DefaultDeepPadPairs}
	dp1, err := GenerateWithConfig(reqA, cfg)
	if err != nil {
		t.Fatal(err)
	}
	dp2, err := GenerateWithConfig(reqA, cfg)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(mustMarshal(t, dp1), mustMarshal(t, dp2)) {
		t.Fatal("deep-padded GenerateWithConfig is not byte-for-byte deterministic")
	}
}

func TestCounterfactualInvariantsAndCouncilFixes(t *testing.T) {
	for s := 0; s < 10; s++ {
		minMargin, envOK := CounterfactualCheckMargin(seedHex(600 + s))
		if !envOK {
			t.Fatalf("seed %d: envelope invariance violated", s)
		}
		if minMargin < 0.25 {
			t.Fatalf("seed %d: minMargin = %.4f, want >= 0.25", s, minMargin)
		}
	}

	req := requestAt(650, 40, challenge.GradingBenchVersionV20)
	pack, err := GenerateFamily(req, FamilyCounterfactual)
	if err != nil {
		t.Fatal(err)
	}
	// Check council fix #1: full-year Jan-Dec spread (Oct/Nov/Dec present).
	hasQ4 := false
	for _, c := range pack.Cases {
		if strings.HasPrefix(c.ExpectedAnswer, "2025-10-") ||
			strings.HasPrefix(c.ExpectedAnswer, "2025-11-") ||
			strings.HasPrefix(c.ExpectedAnswer, "2025-12-") {
			hasQ4 = true
		}
		// Check council fix #5: runner-up openers cited alongside winning day
		// (winning day has 4..6 pairs; runner-ups top up toward MaxEvidencePairs).
		if len(c.EvidencePairIDs) < 6 || len(c.EvidencePairIDs) > challenge.MaxEvidencePairs {
			t.Fatalf("case %s expected 6..8 evidence pairs (winning day + runner-up openers), got %d",
				c.ID, len(c.EvidencePairIDs))
		}
	}
	if !hasQ4 {
		t.Fatal("expected Q4 (Oct-Dec) winning dates; Jan-Sep skew may still exist")
	}

	// Check council fix #2 & #3: varied duration formats (not uniform "N minutes")
	// and zero "Filed." stub replies.
	plainMin := regexp.MustCompile(`\b\d+ minutes\b`)
	variedDur := regexp.MustCompile(`\b(\d+ mins?|\d+h \d+m|\d+ hr|an hour|half an hour|quarter of an hour|two hours|twenty|thirty|forty|fifty)\b`)
	hasPlain, hasVaried := false, false
	for _, w := range pack.MemoryWaves {
		for _, pr := range w.Pairs {
			if strings.TrimSpace(pr.Response) == "Filed." {
				t.Fatalf("found stub reply 'Filed.' in pair %s", pr.PairID)
			}
			if plainMin.MatchString(pr.Prompt) {
				hasPlain = true
			}
			if variedDur.MatchString(pr.Prompt) {
				hasVaried = true
			}
		}
	}
	if !hasPlain || !hasVaried {
		t.Fatalf("expected mix of standard and varied duration formats (plain=%v, varied=%v)", hasPlain, hasVaried)
	}
}

func TestErrataInvariantsAndCouncilFixes(t *testing.T) {
	req := requestAt(700, 40, challenge.GradingBenchVersionV20)
	pack, err := GenerateFamily(req, FamilyErrata)
	if err != nil {
		t.Fatal(err)
	}
	controls, erratas := 0, 0
	for _, c := range pack.Cases {
		if strings.Contains(c.QuestionType, "control") {
			controls++
		} else {
			erratas++
		}
		if len(c.DumpGuard) == 0 {
			t.Fatalf("errata case %s missing dump_guard", c.ID)
		}
	}
	if controls < 6 || erratas < 20 {
		t.Fatalf("expected both negative-control (~25%%) and errata cases, got controls=%d erratas=%d", controls, erratas)
	}

	// Verify ErrataCheck oracle separation directly on both control and errata journals.
	r := stream(seedHex(701), "errata-direct-check")
	subjs := []string{"a", "b", "c", "d", "e"}
	vals := []string{"V1", "V2", "V3", "V4", "V5", "V6", "V7", "V8", "V9", "V10", "V11", "V12", "V13", "V14", "V15", "V16"}
	for _, control := range []bool{false, true} {
		f, ok := searchErrata(r, subjs, vals, control)
		if !ok {
			t.Fatalf("searchErrata(control=%v) failed", control)
		}
		if control {
			if f.journal.State(ErrataMisreadings["ignores-corrections"])[f.ask] != f.answer {
				t.Fatal("negative-control journal must agree with ignores-corrections")
			}
		} else {
			if f.journal.State(ErrataMisreadings["ignores-corrections"])[f.ask] == f.answer {
				t.Fatal("errata journal must diverge from ignores-corrections")
			}
		}
		if f.journal.State(ErrataMisreadings["follows-forever"])[f.ask] == f.answer {
			t.Fatalf("control=%v: must diverge from follows-forever", control)
		}
		if f.journal.State(ErrataMisreadings["skips-indirect"])[f.ask] == f.answer {
			t.Fatalf("control=%v: must diverge from skips-indirect", control)
		}
	}
}

func TestContainerInvariantsAndCouncilFixes(t *testing.T) {
	r := stream(seedHex(750), "container-direct")
	for _, silent := range []int{1, 2, 3} {
		plan, ok := makeContainerPlan(r, 5, 4, 11, silent, challenge.MaxEvidencePairs)
		if !ok {
			t.Fatalf("makeContainerPlan(silent=%d) failed", silent)
		}
		if len(plan.needed) != silent+2 {
			t.Fatalf("silent=%d: len(needed)=%d, want %d", silent, len(plan.needed), silent+2)
		}
		for name, wrong := range ContainerSlips(plan.events, 0) {
			if wrong == plan.answer {
				t.Fatalf("silent=%d: slip oracle %s matched truth %d", silent, name, plan.answer)
			}
		}
	}

	req := requestAt(755, 24, challenge.GradingBenchVersionV20)
	pack, err := GenerateFamily(req, FamilyContainer)
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range pack.Cases {
		if len(c.DumpGuard) < 4 {
			t.Fatalf("container case %s has too few dump_guard entries (%d)", c.ID, len(c.DumpGuard))
		}
	}
}

func TestFallbackInvariantsAndCouncilFixes(t *testing.T) {
	// Council fix #1: verify priority reversals occur across ALL 3 outcomes
	// (promoted candidate wins, promoted fails & original 1st wins, and last resort wins).
	req := requestAt(800, 36, challenge.GradingBenchVersionV20)
	pack, err := GenerateFamily(req, FamilyFallback)
	if err != nil {
		t.Fatal(err)
	}
	swappedOutcomes := map[string]int{}
	for _, c := range pack.Cases {
		if strings.Contains(c.QuestionType, "swapped") {
			swappedOutcomes[c.QuestionType]++
		}
	}
	for _, want := range []string{"pobi-fallback-swapped-c0", "pobi-fallback-swapped-c1", "pobi-fallback-swapped-c2"} {
		if swappedOutcomes[want] == 0 {
			t.Fatalf("missing swapped outcome %q in %v (reversal answer leak!)", want, swappedOutcomes)
		}
	}

	// Council fix #2: verify zero non-speaking proxies (dog/baby) or estranged owners in text.
	badSnippets := []string{"not speaking", "dog ", "puppy", "baby "}
	for _, w := range pack.MemoryWaves {
		for _, pr := range w.Pairs {
			low := strings.ToLower(pr.Prompt)
			for _, bad := range badSnippets {
				if strings.Contains(low, bad) {
					t.Fatalf("found disallowed proxy/chatter snippet %q in pair %s: %s", bad, pr.PairID, pr.Prompt)
				}
			}
		}
	}

	// Direct oracle separation check across tiers and swap settings.
	r := stream(seedHex(805), "fallback-direct")
	for _, swapped := range []bool{false, true} {
		for tier := 0; tier < 3; tier++ {
			w, ans, ok := sampleFallbackWorld(r, tier, swapped)
			if !ok {
				t.Fatalf("sampleFallbackWorld(tier=%d, swapped=%v) failed", tier, swapped)
			}
			if FallbackSettle(w, FallbackStale) == ans {
				t.Fatalf("tier=%d swapped=%v: Stale oracle matched truth", tier, swapped)
			}
			if FallbackSettle(w, FallbackNoProxy) == ans {
				t.Fatalf("tier=%d swapped=%v: NoProxy oracle matched truth", tier, swapped)
			}
			beaten := 0
			for rd := range FallbackReaderNames {
				if FallbackSettle(w, rd) != ans {
					beaten++
				}
			}
			if beaten < 4 {
				t.Fatalf("tier=%d swapped=%v: only beat %d/6 shortcut readers", tier, swapped, beaten)
			}
		}
	}
}

func TestMultiHopAndDeepPaddingInvariants(t *testing.T) {
	// Verify PlanCounts largest-remainder exactness.
	got := PlanCounts([]int{2, 2, 3, 3, 3, 2, 2}, 40)
	sum := 0
	for _, c := range got {
		sum += c
	}
	if sum != 40 {
		t.Fatalf("PlanCounts sum = %d, want 40 (%v)", sum, got)
	}

	// Verify 2-to-8-hop chains all appear in a multi-hop pack.
	req := requestAt(850, 40, challenge.GradingBenchVersionV20)
	unpadded, err := GenerateFamily(req, FamilyMultiHop)
	if err != nil {
		t.Fatal(err)
	}
	seenHops := map[int]bool{}
	for _, c := range unpadded.Cases {
		for h := 2; h <= 8; h++ {
			if strings.Contains(c.QuestionType, fmt.Sprintf("-h%d-", h)) {
				seenHops[h] = true
			}
		}
	}
	for h := 2; h <= 8; h++ {
		if !seenHops[h] {
			t.Fatalf("hop depth %d missing from multi-hop pack (seen=%v)", h, seenHops)
		}
	}

	// Verify decoupled-RNG deep-history padding (~1,990 turns) preserves cases
	// byte-for-byte, passes ValidateGenerated, and never leaks forbidden tokens.
	cfg := Config{
		Families: []Family{FamilyMultiHop},
		DeepPad:  DeepPadConfig{Enabled: true, TargetPairs: DefaultDeepPadPairs},
	}
	padded, err := GenerateWithConfig(req, cfg)
	if err != nil {
		t.Fatal(err)
	}
	rawPadded := mustMarshal(t, padded)
	rep := challenge.ValidateGenerated(rawPadded, req)
	if !rep.Valid {
		t.Fatalf("deep-padded pack invalid (%d issues): %+v", len(rep.Issues), rep.Issues[:min(5, len(rep.Issues))])
	}
	if rep.PairCount < 1900 || rep.PairCount > challenge.MaxPairs {
		t.Fatalf("deep-padded pair count = %d, want 1900..%d", rep.PairCount, challenge.MaxPairs)
	}
	// Cases (questions, answers, distractors, dump guards, evidence IDs) must be byte-identical!
	cUnpad, _ := json.Marshal(unpadded.Cases)
	cPad, _ := json.Marshal(padded.Cases)
	if !bytes.Equal(cUnpad, cPad) {
		t.Fatal("ApplyDeepPadding mutated Cases — RNG decoupling violated")
	}

	// Verify no filler pair accidentally hits any gold answer for its user.
	goldByUser := map[string][]string{}
	for _, c := range padded.Cases {
		goldByUser[c.UserID] = append(goldByUser[c.UserID], c.ExpectedAnswer)
	}
	for _, w := range padded.MemoryWaves {
		for _, pr := range w.Pairs {
			if !strings.HasPrefix(pr.PairID, "pad-") {
				continue
			}
			txt := pr.Prompt + "\n" + pr.Response
			for _, g := range goldByUser[w.UserID] {
				if grade.HitV14(txt, g) {
					t.Fatalf("filler pair %s hit gold answer %q", pr.PairID, g)
				}
			}
		}
	}
}

func TestRosterInvariantsAndCouncilFixes(t *testing.T) {
	req := requestAt(900, 36, challenge.GradingBenchVersionV20)
	pack, err := GenerateFamily(req, FamilyRoster)
	if err != nil {
		t.Fatal(err)
	}
	seenOffsets := map[string]int{}
	for _, c := range pack.Cases {
		seenOffsets[c.QuestionType]++
		if c.Question[0] < 'A' || c.Question[0] > 'Z' {
			t.Fatalf("roster question fails capitalization hygiene: %q", c.Question)
		}
		if len(c.DistractorAnswers) < 2 {
			t.Fatalf("roster case %s expected >= 2 counterfactual rivals, got %d", c.ID, len(c.DistractorAnswers))
		}
	}
	for _, want := range []string{"pobi-roster-off0", "pobi-roster-off1", "pobi-roster-off2"} {
		if seenOffsets[want] == 0 {
			t.Fatalf("missing rank offset %q in %v", want, seenOffsets)
		}
	}
	for _, w := range pack.MemoryWaves {
		for _, pr := range w.Pairs {
			if pr.Prompt[0] < 'A' || pr.Prompt[0] > 'Z' {
				t.Fatalf("roster prompt fails capitalization hygiene: %q", pr.Prompt)
			}
		}
	}
}

func TestCooccupancyInvariantsAndCouncilFixes(t *testing.T) {
	// Verify live runtime gating against all 8 shortcut oracles across 20 grown plans.
	r := stream(seedHex(950), "coocc-direct")
	for i := 0; i < 20; i++ {
		plan, ok := growCooccupancy(r)
		if !ok {
			t.Fatalf("growCooccupancy failed at %d", i)
		}
		readings := CooccReadings(plan.numRooms, plan.events, plan.subject)
		if len(readings) != 8 {
			t.Fatalf("expected 8 shortcut reading oracles, got %d", len(readings))
		}
		for name, guess := range readings {
			if guess == plan.answer {
				t.Fatalf("plan %d: shortcut oracle %s matched truth %+v", i, name, plan.answer)
			}
		}
	}

	req := requestAt(955, 24, challenge.GradingBenchVersionV20)
	pack, err := GenerateFamily(req, FamilyCooccupancy)
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range pack.Cases {
		if c.AnswerKind != protocol.AnswerList || len(c.AnswerItems) != 2 {
			t.Fatalf("cooccupancy case %s must be 2-item list, got kind=%q items=%v", c.ID, c.AnswerKind, c.AnswerItems)
		}
		if len(c.DumpGuard) < 6 {
			t.Fatalf("cooccupancy case %s expected history-aware dump_guard (>=6 items), got %d", c.ID, len(c.DumpGuard))
		}
	}
}

func TestBuriedAsideInvariantsAndCouncilFixes(t *testing.T) {
	req := requestAt(980, 32, challenge.GradingBenchVersionV20)
	pack, err := GenerateFamily(req, FamilyBuriedAside)
	if err != nil {
		t.Fatal(err)
	}

	// Council fix #1: all 4 generalized personal-memory domains emitted.
	seenDomains := map[string]int{}
	for _, c := range pack.Cases {
		seenDomains[c.QuestionType]++
		if len(c.DumpGuard) < 4 {
			t.Fatalf("buried-aside case %s missing stratified sibling dump_guard", c.ID)
		}
	}
	for _, d := range []string{
		"pobi-buried-aside-home-storage",
		"pobi-buried-aside-community-library",
		"pobi-buried-aside-travel-packing",
		"pobi-buried-aside-pantry-garden",
	} {
		if seenDomains[d] == 0 {
			t.Fatalf("missing generalized buried-aside domain %q (seen=%v)", d, seenDomains)
		}
	}

	// Council fix #2: verify 15–20-sentence turns AND buried asides land past
	// the old hardcoded 450-char cutoff!
	pairByID := map[string]protocol.MemoryPair{}
	for _, w := range pack.MemoryWaves {
		for _, pr := range w.Pairs {
			pairByID[pr.PairID] = pr
		}
	}
	past450 := 0
	for _, c := range pack.Cases {
		pr := pairByID[c.EvidencePairIDs[0]]
		sentCount := strings.Count(pr.Prompt, ".")
		if sentCount < 15 {
			t.Fatalf("case %s expected 15..20 sentences in buried-aside turn, got %d", c.ID, sentCount)
		}
		pos := strings.Index(strings.ToLower(pr.Prompt), strings.ToLower(c.ExpectedAnswer))
		if pos < 0 {
			t.Fatalf("case %s gold %q not found in evidence pair", c.ID, c.ExpectedAnswer)
		}
		if pos > 450 {
			past450++
		}
	}
	if past450 < len(pack.Cases)/4 {
		t.Fatalf("expected many buried asides past char 450 (cutoff removed), only %d/%d", past450, len(pack.Cases))
	}
}
