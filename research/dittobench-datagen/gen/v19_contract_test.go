package gen

import (
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// v19KnownVectorWant is the v19 datagen-half vector (seed 123456789, full
// profile, public surface salt 0). docs/bench-versions.md and the README
// publish the same string.
const v19KnownVectorWant = "371a570ab815f738bbae89b17165fc543b9e0e67454deaf994b836fabb9a63fb"

// V19 is supported (promoted from staging by the cross-layer PR, with the epoch
// and seed domain it was staged with). Every lever is gated on
// bench_version >= 19; the v2..v18 vectors prove nothing below moved.
func TestV19KnownVector(t *testing.T) {
	if !protocol.SupportedBenchVersion(protocol.BenchVersionV19) || protocol.StagedBenchVersion(protocol.BenchVersionV19) {
		t.Fatal("v19 must be supported and no longer staged")
	}
	if protocol.CurrentBenchVersion != protocol.BenchVersionV8 {
		t.Fatal("supporting v19 must not move the preactivation default")
	}
	for _, runSize := range []string{"small", "medium", "full"} {
		v18, ok18 := ProfileForVersion(runSize, protocol.BenchVersionV18)
		v19, ok19 := ProfileForVersion(runSize, protocol.BenchVersionV19)
		if !ok18 || !ok19 || v18 != v19 {
			t.Fatalf("%s: v19 profile %+v (ok %v) differs from v18 %+v (ok %v)", runSize, v19, ok19, v18, ok18)
		}
	}
	prof, _ := ProfileForVersion("full", protocol.BenchVersionV19)
	a, err := GenerateDataset(123456789, prof, protocol.BenchVersionV19)
	if err != nil {
		t.Fatal(err)
	}
	digest, _, err := a.SHA256Hex()
	if err != nil {
		t.Fatal(err)
	}
	if digest != v19KnownVectorWant {
		t.Fatalf("v19 known vector: got %s, want %s", digest, v19KnownVectorWant)
	}
	if a.BenchVersion != 19 || a.GeneratedAt != "2027-11-01T00:00:00Z" {
		t.Fatalf("v19 envelope: version=%d epoch=%s", a.BenchVersion, a.GeneratedAt)
	}
	if len(a.ToolCases) != 50 || len(a.MemoryCases) != 125 {
		t.Fatalf("v19 datagen half: %d tool + %d memory cases, want 50 + 125", len(a.ToolCases), len(a.MemoryCases))
	}
	for _, doc := range []string{"../docs/bench-versions.md", "../README.md"} {
		if !strings.Contains(readFile(t, doc), v19KnownVectorWant) {
			t.Fatalf("%s does not publish the pinned v19 vector", doc)
		}
	}
}
