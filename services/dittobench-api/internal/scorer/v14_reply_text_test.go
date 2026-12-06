package scorer

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// TestV14ResultUsageReadsTheReplyAsRendered covers the result-usage needle
// check under the v14 reply reading: grade.ReplyAsRead renders markdown and
// folds non-ASCII spaces, and answerCarriesValueV14 lets sentence punctuation
// end the needle. Every v13 result is unchanged and every guard still holds.
func TestV14ResultUsageReadsTheReplyAsRendered(t *testing.T) {
	base := protocol.CaseScore{ToolScore: 1}
	for _, tt := range []struct {
		name     string
		answer   string
		v13, v14 float64
	}{
		{"needle then comma", "The Veltrix index closed at 3,418, up two points.", 0.1, 1},
		{"bold needle then comma", "The Veltrix index closed at **3,418**, up two points.", 1, 1},
		{"needle behind a no-break space", "The Veltrix index closed at 3\u00a0418 points.", 1, 1},
		{"needle in a table", "| Index | Close |\n|---|---|\n| Veltrix | 3,418 |", 1, 1},
		{"plain needle", "It reached 3,418 points.", 1, 1},
		{"final period", "It reached 3,418.", 1, 1},
		// Guards: decoy, numbers inside numbers, signs and decimals.
		{"decoy then comma is now caught", "It reached 7,902, a record.", 0.1, 0},
		{"needle and decoy", "Either 3,418, or 7,902.", 0, 0},
		{"decimal tail", "It reached 3,418.5 points.", 0.1, 0.1},
		{"longer number", "It reached 3,4180 points.", 0.1, 0.1},
		{"negated", "It moved by -3,418.", 0.1, 0.1},
		{"miss", "No figure was returned.", 0.1, 0.1},
	} {
		for _, v := range []struct {
			version int
			want    float64
		}{{protocol.BenchVersionV13, tt.v13}, {protocol.BenchVersionV14, tt.v14}} {
			read := grade.ReplyTextAsRead(v.version, tt.answer)
			got := ComposeResultUsageForVersion(v.version, base, read, "3,418", "7,902")
			if got.Score != v.want {
				t.Errorf("%s at v%d: scored %v, want %v (%v)", tt.name, v.version, got.Score, v.want, got.Notes)
			}
		}
	}
}
