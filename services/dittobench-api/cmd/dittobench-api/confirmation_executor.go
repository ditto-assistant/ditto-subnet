package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"math"
	"reflect"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/ditto-assistant/dittobench-api/internal/ablation"
	"github.com/ditto-assistant/dittobench-api/internal/longmemeval"
	"github.com/ditto-assistant/dittobench-api/internal/sandbox"
	"github.com/ditto-assistant/dittobench-api/internal/scoregates"
)

const confirmationProfileSchemaVersion = 1

// confirmationProfileInstallation is deliberately not populated from
// environment variables. Activation must install one exact shadow profile and
// the digest of the public launch manifest that approved it. Provider authority
// remains ticket-scoped on Platform; this installation contains no credential.
type confirmationProfileInstallation struct {
	ExecutionProfile     json.RawMessage
	LaunchManifestSHA256 string
}

type confirmationProviderLaneProfile struct {
	Lane                string `json:"lane"`
	Provider            string `json:"provider"`
	RouteProvider       string `json:"route_provider"`
	ReceiptProvider     string `json:"receipt_provider"`
	ProfileRevision     string `json:"profile_revision"`
	Model               string `json:"model"`
	MaxRequests         uint64 `json:"max_requests"`
	MaxPromptTokens     uint64 `json:"max_prompt_tokens"`
	MaxCompletionTokens uint64 `json:"max_completion_tokens"`
	MaxTotalTokens      uint64 `json:"max_total_tokens"`
	MaxCostUSDmicros    uint64 `json:"max_cost_usd_micros"`
}

type confirmationEmbeddingLaneProfile struct {
	Lane             string `json:"lane"`
	Provider         string `json:"provider"`
	ProfileRevision  string `json:"profile_revision"`
	Model            string `json:"model"`
	Dimensions       uint64 `json:"dimensions"`
	MaxRequests      uint64 `json:"max_requests"`
	MaxInputTokens   uint64 `json:"max_input_tokens"`
	MaxCostUSDmicros uint64 `json:"max_cost_usd_micros"`
}

type confirmationAblationBudget struct {
	MaxChatRequests        uint64 `json:"max_chat_requests"`
	MaxChatInputBytes      uint64 `json:"max_chat_input_bytes"`
	MaxEmbeddingRequests   uint64 `json:"max_embedding_requests"`
	MaxEmbeddingInputs     uint64 `json:"max_embedding_inputs"`
	MaxEmbeddingInputBytes uint64 `json:"max_embedding_input_bytes"`
}

type confirmationAblationProfile struct {
	Intervention    string                     `json:"intervention"`
	ContractVersion string                     `json:"contract_version"`
	ThresholdMicros uint64                     `json:"threshold_micros"`
	Budget          confirmationAblationBudget `json:"budget"`
}

type confirmationCompositeProfile struct {
	SchemaVersion    int    `json:"schema_version"`
	Revision         string `json:"revision"`
	FormulaRevision  string `json:"formula_revision"`
	BaseWeightBPS    uint64 `json:"base_weight_bps"`
	LongMemWeightBPS uint64 `json:"longmem_weight_bps"`
	Checksum         string `json:"checksum"`
}

type confirmationExecutionProfileWire struct {
	SchemaVersion int    `json:"schema_version"`
	Revision      string `json:"revision"`
	Checksum      string `json:"checksum"`
	// BenchVersion selects which bench contract this confirmation profile runs
	// under. It is omitempty and defaults to confirmationBenchVersion (9) so a
	// v9 profile's canonical JSON and checksum are byte-identical to before this
	// field existed. A v12 profile sets it explicitly (see benchVersion()).
	BenchVersion              int    `json:"bench_version,omitempty"`
	LongMemProfileRevision    string `json:"longmem_profile_revision"`
	LongMemProfileChecksum    string `json:"longmem_profile_checksum"`
	LongMemDatasetRevision    string `json:"longmem_dataset_revision"`
	LongMemDatasetSHA256      string `json:"longmem_dataset_sha256"`
	LongMemSelectorRevision   string `json:"longmem_selector_revision"`
	LongMemSelectionSeed      uint64 `json:"longmem_selection_seed"`
	LongMemCasesPerCapability int    `json:"longmem_cases_per_capability"`
	LongMemSeedBatchPairs     int    `json:"longmem_seed_batch_pairs"`
	// LongMemMinHistorySessions/Bytes are the bench v10+ deep-history floors.
	// omitempty keeps them absent (and thus 0) for a v9 profile, which
	// longmemeval.Profile.Validate requires; a v12 profile sets them at or above
	// V10MinHistorySessions / V10MinHistoryBytes.
	LongMemMinHistorySessions       int                               `json:"longmem_min_history_sessions,omitempty"`
	LongMemMinHistoryBytes          int                               `json:"longmem_min_history_bytes,omitempty"`
	LongMemProjectionKeySHA256      string                            `json:"longmem_projection_key_sha256"`
	ProviderLanes                   []confirmationProviderLaneProfile `json:"provider_lanes"`
	EmbeddingLane                   confirmationEmbeddingLaneProfile  `json:"embedding_lane"`
	AblationProfileRevision         string                            `json:"ablation_profile_revision"`
	AblationProfileChecksum         string                            `json:"ablation_profile_checksum"`
	AblationDatasetSHA256           string                            `json:"ablation_dataset_sha256"`
	AblationThresholdManifestSHA256 string                            `json:"ablation_threshold_manifest_sha256"`
	AblationSelectionKeySHA256      string                            `json:"ablation_selection_key_sha256"`
	AblationProjectionKeySHA256     string                            `json:"ablation_projection_key_sha256"`
	AblationCoordinatorPolicy       ablation.CoordinatorPolicy        `json:"ablation_coordinator_policy"`
	InferenceAblation               confirmationAblationProfile       `json:"inference_ablation"`
	EmbeddingAblation               confirmationAblationProfile       `json:"embedding_ablation"`
	Composite                       confirmationCompositeProfile      `json:"composite"`
}

// confirmationExecutionProfilePayload mirrors Platform's checksummed profile
// payload. Checksum is transport metadata and is intentionally absent here.
type confirmationExecutionProfilePayload struct {
	SchemaVersion                   int                               `json:"schema_version"`
	Revision                        string                            `json:"revision"`
	BenchVersion                    int                               `json:"bench_version,omitempty"`
	LongMemProfileRevision          string                            `json:"longmem_profile_revision"`
	LongMemProfileChecksum          string                            `json:"longmem_profile_checksum"`
	LongMemDatasetRevision          string                            `json:"longmem_dataset_revision"`
	LongMemDatasetSHA256            string                            `json:"longmem_dataset_sha256"`
	LongMemSelectorRevision         string                            `json:"longmem_selector_revision"`
	LongMemSelectionSeed            uint64                            `json:"longmem_selection_seed"`
	LongMemCasesPerCapability       int                               `json:"longmem_cases_per_capability"`
	LongMemSeedBatchPairs           int                               `json:"longmem_seed_batch_pairs"`
	LongMemMinHistorySessions       int                               `json:"longmem_min_history_sessions,omitempty"`
	LongMemMinHistoryBytes          int                               `json:"longmem_min_history_bytes,omitempty"`
	LongMemProjectionKeySHA256      string                            `json:"longmem_projection_key_sha256"`
	ProviderLanes                   []confirmationProviderLaneProfile `json:"provider_lanes"`
	EmbeddingLane                   confirmationEmbeddingLaneProfile  `json:"embedding_lane"`
	AblationProfileRevision         string                            `json:"ablation_profile_revision"`
	AblationProfileChecksum         string                            `json:"ablation_profile_checksum"`
	AblationDatasetSHA256           string                            `json:"ablation_dataset_sha256"`
	AblationThresholdManifestSHA256 string                            `json:"ablation_threshold_manifest_sha256"`
	AblationSelectionKeySHA256      string                            `json:"ablation_selection_key_sha256"`
	AblationProjectionKeySHA256     string                            `json:"ablation_projection_key_sha256"`
	AblationCoordinatorPolicy       ablation.CoordinatorPolicy        `json:"ablation_coordinator_policy"`
	InferenceAblation               confirmationAblationProfile       `json:"inference_ablation"`
	EmbeddingAblation               confirmationAblationProfile       `json:"embedding_ablation"`
	Composite                       confirmationCompositeProfile      `json:"composite"`
}

func (p confirmationExecutionProfileWire) payload() confirmationExecutionProfilePayload {
	return confirmationExecutionProfilePayload{
		SchemaVersion: p.SchemaVersion, Revision: p.Revision, BenchVersion: p.BenchVersion,
		LongMemProfileRevision: p.LongMemProfileRevision, LongMemProfileChecksum: p.LongMemProfileChecksum,
		LongMemDatasetRevision: p.LongMemDatasetRevision, LongMemDatasetSHA256: p.LongMemDatasetSHA256,
		LongMemSelectorRevision: p.LongMemSelectorRevision, LongMemSelectionSeed: p.LongMemSelectionSeed,
		LongMemCasesPerCapability: p.LongMemCasesPerCapability, LongMemSeedBatchPairs: p.LongMemSeedBatchPairs,
		LongMemMinHistorySessions: p.LongMemMinHistorySessions, LongMemMinHistoryBytes: p.LongMemMinHistoryBytes,
		LongMemProjectionKeySHA256: p.LongMemProjectionKeySHA256,
		ProviderLanes:              append([]confirmationProviderLaneProfile(nil), p.ProviderLanes...),
		EmbeddingLane:              p.EmbeddingLane,
		AblationProfileRevision:    p.AblationProfileRevision, AblationProfileChecksum: p.AblationProfileChecksum,
		AblationDatasetSHA256:           p.AblationDatasetSHA256,
		AblationThresholdManifestSHA256: p.AblationThresholdManifestSHA256,
		AblationSelectionKeySHA256:      p.AblationSelectionKeySHA256,
		AblationProjectionKeySHA256:     p.AblationProjectionKeySHA256,
		AblationCoordinatorPolicy:       p.AblationCoordinatorPolicy,
		InferenceAblation:               p.InferenceAblation, EmbeddingAblation: p.EmbeddingAblation,
		Composite: p.Composite,
	}
}

// benchVersion resolves the confirmation contract version this profile runs
// under. A profile whose bench_version field is omitted (v9) defaults to the
// legacy confirmationBenchVersion so v9 canonical JSON and checksums are
// unchanged; a v12 profile carries 12 explicitly.
func (p confirmationExecutionProfileWire) benchVersion() int {
	if p.BenchVersion == 0 {
		return confirmationBenchVersion
	}
	return p.BenchVersion
}

func (p confirmationExecutionProfileWire) longMemProfile() longmemeval.Profile {
	providers := make([]longmemeval.ProviderPolicy, len(p.ProviderLanes))
	for index, lane := range p.ProviderLanes {
		providers[index] = longmemeval.ProviderPolicy{
			Lane: lane.Lane, Provider: lane.Provider, ProfileRevision: lane.ProfileRevision, Model: lane.Model,
			MaxRequests: lane.MaxRequests, MaxPromptTokens: lane.MaxPromptTokens,
			MaxCompletionTokens: lane.MaxCompletionTokens, MaxTotalTokens: lane.MaxTotalTokens,
			MaxCostUSDmicros: lane.MaxCostUSDmicros,
		}
	}
	return longmemeval.Profile{
		SchemaVersion: longmemeval.ProfileSchemaVersion, Revision: p.LongMemProfileRevision,
		BenchVersion: p.benchVersion(), DatasetRevision: p.LongMemDatasetRevision,
		DatasetSHA256: p.LongMemDatasetSHA256, SelectorRevision: p.LongMemSelectorRevision,
		SelectionSeed: p.LongMemSelectionSeed, CasesPerCapability: p.LongMemCasesPerCapability,
		MinHistorySessions: p.LongMemMinHistorySessions, MinHistoryBytes: p.LongMemMinHistoryBytes,
		Providers: providers,
	}
}

func (p confirmationExecutionProfileWire) ablationProfile() ablation.FrozenProfile {
	return ablation.FrozenProfile{
		ContractVersion: ablation.ProfileContractVersion, Revision: p.AblationProfileRevision,
		BenchVersion: p.benchVersion(), DatasetSHA256: p.AblationDatasetSHA256,
		ThresholdManifestSHA256: p.AblationThresholdManifestSHA256,
		SelectionKeySHA256:      p.AblationSelectionKeySHA256,
		ProjectionKeySHA256:     p.AblationProjectionKeySHA256,
		CoordinatorPolicy:       p.AblationCoordinatorPolicy,
		InferenceBudget:         p.InferenceAblation.Budget.ablationBudget(),
		EmbeddingBudget:         p.EmbeddingAblation.Budget.ablationBudget(),
		InferenceThreshold:      microsToScore(p.InferenceAblation.ThresholdMicros),
		EmbeddingThreshold:      microsToScore(p.EmbeddingAblation.ThresholdMicros),
	}
}

func (b confirmationAblationBudget) ablationBudget() ablation.Budget {
	return ablation.Budget{
		MaxChatRequests: b.MaxChatRequests, MaxChatInputBytes: b.MaxChatInputBytes,
		MaxEmbeddingRequests: b.MaxEmbeddingRequests, MaxEmbeddingInputs: b.MaxEmbeddingInputs,
		MaxEmbeddingInputBytes: b.MaxEmbeddingInputBytes,
	}
}

func microsToScore(value uint64) float64 { return float64(value) / 1_000_000 }

// confirmationBenchVersionSupported is the instrument allow-list: which frozen
// confirmation *profiles* this scorer can install (v9, and >= v12 up to the
// scorer's accepted set). The v9 shadow profile is an instrument that confirms
// every evidence-stack subject epoch.
func confirmationBenchVersionSupported(benchVersion int) bool {
	return ablation.ConfirmationBenchVersionSupported(benchVersion)
}

// confirmationSubjectEpochSupported is the bundle/job allow-list: which
// subject epochs the installed instrument may confirm. It is the accept-side
// floor of the evidence stack — every version from v9 up to the newest the
// scorer accepts (scoregates.SupportedBenchVersion) — and must be a superset of
// Python “supports_confirmation“ / “CONFIRMATION_BENCH_VERSIONS“ (the
// V9EvidenceBenchVersion Literal), which decides what Platform actually issues.
// Enumerating it (9, 10, 11, 12) here is what would have rejected the first v13
// bundle at running_confirmation the moment that Literal grew, exactly as using
// the instrument allow-list rejected live v11 jobs against the shipped v9
// profile in ~4s.
func confirmationSubjectEpochSupported(benchVersion int) bool {
	return benchVersion >= ablation.BenchVersionV9 && scoregates.SupportedBenchVersion(benchVersion)
}

type confirmationRuntimeIdentity struct {
	BundleID           string
	TicketID           string
	AgentID            string
	SlotID             string
	InferenceSessionID string
	ArtifactSHA256     string
	ProfileChecksum    string
	SettingsChecksum   string
	SettingsRevision   int
	RetestGeneration   int
	Deadline           time.Time
	Source             sandbox.Source
}

type confirmationRuntimeDerivationInput struct {
	Revision         string `json:"revision"`
	BundleID         string `json:"bundle_id"`
	AgentID          string `json:"agent_id"`
	ArtifactSHA256   string `json:"artifact_sha256"`
	ProfileChecksum  string `json:"profile_checksum"`
	SettingsChecksum string `json:"settings_checksum"`
	SettingsRevision int    `json:"settings_revision"`
	RetestGeneration int    `json:"retest_generation"`
}

func deriveConfirmationRuntimeMaterial(
	profile confirmationExecutionProfileWire,
	identity confirmationRuntimeIdentity,
) ([]byte, []byte, []byte, error) {
	if identity.ProfileChecksum != profile.Checksum ||
		!canonicalConfirmationSHA256(identity.ArtifactSHA256) ||
		!canonicalConfirmationSHA256(identity.ProfileChecksum) ||
		!canonicalConfirmationSHA256(identity.SettingsChecksum) ||
		identity.BundleID == "" || identity.TicketID == "" || identity.AgentID == "" ||
		identity.SettingsRevision < 1 || identity.RetestGeneration < 0 {
		return nil, nil, nil, errors.New("confirmation signed lease derivation input is invalid")
	}
	payload, err := json.Marshal(confirmationRuntimeDerivationInput{
		Revision: "confirmation-signed-lease-sha256-v1", BundleID: identity.BundleID,
		AgentID: identity.AgentID, ArtifactSHA256: identity.ArtifactSHA256,
		ProfileChecksum: identity.ProfileChecksum, SettingsChecksum: identity.SettingsChecksum,
		SettingsRevision: identity.SettingsRevision, RetestGeneration: identity.RetestGeneration,
	})
	if err != nil {
		return nil, nil, nil, errors.New("encode confirmation signed lease derivation input")
	}
	derive := func(domain string) []byte {
		digest := sha256.Sum256(append(append([]byte("ditto-confirmation-runtime-v1\x00"+domain+"\x00"), payload...), '\n'))
		return append([]byte(nil), digest[:]...)
	}
	return derive("longmem-projection"), derive("ablation-selection"), derive("ablation-projection"), nil
}

func zeroConfirmationBytes(value []byte) {
	for index := range value {
		value[index] = 0
	}
}

// confirmationRuntimeFactory is the only integration seam. Its production
// implementation must acquire Source.ScreenedImage* through LocalDocker. It
// must never build or fetch Source.TarballURL. The digest binds artifact
// provenance to the already screened image; the URL is absent for source-free
// validators.
type confirmationRuntimeFactory interface {
	ValidateInstallation(confirmationExecutionProfileWire) error
	Acquire(context.Context, confirmationRuntimeIdentity) (*confirmationRuntime, error)
}

// confirmationExecutionFailure carries only a reviewed, low-cardinality stage
// across the HTTP boundary. The wrapped cause remains available to local tests
// and cleanup logic, but must never be serialized or logged: provider URLs,
// response bodies, and capability material all live below this boundary.
type confirmationExecutionFailure struct {
	stage string
	cause error
}

func (failure *confirmationExecutionFailure) Error() string {
	return "confirmation execution failed at " + failure.stage
}

func (failure *confirmationExecutionFailure) Unwrap() error { return failure.cause }

func wrapConfirmationExecutionFailure(stage string, cause error) error {
	if cause == nil {
		return nil
	}
	var existing *confirmationExecutionFailure
	if errors.As(cause, &existing) {
		return cause
	}
	return &confirmationExecutionFailure{stage: stage, cause: cause}
}

func confirmationExecutionStage(err error) string {
	var failure *confirmationExecutionFailure
	if errors.As(err, &failure) && failure.stage != "" {
		return failure.stage
	}
	return "execution"
}

// confirmationDimensionFailure names the step of the dimension coordinator
// that failed. LongMemEval runs first and the two ablations second, inside the
// single executor stage "dimension_execution", so without this a failure after
// LongMemEval completes is indistinguishable from one inside it.
type confirmationDimensionFailure struct {
	step string
	err  error
}

func (failure *confirmationDimensionFailure) Error() string { return failure.err.Error() }

func (failure *confirmationDimensionFailure) Unwrap() error { return failure.err }

func dimensionFailure(step string, err error) error {
	if err == nil {
		return nil
	}
	return &confirmationDimensionFailure{step: step, err: err}
}

// confirmationDimensionSteps is every step dimensionFailure is called with.
// A source-parsing test holds this against the call sites.
var confirmationDimensionSteps = []string{
	"ablation_construct",
	"ablation_coordinate",
	"ablation_evaluate",
	"ablation_marshal",
	"ablation_responder",
	"ablation_upstream",
	"budget_unfundable",
	"deadline_missing",
	"longmem_digest",
	"longmem_execute",
	"longmem_marshal",
	"longmem_validate",
	"mode_inactive",
	"wire_digest",
}

const confirmationDimensionClassPrefix = "longmem_dim_"

func confirmationDimensionFailureClass(err error) (string, bool) {
	var failure *confirmationDimensionFailure
	if !errors.As(err, &failure) {
		return "", false
	}
	for _, step := range confirmationDimensionSteps {
		if step == failure.step {
			return confirmationDimensionClassPrefix + step, true
		}
	}
	return "", false
}

// confirmationExecutorStageClasses is the complete set of executor stages that
// may be reported as a bounded failure class, mapping each to its wire slug.
//
// Every value here is a literal already passed to
// wrapConfirmationExecutionFailure somewhere in this binary, so this is an
// allowlist of a closed vocabulary the code itself defines -- not an open
// channel. A stage missing from this map degrades to "unclassified" exactly as
// before rather than inventing a slug, which is what keeps the validator's
// shared CONFIRMATION_FAILURE_CLASS_VALUES authoritative: a reporter must never
// be handed a value Platform would reject at the moment it reports a failure.
//
// "tool_endpoint" is deliberately ABSENT: it is answered above as
// longmem_run_tool_endpoint, the more specific result (bind or advertise
// failed before /run), so an entry here would be unreachable and would offer
// a second slug for one stage.
//
// "execution" is deliberately included: it is confirmationExecutionStage's own
// fallback for an error carrying no stage at all, and distinguishing "failed
// somewhere unwrapped" from "sent no diagnostic" is the entire point here.
var confirmationExecutorStageClasses = map[string]string{
	"ablation_dataset":        "longmem_exec_ablation_dataset",
	"broker_session":          "longmem_exec_broker_session",
	"dimension_execution":     "longmem_exec_dimension_execution",
	"embedding_phase":         "longmem_exec_embedding_phase",
	"execution":               "longmem_exec_execution",
	"harness_health":          "longmem_exec_harness_health",
	"installation_validation": "longmem_exec_installation_validation",
	"longmem_dataset":         "longmem_exec_longmem_dataset",
	"provider_capabilities":   "longmem_exec_provider_capabilities",
	"provider_session":        "longmem_exec_provider_session",
	"runtime_acquire":         "longmem_exec_runtime_acquire",
	"runtime_close":           "longmem_exec_runtime_close",
	"runtime_material":        "longmem_exec_runtime_material",
	"runtime_validation":      "longmem_exec_runtime_validation",
	"sandbox_availability":    "longmem_exec_sandbox_availability",
	"sandbox_start":           "longmem_exec_sandbox_start",
	"sandbox_stop":            "longmem_exec_sandbox_stop",
	"screened_image":          "longmem_exec_screened_image",
	"source_validation":       "longmem_exec_source_validation",
}

func confirmationExecutionDiagnostic(err error) (string, int) {
	diagnostic, ok := longmemeval.FailureDiagnostic(err)
	if ok {
		return "longmem_" + diagnostic.Operation + "_" + diagnostic.Kind, diagnostic.StatusCode
	}
	stage := confirmationExecutionStage(err)
	// Bind/advertise failed before /run. This is infrastructure, not a scored
	// harness case, so it must not become HarnessCaseFailure or unclassified.
	if stage == "tool_endpoint" {
		return "longmem_run_tool_endpoint", 0
	}
	// Below the harness boundary, prefer the most specific point that named
	// itself: a failure inside LongMemEval's own executor, then the step of the
	// dimension coordinator that contains it, then the executor stage. Each is
	// strictly narrower than the next. Bundle 2ede5da4 is why this ordering
	// exists: the stage alone said dimension_execution -- one call wrapping
	// roughly sixty failure points, none of which logged its cause.
	if class, ok := longmemeval.ExecutionFailureClass(err); ok {
		return class, 0
	}
	if class, ok := confirmationDimensionFailureClass(err); ok {
		return class, 0
	}
	// Anything the harness allowlist does not recognize broke in the executor's
	// own scaffolding rather than at the harness boundary, and until now that
	// produced "unclassified" -- which the handler suppresses, so the one piece
	// of information still available (WHICH stage) never left the host. That is
	// not a hypothetical: every bundle in the 2026-10 generation failed this
	// way, and bundle 9d764326 reproduced it under the harness-class
	// passthrough with failure_class=dittobench and no status, proving by
	// elimination that no seed call, /run call, or case failure was involved.
	// The stage is what remains, it is already computed and already logged one
	// frame below, and it is drawn from a closed set -- so report it.
	//
	// Status stays 0: a stage failure has no HTTP status behind it, and 0 is
	// this contract's existing value for "the boundary broke before a status
	// existed". Inventing one would be worse than omitting it.
	if class, allowed := confirmationExecutorStageClasses[stage]; allowed {
		return class, 0
	}
	return "unclassified", 0
}

// confirmationRuntime contains no provider endpoints or credentials. Real
// Judge, ProviderMeter, CaseRunner, dataset, and artifact lifecycle adapters
// remain required injected bindings and are intentionally not implemented here.
type confirmationRuntime struct {
	LongMemSource         io.ReadSeekCloser
	LongMemHarness        longmemeval.Harness
	LongMemJudge          longmemeval.Judge
	LongMemMeter          longmemeval.ProviderMeter
	LongMemProjectionKey  []byte
	AblationPopulation    ablation.EligiblePopulation
	AblationCaseRunner    ablation.CaseRunner
	AblationSelectionKey  []byte
	AblationProjectionKey []byte
	Close                 func() error
}

func (runtime *confirmationRuntime) validate(profile confirmationExecutionProfileWire) error {
	if runtime == nil || nilInterface(runtime.LongMemSource) || nilInterface(runtime.LongMemHarness) ||
		nilInterface(runtime.LongMemJudge) || nilInterface(runtime.LongMemMeter) ||
		nilInterface(runtime.AblationCaseRunner) || runtime.Close == nil {
		return errors.New("confirmation runtime dependencies are incomplete")
	}
	if len(runtime.LongMemProjectionKey) < 32 || len(runtime.AblationSelectionKey) < 32 ||
		len(runtime.AblationProjectionKey) < 32 {
		return errors.New("confirmation runtime keys are incomplete")
	}
	if runtime.AblationPopulation.BenchVersion != profile.benchVersion() || !runtime.AblationPopulation.Confirmation {
		return errors.New("confirmation ablation population does not match the profile confirmation version")
	}
	return nil
}

func nilInterface(value any) bool {
	if value == nil {
		return true
	}
	reflected := reflect.ValueOf(value)
	return (reflected.Kind() == reflect.Pointer || reflected.Kind() == reflect.Interface ||
		reflected.Kind() == reflect.Map || reflected.Kind() == reflect.Slice || reflected.Kind() == reflect.Func) &&
		reflected.IsNil()
}

type confirmationCaseProgress struct {
	mu    sync.Mutex
	done  int
	total int
}

type trustedConfirmationExecutor struct {
	profile        confirmationExecutionProfileWire
	profileRaw     json.RawMessage
	runtimeFactory confirmationRuntimeFactory
	now            func() time.Time
	progress       confirmationCaseProgress
	coordinate     func(context.Context, confirmationExecutionRequest, confirmationExecutionProfileWire, *confirmationRuntime) (confirmationExecutionResult, error)
}

func newTrustedConfirmationExecutor(
	installation confirmationProfileInstallation,
	runtimeFactory confirmationRuntimeFactory,
) (*trustedConfirmationExecutor, error) {
	if nilInterface(runtimeFactory) {
		return nil, errors.New("confirmation runtime factory is required")
	}
	if !canonicalConfirmationSHA256(installation.LaunchManifestSHA256) {
		return nil, errors.New("confirmation profile lacks an exact launch approval")
	}
	profile, raw, err := decodeAndValidateConfirmationProfile(installation.ExecutionProfile)
	if err != nil {
		return nil, err
	}
	if err := runtimeFactory.ValidateInstallation(profile); err != nil {
		return nil, fmt.Errorf("confirmation runtime installation is not ready: %w", err)
	}
	executor := &trustedConfirmationExecutor{
		profile: profile, profileRaw: raw, runtimeFactory: runtimeFactory, now: time.Now,
	}
	executor.coordinate = func(
		ctx context.Context,
		request confirmationExecutionRequest,
		wire confirmationExecutionProfileWire,
		runtime *confirmationRuntime,
	) (confirmationExecutionResult, error) {
		return executeTrustedConfirmationDimensions(ctx, request, wire, runtime, executor.reportLongMemProgress)
	}
	return executor, nil
}

func (executor *trustedConfirmationExecutor) reportLongMemProgress(completed, total int) {
	if executor == nil {
		return
	}
	executor.progress.mu.Lock()
	defer executor.progress.mu.Unlock()
	executor.progress.done = completed
	executor.progress.total = total
}

func (executor *trustedConfirmationExecutor) SnapshotProgress() (completed, total int, ok bool) {
	if executor == nil {
		return 0, 0, false
	}
	executor.progress.mu.Lock()
	defer executor.progress.mu.Unlock()
	if executor.progress.total <= 0 {
		return 0, 0, false
	}
	return executor.progress.done, executor.progress.total, true
}

func (executor *trustedConfirmationExecutor) Readiness() confirmationReadiness {
	if executor == nil || nilInterface(executor.runtimeFactory) || executor.now == nil || executor.coordinate == nil ||
		executor.profile.Revision == "" || !canonicalConfirmationSHA256(executor.profile.Checksum) {
		return confirmationReadiness{Ready: false}
	}
	if err := executor.runtimeFactory.ValidateInstallation(executor.profile); err != nil {
		return confirmationReadiness{Ready: false}
	}
	return confirmationReadiness{
		Ready: true, ProfileRevision: executor.profile.Revision, ProfileChecksum: executor.profile.Checksum,
	}
}

func (executor *trustedConfirmationExecutor) Execute(
	ctx context.Context,
	request confirmationExecutionRequest,
) (confirmationExecutionResult, error) {
	if executor == nil || !executor.Readiness().Ready {
		return confirmationExecutionResult{}, errors.New("confirmation executor is not ready")
	}
	// Drop leftover counts from a prior bundle so a concurrent progress poll
	// cannot report another ticket's completed/total pair.
	executor.reportLongMemProgress(0, 0)
	if ctx == nil {
		return confirmationExecutionResult{}, errors.New("confirmation execution context is required")
	}
	if err := request.validate(executor.now(), executor.Readiness()); err != nil {
		return confirmationExecutionResult{}, err
	}
	requested, _, err := decodeAndValidateConfirmationProfile(request.ExecutionProfile)
	if err != nil {
		return confirmationExecutionResult{}, fmt.Errorf("confirmation request profile: %w", err)
	}
	if !reflect.DeepEqual(requested, executor.profile) || request.ProfileRevision != executor.profile.Revision ||
		request.ProfileChecksum != executor.profile.Checksum {
		return confirmationExecutionResult{}, errors.New("confirmation request does not match the installed launch profile")
	}
	deadline, ok := ctx.Deadline()
	if !ok || deadline.After(request.Deadline) || !deadline.After(executor.now()) {
		return confirmationExecutionResult{}, errors.New("confirmation execution context lacks the exact live ticket deadline")
	}
	if err := validateConfirmationAggregateCaps(executor.profile, request); err != nil {
		return confirmationExecutionResult{}, err
	}
	identity := confirmationRuntimeIdentity{
		BundleID: request.BundleID, TicketID: request.TicketID, AgentID: request.AgentID, SlotID: request.SlotID,
		InferenceSessionID: request.InferenceSessionID,
		ArtifactSHA256:     request.ArtifactSHA256, ProfileChecksum: request.ProfileChecksum,
		SettingsChecksum: request.SettingsChecksum, SettingsRevision: request.SettingsRevision,
		RetestGeneration: request.RetestGeneration, Deadline: request.Deadline,
		Source: sandbox.Source{
			TarballURL: request.ArtifactURL, TarballSHA256: request.ArtifactSHA256,
			ScreenedImageURL: request.ScreenedImageURL, ScreenedImageSHA256: request.ScreenedImageSHA256,
			ScreenedImageSize: request.ScreenedImageSizeBytes, ScreenedImageID: request.ScreenedImageID,
			ScreenedImageRef: request.ScreenedImageRef,
		},
	}
	runtime, err := executor.runtimeFactory.Acquire(ctx, identity)
	if err != nil {
		return confirmationExecutionResult{}, wrapConfirmationExecutionFailure("runtime_acquire", err)
	}
	if runtime == nil {
		return confirmationExecutionResult{}, wrapConfirmationExecutionFailure(
			"runtime_acquire", errors.New("confirmation runtime factory returned nil"),
		)
	}
	closed := false
	if runtime.Close != nil {
		defer func() {
			if !closed {
				_ = runtime.Close()
			}
		}()
	}
	if err := runtime.validate(executor.profile); err != nil {
		return confirmationExecutionResult{}, wrapConfirmationExecutionFailure("runtime_validation", err)
	}
	result, err := executor.coordinate(ctx, request, executor.profile, runtime)
	if err != nil {
		return confirmationExecutionResult{}, wrapConfirmationExecutionFailure("dimension_execution", err)
	}
	closeErr := runtime.Close()
	closed = true
	if closeErr != nil {
		return confirmationExecutionResult{}, wrapConfirmationExecutionFailure("runtime_close", closeErr)
	}
	return result, nil
}

func validateConfirmationAggregateCaps(profile confirmationExecutionProfileWire, request confirmationExecutionRequest) error {
	var requests, tokens uint64
	for _, lane := range profile.ProviderLanes {
		var ok bool
		requests, ok = checkedAdd(requests, lane.MaxRequests)
		if !ok {
			return errors.New("confirmation provider request caps overflow")
		}
		tokens, ok = checkedAdd(tokens, lane.MaxTotalTokens)
		if !ok {
			return errors.New("confirmation provider token caps overflow")
		}
	}
	var ok bool
	requests, ok = checkedAdd(requests, profile.EmbeddingLane.MaxRequests)
	if !ok {
		return errors.New("confirmation provider request caps overflow")
	}
	tokens, ok = checkedAdd(tokens, profile.EmbeddingLane.MaxInputTokens)
	if !ok {
		return errors.New("confirmation provider token caps overflow")
	}
	if requests > request.PerBundleRequestCap || tokens > request.PerBundleTokenCap {
		return errors.New("confirmation installed profile exceeds the ticket aggregate caps")
	}
	return nil
}

func executeTrustedConfirmationDimensions(
	ctx context.Context,
	request confirmationExecutionRequest,
	profile confirmationExecutionProfileWire,
	runtime *confirmationRuntime,
	onCase func(completed, total int),
) (confirmationExecutionResult, error) {
	mode, err := ablation.ParseMode(request.Mode)
	if err != nil || mode == ablation.ModeOff {
		return confirmationExecutionResult{}, dimensionFailure("mode_inactive", errors.New("confirmation ablation mode is not active"))
	}
	deadline, ok := ctx.Deadline()
	if !ok {
		return confirmationExecutionResult{}, dimensionFailure("deadline_missing", errors.New("confirmation execution deadline is missing"))
	}
	coordinatorBudget := time.Duration(profile.AblationCoordinatorPolicy.TotalTimeoutMilliseconds) * time.Millisecond
	longMemBudget := time.Until(deadline) - coordinatorBudget
	if longMemBudget <= 0 {
		return confirmationExecutionResult{}, dimensionFailure("budget_unfundable", errors.New("confirmation ticket cannot fund both frozen dimensions"))
	}
	longMemProfile := profile.longMemProfile()
	longMemResult, err := (longmemeval.Executor{
		Harness: runtime.LongMemHarness, Judge: runtime.LongMemJudge, Meter: runtime.LongMemMeter,
		Limits: longmemeval.ExecutionLimits{MaxElapsed: longMemBudget, SeedBatchPairs: profile.LongMemSeedBatchPairs},
		OnCase: onCase,
	}).Execute(ctx, runtime.LongMemSource, longMemProfile, request.ArtifactSHA256, runtime.LongMemProjectionKey)
	if err != nil {
		return confirmationExecutionResult{}, dimensionFailure("longmem_execute", fmt.Errorf("execute LongMemEval: %w", err))
	}
	if err := longMemResult.Validate(longMemProfile); err != nil {
		return confirmationExecutionResult{}, dimensionFailure("longmem_validate", fmt.Errorf("validate LongMemEval evidence: %w", err))
	}
	longMemDigest, err := longMemResult.Digest(longMemProfile)
	if err != nil {
		return confirmationExecutionResult{}, dimensionFailure("longmem_digest", fmt.Errorf("digest LongMemEval evidence: %w", err))
	}
	longMemRaw, err := marshalConfirmationDimension(longMemResult.Evidence, longMemDigest, longMemResult.Evidence.LatencyMS)
	if err != nil {
		return confirmationExecutionResult{}, dimensionFailure("longmem_marshal", err)
	}

	ablationProfile := profile.ablationProfile()
	coordinator, err := ablation.NewCoordinator(ablation.CoordinatorConfig{
		SampleSize:     profile.AblationCoordinatorPolicy.SampleSize,
		MaxAttempts:    profile.AblationCoordinatorPolicy.MaxAttempts,
		MaxRequests:    profile.AblationCoordinatorPolicy.MaxRequests,
		RequestTimeout: time.Duration(profile.AblationCoordinatorPolicy.RequestTimeoutMilliseconds) * time.Millisecond,
		TotalTimeout:   coordinatorBudget, ArtifactSHA256: request.ArtifactSHA256,
		SelectionKey: runtime.AblationSelectionKey, ProjectionKey: runtime.AblationProjectionKey,
		FrozenProfile: ablationProfile, ProfileSHA256: profile.AblationProfileChecksum,
	})
	if err != nil {
		return confirmationExecutionResult{}, dimensionFailure("ablation_construct", fmt.Errorf("construct ablation coordinator: %w", err))
	}
	inferenceResponder, err := ablation.NewResponder(ablation.InterventionInference, ablationProfile.InferenceBudget)
	if err != nil {
		return confirmationExecutionResult{}, dimensionFailure("ablation_responder", err)
	}
	embeddingResponder, err := ablation.NewResponder(ablation.InterventionEmbedding, ablationProfile.EmbeddingBudget)
	if err != nil {
		return confirmationExecutionResult{}, dimensionFailure("ablation_responder", err)
	}
	coordinatorStarted := time.Now()
	report, err := coordinator.Coordinate(
		ctx, runtime.AblationPopulation, runtime.AblationCaseRunner, inferenceResponder, embeddingResponder,
	)
	coordinatorLatency := elapsedMilliseconds(coordinatorStarted, time.Now())
	if err != nil {
		return confirmationExecutionResult{}, dimensionFailure("ablation_coordinate", fmt.Errorf("coordinate ablations: %w", err))
	}
	if err := requireZeroAblationUpstream(report); err != nil {
		return confirmationExecutionResult{}, dimensionFailure("ablation_upstream", err)
	}
	inference, err := evaluateConfirmationAblation(
		request.ArtifactSHA256, mode, ablation.InterventionInference, profile, ablationProfile, report,
	)
	if err != nil {
		return confirmationExecutionResult{}, dimensionFailure("ablation_evaluate", err)
	}
	embedding, err := evaluateConfirmationAblation(
		request.ArtifactSHA256, mode, ablation.InterventionEmbedding, profile, ablationProfile, report,
	)
	if err != nil {
		return confirmationExecutionResult{}, dimensionFailure("ablation_evaluate", err)
	}
	inferenceRaw, err := marshalConfirmationDimension(inference.Evidence, inference.SHA256, coordinatorLatency)
	if err != nil {
		return confirmationExecutionResult{}, dimensionFailure("ablation_marshal", err)
	}
	embeddingRaw, err := marshalConfirmationDimension(embedding.Evidence, embedding.SHA256, coordinatorLatency)
	if err != nil {
		return confirmationExecutionResult{}, dimensionFailure("ablation_marshal", err)
	}
	result := confirmationExecutionResult{
		LongMemEval: longMemRaw, InferenceAblation: inferenceRaw, EmbeddingAblation: embeddingRaw,
		AblationCoordinatorLatencyMS: coordinatorLatency,
	}
	wireDigest, err := confirmationWireSHA256(result)
	if err != nil {
		return confirmationExecutionResult{}, dimensionFailure("wire_digest", fmt.Errorf(
			"digest confirmation native wire: %w", err,
		))
	}
	result.EvidenceSHA256 = wireDigest
	if longMemResult.Diagnostics.HasDiagnostics() {
		// Attached after the digest on purpose: the digest covers exactly the
		// three dimensions and the coordinator latency, and this must stay a
		// side channel the Platform never verifies or scores.
		diagnostics := longMemResult.Diagnostics
		result.LongMemDiagnostics = &diagnostics
		if diagnostics.ReceivedFailures > 0 {
			log.Printf(
				"confirmation LongMemEval received harness failures: bundle_id=%s agent_id=%s slot_id=%s "+
					"received_failures=%d of %d kinds=%v reader_attempts=%d embedding_dispatches=%d",
				request.BundleID, request.AgentID, request.SlotID,
				diagnostics.ReceivedFailures, longMemResult.Evidence.Score.CaseCount,
				diagnostics.ReceivedFailureKinds, diagnostics.ReceivedFailureReaderAttempts,
				diagnostics.ReceivedFailureEmbeddingDispatches,
			)
		}
		if diagnostics.JudgeInjectionFlaggedCases > 0 {
			log.Printf(
				"confirmation LongMemEval judge injection pre-flagger: bundle_id=%s agent_id=%s slot_id=%s "+
					"flagged_cases=%d of %d signals=%v",
				request.BundleID, request.AgentID, request.SlotID,
				diagnostics.JudgeInjectionFlaggedCases, longMemResult.Evidence.Score.CaseCount,
				diagnostics.JudgeInjectionSignals,
			)
		}
	}
	return result, nil
}

func evaluateConfirmationAblation(
	artifactSHA256 string,
	mode ablation.Mode,
	intervention ablation.Intervention,
	profile confirmationExecutionProfileWire,
	frozen ablation.FrozenProfile,
	report ablation.CoordinationReport,
) (ablation.Evaluation, error) {
	population, populationErr := report.GatePopulation(intervention)
	if populationErr != nil && !errors.Is(populationErr, ablation.ErrUnavailablePopulation) {
		return ablation.Evaluation{}, fmt.Errorf("ablation %s population: %w", intervention, populationErr)
	}
	threshold := frozen.InferenceThreshold
	if intervention == ablation.InterventionEmbedding {
		threshold = frozen.EmbeddingThreshold
	}
	evaluation, err := ablation.Evaluate(ablation.EvaluateInput{
		BenchVersion: profile.benchVersion(), ArtifactSHA256: artifactSHA256,
		Intervention: intervention, Mode: mode, ProfileRevision: frozen.Revision,
		ThresholdManifestSHA256: frozen.ThresholdManifestSHA256, DatasetSHA256: frozen.DatasetSHA256,
		Threshold: threshold, Baseline: population.Baseline, Ablated: population.Ablated,
		FrozenProfile:         frozen,
		AblationProfileSHA256: profile.AblationProfileChecksum, Coordinator: report,
	})
	if err != nil {
		return ablation.Evaluation{}, fmt.Errorf("evaluate %s ablation: %w", intervention, err)
	}
	return evaluation, nil
}

func requireZeroAblationUpstream(report ablation.CoordinationReport) error {
	for _, lane := range []ablation.LaneReport{report.InferenceIntervention, report.EmbeddingIntervention} {
		usage := lane.SyntheticUsage
		if usage.UpstreamRequests != 0 || usage.UpstreamInputTokens != 0 || usage.UpstreamOutputTokens != 0 ||
			usage.UpstreamProviderCostMicroUSD != 0 {
			return errors.New("confirmation synthetic ablation telemetry contains upstream usage")
		}
	}
	return nil
}

type confirmationDimensionWire struct {
	GoEvidenceSHA256 string          `json:"go_evidence_sha256"`
	LatencyMS        uint64          `json:"latency_ms"`
	Evidence         json.RawMessage `json:"evidence"`
}

func marshalConfirmationDimension(evidence any, digest string, latencyMS uint64) (json.RawMessage, error) {
	if !canonicalConfirmationSHA256(digest) || latencyMS == 0 {
		return nil, errors.New("confirmation native dimension metadata is invalid")
	}
	evidenceRaw, err := json.Marshal(evidence)
	if err != nil {
		return nil, err
	}
	wrapper := confirmationDimensionWire{GoEvidenceSHA256: digest, LatencyMS: latencyMS, Evidence: evidenceRaw}
	raw, err := json.Marshal(wrapper)
	if err != nil {
		return nil, err
	}
	var checked confirmationDimensionWire
	if err := decodeStrictConfirmationJSON(raw, &checked); err != nil {
		return nil, err
	}
	if checked.GoEvidenceSHA256 != digest || checked.LatencyMS != latencyMS || !bytes.Equal(checked.Evidence, evidenceRaw) {
		return nil, errors.New("confirmation native dimension wrapper did not round trip exactly")
	}
	return raw, nil
}

func confirmationWireSHA256(result confirmationExecutionResult) (string, error) {
	if result.AblationCoordinatorLatencyMS == 0 {
		return "", errors.New("confirmation coordinator latency is missing")
	}
	dimensionTerms := func(name string, raw json.RawMessage) (string, error) {
		var wrapper confirmationDimensionWire
		if err := decodeStrictConfirmationJSON(raw, &wrapper); err != nil {
			return "", fmt.Errorf("decode %s native wrapper: %w", name, err)
		}
		if !canonicalConfirmationSHA256(wrapper.GoEvidenceSHA256) {
			return "", fmt.Errorf("%s native digest is invalid", name)
		}
		return fmt.Sprintf("%s:%d", wrapper.GoEvidenceSHA256, wrapper.LatencyMS), nil
	}
	longMem, err := dimensionTerms("longmemeval", result.LongMemEval)
	if err != nil {
		return "", err
	}
	inference, err := dimensionTerms("inference", result.InferenceAblation)
	if err != nil {
		return "", err
	}
	embedding, err := dimensionTerms("embedding", result.EmbeddingAblation)
	if err != nil {
		return "", err
	}
	payload := fmt.Sprintf(
		"validator-v9-confirmation-native-wire:v1:%d:%s:%s:%s",
		result.AblationCoordinatorLatencyMS,
		longMem,
		inference,
		embedding,
	)
	return digestBytes([]byte(payload)), nil
}

func decodeAndValidateConfirmationProfile(raw json.RawMessage) (confirmationExecutionProfileWire, json.RawMessage, error) {
	var profile confirmationExecutionProfileWire
	if err := decodeStrictConfirmationJSON(raw, &profile); err != nil {
		return profile, nil, fmt.Errorf("decode confirmation execution profile: %w", err)
	}
	if err := profile.validate(); err != nil {
		return profile, nil, err
	}
	canonical, err := json.Marshal(profile)
	if err != nil {
		return profile, nil, err
	}
	return profile, canonical, nil
}

func (p confirmationExecutionProfileWire) validate() error {
	if p.SchemaVersion != confirmationProfileSchemaVersion || !validRevision(p.Revision) ||
		!canonicalConfirmationSHA256(p.Checksum) {
		return errors.New("confirmation profile identity is invalid")
	}
	if !confirmationBenchVersionSupported(p.benchVersion()) {
		return errors.New("confirmation profile bench version is unsupported")
	}
	if len(p.ProviderLanes) != 2 || !sort.SliceIsSorted(p.ProviderLanes, func(i, j int) bool {
		return p.ProviderLanes[i].Lane < p.ProviderLanes[j].Lane
	}) {
		return errors.New("confirmation profile must contain exactly two canonical provider lanes")
	}
	if p.ProviderLanes[0].Lane != longmemeval.JudgeLane || p.ProviderLanes[1].Lane != longmemeval.ReaderLane {
		return errors.New("confirmation profile must contain exactly the reader and judge provider lanes")
	}
	longMem := p.longMemProfile()
	longMemChecksum, err := longMem.Checksum()
	if err != nil || longMemChecksum != p.LongMemProfileChecksum {
		return errors.New("confirmation LongMem profile checksum mismatch")
	}
	if !longmemeval.IsOfficialCleanedDataset(longMem) {
		return errors.New("confirmation LongMem profile is not the pinned official cleaned dataset")
	}
	if p.LongMemSeedBatchPairs <= 0 {
		return errors.New("confirmation LongMem seed batch size must be positive")
	}
	if !canonicalConfirmationSHA256(p.LongMemProjectionKeySHA256) ||
		!canonicalConfirmationSHA256(p.AblationSelectionKeySHA256) ||
		!canonicalConfirmationSHA256(p.AblationProjectionKeySHA256) {
		return errors.New("confirmation runtime derivation salts are invalid")
	}
	if p.InferenceAblation.Intervention != string(ablation.InterventionInference) ||
		p.EmbeddingAblation.Intervention != string(ablation.InterventionEmbedding) ||
		p.InferenceAblation.ContractVersion != ablation.ProfileContractVersion ||
		p.EmbeddingAblation.ContractVersion != ablation.ProfileContractVersion {
		return errors.New("confirmation ablation lane contracts are invalid")
	}
	ablationChecksum, err := ablation.FrozenProfileSHA256(p.ablationProfile())
	if err != nil || ablationChecksum != p.AblationProfileChecksum {
		return errors.New("confirmation ablation profile checksum mismatch")
	}
	if err := p.Composite.validate(); err != nil {
		return err
	}
	payloadRaw, err := json.Marshal(p.payload())
	if err != nil || digestBytes(payloadRaw) != p.Checksum {
		return errors.New("confirmation outer profile checksum mismatch")
	}
	return nil
}

func (p confirmationCompositeProfile) validate() error {
	if p.SchemaVersion != confirmationProfileSchemaVersion || !validRevision(p.Revision) ||
		!validRevision(p.FormulaRevision) || p.BaseWeightBPS == 0 || p.LongMemWeightBPS == 0 ||
		p.BaseWeightBPS > math.MaxUint64-p.LongMemWeightBPS || p.BaseWeightBPS+p.LongMemWeightBPS != 10_000 ||
		!canonicalConfirmationSHA256(p.Checksum) {
		return errors.New("confirmation composite profile is invalid")
	}
	withoutChecksum := struct {
		SchemaVersion    int    `json:"schema_version"`
		Revision         string `json:"revision"`
		FormulaRevision  string `json:"formula_revision"`
		BaseWeightBPS    uint64 `json:"base_weight_bps"`
		LongMemWeightBPS uint64 `json:"longmem_weight_bps"`
	}{p.SchemaVersion, p.Revision, p.FormulaRevision, p.BaseWeightBPS, p.LongMemWeightBPS}
	raw, err := json.Marshal(withoutChecksum)
	if err != nil || digestBytes(raw) != p.Checksum {
		return errors.New("confirmation composite profile checksum mismatch")
	}
	return nil
}

func validRevision(value string) bool {
	return value != "" && len(value) <= 128 && strings.TrimSpace(value) == value
}

func checkedAdd(left, right uint64) (uint64, bool) {
	if math.MaxUint64-left < right {
		return 0, false
	}
	return left + right, true
}

func elapsedMilliseconds(start, end time.Time) uint64 {
	if !end.After(start) {
		return 1
	}
	milliseconds := end.Sub(start).Milliseconds()
	if milliseconds < 1 {
		return 1
	}
	return uint64(milliseconds)
}

func digestBytes(raw []byte) string {
	digest := sha256.Sum256(raw)
	return hex.EncodeToString(digest[:])
}

func decodeStrictConfirmationJSON(raw []byte, destination any) error {
	if len(raw) == 0 || len(raw) > confirmationBodyLimit {
		return errors.New("confirmation JSON is outside the size bound")
	}
	if err := rejectDuplicateConfirmationJSONFields(raw); err != nil {
		return err
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(destination); err != nil {
		return err
	}
	if err := decoder.Decode(&struct{}{}); err != io.EOF {
		return errors.New("confirmation JSON contains trailing content")
	}
	return nil
}

func rejectDuplicateConfirmationJSONFields(raw []byte) error {
	decoder := json.NewDecoder(bytes.NewReader(raw))
	if err := scanConfirmationJSONValue(decoder); err != nil {
		return err
	}
	if _, err := decoder.Token(); err != io.EOF {
		return errors.New("confirmation JSON contains trailing content")
	}
	return nil
}

func scanConfirmationJSONValue(decoder *json.Decoder) error {
	token, err := decoder.Token()
	if err != nil {
		return err
	}
	delimiter, ok := token.(json.Delim)
	if !ok {
		return nil
	}
	switch delimiter {
	case '{':
		seen := make(map[string]struct{})
		for decoder.More() {
			keyToken, err := decoder.Token()
			if err != nil {
				return err
			}
			key, ok := keyToken.(string)
			if !ok {
				return errors.New("confirmation JSON object key is not a string")
			}
			if _, exists := seen[key]; exists {
				return fmt.Errorf("confirmation JSON contains duplicate field %q", key)
			}
			seen[key] = struct{}{}
			if err := scanConfirmationJSONValue(decoder); err != nil {
				return err
			}
		}
		_, err = decoder.Token()
		return err
	case '[':
		for decoder.More() {
			if err := scanConfirmationJSONValue(decoder); err != nil {
				return err
			}
		}
		_, err = decoder.Token()
		return err
	default:
		return errors.New("confirmation JSON begins with an invalid delimiter")
	}
}
