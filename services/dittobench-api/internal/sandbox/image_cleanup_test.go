package sandbox

import (
	"bytes"
	"context"
	"log"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// installImageDocker fakes a daemon that lists `images` and fails the first
// `failures` removals with `message`.
func installImageDocker(t *testing.T, images []string, failures int, message string) func() string {
	t.Helper()
	dir := t.TempDir()
	logPath := filepath.Join(dir, "docker.log")
	script := `#!/bin/sh
echo "$@" >> "$FAKE_LOG"
if [ "$1 $2" = "image ls" ]; then cat "$FAKE_IMAGES"; exit 0; fi
if [ "$1 $2" = "image rm" ]; then
  n=$(cat "$FAKE_FAILS"); if [ "$n" -gt 0 ]; then echo $((n-1)) > "$FAKE_FAILS"; echo "$FAKE_MESSAGE" >&2; exit 1; fi
  grep -vxF "$3" "$FAKE_IMAGES" > "$FAKE_IMAGES.new"; mv "$FAKE_IMAGES.new" "$FAKE_IMAGES"
fi
exit 0
`
	write := func(name, body string, mode os.FileMode) string {
		path := filepath.Join(dir, name)
		if err := os.WriteFile(path, []byte(body), mode); err != nil {
			t.Fatal(err)
		}
		return path
	}
	write("docker", script, 0o755)
	t.Setenv("PATH", dir+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("FAKE_LOG", logPath)
	t.Setenv("FAKE_IMAGES", write("images", strings.Join(images, "\n")+"\n", 0o644))
	t.Setenv("FAKE_FAILS", write("fails", string(rune('0'+failures)), 0o644))
	t.Setenv("FAKE_MESSAGE", message)
	previous := imageRemoveBackoff
	imageRemoveBackoff = time.Millisecond
	t.Cleanup(func() { imageRemoveBackoff = previous })
	return func() string {
		body, err := os.ReadFile(logPath)
		if err != nil {
			t.Fatal(err)
		}
		return string(body)
	}
}

func captureLog(t *testing.T) *bytes.Buffer {
	t.Helper()
	var buf bytes.Buffer
	log.SetOutput(&buf)
	t.Cleanup(func() { log.SetOutput(os.Stderr) })
	return &buf
}

func TestReleaseRetriesThenLogsAFailedRemoval(t *testing.T) {
	for _, tc := range []struct {
		name            string
		failures, calls int
		message         string
		logged          bool
	}{
		{"succeeds after a retry", 2, 3, "daemon busy", false},
		{"gives up and logs", 9, 3, "daemon busy", true},
		{"already gone", 9, 1, "Error: No such image: dittobench-sub:a", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			commands := installImageDocker(t, []string{"dittobench-sub:a"}, tc.failures, tc.message)
			logged := captureLog(t)
			(&LocalDocker{}).Release(context.Background(), "dittobench-sub:a")
			if got := strings.Count(commands(), "image rm dittobench-sub:a"); got != tc.calls {
				t.Fatalf("removal attempts = %d, want %d", got, tc.calls)
			}
			if got := strings.Contains(logged.String(), "image cleanup failed"); got != tc.logged {
				t.Fatalf("logged = %v, want %v: %s", got, tc.logged, logged)
			}
			if strings.Contains(commands(), "--force") || strings.Contains(commands(), " -f") {
				t.Fatalf("removal must never be forced: %s", commands())
			}
		})
	}
}

func TestSweepRemovesOnlyAgentImagesIdleForTwoSweeps(t *testing.T) {
	commands := installImageDocker(t, []string{
		"dittobench-sub:leftover", "dittobench-sub:running", "dittobench-sub:released",
		"dittobench-api:latest", "dittobench-subject:latest", "python:3.12",
	}, 0, "")
	captureLog(t)
	docker := &LocalDocker{images: &agentImages{}}
	docker.images.hold("dittobench-sub:running")
	docker.images.hold("dittobench-sub:released")

	idle, err := docker.SweepAgentImages(context.Background(), nil)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(commands(), "image rm") {
		t.Fatalf("the first sweep must only observe: %s", commands())
	}
	docker.images.drop("dittobench-sub:released")
	idle, err = docker.SweepAgentImages(context.Background(), idle)
	if err != nil {
		t.Fatal(err)
	}
	if got := strings.Count(commands(), "image rm"); got != 1 || !strings.Contains(commands(), "image rm dittobench-sub:leftover") {
		t.Fatalf("second sweep commands: %s", commands())
	}
	if _, ok := idle["dittobench-sub:released"]; !ok || len(idle) != 1 {
		t.Fatalf("idle = %v, want only the newly released image", idle)
	}
}

func TestSweepKeepsAnImageDockerRefusesToRemove(t *testing.T) {
	installImageDocker(t, []string{"dittobench-sub:busy"}, 9, "conflict: image is being used by running container")
	logged := captureLog(t)
	idle, err := (&LocalDocker{}).SweepAgentImages(context.Background(), map[string]struct{}{"dittobench-sub:busy": {}})
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := idle["dittobench-sub:busy"]; !ok || !strings.Contains(logged.String(), "could not remove leftover") {
		t.Fatalf("idle = %v, log = %s", idle, logged)
	}
}

func TestScopedCopySharesHeldImages(t *testing.T) {
	installImageDocker(t, nil, 0, "")
	docker := NewLocalDocker()
	docker.images.hold("dittobench-sub:job")
	scoped := *docker
	scoped.Release(context.Background(), "dittobench-sub:job")
	if docker.images.holds("dittobench-sub:job") {
		t.Fatal("a release through a scoped copy must reach the shared tracker")
	}
}
