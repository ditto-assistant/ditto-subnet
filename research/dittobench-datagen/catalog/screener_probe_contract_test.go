package catalog

import (
	"encoding/json"
	"testing"
)

// screenerProbeContract is the screener's copy of the catalog shape its
// full-size tool-catalog probe offers a harness (ditto_screener
// tool_catalog_probe). The screener sizes its synthetic catalog from it, so it
// must move with this package: a contract that grows the menu, or changes the
// schema toolkit tools render, has to update that file in the same change.
const screenerProbeContract = "../../../workers/screener/ditto_screener/data/tool-catalog-probe-v18.json"

func canonicalJSON(t *testing.T, raw []byte) []byte {
	t.Helper()
	var value any
	if err := json.Unmarshal(raw, &value); err != nil {
		t.Fatalf("decode %s: %v", raw, err)
	}
	out, err := json.Marshal(value)
	if err != nil {
		t.Fatalf("encode: %v", err)
	}
	return out
}
