package sandbox

import (
	"testing"
	"time"
)

// fakeClock is a watch whose clock only moves when the test advances it.
func fakeClock() (*memoryWatch, func(time.Duration)) {
	now := time.Unix(1_800_000_000, 0)
	w := &memoryWatch{done: make(chan struct{}), now: func() time.Time { return now }}
	return w, func(d time.Duration) { now = now.Add(d) }
}

// sampleEvery records one reading and lets its interval pass, as the sampler
// loop does.
func sampleEvery(w *memoryWatch, advance func(time.Duration), current uint64, interval time.Duration) {
	w.recordUsage(&current, interval)
	advance(interval)
}

func TestMemoryProfilePercentilesNeverExceedThePeak(t *testing.T) {
	w, advance := fakeClock()
	current := uint64(1000<<20) + 7
	sampleEvery(w, advance, current, time.Second)
	w.recordCgroup(RuntimeDiagnostics{MemoryPeakBytes: &current})
	profile := w.profile(0)
	if profile.P50Bytes != current || profile.P95Bytes != current || profile.PeakBytes != current {
		t.Fatalf("percentile above the kernel peak: %+v", profile)
	}
}

func TestMemoryProfileIsNilWithoutSamples(t *testing.T) {
	var nilWatch *memoryWatch
	if nilWatch.profile(1) != nil {
		t.Fatal("nil watch produced a profile")
	}
	if (&memoryWatch{}).profile(1) != nil {
		t.Fatal("empty watch produced a profile")
	}
	if (&Handle{}).MemoryProfile() != nil {
		t.Fatal("handle without a sampler produced a profile")
	}
	var nilHandle *Handle
	if nilHandle.MemoryProfile() != nil {
		t.Fatal("nil handle produced a profile")
	}
}

func TestFrozenWatchIgnoresLaterUsage(t *testing.T) {
	w, advance := fakeClock()
	first, later := uint64(100<<20), uint64(4000<<20)
	sampleEvery(w, advance, first, time.Second)
	w.freeze()
	sampleEvery(w, advance, later, time.Second)
	if profile := w.profile(0); profile.Samples != 1 || profile.P95Bytes != 101<<20 || profile.SampledSeconds != 1 {
		t.Fatalf("post-stop sample counted: %+v", profile)
	}
}

// A sample is credited only with time that actually passed: a container that
// stops half a second into a 2 s wait adds half a second, not two.
func TestLastSampleIsCreditedOnlyForElapsedTime(t *testing.T) {
	w, advance := fakeClock()
	low, high := uint64(200<<20), uint64(1800<<20)
	sampleEvery(w, advance, low, 2*time.Second)
	w.recordUsage(&high, 2*time.Second)
	advance(500 * time.Millisecond)

	// A live read mid-wait counts the elapsed half second, and changes nothing.
	if live := w.profile(0); live.SampledSeconds != 2.5 || live.Samples != 2 {
		t.Fatalf("live profile = %+v", live)
	}
	w.freeze()
	advance(10 * time.Second)
	profile := w.profile(0)
	if profile.SampledSeconds != 2.5 {
		t.Fatalf("stopped mid-wait credited %v s, want 2.5", profile.SampledSeconds)
	}
	// 2 of 2.5 s at the low level: the median stays low.
	if profile.P50Bytes != 201<<20 || profile.P95Bytes != 1801<<20 {
		t.Fatalf("p50=%d p95=%d MiB", profile.P50Bytes>>20, profile.P95Bytes>>20)
	}
}

func TestParseRuntimeMetricsKeepsMemoryCurrent(t *testing.T) {
	var d RuntimeDiagnostics
	parseRuntimeMetrics(&d, "__memory_peak__\n900\n__memory_current__\n700\n")
	if d.MemoryCurrentBytes == nil || *d.MemoryCurrentBytes != 700 {
		t.Fatalf("current = %v", d.MemoryCurrentBytes)
	}
	if d.MemoryPeakBytes == nil || *d.MemoryPeakBytes != 900 {
		t.Fatalf("peak = %v", d.MemoryPeakBytes)
	}
}
