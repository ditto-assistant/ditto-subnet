package inference

import (
	"math"
	"net/http"
	"strconv"

	"github.com/ditto-assistant/model-relay/internal/postgres"
)

// Per-run cost ceiling (#3271). Mirrors ditto/db/queries/inference.py.
//
// A grant's ledger_cost_microusd is receipted units times the list prices
// stamped on the grant at mint, summed over every lane at settlement. It is
// never the provider bill (cost_microusd / embedding_cost_microusd stay that),
// so provider routing, aggregator cost reports and cache hits cannot change
// what a run is charged. A lane joins the ceiling purely by booking ledger
// cost at settlement; admission compares the lane-agnostic total.
const (
	costCeilingModeOff     = "off"
	costCeilingModeShadow  = "shadow"
	costCeilingModeEnforce = "enforce"

	// Headers. The exchange pair is a fallback overlay for the JSON body
	// fields; the ledger header rides every authenticated proxied response.
	headerCostCeilingMicrousd = "X-Ditto-Cost-Ceiling-Microusd"
	headerCostCeilingMode     = "X-Ditto-Cost-Ceiling-Mode"
	headerLedgerCostMicrousd  = "X-Ditto-Ledger-Cost-Microusd"

	// Dedicated seeding-lane pacing headers (SN-508). Separate from the QA
	// cost ceiling headers so QA and seeding meters never cross.
	headerSeedCostSpentMicrousd   = "X-Ditto-Seed-Cost-Spent-Microusd"
	headerSeedCostCeilingMicrousd = "X-Ditto-Seed-Cost-Ceiling-Microusd"
	headerSeedBalanceExhausted    = "X-Ditto-Seed-Balance-Exhausted"

	seedBillingModePlatform   = "platform"
	seedBillingModeMinerDitto = "miner_ditto_balance"

	// maxLedgerCostMicrousd clamps one request's ledger cost to the largest
	// integer a float64 carries exactly.
	maxLedgerCostMicrousd = int64(1) << 53
)

// costCeilingActive reports whether the grant carries a stamped ceiling that
// admission must consult. Off mode, or a null ceiling, is byte-identical to a
// grant minted before the ceiling existed.
func costCeilingActive(g *postgres.InferenceGrant) bool {
	return g != nil && g.CostCeilingMicrousd.Valid &&
		(g.CostCeilingMode == costCeilingModeShadow || g.CostCeilingMode == costCeilingModeEnforce)
}

// costCeilingReached: settled ledger cost is at or past an active ceiling.
func costCeilingReached(g *postgres.InferenceGrant) bool {
	return costCeilingActive(g) && g.LedgerCostMicrousd >= g.CostCeilingMicrousd.Int64
}

// costCeilingEnforcedAndReached is the condition that refuses both lanes.
func costCeilingEnforcedAndReached(g *postgres.InferenceGrant) bool {
	return g != nil && g.CostCeilingMode == costCeilingModeEnforce && costCeilingReached(g)
}

// exhaustedOnlyByCostCeiling reports a grant that a sibling's settlement
// exhausted at its enforced cost ceiling, with the token wall still unspent.
// A call admitted before that settlement was admitted under the ceiling and
// is billed in full, so it is still delivered: the "crossing call finishes"
// rule, applied to every call already in flight. Admission refuses anything
// new with 4110. The token wall keeps its own behaviour.
func exhaustedOnlyByCostCeiling(g *postgres.InferenceGrant) bool {
	return g != nil && g.Status == "exhausted" && costCeilingEnforcedAndReached(g) &&
		g.PromptTokens+g.CompletionTokens < g.TokenBudget
}

// meterableWithoutBill reports whether a call to an upstream that may return
// no provider bill can still be booked against the grant's ceiling. Two
// upstreams are like that: the Ditto Router, whose usage.cost is optional,
// and the DaniLabs trial, which bills nothing. A chat grant minted with no
// list price books the provider bill, so a missing bill there would book zero
// and the ceiling could never bind. Such a grant stays on OpenRouter while its
// ceiling is live: that path always carries an authoritative bill (the
// aggregate route requires usage.cost, and a priced route is billed at its
// stamped prices). A priced grant books list price whatever the upstream
// bills, so it may use either.
func meterableWithoutBill(g *postgres.InferenceGrant) bool {
	if !costCeilingActive(g) {
		return true
	}
	_, promptOK := finitePrice(g.LedgerPromptPricePerToken.Float64, g.LedgerPromptPricePerToken.Valid)
	_, completionOK := finitePrice(g.LedgerCompletionPricePerToken.Float64, g.LedgerCompletionPricePerToken.Valid)
	return promptOK && completionOK
}

// setLedgerCostHeader stamps X-Ditto-Ledger-Cost-Microusd with the grant's
// settled total when (and only when) the grant has an active ceiling.
func setLedgerCostHeader(w http.ResponseWriter, g *postgres.InferenceGrant) {
	if !costCeilingActive(g) {
		return
	}
	w.Header().Set(headerLedgerCostMicrousd, strconv.FormatInt(g.LedgerCostMicrousd, 10))
}

// seedCostCeilingReached reports whether the grant's dedicated POST /seed lane
// has reached its hard dollar cap (SN-508).
func seedCostCeilingReached(g *postgres.InferenceGrant) bool {
	return g != nil && g.SeedCostCeilingMicrousd > 0 && g.SeedCostMicrousd >= g.SeedCostCeilingMicrousd
}

// setSeedCostHeaders attaches the seeding lane's settled ledger cost and hard
// cap so harnesses can pace KG extraction during POST /seed without guessing.
func setSeedCostHeaders(w http.ResponseWriter, g *postgres.InferenceGrant) {
	if g == nil || !g.SeedModel.Valid || g.SeedCostCeilingMicrousd <= 0 {
		return
	}
	w.Header().Set(headerSeedCostSpentMicrousd, strconv.FormatInt(g.SeedCostMicrousd, 10))
	w.Header().Set(headerSeedCostCeilingMicrousd, strconv.FormatInt(g.SeedCostCeilingMicrousd, 10))
	if g.SeedBalanceExhaustedAt.Valid {
		w.Header().Set(headerSeedBalanceExhausted, "true")
	}
}

// seedLedgerCostMicrousd prices one seeding-lane call at the higher of the
// grant-stamped micro-USD per million token rates (banker's rounded) and the
// trusted provider-reported bill, so ZDR price drift or zero-stamped rates can
// never silently overrun the per-run dollar cap.
func seedLedgerCostMicrousd(g *postgres.InferenceGrant, promptTokens, completionTokens, trustedProviderCost int64) int64 {
	inCost := float64(max64(0, promptTokens)) * float64(max64(0, g.SeedPromptMicrousdPerMtok)) / 1_000_000
	outCost := float64(max64(0, completionTokens)) * float64(max64(0, g.SeedCompletionMicrousdPerMtok)) / 1_000_000
	stamped := clampLedger(inCost + outCost)
	provider := max64(0, trustedProviderCost)
	if provider > maxLedgerCostMicrousd {
		provider = maxLedgerCostMicrousd
	}
	if provider > stamped {
		return provider
	}
	return stamped
}

func finitePrice(v float64, valid bool) (float64, bool) {
	if !valid || math.IsNaN(v) || math.IsInf(v, 0) || v < 0 {
		return 0, false
	}
	return v, true
}

func clampLedger(v float64) int64 {
	if math.IsNaN(v) || v <= 0 {
		return 0
	}
	r := math.RoundToEven(v)
	if r >= float64(maxLedgerCostMicrousd) {
		return maxLedgerCostMicrousd
	}
	return int64(r)
}

// ledgerCostMicrousd prices one request's SETTLED (already clamped) units at
// the grant-stamped list price. Chat uses the stamped ledger prompt and
// completion prices (USD per token, the route_* unit); a chat grant minted
// with no list price at all falls back to the trusted provider bill so the
// ceiling still binds. Embeddings use the stamped micro-USD price, which at
// the shipped 0.004 reproduces the catalog figure the relay always booked.
// Half-to-even rounding matches the embedding settle and Python's round().
func ledgerCostMicrousd(g *postgres.InferenceGrant, kind string, promptTokens, completionTokens, trustedProviderCost int64) int64 {
	if kind == kindSeedChat {
		return seedLedgerCostMicrousd(g, promptTokens, completionTokens, trustedProviderCost)
	}
	if kind == kindDecision {
		// The decision lane's own meter (decision_cost_microusd) is already
		// ledger cost: receipted input tokens at the stamped price per million,
		// half-to-even (decisionLedgerCost). Book the same figure, clamped, so
		// the run's ceiling sees that lane.
		return clampLedger(float64(max64(0, promptTokens)) * float64(max64(0, g.DecisionInputMicrousdPerMtok)) / 1_000_000)
	}
	if kind == kindEmbedding {
		price, ok := finitePrice(g.EmbeddingPriceMicrousdPerToken, true)
		if !ok {
			return 0
		}
		return clampLedger(float64(max64(0, promptTokens)) * price)
	}
	promptPrice, promptOK := finitePrice(g.LedgerPromptPricePerToken.Float64, g.LedgerPromptPricePerToken.Valid)
	completionPrice, completionOK := finitePrice(g.LedgerCompletionPricePerToken.Float64, g.LedgerCompletionPricePerToken.Valid)
	if !promptOK || !completionOK {
		cost := max64(0, trustedProviderCost)
		if cost > maxLedgerCostMicrousd {
			return maxLedgerCostMicrousd
		}
		return cost
	}
	return clampLedger((float64(max64(0, promptTokens))*promptPrice +
		float64(max64(0, completionTokens))*completionPrice) * 1_000_000)
}

// embeddingCatalogCostMicrousd is the embedding lane's cost_microusd: the
// grant-stamped catalog price (replacing the hard-coded 0.004), banker's
// rounding, provider cost never trusted. With the default stamp the result is
// bit-for-bit what the relay booked before #3271.
// A non-finite or negative stamp books zero and an out-of-range product
// clamps, exactly as the ledger does for the same stamp, so the provider-bill
// column can never go negative or wrap.
func embeddingCatalogCostMicrousd(g *postgres.InferenceGrant, promptTokens int64) int64 {
	price, ok := finitePrice(g.EmbeddingPriceMicrousdPerToken, true)
	if !ok {
		return 0
	}
	return clampLedger(float64(max64(0, promptTokens)) * price)
}
