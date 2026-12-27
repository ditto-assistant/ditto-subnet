// Command cmsim is a research-only Code Mode simulator over public DittoBench
// tool cases (CPM PoC, docs/research/cpm/codemode/). It is not a score path.
//
// It generates the public rehearsal dataset for each seed, runs model-written
// run_code scripts the way Ditto's backend does (go-toolscript natively, with a
// synchronous Goja fallback), serves non-memory tools from the validator's own
// toolexec fixtures, answers memory tools from the seeded haystack with BM25,
// and grades an episode with the production tool-case grader.
//
// -bench picks the DittoBench contract the cases are generated and graded
// under (18, the default, keeps every earlier result reproducible; 19 is the
// v19 contract). -memory also serves the seed's memory cases (the half v19
// changed), each with a haystack scoped to its user and wave, graded with the
// production memory grader. POST /priced-cost prices a run's chat tokens with
// the bench's priced-cost contract (priced-cost-v3 at v19).
//
// It imports dittobench-api internals, so it builds only inside that module:
// copy it to services/dittobench-api/cmd/cmsim and build with an alternate
// modfile so the tracked go.mod is untouched (see ../README.md, Reproduce).
// It lives under docs/ (release-ignored) so it never cuts a component release.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log"
	"math"
	"mime"
	"net/http"
	"net/http/httptest"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/dop251/goja"
	toolscript "github.com/omniaura/go-toolscript"

	"github.com/ditto-assistant/dittobench-api/internal/scoregates"
	"github.com/ditto-assistant/dittobench-api/internal/scorer"
	"github.com/ditto-assistant/dittobench-datagen/datagen"
	"github.com/ditto-assistant/dittobench-datagen/gen"
	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
	"github.com/ditto-assistant/dittobench-datagen/toolexec"
)

// benchVersion is set once from -bench before any seed is generated.
var benchVersion = 18

type seedEnv struct {
	seed     int64
	cases    map[string]protocol.ToolCase
	order    []string
	fixtures map[string]toolexec.Fixture
	catalog  []protocol.ToolDefinition
	names    map[string]bool
	mem      *memStore
	// Memory cases (-memory only), in dataset order, and their haystacks
	// keyed by user and last wave.
	art      gen.DatasetArtifact
	memCases map[string]gen.ArtifactCase
	memOrder []string
	memMu    sync.Mutex
	scoped   map[string]*memStore
}

type episode struct {
	env *seedEnv
	tc  protocol.ToolCase
	// mc is set for a memory case; tc then carries only its id.
	mc  *gen.ArtifactCase
	mem *memStore
	srv *toolexec.Server
	// execMu serialises /exec on one episode, as a single agent turn would:
	// each run's call count and call limit then cover only its own calls.
	execMu sync.Mutex
	// mu guards calls and lastUsed.
	mu       sync.Mutex
	calls    []protocol.ObservedToolCall
	lastUsed time.Time
}

const (
	// maxEpisodes bounds live (begun, unscored) episodes; the least recently
	// used one is evicted to admit a new one.
	maxEpisodes = 1024
	// episodeTTL expires an episode that is never scored.
	episodeTTL = 30 * time.Minute
	// maxEpisodeCalls bounds one episode's recorded calls across all runs.
	maxEpisodeCalls = 1024
)

var errEpisodeCallLimit = errors.New("episode tool call limit reached")

var (
	envs     = map[int64]*seedEnv{}
	episodes = map[string]*episode{}
	epMu     sync.Mutex
	epNext   int
)

func main() {
	seedsFlag := flag.String("seeds", "42", "comma-separated seeds")
	port := flag.Int("port", 8765, "listen port (127.0.0.1)")
	runSize := flag.String("run-size", "full", "profile")
	dittoSchemas := flag.Bool("ditto-schemas", false, "serve Ditto's production memory tool schemas and result shapes instead of the bench's")
	bench := flag.Int("bench", 18, "DittoBench bench_version to generate and grade (18 or 19)")
	withMemory := flag.Bool("memory", false, "also serve the seed's memory cases (kind \"memory\" in /cases)")
	flag.Parse()
	if *bench != protocol.BenchVersionV18 && *bench != protocol.BenchVersionV19 {
		log.Fatalf("-bench %d: cmsim supports 18 and 19", *bench)
	}
	benchVersion = *bench
	prof, ok := gen.ProfileForVersion(*runSize, benchVersion)
	if !ok {
		log.Fatalf("unknown run size %q for bench %d", *runSize, benchVersion)
	}
	for _, s := range strings.Split(*seedsFlag, ",") {
		seed, err := strconv.ParseInt(strings.TrimSpace(s), 10, 64)
		if err != nil {
			log.Fatal(err)
		}
		art, err := gen.GenerateDatasetWithSurface(seed, prof, benchVersion, gen.SurfaceOptions{})
		if err != nil {
			log.Fatalf("seed %d: %v", seed, err)
		}
		env := &seedEnv{seed: seed, cases: map[string]protocol.ToolCase{}, fixtures: map[string]toolexec.Fixture{}, names: map[string]bool{}}
		for _, c := range art.ToolCases {
			env.cases[c.ID] = c
			env.order = append(env.order, c.ID)
			env.fixtures[c.ID] = toolexec.BuildFixtureForVersion(seed, c, benchVersion)
		}
		env.catalog = art.Catalog
		if *dittoSchemas {
			env.catalog = withDittoMemorySchemas(env.catalog)
		}
		for _, t := range env.catalog {
			env.names[t.Name] = true
		}
		env.mem = newMemStore(art)
		env.mem.ditto = *dittoSchemas
		if *withMemory {
			env.art = art
			env.memCases = map[string]gen.ArtifactCase{}
			env.scoped = map[string]*memStore{}
			for _, c := range art.MemoryCases {
				env.memCases[c.ID] = c
				env.memOrder = append(env.memOrder, c.ID)
			}
		}
		envs[seed] = env
		log.Printf("bench %d seed %d: %d tool cases, %d memory cases served, %d catalog tools, %d memory pairs, %d subjects", benchVersion, seed, len(env.order), len(env.memOrder), len(env.catalog), len(env.mem.pairs), len(env.mem.subjects))
	}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /cases", handleCases)
	mux.HandleFunc("GET /catalog", handleCatalog)
	mux.HandleFunc("POST /begin", handleBegin)
	mux.HandleFunc("POST /exec", handleExec)
	mux.HandleFunc("POST /score", handleScore)
	mux.HandleFunc("POST /priced-cost", handlePricedCost)
	mux.HandleFunc("GET /info", func(w http.ResponseWriter, _ *http.Request) {
		seeds := []int64{}
		for _, s := range strings.Split(*seedsFlag, ",") {
			if n, err := strconv.ParseInt(strings.TrimSpace(s), 10, 64); err == nil {
				seeds = append(seeds, n)
			}
		}
		writeJSON(w, map[string]any{"bench": benchVersion, "memory": *withMemory, "run_size": *runSize, "seeds": seeds})
	})
	addr := fmt.Sprintf("127.0.0.1:%d", *port)
	log.Printf("cmsim listening on %s", addr)
	log.Fatal(http.ListenAndServe(addr, localOnly(mux, *port)))
}

// localOnly refuses browser requests so a web page cannot drive this loopback
// simulator: the Host must be the loopback address (no DNS rebinding), any
// Origin header or cross-site Sec-Fetch-Site is rejected, and a POST must be
// application/json, which a page cannot send cross-origin without a CORS
// preflight (never answered here).
func localOnly(h http.Handler, port int) http.Handler {
	hosts := map[string]bool{fmt.Sprintf("127.0.0.1:%d", port): true, fmt.Sprintf("localhost:%d", port): true}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !hosts[r.Host] {
			http.Error(w, "bad host", http.StatusForbidden)
			return
		}
		site := r.Header.Get("Sec-Fetch-Site")
		if r.Header.Get("Origin") != "" || (site != "" && site != "none" && site != "same-origin") {
			http.Error(w, "browser requests are not accepted", http.StatusForbidden)
			return
		}
		if r.Method == http.MethodPost {
			ct, _, _ := mime.ParseMediaType(r.Header.Get("Content-Type"))
			if ct != "application/json" {
				http.Error(w, "Content-Type must be application/json", http.StatusUnsupportedMediaType)
				return
			}
		}
		h.ServeHTTP(w, r)
	})
}

func seedParam(r *http.Request) (*seedEnv, error) {
	seed, err := strconv.ParseInt(r.URL.Query().Get("seed"), 10, 64)
	if err != nil {
		return nil, err
	}
	env := envs[seed]
	if env == nil {
		return nil, fmt.Errorf("seed %d not loaded", seed)
	}
	return env, nil
}

func handleCases(w http.ResponseWriter, r *http.Request) {
	env, err := seedParam(r)
	if err != nil {
		http.Error(w, err.Error(), 400)
		return
	}
	type pub struct {
		ID           string   `json:"id"`
		Category     string   `json:"category"`
		Prompt       string   `json:"prompt"`
		Expected     []string `json:"expected"`
		MaxToolCalls int      `json:"max_tool_calls"`
		// Kind is "memory" for a memory case and omitted for a tool case, so
		// the v18 tool-only listing keeps its exact shape.
		Kind string `json:"kind,omitempty"`
	}
	out := []pub{}
	for _, id := range env.order {
		c := env.cases[id]
		p := pub{ID: c.ID, Category: c.Category, Prompt: c.Prompt, MaxToolCalls: c.MaxToolCalls}
		for _, e := range c.ExpectedTools {
			p.Expected = append(p.Expected, e.Name)
		}
		out = append(out, p)
	}
	for _, id := range env.memOrder {
		c := env.memCases[id]
		out = append(out, pub{ID: c.ID, Category: c.QuestionType, Prompt: c.Question, Kind: "memory"})
	}
	writeJSON(w, out)
}

func handleCatalog(w http.ResponseWriter, r *http.Request) {
	env, err := seedParam(r)
	if err != nil {
		http.Error(w, err.Error(), 400)
		return
	}
	writeJSON(w, env.catalog)
}

func handleBegin(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Seed   int64  `json:"seed"`
		CaseID string `json:"case_id"`
	}
	if json.NewDecoder(r.Body).Decode(&req) != nil {
		http.Error(w, "bad body", 400)
		return
	}
	env := envs[req.Seed]
	if env == nil {
		http.Error(w, "seed not loaded", 400)
		return
	}
	srv := toolexec.NewServer()
	if tc, ok := env.cases[req.CaseID]; ok {
		srv.Register(tc.ID, env.fixtures[tc.ID])
		id := addEpisode(&episode{env: env, tc: tc, srv: srv}, time.Now())
		writeJSON(w, map[string]string{"episode": id})
		return
	}
	mc, ok := env.memCases[req.CaseID]
	if !ok {
		http.Error(w, "unknown case", 400)
		return
	}
	// As the scored memory path does: the connector tools a memory case can
	// reach serve the id-only fixture (cmd/dittobench-api main.go).
	srv.Register(mc.ID, toolexec.BuildFixtureForVersion(env.seed, protocol.ToolCase{ID: mc.ID}, benchVersion))
	ep := &episode{env: env, tc: protocol.ToolCase{ID: mc.ID}, mc: &mc, mem: env.memFor(mc), srv: srv}
	id := addEpisode(ep, time.Now())
	writeJSON(w, map[string]string{"episode": id})
}

// memFor is a memory case's haystack: its user's pairs from every wave up to
// the one it runs after, as a harness would hold them when the case is asked.
func (env *seedEnv) memFor(mc gen.ArtifactCase) *memStore {
	user := mc.UserID
	if user == "" {
		user = "miner"
	}
	key := fmt.Sprintf("%s/%d", user, mc.RunAfterWave)
	env.memMu.Lock()
	defer env.memMu.Unlock()
	if m := env.scoped[key]; m != nil {
		return m
	}
	m := newScopedMemStore(env.art, user, mc.RunAfterWave)
	m.ditto = env.mem.ditto
	env.scoped[key] = m
	return m
}

// addEpisode registers e after dropping expired episodes and, at capacity,
// the least recently used one.
func addEpisode(e *episode, now time.Time) string {
	e.lastUsed = now
	epMu.Lock()
	defer epMu.Unlock()
	var oldestID string
	var oldest time.Time
	for id, x := range episodes {
		last := x.lastSeen()
		if now.Sub(last) > episodeTTL {
			delete(episodes, id)
			continue
		}
		if oldestID == "" || last.Before(oldest) {
			oldestID, oldest = id, last
		}
	}
	if len(episodes) >= maxEpisodes {
		delete(episodes, oldestID)
	}
	epNext++
	id := strconv.Itoa(epNext)
	episodes[id] = e
	return id
}

func getEpisode(id string) *episode {
	epMu.Lock()
	e := episodes[id]
	epMu.Unlock()
	if e != nil {
		e.mu.Lock()
		e.lastUsed = time.Now()
		e.mu.Unlock()
	}
	return e
}

// takeEpisode removes and returns an episode; /score ends its life.
func takeEpisode(id string) *episode {
	epMu.Lock()
	defer epMu.Unlock()
	e := episodes[id]
	delete(episodes, id)
	return e
}

func (e *episode) lastSeen() time.Time {
	e.mu.Lock()
	defer e.mu.Unlock()
	return e.lastUsed
}

// record appends one call under e.mu and returns its hop.
func (e *episode) record(name string, raw json.RawMessage) (int, error) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if len(e.calls) >= maxEpisodeCalls {
		return 0, errEpisodeCallLimit
	}
	hop := len(e.calls)
	e.calls = append(e.calls, protocol.ObservedToolCall{Name: name, Args: raw, Hop: hop})
	return hop, nil
}

// snapshot copies the recorded calls under e.mu.
func (e *episode) snapshot() []protocol.ObservedToolCall {
	e.mu.Lock()
	defer e.mu.Unlock()
	return append([]protocol.ObservedToolCall(nil), e.calls...)
}

// resolve maps mcp.<tool> and mcp.<server>.<tool> to a catalog name.
func (e *episode) resolve(path []string) (string, bool) {
	if len(path) == 1 && e.env.names[path[0]] {
		return path[0], true
	}
	if len(path) == 2 {
		n := path[0] + "_" + path[1]
		if e.env.names[n] {
			return n, true
		}
		if e.env.names[path[1]] {
			return path[1], true
		}
	}
	return "", false
}

// dispatch runs one tool call and records it. It fails only when the
// episode's total call budget is spent.
func (e *episode) dispatch(name string, arg any) (any, error) {
	raw, _ := json.Marshal(arg)
	if arg == nil {
		raw = []byte("{}")
	}
	hop, err := e.record(name, raw)
	if err != nil {
		return nil, err
	}
	return e.serve(name, raw, hop), nil
}

func (e *episode) serve(name string, raw json.RawMessage, hop int) any {
	if !toolexec.Serves(name) {
		mem := e.env.mem
		if e.mem != nil {
			mem = e.mem
		}
		var v any
		b, _ := json.Marshal(mem.call(name, raw))
		_ = json.Unmarshal(b, &v)
		return v
	}
	body, _ := json.Marshal(protocol.ToolExecRequest{CaseID: e.tc.ID, UserID: "miner", Name: name, Args: raw, Hop: hop})
	rec := httptest.NewRecorder()
	req := httptest.NewRequest("POST", "/tool", bytes.NewReader(body))
	e.srv.ServeHTTP(rec, req)
	var resp protocol.ToolExecResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil {
		return map[string]any{"error": strings.TrimSpace(rec.Body.String())}
	}
	if resp.Error != "" {
		return map[string]any{"error": resp.Error}
	}
	var parsed any
	if json.Unmarshal([]byte(resp.Result), &parsed) == nil {
		if _, isStr := parsed.(string); !isStr {
			return parsed
		}
	}
	return resp.Result
}

type execResult struct {
	Engine  string   `json:"engine"` // native | javascript | none
	Value   any      `json:"value"`
	Console []string `json:"console"`
	Error   string   `json:"error,omitempty"`
	Calls   int      `json:"calls"`
	Native  bool     `json:"native_compiled"`
	Millis  int64    `json:"ms"`
}

func handleExec(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Episode string `json:"episode"`
		Code    string `json:"code"`
	}
	if json.NewDecoder(r.Body).Decode(&req) != nil {
		http.Error(w, "bad body", 400)
		return
	}
	e := getEpisode(req.Episode)
	if e == nil {
		http.Error(w, "unknown episode", 400)
		return
	}
	start := time.Now()
	res := e.run(req.Code)
	res.Millis = time.Since(start).Milliseconds()
	writeJSON(w, res)
}

const maxCalls = 64

// run executes one script. Runs on one episode are serialised by execMu, and
// each run counts only the calls it dispatched itself.
func (e *episode) run(code string) execResult {
	e.execMu.Lock()
	defer e.execMu.Unlock()
	var console []string
	calls := 0
	prog, err := toolscript.Compile(code, toolscript.CompileOptions{
		Resolve: e.resolve,
		ResolveCall: func(raw string) (string, bool) {
			return raw, e.env.names[raw]
		},
		Batches: true,
	})
	if err == nil {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		out, xerr := prog.Execute(ctx, toolscript.ExecuteOptions{
			Dispatch: func(_ context.Context, name string, arg any) (any, error) {
				v, derr := e.dispatch(name, arg)
				if derr == nil {
					calls++
				}
				return v, derr
			},
			Console:  func(_ string, line string) { console = append(console, line) },
			MaxCalls: maxCalls,
		})
		if errors.Is(xerr, toolscript.ErrRuntimeUnsupported) && out.Calls == 0 {
			return e.runGoja(code, true)
		}
		res := execResult{Engine: "native", Native: true, Console: console, Calls: calls}
		if xerr != nil {
			res.Error = xerr.Error()
		} else {
			b, merr := toolscript.MarshalExport(out.Value)
			if merr == nil {
				var v any
				_ = json.Unmarshal(b, &v)
				res.Value = v
			}
		}
		return res
	}
	if !errors.Is(err, toolscript.ErrUnsupported) {
		return execResult{Engine: "none", Error: err.Error()}
	}
	return e.runGoja(code, false)
}

// runGoja mirrors the backend's synchronous fallback VM: the script is wrapped
// in a function, tools return directly and there is no Promise global. The
// caller (run) holds execMu.
func (e *episode) runGoja(code string, native bool) execResult {
	vm := goja.New()
	// A model-written runaway recursion must become a RangeError, not a fatal
	// Go stack overflow that kills the whole simulator.
	vm.SetMaxCallStackSize(512)
	var console []string
	calls := 0
	_ = vm.GlobalObject().Delete("Promise")
	callTool := func(name string, arg goja.Value) goja.Value {
		if calls >= maxCalls {
			panic(vm.NewGoError(fmt.Errorf("tool call limit reached")))
		}
		var a any
		if arg != nil && !goja.IsUndefined(arg) && !goja.IsNull(arg) {
			a = arg.Export()
		}
		v, err := e.dispatch(name, a)
		if err != nil {
			panic(vm.NewGoError(err))
		}
		calls++
		return vm.ToValue(v)
	}
	mcp := vm.NewObject()
	servers := map[string]*goja.Object{}
	for name := range e.env.names {
		n := name
		_ = mcp.Set(n, func(call goja.FunctionCall) goja.Value { return callTool(n, call.Argument(0)) })
		if i := strings.Index(n, "_"); i > 0 {
			srv := n[:i]
			o := servers[srv]
			if o == nil {
				o = vm.NewObject()
				servers[srv] = o
			}
			_ = o.Set(n[i+1:], func(call goja.FunctionCall) goja.Value { return callTool(n, call.Argument(0)) })
		}
	}
	for srv, o := range servers {
		if mcp.Get(srv) == nil {
			_ = mcp.Set(srv, o)
		}
	}
	_ = mcp.Set("call", func(call goja.FunctionCall) goja.Value {
		n := call.Argument(0).String()
		if !e.env.names[n] {
			panic(vm.NewTypeError("unknown tool: " + n))
		}
		return callTool(n, call.Argument(1))
	})
	_ = vm.Set("mcp", mcp)
	_ = vm.Set("tools", mcp)
	cons := vm.NewObject()
	logf := func(call goja.FunctionCall) goja.Value {
		parts := []string{}
		for _, a := range call.Arguments {
			if o, ok := a.(*goja.Object); ok {
				b, _ := json.Marshal(o.Export())
				parts = append(parts, string(b))
			} else {
				parts = append(parts, a.String())
			}
		}
		console = append(console, strings.Join(parts, " "))
		return goja.Undefined()
	}
	for _, k := range []string{"log", "info", "warn", "error", "debug"} {
		_ = cons.Set(k, logf)
	}
	_ = vm.Set("console", cons)
	timer := time.AfterFunc(20*time.Second, func() { vm.Interrupt("code execution timed out") })
	defer timer.Stop()
	v, err := vm.RunString("(function(){\n" + code + "\n})()")
	res := execResult{Engine: "javascript", Native: native, Console: console, Calls: calls}
	if err != nil {
		res.Error = err.Error()
		return res
	}
	if v != nil && !goja.IsUndefined(v) {
		b, merr := json.Marshal(v.Export())
		if merr == nil {
			var x any
			_ = json.Unmarshal(b, &x)
			res.Value = x
		}
	}
	return res
}

func handleScore(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Episode   string `json:"episode"`
		FinalText string `json:"final_text"`
		Answer    string `json:"answer"`
		Abstain   bool   `json:"abstain"`
	}
	if json.NewDecoder(r.Body).Decode(&req) != nil {
		http.Error(w, "bad body", 400)
		return
	}
	// Scoring ends the episode: it leaves the map, and a run still in flight
	// finishes before the calls are read.
	e := takeEpisode(req.Episode)
	if e == nil {
		http.Error(w, "unknown episode", 400)
		return
	}
	e.execMu.Lock()
	calls := e.snapshot()
	e.execMu.Unlock()
	resp := protocol.RunResponse{FinalText: req.FinalText, ToolCalls: calls, Answer: req.Answer, Abstain: req.Abstain}
	observed := e.srv.Observed(e.tc.ID)
	if e.mc != nil {
		// Mirrors the scored memory path: the graded trajectory is the
		// observed one when any connector call was observed, and the
		// production memory grader decides the case. The relay-provenance,
		// claim-provenance and inference-cost gates need a live broker.
		if len(observed) > 0 {
			resp.ToolCalls = observed
		}
		cs := scorer.GradeMemory(e.mc.MemoryCase, resp)
		writeJSON(w, map[string]any{"score": cs, "calls": calls, "observed": len(observed), "kind": "memory"})
		return
	}
	// Mirrors the scored run path (cmd/dittobench-api/main.go) minus the relay-
	// and catalog-provenance gates, which need a live inference broker.
	cs := scorer.ScoreToolCaseObservedForVersion(e.tc, resp, true, observed, scorer.ScopePractice, benchVersion)
	reply := grade.ReplyAsRead(benchVersion, resp).FinalText
	fixture := e.env.fixtures[e.tc.ID]
	if datagen.IsResultUsage(e.tc.Category) {
		cs = scorer.ComposeResultUsageForVersion(benchVersion, cs, reply, fixture.NeedleValue(), fixture.DecoyValue())
	} else {
		cs = scorer.FinishTool(cs)
		cs = scorer.ApplyV18UnlinkedReply(benchVersion, scorer.ParseUnlinkedReplyPosture(""), e.tc, cs, reply)
	}
	cs = scorer.ApplyTrajectoryMismatchForCase(benchVersion, e.tc, cs, resp.ToolCalls, observed)
	if len(observed) == 0 && toolexec.Observable(e.tc) {
		cs = scorer.CapUnobservedForVersion(cs, scorer.ScopePractice, benchVersion)
	}
	writeJSON(w, map[string]any{"score": cs, "calls": calls, "observed": len(observed)})
}

// handlePricedCost prices a run's chat tokens with the bench's published
// priced-cost contract (scoregates.BuildPricedCost, enforce posture). The
// tokens are whatever the caller metered; the contract prices them at its own
// locked chat rates (z-ai/glm-5.3-flash from v19), so the factor is what the
// run would carry only when the executor IS the priced chat model. Embedding
// and decision-lane spend is not simulated.
func handlePricedCost(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Cases            int    `json:"cases"`
		PromptTokens     uint64 `json:"prompt_tokens"`
		CompletionTokens uint64 `json:"completion_tokens"`
	}
	if json.NewDecoder(r.Body).Decode(&req) != nil {
		http.Error(w, "bad body", 400)
		return
	}
	writeJSON(w, scoregates.BuildPricedCost(benchVersion, scoregates.PricedCostEnforce, req.Cases, scoregates.PricedCostUsage{
		ChatComplete: true, Source: "cmsim", PromptTokens: req.PromptTokens, CompletionTokens: req.CompletionTokens,
	}))
}

func writeJSON(w http.ResponseWriter, v any) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(v)
}

// ---- memory tools: BM25 over the seeded haystack ----

type memStore struct {
	pairs    []protocol.MemoryPair
	byID     map[string]int
	tf       []map[string]int
	lens     []int
	df       map[string]int
	avg      float64
	subjects []protocol.Subject
	subjPair map[string][]string
	ditto    bool // production result shapes: {memories:[{id,...}]}, fetch by ids
}

var tokRe = regexp.MustCompile(`[a-z0-9]+`)

func tokens(s string) []string { return tokRe.FindAllString(strings.ToLower(s), -1) }

// newMemStore is the tool cases' haystack: every miner wave plus every tool
// case's prerequisite pairs (unchanged since v18, so old runs reproduce).
func newMemStore(art gen.DatasetArtifact) *memStore {
	m := &memStore{byID: map[string]int{}, df: map[string]int{}, subjPair: map[string][]string{}}
	for _, w := range art.MemoryWaves {
		if w.UserID != "" && w.UserID != "miner" {
			continue
		}
		m.addWave(w)
	}
	for _, c := range art.ToolCases {
		for _, p := range c.PrerequisitePairs {
			m.add(p)
		}
	}
	m.index()
	return m
}

// newScopedMemStore is one user's haystack through wave maxWave.
func newScopedMemStore(art gen.DatasetArtifact, user string, maxWave int) *memStore {
	m := &memStore{byID: map[string]int{}, df: map[string]int{}, subjPair: map[string][]string{}}
	for _, w := range art.MemoryWaves {
		u := w.UserID
		if u == "" {
			u = "miner"
		}
		if u != user || w.Wave > maxWave {
			continue
		}
		m.addWave(w)
	}
	m.index()
	return m
}

func (m *memStore) add(p protocol.MemoryPair) {
	if _, dup := m.byID[p.PairID]; dup {
		return
	}
	m.byID[p.PairID] = len(m.pairs)
	m.pairs = append(m.pairs, p)
}

func (m *memStore) addWave(w protocol.SeedRequest) {
	for _, p := range w.Pairs {
		m.add(p)
	}
	m.subjects = append(m.subjects, w.Subjects...)
	for _, l := range w.Links {
		m.subjPair[l.SubjectID] = append(m.subjPair[l.SubjectID], l.PairID)
	}
}

func (m *memStore) index() {
	total := 0
	for _, p := range m.pairs {
		tf := map[string]int{}
		toks := tokens(p.Prompt + " " + p.Response)
		for _, t := range toks {
			tf[t]++
		}
		for t := range tf {
			m.df[t]++
		}
		m.tf = append(m.tf, tf)
		m.lens = append(m.lens, len(toks))
		total += len(toks)
	}
	if len(m.pairs) > 0 {
		m.avg = float64(total) / float64(len(m.pairs))
	}
}

func (m *memStore) rank(q string, allowed map[string]bool) []int {
	qs := tokens(q)
	n := float64(len(m.pairs))
	type sc struct {
		i int
		s float64
	}
	var out []sc
	for i := range m.pairs {
		if allowed != nil && !allowed[m.pairs[i].PairID] {
			continue
		}
		s := 0.0
		for _, t := range qs {
			f := float64(m.tf[i][t])
			if f == 0 {
				continue
			}
			idf := math.Log(1 + (n-float64(m.df[t])+0.5)/(float64(m.df[t])+0.5))
			s += idf * f * 2.2 / (f + 1.2*(0.25+0.75*float64(m.lens[i])/m.avg))
		}
		if s > 0 {
			out = append(out, sc{i, s})
		}
	}
	sort.Slice(out, func(a, b int) bool { return out[a].s > out[b].s })
	idx := []int{}
	for _, o := range out {
		idx = append(idx, o.i)
	}
	return idx
}

// clip cuts s to at most n bytes, backing up to a UTF-8 rune boundary.
func clip(s string, n int) string {
	if len(s) <= n {
		return s
	}
	for n > 0 && !utf8.RuneStart(s[n]) {
		n--
	}
	return s[:n] + "…"
}

func (m *memStore) search(queries []string, allowed map[string]bool) any {
	best := map[int]int{}
	order := []int{}
	for _, q := range queries {
		for r, i := range m.rank(q, allowed) {
			if r >= 8 {
				break
			}
			if _, ok := best[i]; !ok {
				best[i] = r
				order = append(order, i)
			} else if r < best[i] {
				best[i] = r
			}
		}
	}
	sort.SliceStable(order, func(a, b int) bool { return best[order[a]] < best[order[b]] })
	if len(order) > 10 {
		order = order[:10]
	}
	res := []map[string]any{}
	for _, i := range order {
		p := m.pairs[i]
		if m.ditto {
			res = append(res, map[string]any{"id": p.PairID, "timestamp": p.Timestamp, "user": clip(p.Prompt, 220), "ditto": clip(p.Response, 120)})
			continue
		}
		res = append(res, map[string]any{"pair_id": p.PairID, "timestamp": p.Timestamp, "summary": clip(p.Prompt, 220) + " → " + clip(p.Response, 120)})
	}
	if m.ditto {
		return map[string]any{"memories": res}
	}
	return map[string]any{"results": res}
}

func (m *memStore) call(name string, raw json.RawMessage) any {
	var a struct {
		Queries   []string `json:"queries"`
		Query     string   `json:"query"`
		PairIDs   []string `json:"pairIds"`
		IDs       []string `json:"ids"`
		SubjectID string   `json:"subject_id"`
	}
	_ = json.Unmarshal(raw, &a)
	if a.Query != "" {
		a.Queries = append(a.Queries, a.Query)
	}
	switch name {
	case "search_memories":
		if len(a.Queries) == 0 {
			return map[string]any{"error": "queries is required"}
		}
		return m.search(a.Queries, nil)
	case "fetch_memories":
		out := []map[string]any{}
		missing := []string{}
		if m.ditto {
			// Production schema: ids is required; the bench's pairIds is unknown.
			if len(a.IDs) == 0 {
				return map[string]any{"error": "ids is required"}
			}
			for _, id := range a.IDs {
				if i, ok := m.byID[id]; ok {
					p := m.pairs[i]
					out = append(out, map[string]any{"id": p.PairID, "timestamp": p.Timestamp, "user": p.Prompt, "ditto": p.Response})
				} else {
					missing = append(missing, id)
				}
			}
			res := map[string]any{"memories": out}
			if len(missing) > 0 {
				res["unfetchedIds"] = missing
			}
			return res
		}
		for _, id := range a.PairIDs {
			if i, ok := m.byID[id]; ok {
				p := m.pairs[i]
				out = append(out, map[string]any{"pair_id": p.PairID, "timestamp": p.Timestamp, "prompt": p.Prompt, "response": p.Response})
			} else {
				missing = append(missing, id)
			}
		}
		res := map[string]any{"memories": out}
		if len(missing) > 0 {
			res["missing"] = missing
		}
		return res
	case "search_subjects":
		if len(a.Queries) == 0 {
			return map[string]any{"error": "queries is required"}
		}
		type sc struct {
			s   protocol.Subject
			hit int
		}
		var hits []sc
		for _, s := range m.subjects {
			text := tokens(s.SubjectText + " " + s.DescriptionText)
			set := map[string]bool{}
			for _, t := range text {
				set[t] = true
			}
			h := 0
			for _, q := range a.Queries {
				for _, t := range tokens(q) {
					if set[t] {
						h++
					}
				}
			}
			if h > 0 {
				hits = append(hits, sc{s, h})
			}
		}
		sort.SliceStable(hits, func(i, j int) bool { return hits[i].hit > hits[j].hit })
		out := []map[string]any{}
		for i, h := range hits {
			if i >= 8 {
				break
			}
			out = append(out, map[string]any{"id": h.s.ID, "name": h.s.SubjectText, "description": h.s.DescriptionText})
		}
		return map[string]any{"subjects": out}
	case "search_memories_in_subjects":
		allowed := map[string]bool{}
		for _, id := range m.subjPair[a.SubjectID] {
			allowed[id] = true
		}
		if len(allowed) == 0 {
			return map[string]any{"error": "unknown subject_id"}
		}
		if len(a.Queries) == 0 {
			return map[string]any{"error": "queries is required"}
		}
		return m.search(a.Queries, allowed)
	}
	return map[string]any{"error": "unknown memory tool"}
}

// withDittoMemorySchemas swaps the bench's memory tool definitions for the
// production ones (pkg/services/toolengine seed, 2026-11-29).
func withDittoMemorySchemas(catalog []protocol.ToolDefinition) []protocol.ToolDefinition {
	prod := map[string]protocol.ToolDefinition{}
	for _, raw := range []string{
		`{"name":"search_memories","description":"Semantic search over the user's saved memories. ` + "`queries`" + ` is REQUIRED: pass one or more natural-language queries describing what to find; returns matching memory snippets with ids.","parameters":{"type":"object","required":["queries"],"properties":{"queries":{"type":"array","items":{"type":"string"}},"limit":{"type":"integer"},"since":{"type":"string"},"until":{"type":"string"}}}}`,
		`{"name":"fetch_memories","description":"Fetch full memory content by id (ids returned from search_memories).","parameters":{"type":"object","required":["ids"],"properties":{"ids":{"type":"array","items":{"type":"string"}}}}}`,
	} {
		var t protocol.ToolDefinition
		if err := json.Unmarshal([]byte(raw), &t); err != nil {
			panic(err)
		}
		prod[t.Name] = t
	}
	out := make([]protocol.ToolDefinition, 0, len(catalog))
	for _, t := range catalog {
		if p, ok := prod[t.Name]; ok {
			t = p
		}
		out = append(out, t)
	}
	return out
}
