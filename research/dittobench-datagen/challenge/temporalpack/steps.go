package temporalpack

// Lineage steps from the waymark (Terry v8) generator. Current is the step
// emitted by Generate (S24), while earlier steps remain buildable for
// comparative measurement and ablation across difficulty dials.

// S1 deals bare SwapRelay and Reroute cases with short facts.
var S1 = Step{
	Name: "s1",
	Config: Config{
		Bury: 0, Chatter: 4, Cross: 2,
		MaxPairs: 1900, MaxChars: 3_300_000, Themes: 4,
	},
	Families: []Family{SwapRelay, Reroute},
}

// S2 introduces derived-key code ranges (LotPair, OwnerPair) with bare facts.
var S2 = Step{
	Name: "s2",
	Config: Config{
		Bury: 0, Chatter: 4, Cross: 2,
		MaxPairs: 1900, MaxChars: 3_300_000, Themes: 4,
	},
	Families: []Family{LotPair, OwnerPair},
}

// S3 buries facts in small talk, adds harmless slot/room mentions, decoy lots,
// and long haystack chatter.
var S3 = Step{
	Name: "s3",
	Config: Config{
		Bury: 3, FactsPerMsg: 3, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 4,
	},
	Families: []Family{LotPair, OwnerPair},
}

// S4 adds code swaps mutating slot/room state, declaring the traded-out answer.
var S4 = Step{
	Name: "s4",
	Config: Config{
		Bury: 3, FactsPerMsg: 3, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 4,
	},
	Families: []Family{LotPair, OwnerPair},
}

// S5 enables explicit ordinal arrival indexing ("first, second, third").
var S5 = Step{
	Name: "s5",
	Config: Config{
		Bury: 3, FactsPerMsg: 3, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 4,
	},
	Families: []Family{LotPair, OwnerPair},
}

// S6 adds code-mentioning noise lines and hundred-boundary-straddling,
// single-ended ranges (PrefixSafe).
var S6 = Step{
	Name: "s6",
	Config: Config{
		Bury: 3, FactsPerMsg: 3, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 5, PrefixSafe: true,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 4,
	},
	Families: []Family{LotPair, OwnerPair},
}

// S7 adds the Borrow family and expands across all six themes.
var S7 = Step{
	Name: "s7",
	Config: Config{
		Bury: 3, FactsPerMsg: 3, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 5, PrefixSafe: true,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 6,
	},
	Families: []Family{LotPair, OwnerPair, Borrow},
}

// S8 isolates one fact per short message, asks explicitly for item names,
// names both holders on trades, and adds non-identifying run hints.
var S8 = Step{
	Name: "s8",
	Config: Config{
		Bury: 1, ChatterBury: 3, FactsPerMsg: 1, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 5, PrefixSafe: true, AskNames: true, SwapSays: true, RunHint: true,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 6,
	},
	Families: []Family{LotPair, OwnerPair, Borrow},
}

// S9 adds BareReply so oracle answers are not zeroed by quoting distractors.
var S9 = Step{
	Name: "s9",
	Config: Config{
		Bury: 1, ChatterBury: 3, FactsPerMsg: 1, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 5, PrefixSafe: true, AskNames: true, SwapSays: true, RunHint: true, BareReply: true,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 6,
	},
	Families: []Family{LotPair, OwnerPair, Borrow},
}

// S10 enables spoken-number run endpoints ("MC nineteen ninety-seven").
var S10 = Step{
	Name: "s10",
	Config: Config{
		Bury: 1, ChatterBury: 3, FactsPerMsg: 1, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 5, PrefixSafe: true, AskNames: true, SwapSays: true, RunHint: true, BareReply: true, SpokenRuns: true,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 6,
	},
	Families: []Family{LotPair, OwnerPair, Borrow},
}

// S11 enables name-free temporal bridging for lots (DatedRuns).
var S11 = Step{
	Name: "s11",
	Config: Config{
		Bury: 1, ChatterBury: 3, FactsPerMsg: 1, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 5, PrefixSafe: true, AskNames: true, SwapSays: true, RunHint: true, BareReply: true, SpokenRuns: true,
		DatedRuns: true,
		MaxPairs:  1900, MaxChars: 3_200_000, Themes: 6,
	},
	Families: []Family{LotPair, OwnerPair, Borrow},
}

// S12 adds same-theme look-alike lot and owner record pairs.
var S12 = Step{
	Name: "s12",
	Config: Config{
		Bury: 1, ChatterBury: 3, FactsPerMsg: 1, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 5, PrefixSafe: true, AskNames: true, SwapSays: true, RunHint: true, BareReply: true, SpokenRuns: true,
		DatedRuns: true, Lookalikes: 6,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 6,
	},
	Families: []Family{LotPair, OwnerPair, Borrow},
}

// S13 adds name-free temporal bridging for owners (DatedOwners).
var S13 = Step{
	Name: "s13",
	Config: Config{
		Bury: 1, ChatterBury: 3, FactsPerMsg: 1, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 5, PrefixSafe: true, AskNames: true, SwapSays: true, RunHint: true, BareReply: true, SpokenRuns: true,
		DatedRuns: true, Lookalikes: 6, DatedOwners: true,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 6,
	},
	Families: []Family{LotPair, OwnerPair, Borrow},
}

// S14 guarantees unique room first words per theme (RoomStems).
var S14 = Step{
	Name: "s14",
	Config: Config{
		Bury: 1, ChatterBury: 3, FactsPerMsg: 1, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 5, PrefixSafe: true, AskNames: true, SwapSays: true, RunHint: true, BareReply: true, SpokenRuns: true,
		DatedRuns: true, Lookalikes: 6, DatedOwners: true, RoomStems: true,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 6,
	},
	Families: []Family{LotPair, OwnerPair, Borrow},
}

// S15 ensures code noise follows issuance (IssuedNoise) and time words match
// message timestamps (TimeWords).
var S15 = Step{
	Name: "s15",
	Config: Config{
		Bury: 1, ChatterBury: 3, FactsPerMsg: 1, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 5, PrefixSafe: true, AskNames: true, SwapSays: true, RunHint: true, BareReply: true, SpokenRuns: true,
		DatedRuns: true, Lookalikes: 6, DatedOwners: true, RoomStems: true, IssuedNoise: true, TimeWords: true,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 6,
	},
	Families: []Family{LotPair, OwnerPair, Borrow},
}

// S16 raises look-alike pairs per case to eight.
var S16 = Step{
	Name: "s16",
	Config: Config{
		Bury: 1, ChatterBury: 3, FactsPerMsg: 1, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 5, PrefixSafe: true, AskNames: true, SwapSays: true, RunHint: true, BareReply: true, SpokenRuns: true,
		DatedRuns: true, Lookalikes: 8, DatedOwners: true, RoomStems: true, IssuedNoise: true, TimeWords: true,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 6,
	},
	Families: []Family{LotPair, OwnerPair, Borrow},
}

// S17T0 enables LookalikeFill so look-alikes continue filling with lots once
// the person pool is exhausted.
var S17T0 = Step{
	Name: "s17t0",
	Config: Config{
		Bury: 1, ChatterBury: 3, FactsPerMsg: 1, Mentions: 4, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 5, PrefixSafe: true, AskNames: true, SwapSays: true, RunHint: true, BareReply: true, SpokenRuns: true,
		DatedRuns: true, Lookalikes: 8, DatedOwners: true, RoomStems: true, IssuedNoise: true, TimeWords: true, LookalikeFill: true,
		MaxPairs: 1900, MaxChars: 3_200_000, Themes: 6,
	},
	Families: []Family{LotPair, OwnerPair, Borrow},
}

// S17 adds point-in-time AsOf slot queries and raises Lookalikes to 12 up to
// the 2000-pair cap.
var S17 = Step{
	Name: "s17",
	Config: Config{
		Bury: 1, ChatterBury: 3, FactsPerMsg: 1, Mentions: 2, DecoyLots: 1, Chatter: 30, Cross: 2, Swap: true, Ordinals: true,
		CodeNoise: 3, PrefixSafe: true, AskNames: true, SwapSays: true, RunHint: true, BareReply: true, SpokenRuns: true,
		DatedRuns: true, Lookalikes: 12, DatedOwners: true, RoomStems: true, IssuedNoise: true, TimeWords: true,
		LookalikeFill: true, AsOf: 1,
		MaxPairs: 2000, MaxChars: 3_200_000, Themes: 6,
	},
	Families: []Family{LotPair, OwnerPair, Borrow},
}

func s17Config(depth int) Config {
	c := S17.Config
	c.TrailDepth = depth
	c.NoMarks = true
	return c
}

// S18T1-S18T4 isolate Trail at depths 1 through 4.
var (
	S18T1 = Step{Name: "s18t1", Config: s17Config(1), Families: []Family{Trail}}
	S18T2 = Step{Name: "s18t2", Config: s17Config(2), Families: []Family{Trail}}
	S18T3 = Step{Name: "s18t3", Config: s17Config(3), Families: []Family{Trail}}
	S18T4 = Step{Name: "s18t4", Config: s17Config(4), Families: []Family{Trail}}
)

// S18 combines S17 with Trail cases at depths 3 and 4.
var S18 = Step{
	Name:     "s18",
	Config:   s17Config(5),
	Families: []Family{LotPair, OwnerPair, Borrow, Trail},
}

func s15With(f func(*Config)) Config {
	c := S15.Config
	f(&c)
	return c
}

func s19e5With(f func(*Config)) Config {
	c := S19E5.Config
	f(&c)
	return c
}

// S19E1-S19E11 ablate individual reasoning hops starting from S15.
var (
	S19E1 = Step{Name: "s19e1", Config: s15With(func(c *Config) { c.DatedRuns, c.DatedOwners = false, false }), Families: S15.Families}
	S19E2 = Step{Name: "s19e2", Config: s15With(func(c *Config) { c.DatedRuns, c.DatedOwners, c.SpokenRuns = false, false, false }), Families: S15.Families}
	S19E3 = Step{Name: "s19e3", Config: s15With(func(c *Config) {
		c.DatedRuns, c.DatedOwners, c.SpokenRuns, c.Lookalikes = false, false, false, 2
	}), Families: S15.Families}
	S19E4 = Step{Name: "s19e4", Config: s15With(func(c *Config) {
		c.DatedRuns, c.DatedOwners, c.SpokenRuns, c.Swap, c.SwapSays = false, false, false, false, false
	}), Families: S15.Families}
	S19E5 = Step{Name: "s19e5", Config: s15With(func(c *Config) {
		c.DatedRuns, c.DatedOwners, c.SpokenRuns, c.Swap, c.SwapSays, c.PrefixSafe = false, false, false, false, false, false
	}), Families: S15.Families}
	S19E6  = Step{Name: "s19e6", Config: S19E4.Config, Families: []Family{OwnerPair, Borrow, OwnerPair, LotPair}}
	S19E7  = Step{Name: "s19e7", Config: s19e5With(func(c *Config) { c.Lookalikes = 3 }), Families: S15.Families}
	S19E8  = Step{Name: "s19e8", Config: s19e5With(func(c *Config) { c.Lookalikes, c.DecoyLots = 0, 0 }), Families: S15.Families}
	S19E9  = Step{Name: "s19e9", Config: s19e5With(func(c *Config) { c.Cross = 0 }), Families: S15.Families}
	S19E10 = Step{Name: "s19e10", Config: s19e5With(func(c *Config) { c.DirectTags = true }), Families: S15.Families}
	S19E11 = Step{Name: "s19e11", Config: s19e5With(func(c *Config) { c.DirectTags, c.CrossOnly = true, true }), Families: S15.Families}
)

// S20P deals five orthogonal difficulty variants across one pack.
var S20P = Step{
	Name:     "s20p",
	Config:   S19E11.Config,
	Families: S19E11.Families,
	Variants: []Variant{
		{Name: "direct"},
		{Name: "count", Set: func(c *Config) { c.DirectTags = false }},
		{Name: "spoken", Set: func(c *Config) { c.DirectTags, c.SpokenRuns = false, true }},
		{Name: "dated", Set: func(c *Config) { c.DirectTags, c.DatedRuns, c.DatedOwners = false, true, true }},
		{Name: "dated-spoken", Set: func(c *Config) { c.DirectTags, c.DatedRuns, c.DatedOwners, c.SpokenRuns = false, true, true, true }},
	},
}

func s20qBase() Config {
	c := S19E11.Config
	c.DirectTags, c.DatedRuns, c.DatedOwners = false, true, true
	return c
}

// S20Q deals four temporal-link variants (yesterday, exact date, weekday, same day).
var S20Q = Step{
	Name:     "s20q",
	Config:   s20qBase(),
	Families: []Family{LotPair, OwnerPair, Borrow, OwnerPair},
	Variants: []Variant{
		{Name: "yday"},
		{Name: "date", Set: func(c *Config) { c.Link = 1 }},
		{Name: "wday", Set: func(c *Config) { c.Link = 2 }},
		{Name: "same", Set: func(c *Config) { c.Link = 3 }},
	},
}

func s20rConfig() Config {
	c := s20qBase()
	c.Link, c.OwnerLink = 1, 3
	return c
}

// S20R combines date-linked lots with same-day-linked owners.
var S20R = Step{
	Name:     "s20r",
	Config:   s20rConfig(),
	Families: []Family{OwnerPair, LotPair, OwnerPair, Borrow, OwnerPair},
}

// S20S retains S20R's temporal link configuration with unambiguous same-day drop-off phrasing.
var S20S = Step{
	Name:     "s20s",
	Config:   s20rConfig(),
	Families: S20R.Families,
}

func s21aConfig() Config {
	c := s20rConfig()
	c.VanTight = true
	return c
}

// S21A introduces VanRun alongside OwnerPair.
var S21A = Step{
	Name:     "s21a",
	Config:   s21aConfig(),
	Families: []Family{VanRun, OwnerPair, VanRun},
}

// S21B deals VanRun exclusively with one blanket return note per regular.
var S21B = Step{
	Name:     "s21b",
	Config:   s21aConfig(),
	Families: []Family{VanRun},
}

// S22P deals four return-note reconciliation modes across one pack.
var S22P = Step{
	Name:     "s22p",
	Config:   s21aConfig(),
	Families: []Family{VanRun},
	Variants: []Variant{
		{Name: "back-blanket", Set: func(c *Config) { c.VanBack = 0 }},
		{Name: "back-code", Set: func(c *Config) { c.VanBack = 1 }},
		{Name: "back-item", Set: func(c *Config) { c.VanBack = 2 }},
		{Name: "back-event", Set: func(c *Config) { c.VanBack = 3 }},
	},
}

func s22Config() Config {
	c := s21aConfig()
	c.VanLadder = true
	return c
}

// S22 adds the regular crowding ladder (busy, middling, quiet).
var S22 = Step{
	Name:     "s22",
	Config:   s22Config(),
	Families: []Family{VanRun},
	Variants: []Variant{
		{Name: "crowd-busy", Set: func(c *Config) { c.VanGroup = 0 }},
		{Name: "crowd-middling", Set: func(c *Config) { c.VanGroup = 1 }},
		{Name: "crowd-quiet", Set: func(c *Config) { c.VanGroup = 2 }},
	},
}

func s23Config() Config {
	c := s22Config()
	c.VanCrowd = [3]float64{3, 3, 3}
	return c
}

// S23 deals head-noun and event-kind return notes.
var S23 = Step{
	Name:     "s23",
	Config:   s23Config(),
	Families: []Family{VanRun},
	Variants: []Variant{
		{Name: "back-noun", Set: func(c *Config) { c.VanGroup, c.VanBack = 0, 5 }},
		{Name: "back-kind", Set: func(c *Config) { c.VanGroup, c.VanBack = 1, 4 }},
		{Name: "back-noun-b", Set: func(c *Config) { c.VanGroup, c.VanBack = 2, 5 }},
	},
}

// S24 (Terry v8 / waymark 5.8.1) reconciles VanRun returns via paraphrased
// event kinds (lexical-disjoint) and item head nouns.
var S24 = Step{
	Name:     "s24",
	Config:   s23Config(),
	Families: []Family{VanRun},
	Variants: []Variant{
		{Name: "back-para", Set: func(c *Config) { c.VanGroup, c.VanBack = 0, 6 }},
		{Name: "back-noun", Set: func(c *Config) { c.VanGroup, c.VanBack = 1, 5 }},
		{Name: "back-para-b", Set: func(c *Config) { c.VanGroup, c.VanBack = 2, 6 }},
	},
}

// Current is the default step emitted by Generate.
var Current = S24

// Steps lists every step in lineage order.
var Steps = []*Step{
	&S1, &S2, &S3, &S4, &S5, &S6, &S7, &S8, &S9, &S10, &S11, &S12, &S13, &S14,
	&S15, &S16, &S17T0, &S17, &S18T1, &S18T2, &S18T3, &S18T4, &S18,
	&S19E1, &S19E2, &S19E3, &S19E4, &S19E5, &S19E6, &S19E7, &S19E8, &S19E9, &S19E10, &S19E11,
	&S20P, &S20Q, &S20R, &S20S, &S21A, &S21B, &S22P, &S22, &S23, &S24,
}

// StepNamed returns the step with the given name.
func StepNamed(name string) (Step, bool) {
	for _, s := range Steps {
		if s.Name == name {
			return *s, true
		}
	}
	return Step{}, false
}
