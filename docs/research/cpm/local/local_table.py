# ruff: noqa: E501 -- long command lines in the docstring
"""Tabulate local_cm_run.py / e2e_local.py runs: score (bootstrap CI), paired
difference vs a baseline run, and latency/memory from the per-call stats.

    python3 -I docs/research/cpm/local/local_table.py ~/cpm-poc/local/runs/exec-*.jsonl \\
        --base ~/cpm-poc/cm/runs/th-t08-mlx-q2b-v3.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
from pathlib import Path


def load(p: Path) -> dict[tuple[int, str], dict]:
    out = {}
    for line in p.read_text().splitlines():
        r = json.loads(line)
        out[(r["seed"], r["case_id"])] = r
    return out


def ci(xs: list[float], n: int = 2000) -> tuple[float, float]:
    rng = random.Random(7)
    ms = sorted(statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(n))
    return ms[int(0.025 * n)], ms[int(0.975 * n)]


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+", type=Path)
    ap.add_argument("--base", type=Path)
    args = ap.parse_args()
    base = load(args.base) if args.base else None
    hdr = (
        "arm",
        "n",
        "score [95% CI]",
        "Δ vs base [95% CI]",
        "same score",
        "call s p50/p95",
        "TTFT s p50/p95",
        "episode s p50/p95",
        "calls/ep",
        "prefill tok/s",
        "decode tok/s",
        "peak GB (footprint)",
        "errors",
    )
    print("| " + " | ".join(hdr) + " |")
    print("|" + "---|" * len(hdr))
    for p in args.runs:
        rs = load(p)
        v = list(rs.values())
        sc = [r["score"] for r in v]
        lo, hi = ci(sc)
        delta = same = "–"
        if base:
            keys = [k for k in rs if k in base]
            d = [rs[k]["score"] - base[k]["score"] for k in keys]
            dlo, dhi = ci(d)
            delta = f"{statistics.fmean(d):+.3f} [{dlo:+.3f}, {dhi:+.3f}]"
            same = f"{sum(x == 0 for x in d)}/{len(d)}"
        calls = [c for r in v for c in r.get("calls", [])]
        ep = [r.get("e2e_s", r.get("episode_wall", 0.0)) for r in v if "calls" in r]
        cw = [c["wall"] for c in calls]
        tt = [c["ttft"] for c in calls]
        new_tok = sum(c["prompt_tokens"] - c.get("reused_tokens", 0) for c in calls)
        pre_s = sum(c["ttft"] for c in calls)
        dec_tok = sum(c["gen_tokens"] for c in calls)
        dec_s = sum(c["gen_tokens"] / c["decode_tps"] for c in calls if c["decode_tps"])
        peak = max(
            [
                r.get("stack_peak_footprint_gb", r.get("peak_footprint_gb", 0.0))
                for r in v
            ]
        )
        errs = sum(1 for r in v if "error" in r)
        print(
            "| "
            + " | ".join(
                [
                    p.stem,
                    str(len(v)),
                    f"{statistics.fmean(sc):.3f} [{lo:.2f}, {hi:.2f}]",
                    delta,
                    same,
                    f"{pct(cw, 0.5):.2f} / {pct(cw, 0.95):.2f}",
                    f"{pct(tt, 0.5):.2f} / {pct(tt, 0.95):.2f}",
                    f"{pct(ep, 0.5):.1f} / {pct(ep, 0.95):.1f}",
                    f"{len(calls) / max(1, len(ep)):.2f}",
                    f"{new_tok / pre_s:.0f}" if pre_s else "–",
                    f"{dec_tok / dec_s:.0f}" if dec_s else "–",
                    f"{peak:.2f}",
                    str(errs),
                ]
            )
            + " |"
        )


if __name__ == "__main__":
    main()
