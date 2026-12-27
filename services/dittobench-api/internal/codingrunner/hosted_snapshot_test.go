package codingrunner

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"
)

func hostedCapsule(t *testing.T, entries []tarEntry, mutate func(*snapshotManifest)) []byte {
	t.Helper()
	files := []snapshotFile{}
	byPath := map[string][]byte{}
	for _, entry := range entries {
		mode := entry.mode
		if mode == 0 {
			mode = 0644
		}
		files = append(files, snapshotFile{Mode: uint32(mode), Path: entry.name, SHA256: sha256Hex(entry.body), SizeBytes: int64(len(entry.body))})
		byPath[entry.name] = entry.body
	}
	slices.SortFunc(files, func(a, b snapshotFile) int {
		return slices.Compare(strings.Split(a.Path, "/"), strings.Split(b.Path, "/"))
	})
	tree, _ := canonicalStruct(files)
	manifest := snapshotManifest{Schema: "dittobench-coding-sanitized-snapshot-v2", Files: files, SourceTreeSHA256: sha256Hex(tree), SnapshotTreeSHA256: sha256Hex(tree), ExcludedRootEntries: []string{}}
	if mutate != nil {
		mutate(&manifest)
	}
	body, _ := canonicalStruct(manifest)
	var result bytes.Buffer
	writer := tar.NewWriter(&result)
	write := func(path string, mode int64, value []byte) {
		if err := writer.WriteHeader(&tar.Header{Name: path, Typeflag: tar.TypeReg, Mode: mode, Size: int64(len(value)), ModTime: time.Unix(0, 0), Format: tar.FormatPAX}); err != nil {
			t.Fatal(err)
		}
		if _, err := writer.Write(value); err != nil {
			t.Fatal(err)
		}
	}
	write("manifest.json", 0600, body)
	for _, file := range files {
		write("workspace/"+file.Path, int64(file.Mode), byPath[file.Path])
	}
	if err := writer.Close(); err != nil {
		t.Fatal(err)
	}
	for result.Len()%10240 != 0 {
		result.WriteByte(0)
	}
	return result.Bytes()
}

func TestHostedSnapshotUsesPythonPathOrderingAndRedactsDiagnostics(t *testing.T) {
	capsule := hostedCapsule(t, []tarEntry{
		{name: "a.txt", body: []byte("PRIVATE_MARKER")},
		{name: "a/child", body: []byte("child")},
		{name: "dir/" + strings.Repeat("long", 28) + ".py", mode: 0755, body: []byte("long path")},
	}, nil)
	compiled, err := CompileHostedSnapshot(t.Context(), capsule, sha256Hex(capsule), DefaultLimits())
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(fmt.Sprintf("%v %+v %#v", compiled, compiled, compiled), "PRIVATE_MARKER") {
		t.Fatal("snapshot diagnostics leaked")
	}
	if _, err := json.Marshal(compiled); err == nil {
		t.Fatal("snapshot serialized")
	}
	second, err := CompileHostedSnapshot(t.Context(), capsule, sha256Hex(capsule), DefaultLimits())
	if err != nil || !bytes.Equal(compiled.Bundle, second.Bundle) {
		t.Fatal("projection is not deterministic")
	}
}

func TestHostedSnapshotRejectsDriftForbiddenFilesAndTrailers(t *testing.T) {
	base := []tarEntry{{name: "file.txt", body: []byte("private")}}
	for _, name := range []string{"../outside", ".git/config", "node_modules/module.js", "a/.env.secret", "target/main"} {
		capsule := hostedCapsule(t, []tarEntry{{name: name, body: []byte("PRIVATE_MARKER")}}, nil)
		if _, err := CompileHostedSnapshot(t.Context(), capsule, sha256Hex(capsule), DefaultLimits()); err != ErrHostedSnapshot {
			t.Fatal("unsafe path accepted")
		}
	}
	for _, mutate := range []func(*snapshotManifest){
		func(m *snapshotManifest) { m.SourceTreeSHA256 = strings.Repeat("a", 64) },
		func(m *snapshotManifest) { m.Files[0].SHA256 = strings.Repeat("b", 64) },
		func(m *snapshotManifest) { m.Files[0].Mode = 0600 },
		func(m *snapshotManifest) { m.ExcludedRootEntries = []string{"secret"} },
	} {
		capsule := hostedCapsule(t, base, mutate)
		if _, err := CompileHostedSnapshot(t.Context(), capsule, sha256Hex(capsule), DefaultLimits()); err != ErrHostedSnapshot {
			t.Fatal("manifest drift accepted")
		}
	}
	capsule := hostedCapsule(t, base, nil)
	if _, err := CompileHostedSnapshot(t.Context(), capsule, strings.Repeat("d", 64), DefaultLimits()); err != ErrHostedSnapshot {
		t.Fatal("wrong object accepted")
	}
	capsule[len(capsule)-1] = 1
	if _, err := CompileHostedSnapshot(t.Context(), capsule, sha256Hex(capsule), DefaultLimits()); err != ErrHostedSnapshot {
		t.Fatal("nonzero trailer accepted")
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err := CompileHostedSnapshot(ctx, capsule, sha256Hex(capsule), DefaultLimits()); err != ErrHostedSnapshot {
		t.Fatal("cancelled conversion accepted")
	}
}

func readPrivateFixture(path string, maximum int64) ([]byte, error) {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, ErrHostedSnapshot
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Size() > maximum {
		return nil, ErrHostedSnapshot
	}
	body, err := io.ReadAll(io.LimitReader(file, maximum+1))
	if err != nil || int64(len(body)) > maximum {
		return nil, ErrHostedSnapshot
	}
	return body, nil
}
