package sandbox

import (
	"context"
	"fmt"
	"log"
	"os/exec"
	"strings"
	"sync"
	"time"
)

// agentImageRepository is the only repository this package creates request
// images in. Scorer, generator and base images never carry it, so cleanup that
// is limited to it cannot reach them.
const agentImageRepository = "dittobench-sub"

const agentImagePrefix = agentImageRepository + ":"

const (
	imageRemoveAttempts = 3
	imageRemoveTimeout  = 20 * time.Second
	// AgentImageSweepInterval is also the minimum idle time: an image is removed
	// only when two sweeps in a row find it unused.
	AgentImageSweepInterval = time.Hour
)

// imageRemoveBackoff is a variable only so tests do not wait.
var imageRemoveBackoff = 2 * time.Second

// agentImages tracks the request images this process still needs: from the
// moment a tag is created until its Release. A queued or running job therefore
// never loses its image to the sweep. LocalDocker is copied for scoped runs, so
// it is shared by pointer; nil (a directly constructed LocalDocker) tracks
// nothing.
type agentImages struct {
	mu   sync.Mutex
	held map[string]struct{}
}

func (a *agentImages) hold(ref string) {
	if a == nil {
		return
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.held == nil {
		a.held = map[string]struct{}{}
	}
	a.held[ref] = struct{}{}
}

func (a *agentImages) drop(ref string) {
	if a == nil {
		return
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	delete(a.held, ref)
}

func (a *agentImages) holds(ref string) bool {
	if a == nil {
		return false
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	_, ok := a.held[ref]
	return ok
}

func isDockerImageMissing(output []byte) bool {
	return strings.Contains(strings.ToLower(string(output)), "no such image")
}

// removeImageRef untags one image, retrying a daemon that is briefly busy. It
// never forces: Docker refuses to remove an image a container still uses.
func removeImageRef(ctx context.Context, ref string) error {
	var last error
	for attempt := 1; ; attempt++ {
		attemptCtx, cancel := context.WithTimeout(ctx, imageRemoveTimeout)
		out, err := exec.CommandContext(attemptCtx, "docker", "image", "rm", ref).CombinedOutput()
		cancel()
		if err == nil || isDockerImageMissing(out) {
			return nil
		}
		last = fmt.Errorf("docker image rm %s: %s: %w", ref, strings.TrimSpace(tail(string(out), 400)), err)
		if attempt == imageRemoveAttempts {
			return last
		}
		select {
		case <-ctx.Done():
			return last
		case <-time.After(time.Duration(attempt) * imageRemoveBackoff):
		}
	}
}

// SweepAgentImages removes request images that no job holds and that the
// previous sweep already found unused. It returns the unused images it left in
// place, to pass to the next call. Age is deliberately not used: Docker filters
// on build time, and a job may load an image that was built days ago.
func (d *LocalDocker) SweepAgentImages(ctx context.Context, idle map[string]struct{}) (map[string]struct{}, error) {
	listCtx, cancel := context.WithTimeout(ctx, imageRemoveTimeout)
	defer cancel()
	out, err := exec.CommandContext(listCtx, "docker", "image", "ls",
		"--filter", "reference="+agentImageRepository, "--format", "{{.Repository}}:{{.Tag}}").Output()
	if err != nil {
		return idle, fmt.Errorf("list agent images: %w", err)
	}
	next := map[string]struct{}{}
	for _, ref := range strings.Fields(string(out)) {
		if !strings.HasPrefix(ref, agentImagePrefix) || d.images.holds(ref) {
			continue
		}
		if _, seen := idle[ref]; seen {
			err := removeImageRef(ctx, ref)
			if err == nil {
				log.Printf("sandbox image sweep removed leftover %s", ref)
				continue
			}
			log.Printf("sandbox image sweep could not remove leftover: %v", err)
		}
		next[ref] = struct{}{}
	}
	return next, nil
}

// RunAgentImageSweeper sweeps until ctx ends. A failed sweep is logged and
// tried again at the next interval.
func (d *LocalDocker) RunAgentImageSweeper(ctx context.Context, interval time.Duration) {
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	var idle map[string]struct{}
	for {
		next, err := d.SweepAgentImages(ctx, idle)
		if err != nil {
			log.Printf("sandbox image sweep failed: %v", err)
		}
		idle = next
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}
