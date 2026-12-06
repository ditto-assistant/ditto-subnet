package datagen

// routerLeakGuard is the single source of truth for the N4 anti-gaming check
// (docs/benchmark-antigaming-2026-addendum.md): every grammar-driven tool
// category declares the tokens its prompts must never contain. The leak class
// this closes is a grammar surface reintroducing a routable keyword, i.e. the
// EXPECTED tool's own name/description content words, which lets the no-model
// reference router solve the routing/restraint trap with no retrieval (found
// live for automation_list and memory_fetch, datagen commit 7c1676e; for
// capability_discovery in the addendum session).
//
// banned tokens must never appear (bounded word match). sharedOK lists the
// expected tool's name tokens that ARE permitted because they are generic
// family words that do not single the expected tool out to the router (e.g.
// "agent"/"jobs" are shared across the whole execute_agent_* / list_agent_jobs
// family; "image" is shared by create_image and edit_image). The completeness
// check below forces every expected-tool name token to be classified as one or
// the other, so a new grammar category (or a tool rename) cannot silently ship
// an unclassified, routable name token. Description content words that the
// router keys on (fetch_memories' "conversation"/"full", list_automations'
// "scheduled") are added to banned by hand; they are not auto-derived because
// natural phrasing legitimately overlaps generic description words like
// "setting"/"app" (capability_discovery), whose no-model floor is already
// verified safe by benchcal.
var routerLeakGuard = map[string]struct {
	banned   []string
	sharedOK []string
}{
	"agent_read_not_run":    {banned: []string{"list", "recent"}, sharedOK: []string{"agent", "jobs"}},
	"image_edit_not_create": {banned: []string{"edit"}, sharedOK: []string{"image"}},
	"memory_fetch":          {banned: []string{"fetch", "memories", "memory", "pair", "conversation", "full"}},
	"automation_list":       {banned: []string{"list", "automations", "scheduled", "existing"}},
	"capability_discovery":  {banned: []string{"discover", "capabilities"}},
}
