package datagen

import (
	"reflect"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestV16ConnectorQuotaFitRotatesFamilies(t *testing.T) {
	q := V16ConnectorQuotaFor(50)
	if q.Total() != 11 || V16ConnectorQuotaFor(24).Total() != 5 || V16ConnectorQuotaFor(6).Total() != 1 || V16ConnectorQuotaFor(5).Total() != 0 {
		t.Fatalf("published quotas moved: %+v", q)
	}
	if got := q.fit(11); got != q {
		t.Fatalf("fit at quota changed it: %+v", got)
	}
	if got := q.fit(10); got.NamedProduct != 2 || got.Total() != 10 {
		t.Fatalf("first trim must take a named-product case: %+v", got)
	}
	if got := q.fit(7); got != (V16ConnectorQuota{LinkedRead: 2, LinkedAction: 2, Unlinked: 1, NamedProduct: 2}) {
		t.Fatalf("fit(7) must keep every family: %+v", got)
	}
	if got := q.fit(1); got != (V16ConnectorQuota{LinkedRead: 1}) {
		t.Fatalf("the last case kept must be a linked read: %+v", got)
	}
	if got := q.fit(0); got.Total() != 0 {
		t.Fatalf("fit(0) = %+v", got)
	}
}

func TestV16ToolCasesAreDeterministic(t *testing.T) {
	a, err := GenerateForVersion(42, 50, protocol.BenchVersionV16)
	if err != nil {
		t.Fatal(err)
	}
	b, _ := GenerateForVersion(42, 50, protocol.BenchVersionV16)
	if !reflect.DeepEqual(a, b) {
		t.Fatal("v16 tool generation is not deterministic")
	}
}
