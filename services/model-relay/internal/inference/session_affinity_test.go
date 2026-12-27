package inference

import (
	"context"
	"strings"
	"testing"
)

func TestOpenRouterSessionAffinityBoundaries(t *testing.T) {
	ctx := context.Background()
	header := func(enabled bool, grant string, generation int64, model string) string {
		h := map[string]string{}
		attachOpenRouterSessionHeader(withOpenRouterSession(ctx, enabled, grant, generation, model), h)
		return h["X-Session-Id"]
	}
	base := header(true, "grant-a", 1, "model-a")
	if base == "" || len(base) > 256 || strings.Contains(base, "grant-a") {
		t.Fatalf("session is not opaque and bounded: %q", base)
	}
	if base != header(true, "grant-a", 1, "model-a") {
		t.Fatal("one lease generation lost affinity")
	}
	for _, other := range []string{
		header(false, "grant-a", 1, "model-a"),
		header(true, "grant-b", 1, "model-a"),
		header(true, "grant-a", 2, "model-a"),
		header(true, "grant-a", 1, "model-b"),
	} {
		if other == base {
			t.Fatal("affinity crossed an opt-out, grant, generation or model boundary")
		}
	}
	if got := header(false, "grant-a", 1, "model-a"); got != "" {
		t.Fatalf("disabled affinity changed headers: %q", got)
	}
	// Cancellation detachment must retain trusted routing values.
	h := map[string]string{"Authorization": "test-token"}
	attachOpenRouterSessionHeader(context.WithoutCancel(withOpenRouterSession(ctx, true, "grant-a", 1, "model-a")), h)
	if h["X-Session-Id"] != base || h["Authorization"] != "test-token" {
		t.Fatal("affinity changed credentials or disappeared on context detachment")
	}
}
