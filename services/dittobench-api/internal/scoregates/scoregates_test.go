package scoregates

import (
	"errors"
	"math"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func validModelInput() ModelUseInput {
	return ModelUseInput{
		AdministeredCases:        12,
		EligibleCases:            10,
		SuccessfulInferenceCases: 9,
		ObservedRequests:         13,
		SuccessfulRequests:       11,
		PromptTokens:             1_100,
		CompletionTokens:         220,
		Excluded: ExclusionCounts{
			Preflight:   1,
			Undelivered: 1,
		},
		TelemetryComplete:       true,
		CaseAttributionComplete: true,
	}
}

func validToolInput() AuthoritativeToolInput {
	return AuthoritativeToolInput{
		ExpectedExecutions: 10,
		MatchedExecutions:  9,
		TelemetryComplete:  true,
	}
}

func validThresholds() Thresholds {
	return Thresholds{
		Profile: ThresholdProfile{
			ID:             "v9-honest-v8-calibration-2026-08-08",
			ManifestSHA256: "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
		},
		ModelUseCoverageBPS:          9_000,
		AuthoritativeToolCoverageBPS: 9_000,
	}
}

func mustEvidence(t *testing.T) Evidence {
	t.Helper()
	e, err := Build(BenchVersionV9, validModelInput(), validToolInput(), validThresholds(), RolloutEnforce)
	if err != nil {
		t.Fatalf("Build() error = %v", err)
	}
	return e
}

func TestAggregateRequestsCannotMasqueradeAsDistinctCaseCoverage(t *testing.T) {
	in := validModelInput()
	in.CaseAttributionComplete = false
	in.SuccessfulInferenceCases = 0
	in.EligibleCases = 10
	in.ObservedRequests = 10_000
	in.SuccessfulRequests = 9_999
	in.PromptTokens = 1_000_000

	e, err := Build(BenchVersionV9, in, validToolInput(), validThresholds(), RolloutShadow)
	if err != nil {
		t.Fatalf("Build() error = %v", err)
	}
	if e.ModelUse.RequestCoverageBPS != BasisPointScale {
		t.Fatalf("request coverage = %d, want diagnostic 10000", e.ModelUse.RequestCoverageBPS)
	}
	if e.ModelUse.CoverageBPS != 0 || e.ModelUse.Result != ResultInsufficientEvidence || e.ModelUse.FactorBPS != 0 {
		t.Fatalf("aggregate requests satisfied semantic gate: %+v", e.ModelUse)
	}
	if factor, err := e.CombinedFactorBPS(); err != nil || factor != 0 {
		t.Fatalf("CombinedFactorBPS() = %d, %v; want 0, nil", factor, err)
	}
}

func TestUnattributedAggregateCannotClaimSuccessfulCases(t *testing.T) {
	in := validModelInput()
	in.CaseAttributionComplete = false
	_, err := Build(BenchVersionV9, in, validToolInput(), validThresholds(), RolloutShadow)
	if !errors.Is(err, ErrInvalidEvidence) || !strings.Contains(err.Error(), "distinct-case attribution") {
		t.Fatalf("Build() error = %v, want distinct-case attribution rejection", err)
	}
}

func TestZeroInferenceIsCompletedEvidenceWithZeroFactor(t *testing.T) {
	in := validModelInput()
	in.SuccessfulInferenceCases = 0
	in.ObservedRequests = 0
	in.SuccessfulRequests = 0
	in.PromptTokens = 0
	in.CompletionTokens = 0

	e, err := Build(BenchVersionV9, in, validToolInput(), validThresholds(), RolloutEnforce)
	if err != nil {
		t.Fatalf("Build() error = %v", err)
	}
	if e.ModelUse.Result != ResultZeroInference {
		t.Fatalf("Result = %s, want %s", e.ModelUse.Result, ResultZeroInference)
	}
	if e.ModelUse.FactorBPS != 0 {
		t.Fatalf("FactorBPS = %d, want 0", e.ModelUse.FactorBPS)
	}
	if e.ModelUse.MissingInferenceCases != e.ModelUse.EligibleCases {
		t.Fatalf("missing = %d, eligible = %d", e.ModelUse.MissingInferenceCases, e.ModelUse.EligibleCases)
	}
	if err := e.Validate(); err != nil {
		t.Fatalf("zero-inference evidence must remain valid and signable: %v", err)
	}
	if factor, err := e.CombinedFactorBPS(); err != nil || factor != 0 {
		t.Fatalf("CombinedFactorBPS() = %d, %v; want 0, nil", factor, err)
	}
	score, err := ApplyForVersion(BenchVersionV9, Score{Composite: 0.75, CompositeStderr: 0.1}, &e)
	if err != nil {
		t.Fatalf("ApplyForVersion() error = %v", err)
	}
	if score != (Score{}) {
		t.Fatalf("zero-inference score = %+v, want zero score", score)
	}
}

func TestNoEligibleModelCasesIsNotApplicable(t *testing.T) {
	in := ModelUseInput{
		AdministeredCases: 4,
		Excluded: ExclusionCounts{
			Preflight:      1,
			Ablation:       1,
			Undelivered:    1,
			ValidatorFault: 1,
		},
		TelemetryComplete: true,
	}

	e, err := Build(BenchVersionV9, in, validToolInput(), validThresholds(), RolloutEnforce)
	if err != nil {
		t.Fatalf("Build() error = %v", err)
	}
	if e.ModelUse.Result != ResultNotApplicable {
		t.Fatalf("Result = %s, want %s", e.ModelUse.Result, ResultNotApplicable)
	}
	if e.ModelUse.CoverageBPS != BasisPointScale || e.ModelUse.FactorBPS != BasisPointScale {
		t.Fatalf("coverage/factor = %d/%d, want neutral", e.ModelUse.CoverageBPS, e.ModelUse.FactorBPS)
	}
}

func TestRejectsInvalidModelInputs(t *testing.T) {
	tests := []struct {
		name   string
		mutate func(*ModelUseInput)
		is     error
		text   string
	}{
		{name: "telemetry incomplete", mutate: func(in *ModelUseInput) { in.TelemetryComplete = false }, is: ErrTelemetryUnavailable, text: "model-use"},
		{name: "negative administered", mutate: func(in *ModelUseInput) { in.AdministeredCases = -1 }, is: ErrInvalidEvidence, text: "administered_cases"},
		{name: "administered too large", mutate: func(in *ModelUseInput) { in.AdministeredCases = MaxCaseCount + 1 }, is: ErrInvalidEvidence, text: "administered_cases"},
		{name: "negative eligible", mutate: func(in *ModelUseInput) { in.EligibleCases = -1 }, is: ErrInvalidEvidence, text: "eligible_cases"},
		{name: "eligible too large", mutate: func(in *ModelUseInput) { in.EligibleCases = MaxCaseCount + 1 }, is: ErrInvalidEvidence, text: "eligible_cases"},
		{name: "negative successful cases", mutate: func(in *ModelUseInput) { in.SuccessfulInferenceCases = -1 }, is: ErrInvalidEvidence, text: "successful_inference_cases"},
		{name: "successful cases too large", mutate: func(in *ModelUseInput) { in.SuccessfulInferenceCases = MaxCaseCount + 1 }, is: ErrInvalidEvidence, text: "successful_inference_cases"},
		{name: "negative preflight", mutate: func(in *ModelUseInput) { in.Excluded.Preflight = -1 }, is: ErrInvalidEvidence, text: "excluded.preflight"},
		{name: "negative ablation", mutate: func(in *ModelUseInput) { in.Excluded.Ablation = -1 }, is: ErrInvalidEvidence, text: "excluded.ablation"},
		{name: "negative undelivered", mutate: func(in *ModelUseInput) { in.Excluded.Undelivered = -1 }, is: ErrInvalidEvidence, text: "excluded.undelivered"},
		{name: "negative validator fault", mutate: func(in *ModelUseInput) { in.Excluded.ValidatorFault = -1 }, is: ErrInvalidEvidence, text: "excluded.validator_fault"},
		{name: "partition short", mutate: func(in *ModelUseInput) { in.AdministeredCases++ }, is: ErrInvalidEvidence, text: "partition"},
		{name: "partition long", mutate: func(in *ModelUseInput) { in.AdministeredCases-- }, is: ErrInvalidEvidence, text: "partition"},
		{name: "success exceeds eligible", mutate: func(in *ModelUseInput) { in.SuccessfulInferenceCases = in.EligibleCases + 1 }, is: ErrInvalidEvidence, text: "eligible_cases"},
		{name: "success cases exceeds requests", mutate: func(in *ModelUseInput) { in.SuccessfulRequests = 8 }, is: ErrInvalidEvidence, text: "successful_requests"},
		{name: "success requests exceeds observed", mutate: func(in *ModelUseInput) { in.SuccessfulRequests = 14 }, is: ErrInvalidEvidence, text: "observed_requests"},
		{name: "observed requests too large", mutate: func(in *ModelUseInput) { in.ObservedRequests = MaxUsageCount + 1 }, is: ErrInvalidEvidence, text: "observed_requests"},
		{name: "successful requests too large", mutate: func(in *ModelUseInput) { in.SuccessfulRequests = MaxUsageCount + 1 }, is: ErrInvalidEvidence, text: "successful_requests"},
		{name: "prompt tokens too large", mutate: func(in *ModelUseInput) { in.PromptTokens = MaxUsageCount + 1 }, is: ErrInvalidEvidence, text: "prompt_tokens"},
		{name: "completion tokens too large", mutate: func(in *ModelUseInput) { in.CompletionTokens = MaxUsageCount + 1 }, is: ErrInvalidEvidence, text: "completion_tokens"},
		{name: "successful request without prompt tokens", mutate: func(in *ModelUseInput) { in.PromptTokens = 0 }, is: ErrInvalidEvidence, text: "prompt token"},
		{name: "tokens without successful request", mutate: func(in *ModelUseInput) { in.SuccessfulInferenceCases = 0; in.SuccessfulRequests = 0 }, is: ErrInvalidEvidence, text: "tokens require"},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			in := validModelInput()
			tt.mutate(&in)
			_, err := Build(BenchVersionV9, in, validToolInput(), validThresholds(), RolloutEnforce)
			if !errors.Is(err, tt.is) {
				t.Fatalf("Build() error = %v, want errors.Is(%v)", err, tt.is)
			}
			if !strings.Contains(err.Error(), tt.text) {
				t.Fatalf("Build() error = %q, want substring %q", err, tt.text)
			}
		})
	}
}

func TestRejectsInvalidThresholds(t *testing.T) {
	tests := []struct {
		name   string
		mutate func(*Thresholds)
		text   string
	}{
		{name: "zero model", mutate: func(v *Thresholds) { v.ModelUseCoverageBPS = 0 }, text: "model-use"},
		{name: "negative model", mutate: func(v *Thresholds) { v.ModelUseCoverageBPS = -1 }, text: "model-use"},
		{name: "model above scale", mutate: func(v *Thresholds) { v.ModelUseCoverageBPS = BasisPointScale + 1 }, text: "model-use"},
		{name: "zero tool", mutate: func(v *Thresholds) { v.AuthoritativeToolCoverageBPS = 0 }, text: "authoritative-tool"},
		{name: "negative tool", mutate: func(v *Thresholds) { v.AuthoritativeToolCoverageBPS = -1 }, text: "authoritative-tool"},
		{name: "tool above scale", mutate: func(v *Thresholds) { v.AuthoritativeToolCoverageBPS = BasisPointScale + 1 }, text: "authoritative-tool"},
		{name: "missing profile id", mutate: func(v *Thresholds) { v.Profile.ID = "" }, text: "profile id"},
		{name: "profile id newline", mutate: func(v *Thresholds) { v.Profile.ID = "v9\nforged" }, text: "profile id"},
		{name: "profile id uppercase", mutate: func(v *Thresholds) { v.Profile.ID = "V9-profile" }, text: "profile id"},
		{name: "profile id too long", mutate: func(v *Thresholds) { v.Profile.ID = strings.Repeat("a", 129) }, text: "profile id"},
		{name: "missing manifest digest", mutate: func(v *Thresholds) { v.Profile.ManifestSHA256 = "" }, text: "manifest_sha256"},
		{name: "short manifest digest", mutate: func(v *Thresholds) { v.Profile.ManifestSHA256 = strings.Repeat("a", 63) }, text: "manifest_sha256"},
		{name: "long manifest digest", mutate: func(v *Thresholds) { v.Profile.ManifestSHA256 = strings.Repeat("a", 65) }, text: "manifest_sha256"},
		{name: "non-hex manifest digest", mutate: func(v *Thresholds) { v.Profile.ManifestSHA256 = strings.Repeat("g", 64) }, text: "manifest_sha256"},
		{name: "uppercase manifest digest", mutate: func(v *Thresholds) { v.Profile.ManifestSHA256 = strings.Repeat("A", 64) }, text: "manifest_sha256"},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			thresholds := validThresholds()
			tt.mutate(&thresholds)
			_, err := Build(BenchVersionV9, validModelInput(), validToolInput(), thresholds, RolloutEnforce)
			if !errors.Is(err, ErrInvalidEvidence) {
				t.Fatalf("Build() error = %v, want ErrInvalidEvidence", err)
			}
			if !strings.Contains(err.Error(), tt.text) {
				t.Fatalf("Build() error = %q, want substring %q", err, tt.text)
			}
		})
	}
}

func TestRejectsInvalidRolloutMode(t *testing.T) {
	for _, mode := range []RolloutMode{"", "off", "ENFORCE", "shadow\nforged"} {
		t.Run(string(mode), func(t *testing.T) {
			_, err := Build(BenchVersionV9, validModelInput(), validToolInput(), validThresholds(), mode)
			if !errors.Is(err, ErrInvalidEvidence) {
				t.Fatalf("Build() error = %v, want ErrInvalidEvidence", err)
			}
			if !strings.Contains(err.Error(), "rollout mode") {
				t.Fatalf("Build() error = %q, want rollout mode", err)
			}
		})
	}
}

func TestAuthoritativeToolGate(t *testing.T) {
	tests := []struct {
		name      string
		input     AuthoritativeToolInput
		threshold int
		coverage  int
		result    Result
		factor    int
		missing   int
		observed  int
	}{
		{name: "exact", input: AuthoritativeToolInput{10, 10, 0, true}, threshold: 10_000, coverage: 10_000, result: ResultPassed, factor: 10_000, observed: 10},
		{name: "threshold inclusive", input: AuthoritativeToolInput{10, 9, 0, true}, threshold: 9_000, coverage: 9_000, result: ResultPassed, factor: 10_000, missing: 1, observed: 9},
		{name: "below threshold", input: AuthoritativeToolInput{10, 8, 0, true}, threshold: 9_000, coverage: 8_000, result: ResultBelowThreshold, factor: 0, missing: 2, observed: 8},
		{name: "unexpected is diagnostic with full matches", input: AuthoritativeToolInput{10, 10, 1, true}, threshold: 9_000, coverage: 10_000, result: ResultPassed, factor: 10_000, observed: 11},
		{name: "unexpected with no denominator", input: AuthoritativeToolInput{0, 0, 1, true}, threshold: 9_000, coverage: 10_000, result: ResultNotApplicable, factor: 10_000, observed: 1},
		{name: "nothing expected or observed", input: AuthoritativeToolInput{0, 0, 0, true}, threshold: 9_000, coverage: 10_000, result: ResultNotApplicable, factor: 10_000, observed: 0},
		{name: "one of three floors", input: AuthoritativeToolInput{3, 1, 0, true}, threshold: 3_333, coverage: 3_333, result: ResultPassed, factor: 10_000, missing: 2, observed: 1},
		{name: "one of three misses rounded up threshold", input: AuthoritativeToolInput{3, 1, 0, true}, threshold: 3_334, coverage: 3_333, result: ResultBelowThreshold, factor: 0, missing: 2, observed: 1},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			thresholds := validThresholds()
			thresholds.AuthoritativeToolCoverageBPS = tt.threshold
			e, err := Build(BenchVersionV9, validModelInput(), tt.input, thresholds, RolloutEnforce)
			if err != nil {
				t.Fatalf("Build() error = %v", err)
			}
			got := e.AuthoritativeTool
			if got.CoverageBPS != tt.coverage || got.Result != tt.result || got.FactorBPS != tt.factor {
				t.Fatalf("coverage/result/factor = %d/%s/%d, want %d/%s/%d", got.CoverageBPS, got.Result, got.FactorBPS, tt.coverage, tt.result, tt.factor)
			}
			if got.MissingExecutions != tt.missing || got.ObservedExecutions != tt.observed {
				t.Fatalf("missing/observed = %d/%d, want %d/%d", got.MissingExecutions, got.ObservedExecutions, tt.missing, tt.observed)
			}
		})
	}
}

func TestRejectsInvalidToolInputs(t *testing.T) {
	tests := []struct {
		name   string
		mutate func(*AuthoritativeToolInput)
		is     error
		text   string
	}{
		{name: "telemetry incomplete", mutate: func(in *AuthoritativeToolInput) { in.TelemetryComplete = false }, is: ErrTelemetryUnavailable, text: "authoritative-tool"},
		{name: "negative expected", mutate: func(in *AuthoritativeToolInput) { in.ExpectedExecutions = -1 }, is: ErrInvalidEvidence, text: "expected_executions"},
		{name: "expected too large", mutate: func(in *AuthoritativeToolInput) { in.ExpectedExecutions = MaxCaseCount + 1 }, is: ErrInvalidEvidence, text: "expected_executions"},
		{name: "negative matched", mutate: func(in *AuthoritativeToolInput) { in.MatchedExecutions = -1 }, is: ErrInvalidEvidence, text: "matched_executions"},
		{name: "matched too large", mutate: func(in *AuthoritativeToolInput) { in.MatchedExecutions = MaxCaseCount + 1 }, is: ErrInvalidEvidence, text: "matched_executions"},
		{name: "negative unexpected", mutate: func(in *AuthoritativeToolInput) { in.UnexpectedExecutions = -1 }, is: ErrInvalidEvidence, text: "unexpected_executions"},
		{name: "unexpected too large", mutate: func(in *AuthoritativeToolInput) { in.UnexpectedExecutions = MaxCaseCount + 1 }, is: ErrInvalidEvidence, text: "unexpected_executions"},
		{name: "matched exceeds expected", mutate: func(in *AuthoritativeToolInput) { in.MatchedExecutions = in.ExpectedExecutions + 1 }, is: ErrInvalidEvidence, text: "exceeds"},
		{name: "derived observed too large", mutate: func(in *AuthoritativeToolInput) {
			in.ExpectedExecutions = MaxCaseCount
			in.MatchedExecutions = MaxCaseCount
			in.UnexpectedExecutions = 1
		}, is: ErrInvalidEvidence, text: "observed executions"},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			in := validToolInput()
			tt.mutate(&in)
			_, err := Build(BenchVersionV9, validModelInput(), in, validThresholds(), RolloutEnforce)
			if !errors.Is(err, tt.is) {
				t.Fatalf("Build() error = %v, want errors.Is(%v)", err, tt.is)
			}
			if !strings.Contains(err.Error(), tt.text) {
				t.Fatalf("Build() error = %q, want substring %q", err, tt.text)
			}
		})
	}
}

func TestInvalidTrustedEvidencePropagatesThroughEveryConsumer(t *testing.T) {
	e := mustEvidence(t)
	e.ModelUse.AdministeredCases++ // breaks the eligible-plus-exclusions partition

	if err := e.Validate(); !errors.Is(err, ErrInvalidEvidence) {
		t.Fatalf("Validate() error = %v, want ErrInvalidEvidence", err)
	}
	if _, err := e.CombinedFactorBPS(); !errors.Is(err, ErrInvalidEvidence) {
		t.Fatalf("CombinedFactorBPS() error = %v, want ErrInvalidEvidence", err)
	}
	if _, err := ApplyForVersion(BenchVersionV9, Score{Composite: 0.5}, &e); !errors.Is(err, ErrInvalidEvidence) {
		t.Fatalf("ApplyForVersion() error = %v, want ErrInvalidEvidence", err)
	}
}

func TestValidateRejectsUnsupportedEvidenceVersions(t *testing.T) {
	tests := []struct {
		name   string
		mutate func(*Evidence)
	}{
		{name: "zero schema", mutate: func(e *Evidence) { e.SchemaVersion = 0 }},
		{name: "future schema", mutate: func(e *Evidence) { e.SchemaVersion++ }},
		{name: "v8", mutate: func(e *Evidence) { e.BenchVersion = 8 }},
		{name: "future bench", mutate: func(e *Evidence) { e.BenchVersion = protocol.NewestGeneratableBenchVersion() + 1 }},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			e := mustEvidence(t)
			tt.mutate(&e)
			if err := e.Validate(); !errors.Is(err, ErrUnsupportedVersion) {
				t.Fatalf("Validate() error = %v, want ErrUnsupportedVersion", err)
			}
		})
	}
}

func TestDigestAndSignatureInputGolden(t *testing.T) {
	e := mustEvidence(t)
	digest, err := e.DigestHex()
	if err != nil {
		t.Fatalf("DigestHex() error = %v", err)
	}
	const wantDigest = "1247129dd087bb44443b040ad392bc13bc03b330701935a4885d1c11c36fadcb"
	if digest != wantDigest {
		t.Fatalf("DigestHex() = %q, want %q", digest, wantDigest)
	}
	signatureInput, err := e.SignatureInput()
	if err != nil {
		t.Fatalf("SignatureInput() error = %v", err)
	}
	if want := "score-gates-v1:" + wantDigest; signatureInput != want {
		t.Fatalf("SignatureInput() = %q, want %q", signatureInput, want)
	}
}

func TestCanonicalMethodsRejectTamperedEvidence(t *testing.T) {
	e := mustEvidence(t)
	e.ModelUse.FactorBPS = 0

	if _, err := e.CanonicalBytes(); !errors.Is(err, ErrInvalidEvidence) {
		t.Fatalf("CanonicalBytes() error = %v, want ErrInvalidEvidence", err)
	}
	if _, err := e.Digest(); !errors.Is(err, ErrInvalidEvidence) {
		t.Fatalf("Digest() error = %v, want ErrInvalidEvidence", err)
	}
	if _, err := e.DigestHex(); !errors.Is(err, ErrInvalidEvidence) {
		t.Fatalf("DigestHex() error = %v, want ErrInvalidEvidence", err)
	}
	if _, err := e.SignatureInput(); !errors.Is(err, ErrInvalidEvidence) {
		t.Fatalf("SignatureInput() error = %v, want ErrInvalidEvidence", err)
	}
}

func TestApplyForVersionPreservesPreV9ScoreExactly(t *testing.T) {
	score := Score{
		Composite:       math.Float64frombits(0x3fe0123456789abc),
		CompositeStderr: math.Float64frombits(0x3fa0123456789abc),
	}

	for _, version := range []int{0, 1, 7, 8} {
		t.Run(string(rune('A'+version)), func(t *testing.T) {
			got, err := ApplyForVersion(version, score, nil)
			if err != nil {
				t.Fatalf("ApplyForVersion(%d) error = %v", version, err)
			}
			if math.Float64bits(got.Composite) != math.Float64bits(score.Composite) {
				t.Fatalf("composite bits changed: got %x want %x", math.Float64bits(got.Composite), math.Float64bits(score.Composite))
			}
			if math.Float64bits(got.CompositeStderr) != math.Float64bits(score.CompositeStderr) {
				t.Fatalf("stderr bits changed: got %x want %x", math.Float64bits(got.CompositeStderr), math.Float64bits(score.CompositeStderr))
			}
		})
	}
}

func TestApplyForVersionContracts(t *testing.T) {
	passing := mustEvidence(t)
	failing := passing
	failing.ModelUse.SuccessfulInferenceCases = 8
	failing.ModelUse.MissingInferenceCases = 2
	failing.ModelUse.CoverageBPS = 8_000
	failing.ModelUse.Result = ResultBelowThreshold
	failing.ModelUse.FactorBPS = 0
	shadowFailing := failing
	shadowFailing.RolloutMode = RolloutShadow
	passingV10 := passing
	passingV10.BenchVersion = BenchVersionV10
	score := Score{Composite: 0.75, CompositeStderr: 0.125}

	tests := []struct {
		name     string
		version  int
		evidence *Evidence
		want     Score
		is       error
	}{
		{name: "v8 rejects v9 evidence", version: 8, evidence: &passing, is: ErrInvalidEvidence},
		{name: "v9 requires evidence", version: 9, is: ErrInvalidEvidence},
		{name: "v9 passing exact", version: 9, evidence: &passing, want: score},
		{name: "v9 enforce failing zero", version: 9, evidence: &failing, want: Score{}},
		{name: "v9 shadow publishes failure but preserves score", version: 9, evidence: &shadowFailing, want: score},
		{name: "v10 passing exact", version: 10, evidence: &passingV10, want: score},
		{name: "v10 rejects v9-stamped evidence", version: 10, evidence: &passing, is: ErrInvalidEvidence},
		{name: "v9 rejects v10-stamped evidence", version: 9, evidence: &passingV10, is: ErrInvalidEvidence},
		{name: "future version rejected", version: protocol.NewestGeneratableBenchVersion() + 1, evidence: &passingV10, is: ErrUnsupportedVersion},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := ApplyForVersion(tt.version, score, tt.evidence)
			if !errors.Is(err, tt.is) {
				t.Fatalf("ApplyForVersion() error = %v, want errors.Is(%v)", err, tt.is)
			}
			if err == nil && got != tt.want {
				t.Fatalf("ApplyForVersion() = %+v, want %+v", got, tt.want)
			}
		})
	}
}

func TestApplyForVersionRejectsInvalidScores(t *testing.T) {
	e := mustEvidence(t)
	tests := []struct {
		name  string
		score Score
	}{
		{name: "composite NaN", score: Score{Composite: math.NaN()}},
		{name: "composite positive infinity", score: Score{Composite: math.Inf(1)}},
		{name: "composite negative infinity", score: Score{Composite: math.Inf(-1)}},
		{name: "composite negative", score: Score{Composite: -0.00001}},
		{name: "composite above one", score: Score{Composite: 1.00001}},
		{name: "stderr NaN", score: Score{Composite: 0.5, CompositeStderr: math.NaN()}},
		{name: "stderr positive infinity", score: Score{Composite: 0.5, CompositeStderr: math.Inf(1)}},
		{name: "stderr negative infinity", score: Score{Composite: 0.5, CompositeStderr: math.Inf(-1)}},
		{name: "stderr negative", score: Score{Composite: 0.5, CompositeStderr: -0.00001}},
		{name: "stderr above one", score: Score{Composite: 0.5, CompositeStderr: 1.00001}},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			for _, version := range []int{8, 9} {
				var evidence *Evidence
				if version == 9 {
					evidence = &e
				}
				if _, err := ApplyForVersion(version, tt.score, evidence); !errors.Is(err, ErrInvalidEvidence) {
					t.Fatalf("ApplyForVersion(%d) error = %v, want ErrInvalidEvidence", version, err)
				}
			}
		})
	}
}
