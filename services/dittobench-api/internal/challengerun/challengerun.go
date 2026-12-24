// Package challengerun executes a generator-competition challenge pack against
// one ready agent harness and grades it with the production memory grader.
//
// It is the per-agent half of a panel run: the scorer calls Execute once per
// panel member, each against a fresh harness, and hands the collected results
// to challenge.ScoreCases. Execution reuses the scored path's primitives
// (runner.SeedForVersion, the wave barrier, runner.RunCaseWithTelemetry, and
// scorer.GradeMemory), so a pack case reaches an agent and is graded exactly
// like a benchmark memory case at the pack's grading bench version.
//
// Pack identities never cross the harness wire. Case, pair, session, and user
// IDs are replaced with per-run opaque IDs keyed by a random nonce, so a
// harness cannot recognize a generator's ID scheme or correlate runs of the
// same pack. Opaque user IDs also scope each run to its own memory graph, so a
// harness reused across packs never answers from another pack's haystack.
package challengerun

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"strings"
	"sync"

	"github.com/ditto-assistant/dittobench-api/internal/runner"
	"github.com/ditto-assistant/dittobench-api/internal/scorer"
	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// DefaultConcurrency bounds concurrent cases within one wave. Cases inside a
// wave are independent once the wave is seeded, matching the scored path.
const DefaultConcurrency = 4

// Options tune one execution. The zero value is valid.
type Options struct {
	// Concurrency bounds in-flight cases per wave (default DefaultConcurrency).
	Concurrency int
	// BenchVersion is the runtime contract the harness is seeded and run
	// under: a round's frozen bench version. Zero uses the pack's declared
	// grading policy. Grading always uses the pack's declared policy.
	BenchVersion int
	// Nonce keys the opaque ID projection. A fresh random nonce is used when
	// empty; tests pin it for stable wire IDs.
	Nonce []byte
	// InferenceBaseURL, when set, returns the case-scoped inference URL the
	// harness should use for one opaque case ID.
	InferenceBaseURL func(opaqueCaseID string) string
	// Tools is the tool catalog advertised on every /run, exactly as a scored
	// memory case advertises the run's catalog. A pack case is a memory
	// question, but a harness built for the scored path expects the catalog.
	Tools []protocol.ToolDefinition
	// ToolEndpoint, when set, returns the observed tool-execution URL for one
	// case. It is called once per case, before its /run, with the pack case ID
	// and the opaque case and user IDs the harness will see, so the caller can
	// register that case's fixture first. An empty result omits tool_endpoint.
	ToolEndpoint func(packCaseID, opaqueCaseID, opaqueUserID string) string
	// ObservedCalls, when set, returns the tool calls the validator watched
	// one case execute through its tool_endpoint. Grading uses them in place
	// of the harness's self-reported trajectory whenever any were observed,
	// exactly as the scored path does, so a harness cannot execute a tool and
	// omit it from its response.
	ObservedCalls func(opaqueCaseID string) []protocol.ObservedToolCall
	// Include, when set, selects the pack cases to run by pack case ID. Every
	// wave is still seeded (an excluded case's evidence may ground another
	// case); excluded cases are never sent to the harness and have no outcome.
	// A dueling slice uses it to drop a case another column already claimed
	// (challenge.SliceExecutionCases).
	Include func(packCaseID string) bool
	// Admit, when set, is asked before each included case starts, in pack
	// order on the dispatching goroutine (never from a worker), so the cases
	// it admits are a prefix of the dispatch order. A case it refuses is not
	// sent to the harness and comes back BudgetExhausted (bench v18 per-run
	// cost budget). Rounds and qualification leave it nil.
	Admit func() bool
	// RefusalNote, when set, is the note a refused case carries (the
	// specific reason: a spent budget or a lost cost meter).
	RefusalNote func() string
	// Exhausted, when set, reports that Admit refuses every later case: a
	// wave is then not seeded (it would only spend embeddings), and its cases
	// still dispatch so they come back BudgetExhausted.
	Exhausted func() bool
	// SeedBudget, when set, enforces a cumulative /seed wall-clock budget
	// across all waves of this execution (SN-508: 45m canonical, 30m generator
	// rounds).
	SeedBudget *runner.SeedBudget
	// BeginSeedWave, when set, opens a wave-scoped POST /seed inference
	// capability (SN-508) immediately before each /seed wave and returns its
	// base URL plus a revoke function called immediately on return (2xx or
	// error).
	BeginSeedWave func() (seedBaseURL string, revoke func())
	// OnCaseDone, when set, is called after each included case completes (from
	// worker goroutines, so callers must synchronize if needed). Generator-round
	// and dueling-slice runners wire this to store progress so long columns do
	// not trip the validator's unchanged-progress stall detector.
	OnCaseDone func()
}

// oracleSingleDateDirectiveSuffix keeps extra dates out of the frontier
// oracle's reply to a single-date case (SN-508). z-ai/glm-5.3-flash finds the
// gold date on "first after" questions but cites the anchor event's date in
// the same sentence, which the frozen v13+ AnswerDate grader rejects as
// inconsistent. Only the oracle's prompt carries it; a panel agent never sees
// it, and grading keeps the unmodified question.
const oracleSingleDateDirectiveSuffix = "\n\nState only the requested date in your reply; do not mention any other dates."

// CaseOutcome is one graded case: the panel result the scorer submits plus the
// grader's notes for the audit trail.
type CaseOutcome struct {
	challenge.PanelCaseResult
	Notes []string `json:"notes,omitempty"`
	// BudgetExhausted marks a case Options.Admit refused: it never ran.
	BudgetExhausted bool `json:"budget_exhausted,omitempty"`
}

// ErrHarnessUnavailable wraps a failure that prevents grading any case: the
// harness never became healthy or rejected a seeding wave. The scorer reports
// every case of this agent as a fault rather than as misses.
var ErrHarnessUnavailable = errors.New("challenge harness unavailable")

// Execute seeds the pack's waves into the harness and runs every case after its
// wave. It returns one outcome per pack case (per included case when
// Options.Include is set), in pack order.
//
// A case whose /run fails (transport error or timeout) is a Fault, not a
// miss: a scorer-side blip must never be able to manufacture "the champion
// failed this case". A seeding failure aborts with ErrHarnessUnavailable.
func Execute(ctx context.Context, harnessURL string, p challenge.Pack, opts Options) ([]CaseOutcome, error) {
	if r := challenge.Validate(p); !r.Valid {
		return nil, fmt.Errorf("challenge pack is invalid (%d issues)", len(r.Issues))
	}
	if opts.BenchVersion == 0 {
		opts.BenchVersion = p.GradingBenchVersion
	}
	return execute(ctx, httpHarness(harnessURL, opts), p, opts)
}

// Oracle is the built-in frontier oracle (internal/frontieroracle). It runs in
// this process: no container, tool catalog or HTTP hop.
type Oracle interface {
	Seed(ctx context.Context, wave protocol.SeedRequest) error
	Answer(ctx context.Context, caseID, userID, question string) (string, error)
}

// harness is what one execution seeds and asks.
type harness struct {
	seed func(ctx context.Context, wave protocol.SeedRequest) error
	run  func(ctx context.Context, c challenge.Case, caseID, userID string) (protocol.RunResponse, error)
}

func httpHarness(harnessURL string, opts Options) harness {
	return harness{
		seed: func(ctx context.Context, wave protocol.SeedRequest) error {
			if opts.BeginSeedWave != nil {
				seedURL, revoke := opts.BeginSeedWave()
				wave.SeedInferenceBaseURL = seedURL
				if revoke != nil {
					defer revoke()
				}
			}
			_, err := runner.SeedForVersionWithBudget(ctx, harnessURL, wave, opts.BenchVersion, opts.SeedBudget)
			return err
		},
		run: func(ctx context.Context, c challenge.Case, caseID, userID string) (protocol.RunResponse, error) {
			caseOpts := runner.CaseOptions{UserID: userID, BenchVersion: opts.BenchVersion}
			if opts.InferenceBaseURL != nil {
				caseOpts.InferenceBaseURL = opts.InferenceBaseURL(caseID)
			}
			if opts.ToolEndpoint != nil {
				caseOpts.ToolEndpoint = opts.ToolEndpoint(c.ID, caseID, userID)
			}
			resp, _, err := runner.RunCaseWithTelemetry(ctx, harnessURL, caseID, c.Question, opts.Tools, caseOpts)
			if err == nil && opts.ObservedCalls != nil {
				resp = withObservedCalls(resp, opts.ObservedCalls(caseID))
			}
			return resp, err
		},
	}
}

// ExecuteOracle runs the frontier oracle on a validated source pack: it
// derives challenge.OraclePack for caseIDs (the source pack's memory waves
// unchanged, only the listed cases) and executes it exactly like Execute, so
// the oracle seeds and searches the same memory every panel agent did and is
// graded at the source pack's declared policy. The derived pack is a trusted
// derivation of a valid pack, so it is executed without re-running pack
// validation (it may hold fewer than challenge.MinCases cases). Outcomes are
// in caseIDs order and carry the source pack's case ids.
func ExecuteOracle(ctx context.Context, o Oracle, source challenge.Pack, caseIDs []string, opts Options) ([]CaseOutcome, error) {
	if r := challenge.Validate(source); !r.Valid {
		return nil, fmt.Errorf("challenge pack is invalid (%d issues)", len(r.Issues))
	}
	if opts.Include != nil {
		return nil, errors.New("oracle execution selects cases by caseIDs, not Include")
	}
	oracle, err := challenge.OraclePack(source, caseIDs)
	if err != nil {
		return nil, fmt.Errorf("oracle pack: %w", err)
	}
	return execute(ctx, harness{
		seed: o.Seed,
		run: func(ctx context.Context, c challenge.Case, caseID, userID string) (protocol.RunResponse, error) {
			text, err := o.Answer(ctx, caseID, userID, oraclePrompt(c))
			return protocol.RunResponse{FinalText: text}, err
		},
	}, oracle, opts)
}

func execute(ctx context.Context, h harness, p challenge.Pack, opts Options) ([]CaseOutcome, error) {
	nonce := opts.Nonce
	if len(nonce) == 0 {
		nonce = make([]byte, 32)
		if _, err := rand.Read(nonce); err != nil {
			return nil, fmt.Errorf("challenge run nonce: %w", err)
		}
	}
	concurrency := opts.Concurrency
	if concurrency <= 0 {
		concurrency = DefaultConcurrency
	}
	proj := newProjection(nonce)
	waves := proj.waves(p.MemoryWaves)
	buckets := runner.StageCasesByWave(len(waves), len(p.Cases), func(i int) int { return p.Cases[i].RunAfterWave })

	outcomes := make([]CaseOutcome, len(p.Cases))
	included := make([]bool, len(p.Cases))
	for i, c := range p.Cases {
		included[i] = opts.Include == nil || opts.Include(c.ID)
	}
	err := runner.RunStagedWaves(ctx, waves, buckets,
		func(ctx context.Context, _ int, wave protocol.SeedRequest) error {
			if opts.Exhausted != nil && opts.Exhausted() {
				return nil
			}
			return h.seed(ctx, wave)
		},
		func(ctx context.Context, _ int, bucket []int) error {
			run := make([]int, 0, len(bucket))
			for _, i := range bucket {
				if included[i] {
					run = append(run, i)
				}
			}
			runBoundedAdmitted(len(run), concurrency, opts.Admit, func(j int, admitted bool) {
				i := run[j]
				if !admitted {
					note := protocol.RunBudgetExhaustedReason
					if opts.RefusalNote != nil {
						note = opts.RefusalNote()
					}
					outcomes[i] = CaseOutcome{
						PanelCaseResult: challenge.PanelCaseResult{CaseID: p.Cases[i].ID},
						Notes:           []string{note},
						BudgetExhausted: true,
					}
					if opts.OnCaseDone != nil {
						opts.OnCaseDone()
					}
					return
				}
				outcomes[i] = runCase(ctx, h, p.Cases[i], p.GradingCase(i), proj)
				if opts.OnCaseDone != nil {
					opts.OnCaseDone()
				}
			})
			return ctx.Err()
		},
	)
	if err != nil {
		var seedErr *runner.WaveSeedError
		if errors.As(err, &seedErr) {
			return nil, fmt.Errorf("%w: seeding wave %d: %w", ErrHarnessUnavailable, seedErr.Wave, seedErr.Err)
		}
		return nil, err
	}
	if opts.Include == nil {
		return outcomes, nil
	}
	kept := make([]CaseOutcome, 0, len(outcomes))
	for i, o := range outcomes {
		if included[i] {
			kept = append(kept, o)
		}
	}
	return kept, nil
}

func runCase(ctx context.Context, h harness, c challenge.Case, graded protocol.MemoryCase, proj *projection) CaseOutcome {
	out := CaseOutcome{PanelCaseResult: challenge.PanelCaseResult{CaseID: c.ID}}
	resp, err := h.run(ctx, c, proj.id("case", c.ID), proj.id("user", c.UserID))
	if err != nil {
		out.Fault = true
		out.Notes = []string{"no response from harness (error or timeout); excluded as a fault"}
		return out
	}
	cs := scorer.GradeMemory(graded, resp)
	out.Score = cs.Score
	out.Notes = cs.Notes
	return out
}

func isSingleDateCase(c challenge.Case) bool {
	if len(c.Claims) > 0 {
		return len(c.Claims) == 1 && strings.EqualFold(strings.TrimSpace(c.Claims[0].Kind), protocol.ClaimKindDate)
	}
	return len(c.AnswerItems) == 0 && strings.EqualFold(strings.TrimSpace(c.AnswerKind), protocol.AnswerDate)
}

// oraclePrompt is the question the frontier oracle answers.
func oraclePrompt(c challenge.Case) string {
	if isSingleDateCase(c) {
		return c.Question + oracleSingleDateDirectiveSuffix
	}
	return c.Question
}

// withObservedCalls grades on the validator-observed trajectory whenever any
// call was observed, the scored path's withObservedTrajectory contract. A
// self-reported call that never reached the endpoint still stands against the
// harness; an executed call the harness omitted is restored.
func withObservedCalls(resp protocol.RunResponse, observed []protocol.ObservedToolCall) protocol.RunResponse {
	if len(observed) > 0 {
		resp.ToolCalls = observed
	}
	return resp
}

// projection maps pack identities to per-run opaque identities.
type projection struct {
	key []byte
}

func newProjection(nonce []byte) *projection {
	return &projection{key: append([]byte(nil), nonce...)}
}

func (p *projection) id(kind, value string) string {
	mac := hmac.New(sha256.New, p.key)
	mac.Write([]byte(kind))
	mac.Write([]byte{0})
	mac.Write([]byte(value))
	return kind[:1] + "-" + hex.EncodeToString(mac.Sum(nil))[:24]
}

func (p *projection) waves(in []protocol.SeedRequest) []protocol.SeedRequest {
	out := make([]protocol.SeedRequest, len(in))
	for i, w := range in {
		w2 := protocol.SeedRequest{UserID: p.id("user", w.UserID), Wave: w.Wave}
		w2.Pairs = make([]protocol.MemoryPair, len(w.Pairs))
		for j, pr := range w.Pairs {
			pr.PairID = p.id("pair", pr.PairID)
			pr.SessionID = p.id("session", pr.SessionID)
			w2.Pairs[j] = pr
		}
		out[i] = w2
	}
	return out
}

func runBounded(n, limit int, fn func(i int)) {
	runBoundedAdmitted(n, limit, nil, func(i int, _ bool) { fn(i) })
}

// runBoundedAdmitted asks admit for case i on the dispatching goroutine after
// its slot is acquired and before its worker starts, so admission follows
// case order whatever order the workers finish in. A nil admit admits all.
func runBoundedAdmitted(n, limit int, admit func() bool, fn func(i int, admitted bool)) {
	sem := make(chan struct{}, limit)
	var wg sync.WaitGroup
	for i := 0; i < n; i++ {
		wg.Add(1)
		sem <- struct{}{}
		admitted := admit == nil || admit()
		go func(i int, admitted bool) {
			defer wg.Done()
			defer func() { <-sem }()
			fn(i, admitted)
		}(i, admitted)
	}
	wg.Wait()
}
