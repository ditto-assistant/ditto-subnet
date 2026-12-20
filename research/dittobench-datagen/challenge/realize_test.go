package challenge

import (
	"encoding/json"
	"fmt"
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

func TestGazetteerPreservesSouthKoreaAndTanzania(t *testing.T) {
	p := ReferencePack(3, testHotkey)
	p.MemoryWaves[0].Pairs[0].Prompt = "Zelkov traveled between South Korea and Tanzania with Maren."
	rename := BuildEntityRenameMap(p, []byte("secret-v20"), "slice-geo")
	for _, keep := range []string{"South", "Korea", "Tanzania"} {
		if got, renamed := rename.Forward[keep]; renamed {
			t.Fatalf("gazetteer token %q was renamed to %q", keep, got)
		}
	}
	if _, ok := rename.Forward["Zelkov"]; !ok {
		t.Fatalf("invented proper name Zelkov should be renamed")
	}
}

func TestCheckSliceColumnRejectsDroppedCaseStillInPack(t *testing.T) {
	p := ReferencePack(2, testHotkey)
	p.GradingBenchVersion = GradingBenchVersionV19
	rawPack, err := json.Marshal(p)
	if err != nil {
		t.Fatal(err)
	}
	compact, packSum, err := CompactPack(rawPack)
	if err != nil {
		t.Fatal(err)
	}
	retainedID := p.Cases[0].ID
	col := SliceDatasetColumn{
		ColumnID: "c0", SubmissionID: "sub-c0", OwnerKey: "coldkey:o0",
		MinerHotkey: testHotkey, TreeSHA256: Digest([]byte("tree:c0")),
		GradingBenchVersion: GradingBenchVersionV19, SliceSeed: p.Generator.Seed,
		Pack: compact, PackSHA256: packSum,
		Realization: &SliceColumnRealization{
			SourcePackSHA256: packSum,
			BankSHA256:       Digest([]byte("bank")),
			RealizedSHA256:   packSum,
			DroppedCaseIDs:   []string{retainedID},
		},
	}
	if _, err := checkSliceColumn(protocol.BenchVersionV20, col, compact); err == nil {
		t.Fatalf("expected error when dropped_case_ids contains retained case %q", retainedID)
	}
}

func TestDecoyMatchesEquivalentMoneySurfaceForm(t *testing.T) {
	secret := []byte("v20-money-decoy-secret-32-bytes!")
	p := ReferencePack(MinCases, testHotkey)
	p.GradingBenchVersion = GradingBenchVersionV19
	// Replace case 0 and its evidence record with an AnswerMoney case whose
	// evidence uses formatted major-unit dollars ("$1,620.00") while
	// ExpectedAnswer is integer minor units ("162000").
	evID := p.Cases[0].EvidencePairIDs[0]
	var evPrompt string
	for wi := range p.MemoryWaves {
		for pi := range p.MemoryWaves[wi].Pairs {
			if p.MemoryWaves[wi].Pairs[pi].PairID == evID {
				evPrompt = "Quick memo: approved deposit for Halvor is $1,620.00."
				p.MemoryWaves[wi].Pairs[pi].Prompt = evPrompt
				p.MemoryWaves[wi].Pairs[pi].Response = "Noted for Halvor."
			}
		}
	}
	p.Cases[0].Question = "What is the approved deposit for Halvor?"
	p.Cases[0].ExpectedAnswer = "162000"
	p.Cases[0].AnswerKind = protocol.AnswerMoney
	p.Cases[0].DistractorAnswers = []string{"150000"}

	rename := BuildEntityRenameMap(p, secret, p.Generator.Seed)
	vals := collectPackValues(p)
	skel, slots, digest := Skeletonize(evPrompt, vals, rename)
	if len(slots) < 2 {
		t.Fatalf("expected >= 2 slots (entity + money), got skel=%q slots=%v", skel, slots)
	}
	bank := RealizationBank{
		Contract:    RealizationBankContractV1,
		Paraphrases: map[string][]string{digest: {skel}},
		Decoys:      map[string][]string{digest: {"We considered " + skel + " and declined it."}},
	}
	out, rep, err := RealizePack(p, bank, RealizeOptions{
		SeasonSecret:  secret,
		SliceSeed:     p.Generator.Seed,
		DecoysPerCase: 1,
	})
	if err != nil {
		t.Fatalf("RealizePack failed: %v", err)
	}
	if rep.DecoysInjected != 1 {
		t.Fatalf("expected 1 injected decoy, got %d", rep.DecoysInjected)
	}
	var decoyPrompt string
	for _, w := range out.MemoryWaves {
		for _, pr := range w.Pairs {
			if strings.HasPrefix(pr.PairID, "v20d_") {
				decoyPrompt = pr.Prompt
			}
		}
	}
	if decoyPrompt == "" {
		t.Fatal("decoy pair missing from realized pack")
	}
	if strings.Contains(decoyPrompt, "1,620") || strings.Contains(decoyPrompt, "1620") {
		t.Fatalf("decoy retained gold money amount: %q", decoyPrompt)
	}
	renamedEntity := rename.Apply("Halvor")
	if !strings.Contains(decoyPrompt, renamedEntity) {
		t.Fatalf("decoy corrupted unrelated entity slot %q: %q", renamedEntity, decoyPrompt)
	}
	// An unrelated grouped quantity ("162,000") must NOT match minor-unit gold "162000".
	if slotMatchesGold("162,000", p.Cases[0], out.Cases[0], rename) {
		t.Fatal("slotMatchesGold matched grouped unrelated quantity 162,000 against minor-unit gold 162000")
	}
	if !slotMatchesGold("$1,620.00", p.Cases[0], out.Cases[0], rename) || !slotMatchesGold("1,620", p.Cases[0], out.Cases[0], rename) {
		t.Fatal("slotMatchesGold should still match equivalent major-unit forms $1,620.00 and 1,620")
	}
}

func TestCheckQuestionRecordLinkageRejectsDroppedQuestionStem(t *testing.T) {
	rename := EntityRenameMap{}
	origQ := "What venue did Halvor book for the workshop?"
	origEv := []string{"Halvor booked the harbor venue for the workshop."}
	// Realized question drops the shared stem "venue".
	if CheckQuestionRecordLinkage(origQ, origEv, "Where did Halvor host the workshop?", origEv, rename) {
		t.Fatal("expected CheckQuestionRecordLinkage to reject a realized question that dropped shared stem 'venue'")
	}
}

func TestCheckSliceColumnRejectsUnknownOrDroppedCaseRxWeights(t *testing.T) {
	p := ReferencePack(2, testHotkey)
	p.GradingBenchVersion = GradingBenchVersionV20
	rawPack, err := json.Marshal(p)
	if err != nil {
		t.Fatal(err)
	}
	compact, packSum, err := CompactPack(rawPack)
	if err != nil {
		t.Fatal(err)
	}
	col := SliceDatasetColumn{
		ColumnID: "c0", SubmissionID: "sub-c0", OwnerKey: "coldkey:o0",
		MinerHotkey: testHotkey, TreeSHA256: Digest([]byte("tree:c0")),
		GradingBenchVersion: GradingBenchVersionV20, SliceSeed: p.Generator.Seed,
		Pack: compact, PackSHA256: packSum,
		CaseRxWeights: map[string]float64{"nonexistent-case-99": 0.25},
	}
	if _, err := checkSliceColumn(protocol.BenchVersionV20, col, compact); err == nil {
		t.Fatal("expected error when case_rx_weights names a case absent from the pack")
	}
}

func TestCollectPackSkeletonsMatchesRealizePackAndTracksUnrealizedCases(t *testing.T) {
	p := ReferencePack(22, testHotkey)
	p.GradingBenchVersion = GradingBenchVersionV20
	for i := range p.Cases {
		p.Cases[i].BenchVersion = GradingBenchVersionV20
	}
	secret := []byte("0123456789abcdef0123456789abcdef")
	opts := RealizeOptions{
		SeasonSecret:  secret,
		SliceSeed:     p.Generator.Seed,
		DecoysPerCase: 1,
	}
	entries, err := CollectPackSkeletons(p, opts)
	if err != nil {
		t.Fatalf("CollectPackSkeletons failed: %v", err)
	}
	if len(entries) == 0 {
		t.Fatal("expected non-empty skeletons from ReferencePack")
	}
	// Populate a full bank solely from CollectPackSkeletons output: RealizePack
	// must hit 0 fallbacks and 0 unrealized cases.
	fullBank := RealizationBank{
		Contract:    RealizationBankContractV1,
		Model:       "test-model",
		StyleKey:    "test-style",
		Paraphrases: map[string][]string{},
		Decoys:      map[string][]string{},
	}
	for _, e := range entries {
		if e.Kind == "record" {
			fullBank.Paraphrases[e.Digest] = []string{"Note logged: " + e.Skeleton}
			fullBank.Decoys[e.Digest] = []string{"Declined earlier: " + e.Skeleton}
		} else {
			fullBank.Paraphrases[e.Digest] = []string{"Answer carefully: " + e.Skeleton}
		}
	}
	_, fullRep, err := RealizePack(p, fullBank, opts)
	if err != nil {
		t.Fatalf("RealizePack with full bank failed: %v", err)
	}
	if fullRep.FallbackRecords != 0 || fullRep.FallbackQuestions != 0 {
		t.Fatalf("expected 0 fallbacks when bank built from CollectPackSkeletons, got rec=%d q=%d",
			fullRep.FallbackRecords, fullRep.FallbackQuestions)
	}
	if len(fullRep.UnrealizedCaseIDs) != 0 {
		t.Fatalf("expected 0 unrealized cases with full bank, got %v", fullRep.UnrealizedCaseIDs)
	}

	// Empty bank: every surviving case must appear in UnrealizedCaseIDs.
	emptyBank := RealizationBank{
		Contract:    RealizationBankContractV1,
		Paraphrases: map[string][]string{},
	}
	outEmpty, emptyRep, err := RealizePack(p, emptyBank, opts)
	if err != nil {
		t.Fatalf("RealizePack with empty bank failed: %v", err)
	}
	if len(emptyRep.UnrealizedCaseIDs) != len(outEmpty.Cases) {
		t.Fatalf("expected all %d surviving cases unrealized on empty bank, got %d",
			len(outEmpty.Cases), len(emptyRep.UnrealizedCaseIDs))
	}
}

func TestRealizationBankDigestCrossLanguageParity(t *testing.T) {
	// Pinned against Python ditto.api_server.dueling_realization.bank_digest.
	full := RealizationBank{
		Contract: RealizationBankContractV1,
		Model:    "google/gemini-2.5-flash",
		StyleKey: "season-style-1",
		Paraphrases: map[string][]string{
			"b": {"{S0} < {S1} & {S2} > ok\u2028line\u2029end"},
			"a": {"plain {S0}"},
		},
		Decoys: map[string][]string{
			"b": {"decoy {S0} & {S1}"},
		},
	}
	gotFull, err := full.Digest()
	if err != nil {
		t.Fatalf("full.Digest(): %v", err)
	}
	const wantFull = "fcb39a930af469501c8afb34843b98d201ede240f0b696aaa4db4b724d0b1c61"
	if gotFull != wantFull {
		t.Fatalf("full.Digest() = %s, want %s", gotFull, wantFull)
	}

	minimal := RealizationBank{
		Contract: RealizationBankContractV1,
		Paraphrases: map[string][]string{
			"a": {"only para {S0}"},
		},
	}
	gotMinimal, err := minimal.Digest()
	if err != nil {
		t.Fatalf("minimal.Digest(): %v", err)
	}
	const wantMinimal = "74408de72d412d623df6a2d409d66406976195bf6705cd45b54b1c78019c2fdb"
	if gotMinimal != wantMinimal {
		t.Fatalf("minimal.Digest() = %s, want %s", gotMinimal, wantMinimal)
	}
}

func TestRealizePackRenamesListItemsAndForbiddenAndProtectsDirectionAndSimultaneousApply(t *testing.T) {
	// 1. Simultaneous Apply must not chain-replace an already emitted pseudo-name.
	rm := EntityRenameMap{
		Forward: map[string]string{
			"Alpha": "Beta",
			"Beta":  "Gamma",
		},
	}
	if got := rm.Apply("Alpha met Beta."); got != "Beta met Gamma." {
		t.Fatalf("simultaneous Apply failed: got %q, want %q", got, "Beta met Gamma.")
	}

	// 2. Pack with AnswerList (AnswerItems + AnswerItemAcceptAny), AnswerDirection,
	// ForbiddenAnswer, and unique non-evidence filler records.
	const hotkey = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
	p := ReferencePack(8, hotkey)
	p.GradingBenchVersion = GradingBenchVersionV20
	for i := range p.Cases {
		p.Cases[i].BenchVersion = GradingBenchVersionV20
	}
	// Add a list case with proper-noun items and a direction case to an existing wave.
	w := &p.MemoryWaves[0]
	w.Pairs = append(w.Pairs,
		protocol.MemoryPair{
			PairID:    "p_list_ev",
			SessionID: "s_list",
			Timestamp: "2026-01-10T10:00:00Z",
			Prompt:    "My two favorite studios are Kestrel and Peregrine, not Falcon.",
			Response:  "Noted.",
		},
		protocol.MemoryPair{
			PairID:    "p_dir_ev",
			SessionID: "s_dir",
			Timestamp: "2026-01-11T10:00:00Z",
			Prompt:    "After the initial decrease in January, the quarterly quota Increased after Q1 review.",
			Response:  "Noted.",
		},
	)
	// Add 100 unique one-off filler records that are NOT cited by any case.
	for i := 0; i < 100; i++ {
		w.Pairs = append(w.Pairs, protocol.MemoryPair{
			PairID:    fmt.Sprintf("p_filler_%d", i),
			SessionID: "s_fill",
			Timestamp: fmt.Sprintf("2026-01-12T10:%02d:%02dZ", i/60, i%60),
			Prompt:    fmt.Sprintf("Background unique journal entry number %d about weather variant %c.", i, 'a'+(i%26)),
			Response:  "Okay.",
		})
	}
	p.Cases = append(p.Cases,
		Case{
			MemoryCase: protocol.MemoryCase{
				ID:                  "c_list_rename",
				BenchVersion:        GradingBenchVersionV20,
				Question:            "Which two studios are my favorites?",
				AnswerKind:          protocol.AnswerList,
				ExpectedAnswer:      "Kestrel, Peregrine",
				AnswerItems:         []string{"Kestrel", "Peregrine"},
				AnswerItemAcceptAny: [][]string{{"Kestrel"}, {"Peregrine"}},
				DistractorAnswers:   []string{"Falcon"},
				ForbiddenAnswer:     "Falcon",
			},
			UserID:          w.UserID,
			RunAfterWave:    len(p.MemoryWaves) - 1,
			EvidencePairIDs: []string{"p_list_ev"},
		},
		Case{
			MemoryCase: protocol.MemoryCase{
				ID:                "c_dir_rename",
				BenchVersion:      GradingBenchVersionV20,
				Question:          "Did the quarterly quota go up or down after Q1 review?",
				AnswerKind:        protocol.AnswerDirection,
				ExpectedAnswer:    "increase",
				DistractorAnswers: []string{"decrease"},
			},
			UserID:          w.UserID,
			RunAfterWave:    len(p.MemoryWaves) - 1,
			EvidencePairIDs: []string{"p_dir_ev"},
		},
	)
	if rep := Validate(p); !rep.Valid {
		t.Fatalf("fixture pack invalid before realization: %+v", rep.Issues)
	}

	opts := RealizeOptions{
		SeasonSecret:  []byte("0123456789abcdef0123456789abcdef"),
		SliceSeed:     p.Generator.Seed,
		DecoysPerCase: 1,
	}
	skels, err := CollectPackSkeletons(p, opts)
	if err != nil {
		t.Fatalf("CollectPackSkeletons: %v", err)
	}
	// Unique one-off filler records (100 of them, each count=1) must NOT bloat
	// CollectPackSkeletons.
	if len(skels) > 60 {
		t.Fatalf("expected CollectPackSkeletons to skip unique one-off filler records, got %d skeletons", len(skels))
	}

	emptyBank := RealizationBank{
		Contract:    RealizationBankContractV1,
		Paraphrases: map[string][]string{},
	}
	realized, rep, err := RealizePack(p, emptyBank, opts)
	if err != nil {
		t.Fatalf("RealizePack failed: %v", err)
	}
	if len(rep.DroppedCaseIDs) != 0 {
		t.Fatalf("expected 0 dropped cases on list/direction/forbidden pack, got %v (reasons=%v)", rep.DroppedCaseIDs, rep.DropReasons)
	}
	if len(realized.Cases) != len(p.Cases) {
		t.Fatalf("case count changed: got %d, want %d", len(realized.Cases), len(p.Cases))
	}
	// Verify AnswerItems were renamed alongside ExpectedAnswer.
	for _, c := range realized.Cases {
		if c.ID == "c_list_rename" {
			if c.AnswerItems[0] == "Kestrel" || c.AnswerItems[1] == "Peregrine" {
				t.Fatalf("expected list AnswerItems to be entity-renamed, got %v", c.AnswerItems)
			}
			if c.ForbiddenAnswer == "Falcon" {
				t.Fatalf("expected ForbiddenAnswer to be entity-renamed, got %q", c.ForbiddenAnswer)
			}
		}
	}
}

func TestRealizePackAtomicPairLengthGuard(t *testing.T) {
	const hotkey = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
	p := ReferencePack(8, hotkey)
	p.GradingBenchVersion = GradingBenchVersionV20
	for i := range p.Cases {
		p.Cases[i].BenchVersion = GradingBenchVersionV20
	}
	// Create a short 3-char proper name ("Zor") that expands to a longer pseudo-name
	// when renamed, and pad responses to MaxPairTextRunes so renaming expands them
	// past MaxPairTextRunes.
	pad := strings.Repeat("x", MaxPairTextRunes-len("Zor "))
	w := &p.MemoryWaves[0]
	w.Pairs = append(w.Pairs,
		protocol.MemoryPair{
			PairID:    "p_ev_long_resp",
			SessionID: "s_len",
			Timestamp: "2026-01-10T10:00:00Z",
			Prompt:    "My studio contact switched from Vex to Zor.",
			Response:  "Zor " + pad,
		},
		protocol.MemoryPair{
			PairID:    "p_fill_long_resp",
			SessionID: "s_len",
			Timestamp: "2026-01-10T10:01:00Z",
			Prompt:    "Background mention of Zor yesterday.",
			Response:  "Zor " + pad,
		},
	)
	p.Cases = append(p.Cases, Case{
		MemoryCase: protocol.MemoryCase{
			ID:                "c_len_ev",
			BenchVersion:      GradingBenchVersionV20,
			Question:          "Who is my studio contact?",
			AnswerKind:        protocol.AnswerValue,
			ExpectedAnswer:    "Zor",
			DistractorAnswers: []string{"Vex"},
		},
		UserID:          w.UserID,
		RunAfterWave:    len(p.MemoryWaves) - 1,
		EvidencePairIDs: []string{"p_ev_long_resp"},
	})
	if rep := Validate(p); !rep.Valid {
		t.Fatalf("fixture invalid before realization: %+v", rep.Issues)
	}

	opts := RealizeOptions{
		SeasonSecret:  []byte("0123456789abcdef0123456789abcdef"),
		SliceSeed:     p.Generator.Seed,
		DecoysPerCase: 0,
	}
	rename := BuildEntityRenameMap(p, opts.SeasonSecret, opts.SliceSeed)
	zorPseudo, ok := rename.Forward["Zor"]
	if !ok || len(zorPseudo) <= len("Zor") {
		t.Fatalf("expected Zor to rename to a longer pseudo-name, got %q (ok=%v)", zorPseudo, ok)
	}

	out, _, err := RealizePack(p, RealizationBank{
		Contract:    RealizationBankContractV1,
		Paraphrases: map[string][]string{},
	}, opts)
	if err != nil {
		t.Fatalf("RealizePack failed: %v", err)
	}
	for _, pr := range out.MemoryWaves[0].Pairs {
		switch pr.PairID {
		case "p_ev_long_resp":
			// Atomic fallback: neither prompt nor response carries mixed entity names.
			if strings.Contains(pr.Prompt, zorPseudo) || strings.Contains(pr.Response, zorPseudo) {
				t.Fatalf("evidence pair mixed/partially renamed when response overflowed: prompt=%q resp_len=%d", pr.Prompt, len(pr.Response))
			}
			if !strings.Contains(pr.Prompt, "Zor") || !strings.Contains(pr.Response, "Zor") {
				t.Fatalf("evidence pair did not retain original pair atomically")
			}
		case "p_fill_long_resp":
			// Filler pair uses renamed prompt + neutral "Noted." response (no original entity leak).
			if !strings.Contains(pr.Prompt, zorPseudo) || strings.Contains(pr.Prompt, "Zor") {
				t.Fatalf("filler prompt expected renamed entity %q, got %q", zorPseudo, pr.Prompt)
			}
			if pr.Response != "Noted." {
				t.Fatalf("filler oversized response expected neutral 'Noted.', got len=%d", len(pr.Response))
			}
		}
	}
}
