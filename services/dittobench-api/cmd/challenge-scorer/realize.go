package main

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"sort"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

const (
	realizationBankPath      = "/api/v1/generator-scorer/realization-bank"
	realizationFillBatchSize = 20
)

// duelingRealizationSpec carries optional bench >= 20 slice realization inputs
// from Platform (season secret, signed realization bank, decoy count, fallback
// rx weight, and per-column red-team rx weights). Omitted below v20 or while
// posture is "off".
type duelingRealizationSpec struct {
	Posture         string                        `json:"posture,omitempty"` // "off" | "shadow" | "enforce"
	SeasonSecretHex string                        `json:"season_secret_hex,omitempty"`
	DecoysPerCase   *int                          `json:"decoys_per_case,omitempty"`
	RxSolvedWeight  *float64                      `json:"rx_solved_weight,omitempty"`
	Model           string                        `json:"model,omitempty"`
	Bank            *challenge.RealizationBank    `json:"bank,omitempty"`
	CaseRxWeights   map[string]map[string]float64 `json:"case_rx_weights,omitempty"`
}

// sliceColumnRealizationSummary is the compact diagnostic reported to Platform
// on POST /dueling-slice so operators can audit realization coverage, fallback
// counts, decoy injection, and rx discounting in both shadow and enforce modes.
type sliceColumnRealizationSummary struct {
	Posture           string `json:"posture"`
	Model             string `json:"model,omitempty"`
	BankSHA256        string `json:"bank_sha256,omitempty"`
	RealizedSHA256    string `json:"realized_sha256,omitempty"`
	TotalRecords      int    `json:"total_records"`
	RealizedRecords   int    `json:"realized_records"`
	FallbackRecords   int    `json:"fallback_records"`
	TotalQuestions    int    `json:"total_questions"`
	RealizedQuestions int    `json:"realized_questions"`
	FallbackQuestions int    `json:"fallback_questions"`
	DecoysInjected    int            `json:"decoys_injected"`
	DroppedCases      int            `json:"dropped_cases"`
	DropReasons       map[string]int `json:"drop_reasons,omitempty"`
	RxDiscountedCases int            `json:"rx_discounted_cases"`
	Error             string         `json:"error,omitempty"`
}

type realizationBankFillRequest struct {
	LeaseID   string                    `json:"lease_id"`
	SeasonID  string                    `json:"season_id"`
	Skeletons []challenge.SkeletonEntry `json:"skeletons"`
}

type realizationBankFillResponse struct {
	Bank          challenge.RealizationBank `json:"bank"`
	BankSHA256    string                    `json:"bank_sha256"`
	NewlyRealized int                       `json:"newly_realized"`
}

// realizationBankFiller requests Platform to generate and cache any missing
// skeleton realizations for the open season, returning the updated bank.
type realizationBankFiller func(ctx context.Context, missing []challenge.SkeletonEntry) (*challenge.RealizationBank, error)

func platformRealizationFiller(client *platformClient, leaseID, seasonID string) realizationBankFiller {
	if client == nil {
		return nil
	}
	return func(ctx context.Context, missing []challenge.SkeletonEntry) (*challenge.RealizationBank, error) {
		var latest *challenge.RealizationBank
		for start := 0; start < len(missing); start += realizationFillBatchSize {
			end := start + realizationFillBatchSize
			if end > len(missing) {
				end = len(missing)
			}
			req := realizationBankFillRequest{
				LeaseID:   leaseID,
				SeasonID:  seasonID,
				Skeletons: missing[start:end],
			}
			var resp realizationBankFillResponse
			if err := client.do(ctx, http.MethodPost, realizationBankPath, req, &resp); err != nil {
				// Return any bank updates accumulated from earlier batches so
				// shadow telemetry can still apply partial progress.
				return latest, fmt.Errorf("fill realization bank batch %d..%d: %w", start, end, err)
			}
			bankCopy := resp.Bank
			latest = &bankCopy
		}
		return latest, nil
	}
}

func realizationActive(benchVersion int, spec *duelingRealizationSpec) bool {
	return protocol.DuelingRealizedBenchVersion(benchVersion) &&
		spec != nil &&
		(spec.Posture == "shadow" || spec.Posture == "enforce")
}

func effectiveDecoysPerCase(spec *duelingRealizationSpec) int {
	if spec == nil || spec.DecoysPerCase == nil {
		return challenge.DefaultDecoysPerCase
	}
	if *spec.DecoysPerCase < 0 {
		return 0
	}
	return *spec.DecoysPerCase
}

func collectMissingRealizationSkeletons(spec *duelingRealizationSpec, cols []challenge.SliceDatasetColumn) ([]challenge.SkeletonEntry, error) {
	if spec == nil {
		return nil, nil
	}
	secret, err := hex.DecodeString(spec.SeasonSecretHex)
	if err != nil || len(secret) != challenge.SeasonSecretBytes {
		return nil, fmt.Errorf("invalid realization season_secret_hex (must decode to %d bytes)", challenge.SeasonSecretBytes)
	}
	decoysWanted := effectiveDecoysPerCase(spec)
	missingByDigest := map[string]challenge.SkeletonEntry{}
	for _, col := range cols {
		if len(col.Pack) == 0 {
			continue
		}
		p, err := challenge.Decode(col.Pack)
		if err != nil {
			return nil, fmt.Errorf("column %s: decode source pack for skeleton collection: %w", col.ColumnID, err)
		}
		entries, err := challenge.CollectPackSkeletons(p, challenge.RealizeOptions{
			SeasonSecret:  secret,
			SliceSeed:     col.SliceSeed,
			DecoysPerCase: decoysWanted,
		})
		if err != nil {
			return nil, fmt.Errorf("column %s: collect skeletons: %w", col.ColumnID, err)
		}
		for _, e := range entries {
			hasPara := spec.Bank != nil && len(spec.Bank.Paraphrases[e.Digest]) > 0
			hasDecoy := e.Kind != "record" || decoysWanted <= 0 || (spec.Bank != nil && len(spec.Bank.Decoys[e.Digest]) >= decoysWanted)
			if !hasPara || !hasDecoy {
				if existing, ok := missingByDigest[e.Digest]; !ok || (existing.Kind != "record" && e.Kind == "record") {
					missingByDigest[e.Digest] = e
				}
			}
		}
	}
	out := make([]challenge.SkeletonEntry, 0, len(missingByDigest))
	for _, e := range missingByDigest {
		out = append(out, e)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Digest < out[j].Digest })
	return out, nil
}

func applySliceRealization(benchVersion int, spec *duelingRealizationSpec, col *challenge.SliceDatasetColumn) (*sliceColumnRealizationSummary, error) {
	if !realizationActive(benchVersion, spec) {
		return nil, nil
	}
	explicitWeights := spec.CaseRxWeights[col.ColumnID]
	rxWeight := protocol.DuelingRxSolvedWeight
	if spec.RxSolvedWeight != nil {
		rxWeight = *spec.RxSolvedWeight
	}
	if spec.Bank == nil {
		if spec.Posture == "enforce" && len(explicitWeights) > 0 {
			copied := make(map[string]float64, len(explicitWeights))
			for k, v := range explicitWeights {
				copied[k] = v
			}
			col.CaseRxWeights = copied
		}
		return nil, nil
	}
	secret, err := hex.DecodeString(spec.SeasonSecretHex)
	if err != nil || len(secret) != challenge.SeasonSecretBytes {
		return nil, fmt.Errorf("column %s: invalid realization season_secret_hex (must decode to %d bytes)", col.ColumnID, challenge.SeasonSecretBytes)
	}
	p, err := challenge.Decode(col.Pack)
	if err != nil {
		return nil, fmt.Errorf("column %s: decode source pack for realization: %w", col.ColumnID, err)
	}
	decoys := effectiveDecoysPerCase(spec)
	realized, rep, err := challenge.RealizePack(p, *spec.Bank, challenge.RealizeOptions{
		SeasonSecret:  secret,
		SliceSeed:     col.SliceSeed,
		DecoysPerCase: decoys,
	})
	if err != nil {
		return nil, fmt.Errorf("column %s: realize pack: %w", col.ColumnID, err)
	}

	// Combine explicit Platform red-team weights with automatic fallback
	// discounting for surviving unrealized cases (bench-v20-generalization.md §2.3).
	mergedRx := map[string]float64{}
	for k, v := range explicitWeights {
		mergedRx[k] = v
	}
	if rxWeight < 1.0 {
		for _, id := range rep.UnrealizedCaseIDs {
			if existing, ok := mergedRx[id]; !ok || rxWeight < existing {
				mergedRx[id] = rxWeight
			}
		}
	}
	for _, droppedID := range rep.DroppedCaseIDs {
		delete(mergedRx, droppedID)
	}

	model := spec.Bank.Model
	if model == "" {
		model = spec.Model
	}
	summary := &sliceColumnRealizationSummary{
		Posture:           spec.Posture,
		Model:             model,
		BankSHA256:        rep.BankSHA256,
		RealizedSHA256:    rep.RealizedSHA256,
		TotalRecords:      rep.TotalRecords,
		RealizedRecords:   rep.RealizedRecords,
		FallbackRecords:   rep.FallbackRecords,
		TotalQuestions:    rep.TotalQuestions,
		RealizedQuestions: rep.RealizedQuestions,
		FallbackQuestions: rep.FallbackQuestions,
		DecoysInjected:    rep.DecoysInjected,
		DroppedCases:      len(rep.DroppedCaseIDs),
		DropReasons:       rep.DropReasons,
		RxDiscountedCases: len(mergedRx),
	}

	// Shadow posture computes and reports full telemetry without altering the
	// scored slice bytes or weights.
	if spec.Posture == "shadow" {
		return summary, nil
	}

	if len(mergedRx) > 0 {
		col.CaseRxWeights = mergedRx
	} else {
		col.CaseRxWeights = nil
	}
	raw, err := json.Marshal(realized)
	if err != nil {
		return nil, fmt.Errorf("column %s: marshal realized pack: %w", col.ColumnID, err)
	}
	compact, sum, err := challenge.CompactPack(raw)
	if err != nil {
		return nil, fmt.Errorf("column %s: compact realized pack: %w", col.ColumnID, err)
	}
	col.Pack = compact
	col.PackSHA256 = sum
	col.Realization = &challenge.SliceColumnRealization{
		SourcePackSHA256: rep.SourcePackSHA256,
		BankSHA256:       rep.BankSHA256,
		RealizedSHA256:   sum,
		Model:            model,
		FallbackRecords:  rep.FallbackRecords,
		DecoysInjected:   rep.DecoysInjected,
		DroppedCaseIDs:   rep.DroppedCaseIDs,
	}
	summary.RealizedSHA256 = sum
	return summary, nil
}
