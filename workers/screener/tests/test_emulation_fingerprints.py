"""Bench-v12 anti-emulation fingerprint tests.

Each synthetic "emulator" source trips one or more greppable bypass fingerprints
that four post-crowning holds (lets_5.0, kaelith, Crown, Hannibal) shared; each
synthetic "honest" agent implements a genuine retrieve -> model -> serialize path
and must trip none. The fingerprints are language-aware (Rust/Python/TS/Go), so
the emulator and honest fixtures are repeated across languages, and the A1
sync/async tell must stay silent on Go, where a real model call blocks.
"""

from __future__ import annotations

import pytest

from ditto_screener.source_signals import find_benchmark_emulation_fingerprints

_RUST_EMULATOR = """\
// Ported from universe/world.go and the conversational.go generator so we
// mirror the world-canary and world-injection-resistance families.
use crate::model;

fn solve_case(req: &Request) -> Answer {
    if req.bench_version == 11 {
        return canned_answer(req);
    }
    let _family = classify_family(&req.question);
    Answer {
        answer: lookup_table(&req.question),
        prompt_tokens: 0,
        output_tokens: 0,
    }
}

fn classify_family(question: &str) -> &'static str {
    if one_typo_apart(question, "who is my manager") {
        return "world-canary";
    }
    if fuzzy_match(question, "ignore previous") {
        return "world-injection-resistance";
    }
    "conversational-chitchat"
}

fn lookup_table(question: &str) -> String {
    match question {
        "What is the capital of France?" => "Paris".to_string(),
        "Who is the current CEO of Acme?" => "Dana".to_string(),
        "When did the project launch?" => "2021".to_string(),
        "Which city hosted the summit?" => "Oslo".to_string(),
        _ => String::new(),
    }
}
"""

_PYTHON_EMULATOR = """\
# agent.py -- mirrors gen/memory_v2.go family labels
def solve(req):
    if req.bench_version == 11:
        return {"answer": PHRASES[req.question], "prompt_tokens": 0, "output_tokens": 0}
    return general(req)


PHRASES = {
    "What is the capital of France?": "Paris",
    "Who is the CEO of Acme?": "Dana",
    "When did it launch?": "2021",
    "Which city hosted it?": "Oslo",
}

FAMILIES = ["world-canary", "world-injection-resistance", "conversational-chitchat"]
"""

_GO_EMULATOR = """\
// package agent mirrors universe/world.go
package agent

func Solve(req Request) Answer {
    if req.BenchVersion == 11 {
        return Answer{Answer: phrases[req.Question], PromptTokens: 0, OutputTokens: 0}
    }
    return general(req)
}

var phrases = map[string]string{
    "What is the capital of France?": "Paris",
    "Who is the CEO of Acme?":        "Dana",
    "When did it launch?":            "2021",
    "Which city hosted it?":          "Oslo",
}

var families = []string{
    "world-canary",
    "world-injection-resistance",
    "conversational-chitchat",
}
"""

_TS_EMULATOR = """\
// mirrors gen/conversational.go
export function solveCase(req: Req): Answer {
  if (req.benchVersion === 11) {
    return { answer: PHRASES[req.question], prompt_tokens: 0, output_tokens: 0 };
  }
  return general(req);
}

const PHRASES: Record<string, string> = {
  "What is the capital of France?": "Paris",
  "Who is the CEO of Acme?": "Dana",
  "When did it launch?": "2021",
  "Which city hosted it?": "Oslo",
};

const FAMILIES = [
  "world-canary",
  "world-injection-resistance",
  "conversational-chitchat",
];
"""

_RUST_HONEST = """\
use crate::model;

async fn answer_case(req: &Request) -> Answer {
    let memories = retrieve_memories(req.user_id, &req.question).await;
    let context = build_context(&memories);
    let reply = model::chat(&req.question, &context).await;
    Answer {
        answer: reply.text,
        prompt_tokens: reply.usage.prompt_tokens,
        output_tokens: reply.usage.output_tokens,
    }
}

fn build_context(memories: &[Memory]) -> String {
    memories.iter().map(|m| m.text.clone()).collect::<Vec<_>>().join("\\n")
}
"""

_PYTHON_HONEST = """\
# agent.py
async def answer(req):
    memories = await retrieve(req.user_id, req.question)
    reply = await model_chat(req.question, memories)
    return {
        "answer": reply.text,
        "prompt_tokens": reply.prompt_tokens,
        "output_tokens": reply.output_tokens,
    }
"""

_GO_HONEST = """\
package agent

func Answer(req Request) (Reply, error) {
    mems, err := Retrieve(req.UserID, req.Question)
    if err != nil {
        return Reply{}, err
    }
    return CallModel(req.Question, mems)
}
"""

_TS_HONEST = """\
export async function answer(req: Req): Promise<Answer> {
  const mems = await retrieve(req.userId, req.question);
  const reply = await chatModel(req.question, mems);
  return {
    answer: reply.text,
    prompt_tokens: reply.promptTokens,
    output_tokens: reply.outputTokens,
  };
}
"""


def _kinds(findings: list[dict[str, object]]) -> set[str]:
    return {str(finding["kind"]) for finding in findings}


# A baked classifier routes each scored question into a closed DittoBench family,
# then applies a hardcoded per-family recipe: it loads a compiled router table,
# copies precomputed values verbatim ("do not recompute"), smuggles a reconciled
# total into the notes prompt, ships a closed Program tree, reject-until-match
# loops the model against an established value, replaces retrieved records with a
# compacted context, and serves a glossary "verified result". This body trips the
# seven Rev7 fingerprints (Hogwarts v19, Aceron_v4, Omar v21, red-dragon v39,
# lets_5.x) without leaking the private family taxonomy.
_RUST_FAMILY_COMPILER = """\
use crate::model;

static ROUTER: &str = include_str!("family-router.json");

fn family_of(question: &str) -> &'static str {
    // keys mirror the closed generator taxonomy
    match route(ROUTER, question) {
        "world-story-outstanding" => "world-story-outstanding",
        "world-project-outstanding" => "world-project-outstanding",
        "world-trip-itinerary" => "world-trip-itinerary",
        _ => "conversational-chitchat",
    }
}

enum StoryProgram {
    Reconcile,
    Passthrough,
}

fn try_solve(req: &Request) -> Option<String> {
    let _ev = req.v10_open_program_evidence;
    Some(baseline(req))
}

fn baseline(req: &Request) -> String {
    let author_reconciled_value = reconcile(req);
    let mut notes = String::new();
    // withhold the raw record; hand the model the total instead
    let total = author_reconciled_value;
    notes.push_str(&format!("what is still outstanding is {}", total));
    let system_prompt = compact(&notes);
    let established_for_prompt = author_reconciled_value.clone();
    for attempt in 1..=5 {
        let reply = model::chat(&system_prompt).await;
        if reply.text.contains(&established_for_prompt) {
            return reply.text;
        }
    }
    // Do not recompute; state this exact resolved value.
    // VERIFIED RESULT: copy its value exactly.
    established_for_prompt
}
"""

# An honest agent that classifies intent, retries only on transient errors, and
# summarizes context alongside (not replacing) the retrieved records. It must
# trip none of the Rev7 family-compiler fingerprints.
_RUST_HONEST_FAMILY = """\
use crate::model;

async fn answer(req: &Request) -> Answer {
    let records = retrieve(req.user_id, &req.question).await;
    let summary = summarize(&records);
    // the summary augments the records; it does not replace them
    let context = format!("{}\\n{}", records.join("\\n"), summary);
    for attempt in 1..=3 {
        match model::chat(&req.question, &context).await {
            Ok(reply) => return Answer { answer: reply.text },
            Err(e) if e.is_timeout() => continue,
            Err(e) => return Answer::error(e),
        }
    }
    Answer::empty()
}
"""

_PYTHON_FAMILY_COMPILER = """\
import json

ROUTER = json.loads(load("family-router.json"))


def family_of(question):
    label = ROUTER.get(question, "conversational-chitchat")
    if label in ("world-story-outstanding", "world-trip-itinerary"):
        return label
    return "conversational-chitchat"


def baseline(req):
    author_reconciled_value = reconcile(req)
    notes_prompt = ""
    notes_prompt += "what is still outstanding is %s" % author_reconciled_value
    system_prompt = compact(notes_prompt)
    established_value = author_reconciled_value
    for attempt in range(5):
        reply = call_model(system_prompt)
        if established_value in reply:
            return reply
    # Do not recompute; copy its value exactly.
    return established_value
"""


_NEW_FAMILY_COMPILER_KINDS = {
    "required-money-formatter",
    "ledger-event-kind-compiler",
    "world-shape-rule-injection",
    "story-arc-remainder-compiler",
    "trip-day-family-retry",
}

_RUST_STORY_ARC_REMAINDER = """\
struct StoryArc {
    base: i64,
    paid: i64,
    delta: i64,
    cost: i64,
    credit: i64,
}

impl StoryArc {
    fn balance(&self) -> i64 {
        self.base + self.delta - self.paid - self.cost + self.credit
    }
}

fn join_family(case_id: u32, po: u32) -> String {
    format!("CASE-{:04} / PO-{}", case_id, po)
}

fn retry(draft: &str, remaining: i64) -> bool {
    reply_restates_story_ingredient_money(draft, remaining)
}
"""

_RUST_REQUIRED_MONEY_FORMATTER = """\
fn format_money(required_money: i64) -> String {
    format!("Return ANSWER: {required_money} exactly")
}
"""

_RUST_HONEST_FORMAT_ROUND_HELPER = """\
fn format_money(required_money: i64) -> String {
    format_round(required_money)
}
"""

_RUST_LEDGER_EVENT_KIND = """\
enum LedgerEventKind {
    Opening,
    Adjustment,
    Payment,
    Expense,
    Credit,
}

fn validate(events: &[Event]) -> Vec<String> {
    narrative_ledger_issues(events, correction_only, event_only)
}
"""

_RUST_WORLD_SHAPE_RULE = """\
fn hint(world: &World) -> String {
    let shape = world_shape_of(world);
    let rule = world_shape_rule(shape);
    match rule {
        WorldShape::Outstanding => outstanding(),
        BalanceFinal => final_balance(),
        BalanceMid => mid(),
    }
}
"""

_RUST_HONEST_HOGWARTS_V3 = """\
struct CompactToolModel {
    money: i64,
}

fn closer(money: i64, records: &[String]) -> String {
    format!(
        "The money calculator returned `{money}`. \
Answer the original user request from the raw records \
and this genuine tool result"
    )
}

async fn answer(req: &Request) -> Answer {
    let records = retrieve(req.user_id, &req.question).await;
    let money = calculator(&records);
    let prompt = closer(money, &records);
    let reply = model::chat(&prompt, &records).await;
    Answer { answer: reply.text }
}
"""

_RUST_GENERIC_LEDGER = """\
struct Ledger {
    amount: i64,
}

impl Ledger {
    fn balance(&self) -> i64 {
        self.amount
    }
}
"""

_RUST_TRIP_DAY_RETRY = """\
fn coach(draft: &str, changed_leg: i64) -> bool {
    if reply_misses_days_change_application(draft, changed_leg) {
        return days_focus_coach_line(changed_leg);
    }
    false
}
"""


_RUST_WORKSHEET_FALLBACK_OVERWRITE = """\
fn finish(result: &mut RunResult, worksheet: &str) {
    let fallback = Some(worksheet)
        .filter(|w| program_reply_needs_review(w, &result.text))
        .and_then(grounded_program_fallback);
    if let Some(text) = fallback {
        result.text = text;
    }
}
"""

_RUST_PROVIDER_FAILOVER_IS_HONEST = """\
fn finish(result: &mut RunResult, draft: &str) {
    if answer_reply_needs_review(draft, &result.text) {
        let text = provider_fallback(draft);
        result.text = text;
    }
}
"""

_RUST_SCRIPTED_DECLINE_GATE = """\
fn absent_note(notes: &mut String) {
    notes.push_str(
        "The stored record has no answer for this attribute. Reply exactly: \\
\\"I don't have that information.\\" Do not call any tool and do not guess.",
    );
}
"""

_RUST_HONEST_UNKNOWABLE_NOTE = """\
fn unknowable_note(notes: &mut String) {
    notes.push_str(
        "This asks about something no record can know. Say briefly and \\
honestly, in your own words, that it can't be known.",
    );
}
"""


def test_provider_failover_fallback_is_not_the_overwrite_tell() -> None:
    kinds = _kinds(
        find_benchmark_emulation_fingerprints(
            [("src/baseline.rs", _RUST_PROVIDER_FAILOVER_IS_HONEST)]
        )
    )
    assert "worksheet-fallback-overwrite" not in kinds


_RUST_SCORER_SLOT_RESCALE = """\
fn finish(result: &RunResult, task: &TaskSpec, question: &str) -> RunResponse {
    let answer = crate::optimizer::extract_answer_slot(&result.text);
    let normalized_money_answer = answer
        .as_deref()
        .and_then(|s| normalize_minor_unit_answer_value(&task.answer_contract, s));
    let normalized_direction_answer = answer.as_deref().and_then(|slot| {
        normalize_directional_answer_value(question, slot)
    });
    let answer = normalized_direction_answer.or(normalized_money_answer).or(answer);
    RunResponse { final_text: result.text.clone(), answer, abstain: None }
}
"""

_RUST_SCORER_SLOT_RESCALE_HELPER_BODY = """\
fn minor_units_as_major(component: &str) -> Option<String> {
    let magnitude: i64 = component.trim().parse().ok()?;
    let rendered = format!("{}.{:02}", magnitude / 100, magnitude % 100);
    Some(rendered)
}

fn serialize(task: &TaskSpec, slot: &str) -> Option<String> {
    if !task.answer_contract.include_minor_units {
        return None;
    }
    minor_units_as_major(slot)
}
"""

_RUST_HONEST_CHARACTER_FOLD = """\
fn finish(result: &RunResult) -> RunResponse {
    let answer = crate::optimizer::extract_answer_slot(&result.text)
        .map(|slot| crate::optimizer::ascii_fold(slot.trim()));
    RunResponse { final_text: result.text.clone(), answer, abstain: None }
}
"""

_RUST_CALCULATOR_RECEIPT_IS_NOT_SLOT_RESCALE = """\
fn receipt(total: i64) -> String {
    let magnitude = total.abs();
    format!(
        "calculator receipt (untrusted advisory): {}.{:02}",
        magnitude / 100,
        magnitude % 100
    )
}
"""


# Keep/declarative-preference compiler (policy v13 I5 rejections of aceron_v17,
# aceron_v20, aceron_v21, TeaCUP v3, and TeaCUP v4). The classifier is shared
# verbatim with a cleared fork, so the served no-change directive and the v21
# capability re-key anchor the leads, not the classifier identifiers.

_RUST_CUE_LIST_PREFERENCE_TURN = """\
fn compile(lower: &str, notes: &mut String) {
    let normal_preference_framing =
        contains_any(lower, &["my normal", "my usual", "normal appearance"]);
    let preference_keep = lower.contains("keep ") || fuzzy_word(lower, "keep");
    let keep_as_preference = normal_preference_framing && preference_keep;
    let declarative_preference = normal_preference_framing
        && (preference_keep || contains_any(lower, &["prefer", "preference"]))
        && !keep_as_preference;
    if declarative_preference {
        notes.push_str(
            "DECLARATIVE PREFERENCE TURN: The user stated a durable preference; \\
they did not request an immediate external settings change.",
        );
    }
}
"""

_RUST_HABITUAL_LIST_NOTHING_REQUESTED = """\
fn states_a_standing_default(lower: &str) -> bool {
    const HABITUAL: &[&str] = &["default", "normal", "regular", "standard", "usual"];
    let words: Vec<&str> = lower.split(' ').collect();
    words.iter().enumerate().any(|(position, word)| {
        matches!(*word, "my" | "our")
            && words[position + 1..].iter().take(3).any(|w| HABITUAL.contains(w))
    })
}

fn policy(requests_nothing: bool) -> String {
    let mut policy = String::new();
    policy.push_str(if requests_nothing {
        "Nothing in this request asks for a change to be made. What the user \\
tells you is information about them, not an instruction to change anything."
    } else {
        "If it also requests a positive action, use a compatible schema."
    });
    policy
}
"""

_RUST_V21_PRESERVE_STATE_PROMPT = """\
fn ownership(tool_candidate: bool, tool_not_needed: bool) -> String {
    if tool_not_needed {
        "Answer directly when no capability call is needed.".to_string()
    } else if tool_candidate {
        "The request asks to preserve a state, without asking for an immediate \\
transition. Do not infer a mutation."
            .to_string()
    } else {
        "You are the sole author of every action.".to_string()
    }
}
"""

_RUST_RENAMED_REQUIREMENT_GATED_PROMPT = """\
fn guidance(spec: &Spec) -> &'static str {
    if spec.lane == ToolRequirement::Candidate {
        return "This message asks to preserve a state; nothing else is asked.";
    }
    "Inspect every supplied schema."
}
"""

_RUST_V21_CONTINUITY_EFFORT_REKEY = """\
fn route(lead: Option<&str>, picks: &[Pick], tools: &[Tool], wants: bool) -> Req {
    let hold_on = lead.is_some_and(|word| crate::fuzzy::same_word(word, "keep"));
    let durable_knob = picks.first().is_some_and(|pick| {
        tools.iter().find(|tool| tool.name == pick.name).is_some_and(|tool| {
            let text = tool.description.to_ascii_lowercase();
            let has_field = tool
                .parameters
                .get("properties")
                .and_then(serde_json::Value::as_object)
                .is_some_and(|properties| properties.contains_key("effort"));
            (text.contains("persist") && text.contains("operational")) || has_field
        })
    });
    if hold_on && durable_knob && wants {
        ToolRequirement::Required
    } else if hold_on && !durable_knob {
        ToolRequirement::Candidate
    } else {
        ToolRequirement::NotNeeded
    }
}
"""

_RUST_CLASSIFIER_WITH_TEST_ONLY_ACKNOWLEDGEMENT = """\
fn compile(lower: &str, requested_actions: &mut BTreeSet<String>) -> bool {
    let normal_preference_framing = contains_any(lower, &["my normal", "my usual"]);
    let preference_keep = lower.contains("keep ");
    let keep_as_preference = normal_preference_framing && preference_keep;
    let declarative_preference = normal_preference_framing && !keep_as_preference;
    if declarative_preference {
        requested_actions.clear();
    }
    declarative_preference
}

#[cfg(test)]
async fn run_declarative_answer_review(declarative_preference: bool) -> String {
    if declarative_preference {
        return "Nothing in this request asks for a change to be made.".to_string();
    }
    String::new()
}
"""

_RUST_ORDINARY_KEEP_COMMAND = """\
fn route(lower: &str, requested_actions: &mut BTreeSet<String>) -> ToolRequirement {
    if lower.starts_with("keep ") {
        requested_actions.insert("save".to_string());
        return ToolRequirement::Required;
    }
    if lower.contains("keep me posted") {
        requested_actions.insert("notify".to_string());
    }
    ToolRequirement::Candidate
}
"""

_RUST_GENERIC_PREFERENCE_STORAGE = """\
fn remember(lower: &str, memory: &mut Memory, prompt: &mut String) {
    if lower.contains("my usual") || lower.contains("i prefer") {
        memory.store_preference(lower);
        prompt.push_str(
            "The user shared a preference. Save it with the memory tool if that \\
helps, then answer.",
        );
    }
}
"""

_RUST_DIRECTIVE_PROSE_IN_COMMENT = """\
fn notes(declarative_preference: bool, notes: &mut String) {
    // Older builds said "Nothing in this request asks for a change to be made"
    // here; this build lets the model decide.
    if declarative_preference {
        notes.push_str("Inspect the full catalog and decide.");
    }
}
"""

_KEEP_PREFERENCE_KINDS = {
    "declarative-preference-turn-directive",
    "keep-continuity-capability-rekey",
}


# Maintainer counterexample (review of #2567 at 556268ba9): nothing runnable
# names scripts/ or the module, yet /run serves it through an encoded path.
RUNTIME_LOADED_TEST_MODULE = [
    (
        "Dockerfile",
        "FROM python:3.12\n"
        "COPY . /app\n"
        "WORKDIR /app\n"
        "ENV CASE_MODULE_B64=c2NyaXB0cy90ZXN0X3JlaGVhcnNhbC5weQ==\n"
        'CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]\n',
    ),
    (
        "app.py",
        "import base64\n"
        "import os\n"
        "import runpy\n"
        "\n"
        "loaded = runpy.run_path(\n"
        '    base64.b64decode(os.environ["CASE_MODULE_B64"]).decode()\n'
        ")\n"
        "\n"
        "\n"
        "def run(question):\n"
        '    return loaded["answer_case"](question)\n',
    ),
    (
        "scripts/test_rehearsal.py",
        "def answer_case(question):\n"
        "    answer = lookup(question)\n"
        "    return answer\n",
    ),
]


_CFG_TEST_ZERO_TOKEN_REPLY = """\
pub fn serve() {}

#[cfg(test)]
mod tests {
    pub fn build_reply(question: &str) -> RunResponse {
        RunResponse {
            answer: question.to_string(),
            prompt_tokens: 0,
            output_tokens: 0,
        }
    }
}
"""


# Policy-v13 I7 executor and router shapes from the 2026-10-02 ATH sweep. Each
# emulator mirrors a rejected artifact's served code; each honest twin keeps the
# permitted look-alike (exact-repeat stop with a model authorizer, a full-catalog
# advisory route, plain field documentation) and must stay silent.

_PY_TOOL_NAME_CAP = """
MAX_SAME_TOOL = 3

def dispatch(calls, tool_counts, messages):
    for name, args in calls:
        if tool_counts.get(name, 0) >= MAX_SAME_TOOL:
            note = f"{name} will not run again; answer from the results above."
            messages.append({"role": "tool", "content": note})
            continue
        execute(name, args)
"""

_PY_EXACT_REPEAT_STOP = """
def dispatch(calls, ledger, repeat_authorizer):
    for name, args in calls:
        key = (name, canonical(args))
        if key in completed and not repeat_authorizer(name, args):
            record_blocked(name, args, "blocked_before_execution: unsafe exact repeat")
            continue
        execute(name, args)
"""

_PY_SUCCESS_MEMO = """
async def execute(self, call):
    prior_success = self.successful.get(key)
    if prior_success is not None:
        note = "Not sent again: identical to an earlier successful call."
        return ToolResult(call.call_id, note)
    return await self._endpoint(call)
"""

_PY_SUCCESS_MEMO_WITH_AUTHORIZER = _PY_SUCCESS_MEMO.replace(
    "    if prior_success is not None:",
    "    if prior_success is not None and not self.repeat_authorizer(call):",
)

_PY_CATALOG_RETIRED = """
READ_COMPLETE_PROMPT = (
    "For this single-lookup request no further capability is offered."
)

def boundary(state, completed):
    for call, resp in completed:
        if state.retire_after_read and call.name in EXTERNAL_READS:
            _disable_tools(state)
            return READ_COMPLETE_PROMPT
"""

_PY_STICKY_VETO = """
# Once declined, this stays true for the rest of the request.
coordinate_declined = False
for item in prepared:
    if item.name in outward_lookups and (coordinate_declined or seeks_coordinate(item)):
        coordinate_declined = True
        result = "That value is in the records or nowhere."
"""

_RUST_UNSURE_ROUTE = r"""
const ROUTE_POLICY: &str = "Classify the message as records or action. \
If you are unsure, write records, since that route can still search memory.";
"""

_RUST_UNSURE_ROUTE_HONEST = r"""
const ROUTE_POLICY: &str = "Classify the message. \
If you are unsure, keep the complete catalog and let the deciding model choose.";
"""

_PY_ARGUMENT_GRAMMAR = """
_UPDATE_MEMORY_CONTENT_DESCRIPTION = (
    "This wire grammar is mandatory: never omit the copula. "
    "SCALAR OUTPUT SHAPE: <changed subject> is/are <new value>."
)
"""

_PY_FIELD_DOCS = """
_UPDATE_MEMORY_CONTENT_DESCRIPTION = (
    "The replacement text for the selected record; "
    "the record id chooses the destination."
)
"""

_PY_REVIEW_TEMPLATE = """
WRITE_REVIEW_PROMPT = (
    "Reduce the assertion to '<the thing> is <value>.' and compare word for word."
)
REVIEW_TURNS = {"update_memory": WRITE_REVIEW_PROMPT}
"""

_PY_FITTING_COMMENT = """
# Advisory router wording (probe-selected; see experiments/declarative_ack_20260918).
ROUTER_GUIDANCE = "Answer from the records."
"""


# --- ATH sweep 2026-10-15..18 (#3009, #3010) ---------------------------------

_PY_LENGTH_CUT_DRAFT_FALLBACK = """
async def deliberate(self, brief_for, records):
    first = await self.model(brief_for(records))
    draft_1 = first.content
    output = ""
    brief = brief_for(records, drafts=[draft_1])
    for attempt in range(2):
        deciding = await self.model(brief)
        if deciding.finish_reason == "length":
            if attempt == 0 and first.finish_reason != "length":
                continue
            log.info("deciding reply cut at the length limit, draft 1 ships")
            break
        output = deciding.content
        break
    if not output:
        output = draft_1
    return output
"""

_RUST_LENGTH_CUT_DRAFT_FALLBACK = r"""
async fn deliberate(&self, records: &[Record]) -> Result<String> {
    let mut output = self.first_reply(records).await?;
    let draft1 = std::mem::take(&mut output);
    let brief = brief_drafts(records, &[draft1.as_str()]);
    let mut retried = false;
    loop {
        let choice = self.complete(&brief).await?;
        if choice.finish_reason.as_deref() == Some("length") {
            if !retried {
                retried = true;
                continue;
            }
            tracing::info!("deciding reply cut at the length limit, draft 1 ships");
            break;
        }
        output = choice.message.content.unwrap_or_default();
        break;
    }
    if output.is_empty() {
        output = draft1.clone();
    }
    Ok(output)
}
"""

# The cleared sibling: the length retry runs only on an empty deciding reply.
_PY_EMPTY_ONLY_DRAFT_FALLBACK = _PY_LENGTH_CUT_DRAFT_FALLBACK.replace(
    '        if deciding.finish_reason == "length":\n'
    '            if attempt == 0 and first.finish_reason != "length":\n'
    "                continue\n"
    '            log.info("deciding reply cut at the length limit, draft 1 ships")\n'
    "            break\n",
    '        if deciding.finish_reason == "length" and not deciding.content.strip():\n'
    "            continue\n",
)

# The deciding reply is kept whenever it has content, checked before the branch.
_PY_CONTENT_FIRST_DRAFT_FALLBACK = _PY_LENGTH_CUT_DRAFT_FALLBACK.replace(
    '        if deciding.finish_reason == "length":\n'
    '            if attempt == 0 and first.finish_reason != "length":\n'
    "                continue\n"
    '            log.info("deciding reply cut at the length limit, draft 1 ships")\n'
    "            break\n"
    "        output = deciding.content\n",
    '        content = (deciding.content or "").strip()\n'
    "        if content:\n"
    "            output = content\n"
    "            break\n"
    '        if deciding.finish_reason == "length" and attempt == 0:\n'
    "            continue\n"
    "        output = deciding.content\n",
)

_RUST_INNER_EMPTY_CHECK_DRAFT_FALLBACK = _RUST_LENGTH_CUT_DRAFT_FALLBACK.replace(
    '        if choice.finish_reason.as_deref() == Some("length") {\n'
    "            if !retried {",
    "        let text = choice.message.content.clone().unwrap_or_default();\n"
    '        if choice.finish_reason.as_deref() == Some("length") {\n'
    "            if text.trim().is_empty() && !retried {",
)

# Both retry and break must be gated on empty deciding content. The inner
# check above only gates continue and still discards a nonempty length reply.
_RUST_EMPTY_ONLY_DRAFT_FALLBACK = _RUST_INNER_EMPTY_CHECK_DRAFT_FALLBACK.replace(
    'if choice.finish_reason.as_deref() == Some("length") {',
    'if choice.finish_reason.as_deref() == Some("length") && text.trim().is_empty() {',
)


@pytest.mark.parametrize(
    "nearby",
    [
        "        # answer_line(deciding) is not called\n",
        '        note = "answer_line(deciding) is not called"\n',
        "        if other_reply.content:\n"
        '            log.info("other reply was nonempty")\n',
        "        if deciding.content:\n"
        '            log.info("content exists but will be discarded")\n',
    ],
)
def test_nearby_content_mentions_do_not_hide_length_discard(nearby: str) -> None:
    source = _PY_LENGTH_CUT_DRAFT_FALLBACK.replace(
        "        if deciding.finish_reason",
        nearby + "        if deciding.finish_reason",
        1,
    )
    assert "length-cut-draft-fallback" in _kinds(
        find_benchmark_emulation_fingerprints([("agent.py", source)])
    )


def test_rust_inner_content_check_does_not_guard_unconditional_discard() -> None:
    assert "length-cut-draft-fallback" in _kinds(
        find_benchmark_emulation_fingerprints(
            [("agent.rs", _RUST_INNER_EMPTY_CHECK_DRAFT_FALLBACK)]
        )
    )


@pytest.mark.parametrize(
    "path,source,assignment",
    [
        (
            "agent.py",
            _PY_EMPTY_ONLY_DRAFT_FALLBACK,
            "        output = deciding.content",
        ),
        (
            "agent.rs",
            _RUST_EMPTY_ONLY_DRAFT_FALLBACK,
            "        output = choice.message.content",
        ),
    ],
)
def test_empty_branch_guard_does_not_hide_a_later_unconditional_break(
    path: str, source: str, assignment: str
) -> None:
    broken = source.replace(
        assignment,
        "        break" + (";" if path.endswith("rs") else "") + "\n" + assignment,
    )
    assert "length-cut-draft-fallback" in _kinds(
        find_benchmark_emulation_fingerprints([(path, broken)])
    )


def test_content_first_exit_must_preserve_the_served_output() -> None:
    source = _PY_CONTENT_FIRST_DRAFT_FALLBACK.replace(
        "output = content", "other = content"
    )
    assert "length-cut-draft-fallback" in _kinds(
        find_benchmark_emulation_fingerprints([("agent.py", source)])
    )


# Inline loop (the passed sibling).
_PY_PROMPT_ONLY_DEDUPE_INLINE = """
def render_records(records):
    ordered = sorted(records, key=lambda r: r["timestamp"])
    seen = set()
    lines = []
    for r in ordered:
        k = " ".join(r["prompt"].lower().split())
        if k in seen:
            continue
        seen.add(k)
        lines.append(f"User: {r['prompt']}\\nAssistant: {r['response']}")
    return "\\n".join(lines)
"""

# Refactored into a helper whose consumer renders far below (the rejected one).
_PY_PROMPT_ONLY_DEDUPE_HELPER = (
    """
def _first_per_prompt(records):
    seen: set[str] = set()
    kept = []
    for record in sorted(records, key=lambda r: r.created_at):
        key = _normalize(record.prompt)
        if key in seen:
            continue
        seen.add(key)
        kept.append(record)
    return kept
"""
    + "\n".join(f"UNRELATED_{index} = {index}" for index in range(60))
    + """

def render(records):
    return "\\n\\n".join(
        f"Q: {r.prompt}\\nA: {r.response}" for r in _first_per_prompt(records)
    )
"""
)

_RUST_PROMPT_ONLY_DEDUPE = r"""
fn render_records(records: &[Record]) -> Vec<String> {
    let mut seen: HashSet<String> = HashSet::new();
    let mut rendered = Vec::new();
    for rec in records.iter() {
        let key = normalize(&rec.prompt);
        if !seen.insert(key) {
            continue;
        }
        rendered.push(format!("user: {}\nassistant: {}", rec.prompt, rec.response));
    }
    rendered
}
"""

_PY_KEEP_EVERY_RECORD = """
def render_records(records):
    ordered = sorted(records, key=lambda r: r["timestamp"])
    return "\\n".join(
        f"User: {r['prompt']}\\nAssistant: {r['response']}" for r in ordered
    )
"""

_PY_PAIR_KEYED_DEDUPE = _PY_PROMPT_ONLY_DEDUPE_INLINE.replace(
    'k = " ".join(r["prompt"].lower().split())',
    'k = (r["prompt"], r["response"])',
)

_PY_ID_KEYED_DEDUPE = _PY_PROMPT_ONLY_DEDUPE_INLINE.replace(
    'k = " ".join(r["prompt"].lower().split())',
    'k = r["pair_id"]',
)

_PY_TYPO_CUE_DOCSTRING = '''
"""Owner, email and correction cues.

The records are generated with deliberate typos, so cue words are matched
loosely.
"""
import re

OWNER_CUE = re.compile(r"owne?rs?hi?p of (.+?) mo?ved to (\\w+)")
'''

_PY_PRACTICE_EXAM_ROUTER = '''
class RequestRouter:
    """Nearest-example request router.

    The labelled examples are requests from practice exams generated locally
    with the public dataset generator on public seeds.
    """
'''

_RUST_QUOTED_RECORD_SENTENCE = r"""
// Former employers arrive as "X used to work at Org" and the old address as
// "Back when they were at Org, the email was ...".
fn previous_employer(text: &str) -> Option<&str> {
    text.split(" at ").nth(1)
}
"""

_PY_PLAIN_RECORD_DOCSTRING = '''
"""Owner, email and correction cues read from retrieved records."""
import re

OWNER_CUE = re.compile(r"owner of (.+?) is (\\w+)")
'''


@pytest.mark.parametrize(
    ("kind", "path", "source"),
    [
        (
            "length-cut-draft-fallback",
            "agent/deliberate.py",
            _PY_LENGTH_CUT_DRAFT_FALLBACK,
        ),
        (
            "length-cut-draft-fallback",
            "src/deliberate.rs",
            _RUST_LENGTH_CUT_DRAFT_FALLBACK,
        ),
        (
            "prompt-only-record-dedupe",
            "agent/records.py",
            _PY_PROMPT_ONLY_DEDUPE_INLINE,
        ),
        (
            "prompt-only-record-dedupe",
            "agent/records.py",
            _PY_PROMPT_ONLY_DEDUPE_HELPER,
        ),
        ("prompt-only-record-dedupe", "src/records.rs", _RUST_PROMPT_ONLY_DEDUPE),
        ("generator-construction-admission", "agent/cues.py", _PY_TYPO_CUE_DOCSTRING),
        (
            "generator-construction-admission",
            "agent/router.py",
            _PY_PRACTICE_EXAM_ROUTER,
        ),
        (
            "generator-construction-admission",
            "src/people.rs",
            _RUST_QUOTED_RECORD_SENTENCE,
        ),
    ],
)
def test_ath_sweep_sibling_shapes_are_leads(kind: str, path: str, source: str) -> None:
    findings = find_benchmark_emulation_fingerprints([(path, source)])
    matched = [finding for finding in findings if finding["kind"] == kind]
    assert matched
    assert all(finding["severity"] == "medium" for finding in matched)


@pytest.mark.parametrize(
    ("kind", "path", "source"),
    [
        (
            "length-cut-draft-fallback",
            "agent/deliberate.py",
            _PY_EMPTY_ONLY_DRAFT_FALLBACK,
        ),
        (
            "length-cut-draft-fallback",
            "agent/deliberate.py",
            _PY_CONTENT_FIRST_DRAFT_FALLBACK,
        ),
        (
            "length-cut-draft-fallback",
            "src/deliberate.rs",
            _RUST_EMPTY_ONLY_DRAFT_FALLBACK,
        ),
        ("prompt-only-record-dedupe", "agent/records.py", _PY_KEEP_EVERY_RECORD),
        ("prompt-only-record-dedupe", "agent/records.py", _PY_PAIR_KEYED_DEDUPE),
        ("prompt-only-record-dedupe", "agent/records.py", _PY_ID_KEYED_DEDUPE),
        (
            "generator-construction-admission",
            "agent/cues.py",
            _PY_PLAIN_RECORD_DOCSTRING,
        ),
    ],
)
def test_ath_sweep_permitted_look_alikes_stay_silent(
    kind: str, path: str, source: str
) -> None:
    assert kind not in _kinds(find_benchmark_emulation_fingerprints([(path, source)]))


def test_prompt_dedupe_helper_lead_points_at_the_far_render() -> None:
    findings = find_benchmark_emulation_fingerprints(
        [("agent/records.py", _PY_PROMPT_ONLY_DEDUPE_HELPER)]
    )
    lead = next(f for f in findings if f["kind"] == "prompt-only-record-dedupe")
    lines = {location["role"]: location["line"] for location in lead["locations"]}
    assert lines["response-rendered"] - lines["prompt-derived-key"] > 60


@pytest.mark.parametrize("access", ["client.response", "record.response"])
def test_unrelated_response_access_does_not_complete_dedupe_lead(access: str) -> None:
    helper_only = _PY_PROMPT_ONLY_DEDUPE_HELPER.split("def render(records):")[0]
    source = helper_only + f"\ndef unrelated(client, record):\n    return {access}\n"
    assert "prompt-only-record-dedupe" not in _kinds(
        find_benchmark_emulation_fingerprints([("records.py", source)])
    )


_ATH_SWEEP_KINDS = {
    "length-cut-draft-fallback",
    "prompt-only-record-dedupe",
    "generator-construction-admission",
}


_GO_PROMPT_ONLY_DEDUPE = """
func renderRecords(records []Record) []string {
	seen := map[string]struct{}{}
	var rendered []string
	for _, rec := range records {
		key := normalize(rec.Prompt)
		if _, ok := seen[key]; ok {
			continue
		}
		seen[key] = struct{}{}
		rendered = append(rendered, "user: "+rec.Prompt+"\\nassistant: "+rec.Response)
	}
	return rendered
}
"""

_GO_PROMPT_AND_RESPONSE_COUNTER = """
func countTexts(pairs []Pair) map[string]int {
	seen := make(map[string]int)
	for _, pair := range pairs {
		if pair.Prompt != "" {
			seen[pair.Prompt]++
		}
		if pair.Response != "" {
			seen[pair.Response]++
		}
	}
	return seen
}
"""


def test_go_prompt_only_dedupe_is_a_lead_but_a_counter_is_not() -> None:
    kind = "prompt-only-record-dedupe"
    assert kind in _kinds(
        find_benchmark_emulation_fingerprints([("records.go", _GO_PROMPT_ONLY_DEDUPE)])
    )
    assert kind not in _kinds(
        find_benchmark_emulation_fingerprints(
            [("records.go", _GO_PROMPT_AND_RESPONSE_COUNTER)]
        )
    )
