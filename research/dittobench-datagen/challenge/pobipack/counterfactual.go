package pobipack

import (
	"fmt"
	"math"
	"math/rand/v2"
	"sort"
	"strings"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Counterfactual daily aggregation argmax (PoBI family 1:
// counterfactual-daily-aggregation-argmax).
//
// Each case tracks one pursuit across 5 candidate dates in a calendar year:
//   - 4 multi-session fill days + 1 solo high-opening decoy day.
//   - Each day starts with a dated opener naming the pursuit and an opening
//     duration, followed by 3–5 anonymous same-day follow-up notes that report
//     additional durations without repeating the pursuit or date.
//   - A counterfactual envelope-invariant numerical scheduler constructs paired
//     (short, long) duration rows for every fill day holding opening duration,
//     session count, timestamp spacing, and min/max extrema constant across the
//     short/long swap, with visible/hidden numeric disjointness (`front[151]`)
//     and a >= 26% winner margin over every losing day.
//
// Council porting fixes applied:
//   1. Unbiased full-year Jan-Dec date sampling (removes Jan-Sep skew).
//   2. Varied natural duration formats (minutes, min/mins, hours + minutes,
//      half/quarter-hour prose) rather than uniform regex-only "N minutes".
//   3. Natural compositional assistant replies instead of stub "Filed." lines.
//   4. Diversified compositional question phrasings beyond one daily_total form.
//   5. Includes runner-up day opener(s) alongside all winning-day pairs in
//      evidence_pair_ids within the 8-pair contract cap.

type cfDay struct {
	start       int
	short, long []int
	date        string
	stamps      []int
	lines       []string // index 0 is opener (already formatted); 1..k have "{dur}" placeholder
}

type cfWeek [5]cfDay

type cfDraw struct {
	*rand.Rand
	front [151]bool
}

func cfSum(xs []int) int {
	v := 0
	for _, x := range xs {
		v += x
	}
	return v
}

func cfNearest(t, parts int) int { return (t*parts + 500) / 1000 }

// divide partitions 10..150 into visible-opener values (`front[x]==true`) and
// anonymous follow-up values (`front[x]==false`), preserving numeric
// disjointness so an opener duration cannot be confused with a follow-up.
func (r *cfDraw) divide() {
	for _, x := range []int{
		18, 19, 20, 22, 25, 31, 32, 34, 36, 39, 41, 43, 45,
		52, 55, 58, 61, 64, 67, 69, 70, 82, 85, 88, 91, 94,
		100, 103, 107, 108, 110, 113, 116, 118, 120,
	} {
		r.front[x] = true
	}
	for _, bounds := range [][2]int{{10, 99}, {100, 150}} {
		for parity := 0; parity < 2; parity++ {
			var choices []int
			need := (bounds[1] - bounds[0] + 1) / 6
			for x := bounds[0] + parity; x <= bounds[1]; x += 2 {
				if r.front[x] {
					need--
				} else if x >= 39 && (x <= 46 || x >= 82) && (x < 111 || x > 117) {
					choices = append(choices, x)
				}
			}
			if need > len(choices) {
				need = len(choices)
			}
			for _, j := range r.Perm(len(choices))[:max(0, need)] {
				r.front[choices[j]] = true
			}
		}
	}
}

func (r cfDraw) opening(lo, hi int) int {
	choice, n := 0, 0
	for x := lo; x <= hi; x++ {
		if x >= 0 && x < len(r.front) && r.front[x] {
			n++
			if r.IntN(n) == 0 {
				choice = x
			}
		}
	}
	return choice
}

func (r cfDraw) fill(a, n, loss, win int) cfDay {
	low, high := max(10, (3*a+9)/10), min(150, 7*a/2)
	step := win - loss
	center := float64(loss-a-step) / float64(n)
	bottom, top := int(math.RoundToEven(center)), int(math.RoundToEven(center+float64(step)))
	if bottom < low || top > high {
		return cfDay{}
	}
	jitter := max(1, (win+25)/50)
	for attempt := 0; attempt < 90; attempt++ {
		l, h := bottom-r.IntN(jitter+1), top+r.IntN(jitter+1)
		if l < low || h > high || r.front[l] || r.front[h] {
			continue
		}
		for trial := 0; trial < 12; trial++ {
			var rows [2][5]int
			var hundreds [2]int
			valid := true
			for side, total := range [2]int{loss, win} {
				row := rows[side][:n]
				row[0], row[n-1] = l, h
				rest := total - a - l - h
				for i := 1; i < n-1; i++ {
					x := rest
					if i < n-2 {
						x = l + r.IntN(2*jitter+1)
					} else if side == 0 && x > l+3*jitter || side == 1 && x < h-3*jitter {
						valid = false
					}
					if x <= l || x >= h || r.front[x] {
						valid = false
						break
					}
					for _, prev := range row[1:i] {
						if prev == x {
							valid = false
						}
					}
					if x >= 100 {
						hundreds[side]++
					}
					row[i] = x
					rest -= x
				}
				if !valid {
					break
				}
			}
			if valid && (hundreds[0] == hundreds[1] || r.IntN(5) == 0) {
				shortCopy := append([]int(nil), rows[0][:n]...)
				longCopy := append([]int(nil), rows[1][:n]...)
				return cfDay{start: a, short: shortCopy, long: longCopy}
			}
		}
	}
	return cfDay{}
}

func (r cfDraw) raise(a, loss, t int) cfDay {
	low, high := max(10, (3*a+9)/10), min(150, 7*a/2)
	delta := t - loss
	amount := loss - a
	// Keep min (l) and max (h) invariant across short = [l, mShort, h] and
	// long = [l, mLong, h] where mLong = mShort + delta and l < mShort < mLong < h.
	// Algebra: l + mShort + h = amount, mShort + delta < h  =>  2*mShort < amount - delta - l.
	maxL := (amount - delta - 3) / 3
	if maxL < low {
		return cfDay{}
	}
	for try := 0; try < 120; try++ {
		l := between(r.Rand, low, maxL)
		if r.front[l] {
			continue
		}
		loM := max(l+1, amount-high-l)
		hiM := (amount - delta - l - 1) / 2
		if hiM < loM {
			continue
		}
		mShort := between(r.Rand, loM, hiM)
		mLong := mShort + delta
		h := amount - l - mShort
		if h <= mLong || h > high || r.front[mShort] || r.front[mLong] || r.front[h] {
			continue
		}
		return cfDay{start: a, short: []int{l, mShort, h}, long: []int{l, mLong, h}}
	}
	return cfDay{}
}

// arrange builds one 5-day pursuit schedule with paired short/long counterfactual
// rows on days 0..3 and a solo high-opening decoy on day 4.
func (r cfDraw) arrange(high, compact, extra bool) (cfWeek, bool) {
	lo, hi := 155, 188
	if high {
		lo, hi = 285, 323
	}
	for try := 0; try < 20000; try++ {
		t := between(r.Rand, lo, hi)
		b := 74 * t / 100
		s := r.opening(max(15, cfNearest(t, 89)), cfNearest(t, 103))
		n := 5
		if compact {
			s = r.opening(cfNearest(t, 108), cfNearest(t, 121))
			n = 4
		}
		if s == 0 {
			continue
		}
		a := r.opening(cfNearest(t, 205), cfNearest(t, 245))
		loss := b - 1
		if !compact {
			loss = b - between(r.Rand, 1, max(1, t/48))
		}
		if a == 0 || a >= 120 || !r.front[a] {
			continue
		}
		solo := r.opening(a+1, min(120, cfNearest(t, 680)-1))
		if solo == 0 {
			continue
		}
		var q cfWeek
		q[4].start = solo
		q[0] = r.raise(a, loss, t)
		if q[0].start == 0 {
			continue
		}
		for i := 1; i < 4; i++ {
			for j := 0; j < 48; j++ {
				count, opening, goal := n, s, b
				if i > 1 {
					count = 4
					if i == 3 && extra {
						count++
					}
					opening = r.opening(cfNearest(t, 120), cfNearest(t, 205)-1)
					if opening == 0 || opening == s || opening == q[2].start {
						continue
					}
					goal = between(r.Rand, cfNearest(t, 680), b-1)
					if goal == loss || (i == 3 && goal == q[2].start+cfSum(q[2].short)) {
						continue
					}
				}
				first := t + ((goal - t) & 1)
				capWin := min(330, t+t/40)
				if first > capWin {
					continue
				}
				q[i] = r.fill(opening, count, goal, first+2*r.IntN(1+(capWin-first)/2))
				if q[i].start > 0 {
					break
				}
			}
			if q[i].start == 0 {
				break
			}
		}
		if q[3].start == 0 {
			continue
		}
		for i := range q[:4] {
			d := &q[i]
			r.Shuffle(len(d.short), func(j, k int) {
				d.short[j], d.short[k] = d.short[k], d.short[j]
				d.long[j], d.long[k] = d.long[k], d.long[j]
			})
		}
		r.Shuffle(4, func(i, j int) { q[i], q[j] = q[j], q[i] })
		return q, true
	}
	return cfWeek{}, false
}

// formatDuration renders minutes in varied, natural everyday formats (not just
// regex-uniform "N minutes") so regex scrapers cannot rely on `\d+ minutes`.
func formatDuration(r *rand.Rand, mins int) string {
	var forms []string
	forms = append(forms,
		fmt.Sprintf("%d minutes", mins),
		fmt.Sprintf("%d mins", mins),
		fmt.Sprintf("%d min", mins),
	)
	if mins == 15 {
		forms = append(forms, "a quarter of an hour", "fifteen minutes")
	} else if mins == 30 {
		forms = append(forms, "half an hour", "thirty minutes")
	} else if mins == 45 {
		forms = append(forms, "three quarters of an hour", "forty-five minutes")
	} else if mins == 60 {
		forms = append(forms, "an hour", "a full hour", "1 hour")
	} else if mins == 90 {
		forms = append(forms, "an hour and a half", "1 hr 30 min", "1h 30m")
	} else if mins == 120 {
		forms = append(forms, "two hours", "2 full hours")
	} else if mins > 60 {
		h, m := mins/60, mins%60
		if m == 0 {
			forms = append(forms, fmt.Sprintf("%d hours", h))
		} else {
			hourWord := "1 hour"
			if h == 1 {
				forms = append(forms, fmt.Sprintf("an hour and %d minutes", m))
			} else {
				hourWord = fmt.Sprintf("%d hours", h)
			}
			forms = append(forms,
				fmt.Sprintf("%s and %d minutes", hourWord, m),
				fmt.Sprintf("%dh %dm", h, m),
				fmt.Sprintf("%d hr %d min", h, m),
			)
		}
	} else if mins < 60 && mins%5 == 0 {
		if w, ok := cfSpokenTens[mins]; ok {
			forms = append(forms, w+" minutes")
		}
	}
	return pick(r, forms)
}

var cfSpokenTens = map[int]string{
	10: "ten", 20: "twenty", 25: "twenty-five", 35: "thirty-five",
	40: "forty", 50: "fifty", 55: "fifty-five",
}

func cfStamp(date string, minute int) string {
	return fmt.Sprintf("%sT%02d:%02d:00Z", date, minute/60, minute%60)
}

// buildCounterfactualChunk builds n counterfactual daily-aggregation cases for
// one user slice. Total pairs are kept <= pairBudget (typically ~20*n + margin).
func buildCounterfactualChunk(seed, userID string, n, pairBudget int) ([]rawPair, []rawCase, error) {
	if n <= 0 {
		return nil, nil, nil
	}
	if n > len(cfPursuits) {
		return nil, nil, fmt.Errorf("counterfactual: requested %d cases for one user, max %d", n, len(cfPursuits))
	}
	r := cfDraw{Rand: stream(seed, "counterfactual", userID)}
	bands := make([]bool, n)
	for i := range bands {
		bands[i] = r.IntN(2) == 0
	}
	extras := r.Perm(n)
	allowance := min(n, max(0, 300-16*n))
	if n == 18 {
		allowance = 9
	} else if n == 17 {
		allowance = 15
	}

	var pages []cfWeek
	for attempt := 0; attempt < 24; attempt++ {
		r.front = [151]bool{}
		r.divide()
		pages = pages[:0]
		compact := n >= 19
		if compact {
			ready := true
			for j := 0; j < 8; j++ {
				if _, ok := r.arrange(j%2 == 0, true, false); !ok {
					ready = false
					break
				}
			}
			if !ready {
				continue
			}
		}
		for i, band := range bands {
			q, ok := r.arrange(band, compact, extras[i] < allowance && r.IntN(100) < 65)
			if !ok {
				break
			}
			pages = append(pages, q)
		}
		if len(pages) == n {
			break
		}
	}
	if len(pages) != n {
		return nil, nil, fmt.Errorf("counterfactual: failed to arrange %d pursuit calendars", n)
	}

	// Unbiased full-year Jan-Dec date selection (council fix #1: removes Jan-Sep skew).
	// Each pursuit uses 5 distinct dates; across a user all 5*n dates are distinct.
	jan := time.Date(2025, 1, 1, 0, 0, 0, 0, time.UTC)
	allDays := r.Perm(365)
	if 5*n > len(allDays) {
		return nil, nil, fmt.Errorf("counterfactual: need %d distinct dates, year has 365", 5*n)
	}
	topics := r.Perm(len(cfPursuits))
	names := make([]string, n)

	type cfEntry struct {
		ts        string
		prompt    string
		response  string
		pursuit   int
		dayIdx    int
		isOpener  bool
		isWinning bool
	}
	var entries []cfEntry
	choiceRNG := stream(seed, "counterfactual-choice", userID)
	winners := make([]int, n)

	for i := range pages {
		words := strings.Split(cfPursuits[topics[i]], "|")
		names[i] = words[0]
		details := r.Perm(6)
		for _, j := range r.Perm(len(words) - 7) {
			details = append(details, j+6)
		}
		lead := r.Perm(len(cfOpeners))
		forms := r.Perm(len(cfReturns))
		at, detailAt := 0, 6
		winner := choiceRNG.IntN(4)
		winners[i] = winner

		for j := range pages[i] {
			d := &pages[i][j]
			dt := jan.AddDate(0, 0, allDays[5*i+j])
			d.date = dt.Format(time.DateOnly)
			minute := 420 + r.IntN(75) + d.start
			d.stamps = []int{minute}
			durText := formatDuration(r.Rand, d.start)
			openerLine := dt.Format("Monday, 2006-01-02 — ") +
				spin(r.Rand, cfOpeners[lead[j]], map[string]string{"p": words[0], "d": durText}) +
				" " + words[1+details[j]]
			entries = append(entries, cfEntry{
				ts:        cfStamp(d.date, minute),
				prompt:    openerLine,
				response:  spinPick(r.Rand, cfReplies, nil),
				pursuit:   i,
				dayIdx:    j,
				isOpener:  true,
				isWinning: j == winner,
			})

			// Hold timestamp spacing invariant across the short/long counterfactual swap.
			room := 0
			for k, x := range d.short {
				room = max(room, x, d.long[k])
			}
			row := d.short
			if j == winner {
				row = d.long
			}
			for k := range d.short {
				minute += room + r.IntN(23) + 3
				d.stamps = append(d.stamps, minute)
				detail := ""
				if strings.Contains(cfReturns[forms[at]], "@") {
					if detailAt == len(details) {
						for x := at + 1; x < len(forms); x++ {
							if !strings.Contains(cfReturns[forms[x]], "@") {
								forms[x], forms[at] = forms[at], forms[x]
								break
							}
						}
					} else {
						detail = words[1+details[detailAt]]
						detailAt++
					}
				}
				fDur := formatDuration(r.Rand, row[k])
				line := strings.ReplaceAll(cfReturns[forms[at]], "@", detail)
				line = strings.ReplaceAll(line, "{d}", fDur)
				line = strings.TrimSpace(strings.ReplaceAll(line, "  ", " "))
				entries = append(entries, cfEntry{
					ts:        cfStamp(d.date, minute),
					prompt:    line,
					response:  spinPick(r.Rand, cfReplies, nil),
					pursuit:   i,
					dayIdx:    j,
					isOpener:  false,
					isWinning: j == winner,
				})
				at++
			}
		}
	}

	// Add neutral everyday margin notes within pairBudget so the diary feels
	// natural without exploding pair counts in mixed packs.
	marginTarget := min(max(0, pairBudget-len(entries)), max(12, 3*n))
	marginDates := r.Perm(365)
	marginIdx := r.Perm(len(cfMargins))
	for i := 0; i < marginTarget && i < len(marginIdx); i++ {
		dt := jan.AddDate(0, 0, marginDates[(5*n+i)%365])
		minute := 7*60 + r.IntN(50)
		if i+5*n >= 365 {
			minute += 15 * 60
		}
		entries = append(entries, cfEntry{
			ts:       cfStamp(dt.Format(time.DateOnly), minute),
			prompt:   dt.Format("Monday, January ") + cfOrdinals[dt.Day()-1] + ", 2025 — " + cfMargins[marginIdx[i]],
			response: spinPick(r.Rand, cfMarginReplies, nil),
			pursuit:  -1,
		})
	}

	sort.SliceStable(entries, func(i, j int) bool { return entries[i].ts < entries[j].ts })

	rawPairs := make([]rawPair, len(entries))
	winProof := make([][]int, n)
	runnerOpeners := make([][]int, n)
	for idx, e := range entries {
		rawPairs[idx] = rawPair{
			timestamp: e.ts,
			prompt:    e.prompt,
			response:  e.response,
			isStory:   e.pursuit >= 0,
		}
		if e.pursuit >= 0 {
			if e.isWinning {
				winProof[e.pursuit] = append(winProof[e.pursuit], idx)
			} else if e.isOpener {
				runnerOpeners[e.pursuit] = append(runnerOpeners[e.pursuit], idx)
			}
		}
	}

	cases := make([]rawCase, 0, n)
	for i, q := range pages {
		winner := winners[i]
		winDate := q[winner].date
		var distractors []string
		for j, d := range q {
			if j != winner {
				distractors = append(distractors, d.date)
			}
		}
		// Cite all winning-day pairs plus up to (MaxEvidencePairs - len(win))
		// non-winning day openers (council fix #5) so evidence stays <= 8.
		ev := append([]int(nil), winProof[i]...)
		for _, opIdx := range runnerOpeners[i] {
			if len(ev) >= challenge.MaxEvidencePairs {
				break
			}
			ev = append(ev, opIdx)
		}
		sort.Ints(ev)

		qText := spinPick(r.Rand, cfQuestionForms, map[string]string{"p": names[i]})
		cases = append(cases, rawCase{
			questionType: "pobi-daily-argmax",
			question:     qText,
			expected:     winDate,
			answerKind:   protocol.AnswerDate,
			distractors:  distractors,
			evidenceIdx:  ev,
		})
	}
	return rawPairs, cases, nil
}

// CounterfactualCheckMargin computes the minimum winner margin and verifies
// session-count and min/max extrema invariance across ALL paired counterfactual
// days (including 3-session raised days) for both low and high duration bands.
func CounterfactualCheckMargin(seed string) (minMargin float64, envelopeMatch bool) {
	r := cfDraw{Rand: stream(seed, "cf-margin-check")}
	r.divide()
	envelopeMatch = true
	minMargin = 10.0
	for _, high := range []bool{false, true} {
		w, ok := r.arrange(high, false, false)
		if !ok {
			return 0, false
		}
		for win := 0; win < 4; win++ {
			winTot := w[win].start + cfSum(w[win].long)
			for other := 0; other < 5; other++ {
				if other == win {
					continue
				}
				lossTot := w[other].start + cfSum(w[other].short)
				margin := float64(winTot-lossTot) / float64(lossTot)
				if margin < minMargin {
					minMargin = margin
				}
			}
			// Verify session count and min/max extrema invariance on EVERY paired day (including 3-session raised rows).
			if len(w[win].short) != len(w[win].long) || len(w[win].short) == 0 {
				envelopeMatch = false
				continue
			}
			sMin, sMax := w[win].short[0], w[win].short[0]
			lMin, lMax := w[win].long[0], w[win].long[0]
			for _, x := range w[win].short[1:] {
				sMin, sMax = min(sMin, x), max(sMax, x)
			}
			for _, x := range w[win].long[1:] {
				lMin, lMax = min(lMin, x), max(lMax, x)
			}
			if sMin != lMin || sMax != lMax {
				envelopeMatch = false
			}
		}
	}
	return minMargin, envelopeMatch
}

var cfQuestionForms = []string{
	"[Adding up|Totalling|Combining] all my [2025 sessions|daily stints in 2025|entries per day in 2025], on which date did I spend the most time on {p}? Answer as YYYY-MM-DD.",
	"[Going by|Looking at|Using] the full-day totals in my 2025 log, which day had the [highest|longest|biggest] combined time on {p}? (YYYY-MM-DD)",
	"If you [sum|add together|count] every 2025 session per calendar day, on which day did {p} get the most total time? Give YYYY-MM-DD.",
	"Across my 2025 diary, which calendar date logged the [most total time|longest daily total|greatest combined duration] for {p}? Reply with YYYY-MM-DD.",
	"Taking each day in 2025 as a whole, on which date did I put the most combined time into {p}? (YYYY-MM-DD)",
}

var cfOpeners = []string{
	"I [spent|put in|logged] {d} on {p}.",
	"My [timer|watch] for {p} [read|came to|showed] {d}.",
	"I [made room for|got in|managed] {d} of {p}.",
	"I set aside some time for {p} and [used|did|clocked] {d}.",
	"I [marked down|noted|recorded] {d} for {p}.",
	"My [opening stint|first stretch|first session] of {p} [lasted|ran to|came to] {d}.",
	"I started with {p} and [spent|put] {d} on it.",
	"Got going on {p} for {d} [this morning|early on|to start the day].",
	"Put down {d} of {p} [before anything else|at the start|first thing].",
	"Did an initial {d} on {p} [before a break|to warm up|straight away].",
	"Clocked {d} on {p} [on the first round|right off the bat|at the start].",
	"Worked on {p} for {d} [in my first spell|to begin with|first up].",
}

var cfReturns = []string{
	"@ That [stretch|spell|bit] took {d}.",
	"I put in another {d}. @",
	"@ I clocked {d} more.",
	"Back to it for {d}. @",
	"I did {d} more [by my watch|on the timer|before stopping].",
	"@ I put {d} into that [part|bit|round].",
	"I kept going for {d}. @",
	"@ My next [stretch|round|go] lasted {d}.",
	"Another {d} on top of that.",
	"@ That was another {d}.",
	"I fitted in {d} extra. @",
	"@ I stayed on for {d}.",
	"My next stint ran to {d}. @",
	"I carried on for {d} more.",
	"@ I made a note of another {d}.",
	"I tried again for {d}. @",
	"@ I gave it another {d}.",
	"Back for another go, {d}.",
	"I timed a further {d}. @",
	"@ My watch showed {d} for that stretch.",
	"I carried on where I left off for {d}. @",
	"@ That came to {d} more.",
	"I squeezed in {d} more.",
	"I used another {d}. @",
	"@ Put down {d} for that.",
	"My timer went back on for {d}. @",
	"@ I got another {d} in.",
	"I stayed with it for {d}.",
	"I took another run at it for {d}. @",
	"@ That bit alone took {d}.",
	"A further {d} by my reckoning. @",
	"@ I marked another {d} in my tally.",
	"I went on for {d} more.",
	"I put another {d} into it. @",
	"@ I kept at it for {d}.",
	"Next round took {d}. @",
	"@ I used {d} more on that.",
	"I went on for a further {d}.",
	"@ I logged {d} for this stretch.",
	"I got back into it for {d}. @",
	"Another spell of {d}. @",
	"@ I counted {d} more here.",
	"The next bit ran for {d}.",
	"I gave myself {d} more and used it all. @",
	"@ That took a further {d}.",
	"I went back for {d} more. @",
	"@ I used {d} for that part.",
	"I marked off another {d}.",
	"I had another go for {d}. @",
	"@ This bit accounted for {d}.",
}

var cfReplies = []string{
	"[Got it|Noted|Logged], I've [added that to your log|recorded that session|kept a note of that].",
	"[Sounds like steady progress|Nice stretch of practice|Good session]. [I've jotted that down|Noted for your diary|All saved].",
	"[Recorded|Saved|Down in the log] — [let me know if you add more later|keep me posted on the next session|happy to keep tally].",
	"[Nice work|Solid effort|Good going]. [I've got that entry noted|That's in your notes now|Tracked].",
	"[All noted|Duly logged|Understood], [I'll keep that in your 2025 diary|that's recorded alongside the rest|saved for you].",
}

var cfMarginReplies = []string{
	"[Sounds like a pleasant errand|Nice little outing|Glad you got out for a bit]. [Noted in your diary|I'll remember that|Jotted down].",
	"[Got it|Noted|Fair enough] — [sounds like a quiet moment|those small details are nice to keep|saved to your notes].",
	"[All noted|Recorded|Thanks for sharing], [let me know if anything else comes up today|happy to keep track of the day|in your log].",
}

var cfOrdinals = strings.Split(
	"first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth twenty-first twenty-second twenty-third twenty-fourth twenty-fifth twenty-sixth twenty-seventh twenty-eighth twenty-ninth thirtieth thirty-first",
	" ",
)

var cfPursuits = strings.Split(`piano practice|I played all the repeats.|The stool felt low.|I used a metronome for the runs.|I tried bringing out the inner voice.|My thumb caught an adjacent key.|I played some scales in contrary motion.|I read through a duet part.|I played the tune in a different key.|I tried a lighter touch on the chords.|I missed the leap in the bass.|I tried the slow movement without pedal.|I worked on keeping my wrists loose.|I tested a new fingering for the trill.|The left hand kept jumping ahead.|I marked where to change fingers.
guitar practice|I kept muting the top string by mistake.|The strap needed shortening.|I tried a gentler strum.|I checked the tuning against a fork.|I picked out a tune by ear.|My pick slipped into the sound hole.|I played the verse with a different rhythm.|I tried picking closer to the bridge.|I tried sliding into the high notes.|I moved the capo up a fret.|I used my little finger for the stretch.|I worked on the bass line.|I tried some open chords.|I practised changes without looking down.|I slowed down the chord changes.
choir rehearsal|I stood nearer the altos.|We worked on crisp consonants.|We tried humming the harmony.|I tried to match the pitch beside me.|I could hear the bass part clearly.|We rehearsed the entrance after the rest.|We worked on the opening vowel.|We tried the ending unaccompanied.|We faced inwards for a change.|I watched for the cutoff.|I marked my breaths in pencil.|I lost my place at the page turn.|We sang a round to warm up.|We sang the refrain softly.|I sang from memory for a bit.
drum practice|I kept the sticks low.|The snare buzzed on the offbeat.|I worked on a quiet roll.|I played along to a recording.|I kept the kick steady under the fills.|I played with brushes.|I worked on my grip.|I tightened the stand.|I tried a slower shuffle.|I tried accents in different places.|I counted the rests aloud.|I practised a change of tempo.|My foot slipped off the pedal.|I moved the cymbal closer.|I swapped my lead hand.
flute practice|I tried the jump up an octave.|I listened for air in the tone.|I tried a smoother slur.|I worked on a clean attack.|I tried a softer entrance.|I tried a different angle at my lip.|I played through the dance tune.|I worked through a page of studies.|I used a mirror to check my posture.|I played scales from memory.|My little finger kept drifting.|I found a better place to breathe.|I played long notes in the low register.|I checked the high notes against a tuner.|I practised short tongued notes.
songwriting|I crossed out a forced rhyme.|I tried a faster pulse.|I scribbled a title in the margin.|I dropped the key a little.|I made a rough demo.|I rewrote the bridge.|I tried singing the melody backwards.|I kept coming back to the hook.|I tried a shorter verse.|I sang into my recorder.|I hummed a few endings.|I tried a different opening chord.|I cut a line from the chorus.|I changed the stress on a word.|I tested the words out loud.
life drawing|I shaded the folds in the sleeve.|I changed seats for a clearer view.|My first outline was too dark.|I softened a shadow with my thumb.|I worked from the centre out.|I measured the tilt of the shoulders.|I checked the height of the knees.|I rubbed out a heavy contour.|I tried the pose on a larger sheet.|I tried a loose gesture sketch.|I used the side of the charcoal.|I studied the weight on the back foot.|I paid more attention to the hands.|I drew the spaces around the arms.|I drew without lifting the pencil.
watercolour painting|I kept the sky pale.|I tried glazing over a dry patch.|I tried a cooler blue.|I reserved a strip of white.|I deepened the shadows.|I used a sponge for texture.|I wet the sheet before the wash.|The edge dried too sharply.|I blotted a puddle at the corner.|I tilted the board to move the colour.|I tested a mix on a scrap.|I worked around the roof line.|I tried dry brush on the trees.|I lifted pigment with a damp brush.|I switched to a wider flat brush.
linocut printing|I rolled out a thinner film of ink.|I changed the pressure on the roller.|I cleared crumbs from the grooves.|I pulled a proof on newsprint.|I rubbed the back with a spoon.|I cut away a stray ridge.|I tried a darker ink.|I worked round a tight curve.|I tried a finer gouge.|I trimmed the border of the block.|I checked the image in a mirror.|I left more space between the cuts.|I tried a smoother sheet.|I marked the corners for registration.|I made a test impression by hand.
wheel throwing|I squeezed a bubble out of the clay.|I cut a trial pot in half.|I made a shallow bowl.|I tried collaring the neck.|I wired a pot off the bat.|I worked on centring a fresh lump.|I slowed the wheel down.|I used a rib to shape the belly.|I wedged a soft batch.|I thinned the lip with a sponge.|I kept my elbows tucked in.|I worked on keeping the rim level.|I checked the thickness at the foot.|I tried a wider opening.|I pulled up the wall with wet fingers.
basket weaving|I worked round the base.|I tried a tighter weave.|I levelled a row with the beater.|I checked the spacing of the stakes.|I picked out rods of similar thickness.|I used an awl to open a gap.|I trimmed a split rod.|I tucked a loose end inside.|I bent the uprights over my knee.|I twisted a pair of thin strands.|I shaped the sides over a mould.|I marked the handle position.|I tried a braided edge on a sample.|I soaked a bundle of willow.|I kept the willow damp with a cloth.
hand quilting|I picked lint off the batting.|I checked the backing for tucks.|I tried smaller stitches.|I worked along a diagonal seam.|I followed the outline of a leaf.|I unpicked a crooked stretch.|I switched to a darker thread.|I used a thimble on my middle finger.|I traced a curve in chalk.|I basted a section near the edge.|I moved the hoop along.|I tried rocking the needle.|I changed to a shorter needle.|I buried the knots between layers.|I pinned the layers flat.
wood carving|I tried a shallower cut.|I honed the blade on a strop.|I roughed out a handle.|I scraped down a ridge.|I turned the blank over.|I practised on a soft offcut.|I pared away a splinter.|I took thin shavings off the end.|I checked the profile against a sketch.|I worked a hollow with a bent gouge.|I rounded a sharp edge.|I followed the grain round a knot.|I used a small knife for the corners.|I pencilled in the centre line.|I moved the clamp to the other side.
dressmaking|I checked the fit at the waist.|I traced a dart onto the lining.|I checked the grain against the selvage.|I tried a sample buttonhole.|I eased the fabric round a curve.|I pinned the hem in front of a mirror.|I tacked a pleat in place.|I tried a narrower foot.|I marked notches in chalk.|I wound a spare bobbin.|I tested the stitch length on a scrap.|I adjusted the tension on the bobbin.|I clipped the seam allowance.|I matched the stripes across a seam.|I pressed a seam flat.
bookbinding|I worked a crease into the hinge.|I pierced holes through a guide.|I measured the width of the spine.|I cut a strip of mull.|I folded the sections with a bone folder.|I tapped the pages square.|I brushed paste over the board.|I rubbed wax into the thread.|I put a sample under weights.|I practised turning in the edges.|I checked the tension of the sewing.|I tested the cloth round a corner.|I tried a different sewing pattern.|I trimmed the end sheets.|I lined up the grain of the sheets.
glass beadwork|I tried a finer wire.|I laid out a graduated strand.|I sorted the colours on a felt mat.|I checked the length against my wrist.|I untangled a knot in the cord.|I tightened the loop at the end.|I tried a spiral pattern.|I chose a longer needle.|I made a sample in green.|I worked back through a loose section.|I tested the clasp.|I threaded a crimp tube.|I spaced the silver beads further apart.|I counted the beads in a row.|I threaded a cluster of clear beads.
table tennis|I worked on returning sidespin.|I practised a low serve.|I worked on my backhand drive.|I played a practice match.|I loosened my grip between points.|I tried to read the spin.|I changed the angle of the bat.|I played a run of short rallies.|I kept the return close to the net.|I tried a quicker recovery step.|I kept my knees bent.|I aimed for the far corner.|I practised blocking hard shots.|I moved closer to the table.|I tried serving down the line.
badminton|I shortened my backswing.|I worked on my lunge.|I kept the racket head up.|I tried a flick serve.|I aimed my smashes across court.|I practised a backhand clear.|I played a singles game.|I played doubles for a stretch.|I watched the shuttle all the way down.|I tried a split step before the return.|I worked on clearing to the back line.|I served from closer to the line.|I practised net shots.|I tried some drop shots.|I moved back to the centre after each shot.
archery|I grouped my arrows on the left.|I practised a smooth release.|I worked on the follow through.|I checked the brace height.|I kept my shoulders down.|I used a smaller target face.|I practised coming down from full draw.|I adjusted the sight a little.|I checked my elbow position.|I drew to the same point on my jaw.|I moved my feet a little wider.|I tried a looser bow hand.|I tested a different finger tab.|I shot at a blank boss.|I shot a round at short range.
bouldering|I tried a different foothold.|I worked on a tricky traverse.|I tried the overhang again.|I shifted my hips before reaching.|I worked out a sequence on the slab.|I tried a flag with my free leg.|I tried a heel hook.|I climbed down instead of jumping.|I repeated an easy route.|I stretched for a high pocket.|I brushed chalk off a sloper.|I practised moving quietly.|I watched where my toes landed.|I stayed close to the wall.|I tried matching hands on a hold.
canoeing|I steered between the buoys.|I tried a wide sweep.|I practised stopping quickly.|I worked against a light current.|I worked on rotating my shoulders.|I tried a slower cadence.|I kept the blade close to the hull.|I adjusted the trim with my bag.|I tried keeping the bow straight.|I practised turning in a small space.|I worked on my steering stroke.|I paddled along the sheltered bank.|I paddled past the landing stage.|I tried a draw stroke.|I switched sides for a stretch.
roller skating|I tried crossing over on a bend.|I went round the cones.|I tried a staggered stance.|I worked on a long glide.|I practised stepping sideways.|I tightened my laces round the ankles.|I kept my weight forward.|I changed direction at the far end.|I practised stopping on the flat.|I worked on balancing over each foot.|I worked on pushing out to the side.|I skated backwards along the rail.|I skated a few easy laps.|I tried linking turns.|I tried a slower turn.
salsa dancing|I tried a new combination.|I worked on stepping on the beat.|I practised a cross body lead.|I tried a quicker song.|I tried spotting a mark on the wall.|I worked on changing direction.|I worked on shifting my weight.|I practised a turn to the left.|I danced to a slower track.|I worked through the footwork without music.|I counted the rhythm under my breath.|I tried a different hand hold.|I kept my steps small.|I practised moving in a straight line.|I marked the basic step on my own.
juggling|I tried a trick with scarves.|I tried a reverse cascade.|I used beanbags on the carpet.|I practised catching behind my back.|I tried walking as I threw.|I changed to heavier balls.|I practised a clean finish.|I counted catches under my breath.|I kept my elbows near my sides.|I practised starting with my weaker hand.|I worked on a column pattern.|I worked on keeping the pattern narrow.|I tried lower throws.|I tried a throw under my leg.|I watched the peak of each throw.
chess study|I looked for a way to trap the queen.|I checked a pawn race.|I looked for a better reply to a check.|I tried a gambit on the board.|I looked at a fork I missed.|I practised calculating without moving pieces.|I tried some mating puzzles.|I played a position from the other side.|I compared different opening moves.|I tried a timed puzzle set.|I played through a master game.|I wrote down a line from memory.|I reviewed a game I lost.|I studied a rook ending.|I studied a bishop ending.
sign language class|We practised fingerspelling.|I practised asking for help.|I worked on facial expressions.|We practised introductions.|I tried signing more smoothly.|We worked in pairs.|We took turns describing a room.|I copied a short story from the tutor.|We went over place names.|We tried a conversation without speaking.|I watched a clip at reduced speed.|I practised giving directions.|We reviewed signs for directions.|I checked a hand shape in the mirror.|I worked on keeping my hands in view.
astronomy lessons|I practised finding north.|We talked about lunar phases.|We tried a different eyepiece.|I practised aligning the finder.|I checked a distance calculation.|I traced a constellation on a chart.|I labelled a sketch of the moon.|I adjusted a planisphere.|I learnt to read the scale on a map.|I checked when the planets would rise.|We studied an eclipse diagram.|I drew a diagram of an orbit.|We compared pictures of galaxies.|I plotted a planet against the stars.|We compared the colours of stars.
photography class|I checked the histogram.|We discussed depth of field.|I tried a longer lens.|We looked at reflected light.|I tried a portrait against a plain wall.|I tried a moving subject.|I tried framing a close detail.|I checked the edges of the frame.|I adjusted the tripod head.|I experimented with backlighting.|I experimented with exposure compensation.|I worked on focusing by hand.|I tested a slower shutter speed.|We compared crops of the same scene.|We compared colour and monochrome prints.
calligraphy|I tried a steeper slope.|I practised capital letters.|I thinned the ink a little.|I practised a row of loops.|I worked on even spacing.|I changed the angle of the pen.|I blotted a heavy downstroke.|I mixed a darker ink.|I practised thin upstrokes.|I tried a flourished ending.|I turned the sheet slightly.|I drew some guidelines in pencil.|I compared the spaces between words.|I tested a wider nib.|I copied a line of verse.
embroidery|I worked on filling a petal.|I checked the back for tangles.|I stitched a row of leaves.|I outlined a stem in green.|I tried blending shades of blue.|I separated strands of floss.|I tried a smaller hoop.|I unpicked an uneven outline.|I transferred a vine pattern.|I practised knots on spare linen.|I tightened the fabric.|I changed to a finer needle.|I threaded a fresh length of cotton.|I tried a padded stitch.|I worked a border in chain stitch.`, "\n")

var cfMargins = []string{
	"I stopped at the little bakery by the station. I could smell the cinnamon from halfway down the street.",
	"I took a book back to the branch library. They've put the local history books near the entrance.",
	"I caught the bus home from the square. I had a good view of the new roof on the school.",
	"I walked beside the canal after lunch. A coot was tugging at a long strand of weed.",
	"I repotted some herbs on the kitchen sill. The mint smells strongest when I rub a leaf between my fingers.",
	"I put a load of washing out in the yard. The neighbour's cat was asleep in the empty basket.",
	"I stopped for tea at the cafe near the post office. Somebody had left a crossword half finished on the window ledge.",
	"I made a pot of soup from the odds and ends in the fridge. I saved the clean peelings in a bag for stock.",
	"I sorted the post on the hall table. I found a postcard I'd meant to put on the fridge.",
	"I sat on the garden bench before breakfast. A blackbird was pulling at a worm under the hedge.",
	"I went round the market with my string bag. The stallholder had written the prices on bits of old crate.",
	"I carried a bag of old jars to the bottle bank. Somebody has planted marigolds around the railings.",
	"I spent a quiet evening with my borrowed detective story. I keep flipping back to the map inside the front cover.",
	"I folded the clean pillowcases and stacked them upstairs. The lavender bag has lost most of its scent.",
	"I walked up to the allotments with a bag of kitchen scraps. The wheelbarrow has a flat tyre again.",
	"I borrowed a lead and took the little terrier out. He stopped to sniff practically every gatepost.",
	"I stopped outside the old cinema to read the listings. They're showing old comedies on Sunday afternoons.",
	"I changed the batteries in the kitchen radio. The reception clears up if I point the aerial towards the yard.",
	"I wiped the shelves inside the food cupboard. I need to label the jars before I confuse salt and sugar again.",
	"I dropped off a bag of books at the charity shop. There was a blue enamel jug just like the one I grew up with.",
	"I emptied the drawer under my desk. I found some stamps stuck to the back of an old receipt.",
	"I walked home through the churchyard. A thrush was cracking a snail shell on the gravel.",
	"I bought a small wedge of cheese at the deli. They wrap everything in waxed sheets tied with cotton string.",
	"I cleaned the inside of the bedroom window. The gutter opposite has a tiny fern growing out of it.",
	"I wheeled the bike into the yard for a clean. I found the missing pump clipped under the frame.",
	"I stood on the footbridge to watch the current. There was a nice patch of sunlight under the arches.",
	"I went up to the hardware shop for some hooks. The small fittings are still sold loose out of wooden drawers.",
	"I swept the floor by the shoe rack. I found an old bus ticket wedged behind the radiator.",
	"I made a fresh pot of tea with loose leaves. The strainer lets a few tiny leaves through into the cup.",
	"I stopped at the village hall on my way to the shops. The poster about lost spectacles is curling up at the edges.",
	"I walked a circuit of the park after my errands. A moorhen disappeared under the wooden platform.",
	"I took a bag of clothes down to the laundrette. There was a lonely striped sock on the folding table.",
	"I went to fetch some milk from the shop on the corner. They've moved the fruit boxes outside under a striped awning.",
	"I sorted through the boxes under the stairs. I found a roll of wallpaper left over from the landing.",
	"I washed the breakfast dishes by hand. The hot tap squeaks unless I turn it very slowly.",
	"I walked up the hill to the lookout. The clock tower looks surprisingly small from up there.",
	"I sorted a stack of old holiday snapshots. Some of the dates on the backs are almost rubbed away.",
	"I took a parcel to the post office. The scales at the counter have a little screen facing the queue.",
	"I stopped for a bunch of flowers on the way back. The sweet peas were tied up in little bunches with raffia.",
	"I filled the hanging feeder by the fence. The sparrows waited in the hedge until I'd gone inside.",
}
