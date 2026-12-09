package codingartifacts

import (
	"bytes"
	"encoding/json"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

type deliveryVectors struct {
	Schema                string            `json:"schema"`
	CodingContractVersion int               `json:"coding_contract_version"`
	WeightEligible        bool              `json:"weight_eligible"`
	Policies              []deliveryPolicy  `json:"policies"`
	Capabilities          []json.RawMessage `json:"capabilities"`
}

type deliveryPolicy struct {
	ArtifactKind     Kind            `json:"artifact_kind"`
	Audience         Audience        `json:"audience"`
	MaximumSizeBytes int64           `json:"maximum_size_bytes"`
	DeliveryPhases   []DeliveryPhase `json:"delivery_phases"`
}

func loadDeliveryVectors(t *testing.T) deliveryVectors {
	t.Helper()
	body, err := os.ReadFile(filepath.Join(
		"..", "..", "..", "..", "packages", "dittobench-coding-contract",
		"testdata", "coding_artifact_capability_v1.json",
	))
	if err != nil {
		t.Fatal(err)
	}
	var vectors deliveryVectors
	if err := json.Unmarshal(body, &vectors); err != nil {
		t.Fatal(err)
	}
	if vectors.Schema != "dittobench-coding-artifact-capability-vector-v1" ||
		vectors.CodingContractVersion != 1 || vectors.WeightEligible {
		t.Fatal("delivery vector authority is invalid")
	}
	return vectors
}

func TestGoDeliveryDecoderIgnoresUnknownAndRejectsDuplicateMissingFields(t *testing.T) {
	raw := loadDeliveryVectors(t).Capabilities[0]
	var extended map[string]any
	if err := json.Unmarshal(raw, &extended); err != nil {
		t.Fatal(err)
	}
	extended["future_transport_hint"] = map[string]any{"ignored": true}
	body, err := json.Marshal(extended)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := DecodeWireCapability(body); err != nil {
		t.Fatalf("unknown field was not ignored: %v", err)
	}
	extended["ticket_deadline"] = 1_787_317_200
	body, err = json.Marshal(extended)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := DecodeWireCapability(body); err == nil {
		t.Fatal("numeric ticket deadline was accepted")
	}
	extended["ticket_deadline"] = "2026-08-21T13:00:00.123456789Z"
	body, err = json.Marshal(extended)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := DecodeWireCapability(body); err == nil {
		t.Fatal("nanosecond ticket deadline was accepted")
	}
	extended["ticket_deadline"] = "2026-08-21T13:00:00Z"
	duplicate := bytes.Replace(
		raw,
		[]byte(`"coding_contract_version": 1,`),
		[]byte(`"coding_contract_version": 1, "coding_contract_version": 1,`),
		1,
	)
	if _, err := DecodeWireCapability(duplicate); err == nil {
		t.Fatal("duplicate known field was accepted")
	}
	delete(extended, "weight_eligible")
	body, err = json.Marshal(extended)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := DecodeWireCapability(body); err == nil {
		t.Fatal("missing weight_eligible was accepted")
	}
}

func TestGoDeliveryDecoderRejectsPhaseAndAuthorityDrift(t *testing.T) {
	vectors := loadDeliveryVectors(t)
	var visible WireCapability
	if err := json.Unmarshal(vectors.Capabilities[0], &visible); err != nil {
		t.Fatal(err)
	}
	var memory WireCapability
	if err := json.Unmarshal(vectors.Capabilities[1], &memory); err != nil {
		t.Fatal(err)
	}
	tests := map[string]WireCapability{
		"weighted": func() WireCapability { value := visible; value.WeightEligible = true; return value }(),
		"zero ticket": func() WireCapability {
			value := visible
			value.TicketID = "00000000-0000-0000-0000-000000000000"
			return value
		}(),
		"audience":       func() WireCapability { value := visible; value.Audience = AudienceProtectedGrader; return value }(),
		"memory grading": func() WireCapability { value := memory; value.DeliveryPhase = PhaseGrading; return value }(),
		"grader authoring": func() WireCapability {
			value := visible
			value.ArtifactKind, value.Audience = KindGraderBundle, AudienceProtectedGrader
			return value
		}(),
		"oversized": func() WireCapability { value := visible; value.SizeBytes = (2 << 30) + 1; return value }(),
		"signed duration": func() WireCapability {
			value := visible
			value.URL = strings.Replace(value.URL, "X-Amz-Expires=300", "X-Amz-Expires=%2B300", 1)
			return value
		}(),
	}
	for name, value := range tests {
		t.Run(name, func(t *testing.T) {
			body, err := json.Marshal(value)
			if err != nil {
				t.Fatal(err)
			}
			if _, err := DecodeWireCapability(body); err == nil {
				t.Fatal("drifted capability was accepted")
			}
		})
	}
}

func TestWireCapabilityFormattingRedactsBearerURL(t *testing.T) {
	wire, err := DecodeWireCapability(loadDeliveryVectors(t).Capabilities[0])
	if err != nil {
		t.Fatal(err)
	}
	for _, rendered := range []string{fmt.Sprint(wire), fmt.Sprintf("%+v", wire), fmt.Sprintf("%#v", wire)} {
		if strings.Contains(rendered, "synthetic-visible") || strings.Contains(rendered, wire.URL) {
			t.Fatalf("wire capability leaked: %s", rendered)
		}
	}
	var structured bytes.Buffer
	slog.New(slog.NewJSONHandler(&structured, nil)).Info("wire", "value", wire)
	if strings.Contains(structured.String(), "synthetic-visible") || strings.Contains(structured.String(), wire.URL) {
		t.Fatalf("structured log leaked: %s", structured.String())
	}
}
