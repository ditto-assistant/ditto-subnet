package main

import (
	"errors"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/gen"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
	"github.com/ditto-assistant/dittobench-datagen/universe"
)

const privateDatasetMode = "platform-private-v1"

// sourceFreeScreenedImageFeature tells the validator this scorer runs a
// screened image without the source tarball, so Platform may withhold it.
const sourceFreeScreenedImageFeature = "screened-image-source-free-v1"

func (s *server) datasetFeatures() []string {
	features := []string{"git_subdir", universe.V13EnterpriseRevision, sourceFreeScreenedImageFeature}
	if s.allowPrivateDatasets {
		features = append(features, privateDatasetMode)
	}
	if s.allowGeneratorRounds {
		features = append(features, generatorRoundMode, generatorFrontierOracleMode, generatorRoundMaxCasesFeature(),
			generatorFrontierOracleModelFeature(), generatorFrontierOracleFullMemoryFeature, builtinOracleFeature())
		features = append(features, generatorRoundBenchFeatures()...)
	}
	if s.allowDuelingSlices {
		// Derived from the advertised set, so dueling-slice-bench-<n> appears
		// exactly when this build runs bench n (>= 16).
		features = append(features, duelingSliceFeatures(supportedBenchVersions())...)
	}
	return features
}

// privateBodyBytes is the largest decoded dataset a request may carry inline.
func (s *server) privateBodyBytes() int {
	limit := 0
	if s.allowPrivateDatasets {
		limit = gen.MaxPrivateArtifactBytes
	}
	if s.allowGeneratorRounds || s.allowDuelingSlices {
		limit = max(limit, challenge.MaxRoundDatasetBytes)
	}
	return limit
}

func validatePrivateDatasetRequest(req submitRequest, enabled, roundsEnabled bool) error {
	if isGeneratorRoundMode(req.PrivateDatasetMode) {
		return validateGeneratorRoundRequest(req, roundsEnabled)
	}
	if len(req.OracleCaseIDs) != 0 {
		return errors.New("oracle_case_ids are only valid in " + generatorFrontierOracleMode)
	}
	if req.BuiltinOracleVersion != 0 {
		return errors.New("builtin_oracle_version is only valid in " + generatorFrontierOracleMode)
	}
	if req.PrivateDatasetMode == "" && len(req.PrivateDatasetBytes) == 0 {
		return nil // Existing public contracts are unchanged.
	}
	if !enabled || req.PrivateDatasetMode != privateDatasetMode || req.BenchVersion != 13 {
		return errors.New("private dataset mode unavailable")
	}
	if len(req.PrivateDatasetBytes) == 0 || len(req.PrivateDatasetBytes) > gen.MaxPrivateArtifactBytes || !canonicalSHA256(req.ExpectedDatasetSHA256) {
		return errors.New("private dataset bytes and canonical digest required")
	}
	return nil
}

// privateExecutionSurfaces feeds the VERIFIED stored artifact into projection
// and execution. Never call BuildArtifactForVersion on these surfaces: that
// would apply the public text pass again. RunAfterWave/evidence/user provenance
// stays attached, including the secondary isolation graph.
func privateExecutionSurfaces(a gen.DatasetArtifact) ([]protocol.ToolCase, []gen.StagedCase, []protocol.SeedRequest) {
	cases := make([]gen.StagedCase, len(a.MemoryCases))
	for i, c := range a.MemoryCases {
		cases[i] = gen.StagedCase{
			Case: c.MemoryCase, UserID: c.UserID, RunAfterWave: c.RunAfterWave,
			RequiredPairIDs: c.V10EvidencePairIDs, V10Provenance: c.V10Provenance,
		}
	}
	return a.ToolCases, cases, a.MemoryWaves
}
