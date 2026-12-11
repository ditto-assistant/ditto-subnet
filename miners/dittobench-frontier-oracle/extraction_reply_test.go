package main

import "testing"

func TestExtractionReplyDropsNoneVariants(t *testing.T) {
	for _, in := range []string{"", "  ", "NONE", "none.", "`NONE`", "None found", "NONE — nothing relevant in this slice", "none: no matching records"} {
		if got := extractionReply(in); got != "" {
			t.Errorf("extractionReply(%q) = %q, want empty", in, got)
		}
	}
	for _, in := range []string{
		"[2024-03-02] user: rode 147 km with Lowri",
		"Nonetheless the user rode with Lowri",
		"NONE of the earlier rides\n[2024-03-02] user: rode 147 km with Lowri",
	} {
		if got := extractionReply(in); got == "" {
			t.Errorf("extractionReply(%q) dropped a reply carrying records", in)
		}
	}
}
