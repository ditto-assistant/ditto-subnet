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

func TestReviewFixHusbandGenderNeutral(t *testing.T) {
	for _, rel := range mhRelations {
		if rel.Label != "husband" {
			continue
		}
		for _, phrase := range rel.LinkPhrase {
			if strings.Contains(strings.ToLower(phrase), "her husband") {
				t.Fatalf("husband link phrase assumes female partner: %q", phrase)
			}
		}
	}
	pack, err := GenerateFamily(requestAt(1101, 40, challenge.GradingBenchVersionV20), FamilyMultiHop)
	if err != nil {
		t.Fatal(err)
	}
	for _, w := range pack.MemoryWaves {
		for _, pr := range w.Pairs {
			if strings.Contains(strings.ToLower(pr.Prompt), "(her husband)") {
				t.Fatalf("pair %s contains gender-assuming husband phrase: %q", pr.PairID, pr.Prompt)
			}
		}
	}
}

func TestReviewFixMultiHopFallbackGlobalDisjoint(t *testing.T) {
	// 20 cases on one user draws >100 people, forcing fallback synthesis past
	// the 64-person base pool. Every root/link person must remain globally
	// non-overlapping across all chains.
	pairs, cases, err := buildMultiHopChunk(seedHex(1102), "user-1", 20)
	if err != nil {
		t.Fatalf("buildMultiHopChunk(20): %v", err)
	}
	if len(cases) != 20 || len(pairs) == 0 {
		t.Fatalf("unexpected chunk size: cases=%d pairs=%d", len(cases), len(pairs))
	}
	// Extract distinct chain roots from questions and verify pairwise disjointness.
	rootRe := regexp.MustCompile(`([A-Z][a-z]+ [A-Z][A-Za-z]+)'s `)
	var roots []string
	seen := map[string]bool{}
	for _, c := range cases {
		m := rootRe.FindStringSubmatch(c.question)
		if len(m) < 2 {
			continue
		}
		if !seen[m[1]] {
			seen[m[1]] = true
			roots = append(roots, m[1])
		}
	}
	for i := 0; i < len(roots); i++ {
		for j := i + 1; j < len(roots); j++ {
			if mhOverlaps(roots[i], roots[j]) {
				t.Fatalf("multi-hop roots overlap: %q vs %q", roots[i], roots[j])
			}
		}
	}
}

func TestReviewFixErrataExhaustionReturnsError(t *testing.T) {
	// 64 stories on one user visits each of the 8 scenes 8 times. Non-held
	// scenes have 40*3 = 120 unique values, so the 8th story (needing 16*8 = 128)
	// must return a clean exhaustion error rather than looping forever.
	_, _, err := buildErrataChunk(seedHex(1103), "user-1", 64)
	if err == nil {
		t.Fatal("expected exhaustion error for buildErrataChunk(n=64), got nil")
	}
}

func TestReviewFixCounterfactualRaiseExtremaInvariance(t *testing.T) {
	for s := 0; s < 15; s++ {
		r := cfDraw{Rand: stream(seedHex(1110+s), "cf-raise-extrema")}
		r.divide()
		for _, high := range []bool{false, true} {
			for _, compact := range []bool{false, true} {
				w, ok := r.arrange(high, compact, false)
				if !ok {
					t.Fatalf("seed=%d high=%v compact=%v: arrange failed", s, high, compact)
				}
				found3 := false
				for i := 0; i < 4; i++ {
					d := w[i]
					if len(d.short) == 3 {
						found3 = true
					}
					if len(d.short) != len(d.long) || len(d.short) == 0 {
						t.Fatalf("seed=%d day %d: mismatched row lengths %d vs %d", s, i, len(d.short), len(d.long))
					}
					sMin, sMax := d.short[0], d.short[0]
					lMin, lMax := d.long[0], d.long[0]
					for _, x := range d.short[1:] {
						sMin, sMax = min(sMin, x), max(sMax, x)
					}
					for _, x := range d.long[1:] {
						lMin, lMax = min(lMin, x), max(lMax, x)
					}
					if sMin != lMin || sMax != lMax {
						t.Fatalf("seed=%d high=%v compact=%v day %d (len=%d): extrema differ short=[%d,%d] long=[%d,%d]",
							s, high, compact, i, len(d.short), sMin, sMax, lMin, lMax)
					}
					winTot := d.start + cfSum(d.long)
					for other := 0; other < 5; other++ {
						if other == i {
							continue
						}
						lossTot := w[other].start + cfSum(w[other].short)
						margin := float64(winTot-lossTot) / float64(lossTot)
						if margin < 0.25 {
							t.Fatalf("seed=%d high=%v compact=%v day %d vs %d: margin %.4f < 0.25", s, high, compact, i, other, margin)
						}
					}
				}
				if !found3 {
					t.Fatalf("seed=%d high=%v compact=%v: expected one 3-session raised day", s, high, compact)
				}
			}
		}
	}
}

func TestReviewFixCooccupancyWrapRoomDistinct(t *testing.T) {
	// 55 stories wraps past 40 (4 full cycles of 10 scenes). Room qualifiers
	// include the wrap index, so wrap 1 ("Upper 1 ...") and wrap 5 ("Upper 5 ...")
	// cannot collide on room names.
	_, cases, err := buildCooccupancyChunk(seedHex(1120), "user-1", 55)
	if err != nil {
		t.Fatalf("buildCooccupancyChunk(55): %v", err)
	}
	if len(cases) != 55 {
		t.Fatalf("expected 55 cases, got %d", len(cases))
	}
	seenPlaces := map[string]int{}
	for idx, c := range cases {
		place := c.answerItems[0]
		if prev, dup := seenPlaces[place]; dup {
			t.Fatalf("cooccupancy stories %d and %d collided on final room %q", prev, idx, place)
		}
		seenPlaces[place] = idx
	}
}

func TestReviewFixContainerRefillAndSiteExhaustion(t *testing.T) {
	// 1) Refill boundary: deal 5 holders 40 times across multiple 32-name
	// refill boundaries and verify every single tale's 5 holders are distinct.
	r := stream(seedHex(1129), "container-refill-test")
	stock := map[string][]string{}
	for dealIdx := 0; dealIdx < 40; dealIdx++ {
		got, err := dealContainerNames(r, stock, "crates:holders", containerHolderNames, 5)
		if err != nil {
			t.Fatalf("deal %d failed: %v", dealIdx, err)
		}
		seen := map[string]bool{}
		for _, name := range got {
			if seen[name] {
				t.Fatalf("deal %d returned duplicate holder %q in %v", dealIdx, name, got)
			}
			seen[name] = true
		}
	}

	// Also verify buildContainerChunk succeeds across refill boundaries.
	pairs, cases, err := buildContainerChunk(seedHex(1130), "user-1", 48)
	if err != nil {
		t.Fatalf("buildContainerChunk(48): %v", err)
	}
	if len(cases) != 48 || len(pairs) == 0 {
		t.Fatalf("unexpected container chunk size: cases=%d pairs=%d", len(cases), len(pairs))
	}

	// 2) Site-name exhaustion: 180 tales on one user visits each site-based
	// setting 30 times (~180+ shifts > 128 site combinations), so nextSite must
	// return a clean error rather than hanging.
	_, _, err = buildContainerChunk(seedHex(1131), "user-1", 180)
	if err == nil {
		t.Fatal("expected site-name exhaustion error for buildContainerChunk(n=180), got nil")
	}
}

func TestReviewFixQuestionLeadSpacingAllFamilies(t *testing.T) {
	glued := regexp.MustCompile(`[,:][A-Za-z]`)
	pack, err := Generate(requestAt(1140, 40, challenge.GradingBenchVersionV20))
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range pack.Cases {
		if glued.MatchString(c.Question) {
			t.Fatalf("unified case %s (%s) missing space after punctuation: %q", c.ID, c.QuestionType, c.Question)
		}
	}
	for fi, fam := range AllFamilies() {
		fp, err := GenerateFamily(requestAt(1150+fi, 16, challenge.GradingBenchVersionV20), fam)
		if err != nil {
			t.Fatalf("GenerateFamily(%s): %v", fam, err)
		}
		for _, c := range fp.Cases {
			if glued.MatchString(c.Question) {
				t.Fatalf("family %s case %s missing space after punctuation: %q", fam, c.ID, c.Question)
			}
		}
	}
}

func TestReviewFixRosterBlockLabelsDistinct(t *testing.T) {
	// 42 stories wraps past 32 (4 blocks of 8 scenes). Block-indexed tags ensure
	// stories 32 apart have distinct list and job labels.
	_, cases, err := buildRosterChunk(seedHex(1160), "user-1", 42)
	if err != nil {
		t.Fatalf("buildRosterChunk(42): %v", err)
	}
	if len(cases) != 42 {
		t.Fatalf("expected 42 cases, got %d", len(cases))
	}
	seenQ := map[string]int{}
	for idx, c := range cases {
		norm := grade.Normalize(c.question)
		if prev, dup := seenQ[norm]; dup {
			t.Fatalf("roster stories %d and %d produced duplicate question %q", prev, idx, c.question)
		}
		seenQ[norm] = idx
	}
}

func TestReviewFixZeroAndNegativeWeightsRejected(t *testing.T) {
	req := requestAt(1170, 16, challenge.GradingBenchVersionV20)
	for name, weights := range map[string][]int{
		"all-zero":     {0, 0, 0},
		"all-negative": {-1, -2, -3},
		"zero-and-neg": {0, -4, 0},
	} {
		cfg := Config{
			Families: []Family{FamilyErrata, FamilyContainer, FamilyRoster},
			Weights:  weights,
		}
		if _, err := GenerateWithConfig(req, cfg); err == nil {
			t.Fatalf("%s weights %v: expected error, got nil", name, weights)
		}
	}
}

func TestReviewFixFallbackProofMinimalSwapEvidence(t *testing.T) {
	// Direct proof check across sampled swapped and unswapped tiers.
	r := stream(seedHex(1180), "fallback-proof-swap-minimal")
	for _, swapped := range []bool{false, true} {
		for tier := 0; tier < 3; tier++ {
			w, ans, ok := sampleFallbackWorld(r, tier, swapped)
			if !ok {
				t.Fatalf("sampleFallbackWorld(tier=%d, swapped=%v) failed", tier, swapped)
			}
			gotAns, ruleUsed, swapUsed, repIdx := FallbackProof(w)
			if gotAns != ans || !ruleUsed {
				t.Fatalf("tier=%d swapped=%v: FallbackProof=(%d, %v, %v, %v), want ans=%d ruleUsed=true",
					tier, swapped, gotAns, ruleUsed, swapUsed, repIdx, ans)
			}
			wantSwap := swapped && tier == 0
			if swapUsed != wantSwap {
				t.Fatalf("tier=%d swapped=%v: swapUsed=%v, want %v (NoSwap=%d, Careful=%d)",
					tier, swapped, swapUsed, wantSwap, FallbackSettle(w, FallbackNoSwap), ans)
			}
			wantReps := 2
			if tier == 0 {
				wantReps = 1
			}
			if len(repIdx) != wantReps {
				t.Fatalf("tier=%d swapped=%v: len(reportIdx)=%d, want %d", tier, swapped, len(repIdx), wantReps)
			}
		}
	}

	// Synthetic swapped world where cand 1 succeeds and cand 0 fails: swap does
	// not change the answer, so swapUsed must be false and both reports kept.
	wBoth := FallbackWorld{
		Rule:    FallbackRule{Want: [2]bool{true, true}},
		Swapped: true,
		SwapAt:  1,
		Reports: []FallbackReport{
			{Target: 0, Good: false, ByProxy: true},
			{Target: 1, Good: true, ByProxy: true},
		},
	}
	ans, _, swapUsed, repIdx := FallbackProof(wBoth)
	if ans != 1 || swapUsed || len(repIdx) != 2 {
		t.Fatalf("swapped cand1-only world: got ans=%d swapUsed=%v repIdx=%v, want ans=1 swapUsed=false len=2",
			ans, swapUsed, repIdx)
	}

	// End-to-end check on generated Fallback pack: swapped tier-0 (c1) includes
	// the reversal line in EvidencePairIDs, while swapped tier-1 (c0) and
	// swapped tier-2 (c2) omit the reversal line from EvidencePairIDs.
	req := requestAt(1181, 36, challenge.GradingBenchVersionV20)
	pack, err := GenerateFamily(req, FamilyFallback)
	if err != nil {
		t.Fatalf("GenerateFamily(Fallback): %v", err)
	}
	pairByID := map[string]protocol.MemoryPair{}
	for _, w := range pack.MemoryWaves {
		for _, pr := range w.Pairs {
			pairByID[pr.PairID] = pr
		}
	}
	isSwapPrompt := func(prompt string) bool {
		return strings.Contains(prompt, "ahead of") ||
			strings.Contains(prompt, "now comes before") ||
			strings.Contains(prompt, "now first choice")
	}
	checked := map[string]int{}
	for _, c := range pack.Cases {
		if !strings.Contains(c.QuestionType, "swapped") {
			continue
		}
		hasSwapEv := false
		for _, pid := range c.EvidencePairIDs {
			if isSwapPrompt(pairByID[pid].Prompt) {
				hasSwapEv = true
				break
			}
		}
		checked[c.QuestionType]++
		wantSwapEv := c.QuestionType == "pobi-fallback-swapped-c1"
		if hasSwapEv != wantSwapEv {
			t.Fatalf("case %s (%s): hasSwapEvidence=%v, want %v (evidence=%v)",
				c.ID, c.QuestionType, hasSwapEv, wantSwapEv, c.EvidencePairIDs)
		}
	}
	for _, qt := range []string{"pobi-fallback-swapped-c0", "pobi-fallback-swapped-c1", "pobi-fallback-swapped-c2"} {
		if checked[qt] == 0 {
			t.Fatalf("expected cases of type %q, checked=%v", qt, checked)
		}
	}
}

func TestReviewFixMultiHopSkewedLargeAllocation(t *testing.T) {
	// Verify skewed multi-family 80-case allocations heavily weighted to
	// MultiHop on a single user succeed and pass full contract validation.
	cases := []struct {
		name     string
		families []Family
		weights  []int
		wantMH   int
	}{
		{
			name:     "all8-skewed-33-multihop",
			families: AllFamilies(),
			weights:  []int{1, 1, 1, 1, 5, 1, 1, 1}, // 33 MultiHop cases on user-1
			wantMH:   33,
		},
		{
			name:     "max-multifamily-79-multihop",
			families: []Family{FamilyMultiHop, FamilyErrata},
			weights:  []int{79, 1}, // maximum multi-family MultiHop allocation on user-1
			wantMH:   79,
		},
	}
	for idx, tc := range cases {
		req := requestAt(1190+idx, challenge.MaxCases, challenge.GradingBenchVersionV20)
		cfg := Config{
			Families: tc.families,
			Weights:  tc.weights,
		}
		pack, err := GenerateWithConfig(req, cfg)
		if err != nil {
			t.Fatalf("%s: GenerateWithConfig: %v", tc.name, err)
		}
		raw := mustMarshal(t, pack)
		rep := challenge.ValidateGenerated(raw, req)
		if !rep.Valid {
			t.Fatalf("%s: invalid (%d issues): %+v",
				tc.name, len(rep.Issues), rep.Issues[:min(5, len(rep.Issues))])
		}
		if rep.CaseCount != challenge.MaxCases {
			t.Fatalf("%s: case count=%d, want %d", tc.name, rep.CaseCount, challenge.MaxCases)
		}
		mhCount := 0
		for _, c := range pack.Cases {
			if strings.HasPrefix(c.QuestionType, "pobi-multihop-") {
				mhCount++
			}
		}
		if mhCount != tc.wantMH {
			t.Fatalf("%s: multihop cases=%d, want %d", tc.name, mhCount, tc.wantMH)
		}
	}

	// Verify buildMultiHopChunk directly at MaxCases=80 on a single user
	// preserves global pairwise disjointness across all chain roots.
	pairs, mhCases, err := buildMultiHopChunk(seedHex(1195), "user-1", challenge.MaxCases)
	if err != nil {
		t.Fatalf("buildMultiHopChunk(%d): %v", challenge.MaxCases, err)
	}
	if len(mhCases) != challenge.MaxCases || len(pairs) == 0 {
		t.Fatalf("unexpected chunk size: cases=%d pairs=%d", len(mhCases), len(pairs))
	}
	rootRe := regexp.MustCompile(`([A-Z][a-z]+ [A-Z][A-Za-z]+)'s `)
	var roots []string
	for _, c := range mhCases {
		m := rootRe.FindStringSubmatch(c.question)
		if len(m) < 2 {
			t.Fatalf("failed to extract root from question %q", c.question)
		}
		roots = append(roots, m[1])
	}
	for i := 0; i < len(roots); i++ {
		for j := i + 1; j < len(roots); j++ {
			if mhOverlaps(roots[i], roots[j]) {
				t.Fatalf("80-case multi-hop roots overlap: %q vs %q", roots[i], roots[j])
			}
		}
	}
}
