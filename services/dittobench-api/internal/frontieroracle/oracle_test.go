package frontieroracle

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/rand/v2"
	"net/http"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// fakeModel answers chat calls. read is a sweep call's reply to its records;
// answer is the answering call's.
type fakeModel struct {
	read   func(records []string, question string) string
	answer func(records []string, question string) string

	mu      sync.Mutex
	reads   []string
	answers []string
}

func reply(status int, content any) *http.Response {
	body, _ := json.Marshal(map[string]any{"choices": []any{map[string]any{"message": map[string]any{"content": content}}}})
	return &http.Response{StatusCode: status, Header: http.Header{}, Body: io.NopCloser(strings.NewReader(string(body)))}
}

func (m *fakeModel) chat(_ context.Context, _ string, body []byte) (*http.Response, error) {
	var req chatRequest
	if err := json.Unmarshal(body, &req); err != nil {
		return nil, err
	}
	_, rest, _ := strings.Cut(req.Messages[1].Content, "\n")
	cut := strings.LastIndex(rest, "\n\nQuestion:\n")
	memory, question := rest[:cut], rest[cut+len("\n\nQuestion:\n"):]
	records := strings.Split(memory, recordSeparator)
	m.mu.Lock()
	defer m.mu.Unlock()
	if req.Messages[0].Content == sweepSystemPrompt {
		m.reads = append(m.reads, memory)
		return reply(http.StatusOK, m.read(records, question)), nil
	}
	m.answers = append(m.answers, memory)
	return reply(http.StatusOK, m.answer(records, question)), nil
}

func (m *fakeModel) oracle(maxChars int) *Oracle {
	return New(Config{Model: "m", Chat: m.chat, MaxContextChars: maxChars, RetryBaseDelay: time.Millisecond})
}

// copying returns a read that copies out every record holding a marker.
func copying(markers ...string) func([]string, string) string {
	return func(records []string, _ string) string {
		var out []string
		for _, r := range records {
			if slices.ContainsFunc(markers, func(m string) bool { return strings.Contains(r, m) }) {
				out = append(out, r)
			}
		}
		if len(out) == 0 {
			return "NONE"
		}
		return strings.Join(out, recordSeparator)
	}
}

func echo(records []string, _ string) string { return strings.Join(records, recordSeparator) }

func seed(t *testing.T, o *Oracle, user string, pairs []protocol.MemoryPair) {
	t.Helper()
	if err := o.Seed(t.Context(), protocol.SeedRequest{UserID: user, Pairs: pairs}); err != nil {
		t.Fatal(err)
	}
}

// haystack is a 400-note memory with a gold note that shares the question's
// terms and a decoy paraphrase that shares none: a question-ranked window
// would never show the model the decoy.
func haystack() []protocol.MemoryPair {
	pairs := make([]protocol.MemoryPair, 400)
	for i := range pairs {
		prompt := fmt.Sprintf("Routine log entry %03d about standard office supplies.", i)
		switch i {
		case 37:
			prompt = "GOLD: the Zeltron quarterly retainer is $5,750."
		case 311:
			prompt = "DECOY: heads-up, that consulting fee got bumped again, now sixty-one hundred bucks."
		}
		pairs[i] = protocol.MemoryPair{
			PairID:    fmt.Sprintf("p-%03d", i),
			Timestamp: time.Date(2026, 1, 1, i, 0, 0, 0, time.UTC).Format(time.RFC3339),
			Prompt:    prompt,
			Response:  "Recorded.",
		}
	}
	return pairs
}

func TestOverBudgetMemoryIsSweptWhole(t *testing.T) {
	m := &fakeModel{read: copying("GOLD:", "DECOY:"), answer: echo}
	o := m.oracle(4_000)
	pairs := haystack()
	seed(t, o, "u", pairs)
	seed(t, o, "someone-else", []protocol.MemoryPair{{PairID: "x", Prompt: "GOLD: not this user's"}})
	got, err := o.Answer(t.Context(), "c", "u", "What is the current Zeltron quarterly retainer?")
	if err != nil {
		t.Fatal(err)
	}
	if len(m.reads) < 2 || len(m.answers) != 1 {
		t.Fatalf("reads=%d answers=%d", len(m.reads), len(m.answers))
	}
	all := strings.Join(m.reads, "\n")
	for _, p := range pairs {
		if n := strings.Count(all, "User: "+p.Prompt+"\n"); n != 1 {
			t.Fatalf("note %s was read %d times, want once", p.PairID, n)
		}
	}
	for _, chunk := range m.reads {
		if len(chunk) > 4_000 {
			t.Fatalf("a chunk of %d chars exceeds the budget", len(chunk))
		}
	}
	gold, decoy := strings.Index(got, "GOLD: the Zeltron"), strings.Index(got, "DECOY:")
	if gold < 0 || decoy < gold || strings.Contains(got, "not this user's") {
		t.Fatalf("the answering call saw %q", got)
	}
}

func TestFittingMemoryIsAnsweredInOneCall(t *testing.T) {
	m := &fakeModel{answer: echo}
	o := m.oracle(0)
	pairs := haystack()[300:320]
	slices.Reverse(pairs) // memory is chronological whatever the seeding order
	seed(t, o, "u", pairs)
	seed(t, o, "u", []protocol.MemoryPair{{PairID: "p-300", Timestamp: pairs[19].Timestamp, Prompt: "Replaced."}})
	got, err := o.Answer(t.Context(), "c", "u", "fee?")
	if err != nil {
		t.Fatal(err)
	}
	if len(m.reads) != 0 || len(m.answers) != 1 || !strings.Contains(got, "User: Replaced.") ||
		strings.Contains(got, "entry 300") || strings.Index(got, "entry 301") > strings.Index(got, "entry 319") {
		t.Fatalf("reads=%d answer=%q", len(m.reads), got)
	}
}

// Failing to read the whole memory must never look like a wrong answer.
func TestAPartialViewIsAnErrorNotAnAnswer(t *testing.T) {
	never := &fakeModel{read: echo, answer: echo}
	o := never.oracle(4_000)
	seed(t, o, "u", haystack())
	if _, err := o.Answer(t.Context(), "c", "u", "q"); err == nil || !strings.Contains(err.Error(), "did not shrink") {
		t.Fatalf("error = %v, want a sweep that never fits to fail", err)
	}
	calls := 0
	broken := &fakeModel{read: copying("GOLD:"), answer: echo}
	var mu sync.Mutex
	o = New(Config{MaxContextChars: 4_000, RetryBaseDelay: time.Millisecond, Chat: func(ctx context.Context, id string, body []byte) (*http.Response, error) {
		mu.Lock()
		calls++
		fail := calls == 2
		mu.Unlock()
		if fail {
			return reply(http.StatusBadRequest, ""), nil
		}
		return broken.chat(ctx, id, body)
	}})
	seed(t, o, "u", haystack())
	if _, err := o.Answer(t.Context(), "c", "u", "q"); err == nil || !strings.Contains(err.Error(), "HTTP 400") {
		t.Fatalf("error = %v, want the unread chunk", err)
	}
	if len(never.answers)+len(broken.answers) != 0 {
		t.Fatal("the oracle answered from a partial view of the memory")
	}
}

func TestTransientRefusalsAreRetried(t *testing.T) {
	statuses := []int{http.StatusTooManyRequests, http.StatusBadGateway, http.StatusOK}
	calls := 0
	o := New(Config{RetryBaseDelay: time.Millisecond, Chat: func(context.Context, string, []byte) (*http.Response, error) {
		calls++
		return reply(statuses[calls-1], []map[string]string{{"type": "text", "text": "Lisbon"}}), nil
	}})
	if got, err := o.Answer(t.Context(), "c", "u", "Where do I live?"); err != nil || got != "Lisbon" || calls != 3 {
		t.Fatalf("got %q, %v after %d calls", got, err, calls)
	}
	o = New(Config{RetryBaseDelay: time.Millisecond, Chat: func(context.Context, string, []byte) (*http.Response, error) {
		return nil, errors.New("down")
	}})
	if _, err := o.Answer(t.Context(), "c", "u", "q"); err == nil {
		t.Fatal("an oracle with no model must fail")
	}
}

// A completion that lost its end, or said nothing, is not a reading of the
// memory and not an answer.
func TestCutOffAndEmptyCompletions(t *testing.T) {
	cut := func(calls int, cutAnswer bool) (string, error) {
		m := &fakeModel{read: copying("GOLD:"), answer: echo}
		var mu sync.Mutex
		n := 0
		o := New(Config{MaxContextChars: 30_000, RetryBaseDelay: time.Millisecond, Chat: func(ctx context.Context, id string, body []byte) (*http.Response, error) {
			mu.Lock()
			defer mu.Unlock()
			resp, err := m.chat(ctx, id, body)
			if n++; n <= calls || cutAnswer && len(m.answers) > 0 {
				raw := `{"choices":[{"finish_reason":"length","message":{"content":"[2026"}}]}`
				resp.Body = io.NopCloser(strings.NewReader(raw))
			}
			return resp, err
		}})
		seed(t, o, "u", haystack())
		return o.Answer(t.Context(), "c", "u", "q")
	}
	// The one cut-off chunk is kept whole, so nothing in it is lost.
	got, err := cut(1, false)
	if err != nil || strings.Count(got, "Routine log entry") < 50 || !strings.Contains(got, "GOLD:") {
		t.Fatalf("a cut-off chunk lost its records: %v, %d chars", err, len(got))
	}
	if _, err := cut(0, true); !errors.Is(err, errCutOff) {
		t.Fatalf("error = %v, want the cut-off answer refused", err)
	}
	empty := New(Config{RetryBaseDelay: time.Millisecond, Chat: func(context.Context, string, []byte) (*http.Response, error) {
		return reply(http.StatusOK, " "), nil
	}})
	if got, err := empty.Answer(t.Context(), "c", "u", "q"); err == nil {
		t.Fatalf("an empty completion counted as the answer %q", got)
	}
}

func TestChunksKeepEveryRecordAndNeverSplitAFittingDay(t *testing.T) {
	days := [][]string{
		{strings.Repeat("a", 30), strings.Repeat("b", 20)},
		{strings.Repeat("c", 30), strings.Repeat("d", 20)},
		{"big: " + strings.Repeat("€", 40), "e"}, // over the budget alone, multibyte
	}
	chunks := chunkDays(days, 64)
	if chunks[0] != strings.Join(days[0], recordSeparator) || chunks[1] != strings.Join(days[1], recordSeparator) {
		t.Fatalf("a day that fits was split: %q", chunks)
	}
	for _, c := range chunks {
		if len(c) > 64 || !utf8.ValidString(c) {
			t.Fatalf("bad chunk %q", c)
		}
	}
	strip := func(s string) string { return strings.ReplaceAll(s, recordSeparator, "") }
	if got, want := strip(strings.Join(chunks, "")), strip(strings.Join(slices.Concat(days...), "")); got != want {
		t.Fatalf("chunks lost memory:\n got %q\nwant %q", got, want)
	}
}

func TestExtractionReplyDropsNoneVariants(t *testing.T) {
	for _, in := range []string{"NONE", "none.", "`NONE`", "None found", "NONE — nothing relevant", "none: no matching records"} {
		if got := extractionReply(in); got != "" {
			t.Errorf("extractionReply(%q) = %q, want empty", in, got)
		}
	}
	for _, in := range []string{
		"[2024-03-02] user: rode 147 km",
		"Nonetheless the user rode",
		"NONE of the earlier rides\n[2024-03-02] user: rode 147 km",
	} {
		if extractionReply(in) == "" {
			t.Errorf("extractionReply(%q) dropped a reply carrying records", in)
		}
	}
}

// --- aggregation ------------------------------------------------------------

var minutes = regexp.MustCompile(`(\d+)(?: more)? minutes`)

func day(record string) string { return strings.TrimPrefix(record, "[")[:len(time.DateOnly)] }

// followUpReader is a model that does what the sweep prompt asks and nothing
// cleverer: it copies the notes naming the topic and the unnamed follow-ups
// after them on the same day, using only what its chunk shows it.
func followUpReader(records []string, question string) string {
	topic := strings.TrimSuffix(strings.TrimPrefix(question, "In total, how many minutes did I log on "), "?")
	var out []string
	open := ""
	for _, r := range records {
		switch {
		case strings.Contains(r, topic):
			open = day(r)
			out = append(out, r)
		case strings.Contains(r, " more minutes") && day(r) == open:
			out = append(out, r)
		case !strings.Contains(r, " more minutes"):
			open = ""
		}
	}
	if len(out) == 0 {
		return "NONE"
	}
	return strings.Join(out, recordSeparator)
}

// A fair question style an ordinary retriever misses: the answer sums several
// notes, and the follow-up notes never repeat the topic ("Needed 35 more
// minutes."). The oracle must put every contributing note in front of the
// model, each follow-up in the same read as the note it continues.
func TestSweepShowsTheModelEveryNoteAnAggregateNeeds(t *testing.T) {
	topics := []string{"tuning the harpsichord", "sorting the seed library", "repairing the kiln", "mapping the footpath"}
	rng := rand.New(rand.NewPCG(7, 11))
	want := map[string]int{}
	var pairs []protocol.MemoryPair
	add := func(at time.Time, text string) {
		pairs = append(pairs, protocol.MemoryPair{
			PairID: fmt.Sprintf("n-%04d", len(pairs)), Timestamp: at.Format(time.RFC3339), Prompt: text,
			Response: "Noted, I will keep that with the rest of the day's entries.",
		})
	}
	start := time.Date(2025, 1, 1, 8, 0, 0, 0, time.UTC)
	for d := 0; len(pairs) < 2_000; d++ {
		at := start.AddDate(0, 0, d)
		for range 5 {
			add(at, fmt.Sprintf("Errand %d: picked up parcel %d and filed the receipt under household.", rng.IntN(900), rng.IntN(9_000)))
			at = at.Add(20 * time.Minute)
		}
		topic := topics[rng.IntN(len(topics))]
		first := 20 + rng.IntN(60)
		add(at, fmt.Sprintf("Spent %d minutes on %s this morning.", first, topic))
		want[topic] += first
		for range 1 + rng.IntN(2) {
			at = at.Add(30 * time.Minute)
			more := 5 + rng.IntN(40)
			add(at, fmt.Sprintf("Needed %d more minutes.", more))
			want[topic] += more
		}
	}

	m := &fakeModel{read: followUpReader, answer: func(records []string, _ string) string {
		sum := 0
		for _, r := range records {
			n, _ := strconv.Atoi(minutes.FindStringSubmatch(r)[1])
			sum += n
		}
		return strconv.Itoa(sum)
	}}
	o := m.oracle(0)
	seed(t, o, "u", pairs)
	for _, topic := range topics {
		got, err := o.Answer(t.Context(), "c", "u", "In total, how many minutes did I log on "+topic+"?")
		if err != nil {
			t.Fatal(err)
		}
		if got != strconv.Itoa(want[topic]) {
			t.Errorf("%s: %s minutes reached the model, want %d", topic, got, want[topic])
		}
	}
	if chunks := len(m.reads) / len(topics); chunks < 2 {
		t.Fatalf("%d notes were read in %d chunk(s); the test must sweep", len(pairs), chunks)
	}
	total := 0
	for _, r := range m.reads {
		total += len(r)
	}
	t.Logf("%d notes, %d chunks per question, about %d prompt tokens per question", len(pairs), len(m.reads)/len(topics), total/len(topics)/4)
}
