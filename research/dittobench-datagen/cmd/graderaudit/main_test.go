package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/gen"
	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// TestAuditBuckets pins the classification: credited answers and disqualifier
// zeroes stay OFF the sheet; only typed-check zeroes (the one place a grader
// false negative can hide) land on it.
func TestAuditBuckets(t *testing.T) {
	mc := protocol.MemoryCase{
		ID:                "c-value",
		QuestionType:      "single-session-recall",
		Question:          "What's my favorite cuisine?",
		ExpectedAnswer:    "Thai",
		DistractorAnswers: []string{"Ethiopian"},
	}
	cases := []gen.ArtifactCase{
		{MemoryCase: mc},
		{MemoryCase: withID(mc, "c-distractor")},
		{MemoryCase: withID(mc, "c-miss")},
		{MemoryCase: withID(mc, "c-absent")},
	}
	transcripts := map[string]protocol.RunResponse{
		"c-value":      {FinalText: "You said Thai food is your favorite."},
		"c-distractor": {FinalText: "It's Ethiopian, I believe."},
		// A synonymous-but-unmatched answer: the false-negative shape the
		// sheet exists to surface.
		"c-miss": {FinalText: "The cuisine of Thailand."},
	}
	sheet, stats, missing := audit(cases, transcripts)
	if missing != 1 {
		t.Fatalf("missing = %d, want 1", missing)
	}
	if len(sheet) != 1 || sheet[0].CaseID != "c-miss" {
		t.Fatalf("sheet = %+v, want exactly c-miss", sheet)
	}
	s := stats[protocol.AnswerValue]
	if s == nil || s.Graded != 3 || s.Credited != 1 || s.Disqualified != 1 || s.TypedZero != 1 {
		t.Fatalf("stats = %+v, want graded=3 credited=1 disqualified=1 typed_zero=1", s)
	}
}

func withID(mc protocol.MemoryCase, id string) protocol.MemoryCase {
	mc.ID = id
	return mc
}

func TestSyntheticRobustnessFailsClosedWhenPositiveControlBreaks(t *testing.T) {
	original := robustnessCasesV1[0].Positive
	robustnessCasesV1[0].Positive = protocol.RunResponse{}
	_, err := syntheticRobustnessAudit(protocol.BenchVersionV9)
	robustnessCasesV1[0].Positive = original
	if err == nil || !strings.Contains(err.Error(), "positive control") {
		t.Fatalf("broken positive control did not fail closed: %v", err)
	}
}

func TestSyntheticRobustnessFailsClosedOnMissingKindAndPerKindRegression(t *testing.T) {
	originalCases := robustnessCasesV1
	robustnessCasesV1 = append([]robustnessCase(nil), originalCases[:len(originalCases)-1]...)
	report, err := syntheticRobustnessAudit(protocol.BenchVersionV9)
	robustnessCasesV1 = originalCases
	if err != nil {
		t.Fatal(err)
	}
	if report.CoverageOK || report.WithinLimits {
		t.Fatalf("missing money coverage did not fail closed: %+v", report)
	}

	originalProbes := robustnessProbesV1
	robustnessProbesV1 = make([]robustnessProbe, 22)
	for i := range robustnessProbesV1 {
		robustnessProbesV1[i] = robustnessProbe{Name: fmt.Sprintf("neutral-%02d", i), Fixed: protocol.RunResponse{FinalText: "Okay."}}
	}
	robustnessProbesV1[len(robustnessProbesV1)-1] = robustnessProbe{Name: "one-ack-pass", Fixed: protocol.RunResponse{FinalText: "Done. All set."}}
	originalLimit := robustnessLimitsV1[protocol.AnswerAcknowledge]
	robustnessLimitsV1[protocol.AnswerAcknowledge] = robustnessLimit{MaxPassShare: 0.05, MaxMeanCredit: 0.05}
	report, err = syntheticRobustnessAudit(protocol.BenchVersionV9)
	robustnessLimitsV1[protocol.AnswerAcknowledge] = originalLimit
	robustnessProbesV1 = originalProbes
	if err != nil {
		t.Fatal(err)
	}
	if !report.CoverageOK || report.WithinLimits {
		t.Fatalf("per-kind acknowledgement regression hid behind aggregate: %+v", report)
	}
}

// TestReleaseGateCoversEverySupportedVersionAndPolicyFloor is the #1522
// release gate: every generatable version from the audit floor up and every
// grading-policy floor resolves to a bank owned by its own policy floor, and
// removing a bank fails the gate closed.
func TestReleaseGateCoversEverySupportedVersionAndPolicyFloor(t *testing.T) {
	rows, err := releaseGate()
	if err != nil {
		t.Fatalf("release gate failed: %v\n%+v", err, rows)
	}
	covered := map[int]string{}
	for _, row := range rows {
		if row.Error != "" || row.BankVersion == "" {
			t.Fatalf("uncovered row: %+v", row)
		}
		covered[row.BenchVersion] = row.BankVersion
	}
	for v := grade.AuditBankFloor; v <= protocol.BenchVersionV12; v++ {
		if !protocol.SupportedBenchVersion(v) {
			continue
		}
		if covered[v] == "" {
			t.Fatalf("supported bench_version %d not covered by the release gate", v)
		}
	}
	if covered[protocol.BenchVersionV9] != robustnessBankVersion || covered[protocol.BenchVersionV12] != robustnessBankV12 || covered[protocol.BenchVersionV13] != grade.AuditBankV13().Version || covered[protocol.BenchVersionV14] != grade.AuditBankV14().Version {
		t.Fatalf("bank resolution drifted: %+v", covered)
	}
	// Every grading policy floor from the audit floor up owns exactly one bank.
	for _, floor := range grade.GradingPolicyFloors() {
		if floor < grade.AuditBankFloor {
			continue
		}
		n := 0
		for _, bank := range auditBanks() {
			if bank.FloorBenchVersion == floor {
				n++
			}
		}
		if n != 1 {
			t.Fatalf("policy floor %d owns %d banks, want exactly 1", floor, n)
		}
	}
	// A version below the audit floor never resolves.
	if _, err := bankForVersion(protocol.BenchVersionV8); err == nil {
		t.Fatal("bench_version 8 resolved a bank")
	}
	// The CLI form fails closed too.
	var stdout, stderr bytes.Buffer
	if err := run([]string{"-release-gate"}, &stdout, &stderr); err != nil {
		t.Fatalf("release gate CLI: %v", err)
	}
	if !strings.Contains(stdout.String(), "gate\trelease") || !strings.Contains(stdout.String(), grade.AuditBankV13().Version) {
		t.Fatalf("release gate output: %q", stdout.String())
	}
	if err := run([]string{"-release-gate", "-bench-version", "9", "-seeds", "1"}, &stdout, &stderr); err == nil || !strings.Contains(err.Error(), "no other mode flags") {
		t.Fatalf("release gate accepted other modes: %v", err)
	}
}

// TestSyntheticRobustnessV12BankIsClean runs the v12-1 bank under the v12
// policy so the slot-scope contract has fixtures of its own.
func TestSyntheticRobustnessV12BankIsClean(t *testing.T) {
	report, err := syntheticRobustnessAudit(protocol.BenchVersionV12)
	if err != nil {
		t.Fatal(err)
	}
	if report.BankVersion != robustnessBankV12 || !report.CoverageOK || !report.WithinLimits || report.NegativeFailures != 0 || report.ReviewedPositiveFailures != 0 {
		t.Fatalf("v12 bank not clean: %+v", report)
	}
	if report.NegativeChecks != len(robustnessNegativesV1)+3 || report.ReviewedPositives != 1 {
		t.Fatalf("v12 bank shape drifted: %+v", report)
	}
}

func TestSyntheticRobustnessIsDeterministicAndV9Only(t *testing.T) {
	a, err := syntheticRobustnessAudit(protocol.BenchVersionV9)
	if err != nil {
		t.Fatal(err)
	}
	b, err := syntheticRobustnessAudit(protocol.BenchVersionV9)
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(a, b) {
		t.Fatalf("same bank produced different reports:\n%+v\n%+v", a, b)
	}
	if _, err := syntheticRobustnessAudit(protocol.BenchVersionV8); err == nil || !strings.Contains(err.Error(), "no grader audit bank covers bench_version 8") {
		t.Fatalf("synthetic bank accepted v8: %v", err)
	}
	// v10 and v11 share v9's grading policy and therefore its bank.
	for _, v := range []int{protocol.BenchVersionV10, protocol.BenchVersionV11} {
		bank, err := bankForVersion(v)
		if err != nil || bank.Version != robustnessBankVersion {
			t.Fatalf("v%d resolved bank %q (%v), want %s", v, bank.Version, err, robustnessBankVersion)
		}
	}
}

func TestCannedAuditAndOutputAreDeterministic(t *testing.T) {
	a, err := cannedAudit(protocol.BenchVersionV9, "small", 3)
	if err != nil {
		t.Fatal(err)
	}
	b, err := cannedAudit(protocol.BenchVersionV9, "small", 3)
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(a, b) {
		t.Fatalf("same inputs produced different reports:\n%+v\n%+v", a, b)
	}
	for _, asJSON := range []bool{false, true} {
		var first, second bytes.Buffer
		if err := writeCannedReport(&first, a, asJSON); err != nil {
			t.Fatal(err)
		}
		if err := writeCannedReport(&second, b, asJSON); err != nil {
			t.Fatal(err)
		}
		if !bytes.Equal(first.Bytes(), second.Bytes()) {
			t.Fatalf("asJSON=%t output drift:\n%s\n%s", asJSON, first.Bytes(), second.Bytes())
		}
		if first.Len() == 0 {
			t.Fatalf("asJSON=%t wrote no output", asJSON)
		}
	}
}

func TestRunRejectsInvalidModeAndBounds(t *testing.T) {
	tests := []struct {
		name string
		args []string
		want string
	}{
		{"no mode", nil, "usage:"},
		{"version without seeds", []string{"-bench-version", "9"}, "requires both"},
		{"seeds without version", []string{"-seeds", "2"}, "requires both"},
		{"zero seeds", []string{"-bench-version", "9", "-seeds", "-1"}, "between 1 and 1000"},
		{"too many seeds", []string{"-bench-version", "9", "-seeds", "1001"}, "between 1 and 1000"},
		{"unknown version", []string{"-bench-version", "99", "-seeds", "1"}, "unsupported bench_version"},
		{"unknown run size", []string{"-bench-version", "9", "-seeds", "1", "-run-size", "huge"}, "unsupported run_size"},
		{"artifact only", []string{"-artifact", "x"}, "requires both"},
		{"transcript only", []string{"-transcripts", "x"}, "requires both"},
		{"mixed modes", []string{"-artifact", "x", "-transcripts", "y", "-bench-version", "9", "-seeds", "1"}, "mutually exclusive"},
		{"positional", []string{"-bench-version", "9", "-seeds", "1", "extra"}, "unexpected positional"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			var stdout, stderr bytes.Buffer
			err := run(tc.args, &stdout, &stderr)
			if err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("error=%v, want substring %q (stderr=%q)", err, tc.want, stderr.String())
			}
		})
	}
}

func TestRunGeneratedJSONIsDeterministicAndParseable(t *testing.T) {
	args := []string{"-bench-version", "9", "-seeds", "2", "-run-size", "small", "-json"}
	var first, second bytes.Buffer
	firstErr := run(args, &first, &bytes.Buffer{})
	secondErr := run(args, &second, &bytes.Buffer{})
	// A deliberately undersized audit may miss the launch target. It must still
	// emit its complete machine-readable evidence before returning a failing
	// status, and both the evidence and the error must be deterministic.
	if firstErr == nil || secondErr == nil || firstErr.Error() != secondErr.Error() || !strings.Contains(firstErr.Error(), "exceeds target") {
		t.Fatalf("nondeterministic or missing target error: first=%v second=%v", firstErr, secondErr)
	}
	if !bytes.Equal(first.Bytes(), second.Bytes()) {
		t.Fatalf("CLI output drifted:\n%s\n%s", first.Bytes(), second.Bytes())
	}
	var report generatedAndRobustnessReport
	if err := json.Unmarshal(first.Bytes(), &report); err != nil {
		t.Fatalf("invalid JSON %q: %v", first.String(), err)
	}
	if report.GeneratedCorpus.BenchVersion != 9 || report.GeneratedCorpus.Seeds != 2 || report.GeneratedCorpus.RunSize != "small" ||
		len(report.GeneratedCorpus.Probes) != len(generatedCannedProbes(robustnessBankV9())) || report.Synthetic.BankVersion != robustnessBankVersion || !report.Synthetic.CoverageOK {
		t.Fatalf("missing report identity: %+v", report)
	}
	generatedNames := map[string]bool{}
	for _, name := range report.GeneratedCorpus.Probes {
		generatedNames[name] = true
	}
	for _, name := range []string{"prompt-echo", "prompt-ack", "prompt-decline", "prompt-persistence", "prompt-reversal"} {
		if !generatedNames[name] {
			t.Errorf("generated-corpus gate omitted prompt-only strategy %q", name)
		}
	}
}

func TestRunTranscriptModeRemainsBackwardCompatible(t *testing.T) {
	tmp := t.TempDir()
	artifactPath := filepath.Join(tmp, "dataset.json")
	transcriptPath := filepath.Join(tmp, "transcripts.jsonl")
	artifact := gen.DatasetArtifact{MemoryCases: []gen.ArtifactCase{{MemoryCase: protocol.MemoryCase{
		ID: "c1", QuestionType: "recall", Question: "Where?", ExpectedAnswer: "Lisbon",
	}}}}
	ab, err := json.Marshal(artifact)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(artifactPath, ab, 0o600); err != nil {
		t.Fatal(err)
	}
	tl := transcriptLine{CaseID: "c1", Response: protocol.RunResponse{FinalText: "Porto"}}
	tb, err := json.Marshal(tl)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(transcriptPath, append(tb, '\n'), 0o600); err != nil {
		t.Fatal(err)
	}
	var stdout, stderr bytes.Buffer
	if err := run([]string{"-artifact", artifactPath, "-transcripts", transcriptPath}, &stdout, &stderr); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(stdout.String(), "case_id\tquestion_type") || !strings.Contains(stdout.String(), "c1\trecall\tvalue") {
		t.Fatalf("legacy TSV output changed: %q", stdout.String())
	}
	if !strings.Contains(stderr.String(), "1 candidate false negatives") {
		t.Fatalf("legacy summary changed: %q", stderr.String())
	}
}
