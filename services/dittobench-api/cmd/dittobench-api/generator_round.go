package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"log"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/ditto-assistant/dittobench-api/internal/challengerun"
	"github.com/ditto-assistant/dittobench-api/internal/llm"
	"github.com/ditto-assistant/dittobench-api/internal/runner"
	"github.com/ditto-assistant/dittobench-api/internal/sandbox"
	"github.com/ditto-assistant/dittobench-api/internal/store"
	"github.com/ditto-assistant/dittobench-datagen/catalog"
	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
	"github.com/ditto-assistant/dittobench-datagen/toolexec"
)

// generatorRoundMode runs a generator-competition round dataset against one
// screened agent image. The validator receives it on a Platform-issued
// generator-round ticket and posts the per-case results to Platform's round
// endpoint; the report never enters the agent score ledger.
const generatorRoundMode = "generator-round-v1"

// generatorFrontierOracleMode runs the frontier oracle (a subnet-run
// reference harness) on a round dataset's frontier candidates: the cases the
// panel left unsolved, named by OracleCaseIDs. The oracle seeds the column's
// whole memory, exactly as a panel run does (challengerun.ExecuteOracle,
// challenge.OracleContractV2), and each case is graded
// like a panel case. It is advertised under its own name, so Platform leases
// an oracle job only to a validator whose scorer runs it.
const generatorFrontierOracleMode = "generator-frontier-oracle-v1"

// isGeneratorRoundMode reports whether a private dataset mode carries a round
// dataset: a panel run or a frontier oracle run.
func isGeneratorRoundMode(mode string) bool {
	return mode == generatorRoundMode || mode == generatorFrontierOracleMode
}

// generatorRoundMaxCasesFeature advertises the largest round column (cases
// per pack) this scorer runs: the pack contract's challenge.MaxCases. The
// validator forwards it to Platform as generator_round_max_cases, and Platform
// leases a round only to validators whose scorer can run its column size. A
// scorer without the feature is assumed to run the legacy 32-case column.
func generatorRoundMaxCasesFeature() string {
	return fmt.Sprintf("generator-round-max-cases-%d", challenge.MaxCases)
}

// generatorFrontierOracleFullMemoryFeature says this scorer runs oracle
// contract v2 (challenge.OracleContractV2): a frontier oracle run seeds the
// source pack's whole memory, exactly what the panel saw, instead of the
// retired v1 per-case window a generator could predict and steer. The
// validator forwards it as generator_frontier_oracle_full_memory, and Platform
// leases oracle jobs only to validators that do, so an older scorer never
// answers on the steerable window.
const generatorFrontierOracleFullMemoryFeature = "generator-frontier-oracle-full-memory-v1"

// generatorFrontierOracleModelFeaturePrefix names the model this scorer lets
// a frontier oracle run answer on (llm.FrontierOracleModel). The validator
// forwards it as generator_frontier_oracle_models; Platform mints an oracle
// grant on a non-contract model only for a validator that advertises it.
const generatorFrontierOracleModelFeaturePrefix = "generator-frontier-oracle-model:"

func generatorFrontierOracleModelFeature() string {
	return generatorFrontierOracleModelFeaturePrefix + llm.FrontierOracleModel
}

// generatorRoundBenchFeaturePrefix names one bench version this scorer runs a
// round at: generator-round-bench-<n> for every
// challenge.SupportedGradingBenchVersions entry. The validator forwards the set
// to Platform as generator_round_bench_versions, and Platform leases a round
// frozen at version n only to a validator whose scorer advertises n. A scorer
// without any of these features runs only v13 rounds (the original mode).
const generatorRoundBenchFeaturePrefix = "generator-round-bench-"

// generatorRoundBenchFeatures advertises every round bench version.
func generatorRoundBenchFeatures() []string {
	versions := challenge.SupportedGradingBenchVersions()
	out := make([]string, 0, len(versions))
	for _, v := range versions {
		if !generatorRoundCatalogReady(v) {
			continue
		}
		out = append(out, fmt.Sprintf("%s%d", generatorRoundBenchFeaturePrefix, v))
	}
	return out
}

// runsGeneratorRoundAt reports whether this scorer runs a round frozen at v: a
// round at v runs packs graded at any supported policy through v, and v itself
// must be a supported policy so the round's newest columns can use it.
func runsGeneratorRoundAt(v int) bool {
	return challenge.SupportsGradingBenchVersion(v) && generatorRoundCatalogReady(v)
}

// generatorRoundCatalogReady is the capability rule supportedBenchVersions
// applies: a v18+ round needs the pinned catalog snapshot, so a build without
// it neither advertises nor admits one.
func generatorRoundCatalogReady(v int) bool {
	return v < protocol.BenchVersionV18 || catalog.V18SnapshotReady() == nil
}

func validateGeneratorRoundRequest(req submitRequest, enabled bool) error {
	if !enabled || !runsGeneratorRoundAt(req.BenchVersion) {
		return errors.New("generator round mode unavailable")
	}
	if len(req.PrivateDatasetBytes) == 0 || len(req.PrivateDatasetBytes) > challenge.MaxRoundDatasetBytes || !canonicalSHA256(req.ExpectedDatasetSHA256) {
		return errors.New("generator round dataset bytes and canonical digest required")
	}
	if req.PrivateDatasetMode != generatorFrontierOracleMode {
		if len(req.OracleCaseIDs) != 0 {
			return errors.New("oracle_case_ids are only valid in " + generatorFrontierOracleMode)
		}
		return nil
	}
	if req.InferenceSessionID == "" {
		// The oracle answers only on its Platform grant's pinned model and
		// route (claimRunForMode). A sessionless run would answer through the
		// legacy gateway on the contract model instead, and Platform would
		// record that as the oracle's evidence (SN-496).
		return errors.New("a frontier oracle run requires a ticket inference session")
	}
	if len(req.OracleCaseIDs) == 0 || len(req.OracleCaseIDs) > challenge.MaxRoundColumns*challenge.MaxCases {
		return fmt.Errorf("a frontier oracle run needs 1..%d oracle_case_ids", challenge.MaxRoundColumns*challenge.MaxCases)
	}
	seen := make(map[string]bool, len(req.OracleCaseIDs))
	for _, id := range req.OracleCaseIDs {
		if id == "" || seen[id] {
			return errors.New("oracle_case_ids must be distinct round case ids")
		}
		seen[id] = true
	}
	return nil
}

// oracleCasesByColumn groups a frontier oracle run's round case ids by
// column, in request order, refusing an id the dataset does not hold.
func oracleCasesByColumn(columns []challenge.RoundColumnPack, ids []string) (map[string][]string, error) {
	known := map[string]bool{}
	for _, col := range columns {
		for _, c := range col.Pack.Cases {
			known[challenge.RoundCaseID(col.ColumnID, c.ID)] = true
		}
	}
	out := map[string][]string{}
	for _, id := range ids {
		if !known[id] {
			return nil, fmt.Errorf("oracle case %q is not in the round dataset", id)
		}
		columnID, caseID, _ := strings.Cut(id, "/")
		out[columnID] = append(out[columnID], caseID)
	}
	return out, nil
}

// runGeneratorRoundJob executes every column of a round dataset against one
// sandboxed screened image and finishes the run with per-case memory scores.
//
// It reuses the scored path's primitives end to end: the same screened-image
// build and sandbox, the same ticket inference capability and embedding phase,
// the same relay accounting, and challengerun (which seeds and grades exactly
// like a benchmark memory case at each pack's declared grading policy). It skips what
// only the canonical benchmark needs: dataset regeneration, tool cases, the
// harness projection, and v9 base evidence. Case IDs in the report are
// challenge.RoundCaseID values; a case the harness never answered is reported
// under challenge.RoundFaultCategory and excluded by the round scorer.
func (s *server) runGeneratorRoundJob(ctx context.Context, runID string, req submitRequest, seed int64) {
	defer func() { <-s.runSlots }()
	defer s.unregisterRunCancel(runID)
	if req.InferenceSessionID != "" {
		defer s.broker.removeRun(req.InferenceSessionID, runID)
	}
	defer func() {
		if rec := recover(); rec != nil {
			s.store.Fail(runID, "internal panic during generator round job")
			log.Printf("generator round job %s panicked: %v", runID, rec)
		}
	}()

	_, columns, err := challenge.DecodeRoundDataset(req.PrivateDatasetBytes, req.ExpectedDatasetSHA256)
	if err != nil {
		log.Printf("generator round %s dataset decode failed: %v", runID, err)
		s.store.Fail(runID, "generator round dataset integrity verification failed")
		return
	}
	// Each column is graded at the policy its pack declares; a round frozen at
	// v accepts only policies through v.
	if err := challenge.CheckRoundGradingVersions(columns, req.BenchVersion); err != nil {
		s.store.Fail(runID, err.Error())
		return
	}
	oracle := req.PrivateDatasetMode == generatorFrontierOracleMode
	var oracleCases map[string][]string
	total := 0
	if oracle {
		if oracleCases, err = oracleCasesByColumn(columns, req.OracleCaseIDs); err != nil {
			s.store.Fail(runID, err.Error())
			return
		}
		total = len(req.OracleCaseIDs)
	} else {
		for _, col := range columns {
			total += len(col.Pack.Cases)
		}
	}
	s.store.Update(runID, func(j *store.Job) { j.N = total })

	s.store.SetStage(runID, store.StatusBuilding, 0, total)
	image, buildLog, _, err := s.sandbox.Build(ctx, sourceFromReq(req))
	if err != nil {
		s.store.FailWith(runID, "build failed: "+err.Error(), screenedImageInfraFailure(err))
		log.Printf("generator round %s build failed: %v\n%s", runID, err, buildLog)
		return
	}
	defer s.sandbox.Release(context.Background(), image)

	sessionID := req.InferenceSessionID
	var handle *sandbox.Handle
	var sourceCapability string
	strictCleanupOnly := false
	defer func() {
		if handle == nil {
			return
		}
		if sourceCapability != "" {
			_ = s.broker.revokeSourceCapability(sessionID, runID, sourceCapability)
		}
		if strictCleanupOnly {
			_ = s.cleanupPartialSandboxStart(handle, image)
			return
		}
		s.finishSandboxRun(runID, handle)
	}()
	env := harnessSandboxEnv(req.Env, req.BenchVersion, sessionID)
	if sessionID != "" {
		if sourceCapability, err = s.broker.installSourceCapability(sessionID, runID); err != nil {
			s.store.Fail(runID, "inference session capability is unavailable")
			return
		}
		env, err = harnessSandboxEnvWithCapability(req.Env, req.BenchVersion, platformLockedProvider, sessionID, sourceCapability)
		if err != nil {
			_ = s.broker.revokeSourceCapability(sessionID, runID, sourceCapability)
			sourceCapability = ""
			s.store.Fail(runID, "inference session capability is unavailable")
			return
		}
		s.broker.setHarnessBase(sessionID, env["DITTOBENCH_INFERENCE_BASE_URL"])
	}
	harnessAuthToken, tokErr := mintHarnessAuthToken()
	if tokErr != nil {
		s.store.Fail(runID, "harness auth token generation failed")
		return
	}
	env["DITTOBENCH_ORACLE_AUTH_TOKEN"] = harnessAuthToken
	if oracle && sessionID != "" {
		if snapshot, snapErr := s.broker.snapshot(sessionID); snapErr == nil && snapshot.FrontierOracleRun {
			// Platform serves the grant's pinned model whatever the harness
			// names; tell it the one it actually answers on.
			env["DITTOBENCH_MODEL"] = llm.FrontierOracleModel
		}
	}
	gateway := env["DITTOBENCH_INFERENCE_BASE_URL"]
	handle, err = s.sandbox.Run(req.BenchmarkRuntime.sandboxContext(ctx), image, env)
	if err != nil {
		if sourceCapability != "" {
			_ = s.broker.revokeSourceCapability(sessionID, runID, sourceCapability)
			sourceCapability = ""
		}
		if handle != nil {
			if cleanupErr := s.cleanupPartialSandboxStart(handle, image); cleanupErr != nil {
				strictCleanupOnly = true
				s.store.Fail(runID, "partial container start isolation unavailable")
				return
			}
			handle = nil
		}
		s.store.FailWith(runID, "container start failed: "+err.Error(), sandboxStartInfraFailure(err))
		return
	}
	if sessionID != "" && !s.broker.bindSourceCapability(sessionID, runID, handle.SourceIP, sourceCapability) {
		s.store.Fail(runID, "inference session is unavailable")
		return
	}
	ctx = runner.WithAuthToken(runner.TrustSandbox(ctx), harnessAuthToken)
	if err := s.waitSandboxHealthy(ctx, handle, sandboxHealthTimeout); err != nil {
		s.store.Fail(runID, "harness never became healthy: "+err.Error())
		return
	}
	memoryOnlyOracle := false
	if oracle {
		caps, capErr := runner.HealthCapabilities(ctx, handle.BaseURL)
		if capErr != nil {
			// Fail closed: without the capability list nothing proves the
			// harness reads the full memory.
			s.store.Fail(runID, "frontier oracle harness health probe failed: cannot confirm "+
				runner.FullMemoryReadCapability+": "+capErr.Error())
			return
		}
		memoryOnlyOracle = slices.Contains(caps, runner.MemoryOnlyOracleCapability)
		if windowedOracleHarness(caps) {
			s.store.Fail(runID, "frontier oracle harness is memory-only but does not advertise "+
				runner.FullMemoryReadCapability+": it may answer from a question-ranked memory window a generator can steer; upload the current reference oracle")
			return
		}
	}

	endMemoryPhase, admitted := s.beginMemoryPhase(ctx, sessionID, runID, false)
	if !admitted {
		if ctx.Err() == nil {
			s.store.Fail(runID, "embedding phase admission failed")
		}
		return
	}
	defer endMemoryPhase()
	relayStart, ok := s.relayRunStart(ctx, runID, req.BenchVersion, req.RunSize, harnessGateway(sessionID), sessionID)
	if !ok {
		return
	}
	concurrency := caseConcurrencyForRun(req.BenchmarkRuntime)
	if sessionID != "" && !s.broker.configureCaseConcurrency(sessionID, runID, concurrency) {
		s.store.FailWith(runID, "ticket inference session is unavailable", toolEndpointInfrastructureFailure())
		return
	}

	var tools []protocol.ToolDefinition
	var prepareCase func(packCaseID, opaqueCaseID, opaqueUserID string) string
	var observedCalls func(opaqueCaseID string) []protocol.ObservedToolCall
	if !memoryOnlyOracle {
		// A pack case is a memory question, but it reaches the harness exactly as
		// a scored memory case does: with the run's seeded tool catalog and an
		// observed tool_endpoint. A harness built for the scored path rejects a
		// /run without them. Each case's fixture is registered just before its
		// /run, under the opaque ID the harness sees.
		var catalogErr error
		tools, catalogErr = catalog.CatalogForSeedChecked(req.BenchVersion, seed)
		if catalogErr != nil {
			// The catalog is scorer-owned: a retryable infrastructure failure,
			// never the miner's.
			s.store.FailWith(runID, "tool catalog unavailable: "+catalogErr.Error(), toolEndpointInfrastructureFailure())
			return
		}
		toolSrv := toolexec.NewServer()
		toolEndpoint, stopToolSrv, toolErr := s.startToolServerForSession(
			toolSrv, handle.SourceIP, req.BenchVersion, sessionID, concurrency,
		)
		if toolErr != nil {
			s.store.FailWith(runID, "tool endpoint start failed: "+toolErr.Error(), toolEndpointInfrastructureFailure())
			return
		}
		defer stopToolSrv()
		if !toolEndpoint.available() {
			s.store.FailWith(runID, "generator round cannot observe tool execution: tool_endpoint unreachable from the harness", toolEndpointInfrastructureFailure())
			return
		}
		prepareCase = func(packCaseID, opaqueCaseID, opaqueUserID string) string {
			toolSrv.Register(opaqueCaseID, toolexec.BuildFixtureForVersion(seed, protocol.ToolCase{ID: packCaseID}, req.BenchVersion))
			return toolEndpoint.forCase(opaqueCaseID, opaqueUserID)
		}
		observedCalls = toolSrv.Observed
	}

	s.store.SetStage(runID, store.StatusRunning, 0, total)
	started := time.Now()
	perCase := make([]protocol.CaseScore, 0, total)
	var progressMu sync.Mutex
	completedCases := 0
	reportCaseDone := func() {
		progressMu.Lock()
		completedCases++
		done := completedCases
		s.store.SetStage(runID, store.StatusRunning, done, total)
		progressMu.Unlock()
	}
	// SN-508: panel runs on bench_version >= 18 get a 30m cumulative seeding
	// cap across columns and wave-scoped seed inference; frontier oracle runs
	// never receive the seed lane.
	var roundSeedBudget *runner.SeedBudget
	if !oracle && req.BenchVersion >= protocol.BenchVersionV18 {
		roundSeedBudget = runner.NewSeedBudget(time.Duration(sandbox.PublishedEnvelope.Timing.GeneratorRoundSeedCumulativeSeconds) * time.Second)
	}
	for _, col := range columns {
		opts := challengerun.Options{
			Concurrency: concurrency,
			InferenceBaseURL: func(opaqueCaseID string) string {
				return v13CaseInferenceBaseURL(req.BenchVersion, gateway, opaqueCaseID)
			},
			// The agent runs at the round's bench version; each case is
			// graded at its pack's declared policy.
			BenchVersion:  req.BenchVersion,
			Tools:         tools,
			ToolEndpoint:  prepareCase,
			ObservedCalls: observedCalls,
			OnCaseDone:    reportCaseDone,
		}
		var outcomes []challengerun.CaseOutcome
		var execErr error
		if oracle {
			ids := oracleCases[col.ColumnID]
			if len(ids) == 0 {
				continue
			}
			oracleOpts := oracleChallengeOptions(opts)
			if memoryOnlyOracle {
				oracleOpts = oracleMemoryOnlyChallengeOptions(oracleOpts)
			}
			outcomes, execErr = challengerun.ExecuteOracle(ctx, handle.BaseURL, col.Pack, ids, oracleOpts)
		} else {
			opts.SeedBudget = roundSeedBudget
			opts.BeginSeedWave = func() (string, func()) {
				return s.broker.beginSeedWave(sessionID)
			}
			outcomes, execErr = challengerun.Execute(ctx, handle.BaseURL, col.Pack, opts)
		}
		if execErr != nil {
			if errors.Is(execErr, challengerun.ErrHarnessUnavailable) {
				s.store.FailWith(runID, fmt.Sprintf("column %s: %v", col.ColumnID, execErr), toolEndpointInfrastructureFailure())
			} else if ctx.Err() == nil {
				s.store.Fail(runID, fmt.Sprintf("column %s execution failed", col.ColumnID))
			}
			return
		}
		for _, o := range outcomes {
			category := challenge.RoundCaseCategory
			if o.Fault {
				category = challenge.RoundFaultCategory
			}
			perCase = append(perCase, protocol.CaseScore{
				CaseID:   challenge.RoundCaseID(col.ColumnID, o.CaseID),
				Category: category,
				Kind:     "memory",
				Score:    o.Score,
			})
		}
		s.store.SetStage(runID, store.StatusRunning, len(perCase), total)
	}
	endMemoryPhase()

	tokenUsage, _, ok := s.relayRunResult(ctx, runID, relayStart, harnessGateway(sessionID), sessionID)
	if !ok {
		return
	}
	s.store.SetStage(runID, store.StatusScoring, len(perCase), total)
	report := generatorRoundReport(runID, seed, req, perCase, tokenUsage)
	s.store.Finish(runID, report)
	log.Printf("generator round %s done: oracle=%t memory_only=%t columns=%d cases=%d memory_mean=%.3f elapsed=%s", runID, oracle, memoryOnlyOracle, len(columns), len(perCase), report.MemoryMean, time.Since(started).Round(time.Second))
}

// mintHarnessAuthToken generates a random per-run bearer token injected into
// sandboxed harness containers as DITTOBENCH_ORACLE_AUTH_TOKEN and sent by
// runner on /seed and /run. Harnesses that do not require caller auth ignore
// both the environment variable and Authorization header.
func mintHarnessAuthToken() (string, error) {
	var tokBytes [32]byte
	if _, err := rand.Read(tokBytes[:]); err != nil {
		return "", err
	}
	return hex.EncodeToString(tokBytes[:]), nil
}

// windowedOracleHarness reports a memory-only frontier oracle harness that
// does not promise to read the whole seeded memory. The reference harness
// before full_memory_read_v1 answered over-budget memory from a BM25 window
// over the question: a decoy sharing no term with the question never reached
// its model while panel agents still found it, so a generator could steer
// frontier credit. Such a run fails closed: the round's oracle attempts run
// out and it settles without frontier credit. General (scored-path) oracle
// harnesses retrieve like panel agents and are not affected.
func windowedOracleHarness(caps []string) bool {
	return slices.Contains(caps, runner.MemoryOnlyOracleCapability) &&
		!slices.Contains(caps, runner.FullMemoryReadCapability)
}

// oracleChallengeOptions enables frontier-oracle-only prompt discipline while
// leaving panel execution options untouched (SN-508).
func oracleChallengeOptions(base challengerun.Options) challengerun.Options {
	base.OracleSingleDateDirective = true
	return base
}

// oracleMemoryOnlyChallengeOptions drops the scored tool catalog and observed
// tool endpoint for frontier oracle harnesses that explicitly advertise
// runner.MemoryOnlyOracleCapability. Panel, scored, dueling, and general
// oracle harnesses never take this path.
func oracleMemoryOnlyChallengeOptions(base challengerun.Options) challengerun.Options {
	base.Tools = nil
	base.ToolEndpoint = nil
	base.ObservedCalls = nil
	return base
}

// generatorRoundReport shapes round results as a score report. Composite is
// the plain mean over answered cases and is informational only: the round
// matrix is scored from per_case.
func generatorRoundReport(runID string, seed int64, req submitRequest, perCase []protocol.CaseScore, usage protocol.TokenUsage) protocol.ScoreReport {
	var sum float64
	answered := 0
	for _, c := range perCase {
		if c.Category == challenge.RoundFaultCategory {
			continue
		}
		sum += c.Score
		answered++
	}
	mean := 0.0
	if answered > 0 {
		mean = sum / float64(answered)
	}
	report := protocol.ScoreReport{
		RunID:        runID,
		Seed:         seed,
		GeneratedAt:  time.Now().UTC().Format(time.RFC3339),
		Composite:    mean,
		RawComposite: mean,
		MemoryMean:   mean,
		// Per-case latency is not measured on this path; zero means unknown,
		// not instant.
		MedianMs: 0,
		PerCase:  perCase,
		Details: &protocol.RunDetails{
			BenchVersion:  req.BenchVersion,
			RunSize:       req.RunSize,
			DatasetSHA256: req.ExpectedDatasetSHA256,
			MemoryMean:    mean,
			TokenUsage:    &usage,
		},
	}
	return report
}
