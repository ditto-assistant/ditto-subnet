package challenge

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"sort"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Bench v20 realization, semantic decoys, and pack policy 20 seed-sensitivity
// primitives (docs/bench-v20-generalization.md).
//
// Everything in this file is deterministic and model-free: the scorer or
// offline tool supplies a signed RealizationBank (built from a pinned model
// under the secret season seed), and RealizePack is a pure function of
// (original pack, bank, secret/options) that any verifier can replay byte for
// byte once the season secret and bank are published at reveal.

const (
	// RealizationBankContractV1 identifies the signed realization bank format.
	RealizationBankContractV1 = "dittobench-realization-bank/v1"

	// DefaultDecoysPerCase is the v20 default number of record-derived semantic
	// decoys injected per case across visible waves (M10).
	DefaultDecoysPerCase = 2

	// V20MaxRecordTemplateCoverage and V20MaxQuestionTemplateCoverage are the
	// pack policy 20 seed-sensitivity ceilings across qualification seeds (M2).
	V20MaxRecordTemplateCoverage   = 0.85
	V20MaxQuestionTemplateCoverage = 0.85
)

// RealizationBank maps value-blind skeleton digests to verified model-generated
// surface realizations and record-derived semantic decoy templates.
type RealizationBank struct {
	Contract string `json:"contract"`
	Model    string `json:"model,omitempty"`
	StyleKey string `json:"style_key,omitempty"`
	// Paraphrases maps SkeletonDigest -> ordered list of candidate skeleton
	// paraphrases using the exact same {S0}, {S1}, ... placeholders.
	Paraphrases map[string][]string `json:"paraphrases"`
	// Decoys maps an evidence record's SkeletonDigest -> ordered list of
	// non-entailing decoy skeletons using the same placeholders. When a decoy
	// is instantiated, the case's gold value slot is replaced with a fresh
	// non-colliding decoy value that is also registered in distractor_answers.
	Decoys map[string][]string `json:"decoys,omitempty"`
}

// Digest returns the canonical SHA-256 of the bank's deterministic JSON form.
// Go's encoding/json sorts map keys lexicographically, so Digest is stable.
func (b RealizationBank) Digest() (string, error) {
	raw, err := json.Marshal(b)
	if err != nil {
		return "", err
	}
	return Digest(raw), nil
}

// RealizeOptions configures a deterministic RealizePack pass.
type RealizeOptions struct {
	// SeasonSecret is the secret 32-byte season key (or any non-empty key in
	// offline tests) used for HMAC variant selection, entity renaming, and
	// decoy placement.
	SeasonSecret []byte
	// SliceSeed binds the realization to one column's slice seed.
	SliceSeed string
	// DecoysPerCase is how many semantic decoys to inject per case when decoy
	// templates exist for its evidence records. Zero disables decoy injection;
	// negative defaults to DefaultDecoysPerCase.
	DecoysPerCase int
	// DisableRename skips entity renaming (useful for isolated diagnostics).
	DisableRename bool
}

// RealizeReport records the exact audit outcome of RealizePack.
type RealizeReport struct {
	SourcePackSHA256  string         `json:"source_pack_sha256"`
	BankSHA256        string         `json:"bank_sha256"`
	RealizedSHA256    string         `json:"realized_sha256"`
	TotalRecords      int            `json:"total_records"`
	RealizedRecords   int            `json:"realized_records"`
	FallbackRecords   int            `json:"fallback_records"`
	TotalQuestions    int            `json:"total_questions"`
	RealizedQuestions int            `json:"realized_questions"`
	FallbackQuestions int            `json:"fallback_questions"`
	DecoysInjected    int            `json:"decoys_injected"`
	RenamedEntities   int            `json:"renamed_entities"`
	NearTwinsKept     int            `json:"near_twins_kept"`
	DroppedCaseIDs    []string       `json:"dropped_case_ids,omitempty"`
	DropReasons       map[string]int `json:"drop_reasons,omitempty"`
	UnrealizedCaseIDs []string       `json:"unrealized_case_ids,omitempty"`
}

// MaxCollectPackFillerSkeletons caps how many repeated non-evidence filler
// templates CollectPackSkeletons adds after all evidence and question
// skeletons so template-based filler is realized without blowing the bank
// budget on generators that emit thousands of unique one-off filler notes.
const MaxCollectPackFillerSkeletons = 30

// SkeletonEntry is one unique value-blind record or question skeleton extracted
// from a pack for scorer-side realization bank construction.
type SkeletonEntry struct {
	Digest   string `json:"digest"`
	Kind     string `json:"kind"` // "record" | "question"
	Skeleton string `json:"skeleton"`
}

// CollectPackSkeletons extracts the deduplicated value-blind record and
// question skeletons that RealizePack will look up in a RealizationBank.
// Evidence records (cited in at least one case's EvidencePairIDs) and case
// questions are always collected first; repeated non-evidence filler templates
// (appearing >= 2 times) are appended up to MaxCollectPackFillerSkeletons so
// template generators get full-pack realization without paying to realize
// thousands of unique one-off filler notes.
func CollectPackSkeletons(pack Pack, opts RealizeOptions) ([]SkeletonEntry, error) {
	if len(opts.SeasonSecret) == 0 {
		return nil, errors.New("realize: season secret must be non-empty")
	}
	var rename EntityRenameMap
	if !opts.DisableRename {
		rename = BuildEntityRenameMap(pack, opts.SeasonSecret, opts.SliceSeed)
	}
	packValues := collectPackValues(pack)
	evidenceIDs := map[string]bool{}
	for _, c := range pack.Cases {
		for _, id := range c.EvidencePairIDs {
			evidenceIDs[id] = true
		}
	}
	primaryByDigest := map[string]SkeletonEntry{}
	fillerByDigest := map[string]SkeletonEntry{}
	fillerCounts := map[string]int{}
	for _, w := range pack.MemoryWaves {
		for _, pr := range w.Pairs {
			skel, _, digest := Skeletonize(pr.Prompt, packValues, rename)
			if evidenceIDs[pr.PairID] {
				primaryByDigest[digest] = SkeletonEntry{
					Digest:   digest,
					Kind:     "record",
					Skeleton: skel,
				}
			} else {
				fillerCounts[digest]++
				if _, exists := fillerByDigest[digest]; !exists {
					fillerByDigest[digest] = SkeletonEntry{
						Digest:   digest,
						Kind:     "record",
						Skeleton: skel,
					}
				}
			}
		}
	}
	for _, c := range pack.Cases {
		skel, _, digest := Skeletonize(c.Question, packValues, rename)
		if _, exists := primaryByDigest[digest]; !exists {
			primaryByDigest[digest] = SkeletonEntry{
				Digest:   digest,
				Kind:     "question",
				Skeleton: skel,
			}
		}
	}
	primary := make([]SkeletonEntry, 0, len(primaryByDigest))
	for _, entry := range primaryByDigest {
		primary = append(primary, entry)
	}
	sort.Slice(primary, func(i, j int) bool { return primary[i].Digest < primary[j].Digest })

	type rankedFiller struct {
		entry SkeletonEntry
		count int
	}
	var fillers []rankedFiller
	for digest, entry := range fillerByDigest {
		if _, alreadyPrimary := primaryByDigest[digest]; alreadyPrimary {
			continue
		}
		if fillerCounts[digest] < 2 {
			continue
		}
		fillers = append(fillers, rankedFiller{entry: entry, count: fillerCounts[digest]})
	}
	sort.Slice(fillers, func(i, j int) bool {
		if fillers[i].count != fillers[j].count {
			return fillers[i].count > fillers[j].count
		}
		return fillers[i].entry.Digest < fillers[j].entry.Digest
	})
	if len(fillers) > MaxCollectPackFillerSkeletons {
		fillers = fillers[:MaxCollectPackFillerSkeletons]
	}
	out := make([]SkeletonEntry, 0, len(primary)+len(fillers))
	out = append(out, primary...)
	for _, f := range fillers {
		out = append(out, f.entry)
	}
	return out, nil
}

// SliceColumnRealization is the compact audit record attached to a bench >= 20
// SliceDatasetColumn when the column was realized before encoding.
type SliceColumnRealization struct {
	SourcePackSHA256 string   `json:"source_pack_sha256"`
	BankSHA256       string   `json:"bank_sha256"`
	RealizedSHA256   string   `json:"realized_sha256"`
	Model            string   `json:"model,omitempty"`
	FallbackRecords  int      `json:"fallback_records"`
	DecoysInjected   int      `json:"decoys_injected"`
	DroppedCaseIDs   []string `json:"dropped_case_ids,omitempty"`
}

// EntityRenameMap holds a deterministic, gazetteer-safe, edit-distance-aware
// bijection from original proper names / handles to season pseudo-names.
type EntityRenameMap struct {
	Forward       map[string]string
	Reverse       map[string]string
	NearTwinsKept int
}

// ParaphraseCheck is the outcome of the structural paraphrase verifier.
type ParaphraseCheck struct {
	OK     bool
	Reason string
}

var (
	slotRe               = regexp.MustCompile(`\{S\d+\}`)
	capTokenRe           = regexp.MustCompile(`\b[A-Z][a-z]{2,}(?:-[A-Z][a-z]+)?\b`)
	quotedHandleRe       = regexp.MustCompile(`["“']([A-Za-z][A-Za-z0-9_-]{2,24})["”']`)
	numberOrDateRe       = regexp.MustCompile(`\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}|\$?\d[\d,]*(?:\.\d+)?%?)\b`)
	wordTokenRe          = regexp.MustCompile(`[A-Za-z][A-Za-z'-]*`)
	nonAlnumTrimRe       = regexp.MustCompile(`^[^A-Za-z0-9]+|[^A-Za-z0-9]+$`)
	whitespaceCollapseRe = regexp.MustCompile(`\s+`)
)

// gazetteerAllowlist protects real-world geographical, calendar, currency, and
// common lookup entities so legitimate general lookup tables (e.g. country /
// city / ISO / IATA tables) continue working under v20 entity renaming.
var gazetteerAllowlist = map[string]bool{
	// Days and months
	"monday": true, "tuesday": true, "wednesday": true, "thursday": true,
	"friday": true, "saturday": true, "sunday": true,
	"january": true, "february": true, "march": true, "april": true,
	"may": true, "june": true, "july": true, "august": true,
	"september": true, "october": true, "november": true, "december": true,
	// Continents and countries (common English forms)
	"africa": true, "antarctica": true, "asia": true, "europe": true, "oceania": true,
	"america": true, "argentina": true, "australia": true, "austria": true,
	"belgium": true, "brazil": true, "bulgaria": true, "canada": true, "chile": true,
	"china": true, "colombia": true, "croatia": true, "cyprus": true, "czechia": true,
	"denmark": true, "egypt": true, "estonia": true, "ethiopia": true, "finland": true,
	"france": true, "germany": true, "ghana": true, "greece": true, "hungary": true,
	"iceland": true, "india": true, "indonesia": true, "ireland": true, "israel": true,
	"italy": true, "japan": true, "jordan": true, "kenya": true, "korea": true, "south": true, "north": true, "tanzania": true,
	"latvia": true, "lithuania": true, "luxembourg": true, "malaysia": true,
	"malta": true, "mexico": true, "morocco": true, "netherlands": true, "nigeria": true,
	"norway": true, "pakistan": true, "peru": true, "philippines": true, "poland": true,
	"portugal": true, "qatar": true, "romania": true, "scotland": true, "serbia": true,
	"singapore": true, "slovakia": true, "slovenia": true, "spain": true, "sweden": true,
	"switzerland": true, "taiwan": true, "thailand": true, "tunisia": true, "turkey": true,
	"ukraine": true, "uruguay": true, "vietnam": true, "wales": true, "england": true,
	// Major world cities & capitals
	"amsterdam": true, "athens": true, "auckland": true, "baltimore": true, "bangkok": true, "barcelona": true,
	"beijing": true, "berlin": true, "bern": true, "bogota": true, "boston": true,
	"brussels": true, "bucharest": true, "budapest": true, "cairo": true, "calgary": true,
	"chicago": true, "copenhagen": true, "dallas": true, "delhi": true, "denver": true,
	"dubai": true, "dublin": true, "durham": true, "edinburgh": true, "florence": true, "frankfurt": true,
	"geneva": true, "glasgow": true, "hamburg": true, "hanoi": true, "helsinki": true,
	"houston": true, "istanbul": true, "jakarta": true, "kyoto": true, "lagos": true,
	"lima": true, "lisbon": true, "london": true, "lyon": true, "madrid": true,
	"manchester": true, "manila": true, "melbourne": true, "miami": true, "milan": true,
	"montreal": true, "mumbai": true, "munich": true, "nairobi": true, "naples": true,
	"osaka": true, "oslo": true, "ottawa": true, "paris": true, "perth": true,
	"philadelphia": true, "phoenix": true, "portland": true, "porto": true, "prague": true, "providence": true, "reykjavik": true,
	"rome": true, "rotterdam": true, "santiago": true, "seattle": true, "seoul": true,
	"seville": true, "shanghai": true, "sofia": true, "stockholm": true, "sydney": true,
	"taipei": true, "tallinn": true, "tokyo": true, "toronto": true, "valencia": true,
	"vancouver": true, "venice": true, "vienna": true, "warsaw": true, "zurich": true,
	// Languages, currencies, and common sentence-starter / grammar words
	"english": true, "french": true, "german": true, "spanish": true, "italian": true,
	"portuguese": true, "japanese": true, "chinese": true, "korean": true, "arabic": true,
	"dollar": true, "euro": true, "pound": true, "yen": true, "franc": true, "krone": true,
	"monday's": true, "tuesday's": true, "wednesday's": true, "thursday's": true,
	"friday's": true, "saturday's": true, "sunday's": true,
	// Compass directions and short day/month abbreviations
	"east": true, "west": true, "northeast": true, "northwest": true,
	"southeast": true, "southwest": true,
	"jan": true, "feb": true, "mar": true, "apr": true, "jun": true,
	"jul": true, "aug": true, "sep": true, "sept": true, "oct": true,
	"nov": true, "dec": true,
	"mon": true, "tue": true, "tues": true, "wed": true, "thu": true,
	"thur": true, "thurs": true, "fri": true, "sat": true, "sun": true,
}

var commonSentenceStarters = map[string]bool{
	"the": true, "this": true, "that": true, "these": true, "those": true,
	"when": true, "where": true, "which": true, "what": true, "who": true, "whom": true,
	"whose": true, "while": true, "after": true, "before": true, "since": true,
	"until": true, "during": true, "under": true, "over": true, "from": true,
	"with": true, "without": true, "about": true, "into": true, "onto": true,
	"every": true, "each": true, "both": true, "either": true, "neither": true,
	"none": true, "some": true, "many": true, "most": true, "several": true,
	"first": true, "second": true, "third": true, "last": true, "next": true,
	"only": true, "just": true, "also": true, "still": true, "never": true,
	"always": true, "often": true, "today": true, "yesterday": true, "tomorrow": true,
	"please": true, "note": true, "noted": true, "update": true, "updated": true,
	"remember": true, "check": true, "list": true, "name": true, "give": true,
	"tell": true, "find": true, "show": true, "have": true, "has": true, "had": true,
	"does": true, "did": true, "was": true, "were": true, "are": true, "can": true,
	"could": true, "would": true, "should": true, "will": true, "might": true,
	"here": true, "there": true, "they": true, "them": true, "their": true,
	"she": true, "her": true, "him": true, "his": true, "our": true, "your": true,
	"yes": true, "sure": true, "okay": true, "thanks": true, "got": true,
	"however": true, "actually": true, "instead": true, "earlier": true, "later": true,
	"recently": true, "currently": true, "originally": true, "initially": true,
	"formerly": true, "previously": true, "finally": true, "now": true, "then": true,
	"but": true, "and": true, "for": true, "nor": true, "yet": true, "not": true,
	"one": true, "two": true, "three": true, "four": true, "five": true,
	"six": true, "seven": true, "eight": true, "nine": true, "ten": true,
	"someone": true, "anyone": true, "everyone": true, "nobody": true, "nothing": true,
}

var linkageStopwords = map[string]bool{
	"the": true, "and": true, "that": true, "this": true, "with": true, "from": true,
	"have": true, "has": true, "had": true, "were": true, "was": true, "are": true,
	"been": true, "being": true, "will": true, "would": true, "could": true, "should": true,
	"about": true, "into": true, "over": true, "under": true, "their": true, "there": true,
	"they": true, "them": true, "your": true, "what": true, "which": true, "where": true,
	"when": true, "whom": true, "whose": true, "does": true, "still": true, "now": true,
	"currently": true, "presently": true, "right": true, "please": true, "tell": true,
	"name": true, "list": true, "give": true, "known": true, "used": true, "uses": true,
	"most": true, "more": true, "some": true, "many": true, "much": true, "very": true,
	"just": true, "only": true, "also": true, "than": true, "then": true, "here": true,
}

var negationWords = map[string]bool{
	"no": true, "not": true, "never": true, "none": true, "neither": true,
	"nor": true, "nobody": true, "nothing": true, "nowhere": true, "without": true,
	"cannot": true, "can't": true, "won't": true, "don't": true, "doesn't": true,
	"didn't": true, "isn't": true, "aren't": true, "wasn't": true, "weren't": true,
	"hasn't": true, "haven't": true, "hadn't": true, "wouldn't": true, "shouldn't": true,
	"couldn't": true,
}

// litotesPhrases are positive idioms that contain a negation word (e.g. "never
// misses a Thursday"). Dropping or rephrasing them as positive ("every Thursday")
// is checked conservatively.
var litotesPhrases = []string{
	"never misses", "never miss", "never missed", "never fails", "never fail",
	"never skips", "never skip", "not without", "no less than",
}

var quantifierClasses = map[string]string{
	"every": "universal", "each": "universal", "all": "universal",
	"only": "exclusive", "sole": "exclusive", "solely": "exclusive",
	"both":    "dual",
	"neither": "none", "none": "none",
}

var changeCueWords = map[string]bool{
	"before": true, "after": true, "since": true, "until": true, "prior": true,
	"following": true, "earlier": true, "later": true, "switched": true, "switch": true,
	"moved": true, "move": true, "replaced": true, "replace": true, "replaces": true,
	"changed": true, "change": true, "stopped": true, "stop": true, "quit": true,
	"cancelled": true, "canceled": true, "dropped": true, "retired": true,
	"handed": true, "swapped": true, "transferred": true, "instead": true,
	"formerly": true, "previously": true, "originally": true, "anymore": true,
}

var pseudoOnsets = []string{
	"b", "br", "c", "cr", "d", "dr", "f", "fl", "g", "gr", "h", "k", "kr",
	"l", "m", "n", "p", "pr", "r", "s", "st", "t", "tr", "v", "w", "z",
}

var pseudoVowels = []string{"a", "e", "i", "o", "u", "ae", "ai", "ea", "io", "oa"}

var pseudoCodas = []string{
	"l", "n", "r", "s", "t", "k", "m", "d", "nd", "nt", "rn", "st", "lt", "rd", "sk", "ck",
}

func hmacUint64(secret []byte, domain, input string) uint64 {
	mac := hmac.New(sha256.New, secret)
	mac.Write([]byte(domain))
	mac.Write([]byte{0})
	mac.Write([]byte(input))
	sum := mac.Sum(nil)
	return binary.BigEndian.Uint64(sum[:8])
}

func pseudoName(secret []byte, sliceSeed, orig string, attempt int) string {
	h := hmacUint64(secret, "ditto-v20-rename", fmt.Sprintf("%s\x00%s\x00%d", sliceSeed, orig, attempt))
	o1 := pseudoOnsets[h%uint64(len(pseudoOnsets))]
	h /= uint64(len(pseudoOnsets))
	v1 := pseudoVowels[h%uint64(len(pseudoVowels))]
	h /= uint64(len(pseudoVowels))
	c1 := pseudoCodas[h%uint64(len(pseudoCodas))]
	h /= uint64(len(pseudoCodas))
	v2 := pseudoVowels[h%uint64(len(pseudoVowels))]
	h /= uint64(len(pseudoVowels))
	c2 := pseudoCodas[h%uint64(len(pseudoCodas))]
	raw := o1 + v1 + c1 + v2 + c2
	if len(raw) == 0 {
		return "Kaelen"
	}
	return strings.ToUpper(raw[:1]) + raw[1:]
}

// damerauLevenshtein computes the optimal string alignment distance between
// two strings (case-folded) so near-twin detection matches real agent typo
// budgets (1-2 edits).
func damerauLevenshtein(a, b string) int {
	ra := []rune(strings.ToLower(a))
	rb := []rune(strings.ToLower(b))
	la, lb := len(ra), len(rb)
	if la == 0 {
		return lb
	}
	if lb == 0 {
		return la
	}
	d := make([][]int, la+1)
	for i := range d {
		d[i] = make([]int, lb+1)
		d[i][0] = i
	}
	for j := 0; j <= lb; j++ {
		d[0][j] = j
	}
	for i := 1; i <= la; i++ {
		for j := 1; j <= lb; j++ {
			cost := 1
			if ra[i-1] == rb[j-1] {
				cost = 0
			}
			m := d[i-1][j] + 1
			if ins := d[i][j-1] + 1; ins < m {
				m = ins
			}
			if sub := d[i-1][j-1] + cost; sub < m {
				m = sub
			}
			if i > 1 && j > 1 && ra[i-1] == rb[j-2] && ra[i-2] == rb[j-1] {
				if tr := d[i-2][j-2] + cost; tr < m {
					m = tr
				}
			}
			d[i][j] = m
		}
	}
	return d[la][lb]
}

// mutateSingleEdit produces a deterministic variant at exact edit distance 1
// from base, preserving capitalization, used to preserve near-twin traps under
// entity renaming.
func mutateSingleEdit(base string, secret []byte, key string) string {
	rs := []rune(base)
	if len(rs) < 3 {
		return base + "a"
	}
	h := hmacUint64(secret, "ditto-v20-twin", key)
	idx := 1 + int(h%uint64(len(rs)-2))
	vowels := []rune{'a', 'e', 'i', 'o', 'u'}
	orig := rs[idx]
	for _, cand := range vowels {
		if cand != unicode.ToLower(orig) {
			rs[idx] = cand
			return string(rs)
		}
	}
	rs[idx] = 'a'
	return string(rs)
}

func isLowerOrPluralIn(tok string, lowerWords map[string]bool) bool {
	low := strings.ToLower(tok)
	if lowerWords[low] || lowerWords[low+"s"] || lowerWords[low+"es"] {
		return true
	}
	if strings.HasSuffix(low, "s") && len(low) > 3 && lowerWords[strings.TrimSuffix(low, "s")] {
		return true
	}
	if strings.HasSuffix(low, "ies") && len(low) > 4 && lowerWords[strings.TrimSuffix(low, "ies")+"y"] {
		return true
	}
	if strings.HasSuffix(low, "y") && len(low) > 3 && lowerWords[strings.TrimSuffix(low, "y")+"ies"] {
		return true
	}
	return false
}

// BuildEntityRenameMap derives a deterministic, gazetteer-safe, near-twin-aware
// entity rename bijection for a pack.
//
// Rules (docs/bench-v20-generalization.md sections 3.3, 3.4, 8):
//  1. Real-world gazetteer entities (countries, cities, calendar words,
//     currencies) are never renamed.
//  2. Any capitalized token whose lowercase or plural form appears anywhere in
//     the pack is a kind word (e.g. "Snooker" / "Hall") and is never renamed.
//  3. Near-twin pairs (Damerau-Levenshtein distance 1..2) are mapped to
//     near-twin pseudo-names (preserving distance 1) so look-alike traps stay
//     equally sharp.
func BuildEntityRenameMap(p Pack, seasonSecret []byte, sliceSeed string) EntityRenameMap {
	res := EntityRenameMap{
		Forward: map[string]string{},
		Reverse: map[string]string{},
	}
	var corpus []string
	for _, w := range p.MemoryWaves {
		for _, pr := range w.Pairs {
			corpus = append(corpus, pr.Prompt, pr.Response)
		}
	}
	for _, c := range p.Cases {
		corpus = append(corpus, c.Question, c.ExpectedAnswer)
		corpus = append(corpus, c.AcceptAny...)
		corpus = append(corpus, c.DistractorAnswers...)
		corpus = append(corpus, c.DumpGuard...)
		if c.ForbiddenAnswer != "" {
			corpus = append(corpus, c.ForbiddenAnswer)
		}
		corpus = append(corpus, c.AnswerItems...)
		for _, alts := range c.AnswerItemAcceptAny {
			corpus = append(corpus, alts...)
		}
	}

	lowerWords := map[string]bool{}
	upperWords := map[string]bool{}
	candidates := map[string]bool{}
	quotedHandles := map[string]bool{}

	for _, text := range corpus {
		for _, w := range wordTokenRe.FindAllString(text, -1) {
			if len(w) > 0 && unicode.IsLower(rune(w[0])) {
				lowerWords[strings.ToLower(w)] = true
			} else if len(w) >= 3 && w == strings.ToUpper(w) {
				upperWords[strings.ToLower(w)] = true
			}
		}
		for _, m := range quotedHandleRe.FindAllStringSubmatch(text, -1) {
			if len(m) >= 2 && len(m[1]) >= 3 {
				quotedHandles[m[1]] = true
			}
		}
		for _, m := range capTokenRe.FindAllString(text, -1) {
			candidates[m] = true
		}
	}

	// Protect direction phrases (including every accepted synonym from
	// grade.ClaimAlternatives / grade.DirectionPhrases), date/money/number
	// tokens, and identifiers containing underscores/digits from entity
	// renaming so typed graders never lose grounding.
	protectedTokens := map[string]bool{}
	gradingVersion := p.GradingBenchVersion
	if !SupportsGradingBenchVersion(gradingVersion) {
		gradingVersion = GradingBenchVersion
	}
	for _, c := range p.Cases {
		if c.AnswerKind == protocol.AnswerDirection || c.AnswerKind == protocol.AnswerDate || c.AnswerKind == protocol.AnswerMoney || c.AnswerKind == protocol.AnswerNumber {
			fields := append(append(append([]string{c.ExpectedAnswer, c.ForbiddenAnswer}, c.AcceptAny...), c.DistractorAnswers...), c.DumpGuard...)
			for _, grp := range grade.ClaimAlternatives(c.GradingCaseAt(gradingVersion)) {
				fields = append(fields, grp...)
			}
			if c.AnswerKind == protocol.AnswerDirection {
				for _, f := range append([]string{c.ExpectedAnswer, c.ForbiddenAnswer}, c.DistractorAnswers...) {
					fields = append(fields, grade.DirectionPhrases(f)...)
				}
			}
			for _, field := range fields {
				for _, w := range wordTokenRe.FindAllString(field, -1) {
					protectedTokens[strings.ToLower(w)] = true
				}
			}
		}
	}

	// Collect eligible proper-name tokens and quoted handles in sorted order.
	eligibleSet := map[string]bool{}
	for tok := range candidates {
		low := strings.ToLower(tok)
		if gazetteerAllowlist[low] || commonSentenceStarters[low] || protectedTokens[low] || upperWords[low] {
			continue
		}
		if isLowerOrPluralIn(tok, lowerWords) {
			continue
		}
		eligibleSet[tok] = true
	}
	for h := range quotedHandles {
		low := strings.ToLower(h)
		if strings.ContainsAny(h, "_0123456789") {
			continue
		}
		if gazetteerAllowlist[low] || commonSentenceStarters[low] || protectedTokens[low] || upperWords[low] {
			continue
		}
		if isLowerOrPluralIn(h, lowerWords) {
			continue
		}
		eligibleSet[h] = true
	}

	eligible := make([]string, 0, len(eligibleSet))
	for tok := range eligibleSet {
		eligible = append(eligible, tok)
	}
	sort.Strings(eligible)

	used := map[string]bool{}
	for _, tok := range eligible {
		used[strings.ToLower(tok)] = true
	}
	// Never emit a pseudo-name that collides with any existing word in the
	// pack corpus (prevents accidental answer_leak or distractor collisions).
	for w := range lowerWords {
		used[w] = true
	}
	for tok := range candidates {
		used[strings.ToLower(tok)] = true
	}

	// Detect near-twin clusters (edit distance 1..2) so twin partners get
	// derived 1-edit pseudo-names rather than unrelated names.
	twinOf := map[string]string{}
	for i := 0; i < len(eligible); i++ {
		if _, seen := twinOf[eligible[i]]; seen {
			continue
		}
		for j := i + 1; j < len(eligible); j++ {
			if _, seen := twinOf[eligible[j]]; seen {
				continue
			}
			if dist := damerauLevenshtein(eligible[i], eligible[j]); dist >= 1 && dist <= 2 {
				twinOf[eligible[j]] = eligible[i]
				res.NearTwinsKept++
				break
			}
		}
	}

	// Assign base names first, then derive twin names from their partners.
	for _, tok := range eligible {
		if _, isTwin := twinOf[tok]; isTwin {
			continue
		}
		var mapped string
		for attempt := 0; attempt < 32; attempt++ {
			cand := pseudoName(seasonSecret, sliceSeed, tok, attempt)
			if unicode.IsLower(rune(tok[0])) {
				cand = strings.ToLower(cand)
			}
			if !used[strings.ToLower(cand)] {
				mapped = cand
				break
			}
		}
		if mapped == "" {
			continue
		}
		used[strings.ToLower(mapped)] = true
		res.Forward[tok] = mapped
		res.Reverse[mapped] = tok
	}
	for _, tok := range eligible {
		partner, isTwin := twinOf[tok]
		if !isTwin {
			continue
		}
		base, ok := res.Forward[partner]
		if !ok {
			continue
		}
		var mapped string
		for attempt := 0; attempt < 16; attempt++ {
			cand := mutateSingleEdit(base, seasonSecret, fmt.Sprintf("%s:%s:%d", sliceSeed, tok, attempt))
			if unicode.IsLower(rune(tok[0])) {
				cand = strings.ToLower(cand)
			}
			if !used[strings.ToLower(cand)] && damerauLevenshtein(cand, base) == 1 {
				mapped = cand
				break
			}
		}
		if mapped == "" {
			// Fail closed for near-twin preservation: keep both original names
			// untouched rather than erasing the look-alike trap.
			delete(res.Reverse, res.Forward[partner])
			delete(res.Forward, partner)
			continue
		}
		used[strings.ToLower(mapped)] = true
		res.Forward[tok] = mapped
		res.Reverse[mapped] = tok
	}
	return res
}

// ApplyRename replaces every mapped entity token in text on word boundaries in
// a single simultaneous pass so no replacement output can ever be rewritten by
// another key.
func (m EntityRenameMap) Apply(text string) string {
	if len(m.Forward) == 0 || text == "" {
		return text
	}
	var b strings.Builder
	b.Grow(len(text))
	i := 0
	for i < len(text) {
		r, size := utf8.DecodeRuneInString(text[i:])
		if !isWordRune(r) {
			b.WriteString(text[i : i+size])
			i += size
			continue
		}
		// Consume one word token (including hyphenated compounds like
		// "North-Dock" when mapped as a whole key, otherwise falling back to
		// individual word segments).
		start := i
		for i < len(text) {
			r2, s2 := utf8.DecodeRuneInString(text[i:])
			if !isWordRune(r2) {
				break
			}
			i += s2
		}
		// Check for a hyphenated compound match starting at start (e.g.
		// "North-Dock" where capTokenRe matched across '-').
		if i < len(text) && text[i] == '-' {
			j := i + 1
			for j < len(text) {
				r2, s2 := utf8.DecodeRuneInString(text[j:])
				if !isWordRune(r2) {
					break
				}
				j += s2
			}
			if j > i+1 {
				if repl, ok := m.Forward[text[start:j]]; ok {
					b.WriteString(repl)
					i = j
					continue
				}
			}
		}
		tok := text[start:i]
		if repl, ok := m.Forward[tok]; ok {
			b.WriteString(repl)
		} else {
			b.WriteString(tok)
		}
	}
	return b.String()
}

func isWordRune(r rune) bool {
	return unicode.IsLetter(r) || unicode.IsDigit(r) || r == '_'
}

// Skeletonize masks graded values, numbers/dates, and mapped entities into
// numbered placeholders {S0}, {S1}, ... so a model paraphraser never sees
// graded values. Returns the skeleton string, the ordered slot values, and
// the canonical SHA-256 digest of the skeleton.
func Skeletonize(text string, values []string, rename EntityRenameMap) (string, []string, string) {
	// Deduplicate and sort values longest-first so multi-word answers mask
	// atomically before shorter substrings.
	valSet := map[string]bool{}
	var uniqVals []string
	for _, v := range values {
		v = strings.TrimSpace(v)
		if len(v) < 2 || valSet[v] {
			continue
		}
		valSet[v] = true
		uniqVals = append(uniqVals, v)
	}
	for k := range rename.Forward {
		if len(k) >= 2 && !valSet[k] {
			valSet[k] = true
			uniqVals = append(uniqVals, k)
		}
	}
	sort.Slice(uniqVals, func(i, j int) bool {
		if len(uniqVals[i]) != len(uniqVals[j]) {
			return len(uniqVals[i]) > len(uniqVals[j])
		}
		return uniqVals[i] < uniqVals[j]
	})

	type span struct {
		start, end int
		val        string
	}
	var spans []span
	occupied := make([]bool, len(text))

	markSpan := func(start, end int, val string) {
		for k := start; k < end; k++ {
			if occupied[k] {
				return
			}
		}
		for k := start; k < end; k++ {
			occupied[k] = true
		}
		spans = append(spans, span{start: start, end: end, val: val})
	}

	for _, v := range uniqVals {
		offset := 0
		for offset < len(text) {
			idx := strings.Index(text[offset:], v)
			if idx < 0 {
				break
			}
			pos := offset + idx
			end := pos + len(v)
			leftOK := pos == 0
			if !leftOK {
				r, _ := utf8.DecodeLastRuneInString(text[:pos])
				leftOK = !isWordRune(r)
			}
			rightOK := end == len(text)
			if !rightOK {
				r, _ := utf8.DecodeRuneInString(text[end:])
				rightOK = !isWordRune(r)
			}
			if leftOK && rightOK {
				markSpan(pos, end, v)
			}
			offset = pos + 1
		}
	}

	for _, loc := range numberOrDateRe.FindAllStringIndex(text, -1) {
		markSpan(loc[0], loc[1], text[loc[0]:loc[1]])
	}

	sort.Slice(spans, func(i, j int) bool { return spans[i].start < spans[j].start })

	var b strings.Builder
	slots := make([]string, 0, len(spans))
	slotIdxByVal := map[string]int{}
	cursor := 0
	for _, sp := range spans {
		b.WriteString(text[cursor:sp.start])
		idx, ok := slotIdxByVal[sp.val]
		if !ok {
			idx = len(slots)
			slotIdxByVal[sp.val] = idx
			slots = append(slots, sp.val)
		}
		fmt.Fprintf(&b, "{S%d}", idx)
		cursor = sp.end
	}
	b.WriteString(text[cursor:])
	skel := b.String()
	return skel, slots, SkeletonDigest(skel)
}

// SkeletonDigest returns the canonical SHA-256 of a whitespace-normalized
// skeleton string.
func SkeletonDigest(skeleton string) string {
	norm := strings.TrimSpace(whitespaceCollapseRe.ReplaceAllString(skeleton, " "))
	sum := sha256.Sum256([]byte(norm))
	return hex.EncodeToString(sum[:])
}

// FillSkeleton substitutes {S0}, {S1}, ... back with slot values (applying
// rename to each slot value when non-empty).
func FillSkeleton(skeleton string, slots []string, rename EntityRenameMap) string {
	return slotRe.ReplaceAllStringFunc(skeleton, func(tok string) string {
		var idx int
		if _, err := fmt.Sscanf(tok, "{S%d}", &idx); err != nil || idx < 0 || idx >= len(slots) {
			return tok
		}
		return rename.Apply(slots[idx])
	})
}

func slotMultiset(s string) map[string]int {
	out := map[string]int{}
	for _, m := range slotRe.FindAllString(s, -1) {
		out[m]++
	}
	return out
}

func negationCount(s string) int {
	low := strings.ToLower(s)
	for _, lit := range litotesPhrases {
		low = strings.ReplaceAll(low, lit, " ")
	}
	n := 0
	for _, w := range wordTokenRe.FindAllString(low, -1) {
		if negationWords[w] {
			n++
		}
	}
	return n
}

func quantifierSet(s string) map[string]bool {
	out := map[string]bool{}
	for _, w := range wordTokenRe.FindAllString(strings.ToLower(s), -1) {
		if cls, ok := quantifierClasses[w]; ok {
			out[cls] = true
		}
	}
	return out
}

func hasChangeCue(s string) bool {
	for _, w := range wordTokenRe.FindAllString(strings.ToLower(s), -1) {
		if changeCueWords[w] {
			return true
		}
	}
	return false
}

// CheckParaphrase runs layer 2 of the v20 semantic-invariance verifier on a
// candidate skeleton paraphrase against the original skeleton:
//  1. Identical slot multiset ({S0}, {S1}, ...).
//  2. Negation polarity equality (modulo positive litotes idioms).
//  3. Quantifier class preservation ("every", "each", "all", "only", "both",
//     "neither", "none" may not be dropped).
//  4. Change / temporal-order cues may be reworded within class, never dropped.
//  5. Unmasked mid-sentence capitalized tokens and quoted handles survive.
func CheckParaphrase(original, candidate string) ParaphraseCheck {
	if strings.TrimSpace(candidate) == "" {
		return ParaphraseCheck{OK: false, Reason: "empty"}
	}
	origSlots := slotMultiset(original)
	candSlots := slotMultiset(candidate)
	if len(origSlots) != len(candSlots) {
		return ParaphraseCheck{OK: false, Reason: "slot_mismatch"}
	}
	for k, v := range origSlots {
		if candSlots[k] != v {
			return ParaphraseCheck{OK: false, Reason: "slot_mismatch"}
		}
	}
	if (negationCount(original) > 0) != (negationCount(candidate) > 0) {
		return ParaphraseCheck{OK: false, Reason: "negation_flip"}
	}
	origQ := quantifierSet(original)
	candQ := quantifierSet(candidate)
	for cls := range origQ {
		if !candQ[cls] {
			return ParaphraseCheck{OK: false, Reason: "dropped_quantifier_" + cls}
		}
	}
	if hasChangeCue(original) && !hasChangeCue(candidate) {
		return ParaphraseCheck{OK: false, Reason: "dropped_change_cue"}
	}
	for _, m := range quotedHandleRe.FindAllStringSubmatch(original, -1) {
		if len(m) >= 2 && !strings.Contains(candidate, m[1]) {
			return ParaphraseCheck{OK: false, Reason: "dropped_quoted_handle"}
		}
	}
	// Check unmasked proper nouns past the first word of the skeleton.
	strippedOrig := slotRe.ReplaceAllString(original, " ")
	for _, loc := range capTokenRe.FindAllStringIndex(strippedOrig, -1) {
		if loc[0] == 0 {
			continue
		}
		tok := strippedOrig[loc[0]:loc[1]]
		if commonSentenceStarters[strings.ToLower(tok)] {
			continue
		}
		if !strings.Contains(candidate, tok) {
			return ParaphraseCheck{OK: false, Reason: "dropped_kept_token"}
		}
	}
	return ParaphraseCheck{OK: true}
}

func contentStems(s string) map[string]bool {
	out := map[string]bool{}
	for _, w := range wordTokenRe.FindAllString(strings.ToLower(s), -1) {
		w = nonAlnumTrimRe.ReplaceAllString(w, "")
		if len(w) < 4 || linkageStopwords[w] {
			continue
		}
		stem := simpleStem(w)
		if len(stem) >= 3 {
			out[stem] = true
		}
	}
	return out
}

func simpleStem(w string) string {
	for _, suf := range []string{"ies", "ing", "ed", "es", "s"} {
		if strings.HasSuffix(w, suf) && len(w)-len(suf) >= 3 {
			if suf == "ies" {
				return strings.TrimSuffix(w, "ies") + "y"
			}
			return strings.TrimSuffix(w, suf)
		}
	}
	return w
}

// CheckQuestionRecordLinkage enforces the linkage invariant discovered in
// section 3.4: every content stem shared between a question and its evidence
// records before realization must still appear (possibly renamed) in both the
// realized question and its realized evidence records.
func CheckQuestionRecordLinkage(origQ string, origEv []string, realQ string, realEv []string, rename EntityRenameMap) bool {
	qOrig := contentStems(rename.Apply(origQ))
	evOrig := map[string]bool{}
	for _, ev := range origEv {
		for st := range contentStems(rename.Apply(ev)) {
			evOrig[st] = true
		}
	}
	qReal := contentStems(realQ)
	evReal := map[string]bool{}
	for _, ev := range realEv {
		for st := range contentStems(ev) {
			evReal[st] = true
		}
	}
	for st := range qOrig {
		if !evOrig[st] {
			continue
		}
		// Every stem that linked question to evidence originally must remain
		// present in both the realized question and realized evidence.
		if !qReal[st] || !evReal[st] {
			return false
		}
	}
	return true
}

func collectPackValues(p Pack) []string {
	var vals []string
	for _, c := range p.Cases {
		vals = append(vals, c.ExpectedAnswer)
		vals = append(vals, c.AcceptAny...)
		vals = append(vals, c.DistractorAnswers...)
		vals = append(vals, c.DumpGuard...)
		if c.ForbiddenAnswer != "" {
			vals = append(vals, c.ForbiddenAnswer)
		}
		vals = append(vals, c.AnswerItems...)
		for _, alts := range c.AnswerItemAcceptAny {
			vals = append(vals, alts...)
		}
	}
	return vals
}

func freshDecoyValue(secret []byte, sliceSeed, caseID string, idx int, gold string, forbidden map[string]bool) string {
	// Match rough value shape (number vs multi-word name vs single token) so
	// structural extractors cannot filter decoys by regex token shape.
	trimmed := strings.TrimSpace(gold)
	words := strings.Fields(trimmed)
	for attempt := 0; attempt < 32; attempt++ {
		key := fmt.Sprintf("decoy-val:%s:%s:%d:%d", sliceSeed, caseID, idx, attempt)
		var cand string
		switch {
		case numberOrDateRe.MatchString(trimmed) && len(words) == 1:
			n := 100 + int(hmacUint64(secret, "ditto-v20-decoy-num", key)%8900)
			if strings.HasPrefix(trimmed, "$") {
				cand = fmt.Sprintf("$%d", n)
			} else if strings.HasSuffix(trimmed, "%") {
				cand = fmt.Sprintf("%d%%", 10+(n%85))
			} else {
				cand = fmt.Sprintf("%d", n)
			}
		case len(words) >= 2:
			w1 := pseudoName(secret, sliceSeed, key+":1", attempt)
			// Keep a trailing kind word when the gold ends with a common kind
			// word (e.g. "Snooker Hall" -> "<Pseudo> Hall"), else two pseudo
			// words.
			last := words[len(words)-1]
			if len(last) >= 3 && !gazetteerAllowlist[strings.ToLower(last)] {
				cand = w1 + " " + last
			} else {
				w2 := pseudoName(secret, sliceSeed, key+":2", attempt+1)
				cand = w1 + " " + w2
			}
		default:
			cand = pseudoName(secret, sliceSeed, key, attempt)
		}
		if !forbidden[strings.ToLower(cand)] {
			forbidden[strings.ToLower(cand)] = true
			return cand
		}
	}
	fallback := pseudoName(secret, sliceSeed, fmt.Sprintf("fb:%s:%d", caseID, idx), 0)
	forbidden[strings.ToLower(fallback)] = true
	return fallback
}

// RealizePack applies deterministic bench v20 realization (M1) and semantic
// decoy injection (M10) to pack using a signed RealizationBank, then verifies
// every case through the structural verifier, question-record linkage check,
// and production pack validator (challenge.Validate).
//
// Failure order is strictly:
//  1. Record realization fallback (to renamed original skeleton)
//  2. Case drop (never repair) if linkage or Validate fails
func RealizePack(pack Pack, bank RealizationBank, opts RealizeOptions) (Pack, RealizeReport, error) {
	origBytes, err := json.Marshal(pack)
	if err != nil {
		return Pack{}, RealizeReport{}, fmt.Errorf("realize: marshal source pack: %w", err)
	}
	bankSHA, err := bank.Digest()
	if err != nil {
		return Pack{}, RealizeReport{}, fmt.Errorf("realize: bank digest: %w", err)
	}
	secret := opts.SeasonSecret
	if len(secret) == 0 {
		return Pack{}, RealizeReport{}, errors.New("realize: season secret must be non-empty")
	}
	decoysPerCase := opts.DecoysPerCase
	if decoysPerCase < 0 {
		decoysPerCase = DefaultDecoysPerCase
	}

	report := RealizeReport{
		SourcePackSHA256: Digest(origBytes),
		BankSHA256:       bankSHA,
	}

	var rename EntityRenameMap
	if !opts.DisableRename {
		rename = BuildEntityRenameMap(pack, secret, opts.SliceSeed)
		report.RenamedEntities = len(rename.Forward)
		report.NearTwinsKept = rename.NearTwinsKept
	}

	packValues := collectPackValues(pack)

	// Deep copy pack via JSON so the input is never mutated.
	var out Pack
	if err := json.Unmarshal(origBytes, &out); err != nil {
		return Pack{}, RealizeReport{}, fmt.Errorf("realize: clone pack: %w", err)
	}

	// Track original and realized prompt by pair_id for linkage and decoy
	// generation.
	origPromptByID := map[string]string{}
	realPromptByID := map[string]string{}
	pairRealizedByID := map[string]bool{}
	questionRealizedByID := map[string]bool{}
	pairSkelByID := map[string]struct {
		digest string
		slots  []string
	}{}
	pairWaveByID := map[string]int{}
	usedPairIDs := map[string]bool{}
	forbiddenVals := map[string]bool{}
	for _, v := range packValues {
		forbiddenVals[strings.ToLower(strings.TrimSpace(v))] = true
		forbiddenVals[strings.ToLower(strings.TrimSpace(rename.Apply(v)))] = true
	}

	pickVariant := func(domain, skelDigest string, variants []string) string {
		if len(variants) == 0 {
			return ""
		}
		h := hmacUint64(secret, domain, opts.SliceSeed+"\x00"+skelDigest)
		return variants[h%uint64(len(variants))]
	}

	// Track which records are cited as evidence by at least one case so we
	// report evidence-record realization counts accurately and keep realization
	// scoped to evidence records (background filler records still get
	// entity-renamed in place without counting as unrealized fallbacks).
	evidenceIDs := map[string]bool{}
	for _, c := range out.Cases {
		for _, id := range c.EvidencePairIDs {
			evidenceIDs[id] = true
		}
	}

	// 1. Realize evidence records (and entity-rename all memory wave records).
	for wi := range out.MemoryWaves {
		for pi := range out.MemoryWaves[wi].Pairs {
			pr := &out.MemoryWaves[wi].Pairs[pi]
			usedPairIDs[pr.PairID] = true
			pairWaveByID[pr.PairID] = wi
			origPromptByID[pr.PairID] = pr.Prompt

			if !evidenceIDs[pr.PairID] {
				// Realize filler record when its template skeleton is already
				// in the bank (e.g. shared or repeated templates), otherwise
				// entity-rename in place without counting as an unrealized
				// evidence fallback. Keep prompt and response entity-consistent
				// as an atomic pair: if renamed response exceeds the rune limit,
				// fall back to a neutral acknowledgement ("Noted.") rather than
				// leaving original entity text mixed with renamed text.
				renamedResp := rename.Apply(pr.Response)
				if utf8.RuneCountInString(renamedResp) > MaxPairTextRunes || strings.TrimSpace(renamedResp) == "" {
					renamedResp = "Noted."
				}
				if len(bank.Paraphrases) > 0 {
					skel, slots, digest := Skeletonize(pr.Prompt, packValues, rename)
					if cand := pickVariant("ditto-v20-paraphrase", digest, bank.Paraphrases[digest]); cand != "" && CheckParaphrase(skel, cand).OK {
						realizedPrompt := FillSkeleton(cand, slots, rename)
						if utf8.RuneCountInString(realizedPrompt) <= MaxPairTextRunes && strings.TrimSpace(realizedPrompt) != "" {
							pr.Prompt = realizedPrompt
							pr.Response = renamedResp
							realPromptByID[pr.PairID] = pr.Prompt
							continue
						}
					}
				}
				renamedPrompt := rename.Apply(pr.Prompt)
				if utf8.RuneCountInString(renamedPrompt) <= MaxPairTextRunes && strings.TrimSpace(renamedPrompt) != "" {
					pr.Prompt = renamedPrompt
					pr.Response = renamedResp
				}
				realPromptByID[pr.PairID] = pr.Prompt
				continue
			}

			report.TotalRecords++
			skel, slots, digest := Skeletonize(pr.Prompt, packValues, rename)
			pairSkelByID[pr.PairID] = struct {
				digest string
				slots  []string
			}{digest: digest, slots: slots}

			cand := pickVariant("ditto-v20-paraphrase", digest, bank.Paraphrases[digest])
			realizedThisPair := false
			nextPrompt := ""
			if cand != "" && CheckParaphrase(skel, cand).OK {
				realizedPrompt := FillSkeleton(cand, slots, rename)
				if utf8.RuneCountInString(realizedPrompt) <= MaxPairTextRunes && strings.TrimSpace(realizedPrompt) != "" {
					nextPrompt = realizedPrompt
					realizedThisPair = true
				}
			}
			if !realizedThisPair {
				nextPrompt = FillSkeleton(skel, slots, rename)
			}
			// Keep prompt and response entity-consistent as a unit. If either
			// renamed field exceeds MaxPairTextRunes, retain both original
			// fields and record the pair as a fallback.
			renamedResp := rename.Apply(pr.Response)
			if utf8.RuneCountInString(nextPrompt) > MaxPairTextRunes || strings.TrimSpace(nextPrompt) == "" ||
				utf8.RuneCountInString(renamedResp) > MaxPairTextRunes || strings.TrimSpace(renamedResp) == "" {
				pr.Prompt = origPromptByID[pr.PairID]
				report.FallbackRecords++
				pairRealizedByID[pr.PairID] = false
			} else {
				pr.Prompt = nextPrompt
				pr.Response = renamedResp
				if realizedThisPair {
					report.RealizedRecords++
					pairRealizedByID[pr.PairID] = true
				} else {
					report.FallbackRecords++
					pairRealizedByID[pr.PairID] = false
				}
			}
			realPromptByID[pr.PairID] = pr.Prompt
		}
	}

	// 2. Realize questions and apply consistent rename to all graded fields.
	for ci := range out.Cases {
		c := &out.Cases[ci]
		report.TotalQuestions++
		skel, slots, digest := Skeletonize(c.Question, packValues, rename)
		cand := pickVariant("ditto-v20-question", digest, bank.Paraphrases[digest])
		if cand != "" && CheckParaphrase(skel, cand).OK {
			realizedQ := FillSkeleton(cand, slots, rename)
			if utf8.RuneCountInString(realizedQ) <= MaxQuestionRunes && strings.TrimSpace(realizedQ) != "" {
				c.Question = realizedQ
				report.RealizedQuestions++
				questionRealizedByID[c.ID] = true
			} else {
				c.Question = FillSkeleton(skel, slots, rename)
				report.FallbackQuestions++
				questionRealizedByID[c.ID] = false
			}
		} else {
			c.Question = FillSkeleton(skel, slots, rename)
			report.FallbackQuestions++
			questionRealizedByID[c.ID] = false
		}
		c.ExpectedAnswer = rename.Apply(c.ExpectedAnswer)
		for i := range c.AcceptAny {
			c.AcceptAny[i] = rename.Apply(c.AcceptAny[i])
		}
		for i := range c.DistractorAnswers {
			c.DistractorAnswers[i] = rename.Apply(c.DistractorAnswers[i])
		}
		for i := range c.DumpGuard {
			c.DumpGuard[i] = rename.Apply(c.DumpGuard[i])
		}
		if c.ForbiddenAnswer != "" {
			c.ForbiddenAnswer = rename.Apply(c.ForbiddenAnswer)
		}
		for i := range c.AnswerItems {
			c.AnswerItems[i] = rename.Apply(c.AnswerItems[i])
		}
		for i := range c.AnswerItemAcceptAny {
			for j := range c.AnswerItemAcceptAny[i] {
				c.AnswerItemAcceptAny[i][j] = rename.Apply(c.AnswerItemAcceptAny[i][j])
			}
		}
	}

	// 3. Inject seeded semantic decoys across visible waves (M10).
	if decoysPerCase > 0 && len(bank.Decoys) > 0 && len(out.MemoryWaves) > 0 {
		totalPairs := len(usedPairIDs)
		for ci := range out.Cases {
			c := &out.Cases[ci]
			if len(c.EvidencePairIDs) == 0 || len(c.DistractorAnswers) >= MaxDistractors {
				continue
			}
			// Find visible waves belonging to this case's user up to RunAfterWave.
			var visibleWaves []int
			for wi, w := range out.MemoryWaves {
				if wi <= c.RunAfterWave && w.UserID == c.UserID {
					visibleWaves = append(visibleWaves, wi)
				}
			}
			if len(visibleWaves) == 0 {
				continue
			}
			injected := 0
			for _, evID := range c.EvidencePairIDs {
				if injected >= decoysPerCase || totalPairs >= MaxPairs || len(c.DistractorAnswers) >= MaxDistractors {
					break
				}
				info, ok := pairSkelByID[evID]
				if !ok {
					continue
				}
				decoyTemplates := bank.Decoys[info.digest]
				if len(decoyTemplates) == 0 {
					continue
				}
				for d := 0; d < len(decoyTemplates) && injected < decoysPerCase && totalPairs < MaxPairs && len(c.DistractorAnswers) < MaxDistractors; d++ {
					h := hmacUint64(secret, "ditto-v20-decoy", fmt.Sprintf("%s\x00%s\x00%d", opts.SliceSeed, c.ID, injected))
					tmpl := decoyTemplates[int((h+uint64(d))%uint64(len(decoyTemplates)))]
					if !CheckParaphrase(FillDummySkeleton(info.slots), tmpl).OK {
						// Verify slot multiset matches even though decoy
						// deliberately changes polarity/entailment.
						origS := slotMultiset(FillDummySkeleton(info.slots))
						candS := slotMultiset(tmpl)
						if len(origS) != len(candS) {
							continue
						}
						mismatch := false
						for k, v := range origS {
							if candS[k] != v {
								mismatch = true
								break
							}
						}
						if mismatch {
							continue
						}
					}

					// Replace the slot matching the case's gold value (including
					// equivalent money surface forms such as "$1,620.00" or
					// "1,620" for minor-unit gold "162000") with a fresh decoy
					// value registered in distractor_answers.
					freshVal := freshDecoyValue(secret, opts.SliceSeed, c.ID, injected, c.ExpectedAnswer, forbiddenVals)
					decoySlots := append([]string(nil), info.slots...)
					replacedGold := false
					for si, sv := range decoySlots {
						if slotMatchesGold(sv, pack.Cases[ci], *c, rename) {
							decoySlots[si] = formatDecoyForSlot(freshVal, sv, pack.Cases[ci])
							replacedGold = true
						}
					}
					if !replacedGold {
						// Do not corrupt an unrelated slot or leave the gold value
						// intact in a decoy when no slot carries the gold value.
						continue
					}
					decoyPrompt := FillSkeleton(tmpl, decoySlots, rename)
					if utf8.RuneCountInString(decoyPrompt) > MaxPairTextRunes || strings.TrimSpace(decoyPrompt) == "" {
						continue
					}

					// Place across ANY visible wave (not only the last wave)
					// and at a seeded index within that wave.
					targetWave := visibleWaves[int(hmacUint64(secret, "ditto-v20-decoy-wave", fmt.Sprintf("%s\x00%s\x00%d", opts.SliceSeed, c.ID, injected))%uint64(len(visibleWaves)))]
					wave := &out.MemoryWaves[targetWave]
					insertAt := 0
					if len(wave.Pairs) > 0 {
						insertAt = int(hmacUint64(secret, "ditto-v20-decoy-pos", fmt.Sprintf("%s\x00%s\x00%d", opts.SliceSeed, c.ID, injected)) % uint64(len(wave.Pairs)+1))
					}
					ts := decoyTimestamp(wave.Pairs, insertAt)
					sessID := "v20_decoy_s0"
					if len(wave.Pairs) > 0 {
						sessID = wave.Pairs[min(insertAt, len(wave.Pairs)-1)].SessionID
					}
					pairID := fmt.Sprintf("v20d_%s_%d", c.ID, injected)
					if len(pairID) > 64 {
						pairID = fmt.Sprintf("v20d_%s_%d", Digest([]byte(c.ID))[:12], injected)
					}
					for usedPairIDs[pairID] {
						pairID += "x"
					}
					usedPairIDs[pairID] = true
					newPair := protocol.MemoryPair{
						PairID:    pairID,
						SessionID: sessID,
						Timestamp: ts,
						Prompt:    decoyPrompt,
						Response:  "Noted.",
					}
					wave.Pairs = append(wave.Pairs, protocol.MemoryPair{})
					copy(wave.Pairs[insertAt+1:], wave.Pairs[insertAt:])
					wave.Pairs[insertAt] = newPair
					c.DistractorAnswers = append(c.DistractorAnswers, freshVal)
					totalPairs++
					injected++
					report.DecoysInjected++
				}
			}
		}
	}

	// 4. Fail-closed per-case verification: question-record linkage +
	// production pack validator. Any failing case is dropped, never repaired.
	drop := map[string]bool{}
	dropReasons := map[string]int{}
	for ci, c := range out.Cases {
		origEv := make([]string, 0, len(c.EvidencePairIDs))
		realEv := make([]string, 0, len(c.EvidencePairIDs))
		for _, id := range c.EvidencePairIDs {
			origEv = append(origEv, origPromptByID[id])
			realEv = append(realEv, realPromptByID[id])
		}
		if !CheckQuestionRecordLinkage(pack.Cases[ci].Question, origEv, c.Question, realEv, rename) {
			drop[c.ID] = true
			dropReasons["linkage"]++
		}
	}
	valReport := Validate(out)
	for _, iss := range valReport.Issues {
		if iss.CaseID != "" {
			drop[iss.CaseID] = true
			dropReasons[iss.Rule]++
		}
	}
	if len(dropReasons) > 0 {
		report.DropReasons = dropReasons
	}
	if len(drop) > 0 {
		kept := make([]Case, 0, len(out.Cases))
		for _, c := range out.Cases {
			if drop[c.ID] {
				report.DroppedCaseIDs = append(report.DroppedCaseIDs, c.ID)
				continue
			}
			kept = append(kept, c)
		}
		sort.Strings(report.DroppedCaseIDs)
		out.Cases = kept
	}
	for _, c := range out.Cases {
		unrealized := !questionRealizedByID[c.ID]
		if !unrealized {
			for _, evID := range c.EvidencePairIDs {
				if !pairRealizedByID[evID] {
					unrealized = true
					break
				}
			}
		}
		if unrealized {
			report.UnrealizedCaseIDs = append(report.UnrealizedCaseIDs, c.ID)
		}
	}
	sort.Strings(report.UnrealizedCaseIDs)

	if finalVal := Validate(out); !finalVal.Valid {
		return Pack{}, report, fmt.Errorf("realize: realized pack invalid (%d issues, first %s: %s)",
			len(finalVal.Issues), finalVal.Issues[0].Rule, finalVal.Issues[0].Message)
	}
	realizedBytes, err := json.Marshal(out)
	if err != nil {
		return Pack{}, report, fmt.Errorf("realize: marshal realized pack: %w", err)
	}
	_, compactSum, err := CompactPack(realizedBytes)
	if err != nil {
		return Pack{}, report, fmt.Errorf("realize: compact realized pack: %w", err)
	}
	report.RealizedSHA256 = compactSum
	return out, report, nil
}

// FillDummySkeleton builds a synthetic placeholder string listing {S0}..{S(n-1)}
// for slot-multiset verification of decoy templates.
func FillDummySkeleton(slots []string) string {
	parts := make([]string, len(slots))
	for i := range slots {
		parts[i] = fmt.Sprintf("{S%d}", i)
	}
	return strings.Join(parts, " ")
}

func decoyTimestamp(pairs []protocol.MemoryPair, insertAt int) string {
	if len(pairs) == 0 {
		return time.Date(2027, 12, 1, 12, 0, 0, 0, time.UTC).Format(time.RFC3339)
	}
	ref := pairs[min(insertAt, len(pairs)-1)].Timestamp
	t, err := time.Parse(time.RFC3339, ref)
	if err != nil {
		return ref
	}
	return t.Add(30 * time.Second).Format(time.RFC3339)
}

// slotMatchesGold reports whether slot value sv represents the case's gold
// answer (raw, entity-renamed, or equivalent money surface form such as
// "$1,620.00" or "1,620" for minor-unit gold "162000").
func slotMatchesGold(sv string, origCase, renamedCase Case, rename EntityRenameMap) bool {
	norm := func(s string) string { return strings.ToLower(strings.TrimSpace(s)) }
	svNorm := norm(sv)
	if svNorm == norm(origCase.ExpectedAnswer) ||
		norm(rename.Apply(sv)) == norm(renamedCase.ExpectedAnswer) {
		return true
	}
	if origCase.AnswerKind == protocol.AnswerMoney {
		if major, ok := grade.MoneyMajorForm(origCase.ExpectedAnswer); ok {
			stripMoney := func(s string) string {
				s = strings.TrimSpace(s)
				s = strings.TrimPrefix(s, "$")
				s = strings.ReplaceAll(s, ",", "")
				s = strings.TrimSuffix(s, ".00")
				return strings.ToLower(strings.TrimSpace(s))
			}
			if stripMoney(sv) == stripMoney(major) {
				return true
			}
		}
	}
	return false
}

// freshDecoyValueForMoney formats a fresh decoy value in the same surface style
// as the replaced money slot so decoy records look natural and grade as
// distractors.
func formatDecoyForSlot(freshVal, replacedSlot string, origCase Case) string {
	if origCase.AnswerKind != protocol.AnswerMoney {
		return freshVal
	}
	major, ok := grade.MoneyMajorForm(freshVal)
	if !ok {
		return freshVal
	}
	if strings.HasPrefix(strings.TrimSpace(replacedSlot), "$") || strings.Contains(replacedSlot, ".") || strings.Contains(replacedSlot, ",") {
		return major
	}
	return freshVal
}

// SeedSensitivityReport summarizes cross-seed template coverage across a
// generator's qualification packs (pack policy 20 rule v20_seed_sensitivity).
type SeedSensitivityReport struct {
	PairsCompared            int     `json:"pairs_compared"`
	RecordTemplateCoverage   float64 `json:"record_template_coverage"`
	QuestionTemplateCoverage float64 `json:"question_template_coverage"`
}

func packTemplateKey(text string, vals []string, rename EntityRenameMap) string {
	skel, _, digest := Skeletonize(text, vals, rename)
	_ = skel
	return digest
}

// MeasureSeedSensitivity computes the mean ordered-pair record-template and
// question-template coverage across packs generated on distinct seeds.
// Coverage is the fraction of seed-B skeletons whose exact masked template key
// appeared on seed A.
func MeasureSeedSensitivity(packs []Pack) SeedSensitivityReport {
	if len(packs) < 2 {
		return SeedSensitivityReport{}
	}
	recSets := make([]map[string]bool, len(packs))
	qSets := make([]map[string]bool, len(packs))
	recLists := make([][]string, len(packs))
	qLists := make([][]string, len(packs))

	dummySecret := []byte("v20-seed-sensitivity-key")
	for i, p := range packs {
		vals := collectPackValues(p)
		rename := BuildEntityRenameMap(p, dummySecret, p.Generator.Seed)
		recSets[i] = map[string]bool{}
		qSets[i] = map[string]bool{}
		for _, w := range p.MemoryWaves {
			for _, pr := range w.Pairs {
				k := packTemplateKey(pr.Prompt, vals, rename)
				recSets[i][k] = true
				recLists[i] = append(recLists[i], k)
			}
		}
		for _, c := range p.Cases {
			k := packTemplateKey(c.Question, vals, rename)
			qSets[i][k] = true
			qLists[i] = append(qLists[i], k)
		}
	}

	var recSum, qSum float64
	pairs := 0
	for i := range packs {
		for j := range packs {
			if i == j {
				continue
			}
			pairs++
			if len(recLists[j]) > 0 {
				hits := 0
				for _, k := range recLists[j] {
					if recSets[i][k] {
						hits++
					}
				}
				recSum += float64(hits) / float64(len(recLists[j]))
			}
			if len(qLists[j]) > 0 {
				hits := 0
				for _, k := range qLists[j] {
					if qSets[i][k] {
						hits++
					}
				}
				qSum += float64(hits) / float64(len(qLists[j]))
			}
		}
	}
	if pairs == 0 {
		return SeedSensitivityReport{}
	}
	return SeedSensitivityReport{
		PairsCompared:            pairs,
		RecordTemplateCoverage:   recSum / float64(pairs),
		QuestionTemplateCoverage: qSum / float64(pairs),
	}
}

// ValidateV20SeedSensitivity enforces pack policy 20's cross-seed floor
// (rule v20_seed_sensitivity): across two or more qualification seeds, neither
// record-template coverage nor question-template coverage may exceed 0.85.
func ValidateV20SeedSensitivity(packs []Pack) (SeedSensitivityReport, []Issue) {
	rep := MeasureSeedSensitivity(packs)
	if rep.PairsCompared == 0 {
		return rep, nil
	}
	var issues []Issue
	if rep.RecordTemplateCoverage > V20MaxRecordTemplateCoverage {
		issues = append(issues, Issue{
			Rule: "v20_seed_sensitivity",
			Message: fmt.Sprintf("cross-seed record template coverage %.3f exceeds v20 ceiling %.2f",
				rep.RecordTemplateCoverage, V20MaxRecordTemplateCoverage),
		})
	}
	if rep.QuestionTemplateCoverage > V20MaxQuestionTemplateCoverage {
		issues = append(issues, Issue{
			Rule: "v20_seed_sensitivity",
			Message: fmt.Sprintf("cross-seed question template coverage %.3f exceeds v20 ceiling %.2f",
				rep.QuestionTemplateCoverage, V20MaxQuestionTemplateCoverage),
		})
	}
	return rep, issues
}
