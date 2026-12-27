package grade

import (
	"github.com/ditto-assistant/dittobench-datagen/protocol"
	"reflect"
	"testing"
)

func TestTypedMinorUnitProvenanceDoesNotRequireMajorUnitRewrite(t *testing.T) {
	mc := protocol.MemoryCase{BenchVersion: 13, Claims: []protocol.Claim{{Kind: "quantity", Unit: "cents", Expected: "411067", Critical: true}}}
	v := Memory(mc, protocol.RunResponse{FinalText: "411067"})
	if v.Score != 1 || v.Provenance == nil || !reflect.DeepEqual(v.Provenance.Alternatives, [][]string{{"4110.67", "411067"}}) {
		t.Fatalf("minor-unit provenance: %+v / %+v", v, v.Provenance)
	}
}
