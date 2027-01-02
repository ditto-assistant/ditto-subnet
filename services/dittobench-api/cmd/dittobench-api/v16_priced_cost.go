package main

import (
	"math"
	"os"

	"github.com/ditto-assistant/dittobench-api/internal/scoregates"
	"github.com/ditto-assistant/dittobench-api/internal/scorer"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Bench v16 priced inference cost factor (scoregates/priced_cost.go).
//
// The scorer prices the WHOLE run -- datagen half and generator slice -- at
// the contract's locked public per-token rates and multiplies the composite by
// the published curve's factor. The chat counts of a scored run are the
// whole-run relay interval (the same broker accounting relayRunResult audits
// for relay health), read deliberately BEFORE a dueling run narrows its
// accounting record to the datagen half; the datagen/slice boundary capture
// (captureDatagenSessionTotals) is not used. Embedding and decision-lane
// counts are the session's own totals, which only this run's harness spends.
//
// The factor rides in the composite gate: a dueling run carries it inside
// details.dueling.datagen_gate, so the validator and Platform folds that
// recompute the per-seed composite from details.dueling apply it without a
// fold change, and the column statistics a generator is judged by stay raw.

const v16PricedCostPostureEnv = "DITTOBENCH_V16_PRICED_COST_POSTURE"

// v16PricedCostPosture is enforce unless the operator sets the env to
// "shadow" (an emergency switch; see PROTOCOL.md for why the contract does
// not start in shadow).
var v16PricedCostPosture = scoregates.ParsePricedCostPosture(os.Getenv(v16PricedCostPostureEnv))

// v20CancelledInferencePricingFloor gates cancelled and in-flight chat and
// embedding pricing bounds from active bench_version 20 onward, keeping frozen
// contracts (v2..v19) byte-identical.
const v20CancelledInferencePricingFloor = protocol.BenchVersionV20

func usesCancelledInferencePricing(benchVersion int) bool {
	return benchVersion >= v20CancelledInferencePricingFloor
}

func satAddUint64(a, b uint64) uint64 {
	if a > ^uint64(0)-b {
		return ^uint64(0)
	}
	return a + b
}

// releaseChatPendingLocked removes a settled chat call's upper bound from the
// in-flight total. The caller holds session.mu.
func releaseChatPendingLocked(session *brokerSession, pending uint64) {
	if pending > session.chatPendingBytes {
		pending = session.chatPendingBytes
	}
	session.chatPendingBytes -= pending
}

// settleChatPendingOnNonSuccessLocked settles an in-flight chat call's pricing
// upper bound when the call does not reach normal 2xx settlement (harness or
// run-teardown cancellation, unreadable body, transport failure, or non-2xx
// relay status). The caller holds session.mu.
//
// Mirrors decision_lane.go (PROTOCOL.md):
//   - A readable relay response carrying valid provider usage (including a
//     cancelled call whose response arrived just before cancel, or a metered
//     non-2xx relay error) charges the exact prompt and completion tokens.
//   - Otherwise, a call cancelled after dispatch or whose response body could
//     not be read (including a 2xx cancelled without usage) keeps its
//     request-size upper bound as prompt tokens.
//   - Otherwise (a transport failure with no response, or a readable non-2xx
//     error body without usage), nothing is charged.
func settleChatPendingOnNonSuccessLocked(
	session *brokerSession,
	pending *uint64,
	status int,
	responseBody []byte,
	unreadable bool,
	cancelled bool,
) {
	bound := *pending
	if bound == 0 {
		return
	}
	releaseChatPendingLocked(session, bound)
	*pending = 0
	if !unreadable && len(responseBody) > 0 {
		if usageOK, promptTokens, completionTokens, _ := completionUsage(responseBody); usageOK {
			session.chatCancelledPromptTokens = satAddUint64(session.chatCancelledPromptTokens, promptTokens)
			session.chatCancelledCompletionTokens = satAddUint64(session.chatCancelledCompletionTokens, completionTokens)
			return
		}
		if status >= 200 && status < 300 {
			session.chatCancelledPromptTokens = satAddUint64(session.chatCancelledPromptTokens, bound)
		}
		return
	}
	if unreadable || cancelled || (status >= 200 && status < 300) {
		session.chatCancelledPromptTokens = satAddUint64(session.chatCancelledPromptTokens, bound)
	}
}

// releaseEmbeddingPendingLocked removes a settled embedding call's upper bound
// from the in-flight total. The caller holds session.mu.
func releaseEmbeddingPendingLocked(session *brokerSession, pending uint64) {
	if pending > session.embeddingPendingBytes {
		pending = session.embeddingPendingBytes
	}
	session.embeddingPendingBytes -= pending
}

// settleEmbeddingPendingLocked settles a dispatched embedding call that did not
// complete via normal 2xx settlement. The caller holds session.mu.
func settleEmbeddingPendingLocked(session *brokerSession, pending *uint64, keepBound bool, usageTokens uint64) {
	bound := *pending
	if bound == 0 {
		return
	}
	releaseEmbeddingPendingLocked(session, bound)
	*pending = 0
	if usageTokens > 0 {
		session.embeddingCancelledTokens = satAddUint64(session.embeddingCancelledTokens, usageTokens)
		return
	}
	if keepBound {
		session.embeddingCancelledTokens = satAddUint64(session.embeddingCancelledTokens, bound)
	}
}

// brokerPricedUsage is one session's whole-run inference totals.
type brokerPricedUsage struct {
	promptTokens                  uint64
	completionTokens              uint64
	chatCancelledPromptTokens     uint64
	chatCancelledCompletionTokens uint64
	chatPendingBytes              uint64
	usageUnavailable              uint64
	embeddingTokens               uint64
	decisionCalls                 uint64
	decisionUsageMissing          uint64
	decisionInputTokens           uint64
	decisionOutputTokens          uint64
}

// sessionPricedUsageLocked builds a brokerPricedUsage snapshot while the
// caller holds session.mu. Shared by sessionPricedUsage and broker.snapshot so
// wholeRun and pending/cancelled counters can be read at the exact same instant.
func sessionPricedUsageLocked(session *brokerSession) brokerPricedUsage {
	return brokerPricedUsage{
		// Bench v20+: chat and embedding calls still in flight or cancelled /
		// unreadable after dispatch are priced at their settled usage (if
		// received) or their request-size upper bound, matching the decision
		// lane. Below v20 the extra counters stay zero.
		promptTokens:                  satAddUint64(session.promptTokens, satAddUint64(session.chatCancelledPromptTokens, session.chatPendingBytes)),
		completionTokens:              satAddUint64(session.completionTokens, session.chatCancelledCompletionTokens),
		chatCancelledPromptTokens:     session.chatCancelledPromptTokens,
		chatCancelledCompletionTokens: session.chatCancelledCompletionTokens,
		chatPendingBytes:              session.chatPendingBytes,
		usageUnavailable:              session.usageUnavailable,
		embeddingTokens:               satAddUint64(session.embeddingTokens, satAddUint64(session.embeddingCancelledTokens, session.embeddingPendingBytes)),
		decisionCalls:                 session.decisionCompleted,
		decisionUsageMissing:          session.decisionUsageMissing,
		// A decision call still in flight is priced at its request-size
		// upper bound until it settles (decision_lane.go).
		decisionInputTokens:  satAddUint64(session.decisionInputTokens, session.decisionPendingBytes),
		decisionOutputTokens: session.decisionOutputTokens,
	}
}

// pricedUsageSince narrows an end-of-run brokerPricedUsage snapshot to the
// [start, end] relay interval by subtracting any pre-run cancelled chat tokens
// (for example from a cancelled route probe before relayStart) while keeping
// the coherent end-of-run pending bounds and embedding/decision totals.
func pricedUsageSince(start, end *brokerPricedUsage) *brokerPricedUsage {
	if end == nil {
		return nil
	}
	out := *end
	if start != nil {
		if out.chatCancelledPromptTokens >= start.chatCancelledPromptTokens {
			out.chatCancelledPromptTokens -= start.chatCancelledPromptTokens
		}
		if out.chatCancelledCompletionTokens >= start.chatCancelledCompletionTokens {
			out.chatCancelledCompletionTokens -= start.chatCancelledCompletionTokens
		}
	}
	return &out
}

// sessionPricedUsage reads a session's totals. ok is false when the session
// does not exist.
func (b *inferenceBroker) sessionPricedUsage(id string) (brokerPricedUsage, bool) {
	if b == nil || id == "" {
		return brokerPricedUsage{}, false
	}
	b.mu.RLock()
	session := b.sessions[id]
	b.mu.RUnlock()
	if session == nil {
		return brokerPricedUsage{}, false
	}
	session.mu.Lock()
	defer session.mu.Unlock()
	return sessionPricedUsageLocked(session), true
}

// relayUsageComplete is the chat-accounting trust bit for pricing: every
// successful completion carried provider usage.
func relayUsageComplete(usage protocol.TokenUsage) bool {
	return usage.AccountingVersion == 2 && usage.Status == "complete" &&
		usage.UsageAvailable == usage.Successes && usage.UsageUnavailable == 0
}

// v16PricedCostFor prices one run. wholeRun is the scored run's whole-run
// relay interval (nil off the scored path). cases is every scored case,
// datagen and slice. nil below bench 16.
func (s *server) v16PricedCostFor(benchVersion int, posture scoregates.PricedCostPosture, wholeRun *protocol.TokenUsage, sessionID string, cases int) *protocol.PricedCostSummary {
	return s.v16PricedCostForSnapshot(benchVersion, posture, wholeRun, nil, sessionID, cases)
}

// v16PricedCostForSnapshot prices one run using wholeRunSession when provided
// (captured under the same session.mu lock as wholeRun in broker.snapshot so a
// chat call settling between wholeRun and pricing can neither be dropped nor
// double-counted). When wholeRunSession is nil, it falls back to reading the
// live broker session.
func (s *server) v16PricedCostForSnapshot(
	benchVersion int,
	posture scoregates.PricedCostPosture,
	wholeRun *protocol.TokenUsage,
	wholeRunSession *brokerPricedUsage,
	sessionID string,
	cases int,
) *protocol.PricedCostSummary {
	if !protocol.PricedCostBenchVersion(benchVersion) {
		return nil
	}
	var usage scoregates.PricedCostUsage
	var session brokerPricedUsage
	var haveSession bool
	if wholeRunSession != nil {
		session = *wholeRunSession
		haveSession = true
	} else {
		session, haveSession = s.broker.sessionPricedUsage(sessionID)
	}
	if haveSession {
		usage.EmbeddingTokens = session.embeddingTokens
		usage.DecisionCalls = session.decisionCalls
		usage.DecisionInputTokens = session.decisionInputTokens
		usage.DecisionOutputTokens = session.decisionOutputTokens
	}
	switch {
	case wholeRun != nil:
		usage.Source = scoregates.PricedCostSourceRelay
		usage.ChatComplete = relayUsageComplete(*wholeRun)
		usage.PromptTokens = wholeRun.PromptTokens
		usage.CompletionTokens = wholeRun.CompletionTokens
		if haveSession {
			// wholeRun is computed by relayRunInterval from broker.snapshot
			// (session.promptTokens / session.completionTokens), which only
			// counts calls that reached normal 2xx settlement in proxy().
			// Cancelled/unreadable/non-2xx calls return before booking
			// session.promptTokens, and wholeRunSession is captured under the
			// same session.mu lock as wholeRun, so chatCancelled* and
			// chatPendingBytes are strictly disjoint from wholeRun without a
			// race window between normal settlement and pricing.
			usage.PromptTokens = satAddUint64(
				usage.PromptTokens,
				satAddUint64(session.chatCancelledPromptTokens, session.chatPendingBytes),
			)
			usage.CompletionTokens = satAddUint64(
				usage.CompletionTokens,
				session.chatCancelledCompletionTokens,
			)
		}
	case haveSession:
		usage.Source = scoregates.PricedCostSourceBrokerSession
		usage.ChatComplete = session.usageUnavailable == 0
		usage.PromptTokens = session.promptTokens
		usage.CompletionTokens = session.completionTokens
	default:
		// No broker session (a practice run against a harness that talks to
		// its own provider): nothing was metered, so nothing is priced and
		// no source is named.
	}
	if haveSession && session.decisionUsageMissing > 0 {
		usage.ChatComplete = false
	}
	return scoregates.BuildPricedCost(benchVersion, posture, cases, usage)
}

// applyPricedCostToHalf folds the applied factor into the datagen half's
// composite gate, which DuelingComposite multiplies across both halves.
func applyPricedCostToHalf(half scorer.DatagenHalf, summary *protocol.PricedCostSummary) scorer.DatagenHalf {
	half.Gate = half.Gate * scoregates.PricedCostMultiplier(summary)
	return half
}

// applyPricedCostToReport scales a non-dueling report's composite (a bench 16
// practice run without a slice), quantized to micros like every v9+
// composite, before the v9 base evidence binds it.
func applyPricedCostToReport(report protocol.ScoreReport, summary *protocol.PricedCostSummary) protocol.ScoreReport {
	m := scoregates.PricedCostMultiplier(summary)
	if m == 1 {
		return report
	}
	report.Composite = math.Round(report.Composite*m*1e6) / 1e6
	report.CompositeStderr = math.Round(report.CompositeStderr*m*1e6) / 1e6
	return report
}
