package universe

import (
	"math/rand"
	"regexp"
	"strconv"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Story v2 (bench_version >= 13) contract tests. The v8 script tests in
// story_test.go keep pinning the frozen v8–v12 path; everything here runs the
// world under BenchVersionV13 and must hold for every seed, because a story
// plan that fails validation fails generation.

func v13World(seed int64) World { return GenerateForVersion(seed, 3, protocol.BenchVersionV13) }

func v13StoryPlans(t *testing.T, w World) []QuestionPlan {
	t.Helper()
	plans := w.storyQuestionCandidatesV13()
	for _, plan := range plans {
		if err := w.validatePlan(plan); err != nil {
			t.Fatalf("seed %d %s: %v", w.Seed, plan.oracleKind, err)
		}
	}
	return plans
}

func TestStoryV2ArcsAreTypedEventDAGsWithRevisions(t *testing.T) {
	t.Parallel()
	kindsSeen := map[StoryEventKind]bool{}
	for seed := int64(1); seed <= 20; seed++ {
		w := v13World(seed)
		if len(w.StoryArcs) != 13 {
			t.Fatalf("seed %d arcs=%d, want 13", seed, len(w.StoryArcs))
		}
		business, personal, revised := 0, 0, 0
		for i, arc := range w.StoryArcs {
			v2 := arc.V2
			if v2 == nil {
				t.Fatalf("seed %d arc %d has no v2 state", seed, i)
			}
			if v2.Kind == StoryBusiness {
				business++
			} else {
				personal++
			}
			if v2.HasRevision {
				revised++
			}
			if arc.BaseBudgetCents != 0 || arc.CurrentBalanceCents != 0 || arc.StoryPairIDs[0] != "" {
				t.Fatalf("seed %d arc %d still carries v8 script state", seed, i)
			}
			events := v2.Events
			if events[len(events)-1].Kind == EventOutcomeDisputed {
				if !v2.Disagree {
					t.Fatalf("seed %d arc %d has a disputed record without the disagree flag", seed, i)
				}
				events = events[:len(events)-1]
			}
			if len(events) < 5 || len(events) > 9 {
				t.Fatalf("seed %d arc %d has %d events, want 5..9", seed, i, len(events))
			}
			if !isRootEvent(events[0].Kind) || (events[1].Kind != EventQuote && events[1].Kind != EventBooking) || events[len(events)-1].Kind != EventOutcome {
				t.Fatalf("seed %d arc %d timeline shape wrong: %v", seed, i, eventKinds(events))
			}
			seen := map[StoryEventKind]int{}
			for _, e := range events {
				kindsSeen[e.Kind] = true
				for _, need := range eventSpecFor(e.Kind).requires {
					if !preconditionMet(seen, need) {
						t.Fatalf("seed %d arc %d: %s precedes precondition %s", seed, i, e.Kind, need)
					}
				}
				if e.Revision && seen[e.Kind] == 0 && e.Kind != EventCorrection {
					t.Fatalf("seed %d arc %d: %s flagged as a revision with nothing to revise", seed, i, e.Kind)
				}
				seen[e.Kind]++
			}
			if v2.Memories < 3 || v2.Memories > 5 || v2.Sessions < 2 {
				t.Fatalf("seed %d arc %d memories=%d sessions=%d", seed, i, v2.Memories, v2.Sessions)
			}
			if v2.Owner == v2.OwnerInitial || v2.Owner == arc.PersonIndex {
				t.Fatalf("seed %d arc %d owner never moved off the initial owner or is the anchor person", seed, i)
			}
			if v2.Sequence[0] == "" || v2.Sequence[1] == "" || v2.Sequence[0] == v2.Sequence[1] {
				t.Fatalf("seed %d arc %d has no ordered replacement pair", seed, i)
			}
			if (v2.Quantity == nil) == (v2.Lesson == nil) {
				t.Fatalf("seed %d arc %d must carry exactly one rotating slot (quantity xor lesson)", seed, i)
			}
		}
		if business != 7 || personal != 6 {
			t.Fatalf("seed %d business=%d personal=%d, want 7/6", seed, business, personal)
		}
		if revised*2 < len(w.StoryArcs) {
			t.Fatalf("seed %d only %d/13 arcs carry a revision", seed, revised)
		}
		plans := v13StoryPlans(t, w)
		if len(plans) != 78 {
			t.Fatalf("seed %d story plans=%d, want 78", seed, len(plans))
		}
	}
	for _, kind := range []StoryEventKind{EventKickoff, EventQuote, EventApprovalCapped, EventContactRouteChanged, EventVendorSwapped, EventIncident, EventCorrection, EventHandoffAssigned, EventFollowUp, EventOutcome, EventBooking, EventProviderSwapped} {
		if !kindsSeen[kind] {
			t.Errorf("event kind %s never drawn across 20 seeds", kind)
		}
	}
	for _, theme := range personalThemes {
		if !kindsSeen[theme] {
			t.Errorf("personal theme %s never drawn across 20 seeds", theme)
		}
	}
}

func eventKinds(events []StoryEvent) []StoryEventKind {
	out := make([]StoryEventKind, 0, len(events))
	for _, e := range events {
		out = append(out, e.Kind)
	}
	return out
}

// unfilled matches a grammar slot ({who}) or symbol (#lead#) that survived
// rendering.
var unfilled = regexp.MustCompile(`\{[a-z0-9]+\}|#[a-z0-9]+#`)

// typoEdit applies n single-character edits (substitution, deletion,
// transposition) to the letters of s.
func typoEdit(r *rand.Rand, s string, n int) string {
	b := []byte(s)
	for i := 0; i < n && len(b) > 2; i++ {
		pos := 1 + r.Intn(len(b)-1)
		switch r.Intn(3) {
		case 0:
			b[pos] = byte('a' + r.Intn(26))
		case 1:
			b = append(b[:pos], b[pos+1:]...)
		default:
			if pos+1 < len(b) {
				b[pos], b[pos+1] = b[pos+1], b[pos]
			}
		}
	}
	return string(b)
}

func TestStoryV2QuestionsLeakNoHiddenValueOrRawSeed(t *testing.T) {
	const seed int64 = 639_284_517_306_122_941
	w := v13World(seed)
	needle := strconv.FormatInt(seed, 10)
	for _, plan := range v13StoryPlans(t, w) {
		v2 := w.StoryArcs[plan.oracleIndex].V2
		question := strings.ToLower(plan.Case.Question)
		for _, hidden := range []string{v2.JoinKey1, v2.JoinKey2, v2.Sequence[0], v2.Sequence[1], v2.DecoyAlias, needle} {
			if strings.Contains(question, strings.ToLower(hidden)) {
				t.Fatalf("question %q leaks %q", plan.Case.Question, hidden)
			}
		}
		if len(plan.Constraints) != 2 || !contains(plan.Constraints, w.People[w.StoryArcs[plan.oracleIndex].PersonIndex].Nickname) {
			t.Fatalf("plan %s constraints=%v", plan.oracleKind, plan.Constraints)
		}
	}
	for _, pair := range w.Pairs {
		if strings.Contains(pair.Prompt+" "+pair.Response, needle) {
			t.Fatalf("pair %s exposes raw seed", pair.PairID)
		}
	}
}

// TestStoryV13PlansValidateAtEveryScale is the small-world proof the envelope
// test never gave: the six-person scale-1 world (the "small" run size and every
// n < 40 analysis profile) and the 14-person scale-2 world must seat three
// distinct distractors on every story oracle and pass World.QuestionPlans at
// the case count gen's v8WorldProfile requests (11 and 77). Before the
// seed-keyed people permutation, 59/60 scale-1 seeds failed validation and one
// panicked inside generation.
func TestStoryV13PlansValidateAtEveryScale(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct{ scale, cases int }{{1, 11}, {2, 77}} {
		for seed := int64(1); seed <= 30; seed++ {
			w := GenerateForVersion(seed, tc.scale, protocol.BenchVersionV13)
			plans := v13StoryPlans(t, w)
			if want := 6 * len(w.StoryArcs); len(plans) != want {
				t.Fatalf("scale %d seed %d story plans=%d, want %d", tc.scale, seed, len(plans), want)
			}
			for _, plan := range plans {
				seen := map[string]bool{}
				for _, d := range plan.Case.DistractorAnswers {
					if d == "" || d == plan.Case.ExpectedAnswer || seen[d] {
						t.Fatalf("scale %d seed %d %s has a degenerate distractor set %v", tc.scale, seed, plan.oracleKind, plan.Case.DistractorAnswers)
					}
					seen[d] = true
				}
				if len(seen) != 3 {
					t.Fatalf("scale %d seed %d %s has %d distractors", tc.scale, seed, plan.oracleKind, len(seen))
				}
			}
			if _, err := w.QuestionPlans(tc.cases); err != nil {
				t.Fatalf("scale %d seed %d QuestionPlans(%d): %v", tc.scale, seed, tc.cases, err)
			}
		}
	}
}
