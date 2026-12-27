package challenge

import (
	"encoding/json"
	"fmt"
	"math/rand"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// widePack builds a valid pack of n update-chain cases, each about its own
// numbered code, so a test can reach any case count the contract allows.
func widePack(t *testing.T, seed int64, n int) Pack {
	t.Helper()
	b := &refBuilder{rng: rand.New(rand.NewSource(seed)), waves: make([]protocol.SeedRequest, 3)}
	for i := range b.waves {
		b.waves[i].Wave = i
	}
	cases := make([]Case, 0, n)
	for i := 0; i < n; i++ {
		cases = append(cases, b.codeUpdate(i, fmt.Sprintf("locker %d code", i), fmt.Sprintf("garage keypad %d", i)))
	}
	return Pack{
		Contract:            ContractV1,
		GradingBenchVersion: GradingBenchVersion,
		MinerHotkey:         testHotkey,
		Generator:           Generator{Name: "wide-test", Version: "1", Seed: SeedFromInt64(seed)},
		MemoryWaves:         b.waves,
		Cases:               cases,
	}
}

// MaxCases is the most cases_per_seed Platform can set (80), so a pack, a
// request, and the score's target must all accept it, and nothing above it.
func TestPackContractAcceptsMaxCasesAndNoMore(t *testing.T) {
	t.Parallel()
	if MaxCases != 80 {
		t.Fatalf("MaxCases = %d; Platform's MAX_CASES_PER_SEED and the starter kit pin 80", MaxCases)
	}
	if err := NewGenerateRequest(SeedFromInt64(1), testHotkey, MaxCases).Validate(); err != nil {
		t.Fatalf("request at MaxCases refused: %v", err)
	}
	full := widePack(t, 7, MaxCases)
	if r := Validate(full); !r.Valid || r.CaseCount != MaxCases {
		b, _ := json.MarshalIndent(r.Issues, "", "  ")
		t.Fatalf("pack at MaxCases invalid (cases %d):\n%s", r.CaseCount, b)
	}
	over := widePack(t, 7, MaxCases+1)
	if r := Validate(over); r.Valid || !hasRule(r, "", "case_count") {
		t.Fatalf("pack over MaxCases must fail case_count: %+v", r.Issues)
	}
	params := DefaultScoreParams()
	params.TargetCases = MaxCases
	if err := params.Validate(); err != nil {
		t.Fatalf("target_cases at MaxCases refused: %v", err)
	}
	params.TargetCases = MaxCases + 1
	if params.Validate() == nil {
		t.Fatal("target_cases over MaxCases accepted")
	}
}
