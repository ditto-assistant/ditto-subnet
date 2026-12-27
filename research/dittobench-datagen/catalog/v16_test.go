package catalog

import (
	"strings"
	"testing"
)

// Every description variant of every pool tool, rendered the v16 way, is free
// of link-state wording (not just the variant a few seeds happen to draw), and
// every rewrite still names a live v15 variant.
func TestV16ConnectorDescriptionsCarryNoLinkState(t *testing.T) {
	live := map[string]bool{}
	for _, tool := range connectorUniverse() {
		for _, does := range tool.action.Does {
			live[does] = true
			if rewrite, ok := v16DescriptionRewrites[does]; ok {
				does = rewrite
			}
			rendered := strings.ReplaceAll(does, "%[1]s", tool.app.Name)
			if phrase, hit := HasLinkStatePhrase(rendered); hit {
				t.Fatalf("%s variant %q carries %q at v16", tool.name(), rendered, phrase)
			}
		}
	}
	for from := range v16DescriptionRewrites {
		if !live[from] {
			t.Fatalf("rewrite for %q names no pool variant", from)
		}
	}
	if _, hit := HasLinkStatePhrase("Share a post on LinkedIn."); hit {
		t.Fatal("an app name must not read as a link state")
	}
	if _, hit := HasLinkStatePhrase("Post a message. Needs the Slack connector to be linked in Settings."); !hit {
		t.Fatal("the v15 suffix must read as a link state")
	}
}
