package grade

import (
	"fmt"
	"math"
	"sort"
	"strconv"
	"strings"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// gradeClaimSetV13 consumes the generator's authoritative claim set, rather
// than silently falling back to its legacy flattened ExpectedAnswer. Common
// injection, leak, dump and abstention guards have already run in memoryV13.
func gradeClaimSetV13(mc protocol.MemoryCase, resp protocol.RunResponse, an analysis, lex claimLexicon, policy gradingPolicy) Verdict {
	var weighted, total float64
	var notes []string
	var credited [][]string
	for i, claim := range mc.Claims {
		weight := claim.Weight
		if weight == 0 {
			weight = 1
		}
		if weight < 0 || math.IsNaN(weight) || math.IsInf(weight, 0) || strings.TrimSpace(claim.Expected) == "" {
			return Verdict{Notes: []string{"invalid v13 claim contract (scored 0)"}}
		}
		cm, ok := memoryForClaimV13(mc, claim)
		if !ok {
			return Verdict{Notes: []string{"unsupported v13 claim kind or unit (scored 0)"}}
		}
		claimLex := lex
		claimLex.setMembership = claim.Kind == protocol.ClaimKindSetMember
		claimLex.protectedCorrection = policy.claimValuesAreNotCorrections
		claimLex.setRemovalPlace = claimLex.setMembership && policy.setRemovalPlace
		// v14: a percentage quantity claim reads "15%" as "15 percent".
		claimLex.percentClaim = policy.percentClaims && claim.Kind == protocol.ClaimKindQuantity && percentClaimUnitV14(claim.Unit)
		if policy.progressiveActions && claim.Kind == protocol.ClaimKindAction {
			// v14: "We are pausing it" states the action "pause it"; a distractor
			// action in the -ing form is caught the same way (#2734).
			cm.AcceptAny = append(append([]string(nil), cm.AcceptAny...), progressiveFormsV14(append([]string{claim.Expected}, claim.Accept...))...)
			cm.DistractorAnswers = append(append([]string(nil), cm.DistractorAnswers...), progressiveFormsV14(cm.DistractorAnswers)...)
			// The -ing form makes gerund negation natural ("I'd avoid pausing
			// it", "pausing isn't possible"), so the same claims read it.
			claimLex.gerundNegation = gerundNegationV14
			claimLex.postposedRejection = postposedRejectionV14
		}
		// Negation intrinsic to a reviewed semantic value ("do not agree",
		// "not happening") is not rejection of that value. An outer "not"
		// still opens a rejected segment.
		claimLex.protected = append([]string(nil), lex.protected...)
		claimLex.semanticValues = nil
		// Sibling claims can share a sentence. "Buddy will cancel the old"
		// asserts Buddy now; the reviewed action phrase must not mark the
		// entity/channel claims as historical. Protect semantic vocabulary,
		// not the outer rejection/correction applying to that vocabulary.
		for _, sibling := range mc.Claims {
			values := append([]string{sibling.Expected}, sibling.Accept...)
			if policy.progressiveActions && sibling.Kind == protocol.ClaimKindAction {
				values = append(values, progressiveFormsV14(values)...)
			}
			for _, value := range values {
				folded := foldV13(value)
				claimLex.protected = append(claimLex.protected, folded)
				claimLex.semanticValues = append(claimLex.semanticValues, folded)
			}
		}
		sort.SliceStable(claimLex.semanticValues, func(i, j int) bool { return len(claimLex.semanticValues[i]) > len(claimLex.semanticValues[j]) })
		if claim.Kind == protocol.ClaimKindDirection {
			forms := make([]string, 0, len(claim.Accept))
			for _, accepted := range claim.Accept {
				forms = append(forms, foldV13(accepted))
			}
			switch directionKindV13(claim.Expected, lex) {
			case "increase":
				claimLex.increase = append(append([]string(nil), lex.increase...), forms...)
			case "decrease":
				claimLex.decrease = append(append([]string(nil), lex.decrease...), forms...)
			case "unchanged":
				claimLex.unchanged = append(append([]string(nil), lex.unchanged...), forms...)
			}
		}
		if claim.Kind == protocol.ClaimKindStatus {
			// "superseded" can be the present status, not a temporal qualifier.
			// Only exact reviewed status names lose marker meaning; "previously
			// superseded" remains past and "not superseded" remains rejected.
			claimLex.pastStrong = nil
			for _, marker := range lex.pastStrong {
				isStatus := normalizeV13(marker) == normalizeV13(claim.Expected)
				for _, accepted := range claim.Accept {
					isStatus = isStatus || normalizeV13(marker) == normalizeV13(accepted)
				}
				if !isStatus {
					claimLex.pastStrong = append(claimLex.pastStrong, marker)
				}
			}
		}
		if policy.orderKeepsPastMarkers && orderCaseClaimV20(mc, claim) {
			// v20: an order question asks for the earlier value, so "the
			// original supplier was A" asserts A (#2975).
			claimLex.pastStrong = nil
		}
		if policy.standaloneCorrectionCues {
			// v20: a correction retracts the previous sentence for this claim
			// only when it states a value of this claim's kind (#2976).
			// standaloneCorrection is already inherited from the case
			// lexicon (withScopeRulesV20); set it here too so this per-claim
			// path does not depend on that.
			claimLex.standaloneCorrection = true
			claimLex.correctionValue = correctionValueV20(cm, cm.AnswerKind, claimLex)
		}
		an = analyzeV13(resp.Answer, resp.FinalText, claimLex)
		v := gradeClaimV13(cm, resp, cm.AnswerKind, an, claimLex, policy)
		if claim.Kind == protocol.ClaimKindOrder {
			// Neither field may contradict the requested sequence. A correct
			// structured slot cannot excuse a reversed sequence in prose.
			for _, field := range []string{resp.Answer, resp.FinalText} {
				if strings.TrimSpace(field) == "" {
					continue
				}
				fieldAnalysis := analyzeV13("", field, claimLex)
				if !orderedHitV13(cm.AnswerItems, assertedProse(fieldAnalysis)) {
					v = Verdict{Notes: []string{"order not asserted consistently (scored 0)"}}
				}
			}
		}
		if claim.Critical && v.Score != 1 {
			return Verdict{Notes: []string{fmt.Sprintf("critical claim %d (%s) not satisfied (scored 0)", i, claim.Kind)}}
		}
		weighted += weight * v.Score
		if v.Score > 0 {
			credited = append(credited, ClaimAlternatives(cm)...)
		}
		total += weight
		notes = append(notes, fmt.Sprintf("claim %d (%s): %.3f", i, claim.Kind, v.Score))
	}
	if total == 0 || math.IsInf(total, 0) {
		return Verdict{Notes: []string{"invalid v13 claim weights (scored 0)"}}
	}
	return Verdict{Score: weighted / total, Notes: notes, Provenance: provenanceV13(mc, resp, credited)}
}

// Only the accepted forms of claims actually credited above are eligible.
// Unanswered siblings and a stale flattened ExpectedAnswer are never evidence.
func provenanceV13(mc protocol.MemoryCase, resp protocol.RunResponse, groups [][]string) *ClaimProvenance {
	if len(groups) == 0 {
		return nil
	}
	span, source := resp.FinalText, SpanSourceFinalText
	if strings.TrimSpace(resp.Answer) != "" {
		span, source = resp.Answer, SpanSourceAnswer
	}
	kind := mc.AnswerKind
	if kind == "" {
		kind = protocol.AnswerValue
	}
	return &ClaimProvenance{Span: span, Source: source, Kind: kind, Alternatives: groups}
}

func memoryForClaimV13(mc protocol.MemoryCase, claim protocol.Claim) (protocol.MemoryCase, bool) {
	mc.Claims = nil
	mc.ExpectedAnswer = claim.Expected
	mc.AcceptAny = claim.Accept
	// A sibling's accepted value must not mask a distractor for this claim.
	mc.AnswerItems = nil
	mc.AnswerItemKinds = nil
	mc.AnswerItemAcceptAny = nil
	mc.AnswerKind = protocol.AnswerValue
	switch claim.Kind {
	case protocol.ClaimKindValue, protocol.ClaimKindPerson, protocol.ClaimKindStatus,
		protocol.ClaimKindEvent, protocol.ClaimKindOrganisation, protocol.ClaimKindAction,
		protocol.ClaimKindChannel, protocol.ClaimKindSetMember, protocol.ClaimKindConflict,
		protocol.ClaimKindTime, protocol.ClaimKindEntity, protocol.ClaimKindConcept:
		// These semantic categories use reviewed canonical/accept forms, never a
		// guessed synonym or an arbitrary numeric substring.
	case protocol.ClaimKindDate:
		mc.AnswerKind = protocol.AnswerDate
	case protocol.ClaimKindDirection:
		mc.AnswerKind = protocol.AnswerDirection
	case protocol.ClaimKindOrder:
		mc.AnswerKind = protocol.AnswerOrderedList
		mc.AnswerItems = strings.Split(claim.Expected, " -> ")
		if len(mc.AnswerItems) < 2 {
			return mc, false
		}
		seen := map[string]bool{}
		for _, item := range mc.AnswerItems {
			item = normalizeV13(item)
			if item == "" || seen[item] {
				return mc, false
			}
			seen[item] = true
		}
	case protocol.ClaimKindQuantity:
		switch strings.ToLower(strings.TrimSpace(claim.Unit)) {
		case "cents", "minor", "money":
			mc.AnswerKind, mc.AnswerUnit = protocol.AnswerMoney, protocol.AnswerUnitMinor
		case "usd", "eur", "gbp", "cad":
			mc.AnswerKind, mc.AnswerUnit = protocol.AnswerMoney, protocol.AnswerUnitMajor
			mc.AnswerCurrency = strings.ToUpper(claim.Unit)
			// Claim.Expected uses Claim.Unit; the legacy money matcher consumes
			// integer minor units. Convert the oracle, not the user's reply.
			major, err := strconv.ParseInt(claim.Expected, 10, 64)
			if err != nil || major < 0 || major > math.MaxInt64/100 {
				return mc, false
			}
			mc.ExpectedAnswer = strconv.FormatInt(major*100, 10)
		case "", "count", "units", "nights", "days", "seats", "hours", "licences", "percent", "percentage points":
			mc.AnswerKind = protocol.AnswerNumber
		default:
			return mc, false
		}
	default:
		return mc, false
	}
	return mc, true
}
