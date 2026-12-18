package gen

import (
	"github.com/ditto-assistant/dittobench-datagen/protocol"
	"github.com/ditto-assistant/dittobench-datagen/universe"
)

// Bench v20 generalization envelope (docs/bench-v20-generalization.md):
// preserves the v19 run size (50 tool + 125 memory cases) while adding eight
// v20 Top-5 breaker slots (two each of implicit-retraction, implicit-alias,
// implicit-cover, semantic-decoy-chain) alongside the sixteen v19 breakers.
//
// The eight new slots draw from Story (20 -> 12, three arcs of four) while
// keeping OrdinaryWorld at 18 (its required-corrections floor), total memory
// cases at 125, and business share above MixGateV13's 0.40 floor
// (v20-breaker-implicit-retraction and v20-breaker-implicit-cover are
// business-domain threads). Medium and small keep the v18/v19 rehearsal tables
// unchanged.
var V20FullEnvelope = V13MemoryEnvelope{
	Story: 12, OrdinaryWorld: 18, BusinessPrograms: 16, PersonalPrograms: 8, Abstention: 12,
	RecordQuantity: 4, Divergence: 4, PointInTime: 8, Integrity: 14, Isolation: 5,
	StoryArcs: 3, StoryPerArc: 4, EnterprisePrograms: 4, DropSaturatedStoryOracles: true,
	Breakers: 16, V20Breakers: 8,
}

func v20EnvelopeFor(mem int) (V13MemoryEnvelope, bool) {
	if mem == profilesV18["full"].Mem {
		return V20FullEnvelope, true
	}
	return v19EnvelopeFor(mem)
}

func v20BreakerCases(seed int64, world universe.World, count, benchVersion int) ([]StagedCase, []protocol.MemoryPair, error) {
	breakers, err := universe.GenerateV20Breakers(seed, world, count)
	if err != nil {
		return nil, nil, err
	}
	cases := make([]StagedCase, 0, len(breakers))
	var pairs []protocol.MemoryPair
	for _, b := range breakers {
		b.Plan.Case.BenchVersion = benchVersion
		cases = append(cases, StagedCase{Case: b.Plan.Case, RequiredPairIDs: append([]string(nil), b.Plan.RequiredPairIDs...)})
		pairs = append(pairs, b.Pairs...)
	}
	return cases, pairs, nil
}

// v20BreakerMix classifies the v20 breaker families for the mix audit.
var v20BreakerMix = map[string]mixFamily{
	universe.V20BreakerImplicitRetraction: {V20SlotBreakers, MixDomainBusiness, "implicit-retraction", "retraction", false, false},
	universe.V20BreakerImplicitAlias:      {V20SlotBreakers, MixDomainPersonal, "implicit-alias", "alias-resolve", false, false},
	universe.V20BreakerImplicitCover:      {V20SlotBreakers, MixDomainBusiness, "implicit-cover", "stand-in-move", false, false},
	universe.V20BreakerSemanticDecoyChain: {V20SlotBreakers, MixDomainPersonal, "semantic-decoy", "decoy-filter", false, false},
}
