package temporalpack

import (
	"fmt"
	"strings"
)

// Theme is one setting a case is written in: what the items are, what the
// claim codes look like, where things are kept, and the small talk that
// buries a fact inside a long message. Every theme's values are disjoint from
// every other theme's, so no value of one case can appear inside another's.
type Theme struct {
	Key      string
	Item     string   // singular noun for one item ("instrument")
	Items    string   // plural noun
	Mods     []string // first word of an item name
	Bases    []string // second word of an item name
	Tag      string   // what a claim code is called ("loan tag")
	Tags     string   // plural
	Prefix   string   // claim code prefix ("LT")
	Slot     string   // numbered storage spot ("locker")
	Slots    string
	Sites    []string // where slots are ("the Quayside branch")
	Rooms    []string // first word of a named room
	RoomKind []string // second word of a named room ("room", "studio")
	RoomWord string   // what to call a named room in a question ("practice room")
	Staff    string   // who moves things ("the desk volunteers")
	Small    []string // theme small talk, may use {site}, {slot}, and {n}
	Asks     []string // closing requests in a long message
	Replies  []string // assistant replies that restate nothing
}

// ItemPool lists every item name a theme can produce.
func (t *Theme) ItemPool() []string {
	out := make([]string, 0, len(t.Mods)*len(t.Bases))
	for _, m := range t.Mods {
		for _, b := range t.Bases {
			out = append(out, m+" "+b)
		}
	}
	return out
}

// RoomPool lists every named room a theme can produce.
func (t *Theme) RoomPool() []string {
	out := make([]string, 0, len(t.Rooms)*len(t.RoomKind))
	for _, r := range t.Rooms {
		for _, k := range t.RoomKind {
			out = append(out, r+" "+k)
		}
	}
	return out
}

// Code draws a fresh claim code for the theme.
func (b *Builder) Code(t *Theme) string {
	for {
		c := fmt.Sprintf("%s-%d", t.Prefix, 1000+b.Rng.Intn(9000))
		if b.Claim("code:" + c) {
			return c
		}
	}
}

// SlotAt draws a fresh numbered slot at a site, e.g. "locker 14 at the
// Quayside branch".
func (b *Builder) SlotAt(t *Theme, site string) string {
	for {
		s := fmt.Sprintf("%s %d at %s", t.Slot, 2+b.Rng.Intn(78), site)
		if b.Claim("slot:" + s) {
			return s
		}
	}
}

func fill(s string, kv ...string) string {
	return strings.NewReplacer(kv...).Replace(s)
}

var themes = []*Theme{
	{
		Key: "library", Item: "instrument", Items: "instruments",
		Mods:  []string{"walnut", "cedar", "maple", "rosewood", "ebony", "spruce", "birch", "cherry", "alder", "larch", "poplar", "beech", "willow", "hazel", "mahogany", "sycamore", "yew", "pearwood", "chestnut", "linden", "cypress", "juniper"},
		Bases: []string{"dulcimer", "mandolin", "cello", "viola", "banjo", "zither", "bouzouki", "cittern", "lute", "psaltery", "ukulele", "balalaika", "harpsichord", "recorder", "fiddle", "guitar"},
		Tag:   "loan tag", Tags: "loan tags", Prefix: "LT",
		Slot: "locker", Slots: "lockers",
		Sites:    []string{"the Quayside branch", "the Harrow Street branch", "the Millbrook branch", "the Fenwick Road branch"},
		Rooms:    []string{"Heron", "Wren", "Lark", "Finch", "Plover", "Curlew", "Kestrel", "Merlin", "Siskin", "Linnet", "Dunlin", "Bittern", "Avocet", "Shrike", "Redwing", "Fieldfare", "Ouzel", "Godwit", "Sanderling", "Whimbrel", "Goldcrest", "Nightjar", "Pipit", "Bunting"},
		RoomKind: []string{"room", "studio", "loft"},
		RoomWord: "practice room", Staff: "the desk volunteers",
		Small: []string{
			"The heating at {site} is acting up again, so the back rooms were freezing all afternoon.",
			"Somebody left the door of {slot} {n} at {site} unlocked overnight, which is the third time this month.",
			"We ran out of string sets at {site} and the order won't land until next week.",
			"The Saturday beginners' circle at {site} had fourteen people, which is a record.",
			"I spent an hour relabelling the shelves at {site} because the old stickers were peeling.",
			"Half the volunteers at {site} are off with the same cold.",
			"The tuning room at {site} still smells of varnish from the repairs.",
			"A parent at {site} asked whether we lend sheet music too, and I had no idea what to say.",
			"The new booking sheet at {site} is confusing everybody, me included.",
			"The coffee machine in the staff room at {site} finally died.",
			"There was a leak above {slot} {n} at {site}, nothing got wet but it was close.",
			"The insurance assessor walked round {site} and mostly asked about the fire doors.",
			"Two of the music stands at {site} have bent legs and nobody will admit to it.",
			"We had a busker come into {site} asking to borrow a capo, which was a first.",
		},
		Asks: []string{
			"Can you help me word a short notice about the holiday opening hours?",
			"Could you remind me to email the string supplier on Thursday?",
			"Any ideas for a friendlier sign about returning things on time?",
			"Can you draft two lines for the newsletter about the beginners' circle?",
			"What's a polite way to ask people to stop leaving cases in the corridor?",
		},
		Replies: []string{
			"Here's a short notice you could use: \"We're open reduced hours over the holidays; please check the board by the door before you travel.\" Want a longer version?",
			"Reminder noted for Thursday. If you tell me what you need from the supplier I can draft the email too.",
			"How about: \"Your fellow players are waiting for this one — please bring it back by the date on your slip.\" It keeps it light without nagging.",
			"Sure: \"Our Saturday beginners' circle keeps growing — come along, no experience needed, and the kettle is always on.\"",
			"You could try: \"Please keep the corridor clear so everyone can get through safely — there's space for cases in the rack by the stairs.\"",
		},
	},
	{
		Key: "boatyard", Item: "boat", Items: "boats",
		Mods:  []string{"green", "blue", "red", "grey", "white", "yellow", "black", "cream", "orange", "navy", "maroon", "olive", "silver", "copper", "crimson", "ochre", "turquoise", "violet", "russet", "khaki", "indigo", "pearl"},
		Bases: []string{"dinghy", "skiff", "canoe", "kayak", "punt", "gig", "coracle", "wherry", "tender", "rowboat", "cutter", "sloop", "ketch", "yawl", "pinnace", "lugger"},
		Tag:   "mooring chit", Tags: "mooring chits", Prefix: "MC",
		Slot: "slip", Slots: "slips",
		Sites:    []string{"Gull Point", "Tidewater Quay", "Saltings Yard", "Brantmouth Marina"},
		Rooms:    []string{"Anchor", "Bollard", "Capstan", "Cleat", "Davit", "Fender", "Gaff", "Halyard", "Jib", "Keel", "Lanyard", "Mizzen", "Rudder", "Spar", "Tiller", "Winch", "Bowsprit", "Transom", "Gunwale", "Thwart", "Oarlock", "Painter", "Sheave", "Shackle"},
		RoomKind: []string{"berth", "mooring", "pontoon"},
		RoomWord: "berth", Staff: "the yard crew",
		Small: []string{
			"The wind at {site} was so strong this morning that nobody launched.",
			"Someone tied up badly at {slot} {n} at {site} and the harbourmaster was not impressed.",
			"The fuel pump at {site} is out of order until Friday.",
			"We scraped barnacles at {site} for three hours and I can still smell it.",
			"The new tide tables are pinned up at {site} but half of them blew away.",
			"There was a seal sunning itself next to {slot} {n} at {site}, everyone stopped to watch.",
			"The chandlery at {site} has put its prices up again.",
			"A school group visited {site} and asked about a hundred questions about knots.",
			"The slipway at {site} is getting slippery with weed, someone is going to fall.",
			"The night watch at {site} reported nothing at all, which makes a nice change.",
			"We repainted the bollards at {site} and they look brand new.",
			"The crane at {site} is booked solid for the end of season lift-out.",
			"There's talk of raising the berthing fees at {site} in spring.",
			"A visiting yacht at {site} asked to borrow our pump, which we did not have.",
		},
		Asks: []string{
			"Can you help me write a short sign about the slipway being slippery?",
			"Could you remind me to call the harbourmaster on Monday?",
			"Can you draft a friendly note about the berthing fee consultation?",
			"Any tips for keeping weed off a slipway without harsh chemicals?",
			"What should I put in a welcome note for new members?",
		},
		Replies: []string{
			"Sign idea: \"Caution — slipway slippery below the tide line. Hold the rail and wear grippy shoes.\" Short and clear.",
			"Monday call to the harbourmaster noted. Do you want a list of points to raise?",
			"Draft: \"We're reviewing berthing fees for next year and want your views before anything is decided — drop a note in the office box.\"",
			"Regular stiff brushing at low tide does most of the work; some yards use a pressure washer once a month too.",
			"A welcome note could cover where to park, how to book the crane, who to call out of hours, and the tea fund.",
		},
	},
	{
		Key: "props", Item: "prop", Items: "props",
		Mods:  []string{"velvet", "gilded", "brass", "tin", "wicker", "lacquered", "painted", "plaster", "pewter", "enamel", "bronze", "ivory", "marble", "cobalt", "ebonised", "mirrored", "tapestry", "porcelain", "rattan", "jade-green", "scarlet-lacquer", "silvered"},
		Bases: []string{"throne", "chandelier", "lantern", "mirror", "birdcage", "gramophone", "candelabra", "trunk", "hatstand", "telescope", "globe", "sundial", "screen", "urn", "clock", "sedan"},
		Tag:   "crate number", Tags: "crate numbers", Prefix: "CR",
		Slot: "bay", Slots: "bays",
		Sites:    []string{"the Arden store", "the Gaslight warehouse", "the Old Wick yard", "the Riverside depot"},
		Rooms:    []string{"Portia", "Rosalind", "Miranda", "Juliet", "Ophelia", "Beatrice", "Perdita", "Imogen", "Cordelia", "Helena", "Hermia", "Titania", "Celia", "Marina", "Hippolyta", "Gertrude", "Isabella", "Lavinia", "Emilia", "Paulina", "Cressida", "Calpurnia", "Volumnia", "Thaisa"},
		RoomKind: []string{"bay", "cage", "gallery"},
		RoomWord: "store room", Staff: "the stage crew",
		Small: []string{
			"The forklift at {site} has a flat tyre again.",
			"Someone stacked the flats against {slot} {n} at {site} and now nobody can reach it.",
			"The dress rehearsal ran long and we didn't get back to {site} until midnight.",
			"There's a strange smell of glue at {site} that nobody can trace.",
			"We found an entire box of fake fruit at {site} that nobody remembers buying.",
			"The roof at {site} is leaking over {slot} {n}, we put a bucket under it.",
			"The new stage manager wants every shelf at {site} photographed before the tour.",
			"I tripped over a cable at {site} and nearly took out a whole rail of costumes.",
			"The van to {site} was late because of roadworks on the ring road.",
			"Our insurance man asked for an inventory of {site} by the end of the month.",
			"The paint shop next to {site} is playing very loud music all day.",
			"Two students from the college are helping at {site} this week, they're great.",
			"The lights at {site} keep flickering, the electrician comes on Tuesday.",
			"Someone wrote 'do not touch' on half the boxes at {site} with no explanation.",
		},
		Asks: []string{
			"Can you help me write a short thank-you to the college students?",
			"Could you remind me to chase the electrician on Tuesday?",
			"Can you draft a note asking people to label boxes properly?",
			"Any tips for keeping a damp store from getting mouldy?",
			"What's a good way to organise a photo inventory quickly?",
		},
		Replies: []string{
			"Thank-you draft: \"Huge thanks for your help this week — the store has never looked better and we couldn't have done it without you.\"",
			"Tuesday reminder for the electrician noted. Want me to list the faults to mention?",
			"Draft: \"Please label every box with what's in it and which show it belongs to — unlabelled boxes will be opened and sorted.\"",
			"A dehumidifier and some air flow help most; keep fabric off the floor and check corners every couple of weeks.",
			"Work shelf by shelf, photograph the shelf label first, then each box front; name files by shelf so they sort together.",
		},
	},
	{
		Key: "bikes", Item: "bike", Items: "bikes",
		Mods:  []string{"chrome", "matte", "steel", "carbon", "alloy", "bamboo", "titanium", "scarlet", "teal", "mustard", "lilac", "jade", "amber", "graphite", "magenta", "lime", "plum", "sapphire", "bronze-flake", "coral", "slate", "ivory-white"},
		Bases: []string{"tandem", "roadster", "tourer", "fixie", "recumbent", "folder", "tricycle", "unicycle", "gravel", "cruiser", "commuter", "racer", "trike", "velomobile", "shopper", "cyclocross"},
		Tag:   "frame tag", Tags: "frame tags", Prefix: "FT",
		Slot: "rack", Slots: "racks",
		Sites:    []string{"Canal Wharf", "the Old Station yard", "Ashgrove Works", "the Mill Lane hub"},
		Rooms:    []string{"Granary", "Maltings", "Ropewalk", "Sawmill", "Brewhouse", "Forge", "Kiln", "Smithy", "Cooperage", "Chandlery", "Dyeworks", "Foundry", "Weavery", "Pottery", "Bakehouse", "Icehouse", "Dovecote", "Boathouse", "Coachhouse", "Toll", "Lockkeeper", "Signal", "Pumphouse", "Gatehouse"},
		RoomKind: []string{"shed", "store", "annexe"},
		RoomWord: "shed", Staff: "the workshop volunteers",
		Small: []string{
			"The pump at {site} is missing its valve adapter again.",
			"Someone chained their own bike to {slot} {n} at {site} and left it for a week.",
			"We fixed eleven punctures at {site} on Saturday, a new record.",
			"The workshop at {site} needs a proper bench vice, the old one is wobbling.",
			"There's a puddle at the entrance to {site} that never dries out.",
			"A kid at {site} learned to ride without stabilisers today, everyone cheered.",
			"The grease at {site} has got everywhere, including the kettle.",
			"Our tool board at {site} is missing three spoke keys.",
			"The council finally fixed the light outside {site}.",
			"We had a donation of twenty old saddles at {site}, most of them cracked.",
			"The rain came through the roof over {slot} {n} at {site}.",
			"Volunteer night at {site} was quiet, just four of us.",
			"A courier came to {site} asking if we do brake bleeds, we don't yet.",
			"The radio at {site} only gets one station and it's all phone-ins.",
		},
		Asks: []string{
			"Can you help me write a short post asking for spare spoke keys?",
			"Could you remind me to ring the council about the roof?",
			"Can you draft a sign about not chaining private bikes to our racks?",
			"Any ideas for a beginner maintenance session plan?",
			"What should go in a basic puncture kit for volunteers?",
		},
		Replies: []string{
			"Post draft: \"Got spare spoke keys gathering dust? The workshop would love them — drop them in on any volunteer night.\"",
			"Council reminder noted. Want me to draft what to say about the roof?",
			"Sign: \"These racks are for workshop bikes only — private bikes left here may be moved.\" Polite but firm.",
			"Session plan: tyre levers and punctures first, then brakes, then chain cleaning; finish with a quick safety check routine.",
			"A basic kit: levers, patches, glue or self-adhesive patches, a mini pump, a spare tube, and a rag.",
		},
	},
	{
		Key: "kitchen", Item: "pan", Items: "pans",
		Mods: []string{"stoneware", "earthenware", "terracotta", "glazed", "speckled", "fluted", "dented", "polished", "hammered", "cast-iron", "aluminium",
			"nonstick", "ceramic", "granite", "oval", "lidded", "vintage", "two-handled", "heavy-based", "blue-rimmed", "spun-steel", "tin-lined"},
		Bases: []string{"stockpot", "skillet", "tagine", "wok", "griddle", "roaster", "steamer", "casserole", "saucepan", "colander", "platter", "tureen"},
		Tag:   "kit number", Tags: "kit numbers", Prefix: "KN",
		Slot: "shelf", Slots: "shelves",
		Sites: []string{"the Bramley Street kitchen", "the Old Dairy", "the Corn Exchange kitchen", "the Wharf Road unit"},
		Rooms: []string{"Sorrel", "Fennel", "Chervil", "Lovage", "Tarragon", "Marjoram", "Borage", "Hyssop", "Angelica", "Caraway", "Nutmeg", "Saffron",
			"Cardamom", "Clove", "Fenugreek", "Mace", "Anise", "Cumin", "Paprika", "Sumac", "Allspice", "Cassia", "Galangal", "Dill"},
		RoomKind: []string{"pantry", "larder", "cupboard"},
		RoomWord: "store cupboard", Staff: "the kitchen team",
		Small: []string{
			"The extractor fan at {site} is making a horrible rattle again.",
			"Someone put a wet tray on {slot} {n} at {site} and the paper lining is ruined.",
			"The fridge at {site} was two degrees too warm this morning, we logged it.",
			"We did forty covers out of {site} for the school lunch and nobody complained.",
			"The dishwasher at {site} keeps stopping halfway through.",
			"The environmental health visit at {site} went fine, they liked the labelling.",
			"There's a sticky patch on the floor by {slot} {n} at {site} that won't shift.",
			"The bread delivery to {site} came an hour late.",
			"We ran out of gloves at {site} and had to borrow a box.",
			"The new oven at {site} runs hot, everything browns too fast.",
			"The back door at {site} is sticking in the damp weather.",
			"Two of the volunteers at {site} did their food hygiene course this week.",
			"The gas engineer is coming to {site} on Wednesday.",
			"The bins at {site} were not collected again.",
		},
		Asks: []string{
			"Can you help me write a short sign about labelling food with dates?",
			"Could you remind me to call the gas engineer on Wednesday?",
			"Can you draft a thank-you note for the school?",
			"Any tips for keeping a busy kitchen floor less slippery?",
			"What should go on a simple cleaning rota for the weekend?",
		},
		Replies: []string{
			"Sign idea: \"Everything in the fridge needs a name and a date — unlabelled food goes on Friday.\"",
			"Wednesday reminder for the gas engineer noted. Want a list of things to ask about?",
			"Draft: \"Thank you for having us — it was lovely cooking for you, and the thank-you cards made our week.\"",
			"Mop little and often, use a degreaser near the fryer, and put rubber mats by the sinks.",
			"A weekend rota could cover fridges, floors, bins, surfaces and a last walk-round, each with a name next to it.",
		},
	},
	{
		Key: "garden", Item: "tool", Items: "tools",
		Mods: []string{"galvanised", "stainless", "forged", "folding", "telescopic", "ratchet", "hickory", "riveted", "oiled", "slim", "sturdy",
			"short-handled", "broad", "narrow", "border", "ash-handled", "rust-proof", "lightweight", "heavy-duty", "green-handled", "cranked", "serrated"},
		Bases: []string{"spade", "hoe", "rake", "pitchfork", "trowel", "shears", "loppers", "edger", "dibber", "sieve", "wheelbarrow", "scythe"},
		Tag:   "tool tag", Tags: "tool tags", Prefix: "TT",
		Slot: "hook", Slots: "hooks",
		Sites: []string{"Hollins Lane allotments", "the Meadowbank plots", "Station Road gardens", "the Glebe field"},
		Rooms: []string{"Primrose", "Bluebell", "Foxglove", "Cowslip", "Campion", "Speedwell", "Teasel", "Vetch", "Clover", "Burdock", "Comfrey", "Dandelion",
			"Chicory", "Mallow", "Tansy", "Betony", "Agrimony", "Celandine", "Woundwort", "Bugle", "Toadflax", "Knapweed", "Meadowsweet", "Cranesbill"},
		RoomKind: []string{"hut", "lean-to", "cabin"},
		RoomWord: "hut", Staff: "the plot volunteers",
		Small: []string{
			"The water butts at {site} are nearly empty after the dry spell.",
			"Somebody hung a muddy coat on {slot} {n} at {site} and left it for a week.",
			"The slugs at {site} have eaten every single lettuce.",
			"We had a work party at {site} and cleared the whole back hedge.",
			"The gate at {site} won't latch properly any more.",
			"A robin has been following everyone around at {site}.",
			"The compost bays at {site} need turning.",
			"There's a wasp nest under the roof near {slot} {n} at {site}.",
			"The seed swap at {site} was busier than last year.",
			"Someone's runner beans at {site} are taller than the fence.",
			"The path at {site} is flooded again after the rain.",
			"The committee wants new signs for {site}.",
			"Rabbits got into the corner plots at {site} overnight.",
			"The tap at {site} drips constantly.",
		},
		Asks: []string{
			"Can you help me write a short notice about the water butts?",
			"Could you remind me to call the council about the gate?",
			"Can you draft a welcome note for new plot holders?",
			"Any tips for keeping slugs off lettuces without pellets?",
			"What should go on a list of shared jobs for the work party?",
		},
		Replies: []string{
			"Notice: \"Water butts are low — please use watering cans, not hoses, until we've had some rain.\"",
			"Council reminder about the gate noted. Want me to draft what to say?",
			"Welcome draft: \"Welcome to the plots! The shed code is on the board, tools go back on their hooks, and the kettle is always on.\"",
			"Beer traps, copper tape, night-time patrols with a torch, and encouraging frogs all help.",
			"A shared list could cover hedges, paths, compost, the water butts, and tidying the shed.",
		},
	},
}

var commonSmall = []string{
	"My sister is visiting next weekend and wants to go to the coast.",
	"The bus was twenty minutes late again this morning.",
	"I've been trying to cut back on coffee, with mixed results.",
	"It rained all day and the garden is basically a pond.",
	"I finally finished that crime novel everyone kept recommending.",
	"My neighbour's dog has started howling at the bin lorry.",
	"I'm thinking about signing up for the autumn half marathon.",
	"The new bakery on the corner does excellent cinnamon buns.",
	"I spent the evening sorting out my tax paperwork, which was grim.",
	"My phone screen cracked when I dropped it on the stairs.",
	"We had a long meeting about the budget and decided almost nothing.",
	"I'm trying to learn a bit of Portuguese before the trip.",
	"The heating bill this quarter was higher than I expected.",
	"My nephew turns seven on Sunday and wants a dinosaur cake.",
	"I walked home along the river and saw a kingfisher by the weir.",
	"The supermarket has moved everything around again.",
}

var openers = []string{
	"Long day today.", "Quick catch-up before I forget everything.", "Okay, notes from this week.",
	"Bit of a ramble, sorry.", "Evening! Lots going on.", "Writing this on the bus.",
	"Right, where to start.", "Just got home.", "Morning, quick brain dump.", "Busy one today.",
}
