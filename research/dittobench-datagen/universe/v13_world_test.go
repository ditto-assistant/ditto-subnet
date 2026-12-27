package universe

import (
	"regexp"
	"testing"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

var opaqueSessionID = regexp.MustCompile(`^c[0-9a-f]{16}$`)

// cities12 is the pre-v13 hand list, kept here only to prove v13 left it.
var cities12 = []string{"Baltimore", "Providence", "Montreal", "Lisbon", "Osaka", "Durham", "Edinburgh", "Melbourne", "Chicago", "Nairobi", "Portland", "Valencia"}

func timeOf(t *testing.T, pair protocol.MemoryPair) time.Time {
	at, err := time.Parse(time.RFC3339, pair.Timestamp)
	if err != nil {
		t.Fatalf("pair %s timestamp %q: %v", pair.PairID, pair.Timestamp, err)
	}
	return at
}

func set(values []string) map[string]bool {
	out := make(map[string]bool, len(values))
	for _, v := range values {
		out[v] = true
	}
	return out
}
