package gen

import (
	"github.com/ditto-assistant/dittobench-datagen/protocol"
	"github.com/ditto-assistant/dittobench-datagen/universe"
)

// V21FullEnvelope is the v21 everyday-use memory table
// (docs/bench-v21-everyday-use.md). It keeps v20's 125 memory cases and spends
// 40 of them on everyday questions. The slots come from the families least
// like real use: case-file programs with coined field names (business 16 -> 4,
// personal 8 -> 0), record-convention arithmetic (4 -> 0) and the v19
// shortcut breakers (16 -> 0). The v20 breakers stay, because they still ask in
// plain language. Abstention, corrections, injection and isolation are
// unchanged. Medium and small keep the v18 rehearsal tables.
var V21FullEnvelope = V13MemoryEnvelope{
	Story: 12, OrdinaryWorld: 18, BusinessPrograms: 4, PersonalPrograms: 0, Abstention: 12,
	RecordQuantity: 0, Divergence: 4, PointInTime: 8, Integrity: 14, Isolation: 5,
	StoryArcs: 3, StoryPerArc: 4, EnterprisePrograms: 4, DropSaturatedStoryOracles: true,
	V20Breakers: 8, Everyday: 40,
}

func v21EnvelopeFor(mem int) (V13MemoryEnvelope, bool) {
	if mem == profilesV18["full"].Mem {
		return V21FullEnvelope, true
	}
	return v20EnvelopeFor(mem)
}

func v21EverydayCases(seed int64, world universe.World, count, benchVersion int) ([]StagedCase, []protocol.MemoryPair, error) {
	everyday, err := universe.GenerateV21Everyday(seed, world, count)
	if err != nil {
		return nil, nil, err
	}
	cases := make([]StagedCase, 0, len(everyday))
	var pairs []protocol.MemoryPair
	for _, e := range everyday {
		e.Plan.Case.BenchVersion = benchVersion
		cases = append(cases, StagedCase{Case: e.Plan.Case, RequiredPairIDs: append([]string(nil), e.Plan.RequiredPairIDs...)})
		pairs = append(pairs, e.Pairs...)
	}
	return cases, pairs, nil
}

// v21EverydayMix classifies the everyday families for the mix audit.
var v21EverydayMix = map[string]mixFamily{
	universe.V21EverydayPlainFact:       {V21SlotEveryday, MixDomainPersonal, "everyday-home", "plain-fact", false, false},
	universe.V21EverydayUseInTask:       {V21SlotEveryday, MixDomainPersonal, "everyday-writing", "use-in-task", false, false},
	universe.V21EverydayPickUp:          {V21SlotEveryday, MixDomainPersonal, "everyday-decisions", "pick-up", false, false},
	universe.V21EverydayYouSaid:         {V21SlotEveryday, MixDomainPersonal, "everyday-advice", "you-said", false, false},
	universe.V21EverydayShortCorrection: {V21SlotEveryday, MixDomainPersonal, "everyday-plans", "short-correction", false, false},
	universe.V21EverydayWorkState:       {V21SlotEveryday, MixDomainBusiness, "everyday-work", "work-state", false, false},
	universe.V21EverydaySavedLink:       {V21SlotEveryday, MixDomainPersonal, "everyday-links", "saved-link", false, false},
}

// MixGateV21 is MixGateV13 with two changes for everyday use. Most everyday
// messages are personal, so the personal floor rises and the business floor
// falls. Twin coverage falls from 0.40 to 0.28 because the case-file programs
// v21 removes supplied about a third of the paired cases; everyday cases carry
// a look-alike value instead of a paired question. Every other bound is
// unchanged.
var MixGateV21 = func() MixGate {
	g := MixGateV13
	g.PersonalMin, g.BusinessMin, g.TwinCoverageMin = 0.45, 0.20, 0.28
	return g
}()
