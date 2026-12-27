package inference

import (
	"math"
	"testing"

	"github.com/jackc/pgx/v5/pgtype"

	"github.com/ditto-assistant/model-relay/internal/postgres"
)

func pricedGrant() *postgres.InferenceGrant {
	return &postgres.InferenceGrant{
		LedgerPromptPricePerToken:      pgtype.Float8{Float64: 1e-6, Valid: true},
		LedgerCompletionPricePerToken:  pgtype.Float8{Float64: 2e-6, Valid: true},
		EmbeddingPriceMicrousdPerToken: 0.004,
		CostCeilingMode:                costCeilingModeOff,
	}
}

func TestEmbeddingCatalogCostNeverGoesNegativeOrWraps(t *testing.T) {
	g := pricedGrant()
	for _, price := range []float64{math.NaN(), math.Inf(1), math.Inf(-1), -0.004} {
		g.EmbeddingPriceMicrousdPerToken = price
		if got := embeddingCatalogCostMicrousd(g, 1000); got != 0 {
			t.Fatalf("price %v must book zero, got %d", price, got)
		}
	}
	g.EmbeddingPriceMicrousdPerToken = 1e12
	if got := embeddingCatalogCostMicrousd(g, math.MaxInt64); got != maxLedgerCostMicrousd {
		t.Fatalf("an out-of-range product must clamp, got %d", got)
	}
	g.EmbeddingPriceMicrousdPerToken = 0.004
	if got := embeddingCatalogCostMicrousd(g, -5); got != 0 {
		t.Fatalf("negative tokens must book zero, got %d", got)
	}
}
