package persona

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// fullOpts mirrors the full-run profile (gen.personaOptsFor for n > 25), the
// shape the audit's 40-seed census was taken over.
func fullOpts() Opts {
	return Opts{Sessions: 9, Projects: 10, Trips: 8, Pets: 5, UpdateChains: 4, Reversals: 3, DecoyPeople: 10, DomainItems: 4, LongChain: 4}
}

// TestNoDistractorOverlapsAcceptedAnswer is the cross-pool overlap regression
// (P0): no emitted question may carry a distractor that bound-matches inside
// its expected answer or any accepted item, because a fully correct response
// would surface that distractor by construction and be zeroed.
func TestNoDistractorOverlapsAcceptedAnswer(t *testing.T) {
	t.Parallel()
	for seed := int64(1); seed <= 200; seed++ {
		p := BuildPlan(seed, fullOpts())
		for _, q := range DeriveQuestions(p) {
			for _, d := range q.Distractors {
				if q.Answer != "" && grade.Hit(d, q.Answer) {
					t.Fatalf("seed %d %s: distractor %q bound-matches inside answer %q", seed, q.ID, d, q.Answer)
				}
				for _, it := range q.Items {
					if grade.Hit(d, it) {
						t.Fatalf("seed %d %s: distractor %q bound-matches inside item %q", seed, q.ID, d, it)
					}
				}
			}
		}
	}
}

// TestAnswerableDistractorsNeverEmpty pins the anti-shotgun floor: every
// value-kind question with a pooled attribute carries at least two distractors
// (pool backfill), so dumping an attribute's whole pool always trips the scan.
func TestAnswerableDistractorsNeverEmpty(t *testing.T) {
	for seed := int64(1); seed <= 120; seed++ {
		p := BuildPlan(seed, fullOpts())
		for _, q := range DeriveQuestions(p) {
			if q.Abstain || q.Kind == protocol.AnswerNumber || q.Kind == protocol.AnswerDuration ||
				q.Kind == protocol.AnswerReversal || q.Kind == protocol.AnswerPersistence ||
				q.Kind == protocol.AnswerOrderedList || q.Type == QTCanary {
				continue
			}
			if len(q.Distractors) < 2 {
				t.Fatalf("seed %d %s: only %d distractors — a pool dump would go unpunished (%v)",
					seed, q.ID, len(q.Distractors), q.Distractors)
			}
		}
	}
}
