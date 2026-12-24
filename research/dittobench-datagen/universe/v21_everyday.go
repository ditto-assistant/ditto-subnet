package universe

import (
	"fmt"
	"slices"
	"strings"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/grade"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Bench v21 everyday-use families (docs/bench-v21-everyday-use.md).
//
// Through v20 the memory half reads like an exam: long lookups over case files
// written to defeat shortcuts. People mostly send Ditto one short, plain
// message, often mid-conversation, and expect it to already know the
// background. These families ask that way:
//
//   - plain-fact: one personal fact mentioned in passing.
//   - use-in-task: a task that only comes out right if a stored fact is used,
//     without the request saying so.
//   - pick-up: "where did we land on ...": the outcome of a short back-and-forth.
//   - you-said: something the assistant suggested, stored only in its reply.
//   - short-correction: a clipped fix ("no, thursday") whose subject is only in
//     the turn before it.
//   - work-state: the current state of a coding or work problem.
//   - saved-link: a link or file name shared earlier.
//
// Every topic is synthetic and written for this file. None is taken from, or
// paraphrased from, a real conversation. Each case carries a same-kind value
// that belongs to someone or something else, so matching on the value's shape
// is not enough.
const (
	V21EverydayPlainFact       = "v21-everyday-plain-fact"
	V21EverydayUseInTask       = "v21-everyday-use-in-task"
	V21EverydayPickUp          = "v21-everyday-pick-up"
	V21EverydayYouSaid         = "v21-everyday-you-said"
	V21EverydayShortCorrection = "v21-everyday-short-correction"
	V21EverydayWorkState       = "v21-everyday-work-state"
	V21EverydaySavedLink       = "v21-everyday-saved-link"
)

// V21EverydayFamilies is the family bank in deterministic order.
var V21EverydayFamilies = []string{
	V21EverydayPlainFact, V21EverydayUseInTask, V21EverydayPickUp, V21EverydayYouSaid,
	V21EverydayShortCorrection, V21EverydayWorkState, V21EverydaySavedLink,
}

// V21EverydayRevision identifies the everyday contract in provenance.
const V21EverydayRevision = "v21-everyday-use-v1"

// v21Turn is one stored exchange. Days is the gap since the previous turn;
// zero keeps it in the same conversation.
type v21Turn struct {
	User, Ditto string
	Days        int
}

// v21Topic is one everyday situation. Templates use {v} for the answer, {d}
// for a same-kind value that belongs to something else, {o} for a value the
// user later corrected, and {p} / {q} for two people.
type v21Topic struct {
	Turns  []v21Turn
	Asks   []string
	Values []string
}

// Answer banks hold at least 24 values so a guess rarely lands (#492). Weekdays
// are the exception: there are only so many.
var (
	v21Sizes = []string{
		"1.5", "2", "2.5", "3", "3.5", "4", "4.5", "5", "5.5", "6", "6.5", "7", "7.5", "8", "8.5", "9", "9.5",
		"10", "10.5", "11", "11.5", "12", "12.5", "13",
	}
	v21Codes = []string{
		"4471", "8206", "3958", "7713", "2640", "9185", "6032", "5529", "1847", "3364", "7092", "8815", "2276",
		"6641", "9403", "5178", "4039", "1962", "8750", "3417", "6284", "7536", "2093", "9921",
	}
	v21Allergies = []string{
		"sesame", "shellfish", "cashews", "eggs", "soy", "kiwi", "mustard", "celery", "peanuts", "walnuts",
		"strawberries", "wheat", "milk", "pistachios", "lupin", "mango", "banana", "avocado", "pineapple",
		"buckwheat", "coconut", "garlic", "tomatoes", "chickpeas",
	}
	v21Colours = []string{
		"sage green", "burnt orange", "navy", "terracotta", "mustard yellow", "teal", "charcoal", "plum",
		"dusty pink", "cream", "forest green", "sky blue", "burgundy", "lavender", "copper", "ivory", "turquoise",
		"rust", "olive", "coral", "slate grey", "maroon", "peach", "emerald",
	}
	v21Weekdays = []string{"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"}
	v21Workdays = []string{"Monday", "Tuesday", "Wednesday", "Thursday", "Friday"}
	v21Times    = []string{
		"9:15", "10:40", "11:20", "1:45", "2:30", "3:50", "4:10", "5:25", "8:35", "12:05", "6:45", "7:20", "9:50",
		"10:15", "11:55", "1:10", "2:05", "3:25", "4:40", "5:55", "6:15", "7:35", "8:05", "12:30",
	}
	v21Apps = []string{
		"Splitwise", "Tricount", "Settle Up", "Splid", "Kittysplit", "Spliit", "Billr", "Tab Tally", "FairShare",
		"PotLuck Pay", "Evenly", "OweMe", "GroupPot", "Chip In", "SquareUp Trips", "Roomie Ledger", "TripKitty",
		"ShareTab", "Divvy Notes", "Coinpal", "HouseTab", "PennySplit", "Who Paid", "Ledgerly",
	}
	v21Books = []string{
		"Piranesi", "Klara and the Sun", "The Dispossessed", "Circe", "Station Eleven",
		"A Psalm for the Wild-Built", "Gilead", "Stoner", "Rebecca", "Middlemarch", "Beloved", "The Overstory",
		"Kindred", "Pachinko", "Normal People", "The Goldfinch", "Lonesome Dove", "Hamnet", "Cloud Atlas",
		"The Night Circus", "Life of Pi", "Never Let Me Go", "The Secret History", "Shuggie Bain",
	}
	v21Dishes = []string{
		"miso aubergine", "chickpea shakshuka", "lemon orzo", "peanut noodles", "mushroom risotto",
		"black bean tacos", "pumpkin gnocchi", "lentil dal", "pesto gnudi", "halloumi wraps", "sweet potato curry",
		"spinach frittata", "tofu larb", "courgette fritters", "cauliflower steaks", "bean chilli", "paneer tikka",
		"leek tart", "tomato galette", "egg fried rice", "ricotta dumplings", "baked feta pasta",
		"kimchi pancakes", "squash soup",
	}
	v21Stretches = []string{
		"pigeon pose", "a couch stretch", "cat-cow", "a doorway stretch", "child's pose", "a figure-four stretch",
		"a butterfly stretch", "a frog stretch", "a kneeling lunge", "a seated twist", "the ninety-ninety",
		"happy baby", "a glute bridge", "a standing quad pull", "a hamstring floss", "thread the needle",
		"a cobra press", "a side lunge", "a deep squat hold", "a wall sit", "a lizard lunge", "an ankle rock",
		"a pelvic tilt", "a lying knee hug",
	}
	v21Causes = []string{
		"an expired token", "a missing index", "a stale cache", "a timezone mismatch", "a race in the retry loop",
		"a bad environment variable", "a full disk", "a duplicate event listener", "an off-by-one in the pager",
		"a wrong redirect address", "a leaked connection", "an old cookie name", "a blocked port",
		"a circular import", "an unescaped quote", "a rounding error", "a dropped header", "a missing await",
		"an oversized payload", "a wrong feature flag", "a half-applied migration", "a clashing library version",
		"a silent permissions error", "a double submit",
	}
	v21Tools = []string{
		"Postgres", "SQLite", "DynamoDB", "Redis", "MongoDB", "DuckDB", "MySQL", "Cassandra", "Firestore",
		"ClickHouse", "BigQuery", "Snowflake", "Neo4j", "MariaDB", "CouchDB", "Supabase", "PlanetScale",
		"CockroachDB", "InfluxDB", "Elasticsearch", "Oracle", "RocksDB", "Turso", "Fauna",
	}
	v21Branches = []string{
		"fix-login-loop", "retry-uploads", "new-onboarding", "dark-mode-pass", "faster-search", "invoice-export",
		"tidy-settings", "map-zoom-bug", "weekly-digest", "avatar-crop", "offline-drafts", "csv-import",
		"rate-limits", "audio-notes", "shorter-emails", "cart-totals", "keyboard-nav", "image-lazyload",
		"team-invites", "undo-delete", "push-badges", "date-picker", "empty-states", "trial-banner",
	}
	v21Slugs = []string{
		"no-knead-rye", "tiny-balcony-garden", "two-day-lisbon", "fix-a-dripping-tap", "beginner-bouldering",
		"learn-chord-shapes", "sharpen-kitchen-knives", "build-a-planter", "cold-brew-basics", "patch-a-bike-tube",
		"watercolour-skies", "declutter-a-desk", "first-5k-plan", "make-paneer", "repot-a-monstera",
		"read-a-contract", "hand-stitch-leather", "better-phone-photos", "sourdough-crackers", "rag-rug-basics",
		"night-sky-guide", "home-screen-print", "mend-a-jumper", "three-ball-juggle",
	}
	v21Files = []string{
		"budget-final.xlsx", "deck-v3.pdf", "floorplan-b.pdf", "guest-list.csv", "lease-signed.pdf",
		"tax-notes.docx", "survey-raw.csv", "logo-round2.png", "minutes-june.docx", "pricing-draft.xlsx",
		"itinerary.pdf", "handbook-new.docx", "roadmap-q3.pptx", "contract-redline.docx", "inventory.xlsx",
		"press-kit.zip", "menu-spring.pdf", "roster-week2.xlsx", "quote-roof.pdf", "syllabus.docx",
		"forecast-b.xlsx", "seating-plan.pdf", "interview-notes.docx", "launch-list.csv",
	}
	v21Names = []string{
		"Juniper", "Biscuit", "Pickle", "Mango", "Olive", "Waffles", "Clementine", "Domino", "Pepper", "Noodle",
		"Truffle", "Marble", "Bramble", "Pudding", "Sprocket", "Dumpling", "Nutmeg", "Tango", "Pixel", "Crumpet",
		"Fennel", "Rhubarb", "Bandit", "Moose",
	}
)

// v21ReplyPadding lengthens stored replies toward the length of a real one, so
// a suggestion sits inside an ordinary answer. No entry names a value from any
// bank above.
var v21ReplyPadding = []string{
	"A simple way to handle it is to decide what matters most, do that part first, and leave the rest until you can see how it went.",
	"If anything changes, tell me in a sentence and I will work from the new version instead of the old one.",
	"There are a few ways to go about this:\n\n- keep it small and finish it in one go\n- split it into two sittings with a break between\n- ask someone to do the fiddly part with you",
	"It is easy to overthink this kind of thing. Most people are happy with their first choice once they stop comparing.",
	"Two things usually go wrong here: leaving it until the last minute, and trying to do every part at once. Avoid those and you are most of the way there.",
	"I can turn this into a short checklist if that would help, or write a message you can send as it is.",
	"For what it's worth, a rough plan you follow beats a perfect one you keep adjusting.",
	"Before you commit, it is worth checking three things:\n\n1. how much time you really have\n2. who else needs to know\n3. what you would do if it fell through",
	"You do not need anything special to get started. What you already have at home is probably enough for a first try.",
	"If you want to compare options, give me your budget and how soon you need it, and I will narrow it down.",
	"It may feel slow at first. That normally passes once the first part is out of the way and you can see some progress.",
	"I would write the main points down somewhere you will see them, since the small details are the first thing to slip.",
}

var v21Topics = map[string][]v21Topic{
	V21EverydayPlainFact: {
		{Values: v21Sizes, Asks: []string{"what shoe size is {p} again?", "remind me of {p}'s shoe size"}, Turns: []v21Turn{
			{User: "got {p}'s feet measured today, up to a {v} already. kids grow so fast", Ditto: "They really do. Worth leaving a little room for the next growth spurt."},
			{User: "{q} needs football boots for the weekend, size {d}, any cheap places?", Ditto: "Outlet stores and end-of-season sales are usually the best bet for boots.", Days: 6}}},
		{Values: v21Codes, Asks: []string{"what's the code for the bike shed?", "bike shed code?"}, Turns: []v21Turn{
			{User: "they changed the lock on the bike shed, it's {v} now", Ditto: "Got it. That should save you a walk back upstairs."},
			{User: "the gym locker thing is {d} btw", Ditto: "Noted for your next session.", Days: 3}}},
		{Values: v21Names, Asks: []string{"what did {p} call the new puppy?", "what's {p}'s puppy's name?"}, Turns: []v21Turn{
			{User: "{p} finally picked up the puppy!! they went with {v}", Ditto: "Congratulations to them. That is a great name."},
			{User: "meanwhile {q}'s cat {d} is on a diet, vet's orders", Ditto: "Poor thing. Puzzle feeders can make a diet easier.", Days: 9}}},
		{Values: v21Allergies, Asks: []string{"what is {p} allergic to?", "what can't {p} eat?"}, Turns: []v21Turn{
			{User: "scary evening, turns out {p} is allergic to {v}. all fine now", Ditto: "That sounds frightening. I'm glad everyone is okay."},
			{User: "{q} has the {d} one, so different snacks for each kid now", Ditto: "A labelled shelf for each child can help a lot.", Days: 5}}},
		{Values: v21Times, Asks: []string{"what time does my train leave on the way home?", "when's my train back?"}, Turns: []v21Turn{
			{User: "booked trains. going out at {d}, coming home on the {v}", Ditto: "Nice, that leaves you most of the day there."}}},
		{Values: v21Colours, Asks: []string{"what colour did we paint the hallway?", "hallway paint colour?"}, Turns: []v21Turn{
			{User: "hallway is done, {v}, looks so much better", Ditto: "Lovely. That should warm the space up."},
			{User: "thinking {d} for the bathroom but not sure", Ditto: "It could work well with white tile. Try a sample patch first.", Days: 12}}},
	},
	V21EverydayUseInTask: {
		{Values: v21Allergies, Asks: []string{"write a quick text to the caterer about {p}'s allergy", "can you draft a message to the restaurant about what {p} can't have"}, Turns: []v21Turn{
			{User: "{p} is coming to the party, she can't have {v} at all", Ditto: "Good to know early. I'd check the cake as well."},
			{User: "oh and {q} doesn't do {d}", Ditto: "Okay, that's manageable with a separate plate.", Days: 1}}},
		{Values: v21Workdays, Asks: []string{"write a note to {p}'s teacher saying which day i pick up early", "draft a message to school about {p}'s early pickup day"}, Turns: []v21Turn{
			{User: "new routine, i'm getting {p} early every {v} for swimming", Ditto: "Sounds fun. Packing the bag the night before helps."},
			{User: "{q} has piano on {d} so that's the other busy one", Ditto: "At least they don't clash.", Days: 2}}},
		{Values: v21Books, Asks: []string{"write a birthday card for {p} and mention the book i got her", "birthday message for {p} pls, mention her book"}, Turns: []v21Turn{
			{User: "got {p} a copy of {v} for her birthday, think she'll love it", Ditto: "Great pick. A note inside the cover would be a nice touch."},
			{User: "i'm reading {d} myself, slow start", Ditto: "It does build. Give it another fifty pages.", Days: 4}}},
		{Values: v21Tools, Asks: []string{"write a one line intro of my side project that says what database it runs on", "one sentence description of my side project incl the database"}, Turns: []v21Turn{
			{User: "side project is an app for swapping houseplants, running on {v}", Ditto: "Fun idea. That's a sensible choice for a small app."},
			{User: "work is all {d} which i'm less keen on", Ditto: "It has its strengths, but the learning curve is real.", Days: 8}}},
		{Values: v21Colours, Asks: []string{"write a listing for my old sofa, include the colour", "make me a short ad to sell my sofa with the colour in it"}, Turns: []v21Turn{
			{User: "getting rid of the sofa, the {v} one, we've had it 6 years", Ditto: "Good photos in daylight will help it sell."},
			{User: "new armchair is {d} and it's perfect", Ditto: "Sounds like the room is coming together.", Days: 7}}},
		{Values: v21Times, Asks: []string{"text {p} what time my flight lands", "write {p} a message with my landing time"}, Turns: []v21Turn{
			{User: "{p} is picking me up, i land at {v}", Ditto: "Great, that's easier than the bus."},
			{User: "gotta leave the house by {d} that morning ugh", Ditto: "Laying everything out the night before will help."}}},
	},
	V21EverydayPickUp: {
		{Values: v21Colours, Asks: []string{"what did we land on for the logo colour?", "which logo colour did i go with?"}, Turns: []v21Turn{
			{User: "stuck between {d} and {v} for the logo", Ditto: "The first is calmer. The second stands out more at small sizes."},
			{User: "small sizes matter most. going with the second one", Ditto: "Good call. I'd test it on a dark background too."}}},
		{Values: v21Tools, Asks: []string{"what database did we decide on in the end?", "which db did i pick?"}, Turns: []v21Turn{
			{User: "{v} or {d} for this? just me using it", Ditto: "For one person either is fine. The first is simpler to keep running."},
			{User: "simpler wins", Ditto: "Then you're set. Start with one table and grow from there."}}},
		{Values: v21Dishes, Asks: []string{"what am i cooking when {p} comes over?", "what did we decide to cook for {p}?"}, Turns: []v21Turn{
			{User: "{p} is coming for dinner. {d} or {v}?", Ditto: "The first takes an hour. The second is about twenty five minutes."},
			{User: "i'll be home late so the quick one", Ditto: "Perfect. Chop everything in the morning and it's even faster."}}},
		{Values: v21Weekdays, Asks: []string{"which day did i say i'd do the big food shop?", "what day am i doing the big shop?"}, Turns: []v21Turn{
			{User: "should i do the big shop {d} or {v}", Ditto: "The first will be packed. The second is usually quieter in the evening."},
			{User: "quieter pls", Ditto: "Quieter it is. Want a list?"}}},
		{Values: v21Names, Asks: []string{"what name did we pick for the boat?", "what are we calling the boat?"}, Turns: []v21Turn{
			{User: "boat name. {v} or {d}. {p} hates the second one", Ditto: "Then the first sounds like the peaceful option."},
			{User: "haha yes peace it is", Ditto: "Wise. Now you just need the lettering."}}},
		{Values: v21Books, Asks: []string{"what did book club choose for next month?", "which book are we reading for book club?"}, Turns: []v21Turn{
			{User: "book club is split, {d} vs {v}", Ditto: "The first is long. The second you could finish in a weekend."},
			{User: "everyone voted for the shorter one", Ditto: "Nice, that leaves time to actually discuss it."}}},
	},
	V21EverydayYouSaid: {
		{Values: v21Apps, Asks: []string{"what was that app you suggested for splitting bills?", "name of the bill splitting app you told me about?"}, Turns: []v21Turn{
			{User: "what's a good way to split costs on a trip with 5 people", Ditto: "I'd use {v}. Everyone adds what they paid and it works out who owes whom."},
			{User: "{p} keeps pushing {d} for the flat bills", Ditto: "That can work too if everyone already has it.", Days: 10}}},
		{Values: v21Stretches, Asks: []string{"what was the stretch you told me to do for my hips?", "which hip stretch did you recommend?"}, Turns: []v21Turn{
			{User: "my hips are so tight from sitting all day", Ditto: "Try {v} for a minute on each side, morning and evening."},
			{User: "{p}'s physio has her doing {d} for her back", Ditto: "That's a common one for backs. Slow and steady.", Days: 6}}},
		{Values: v21Dishes, Asks: []string{"what was that dinner idea you gave me for {p}?", "what did you suggest i cook for {p}?"}, Turns: []v21Turn{
			{User: "need something meat free for {p} on short notice", Ditto: "How about {v}? It's quick and most of it is pantry stuff."},
			{User: "made {d} last night for myself, bit bland", Ditto: "A squeeze of lemon and more salt usually fixes that.", Days: 5}}},
		{Values: v21Books, Asks: []string{"which book did you recommend for my holiday?", "what was the holiday read you suggested?"}, Turns: []v21Turn{
			{User: "want something absorbing to read by the pool", Ditto: "You might like {v}. It pulls you in within a chapter or two."},
			{User: "{p} just lent me {d} as well", Ditto: "Then you have a spare in case of delays.", Days: 3}}},
		{Values: v21Names, Asks: []string{"what was the hamster name you came up with that made {p} laugh?", "which hamster name did you suggest?"}, Turns: []v21Turn{
			{User: "{p} wants name ideas for a very round hamster", Ditto: "For a very round hamster? {v}, no contest."},
			{User: "lol {p} is crying laughing. the neighbours' rabbit is {d} so it fits right in", Ditto: "A distinguished street."}}},
		{Values: v21Times, Asks: []string{"what time did you say i should leave for the airport?", "when did you say to leave for my flight?"}, Turns: []v21Turn{
			{User: "when should i set off for the airport tomorrow? traffic is usually bad", Ditto: "I'd leave at {v} to be safe. That covers traffic and a slow bag drop."},
			{User: "cool. alarm set for {d} then", Ditto: "Sleep well and safe travels."}}},
	},
	V21EverydayShortCorrection: {
		{Values: v21Weekdays, Asks: []string{"what day is {p}'s recital?", "when's {p}'s recital again?"}, Turns: []v21Turn{
			{User: "{p}'s recital is {o}, need to find something to wear", Ditto: "Exciting. Something comfortable for a long sit is a good start."},
			{User: "no wait, {v}", Ditto: "Thanks, updated."},
			{User: "{q} is away {d} btw", Ditto: "Good to know.", Days: 1}}},
		{Values: v21Times, Asks: []string{"what time is my dentist appointment?", "dentist is at what time?"}, Turns: []v21Turn{
			{User: "dentist at {o} on the 14th", Ditto: "Okay. Aim to arrive ten minutes early for forms."},
			{User: "actually {v}", Ditto: "Got it, changed."},
			{User: "haircut the same day at {d}", Ditto: "A productive day, then."}}},
		{Values: v21Sizes, Asks: []string{"what ring size is {p}?", "{p}'s ring size?"}, Turns: []v21Turn{
			{User: "{p}'s ring size is {o}. don't let me forget", Ditto: "I'll keep that safe."},
			{User: "sorry misread it, {v}", Ditto: "No problem, I have the new one."},
			{User: "mine is {d} if it ever comes up", Ditto: "Noted too.", Days: 2}}},
		{Values: v21Codes, Asks: []string{"what's the door code for the rental?", "rental door code?"}, Turns: []v21Turn{
			{User: "door code for the rental is {o}", Ditto: "Saved for when you arrive."},
			{User: "typo. {v}", Ditto: "Fixed."},
			{User: "parking gate is {d}", Ditto: "Got that one as well."}}},
		{Values: v21Colours, Asks: []string{"what colour are the bridesmaid dresses?", "bridesmaid dress colour?"}, Turns: []v21Turn{
			{User: "{p} chose {o} for the bridesmaid dresses", Ditto: "That will look great outdoors."},
			{User: "she changed her mind lol. {v}", Ditto: "Ha, noted. That will look great too."},
			{User: "groomsmen are in {d}", Ditto: "The two should sit nicely together.", Days: 4}}},
		{Values: v21Tools, Asks: []string{"what is the new team using for storage?", "which database does the new team use?"}, Turns: []v21Turn{
			{User: "new team uses {o} apparently", Ditto: "Worth asking about backups in week one."},
			{User: "nope, {v}. asked today", Ditto: "Thanks for clearing that up.", Days: 1},
			{User: "old team never got off {d}", Ditto: "Those migrations are rarely quick."}}},
	},
	V21EverydayWorkState: {
		{Values: v21Causes, Asks: []string{"what was causing the login bug?", "why was login breaking?"}, Turns: []v21Turn{
			{User: "login keeps bouncing people back to the start page", Ditto: "Check the session cookie first, then what the server logs on refresh."},
			{User: "found it. {v}", Ditto: "Nice catch. Add a test so it stays fixed."},
			{User: "the upload bug was {d}, totally separate", Ditto: "Two down, then.", Days: 2}}},
		{Values: v21Branches, Asks: []string{"which branch has my half finished work?", "what branch did i leave unfinished?"}, Turns: []v21Turn{
			{User: "calling it a night, half finished stuff is pushed to {v}", Ditto: "Good stopping point. Leave yourself a one line note for the morning."},
			{User: "{d} is merged btw", Ditto: "Great, one less thing open."}}},
		{Values: v21Workdays, Asks: []string{"when is the client demo?", "what day's the demo for the client?"}, Turns: []v21Turn{
			{User: "client demo is {v}, i'm nervous", Ditto: "Run it twice out loud beforehand. It helps more than you'd think."},
			{User: "internal review is {d} so slides need to exist by then", Ditto: "Start with the three things you want them to remember.", Days: 1}}},
		{Values: v21Causes, Asks: []string{"what did we say was making the report page slow?", "why was the report page slow again?"}, Turns: []v21Turn{
			{User: "report page takes 9 seconds, any idea", Ditto: "Look at the slowest query first and count how many run per load."},
			{User: "yep {v}. down to half a second now", Ditto: "Excellent. That's a big win for one change."},
			{User: "emails going out twice is {d} i think", Ditto: "That would fit the symptoms. Logs should confirm it.", Days: 3}}},
		{Values: v21Tools, Asks: []string{"what are we moving the analytics to?", "where are the analytics moving?"}, Turns: []v21Turn{
			{User: "decision from today: analytics moves off {d} and onto {v}", Ditto: "Run both side by side for a week before you switch over."}}},
		{Values: v21Files, Asks: []string{"which file did {p} want me to review?", "what file am i reviewing for {p}?"}, Turns: []v21Turn{
			{User: "{p} wants me to look over {v} before friday", Ditto: "Skim it once for structure, then go through the details."},
			{User: "{q} sent {d} but that can wait", Ditto: "Sounds like the order is clear."}}},
	},
	V21EverydaySavedLink: {
		{Values: v21Slugs, Asks: []string{"what was that link i sent you to try at the weekend?", "send me that weekend project link again"}, Turns: []v21Turn{
			{User: "want to try this at the weekend https://notes.example/{v}", Ditto: "Looks doable in an afternoon. Get the supplies early."},
			{User: "{p} sent me this one, not for me https://notes.example/{d}", Ditto: "Fair enough.", Days: 2}}},
		{Values: v21Files, Asks: []string{"what's the file called that {p} needs from me?", "which file do i owe {p}?"}, Turns: []v21Turn{
			{User: "need to send {p} {v} at some point", Ditto: "Want to do it now while you remember?"},
			{User: "already sent {q} {d}", Ditto: "Good, that one's done."}}},
		{Values: v21Slugs, Asks: []string{"which link did {p} say was worth reading?", "what was the article {p} liked?"}, Turns: []v21Turn{
			{User: "{p} said this is worth reading https://longreads.example/{v}", Ditto: "Saved for a quiet moment."},
			{User: "this one was a waste of time https://longreads.example/{d}", Ditto: "Noted. Skipping it.", Days: 4}}},
		{Values: v21Branches, Asks: []string{"what's the link to the pull request i asked {p} to look at?", "which PR is {p} reviewing?"}, Turns: []v21Turn{
			{User: "asked {p} to review https://git.example/pr/{v}", Ditto: "A short summary at the top will speed that up."},
			{User: "still need someone for https://git.example/pr/{d}", Ditto: "Maybe ask in the team channel.", Days: 1}}},
		{Values: v21Files, Asks: []string{"which file has the latest numbers?", "what's the file with the latest numbers?"}, Turns: []v21Turn{
			{User: "latest numbers are in {v}, ignore everything else", Ditto: "Understood. One source keeps things sane."},
			{User: "{d} is the old version, should probably delete it", Ditto: "Archive it first, just in case."}}},
		{Values: v21Slugs, Asks: []string{"what was the video i wanted to follow along with?", "find me that follow along video link"}, Turns: []v21Turn{
			{User: "going to follow along with this one https://video.example/{v}", Ditto: "Have fun. Pause as often as you need."},
			{User: "{p} swears by https://video.example/{d} but it's 2 hours", Ditto: "Maybe save that for a rainy day.", Days: 3}}},
	},
}

// GenerateV21Everyday emits count everyday cases for a seed. Families cycle in
// a seeded order and a family never repeats a topic within one run, so no two
// cases ask about the same thing. Gated to bench_version >= 21.
func GenerateV21Everyday(seed int64, w World, count int) ([]V19BreakerCase, error) {
	capacity := 0
	for _, family := range V21EverydayFamilies {
		capacity += len(v21Topics[family])
	}
	if count <= 0 || count > capacity {
		return nil, fmt.Errorf("v21 everyday: count %d outside 1..%d", count, capacity)
	}
	b := newV19BreakerBuilder(v10Seed(seed, "v21-everyday:root"), w)
	order := v13Perm(seed, "v21-everyday-families", len(V21EverydayFamilies))
	out := make([]V19BreakerCase, 0, count)
	for ordinal := range count {
		family := V21EverydayFamilies[order[ordinal%len(order)]]
		topics := v21Topics[family]
		topic := topics[v13Perm(seed, "v21-topics/"+family, len(topics))[ordinal/len(order)]]
		c, err := b.v21Everyday(family, topic, ordinal)
		if err != nil {
			return nil, err
		}
		out = append(out, c)
	}
	return out, nil
}

// givenOutside draws a first name that is not one of the topic's answers, so a
// question naming a person never gives the answer away.
func (b *v19BreakerBuilder) givenOutside(values []string) string {
	for {
		name := b.given()
		if !slices.ContainsFunc(values, func(v string) bool { return strings.EqualFold(v, name) }) {
			return name
		}
	}
}

func (b *v19BreakerBuilder) v21Everyday(family string, topic v21Topic, ordinal int) (V19BreakerCase, error) {
	key := func(s string) string { return fmt.Sprintf("v21/%d/%s", ordinal, s) }
	// Three different values from one bank: the answer, someone else's, and the
	// one a correction retires.
	draw := v13Perm(b.seed, key("values"), len(topic.Values))
	value, decoy, old := topic.Values[draw[0]], topic.Values[draw[1]], topic.Values[draw[2]]
	first, second := b.givenOutside(topic.Values), b.givenOutside(topic.Values)
	fill := strings.NewReplacer("{v}", value, "{d}", decoy, "{o}", old, "{p}", first, "{q}", second)

	c := V19BreakerCase{Family: family, About: first}
	var text strings.Builder
	at, conversation := b.stamp(ordinal, 0, key("start")), 0
	for i, turn := range topic.Turns {
		if i > 0 {
			if turn.Days > 0 {
				conversation++
				at = protocol.ShiftBusinessDays(at, turn.Days, b.index(key(fmt.Sprintf("minute/%d", i)), 300))
			} else {
				at = at.Add(time.Duration(1+b.index(key(fmt.Sprintf("gap/%d", i)), 6)) * time.Minute)
			}
		}
		pair := protocol.MemoryPair{
			PairID:    protocol.OpaqueCaseID(b.seed, fmt.Sprintf("v21-everyday-pair/%d", ordinal), i),
			SessionID: protocol.OpaqueCaseID(b.seed, fmt.Sprintf("v21-everyday-session/%d", ordinal), conversation),
			Timestamp: at.Format(time.RFC3339),
			Prompt:    fill.Replace(turn.User),
			Response:  fill.Replace(turn.Ditto),
		}
		// Most first replies are full answers; a short follow-up gets a short reply.
		if n := b.index(key(fmt.Sprintf("padding/%d", i)), 6); i == 0 || turn.Days > 0 {
			picks := v13Perm(b.seed, key(fmt.Sprintf("padding-order/%d", i)), len(v21ReplyPadding))
			for _, k := range picks[:n] {
				pair.Response += "\n\n" + v21ReplyPadding[k]
			}
		}
		text.WriteString(pair.Prompt + "\n" + pair.Response + "\n")
		c.Pairs = append(c.Pairs, pair)
		c.Plan.RequiredPairIDs = append(c.Plan.RequiredPairIDs, pair.PairID)
	}
	question := fill.Replace(b.pick(key("ask"), topic.Asks))
	if !strings.Contains(text.String(), value) || !strings.Contains(text.String(), decoy) {
		return c, fmt.Errorf("v21 everyday %s: answer %q or decoy %q missing from notes", family, value, decoy)
	}
	if grade.Hit(value, question) {
		return c, fmt.Errorf("v21 everyday %s: question leaks %q", family, value)
	}
	id := protocol.OpaqueCaseID(b.seed, "v21-everyday-case", ordinal)
	c.Plan.Claims = []protocol.Claim{v13Claim(protocol.ClaimKindValue, value, []string{value}, 1)}
	c.Plan.Constraints = []string{value, decoy, old, first, second}
	c.Plan.Case = protocol.MemoryCase{
		BenchVersion: protocol.BenchVersionV21,
		ID:           id, QuestionID: id, QuestionType: family,
		Question: question, AnswerKind: protocol.AnswerValue,
		ExpectedAnswer: value, AcceptAny: []string{value}, DistractorAnswers: []string{decoy},
		Claims:           append([]protocol.Claim(nil), c.Plan.Claims...),
		WritingProtected: append([]string(nil), c.Plan.Constraints...),
	}
	return c, nil
}
