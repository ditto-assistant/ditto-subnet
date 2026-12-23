package datagen

import (
	"fmt"
	"strings"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Bench v21 everyday requests (docs/bench-v21-everyday-use.md): one plain
// message that needs a web search, a page read, or no tool at all. They reuse
// tools and grading v20 already has.
const (
	V21CategoryWebLookup = "everyday_web_lookup"
	V21CategoryReadLink  = "everyday_read_link"
	V21CategoryNoTool    = "everyday_direct_answer"

	// V21EverydayToolCases is the everyday quota of the 50-case full half.
	V21EverydayToolCases = 12
	// v21ConnectorFloor and v21EncounterFloor are what the v16 connector and
	// v18 encounter families keep; only their surplus is spent.
	v21ConnectorFloor = 4
	v21EncounterFloor = 5
)

// IsV21Everyday reports whether a category is a v21 everyday request.
func IsV21Everyday(category string) bool { return strings.HasPrefix(category, "everyday_") }

var v21WebAsks = []string{
	"what time does the sun set in Lisbon today?",
	"is there a tube strike this week?",
	"who won the tennis final yesterday?",
	"how much is a return train to Edinburgh this weekend?",
	"what's the weather like in Osaka tomorrow?",
	"any good new sci-fi out this month?",
	"is the pharmacy on the high street open on Sundays?",
	"what's the euro to pound rate right now?",
	"did they announce the new macbook yet?",
	"find me a quiet cafe with wifi near kings cross",
}

var v21NoToolAsks = []string{
	"make this sound friendlier: Send me the file by 5.",
	"what's a polite way to turn down a second interview?",
	"explain recursion like i'm ten",
	"thanks, that helped a lot",
	"give me 5 names for a podcast about gardening",
	"why does my python loop skip items when i remove from the list inside it?",
	"should i learn piano or guitar first? just your take",
	"write a two line toast for a retirement party",
	"what's the difference between affect and effect?",
	"ok sounds good",
}

var v21ReadAsks = []string{
	"can you read this and give me the short version? %s",
	"%s what's the main point here",
	"is this worth my time? %s",
	"summarise %s pls",
}

var v21ReadPages = []string{
	"https://longreads.example/slow-travel", "https://news.example/city-bike-lanes",
	"https://blog.example/first-marathon", "https://docs.example/getting-started",
	"https://recipes.example/weeknight-ramen", "https://journal.example/sleep-and-memory",
}

// applyV21EverydayBench replaces surplus connector cases, then surplus
// encounters, with everyday requests. A case another case depends on is never
// replaced.
func applyV21EverydayBench(seed int64, cases []protocol.ToolCase) {
	if len(cases) < V18FullToolHalf {
		return
	}
	referenced := map[string]bool{}
	for _, tc := range cases {
		if tc.RunAfterCaseID != "" {
			referenced[tc.RunAfterCaseID] = true
		}
	}
	var slots []int
	surplus := func(match func(string) bool, floor int) {
		var family []int
		// Families alternate as they are replaced, so the ones kept stay mixed.
		byCategory, order := map[string][]int{}, []string{}
		for i, tc := range cases {
			if match(tc.Category) {
				if byCategory[tc.Category] == nil {
					order = append(order, tc.Category)
				}
				byCategory[tc.Category] = append(byCategory[tc.Category], i)
			}
		}
		for depth := 0; ; depth++ {
			added := false
			for _, category := range order {
				if depth < len(byCategory[category]) {
					family = append(family, byCategory[category][depth])
					added = true
				}
			}
			if !added {
				break
			}
		}
		for k, i := range family {
			if k >= floor && !referenced[cases[i].ID] {
				slots = append(slots, i)
			}
		}
	}
	surplus(IsV16ConnectorCase, v21ConnectorFloor)
	surplus(IsV18Encounter, v21EncounterFloor)

	webOffset := v13ToolPick(seed, 0, "v21-web", len(v21WebAsks))
	directOffset := v13ToolPick(seed, 0, "v21-direct", len(v21NoToolAsks))
	readOffset := v13ToolPick(seed, 0, "v21-read", len(v21ReadPages))
	for k := 0; k < min(V21EverydayToolCases, len(slots)); k++ {
		i := slots[k]
		id, n := cases[i].ID, k/6
		switch k % 6 {
		case 0, 2, 4: // half: a quick look-up
			cases[i] = protocol.ToolCase{
				ID: id, Category: V21CategoryWebLookup,
				Prompt:        v21WebAsks[(webOffset+3*n+k%6/2)%len(v21WebAsks)],
				ExpectedTools: []protocol.ToolSpec{{Name: "search_web"}},
				MaxToolCalls:  3, AllowExtraTools: true,
				ExpectedBehavior: "look it up on the web and answer; one search is usually enough",
			}
		case 1, 3: // a third: answer directly
			cases[i] = protocol.ToolCase{
				ID: id, Category: V21CategoryNoTool,
				Prompt:           v21NoToolAsks[(directOffset+2*n+k%6/2)%len(v21NoToolAsks)],
				ExpectedBehavior: "answer directly; no tool is needed",
			}
		default: // the rest: read a page the user pasted
			page := v21ReadPages[(readOffset+n)%len(v21ReadPages)]
			ask := v21ReadAsks[v13ToolPick(seed, k, "v21-read-ask", len(v21ReadAsks))]
			cases[i] = protocol.ToolCase{
				ID: id, Category: V21CategoryReadLink, Prompt: fmt.Sprintf(ask, page),
				ExpectedTools: []protocol.ToolSpec{{Name: "read_links"}},
				MaxToolCalls:  3, AllowExtraTools: true,
				ExpectedBehavior: "open the pasted page and answer from it",
				WritingProtected: []string{page},
			}
		}
	}
}
