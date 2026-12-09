package challenge

import (
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// halfCreditCase is a synthetic case with the shape SN-352 found behind the
// generator competition's 0.5 per-case ceiling (generator B in
// docs/v14-generator-credits.md). The question asks for two items about one
// person by full name. One item is recorded under the full name and the other
// under a nickname that only an identity record binds. Look-alike nicknames,
// one suffix away, each carry an item in the same frame, and those items are
// distractors. The values and wording here are written for this test.
var halfCreditCase = func() protocol.MemoryCase {
	mc := protocol.MemoryCase{
		BenchVersion:      GradingBenchVersion,
		QuestionType:      "two-item-nickname-list",
		Question:          "Which two bakeries does Imogen Vale love?",
		AnswerKind:        protocol.AnswerList,
		ExpectedAnswer:    "Crumbwell Loaves; Thistle Oven",
		AnswerItems:       []string{"Crumbwell Loaves", "Thistle Oven"},
		DistractorAnswers: []string{"Saltbarrow Bakehouse", "Pennycress Bread", "Larkspur Crust"},
	}
	return mc
}()
