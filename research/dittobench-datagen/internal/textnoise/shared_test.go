package textnoise

import (
	"fmt"
	"testing"
)

// TestSharedProtectedSetMatchesFlatList checks that splitting protected values
// between Shared and Protected renders the same bytes as one flat list.
func TestSharedProtectedSetMatchesFlatList(t *testing.T) {
	const text = "please remember the garden meeting happens before the quarterly planning session because the contractor's schedule changed"
	global := []string{"garden meeting", "contractor's schedule"}
	own := []string{"quarterly", "planning session"}
	shared := NewProtectedSet(global)
	changed := 0
	for seed := int64(0); seed < 200; seed++ {
		id := fmt.Sprintf("case:%d", seed)
		flat, flatStats := ProjectV2(text, seed, 9, id, OptionsV2{MaxTokens: 5, Protected: append(append([]string(nil), global...), own...)})
		split, splitStats := ProjectV2(text, seed, 9, id, OptionsV2{MaxTokens: 5, Protected: own, Shared: shared})
		if flat != split || fmt.Sprint(flatStats) != fmt.Sprint(splitStats) {
			t.Fatalf("seed %d:\nflat  %q %v\nsplit %q %v", seed, flat, flatStats, split, splitStats)
		}
		if flat != text {
			changed++
		}
	}
	if changed == 0 {
		t.Fatal("projection never changed the text; the comparison is vacuous")
	}
}
