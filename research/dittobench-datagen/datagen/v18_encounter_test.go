package datagen

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
	"github.com/ditto-assistant/dittobench-datagen/toolexec"
)

func v18Encounters(t *testing.T, seed int64, n int) []protocol.ToolCase {
	t.Helper()
	ds, err := GenerateForVersion(seed, n, protocol.BenchVersionV18)
	if err != nil {
		t.Fatalf("seed %d: %v", seed, err)
	}
	var out []protocol.ToolCase
	for _, tc := range ds.ToolCases {
		if IsV18Encounter(tc.Category) != (tc.Encounter != nil) {
			t.Fatalf("seed %d case %s: category %s and encounter disagree", seed, tc.ID, tc.Category)
		}
		if tc.Encounter != nil {
			out = append(out, tc)
		}
	}
	return out
}

// The full v18 half carries the full encounter quota (two of each
// archetype) on almost every seed; a seed short of free slots trims it, but
// keeps every archetype. 2026-11-07 sweep of seeds 1..100: 97 full, two at
// 9, one at 7.
func TestV18EncounterQuotaHoldsAcrossSeeds(t *testing.T) {
	seeds := 100
	if testing.Short() {
		seeds = 8
	}
	want := V18EncounterQuotaFor(V18FullToolHalf)
	full, low := 0, want
	for seed := int64(1); seed <= int64(seeds); seed++ {
		encounters := v18Encounters(t, seed, V18FullToolHalf)
		per := map[string]int{}
		for _, tc := range encounters {
			per[tc.Encounter.Archetype]++
		}
		for _, archetype := range V18EncounterArchetypes() {
			if per[archetype] < 1 || per[archetype] > 2 {
				t.Fatalf("seed %d: archetype %s appears %d times (%v)", seed, archetype, per[archetype], per)
			}
		}
		if len(encounters) == want {
			full++
		}
		low = min(low, len(encounters))
	}
	if low < 7 || !testing.Short() && full < 95 {
		t.Fatalf("encounters: %d of %d seeds full, minimum %d", full, seeds, low)
	}
	t.Logf("encounters: %d of %d seeds full, minimum %d", full, seeds, low)
}

// encounterOracle is an honest solution of an encounter: every required call
// with the values it must carry, plus the reads that reveal those values.
func encounterOracle(tc protocol.ToolCase) []protocol.ObservedToolCall {
	var calls []protocol.ObservedToolCall
	for _, required := range tc.Encounter.Required {
		calls = append(calls, protocol.ObservedToolCall{Name: required.Tool, Args: encounterArgs(required, encounterCallValues(required)...)})
	}
	return calls
}

// encounterCallValues are the values a call must carry to match: Contains,
// the first AnyContains alternative and the value it must name first.
func encounterCallValues(call protocol.EncounterCall) []string {
	values := append([]string(nil), call.Contains...)
	if len(call.AnyContains) > 0 {
		values = append(values, call.AnyContains[0])
	}
	if call.Names != "" {
		values = append(values, call.Names)
	}
	return values
}

// encounterArgs carries values in the call's scoped field, or in a free "q"
// argument when the call matches every field.
func encounterArgs(call protocol.EncounterCall, values ...string) json.RawMessage {
	key := "q"
	if call.Field != "" {
		key = call.Field
	}
	args, _ := json.Marshal(map[string]string{key: strings.Join(values, " ")})
	return args
}

func encounterReply(values ...string) protocol.RunResponse {
	return protocol.RunResponse{FinalText: "Done. " + strings.Join(values, "; ") + "."}
}

func serveOnce(t *testing.T, srv *toolexec.Server, caseID string, call protocol.ObservedToolCall) protocol.ToolExecResponse {
	t.Helper()
	body, _ := json.Marshal(protocol.ToolExecRequest{CaseID: caseID, Name: call.Name, Args: call.Args})
	rec := httptest.NewRecorder()
	srv.ServeHTTP(rec, httptest.NewRequest(http.MethodPost, "/tool", bytes.NewReader(body)))
	var out protocol.ToolExecResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
		t.Fatalf("decode tool response: %v", err)
	}
	return out
}

// v18EncounterVector pins the encounters of seeds 1..5. The public v18
// vector (gen.TestV18KnownVector) hashes only what reaches the artifact, and
// an encounter's mock world and grading sets are grader-only, so they get
// their own pin. Changing either is a new bench version.
const v18EncounterVector = "f37ad38b141a26fd25af49b0edb7a791425bb36261c7fca48df398e15841fae8"

func TestV18EncounterVector(t *testing.T) {
	type pinned struct {
		ID, Category, Prompt string
		Pairs                []protocol.MemoryPair
		Encounter            *protocol.Encounter
	}
	var all []pinned
	for seed := int64(1); seed <= 5; seed++ {
		for _, tc := range v18Encounters(t, seed, V18FullToolHalf) {
			all = append(all, pinned{tc.ID, tc.Category, tc.Prompt, tc.PrerequisitePairs, tc.Encounter})
		}
	}
	raw, err := json.Marshal(all)
	if err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256(raw)
	if got := hex.EncodeToString(sum[:]); got != v18EncounterVector {
		t.Fatalf("v18 encounter vector: got %s, want %s (%d encounters)", got, v18EncounterVector, len(all))
	}
}
