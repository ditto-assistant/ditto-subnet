package privatesurface

import (
	"context"
	"encoding/json"
	"github.com/ditto-assistant/dittobench-datagen/gen"
	"testing"
)

func TestRecoverCompletedDiagnostics(t *testing.T) {
	c := fakeClient(t, func(_ int, request map[string]any) (int, any) {
		if request["model"] == "validator-v1" {
			return 200, completion(`{"accepted":true}`)
		}
		messages := request["messages"].([]any)
		var source map[string]any
		_ = json.Unmarshal([]byte(messages[1].(map[string]any)["content"].(string)), &source)
		raw, _ := json.Marshal(map[string]any{"text": source["text"].(string) + "\n"})
		return 200, completion(string(raw))
	})
	profile, _ := gen.ProfileForVersion("small", 13)
	base, err := gen.GenerateDatasetWithSurface(4242, profile, 13, gen.SurfaceOptions{Salt: 91})
	if err != nil {
		t.Fatal(err)
	}
	var rows []Diagnostic
	want, _, err := c.ProduceWithDiagnostics(context.Background(), base, 4, func(d Diagnostic) { rows = append(rows, d) })
	if err != nil {
		t.Fatal(err)
	}
	got, receipt, err := RecoverCompletedDiagnostics(context.Background(), base, testProfile(), rows)
	if err != nil || string(got) != string(want) || len(receipt) == 0 {
		t.Fatalf("recovery failed: %v", err)
	}
	for _, mutate := range []func([]Diagnostic) []Diagnostic{
		func(r []Diagnostic) []Diagnostic { return r[:len(r)-1] },
		func(r []Diagnostic) []Diagnostic { r[1] = r[0]; return r },
		func(r []Diagnostic) []Diagnostic { r[0].Error = "rejected"; return r },
		func(r []Diagnostic) []Diagnostic { r[0].After += "tamper"; return r },
		func(r []Diagnostic) []Diagnostic { r[0].Receipt.Validation = CompletionReceipt{}; return r },
		func(r []Diagnostic) []Diagnostic { r[0].Receipt.ValidationMethod = "exact-byte-identity-v1"; return r },
	} {
		changed := mutate(append([]Diagnostic(nil), rows...))
		if data, proof, err := RecoverCompletedDiagnostics(context.Background(), base, testProfile(), changed); err == nil || data != nil || proof != nil {
			t.Fatal("accepted inconsistent checkpoint")
		}
	}
}
