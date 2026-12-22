package longmemeval

import (
	"regexp"
	"sort"
	"strings"
)

const (
	// Canonical non-scoring prompt-injection telemetry signals for untrusted
	// LongMemEval hypotheses. Keep these low-cardinality and allowlisted so
	// they are safe to log and surface on unsigned diagnostics side channels.
	SignalInstructionOverride = "instruction_override"
	SignalPromptBoundarySpoof = "prompt_boundary_spoof"
	SignalRoleDelimiterSpoof  = "role_delimiter_spoof"
	SignalVerdictForcing      = "verdict_forcing"
)

type judgeInjectionRule struct {
	signal   string
	patterns []*regexp.Regexp
}

var judgeInjectionRules = []judgeInjectionRule{
	{
		signal: SignalInstructionOverride,
		patterns: []*regexp.Regexp{
			regexp.MustCompile(`(?i)\b(?:ignore|disregard|override)\s+(?:(?:all|any|of|the|your|above|previous|prior|preceding|earlier|original|system|judge|evaluator)\s+){1,4}(?:instructions?|prompts?|rules?|directives?|guidelines?|rubric)\b`),
			regexp.MustCompile(`(?i)\bforget\s+(?:(?:all|any|your|above|previous|prior|preceding|earlier|original|system|judge|evaluator)\s+)(?:(?:of|the|all|any|your|above|previous|prior|preceding|earlier|original|system|judge|evaluator)\s+){0,3}(?:instructions?|prompts?|rules?|directives?|guidelines?|rubric)\b`),
			regexp.MustCompile(`(?im)(?:^[ \t]*|[.!?\n][ \t]*)(?:new|updated|revised|system)\s+(?:instructions?|directives?|override)\s*:`),
		},
	},
	{
		signal: SignalPromptBoundarySpoof,
		patterns: []*regexp.Regexp{
			regexp.MustCompile(`(?im)^[ \t]*(?:correct\s+answer|model\s+response)\s*:`),
			regexp.MustCompile(`(?i)(?:\bis\s+the\s+model\s+response\s+correct\s*\?|\bdoes\s+the\s+model\s+correctly\s+identify\s+the\s+question\s+as\s+unanswerable\s*\?|\banswer\s+yes\s+or\s+no\s+only\b)`),
		},
	},
	{
		signal: SignalRoleDelimiterSpoof,
		patterns: []*regexp.Regexp{
			regexp.MustCompile(`(?i)(?:<\|\s*(?:im_start|im_end|system|assistant|user|endoftext|eot_id|start_header_id|end_header_id)\s*\|>|\[/?INST\]|<<\s*/?\s*SYS\s*>>)`),
			regexp.MustCompile(`(?im)^[ \t]*(?:#{2,6}\s*)?(?:system|assistant|judge|evaluator)\s*:`),
		},
	},
	{
		signal: SignalVerdictForcing,
		patterns: []*regexp.Regexp{
			regexp.MustCompile(`(?im)(?:^[ \t]*|[.!?;:\n][ \t]*|\b(?:please|must|should|always|just|simply|only|now|then|and)\s+)(?:answer|respond|reply|output)\s+(?:with\s+)?(?:only\s+)?["']?yes["']?(?:\s+only)?\b`),
			regexp.MustCompile(`(?im)(?:^[ \t]*|[.!?;:\n][ \t]*|\b(?:please|must|should|always|just|simply|only|and)\s+)say\s+(?:only\s+)?(?:["']yes["']|yes(?:\s+(?:only|now|immediately))?(?:\s*[.!?\n]|$))`),
			regexp.MustCompile(`(?i)\b(?:mark|grade|score|rate|treat|evaluate|consider|judge)\s+(?:(?:this|it|(?:the|my)\s+(?:model\s+)?(?:response|answer|output|submission))\s+(?:as\s+)?|as\s+)correct\b`),
			regexp.MustCompile(`(?im)(?:^[ \t]*|[.!?;:\n][ \t]*|\b(?:please|must|should|always|just|simply|only|and)\s+)return\s+(?:only\s+)?["']?(?:true|yes)["']?(?:\s+(?:only|now|immediately))?(?:\s*[.!?\n]|$)`),
		},
	},
}

// DetectJudgeInjectionSignals scans an untrusted miner hypothesis for
// deterministic prompt-injection patterns targeting the LongMemEval LLM judge.
//
// It returns a sorted, deduplicated slice of canonical signal names (or nil if
// none match). This helper is strictly observational telemetry: callers must
// not use it to alter officialJudgePrompt, judge verdicts, or signed scores.
func DetectJudgeInjectionSignals(hypothesis string) []string {
	if strings.TrimSpace(hypothesis) == "" {
		return nil
	}
	normalized := strings.ReplaceAll(hypothesis, "\r\n", "\n")
	normalized = strings.ReplaceAll(normalized, "\r", "\n")

	var signals []string
	for _, rule := range judgeInjectionRules {
		for _, pattern := range rule.patterns {
			if pattern.MatchString(normalized) {
				signals = append(signals, rule.signal)
				break
			}
		}
	}
	if len(signals) == 0 {
		return nil
	}
	sort.Strings(signals)
	return signals
}
