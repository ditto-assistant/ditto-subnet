package scorer

import (
	"slices"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Bench v20 scoring floor (scorer-only, no generation contract yet).
//
// V20ScoringFloor gates scorer fixes that change v13+ telemetry or gate values
// and so cannot apply to a bench version that has already scored. Like the
// datagen grading floors (grade.PolicyFloorV15), it exists before any v20
// contract: no version at or above it is advertised or supported today, so
// every v2..v19 report is byte-identical. A future v20 contract inherits it.
const V20ScoringFloor = 20

// InvalidV9IdentityCapabilityTool is the placeholder the harness projection
// writes into a case's Called / Observed calls when the harness echoed a v9
// identity capability the validator never issued. The case itself scores 0;
// the placeholder is a marker, not a tool the harness called.
const InvalidV9IdentityCapabilityTool = "invalid_v9_identity_capability"

// UndeliveredNote is the note an undelivered case carries (memory since #506,
// tool from V20ScoringFloor).
const UndeliveredNote = "no response from harness (error or timeout)"

// MarkToolUndeliveredForVersion marks a tool case whose harness call failed
// or timed out as Undelivered from V20ScoringFloor (#2960). The memory loop
// has done this since #506; the tool loop never did, so a timed-out member of
// a v13 decision twin entered the twin post-pass as a delivered "answer". In
// observe that counted a transport failure as a concordant decision in the
// telemetry #1521 calibrates on; in enforce it would zero the sibling that
// answered. The case keeps its own score (an empty reply already scores 0);
// only sibling comparisons and the model population drop it, exactly as for
// an undelivered memory case. The tool scorers already note a failed call
// (UndeliveredNote), so the note is added only when it is missing. Below the
// floor the case is returned unchanged.
func MarkToolUndeliveredForVersion(benchVersion int, cs protocol.CaseScore, delivered bool) protocol.CaseScore {
	if delivered || benchVersion < V20ScoringFloor {
		return cs
	}
	cs.Undelivered = true
	if !slices.Contains(cs.Notes, UndeliveredNote) {
		cs.Notes = append(cs.Notes, UndeliveredNote)
	}
	return cs
}

// invalidIdentityOnly reports whether a case's Called list is only the
// invalid-identity placeholder, which replaces every projected call when an
// identity capability fails to reverse.
func invalidIdentityOnly(called []string) bool {
	if len(called) == 0 {
		return false
	}
	for _, name := range called {
		if name != InvalidV9IdentityCapabilityTool {
			return false
		}
	}
	return true
}
