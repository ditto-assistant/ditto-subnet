package main

import (
	"context"
	"encoding/base64"
	"fmt"
	"log"
	"net/http"
	"sync"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/genrun"
)

// Round work. Platform opens a round on the chain's epoch counter, freezes its
// generator columns, and derives one secret seed. The scorer does the two
// CPU-only halves of a round:
//
//   - generate: build every column's generator and run it on its column seed
//     (challenge.RoundColumnSeed), validate each pack against its request,
//     and encode the valid packs into the canonical round dataset validators
//     run every panel agent on;
//   - score: once validators have posted every panel agent's results, apply
//     challenge.ScoreRound to the matrix and post the column scores and the
//     pairwise-neutral agent standings.
//
// Neither half talks to a model. Mirrors apps/platform/ditto/api_models/
// generator_rounds.py.

type roundWorkResponse struct {
	Work *roundWork `json:"work"`
}

type roundWork struct {
	Kind       string `json:"kind"` // "generate" | "score"
	LeaseID    string `json:"lease_id"`
	RoundIndex int64  `json:"round_index"`

	// generate
	Seed           string           `json:"seed,omitempty"`
	CasesPerColumn int              `json:"cases_per_column,omitempty"`
	Columns        []roundSourceCol `json:"columns,omitempty"`
	// BenchVersion is the round's frozen bench contract: each column's
	// request accepts every pack grading policy through it, and the encoded
	// dataset is checked against it. Absent (a Platform that predates it) is
	// the original v13 round.
	BenchVersion int `json:"bench_version,omitempty"`

	// score
	Params *challenge.ScoreParams `json:"params,omitempty"`
	Matrix *challenge.RoundInput  `json:"matrix,omitempty"`
}

type roundSourceCol struct {
	ColumnID     string `json:"column_id"`
	SubmissionID string `json:"submission_id"`
	MinerHotkey  string `json:"miner_hotkey"`
	SourceSHA256 string `json:"source_sha256"`
	SourceBase64 string `json:"source_base64"`
}

type roundColumnResult struct {
	ColumnID     string             `json:"column_id"`
	SubmissionID string             `json:"submission_id"`
	OK           bool               `json:"ok"`
	Build        genrun.BuildOutput `json:"build"`
	Seed         *genrun.SeedOutput `json:"seed,omitempty"`
	Error        string             `json:"error,omitempty"`
}

type roundGenerateResult struct {
	LeaseID       string              `json:"lease_id"`
	RoundIndex    int64               `json:"round_index"`
	ScorerVersion string              `json:"scorer_version"`
	Sandbox       string              `json:"sandbox"`
	Columns       []roundColumnResult `json:"columns"`
	DatasetSHA256 string              `json:"dataset_sha256,omitempty"`
	DatasetBase64 string              `json:"dataset_base64,omitempty"`
}

type roundScoreResult struct {
	LeaseID       string               `json:"lease_id"`
	RoundIndex    int64                `json:"round_index"`
	ScorerVersion string               `json:"scorer_version"`
	Score         challenge.RoundScore `json:"score"`
}

// processRound leases and completes one round work item. It reports whether
// work was leased. A request this scorer cannot serve or a sandbox failure is
// reported as a fault (Platform voids the round or re-leases it) and never as
// a column result; a column's own failure (build, crash, invalid pack) is
// posted as that column's result.
func processRound(ctx context.Context, client *platformClient, sb genrun.Sandbox) (bool, error) {
	return processRoundWithCache(ctx, client, sb, nil)
}

func processRoundWithCache(ctx context.Context, client *platformClient, sb genrun.Sandbox, cache *buildCache) (bool, error) {
	var resp roundWorkResponse
	if err := client.do(ctx, http.MethodGet, client.pollPath("/api/v1/generator-scorer/round-work"), nil, &resp); err != nil {
		return false, err
	}
	w := resp.Work
	if w == nil {
		return false, nil
	}
	switch w.Kind {
	case "generate":
		result, err := generateRound(ctx, sb, cache, w)
		if err != nil {
			idx := w.RoundIndex
			return true, reportFault(ctx, client, faultReport{
				Work: "round", LeaseID: w.LeaseID, RoundIndex: &idx,
			}, fmt.Errorf("round %d: %w", w.RoundIndex, err))
		}
		return true, client.do(ctx, http.MethodPost, "/api/v1/generator-scorer/round-results", result, nil)
	case "score":
		if w.Params == nil || w.Matrix == nil {
			return true, fmt.Errorf("round %d: score work is incomplete", w.RoundIndex)
		}
		score, err := challenge.ScoreRound(*w.Matrix, *w.Params)
		if err != nil {
			return true, fmt.Errorf("round %d: %w", w.RoundIndex, err)
		}
		log.Printf("round %d: scored %d columns, %d agents", w.RoundIndex, len(score.Columns), len(score.Agents))
		return true, client.do(ctx, http.MethodPost, "/api/v1/generator-scorer/round-score", roundScoreResult{
			LeaseID: w.LeaseID, RoundIndex: w.RoundIndex, ScorerVersion: ScorerVersion, Score: score,
		}, nil)
	}
	return true, fmt.Errorf("round %d: unknown work kind %q", w.RoundIndex, w.Kind)
}

// generateRound runs every column generator on its column seed and encodes
// the valid packs. Source bytes that do not hash to the column's pin are a
// Platform inconsistency, never run, and fail the whole lease. Columns build
// through cache (when provided) and run with bounded concurrency so a round
// reuses compiled binaries across columns, rounds, and dueling slices.
func generateRound(ctx context.Context, sb genrun.Sandbox, cache *buildCache, w *roundWork) (roundGenerateResult, error) {
	out := roundGenerateResult{LeaseID: w.LeaseID, RoundIndex: w.RoundIndex, ScorerVersion: ScorerVersion, Sandbox: sb.Name()}
	if cache == nil {
		cache = newBuildCache(sb, max(buildCacheSize, len(w.Columns)))
		defer cache.Close()
	}
	type preparedCol struct {
		col  roundSourceCol
		raw  []byte
		plan genrun.Plan
	}
	prepared := make([]preparedCol, len(w.Columns))
	for i, col := range w.Columns {
		raw, err := base64.StdEncoding.DecodeString(col.SourceBase64)
		if err != nil {
			return out, fmt.Errorf("column %s: source_base64 is not base64", col.ColumnID)
		}
		if got := challenge.Digest(raw); got != col.SourceSHA256 {
			return out, fmt.Errorf("column %s: served source hashes to %s, round pins %s", col.ColumnID, got, col.SourceSHA256)
		}
		plan := genrun.Plan{
			MinerHotkey:       col.MinerHotkey,
			Seeds:             []string{challenge.RoundColumnSeed(w.Seed, col.ColumnID)},
			Cases:             w.CasesPerColumn,
			RoundBenchVersion: w.BenchVersion,
		}
		if err := plan.Validate(); err != nil {
			return out, fmt.Errorf("column %s: %w", col.ColumnID, err)
		}
		prepared[i] = preparedCol{col: col, raw: raw, plan: plan}
	}

	results := make([]roundColumnResult, len(prepared))
	packsByIdx := make([][]byte, len(prepared))
	errs := make([]error, len(prepared))

	runCtx, cancel := context.WithCancel(ctx)
	defer cancel()
	sem := make(chan struct{}, columnConcurrency(len(prepared)))
	var wg sync.WaitGroup
	for i, item := range prepared {
		wg.Add(1)
		go func(idx int, item preparedCol) {
			defer wg.Done()
			select {
			case sem <- struct{}{}:
				defer func() { <-sem }()
			case <-runCtx.Done():
				errs[idx] = runCtx.Err()
				return
			}
			b, release, err := cache.acquire(runCtx, item.raw)
			if err != nil {
				errs[idx] = fmt.Errorf("column %s: %w", item.col.ColumnID, err)
				cancel()
				return
			}
			defer release()
			var ev genrun.Evaluation
			if b.Failure != "" {
				ev = genrun.Evaluation{
					Sandbox: sb.Name(),
					Build:   genrun.BuildOutput{OK: false, Error: b.Failure, DurationMS: b.BuildDurationMS},
				}
			} else {
				build := genrun.BuildOutput{OK: true, BinarySHA256: b.Prog.SHA256(), DurationMS: b.BuildDurationMS}
				ev, err = genrun.EvaluateProgram(runCtx, sb.Name(), b.Prog, build, item.plan)
				if err != nil {
					errs[idx] = fmt.Errorf("column %s: %w", item.col.ColumnID, err)
					cancel()
					return
				}
			}
			res := roundColumnResult{ColumnID: item.col.ColumnID, SubmissionID: item.col.SubmissionID, Build: ev.Build}
			switch {
			case !ev.Build.OK:
				res.Error = "build failed"
			case len(ev.Seeds) != 1:
				res.Error = "no generation output"
			default:
				s := ev.Seeds[0]
				res.Seed = &s
				switch {
				case s.Error != "":
					res.Error = s.Error
				case !s.Report.Valid:
					res.Error = fmt.Sprintf("invalid pack (%d issues)", len(s.Report.Issues))
				default:
					res.OK = true
					packsByIdx[idx] = s.Pack
				}
			}
			results[idx] = res
		}(i, item)
	}
	wg.Wait()

	if err := firstOriginatingError(ctx, errs); err != nil {
		return out, err
	}
	packs := map[string][]byte{}
	for i, res := range results {
		if res.Seed != nil && res.Seed.GradingBenchVersion != 0 {
			log.Printf("round %d column %s: grading v%d %s", w.RoundIndex, res.ColumnID, res.Seed.GradingBenchVersion, res.Seed.LegacyRetry)
		}
		log.Printf("round %d column %s: ok=%t %s", w.RoundIndex, res.ColumnID, res.OK, res.Error)
		out.Columns = append(out.Columns, res)
		if packsByIdx[i] != nil {
			packs[res.ColumnID] = packsByIdx[i]
		}
	}
	if len(packs) == 0 {
		return out, nil
	}
	dataset, sum, err := challenge.EncodeRoundDataset(w.RoundIndex, w.Seed, packs)
	if err != nil {
		// Every pack already validated; an encoding failure (size) is posted
		// as an empty dataset so Platform can void the round with the reason.
		for i := range out.Columns {
			if out.Columns[i].OK {
				out.Columns[i].Error = "dataset encoding failed: " + err.Error()
			}
		}
		return out, nil
	}
	out.DatasetSHA256 = sum
	out.DatasetBase64 = base64.StdEncoding.EncodeToString(dataset)
	return out, nil
}
