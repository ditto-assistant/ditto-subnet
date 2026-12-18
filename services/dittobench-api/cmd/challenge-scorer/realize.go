package main

import (
	"encoding/hex"
	"encoding/json"
	"fmt"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// duelingRealizationSpec carries optional bench >= 20 slice realization inputs
// from Platform (season secret, signed realization bank, decoy count, and
// per-column red-team rx weights). Omitted below v20 or while posture is "off".
type duelingRealizationSpec struct {
	Posture         string                        `json:"posture,omitempty"` // "off" | "shadow" | "enforce"
	SeasonSecretHex string                        `json:"season_secret_hex,omitempty"`
	DecoysPerCase   int                           `json:"decoys_per_case,omitempty"`
	Bank            *challenge.RealizationBank    `json:"bank,omitempty"`
	CaseRxWeights   map[string]map[string]float64 `json:"case_rx_weights,omitempty"`
}

func applySliceRealization(benchVersion int, spec *duelingRealizationSpec, col *challenge.SliceDatasetColumn) error {
	if !protocol.DuelingRealizedBenchVersion(benchVersion) || spec == nil || spec.Posture == "" || spec.Posture == "off" {
		return nil
	}
	if weights := spec.CaseRxWeights[col.ColumnID]; len(weights) > 0 {
		copied := make(map[string]float64, len(weights))
		for k, v := range weights {
			copied[k] = v
		}
		col.CaseRxWeights = copied
	}
	if spec.Posture != "enforce" || spec.Bank == nil {
		return nil
	}
	secret, err := hex.DecodeString(spec.SeasonSecretHex)
	if err != nil || len(secret) != challenge.SeasonSecretBytes {
		return fmt.Errorf("column %s: invalid realization season_secret_hex (must decode to %d bytes)", col.ColumnID, challenge.SeasonSecretBytes)
	}
	p, err := challenge.Decode(col.Pack)
	if err != nil {
		return fmt.Errorf("column %s: decode source pack for realization: %w", col.ColumnID, err)
	}
	decoys := spec.DecoysPerCase
	if decoys == 0 {
		decoys = challenge.DefaultDecoysPerCase
	}
	realized, rep, err := challenge.RealizePack(p, *spec.Bank, challenge.RealizeOptions{
		SeasonSecret:  secret,
		SliceSeed:     col.SliceSeed,
		DecoysPerCase: decoys,
	})
	if err != nil {
		return fmt.Errorf("column %s: realize pack: %w", col.ColumnID, err)
	}
	if len(col.CaseRxWeights) > 0 && len(rep.DroppedCaseIDs) > 0 {
		for _, droppedID := range rep.DroppedCaseIDs {
			delete(col.CaseRxWeights, droppedID)
		}
		if len(col.CaseRxWeights) == 0 {
			col.CaseRxWeights = nil
		}
	}
	raw, err := json.Marshal(realized)
	if err != nil {
		return fmt.Errorf("column %s: marshal realized pack: %w", col.ColumnID, err)
	}
	compact, sum, err := challenge.CompactPack(raw)
	if err != nil {
		return fmt.Errorf("column %s: compact realized pack: %w", col.ColumnID, err)
	}
	col.Pack = compact
	col.PackSHA256 = sum
	col.Realization = &challenge.SliceColumnRealization{
		SourcePackSHA256: rep.SourcePackSHA256,
		BankSHA256:       rep.BankSHA256,
		RealizedSHA256:   sum,
		Model:            spec.Bank.Model,
		FallbackRecords:  rep.FallbackRecords,
		DecoysInjected:   rep.DecoysInjected,
		DroppedCaseIDs:   rep.DroppedCaseIDs,
	}
	return nil
}
