package pobipack

import (
	"crypto/sha256"
	"fmt"
	"math/rand/v2"
	"sort"
	"strings"
)

// stream derives an independent, deterministic ChaCha8 PRNG from a request seed
// and domain labels. Nothing reads the clock or OS randomness, and no caller
// relies on Go map iteration order.
func stream(seed string, parts ...string) *rand.Rand {
	h := sha256.New()
	h.Write([]byte("dittobench-pobipack/v20.2.0"))
	h.Write([]byte{0})
	h.Write([]byte(seed))
	for _, p := range parts {
		h.Write([]byte{0})
		h.Write([]byte(p))
	}
	var key [32]byte
	h.Sum(key[:0])
	return rand.New(rand.NewChaCha8(key))
}

// PlanCounts apportions total slots across buckets proportionally to weights
// using deterministic largest-remainder (Hamilton) allocation, breaking ties in
// favor of earlier buckets. Buckets with non-positive weight receive 0.
func PlanCounts(weights []int, total int) []int {
	out := make([]int, len(weights))
	if total <= 0 || len(weights) == 0 {
		return out
	}
	sumW := 0
	for _, w := range weights {
		if w > 0 {
			sumW += w
		}
	}
	if sumW == 0 {
		return out
	}
	type remEntry struct {
		idx int
		rem int
	}
	rems := make([]remEntry, 0, len(weights))
	assigned := 0
	for i, w := range weights {
		if w <= 0 {
			continue
		}
		num := w * total
		out[i] = num / sumW
		assigned += out[i]
		rems = append(rems, remEntry{idx: i, rem: num % sumW})
	}
	sort.SliceStable(rems, func(i, j int) bool {
		if rems[i].rem != rems[j].rem {
			return rems[i].rem > rems[j].rem
		}
		return rems[i].idx < rems[j].idx
	})
	for i := 0; i < total-assigned && i < len(rems); i++ {
		out[rems[i].idx]++
	}
	return out
}

// pick returns a uniformly sampled element of xs.
func pick[T any](r *rand.Rand, xs []T) T {
	return xs[r.IntN(len(xs))]
}

// shuffle permutes xs in place using r.
func shuffle[T any](r *rand.Rand, xs []T) {
	r.Shuffle(len(xs), func(i, j int) { xs[i], xs[j] = xs[j], xs[i] })
}

// sample returns a newly allocated slice of k distinct elements from xs.
func sample[T any](r *rand.Rand, xs []T, k int) []T {
	if k > len(xs) {
		k = len(xs)
	}
	perm := r.Perm(len(xs))[:k]
	out := make([]T, k)
	for i, idx := range perm {
		out[i] = xs[idx]
	}
	return out
}

// between returns a uniform integer in [lo, hi].
func between(r *rand.Rand, lo, hi int) int {
	if hi <= lo {
		return lo
	}
	return lo + r.IntN(hi-lo+1)
}

// capFirst upper-cases the first ASCII letter of s.
func capFirst(s string) string {
	if s == "" {
		return s
	}
	if s[0] >= 'a' && s[0] <= 'z' {
		return strings.ToUpper(s[:1]) + s[1:]
	}
	return s
}

// spin expands inline "[opt1|opt2|...]" choice blocks using r and substitutes
// "{key}" placeholders from slots, then collapses accidental double spaces.
func spin(r *rand.Rand, pattern string, slots map[string]string) string {
	var b strings.Builder
	b.Grow(len(pattern))
	for i := 0; i < len(pattern); {
		if pattern[i] == '[' {
			end := strings.IndexByte(pattern[i+1:], ']')
			if end >= 0 {
				opts := strings.Split(pattern[i+1:i+1+end], "|")
				b.WriteString(opts[r.IntN(len(opts))])
				i += end + 2
				continue
			}
		}
		b.WriteByte(pattern[i])
		i++
	}
	out := b.String()
	if len(slots) > 0 {
		// Sort keys for deterministic replacement order.
		keys := make([]string, 0, len(slots))
		for k := range slots {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		args := make([]string, 0, 2*len(keys))
		for _, k := range keys {
			args = append(args, "{"+k+"}", slots[k])
		}
		out = strings.NewReplacer(args...).Replace(out)
	}
	for strings.Contains(out, "  ") {
		out = strings.ReplaceAll(out, "  ", " ")
	}
	out = strings.ReplaceAll(out, " ,", ",")
	out = strings.ReplaceAll(out, " .", ".")
	out = strings.ReplaceAll(out, " ?", "?")
	return strings.TrimSpace(out)
}

// spinPick selects one template from forms and expands it via spin.
func spinPick(r *rand.Rand, forms []string, slots map[string]string) string {
	return spin(r, forms[r.IntN(len(forms))], slots)
}

// makeUniqueID formats a contract-compliant lowercase ID.
func makeUniqueID(prefix string, idx int) string {
	return fmt.Sprintf("%s-%04d", prefix, idx)
}
