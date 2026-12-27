package tracebackfill

import (
	"testing"

	"github.com/ditto-assistant/model-relay/internal/traces"
)

func TestBackfilledLedgerCost(t *testing.T) {
	for _, tc := range []struct {
		name   string
		kind   string
		status string
		priced bool
		ledger int64
		want   *int64
	}{
		{"booked chat cost", traces.KindChat, "completed", true, 22, ptr(22)},
		{"booked cost on an unpriced grant", traces.KindChat, "completed", false, 22, ptr(22)},
		{"booked embedding cost", traces.KindEmbedding, "completed", true, 3, ptr(3)},
		// A grant stamped with list prices was minted under the ledger, so its
		// settled 0 is a booked zero, as the live trace records it.
		{"booked zero on a priced grant", traces.KindChat, "failed", true, 0, ptr(0)},
		{"reclaimed zero on a priced grant", traces.KindChat, "canceled", true, 0, ptr(0)},
		{"in-flight row books nothing yet", traces.KindChat, "started", true, 0, nil},
		// Without list prices a 0 is a pre-ledger default or an unpriced grant.
		{"pre-ledger default is not a booked zero", traces.KindChat, "completed", false, 0, nil},
		// The stamp is evidence of minting under the ledger, so it answers for
		// every kind: a pre-ledger decision row holds the same default 0 even
		// when it receipted input tokens, and must not read as a booked zero.
		{"booked decision zero on a priced grant", traces.KindDecision, "completed", true, 0, ptr(0)},
		{"pre-ledger decision default is not a booked zero", traces.KindDecision, "completed", false, 0, nil},
		{"pre-ledger embedding default is not a booked zero", traces.KindEmbedding, "completed", false, 0, nil},
		// The seed lane keeps its spend in the row's ledger column but books it
		// to seed_cost_microusd, never the run ledger (SN-508).
		{"seed spend is not run ledger", traces.KindSeedChat, "completed", true, 19, nil},
		{"seed zero is not run ledger", traces.KindSeedChat, "completed", true, 0, nil},
	} {
		got := backfilledLedgerCost(tc.kind, tc.status, tc.priced, tc.ledger)
		if (got == nil) != (tc.want == nil) || (got != nil && *got != *tc.want) {
			t.Errorf("%s: got %v, want %v", tc.name, got, tc.want)
		}
	}
}

func ptr(v int64) *int64 { return &v }
