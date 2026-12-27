package universe

import (
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// v14RoleMember is one rendered role-family member with its group draw.
type v14RoleMember struct {
	seed    int64
	group   int
	g       v13Group
	base    v13Member
	counter v13Member
}

// v14RoleMembers draws every group of a 36-case v14 request (the full cycle)
// and returns the members of the two v14 role families.
func v14RoleMembers(seed int64) []v14RoleMember {
	schema := generateV13Schema(seed)
	d := newV13Draws(seed, "business", protocol.BenchVersionV14)
	var out []v14RoleMember
	for group := 0; group < len(V14Families); group++ {
		g := d.drawGroup(group)
		if g.Family != V14FamilyHolderVsActor && g.Family != V14FamilyIdentityJoin {
			continue
		}
		out = append(out, v14RoleMember{
			seed: seed, group: group, g: g,
			base:    renderV13Member(d, schema, group, 0, g, false),
			counter: renderV13Member(d, schema, group, 0, g, true),
		})
	}
	return out
}

// TestV14RoleSlotKeepsV13Cycle: v13 keeps its seven-family cycle at every
// group, and v14 changes only the role-slot positions.
func TestV14RoleSlotKeepsV13Cycle(t *testing.T) {
	roles := map[int]bool{}
	for _, slot := range v14RoleSlots {
		roles[slot] = true
	}
	counts := map[V13Family]int{}
	for seed := int64(1); seed <= 60; seed++ {
		v13 := newV13Draws(seed, "business", protocol.BenchVersionV13)
		v14 := newV13Draws(seed, "business", protocol.BenchVersionV14)
		seen := map[V13Family]bool{}
		for group := 0; group < 2*len(V14Families); group++ {
			if got := v13.family(group); got != V13Families[group%len(V13Families)] {
				t.Fatalf("seed %d group %d: v13 family moved to %s", seed, group, got)
			}
			f := v14.family(group)
			if got := V13FamilyOfVersion(seed, 4*group, protocol.BenchVersionV14); got != f {
				t.Fatalf("seed %d group %d: provenance family %s, draw family %s", seed, group, got, f)
			}
			slot := group % len(V14Families)
			// Non-role slots keep their family up to the temporal-slot
			// permutation (V14TemporalFamily, SN-355/SN-358).
			if !roles[slot] && f != V14TemporalFamily(seed, V14Families[slot]) {
				t.Fatalf("seed %d group %d: non-role slot moved to %s", seed, group, f)
			}
			if group < len(V14Families) {
				seen[f] = true
			}
		}
		if len(seen) != len(V14Families) {
			t.Fatalf("seed %d: a 36-case v14 request covers %d families, want %d", seed, len(seen), len(V14Families))
		}
		// The full profile spends four business groups: the fourth is the
		// role slot.
		counts[v14.family(3)]++
	}
	for _, f := range v14RoleFamilies {
		if counts[f] < 10 {
			t.Fatalf("role family %s fills the full-profile role slot on only %d/60 seeds", f, counts[f])
		}
	}
}

func TestV14RoleFamiliesCounterfactualChangesExactlyOneRecord(t *testing.T) {
	for seed := int64(1); seed <= 40; seed++ {
		for _, rm := range v14RoleMembers(seed) {
			changed := 0
			for i := range rm.base.Records {
				if rm.base.Records[i] != rm.counter.Records[i] {
					changed++
				}
			}
			if changed != 1 {
				t.Fatalf("seed %d %s: counterfactual changed %d records\nbase=%q\ncounter=%q", seed, rm.g.Family, changed, rm.base.Records, rm.counter.Records)
			}
			if rm.base.DecoyClause != rm.counter.DecoyClause || rm.base.Question != rm.counter.Question {
				t.Fatalf("seed %d %s: counterfactual moved the decoy clause or the question", seed, rm.g.Family)
			}
			if rm.base.Expected == rm.counter.Expected {
				t.Fatalf("seed %d %s: counterfactual kept the answer %q", seed, rm.g.Family, rm.base.Expected)
			}
		}
	}
}

// foldV14Holder is the independent holder oracle: link handovers giver to
// recipient and return the one person who receives the item and never gives
// it on.
func foldV14Holder(t *testing.T, events []v14Handover) string {
	t.Helper()
	gives, receives := map[string]int{}, map[string]int{}
	for _, ev := range events {
		if ev.Giver == "" {
			continue
		}
		gives[ev.Giver]++
		receives[ev.Recipient]++
	}
	var ends []string
	for p := range receives {
		if gives[p] == 0 {
			ends = append(ends, p)
		}
	}
	if len(ends) != 1 {
		t.Fatalf("custody chain has %d holders %v, want exactly one", len(ends), ends)
	}
	return ends[0]
}

// parseV14Directory reads a rendered directory record into handle -> name.
func parseV14Directory(t *testing.T, rec string) map[string]string {
	t.Helper()
	body := rec[strings.Index(rec, ": ")+2:]
	body = strings.TrimSuffix(body, ".")
	out := map[string]string{}
	for _, part := range strings.Split(body, "; ") {
		var handle, name string
		switch {
		case strings.Contains(part, " belongs to "):
			kv := strings.SplitN(part, " belongs to ", 2)
			handle, name = kv[0], kv[1]
		case strings.Contains(part, " uses "):
			kv := strings.SplitN(part, " uses ", 2)
			name, handle = kv[0], kv[1]
		case strings.Contains(part, " is "):
			kv := strings.SplitN(part, " is ", 2)
			handle, name = kv[0], kv[1]
		default:
			t.Fatalf("unparsed directory entry %q", part)
		}
		if _, dup := out[handle]; dup {
			t.Fatalf("directory binds %s twice: %q", handle, rec)
		}
		out[handle] = name
	}
	return out
}

// names2 returns the group's people in draw order.
func names2(rm v14RoleMember) [4]string { return rm.g.People }

// v14Bounded reports whether value occurs in text not followed by a letter.
func v14Bounded(text, value string) bool {
	for i := 0; ; {
		j := strings.Index(text[i:], value)
		if j < 0 {
			return false
		}
		end := i + j + len(value)
		if end == len(text) || !(text[end] >= 'a' && text[end] <= 'z' || text[end] >= 'A' && text[end] <= 'Z') {
			return true
		}
		i += j + 1
	}
}

func v14EditDistance(a, b string) int {
	prev := make([]int, len(b)+1)
	for j := range prev {
		prev[j] = j
	}
	for i := 1; i <= len(a); i++ {
		cur := make([]int, len(b)+1)
		cur[0] = i
		for j := 1; j <= len(b); j++ {
			cost := 1
			if a[i-1] == b[j-1] {
				cost = 0
			}
			cur[j] = min(prev[j]+1, cur[j-1]+1, prev[j-1]+cost)
		}
		prev = cur
	}
	return prev[len(b)]
}
