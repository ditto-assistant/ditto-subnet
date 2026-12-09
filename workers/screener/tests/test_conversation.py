import json
from uuid import uuid4

import anthropic
import httpx
import httpx2
import pytest

from ditto_screener.conversation import (
    OPENROUTER_MODEL,
    AssessmentFailure,
    JudgeMeter,
    Limits,
    MemoryHarness,
    OpusExaminer,
    evaluate,
)
from ditto_screening_protocol.conversation import (
    DIMENSIONS,
)
from ditto_screening_protocol.conversation_story import story

SEED = "a" * 64


def grades(score=4, empty=()):
    return {
        "probes": [
            {
                "turn_id": i,
                "dimension": DIMENSIONS[(i - 11) % 5],
                "score": 0 if i in empty else score,
                "quote": "" if i in empty else f"Answer for turn {i}",
                "rationale": "The observed reply meets the stated expectation.",
            }
            for i in range(11, 31)
        ]
    }


class Rig:
    def __init__(
        self,
        *,
        judge_script=("ok",),
        seed_failure=False,
        run_timeouts=(),
        long_answer_turn=None,
        usage=None,
    ):
        self.turns = []
        self.seeds = []
        self.judge_bodies = []
        self.judge_headers = []
        self.judge_script = list(judge_script)
        self.seed_failure = seed_failure
        self.run_timeouts = set(run_timeouts)
        self.long_answer_turn = long_answer_turn
        self.usage = usage or {"input_tokens": 40_000, "output_tokens": 7_000}

    def harness(self, request):
        assert "authorization" not in request.headers
        body = json.loads(request.content)
        if request.url.path == "/seed":
            self.seeds.append(body)
            return httpx.Response(
                200,
                json={
                    "pairs": 0 if self.seed_failure else len(body["pairs"]),
                    "subjects": 0,
                    "links": 0,
                },
            )
        self.turns.append(body)
        turn = len(self.turns)
        if turn in self.run_timeouts:
            raise httpx.ReadTimeout("harness took too long", request=request)
        text = f"Answer for turn {turn}"
        if turn == self.long_answer_turn:
            text += " | screwdriver set" * 2_000
        return httpx.Response(200, json={"final_text": text, "prompt_tokens": 9})

    def judge(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/v1/messages"
        self.judge_headers.append(dict(request.headers))
        body = json.loads(request.content)
        self.judge_bodies.append(body)
        step = self.judge_script.pop(0) if self.judge_script else "ok"
        if step == "rate_limited":
            return httpx2.Response(429, json={"error": {"message": "slow down"}})
        sheet = grades(empty=self.empty_turns())
        stop = "end_turn"
        if step == "bad_quote":
            sheet["probes"][0]["quote"] = "This never appeared in the transcript"
        if step == "refusal":
            stop = "refusal"
        usage = dict(self.usage)
        return httpx2.Response(
            200,
            json={
                "id": f"gen-{len(self.judge_bodies)}",
                "type": "message",
                "role": "assistant",
                "model": OPENROUTER_MODEL,
                "stop_reason": stop,
                "usage": usage,
                "content": [
                    {"type": "thinking", "thinking": "", "signature": "opaque"},
                    {"type": "text", "text": "```json\n" + json.dumps(sheet) + "\n```"},
                ],
            },
        )

    def empty_turns(self):
        return {t for t in self.run_timeouts if t >= 11}

    async def run(self, limits=None):
        limits = limits or Limits()
        judge = anthropic.AsyncAnthropic(
            auth_token="judge-only",
            api_key=None,
            base_url="https://openrouter.ai/api",
            max_retries=0,
            http_client=anthropic.DefaultAsyncHttpxClient(
                transport=httpx2.MockTransport(self.judge)
            ),
        )
        async with (
            httpx.AsyncClient(
                transport=httpx.MockTransport(self.harness)
            ) as harness_client,
            judge,
        ):
            return await evaluate(
                assessment_id=uuid4(),
                agent_id=uuid4(),
                artifact_sha256="b" * 64,
                screened_image_sha256="c" * 64,
                bench_version=17,
                seed=SEED,
                harness=MemoryHarness(harness_client, "http://127.0.0.1:8080", limits),
                examiner=OpusExaminer(judge, limits),
            )


async def test_billed_cost_is_preferred_and_labelled():
    rig = Rig(usage={"input_tokens": 40_000, "output_tokens": 7_000, "cost": 0.2875})
    report = await rig.run()
    assert report.status == "completed"
    assert report.spent_microusd == 287_500 and report.judge_cost_basis == "billed"


@pytest.mark.parametrize(
    "script,reason",
    [
        (("bad_quote",) * 3, "judge_invalid_grade"),
        (("refusal",), "judge_refused"),
        (("rate_limited",) * 3, "judge_unavailable"),
    ],
)
async def test_unverifiable_grading_never_scores(script, reason):
    report = await Rig(judge_script=script).run()
    assert report.status == "incomplete"
    assert report.error_code == reason
    assert report.conversation_micros() is None


async def test_three_consecutive_failures_stop_without_paying_the_judge():
    rig = Rig(run_timeouts=(4, 5, 6))
    report = await rig.run()
    assert report.error_code == "harness_unresponsive"
    assert len(rig.turns) == 6 and not rig.judge_bodies
    assert report.spent_microusd == 0


async def test_runaway_answer_is_truncated_and_graded():
    rig = Rig(long_answer_turn=13)
    report = await rig.run()
    assert report.status == "completed", report.error_code
    long = report.exchanges[12]
    assert long.assistant_truncated and len(long.assistant) == 8_000
    assert len(rig.seeds[13]["pairs"][0]["response"]) == 8_000


async def test_unacknowledged_ingest_is_recorded_and_the_run_continues():
    rig = Rig(seed_failure=True)
    report = await rig.run()
    # The empty-graph seed is acknowledged (0 pairs) so the run starts; every
    # later ingest reports 0 pairs and is recorded as a seed failure.
    assert report.error_code == "harness_unresponsive"
    assert [e.failure for e in report.exchanges] == ["harness_seed_failed"] * 3


async def test_budget_prevents_judge_call_before_spend():
    rig = Rig()
    report = await rig.run(Limits(judge_microusd=1))
    assert report.error_code == "judge_cost_limit"
    assert not rig.turns and not rig.judge_bodies and report.spent_microusd == 0


def test_wrong_model_is_rejected():
    meter = JudgeMeter(Limits())
    reservation = meter.reserve({"max_tokens": 100})
    with pytest.raises(AssessmentFailure, match="model_mismatch"):
        meter.reconcile(
            {"model": "openai/gpt-6-astra", "usage": {"input_tokens": 1}},
            reservation,
            100,
        )


def test_byok_zero_router_fee_does_not_erase_provider_cost():
    meter = JudgeMeter(Limits())
    reservation = meter.reserve({"max_tokens": 100})
    meter.reconcile(
        {
            "model": "anthropic/claude-opus-5.5-20260921",
            "usage": {
                "input_tokens": 100,
                "output_tokens": 50,
                "cost": 0,
                "is_byok": True,
            },
        },
        reservation,
        100,
    )
    assert meter.spent == 400 + 1_000 and meter.cost_is_upper_bound


def test_rates_cannot_understate_the_opus_price():
    with pytest.raises(ValueError, match="finite integers"):
        Limits(input_decimicros=float("nan"))
    with pytest.raises(ValueError, match="understate"):
        Limits(output_decimicros=50)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com",
        "http://localhost:8080",
        "http://127.0.0.1@evil.com",
        "http://127.0.0.1:8080/private",
        "http://169.254.169.254",
    ],
)
def test_harness_is_loopback_origin_only(url):
    with pytest.raises(ValueError, match="loopback"):
        MemoryHarness(None, url, Limits())


class _MalformedUsageRig(Rig):
    def __init__(self, *, script):
        super().__init__()
        self.script = list(script)

    def judge(self, request):
        step = self.script.pop(0) if self.script else "ok"
        if step == "ok":
            return super().judge(request)
        self.judge_bodies.append(json.loads(request.content))
        if step == "rate_limited":
            return httpx2.Response(429, json={"error": {"message": "slow"}})
        usage = None if step == "no_usage" else {"input_tokens": "many"}
        return httpx2.Response(
            200,
            json={
                "model": OPENROUTER_MODEL,
                "stop_reason": "end_turn",
                "usage": usage,
                "content": [{"type": "text", "text": "{}"}],
            },
        )


@pytest.mark.parametrize(
    "script",
    [("no_usage",), ("bad_usage",), ("rate_limited", "no_usage")],
)
async def test_unreconciled_hold_is_labelled_an_upper_bound(script):
    report = await _MalformedUsageRig(script=script).run()
    assert report.status == "incomplete"
    assert report.error_code == "judge_usage_unverifiable"
    assert report.spent_microusd > 0  # The hold is retained...
    assert report.judge_cost_is_upper_bound  # ...and never presented as a bill.
    assert report.judge_cost_basis == "reservation"


async def test_released_errors_and_valid_settlement_stay_exact():
    report = await Rig(judge_script=("rate_limited", "bad_quote", "ok")).run()
    assert report.status == "completed" and report.judge_requests == 3
    assert report.spent_microusd == 600_000
    assert not report.judge_cost_is_upper_bound
    assert report.judge_cost_basis == "tariff"


async def test_judge_hold_stops_a_repair_chain_as_a_budget_outcome():
    rig = Rig(judge_script=("bad_quote", "bad_quote", "ok"))
    report = await rig.run(Limits(judge_microusd=850_000))
    assert report.status == "incomplete"
    assert report.error_code == "judge_cost_limit"
    assert report.judge_requests == 2 and len(rig.judge_bodies) == 2
    assert report.spent_microusd == 600_000 <= report.reserved_microusd == 850_000


async def test_typical_grading_completes_inside_the_judge_hold():
    report = await Rig().run(Limits(judge_microusd=850_000))
    assert report.status == "completed"
    assert report.spent_microusd == 300_000 and report.reserved_microusd == 850_000


def test_worst_case_evidence_is_cut_to_fit_the_judge_hold():
    from ditto_screener.conversation import (
        JUDGE_EVIDENCE_BYTES,
        grade_evidence,
        judge_body,
        wire_bytes,
    )
    from ditto_screening_protocol.conversation import Exchange

    turns = story(SEED)
    exchanges = [
        Exchange(
            turn_id=t.turn_id,
            session=(t.turn_id - 1) // 3 + 1,
            user=t.user,
            # Quotes and newlines double when the body re-escapes them.
            assistant=('"\n' * 3_999) + "é!",
        )
        for t in turns
    ]
    evidence = grade_evidence(exchanges, turns)
    assert wire_bytes(evidence) <= JUDGE_EVIDENCE_BYTES
    shown = json.loads(evidence.split("instruction.\n", 1)[1])["exchanges"]
    assert all(e["truncated"] for e in shown)
    assert all(
        e["assistant"] and e["assistant"] in x.assistant
        for e, x in zip(shown, exchanges, strict=True)
    )
    meter = JudgeMeter(Limits(judge_microusd=850_000))
    meter.preflight()
    reservation, _ = meter.reserve(judge_body(evidence))
    assert reservation <= 850_000  # The request preflight priced is affordable.
