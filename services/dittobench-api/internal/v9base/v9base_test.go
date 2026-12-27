package v9base

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-api/internal/scoregates"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

const (
	testArtifact   = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
	testDataset    = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
	testTranscript = "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
)

func attributedGateEvidence(t *testing.T) scoregates.Evidence {
	t.Helper()
	gates, err := scoregates.Build(
		scoregates.BenchVersionV9,
		scoregates.ModelUseInput{
			AdministeredCases: 4, EligibleCases: 3, SuccessfulInferenceCases: 2,
			ObservedRequests: 5, SuccessfulRequests: 4, PromptTokens: 1200, CompletionTokens: 240,
			Excluded:          scoregates.ExclusionCounts{Undelivered: 1},
			TelemetryComplete: true, CaseAttributionComplete: true,
		},
		scoregates.AuthoritativeToolInput{
			ExpectedExecutions: 3, MatchedExecutions: 2, UnexpectedExecutions: 1, TelemetryComplete: true,
		},
		ContractThresholds(), scoregates.RolloutEnforce,
	)
	if err != nil {
		t.Fatal(err)
	}
	return gates
}

func validInput(t *testing.T) Inputs {
	return Inputs{
		RunID: "run-v9-vector", BenchVersion: scoregates.BenchVersionV9, ArtifactSHA256: testArtifact,
		DatasetSHA256: testDataset, TranscriptSHA256: testTranscript,
		Ordinary: scoregates.Score{Composite: 0.812345, CompositeStderr: 0.023456},
		Gates:    attributedGateEvidence(t),
	}
}

func mustBuild(t *testing.T) (protocol.V9BaseDetails, string) {
	t.Helper()
	details, digest, _, err := Build(validInput(t))
	if err != nil {
		t.Fatal(err)
	}
	return details, digest
}

func TestCompiledEnforceContractChecksumAndReadiness(t *testing.T) {
	if err := VerifyCompiledContract(); err != nil {
		t.Fatal(err)
	}
	if !ProductionReady() {
		t.Fatal("efficiency-era enforce contract must be production ready")
	}
	thresholds := ContractThresholds()
	if thresholds.Profile.ID != ContractRevision || thresholds.Profile.ManifestSHA256 != ContractManifestSHA256 {
		t.Fatalf("compiled identity drift: %+v", thresholds.Profile)
	}
	if thresholds.ModelUseCoverageBPS != 1 || thresholds.AuthoritativeToolCoverageBPS != 1 {
		t.Fatalf("enforce thresholds drift: %+v", thresholds)
	}
}

func TestV13ClaimProvenanceSurvivesBaseEvidence(t *testing.T) {
	in := validInput(t)
	in.BenchVersion = scoregates.BenchVersionV13
	gates, err := BuildGateEvidence(in.BenchVersion, nil, AggregateModelTelemetry{TelemetryComplete: true}, true,
		ModelDependenceTelemetry{TelemetryComplete: true})
	if err != nil {
		t.Fatal(err)
	}
	in.Gates, err = scoregates.AttachClaimProvenance(gates, scoregates.ClaimProvenanceInput{
		AdministeredCases: 5, EligibleCases: 4, NotModelEmittedCases: 2,
		AnswerInPromptCases: 1, FlaggedCases: 2, UnattributedCallCases: 1,
		UnsettledCases: 1, ZeroedCases: 3, Posture: scoregates.ClaimProvenanceEnforce,
		TelemetryComplete: true, AttributionComplete: false,
	})
	if err != nil {
		t.Fatal(err)
	}
	details, digest, _, err := Build(in)
	if err != nil {
		t.Fatal(err)
	}
	body, err := json.Marshal(details)
	if err != nil {
		t.Fatal(err)
	}
	var decoded protocol.V9BaseDetails
	if err := json.Unmarshal(body, &decoded); err != nil {
		t.Fatal(err)
	}
	roundTrip, err := fromWireEvidence(decoded.ScoreGates)
	if err != nil || roundTrip.ClaimProvenance != in.Gates.ClaimProvenance {
		t.Fatalf("claim provenance lost in wire evidence: %+v, %v", roundTrip.ClaimProvenance, err)
	}
	if got, err := DigestHex(decoded); err != nil || got != digest {
		t.Fatalf("base digest drift: %s, %v", got, err)
	}
	// A valid alternative claim summary must still invalidate the original
	// signed digest; preserving the field must not weaken integrity checking.
	decoded.ScoreGates.ClaimProvenance.ZeroedCases--
	if err := ValidateWithoutDigestRecursion(decoded); err == nil || !strings.Contains(err.Error(), "score_gates_sha256 mismatch") {
		t.Fatalf("tampered claim evidence accepted: %v", err)
	}
}

func TestZeroInferenceIsValidSignedEvidence(t *testing.T) {
	perCase := []protocol.CaseScore{{CaseID: "a"}, {CaseID: "b"}}
	gates, err := BuildGateEvidence(scoregates.BenchVersionV9, perCase, AggregateModelTelemetry{TelemetryComplete: true}, true)
	if err != nil {
		t.Fatal(err)
	}
	input := validInput(t)
	input.Gates = gates
	details, digest, effective, err := Build(input)
	if err != nil {
		t.Fatal(err)
	}
	if details.ScoreGates.ModelUse.Result != string(scoregates.ResultZeroInference) || details.SemanticGateFactorBPS != 0 {
		t.Fatalf("zero inference not retained: %+v", details.ScoreGates.ModelUse)
	}
	if len(digest) != 64 || effective != (scoregates.Score{}) {
		t.Fatalf("zero-inference enforce evidence not signable: digest=%s effective=%+v", digest, effective)
	}
}

func TestBuildRejectsTamperedIdentityAndContract(t *testing.T) {
	tests := []struct {
		name   string
		mutate func(*Inputs)
	}{
		{"empty run", func(v *Inputs) { v.RunID = "" }},
		{"artifact", func(v *Inputs) { v.ArtifactSHA256 = "A" + v.ArtifactSHA256[1:] }},
		{"dataset", func(v *Inputs) { v.DatasetSHA256 = "short" }},
		{"transcript", func(v *Inputs) { v.TranscriptSHA256 = strings.Repeat("g", 64) }},
		{"gate profile", func(v *Inputs) { v.Gates.ThresholdProfile.ID = "other" }},
		{"gate threshold", func(v *Inputs) { v.Gates.ModelUse.ThresholdBPS++ }},
		{"gate mode", func(v *Inputs) { v.Gates.RolloutMode = scoregates.RolloutShadow }},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			input := validInput(t)
			tt.mutate(&input)
			_, _, _, err := Build(input)
			if err == nil {
				t.Fatal("Build unexpectedly succeeded")
			}
		})
	}
}

func TestValidateRejectsEveryRootFieldFamilyTamper(t *testing.T) {
	base, _ := mustBuild(t)
	tests := []struct {
		name   string
		mutate func(*protocol.V9BaseDetails)
	}{
		{"schema", func(v *protocol.V9BaseDetails) { v.SchemaVersion++ }},
		{"bench", func(v *protocol.V9BaseDetails) { v.BenchVersion-- }},
		{"contract revision", func(v *protocol.V9BaseDetails) { v.ScoreContract.Revision += "x" }},
		{"contract digest", func(v *protocol.V9BaseDetails) { v.ScoreContract.ManifestSHA256 = testArtifact }},
		{"ordinary", func(v *protocol.V9BaseDetails) { v.OrdinaryCompositeMicros++ }},
		{"stderr", func(v *protocol.V9BaseDetails) { v.OrdinaryStderrMicros++ }},
		{"nested evidence", func(v *protocol.V9BaseDetails) { v.ScoreGates.ModelUse.PromptTokens++ }},
		{"nested digest", func(v *protocol.V9BaseDetails) { v.ScoreGatesSHA256 = testArtifact }},
		{"semantic", func(v *protocol.V9BaseDetails) { v.SemanticGateFactorBPS = 0 }},
		{"applied", func(v *protocol.V9BaseDetails) { v.AppliedGateFactorBPS = 0 }},
		{"effective", func(v *protocol.V9BaseDetails) { v.EffectiveCompositeMicros++ }},
		{"effective stderr", func(v *protocol.V9BaseDetails) { v.EffectiveStderrMicros++ }},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			value := base
			tt.mutate(&value)
			if err := Validate(value); err == nil {
				t.Fatal("Validate unexpectedly accepted tamper")
			}
		})
	}
}

func TestPopulationExclusionsAndAuthoritativeMultisetCounts(t *testing.T) {
	perCase := []protocol.CaseScore{
		{CaseID: "ordinary-a", Observed: true, Expected: []string{"a", "a", "b"}, Called: []string{"a", "b", "extra"}},
		{CaseID: "ordinary-b", Observed: true, Expected: []string{"c"}, Called: []string{"c", "optional"}},
		{CaseID: "undelivered", Undelivered: true, Expected: []string{"ignored"}, Called: []string{"ignored"}},
		{CaseID: "preflight:probe", Expected: []string{"ignored"}, Called: []string{"ignored"}},
		{CaseID: "ablation:inference", Expected: []string{"ignored"}, Called: []string{"ignored"}},
		{CaseID: "validator-fault", ValidatorFault: true, Expected: []string{"ignored"}, Called: []string{"ignored"}},
	}
	gates, err := BuildGateEvidence(scoregates.BenchVersionV9, perCase, AggregateModelTelemetry{TelemetryComplete: true}, true)
	if err != nil {
		t.Fatal(err)
	}
	if gates.ModelUse.AdministeredCases != 6 || gates.ModelUse.EligibleCases != 2 ||
		gates.ModelUse.Excluded.Undelivered != 1 || gates.ModelUse.Excluded.Preflight != 1 || gates.ModelUse.Excluded.Ablation != 1 || gates.ModelUse.Excluded.ValidatorFault != 1 {
		t.Fatalf("population partition wrong: %+v", gates.ModelUse)
	}
	tool := gates.AuthoritativeTool
	if tool.ExpectedExecutions != 4 || tool.MatchedExecutions != 3 || tool.MissingExecutions != 1 || tool.UnexpectedExecutions != 2 {
		t.Fatalf("tool multiset counts wrong: %+v", tool)
	}
	if tool.FactorBPS != scoregates.BasisPointScale {
		t.Fatalf("unexpected calls affected semantic factor: %+v", tool)
	}
}

func TestBuildCarriesBenchV10ThroughEvidenceAndDigest(t *testing.T) {
	gatesV10, err := scoregates.Build(
		scoregates.BenchVersionV10,
		scoregates.ModelUseInput{
			AdministeredCases: 4, EligibleCases: 3, SuccessfulInferenceCases: 2,
			ObservedRequests: 5, SuccessfulRequests: 4, PromptTokens: 1200, CompletionTokens: 240,
			Excluded:          scoregates.ExclusionCounts{Undelivered: 1},
			TelemetryComplete: true, CaseAttributionComplete: true,
		},
		scoregates.AuthoritativeToolInput{
			ExpectedExecutions: 3, MatchedExecutions: 2, UnexpectedExecutions: 1, TelemetryComplete: true,
		},
		ContractThresholds(), scoregates.RolloutEnforce,
	)
	if err != nil {
		t.Fatal(err)
	}
	input := validInput(t)
	input.BenchVersion = scoregates.BenchVersionV10
	input.Gates = gatesV10
	details, digest, _, err := Build(input)
	if err != nil {
		t.Fatalf("Build() error = %v", err)
	}
	if details.BenchVersion != scoregates.BenchVersionV10 || details.ScoreGates.BenchVersion != scoregates.BenchVersionV10 {
		t.Fatalf("details carry bench versions %d/%d, want 10/10", details.BenchVersion, details.ScoreGates.BenchVersion)
	}
	if err := Validate(details); err != nil {
		t.Fatalf("Validate() error = %v", err)
	}
	_, v9Digest := mustBuild(t)
	if digest == v9Digest {
		t.Fatal("v10 evidence digest must differ from the v9 digest")
	}
	mismatched := validInput(t)
	mismatched.BenchVersion = scoregates.BenchVersionV10
	if _, _, _, err := Build(mismatched); err == nil {
		t.Fatal("Build() must reject v9-stamped gates on a v10 run")
	}
}
