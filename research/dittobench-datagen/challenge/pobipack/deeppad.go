package pobipack

import (
	"fmt"
	"math/rand/v2"
	"sort"
	"strings"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// DeepPadConfig controls decoupled-RNG deep-history padding (ported from PoBI
// family 5: multi-hop-relational-chain-and-deep-padding).
//
// Padding uses an independent ChaCha8 stream derived strictly from the seed
// and wave index so enabling or resizing deep padding NEVER perturbs story
// generation, questions, expected answers, or evidence pair IDs.
type DeepPadConfig struct {
	// Enabled activates deep-history filler expansion.
	Enabled bool
	// TargetPairs is the desired total pair count across the pack (capped at
	// challenge.MaxPairs = 2000). Zero defaults to DefaultDeepPadPairs (1990).
	TargetPairs int
}

// DefaultDeepPadPairs matches the ~1,990-turn deep-history padding target
// under the v1 contract cap of challenge.MaxPairs (2000).
const DefaultDeepPadPairs = 1990

// ApplyDeepPadding returns a copy of p expanded with neutral, entity-free
// personal-diary filler turns up to cfg.TargetPairs using a decoupled RNG.
// Existing pairs, PairIDs, Cases, and EvidencePairIDs remain byte-identical.
func ApplyDeepPadding(p challenge.Pack, seed string, cfg DeepPadConfig) challenge.Pack {
	if !cfg.Enabled || len(p.MemoryWaves) == 0 {
		return p
	}
	target := cfg.TargetPairs
	if target <= 0 {
		target = DefaultDeepPadPairs
	}
	if target > challenge.MaxPairs {
		target = challenge.MaxPairs
	}

	curPairs := 0
	for _, w := range p.MemoryWaves {
		curPairs += len(w.Pairs)
	}
	need := target - curPairs
	if need <= 0 {
		return p
	}

	// Collect forbidden strings per user so filler turns never accidentally
	// mention any gold answer, alternative, distractor, or dump-guard value.
	forbiddenByUser := map[string][]string{}
	for _, c := range p.Cases {
		add := func(s string) {
			s = strings.TrimSpace(s)
			if s != "" {
				forbiddenByUser[c.UserID] = append(forbiddenByUser[c.UserID], s)
			}
		}
		add(c.ExpectedAnswer)
		for _, a := range c.AcceptAny {
			add(a)
		}
		for _, a := range c.AnswerItems {
			add(a)
		}
		for _, list := range c.AnswerItemAcceptAny {
			for _, a := range list {
				add(a)
			}
		}
		for _, d := range c.DistractorAnswers {
			add(d)
		}
		for _, g := range c.DumpGuard {
			add(g)
		}
	}

	// Distribute extra pairs evenly across all memory waves via largest-remainder.
	weights := make([]int, len(p.MemoryWaves))
	for i := range weights {
		weights[i] = 1
	}
	perWave := PlanCounts(weights, need)

	out := p
	out.MemoryWaves = make([]protocol.SeedRequest, len(p.MemoryWaves))
	copy(out.MemoryWaves, p.MemoryWaves)

	// Keep serialized JSON safely under challenge.MaxPackBytes (4 MiB).
	const maxFillerBytesPerPair = 700
	approxBytes := curPairs * 900

	for wi, w := range out.MemoryWaves {
		addN := perWave[wi]
		if addN <= 0 {
			continue
		}
		r := stream(seed, "deeppad", fmt.Sprintf("wave-%d", wi))
		forbidden := forbiddenByUser[w.UserID]

		// Determine wave timestamp anchor so filler fits naturally on the timeline.
		baseTime := time.Date(2025, time.January, 15, 7, 0, 0, 0, time.UTC)
		if len(w.Pairs) > 0 {
			if t0, err := time.Parse(time.RFC3339, w.Pairs[0].Timestamp); err == nil {
				baseTime = t0.Add(-24 * time.Hour)
			}
		}

		merged := make([]protocol.MemoryPair, 0, len(w.Pairs)+addN)
		merged = append(merged, w.Pairs...)

		padSeq := 0
		for i := 0; i < addN; i++ {
			if approxBytes+maxFillerBytesPerPair > challenge.MaxPackBytes-(256<<10) {
				break
			}
			prompt, resp, ok := synthSafeFiller(r, forbidden)
			if !ok {
				continue
			}
			padSeq++
			ts := baseTime.Add(time.Duration(padSeq*19+r.IntN(11)) * time.Minute).Format(time.RFC3339)
			merged = append(merged, protocol.MemoryPair{
				PairID:    fmt.Sprintf("pad-w%d-%04d", wi, padSeq),
				SessionID: fmt.Sprintf("pad-sess-w%d-%03d", wi, padSeq/4+1),
				Timestamp: ts,
				Prompt:    prompt,
				Response:  resp,
			})
			approxBytes += len(prompt) + len(resp) + 140
		}

		// Sort chronologically while keeping deterministic tie-breaking by PairID.
		sort.SliceStable(merged, func(i, j int) bool {
			if merged[i].Timestamp != merged[j].Timestamp {
				return merged[i].Timestamp < merged[j].Timestamp
			}
			return merged[i].PairID < merged[j].PairID
		})
		w.Pairs = merged
		out.MemoryWaves[wi] = w
	}

	return out
}

func synthSafeFiller(r *rand.Rand, forbidden []string) (string, string, bool) {
	for try := 0; try < 16; try++ {
		prompt := spinPick(r, deepPadPrompts, nil) + " " + spinPick(r, deepPadDetails, nil)
		resp := spinPick(r, deepPadReplies, nil)
		combined := prompt + "\n" + resp
		clean := true
		for _, f := range forbidden {
			if grade.HitV14(combined, f) {
				clean = false
				break
			}
		}
		if clean {
			return prompt, resp, true
		}
	}
	return "", "", false
}

// Neutral, entity-free everyday diary lines with compositional spin variants
// so repeated deep-padding turns stay varied and below v20 template ceilings.
var deepPadPrompts = []string{
	"[Took a brisk walk|Strolled out|Went for a quiet loop] [after breakfast|before lunch|around dusk] while the [air was crisp|breeze was gentle|sky was clear].",
	"[Brewed a fresh mug|Made a pot|Poured a cup] of [herbal tea|black coffee|hot cocoa] and [listened to the rain|watched the clouds drift|sat by the window].",
	"[Tidied up|Wiped down|Sorted through] the [kitchen counter|desk corner|hallway mat] and [felt much calmer afterwards|got everything neat again|cleared some breathing room].",
	"[Spent twenty minutes|Took half an hour|Set aside a short break] [stretching my shoulders|reading a magazine|sketching clouds] [on the sofa|near the window|in the quiet].",
	"[Picked up|Brought home|Grabbed] a [bag of apples|loaf of crusty bread|bunch of herbs] from the [corner grocer|street stall|local shop] on my way back.",
	"[Noticed how|Enjoyed how|Appreciated how] [bright the afternoon light|peaceful the street|mild the evening air] felt [before sunset|after the shower passed|around four].",
	"[Folded|Put away|Sorted] a [basket of clean laundry|stack of fresh towels|pile of wool socks] while the [kettle warmed up|soup simmered gently|radio played softly].",
	"[Checked the|Glanced at the|Looked over the] [weekly forecast|evening sky|barometer dial] and decided to [carry a light scarf|wear waterproof boots|leave the umbrella indoors].",
	"[Simmered a|Cooked a simple|Warmed up a] [pot of lentil stew|bowl of vegetable broth|pan of roasted squash] with [a pinch of thyme|plenty of garlic|warm toast on the side].",
	"[Watered the|Misted the|Checked on the] [window herbs|trailing ivy|fern on the sill] and [trimmed two dry leaves|turned the pots toward the light|wiped the saucers].",
}

var deepPadDetails = []string{
	"[Nothing urgent on the list today|Nice to have an unhurried spell|Good to pause for a breather].",
	"[The street outside stayed remarkably quiet|A faint breeze rattled the windowpanes|Sunlight slanted across the floorboards].",
	"[Planning to turn in a bit earlier tonight|Might take another short walk later|Glad I caught up on small chores].",
	"[Always feels good to reset before the evening|Simple routines really steady the week|Nice change of pace from errands].",
	"[Saved the rest of the afternoon for quiet reading|Left my phone in the other room for an hour|Enjoyed the calm while it lasted].",
}

var deepPadReplies = []string{
	"[Sounds like a peaceful moment|Always nice to slow down a bit|Glad you got a quiet stretch]. [Noted|Logged].",
	"[That sounds genuinely relaxing|Nice way to break up the day|Good to take a breather like that].",
	"[Simple routines make a big difference|Sounds lovely and unhurried|Happy to keep that in your everyday notes].",
	"[Got it|All noted|Thanks for sharing] — [hope the rest of your day stays just as calm|sounds like a pleasant spell].",
}
