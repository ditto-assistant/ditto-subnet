package universe

import (
	"regexp"
	"strconv"
	"testing"
)

// v14RoundRef matches a five-digit round index or a range of them
// ("25944-25963").
var v14RoundRef = regexp.MustCompile(`\b(\d{5})(?:-(\d{5}))?\b`)

// v14CitedRounds returns the distinct round indexes an evidence string
// cites. A range counts every round in it.
func v14CitedRounds(evidence string) map[int]bool {
	out := map[int]bool{}
	for _, m := range v14RoundRef.FindAllStringSubmatch(evidence, -1) {
		lo, _ := strconv.Atoi(m[1])
		hi := lo
		if m[2] != "" {
			hi, _ = strconv.Atoi(m[2])
		}
		for r := lo; r <= hi && r-lo < 1000; r++ {
			out[r] = true
		}
	}
	return out
}

// TestV14FamilyMixPortsNoExcludedShape is the SN-351 guardrail. Nothing new to
// v14 may use a shape the generator evidence rules out, a generator-derived
// mechanic must be admitted on at least three rounds of evidence before it is
// generated, and a carried v13 entry that still uses an excluded shape must
// name the issue replacing it.
func TestV14FamilyMixPortsNoExcludedShape(t *testing.T) {
	for _, e := range V14FamilyMix {
		if e.Shape == "" {
			t.Fatalf("%s has no shape", e.Family)
		}
		excluded, isExcluded := V14ExcludedShapeFor(e.Shape)
		switch e.Origin {
		case V14OriginCarried:
			if e.Status != V14StatusCarried {
				t.Fatalf("%s: carried entry has status %s", e.Family, e.Status)
			}
			if isExcluded && e.Tracking == "" {
				t.Fatalf("%s carries the excluded %s shape (%s) with no replacing issue", e.Family, e.Shape, excluded.Reason)
			}
		case V14OriginStructural:
			if isExcluded {
				t.Fatalf("%s: v14-structural entry uses the excluded %s shape (%s)", e.Family, e.Shape, excluded.Evidence)
			}
			if e.Status != V14StatusPendingPanel && e.Status != V14StatusAdmitted {
				t.Fatalf("%s: v14-structural entry has status %s", e.Family, e.Status)
			}
		case V14OriginGenerator:
			if isExcluded {
				t.Fatalf("%s: generator-derived entry uses the excluded %s shape (%s)", e.Family, e.Shape, excluded.Evidence)
			}
			if e.Status != V14StatusAdmitted {
				t.Fatalf("%s: generator-derived mechanic is generated before it was admitted (status %s)", e.Family, e.Status)
			}
			if n := len(v14CitedRounds(e.Evidence)); n < 3 {
				t.Fatalf("%s: generator-derived admission cites %d distinct rounds, want at least 3: %q", e.Family, n, e.Evidence)
			}
		default:
			t.Fatalf("%s: unknown origin %q", e.Family, e.Origin)
		}
		if e.Status == V14StatusAdmitted && e.Evidence == "" {
			t.Fatalf("%s: admitted with no evidence", e.Family)
		}
	}
	for _, s := range V14ExcludedShapes {
		if s.Reason != "trivial" && s.Reason != "unsolved" {
			t.Fatalf("excluded shape %s has reason %q", s.Shape, s.Reason)
		}
		if s.Evidence == "" {
			t.Fatalf("excluded shape %s cites no evidence", s.Shape)
		}
	}
}

func TestV14FamiliesAwaitingPanelSkipsCarriedEntries(t *testing.T) {
	for _, f := range V14FamiliesAwaitingPanel() {
		e, ok := V14FamilyMixFor(f)
		if !ok || e.Origin == V14OriginCarried || e.Status == V14StatusAdmitted {
			t.Fatalf("%s is not awaiting the panel: %+v", f, e)
		}
	}
}
