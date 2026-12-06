package datagen

import (
	"regexp"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// TestV13RouterKeywordGuardHolds re-runs the N4 router-leak guard over the v13
// surface for the guarded categories.
func TestV13RouterKeywordGuardHolds(t *testing.T) {
	t.Parallel()
	res := map[string]*regexp.Regexp{}
	for _, g := range routerLeakGuard {
		for _, tok := range g.banned {
			if res[tok] == nil {
				res[tok] = regexp.MustCompile(`\b` + regexp.QuoteMeta(tok) + `\b`)
			}
		}
	}
	for seed := int64(1); seed <= 60; seed++ {
		ds, err := GenerateForVersion(seed, 100, protocol.BenchVersionV13)
		if err != nil {
			t.Fatal(err)
		}
		for _, c := range ds.ToolCases {
			g, ok := routerLeakGuard[c.Category]
			if !ok {
				continue
			}
			p := strings.ToLower(c.Prompt)
			for _, tok := range g.banned {
				if res[tok].MatchString(p) {
					t.Fatalf("seed %d: v13 category %q prompt leaks router keyword %q: %q", seed, c.Category, tok, c.Prompt)
				}
			}
		}
	}
}
