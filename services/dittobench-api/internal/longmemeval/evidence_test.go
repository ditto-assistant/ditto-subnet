package longmemeval

import (
	"context"
	"math"
	"strings"
	"testing"
)

func TestProviderEvidenceRejectsNonAuthoritativeOrMalformedAccounting(t *testing.T) {
	profile := loadTestProfile(t)
	policy := profile.Providers[0]
	base := providerEvidenceFor(profile)[0]
	tests := map[string]func(*ProviderEvidence){
		"estimated cost":      func(e *ProviderEvidence) { e.CostSource = "model_list_price" },
		"wrong currency":      func(e *ProviderEvidence) { e.Currency = "EUR" },
		"bad receipt digest":  func(e *ProviderEvidence) { e.ReceiptSetSHA256 = "bad" },
		"uppercase receipt":   func(e *ProviderEvidence) { e.ReceiptSetSHA256 = strings.ToUpper(e.ReceiptSetSHA256) },
		"zero requests":       func(e *ProviderEvidence) { e.Requests = 0 },
		"zero successes":      func(e *ProviderEvidence) { e.Successes = 0 },
		"too many successes":  func(e *ProviderEvidence) { e.Successes = e.Requests + 1 },
		"missing receipts":    func(e *ProviderEvidence) { e.ReceiptedRequests-- },
		"inconsistent tokens": func(e *ProviderEvidence) { e.TotalTokens++ },
	}
	for name, mutate := range tests {
		t.Run(name, func(t *testing.T) {
			changed := base
			mutate(&changed)
			if err := ValidateProviderEvidence(policy, changed); err == nil {
				t.Fatal("malformed accounting accepted")
			}
		})
	}
}

func TestProviderEvidenceRejectsTokenAdditionOverflow(t *testing.T) {
	profile := loadTestProfile(t)
	policy := profile.Providers[0]
	policy.MaxPromptTokens = ^uint64(0)
	policy.MaxCompletionTokens = ^uint64(0)
	policy.MaxTotalTokens = ^uint64(0)
	if err := policy.validate(); err == nil {
		t.Fatal("overflowing policy token caps accepted")
	}

	policy = profile.Providers[0]
	evidence := providerEvidenceFor(profile)[0]
	evidence.PromptTokens = ^uint64(0)
	evidence.CompletionTokens = 1
	evidence.TotalTokens = 0 // the value uint64 overflow would otherwise produce
	if err := ValidateProviderEvidence(policy, evidence); err == nil {
		t.Fatal("overflowing observed token sum accepted")
	}
}

func TestNewEvidenceRejectsProviderCoverageErrors(t *testing.T) {
	profile, selection := selectFixture(t)
	score, err := Aggregate(selection, balancedOutcomes(selection, profile.CasesPerCapability/2))
	if err != nil {
		t.Fatal(err)
	}
	valid := providerEvidenceFor(profile)
	tests := map[string][]ProviderEvidence{
		"missing lane":   valid[:1],
		"duplicate lane": {valid[0], valid[0]},
		"unexpected lane": {valid[0], func() ProviderEvidence {
			changed := valid[1]
			changed.Lane = "unexpected"
			return changed
		}()},
	}
	for name, providers := range tests {
		t.Run(name, func(t *testing.T) {
			if _, err := NewEvidence(profile, selection, artifactDigestA, fixtureLatencyMS, score, providers); err == nil {
				t.Fatal("bad provider coverage accepted")
			}
		})
	}
}

func TestOfficialZeroEvidenceRequiresDedicatedAllReceivedFailureAuthorization(t *testing.T) {
	profile, selection := selectFixture(t)
	score, err := Aggregate(selection, balancedOutcomes(selection, 0))
	if err != nil {
		t.Fatal(err)
	}
	providers, err := newRecordingMeter(profile).Snapshot(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if _, err := NewEvidence(profile, selection, artifactDigestA, fixtureLatencyMS, score, providers); err == nil {
		t.Fatal("ordinary constructor accepted zero-provider evidence")
	}
	if _, err := newAllReceivedFailuresEvidence(
		profile, selection, artifactDigestA, fixtureLatencyMS, score, providers, len(selection.Cases)-1,
	); err == nil {
		t.Fatal("partial received-failure provenance accepted")
	}
	positiveScore, err := Aggregate(selection, balancedOutcomes(selection, 1))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := newAllReceivedFailuresEvidence(
		profile, selection, artifactDigestA, fixtureLatencyMS, positiveScore, providers, len(selection.Cases),
	); err == nil {
		t.Fatal("positive score accepted as official zero")
	}
	evidence, err := newAllReceivedFailuresEvidence(
		profile, selection, artifactDigestA, fixtureLatencyMS, score, providers, len(selection.Cases),
	)
	if err != nil {
		t.Fatal(err)
	}
	if err := evidence.Validate(profile, selection); err != nil {
		t.Fatalf("official zero failed verifier replay: %v", err)
	}
	if _, err := evidence.Digest(profile, selection); err != nil {
		t.Fatalf("official zero failed canonical digest: %v", err)
	}
	mixed := append([]ProviderEvidence(nil), providers...)
	mixed[0] = providerEvidenceFor(profile)[0]
	if _, err := newAllReceivedFailuresEvidence(
		profile, selection, artifactDigestA, fixtureLatencyMS, score, mixed, len(selection.Cases),
	); err == nil {
		t.Fatal("mixed zero and positive provider lanes accepted")
	}
}

func TestUnusedReaderOfficialZeroRequiresDedicatedFullyJudgedAuthorization(t *testing.T) {
	profile, selection := selectFixture(t)
	score, err := Aggregate(selection, balancedOutcomes(selection, 0))
	if err != nil {
		t.Fatal(err)
	}
	meter := newRecordingMeter(profile)
	for range selection.Cases {
		meter.add(JudgeLane, 3, 2, 7, true)
	}
	providers, err := meter.Snapshot(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if _, err := NewEvidence(profile, selection, artifactDigestA, fixtureLatencyMS, score, providers); err == nil {
		t.Fatal("ordinary constructor minted unused-reader official zero")
	}
	if _, err := newUnusedReaderJudgedZeroEvidence(
		profile, selection, artifactDigestA, fixtureLatencyMS, score, providers, 1,
	); err == nil {
		t.Fatal("received-failure shortcut mixed with fully judged authorization")
	}
	evidence, err := newUnusedReaderJudgedZeroEvidence(
		profile, selection, artifactDigestA, fixtureLatencyMS, score, providers, 0,
	)
	if err != nil {
		t.Fatal(err)
	}
	if err := evidence.Validate(profile, selection); err != nil {
		t.Fatalf("unused-reader zero failed verifier replay: %v", err)
	}
	if _, err := evidence.Digest(profile, selection); err != nil {
		t.Fatalf("unused-reader zero failed canonical digest: %v", err)
	}

	positiveScore, err := Aggregate(selection, balancedOutcomes(selection, 1))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := newUnusedReaderJudgedZeroEvidence(
		profile, selection, artifactDigestA, fixtureLatencyMS, positiveScore, providers, 0,
	); err == nil {
		t.Fatal("positive score accepted without reader use")
	}

	tests := map[string]func([]ProviderEvidence){
		"missing receipt": func(rows []ProviderEvidence) {
			for index := range rows {
				if rows[index].Lane == JudgeLane {
					rows[index].ReceiptedRequests--
				}
			}
		},
		"fallback": func(rows []ProviderEvidence) {
			for index := range rows {
				if rows[index].Lane == JudgeLane {
					rows[index].FallbackUsed = true
				}
			}
		},
		"identity drift": func(rows []ProviderEvidence) {
			for index := range rows {
				if rows[index].Lane == JudgeLane {
					rows[index].Provider += "-drift"
				}
			}
		},
		"extra judge request": func(rows []ProviderEvidence) {
			for index := range rows {
				if rows[index].Lane == JudgeLane {
					rows[index].Requests++
					rows[index].Successes++
					rows[index].ReceiptedRequests++
				}
			}
		},
		"token over cap": func(rows []ProviderEvidence) {
			for index := range rows {
				if rows[index].Lane == JudgeLane {
					rows[index].PromptTokens = providerPolicy(&profile, JudgeLane).MaxPromptTokens + 1
					rows[index].TotalTokens = rows[index].PromptTokens + rows[index].CompletionTokens
				}
			}
		},
		"cost over cap": func(rows []ProviderEvidence) {
			for index := range rows {
				if rows[index].Lane == JudgeLane {
					rows[index].CostUSDmicros = providerPolicy(&profile, JudgeLane).MaxCostUSDmicros + 1
				}
			}
		},
		"judge zero reader positive": func(rows []ProviderEvidence) {
			positive := providerEvidenceFor(profile)
			for index := range rows {
				if rows[index].Lane == ReaderLane {
					for _, row := range positive {
						if row.Lane == ReaderLane {
							rows[index] = row
						}
					}
				} else if rows[index].Lane == JudgeLane {
					rows[index] = newRecordingMeter(profile).values[JudgeLane]
				}
			}
		},
	}
	for name, mutate := range tests {
		t.Run(name, func(t *testing.T) {
			changed := append([]ProviderEvidence(nil), providers...)
			mutate(changed)
			if _, err := newUnusedReaderJudgedZeroEvidence(
				profile, selection, artifactDigestA, fixtureLatencyMS, score, changed, 0,
			); err == nil {
				t.Fatal("invalid unused-reader form accepted")
			}
		})
	}
}

func TestNewEvidenceRejectsIdentityAndScoreTamper(t *testing.T) {
	profile, selection := selectFixture(t)
	score, err := Aggregate(selection, balancedOutcomes(selection, profile.CasesPerCapability/2))
	if err != nil {
		t.Fatal(err)
	}
	providers := providerEvidenceFor(profile)

	badArtifact := strings.Repeat("A", 64)
	if _, err := NewEvidence(profile, selection, badArtifact, fixtureLatencyMS, score, providers); err == nil {
		t.Fatal("uppercase artifact digest accepted")
	}

	changedSelection := selection
	changedSelection.Cases = append([]SelectedCase(nil), selection.Cases...)
	changedSelection.Cases[0].QuestionID += "-tampered"
	if _, err := NewEvidence(profile, changedSelection, artifactDigestA, fixtureLatencyMS, score, providers); err == nil {
		t.Fatal("tampered selection accepted")
	}

	changedScore := score
	changedScore.PerCapability = append([]CapabilityScore(nil), score.PerCapability...)
	changedScore.PerCapability[0].Correct++
	if _, err := NewEvidence(profile, selection, artifactDigestA, fixtureLatencyMS, changedScore, providers); err == nil {
		t.Fatal("tampered score accepted")
	}

	wrongCount := score
	wrongCount.PerCapability = append([]CapabilityScore(nil), score.PerCapability...)
	wrongCount.PerCapability[0].Count--
	if _, err := NewEvidence(profile, selection, artifactDigestA, fixtureLatencyMS, wrongCount, providers); err == nil {
		t.Fatal("selection/score capability mismatch accepted")
	}
}

func TestEvidenceDigestRejectsIncompleteOrNonFiniteEvidence(t *testing.T) {
	profile, selection, _, valid := validEvidence(t)
	tests := map[string]func(*Evidence){
		"schema":           func(e *Evidence) { e.SchemaVersion++ },
		"bench":            func(e *Evidence) { e.BenchVersion = 8 },
		"artifact":         func(e *Evidence) { e.ArtifactSHA256 = "bad" },
		"profile":          func(e *Evidence) { e.ProfileChecksum = "bad" },
		"case set":         func(e *Evidence) { e.CaseSetDigest = "bad" },
		"dataset":          func(e *Evidence) { e.DatasetSHA256 = "bad" },
		"dataset revision": func(e *Evidence) { e.DatasetRevision = "" },
		"NaN mean":         func(e *Evidence) { e.Score.LongMemMean = math.NaN() },
		"Inf stderr":       func(e *Evidence) { e.Score.LongMemStdErr = math.Inf(1) },
	}
	for name, mutate := range tests {
		t.Run(name, func(t *testing.T) {
			changed := cloneEvidence(valid)
			mutate(&changed)
			if _, err := changed.Digest(profile, selection); err == nil {
				t.Fatal("incomplete evidence accepted")
			}
		})
	}
}

func TestEvidenceDigestRevalidatesPostConstructionMutation(t *testing.T) {
	profile, selection, _, valid := validEvidence(t)
	tests := map[string]func(*Evidence){
		"provider drift": func(e *Evidence) { e.ProviderEvidence[0].Provider += "-fallback" },
		"fallback":       func(e *Evidence) { e.ProviderEvidence[0].FallbackUsed = true },
		"estimated cost": func(e *Evidence) { e.ProviderEvidence[0].CostSource = "model_list_price" },
		"cost over cap": func(e *Evidence) {
			lane := e.ProviderEvidence[0].Lane
			for _, policy := range profile.Providers {
				if policy.Lane == lane {
					e.ProviderEvidence[0].CostUSDmicros = policy.MaxCostUSDmicros + 1
				}
			}
		},
		"capability cardinality": func(e *Evidence) { e.Score.PerCapability[0].Count-- },
		"macro mean":             func(e *Evidence) { e.Score.LongMemMean += 0.01 },
	}
	for name, mutate := range tests {
		t.Run(name, func(t *testing.T) {
			changed := cloneEvidence(valid)
			mutate(&changed)
			if err := changed.Validate(profile, selection); err == nil {
				t.Fatal("mutated evidence validated")
			}
			if _, err := changed.Digest(profile, selection); err == nil {
				t.Fatal("mutated evidence became signable")
			}
		})
	}
}
