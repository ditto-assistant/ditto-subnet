package catalog

import (
	"crypto/sha256"
	"encoding/hex"
	"reflect"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// The snapshot is pinned by hash: a wrong or missing pin fails closed.
func TestV18SnapshotIsHashPinned(t *testing.T) {
	sum := sha256.Sum256(v18SnapshotGzip)
	if got := hex.EncodeToString(sum[:]); got != V18CatalogSnapshotSHA256 {
		t.Fatalf("embedded snapshot sha256 %s, pinned %s", got, V18CatalogSnapshotSHA256)
	}
	if _, err := LoadV18Snapshot(v18SnapshotGzip, V18CatalogSnapshotSHA256); err != nil {
		t.Fatalf("pinned snapshot rejected: %v", err)
	}
	if _, err := LoadV18Snapshot(v18SnapshotGzip, strings.Repeat("0", 64)); err == nil {
		t.Fatal("a snapshot whose hash differs from the pin was accepted")
	}
	if _, err := LoadV18Snapshot(v18SnapshotGzip, ""); err == nil {
		t.Fatal("an unpinned snapshot was accepted")
	}
	snap := v18Snapshot()
	tools := 0
	for _, kit := range snap.Toolkits {
		tools += len(kit.Tools)
	}
	if len(snap.Toolkits) != 1717 || tools != 77948 || len(snap.FirstParty) != 128 {
		t.Fatalf("snapshot holds %d toolkits, %d tools, %d first-party tools", len(snap.Toolkits), tools, len(snap.FirstParty))
	}
}

func TestCatalogSizeIsOneVersionedNumber(t *testing.T) {
	if _, ok := CatalogSizeForVersion(protocol.BenchVersionV17); ok {
		t.Fatal("v17 samples no snapshot menu")
	}
	if size, ok := CatalogSizeForVersion(protocol.BenchVersionV18); !ok || size != (CatalogSize{Min: 1400, Max: 2000}) {
		t.Fatalf("v18 size %+v", size)
	}
	if MaxCatalogTools() != 2000 {
		t.Fatalf("max %d", MaxCatalogTools())
	}
}

func TestV18ConnectorRecognitionIsVersionGated(t *testing.T) {
	if err := V18SnapshotReady(); err != nil {
		t.Fatal(err)
	}
	name := v18Snapshot().Toolkits[0].Tools[0].Slug
	if _, ok := IsConnectorToolForVersion(name, protocol.BenchVersionV18); !ok {
		t.Fatal("snapshot tool not refused at v18")
	}
	if _, ok := IsConnectorToolForVersion(name, protocol.BenchVersionV17); ok {
		t.Fatal("snapshot tool refused below v18")
	}
	if !reflect.DeepEqual(CatalogForSeed(protocol.BenchVersionV17, 9), v16SeededCatalog(9)) {
		t.Fatal("v17 surface moved")
	}
}

// The checked lookup serves every seed's menu inside the contract (it errors
// rather than serving one outside), toolkit schemas are independent copies,
// and the checked connector classification agrees with the unchecked one.
func TestV18CheckedCatalogHoldsTheContract(t *testing.T) {
	size, _ := CatalogSizeForVersion(protocol.BenchVersionV18)
	seeds := 200
	if testing.Short() {
		seeds = 20
	}
	for seed := int64(1); seed <= int64(seeds); seed++ {
		tools, err := CatalogForSeedChecked(protocol.BenchVersionV18, seed)
		if err != nil {
			t.Fatalf("seed %d: %v", seed, err)
		}
		if n := len(tools); n < size.Min || n > size.Max {
			t.Fatalf("seed %d: %d tools outside %d..%d", seed, n, size.Min, size.Max)
		}
	}
	extra := V18ProductionToolsForSeed(3, protocol.BenchVersionV18)
	var kitTools []int
	for i, def := range extra {
		if string(def.Parameters) == string(v18ToolkitSchema) {
			kitTools = append(kitTools, i)
		}
	}
	if len(kitTools) < 2 {
		t.Fatal("seed 3 offers fewer than two toolkit tools")
	}
	extra[kitTools[0]].Parameters[0] = 'X'
	if extra[kitTools[1]].Parameters[0] == 'X' || v18ToolkitSchema[0] == 'X' {
		t.Fatal("toolkit definitions share one mutable schema")
	}
	name := v18Snapshot().Toolkits[0].Tools[0].Slug
	for _, n := range []string{name, "search_web", "slack_post_message", "nonexistent_tool"} {
		app, ok := IsConnectorToolForVersion(n, protocol.BenchVersionV18)
		capp, cok, err := IsConnectorToolForVersionChecked(n, protocol.BenchVersionV18)
		if err != nil || app != capp || ok != cok {
			t.Fatalf("%s: checked (%q %v %v) disagrees with unchecked (%q %v)", n, capp, cok, err, app, ok)
		}
	}
}
