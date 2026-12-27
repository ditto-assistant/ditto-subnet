package ablation

import (
	"testing"

	"github.com/ditto-assistant/dittobench-api/internal/scoregates"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestFrozenProfileAcceptsV12AndRejectsUnbuiltVersions(t *testing.T) {
	t.Parallel()
	base := coordinatorConfig(2).FrozenProfile
	v12 := base
	v12.BenchVersion = BenchVersionV12
	v12SHA, err := FrozenProfileSHA256(v12)
	if err != nil {
		t.Fatalf("v12 frozen ablation profile must validate: %v", err)
	}
	v9SHA, err := FrozenProfileSHA256(base)
	if err != nil {
		t.Fatal(err)
	}
	if v12SHA == v9SHA {
		t.Fatal("v12 bench_version must move the frozen ablation profile checksum")
	}
	v13 := base
	v13.BenchVersion = scoregates.BenchVersionV13
	v13SHA, err := FrozenProfileSHA256(v13)
	if err != nil {
		t.Fatalf("v13 frozen ablation profile must validate: %v", err)
	}
	if v13SHA == v12SHA || v13SHA == v9SHA {
		t.Fatal("v13 bench_version must move the frozen ablation profile checksum")
	}
	// v10 and v11 never had a confirmation ablation contract built; they must
	// still fail closed even though the string contract name is unchanged, and
	// so must the first version the scorer does not accept yet.
	for _, version := range []int{8, 10, 11, protocol.NewestGeneratableBenchVersion() + 1} {
		unbuilt := base
		unbuilt.BenchVersion = version
		if _, err := FrozenProfileSHA256(unbuilt); err == nil {
			t.Fatalf("frozen ablation profile must reject bench_version %d", version)
		}
	}
}
