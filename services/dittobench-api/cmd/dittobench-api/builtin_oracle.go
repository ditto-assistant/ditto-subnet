package main

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"time"

	"github.com/ditto-assistant/dittobench-api/internal/challengerun"
	"github.com/ditto-assistant/dittobench-api/internal/frontieroracle"
	"github.com/ditto-assistant/dittobench-api/internal/llm"
	"github.com/ditto-assistant/dittobench-api/internal/store"
	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// builtinOracleFeaturePrefix names the version of the frontier oracle built
// into this scorer. The validator forwards it as
// generator_frontier_oracle_builtin, and Platform leases an oracle run only to
// a validator that forwards the version it counts answers of.
const builtinOracleFeaturePrefix = "generator-frontier-oracle-builtin-"

func builtinOracleFeature() string {
	return fmt.Sprintf("%s%d", builtinOracleFeaturePrefix, frontieroracle.Version)
}

const (
	// builtinOracleSourceIP is the source the oracle's in-process calls carry.
	// The session also requires a source capability minted per run, so nothing
	// that merely shares this address can use the session over the network.
	builtinOracleSourceIP = "127.0.0.1"
	// minOracleInFlight keeps a run on a host with a low case concurrency from
	// reading its chunks nearly one by one and outliving its lease.
	minOracleInFlight = 8
	// oracleDeadlineMargin is left to grade, report and submit. Cases still
	// unanswered then are faults, which are asked again, and the answers the
	// run already has are kept.
	oracleDeadlineMargin = 5 * time.Minute
)

// runBuiltinOracle answers req.OracleCaseIDs with the scorer's own frontier
// oracle, in this process, on the ticket's inference session: no image, no
// sandbox and no tools. It accounts, grades and reports exactly like a panel
// run.
func (s *server) runBuiltinOracle(ctx context.Context, runID string, req submitRequest, seed int64, columns []challenge.RoundColumnPack) {
	cases, err := oracleCasesByColumn(columns, req.OracleCaseIDs)
	if err != nil {
		s.store.Fail(runID, err.Error())
		return
	}
	total := len(req.OracleCaseIDs)
	s.store.Update(runID, func(j *store.Job) { j.N = total })
	sessionID := req.InferenceSessionID
	capability, err := s.broker.installSourceCapability(sessionID, runID)
	if err != nil || !s.broker.bindSourceCapability(sessionID, runID, builtinOracleSourceIP, capability) {
		s.store.Fail(runID, "inference session capability is unavailable")
		return
	}
	defer s.broker.revokeSourceCapability(sessionID, runID, capability)
	endPhase, admitted := s.beginMemoryPhase(ctx, sessionID, runID, false)
	if !admitted {
		if ctx.Err() == nil {
			s.store.Fail(runID, "inference phase admission failed")
		}
		return
	}
	defer endPhase()
	relayStart, ok := s.relayRunStart(ctx, runID, req.BenchVersion, req.RunSize, harnessGateway(sessionID), sessionID)
	if !ok {
		return
	}
	if !relayStart.FrontierOracleRun {
		// The model is part of what this oracle version is.
		s.store.Fail(runID, "a built-in frontier oracle run must be on "+llm.FrontierOracleModel)
		return
	}
	concurrency := caseConcurrencyForRun(req.BenchmarkRuntime)

	s.store.SetStage(runID, store.StatusRunning, 0, total)
	started := time.Now()
	perCase := make([]protocol.CaseScore, 0, total)
	onCaseDone := s.caseProgress(runID, total)
	for _, col := range columns {
		ids := cases[col.ColumnID]
		if len(ids) == 0 {
			continue
		}
		oracle := untilDeadline{
			// One oracle per column: columns may reuse user names.
			Oracle: frontieroracle.New(frontieroracle.Config{
				Model:       llm.FrontierOracleModel,
				MaxInFlight: max(concurrency, minOracleInFlight),
				Chat: func(ctx context.Context, caseID string, body []byte) (*http.Response, error) {
					return s.broker.inProcessChat(ctx, sessionID, caseID, body)
				},
			}),
			deadline: req.InferenceTicketDeadline.Add(-oracleDeadlineMargin),
		}
		outcomes, execErr := challengerun.ExecuteOracle(ctx, oracle, col.Pack, ids, challengerun.Options{
			Concurrency: concurrency,
			OnCaseDone:  onCaseDone,
		})
		if execErr != nil {
			if ctx.Err() == nil {
				s.store.Fail(runID, fmt.Sprintf("column %s execution failed", col.ColumnID))
			}
			return
		}
		perCase = append(perCase, roundCaseScores(col.ColumnID, outcomes)...)
	}
	endPhase()

	usage, _, ok := s.relayRunResult(ctx, runID, relayStart, harnessGateway(sessionID), sessionID)
	if !ok {
		return
	}
	s.store.SetStage(runID, store.StatusScoring, len(perCase), total)
	report := generatorRoundReport(runID, seed, req, perCase, usage)
	s.store.Finish(runID, report)
	log.Printf("built-in frontier oracle v%d run %s done: cases=%d memory_mean=%.3f prompt_tokens=%d elapsed=%s",
		frontieroracle.Version, runID, len(perCase), report.MemoryMean, usage.PromptTokens, time.Since(started).Round(time.Second))
}

// untilDeadline stops an oracle's answers at a deadline, so a slow run reports
// what it answered instead of losing all of it with its lease.
type untilDeadline struct {
	*frontieroracle.Oracle
	deadline time.Time
}

func (u untilDeadline) Answer(ctx context.Context, caseID, userID, question string) (string, error) {
	ctx, cancel := context.WithDeadline(ctx, u.deadline)
	defer cancel()
	return u.Oracle.Answer(ctx, caseID, userID, question)
}

// inProcessChat sends one completion for scorer-owned code on a bound session,
// through the same proxy, model lock and accounting a harness call takes.
func (b *inferenceBroker) inProcessChat(ctx context.Context, id, caseID string, body []byte) (*http.Response, error) {
	b.mu.RLock()
	session := b.sessions[id]
	b.mu.RUnlock()
	if session == nil {
		return nil, errors.New("inference session unavailable")
	}
	r, err := http.NewRequestWithContext(ctx, http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	r.Header.Set(harnessCaseHeader, caseID)
	session.mu.Lock()
	r.RemoteAddr = net.JoinHostPort(session.expectedSourceIP, "1")
	session.mu.Unlock()
	recorder := httptest.NewRecorder()
	b.proxy(recorder, r, session, 0, "")
	return recorder.Result(), nil
}
