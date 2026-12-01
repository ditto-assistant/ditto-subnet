package tracebackfill

import (
	"testing"

	"github.com/ditto-assistant/model-relay/internal/traces"
)

func TestBackfilledLedgerCost(t *testing.T) {
	for _, tc := range []struct {
		name   string
		kind   string
		ledger int64
		want   *int64
	}{
		{"booked chat cost", traces.KindChat, 22, ptr(22)},
		{"booked embedding cost", traces.KindEmbedding, 3, ptr(3)},
		{"pre-ledger default is not a booked zero", traces.KindChat, 0, nil},
		// The seed lane keeps its spend in the row's ledger column but books it
		// to seed_cost_microusd, never the run ledger (SN-508).
		{"seed spend is not run ledger", traces.KindSeedChat, 19, nil},
	} {
		got := backfilledLedgerCost(tc.kind, tc.ledger)
		if (got == nil) != (tc.want == nil) || (got != nil && *got != *tc.want) {
			t.Errorf("%s: got %v, want %v", tc.name, got, tc.want)
		}
	}
}

func ptr(v int64) *int64 { return &v }
