package grade

import (
	"reflect"
	"testing"
)

// TestSentenceSegmentsPartitionsInOrder pins the invariant collect relies on:
// visiting sentences in order through sentenceSegments yields exactly the
// segments a full scan per sentence would, including for sentences that
// produce no segment.
func TestSentenceSegmentsPartitionsInOrder(t *testing.T) {
	lex, ok := lexiconFor("")
	if !ok {
		t.Fatal("default lexicon missing")
	}
	for _, text := range []string{
		"",
		"Lisbon.",
		"I moved to Oslo, but now I live in Lisbon. Actually, no. It is Porto!\n\n(…) ; - ;\nWas it Oslo? It used to be, however not anymore: $5,000 minus $1,200: $3,800.",
		"-. ,. (). Lisbon and Oslo; not Porto, Lisbon.",
	} {
		an := analyzeV13("", text, lex)
		next, total := 0, 0
		for si := range an.sentences {
			var want []segment
			for _, seg := range an.segments {
				if seg.sentence == si {
					want = append(want, seg)
				}
			}
			var got []segment
			got, next = an.sentenceSegments(si, next)
			if len(got) != len(want) || (len(want) > 0 && !reflect.DeepEqual(got, want)) {
				t.Fatalf("%q sentence %d: got %+v, want %+v", text, si, got, want)
			}
			total += len(got)
		}
		if total != len(an.segments) {
			t.Fatalf("%q: visited %d of %d segments", text, total, len(an.segments))
		}
	}
}
