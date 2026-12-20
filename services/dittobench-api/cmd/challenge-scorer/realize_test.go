package main

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestApplySliceRealizationEnforceShadowAndOff(t *testing.T) {
	const hotkey = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
	p := challenge.ReferencePack(21, hotkey)
	p.GradingBenchVersion = challenge.GradingBenchVersionV20
	for i := range p.Cases {
		p.Cases[i].BenchVersion = challenge.GradingBenchVersionV20
	}
	raw, err := json.Marshal(p)
	if err != nil {
		t.Fatal(err)
	}
	compact, sum, err := challenge.CompactPack(raw)
	if err != nil {
		t.Fatal(err)
	}

	secret := []byte("0123456789abcdef0123456789abcdef")
	entries, err := challenge.CollectPackSkeletons(p, challenge.RealizeOptions{
		SeasonSecret:  secret,
		SliceSeed:     p.Generator.Seed,
		DecoysPerCase: 1,
	})
	if err != nil {
		t.Fatal(err)
	}
	bank := &challenge.RealizationBank{
		Contract:    challenge.RealizationBankContractV1,
		Model:       "test-flash-realizer",
		StyleKey:    "season-test",
		Paraphrases: map[string][]string{},
		Decoys:      map[string][]string{},
	}
	for _, e := range entries {
		if e.Kind == "record" {
			bank.Paraphrases[e.Digest] = []string{"Rewritten entry: " + e.Skeleton}
			bank.Decoys[e.Digest] = []string{"Walked past and ruled out: " + e.Skeleton}
		} else {
			bank.Paraphrases[e.Digest] = []string{"Please tell me: " + e.Skeleton}
		}
	}

	col := challenge.SliceDatasetColumn{
		ColumnID:            "c0",
		SubmissionID:        "sub-v20",
		OwnerKey:            "coldkey:owner",
		MinerHotkey:         hotkey,
		TreeSHA256:          strings.Repeat("a", 64),
		GradingBenchVersion: challenge.GradingBenchVersionV20,
		SliceSeed:           p.Generator.Seed,
		PackSHA256:          sum,
		Pack:                compact,
	}

	// Posture "off" leaves pack and rx weights untouched even if spec carries CaseRxWeights.
	offCol := col
	if summary, err := applySliceRealization(protocol.BenchVersionV20, &duelingRealizationSpec{
		Posture: "off",
		CaseRxWeights: map[string]map[string]float64{
			"c0": {p.Cases[0].ID: protocol.DuelingRxSolvedWeight},
		},
	}, &offCol); err != nil {
		t.Fatalf("off posture failed: %v", err)
	} else if summary != nil {
		t.Fatalf("off posture returned non-nil summary: %+v", summary)
	}
	if offCol.Realization != nil || offCol.PackSHA256 != sum || len(offCol.CaseRxWeights) != 0 {
		t.Fatalf("off posture mutated column: realization=%+v rx=%+v", offCol.Realization, offCol.CaseRxWeights)
	}

	one := 1
	zero := 0
	three := 3

	// Posture "shadow" runs RealizePack for telemetry without mutating col.Pack or CaseRxWeights.
	shadowCol := col
	shadowSpec := &duelingRealizationSpec{
		Posture:         "shadow",
		SeasonSecretHex: hex.EncodeToString(secret),
		DecoysPerCase:   &one,
		Bank:            bank,
	}
	shadowSummary, err := applySliceRealization(protocol.BenchVersionV20, shadowSpec, &shadowCol)
	if err != nil {
		t.Fatalf("shadow posture failed: %v", err)
	}
	if shadowSummary == nil || shadowSummary.Posture != "shadow" || shadowSummary.DecoysInjected == 0 || shadowSummary.RealizedRecords == 0 {
		t.Fatalf("expected populated shadow summary, got %+v", shadowSummary)
	}
	if shadowCol.Realization != nil || shadowCol.PackSHA256 != sum || len(shadowCol.CaseRxWeights) != 0 {
		t.Fatalf("shadow posture mutated column: realization=%+v sha=%s rx=%+v", shadowCol.Realization, shadowCol.PackSHA256, shadowCol.CaseRxWeights)
	}

	// Undersized season secret is refused in enforce posture.
	shortCol := col
	if _, err := applySliceRealization(protocol.BenchVersionV20, &duelingRealizationSpec{
		Posture:         "enforce",
		SeasonSecretHex: "deadbeef",
		Bank:            bank,
	}, &shortCol); err == nil {
		t.Fatal("expected error for undersized season_secret_hex")
	}

	// Missing skeleton collection reports 0 missing once bank is filled, >0 when bank
	// has fewer decoys than configured, and >0 when bank is empty.
	missingFull, err := collectMissingRealizationSkeletons(shadowSpec, []challenge.SliceDatasetColumn{col})
	if err != nil || len(missingFull) != 0 {
		t.Fatalf("expected 0 missing skeletons with full bank, got %d (err=%v)", len(missingFull), err)
	}
	missingMoreDecoys, err := collectMissingRealizationSkeletons(&duelingRealizationSpec{
		Posture:         "shadow",
		SeasonSecretHex: hex.EncodeToString(secret),
		DecoysPerCase:   &three,
		Bank:            bank,
	}, []challenge.SliceDatasetColumn{col})
	if err != nil || len(missingMoreDecoys) == 0 {
		t.Fatalf("expected missing record skeletons when decoys_per_case=3 exceeds 1 stored decoy, got %d (err=%v)", len(missingMoreDecoys), err)
	}
	missingEmpty, err := collectMissingRealizationSkeletons(&duelingRealizationSpec{
		Posture:         "enforce",
		SeasonSecretHex: hex.EncodeToString(secret),
		DecoysPerCase:   &one,
	}, []challenge.SliceDatasetColumn{col})
	if err != nil || len(missingEmpty) == 0 {
		t.Fatalf("expected >0 missing skeletons with empty bank, got %d (err=%v)", len(missingEmpty), err)
	}

	// Explicit decoys_per_case=0 disables decoy injection even when decoy templates exist.
	zeroDecoyCol := col
	zeroSummary, err := applySliceRealization(protocol.BenchVersionV20, &duelingRealizationSpec{
		Posture:         "shadow",
		SeasonSecretHex: hex.EncodeToString(secret),
		DecoysPerCase:   &zero,
		Bank:            bank,
	}, &zeroDecoyCol)
	if err != nil || zeroSummary == nil || zeroSummary.DecoysInjected != 0 {
		t.Fatalf("expected 0 decoys with explicit decoys_per_case=0, got summary=%+v err=%v", zeroSummary, err)
	}

	// Posture "enforce" realizes pack, injects decoys, and attaches rx weights.
	spec := &duelingRealizationSpec{
		Posture:         "enforce",
		SeasonSecretHex: hex.EncodeToString(secret),
		DecoysPerCase:   &one,
		Bank:            bank,
		CaseRxWeights: map[string]map[string]float64{
			"c0": {p.Cases[0].ID: protocol.DuelingRxSolvedWeight},
		},
	}
	summary, err := applySliceRealization(protocol.BenchVersionV20, spec, &col)
	if err != nil {
		t.Fatalf("enforce realization failed: %v", err)
	}
	if summary == nil || summary.Posture != "enforce" || summary.DecoysInjected == 0 {
		t.Fatalf("unexpected enforce summary: %+v", summary)
	}
	if col.Realization == nil {
		t.Fatal("expected Realization metadata to be populated")
	}
	if col.Realization.RealizedSHA256 != col.PackSHA256 || col.Realization.RealizedSHA256 == sum {
		t.Fatalf("unexpected realized digest: got %s (source %s)", col.Realization.RealizedSHA256, sum)
	}
	if col.Realization.DecoysInjected == 0 {
		t.Fatalf("expected decoys injected, got %+v", col.Realization)
	}
	if got := col.CaseRxWeights[p.Cases[0].ID]; got != protocol.DuelingRxSolvedWeight {
		t.Fatalf("CaseRxWeights[%s] = %v, want %v", p.Cases[0].ID, got, protocol.DuelingRxSolvedWeight)
	}

	// Enforce with an empty bank automatically discounts unrealized fallback cases to rx_solved_weight.
	fallbackCol := col
	fallbackCol.Pack = compact
	fallbackCol.PackSHA256 = sum
	fallbackCol.Realization = nil
	fallbackCol.CaseRxWeights = nil
	rx := 0.25
	fbSummary, err := applySliceRealization(protocol.BenchVersionV20, &duelingRealizationSpec{
		Posture:         "enforce",
		SeasonSecretHex: hex.EncodeToString(secret),
		DecoysPerCase:   &one,
		RxSolvedWeight:  &rx,
		Bank: &challenge.RealizationBank{
			Contract:    challenge.RealizationBankContractV1,
			Paraphrases: map[string][]string{},
		},
	}, &fallbackCol)
	if err != nil {
		t.Fatalf("enforce fallback realization failed: %v", err)
	}
	if fbSummary == nil || fbSummary.RxDiscountedCases == 0 || len(fallbackCol.CaseRxWeights) == 0 {
		t.Fatalf("expected fallback cases to be rx-discounted, summary=%+v rx=%+v", fbSummary, fallbackCol.CaseRxWeights)
	}
	for id, w := range fallbackCol.CaseRxWeights {
		if w != rx {
			t.Fatalf("fallback case %s got rx weight %v, want %v", id, w, rx)
		}
	}
}

func TestPlatformRealizationFillerBatchesAndPopulatesBank(t *testing.T) {
	var seenBatches int
	var seenSkeletons int
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != realizationBankPath || r.Method != http.MethodPost {
			t.Fatalf("unexpected request: %s %s", r.Method, r.URL.Path)
		}
		var req realizationBankFillRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			t.Fatalf("decode fill request: %v", err)
		}
		if req.LeaseID != "lease-1" || req.SeasonID != "season-1" {
			t.Fatalf("unexpected ids: %+v", req)
		}
		seenBatches++
		seenSkeletons += len(req.Skeletons)
		bank := challenge.RealizationBank{
			Contract:    challenge.RealizationBankContractV1,
			Model:       "google/gemini-2.5-flash",
			StyleKey:    "abcd1234",
			Paraphrases: map[string][]string{},
			Decoys:      map[string][]string{},
		}
		for _, s := range req.Skeletons {
			bank.Paraphrases[s.Digest] = []string{"Rewritten: " + s.Skeleton}
			if s.Kind == "record" {
				bank.Decoys[s.Digest] = []string{"Skipped: " + s.Skeleton}
			}
		}
		_ = json.NewEncoder(w).Encode(realizationBankFillResponse{
			Bank:          bank,
			BankSHA256:    strings.Repeat("b", 64),
			NewlyRealized: len(req.Skeletons),
		})
	}))
	defer srv.Close()

	client := &platformClient{base: srv.URL, token: "tok", http: srv.Client()}
	filler := platformRealizationFiller(client, "lease-1", "season-1")

	missing := make([]challenge.SkeletonEntry, 0, realizationFillBatchSize+3)
	for i := 0; i < realizationFillBatchSize+3; i++ {
		missing = append(missing, challenge.SkeletonEntry{
			Digest:   challenge.Digest([]byte(strings.Repeat("x", i+1))),
			Kind:     "record",
			Skeleton: "{S0} met {S1}.",
		})
	}
	bank, err := filler(context.Background(), missing)
	if err != nil {
		t.Fatalf("filler failed: %v", err)
	}
	if seenBatches != 2 || seenSkeletons != len(missing) {
		t.Fatalf("expected 2 batches / %d skeletons, got %d / %d", len(missing), seenBatches, seenSkeletons)
	}
	if bank == nil || bank.Model != "google/gemini-2.5-flash" {
		t.Fatalf("unexpected returned bank: %+v", bank)
	}
}
