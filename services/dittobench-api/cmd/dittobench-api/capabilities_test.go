package main

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-api/internal/efficiency"
	"github.com/ditto-assistant/dittobench-api/internal/release"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

const testSourceRevision = "0123456789abcdef0123456789abcdef01234567"

// capabilitiesOf serves /v1/capabilities from s and decodes a 200 response.
func capabilitiesOf(t *testing.T, s *server) capabilitiesResponse {
	t.Helper()
	rr := httptest.NewRecorder()
	s.handleCapabilities(rr, httptest.NewRequest(http.MethodGet, "/v1/capabilities", nil))
	if rr.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rr.Code, rr.Body.String())
	}
	var got capabilitiesResponse
	if err := json.Unmarshal(rr.Body.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	return got
}

func TestCapabilitiesReportBoundReleaseIdentity(t *testing.T) {
	s := &server{softwareVersion: "0.10.0", sourceRevision: testSourceRevision}
	rr := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodGet, "/v1/capabilities", nil)
	s.handleCapabilities(rr, req)
	if rr.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rr.Code, rr.Body.String())
	}
	var got capabilitiesResponse
	if err := json.Unmarshal(rr.Body.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	if got.SoftwareVersion != "0.10.0" || got.SourceRevision != testSourceRevision {
		t.Fatalf("wrong identity: %+v", got)
	}
	if got.FullRunCapacity != maxConcurrentRuns {
		t.Fatalf("full-run capacity = %d, want %d", got.FullRunCapacity, maxConcurrentRuns)
	}
	if got.MemoryPhaseCapacity != maxConcurrentMemoryPhases {
		t.Fatalf("memory-phase capacity = %d, want %d", got.MemoryPhaseCapacity, maxConcurrentMemoryPhases)
	}
	if len(got.Features) != 3 || got.Features[0] != "git_subdir" || got.Features[1] != "v13-deterministic-enterprise-v1" ||
		got.Features[2] != sourceFreeScreenedImageFeature {
		t.Fatalf("wrong feature set: %v", got.Features)
	}
	want := []int{}
	for _, version := range protocol.SupportedBenchVersions() {
		if version >= protocol.BenchVersionV8 && efficiency.ProductionReadyForVersion(version) {
			want = append(want, version)
		}
	}
	if want[len(want)-1] != protocol.BenchVersionV20 {
		t.Fatalf("newest advertised candidate = %d, want v20 (the un-regexable generalization contract)", want[len(want)-1])
	}
	if len(got.SupportedBenchVersions) != len(want) {
		t.Fatalf("wrong supported versions: %v (want %v)", got.SupportedBenchVersions, want)
	}
	for i, v := range want {
		if got.SupportedBenchVersions[i] != v {
			t.Fatalf("wrong supported versions: %v (want %v)", got.SupportedBenchVersions, want)
		}
	}
	if rr.Header().Get("Cache-Control") != "no-store" {
		t.Fatal("capabilities response must not be cached")
	}
}

func TestScoredRuntimeEnvEvidenceUsesRunningScorerContract(t *testing.T) {
	s := &server{
		softwareVersion: "0.308.0", sourceRevision: testSourceRevision,
		sourceRevisionOrigin: release.OriginBinary,
		allowScreenedImages:  true,
	}
	evidence := s.scoredRuntimeEnvEvidence()
	if evidence == nil || evidence.BenchVersion != 13 || evidence.SourceRevision != testSourceRevision {
		t.Fatalf("missing bound environment evidence: %+v", evidence)
	}
	v14 := s.scoredRuntimeEnvEvidenceForVersion(protocol.BenchVersionV14)
	if v14 == nil || v14.BenchVersion != 14 || v14.SourceRevision != evidence.SourceRevision || v14.SHA256 == evidence.SHA256 {
		t.Fatalf("v14 must carry a separate version-bound packet: %+v", v14)
	}
	want := harnessSandboxEnv(map[string]string{"DITTOBENCH_COMPLETION_LOG": "/tmp/leak"}, protocol.BenchVersionV13)
	if _, present := want["DITTOBENCH_COMPLETION_LOG"]; present {
		t.Fatal("V13 allowed caller environment into scored sandbox")
	}
	if len(evidence.InjectedKeys) != len(want) {
		t.Fatalf("injected key count = %d, want %d", len(evidence.InjectedKeys), len(want))
	}
	for _, key := range evidence.InjectedKeys {
		if _, present := want[key]; !present {
			t.Fatalf("reported key %q absent from scored sandbox", key)
		}
	}
	if evidence.SHA256 == "" {
		t.Fatal("environment evidence digest missing")
	}
	encoded, err := json.Marshal(evidence)
	if err != nil {
		t.Fatal(err)
	}
	for _, value := range []string{"/tmp/dittobench.db", brokerPlaceholderKey, "sk-"} {
		if strings.Contains(string(encoded), value) {
			t.Fatalf("runtime evidence disclosed a sandbox value: %q", value)
		}
	}
	s.sourceRevisionMismatch = true
	if s.scoredRuntimeEnvEvidence() != nil {
		t.Fatal("mismatched binary/environment must not issue evidence")
	}
	s.sourceRevisionMismatch = false
	s.sourceRevisionOrigin = release.OriginEnv
	if s.scoredRuntimeEnvEvidence() != nil {
		t.Fatal("environment-asserted revision must not issue evidence")
	}
	s.sourceRevisionOrigin = release.OriginBinary
	s.allowScreenedImages = false
	if s.scoredRuntimeEnvEvidence() != nil {
		t.Fatal("practice-only scorer must not attest to a scored sandbox")
	}
}

func TestV8CapabilityIsQualityOnlyAndFailClosed(t *testing.T) {
	if efficiency.ReadyForV8QualityOnly(efficiency.QualityOnlyContract{}) {
		t.Fatal("missing v8 contract was accepted")
	}
	contract := efficiency.V8ContractSnapshot()
	if !efficiency.ReadyForV8QualityOnly(contract) || !efficiency.ProductionReadyForVersion(8) {
		t.Fatal("embedded v8 quality-only contract must be technically ready")
	}
	if contract.ScorerTokenPolicy != "quality-only" || contract.EfficiencyAuthority != "ditto-platform-relative-cohort-v1" {
		t.Fatalf("v8 must delegate efficiency to the platform cohort: %+v", contract)
	}
	readiness := efficiency.V8Readiness()
	if !efficiency.ValidV8Readiness(readiness) || readiness.Provenance != efficiency.ProvenanceReviewedContract {
		t.Fatalf("invalid v8 readiness: %+v", readiness)
	}

	s := &server{softwareVersion: "0.10.0", sourceRevision: testSourceRevision}
	got := capabilitiesOf(t, s)
	found := false
	for _, version := range got.SupportedBenchVersions {
		found = found || version == protocol.BenchVersionV8
	}
	if !found {
		t.Fatal("technically ready v8 was not advertised")
	}
}

func TestV9AndV10CapabilitiesShareQualityAuthorityWithoutChangingCurrentVersion(t *testing.T) {
	if protocol.CurrentBenchVersion != protocol.BenchVersionV8 {
		t.Fatalf("capability support changed the generator default: current=%d", protocol.CurrentBenchVersion)
	}
	for _, version := range []int{protocol.BenchVersionV9, protocol.BenchVersionV10, protocol.BenchVersionV11} {
		if !efficiency.ProductionReadyForVersion(version) {
			t.Fatalf("v%d ordinary scoring contract is not technically ready", version)
		}
	}
	got := capabilitiesOf(t, &server{softwareVersion: "0.10.0", sourceRevision: testSourceRevision})
	want := []int{protocol.BenchVersionV8, protocol.BenchVersionV9, protocol.BenchVersionV10, protocol.BenchVersionV11, protocol.BenchVersionV12, protocol.BenchVersionV13, protocol.BenchVersionV14, protocol.BenchVersionV15, protocol.BenchVersionV16, protocol.BenchVersionV17, protocol.BenchVersionV18, protocol.BenchVersionV19, protocol.BenchVersionV20}
	if !reflect.DeepEqual(got.SupportedBenchVersions, want) {
		t.Fatalf("supported versions = %v, want %v", got.SupportedBenchVersions, want)
	}
}

func TestV8CapabilityRequiresLiveExecutorReadiness(t *testing.T) {
	s := &server{
		softwareVersion: "0.10.0",
		sourceRevision:  testSourceRevision,
		// The validator-owned sandbox posture: this deployment accepts
		// screener-built images, so it really can be handed an untrusted
		// container and must prove its isolation before advertising v8.
		allowScreenedImages: true,
		sandbox: &diagnosticSandbox{
			v8IsolationErr: errors.New("rootless policy is not enabled"),
		},
	}
	got := capabilitiesOf(t, s)
	foundV8 := false
	for _, version := range got.SupportedBenchVersions {
		foundV8 = foundV8 || version == protocol.BenchVersionV8
	}
	if foundV8 {
		t.Fatal("v8 was advertised without a verified rootless executor")
	}
}

// The hosted practice endpoint runs with no Docker daemon and rejects screened
// images, so no miner container can ever start there and harness_url is its only
// v8 path. Its capability document must therefore advertise v8 rather than
// contradict the /v1/submit calls it accepts.
func TestV8CapabilityIsAdvertisedByABuildlessPracticeDeployment(t *testing.T) {
	s := &server{
		softwareVersion: "0.10.0",
		sourceRevision:  testSourceRevision,
		sandbox: &diagnosticSandbox{
			v8IsolationErr: errors.New("v8 executor isolation unavailable: docker daemon is unreachable"),
		},
	}
	if s.executesUntrustedImages() {
		t.Fatal("a deployment that refuses screened images cannot launch a miner container")
	}
	got := capabilitiesOf(t, s)
	foundV8 := false
	for _, version := range got.SupportedBenchVersions {
		foundV8 = foundV8 || version == protocol.BenchVersionV8
	}
	if !foundV8 {
		t.Fatal("hosted practice advertised no supported bench version while accepting v8 submissions")
	}
}

func TestCapabilitiesFailClosedOnUnboundIdentity(t *testing.T) {
	for _, revision := range []string{"", "not-a-sha", "0123456789ABCDEF0123456789ABCDEF01234567", "0000000000000000000000000000000000000000"} {
		s := &server{softwareVersion: "0.10.0", sourceRevision: revision}
		rr := httptest.NewRecorder()
		req := httptest.NewRequest(http.MethodGet, "/v1/capabilities", nil)
		s.handleCapabilities(rr, req)
		if rr.Code != http.StatusServiceUnavailable {
			t.Fatalf("revision %q: expected 503, got %d", revision, rr.Code)
		}
	}
	// Fail-closed still applies when the malformed value came from the binary:
	// an explicitly stamped-but-broken build must not serve an identity.
	s := &server{
		softwareVersion:      "0.10.0",
		sourceRevision:       "not-a-sha",
		sourceRevisionOrigin: release.OriginBinary,
	}
	rr := httptest.NewRecorder()
	s.handleCapabilities(rr, httptest.NewRequest(http.MethodGet, "/v1/capabilities", nil))
	if rr.Code != http.StatusServiceUnavailable {
		t.Fatalf("expected 503 for a malformed embedded revision, got %d", rr.Code)
	}
	if !strings.Contains(rr.Body.String(), "scorer release identity unavailable") {
		t.Fatalf("the established 503 body must not change: %s", rr.Body.String())
	}
}

// The subnet reads source_revision_origin to tell a proven revision from an
// asserted one.
func TestCapabilitiesReportProvenanceOrigin(t *testing.T) {
	binary := capabilitiesOf(t, &server{
		softwareVersion:       "0.10.0",
		sourceRevision:        testSourceRevision,
		sourceRevisionOrigin:  release.OriginBinary,
		softwareVersionOrigin: release.OriginBinary,
	})
	if binary.SourceRevisionOrigin != release.OriginBinary {
		t.Fatalf("source_revision_origin = %q, want binary", binary.SourceRevisionOrigin)
	}
	if binary.SoftwareVersionOrigin != release.OriginBinary {
		t.Fatalf("software_version_origin = %q, want binary", binary.SoftwareVersionOrigin)
	}
	if binary.SourceRevisionMismatch {
		t.Fatal("an agreeing deployment must not be flagged")
	}

	asserted := capabilitiesOf(t, &server{
		softwareVersion:       "0.10.0",
		sourceRevision:        testSourceRevision,
		sourceRevisionOrigin:  release.OriginEnv,
		softwareVersionOrigin: release.OriginEnv,
	})
	if asserted.SourceRevisionOrigin != release.OriginEnv {
		t.Fatalf("source_revision_origin = %q, want env", asserted.SourceRevisionOrigin)
	}
	if asserted.SourceRevision != testSourceRevision {
		t.Fatalf("the env fallback must still report a revision, got %q", asserted.SourceRevision)
	}
}

// The incident, as a validator sees it: the scorer keeps serving (it must not
// refuse to start or 503), reports the revision it was actually built from, and
// marks itself so the subnet can degrade it.
func TestCapabilitiesFlagMismatchWithoutRefusingService(t *testing.T) {
	got := capabilitiesOf(t, &server{
		softwareVersion:        "0.10.0",
		sourceRevision:         testSourceRevision,
		sourceRevisionOrigin:   release.OriginBinary,
		sourceRevisionMismatch: true,
	})
	if !got.SourceRevisionMismatch {
		t.Fatal("a disagreeing deployment must be flagged in capabilities")
	}
	if got.SourceRevision != testSourceRevision || got.SourceRevisionOrigin != release.OriginBinary {
		t.Fatalf("the binary-derived revision must still win: %+v", got)
	}
	if len(got.SupportedBenchVersions) == 0 {
		t.Fatal("a flagged scorer still negotiates normally")
	}
}

func TestCapabilitiesExposeOnlyActiveReadiness(t *testing.T) {
	s := &server{
		softwareVersion:        "0.10.0",
		sourceRevision:         testSourceRevision,
		sourceRevisionOrigin:   release.OriginBinary,
		sourceRevisionMismatch: true,
	}
	rr := httptest.NewRecorder()
	s.handleCapabilities(rr, httptest.NewRequest(http.MethodGet, "/v1/capabilities", nil))
	var raw map[string]any
	if err := json.Unmarshal(rr.Body.Bytes(), &raw); err != nil {
		t.Fatal(err)
	}
	for _, key := range []string{
		"software_version", "source_revision", "supported_bench_versions",
		"features", "full_run_capacity", "memory_phase_capacity", "v8_readiness",
	} {
		if _, ok := raw[key]; !ok {
			t.Fatalf("capabilities dropped the established key %q: %s", key, rr.Body.String())
		}
	}
	if raw["source_revision"] != testSourceRevision {
		t.Fatalf("source_revision must stay a bare string revision: %v", raw["source_revision"])
	}
	if _, ok := raw["v7_calibration"]; ok {
		t.Fatal("retired v7 readiness must not be advertised")
	}
	known := map[string]bool{
		"software_version": true, "source_revision": true, "supported_bench_versions": true,
		"features":          true,
		"full_run_capacity": true, "memory_phase_capacity": true, "v8_readiness": true,
		"source_revision_origin": true, "source_revision_mismatch": true,
		"software_version_origin": true,
	}
	for key := range raw {
		if !known[key] {
			t.Fatalf("unexpected capability key %q — consumers parse this response", key)
		}
	}
	// source_revision_mismatch is always present so a consumer never has to
	// guess whether false means "fine" or "old scorer".
	if _, ok := raw["source_revision_mismatch"]; !ok {
		t.Fatal("source_revision_mismatch must always be emitted")
	}
}
