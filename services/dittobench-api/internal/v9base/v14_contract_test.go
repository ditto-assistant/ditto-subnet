package v9base

import (
	"testing"

	"github.com/ditto-assistant/dittobench-api/internal/scoregates"
	"github.com/ditto-assistant/dittobench-datagen/gen"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// The dueling bench (v16) signs its datagen half with the inherited gate stack:
// the score-gate upper bound must admit it, and the root must validate.
func TestDuelingBenchSignsTheInheritedBaseEvidence(t *testing.T) {
	perCase := []protocol.CaseScore{
		{Kind: protocol.KindMemory, Category: gen.QTDeclarativeAck, Correct: true, Observed: true, Called: []string{"save_memory"}},
		{Kind: protocol.KindMemory, Category: "single-session-recall", Correct: true, Observed: true},
	}
	in := validInput(t)
	in.RunID, in.BenchVersion = "run-v16", protocol.DuelingMinBenchVersion
	gates, err := BuildGateEvidence(in.BenchVersion, perCase, AggregateModelTelemetry{ObservedRequests: 2, SuccessfulRequests: 2, PromptTokens: 120, CompletionTokens: 40, TelemetryComplete: true, DistinctCaseAttributionComplete: true, SuccessfulDistinctCases: 2}, true, ModelDependenceTelemetry{TelemetryComplete: true})
	if err != nil {
		t.Fatal(err)
	}
	in.Gates, err = scoregates.AttachClaimProvenance(gates, scoregates.ClaimProvenanceInput{
		AdministeredCases: 2, EligibleCases: 2, Posture: scoregates.ClaimProvenanceShadow, TelemetryComplete: true, AttributionComplete: true,
	})
	if err != nil {
		t.Fatal(err)
	}
	details, _, _, err := Build(in)
	if err != nil {
		t.Fatalf("v16 base evidence refused: %v", err)
	}
	if details.BenchVersion != protocol.DuelingMinBenchVersion || details.ScoreGates.BenchVersion != protocol.DuelingMinBenchVersion {
		t.Fatalf("v16 root carries versions %d/%d", details.BenchVersion, details.ScoreGates.BenchVersion)
	}
	if err := Validate(details); err != nil {
		t.Fatal(err)
	}
}
