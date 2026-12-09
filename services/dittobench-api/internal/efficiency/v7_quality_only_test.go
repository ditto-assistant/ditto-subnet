package efficiency

import (
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// ApplyForVersion must be byte-identical to Apply for every pre-v7 version, so
// v5/v6 replays and already-recorded reports keep their exact transform.
func TestApplyForVersionPreV7Identity(t *testing.T) {
	baseline := testBaseline()
	for _, v := range []int{protocol.BenchVersionV5, protocol.BenchVersionV6} {
		for _, prompt := range []uint64{500, 900, 1_900, 99_900} {
			got := ApplyForVersion(v, testReport(0.9), completeUsage(prompt, 100), &baseline)
			want := Apply(testReport(0.9), completeUsage(prompt, 100), &baseline)
			if got != want {
				t.Fatalf("v%d prompt=%d: ApplyForVersion diverged from Apply:\n got %#v\nwant %#v", v, prompt, got, want)
			}
		}
	}
}

// Provenance classification and the fail-closed rejection of derived
// manifests by the v7 readiness gate.
func TestManifestProvenanceAndDerivedRejection(t *testing.T) {
	measured := V7ManifestSnapshot()
	if p := ManifestProvenance(measured); p != ProvenanceReviewedMeasured {
		t.Fatalf("embedded manifest must be reviewed-measured, got %s", p)
	}
	// The embedded 2026-07 campaign manifest ships as a candidate
	// (scoring_enabled=false — under the v7 quality-only contract its budgets
	// are reference identity, never activated). Structurally it must still
	// satisfy the readiness gate once enabled, so the gate's derived-rejection
	// below is meaningful.
	enabled := V7ManifestSnapshot()
	enabled.ScoringEnabled = true
	if !ReadyForV7Production(enabled) {
		t.Fatalf("enabled copy of the reviewed-measured manifest must be production-ready")
	}

	derived := V7ManifestSnapshot()
	derived.ScoringEnabled = true
	derived.Derived = &Derivation{Method: "tokenmodel-anchored-v1"}
	if p := ManifestProvenance(derived); p != ProvenanceDerivedUnvalidated {
		t.Fatalf("derivation without smoke must classify derived-unvalidated, got %s", p)
	}
	derived.Derived.Smoke = &SmokeRecord{Passed: true}
	if p := ManifestProvenance(derived); p != ProvenanceDerivedSmokeVerified {
		t.Fatalf("smoke-passed derivation must classify derived-smoke-validated, got %s", p)
	}
	// Regardless of smoke outcome, the v7 readiness gate rejects derived
	// manifests today (the class is reserved for later platform policy).
	for _, smoke := range []*SmokeRecord{nil, {Passed: false}, {Passed: true}} {
		derived.Derived.Smoke = smoke
		if ReadyForV7Production(derived) {
			t.Fatalf("derived manifest (smoke=%v) must be rejected fail-closed", smoke)
		}
	}
}

// The advertised readiness carries the provenance class for the embedded
// quality-only manifest (scoring_enabled=false, permanent). A scoring-ENABLED
// manifest is the calibration-tooling contract, not the production quality-only
// contract, so the production readiness gate reads it dark.
func TestV7CalibrationReadinessCarriesProvenance(t *testing.T) {
	live := V7CalibrationReadiness()
	if live.Provenance != ProvenanceReviewedMeasured || live.ManifestSHA256 == "" {
		t.Fatalf("embedded quality-only manifest must advertise reviewed-measured provenance, got %+v", live)
	}
	got := v7CalibrationReadiness(V7ManifestSnapshot(), manifestV7JSON)
	if got.Provenance != ProvenanceReviewedMeasured {
		t.Fatalf("quality-only readiness provenance = %q, want %q", got.Provenance, ProvenanceReviewedMeasured)
	}
	enabled := V7ManifestSnapshot()
	enabled.ScoringEnabled = true
	if dark := v7CalibrationReadiness(enabled, manifestV7JSON); dark.Provenance != "" || dark.ManifestSHA256 != "" {
		t.Fatalf("scoring-enabled manifest must not satisfy the quality-only readiness gate, got %+v", dark)
	}
}
