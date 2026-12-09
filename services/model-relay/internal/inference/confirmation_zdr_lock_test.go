package inference

import (
	"bytes"
	"encoding/json"
	"testing"

	"github.com/ditto-assistant/model-relay/internal/postgres"
)

// scorerJudgeProviderGolden is written by a dittobench-api test from
// judgeProviderRouting itself: the scorer's exact judge provider block.
const scorerJudgeProviderGolden = "../../../dittobench-api/internal/longmemeval/testdata/judge-provider-routing-v1.json"

func decodeGoldenJSON(t *testing.T, raw []byte) any {
	t.Helper()
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	var value any
	if err := decoder.Decode(&value); err != nil {
		t.Fatal(err)
	}
	return value
}

func zdrTestPayload(t *testing.T, provider any) map[string]any {
	t.Helper()
	return map[string]any{
		"model":                 "deepseek/deepseek-v4.1-flash",
		"messages":              []any{map[string]any{"role": "user", "content": "Is the answer correct?"}},
		"max_completion_tokens": json.Number("64"),
		"provider":              provider,
	}
}

func togetherJudgeGrant() *postgres.ConfirmationInferenceGrant {
	return &postgres.ConfirmationInferenceGrant{
		Lane: "judge", Model: "deepseek/deepseek-v4.1-flash", RouteProvider: "together",
	}
}

func TestConfirmationLockRefusesAnyZDROtherThanTrue(t *testing.T) {
	for _, zdr := range []any{false, nil, "true", json.Number("1")} {
		provider := confirmationChatProviderPreferences("judge", "together")
		provider["zdr"] = zdr
		_, _, herr := lockedConfirmationChatPayload(zdrTestPayload(t, provider), togetherJudgeGrant(), 128)
		if herr == nil || herr.status != 403 {
			t.Fatalf("zdr=%#v accepted (err=%v); an opt-out must not be silently overridden", zdr, herr)
		}
	}
}

func TestConfirmationLockStillRefusesAnExtraKeyBesideZDR(t *testing.T) {
	provider := confirmationChatProviderPreferences("judge", "together")
	provider["zdr"] = true
	provider["sort"] = "price"
	if _, _, herr := lockedConfirmationChatPayload(zdrTestPayload(t, provider), togetherJudgeGrant(), 128); herr == nil {
		t.Fatal("tolerating zdr loosened the lock for another key")
	}
}
