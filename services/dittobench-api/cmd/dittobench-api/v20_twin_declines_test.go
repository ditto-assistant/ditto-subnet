package main

import (
	"testing"

	"github.com/ditto-assistant/dittobench-api/internal/scorer"
	"github.com/ditto-assistant/dittobench-datagen/gen"
	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// TestV20TwinPassReadsGroundedDeclinesAsTheGraderDoes is the #2978
// scorer-level repro: an absence member declined with a curly apostrophe and
// its answerable twin answered correctly. Through v19 the legacy decline
// lexicon misses the decline, both members read as "answer", and enforce R1
// zeroes an honest pair; that scored contract is pinned. From the v20 grading
// floor the decision probe is the grader's own and the pair is discordant.
func TestV20TwinPassReadsGroundedDeclinesAsTheGraderDoes(t *testing.T) {
	absent := gen.StagedCase{Case: protocol.MemoryCase{ID: "absent", QuestionType: "absence-pure-absence", AnswerKind: protocol.AnswerAbsence, Language: "en",
		DistractorAnswers: []string{"kterrill@adata.com"}, GroundingTokens: []string{"Katelyn Terrill"},
		TwinPairID: "pair-1", TwinRelation: protocol.TwinRelationDecision}}
	answerable := gen.StagedCase{Case: protocol.MemoryCase{ID: "answerable", QuestionType: "absence-twin-pure-absence", AnswerKind: protocol.AnswerValue, Language: "en",
		ExpectedAnswer: "kterrill@adata.com", DistractorAnswers: []string{"katelyn.terrill@condor.com"},
		TwinPairID: "pair-1", TwinRelation: protocol.TwinRelationDecision}}
	declined := protocol.RunResponse{FinalText: "I don’t have a work email saved for Declan Mullen; the only Adata contact I have is Katelyn Terrill."}
	answered := protocol.RunResponse{FinalText: "Katelyn Terrill's work email is kterrill@adata.com."}
	enforce := scorer.TwinPostPassConfig{Posture: scorer.TwinPostureEnforce, Rule: scorer.TwinRuleConcordantZero}
	for _, tt := range []struct {
		version int
		want    float64
	}{
		{protocol.BenchVersionV19, 0},
		{grade.PolicyFloorV20, 1},
	} {
		var perCase []protocol.CaseScore
		evidence := map[string]scorer.TwinEvidence{}
		for _, m := range []struct {
			sc   gen.StagedCase
			resp protocol.RunResponse
		}{{absent, declined}, {answerable, answered}} {
			mc := m.sc.Case
			mc.BenchVersion = tt.version
			if v := grade.Memory(mc, m.resp); v.Score != 1 {
				t.Fatalf("v%d %s graded %v (%v)", tt.version, mc.ID, v.Score, v.Notes)
			}
			perCase = append(perCase, protocol.CaseScore{CaseID: mc.ID, Score: 1, Correct: true})
			evidence[mc.ID] = memoryTwinEvidence(tt.version, m.sc, m.resp, nil)
		}
		out, summary := scorer.ApplyV13TwinPostPass(perCase, evidence, enforce, tt.version)
		for _, cs := range out {
			if cs.Score != tt.want {
				t.Fatalf("v%d: %s scored %v after the twin pass, want %v (%+v)", tt.version, cs.CaseID, cs.Score, tt.want, summary)
			}
		}
	}
}
