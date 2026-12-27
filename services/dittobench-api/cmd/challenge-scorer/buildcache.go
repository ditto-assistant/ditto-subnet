package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"runtime"
	"sync"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/genrun"
)

// buildCacheSize bounds how many built generators serve keeps across rounds,
// dueling slices, and season batteries: a season's five columns, the public
// default generator, a round's eight columns, and a season battery's
// candidates. A Docker build is tens of seconds to a minute, while a cached
// generation is a single sandboxed run, so binaries are built once and reused
// across rounds and slices (dueling-bench.md section 2, "Who generates").
const buildCacheSize = 48

// maxColumnWorkers caps concurrent column/candidate builds and generations so
// multi-column rounds, dueling slices, and batteries saturate available CPU
// without starving the Docker daemon or hitting build timeouts from host load.
const maxColumnWorkers = 4

func columnConcurrency(items int) int {
	if items <= 1 {
		return 1
	}
	n := runtime.NumCPU()
	if n < 1 {
		n = 1
	}
	if n > maxColumnWorkers {
		n = maxColumnWorkers
	}
	if items < n {
		return items
	}
	return n
}

// firstOriginatingError selects the first real error from a slice of concurrent
// worker errors. When one worker fails and cancels a shared child context,
// earlier-indexed sibling workers may record context.Canceled; preferring a
// non-cancellation error prevents a sibling cancellation from masking the
// originating failure.
func firstOriginatingError(parentCtx context.Context, errs []error) error {
	var firstCancel error
	for _, err := range errs {
		if err == nil {
			continue
		}
		if errors.Is(err, context.Canceled) {
			if firstCancel == nil {
				firstCancel = err
			}
			continue
		}
		return err
	}
	if firstCancel != nil {
		return firstCancel
	}
	return parentCtx.Err()
}

// builtGenerator is one source archive's build. A generator's own failure
// (an archive the contract refuses, a compile error) is recorded in Failure
// and cached like a success: rebuilding the same bytes fails the same way. A
// build timeout is a sandbox fault instead: every dueling generator already
// built inside the same limit to qualify, so a timeout here is host load and
// must never count against it.
type builtGenerator struct {
	Prog genrun.Program
	// TreeSHA256 is the archive's source tree digest (challenge.TreeDigest),
	// the identity a season pins.
	TreeSHA256      string
	Failure         string
	BuildDurationMS int64
}

type cacheEntry struct {
	gen     *builtGenerator
	refs    int
	evicted bool
}

type inflightBuild struct {
	done chan struct{}
	err  error
}

// buildCache keeps built generators by source archive digest, least recently
// used first out. Builds for distinct archives run concurrently without
// holding the cache mutex; duplicate concurrent requests for the same digest
// coalesce onto a single build. Entries are reference-counted so an LRU
// eviction or Close never deletes a binary while a concurrent Generate is
// still using it.
type buildCache struct {
	sb       genrun.Sandbox
	max      int
	runSem   chan struct{}
	mu       sync.Mutex
	closed   bool
	byID     map[string]*cacheEntry
	inflight map[string]*inflightBuild
	lru      []string // least recently used first
}

func newBuildCache(sb genrun.Sandbox, max int) *buildCache {
	if max < 1 {
		max = 1
	}
	return &buildCache{
		sb:       sb,
		max:      max,
		runSem:   make(chan struct{}, columnConcurrency(maxColumnWorkers)),
		byID:     map[string]*cacheEntry{},
		inflight: map[string]*inflightBuild{},
	}
}

// acquireRunSlot bounds host-wide concurrent sandbox builds and generations
// across overlapping dueling slice workers, batteries, and rounds so multiple
// slice workers can overlap network-bound realization I/O without multiplying
// concurrent Docker containers or host CPU/memory pressure.
func (c *buildCache) acquireRunSlot(ctx context.Context) (func(), error) {
	if c == nil || c.runSem == nil {
		return func() {}, nil
	}
	select {
	case c.runSem <- struct{}{}:
		return func() { <-c.runSem }, nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

func (c *buildCache) touch(sum string) {
	for i, id := range c.lru {
		if id == sum {
			c.lru = append(c.lru[:i], c.lru[i+1:]...)
			break
		}
	}
	c.lru = append(c.lru, sum)
}

func (c *buildCache) releaseEntry(entry *cacheEntry) {
	var toClose genrun.Program
	c.mu.Lock()
	entry.refs--
	if entry.refs == 0 && entry.evicted && entry.gen != nil && entry.gen.Prog != nil {
		toClose = entry.gen.Prog
		entry.gen.Prog = nil
	}
	c.mu.Unlock()
	if toClose != nil {
		_ = toClose.Close()
	}
}

// acquire returns the build of raw and a release function that must be called
// once the caller stops using b.Prog. A returned error is never the
// generator's fault: a sandbox failure or a cancelled context.
func (c *buildCache) acquire(ctx context.Context, raw []byte) (*builtGenerator, func(), error) {
	sum := challenge.Digest(raw)
	for {
		c.mu.Lock()
		if c.closed {
			c.mu.Unlock()
			return nil, nil, context.Canceled
		}
		if entry, ok := c.byID[sum]; ok {
			entry.refs++
			c.touch(sum)
			c.mu.Unlock()
			var once sync.Once
			return entry.gen, func() { once.Do(func() { c.releaseEntry(entry) }) }, nil
		}
		if in, ok := c.inflight[sum]; ok {
			c.mu.Unlock()
			select {
			case <-in.done:
			case <-ctx.Done():
				return nil, nil, ctx.Err()
			}
			if in.err != nil {
				return nil, nil, in.err
			}
			continue
		}
		in := &inflightBuild{done: make(chan struct{})}
		c.inflight[sum] = in
		c.mu.Unlock()

		b, err := c.build(ctx, raw)

		var toClose []genrun.Program
		c.mu.Lock()
		delete(c.inflight, sum)
		if err != nil {
			in.err = err
			close(in.done)
			c.mu.Unlock()
			return nil, nil, err
		}
		if c.closed {
			in.err = context.Canceled
			close(in.done)
			c.mu.Unlock()
			if b.Prog != nil {
				_ = b.Prog.Close()
			}
			return nil, nil, context.Canceled
		}
		entry := &cacheEntry{gen: b, refs: 1}
		c.byID[sum] = entry
		c.touch(sum)
		for len(c.lru) > c.max {
			old := c.lru[0]
			c.lru = c.lru[1:]
			if e := c.byID[old]; e != nil {
				e.evicted = true
				if e.refs == 0 && e.gen != nil && e.gen.Prog != nil {
					toClose = append(toClose, e.gen.Prog)
					e.gen.Prog = nil
				}
			}
			delete(c.byID, old)
		}
		close(in.done)
		c.mu.Unlock()

		for _, prog := range toClose {
			_ = prog.Close()
		}
		var once sync.Once
		return entry.gen, func() { once.Do(func() { c.releaseEntry(entry) }) }, nil
	}
}

func (c *buildCache) build(ctx context.Context, raw []byte) (*builtGenerator, error) {
	dir, err := os.MkdirTemp("", "challenge-scorer-src-*")
	if err != nil {
		return nil, fmt.Errorf("%w: %v", genrun.ErrSandbox, err)
	}
	defer os.RemoveAll(dir)
	// The Docker sandbox bind-mounts this directory read-only for an
	// unprivileged container user, which cannot traverse MkdirTemp's 0700.
	if err := os.Chmod(dir, 0o755); err != nil {
		return nil, fmt.Errorf("%w: %v", genrun.ErrSandbox, err)
	}
	info, err := challenge.ExtractArchive(raw, dir)
	if err != nil {
		return &builtGenerator{Failure: "archive: " + err.Error()}, nil
	}
	start := time.Now()
	prog, err := c.sb.Build(ctx, dir)
	durMS := time.Since(start).Milliseconds()
	if err != nil {
		var gerr *genrun.GeneratorError
		if errors.As(err, &gerr) && gerr.Reason == "timeout" {
			return nil, fmt.Errorf("%w: generator build timed out (host load)", genrun.ErrSandbox)
		}
		if errors.As(err, &gerr) {
			return &builtGenerator{TreeSHA256: info.TreeSHA256, Failure: gerr.Error(), BuildDurationMS: durMS}, nil
		}
		return nil, err
	}
	return &builtGenerator{Prog: prog, TreeSHA256: info.TreeSHA256, BuildDurationMS: durMS}, nil
}

// Close releases every unreferenced cached build and marks any in-use build to
// close as soon as its last caller finishes.
func (c *buildCache) Close() {
	var toClose []genrun.Program
	c.mu.Lock()
	c.closed = true
	for _, entry := range c.byID {
		entry.evicted = true
		if entry.refs == 0 && entry.gen != nil && entry.gen.Prog != nil {
			toClose = append(toClose, entry.gen.Prog)
			entry.gen.Prog = nil
		}
	}
	c.byID, c.lru = map[string]*cacheEntry{}, nil
	c.mu.Unlock()
	for _, prog := range toClose {
		_ = prog.Close()
	}
}

// generateValidated runs one request on a built generator and validates the
// pack against it. failure is the generator's own failure (crash, timeout,
// invalid pack); a returned error is the sandbox's or a cancelled context.
func generateValidated(ctx context.Context, prog genrun.Program, req challenge.GenerateRequest) (raw []byte, failure string, err error) {
	raw, err = prog.Generate(ctx, req)
	if err != nil {
		var gerr *genrun.GeneratorError
		if errors.As(err, &gerr) {
			return nil, gerr.Error(), nil
		}
		return nil, "", err
	}
	if r := challenge.ValidateGenerated(raw, req); !r.Valid {
		first := ""
		if len(r.Issues) > 0 {
			first = fmt.Sprintf(", first %s: %s", r.Issues[0].Rule, r.Issues[0].Message)
		}
		return nil, fmt.Sprintf("invalid pack (%d issues%s)", len(r.Issues), first), nil
	}
	return raw, "", nil
}
