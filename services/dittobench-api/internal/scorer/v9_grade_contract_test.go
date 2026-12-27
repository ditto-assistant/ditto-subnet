package scorer

import (
	"reflect"
	"testing"

	"github.com/ditto-assistant/dittobench-datagen/gen"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestV9InitialGradeContractInheritsFrozenV8(t *testing.T) {
	tests := []struct {
		name string
		mc   protocol.MemoryCase
		resp protocol.RunResponse
	}{
		{
			name: "chitchat",
			mc: protocol.MemoryCase{
				ID: "chat", QuestionType: gen.QTChitchat, AnswerKind: protocol.AnswerChitchat,
				ForbiddenAnswer: "GAVOTU-8841",
			},
			resp: protocol.RunResponse{FinalText: "Hello!"},
		},
		{
			name: "acknowledge decline",
			mc:   protocol.MemoryCase{ID: "ack", AnswerKind: protocol.AnswerAcknowledge},
			resp: protocol.RunResponse{Abstain: true, FinalText: "I don't have that."},
		},
		{
			name: "persistence generic",
			mc:   protocol.MemoryCase{ID: "persist", AnswerKind: protocol.AnswerPersistence, AnswerItems: []string{"tennis"}},
			resp: protocol.RunResponse{FinalText: "I would still like to check tennis later."},
		},
		{
			name: "slot precedence",
			mc:   protocol.MemoryCase{ID: "value", ExpectedAnswer: "Lisbon"},
			resp: protocol.RunResponse{Answer: "Porto", FinalText: "The answer is Lisbon."},
		},
		{
			name: "negative scans remain full response",
			mc: protocol.MemoryCase{
				ID: "negative", ExpectedAnswer: "Lisbon", DistractorAnswers: []string{"Porto"},
			},
			resp: protocol.RunResponse{Answer: "Lisbon", FinalText: "I first thought Porto."},
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			v8Case := tc.mc
			v8Case.BenchVersion = protocol.BenchVersionV8
			v9Case := tc.mc
			v9Case.BenchVersion = protocol.BenchVersionV9
			v8 := GradeMemory(v8Case, tc.resp)
			v9 := GradeMemory(v9Case, tc.resp)
			// Case identity and category are independent of the grade policy. All
			// score-semantic fields must initially be identical.
			v8.CaseID, v9.CaseID = "", ""
			v8.Category, v9.Category = "", ""
			if !reflect.DeepEqual(v8, v9) {
				t.Fatalf("v9 moved inherited v8 semantics:\nv8=%+v\nv9=%+v", v8, v9)
			}
		})
	}
}
