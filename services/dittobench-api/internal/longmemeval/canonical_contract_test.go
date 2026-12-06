package longmemeval

import (
	"bytes"
	"encoding/json"
	"reflect"
	"strings"
	"testing"
)

func TestSignedEvidenceBindsEveryRootAndScoreField(t *testing.T) {
	profile, selection, _, evidence := validEvidence(t)
	want, err := evidence.Digest(profile, selection)
	if err != nil {
		t.Fatal(err)
	}
	mutations := map[string]func(*Evidence){
		"schema":           func(e *Evidence) { e.SchemaVersion++ },
		"artifact":         func(e *Evidence) { e.ArtifactSHA256 = artifactDigestB },
		"bench":            func(e *Evidence) { e.BenchVersion = 8 },
		"profile checksum": func(e *Evidence) { e.ProfileChecksum = strings.Repeat("1", 64) },
		"dataset revision": func(e *Evidence) { e.DatasetRevision += "-changed" },
		"dataset digest":   func(e *Evidence) { e.DatasetSHA256 = strings.Repeat("2", 64) },
		"case-set digest":  func(e *Evidence) { e.CaseSetDigest = strings.Repeat("3", 64) },
		"latency":          func(e *Evidence) { e.LatencyMS++ },
		"mean":             func(e *Evidence) { e.Score.LongMemMean += 0.01 },
		"stderr":           func(e *Evidence) { e.Score.LongMemStdErr += 0.01 },
		"case count":       func(e *Evidence) { e.Score.CaseCount++ },
		"capability order": func(e *Evidence) {
			e.Score.PerCapability[0], e.Score.PerCapability[1] = e.Score.PerCapability[1], e.Score.PerCapability[0]
		},
		"capability identity": func(e *Evidence) { e.Score.PerCapability[0].Capability = CapabilityPreference },
		"capability correct":  func(e *Evidence) { e.Score.PerCapability[0].Correct++ },
		"capability count":    func(e *Evidence) { e.Score.PerCapability[0].Count++ },
		"capability mean":     func(e *Evidence) { e.Score.PerCapability[0].Mean += 0.1 },
	}
	for name, mutate := range mutations {
		t.Run(name, func(t *testing.T) {
			changed := cloneEvidence(evidence)
			mutate(&changed)
			assertCannotRetainDigest(t, changed, profile, selection, want)
		})
	}
}

func TestStrictTypedJSONRejectsMissingZeroValuedSignedFields(t *testing.T) {
	profile, selection := selectFixture(t)
	zeroScore, err := Aggregate(selection, balancedOutcomes(selection, 0))
	if err != nil {
		t.Fatal(err)
	}
	zeroCostProviders := providerEvidenceFor(profile)
	zeroCostProviders[0].CostUSDmicros = 0
	evidence, err := NewEvidence(
		profile, selection, artifactDigestA, fixtureLatencyMS, zeroScore, zeroCostProviders,
	)
	if err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(evidence)
	if err != nil {
		t.Fatal(err)
	}
	mutations := map[string]func([]byte) []byte{
		"latency": func(value []byte) []byte {
			return bytes.Replace(value, []byte(`"latency_ms":1234,`), nil, 1)
		},
		"zero mean": func(value []byte) []byte {
			return bytes.Replace(value, []byte(`"longmem_mean":0,`), nil, 1)
		},
		"zero capability correct": func(value []byte) []byte {
			return bytes.Replace(value, []byte(`"correct":0,`), nil, 1)
		},
		"false fallback": func(value []byte) []byte {
			return bytes.Replace(value, []byte(`"fallback_used":false,`), nil, 1)
		},
		"zero provider cost": func(value []byte) []byte {
			return bytes.Replace(value, []byte(`"cost_usd_micros":0,`), nil, 1)
		},
	}
	for name, mutate := range mutations {
		t.Run(name, func(t *testing.T) {
			changed := mutate(append([]byte(nil), raw...))
			if bytes.Equal(changed, raw) {
				t.Fatal("test mutation did not remove field")
			}
			var decoded Evidence
			if err := json.Unmarshal(changed, &decoded); err == nil {
				t.Fatal("missing zero-valued signed field decoded successfully")
			}
		})
	}
}

func TestStrictTypedJSONRejectsUnknownNullAndTrailingFields(t *testing.T) {
	_, _, _, evidence := validEvidence(t)
	raw, err := json.Marshal(evidence)
	if err != nil {
		t.Fatal(err)
	}
	tests := map[string][]byte{
		"unknown root":       append(append([]byte(nil), raw[:len(raw)-1]...), []byte(`,"unsigned_shadow":1}`)...),
		"unknown score":      bytes.Replace(raw, []byte(`"case_count":60,`), []byte(`"case_count":60,"unsigned_shadow":1,`), 1),
		"unknown capability": bytes.Replace(raw, []byte(`"correct":5,`), []byte(`"correct":5,"unsigned_shadow":1,`), 1),
		"unknown provider":   bytes.Replace(raw, []byte(`"cost_source":"provider_receipt_v1",`), []byte(`"cost_source":"provider_receipt_v1","unsigned_shadow":1,`), 1),
		"null latency":       bytes.Replace(raw, []byte(`"latency_ms":1234`), []byte(`"latency_ms":null`), 1),
		"null score":         bytes.Replace(raw, []byte(`"score":{`), []byte(`"score":null,"discarded":{`), 1),
		"trailing JSON":      append(append([]byte(nil), raw...), []byte(` {}`)...),
		"duplicate root":     bytes.Replace(raw, []byte(`"latency_ms":1234`), []byte(`"latency_ms":1,"latency_ms":1234`), 1),
		"duplicate score":    bytes.Replace(raw, []byte(`"longmem_mean":0.5`), []byte(`"longmem_mean":0,"longmem_mean":0.5`), 1),
		"duplicate provider": bytes.Replace(raw, []byte(`"fallback_used":false`), []byte(`"fallback_used":true,"fallback_used":false`), 1),
	}
	for name, changed := range tests {
		t.Run(name, func(t *testing.T) {
			if bytes.Equal(changed, raw) {
				t.Fatal("test mutation did not change JSON")
			}
			var decoded Evidence
			if err := json.Unmarshal(changed, &decoded); err == nil {
				t.Fatal("noncanonical signed JSON decoded successfully")
			}
		})
	}
}

func TestLatencyIsRequiredAndDigestBound(t *testing.T) {
	profile, selection, score, evidence := validEvidence(t)
	if _, err := NewEvidence(profile, selection, artifactDigestA, 0, score, providerEvidenceFor(profile)); err == nil {
		t.Fatal("zero/unavailable latency accepted")
	}
	want, err := evidence.Digest(profile, selection)
	if err != nil {
		t.Fatal(err)
	}
	evidence.LatencyMS++
	got, err := evidence.Digest(profile, selection)
	if err != nil {
		t.Fatal(err)
	}
	if got == want {
		t.Fatal("latency mutation retained signed digest")
	}
	evidence.LatencyMS = 0
	if _, err := evidence.Digest(profile, selection); err == nil {
		t.Fatal("missing latency became signable")
	}
}

func assertCannotRetainDigest(
	t *testing.T,
	evidence Evidence,
	profile Profile,
	selection Selection,
	want string,
) {
	t.Helper()
	got, err := evidence.Digest(profile, selection)
	if err == nil && got == want {
		t.Fatal("material mutation retained canonical digest")
	}
}

func assertTypeHasNoMaps(t *testing.T, value reflect.Type, seen map[reflect.Type]bool) {
	t.Helper()
	if value == nil || seen[value] {
		return
	}
	seen[value] = true
	switch value.Kind() {
	case reflect.Map:
		t.Fatalf("signed type contains map field: %s", value)
	case reflect.Pointer, reflect.Slice, reflect.Array:
		assertTypeHasNoMaps(t, value.Elem(), seen)
	case reflect.Struct:
		for index := 0; index < value.NumField(); index++ {
			assertTypeHasNoMaps(t, value.Field(index).Type, seen)
		}
	}
}
