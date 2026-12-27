package scoregates

import (
	"errors"
	"strings"
	"testing"
)

func validThresholdsV12() Thresholds {
	t := validThresholds()
	t.ModelDependenceCoverageBPS = 9_000
	return t
}

// dependenceInput models the relay's counterfactual slice: eligible cases were
// each scored under the clean model completion and a perturbed completion, and
// dependent cases are those whose scored answer changed.
func dependenceInput(eligible, dependent int) ModelDependenceInput {
	return ModelDependenceInput{
		AdministeredCases: eligible + 2, EligibleCases: eligible, DependentCases: dependent,
		TelemetryComplete: true, SliceAttributionComplete: true,
	}
}

func buildV12(t *testing.T, mode RolloutMode, dep ModelDependenceInput) Evidence {
	t.Helper()
	e, err := Build(BenchVersionV12, validModelInput(), validToolInput(), validThresholdsV12(), mode, dep)
	if err != nil {
		t.Fatalf("Build(v12) error = %v", err)
	}
	return e
}

func TestModelDependenceFailsOpenWithoutSettledAttribution(t *testing.T) {
	dep := dependenceInput(10, 10)
	dep.SliceAttributionComplete = false
	e := buildV12(t, RolloutEnforce, dep)
	if e.ModelDependence.Result != ResultInsufficientEvidence || e.ModelDependence.FactorBPS != BasisPointScale || e.ModelDependence.DependenceBPS != 0 {
		t.Fatalf("unsettled attribution not fail-open: %+v", e.ModelDependence)
	}
	if factor, err := e.CombinedFactorBPS(); err != nil || factor != BasisPointScale {
		t.Fatalf("CombinedFactorBPS() = %d, %v; want %d, nil", factor, err, BasisPointScale)
	}
}

func TestModelDependenceEmptySliceIsNeutralOnceSettled(t *testing.T) {
	e := buildV12(t, RolloutEnforce, dependenceInput(0, 0))
	if e.ModelDependence.Result != ResultNotApplicable || e.ModelDependence.FactorBPS != BasisPointScale {
		t.Fatalf("empty settled slice not neutral: %+v", e.ModelDependence)
	}
	if factor, err := e.CombinedFactorBPS(); err != nil || factor != BasisPointScale {
		t.Fatalf("CombinedFactorBPS() = %d, %v; want %d, nil", factor, err, BasisPointScale)
	}
}

func TestModelDependenceRequiredForV12(t *testing.T) {
	_, err := Build(BenchVersionV12, validModelInput(), validToolInput(), validThresholdsV12(), RolloutEnforce)
	if !errors.Is(err, ErrTelemetryUnavailable) {
		t.Fatalf("missing dependence input error = %v, want telemetry unavailable", err)
	}
	dep := dependenceInput(10, 10)
	dep.TelemetryComplete = false
	_, err = Build(BenchVersionV12, validModelInput(), validToolInput(), validThresholdsV12(), RolloutEnforce, dep)
	if !errors.Is(err, ErrTelemetryUnavailable) {
		t.Fatalf("incomplete dependence telemetry error = %v, want telemetry unavailable", err)
	}
}

func TestModelDependenceThresholdRequiredForV12(t *testing.T) {
	thresholds := validThresholds() // no ModelDependenceCoverageBPS
	_, err := Build(BenchVersionV12, validModelInput(), validToolInput(), thresholds, RolloutEnforce, dependenceInput(10, 10))
	if !errors.Is(err, ErrInvalidEvidence) || !strings.Contains(err.Error(), "model-dependence threshold") {
		t.Fatalf("v12 without dependence threshold error = %v, want invalid dependence threshold", err)
	}
}

func TestModelDependenceRejectsInvalidCounts(t *testing.T) {
	tests := []struct {
		name   string
		mutate func(*ModelDependenceInput)
		text   string
	}{
		{name: "negative eligible", mutate: func(in *ModelDependenceInput) { in.EligibleCases = -1 }, text: "dependence.eligible_cases"},
		{name: "negative dependent", mutate: func(in *ModelDependenceInput) { in.DependentCases = -1 }, text: "dependence.dependent_cases"},
		{name: "eligible exceeds administered", mutate: func(in *ModelDependenceInput) { in.EligibleCases = in.AdministeredCases + 1 }, text: "eligible_cases exceed"},
		{name: "dependent exceeds eligible", mutate: func(in *ModelDependenceInput) { in.DependentCases = in.EligibleCases + 1 }, text: "dependent_cases exceed"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			dep := dependenceInput(10, 10)
			tt.mutate(&dep)
			_, err := Build(BenchVersionV12, validModelInput(), validToolInput(), validThresholdsV12(), RolloutEnforce, dep)
			if !errors.Is(err, ErrInvalidEvidence) || !strings.Contains(err.Error(), tt.text) {
				t.Fatalf("Build() error = %v, want invalid %q", err, tt.text)
			}
		})
	}
}

func TestModelDependenceShadowPublishesFailureWithoutApplying(t *testing.T) {
	e := buildV12(t, RolloutShadow, dependenceInput(10, 0))
	if e.ModelDependence.Result != ResultBelowThreshold || e.ModelDependence.FactorBPS != 0 {
		t.Fatalf("shadow dependence result/factor = %s/%d", e.ModelDependence.Result, e.ModelDependence.FactorBPS)
	}
	score := Score{Composite: 0.5, CompositeStderr: 0.1}
	got, err := ApplyForVersion(BenchVersionV12, score, &e)
	if err != nil {
		t.Fatalf("ApplyForVersion() error = %v", err)
	}
	if got != score {
		t.Fatalf("shadow score changed: got %+v want %+v", got, score)
	}
}

// v9..v11 must never carry, canonicalize, or be scored against dependence
// evidence. Pre-v12 Build must reject a dependence argument, and a stray
// dependence threshold on a pre-v12 contract is invalid.
func TestModelDependenceRejectedBeforeV12(t *testing.T) {
	for _, version := range []int{BenchVersionV9, BenchVersionV10, BenchVersionV11} {
		_, err := Build(version, validModelInput(), validToolInput(), validThresholds(), RolloutEnforce, dependenceInput(10, 10))
		if !errors.Is(err, ErrInvalidEvidence) {
			t.Fatalf("v%d accepted dependence input: %v", version, err)
		}
		thresholds := validThresholds()
		thresholds.ModelDependenceCoverageBPS = 9_000
		_, err = Build(version, validModelInput(), validToolInput(), thresholds, RolloutEnforce)
		if !errors.Is(err, ErrInvalidEvidence) {
			t.Fatalf("v%d accepted dependence threshold: %v", version, err)
		}
	}
}
