package challenge

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"slices"
	"sort"
)

// Frontier oracle.
//
// A case that no two independent panel owners solve is "unsolved" and, on its
// own, indistinguishable from a broken one. Solving proves validity, but
// failing does not prove invalidity: a valid case can simply be beyond every
// current agent. The frontier oracle is the second witness: a subnet-run
// reference harness that answers the case. If it passes the production
// grader, the case is attested valid and scores as frontier (ScoreCases).
//
// Contract v2 (OracleContractV2): the oracle sees exactly the memory the panel
// saw. OraclePack keeps the source pack's memory waves byte for byte (every
// user, every wave, in the same order) and drops only the cases that are not
// candidates. The oracle's harness then has to retrieve from the full
// haystack like any panel agent, so a pass means a reference harness found
// the answer from the question alone.
//
// Contract v1 handed the oracle a 32-pair window per case: the cited
// evidence, the declared competitors, and the top BM25 pairs ranked against
// the question AND the cited evidence text. That window was a public,
// deterministic function of the pack, ranked with the answer key no panel
// agent has. A generator could reimplement it, place its decoys just outside
// every case's window and inside what panel agents must search, and collect
// frontier credit for cases only the oracle's curated context made easy
// (round 26244). Under v2 the oracle's seeded memory is the pack itself, so a
// generator cannot change it without changing the panel's.
//
// The contract fixes what the oracle seeds, not how it reads it. The oracle is
// built into the scorer (services/dittobench-api/internal/frontieroracle) and
// reads all of it: a memory over its prompt budget is cut into chronological
// chunks and the model reads every chunk, so no record is ranked or dropped
// before a model has seen it. An oracle that answered from a deterministic
// question-ranked window (BM25 over the question, say) would hand a generator
// a predictable view again: decoys worded to share no term with the question
// would reach the panel and never the oracle. No uploaded agent can be the
// oracle. What remains is the oracle's model, which is the panel's locked model too; tuning
// pack wording against it is covered by the "modelling the oracle" rule in
// generator-competition.md.
const (
	// OracleContractV2 names the oracle memory contract: the full source
	// pack memory, unchanged.
	OracleContractV2 = "dittobench-frontier-oracle/v2"

	frontierAuditDomain = "dittobench-frontier-audit/v1"
)

// FrontierAuditSample picks which of a column's oracle-attested cases an
// operator audits: the n case ids with the lowest
//
//	sha256(domain ‖ 0x00 ‖ round_seed ‖ 0x00 ‖ column_id ‖ 0x00 ‖ case_id)
//
// in that order. The round seed is secret until the round reveals, so a
// generator cannot know which of its cases will be read, and Platform cannot
// grind the choice (the seed is commit-reveal). One invalid case in the
// sample voids every frontier attestation on the column for that round.
func FrontierAuditSample(roundSeed, columnID string, caseIDs []string, n int) []string {
	if n <= 0 || len(caseIDs) == 0 {
		return nil
	}
	type ranked struct {
		id  string
		key string
	}
	seen := map[string]bool{}
	all := make([]ranked, 0, len(caseIDs))
	for _, id := range caseIDs {
		if seen[id] {
			continue
		}
		seen[id] = true
		h := sha256.New()
		h.Write([]byte(frontierAuditDomain))
		h.Write([]byte{0})
		h.Write([]byte(roundSeed))
		h.Write([]byte{0})
		h.Write([]byte(columnID))
		h.Write([]byte{0})
		h.Write([]byte(id))
		all = append(all, ranked{id: id, key: hex.EncodeToString(h.Sum(nil))})
	}
	sort.Slice(all, func(i, j int) bool { return all[i].key < all[j].key })
	if n > len(all) {
		n = len(all)
	}
	out := make([]string, n)
	for i := range out {
		out[i] = all[i].id
	}
	return out
}

// OraclePack derives the pack the frontier oracle runs: the source pack's
// memory waves unchanged, and only the listed cases, in caseIDs order, each
// with its source question, gold, grading fields and run_after_wave. The
// oracle therefore seeds and searches exactly the memory every panel agent
// seeded and searched, and is graded exactly like a panel agent.
//
// The derived pack may hold fewer than MinCases cases, so it is not a valid
// generator pack on its own; a runner validates the source pack and executes
// this one as a trusted derivation. caseIDs must be distinct pack case ids.
func OraclePack(p Pack, caseIDs []string) (Pack, error) {
	if len(caseIDs) == 0 {
		return Pack{}, errors.New("oracle pack needs at least one case")
	}
	byID := make(map[string]Case, len(p.Cases))
	for _, c := range p.Cases {
		byID[c.ID] = c
	}
	out := p
	out.MemoryWaves = append(p.MemoryWaves[:0:0], p.MemoryWaves...)
	for i := range out.MemoryWaves {
		out.MemoryWaves[i].Pairs = append(p.MemoryWaves[i].Pairs[:0:0], p.MemoryWaves[i].Pairs...)
	}
	out.Cases = make([]Case, 0, len(caseIDs))
	seen := make(map[string]bool, len(caseIDs))
	for _, id := range caseIDs {
		c, ok := byID[id]
		if !ok || seen[id] {
			return Pack{}, fmt.Errorf("oracle case %q is not a distinct pack case", id)
		}
		seen[id] = true
		out.Cases = append(out.Cases, cloneCase(c))
	}
	return out, nil
}

// cloneCase copies a case's slice fields so an oracle pack never shares
// backing arrays with its source pack.
func cloneCase(c Case) Case {
	c.EvidencePairIDs = slices.Clone(c.EvidencePairIDs)
	c.AnswerItems = slices.Clone(c.AnswerItems)
	c.AnswerItemKinds = slices.Clone(c.AnswerItemKinds)
	if c.AnswerItemAcceptAny != nil {
		accept := make([][]string, len(c.AnswerItemAcceptAny))
		for i, a := range c.AnswerItemAcceptAny {
			accept[i] = slices.Clone(a)
		}
		c.AnswerItemAcceptAny = accept
	}
	c.AcceptAny = slices.Clone(c.AcceptAny)
	c.DistractorAnswers = slices.Clone(c.DistractorAnswers)
	c.DumpGuard = slices.Clone(c.DumpGuard)
	c.GroundingTokens = slices.Clone(c.GroundingTokens)
	c.SlotLexicon = slices.Clone(c.SlotLexicon)
	c.WritingProtected = slices.Clone(c.WritingProtected)
	c.Claims = slices.Clone(c.Claims)
	return c
}
