"""The model-use rule, calibrated against the production distribution.

Every honest fixture below is a real measured run: the score's ``n`` joined to
the inference grant bound to that score's lease, over all 436 scored
``bench_version=7`` runs in production on 2026-07-27.
"""

from __future__ import annotations

from ditto.api_models.model_use import ModelUseVerdict
from ditto.api_server.model_use import (
    MIN_CALLS_PER_CASE,
    MIN_PROMPT_TOKENS_PER_CASE,
    ModelUseMode,
    ModelUsePolicy,
    evaluate_model_use,
    model_use_factor,
)
from ditto.db.queries.inference import LeaseModelUsage

SHADOW = ModelUsePolicy(mode=ModelUseMode.SHADOW)
ENFORCE = ModelUsePolicy(mode=ModelUseMode.ENFORCE)


def _usage(calls: int, prompt: int, completion: int = 0) -> LeaseModelUsage:
    return LeaseModelUsage(
        chat_calls=calls,
        prompt_tokens=prompt,
        completion_tokens=completion,
        accounting_version=2,
    )


# (name, calls, prompt_tokens, cases) -- measured production runs.
HONEST_RUNS = [
    ("kabaw-v49 (champion, honest minimum)", 416, 687_293, 281),
    ("kabaw-v49", 445, 761_280, 280),
    ("kabaw-v31", 398, 791_254, 279),
    ("kabaw-v24c", 389, 964_044, 279),
    ("lihai", 453, 1_115_518, 280),
    ("OracleMind", 432, 1_231_525, 280),
    ("cliM@X-v22", 421, 2_080_075, 280),
    ("dominator-4", 590, 1_237_559, 280),
    ("isop", 705, 3_102_922, 280),
    ("maybe-v0", 412, 2_035_635, 280),
    ("banblackycat", 444, 1_167_404, 277),
    ("aiforge", 408, 1_099_295, 279),
    ("Jupiter_v7_2", 261, 4_019_317, 280),
    ("maia-sn118-v1", 523, 8_780_215, 280),
]


def test_the_honest_minimum_clears_both_gates_with_an_order_of_magnitude_to_spare() -> (
    None
):
    """Margin, stated numerically, so a future threshold edit has to face it."""
    champion = evaluate_model_use(_usage(416, 687_293), cases=281, policy=ENFORCE)
    assert champion.prompt_tokens_per_case is not None
    assert champion.calls_per_case is not None
    assert champion.prompt_tokens_per_case / MIN_PROMPT_TOKENS_PER_CASE > 10
    assert champion.calls_per_case / MIN_CALLS_PER_CASE > 5


def test_the_retrieval_only_shape_is_flagged() -> None:
    """One 74-token probe across a 280-case run: the observed abuse."""
    result = evaluate_model_use(_usage(1, 74, 1), cases=280, policy=ENFORCE)
    assert result.verdict is ModelUseVerdict.NOT_USED
    assert result.reason is not None
    assert "prompt tokens/case" in result.reason
    assert "model calls/case" in result.reason
    assert model_use_factor(result.verdict, mode=ModelUseMode.ENFORCE) == 0.0


def test_a_run_that_graded_no_cases_is_never_penalised() -> None:
    """No cases means no denominator, not an accusation."""
    result = evaluate_model_use(_usage(0, 0), cases=0, policy=ENFORCE)
    assert result.verdict is ModelUseVerdict.UNMEASURED


def test_off_mode_makes_no_finding_at_all() -> None:
    result = evaluate_model_use(
        _usage(1, 74, 1), cases=280, policy=ModelUsePolicy(mode=ModelUseMode.OFF)
    )
    assert result.verdict is ModelUseVerdict.UNMEASURED


def test_the_published_thresholds_are_the_enforced_thresholds() -> None:
    """A miner cannot be held to a bar different from the one on the page."""
    published = evaluate_model_use(
        _usage(1, 74, 1), cases=280, policy=ENFORCE
    ).as_public_dict()
    assert published["min_prompt_tokens_per_case"] == MIN_PROMPT_TOKENS_PER_CASE
    assert published["min_calls_per_case"] == MIN_CALLS_PER_CASE
