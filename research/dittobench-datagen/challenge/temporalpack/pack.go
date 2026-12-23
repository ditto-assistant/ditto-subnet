// Package temporalpack ports the unanimously council-accepted Terry v8
// ("waymark") Generator PoBI candidate into dittobench-datagen as the 20.1.0
// Generator PoBI MINOR release.
//
// It provides four reusable, deterministic, zero-external-dependency benchmark
// generator mechanisms built directly on top of the challenge.Pack contract:
//
//   - A constraint-aware dated timeline packer (Builder, Pin, PinLink, Run,
//     packDated) that lays each wave out one session per calendar day, remaps
//     logical fact handles to final evidence pair IDs, resolves post-scheduling
//     exact-date / weekday / as-of placeholders, and rewrites time-of-day
//     phrases so every message agrees with its timestamp.
//   - Multi-hop reasoning families (LotPair, Borrow, OwnerPair, VanRun, plus
//     lineage families SwapRelay, Reroute, and Trail) featuring
//     hundred-boundary-straddling contiguous code runs, ordinal arrival
//     indexing, spoken-number endpoints, name-free temporal bridging,
//     state-mutating swaps, and multi-message episode/return reconciliation.
//   - Structured haystack and declared-competitor synthesis (same-theme
//     lookalikes, off-by-one neighbors, stale traded answers, cross-case
//     distractors) with orthogonal per-case difficulty variants.
//   - Clean pack-generation entrypoints (Generate, GenerateStep) producing
//     challenge.Validate-compliant packs across all supported grading policies
//     through GradingBenchVersionV20.
//
// All randomness flows from the request seed through Builder.Rng; nothing
// reads the clock, the environment, or iterates a map into the output, so a
// request always yields byte-identical output.
package temporalpack

import (
	"errors"
	"fmt"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

const (
	// GeneratorName identifies packs produced by this package in provenance metadata.
	GeneratorName = "waymark-temporal-pack"

	// GeneratorVersion tracks the module's Generator PoBI semantic version.
	GeneratorVersion = protocol.GeneratorSemVer

	// MaxCases is the maximum number of cases temporalpack fills without
	// exhausting its value pools. It matches challenge.MaxCases.
	MaxCases = challenge.MaxCases
)

// SupportedGradingBenchVersions returns the grading policies supported by
// temporalpack, covering every policy in challenge.SupportedGradingBenchVersions
// through challenge.GradingBenchVersionV20.
func SupportedGradingBenchVersions() []int {
	return challenge.SupportedGradingBenchVersions()
}

// Generate builds a validated-shape challenge.Pack for req using the Current
// lineage step (S24) and declares the newest grading policy accepted by req
// (up through challenge.GradingBenchVersionV20).
func Generate(req challenge.GenerateRequest) (challenge.Pack, error) {
	return GenerateStep(req, Current)
}

// GenerateStep builds a challenge.Pack for req using an explicit lineage Step.
func GenerateStep(req challenge.GenerateRequest, s Step) (challenge.Pack, error) {
	if err := req.Validate(); err != nil {
		return challenge.Pack{}, err
	}
	if req.Cases > MaxCases {
		return challenge.Pack{}, fmt.Errorf("temporalpack fills at most %d cases, request asks for %d", MaxCases, req.Cases)
	}
	if len(s.Families) == 0 {
		return challenge.Pack{}, errors.New("temporalpack: step must define at least one family")
	}
	policy := req.NewestAccepted(SupportedGradingBenchVersions())
	b, _ := Build(req, s)
	pack := b.Pack(req, GeneratorName, GeneratorVersion)
	pack.GradingBenchVersion = policy
	return pack, nil
}
