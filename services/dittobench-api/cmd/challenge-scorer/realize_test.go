package main

import (
	"encoding/hex"
	"encoding/json"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestApplySliceRealizationEnforceAndOff(t *testing.T) {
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
	rename := challenge.BuildEntityRenameMap(p, secret, p.Generator.Seed)
	var vals []string
	for _, c := range p.Cases {
		vals = append(vals, c.ExpectedAnswer)
		vals = append(vals, c.AcceptAny...)
		vals = append(vals, c.DistractorAnswers...)
		vals = append(vals, c.DumpGuard...)
	}
	bank := &challenge.RealizationBank{
		Contract:    challenge.RealizationBankContractV1,
		Model:       "test-flash-realizer",
		StyleKey:    "season-test",
		Paraphrases: map[string][]string{},
		Decoys:      map[string][]string{},
	}
	for _, w := range p.MemoryWaves {
		for _, pr := range w.Pairs {
			skel, _, digest := challenge.Skeletonize(pr.Prompt, vals, rename)
			bank.Paraphrases[digest] = []string{"Rewritten entry: " + skel}
			bank.Decoys[digest] = []string{"Walked past and ruled out: " + skel}
		}
	}
	for _, c := range p.Cases {
		skel, _, digest := challenge.Skeletonize(c.Question, vals, rename)
		bank.Paraphrases[digest] = []string{"Please tell me: " + skel}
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
	if err := applySliceRealization(protocol.BenchVersionV20, &duelingRealizationSpec{
		Posture: "off",
		CaseRxWeights: map[string]map[string]float64{
			"c0": {p.Cases[0].ID: protocol.DuelingRxSolvedWeight},
		},
	}, &offCol); err != nil {
		t.Fatalf("off posture failed: %v", err)
	}
	if offCol.Realization != nil || offCol.PackSHA256 != sum || len(offCol.CaseRxWeights) != 0 {
		t.Fatalf("off posture mutated column: realization=%+v rx=%+v", offCol.Realization, offCol.CaseRxWeights)
	}

	// Undersized season secret is refused in enforce posture.
	shortCol := col
	if err := applySliceRealization(protocol.BenchVersionV20, &duelingRealizationSpec{
		Posture:         "enforce",
		SeasonSecretHex: "deadbeef",
		Bank:            bank,
	}, &shortCol); err == nil {
		t.Fatal("expected error for undersized season_secret_hex")
	}

	// Posture "enforce" realizes pack, injects decoys, and attaches rx weights.
	spec := &duelingRealizationSpec{
		Posture:         "enforce",
		SeasonSecretHex: hex.EncodeToString(secret),
		DecoysPerCase:   1,
		Bank:            bank,
		CaseRxWeights: map[string]map[string]float64{
			"c0": {p.Cases[0].ID: protocol.DuelingRxSolvedWeight},
		},
	}
	if err := applySliceRealization(protocol.BenchVersionV20, spec, &col); err != nil {
		t.Fatalf("enforce realization failed: %v", err)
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
}
