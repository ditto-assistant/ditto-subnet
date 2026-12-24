// Package frontieroracle is the generator competition's built-in frontier
// oracle: the subnet's own second witness for a round case no two panel
// owners solved.
//
// It ships inside the scorer and runs in process. It is not an agent anybody
// uploads: it has no image, no hotkey, no fee and no score, so nobody who
// holds a panel seat or a generator can be the witness.
//
// It answers a memory question from the whole memory the panel was seeded
// with. A user's memory that fits MaxContextChars is read in one call. A
// larger one is swept whole: it is cut into chronological chunks, the model
// reads every chunk and copies out the records that could matter, and the
// answering call sees those excerpts. Nothing is ranked or dropped before a
// model has read it, so no part of the oracle's view is a function of the
// question that a generator could compute and steer around.
package frontieroracle

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

const (
	// Version names what this oracle does: its prompts, its chunking and its
	// model. Platform records it with every answer and counts only answers of
	// the version it expects, so any change that can change an answer must
	// raise it, together with BUILTIN_ORACLE_VERSION in Platform and the
	// validator.
	Version = 1

	// MaxContextChars bounds the memory block of any single model call
	// (about 24K tokens), well below the model's long-context range.
	MaxContextChars = 96_000

	// recordSeparator joins rendered memory records in a prompt.
	recordSeparator = "\n\n"
	// maxSweepPasses bounds how often the sweep re-reads its own excerpts
	// when they still exceed the context budget.
	maxSweepPasses = 3

	maxChatAttempts    = 4
	maxRetryAfterDelay = 10 * time.Second
)

const oracleSystemPrompt = `You are a precise memory-only question-answering oracle.
Answer the user's question using ONLY the chronologically ordered memory records provided in the user message.

Rules:
- You have no tools; never request or emit tool calls.
- Memory records are ordered chronologically by timestamp. When a later record updates, corrects, or supersedes an earlier fact, use the latest value—unless the question asks about a specific earlier point in time (e.g. "as of ...", "before ...", "originally ...").
- A record can continue an earlier one without naming its topic again (e.g. "Needed 35 more minutes."). Read it with the records just before it on the same day. When the question asks for a total, a count or a change, find every record that contributes, including such follow-ups, and compute the result.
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
- A record can continue an earlier one without naming its topic again (e.g. "Needed 35 more minutes."). When you copy a relevant record, also copy every record of the same day that could continue, extend or correct it. When unsure, copy it.
- If no record in this slice is relevant, reply with exactly: NONE`

// errCutOff is a completion that hit its output limit: part of it is missing.
var errCutOff = errors.New("chat completion was cut off at its output limit")

// ChatFunc sends one chat completion body for a case and returns the
// response. The scorer wires it to its ticket-bound inference session, which
// substitutes the grant's pinned model.
type ChatFunc func(ctx context.Context, caseID string, body []byte) (*http.Response, error)

// Config wires one oracle run.
type Config struct {
	Model string
	Chat  ChatFunc
	// MaxInFlight bounds concurrent chat calls across every case of the run.
	MaxInFlight int
	// MaxContextChars overrides the package default; tests shrink it.
	MaxContextChars int
	// RetryBaseDelay is the first retry's backoff.
	RetryBaseDelay time.Duration
}

type storedPair struct {
	pair protocol.MemoryPair
	at   time.Time
	seq  int
}

// Oracle answers questions over the memory seeded into it. One Oracle serves
// one round column and is discarded with it.
type Oracle struct {
	cfg   Config
	calls chan struct{}

	mu    sync.RWMutex
	users map[string]map[string]storedPair
	seq   int
}

// New constructs an oracle with an empty memory.
func New(cfg Config) *Oracle {
	if cfg.MaxInFlight <= 0 {
		cfg.MaxInFlight = 4
	}
	if cfg.MaxContextChars <= 0 {
		cfg.MaxContextChars = MaxContextChars
	}
	if cfg.RetryBaseDelay <= 0 {
		cfg.RetryBaseDelay = 250 * time.Millisecond
	}
	return &Oracle{
		cfg:   cfg,
		calls: make(chan struct{}, cfg.MaxInFlight),
		users: map[string]map[string]storedPair{},
	}
}

// Seed adds a wave of a user's memory. A pair seeded again under its ID
// replaces the earlier one in place. The caller validated the pack, whose
// contract bounds how much memory a column holds.
func (o *Oracle) Seed(_ context.Context, wave protocol.SeedRequest) error {
	o.mu.Lock()
	defer o.mu.Unlock()
	pairs := o.users[wave.UserID]
	if pairs == nil {
		pairs = map[string]storedPair{}
		o.users[wave.UserID] = pairs
	}
	for _, p := range wave.Pairs {
		if p.PairID == "" {
			return errors.New("a seeded memory pair needs an ID")
		}
		o.seq++
		seq := o.seq
		if prev, ok := pairs[p.PairID]; ok {
			seq = prev.seq
		}
		pairs[p.PairID] = storedPair{pair: p, at: parseTimestamp(p.Timestamp), seq: seq}
	}
	return nil
}

// memory returns a user's records in chronological order; records with no
// readable timestamp come last, in seeding order.
func (o *Oracle) memory(userID string) []storedPair {
	o.mu.RLock()
	items := make([]storedPair, 0, len(o.users[userID]))
	for _, p := range o.users[userID] {
		items = append(items, p)
	}
	o.mu.RUnlock()
	sort.Slice(items, func(i, j int) bool {
		a, b := items[i], items[j]
		if a.at.IsZero() != b.at.IsZero() {
			return b.at.IsZero()
		}
		if !a.at.Equal(b.at) {
			return a.at.Before(b.at)
		}
		return a.seq < b.seq
	})
	return items
}

func parseTimestamp(raw string) time.Time {
	raw = strings.TrimSpace(raw)
	for _, layout := range []string{time.RFC3339Nano, "2006-01-02"} {
		if t, err := time.Parse(layout, raw); err == nil {
			return t
		}
	}
	return time.Time{}
}

func formatPair(p protocol.MemoryPair) string {
	var lines []string
	if ts := strings.TrimSpace(p.Timestamp); ts != "" {
		lines = append(lines, "["+ts+"]")
	}
	if prompt := strings.TrimSpace(p.Prompt); prompt != "" {
		lines = append(lines, "User: "+prompt)
	}
	if response := strings.TrimSpace(p.Response); response != "" {
		lines = append(lines, "Assistant: "+response)
	}
	return strings.Join(lines, "\n")
}

// renderDays formats a chronological memory, one block per calendar day. A
// day's notes often only make sense together ("Needed 35 more minutes."), so
// the sweep never cuts a day in two unless the day alone is over the budget.
func renderDays(items []storedPair) [][]string {
	var days [][]string
	last := ""
	for i, it := range items {
		day := it.at.Format(time.DateOnly)
		if i == 0 || day != last {
			days = append(days, nil)
			last = day
		}
		days[len(days)-1] = append(days[len(days)-1], formatPair(it.pair))
	}
	return days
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

// chunkDays partitions day blocks, in order, into chunks of at most maxChars.
// Every record lands in exactly one chunk, and a day lands whole in one chunk
// unless the day alone is over maxChars: it is then cut between records, and
// a single record over maxChars between runes, so nothing is ever dropped.
// Chunking depends only on dates and lengths, never on the question.
func chunkDays(days [][]string, maxChars int) []string {
	var blocks []string
	for _, day := range days {
		if joinedLen(day) <= maxChars {
			blocks = append(blocks, strings.Join(day, recordSeparator))
			continue
		}
		blocks = append(blocks, packBlocks(day, maxChars)...)
	}
	return packBlocks(blocks, maxChars)
}

// packBlocks joins consecutive items into strings of at most maxChars.
func packBlocks(items []string, maxChars int) []string {
	var out, cur []string
	used := 0
	flush := func() {
		if len(cur) > 0 {
			out = append(out, strings.Join(cur, recordSeparator))
		}
		cur, used = nil, 0
	}
	for _, it := range items {
		for len(it) > maxChars {
			flush()
			piece := truncateUTF8(it, maxChars)
			if piece == "" { // maxChars smaller than one rune
				piece = it[:min(len(it), 4)]
			}
			out = append(out, piece)
			it = it[len(piece):]
		}
		if it == "" {
			continue
		}
		if len(cur) > 0 && used+len(recordSeparator)+len(it) > maxChars {
			flush()
		}
		if len(cur) > 0 {
			used += len(recordSeparator)
		}
		cur = append(cur, it)
		used += len(it)
	}
	flush()
	return out
}

// extractionReply normalises one sweep reply: a one-line "NONE" (including chatty variants such as "NONE — nothing relevant") means
// the chunk held nothing relevant. Multi-line replies are kept: they may
// carry copied records after a preamble.
func extractionReply(text string) string {
	text = strings.TrimSpace(text)
	if strings.Contains(text, "\n") {
		return text
	}
	word := strings.ToLower(strings.Trim(text, " .\"'`*"))
	rest, ok := strings.CutPrefix(word, "none")
	if ok && (rest == "" || !isLetterOrDigit(rest[0]) && !strings.Contains(rest, "[")) {
		return ""
	}
	return text
}

func isLetterOrDigit(b byte) bool {
	return (b >= 'a' && b <= 'z') || (b >= '0' && b <= '9')
}

// Answer answers one memory question for a seeded user. An error means the
// oracle did not answer (a chunk went unread, or a model call kept failing);
// the caller records a fault, never a wrong answer.
func (o *Oracle) Answer(ctx context.Context, caseID, userID, question string) (string, error) {
	days := renderDays(o.memory(userID))
	var records []string
	for _, day := range days {
		records = append(records, day...)
	}
	memory := "(none)"
	switch {
	case joinedLen(records) > o.cfg.MaxContextChars:
		var err error
		if memory, err = o.sweep(ctx, caseID, question, chunkDays(days, o.cfg.MaxContextChars)); err != nil {
			return "", err
		}
	case len(records) > 0:
		memory = strings.Join(records, recordSeparator)
	}
	text, err := o.chat(ctx, caseID, oracleSystemPrompt,
		fmt.Sprintf("Memory records (chronological order):\n%s\n\nQuestion:\n%s", memory, question))
	if err != nil {
		return "", err
	}
	return strings.TrimSpace(text), nil
}

// sweep has the model read every chunk, keeps the excerpts in chunk order,
// and repeats over the excerpts until they fit. After maxSweepPasses the run
// fails rather than answer from a partial view.
func (o *Oracle) sweep(ctx context.Context, caseID, question string, chunks []string) (string, error) {
	for range maxSweepPasses {
		excerpts, err := o.readChunks(ctx, caseID, question, chunks)
		if err != nil {
			return "", err
		}
		if len(excerpts) == 0 {
			return "(no record in any part of the memory was found relevant)", nil
		}
		if joinedLen(excerpts) <= o.cfg.MaxContextChars {
			return strings.Join(excerpts, recordSeparator), nil
		}
		chunks = packBlocks(excerpts, o.cfg.MaxContextChars)
	}
	return "", fmt.Errorf("memory sweep did not shrink below %d chars after %d passes", o.cfg.MaxContextChars, maxSweepPasses)
}

// readChunks has the model read every chunk and returns the non-empty
// excerpts in chunk order. The first failure cancels the rest and fails the
// run: an unread chunk would leave part of the memory unseen.
func (o *Oracle) readChunks(ctx context.Context, caseID, question string, chunks []string) ([]string, error) {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	replies := make([]string, len(chunks))
	var wg sync.WaitGroup
	for i, chunk := range chunks {
		wg.Go(func() {
			text, err := o.chat(ctx, caseID, sweepSystemPrompt, fmt.Sprintf(
				"Memory records (chronological slice %d of %d):\n%s\n\nQuestion:\n%s", i+1, len(chunks), chunk, question))
			switch {
			case errors.Is(err, errCutOff):
				// Too much of this chunk is relevant to copy out: keep all of it.
				replies[i] = chunk
			case err != nil:
				cancel(err)
			default:
				replies[i] = extractionReply(text)
			}
		})
	}
	wg.Wait()
	if err := context.Cause(ctx); err != nil {
		return nil, err
	}
	var out []string
	for _, r := range replies {
		if r != "" {
			out = append(out, r)
		}
	}
	return out, nil
}

type chatMessage struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

// chatRequest holds only fields allowed by docs/inference-request-fields.json,
// and never a tool.
type chatRequest struct {
	Model       string        `json:"model"`
	Messages    []chatMessage `json:"messages"`
	Temperature float64       `json:"temperature"`
	Seed        int           `json:"seed"`
	Stream      bool          `json:"stream"`
}

type chatResponse struct {
	Choices []struct {
		FinishReason string `json:"finish_reason"`
		Message      struct {
			Content json.RawMessage `json:"content"`
		} `json:"message"`
	} `json:"choices"`
}

// chat makes one tool-free completion, retrying transient refusals.
func (o *Oracle) chat(ctx context.Context, caseID, system, user string) (string, error) {
	select {
	case o.calls <- struct{}{}:
		defer func() { <-o.calls }()
	case <-ctx.Done():
		return "", ctx.Err()
	}
	body, err := json.Marshal(chatRequest{
		Model: o.cfg.Model,
		Messages: []chatMessage{
			{Role: "system", Content: system},
			{Role: "user", Content: user},
		},
		Seed: 42,
	})
	if err != nil {
		return "", fmt.Errorf("marshal chat request: %w", err)
	}
	for attempt := 0; ; attempt++ {
		if err := ctx.Err(); err != nil {
			return "", err
		}
		text, retryAfter, retryable, err := o.chatOnce(ctx, caseID, body)
		if err == nil {
			return text, nil
		}
		if !retryable || attempt+1 >= maxChatAttempts {
			return "", err
		}
		if err := sleep(ctx, backoffDelay(o.cfg.RetryBaseDelay, attempt, retryAfter)); err != nil {
			return "", err
		}
	}
}

func (o *Oracle) chatOnce(ctx context.Context, caseID string, body []byte) (text, retryAfter string, retryable bool, err error) {
	resp, err := o.cfg.Chat(ctx, caseID, body)
	if err != nil {
		return "", "", true, fmt.Errorf("chat request failed: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		switch resp.StatusCode {
		case http.StatusTooManyRequests, http.StatusBadGateway, http.StatusServiceUnavailable, http.StatusGatewayTimeout:
			retryable = true
		}
		return "", resp.Header.Get("Retry-After"), retryable, fmt.Errorf("chat upstream returned HTTP %d", resp.StatusCode)
	}
	var decoded chatResponse
	if err := json.NewDecoder(resp.Body).Decode(&decoded); err != nil {
		return "", "", false, fmt.Errorf("decode chat response: %w", err)
	}
	if len(decoded.Choices) == 0 {
		return "", "", false, errors.New("chat completion returned no choices")
	}
	if decoded.Choices[0].FinishReason == "length" {
		return "", "", false, errCutOff
	}
	text, err = messageContent(decoded.Choices[0].Message.Content)
	if err == nil && strings.TrimSpace(text) == "" {
		// The model said nothing, which is neither "NONE" nor an answer.
		return "", "", true, errors.New("chat completion was empty")
	}
	return text, "", false, err
}

func backoffDelay(base time.Duration, attempt int, retryAfter string) time.Duration {
	if seconds, err := strconv.Atoi(strings.TrimSpace(retryAfter)); err == nil && seconds > 0 {
		return min(time.Duration(seconds)*time.Second, maxRetryAfterDelay)
	}
	return min(base<<attempt, maxRetryAfterDelay)
}

func sleep(ctx context.Context, d time.Duration) error {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}

func messageContent(raw json.RawMessage) (string, error) {
	raw = bytes.TrimSpace(raw)
	if len(raw) == 0 || bytes.Equal(raw, []byte("null")) {
		return "", nil
	}
	var text string
	if json.Unmarshal(raw, &text) == nil {
		return text, nil
	}
	var parts []struct {
		Text string `json:"text"`
	}
	if err := json.Unmarshal(raw, &parts); err != nil {
		return "", errors.New("unsupported chat message content shape")
	}
	var texts []string
	for _, p := range parts {
		if p.Text != "" {
			texts = append(texts, p.Text)
		}
	}
	return strings.Join(texts, "\n"), nil
}
