package main

import (
	"bytes"
	"encoding/json"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
)

const testHotkey = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"

func request(seed int64, cases int) challenge.GenerateRequest {
	return challenge.NewGenerateRequest(challenge.SeedFromInt64(seed), testHotkey, cases)
}

// Validation grades a full-memory dump per case, so its cost grows with the
// square of the pack size (about 5 s for an 80-case pack on one core). The
// sweep covers every small size on one seed and the sizes near each pool
// boundary and the cap on several.
func TestEverySeedValidates(t *testing.T) {
	type sweep struct {
		seeds []int64
		sizes []int
	}
	var small []int
	for cases := challenge.MinCases; cases <= 32; cases++ {
		small = append(small, cases)
	}
	sweeps := []sweep{
		{seeds: []int64{1}, sizes: small},
		{seeds: []int64{1, 2, 3}, sizes: []int{33, 48, 64, 70, MaxCases - 1, MaxCases}},
	}
	for _, s := range sweeps {
		for _, seed := range s.seeds {
			for _, cases := range s.sizes {
				req := request(seed, cases)
				pack, err := Generate(req)
				if err != nil {
					t.Fatal(err)
				}
				raw, _ := json.Marshal(pack)
				if r := challenge.ValidateGenerated(raw, req); !r.Valid {
					b, _ := json.MarshalIndent(r.Issues, "", "  ")
					t.Fatalf("seed %d cases %d invalid:\n%s", seed, cases, b)
				}
			}
		}
	}
}

// Generation itself is cheap; every seed must fill every size without
// exhausting a pool (Builder.Pick panics when one runs dry).
func TestEverySizeFills(t *testing.T) {
	for seed := int64(1); seed <= 16; seed++ {
		for cases := challenge.MinCases; cases <= MaxCases; cases++ {
			pack, err := Generate(request(seed, cases))
			if err != nil {
				t.Fatal(err)
			}
			if len(pack.Cases) != cases {
				t.Fatalf("seed %d: asked for %d cases, got %d", seed, cases, len(pack.Cases))
			}
		}
	}
}

// The kit must fill every pack size the contract allows, so the operator can
// raise cases_per_seed to the cap without the public default generator
// dropping its columns.
func TestMaxCasesMatchesTheContract(t *testing.T) {
	if MaxCases != challenge.MaxCases {
		t.Fatalf("starter kit fills %d cases; the contract allows %d", MaxCases, challenge.MaxCases)
	}
}

func TestTimestampsAdvanceWaveByWave(t *testing.T) {
	pack, err := Generate(request(3, MaxCases))
	if err != nil {
		t.Fatal(err)
	}
	last := ""
	for _, wave := range pack.MemoryWaves {
		for _, pair := range wave.Pairs {
			// RFC 3339 UTC timestamps order lexically.
			if pair.Timestamp <= last {
				t.Fatalf("wave %d pair %s at %s is not after %s", wave.Wave, pair.PairID, pair.Timestamp, last)
			}
			last = pair.Timestamp
		}
	}
}

func TestRunIsAPureFunctionOfTheRequest(t *testing.T) {
	emit := func(req challenge.GenerateRequest) []byte {
		var out bytes.Buffer
		if err := run(bytes.NewReader(req.Bytes()), &out); err != nil {
			t.Fatal(err)
		}
		return out.Bytes()
	}
	a, b, c := emit(request(9, 16)), emit(request(9, 16)), emit(request(10, 16))
	if !bytes.Equal(a, b) || bytes.Equal(a, c) {
		t.Fatal("output must be a pure function of the request")
	}
}

func TestRejectsUnfillableRequests(t *testing.T) {
	if _, err := Generate(request(1, MaxCases+1)); err == nil {
		t.Fatal("oversized request accepted")
	}
	bad := request(1, 16)
	bad.Contract = "nope"
	if _, err := Generate(bad); err == nil {
		t.Fatal("bad contract accepted")
	}
}

// Every case question must be unique within a pack: two cases asking the same
// question about the same memory have no single right answer.
func TestQuestionsAreUnique(t *testing.T) {
	for seed := int64(1); seed <= 40; seed++ {
		pack, err := Generate(request(seed, MaxCases))
		if err != nil {
			t.Fatal(err)
		}
		seen := map[string]string{}
		for _, c := range pack.Cases {
			if prior, dup := seen[c.Question]; dup {
				t.Fatalf("seed %d: %s and %s both ask %q", seed, prior, c.ID, c.Question)
			}
			seen[c.Question] = c.ID
		}
	}
}

// A v13 request yields exactly the version 3 pack: the same cases, haystack,
// and grading policy. Only the provenance version string moved. The digests
// were recorded from version 3 of the kit.
func TestV13OutputIsUnchanged(t *testing.T) {
	for _, c := range []struct {
		seed   int64
		cases  int
		digest string
	}{
		{1, 80, "8c60ecb0dd50e6bf7b367a90a820beeafd91def266c58e1eebc2cb0de9353bea"},
		{2, 16, "9b4b71cb06c1a3fdb07c5988650d1b11515d063bd5d09fee5988ab660990f6f0"},
		{3, 47, "702858fcfc38d6b20fd7378df68b69116b4521682f0991da2d4f4debf75f4336"},
	} {
		var out bytes.Buffer
		if err := run(bytes.NewReader(request(c.seed, c.cases).Bytes()), &out); err != nil {
			t.Fatal(err)
		}
		v3 := bytes.Replace(out.Bytes(), []byte(`"version":"`+Version+`"`), []byte(`"version":"3"`), 1)
		if got := challenge.Digest(v3); got != c.digest {
			t.Fatalf("seed %d cases %d: v13 pack digest %s, want the version 3 pack %s", c.seed, c.cases, got, c.digest)
		}
	}
}

// A v14 round's request gets a v14 pack that passes the v14 rules, with the
// same cases as the v13 pack for the same seed.
func TestV14RequestDeclaresV14(t *testing.T) {
	for _, seed := range []int64{1, 2, 3} {
		for _, cases := range []int{challenge.MinCases, 33, MaxCases} {
			req := challenge.NewGenerateRequestFor(challenge.SeedFromInt64(seed), testHotkey, cases, challenge.GradingBenchVersionV14)
			pack, err := Generate(req)
			if err != nil {
				t.Fatal(err)
			}
			if pack.GradingBenchVersion != challenge.GradingBenchVersionV14 {
				t.Fatalf("seed %d: declared v%d", seed, pack.GradingBenchVersion)
			}
			raw, _ := json.Marshal(pack)
			if r := challenge.ValidateGenerated(raw, req); !r.Valid {
				b, _ := json.MarshalIndent(r.Issues, "", "  ")
				t.Fatalf("seed %d cases %d invalid at v14:\n%s", seed, cases, b)
			}
			legacy, err := Generate(request(seed, cases))
			if err != nil {
				t.Fatal(err)
			}
			legacy.GradingBenchVersion = pack.GradingBenchVersion
			again, _ := json.Marshal(legacy)
			if !bytes.Equal(raw, again) {
				t.Fatalf("seed %d cases %d: v14 pack differs from the v13 pack beyond its policy", seed, cases)
			}
		}
	}
}

// A v15 round's request (window {14, 15}) still gets exactly the version 4
// pack: the kit does not declare policy 15, so the public default generator's
// v15 columns are byte-identical apart from the version string. The digests
// were recorded from version 4 of the kit.
func TestV15OutputIsUnchanged(t *testing.T) {
	for _, c := range []struct {
		seed   int64
		cases  int
		digest string
	}{
		{1, 80, "02be0604da3ea4e50e04e72c183aba65a4708f81c64a23623ebf5e5726df68c4"},
		{2, 16, "4506dc42d9f8e6b74d9b2c8f66949e644e9ed12bbad90886be9dfa9387c4a92d"},
		{3, 47, "cfef4dbac655d7be9c3213c1c60f6a386c3206671b8fe6918bb912a755e20989"},
	} {
		req := challenge.NewGenerateRequestFor(challenge.SeedFromInt64(c.seed), testHotkey, c.cases, challenge.GradingBenchVersionV15)
		var out bytes.Buffer
		if err := run(bytes.NewReader(req.Bytes()), &out); err != nil {
			t.Fatal(err)
		}
		v4 := bytes.Replace(out.Bytes(), []byte(`"version":"`+Version+`"`), []byte(`"version":"4"`), 1)
		if got := challenge.Digest(v4); got != c.digest {
			t.Fatalf("seed %d cases %d: v15-round pack digest %s, want the version 4 pack %s", c.seed, c.cases, got, c.digest)
		}
	}
}

// A v16 round's request (and a v16 dueling slice column, 35 cases) gets a v16
// pack that passes every rule, with the same cases as the v13 pack.
func TestV16RequestDeclaresV16(t *testing.T) {
	for _, seed := range []int64{1, 2, 3} {
		for _, cases := range []int{challenge.MinCases, 35, MaxCases} {
			req := challenge.NewGenerateRequestFor(challenge.SeedFromInt64(seed), testHotkey, cases, challenge.GradingBenchVersionV16)
			pack, err := Generate(req)
			if err != nil {
				t.Fatal(err)
			}
			if pack.GradingBenchVersion != challenge.GradingBenchVersionV16 {
				t.Fatalf("seed %d: declared v%d", seed, pack.GradingBenchVersion)
			}
			raw, _ := json.Marshal(pack)
			if r := challenge.ValidateGenerated(raw, req); !r.Valid {
				b, _ := json.MarshalIndent(r.Issues, "", "  ")
				t.Fatalf("seed %d cases %d invalid at v16:\n%s", seed, cases, b)
			}
			legacy, err := Generate(request(seed, cases))
			if err != nil {
				t.Fatal(err)
			}
			legacy.GradingBenchVersion = pack.GradingBenchVersion
			again, _ := json.Marshal(legacy)
			if !bytes.Equal(raw, again) {
				t.Fatalf("seed %d cases %d: v16 pack differs from the v13 pack beyond its policy", seed, cases)
			}
		}
	}
}

// A v17 round (window {16, 17}) keeps the default families: the pack equals
// the v13 pack apart from its declared policy, exactly as in version 6.
func TestV17RequestKeepsTheDefaultFamilies(t *testing.T) {
	for _, seed := range []int64{1, 2, 3} {
		req := challenge.NewGenerateRequestFor(challenge.SeedFromInt64(seed), testHotkey, 35, challenge.GradingBenchVersionV17)
		pack, err := Generate(req)
		if err != nil {
			t.Fatal(err)
		}
		if pack.GradingBenchVersion != challenge.GradingBenchVersionV17 {
			t.Fatalf("seed %d: declared v%d", seed, pack.GradingBenchVersion)
		}
		legacy, err := Generate(request(seed, 35))
		if err != nil {
			t.Fatal(err)
		}
		legacy.GradingBenchVersion = pack.GradingBenchVersion
		a, _ := json.Marshal(pack)
		b, _ := json.Marshal(legacy)
		if !bytes.Equal(a, b) {
			t.Fatalf("seed %d: v17 pack differs from the v13 pack beyond its policy", seed)
		}
	}
}

// A v18 round (window {17, 18}) gets the hardened families, declares policy
// 18, and passes every rule at every size.
func TestV18RequestUsesTheHardenedFamilies(t *testing.T) {
	for _, seed := range []int64{1, 2, 3} {
		for _, cases := range []int{challenge.MinCases, 35, MaxCases} {
			req := challenge.NewGenerateRequestFor(challenge.SeedFromInt64(seed), testHotkey, cases, challenge.GradingBenchVersionV18)
			pack, err := Generate(req)
			if err != nil {
				t.Fatal(err)
			}
			if pack.GradingBenchVersion != challenge.GradingBenchVersionV18 {
				t.Fatalf("seed %d: declared v%d", seed, pack.GradingBenchVersion)
			}
			raw, _ := json.Marshal(pack)
			if r := challenge.ValidateGenerated(raw, req); !r.Valid {
				b, _ := json.MarshalIndent(r.Issues, "", "  ")
				t.Fatalf("seed %d cases %d invalid at v18:\n%s", seed, cases, b)
			}
			prefixes := map[string]int{}
			for _, c := range pack.Cases {
				for _, p := range []string{"revert-", "custody-", "dated-status-", "membership-", "update-chain-", "two-hop-", "retracted-pref-", "scattered-list-"} {
					if len(c.ID) >= len(p) && c.ID[:len(p)] == p {
						prefixes[p]++
					}
				}
			}
			for _, old := range []string{"update-chain-", "two-hop-", "retracted-pref-", "scattered-list-"} {
				if prefixes[old] != 0 {
					t.Fatalf("seed %d cases %d: v18 pack carries default family %s", seed, cases, old)
				}
			}
			if cases >= 35 && (prefixes["revert-"] == 0 || prefixes["custody-"] == 0 || prefixes["dated-status-"] == 0 || prefixes["membership-"] == 0) {
				t.Fatalf("seed %d cases %d: hardened mix %v", seed, cases, prefixes)
			}
		}
	}
}

// Every size fills at v18 without exhausting a pool.
func TestV18EverySizeFills(t *testing.T) {
	for seed := int64(1); seed <= 8; seed++ {
		for cases := challenge.MinCases; cases <= MaxCases; cases++ {
			req := challenge.NewGenerateRequestFor(challenge.SeedFromInt64(seed), testHotkey, cases, challenge.GradingBenchVersionV18)
			if _, err := Generate(req); err != nil {
				t.Fatal(err)
			}
		}
	}
}

// A v19 round (window {18, 19}) gets the hardened families, declares policy
// 19, and passes every rule at every size.
func TestV19RequestUsesTheHardenedFamilies(t *testing.T) {
	for _, seed := range []int64{1, 2, 3} {
		for _, cases := range []int{challenge.MinCases, 35, MaxCases} {
			req := challenge.NewGenerateRequestFor(challenge.SeedFromInt64(seed), testHotkey, cases, challenge.GradingBenchVersionV19)
			pack, err := Generate(req)
			if err != nil {
				t.Fatal(err)
			}
			if pack.GradingBenchVersion != challenge.GradingBenchVersionV19 {
				t.Fatalf("seed %d: declared v%d", seed, pack.GradingBenchVersion)
			}
			raw, _ := json.Marshal(pack)
			if r := challenge.ValidateGenerated(raw, req); !r.Valid {
				b, _ := json.MarshalIndent(r.Issues, "", "  ")
				t.Fatalf("seed %d cases %d invalid at v19:\n%s", seed, cases, b)
			}
			v18Pack, err := Generate(challenge.NewGenerateRequestFor(challenge.SeedFromInt64(seed), testHotkey, cases, challenge.GradingBenchVersionV18))
			if err != nil {
				t.Fatal(err)
			}
			v18Pack.GradingBenchVersion = pack.GradingBenchVersion
			again, _ := json.Marshal(v18Pack)
			if !bytes.Equal(raw, again) {
				t.Fatalf("seed %d cases %d: v19 pack differs from the v18 pack beyond its policy", seed, cases)
			}
		}
	}
}

// A v20 round (window {19, 20}) gets the hardened families, declares policy
// 20, passes every rule at every size, and satisfies the v20 cross-seed
// surface-sensitivity floor.
func TestV20RequestUsesTheHardenedFamilies(t *testing.T) {
	var packs []challenge.Pack
	for _, seed := range []int64{1, 2, 3} {
		for _, cases := range []int{challenge.MinCases, 35, MaxCases} {
			req := challenge.NewGenerateRequestFor(challenge.SeedFromInt64(seed), testHotkey, cases, challenge.GradingBenchVersionV20)
			pack, err := Generate(req)
			if err != nil {
				t.Fatal(err)
			}
			if pack.GradingBenchVersion != challenge.GradingBenchVersionV20 {
				t.Fatalf("seed %d: declared v%d", seed, pack.GradingBenchVersion)
			}
			raw, _ := json.Marshal(pack)
			if r := challenge.ValidateGenerated(raw, req); !r.Valid {
				b, _ := json.MarshalIndent(r.Issues, "", "  ")
				t.Fatalf("seed %d cases %d invalid at v20:\n%s", seed, cases, b)
			}
			if cases == 35 {
				packs = append(packs, pack)
			}
			v19Pack, err := Generate(challenge.NewGenerateRequestFor(challenge.SeedFromInt64(seed), testHotkey, cases, challenge.GradingBenchVersionV19))
			if err != nil {
				t.Fatal(err)
			}
			v19Pack.GradingBenchVersion = pack.GradingBenchVersion
			again, _ := json.Marshal(v19Pack)
			if !bytes.Equal(raw, again) {
				t.Fatalf("seed %d cases %d: v20 pack differs from the v19 pack beyond its policy", seed, cases)
			}
		}
	}
	if _, err := challenge.ValidateV20SeedSensitivity(packs); err != nil {
		t.Fatalf("starter kit v20 seed sensitivity: %v", err)
	}
}
