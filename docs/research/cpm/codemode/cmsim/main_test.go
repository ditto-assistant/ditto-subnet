package main

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/ditto-assistant/dittobench-datagen/gen"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// testEpisode serves one memory tool that answers without touching the
// haystack, so no seed has to be generated.
func testEpisode() *episode {
	env := &seedEnv{names: map[string]bool{"search_memories": true}, mem: &memStore{}}
	return &episode{env: env}
}

func resetEpisodes(t *testing.T) {
	t.Helper()
	epMu.Lock()
	episodes = map[string]*episode{}
	epNext = 0
	epMu.Unlock()
}

func TestConcurrentRunsCountOnlyTheirOwnCalls(t *testing.T) {
	e := testEpisode()
	scripts := map[string]int{
		"mcp.search_memories({}); return 1;":                                                    1,
		"for (let i = 0; i < 3; i++) { mcp.search_memories({}); } return 3;":                    3,
		"let n = 0; for (let i = 0; i < 5; i++) { mcp.search_memories({}); n++; } return n;":    5,
		"function f() { mcp.search_memories({}); mcp.search_memories({}); } f(); return 2;":     2,
		"const r = mcp.call('search_memories', {}); mcp.call('search_memories', {}); return 2;": 2,
		"for (let i = 0; i < 70; i++) { mcp.search_memories({}); } return 70;":                  maxCalls,
	}
	var wg sync.WaitGroup
	var mu sync.Mutex
	got := map[string]execResult{}
	for round := 0; round < 4; round++ {
		for code := range scripts {
			wg.Add(1)
			go func(code string) {
				defer wg.Done()
				res := e.run(code)
				mu.Lock()
				got[code] = res
				mu.Unlock()
			}(code)
		}
	}
	// /score snapshots while runs are in flight.
	for i := 0; i < 50; i++ {
		_ = e.snapshot()
	}
	wg.Wait()
	for code, want := range scripts {
		if res := got[code]; res.Calls != want {
			t.Errorf("%q: calls = %d (engine %s, error %q), want %d", code, res.Calls, res.Engine, res.Error, want)
		}
	}
	total := 0
	for _, want := range scripts {
		total += want
	}
	calls := e.snapshot()
	if len(calls) != 4*total {
		t.Fatalf("recorded %d calls, want %d", len(calls), 4*total)
	}
	for i, c := range calls {
		if c.Hop != i {
			t.Fatalf("call %d has hop %d", i, c.Hop)
		}
	}
}

func TestEpisodeCallBudget(t *testing.T) {
	e := testEpisode()
	for i := 0; i < maxEpisodeCalls/maxCalls+2; i++ {
		e.run("for (let i = 0; i < 64; i++) { mcp.search_memories({}); }")
	}
	if n := len(e.snapshot()); n != maxEpisodeCalls {
		t.Fatalf("recorded %d calls, want the cap %d", n, maxEpisodeCalls)
	}
	res := e.run("mcp.search_memories({}); return 1;")
	if res.Error == "" || res.Calls != 0 {
		t.Fatalf("run past the budget: calls %d, error %q", res.Calls, res.Error)
	}
}

func TestScoredEpisodeIsRemoved(t *testing.T) {
	resetEpisodes(t)
	id := addEpisode(testEpisode(), time.Now())
	if getEpisode(id) == nil {
		t.Fatal("new episode not found")
	}
	if takeEpisode(id) == nil {
		t.Fatal("takeEpisode missed a live episode")
	}
	if getEpisode(id) != nil || takeEpisode(id) != nil {
		t.Fatal("scored episode is still retrievable")
	}
}

func TestUnscoredEpisodesAreBounded(t *testing.T) {
	resetEpisodes(t)
	now := time.Now()
	first := addEpisode(testEpisode(), now)
	for i := 1; i < maxEpisodes+100; i++ {
		addEpisode(testEpisode(), now.Add(time.Duration(i)*time.Millisecond))
	}
	epMu.Lock()
	n := len(episodes)
	_, firstLive := episodes[first]
	epMu.Unlock()
	if n != maxEpisodes {
		t.Fatalf("%d live episodes, want the cap %d", n, maxEpisodes)
	}
	if firstLive {
		t.Fatal("least recently used episode was not evicted")
	}

	later := now.Add(episodeTTL + time.Hour)
	id := addEpisode(testEpisode(), later)
	epMu.Lock()
	n = len(episodes)
	_, live := episodes[id]
	epMu.Unlock()
	if n != 1 || !live {
		t.Fatalf("%d live episodes after the TTL, want only the new one", n)
	}
}

func TestClipKeepsUTF8(t *testing.T) {
	s := strings.Repeat("a", 9) + "é€😀"
	for n := 0; n <= len(s)+1; n++ {
		got := clip(s, n)
		if !utf8.ValidString(got) {
			t.Fatalf("clip(%q, %d) = %q is not valid UTF-8", s, n, got)
		}
		if body := strings.TrimSuffix(got, "…"); len(body) > n || !strings.HasPrefix(s, body) {
			t.Fatalf("clip(%q, %d) = %q", s, n, got)
		}
	}
	if got := clip("abc", 3); got != "abc" {
		t.Fatalf("clip kept-whole = %q", got)
	}
}

func TestLocalOnlyRefusesBrowserRequests(t *testing.T) {
	ok := http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusOK) })
	h := localOnly(ok, 8765)
	for _, tc := range []struct {
		name, method, ct, origin, site, host string
		want                                 int
	}{
		{"script json", http.MethodPost, "application/json", "", "", "127.0.0.1:8765", http.StatusOK},
		{"script get localhost", http.MethodGet, "", "", "", "localhost:8765", http.StatusOK},
		{"text/plain post", http.MethodPost, "text/plain", "", "", "127.0.0.1:8765", http.StatusUnsupportedMediaType},
		{"cross-origin text/plain", http.MethodPost, "text/plain", "https://example.com", "cross-site", "127.0.0.1:8765", http.StatusForbidden},
		{"cross-site get", http.MethodGet, "", "", "cross-site", "127.0.0.1:8765", http.StatusForbidden},
		{"rebound host", http.MethodPost, "application/json", "", "", "attacker.example:8765", http.StatusForbidden},
	} {
		req := httptest.NewRequest(tc.method, "/begin", strings.NewReader("{}"))
		req.Host = tc.host
		if tc.ct != "" {
			req.Header.Set("Content-Type", tc.ct)
		}
		if tc.origin != "" {
			req.Header.Set("Origin", tc.origin)
		}
		if tc.site != "" {
			req.Header.Set("Sec-Fetch-Site", tc.site)
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != tc.want {
			t.Errorf("%s: got %d, want %d", tc.name, rec.Code, tc.want)
		}
	}
}

func TestScopedMemStoreKeepsUserAndWave(t *testing.T) {
	pair := func(id string) protocol.MemoryPair { return protocol.MemoryPair{PairID: id, Prompt: id, Response: id} }
	art := gen.DatasetArtifact{MemoryWaves: []protocol.SeedRequest{
		{UserID: "miner", Wave: 0, Pairs: []protocol.MemoryPair{pair("m0")}},
		{UserID: "miner", Wave: 1, Pairs: []protocol.MemoryPair{pair("m1")}},
		{UserID: "miner", Wave: 2, Pairs: []protocol.MemoryPair{pair("m2")}},
		{UserID: "colleague", Wave: 0, Pairs: []protocol.MemoryPair{pair("c0")}},
	}}
	for _, tc := range []struct {
		user string
		wave int
		want []string
	}{
		{"miner", 0, []string{"m0"}},
		{"miner", 1, []string{"m0", "m1"}},
		{"colleague", 2, []string{"c0"}},
	} {
		m := newScopedMemStore(art, tc.user, tc.wave)
		var got []string
		for _, p := range m.pairs {
			got = append(got, p.PairID)
		}
		if strings.Join(got, ",") != strings.Join(tc.want, ",") {
			t.Errorf("%s/%d: got %v, want %v", tc.user, tc.wave, got, tc.want)
		}
	}
}
