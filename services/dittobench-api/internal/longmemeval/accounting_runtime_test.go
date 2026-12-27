package longmemeval

import (
	"context"
	"errors"
	"strings"
	"testing"
)

func TestReadBudgetSnapshotRequiresExactLaneCoverage(t *testing.T) {
	profile := loadTestProfile(t)
	valid, err := newRecordingMeter(profile).Snapshot(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	tests := map[string][]ProviderEvidence{
		"missing":   valid[:1],
		"duplicate": {valid[0], valid[0]},
		"unexpected": {valid[0], func() ProviderEvidence {
			value := valid[1]
			value.Lane = "embedding"
			return value
		}()},
	}
	for name, values := range tests {
		t.Run(name, func(t *testing.T) {
			meter := staticMeter{values: values}
			if _, err := readBudgetSnapshot(context.Background(), profile, meter, true); err == nil {
				t.Fatal("invalid lane coverage accepted")
			}
		})
	}
}

func TestReadBudgetSnapshotRejectsZeroCounterDriftAndIdentityDrift(t *testing.T) {
	profile := loadTestProfile(t)
	valid, err := newRecordingMeter(profile).Snapshot(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	for name, mutate := range map[string]func(*ProviderEvidence){
		"provider":         func(v *ProviderEvidence) { v.Provider += "-other" },
		"model":            func(v *ProviderEvidence) { v.Model += "-other" },
		"profile":          func(v *ProviderEvidence) { v.ProfileRevision += "-other" },
		"fallback":         func(v *ProviderEvidence) { v.FallbackUsed = true },
		"cost source":      func(v *ProviderEvidence) { v.CostSource = "estimate" },
		"currency":         func(v *ProviderEvidence) { v.Currency = "EUR" },
		"preexisting cost": func(v *ProviderEvidence) { v.CostUSDmicros = 1 },
	} {
		t.Run(name, func(t *testing.T) {
			changed := append([]ProviderEvidence(nil), valid...)
			mutate(&changed[0])
			if _, err := readBudgetSnapshot(context.Background(), profile, staticMeter{values: changed}, true); err == nil {
				t.Fatal("invalid initial snapshot accepted")
			}
		})
	}
}

func TestValidateMonotonicSnapshotRejectsCoverageAndReceiptRewrites(t *testing.T) {
	profile := loadTestProfile(t)
	meter := newRecordingMeter(profile)
	meter.add(ReaderLane, 10, 2, 5, true)
	values, err := meter.Snapshot(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	before := make(map[string]ProviderEvidence)
	for _, value := range values {
		before[value.Lane] = value
	}

	missing := cloneSnapshotMap(before)
	delete(missing, JudgeLane)
	if err := validateMonotonicSnapshot(before, missing); err == nil {
		t.Fatal("disappearing lane accepted")
	}
	extra := cloneSnapshotMap(before)
	extra["embedding"] = ProviderEvidence{Lane: "embedding"}
	if err := validateMonotonicSnapshot(before, extra); err == nil {
		t.Fatal("changed lane coverage accepted")
	}
	rewritten := cloneSnapshotMap(before)
	value := rewritten[ReaderLane]
	value.ReceiptSetSHA256 = strings.Repeat("e", 64)
	rewritten[ReaderLane] = value
	if err := validateMonotonicSnapshot(before, rewritten); err == nil {
		t.Fatal("receipt-set rewrite without request accepted")
	}
	stale := cloneSnapshotMap(before)
	value = stale[ReaderLane]
	value.Requests++
	value.Successes++
	value.ReceiptedRequests++
	stale[ReaderLane] = value
	if err := validateMonotonicSnapshot(before, stale); err == nil {
		t.Fatal("new request without new receipt-set commitment accepted")
	}

	advanced := cloneSnapshotMap(before)
	value = advanced[ReaderLane]
	value.Requests++
	value.Successes++
	value.ReceiptedRequests++
	value.ReceiptSetSHA256 = strings.Repeat("e", 64)
	advanced[ReaderLane] = value
	if err := validateMonotonicSnapshot(before, advanced); err != nil {
		t.Fatalf("monotonic receipt-set advance rejected: %v", err)
	}
}

func TestRequireLaneHeadroomFailsClosed(t *testing.T) {
	profile := loadTestProfile(t)
	values, err := newRecordingMeter(profile).Snapshot(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	current := make(map[string]ProviderEvidence)
	for _, value := range values {
		current[value.Lane] = value
	}
	if err := requireLaneHeadroom(profile, current, ReaderLane); err != nil {
		t.Fatal(err)
	}
	reader := current[ReaderLane]
	reader.Requests = providerPolicy(&profile, ReaderLane).MaxRequests
	current[ReaderLane] = reader
	if err := requireLaneHeadroom(profile, current, ReaderLane); err == nil {
		t.Fatal("exhausted lane retained request headroom")
	}
	if err := requireLaneHeadroom(profile, current, "embedding"); err == nil {
		t.Fatal("missing lane retained request headroom")
	}
}

type staticMeter struct{ values []ProviderEvidence }

func (m staticMeter) Snapshot(context.Context) ([]ProviderEvidence, error) {
	return append([]ProviderEvidence(nil), m.values...), nil
}

type scriptedMeter struct {
	index     int
	snapshots [][]ProviderEvidence
	errors    map[int]error
}

func (m *scriptedMeter) Snapshot(context.Context) ([]ProviderEvidence, error) {
	index := m.index
	m.index++
	if err := m.errors[index]; err != nil {
		return nil, err
	}
	if index >= len(m.snapshots) {
		return nil, errors.New("unexpected snapshot")
	}
	return append([]ProviderEvidence(nil), m.snapshots[index]...), nil
}

func cloneSnapshotMap(source map[string]ProviderEvidence) map[string]ProviderEvidence {
	result := make(map[string]ProviderEvidence, len(source))
	for lane, value := range source {
		result[lane] = value
	}
	return result
}
