package longmemeval

import (
	"encoding/json"
	"fmt"
	"math/rand"
	"reflect"
	"sort"
	"strings"
	"testing"
)

func assertSelectionInvariants(t *testing.T, profile Profile, dataset []Case, selection Selection) {
	t.Helper()
	checksum, err := profile.Checksum()
	if err != nil {
		t.Fatal(err)
	}
	if selection.ProfileChecksum != checksum || selection.DatasetSHA256 != profile.DatasetSHA256 {
		t.Fatal("selection identity does not match profile")
	}
	if selection.CaseSetDigest != caseSetDigest(selection) {
		t.Fatal("selection carries a stale case-set digest")
	}
	if len(selection.Cases) != len(capabilityOrder)*profile.CasesPerCapability {
		t.Fatalf("selection count=%d", len(selection.Cases))
	}

	datasetByID := make(map[string]Case, len(dataset))
	for _, item := range dataset {
		datasetByID[item.QuestionID] = item
	}
	seen := make(map[string]struct{}, len(selection.Cases))
	for capabilityIndex, capability := range capabilityOrder {
		start := capabilityIndex * profile.CasesPerCapability
		end := start + profile.CasesPerCapability
		for _, item := range selection.Cases[start:end] {
			if item.Capability != capability {
				t.Fatalf("noncanonical capability order at %d: %q", start, item.Capability)
			}
			if _, duplicate := seen[item.QuestionID]; duplicate {
				t.Fatalf("question selected twice: %q", item.QuestionID)
			}
			seen[item.QuestionID] = struct{}{}
			source, ok := datasetByID[item.QuestionID]
			if !ok {
				t.Fatalf("selected question absent from dataset: %q", item.QuestionID)
			}
			mapped, err := capabilityForCase(source)
			if err != nil {
				t.Fatal(err)
			}
			if mapped != item.Capability {
				t.Fatalf("question %q mapped to %q but reported %q", item.QuestionID, mapped, item.Capability)
			}
		}
	}
}

func TestSelectionUsesSmallestHashesWithinEachStratum(t *testing.T) {
	profile := loadTestProfile(t)
	profile.CasesPerCapability = 4
	dataset := syntheticCases(20)
	selection, err := Select(profile, dataset)
	if err != nil {
		t.Fatal(err)
	}
	checksum, err := profile.Checksum()
	if err != nil {
		t.Fatal(err)
	}

	for _, capability := range capabilityOrder {
		var candidates []rankedCase
		for _, item := range dataset {
			mapped, err := capabilityForCase(item)
			if err != nil {
				t.Fatal(err)
			}
			if mapped == capability {
				candidates = append(candidates, rankedCase{
					Case: item,
					Rank: selectionRank(checksum, profile.SelectionSeed, item.QuestionID),
				})
			}
		}
		sort.Slice(candidates, func(i, j int) bool {
			return strings.Compare(fmt.Sprintf("%x", candidates[i].Rank), fmt.Sprintf("%x", candidates[j].Rank)) < 0
		})
		want := make(map[string]struct{}, profile.CasesPerCapability)
		for _, item := range candidates[:profile.CasesPerCapability] {
			want[item.Case.QuestionID] = struct{}{}
		}
		for _, selected := range selection.Cases {
			if selected.Capability != capability {
				continue
			}
			if _, ok := want[selected.QuestionID]; !ok {
				t.Fatalf("%q was not among smallest hashes for %q", selected.QuestionID, capability)
			}
		}
	}
}

func TestEvidenceJSONRoundTripRemainsValidatedAndCanonical(t *testing.T) {
	profile, selection, _, evidence := validEvidence(t)
	wantDigest, err := evidence.Digest(profile, selection)
	if err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(evidence)
	if err != nil {
		t.Fatal(err)
	}
	var decoded Evidence
	if err := json.Unmarshal(raw, &decoded); err != nil {
		t.Fatal(err)
	}
	if err := decoded.Validate(profile, selection); err != nil {
		t.Fatalf("JSON round trip failed validation: %v", err)
	}
	gotDigest, err := decoded.Digest(profile, selection)
	if err != nil {
		t.Fatal(err)
	}
	if gotDigest != wantDigest {
		t.Fatalf("JSON round trip moved digest: got %s want %s", gotDigest, wantDigest)
	}
}

func FuzzSelectionOrderIndependence(f *testing.F) {
	for _, seed := range []uint64{0, 1, 385, 99999, ^uint64(0)} {
		f.Add(seed)
	}
	f.Fuzz(func(t *testing.T, seed uint64) {
		profile := loadTestProfile(t)
		profile.SelectionSeed = seed
		dataset := syntheticCases(20)
		want, err := Select(profile, dataset)
		if err != nil {
			t.Fatal(err)
		}
		rand.New(rand.NewSource(int64(seed))).Shuffle(len(dataset), func(i, j int) {
			dataset[i], dataset[j] = dataset[j], dataset[i]
		})
		got, err := Select(profile, dataset)
		if err != nil {
			t.Fatal(err)
		}
		if !reflect.DeepEqual(got, want) {
			t.Fatal("input permutation changed selection")
		}
	})
}

func FuzzProviderEvidenceNeverAcceptsUnreceiptedRequests(f *testing.F) {
	f.Add(uint64(2), uint64(2))
	f.Add(uint64(3), uint64(2))
	f.Add(uint64(10), uint64(1))
	f.Fuzz(func(t *testing.T, requests, receipted uint64) {
		profile := loadTestProfile(t)
		policy := profile.Providers[0]
		if requests == 0 || requests > policy.MaxRequests || receipted > policy.MaxRequests {
			t.Skip()
		}
		evidence := providerEvidenceFor(profile)[0]
		evidence.Requests = requests
		evidence.Successes = 1
		evidence.ReceiptedRequests = receipted
		err := ValidateProviderEvidence(policy, evidence)
		if receipted != requests && err == nil {
			t.Fatal("unreceipted provider requests accepted")
		}
	})
}
