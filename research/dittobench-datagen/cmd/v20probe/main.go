// Command v20probe is the Go half of the bench v20 generalization prototype
// (docs/bench-v20-generalization.md). It never generates or scores live work:
// it validates a challenge pack with the production pack contract and grades
// offline answers with the production memory grader, so the Python prototype
// in scripts/v20probe measures gaps on the exact grading path.
//
//	v20probe validate PACK.json             # challenge.ValidateBytes summary
//	v20probe grade PACK.json ANSWERS.json   # per-case grade.Memory scores
//
// ANSWERS.json is {"<case id>": "<answer text>", ...}. A missing case is
// graded as an empty answer. Output is JSON on stdout.
package main

import (
	"encoding/json"
	"fmt"
	"os"
	"sort"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func main() {
	if len(os.Args) < 3 {
		fmt.Fprintln(os.Stderr, "usage: v20probe validate PACK | grade PACK ANSWERS")
		os.Exit(2)
	}
	switch os.Args[1] {
	case "validate":
		os.Exit(validate(os.Args[2]))
	case "grade":
		if len(os.Args) < 4 {
			fmt.Fprintln(os.Stderr, "usage: v20probe grade PACK ANSWERS")
			os.Exit(2)
		}
		os.Exit(gradeAnswers(os.Args[2], os.Args[3]))
	default:
		fmt.Fprintf(os.Stderr, "unknown subcommand %q\n", os.Args[1])
		os.Exit(2)
	}
}

type validateOut struct {
	Valid      bool           `json:"valid"`
	CaseCount  int            `json:"case_count"`
	PairCount  int            `json:"pair_count"`
	IssueRules map[string]int `json:"issue_rules"`
	// BadCases lists every case id with at least one issue, so the rewriter
	// can drop exactly those cases and fall back to the original for them.
	BadCases []string          `json:"bad_cases"`
	Issues   []challenge.Issue `json:"issues,omitempty"`
}

func validate(path string) int {
	raw, err := os.ReadFile(path)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 1
	}
	r := challenge.ValidateBytes(raw)
	out := validateOut{Valid: r.Valid, CaseCount: r.CaseCount, PairCount: r.PairCount, IssueRules: map[string]int{}}
	bad := map[string]bool{}
	for _, is := range r.Issues {
		out.IssueRules[is.Rule]++
		if is.CaseID != "" {
			bad[is.CaseID] = true
		}
	}
	for id := range bad {
		out.BadCases = append(out.BadCases, id)
	}
	sort.Strings(out.BadCases)
	if len(r.Issues) <= 40 {
		out.Issues = r.Issues
	} else {
		out.Issues = r.Issues[:40]
	}
	return emit(out)
}

type gradeOut struct {
	Cases map[string]float64 `json:"cases"`
	Mean  float64            `json:"mean"`
	// Solved counts cases at or above the round solve threshold (0.5).
	Solved int `json:"solved"`
	N      int `json:"n"`
}

func gradeAnswers(packPath, answersPath string) int {
	raw, err := os.ReadFile(packPath)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 1
	}
	p, err := challenge.Decode(raw)
	if err != nil {
		fmt.Fprintln(os.Stderr, "decode pack:", err)
		return 1
	}
	answers := map[string]string{}
	if b, err := os.ReadFile(answersPath); err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 1
	} else if err := json.Unmarshal(b, &answers); err != nil {
		fmt.Fprintln(os.Stderr, "decode answers:", err)
		return 1
	}
	out := gradeOut{Cases: map[string]float64{}}
	sum := 0.0
	for _, c := range p.Cases {
		a := answers[c.ID]
		mc := c.GradingCaseAt(p.GradingBenchVersion)
		s := grade.Memory(mc, protocol.RunResponse{Answer: a, FinalText: a}).Score
		out.Cases[c.ID] = s
		sum += s
		if s >= 0.5 {
			out.Solved++
		}
	}
	out.N = len(p.Cases)
	if out.N > 0 {
		out.Mean = sum / float64(out.N)
	}
	return emit(out)
}

func emit(v any) int {
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", " ")
	if err := enc.Encode(v); err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 1
	}
	return 0
}
