// Package pobipack integrates the 8 Generator PoBI difficulty-scaling
// mechanisms into dittobench-datagen as the 20.2.0 Generator PoBI MINOR
// release, with all council review porting fixes applied.
//
// Each family is deterministic (seeded via ChaCha8 from the request seed),
// uses zero external Go dependencies, and produces challenge.Validate-compliant
// packs across every supported grading policy (v13 through v20) while leaving
// all frozen historical bench versions (v2..v20 and staged v21) untouched.
//
// Integrated families:
//  1. FamilyCounterfactual — counterfactual daily-aggregation argmax with
//     envelope-invariant numerical scheduling, full-year dates, varied
//     duration formats, and runner-up evidence citations.
//  2. FamilyErrata — retroactive errata propagation ledger (NewValue,
//     NewSubject, Void, plus negative-control no-effect errata) through 1–2
//     point-in-time snapshot joins, gated by 3 misreading oracles + LOO.
//  3. FamilyContainer — implicit unnamed bulk container transfers (Pour,
//     Trade, Shift) with temporal edge-aliasing, gated by 4 slip oracles +
//     LOO minimal chains + intra-tale dump guards.
//  4. FamilyFallback — short-circuit conditional fallback preference
//     waterfalls (if/unless, priority reversals across all outcomes, human
//     third-person proxies), gated by 6 shortcut-reading oracles + sufficiency.
//  5. FamilyMultiHop — parameterized 2-to-8-hop possessive relational chains
//     with cycle/word-overlap prevention, gender partitioning, penultimate-hop
//     near-miss distractors, largest-remainder planning, and decoupled-RNG
//     deep-history padding (ApplyDeepPadding).
//  6. FamilyRoster — ordered sign-up roster state with deletion-driven rank
//     shifting across varied offsets (0/1/2), indirect removal pointers,
//     bidirectional cross-record joins, and inert look-alike decoys.
//  7. FamilyCooccupancy — forward-then-inverse co-occupancy set-closure join
//     asking both current place and sole companion via independent unnamed-move
//     trails and source-free departures, live-gated by 8 shortcut oracles.
//  8. FamilyBuriedAside — buried-aside adversarial retrieval across 4
//     personal-memory domains inside 15–20-sentence turns with unrestricted
//     interior placement, syntactic key shifts, layered lexical echoes,
//     balanced 2D composite keys, and bitset stratified sibling dump guards.
package pobipack

import (
	"errors"
	"fmt"
	"sort"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

const (
	// GeneratorName identifies packs produced by this package in provenance metadata.
	GeneratorName = "ditto-pobi-pack"

	// GeneratorVersion tracks the module's Generator PoBI semantic version.
	GeneratorVersion = protocol.GeneratorSemVer

	// MaxCases matches challenge.MaxCases.
	MaxCases = challenge.MaxCases
)

// Family identifies one of the 8 integrated PoBI difficulty-scaling families.
type Family string

const (
	FamilyCounterfactual Family = "counterfactual-daily-aggregation-argmax"
	FamilyErrata         Family = "retroactive-errata-propagation-ledger"
	FamilyContainer      Family = "implicit-container-state-propagation"
	FamilyFallback       Family = "conditional-fallback-preference-resolution"
	FamilyMultiHop       Family = "multi-hop-relational-chain-and-deep-padding"
	FamilyRoster         Family = "ordered-list-cross-record-state-joins"
	FamilyCooccupancy    Family = "inverse-cooccupancy-set-closure-join"
	FamilyBuriedAside    Family = "buried-aside-adversarial-retrieval"
)

// AllFamilies returns all 8 integrated PoBI families in canonical order.
func AllFamilies() []Family {
	return []Family{
		FamilyCounterfactual,
		FamilyErrata,
		FamilyContainer,
		FamilyFallback,
		FamilyMultiHop,
		FamilyRoster,
		FamilyCooccupancy,
		FamilyBuriedAside,
	}
}

// Config controls pack composition and optional deep-history padding.
type Config struct {
	// Families selects which families to include. Empty defaults to AllFamilies().
	Families []Family
	// Weights optionally assigns relative case-count weights matching Families
	// using deterministic largest-remainder allocation (PlanCounts). Empty uses
	// uniform weights across Families.
	Weights []int
	// DeepPad optionally expands the resulting pack with decoupled-RNG neutral
	// deep-history padding up to DeepPad.TargetPairs (capped at MaxPairs=2000).
	DeepPad DeepPadConfig
}

// DefaultConfig returns the balanced 8-family configuration without extra
// deep-history padding (fast default; enable DeepPad for ~1,990-turn stress).
func DefaultConfig() Config {
	return Config{
		Families: AllFamilies(),
	}
}

// SupportedGradingBenchVersions returns the grading policies supported by
// pobipack (v13 through v20).
func SupportedGradingBenchVersions() []int {
	return challenge.SupportedGradingBenchVersions()
}

// rawPair is the internal pair representation returned by each family builder
// before global wave/pair ID assignment.
type rawPair struct {
	timestamp string
	prompt    string
	response  string
	isStory   bool
}

// rawCase is the internal case representation returned by each family builder
// before remapping local chunk pair indices to global PairIDs.
type rawCase struct {
	questionType string
	question     string
	expected     string
	answerKind   string
	answerItems  []string
	itemAccept   [][]string
	distractors  []string
	dumpGuard    []string
	evidenceIdx  []int
}

// Generate builds a balanced challenge.Pack combining all 8 integrated PoBI
// families for req and declares the newest grading policy accepted by req.
func Generate(req challenge.GenerateRequest) (challenge.Pack, error) {
	return GenerateWithConfig(req, DefaultConfig())
}

// GenerateFamily builds a challenge.Pack populated solely by one PoBI family
// (useful for targeted ablations, family testing, and per-family evaluation).
func GenerateFamily(req challenge.GenerateRequest, fam Family) (challenge.Pack, error) {
	return GenerateWithConfig(req, Config{Families: []Family{fam}})
}

// GenerateWithConfig builds a challenge.Pack for req under cfg.
func GenerateWithConfig(req challenge.GenerateRequest, cfg Config) (challenge.Pack, error) {
	if err := req.Validate(); err != nil {
		return challenge.Pack{}, err
	}
	if req.Cases > MaxCases {
		return challenge.Pack{}, fmt.Errorf("pobipack fills at most %d cases, request asks for %d", MaxCases, req.Cases)
	}
	fams := cfg.Families
	if len(fams) == 0 {
		fams = AllFamilies()
	}
	weights := cfg.Weights
	if len(weights) == 0 {
		weights = make([]int, len(fams))
		for i := range weights {
			weights[i] = 1
		}
	}
	if len(weights) != len(fams) {
		return challenge.Pack{}, errors.New("pobipack: weights length must match families length")
	}

	famCounts := PlanCounts(weights, req.Cases)
	planned := 0
	for _, c := range famCounts {
		planned += c
	}
	if planned != req.Cases {
		return challenge.Pack{}, errors.New("pobipack: weights must contain at least one positive value")
	}

	// Assign each active family to one of the 4 disjoint user slots (matching
	// challenge.MaxUsers = 4). In multi-family mode, complementary domain-
	// disjoint pairs share a user slot:
	//   user-1: Counterfactual + MultiHop
	//   user-2: Errata + Roster
	//   user-3: Container + Cooccupancy
	//   user-4: Fallback + BuriedAside
	// In single-family mode, distribute cases evenly across all 4 users so
	// large requests (up to 80 cases -> 20/user) never exhaust per-user pools.
	type userBucket struct {
		userID string
		pairs  []rawPair
		cases  []rawCase
	}
	users := []*userBucket{
		{userID: "user-1"},
		{userID: "user-2"},
		{userID: "user-3"},
		{userID: "user-4"},
	}

	appendChunk := func(ub *userBucket, ps []rawPair, cs []rawCase) {
		base := len(ub.pairs)
		ub.pairs = append(ub.pairs, ps...)
		for _, c := range cs {
			remapped := make([]int, len(c.evidenceIdx))
			for i, idx := range c.evidenceIdx {
				remapped[i] = base + idx
			}
			c.evidenceIdx = remapped
			ub.cases = append(ub.cases, c)
		}
	}

	activeFamilies := 0
	for _, c := range famCounts {
		if c > 0 {
			activeFamilies++
		}
	}

	if activeFamilies == 1 {
		// Spread a single family evenly across 4 users (each with its own seed
		// salt user-1..user-4) so even 80-case single-family packs stay roomy.
		var soleFam Family
		var total int
		for i, c := range famCounts {
			if c > 0 {
				soleFam = fams[i]
				total = c
				break
			}
		}
		perUser := PlanCounts([]int{1, 1, 1, 1}, total)
		for ui, cnt := range perUser {
			if cnt <= 0 {
				continue
			}
			pairBudget := (challenge.MaxPairs / 4) - 10
			ps, cs, err := buildFamilyChunk(soleFam, req.Seed, users[ui].userID, cnt, pairBudget)
			if err != nil {
				return challenge.Pack{}, err
			}
			appendChunk(users[ui], ps, cs)
		}
	} else {
		// Multi-family mode: route each family to its canonical disjoint user slot.
		for i, fam := range fams {
			cnt := famCounts[i]
			if cnt <= 0 {
				continue
			}
			ui := canonicalUserSlot(fam)
			pairBudget := 260
			ps, cs, err := buildFamilyChunk(fam, req.Seed, users[ui].userID, cnt, pairBudget)
			if err != nil {
				return challenge.Pack{}, err
			}
			appendChunk(users[ui], ps, cs)
		}
	}

	// Build waves (up to 2 waves per active user -> <= 8 waves total) and remap
	// local user pair indices to globally unique PairIDs.
	var waves []protocol.SeedRequest
	var cases []challenge.Case
	globalPairSeq := 0
	globalCaseSeq := 0

	for _, ub := range users {
		if len(ub.pairs) == 0 {
			continue
		}
		// Sort user pairs chronologically while tracking oldIdx -> newPos.
		order := make([]int, len(ub.pairs))
		for i := range order {
			order[i] = i
		}
		sort.SliceStable(order, func(a, b int) bool {
			return ub.pairs[order[a]].timestamp < ub.pairs[order[b]].timestamp
		})

		pairIDs := make([]string, len(ub.pairs))
		sortedPairs := make([]protocol.MemoryPair, len(ub.pairs))
		for newPos, oldIdx := range order {
			globalPairSeq++
			pid := makeUniqueID("pobi-p", globalPairSeq)
			pairIDs[oldIdx] = pid
			rp := ub.pairs[oldIdx]
			sortedPairs[newPos] = protocol.MemoryPair{
				PairID:    pid,
				SessionID: fmt.Sprintf("%s-s%03d", ub.userID, newPos/4+1),
				Timestamp: rp.timestamp,
				Prompt:    rp.prompt,
				Response:  rp.response,
			}
		}

		// Split each user's pairs into 2 balanced waves when len >= 2 (yielding
		// up to 8 waves across 4 users <= challenge.MaxWaves).
		var lastWaveIdx int
		if len(sortedPairs) >= 2 && len(waves)+2 <= challenge.MaxWaves {
			mid := len(sortedPairs) / 2
			w0 := len(waves)
			waves = append(waves, protocol.SeedRequest{
				Wave:   w0,
				UserID: ub.userID,
				Pairs:  sortedPairs[:mid],
			})
			w1 := len(waves)
			waves = append(waves, protocol.SeedRequest{
				Wave:   w1,
				UserID: ub.userID,
				Pairs:  sortedPairs[mid:],
			})
			lastWaveIdx = w1
		} else {
			w0 := len(waves)
			waves = append(waves, protocol.SeedRequest{
				Wave:   w0,
				UserID: ub.userID,
				Pairs:  sortedPairs,
			})
			lastWaveIdx = w0
		}

		for _, rc := range ub.cases {
			globalCaseSeq++
			cid := makeUniqueID("pobi-c", globalCaseSeq)
			evIDs := make([]string, 0, len(rc.evidenceIdx))
			seenEv := map[string]bool{}
			for _, oldIdx := range rc.evidenceIdx {
				pid := pairIDs[oldIdx]
				if !seenEv[pid] {
					seenEv[pid] = true
					evIDs = append(evIDs, pid)
				}
			}
			sort.Strings(evIDs)

			mc := protocol.MemoryCase{
				ID:                  cid,
				QuestionID:          cid,
				Question:            rc.question,
				QuestionType:        rc.questionType,
				Language:            "en",
				ExpectedAnswer:      rc.expected,
				AnswerKind:          rc.answerKind,
				AnswerItems:         rc.answerItems,
				AnswerItemAcceptAny: rc.itemAccept,
				DistractorAnswers:   rc.distractors,
				DumpGuard:           rc.dumpGuard,
			}
			cases = append(cases, challenge.Case{
				MemoryCase:      mc,
				UserID:          ub.userID,
				RunAfterWave:    lastWaveIdx,
				EvidencePairIDs: evIDs,
			})
		}
	}

	policy := req.NewestAccepted(SupportedGradingBenchVersions())
	pack := challenge.Pack{
		Contract:            challenge.ContractV1,
		GradingBenchVersion: policy,
		MinerHotkey:         req.MinerHotkey,
		Generator: challenge.Generator{
			Name:    GeneratorName,
			Version: GeneratorVersion,
			Seed:    req.Seed,
		},
		MemoryWaves: waves,
		Cases:       cases,
	}

	if cfg.DeepPad.Enabled {
		pack = ApplyDeepPadding(pack, req.Seed, cfg.DeepPad)
	}

	return pack, nil
}

func canonicalUserSlot(fam Family) int {
	switch fam {
	case FamilyCounterfactual, FamilyMultiHop:
		return 0
	case FamilyErrata, FamilyRoster:
		return 1
	case FamilyContainer, FamilyCooccupancy:
		return 2
	case FamilyFallback, FamilyBuriedAside:
		return 3
	default:
		return 0
	}
}

func buildFamilyChunk(fam Family, seed, userID string, n, pairBudget int) ([]rawPair, []rawCase, error) {
	switch fam {
	case FamilyCounterfactual:
		return buildCounterfactualChunk(seed, userID, n, pairBudget)
	case FamilyErrata:
		return buildErrataChunk(seed, userID, n)
	case FamilyContainer:
		return buildContainerChunk(seed, userID, n)
	case FamilyFallback:
		return buildFallbackChunk(seed, userID, n)
	case FamilyMultiHop:
		return buildMultiHopChunk(seed, userID, n)
	case FamilyRoster:
		return buildRosterChunk(seed, userID, n)
	case FamilyCooccupancy:
		return buildCooccupancyChunk(seed, userID, n)
	case FamilyBuriedAside:
		return buildBuriedAsideChunk(seed, userID, n)
	default:
		return nil, nil, fmt.Errorf("pobipack: unknown family %q", fam)
	}
}
