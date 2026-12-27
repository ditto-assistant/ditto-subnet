"""Summarise cm_run.py result files: score with a bootstrap CI, pass rate,
speed, script behaviour, and paired differences against a baseline arm.

    python3 -I cm_table.py runs/*.jsonl --base runs/zs-qwen3-5-2b.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
from collections import defaultdict
from pathlib import Path


def load(p: Path) -> dict[tuple[int, str], dict]:
    out = {}
    for line in p.read_text().splitlines():
        r = json.loads(line)
        if "scripts" in r:
            out[(r["seed"], r["case_id"])] = r
    return out


def ci(xs: list[float], n: int = 2000) -> tuple[float, float]:
    rng = random.Random(7)
    ms = sorted(statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(n))
    return ms[int(0.025 * n)], ms[int(0.975 * n)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+", type=Path)
    ap.add_argument("--base", type=Path)
    ap.add_argument("--by-category", action="store_true")
    args = ap.parse_args()
    arms = {p.stem: load(p) for p in args.runs}
    base = load(args.base) if args.base else None
    hdr = (
        "arm",
        "n",
        "score",
        "95% CI",
        "pass",
        "ep s (p50)",
        "call s (p50)",
        "calls/ep",
        "out tok/ep",
        "scripts/ep",
        "native",
        "script err",
        "fmt fb",
        "$/1k ep",
    )
    print("| " + " | ".join(hdr) + " |")
    print("|" + "---|" * len(hdr))
    for name, rs in arms.items():
        v = list(rs.values())
        if not v:
            continue
        s = [r["score"] for r in v]
        lo, hi = ci(s)
        scripts = [x for r in v for x in r["scripts"]]
        native = sum(x["engine"] == "native" for x in scripts) / max(1, len(scripts))
        err = sum(bool(x["error"]) for x in scripts) / max(1, len(scripts))
        calls = [r["calls_model"] for r in v]
        per_call = [r["model_wall"] / max(1, r["calls_model"]) for r in v]
        cost = statistics.fmean(r.get("cost_usd", 0.0) for r in v) * 1000
        row = (
            name,
            len(v),
            f"{statistics.fmean(s):.3f}",
            f"[{lo:.3f}, {hi:.3f}]",
            f"{sum(x >= 0.99 for x in s) / len(s):.2f}",
            f"{statistics.median(r['episode_wall'] for r in v):.1f}",
            f"{statistics.median(per_call):.2f}",
            f"{statistics.fmean(calls):.1f}",
            f"{statistics.fmean(r['output_tokens'] for r in v):.0f}",
            f"{len(scripts) / len(v):.1f}",
            f"{native:.2f}",
            f"{err:.2f}",
            f"{statistics.fmean(r['format_fallback'] for r in v):.2f}",
            f"{cost:.2f}",
        )
        print("| " + " | ".join(map(str, row)) + " |")
    if base:
        print("\nPaired differences against", args.base.stem, "(common cases only)\n")
        print("| arm | n | diff | 95% CI |\n|---|---|---|---|")
        for name, rs in arms.items():
            common = sorted(set(rs) & set(base))
            if not common or rs is base:
                continue
            d = [rs[k]["score"] - base[k]["score"] for k in common]
            lo, hi = ci(d)
            print(
                f"| {name} | {len(d)} | {statistics.fmean(d):+.3f} "
                f"| [{lo:+.3f}, {hi:+.3f}] |"
            )
    if args.by_category:
        fam = defaultdict(dict)
        for name, rs in arms.items():
            groups = defaultdict(list)
            for r in rs.values():
                groups[r["category"].split("_")[0]].append(r["score"])
            for g, xs in groups.items():
                fam[g][name] = (statistics.fmean(xs), len(xs))
        names = list(arms)
        print("\n| family | " + " | ".join(names) + " |\n|---|" + "---|" * len(names))
        for g in sorted(fam):
            cells = [
                f"{fam[g][n][0]:.2f} ({fam[g][n][1]})" if n in fam[g] else "–"
                for n in names
            ]
            print(f"| {g} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main()
