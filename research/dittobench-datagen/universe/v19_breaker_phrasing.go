package universe

// Bench v19 seeded phrase grammars for all eight v19 breaker families.
//
// Closes the DITTO-2738 gap on the five original shortcut-breaker families and
// covers the three multi-hop retrieval / reasoning-breaker families added for
// v19 (swapped-key, computed-key, constraint-elim). Every family renders
// through V19Phrase so no v19 breaker family relies on a short fixed list.

const (
	V19PhraseBreakerTriggerDose    = "v19-breaker-trigger-dose"
	V19PhraseBreakerTriggerService = "v19-breaker-trigger-service"
	V19PhraseBreakerTriggerSkill   = "v19-breaker-trigger-skill"
	V19PhraseBreakerTriggerTicket  = "v19-breaker-trigger-ticket"
	V19PhraseBreakerLateRecorded   = "v19-breaker-late-recorded"
	V19PhraseBreakerCompanyHolder  = "v19-breaker-company-holder"
	V19PhraseBreakerTwinAllergy    = "v19-breaker-twin-allergy"
	V19PhraseBreakerTwinCity       = "v19-breaker-twin-city"
	V19PhraseBreakerTwinBirthday   = "v19-breaker-twin-birthday"
	V19PhraseBreakerCondNext       = "v19-breaker-conditional-next"
	V19PhraseBreakerSwappedKey     = "v19-breaker-swapped-key"
	V19PhraseBreakerComputedKey    = "v19-breaker-computed-key"
	V19PhraseBreakerConstraintElim = "v19-breaker-constraint-elim"
)

var v19BreakerGrammars = map[string]v19Grammar{
	V19PhraseBreakerTriggerDose: {
		frames: []string{
			"What did the vet <teachword> me about {pet}'s {med} <amount>?",
			"What <stuck> from the vet visit about how much {med} to give {pet}?",
			"Taking a <lessonword> from the vet: what <amount> of {med} does {pet} get?",
			"About {pet}'s {med} — what did I <learnword> from the vet on the exact <amount>?",
			"For {pet}'s {med}, what <amount> did the vet <teachword> me to measure out?",
		},
		classes: map[string][]string{
			"teachword":  {"teach", "show and teach"},
			"stuck":      {"stuck with me", "did I learn"},
			"lessonword": {"lesson", "moral"},
			"learnword":  {"learn", "remember next time"},
			"amount":     {"dose", "dosage", "measure", "quantity", "ml dose"},
		},
		closers:  []string{"", "", "Just the dose.", "The exact amount please.", "Give me the measurement."},
		required: []string{"pet", "med"},
		markers:  [][]string{{"lesson", "teach", "taught", "learn", "moral", "stuck with me", "remember next time"}},
	},
	V19PhraseBreakerTriggerService: {
		frames: []string{
			"What did I <learnword> from the engineer about when the next {thing} is <due>?",
			"The {thing} visit was a <lessonword> in timing — when is the next one <due>?",
			"What <stuck> from the engineer's {thing} note about the next <dateword>?",
			"Regarding the {thing}, what <dateword> did the engineer <teachword> me to mark for the next visit?",
			"That {thing} call was a <lessonword> in tracking dates: when is the next {thing} <due>?",
		},
		classes: map[string][]string{
			"learnword":  {"learn", "remember next time"},
			"lessonword": {"lesson", "moral"},
			"stuck":      {"stuck with me", "did I learn"},
			"teachword":  {"teach", "mention and teach"},
			"due":        {"due", "scheduled", "coming up", "booked in"},
			"dateword":   {"due date", "service date", "target date", "calendar date"},
		},
		closers:  []string{"", "", "Date please.", "Exact date only.", "Give me the calendar date."},
		required: []string{"thing"},
		markers:  [][]string{{"lesson", "teach", "learn", "moral", "stuck with me", "remember next time"}},
	},
	V19PhraseBreakerTriggerSkill: {
		frames: []string{
			"Who did I <learnword> to {skill} from?",
			"Who took the time to <teachword> me how to {skill}?",
			"Which person gave me the <lessonword> on how to {skill}?",
			"That <lessonword> on how to {skill} <stuck> — who was the person who showed me?",
			"Who came round to <teachword> me the steps to {skill}?",
		},
		classes: map[string][]string{
			"learnword":  {"learn", "get to learn"},
			"teachword":  {"teach", "show and teach"},
			"lessonword": {"lesson", "hands-on lesson"},
			"stuck":      {"stuck with me", "is one I will remember next time"},
		},
		closers:  []string{"", "", "Name only.", "Just the person's name.", "Who was it?"},
		required: []string{"skill"},
		markers:  [][]string{{"lesson", "teach", "learn", "moral", "stuck with me", "remember next time"}},
	},
	V19PhraseBreakerTriggerTicket: {
		frames: []string{
			"What was the <lessonword> from the parking ticket: how many days do I have to <contest> it?",
			"About the parking ticket and the <lessonword> of it all: how many days did the council <allow> to <contest>?",
			"What did I <learnword> from the council clerk about the <window> in days to <contest> the parking ticket?",
			"That parking ticket <stuck> — how many days is the <window> to <contest> it?",
			"From the parking ticket call, how many days did the clerk <teachword> me I get to <contest> it?",
		},
		classes: map[string][]string{
			"lessonword": {"lesson", "moral"},
			"learnword":  {"learn", "remember next time"},
			"stuck":      {"stuck with me", "was a real lesson"},
			"teachword":  {"teach", "explain and teach"},
			"contest":    {"appeal", "challenge", "dispute"},
			"allow":      {"give me", "allow me", "grant me", "set"},
			"window":     {"deadline", "window", "limit", "timeframe"},
		},
		closers:  []string{"", "", "Day count only.", "How many days?", "Just the number of days."},
		required: []string{},
		markers:  [][]string{{"lesson", "teach", "taught", "learn", "moral", "stuck with me", "remember next time"}, {"days", "day"}},
	},
	V19PhraseBreakerLateRecorded: {
		frames: []string{
			"Which {attr} <applied> to {subject} <ondate>?",
			"<Ondate>, what was the {attr} for {subject}?",
			"For {subject}, which {attr} was <active> <ondate>?",
			"Looking back <ondate>, what {attr} governed {subject}?",
			"{subject} <ondate> — which {attr} was <active> then?",
		},
		classes: map[string][]string{
			"applied": {"applied", "was in effect", "governed", "stood", "was assigned"},
			"active":  {"in effect", "in force", "assigned", "valid", "applicable"},
			"ondate":  {"on {date}", "as of {date}"},
			"Ondate":  {"On {date}", "As of {date}"},
		},
		closers:  []string{"", "", "Exact value please.", "Go by the effective date.", "Name the one in force then."},
		required: []string{"attr", "subject", "date"},
		markers:  [][]string{{"on", "as of"}},
		forbid:   v19NotAsOf,
	},
	V19PhraseBreakerCompanyHolder: {
		frames: []string{
			"Who <holds> {item} <now>?",
			"Which party <holds> {item} <now>?",
			"Where is {item} <now> — who <holds> it?",
			"Checking on {item}: who <holds> it <now>?",
			"{item} — who has it in their <keeping> <now>?",
		},
		classes: map[string][]string{
			"holds":   {"has", "is holding", "holds", "is looking after", "has custody of", "keeps"},
			"keeping": {"hands", "custody", "care", "possession", "keeping"},
		},
		closers:  []string{"", "", "Name the current holder.", "Just who holds it.", "Exact name please."},
		required: []string{"item"},
		markers:  [][]string{v19Current},
	},
	V19PhraseBreakerTwinAllergy: {
		frames: []string{
			"What is {asked} <allergic> to?",
			"Which <trigger> does {asked} have an allergy to?",
			"For {asked} specifically, what are they <allergic> to?",
			"Remind me what {asked} cannot eat or touch because of an allergy.",
			"{asked}'s allergy — what is it?",
		},
		classes: map[string][]string{
			"allergic": {"allergic", "severely allergic", "noted as allergic"},
			"trigger":  {"food or allergen", "allergen", "substance", "item"},
		},
		closers:  []string{"", "", "Just the allergen.", "Exact item please.", "Keep it brief."},
		required: []string{"asked"},
		markers:  [][]string{{"allergic", "allergy", "allergen"}},
	},
	V19PhraseBreakerTwinCity: {
		frames: []string{
			"Which <place> did {asked} <relocate> to?",
			"Where did {asked} <relocate>?",
			"For {asked}, what <place> did they <relocate> to?",
			"{asked}'s move — which <place> did they end up in?",
			"What <place> is {asked} moving to?",
		},
		classes: map[string][]string{
			"place":    {"city", "town", "place"},
			"relocate": {"move", "relocate", "head"},
		},
		closers:  []string{"", "", "City name only.", "Just the place name.", "Exact city please."},
		required: []string{"asked"},
		markers:  [][]string{{"move", "moving", "relocate", "head"}},
	},
	V19PhraseBreakerTwinBirthday: {
		frames: []string{
			"When is {asked}'s <bday>?",
			"What <dateword> is {asked}'s <bday>?",
			"For {asked}, which <dateword> should go in the calendar for their <bday>?",
			"{asked}'s <bday> — what <dateword> is it on?",
			"Which day of the year is {asked}'s <bday>?",
		},
		classes: map[string][]string{
			"bday":     {"birthday", "birth date"},
			"dateword": {"date", "day", "calendar date"},
		},
		closers:  []string{"", "", "Date please.", "Exact date only.", "Month and day with year."},
		required: []string{"asked"},
		markers:  [][]string{{"birthday", "birth date"}},
	},
	V19PhraseBreakerCondNext: {
		frames: []string{
			"What is the <nextstep> on {subject}: who <acts>, what exactly, and <how>?",
			"For {subject}, give me the <nextstep> — person, full task with any condition, and channel.",
			"Who <owns> the <nextstep> on {subject}, what is the exact task, and over which channel?",
			"On {subject}, outline the <nextstep>: who, exact action, and communication channel.",
			"{subject} — who takes the <nextstep>, what exactly must they do, and via which channel?",
		},
		classes: map[string][]string{
			"nextstep": {"next step", "next action", "next move", "upcoming step"},
			"acts":     {"does what", "handles what", "takes what action"},
			"how":      {"how", "by which channel", "over which channel"},
			"owns":     {"has", "takes", "is responsible for"},
		},
		closers:  []string{"", "", "Include any timing or condition.", "Person, task, and channel.", "Keep all three parts."},
		required: []string{"subject"},
		markers:  [][]string{{"next", "upcoming"}, {"channel", "how"}},
	},
	V19PhraseBreakerSwappedKey: {
		frames: []string{
			"Who is the <custodian> <listed> for {dossier} <now>?",
			"After the filing audit, which <custodian> is <listed> for {dossier}?",
			"Checking the register for {dossier} — who is the <custodian> <now>?",
			"For {dossier}, who is <listed> as the <custodian> in the <updated> register?",
			"{dossier}: who holds <custodian> responsibility <now>?",
		},
		classes: map[string][]string{
			"custodian": {"custodian", "keeper", "handler", "steward", "archivist"},
			"listed":    {"listed", "recorded", "logged", "named", "entered"},
			"updated":   {"current", "revised", "audited", "updated"},
		},
		closers:  []string{"", "", "Name only.", "Just the person's full name.", "Exact name please."},
		required: []string{"dossier"},
		markers:  [][]string{{"custodian", "keeper", "handler", "steward", "archivist"}},
	},
	V19PhraseBreakerComputedKey: {
		frames: []string{
			"In {series}, who is the <lead> <assigned> to the {section} <entry>?",
			"For the {section} <entry> of {series}, which <lead> is <assigned> in the catalog?",
			"Looking up {series} ({section}) — who is the <lead> <assigned> to that slot?",
			"Which <lead> is <listed> for {section} under {series}?",
			"{series}, {section} <entry>: who is the <assigned> <lead>?",
		},
		classes: map[string][]string{
			"lead":     {"lead", "reviewer", "coordinator", "specialist", "assignee"},
			"assigned": {"assigned", "designated", "attached", "matched", "linked"},
			"listed":   {"listed", "recorded", "logged", "named"},
			"entry":    {"section", "item", "division", "slot", "part"},
		},
		closers:  []string{"", "", "Full name please.", "Name only.", "Just tell me who."},
		required: []string{"series", "section"},
		markers:  [][]string{{"lead", "reviewer", "coordinator", "specialist", "assignee"}},
	},
	V19PhraseBreakerConstraintElim: {
		frames: []string{
			"Which <candidate> is <left> for {event} <now>?",
			"After everyone who dropped out, which <candidate> are we <picking> for {event}?",
			"For {event}, which <candidate> from the shortlist is still <standing> <now>?",
			"Who is the <sole> remaining <candidate> for {event}?",
			"{event} shortlist: which <candidate> is <left> <now>?",
		},
		classes: map[string][]string{
			"candidate": {"option", "candidate", "choice", "provider", "shortlist pick"},
			"left":      {"left", "remaining", "still standing", "still on the table"},
			"picking":   {"going with", "left with", "settled on", "using"},
			"standing":  {"standing", "available", "viable", "in the running"},
			"sole":      {"only", "sole", "last", "one"},
		},
		closers:  []string{"", "", "Exact name please.", "Just the remaining one.", "Name only."},
		required: []string{"event"},
		markers:  [][]string{{"option", "candidate", "choice", "provider", "pick"}},
	},
}
