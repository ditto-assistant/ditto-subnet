package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"net/http"
	"net/url"
	"os"
	"path"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	// MinSupportedBenchVersion matches the published DittoBench wire floor.
	MinSupportedBenchVersion = 8
	// MaxSupportedBenchVersion matches the current shipped DittoBench ceiling.
	MaxSupportedBenchVersion = 18

	// DefaultUserID is used when a request omits user_id.
	DefaultUserID = "miner"

	// DefaultModel is used only when DITTOBENCH_MODEL is unset (local runs).
	// On-chain oracle runs inject DITTOBENCH_MODEL=z-ai/glm-5.3-flash and
	// Platform pins the model on the inference grant regardless.
	DefaultModel = "z-ai/glm-5.3-flash"

	// DefaultMaxContextChars bounds the memory block of any single model call,
	// safely inside the locked scoring model's context window. Under oracle
	// contract v2 the oracle seeds the round column's whole memory
	// (challenge.OraclePack, up to 2,000 pairs / 4 MiB per pack). A user's
	// memory that fits is answered in one call. A larger one is swept whole:
	// it is cut into chronological chunks of this size and every chunk is read
	// by the model (see Oracle.sweep), so the oracle never answers from a
	// question-ranked window a generator could predict and steer.
	DefaultMaxContextChars = 96_000

	// Retained-memory admission bounds for MemoryStore. A maximal oracle
	// round (contract v2) seeds 8 column packs of at most 4 users, 2,000 pairs
	// and 4 MiB each: 32 users, 16,000 pairs, 32 MiB.
	DefaultMaxSeedUsers        = 1_024
	DefaultMaxSeedPairsPerUser = 4_096
	DefaultMaxSeedTotalPairs   = 32_768
	DefaultMaxSeedTotalBytes   = 64 << 20 // 64 MiB retained text cap

	// Paid-inference admission bounds enforced on every /run call.
	// A maximal 8x80 oracle round has 640 cases (case_concurrency <= 64); a
	// canonical v18 run has ~350-500 cases. A full-memory sweep costs about
	// the user's memory size in prompt tokens per case (~45K for a typical
	// ~170 KB column user, up to ~1M for a single-user 4 MiB pack), so a large
	// round can reach the token cap. A /run refused at the cap is a 429, which
	// the scorer records as a fault: that case earns no attestation and no
	// frontier credit, and is never graded as a wrong answer.
	DefaultMaxRunsPerMinute = 120
	DefaultRunBurst         = 64
	DefaultMaxTotalRuns     = 2_000
	DefaultMaxTotalTokens   = 20_000_000

	// CapabilityCaseScopedInference advertises case-scoped inference URL support.
	CapabilityCaseScopedInference = "case_scoped_inference_v1"
	// CapabilityMemoryOnlyOracle tells dittobench-api's frontier oracle runner
	// that this harness answers memory-only oracle cases without needing the
	// scored tool catalog or tool_endpoint on /run.
	CapabilityMemoryOnlyOracle = "memory_only_oracle_v1"
	// CapabilityFullMemoryRead promises that the model reads every seeded
	// record (Oracle.sweep), with no question-ranked window. dittobench-api
	// refuses a memory-only oracle harness that does not advertise it.
	CapabilityFullMemoryRead = "full_memory_read_v1"

	// recordSeparator joins rendered memory records in a prompt.
	recordSeparator = "\n\n"
	// sweepConcurrency bounds the chunk reads one /run issues at once.
	sweepConcurrency = 4
	// maxSweepPasses bounds how often the sweep re-reads its own excerpts
	// when they still exceed the context budget.
	maxSweepPasses = 3

	maxChatAttempts     = 4
	maxRetryAfterDelay  = 10 * time.Second
	maxChatResponseSize = 4 << 20
)

var (
	// ErrUntrustedInferenceURL is returned when a request's inference_base_url
	// is malformed or does not match the configured trusted gateway origin and
	// base path prefix.
	ErrUntrustedInferenceURL = errors.New("untrusted inference_base_url")
	// ErrSeedLimitExceeded is returned when a /seed wave would exceed retained
	// memory limits on users, pairs, or total bytes.
	ErrSeedLimitExceeded = errors.New("seed memory limit exceeded")
	// ErrRunLimitExceeded is returned when a /run request exceeds the configured
	// rate limit, lifetime run cap, or lifetime token budget.
	ErrRunLimitExceeded = errors.New("run admission limit exceeded")
)

// oracleSystemPrompt is values-free and instructs the model to answer directly
// from the chronologically ordered memories without calling tools or citing
// extraneous competing values/dates.
const oracleSystemPrompt = `You are a precise memory-only question-answering oracle.
Answer the user's question using ONLY the chronologically ordered memory records provided in the user message.

Rules:
- You have no tools; never request or emit tool calls.
- Memory records are ordered chronologically by timestamp. When a later record updates, corrects, or supersedes an earlier fact, use the latest value—unless the question asks about a specific earlier point in time (e.g. "as of ...", "before ...", "originally ...").
- Answer directly and concisely with the exact requested value, preserving units, currency, formatting, and wording from the records.
- Do not mention competing values, rejected candidates, superseded facts, or extraneous anchor/context dates from other records.
- If the question asks for a list or ordered list, include every requested item in the requested order and nothing else.`

// sweepSystemPrompt reads one chronological slice of an over-budget memory.
// The excerpts it returns, from every slice, are what the answering call sees.
const sweepSystemPrompt = `You are reading one chronological slice of a user's memory records to help answer a question later.
Copy out, verbatim and with their timestamps, every record in this slice that could matter for answering the question: records that state, update, correct, contradict, or give the date or context of any relevant fact.

Rules:
- You have no tools; never request or emit tool calls.
- Copy records exactly as written. Do not summarise, merge, or answer the question.
- Keep the records in the order they appear.
- If no record in this slice is relevant, reply with exactly: NONE`

// SeedRequest matches the DittoBench POST /seed wire shape.
type SeedRequest struct {
	UserID   string          `json:"user_id"`
	Wave     int             `json:"wave,omitempty"`
	Pairs    []MemoryPair    `json:"pairs"`
	Subjects json.RawMessage `json:"subjects,omitempty"`
	Links    json.RawMessage `json:"links,omitempty"`
}

// MemoryPair is one conversation turn seeded by the validator.
type MemoryPair struct {
	PairID    string `json:"pair_id"`
	SessionID string `json:"session_id,omitempty"`
	Timestamp string `json:"timestamp,omitempty"`
	Prompt    string `json:"prompt"`
	Response  string `json:"response"`
}

// SeedResponse matches the DittoBench POST /seed reply.
type SeedResponse struct {
	Pairs    int `json:"pairs"`
	Subjects int `json:"subjects"`
	Links    int `json:"links"`
}

// RunRequest decodes ONLY the fields this memory-only oracle uses.
// Wire tool definitions and tool_endpoint are intentionally omitted so even a
// 2,000-tool v18 catalog is skipped during JSON decode without allocating tool
// schemas or forwarding a single tool token to the model.
type RunRequest struct {
	CaseID           string `json:"case_id"`
	SystemPrompt     string `json:"system_prompt,omitempty"`
	UserInput        string `json:"user_input"`
	BenchVersion     int    `json:"bench_version"`
	UserID           string `json:"user_id,omitempty"`
	InferenceBaseURL string `json:"inference_base_url,omitempty"`
}

// ObservedToolCall matches the DittoBench wire shape (always empty here).
type ObservedToolCall struct {
	Name string `json:"name"`
	Args any    `json:"args,omitempty"`
	Hop  int    `json:"hop"`
}

// RunResponse matches the DittoBench POST /run reply.
type RunResponse struct {
	FinalText    string             `json:"final_text"`
	ToolCalls    []ObservedToolCall `json:"tool_calls"`
	PromptTokens int64              `json:"prompt_tokens"`
	OutputTokens int64              `json:"output_tokens"`
	LatencyMs    int64              `json:"latency_ms"`
}

// MemoryLimits bounds retained heap usage in MemoryStore.
type MemoryLimits struct {
	MaxUsers        int
	MaxPairsPerUser int
	MaxTotalPairs   int
	MaxTotalBytes   int64
}

func (l MemoryLimits) withDefaults() MemoryLimits {
	if l.MaxUsers <= 0 {
		l.MaxUsers = DefaultMaxSeedUsers
	}
	if l.MaxPairsPerUser <= 0 {
		l.MaxPairsPerUser = DefaultMaxSeedPairsPerUser
	}
	if l.MaxTotalPairs <= 0 {
		l.MaxTotalPairs = DefaultMaxSeedTotalPairs
	}
	if l.MaxTotalBytes <= 0 {
		l.MaxTotalBytes = DefaultMaxSeedTotalBytes
	}
	return l
}

type storedPair struct {
	pair       MemoryPair
	parsedTime time.Time
	hasTime    bool
	seq        uint64
	sizeBytes  int64
}

type userMemory struct {
	byID     map[string]storedPair
	nextSeq  uint64
	nextAnon uint64
}

// MemoryStore keeps per-user seeded memory pairs purely in RAM with strict
// admission bounds so repeated or oversized /seed requests cannot exhaust heap.
// Upserts are idempotent on (user_id, pair_id) and require zero disk or
// embedding calls.
type MemoryStore struct {
	mu         sync.RWMutex
	limits     MemoryLimits
	users      map[string]*userMemory
	totalPairs int
	totalBytes int64
}

// NewMemoryStore creates an empty in-memory store with the given limits
// (falling back to safe defaults for any non-positive field).
func NewMemoryStore(limits ...MemoryLimits) *MemoryStore {
	var cfg MemoryLimits
	if len(limits) > 0 {
		cfg = limits[0]
	}
	return &MemoryStore{
		limits: cfg.withDefaults(),
		users:  make(map[string]*userMemory),
	}
}

func pairByteSize(id string, p MemoryPair) int64 {
	return int64(len(id) + len(p.PairID) + len(p.SessionID) + len(p.Timestamp) + len(p.Prompt) + len(p.Response))
}

// Seed atomically validates retention limits and upserts all pairs for
// req.UserID (defaulting to DefaultUserID). If the wave would exceed any limit,
// ErrSeedLimitExceeded is returned and stored state is left completely intact.
func (m *MemoryStore) Seed(req SeedRequest) (SeedResponse, error) {
	userID := strings.TrimSpace(req.UserID)
	if userID == "" {
		userID = DefaultUserID
	}

	m.mu.Lock()
	defer m.mu.Unlock()

	existingUser, userExists := m.users[userID]
	if !userExists && len(m.users)+1 > m.limits.MaxUsers {
		return SeedResponse{}, fmt.Errorf("%w: user limit (%d) reached", ErrSeedLimitExceeded, m.limits.MaxUsers)
	}

	// Stage resolved entries against a dry-run snapshot of counts/bytes before
	// mutating m.users so an over-budget wave never partially commits.
	type stagedEntry struct {
		id         string
		pair       MemoryPair
		parsedTime time.Time
		hasTime    bool
		seq        uint64
		sizeBytes  int64
	}
	staged := make([]stagedEntry, 0, len(req.Pairs))
	batchSizes := make(map[string]int64, len(req.Pairs))
	batchSeq := make(map[string]uint64, len(req.Pairs))

	var simNextSeq, simNextAnon uint64
	simUserPairs := 0
	if userExists {
		simNextSeq = existingUser.nextSeq
		simNextAnon = existingUser.nextAnon
		simUserPairs = len(existingUser.byID)
	}
	simTotalPairs := m.totalPairs
	simTotalBytes := m.totalBytes

	// Pre-collect caller-supplied IDs in this batch so generated anonymous IDs
	// never collide with either stored entries or later pairs in the same wave.
	explicitIDs := make(map[string]bool, len(req.Pairs))
	for _, p := range req.Pairs {
		if id := strings.TrimSpace(p.PairID); id != "" {
			explicitIDs[id] = true
		}
	}

	keyExists := func(id string) bool {
		if explicitIDs[id] {
			return true
		}
		if _, inBatch := batchSizes[id]; inBatch {
			return true
		}
		if userExists {
			_, inUser := existingUser.byID[id]
			return inUser
		}
		return false
	}

	for _, p := range req.Pairs {
		id := strings.TrimSpace(p.PairID)
		if id == "" {
			for {
				simNextAnon++
				id = fmt.Sprintf("_anon-%d", simNextAnon)
				if !keyExists(id) {
					break
				}
			}
		}

		var seq uint64
		var prevSize int64
		var alreadyStored bool
		if prevBatchSize, inBatch := batchSizes[id]; inBatch {
			alreadyStored = true
			prevSize = prevBatchSize
			seq = batchSeq[id]
		} else if userExists {
			if prev, inUser := existingUser.byID[id]; inUser {
				alreadyStored = true
				prevSize = prev.sizeBytes
				seq = prev.seq
			}
		}
		if !alreadyStored {
			simNextSeq++
			seq = simNextSeq
			simUserPairs++
			simTotalPairs++
		}

		newSize := pairByteSize(id, p)
		simTotalBytes = simTotalBytes - prevSize + newSize

		if simUserPairs > m.limits.MaxPairsPerUser {
			return SeedResponse{}, fmt.Errorf("%w: per-user pair limit (%d) exceeded", ErrSeedLimitExceeded, m.limits.MaxPairsPerUser)
		}
		if simTotalPairs > m.limits.MaxTotalPairs {
			return SeedResponse{}, fmt.Errorf("%w: total pair limit (%d) exceeded", ErrSeedLimitExceeded, m.limits.MaxTotalPairs)
		}
		if simTotalBytes > m.limits.MaxTotalBytes {
			return SeedResponse{}, fmt.Errorf("%w: retained byte limit (%d) exceeded", ErrSeedLimitExceeded, m.limits.MaxTotalBytes)
		}

		batchSizes[id] = newSize
		batchSeq[id] = seq
		ts, hasTime := parseTimestamp(p.Timestamp)
		staged = append(staged, stagedEntry{
			id:         id,
			pair:       p,
			parsedTime: ts,
			hasTime:    hasTime,
			seq:        seq,
			sizeBytes:  newSize,
		})
	}

	// Commit staged mutations.
	um := existingUser
	if !userExists {
		um = &userMemory{byID: make(map[string]storedPair, len(staged))}
		m.users[userID] = um
	}
	for _, entry := range staged {
		um.byID[entry.id] = storedPair{
			pair:       entry.pair,
			parsedTime: entry.parsedTime,
			hasTime:    entry.hasTime,
			seq:        entry.seq,
			sizeBytes:  entry.sizeBytes,
		}
	}
	um.nextSeq = simNextSeq
	um.nextAnon = simNextAnon
	m.totalPairs = simTotalPairs
	m.totalBytes = simTotalBytes

	return SeedResponse{
		Pairs:    len(req.Pairs),
		Subjects: countJSONArray(req.Subjects),
		Links:    countJSONArray(req.Links),
	}, nil
}

// PairsFor returns all seeded pairs for userID in deterministic chronological
// order (valid timestamps ascending, then insertion order, then pair_id).
func (m *MemoryStore) PairsFor(userID string) []MemoryPair {
	userID = strings.TrimSpace(userID)
	if userID == "" {
		userID = DefaultUserID
	}

	m.mu.RLock()
	um, ok := m.users[userID]
	if !ok || len(um.byID) == 0 {
		m.mu.RUnlock()
		return nil
	}
	items := make([]storedPair, 0, len(um.byID))
	for _, sp := range um.byID {
		items = append(items, sp)
	}
	m.mu.RUnlock()

	sort.Slice(items, func(i, j int) bool {
		a, b := items[i], items[j]
		if a.hasTime != b.hasTime {
			return a.hasTime
		}
		if a.hasTime && !a.parsedTime.Equal(b.parsedTime) {
			return a.parsedTime.Before(b.parsedTime)
		}
		if a.seq != b.seq {
			return a.seq < b.seq
		}
		return a.pair.PairID < b.pair.PairID
	})

	out := make([]MemoryPair, len(items))
	for i, sp := range items {
		out[i] = sp.pair
	}
	return out
}

func parseTimestamp(raw string) (time.Time, bool) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return time.Time{}, false
	}
	if t, err := time.Parse(time.RFC3339Nano, trimmed); err == nil {
		return t, true
	}
	if t, err := time.Parse(time.RFC3339, trimmed); err == nil {
		return t, true
	}
	if t, err := time.Parse("2006-01-02", trimmed); err == nil {
		return t, true
	}
	return time.Time{}, false
}

func countJSONArray(raw json.RawMessage) int {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || bytes.Equal(trimmed, []byte("null")) {
		return 0
	}
	var items []json.RawMessage
	if err := json.Unmarshal(trimmed, &items); err != nil {
		return 0
	}
	return len(items)
}

func formatPair(p MemoryPair) string {
	var sb strings.Builder
	ts := strings.TrimSpace(p.Timestamp)
	if ts != "" {
		sb.WriteByte('[')
		sb.WriteString(ts)
		sb.WriteString("]\n")
	}
	prompt := strings.TrimSpace(p.Prompt)
	response := strings.TrimSpace(p.Response)
	if prompt != "" {
		sb.WriteString("User: ")
		sb.WriteString(prompt)
		if response != "" {
			sb.WriteByte('\n')
		}
	}
	if response != "" {
		sb.WriteString("Assistant: ")
		sb.WriteString(response)
	}
	return sb.String()
}

// renderPairs formats every seeded pair, in the store's chronological order.
func renderPairs(pairs []MemoryPair) []string {
	out := make([]string, len(pairs))
	for i, p := range pairs {
		out[i] = formatPair(p)
	}
	return out
}

// joinedLen is len(strings.Join(items, recordSeparator)).
func joinedLen(items []string) int {
	n := 0
	for i, s := range items {
		if i > 0 {
			n += len(recordSeparator)
		}
		n += len(s)
	}
	return n
}

// truncateUTF8 cuts s to at most maxBytes bytes on a rune boundary.
func truncateUTF8(s string, maxBytes int) string {
	if len(s) <= maxBytes {
		return s
	}
	cut := maxBytes
	for cut > 0 && s[cut]&0xC0 == 0x80 {
		cut--
	}
	return s[:cut]
}

// chunkRecords partitions items, in order, into contiguous chunks whose
// joined length is at most maxChars. Every item lands, whole, in exactly one
// chunk, except an item longer than maxChars, which is split on rune
// boundaries into consecutive pieces of its own so none of it is dropped.
// Chunking depends only on record lengths and order, never on the question,
// so it selects nothing: every byte of memory reaches the model in some chunk.
func chunkRecords(items []string, maxChars int) [][]string {
	var chunks [][]string
	var cur []string
	used := 0
	flush := func() {
		if len(cur) > 0 {
			chunks = append(chunks, cur)
		}
		cur, used = nil, 0
	}
	for _, it := range items {
		if len(it) > maxChars {
			flush()
			for len(it) > 0 {
				piece := truncateUTF8(it, maxChars)
				if piece == "" { // maxChars smaller than one rune
					piece = it[:min(len(it), 4)]
				}
				chunks = append(chunks, []string{piece})
				it = it[len(piece):]
			}
			continue
		}
		add := len(it)
		if len(cur) > 0 {
			add += len(recordSeparator)
		}
		if len(cur) > 0 && used+add > maxChars {
			flush()
			add = len(it)
		}
		cur = append(cur, it)
		used += add
	}
	flush()
	return chunks
}

// extractionReply normalises one sweep reply: an empty reply, or a one-line
// "NONE" (including chatty variants such as "NONE — nothing relevant") means
// the chunk held nothing relevant. Multi-line replies are kept: they may
// carry copied records after a preamble.
func extractionReply(text string) string {
	text = strings.TrimSpace(text)
	if text == "" {
		return ""
	}
	if strings.Contains(text, "\n") {
		return text
	}
	word := strings.ToLower(strings.Trim(text, " .\"'`*"))
	if word == "none" {
		return ""
	}
	if rest, ok := strings.CutPrefix(word, "none"); ok && rest != "" && !isLetterOrDigit(rest[0]) && !strings.Contains(rest, "[") {
		return ""
	}
	return text
}

func isLetterOrDigit(b byte) bool {
	return (b >= 'a' && b <= 'z') || (b >= '0' && b <= '9')
}

// RunLimits enforces rate and lifetime spend caps on paid inference dispatches.
type RunLimits struct {
	MaxRunsPerMinute int
	Burst            int
	MaxTotalRuns     int64
	MaxTotalTokens   int64
}

func (l RunLimits) withDefaults() RunLimits {
	if l.MaxRunsPerMinute <= 0 {
		l.MaxRunsPerMinute = DefaultMaxRunsPerMinute
	}
	if l.Burst <= 0 {
		l.Burst = DefaultRunBurst
	}
	if l.Burst > l.MaxRunsPerMinute {
		l.Burst = l.MaxRunsPerMinute
	}
	if l.MaxTotalRuns <= 0 {
		l.MaxTotalRuns = DefaultMaxTotalRuns
	}
	if l.MaxTotalTokens <= 0 {
		l.MaxTotalTokens = DefaultMaxTotalTokens
	}
	return l
}

type runLimiter struct {
	mu          sync.Mutex
	limits      RunLimits
	tokens      float64
	lastRefill  time.Time
	totalRuns   int64
	spentTokens int64
	nowFunc     func() time.Time
}

func newRunLimiter(limits RunLimits, nowFunc func() time.Time) *runLimiter {
	cfg := limits.withDefaults()
	if nowFunc == nil {
		nowFunc = time.Now
	}
	return &runLimiter{
		limits:     cfg,
		tokens:     float64(cfg.Burst),
		lastRefill: nowFunc(),
		nowFunc:    nowFunc,
	}
}

// CheckAdmissible performs a non-consuming preflight check against the rate
// and lifetime ceilings so the HTTP boundary can reject exhausted callers
// immediately before assembling a prompt.
func (r *runLimiter) CheckAdmissible() error {
	r.mu.Lock()
	defer r.mu.Unlock()

	if r.totalRuns+1 > r.limits.MaxTotalRuns {
		return fmt.Errorf("%w: total run budget (%d) exhausted", ErrRunLimitExceeded, r.limits.MaxTotalRuns)
	}
	if r.spentTokens+1 > r.limits.MaxTotalTokens {
		return fmt.Errorf("%w: total token budget (%d) exhausted", ErrRunLimitExceeded, r.limits.MaxTotalTokens)
	}
	now := r.nowFunc()
	elapsed := now.Sub(r.lastRefill)
	avail := r.tokens
	if elapsed > 0 {
		ratePerSec := float64(r.limits.MaxRunsPerMinute) / 60.0
		avail = math.Min(float64(r.limits.Burst), avail+elapsed.Seconds()*ratePerSec)
	}
	if avail < 1.0 {
		return fmt.Errorf("%w: per-minute rate limit (%d/min) exceeded", ErrRunLimitExceeded, r.limits.MaxRunsPerMinute)
	}
	return nil
}

// Admit checks the rate bucket, total run ceiling, and total token budget,
// reserving estimatedPromptTokens up front so concurrent bursts cannot slip
// past the spend ceiling.
func (r *runLimiter) Admit(estimatedPromptTokens int64) error {
	if estimatedPromptTokens < 1 {
		estimatedPromptTokens = 1
	}
	r.mu.Lock()
	defer r.mu.Unlock()

	if r.totalRuns+1 > r.limits.MaxTotalRuns {
		return fmt.Errorf("%w: total run budget (%d) exhausted", ErrRunLimitExceeded, r.limits.MaxTotalRuns)
	}
	if r.spentTokens+estimatedPromptTokens > r.limits.MaxTotalTokens {
		return fmt.Errorf("%w: total token budget (%d) exhausted", ErrRunLimitExceeded, r.limits.MaxTotalTokens)
	}

	now := r.nowFunc()
	elapsed := now.Sub(r.lastRefill)
	if elapsed > 0 {
		ratePerSec := float64(r.limits.MaxRunsPerMinute) / 60.0
		r.tokens = math.Min(float64(r.limits.Burst), r.tokens+elapsed.Seconds()*ratePerSec)
		r.lastRefill = now
	}
	if r.tokens < 1.0 {
		return fmt.Errorf("%w: per-minute rate limit (%d/min) exceeded", ErrRunLimitExceeded, r.limits.MaxRunsPerMinute)
	}
	r.tokens -= 1.0
	r.totalRuns++
	r.spentTokens += estimatedPromptTokens
	return nil
}

// RefundPreDispatch rolls back a reservation ONLY when the caller confirmed no
// upstream HTTP request was ever dispatched (e.g. context canceled before Do).
// Ambiguous network or upstream errors are never refunded.
func (r *runLimiter) RefundPreDispatch(reserved int64) {
	if reserved < 1 {
		reserved = 1
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.totalRuns > 0 {
		r.totalRuns--
	}
	if r.spentTokens >= reserved {
		r.spentTokens -= reserved
	} else {
		r.spentTokens = 0
	}
}

// Reconcile adjusts the lifetime token meter after a completion returns actual
// provider usage (replacing the pre-flight estimate when actual > estimate).
func (r *runLimiter) Reconcile(reserved, actual int64) {
	if actual <= reserved {
		return
	}
	r.mu.Lock()
	r.spentTokens += actual - reserved
	r.mu.Unlock()
}

// chatMessage is one OpenAI-compatible chat message.
type chatMessage struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

// chatCompletionRequest intentionally includes ONLY fields allowed by
// docs/inference-request-fields.json, and NEVER includes tools or tool_choice.
type chatCompletionRequest struct {
	Model       string        `json:"model"`
	Messages    []chatMessage `json:"messages"`
	Temperature float64       `json:"temperature"`
	Seed        int           `json:"seed"`
	Stream      bool          `json:"stream"`
}

type chatCompletionResponse struct {
	Choices []struct {
		Message struct {
			Content json.RawMessage `json:"content"`
		} `json:"message"`
	} `json:"choices"`
	Usage struct {
		PromptTokens     int64 `json:"prompt_tokens"`
		CompletionTokens int64 `json:"completion_tokens"`
	} `json:"usage"`
}

// OracleConfig configures the lean memory-only oracle runtime.
type OracleConfig struct {
	BaseURL         string
	APIKey          string
	Model           string
	AuthToken       string
	MaxContextChars int
	MemoryLimits    MemoryLimits
	RunLimits       RunLimits
	HTTPClient      *http.Client
	RetryBaseDelay  time.Duration
	NowFunc         func() time.Time
}

// OracleConfigFromEnv builds OracleConfig from standard DittoBench sandbox
// environment variables.
func OracleConfigFromEnv() OracleConfig {
	baseURL := firstEnv(
		"DITTOBENCH_INFERENCE_BASE_URL",
		"OPENAI_BASE_URL",
		"OPENROUTER_BASE_URL",
		"CHUTES_BASE_URL",
	)
	apiKey := firstEnv(
		"OPENAI_API_KEY",
		"OPENROUTER_API_KEY",
		"CHUTES_API_KEY",
	)
	if apiKey == "" {
		apiKey = "ticket"
	}
	model := firstEnv("DITTOBENCH_MODEL")
	if model == "" {
		model = DefaultModel
	}
	return OracleConfig{
		BaseURL:         baseURL,
		APIKey:          apiKey,
		Model:           model,
		AuthToken:       strings.TrimSpace(os.Getenv("DITTOBENCH_ORACLE_AUTH_TOKEN")),
		MaxContextChars: envIntOr("DITTOBENCH_ORACLE_MAX_CONTEXT_CHARS", DefaultMaxContextChars),
		MemoryLimits: MemoryLimits{
			MaxUsers:        envIntOr("DITTOBENCH_ORACLE_MAX_SEED_USERS", DefaultMaxSeedUsers),
			MaxPairsPerUser: envIntOr("DITTOBENCH_ORACLE_MAX_SEED_PAIRS_PER_USER", DefaultMaxSeedPairsPerUser),
			MaxTotalPairs:   envIntOr("DITTOBENCH_ORACLE_MAX_SEED_TOTAL_PAIRS", DefaultMaxSeedTotalPairs),
			MaxTotalBytes:   envInt64Or("DITTOBENCH_ORACLE_MAX_SEED_TOTAL_BYTES", DefaultMaxSeedTotalBytes),
		},
		RunLimits: RunLimits{
			MaxRunsPerMinute: envIntOr("DITTOBENCH_ORACLE_MAX_RUNS_PER_MIN", DefaultMaxRunsPerMinute),
			Burst:            envIntOr("DITTOBENCH_ORACLE_RUN_BURST", DefaultRunBurst),
			MaxTotalRuns:     envInt64Or("DITTOBENCH_ORACLE_MAX_TOTAL_RUNS", DefaultMaxTotalRuns),
			MaxTotalTokens:   envInt64Or("DITTOBENCH_ORACLE_MAX_TOTAL_TOKENS", DefaultMaxTotalTokens),
		},
		HTTPClient:     newDefaultHTTPClient(),
		RetryBaseDelay: 250 * time.Millisecond,
	}
}

func newDefaultHTTPClient() *http.Client {
	return &http.Client{
		Timeout: 4 * time.Minute,
		// Refuse redirects so an upstream 3xx can never redirect the
		// Authorization header to another origin.
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
		Transport: &http.Transport{
			MaxIdleConns:        128,
			MaxIdleConnsPerHost: 128,
			IdleConnTimeout:     90 * time.Second,
		},
	}
}

func firstEnv(keys ...string) string {
	for _, k := range keys {
		if v := strings.TrimSpace(os.Getenv(k)); v != "" {
			return v
		}
	}
	return ""
}

func envIntOr(key string, fallback int) int {
	if raw := strings.TrimSpace(os.Getenv(key)); raw != "" {
		if parsed, err := strconv.Atoi(raw); err == nil && parsed > 0 {
			return parsed
		}
	}
	return fallback
}

func envInt64Or(key string, fallback int64) int64 {
	if raw := strings.TrimSpace(os.Getenv(key)); raw != "" {
		if parsed, err := strconv.ParseInt(raw, 10, 64); err == nil && parsed > 0 {
			return parsed
		}
	}
	return fallback
}

// Oracle serves memory-only /seed and /run requests with zero tool definitions.
type Oracle struct {
	store   *MemoryStore
	limiter *runLimiter
	cfg     OracleConfig
}

// NewOracle constructs an Oracle instance.
func NewOracle(cfg OracleConfig) *Oracle {
	if cfg.Model == "" {
		cfg.Model = DefaultModel
	}
	if cfg.MaxContextChars <= 0 {
		cfg.MaxContextChars = DefaultMaxContextChars
	}
	if cfg.HTTPClient == nil {
		cfg.HTTPClient = newDefaultHTTPClient()
	}
	if cfg.RetryBaseDelay <= 0 {
		cfg.RetryBaseDelay = 250 * time.Millisecond
	}
	return &Oracle{
		store:   NewMemoryStore(cfg.MemoryLimits),
		limiter: newRunLimiter(cfg.RunLimits, cfg.NowFunc),
		cfg:     cfg,
	}
}

// SupportsBenchVersion validates wire bench_version. Zero is allowed for local
// practice; scored/oracle runs send 8..=18 (wire-pinned at 9).
func SupportsBenchVersion(v int) bool {
	return v == 0 || (v >= MinSupportedBenchVersion && v <= MaxSupportedBenchVersion)
}

// ValidateInferenceURL verifies a request-supplied inference_base_url against
// the configured trusted gateway origin and base path prefix.
func (o *Oracle) ValidateInferenceURL(reqBaseURL string) error {
	_, err := resolveInferenceEndpoint(o.cfg.BaseURL, reqBaseURL)
	return err
}

// CheckRunAdmission checks whether the rate and lifetime spend ceilings permit
// starting a /run request.
func (o *Oracle) CheckRunAdmission() error {
	return o.limiter.CheckAdmissible()
}

// Seed ingests a wave of memory pairs into RAM subject to MemoryLimits.
func (o *Oracle) Seed(req SeedRequest) (SeedResponse, error) {
	return o.store.Seed(req)
}

// Run answers one memory question with tool-free chat completions.
//
// A user's memory that fits MaxContextChars is answered in one call. A larger
// memory is swept whole first (Oracle.sweep): every chronological chunk is
// read by the model and the relevant records it copies out are what the
// answering call sees. Nothing is ranked or dropped before a model has read
// it, so no part of the oracle's view is a deterministic function of the pack
// and the question that a generator could compute and steer around.
func (o *Oracle) Run(ctx context.Context, req RunRequest) (RunResponse, error) {
	started := time.Now()
	if !SupportsBenchVersion(req.BenchVersion) {
		return RunResponse{}, fmt.Errorf("unsupported bench_version %d", req.BenchVersion)
	}

	// Validate destination before charging admission or building an outbound
	// request: untrusted/malformed inference_base_url values are rejected
	// fail-closed and never receive o.cfg.APIKey or memory context.
	endpoint, err := resolveInferenceEndpoint(o.cfg.BaseURL, req.InferenceBaseURL)
	if err != nil {
		return RunResponse{}, err
	}

	if err := ctx.Err(); err != nil {
		return RunResponse{}, err
	}

	records := renderPairs(o.store.PairsFor(req.UserID))
	maxChars := o.cfg.MaxContextChars
	overflow := joinedLen(records) > maxChars

	// Reserve the whole run up front: the answering call at its largest, plus
	// every sweep pass when the memory has to be swept. A later pass re-reads
	// only the previous pass's excerpts, normally far smaller than its input,
	// so maxSweepPasses times the first pass covers the sweep; Reconcile
	// settles the actual usage afterwards.
	estimated := estimateTokens(oracleSystemPrompt, min(joinedLen(records), maxChars), req.UserInput)
	if overflow {
		var firstPass int64
		for _, chunk := range chunkRecords(records, maxChars) {
			firstPass += estimateTokens(sweepSystemPrompt, joinedLen(chunk), req.UserInput)
		}
		estimated += firstPass * maxSweepPasses
	}
	if err := o.limiter.Admit(estimated); err != nil {
		return RunResponse{}, err
	}
	meter := &runMeter{}
	defer func() {
		if meter.wasDispatched() {
			o.limiter.Reconcile(estimated, meter.settled(estimated))
		} else {
			o.limiter.RefundPreDispatch(estimated)
		}
	}()

	memoriesBlock := "(none)"
	if overflow {
		memoriesBlock, err = o.sweep(ctx, endpoint, req.CaseID, req.UserInput, records, meter)
		if err != nil {
			return RunResponse{}, err
		}
	} else if len(records) > 0 {
		memoriesBlock = strings.Join(records, recordSeparator)
	}
	userMessage := fmt.Sprintf("Memory records (chronological order):\n%s\n\nQuestion:\n%s", memoriesBlock, req.UserInput)
	text, err := o.chat(ctx, endpoint, req.CaseID, oracleSystemPrompt, userMessage, meter)
	if err != nil {
		return RunResponse{}, err
	}

	return RunResponse{
		FinalText:    strings.TrimSpace(text),
		ToolCalls:    []ObservedToolCall{},
		PromptTokens: meter.promptTokens(),
		OutputTokens: meter.outputTokens(),
		LatencyMs:    time.Since(started).Milliseconds(),
	}, nil
}

// sweep reads an over-budget memory whole. Each pass cuts the records into
// chronological chunks of at most MaxContextChars, has the model copy the
// records relevant to the question out of every chunk, and keeps the excerpts
// in chunk order. Passes repeat over the excerpts until they fit; after
// maxSweepPasses the run fails rather than answer from a partial view.
func (o *Oracle) sweep(ctx context.Context, endpoint, caseID, question string, records []string, meter *runMeter) (string, error) {
	maxChars := o.cfg.MaxContextChars
	items := records
	for pass := 0; joinedLen(items) > maxChars; pass++ {
		if pass == maxSweepPasses {
			// Answering from a trimmed view would leave part of the memory
			// unseen: fail the run like an unread chunk does.
			return "", fmt.Errorf("memory sweep did not shrink below %d chars after %d passes", maxChars, maxSweepPasses)
		}
		chunks := chunkRecords(items, maxChars)
		replies, err := o.readChunks(ctx, endpoint, caseID, question, chunks, meter)
		if err != nil {
			return "", err
		}
		items = items[:0:0]
		for _, r := range replies {
			if r != "" {
				items = append(items, r)
			}
		}
	}
	if len(items) == 0 {
		return "(no record in any part of the memory was found relevant)", nil
	}
	return strings.Join(items, recordSeparator), nil
}

// readChunks has the model read every chunk (at most sweepConcurrency at
// once) and returns each chunk's excerpts in chunk order. The first failure
// cancels the rest and fails the run: an unread chunk would leave part of the
// memory unseen.
func (o *Oracle) readChunks(ctx context.Context, endpoint, caseID, question string, chunks [][]string, meter *runMeter) ([]string, error) {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	replies := make([]string, len(chunks))
	sem := make(chan struct{}, sweepConcurrency)
	var (
		wg       sync.WaitGroup
		errOnce  sync.Once
		firstErr error
	)
	for i, chunk := range chunks {
		select {
		case sem <- struct{}{}:
		case <-ctx.Done():
		}
		if ctx.Err() != nil {
			break
		}
		wg.Add(1)
		go func(i int, chunk []string) {
			defer wg.Done()
			defer func() { <-sem }()
			msg := fmt.Sprintf("Memory records (chronological slice %d of %d):\n%s\n\nQuestion:\n%s",
				i+1, len(chunks), strings.Join(chunk, recordSeparator), question)
			text, err := o.chat(ctx, endpoint, caseID, sweepSystemPrompt, msg, meter)
			if err != nil {
				errOnce.Do(func() { firstErr = err; cancel() })
				return
			}
			replies[i] = extractionReply(text)
		}(i, chunk)
	}
	wg.Wait()
	if firstErr != nil {
		return nil, firstErr
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	return replies, nil
}

// chat makes one tool-free completion and records its usage on meter.
func (o *Oracle) chat(ctx context.Context, endpoint, caseID, system, user string, meter *runMeter) (string, error) {
	payload := chatCompletionRequest{
		Model: o.cfg.Model,
		Messages: []chatMessage{
			{Role: "system", Content: system},
			{Role: "user", Content: user},
		},
		Temperature: 0.0,
		Seed:        42,
		Stream:      false,
	}
	completion, dispatched, err := o.callChatWithRetry(ctx, endpoint, caseID, payload)
	meter.record(dispatched, completion.Usage.PromptTokens, completion.Usage.CompletionTokens)
	if dispatched && err != nil && completion.Usage.PromptTokens == 0 && completion.Usage.CompletionTokens == 0 {
		// The provider may have billed a call whose usage we never saw:
		// keep the run's reservation rather than reconciling it as free.
		meter.markUsageUnknown()
	}
	if err != nil {
		return "", err
	}
	if len(completion.Choices) == 0 {
		return "", errors.New("chat completion returned no choices")
	}
	return extractMessageContent(completion.Choices[0].Message.Content)
}

// estimateTokens is the pre-flight prompt estimate for one call.
func estimateTokens(system string, memoryChars int, question string) int64 {
	return int64((len(system)+memoryChars+len(question)+64)/4 + 16)
}

// runMeter accumulates one /run's provider usage across its calls.
type runMeter struct {
	mu           sync.Mutex
	dispatched   bool
	usageUnknown bool
	prompt       int64
	output       int64
}

func (m *runMeter) markUsageUnknown() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.usageUnknown = true
}

// settled is the usage to reconcile a run's reservation against: the metered
// total, or at least the whole reservation when a dispatched call's usage is
// unknown.
func (m *runMeter) settled(reserved int64) int64 {
	m.mu.Lock()
	defer m.mu.Unlock()
	total := m.prompt + m.output
	if m.usageUnknown && total < reserved {
		return reserved
	}
	return total
}

func (m *runMeter) record(dispatched bool, prompt, output int64) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.dispatched = m.dispatched || dispatched
	m.prompt += prompt
	m.output += output
}

func (m *runMeter) wasDispatched() bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.dispatched
}

func (m *runMeter) total() int64 {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.prompt + m.output
}

func (m *runMeter) promptTokens() int64 {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.prompt
}

func (m *runMeter) outputTokens() int64 {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.output
}

// resolveInferenceEndpoint resolves the chat completions endpoint and verifies
// that any caller-supplied reqBaseURL shares the exact parsed origin (scheme
// and normalized host:port) and clean base path prefix of cfgBaseURL.
func resolveInferenceEndpoint(cfgBaseURL, reqBaseURL string) (string, error) {
	cfgURL, err := parseStrictHTTPURL(cfgBaseURL)
	if err != nil {
		return "", fmt.Errorf("configured inference base URL is invalid: %w", err)
	}
	if strings.TrimSpace(reqBaseURL) == "" {
		return chatCompletionsEndpoint(cfgURL.String()), nil
	}
	reqURL, err := parseStrictHTTPURL(reqBaseURL)
	if err != nil {
		return "", fmt.Errorf("%w: malformed request URL", ErrUntrustedInferenceURL)
	}
	if !sameTrustedOriginAndPrefix(cfgURL, reqURL) {
		return "", fmt.Errorf("%w: origin or path does not match configured gateway", ErrUntrustedInferenceURL)
	}
	return chatCompletionsEndpoint(reqURL.String()), nil
}

func parseStrictHTTPURL(raw string) (*url.URL, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return nil, errors.New("empty URL")
	}
	u, err := url.Parse(trimmed)
	if err != nil {
		return nil, err
	}
	scheme := strings.ToLower(u.Scheme)
	if scheme != "http" && scheme != "https" {
		return nil, errors.New("unsupported scheme")
	}
	if u.Host == "" || u.Hostname() == "" {
		return nil, errors.New("missing host")
	}
	if u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return nil, errors.New("userinfo, query, and fragment are forbidden")
	}
	// Reject path traversal segments or backslashes before normalization.
	if strings.Contains(u.Path, "\\") || strings.Contains(u.RawPath, "\\") {
		return nil, errors.New("backslash in path")
	}
	for _, seg := range strings.Split(u.Path, "/") {
		if seg == ".." || seg == "." {
			return nil, errors.New("dot segment in path")
		}
	}
	u.Scheme = scheme
	return u, nil
}

func canonicalHostPort(u *url.URL) string {
	host := strings.ToLower(u.Hostname())
	port := u.Port()
	if port == "" {
		if u.Scheme == "https" {
			port = "443"
		} else {
			port = "80"
		}
	}
	if strings.Contains(host, ":") {
		return "[" + host + "]:" + port
	}
	return host + ":" + port
}

func cleanBasePath(rawPath string) string {
	if rawPath == "" {
		return "/"
	}
	cleaned := path.Clean("/" + rawPath)
	return cleaned
}

func sameTrustedOriginAndPrefix(cfgURL, candidateURL *url.URL) bool {
	if cfgURL.Scheme != candidateURL.Scheme {
		return false
	}
	if canonicalHostPort(cfgURL) != canonicalHostPort(candidateURL) {
		return false
	}
	cfgPath := cleanBasePath(cfgURL.Path)
	candPath := cleanBasePath(candidateURL.Path)
	if cfgPath == "/" {
		return true
	}
	return candPath == cfgPath || strings.HasPrefix(candPath, cfgPath+"/")
}

func isTrustedCredentialTarget(cfgBaseURL, endpoint string) bool {
	cfgURL, err := parseStrictHTTPURL(cfgBaseURL)
	if err != nil {
		return false
	}
	targetURL, err := parseStrictHTTPURL(endpoint)
	if err != nil {
		return false
	}
	return sameTrustedOriginAndPrefix(cfgURL, targetURL)
}

func chatCompletionsEndpoint(baseURL string) string {
	trimmed := strings.TrimRight(strings.TrimSpace(baseURL), "/")
	if strings.HasSuffix(trimmed, "/chat/completions") {
		return trimmed
	}
	return trimmed + "/chat/completions"
}

func (o *Oracle) callChatWithRetry(
	ctx context.Context,
	endpoint string,
	caseID string,
	payload chatCompletionRequest,
) (chatCompletionResponse, bool, error) {
	body, err := json.Marshal(payload)
	if err != nil {
		return chatCompletionResponse{}, false, fmt.Errorf("marshal chat request: %w", err)
	}

	attachAPIKey := o.cfg.APIKey != "" && isTrustedCredentialTarget(o.cfg.BaseURL, endpoint)

	var lastErr error
	dispatched := false
	for attempt := 0; attempt < maxChatAttempts; attempt++ {
		if ctx.Err() != nil {
			return chatCompletionResponse{}, dispatched, ctx.Err()
		}

		req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(body))
		if err != nil {
			return chatCompletionResponse{}, dispatched, fmt.Errorf("build chat request: %w", err)
		}
		req.Header.Set("Content-Type", "application/json")
		if attachAPIKey {
			req.Header.Set("Authorization", "Bearer "+o.cfg.APIKey)
		}
		if strings.TrimSpace(caseID) != "" {
			req.Header.Set("X-Ditto-Case-Id", caseID)
		}

		if ctx.Err() != nil {
			return chatCompletionResponse{}, dispatched, ctx.Err()
		}
		dispatched = true
		resp, err := o.cfg.HTTPClient.Do(req)
		if err != nil {
			lastErr = fmt.Errorf("chat request failed: %w", err)
			if attempt+1 < maxChatAttempts {
				if waitErr := sleepWithContext(ctx, backoffDelay(o.cfg.RetryBaseDelay, attempt, "")); waitErr != nil {
					return chatCompletionResponse{}, dispatched, waitErr
				}
				continue
			}
			return chatCompletionResponse{}, dispatched, lastErr
		}

		respBytes, readErr := io.ReadAll(io.LimitReader(resp.Body, maxChatResponseSize+1))
		resp.Body.Close()
		if readErr != nil {
			lastErr = fmt.Errorf("read chat response: %w", readErr)
			if attempt+1 < maxChatAttempts {
				if waitErr := sleepWithContext(ctx, backoffDelay(o.cfg.RetryBaseDelay, attempt, "")); waitErr != nil {
					return chatCompletionResponse{}, dispatched, waitErr
				}
				continue
			}
			return chatCompletionResponse{}, dispatched, lastErr
		}
		if len(respBytes) > maxChatResponseSize {
			return chatCompletionResponse{}, dispatched, errors.New("chat response exceeded size limit")
		}

		if resp.StatusCode >= 200 && resp.StatusCode < 300 {
			var decoded chatCompletionResponse
			if err := json.Unmarshal(respBytes, &decoded); err != nil {
				return chatCompletionResponse{}, dispatched, fmt.Errorf("decode chat response: %w", err)
			}
			return decoded, dispatched, nil
		}

		snippet := strings.TrimSpace(string(respBytes))
		if len(snippet) > 300 {
			snippet = snippet[:300]
		}
		lastErr = fmt.Errorf("chat upstream returned HTTP %d: %s", resp.StatusCode, snippet)

		retryable := resp.StatusCode == http.StatusTooManyRequests ||
			resp.StatusCode == http.StatusBadGateway ||
			resp.StatusCode == http.StatusServiceUnavailable ||
			resp.StatusCode == http.StatusGatewayTimeout
		if !retryable || attempt+1 >= maxChatAttempts {
			return chatCompletionResponse{}, dispatched, lastErr
		}
		if waitErr := sleepWithContext(ctx, backoffDelay(o.cfg.RetryBaseDelay, attempt, resp.Header.Get("Retry-After"))); waitErr != nil {
			return chatCompletionResponse{}, dispatched, waitErr
		}
	}
	return chatCompletionResponse{}, dispatched, lastErr
}

func backoffDelay(base time.Duration, attempt int, retryAfter string) time.Duration {
	if seconds, err := strconv.Atoi(strings.TrimSpace(retryAfter)); err == nil && seconds > 0 {
		d := time.Duration(seconds) * time.Second
		if d > maxRetryAfterDelay {
			return maxRetryAfterDelay
		}
		return d
	}
	d := base << attempt
	if d > maxRetryAfterDelay {
		return maxRetryAfterDelay
	}
	return d
}

func sleepWithContext(ctx context.Context, d time.Duration) error {
	if d <= 0 {
		return nil
	}
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}

func extractMessageContent(raw json.RawMessage) (string, error) {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || bytes.Equal(trimmed, []byte("null")) {
		return "", nil
	}
	var text string
	if err := json.Unmarshal(trimmed, &text); err == nil {
		return text, nil
	}
	var parts []struct {
		Type string `json:"type"`
		Text string `json:"text"`
	}
	if err := json.Unmarshal(trimmed, &parts); err == nil {
		var sb strings.Builder
		for _, p := range parts {
			if p.Text != "" {
				if sb.Len() > 0 {
					sb.WriteByte('\n')
				}
				sb.WriteString(p.Text)
			}
		}
		return sb.String(), nil
	}
	return "", fmt.Errorf("unsupported chat message content shape")
}
