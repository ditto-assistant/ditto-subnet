package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/genrun"
)

const testHotkey = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"

func TestParseAgentFlag(t *testing.T) {
	got, err := parseAgentFlag("a1=http://h:1/,owner=o9,champion")
	if err != nil || got.ID != "a1" || got.URL != "http://h:1" || got.Owner != "o9" || !got.Champion {
		t.Fatalf("%+v %v", got, err)
	}
	if _, err := parseAgentFlag("nourl"); err == nil {
		t.Fatal("missing url accepted")
	}
	for _, bad := range []string{"a=/", "a=h:1", "a=ftp://h", "a=http://h,owner="} {
		if _, err := parseAgentFlag(bad); err == nil {
			t.Errorf("accepted %q", bad)
		}
	}
	if _, err := parseAgentFlag("a=http://h,bogus"); err == nil {
		t.Fatal("unknown option accepted")
	}
}

// generatorArchive packages a generator that emits the reference pack bound to
// its request (or, with crash, exits non-zero), vendored like an upload.
func generatorArchive(t *testing.T, crash bool) []byte {
	t.Helper()
	return generatorArchiveWith(t, crash, "")
}

// versionAwareArchive declares the newest pack grading policy each request
// accepts.
func versionAwareArchive(t *testing.T) []byte {
	t.Helper()
	return generatorArchiveWith(t, false, "p.GradingBenchVersion = req.NewestAccepted(nil)")
}

func generatorArchiveWith(t *testing.T, crash bool, extra string) []byte {
	t.Helper()
	datagen, err := filepath.Abs("../../../../research/dittobench-datagen")
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	body := `package main

import (
	"encoding/json"
	"os"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
)

func main() {
	var req challenge.GenerateRequest
	if err := json.NewDecoder(os.Stdin).Decode(&req); err != nil || CRASH {
		os.Exit(3)
	}
	p := challenge.ReferencePack(req.SeedInt64(), req.MinerHotkey)
	p.Generator.Seed = req.Seed
	EXTRA
	_ = json.NewEncoder(os.Stdout).Encode(p)
}
`
	body = strings.Replace(body, "CRASH", fmt.Sprint(crash), 1)
	body = strings.Replace(body, "EXTRA", extra, 1)
	gomod := "module example.com/gen\n\ngo 1.23\n\nrequire github.com/ditto-assistant/dittobench-datagen v0.0.0\n\nreplace github.com/ditto-assistant/dittobench-datagen => " + datagen + "\n"
	for name, data := range map[string]string{"main.go": body, "go.mod": gomod} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(data), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	raw, _, err := genrun.PackDir(context.Background(), dir)
	if err != nil {
		t.Fatal(err)
	}
	return raw
}

type fakePlatform struct {
	*httptest.Server
	posted []resultRequest
	faults []faultReport
	work   []*workItem
}

func newFakePlatform(t *testing.T, work ...*workItem) *fakePlatform {
	t.Helper()
	fp := &fakePlatform{work: work}
	fp.Server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer secret-token" {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		switch r.URL.Path {
		case "/api/v1/generator-scorer/work":
			var next *workItem
			if len(fp.work) > 0 {
				next, fp.work = fp.work[0], fp.work[1:]
			}
			_ = json.NewEncoder(w).Encode(workResponse{Work: next})
		case "/api/v1/generator-scorer/results":
			var res resultRequest
			_ = json.NewDecoder(r.Body).Decode(&res)
			fp.posted = append(fp.posted, res)
		case "/api/v1/generator-scorer/fault":
			var f faultReport
			_ = json.NewDecoder(r.Body).Decode(&f)
			fp.faults = append(fp.faults, f)
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(fp.Close)
	return fp
}

func (fp *fakePlatform) client() *platformClient {
	return &platformClient{base: fp.URL, token: "secret-token", http: fp.Client()}
}

func work(raw []byte, seeds ...string) *workItem {
	return &workItem{
		LeaseID: "lease-1", RunID: "run-1", SubmissionID: "sub-1", MinerHotkey: testHotkey,
		SourceSHA256: challenge.Digest(raw), SourceBase64: base64.StdEncoding.EncodeToString(raw),
		Seeds: seeds, ProbeSeed: challenge.SeedFromInt64(1000), CasesPerSeed: 16,
	}
}

func TestProcessOneRefusesMismatchedPin(t *testing.T) {
	raw := generatorArchive(t, false)
	item := work(raw, challenge.SeedFromInt64(1))
	item.SourceSHA256 = strings.Repeat("0", 64)
	fp := newFakePlatform(t, item)
	if _, err := processOne(context.Background(), fp.client(), genrun.Local{}); err == nil || len(fp.posted) != 0 {
		t.Fatalf("mismatched pin evaluated: err=%v posted=%d", err, len(fp.posted))
	}
}

func TestProcessOneReportsBadArchivesAsBuildFailures(t *testing.T) {
	raw := []byte("not a gzip archive")
	fp := newFakePlatform(t, work(raw, challenge.SeedFromInt64(1)))
	if _, err := processOne(context.Background(), fp.client(), genrun.Local{}); err != nil {
		t.Fatal(err)
	}
	if got := fp.posted[0]; got.Build.OK || !strings.HasPrefix(got.Build.Error, "archive:") || len(got.Seeds) != 0 {
		t.Fatalf("bad archive: %+v", got)
	}
}

func TestProcessOneReportsSandboxFailuresAsFaults(t *testing.T) {
	raw := generatorArchive(t, false)
	fp := newFakePlatform(t, work(raw, challenge.SeedFromInt64(1)))
	_, err := processOne(context.Background(), fp.client(), genrun.Docker{Binary: "/nonexistent/docker"})
	if !errors.Is(err, genrun.ErrSandbox) || len(fp.posted) != 0 {
		t.Fatalf("sandbox failure: err=%v posted=%d", err, len(fp.posted))
	}
	if len(fp.faults) != 1 || fp.faults[0].ErrorKind != "sandbox" || fp.faults[0].RunID != "run-1" || fp.faults[0].Work != "qualification" {
		t.Fatalf("sandbox fault report: %+v", fp.faults)
	}
}

func TestProcessOneDoesNotReportCancellation(t *testing.T) {
	fp := newFakePlatform(t)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	err := reportFault(ctx, fp.client(), faultReport{Work: "qualification", LeaseID: "lease-1"}, genrun.ErrSandbox)
	if !errors.Is(err, genrun.ErrSandbox) || len(fp.faults) != 0 {
		t.Fatalf("a stopping scorer must not report: err=%v faults=%d", err, len(fp.faults))
	}
}

// Draining waits for an in-flight request and prevents a qualification claim.
func TestServeDrainFinishesCurrentWorkBeforeExit(t *testing.T) {
	t.Setenv(tokenEnv, "test-token")
	entered := make(chan struct{})
	release := make(chan struct{})
	requests := make(chan string, 2)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		requests <- r.URL.Path
		close(entered)
		select {
		case <-release:
			fmt.Fprint(w, `{"work":null}`)
		case <-r.Context().Done():
			t.Error("drain cancelled the in-flight request")
		}
	}))
	defer srv.Close()
	drain, stopDrain := context.WithCancel(context.Background())
	defer stopDrain()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() {
		done <- serveWithDrain(ctx, drain, []string{"-platform", srv.URL, "-insecure-platform", "-slice-workers", "0"})
	}()
	<-entered
	stopDrain()
	select {
	case <-done:
		t.Fatal("drain exited before work finished")
	case <-time.After(20 * time.Millisecond):
	}
	close(release)
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if path := <-requests; path != "/api/v1/generator-scorer/round-work" {
		t.Fatal(path)
	}
	select {
	case path := <-requests:
		t.Fatalf("claimed more work after drain: %s", path)
	default:
	}
}

// A blocked round or battery cycle on the main loop must not block the
// dedicated dueling-slice worker from polling work_kind=slice concurrently,
// while still advertising both dueling_work_kinds on the heartbeat.
func TestServeRunsSlicesConcurrentlyWhileRoundBlocks(t *testing.T) {
	t.Setenv(tokenEnv, "test-token")
	roundEntered := make(chan struct{})
	sliceObserved := make(chan struct{})
	releaseRound := make(chan struct{})
	var roundOnce, sliceOnce int
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/generator-scorer/round-work":
			if roundOnce == 0 {
				roundOnce++
				close(roundEntered)
				<-releaseRound
			}
			fmt.Fprint(w, `{"work":null}`)
		case duelingWorkPath:
			if r.URL.Query().Get("work_kind") == "slice" {
				if got := r.URL.Query().Get("dueling_work_kinds"); got != duelingWorkKinds {
					t.Errorf("dueling_work_kinds = %q, want %q", got, duelingWorkKinds)
				}
				if sliceOnce == 0 {
					sliceOnce++
					close(sliceObserved)
				}
			}
			fmt.Fprint(w, `{"work":null}`)
		default:
			fmt.Fprint(w, `{"work":null}`)
		}
	}))
	defer srv.Close()
	drain, stopDrain := context.WithCancel(context.Background())
	defer stopDrain()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() {
		done <- serveWithDrain(ctx, drain, []string{
			"-platform", srv.URL, "-insecure-platform",
			"-slice-workers", "1", "-slice-interval", "10ms", "-interval", "10ms",
		})
	}()
	<-roundEntered
	select {
	case <-sliceObserved:
	case <-time.After(2 * time.Second):
		close(releaseRound)
		t.Fatal("dedicated slice worker was blocked by in-flight round request")
	}
	stopDrain()
	close(releaseRound)
	if err := <-done; err != nil {
		t.Fatal(err)
	}
}

// Default serve runs 2 dedicated dueling-slice workers concurrently so two
// slice builds overlap network-bound realization I/O instead of serializing
// behind a single in-flight slice request.
func TestServeDefaultRunsTwoSliceWorkersConcurrently(t *testing.T) {
	t.Setenv(tokenEnv, "test-token")
	twoInFlight := make(chan struct{})
	releaseSlices := make(chan struct{})
	var mu sync.Mutex
	inFlight := 0
	maxInFlight := 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == duelingWorkPath && r.URL.Query().Get("work_kind") == "slice" {
			mu.Lock()
			inFlight++
			if inFlight > maxInFlight {
				maxInFlight = inFlight
			}
			firstTwo := inFlight == 2
			mu.Unlock()
			if firstTwo {
				select {
				case <-twoInFlight:
				default:
					close(twoInFlight)
				}
			}
			select {
			case <-releaseSlices:
			case <-r.Context().Done():
			}
			mu.Lock()
			inFlight--
			mu.Unlock()
		}
		fmt.Fprint(w, `{"work":null}`)
	}))
	defer srv.Close()
	drain, stopDrain := context.WithCancel(context.Background())
	defer stopDrain()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() {
		done <- serveWithDrain(ctx, drain, []string{
			"-platform", srv.URL, "-insecure-platform",
			"-slice-interval", "10ms", "-interval", "10ms",
		})
	}()
	select {
	case <-twoInFlight:
	case <-time.After(2 * time.Second):
		stopDrain()
		close(releaseSlices)
		t.Fatalf("expected 2 concurrent slice workers by default, max in-flight=%d", maxInFlight)
	}
	stopDrain()
	close(releaseSlices)
	if err := <-done; err != nil {
		t.Fatal(err)
	}
}

func TestBuildCacheAcquireRunSlotEnforcesSharedCeiling(t *testing.T) {
	cache := newBuildCache(genrun.Local{}, 4)
	defer cache.Close()
	capSlots := cap(cache.runSem)
	if capSlots < 1 || capSlots > maxColumnWorkers {
		t.Fatalf("runSem cap = %d, want 1..%d", capSlots, maxColumnWorkers)
	}
	releases := make([]func(), 0, capSlots)
	for i := 0; i < capSlots; i++ {
		rel, err := cache.acquireRunSlot(context.Background())
		if err != nil {
			t.Fatalf("acquire slot %d: %v", i, err)
		}
		releases = append(releases, rel)
	}
	shortCtx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	if _, err := cache.acquireRunSlot(shortCtx); err == nil {
		t.Fatal("expected acquireRunSlot to block once host-wide semaphore is full")
	}
	releases[0]()
	rel, err := cache.acquireRunSlot(context.Background())
	if err != nil {
		t.Fatalf("acquire after release: %v", err)
	}
	rel()
	for _, r := range releases[1:] {
		r()
	}
}
