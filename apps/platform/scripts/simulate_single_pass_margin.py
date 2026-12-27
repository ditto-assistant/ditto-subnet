"""Why single_pass_close_margin is 0.05 and two passes are averaged.

A model of one generator measured by panel runs: a true score drawn from a
normal prior, plus normal noise per pass. The prior and the noise are set so
that two successive runs differ by about 0.069 and land on the same side of the
0.15 floor about 71% of the time, as past rounds did (docs/popi-migration.md,
"Scale"). Standard library only: ``python3 simulate_single_pass_margin.py``.
"""

import random

FLOOR = 0.15
PRIOR_MEAN, PRIOR_SD, NOISE_SD = 0.15, 0.08, 0.065
DRAWS = 200_000

RULES = {
    "mean": lambda a, b: (a + b) / 2 >= FLOOR,
    "second only": lambda _a, b: b >= FLOOR,
    "either passes": lambda a, b: max(a, b) >= FLOOR,
    "both pass": lambda a, b: min(a, b) >= FLOOR,
}


def measure(rng: random.Random, true: float) -> float:
    return max(0.0, rng.gauss(true, NOISE_SD))


def simulate(margin: float, rule: str) -> tuple[float, float, float]:
    """Share wrongly passed, share wrongly failed, share run twice."""
    rng = random.Random(118)
    wrong_pass = wrong_fail = twice = 0
    for _ in range(DRAWS):
        true = max(0.0, rng.gauss(PRIOR_MEAN, PRIOR_SD))
        first = measure(rng, true)
        passed = first >= FLOOR
        if abs(first - FLOOR) < margin:
            twice += 1
            passed = RULES[rule](first, measure(rng, true))
        wrong_pass += passed and true < FLOOR
        wrong_fail += not passed and true >= FLOOR
    return wrong_pass / DRAWS, wrong_fail / DRAWS, twice / DRAWS


def main() -> None:
    rng = random.Random(118)
    same = gap = 0.0
    for _ in range(DRAWS):
        true = max(0.0, rng.gauss(PRIOR_MEAN, PRIOR_SD))
        a, b = measure(rng, true), measure(rng, true)
        same += (a >= FLOOR) == (b >= FLOOR)
        gap += abs(a - b)
    print(f"calibration: same side {same / DRAWS:.1%}, mean gap {gap / DRAWS:.3f}")
    print("rule           margin  wrong  wrongly passed  wrongly failed  run twice")
    cases = [("mean", m) for m in (0.0, 0.03, 0.05, 0.07, 0.10, 1.0)]
    cases += [(rule, 0.05) for rule in RULES if rule != "mean"]
    for rule, margin in cases:
        up, down, twice = simulate(margin, rule)
        print(
            f"{rule:<14} {margin:>5.2f}  {up + down:>5.1%}  {up:>14.1%}"
            f"  {down:>14.1%}  {twice:>9.1%}"
        )


if __name__ == "__main__":
    main()
