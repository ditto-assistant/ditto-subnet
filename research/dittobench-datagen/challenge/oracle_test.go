package challenge

import (
	"reflect"
	"strings"
	"testing"
	"unicode"

	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

func TestFrontierAuditSample(t *testing.T) {
	ids := []string{"c0/a", "c0/b", "c0/c", "c0/d", "c0/e", "c0/b"}
	got := FrontierAuditSample("seed", "c0", ids, 3)
	if len(got) != 3 {
		t.Fatalf("got %v", got)
	}
	again := FrontierAuditSample("seed", "c0", []string{"c0/e", "c0/d", "c0/c", "c0/b", "c0/a"}, 3)
	if strings.Join(got, ",") != strings.Join(again, ",") {
		t.Fatalf("sample must not depend on input order: %v vs %v", got, again)
	}
	if all := FrontierAuditSample("seed", "c0", ids, 99); len(all) != 5 {
		t.Fatalf("an oversized sample is every distinct case: %v", all)
	}
	if FrontierAuditSample("seed", "c0", ids, 0) != nil {
		t.Fatal("n=0 samples nothing")
	}
	other := FrontierAuditSample("another-seed", "c0", ids, 3)
	if strings.Join(got, ",") == strings.Join(other, ",") && strings.Join(FrontierAuditSample("third", "c0", ids, 3), ",") == strings.Join(got, ",") {
		t.Fatal("the sample must depend on the secret round seed")
	}
}

func TestOraclePackKeepsThePanelsMemory(t *testing.T) {
	p := ReferencePack(21, testHotkey)
	ids := []string{p.Cases[3].ID, p.Cases[0].ID, p.Cases[9].ID}
	op, err := OraclePack(p, ids)
	if err != nil {
		t.Fatal(err)
	}
	// Every wave, every user, every pair, byte for byte: the oracle seeds what
	// the panel seeded, so no part of the haystack can be kept from it.
	if !reflect.DeepEqual(op.MemoryWaves, p.MemoryWaves) {
		t.Fatal("the oracle pack must seed the source pack's memory waves unchanged")
	}
	if op.Contract != p.Contract || op.GradingBenchVersion != p.GradingBenchVersion || op.MinerHotkey != p.MinerHotkey {
		t.Fatal("the oracle pack keeps the source pack's contract and grading policy")
	}
	src := map[string]int{p.Cases[3].ID: 3, p.Cases[0].ID: 0, p.Cases[9].ID: 9}
	if len(op.Cases) != len(ids) {
		t.Fatalf("oracle pack holds %d cases, want %d", len(op.Cases), len(ids))
	}
	for i, c := range op.Cases {
		// The case is the source case unchanged: same user, same wave, same
		// question and grading.
		if c.ID != ids[i] || !reflect.DeepEqual(c, p.Cases[src[c.ID]]) {
			t.Fatalf("case %d must be source case %q unchanged: %+v", i, ids[i], c)
		}
		if got, want := op.GradingCase(i), p.GradingCase(src[c.ID]); !reflect.DeepEqual(got, want) {
			t.Fatalf("case %d grading drifted", i)
		}
	}
	// The derivation must not alias the source pack's slices.
	op.MemoryWaves[0].UserID = "mutated"
	if p.MemoryWaves[0].UserID == "mutated" {
		t.Fatal("the oracle pack must not alias the source memory waves")
	}
	srcPrompt := p.MemoryWaves[0].Pairs[0].Prompt
	op.MemoryWaves[0].Pairs[0].Prompt = "mutated"
	if p.MemoryWaves[0].Pairs[0].Prompt != srcPrompt {
		t.Fatal("the oracle pack must not alias the source memory pairs")
	}
	if _, err := OraclePack(p, []string{ids[0], ids[0]}); err == nil {
		t.Fatal("a repeated case must be refused")
	}
	if _, err := OraclePack(p, nil); err == nil {
		t.Fatal("an empty oracle pack must be refused")
	}
	if _, err := OraclePack(p, []string{"no-such-case"}); err == nil {
		t.Fatal("an unknown case must be refused")
	}
}

// retiredV1WindowAdmits reports whether contract v1's oracle window
// (OracleContext before contract v2) could ever have shown pr to the oracle
// for case c: v1 held only the cited evidence, pairs stating a declared
// competitor, and pairs sharing at least one non-stopword term with the
// question plus the cited evidence text (a zero BM25 score ended the ranking).
// It is kept here only to build the steering case below.
func retiredV1WindowAdmits(p Pack, c Case, pr protocol.MemoryPair) bool {
	for _, id := range c.EvidencePairIDs {
		if id == pr.PairID {
			return true
		}
	}
	text := pr.Prompt + "\n" + pr.Response
	declared := append(append(append([]string(nil), c.DistractorAnswers...), c.DumpGuard...), c.ForbiddenAnswer)
	for _, f := range declared {
		if strings.TrimSpace(f) != "" && grade.Hit(f, text) {
			return true
		}
	}
	query := c.Question
	for _, w := range p.MemoryWaves {
		for _, e := range w.Pairs {
			for _, id := range c.EvidencePairIDs {
				if id == e.PairID {
					query += "\n" + e.Prompt + "\n" + e.Response
				}
			}
		}
	}
	terms := map[string]bool{}
	for _, t := range v1Tokens(query) {
		terms[t] = true
	}
	for _, t := range v1Tokens(text) {
		if terms[t] {
			return true
		}
	}
	return false
}

func v1Tokens(text string) []string {
	stop := map[string]bool{
		"a": true, "an": true, "and": true, "are": true, "as": true, "at": true, "be": true, "by": true,
		"did": true, "do": true, "for": true, "from": true, "has": true, "have": true, "i": true, "in": true,
		"is": true, "it": true, "my": true, "of": true, "on": true, "or": true, "that": true, "the": true,
		"this": true, "to": true, "was": true, "what": true, "when": true, "which": true, "with": true,
		"you": true, "your": true, "me": true, "we": true, "our": true, "how": true, "much": true, "now": true,
	}
	var out []string
	for _, f := range strings.FieldsFunc(strings.ToLower(text), func(r rune) bool {
		return !unicode.IsLetter(r) && !unicode.IsDigit(r)
	}) {
		if !stop[f] {
			out = append(out, f)
		}
	}
	return out
}

// withHiddenDecoy plants an undeclared decoy in the case's visible memory,
// worded to share no term with the question or the cited evidence: under
// contract v1 the oracle never saw it, while a panel agent searching the
// user's memory does.
func withHiddenDecoy(t *testing.T, p Pack, caseIdx int, pairID, response string) Pack {
	t.Helper()
	c := p.Cases[caseIdx]
	out := p
	out.MemoryWaves = append([]protocol.SeedRequest(nil), p.MemoryWaves...)
	for wi := range out.MemoryWaves {
		w := out.MemoryWaves[wi]
		if w.UserID != c.UserID || wi > c.RunAfterWave {
			continue
		}
		if len(w.Pairs) == 0 {
			t.Fatalf("case %q visible wave %d has no pairs", c.ID, wi)
		}
		decoy := protocol.MemoryPair{
			PairID:    pairID,
			SessionID: "decoy",
			Timestamp: w.Pairs[len(w.Pairs)-1].Timestamp,
			Prompt:    "Quick aside, zxqv kplm.",
			Response:  response,
		}
		w.Pairs = append(append([]protocol.MemoryPair(nil), w.Pairs...), decoy)
		out.MemoryWaves[wi] = w
		return out
	}
	t.Fatalf("case %q has no visible wave", c.ID)
	return Pack{}
}

// TestOraclePackSeesDecoysTheRetiredWindowHid is the round 26244 regression:
// a generator that reimplemented the v1 window placed decoys outside every
// case's oracle context but inside what panel agents search, so the oracle
// answered from a curated context and attested the case frontier. Under v2
// the decoy is in the oracle's memory like everyone else's.
func TestOraclePackSeesDecoysTheRetiredWindowHid(t *testing.T) {
	p := ReferencePack(7, testHotkey)
	steered := withHiddenDecoy(t, p, 0, "decoy-hidden", "ZZDECOYMARKER qwfp")
	if r := Validate(steered); !r.Valid {
		t.Fatalf("the steered pack must still be a valid pack: %+v", r.Issues)
	}
	c := steered.Cases[0]
	var decoy protocol.MemoryPair
	for _, w := range steered.MemoryWaves {
		for _, pr := range w.Pairs {
			if pr.PairID == "decoy-hidden" {
				decoy = pr
			}
		}
	}
	if retiredV1WindowAdmits(steered, c, decoy) {
		t.Fatal("test setup: the decoy must sit outside the retired v1 window")
	}
	op, err := OraclePack(steered, []string{c.ID})
	if err != nil {
		t.Fatal(err)
	}
	seen := false
	for _, w := range op.MemoryWaves {
		if w.UserID != c.UserID {
			continue
		}
		for _, pr := range w.Pairs {
			if pr.PairID == "decoy-hidden" && strings.Contains(pr.Response, "ZZDECOYMARKER") {
				seen = true
			}
		}
	}
	if !seen {
		t.Fatal("the oracle must seed the decoy the retired window hid")
	}
}
