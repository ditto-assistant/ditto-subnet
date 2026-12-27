package inference

import (
	"testing"

	"github.com/ditto-assistant/model-relay/internal/postgres"
)

// These tests are the relay half of the sandbox egress proof
// (services/dittobench-api/docs/sandbox-egress.md), an activation prerequisite
// for the bench v13 block-bound confirmation seeds. The claim under test: the
// only egress a harness has is this relay, and on it neither the model nor the
// provider/route is miner-controllable, so "which upstream did I talk to" is
// not a covert channel and no request field can steer inference off the pinned
// OpenRouter upstream.

func TestLockedGrantModelIgnoresTheRequestedModelFromV7(t *testing.T) {
	deps := newGateDeps(t, testConfig(t, nil))
	for _, version := range []int32{7, 9, 12, 13, 14} {
		grant := &postgres.InferenceGrant{
			BenchVersion:  version,
			AllowedModels: []byte(`["openai/gpt-oss-20b"]`),
		}
		for _, requested := range []string{"", "openai/gpt-oss-20b", "evil/other-model", "qwen/qwen3-32b"} {
			model, herr := deps.lockedGrantModel(grant, requested)
			if herr != nil {
				t.Fatalf("v%d requested %q: %v", version, requested, herr)
			}
			if model != "openai/gpt-oss-20b" {
				t.Fatalf("v%d requested %q served %q, want the ticket-locked model", version, requested, model)
			}
		}
		// A grant with no locked model cannot fall back to the request.
		bare := &postgres.InferenceGrant{BenchVersion: version, AllowedModels: []byte(`[]`)}
		if _, herr := deps.lockedGrantModel(bare, "evil/other-model"); herr == nil || herr.status != 409 {
			t.Fatalf("v%d grant without a locked model must be 409, got %v", version, herr)
		}
	}
}

func TestLegacyGrantModelMustBeOnTheFixedAllowlist(t *testing.T) {
	deps := newGateDeps(t, testConfig(t, map[string]string{
		"DITTO_INFERENCE_ALLOWED_MODELS": "qwen/qwen3-32b,openai/gpt-oss-20b",
	}))
	legacy := &postgres.InferenceGrant{BenchVersion: 6, AllowedModels: []byte(`["anything"]`)}
	if model, herr := deps.lockedGrantModel(legacy, "qwen/qwen3-32b"); herr != nil || model != "qwen/qwen3-32b" {
		t.Fatalf("allowlisted legacy model refused: %q %v", model, herr)
	}
	if _, herr := deps.lockedGrantModel(legacy, "evil/other-model"); herr == nil || herr.status != 403 {
		t.Fatalf("legacy model off the fixed allowlist must be 403, got %v", herr)
	}
}
