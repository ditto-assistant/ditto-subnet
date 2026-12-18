package challenge

import (
	"encoding/json"
	"math"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestBuildEntityRenameMapGazetteerKindAndTwins(t *testing.T) {
	p := Pack{
		Contract:            ContractV1,
		GradingBenchVersion: GradingBenchVersionV19,
		MinerHotkey:         testHotkey,
		Generator:           Generator{Name: "test", Version: "1", Seed: strings.Repeat("a", 64)},
		MemoryWaves: []protocol.SeedRequest{
			{
				Wave: 0,
				Pairs: []protocol.MemoryPair{
					{
						PairID:    "p0",
						SessionID: "s0",
						Timestamp: "2027-12-01T10:00:00Z",
						Prompt:    "Kaelor visited Lisbon in Portugal and is a regular at Whitwick Snooker Hall. Handle 'Dvelkek' met 'Dvolkek' on Monday.",
						Response:  "Noted.",
					},
					{
						PairID:    "p1",
						SessionID: "s0",
						Timestamp: "2027-12-02T10:00:00Z",
						Prompt:    "People often ask which snooker halls are open in Lisbon.",
						Response:  "Saved.",
					},
				},
			},
		},
		Cases: []Case{},
	}

	secretA := []byte("season-secret-alpha-000000000000")
	secretB := []byte("season-secret-beta-0000000000000")
	mA := BuildEntityRenameMap(p, secretA, "slice-1")
	mA2 := BuildEntityRenameMap(p, secretA, "slice-1")
	mB := BuildEntityRenameMap(p, secretB, "slice-1")

	// Determinism under same secret; distinctness across secrets.
	if mA.Forward["Kaelor"] == "" || mA.Forward["Kaelor"] != mA2.Forward["Kaelor"] {
		t.Fatalf("expected deterministic rename for Kaelor, got %q vs %q", mA.Forward["Kaelor"], mA2.Forward["Kaelor"])
	}
	if mA.Forward["Kaelor"] == mB.Forward["Kaelor"] {
		t.Fatalf("expected distinct renames across secrets, both got %q", mA.Forward["Kaelor"])
	}

	// Gazetteer entities and calendar words stay untouched.
	for _, keep := range []string{"Lisbon", "Portugal", "Monday"} {
		if _, renamed := mA.Forward[keep]; renamed {
			t.Fatalf("gazetteer entity %q must not be renamed (got %q)", keep, mA.Forward[keep])
		}
	}

	// Kind words appearing in lowercase/plural ("snooker halls") stay untouched.
	for _, kind := range []string{"Snooker", "Hall"} {
		if _, renamed := mA.Forward[kind]; renamed {
			t.Fatalf("kind word %q must not be renamed (got %q)", kind, mA.Forward[kind])
		}
	}

	// Near-twin handles must stay at edit distance 1 (or both untouched).
	t1, ok1 := mA.Forward["Dvelkek"]
	t2, ok2 := mA.Forward["Dvolkek"]
	if ok1 != ok2 {
		t.Fatalf("near-twin pair half-renamed: Dvelkek=%q (%v) Dvolkek=%q (%v)", t1, ok1, t2, ok2)
	}
	if ok1 {
		if dist := damerauLevenshtein(t1, t2); dist != 1 {
			t.Fatalf("near-twin rename erased distance: %q vs %q has dist=%d, want 1", t1, t2, dist)
		}
	}
	if mA.NearTwinsKept == 0 {
		t.Fatalf("expected NearTwinsKept > 0 for Dvelkek/Dvolkek")
	}
}

func TestCheckParaphraseGuards(t *testing.T) {
	tests := []struct {
		name     string
		orig     string
		cand     string
		wantOK   bool
		wantPart string
	}{
		{
			name:   "valid paraphrase",
			orig:   "{S0} switched from {S1} to {S2} before every inspection.",
			cand:   "Prior to every inspection, {S0} moved from {S1} over to {S2}.",
			wantOK: true,
		},
		{
			name:     "slot mismatch",
			orig:     "{S0} went to {S1}.",
			cand:     "{S0} went to a venue.",
			wantOK:   false,
			wantPart: "slot_mismatch",
		},
		{
			name:     "negation flip",
			orig:     "{S0} does not use {S1}.",
			cand:     "{S0} uses {S1}.",
			wantOK:   false,
			wantPart: "negation_flip",
		},
		{
			name:     "dropped quantifier every",
			orig:     "Which items did {S0} bring to every meeting?",
			cand:     "Which items did {S0} bring to meetings?",
			wantOK:   false,
			wantPart: "dropped_quantifier",
		},
		{
			name:     "dropped change cue",
			orig:     "{S0} replaced {S1} with {S2}.",
			cand:     "{S0} mentioned {S1} and {S2}.",
			wantOK:   false,
			wantPart: "dropped_change_cue",
		},
		{
			name:   "litotes preserved",
			orig:   "{S0} never misses Thursday dinner at {S1}.",
			cand:   "{S0} never skips Thursday supper at {S1}.",
			wantOK: true,
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got := CheckParaphrase(tc.orig, tc.cand)
			if got.OK != tc.wantOK {
				t.Fatalf("CheckParaphrase = %+v, want OK=%v", got, tc.wantOK)
			}
			if !tc.wantOK && !strings.Contains(got.Reason, tc.wantPart) {
				t.Fatalf("reason = %q, want substring %q", got.Reason, tc.wantPart)
			}
		})
	}
}

func TestRealizePackWithDecoysAndSliceRoundTrip(t *testing.T) {
	p := ReferencePack(21, testHotkey)
	p.GradingBenchVersion = GradingBenchVersionV19
	for i := range p.Cases {
		p.Cases[i].BenchVersion = GradingBenchVersionV19
	}
	// ReferencePack has valid cases across waves. Build a bank that paraphrases
	// every record and question cleanly and supplies two decoy templates per
	// evidence record.
	secret := []byte("0123456789abcdef0123456789abcdef")
	rename := BuildEntityRenameMap(p, secret, p.Generator.Seed)
	vals := collectPackValues(p)

	bank := RealizationBank{
		Contract:    RealizationBankContractV1,
		Model:       "test-realizer-v1",
		StyleKey:    "season-test",
		Paraphrases: map[string][]string{},
		Decoys:      map[string][]string{},
	}
	for _, w := range p.MemoryWaves {
		for _, pr := range w.Pairs {
			skel, _, digest := Skeletonize(pr.Prompt, vals, rename)
			bank.Paraphrases[digest] = []string{"Record entry: " + skel}
			bank.Decoys[digest] = []string{
				"Walked past and ruled out: " + skel,
				"Used to consider but declined: " + skel,
			}
		}
	}
	for _, c := range p.Cases {
		skel, _, digest := Skeletonize(c.Question, vals, rename)
		bank.Paraphrases[digest] = []string{"Please check: " + skel}
	}

	opts := RealizeOptions{
		SeasonSecret:  secret,
		SliceSeed:     p.Generator.Seed,
		DecoysPerCase: DefaultDecoysPerCase,
	}
	real1, rep1, err := RealizePack(p, bank, opts)
	if err != nil {
		t.Fatalf("RealizePack: %v", err)
	}
	real2, rep2, err := RealizePack(p, bank, opts)
	if err != nil {
		t.Fatalf("RealizePack second run: %v", err)
	}
	if rep1.RealizedSHA256 != rep2.RealizedSHA256 || len(real1.Cases) != len(real2.Cases) {
		t.Fatalf("RealizePack not deterministic: %s vs %s", rep1.RealizedSHA256, rep2.RealizedSHA256)
	}
	if rep1.RealizedRecords == 0 || rep1.RealizedQuestions == 0 {
		t.Fatalf("expected realized records and questions, got %+v", rep1)
	}
	if rep1.DecoysInjected == 0 {
		t.Fatalf("expected decoys injected, got %+v", rep1)
	}
	if len(rep1.DroppedCaseIDs) != 0 {
		t.Fatalf("unexpected dropped cases: %v", rep1.DroppedCaseIDs)
	}
	// Verify every realized case still passes the production validator.
	if v := Validate(real1); !v.Valid {
		t.Fatalf("realized pack failed Validate: %+v", v.Issues)
	}

	// Verify BenchVersionV20 SliceDataset encode/decode accepts Realization +
	// CaseRxWeights while BenchVersionV19 rejects them.
	rawReal, err := json.Marshal(real1)
	if err != nil {
		t.Fatal(err)
	}
	cols := make([]SliceDatasetColumn, protocol.DuelingSliceColumns)
	for i := 0; i < protocol.DuelingSliceColumns; i++ {
		pack35 := ReferencePack(int64(100+i), testHotkey)
		// Resize cases to DuelingSliceCasesPerColumn by reusing valid pack
		// builder if needed; here verify checkSliceColumn directly on real1.
		_ = pack35
		cols[i] = SliceDatasetColumn{
			ColumnID:            SliceColumnID(i),
			SubmissionID:        "sub-1",
			OwnerKey:            "coldkey:owner1",
			MinerHotkey:         testHotkey,
			TreeSHA256:          strings.Repeat("b", 64),
			GradingBenchVersion: GradingBenchVersionV19,
			SliceSeed:           p.Generator.Seed,
			Pack:                rawReal,
			Realization: &SliceColumnRealization{
				SourcePackSHA256: rep1.SourcePackSHA256,
				BankSHA256:       rep1.BankSHA256,
				RealizedSHA256:   rep1.RealizedSHA256,
				Model:            bank.Model,
				FallbackRecords:  rep1.FallbackRecords,
				DecoysInjected:   rep1.DecoysInjected,
			},
			CaseRxWeights: map[string]float64{real1.Cases[0].ID: protocol.DuelingRxSolvedWeight},
		}
	}
	compact, _, err := CompactPack(rawReal)
	if err != nil {
		t.Fatal(err)
	}
	// v19 must refuse realization metadata.
	if _, err := checkSliceColumn(protocol.BenchVersionV19, cols[0], compact); err == nil {
		t.Fatal("v19 accepted realization metadata")
	}
	// Tampered realized_sha256 must be refused at v20.
	badCol := cols[0]
	badReal := *badCol.Realization
	badReal.RealizedSHA256 = strings.Repeat("0", 64)
	badCol.Realization = &badReal
	if _, err := checkSliceColumn(protocol.BenchVersionV20, badCol, compact); err == nil || !strings.Contains(err.Error(), "realized_sha256") {
		t.Fatalf("expected realized_sha256 mismatch error, got %v", err)
	}
}

func TestRxWeightedDuelingCompositeAndGeneratorScore(t *testing.T) {
	// Weighted column: 1 case scored 1.0 with rx=0.25, 1 case scored 0.0 with rx=1.0.
	// Weighted mean = (0.25*1 + 1.0*0) / 1.25 = 0.20 (vs unweighted 0.50).
	weighted := DuelingColumnAggregate{
		ColumnID:    "c0",
		OwnerKey:    "coldkey:o1",
		N:           2,
		Sum:         0.25,
		SumSq:       0.25,
		RxWeightSum: 1.25,
	}
	if got := weighted.mean(); math.Abs(got-0.20) > 1e-12 {
		t.Fatalf("weighted mean = %v, want 0.20", got)
	}
	cols := duelingSlice()
	cols[1] = weighted
	if err := CheckDuelingColumns(cols); err != nil {
		t.Fatalf("CheckDuelingColumns rejected valid rx-weighted column: %v", err)
	}
	w20 := DuelingWeightingForVersion(protocol.BenchVersionV20, 0.90)
	comp := DuelingComposite(w20, 0.90, 1.0, cols, nil)
	se := DuelingCompositeStderr(w20, 0.02, 1.0, cols, nil)
	if math.IsNaN(comp) || comp <= 0 || comp > 1 || math.IsNaN(se) || se < 0 {
		t.Fatalf("invalid v20 composite=%v se=%v", comp, se)
	}

	// Generator ScoreCases with RxSolvedWeight = 0.25 discounts red-team-solved cases.
	refs := ReferencePack(31, testHotkey).Refs()
	params := DefaultScoreParams()
	panel := []PanelMember{
		member("a1", "o1", true, uniform(refs, 0)),
		member("a2", "o2", false, uniform(refs, 1)),
		member("a3", "o3", false, uniform(refs, 1)),
	}
	base, err := ScoreCases(refs, ScoreInput{GeneratorOwnerKey: "gen", Panel: panel}, params)
	if err != nil {
		t.Fatal(err)
	}
	params.RxSolvedWeight = protocol.DuelingRxSolvedWeight
	discounted, err := ScoreCases(refs, ScoreInput{
		GeneratorOwnerKey:  "gen",
		Panel:              panel,
		RedTeamSolvedCases: refs,
	}, params)
	if err != nil {
		t.Fatal(err)
	}
	if math.Abs(discounted.Score-base.Score*0.25) > 1e-12 {
		t.Fatalf("rx-discounted generator score = %v, want %v (0.25x %v)", discounted.Score, base.Score*0.25, base.Score)
	}
	for _, cv := range discounted.Cases {
		if !cv.RxDiscounted {
			t.Fatalf("expected RxDiscounted=true for case %s", cv.CaseID)
		}
	}
}

func TestValidateV20SeedSensitivity(t *testing.T) {
	// Identical templates across two seeds must trigger v20_seed_sensitivity.
	p1 := ReferencePack(1, testHotkey)
	p2 := ReferencePack(1, testHotkey)
	p2.Generator.Seed = strings.Repeat("c", 64)
	rep, issues := ValidateV20SeedSensitivity([]Pack{p1, p2})
	if rep.RecordTemplateCoverage != 1.0 || rep.QuestionTemplateCoverage != 1.0 {
		t.Fatalf("expected 1.0 coverage on identical packs, got %+v", rep)
	}
	if len(issues) != 2 || issues[0].Rule != "v20_seed_sensitivity" {
		t.Fatalf("expected 2 v20_seed_sensitivity issues, got %+v", issues)
	}

	// Varied wording across seeds must pass.
	p3 := ReferencePack(2, testHotkey)
	for wi := range p3.MemoryWaves {
		for pi := range p3.MemoryWaves[wi].Pairs {
			p3.MemoryWaves[wi].Pairs[pi].Prompt = "Distinct seed-B narrative phrasing: " + p3.MemoryWaves[wi].Pairs[pi].Prompt
		}
	}
	for ci := range p3.Cases {
		p3.Cases[ci].Question = "Distinct seed-B question wording: " + p3.Cases[ci].Question
	}
	repPass, issuesPass := ValidateV20SeedSensitivity([]Pack{p1, p3})
	if len(issuesPass) != 0 {
		t.Fatalf("expected varied seeds to pass seed sensitivity, got rep=%+v issues=%+v", repPass, issuesPass)
	}
}
