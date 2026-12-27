package codingplatform

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"testing"

	"github.com/ditto-assistant/dittobench-api/internal/codingcontract"
)

func TestClientAcceptsRetryAndAuditableFailureProjections(t *testing.T) {
	fixture := newPlatformFixture(t)
	body, err := io.ReadAll(bytes.NewReader(mustReadPolicyVector(t)))
	if err != nil {
		t.Fatal(err)
	}
	var vector policyVector
	if err := json.Unmarshal(body, &vector); err != nil {
		t.Fatal(err)
	}
	tests := []struct {
		name       string
		settlement json.RawMessage
		failure    []byte
	}{
		{name: "receipt-free retry", settlement: vector.ProviderSettlements["retry_complete"][0]},
		{name: "provider failure without response", settlement: vector.ProviderSettlements["provider_failure"][0]},
		{
			name:       "invalid provider response",
			settlement: vector.ProviderSettlements["response_invalid"][0],
			failure:    append([]byte(nil), vector.InvalidProviderResponses["response_invalid"]...),
		},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			settlement, err := codingcontract.ParseInferenceProviderSettlement(test.settlement, fixture.policy)
			if err != nil {
				t.Fatal(err)
			}
			request := fixture.request
			request.Sequence = 1
			request.RequestSequence = settlement.RequestSequence
			request.Attempt = settlement.Attempt
			request.RequestID = settlement.RequestID
			request.LockedRequestSHA256 = settlement.LockedRequestSHA256
			if settlement.LockedRequestSHA256 != fixture.request.LockedRequestSHA256 {
				locked, parseErr := codingcontract.ParseInferenceLockedRequest(vector.LockedRequests[0], fixture.policy)
				if parseErr != nil {
					t.Fatal(parseErr)
				}
				request.LockedRequest = locked
			}
			transport := roundTripFunc(func(*http.Request) (*http.Response, error) {
				return response(
					http.StatusOK,
					fixture.responseBody(t, settlement, nil, test.failure),
				), nil
			})
			config := fixture.config(transport)
			config.NewNonce = func() string { return "66666666-6666-4666-8666-666666666666" }
			client, err := New(config)
			if err != nil {
				t.Fatal(err)
			}
			result, err := client.Complete(t.Context(), request)
			if err != nil {
				t.Fatal(err)
			}
			if len(result.NormalizedResponse) != 0 || !bytes.Equal(result.FailureResponseProjection, test.failure) {
				t.Fatalf("result=%#v", result)
			}
			assertSettlementsEqual(t, result.Settlement, settlement)
		})
	}
}

func TestClientRejectsResponseIdentityAndProjectionDrift(t *testing.T) {
	fixture := newPlatformFixture(t)
	tests := map[string]func(*codingcontract.InferenceProviderSettlement, *[]byte, *uint32){
		"sequence": func(_ *codingcontract.InferenceProviderSettlement, _ *[]byte, sequence *uint32) {
			*sequence = *sequence + 1
		},
		"ticket": func(value *codingcontract.InferenceProviderSettlement, _ *[]byte, _ *uint32) {
			value.TicketID = "88888888-8888-4888-8888-888888888888"
		},
		"case": func(value *codingcontract.InferenceProviderSettlement, _ *[]byte, _ *uint32) {
			value.CaseID = "case-other"
		},
		"profile": func(value *codingcontract.InferenceProviderSettlement, _ *[]byte, _ *uint32) {
			value.ProfileCapabilityID = "profile-other"
		},
		"grant digest": func(value *codingcontract.InferenceProviderSettlement, _ *[]byte, _ *uint32) {
			value.InferenceGrantSHA256 = repeat("a", sha256.Size*2)
		},
		"grant": func(value *codingcontract.InferenceProviderSettlement, _ *[]byte, _ *uint32) {
			value.GrantID = "99999999-9999-4999-8999-999999999999"
		},
		"request": func(value *codingcontract.InferenceProviderSettlement, _ *[]byte, _ *uint32) {
			value.RequestID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
		},
		"projection": func(_ *codingcontract.InferenceProviderSettlement, body *[]byte, _ *uint32) {
			(*body)[0] ^= 0x01
		},
	}
	for name, mutate := range tests {
		t.Run(name, func(t *testing.T) {
			settlement := fixture.settlement.Clone()
			normalized := append([]byte(nil), fixture.normalized...)
			sequence := fixture.request.Sequence
			mutate(&settlement, &normalized, &sequence)
			body := fixture.responseBody(t, settlement, normalized, nil)
			var envelope map[string]any
			if err := json.Unmarshal(body, &envelope); err != nil {
				t.Fatal(err)
			}
			envelope["sequence"] = sequence
			body, _ = json.Marshal(envelope)
			client, err := New(fixture.config(roundTripFunc(func(*http.Request) (*http.Response, error) {
				return response(http.StatusOK, body), nil
			})))
			if err != nil {
				t.Fatal(err)
			}
			if _, err := client.Complete(t.Context(), fixture.request); !errors.Is(err, ErrResponseIntegrity) {
				t.Fatalf("err=%v", err)
			}
		})
	}
}

func mustReadPolicyVector(t *testing.T) []byte {
	t.Helper()
	body, err := os.ReadFile(filepath.Join(
		"..", "..", "..", "..", "packages", "dittobench-coding-contract", "testdata",
		"coding_inference_policy_v1.json",
	))
	if err != nil {
		t.Fatal(err)
	}
	return body
}
