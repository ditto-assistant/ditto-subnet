package protocol

import (
	"regexp"
	"strconv"
	"strings"
	"testing"
	"time"
)

// RotateSeed must be a deterministic pure function so any auditor recomputes the
// same generation stream from (seed, bench_version).
func TestRotateSeedDeterministic(t *testing.T) {
	for _, s := range []int64{0, 1, -1, 123456789, 1 << 40} {
		if RotateSeed(s) != RotateSeed(s) {
			t.Fatalf("RotateSeed(%d) is not deterministic", s)
		}
	}
}

// TestSupportedBenchVersionsAreOneDerivedList pins the bump discipline: every
// enumeration this module exposes derives from one ordered list, the newest
// entry is what probes default to, the error strings render the same list, and
// the version just past the newest is rejected everywhere.
func TestSupportedBenchVersionsAreOneDerivedList(t *testing.T) {
	versions := SupportedBenchVersions()
	if len(versions) == 0 || versions[0] != BenchVersionV2 {
		t.Fatalf("supported versions must start at v2: %v", versions)
	}
	for i := 1; i < len(versions); i++ {
		if versions[i] != versions[i-1]+1 {
			t.Fatalf("supported versions must be contiguous: %v", versions)
		}
	}
	newest := NewestSupportedBenchVersion()
	if newest != versions[len(versions)-1] || newest != BenchVersionV20 {
		t.Fatalf("newest supported version = %d, want %d (last of %v)", newest, BenchVersionV20, versions)
	}
	for _, v := range versions {
		if !SupportedBenchVersion(v) {
			t.Fatalf("listed version %d not supported", v)
		}
		if _, err := DatasetEpochForVersion(v); err != nil {
			t.Fatalf("listed version %d has no epoch: %v", v, err)
		}
		if _, err := RotateSeedForVersion(1, v); err != nil {
			t.Fatalf("listed version %d cannot rotate: %v", v, err)
		}
	}
	if SupportedBenchVersion(newest + 1) {
		t.Fatalf("v%d accepted before it has a contract", newest+1)
	}
	// The first version past every staged contract has no contract at all.
	beyond := NewestGeneratableBenchVersion() + 1
	want := "supported: " + SupportedBenchVersionList()
	if _, err := DatasetEpochForVersion(beyond); err == nil || !strings.Contains(err.Error(), want) {
		t.Fatalf("epoch error must render the derived list %q: %v", want, err)
	}
	if _, err := RotateSeedForVersion(1, beyond); err == nil || !strings.Contains(err.Error(), want) {
		t.Fatalf("rotation error must render the derived list %q: %v", want, err)
	}
	if got := SupportedBenchVersionList(); got != "2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20" {
		t.Fatalf("SupportedBenchVersionList() = %q", got)
	}
	// Epochs advance monotonically with the version so no two contracts share a
	// reference instant.
	for i := 1; i < len(versions); i++ {
		prev, _ := DatasetEpochForVersion(versions[i-1])
		cur, _ := DatasetEpochForVersion(versions[i])
		if !cur.After(prev) {
			t.Fatalf("v%d epoch %s does not follow v%d epoch %s", versions[i], cur, versions[i-1], prev)
		}
	}
}

// TestStagedBenchVersionsAreGeneratableNotSupported pins the staging rule: a
// staged contract continues the supported list contiguously, generates with
// its own epoch and rotate seed, and is invisible to every supported-set
// helper until the cross-layer PR promotes it into supportedBenchVersions.
// v16 was promoted by the flip that raised the shared ceiling to 16; its
// epoch and rotation are pinned here so promotion provably moved no byte.
func TestStagedBenchVersionsAreGeneratableNotSupported(t *testing.T) {
	staged := StagedBenchVersions()
	prev := NewestSupportedBenchVersion()
	prevEpoch, _ := DatasetEpochForVersion(prev)
	for _, v := range staged {
		if v != prev+1 {
			t.Fatalf("staged v%d does not continue v%d", v, prev)
		}
		if SupportedBenchVersion(v) || !StagedBenchVersion(v) || !GeneratableBenchVersion(v) {
			t.Fatalf("v%d must be staged and generatable but not supported", v)
		}
		epoch, err := DatasetEpochForVersion(v)
		if err != nil || !epoch.After(prevEpoch) {
			t.Fatalf("staged v%d epoch %s (err %v) must follow %s", v, epoch, err, prevEpoch)
		}
		rotated, err := RotateSeedForVersion(123456789, v)
		if err != nil {
			t.Fatalf("staged v%d cannot rotate: %v", v, err)
		}
		for _, s := range SupportedBenchVersions() {
			other, _ := RotateSeedForVersion(123456789, s)
			if other == rotated {
				t.Fatalf("staged v%d shares a rotate seed with v%d", v, s)
			}
		}
		prev, prevEpoch = v, epoch
	}
	if len(staged) == 0 && NewestGeneratableBenchVersion() != NewestSupportedBenchVersion() {
		t.Fatalf("nothing staged, yet newest generatable %d != newest supported %d", NewestGeneratableBenchVersion(), NewestSupportedBenchVersion())
	}
	// v16 left staging with the epoch it was staged with.
	if !SupportedBenchVersion(BenchVersionV16) || StagedBenchVersion(BenchVersionV16) {
		t.Fatal("v16 must be supported and no longer staged")
	}
	if got, _ := DatasetEpochForVersion(BenchVersionV16); got.Format(time.RFC3339) != "2027-08-01T00:00:00Z" {
		t.Fatalf("v16 epoch = %s", got)
	}
	// v17 is the priced-cost-v2 contract.
	if !SupportedBenchVersion(BenchVersionV17) || StagedBenchVersion(BenchVersionV17) {
		t.Fatal("v17 must be supported and not staged")
	}
	if got, _ := DatasetEpochForVersion(BenchVersionV17); got.Format(time.RFC3339) != "2027-09-01T00:00:00Z" {
		t.Fatalf("v17 epoch = %s", got)
	}
	// v18 (the accuracy contract) left staging with the epoch it was staged with.
	if !SupportedBenchVersion(BenchVersionV18) || StagedBenchVersion(BenchVersionV18) {
		t.Fatal("v18 must be supported and no longer staged")
	}
	if got, _ := DatasetEpochForVersion(BenchVersionV18); got.Format(time.RFC3339) != "2027-10-01T00:00:00Z" {
		t.Fatalf("v18 epoch = %s", got)
	}
	// v19 (the generalization contract) left staging with the epoch it was staged with.
	if !SupportedBenchVersion(BenchVersionV19) || StagedBenchVersion(BenchVersionV19) {
		t.Fatal("v19 must be supported and no longer staged")
	}
	if got, _ := DatasetEpochForVersion(BenchVersionV19); got.Format(time.RFC3339) != "2027-11-01T00:00:00Z" {
		t.Fatalf("v19 epoch = %s", got)
	}
	// v20 (the un-regexable generalization contract) left staging with the epoch it was staged with.
	if !SupportedBenchVersion(BenchVersionV20) || StagedBenchVersion(BenchVersionV20) || NewestSupportedBenchVersion() != BenchVersionV20 {
		t.Fatal("v20 must be supported and no longer staged")
	}
	if got, _ := DatasetEpochForVersion(BenchVersionV20); got.Format(time.RFC3339) != "2027-12-01T00:00:00Z" {
		t.Fatalf("v20 epoch = %s", got)
	}
}

var generatorSemVerPattern = regexp.MustCompile(`^\d+\.\d+\.\d+$`)

// TestGeneratorSemVer pins the Generator PoBI semantic version format and
// ensures its major component matches the newest immutable bench_version
// contract while leaving CurrentBenchVersion untouched.
func TestGeneratorSemVer(t *testing.T) {
	if !generatorSemVerPattern.MatchString(GeneratorSemVer) {
		t.Fatalf("GeneratorSemVer = %q, must match %s", GeneratorSemVer, generatorSemVerPattern)
	}
	if GeneratorSemVer != "20.1.0" {
		t.Fatalf("GeneratorSemVer = %q, want %q", GeneratorSemVer, "20.1.0")
	}
	parts := strings.Split(GeneratorSemVer, ".")
	major, err := strconv.Atoi(parts[0])
	if err != nil {
		t.Fatalf("parse GeneratorSemVer major: %v", err)
	}
	if major != NewestSupportedBenchVersion() {
		t.Fatalf("GeneratorSemVer major = %d, want NewestSupportedBenchVersion() = %d", major, NewestSupportedBenchVersion())
	}
	if CurrentBenchVersion != BenchVersionV8 {
		t.Fatalf("CurrentBenchVersion = %d, must remain %d", CurrentBenchVersion, BenchVersionV8)
	}
}
