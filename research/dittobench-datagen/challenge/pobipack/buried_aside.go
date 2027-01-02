package pobipack

import (
	"fmt"
	"math/bits"
	"math/rand/v2"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/ditto-assistant/dittobench-datagen/challenge"
	"github.com/ditto-assistant/dittobench-datagen/protocol"
)

// Buried-aside adversarial retrieval (PoBI family 8:
// buried-aside-adversarial-retrieval).
//
// Each memory turn is a long 15-to-20-sentence multi-update personal diary
// entry containing:
//   - One buried-aside target fact using a syntactic key shift between memory
//     ("the <sub> at <Site>") and question ("<Site>'s <sub>" / "the <Site> <sub>").
//   - Layered lexical-echo interference (planning echoes, neutral site echoes,
//     sub-key echoes, decoy item mentions, everyday life notes).
//   - Balanced 2D composite-key allocation across (site, sub) pairs so neither
//     site alone nor sub alone identifies the stored item.
//   - Bitset-backed stratified sibling-key dump guards:
//     up to 2 other-sub-at-same-site + up to 2 same-sub-at-other-site
//     (wave-concentrated when available) + up to 4 max-coverage decoy items.
//
// Council porting fixes applied:
//   1. Generalized across 4 everyday personal-memory domains (home-storage,
//      community-library, travel-packing, pantry-garden) instead of fixed
//      gardening templates.
//   2. Removed the hardcoded 450-char KeyEndMax cutoff: the buried aside is
//      placed uniformly across ALL interior sentence slots (1..n-2), regularly
//      landing past char offset 600–1,800+ on 15–20-sentence turns.
//   3. Removed oracle-stopword hacks; natural English values and phrasing only.

type baDomain struct {
	name          string
	sites         []string
	subs          []string
	items         []string
	asideForms    []string // memory uses "the {sub} at {site}" or "{sub} in {site}"
	askForms      []string // question shifts syntax to "{site}'s {sub}" / "the {site} {sub}"
	planEchoes    []string // mentions {site} in a planning/future context
	neutralEchoes []string // mentions {site} in an unrelated maintenance/errand sentence
	subEchoes     []string // mentions {sub} in a generic context
	decoyForms    []string // mentions an unrelated decoy item {decoy}
	lifeNotes     []string // everyday personal diary filler sentences
}

type baKey struct {
	site int
	sub  int
}

// chooseCompositeKeys selects count distinct (site, sub) pairs from a
// balanced 2D grid so every selected site appears with multiple subs and every
// selected sub appears across multiple sites whenever count >= 6.
func chooseCompositeKeys(r *rand.Rand, numSites, numSubs, count int) []baKey {
	// Choose a balanced sub-grid dimensions (rows x cols >= count) so sibling
	// keys along BOTH axes exist densely.
	rows, cols := 3, 3
	for rows*cols < count {
		if rows <= cols && rows < numSites {
			rows++
		} else if cols < numSubs {
			cols++
		} else if rows < numSites {
			rows++
		} else {
			break
		}
	}
	if rows > numSites {
		rows = numSites
	}
	if cols > numSubs {
		cols = numSubs
	}

	sitePerm := r.Perm(numSites)[:rows]
	subPerm := r.Perm(numSubs)[:cols]
	grid := make([]baKey, 0, rows*cols)
	for _, s := range sitePerm {
		for _, b := range subPerm {
			grid = append(grid, baKey{site: s, sub: b})
		}
	}
	shuffle(r, grid)
	if count > len(grid) {
		count = len(grid)
	}
	return grid[:count]
}

// selectStratifiedDumpGuard implements bitset-backed stratified sibling-key
// dump-guard selection (up to MaxDistractors = 8):
//   - up to 2 items from the same site with a different sub,
//   - up to 2 items from the same sub at a different site (prioritizing same wave),
//   - remaining slots up to 8 via greedy max-coverage over decoy/sibling items.
func selectStratifiedDumpGuard(targetIdx int, keys []baKey, waves []int, values []string, decoys [][]string) []string {
	target := keys[targetIdx]
	targetVal := values[targetIdx]
	var guard []string
	add := func(v string) bool {
		if v == "" || v == targetVal || slices.Contains(guard, v) {
			return false
		}
		if len(guard) >= challenge.MaxDistractors {
			return false
		}
		guard = append(guard, v)
		return true
	}

	// Stratum 1: up to 2 other-sub-at-same-site items.
	s1 := 0
	for i, k := range keys {
		if i == targetIdx {
			continue
		}
		if k.site == target.site && k.sub != target.sub {
			if add(values[i]) {
				s1++
				if s1 >= 2 {
					break
				}
			}
		}
	}

	// Stratum 2: up to 2 same-sub-at-other-site items, wave-concentrated first.
	s2 := 0
	for _, sameWaveOnly := range []bool{true, false} {
		for i, k := range keys {
			if i == targetIdx || s2 >= 2 {
				continue
			}
			if sameWaveOnly && waves[i] != waves[targetIdx] {
				continue
			}
			if k.sub == target.sub && k.site != target.site {
				if add(values[i]) {
					s2++
				}
			}
		}
	}

	// Stratum 3: bitset max-coverage over remaining sibling/decoy items across records.
	// Build candidate -> bitmask of records where that candidate appears.
	candMask := map[string]uint64{}
	var candOrder []string
	addCand := func(v string, recIdx int) {
		if v == "" || v == targetVal || slices.Contains(guard, v) {
			return
		}
		if _, seen := candMask[v]; !seen {
			candOrder = append(candOrder, v)
		}
		if recIdx < 64 {
			candMask[v] |= uint64(1) << uint(recIdx)
		}
	}
	for i, v := range values {
		if i != targetIdx {
			addCand(v, i)
		}
	}
	for i, ds := range decoys {
		for _, d := range ds {
			addCand(d, i)
		}
	}
	sort.Strings(candOrder)

	var covered uint64
	for len(guard) < challenge.MaxDistractors && len(candOrder) > 0 {
		bestIdx := -1
		bestGain := -1
		bestPop := -1
		for idx, c := range candOrder {
			if slices.Contains(guard, c) {
				continue
			}
			m := candMask[c]
			gain := bits.OnesCount64(m &^ covered)
			pop := bits.OnesCount64(m)
			if gain > bestGain || (gain == bestGain && pop > bestPop) {
				bestGain = gain
				bestPop = pop
				bestIdx = idx
			}
		}
		if bestIdx < 0 {
			break
		}
		chosen := candOrder[bestIdx]
		add(chosen)
		covered |= candMask[chosen]
	}
	return guard
}

func buildBuriedAsideChunk(seed, userID string, n int) ([]rawPair, []rawCase, error) {
	if n <= 0 {
		return nil, nil, nil
	}
	r := stream(seed, "buried-aside", userID)

	// Distribute n cases across our 4 generalized personal-memory domains
	// (council fix #1: not just fixed gardening!). When n is small (e.g. 2–5),
	// pick 1 domain per user so the 2D composite-key grid stays densely populated
	// with sibling keys; when n >= 8 (e.g. single-family mode), spread cleanly
	// across all 4 domains while ensuring each active domain has >= 6 grid records
	// (topping up with unasked sibling background records if needed).
	numDomains := 1
	if n >= 8 {
		numDomains = min(len(baDomains), n/2)
		if numDomains > len(baDomains) {
			numDomains = len(baDomains)
		}
	}
	domPerm := r.Perm(len(baDomains))[:numDomains]
	weights := make([]int, numDomains)
	for i := range weights {
		weights[i] = 1
	}
	domCounts := PlanCounts(weights, n)

	type baRecord struct {
		dom       baDomain
		key       baKey
		siteName  string
		subName   string
		item      string
		decoys    []string
		asked     bool
		waveHint  int
		prompt    string
		response  string
		asidePos  int // byte offset where buried aside starts (for diagnostics)
		pairIdx   int
	}

	var allRecords []*baRecord
	// Track records per domain for stratified sibling dump-guard computation.
	domBuckets := make([][]*baRecord, numDomains)

	for di, domIdx := range domPerm {
		dom := baDomains[domIdx]
		askedCount := domCounts[di]
		// Ensure at least 6 composite keys in this domain so every asked case
		// has >= 2 other-sub-at-same-site AND >= 2 same-sub-at-other-site siblings!
		totalRecs := max(askedCount, 6)
		if totalRecs > len(dom.sites)*len(dom.subs) {
			return nil, nil, fmt.Errorf("buried-aside: domain %s exceeded composite key grid", dom.name)
		}
		keys := chooseCompositeKeys(r, len(dom.sites), len(dom.subs), totalRecs)
		itemPerm := r.Perm(len(dom.items))
		if len(itemPerm) < totalRecs+4 {
			return nil, nil, fmt.Errorf("buried-aside: domain %s needs more items", dom.name)
		}

		// Reserve distinct items for each composite key, plus spare decoy items.
		keyItems := make([]string, totalRecs)
		for i := 0; i < totalRecs; i++ {
			keyItems[i] = dom.items[itemPerm[i]]
		}
		spareDecoys := make([]string, 0, len(itemPerm)-totalRecs)
		for i := totalRecs; i < len(itemPerm); i++ {
			spareDecoys = append(spareDecoys, dom.items[itemPerm[i]])
		}

		for i, k := range keys {
			siteName := dom.sites[k.site]
			subName := dom.subs[k.sub]
			item := keyItems[i]

			// Build a 15-to-20-sentence multi-update personal catchup turn with
			// layered lexical-echo interference + buried aside at a UNIFORM
			// interior sentence position 1..totalSents-2 (council fix #2: NO 450-char cutoff!).
			totalSents := between(r, 15, 20)
			asideSlot := between(r, 1, totalSents-2)

			// Pick 2 decoy items for this turn (never equal to any asked item).
			var turnDecoys []string
			if len(spareDecoys) >= 2 {
				turnDecoys = sample(r, spareDecoys, 2)
			}

			// Build the layered interference sentences (totalSents - 1 sentences).
			var sents []string
			// 1–2 planning echoes mentioning site (without storing the item).
			sents = append(sents, spinPick(r, dom.planEchoes, map[string]string{"site": siteName}))
			// 1–2 neutral echoes mentioning site.
			sents = append(sents, spinPick(r, dom.neutralEchoes, map[string]string{"site": siteName}))
			// 1 sub-key echo mentioning sub in a generic context.
			sents = append(sents, spinPick(r, dom.subEchoes, map[string]string{"sub": subName}))
			// 1–2 decoy item notes.
			for _, d := range turnDecoys {
				sents = append(sents, spinPick(r, dom.decoyForms, map[string]string{"decoy": d}))
			}
			// Fill remaining sentences from everyday life notes (shuffled without repeats).
			lifePerm := r.Perm(len(dom.lifeNotes))
			li := 0
			for len(sents) < totalSents-1 {
				sents = append(sents, spin(r, dom.lifeNotes[lifePerm[li%len(dom.lifeNotes)]], nil))
				li++
			}
			shuffle(r, sents)

			// Assemble buried aside with syntactic form "the {sub} at {site}".
			aside := spinPick(r, dom.asideForms, map[string]string{
				"site": siteName,
				"sub":  subName,
				"item": item,
			})

			// Splice aside cleanly into asideSlot (1..totalSents-2).
			finalSents := make([]string, 0, totalSents)
			finalSents = append(finalSents, sents[:asideSlot]...)
			finalSents = append(finalSents, aside)
			finalSents = append(finalSents, sents[asideSlot:]...)

			prompt := strings.Join(finalSents, " ")
			asidePos := strings.Index(prompt, aside)

			rec := &baRecord{
				dom:      dom,
				key:      k,
				siteName: siteName,
				subName:  subName,
				item:     item,
				decoys:   turnDecoys,
				asked:    i < askedCount,
				waveHint: i % 2,
				prompt:   prompt,
				response: spinPick(r, baReplies, nil),
				asidePos: asidePos,
			}
			allRecords = append(allRecords, rec)
			domBuckets[di] = append(domBuckets[di], rec)
		}
	}

	// Shuffle all records chronologically across the user's timeline.
	shuffle(r, allRecords)
	clock := time.Date(2026, time.September, 1, 8, 45, 0, 0, time.UTC)
	rawPairs := make([]rawPair, len(allRecords))
	for idx, rec := range allRecords {
		clock = clock.Add(time.Duration(65+r.IntN(220)) * time.Minute)
		rec.pairIdx = idx
		rec.waveHint = (idx * 2) / max(1, len(allRecords))
		rawPairs[idx] = rawPair{
			timestamp: clock.Format(time.RFC3339),
			prompt:    rec.prompt,
			response:  rec.response,
			isStory:   true,
		}
	}

	var cases []rawCase
	for _, bucket := range domBuckets {
		keys := make([]baKey, len(bucket))
		waves := make([]int, len(bucket))
		vals := make([]string, len(bucket))
		decoys := make([][]string, len(bucket))
		for i, rec := range bucket {
			keys[i] = rec.key
			waves[i] = rec.waveHint
			vals[i] = rec.item
			decoys[i] = rec.decoys
		}
		for i, rec := range bucket {
			if !rec.asked {
				continue
			}
			guard := selectStratifiedDumpGuard(i, keys, waves, vals, decoys)
			// Hard negatives: first two same-site or same-sub sibling items.
			var dist []string
			for _, g := range guard {
				if len(dist) < 4 {
					dist = append(dist, g)
				}
			}
			// Syntactic key shift in question ("{site}'s {sub}" / "the {site} {sub}").
			qText := capFirst(spinPick(r, baAskLeads, nil) + " " + spinPick(r, rec.dom.askForms, map[string]string{
				"site": rec.siteName,
				"sub":  rec.subName,
			}))

			cases = append(cases, rawCase{
				questionType: fmt.Sprintf("pobi-buried-aside-%s", rec.dom.name),
				question:     qText,
				expected:     rec.item,
				answerKind:   protocol.AnswerValue,
				distractors:  dist,
				dumpGuard:    guard,
				evidenceIdx:  []int{rec.pairIdx},
			})
		}
	}
	return rawPairs, cases, nil
}

var baAskLeads = []string{
	"[Checking my catch-up notes|Looking back through my diary|From my recent entries], ",
	"[Quick question|Remind me|Can you check my notes]: ",
	"[Sorting through everything I mentioned|Going by what I wrote], ",
}

var baReplies = []string{
	"[Sounds like a full day|Quite a lot going on there|Busy stretch] — [I've noted all of that down|saved in your diary|logged].",
	"[Thanks for the catch-up|Good to hear how things are moving along|Got all of those updates], [noted|recorded].",
	"[All logged|Noted everything you mentioned|Saved to your notes] — [hope tomorrow is a bit calmer|glad things are coming together].",
}

// 4 generalized personal-memory domains (council fix #1: breaks out of fixed
// gardening templates with clean, natural English values and zero stopword hacks).
var baDomains = []baDomain{
	{
		name: "home-storage",
		sites: []string{
			"Attic", "Cellar", "Garage", "Loft", "Porch", "Workshop", "Hallway", "Study",
		},
		subs: []string{
			"top shelf", "cedar chest", "corner bin", "wall rack", "brass hook", "side cabinet",
		},
		items: []string{
			"folding camp lantern", "wool picnic blanket", "brass barometer", "spare kettle",
			"copper funnel", "linen tablecloth", "oak chopping board", "enamel teapot",
			"velvet curtain tie", "canvas tool roll", "folding step stool", "glass carafe",
			"tin biscuit box", "leather satchel", "bamboo steamer", "stoneware jug",
			"iron trivet", "porcelain butter dish", "ashwood tray", "pewter candlestick",
			"wicker bread basket", "ceramic mortar", "slate coaster set", "felt draught excluder",
			"walnut nutcracker", "steel thermos", "striped apron", "cotton bunting",
			"birch rolling pin", "glass honey dipper", "bronze doorstop", "cedar coat hanger",
		},
		asideForms: []string{
			"On a quick tidy-up note, I tucked the {item} into the {sub} in the {site} so it stays dry.",
			"By the way, I left the {item} on the {sub} at the {site} before locking up.",
			"Also worth remembering: the {sub} in the {site} now holds the {item}.",
			"In passing, I shifted the {item} straight to the {sub} over in the {site}.",
		},
		askForms: []string{
			"what did I put in the {site} {sub}?",
			"which item is stored in the {site}'s {sub}?",
			"what is currently kept in the {site} {sub}?",
		},
		planEchoes: []string{
			"Next weekend I still want to sweep out the {site} and donate any cracked boxes.",
			"I keep meaning to check the light bulb in the {site} before the evenings draw in.",
			"If the rain lets up on Saturday I might air out the {site} for an hour.",
		},
		neutralEchoes: []string{
			"The latch on the {site} door squeaked again, so I added a drop of oil to the hinge.",
			"I wiped down the windowsill in the {site} after spotting some dust there.",
			"Measured the doorway to the {site} in case we ever buy a narrower rug.",
		},
		subEchoes: []string{
			"I really should line each {sub} with fresh shelf paper once the hardware shop restocks.",
			"Checked whether the {sub} brackets needed tightening before winter.",
			"Wrote a reminder to wipe the handle on every {sub} around the flat.",
		},
		decoyForms: []string{
			"I saw a {decoy} in the charity shop window on the way home, though I walked straight past.",
			"My cousin asked if I had ever used a {decoy}, which reminded me to call her back later.",
			"Read an article comparing a {decoy} to newer models while drinking my morning coffee.",
		},
		lifeNotes: []string{
			"The morning post arrived twenty minutes early with nothing but two brochures.",
			"I tried a new oat bread recipe and the crust came out slightly too crisp.",
			"The neighbour's ginger cat sat on the garden wall watching sparrows for an hour.",
			"Had to run back upstairs because I left my reading glasses beside the kettle.",
			"The bus into town took a detour around the bridge resurfacing works.",
			"Picked up two bunches of daffodils from the stall outside the station.",
			"Swapped the winter duvet cover for the lighter cotton one before lunch.",
			"Fixed a loose button on my raincoat while listening to the afternoon radio play.",
			"The bakery on Elm Street had already sold out of rye rolls by ten o'clock.",
			"Watered the spider plant on the landing and trimmed two brown tips.",
			"Called the dentist to shift my checkup from Tuesday morning to Thursday afternoon.",
			"Defrosted a portion of leek soup for supper and toasted two slices of sourdough.",
			"Noticed the hallway clock was running four minutes slow and reset the hands.",
			"Walked an extra loop round the duck pond because the sunlight was so mild.",
			"Sorted a pile of old train receipts out of my jacket pockets.",
			"The parcel courier rang the bell just as I stepped out into the yard.",
			"Ground a fresh jar of coffee beans and wiped the counter down afterwards.",
			"Jotted down a couple of crossword clues I couldn't crack on the train.",
			"The streetlamp outside the front gate flickered twice before staying steady.",
			"Folded the clean tea towels and stacked them neatly beside the oven mitts.",
		},
	},
	{
		name: "community-library",
		sites: []string{
			"North Annex", "East Wing", "Reading Loft", "Courtyard Room", "Archive Vault", "Gallery Alcove", "Map Room", "Quiet Study",
		},
		subs: []string{
			"oak desk", "display case", "glass cabinet", "window bay", "index drawer", "reading table",
		},
		items: []string{
			"parish census ledger", "maritime chart folio", "botanical press album", "civic choir score",
			"railway timetable booklet", "architectural blueprint roll", "vintage postcard binder", "herbarium sketchbook",
			"town charter facsimile", "woodcut print portfolio", "canal survey notebook", "astronomy star atlas",
			"oral history cassette box", "press clipping dossier", "textile sample book", "stonework rubbing scroll",
			"lighthouse log transcript", "market toll register", "folk ballad chapbook", "geological strata chart",
			"orchestra programme folder", "stained-glass photo album", "birdwatching field diary", "harbour tide almanac",
			"clockmaker trade catalogue", "millwright schematic pack", "weavers guild roll", "bridge construction folio",
			"botanical seed index", "forestry map cassette", "village playbill bundle", "watercolour elevation set",
		},
		asideForms: []string{
			"In the middle of shelving, I placed the {item} on the {sub} at the {site} for the archivist.",
			"Quick cataloguing aside: the {sub} in the {site} is where I left the {item}.",
			"For reference, I moved the {item} over to the {sub} inside the {site} before closing.",
			"Worth noting while I remember: the {item} is resting in the {sub} at the {site}.",
		},
		askForms: []string{
			"which volume or folder did I leave in the {site}'s {sub}?",
			"what is currently placed at the {site} {sub}?",
			"which item did I put in the {site} {sub}?",
		},
		planEchoes: []string{
			"Next month we plan to repaint the trim along the {site} before the book sale.",
			"The committee talked about adding extra task lamps to the {site} this autumn.",
			"I promised to draft a new sign for the entrance to the {site} by Friday.",
		},
		neutralEchoes: []string{
			"Checked the radiator valve in the {site} because the room felt chilly at nine.",
			"A volunteer swept stray leaves out of the doorway near the {site}.",
			"Adjusted the Venetian blinds in the {site} to cut down the afternoon glare.",
		},
		subEchoes: []string{
			"We ordered fresh acid-free tissue paper for every {sub} in the building.",
			"Tightened a wobbly caster near the {sub} so it won't scratch the parquet.",
			"Counted how many brass label holders we still need for each {sub}.",
		},
		decoyForms: []string{
			"A donor emailed asking whether we already own a {decoy}, which we don't yet.",
			"Saw a listing for a {decoy} in a regional auction bulletin over lunch.",
			"Another branch called to ask if we knew a conservator for their {decoy}.",
		},
		lifeNotes: []string{
			"Two regulars spent the whole morning comparing gardening almanacs by the window.",
			"The kettle in the staff kitchenette took ages to boil after descaling.",
			"Stamped forty returned paperbacks before the midday rush started.",
			"A school group walked past outside singing on their way to the park.",
			"Refilled the pencil cup at the front counter with freshly sharpened stubs.",
			"The book drop outside jammed briefly on an oversized atlas.",
			"Brewed a pot of Earl Grey for the afternoon volunteers.",
			"Updated the noticeboard with the October poetry evening poster.",
			"Sorted three crates of donated mystery novels for the weekend stall.",
			"The front bell chimed every time a gust pushed the outer storm door.",
			"Checked the returns trolley twice before wheeling it into the back corridor.",
			"Replaced the ink pad at the date-stamp desk after it went faint.",
			"Wrote a short thank-you card to the bakery that brought scones for staff tea.",
			"Tallied the photocopier coin box and logged the total in the ledger.",
			"Straightened the magazine rack so the local history journals sit up front.",
			"Locked the courtyard gate five minutes early when a heavy squall rolled in.",
			"Made a note to order more bookplate stickers before November.",
			"Spoke with the caretaker about oiling the heavy oak entrance door.",
			"Put the leftover bookmarks in the tin beside the reservation slips.",
			"Walked home under the plane trees while the pavements were still damp.",
		},
	},
	{
		name: "travel-packing",
		sites: []string{
			"Cabin Bag", "Canvas Rucksack", "Cedar Trunk", "Weekender Tote", "Garment Roll", "Camera Pack", "Saddlebag", "Carry-On",
		},
		subs: []string{
			"front pocket", "inner pouch", "side sleeve", "zipped lid", "mesh compartment", "base tray",
		},
		items: []string{
			"brass compass", "folding rain poncho", "spare battery bank", "linen travel towel",
			"silk sleep mask", "titanium camp mug", "pocket phrasebook", "folding sunglasses",
			"steel pocket knife", "waterproof map case", "merino neck gaiter", "collapsible water flask",
			"travel sewing kit", "headlamp torch", "waxed shoelace pair", "plug adapter cube",
			"cork luggage tag", "folding binoculars", "cedar shoe tree", "leather passport wallet",
			"insulated lunch tin", "tin of boot wax", "pocket sketchbook", "miniature tripod",
			"wool fingerless gloves", "enamel pill box", "nylon laundry sack", "spare watch strap",
			"compact umbrella", "brass whistle", "collapsible funnel", "microfibre lens cloth",
		},
		asideForms: []string{
			"Before zipping everything shut, I slipped the {item} into the {sub} of the {site}.",
			"Quick packing aside: the {sub} on the {site} holds the {item}.",
			"Just so I don't rummage at the station, the {item} is packed in the {sub} of the {site}.",
			"Also tucked the {item} away inside the {sub} of the {site} before weighing the luggage.",
		},
		askForms: []string{
			"what did I pack in the {site}'s {sub}?",
			"which item is inside the {site} {sub}?",
			"what did I put into the {site} {sub}?",
		},
		planEchoes: []string{
			"After this trip I plan to re-wax the seams on the {site} before winter.",
			"I might swap the shoulder strap on the {site} if it digs in on the walk.",
			"Need to weigh the {site} one more time before leaving for the ferry.",
		},
		neutralEchoes: []string{
			"Brushed dried sand off the bottom corner of the {site} from last summer.",
			"Checked that the buckle on the {site} clicks smoothly without sticking.",
			"Tied a bright yellow ribbon onto the handle of the {site} so it stands out.",
		},
		subEchoes: []string{
			"I always check every {sub} twice at airport security so nothing gets missed.",
			"Ran a dry cloth around the lining of the {sub} to shake out stray crumbs.",
			"Made sure the zipper pull on each {sub} had its little cord loop intact.",
		},
		decoyForms: []string{
			"Thought briefly about buying a {decoy} at the outdoor shop, then decided against it.",
			"My sister lent her {decoy} to a neighbour, so I left it off my checklist.",
			"Noticed a lightweight {decoy} on sale online, though it wouldn't arrive in time.",
		},
		lifeNotes: []string{
			"Printed the ferry boarding pass twice so one copy stays in my coat.",
			"Checked the coastal forecast and saw gusty wind predicted for Wednesday.",
			"Cancelled the milk delivery for the four mornings I'll be away.",
			"Left a spare set of house keys with the downstairs neighbour.",
			"Charged my headphones overnight until the indicator light turned green.",
			"Ate up the last two pears from the fruit bowl so nothing spoils.",
			"Double-checked the departure platform on the rail timetable app.",
			"Set the hall lamp timer to switch on at dusk while I'm gone.",
			"Transferred a handful of pound coins into my small change purse.",
			"Backed up my camera memory cards onto the desk drive before dinner.",
			"Watered the balcony rosemary deeply so it lasts the week.",
			"Tucked the hotel address card behind my railcard just in case.",
			"Checked that all upstairs windows were latched tightly.",
			"Turned the heating thermostat down to its away setting.",
			"Packed a paper timetable in case mobile reception drops on the headland.",
			"Emptied the kitchen compost caddy out into the back bin.",
			"Downloaded two long podcasts for the slower branch-line leg.",
			"Ironed a crisp collar shirt and hung it by the wardrobe door.",
			"Checked the taxi booking confirmation text for six-fifteen sharp.",
			"Brewed chamomile tea to wind down before an early alarm.",
		},
	},
	{
		name: "pantry-garden",
		sites: []string{
			"Potting Bench", "Greenhouse", "Larder", "Cold Frame", "Herb Terrace", "Root Cellar", "Orchard Shed", "Kitchen Sill",
		},
		subs: []string{
			"clay jar", "tin canister", "woven basket", "wooden crate", "glass bottle", "labelled box",
		},
		items: []string{
			"dried bay leaves", "roasted fennel seeds", "pickled walnuts", "jute garden twine",
			"smoked paprika", "heirloom runner beans", "chamomile blossoms", "copper plant markers",
			"candied ginger slices", "dried porcini caps", "beeswax grafting tape", "saffron threads",
			"preserved lemons", "broad bean seeds", "cardamom pods", "brass misting nozzle",
			"apple cider vinegar", "dried lavender buds", "wildflower seed mix", "sea salt flakes",
			"star anise pods", "linseed wood oil", "crystallised peel", "rosemary cuttings",
			"black peppercorns", "chive seed packets", "quince paste", "galvanised wire clips",
			"caraway seeds", "hibiscus petals", "plum chutney", "bamboo plant labels",
		},
		asideForms: []string{
			"While sorting the shelves, I put the {item} into the {sub} at the {site}.",
			"Quick kitchen-garden note: the {sub} by the {site} now holds the {item}.",
			"Before coming indoors, I stored the {item} inside the {sub} at the {site}.",
			"Worth jotting down: I moved the {item} into the {sub} over at the {site}.",
		},
		askForms: []string{
			"what did I store in the {site}'s {sub}?",
			"which item is kept inside the {site} {sub}?",
			"what did I put in the {site} {sub}?",
		},
		planEchoes: []string{
			"Next week I plan to scrub down the {site} before the first frost arrives.",
			"I want to build a narrower slatted rack for the {site} when I have spare timber.",
			"Need to check the roof glazing above the {site} after the windy spell.",
		},
		neutralEchoes: []string{
			"Swept stray compost dust off the floorboards beside the {site}.",
			"Tightened the brass catch on the window nearest the {site}.",
			"Set a small saucer under the damp corner of the {site} to catch drips.",
		},
		subEchoes: []string{
			"Washed and dried every spare {sub} in hot soapy water so none stay musty.",
			"Wrote fresh chalk dates on the lid of each {sub} after lunch.",
			"Checked that every {sub} sealed properly against pantry moths.",
		},
		decoyForms: []string{
			"The neighbour offered to share some {decoy} next month once her batch is cured.",
			"Read a recipe calling for {decoy}, though I substituted thyme instead.",
			"Spotted a stall selling {decoy} at the Saturday market but kept walking.",
		},
		lifeNotes: []string{
			"Turned the compost heap with a fork until the steam rose in the cool air.",
			"Rinsed two muddy trowels under the outside tap and hung them dry.",
			"Noticed the robin hopping along the bean poles looking for grubs.",
			"Harvested the last handful of cherry tomatoes before the night chill.",
			"Refilled the rainwater butt overflow pipe after clearing a leaf clog.",
			"Sharpened the secateurs with a pocket stone on the back step.",
			"Pulled a bucket of chickweed from around the strawberry border.",
			"Simmered windfall apples with a cinnamon stick for breakfast compote.",
			"Moved the terracotta pots closer to the south wall for shelter.",
			"Checked the thermometer on the fence post right after dawn.",
			"Swept fallen birch leaves off the gravel path by the back gate.",
			"Tied a loose climbing rose stem back onto its trellis wire.",
			"Stacked split kindling neatly under the eaves to season.",
			"Collected three fresh eggs from the neighbour's coop down the lane.",
			"Wiped mud off my gardening boots with a stiff bristle brush.",
			"Poured lukewarm tea on the azalea bed out of old habit.",
			"Sorted the cracked plant pots into a bucket for drainage crocks.",
			"Heard woodpigeons cooing in the oak tree all afternoon.",
			"Checked the garlic cloves stored on the dry mesh rack.",
			"Closed the garden gate latch firmly before sunset.",
		},
	},
}
