package astfp

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// writeCrate materializes {relpath: source} under a fresh temp dir and returns it.
func writeCrate(t *testing.T, files map[string]string) string {
	t.Helper()
	dir := t.TempDir()
	for rel, body := range files {
		p := filepath.Join(dir, rel)
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	return dir
}

// jaccard of two fingerprints' bottom-k sketches (exact here, sets are small).
func jaccard(a, b *protocol.CodeFingerprint) float64 {
	if a == nil || b == nil {
		return 0
	}
	sa := map[string]struct{}{}
	for _, x := range a.M {
		sa[x] = struct{}{}
	}
	inter, union := 0, len(sa)
	for _, x := range b.M {
		if _, ok := sa[x]; ok {
			inter++
		} else {
			union++
		}
	}
	if union == 0 {
		return 0
	}
	return float64(inter) / float64(union)
}

const origCrate = `
fn add(a: i64, b: i64) -> i64 {
    let sum = a + b;
    sum * 2
}

fn greet(name: &str) -> String {
    let msg = format!("hello {}", name);
    msg
}

struct Point { x: i64, y: i64 }

impl Point {
    fn norm(&self) -> i64 {
        self.x * self.x + self.y * self.y
    }
}
`

func TestFromDir_ReformatInvisible(t *testing.T) {
	// Same program run through a formatter: collapsed whitespace, different
	// indentation, braces moved. Structural stream unchanged.
	reformatted := "fn add(a:i64,b:i64)->i64{let sum=a+b;sum*2}\n" +
		"fn greet(name:&str)->String{let msg=format!(\"hello {}\",name);msg}\n" +
		"struct Point{x:i64,y:i64}\n" +
		"impl Point{fn norm(&self)->i64{self.x*self.x+self.y*self.y}}\n"
	ctx := context.Background()
	a := FromDir(ctx, writeCrate(t, map[string]string{"src/lib.rs": origCrate}))
	b := FromDir(ctx, writeCrate(t, map[string]string{"src/lib.rs": reformatted}))
	if j := jaccard(a, b); j != 1.0 {
		t.Fatalf("reformatting should be invisible, jaccard=%v", j)
	}
}

func TestFromDir_DeepNestingDoesNotCrash(t *testing.T) {
	// Regression: a millions-deep nested expression used to be walked recursively
	// and blew the goroutine stack — a `fatal error: stack overflow` that recover
	// cannot catch, killing the whole scorer process. The walk is now iterative and
	// bounded by maxNodesPerFile, so this must return (nil or a sketch) rather than
	// crash the test binary. The file stays just under maxFileBytes so readCapped
	// accepts it; its depth is well past the old recursive crash threshold.
	const depth = 3_000_000 // ~6 MB of parens, < 8 MiB cap, > recursion crash point
	var b strings.Builder
	b.Grow(2*depth + 32)
	b.WriteString("fn f() -> i64 {\n")
	b.WriteString(strings.Repeat("(", depth))
	b.WriteString("0")
	b.WriteString(strings.Repeat(")", depth))
	b.WriteString("\n}\n")
	dir := writeCrate(t, map[string]string{"src/deep.rs": b.String()})
	// The assertion is simply that this returns; a crash aborts the test binary.
	_ = FromDir(context.Background(), dir)
}

func TestFromDir_CancelledCtxReturnsNil(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel() // already cancelled before the walk starts
	dir := writeCrate(t, map[string]string{"src/lib.rs": origCrate})
	if fp := FromDir(ctx, dir); fp != nil {
		t.Fatalf("cancelled ctx should yield nil, got %+v", fp)
	}
}

// parityFixture is mirrored byte-for-byte in Platform's
// test_structural_fingerprint.py. Platform computes this sketch at upload, so
// the two implementations must agree; change both or neither.
var parityFixture = map[string]string{
	"src/main.rs": "use std::io;\nfn main() {\n    let r#type = \"q\\\"s\";\n    match r#type.len() { 0 => println!(\"empty\"), n => println!(\"{}\", n + 1) }\n}\n" +
		"struct Pair<T> { a: T, b: T }\nimpl<T: Copy> Pair<T> { fn swap(&self) -> Self { Pair { a: self.b, b: self.a } } }\n",
	"agent/run.py": "# comment\nimport os\n\ndef run(x):\n    return x == 1 and 'a' or \"b\" \xff İd ٣٤ ?? :: \x1c\n",
	"web/app.ts":   "const a = `t ${x}`; let b = a?.c ?? 1_000.5e3; /* open",
	"tool.sh":      "#!/bin/sh\necho 'x'\n",
	"README.md":    "not source",
	"Dockerfile":   "FROM scratch\n",
}

const parityFixtureDigest = "f965993f10fcb6c650a7bd23c1e71382113f6034d51d77b8bab15e64acaf593b"

func TestFromDirMatchesPlatformParityFixture(t *testing.T) {
	dir := t.TempDir()
	for name, body := range parityFixture {
		path := filepath.Join(dir, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	fp := FromDir(context.Background(), dir)
	if fp == nil {
		t.Fatal("parity fixture produced no fingerprint")
	}
	sum := sha256.Sum256([]byte(fmt.Sprintf("%d:%d:%d:%s", fp.V, fp.K, fp.Card, strings.Join(fp.M, ","))))
	if got := hex.EncodeToString(sum[:]); got != parityFixtureDigest {
		t.Fatalf("parity digest = %s (card %d), want %s", got, fp.Card, parityFixtureDigest)
	}
}
