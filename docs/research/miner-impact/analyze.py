#!/usr/bin/env python3
"""Paired on/off analysis for one feature-ablation run.

items.jsonl: {"id", "src", "gold": [memory ids]}
runs.jsonl:  {"item", "arm", "ms", "hits": [{"id", "notes"?}]}  one row per item and arm

Every contrast is paired by item. Intervals are percentile bootstraps over items.
"""

import argparse
import collections
import json
import random
import statistics


def score(hits, gold, k):
    ids, gold = hits[:k], set(gold)
    found = gold.intersection(ids)
    rank = next((i + 1 for i, x in enumerate(ids) if x in gold), None)
    return {
        "recall": len(found) / len(gold),
        "any": float(bool(found)),
        "all": float(found == gold),
        "mrr": 1 / rank if rank else 0.0,
    }


def interval(diffs, draws=10_000, seed=7):
    """Mean difference with a 95% percentile bootstrap interval."""
    rng, n = random.Random(seed), len(diffs)
    if n < 2:
        raise ValueError("a paired interval needs at least two items")
    means = sorted(sum(rng.choices(diffs, k=n)) / n for _ in range(draws))
    return sum(diffs) / n, means[int(0.025 * draws)], means[int(0.975 * draws) - 1]


def verdict(low, high, margin):
    """The rule in README.md. `margin` is the smallest effect worth claiming."""
    if high < 0:
        return "harm"
    if low > 0:
        return "improvement"
    if high < margin:
        return "no improvement"
    return "unresolved"


def percentile(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))]


def load(items_path, runs_path):
    with open(items_path) as f:
        items = {x["id"]: x for x in map(json.loads, f)}
    runs = collections.defaultdict(dict)
    with open(runs_path) as f:
        for row in map(json.loads, f):
            if row["item"] in runs[row["arm"]]:
                raise ValueError(f"duplicate row: {row['arm']} {row['item']}")
            runs[row["arm"]][row["item"]] = row
    for arm, rows in runs.items():
        if rows.keys() != items.keys():
            raise ValueError(f"arm {arm} covers {len(rows)} of {len(items)} items")
    return items, runs


def report(items, runs, contrasts, k, margin, draws=10_000):
    out = {"k": k, "items": len(items), "arms": {}, "contrasts": []}
    groups = {"all": list(items)}
    for name, x in items.items():
        groups.setdefault(x["src"], []).append(name)
    scored = {
        arm: {i: score([h["id"] for h in r["hits"]], items[i]["gold"], k)
              for i, r in rows.items() if items[i]["gold"]}
        for arm, rows in runs.items()
    }  # fmt: skip
    for arm, rows in runs.items():
        ms = [r["ms"] for r in rows.values()]
        out["arms"][arm] = {
            "ms_p50": percentile(ms, 0.5),
            "ms_p95": percentile(ms, 0.95),
        }
        for g, ids in groups.items():
            got = [scored[arm][i]["recall"] for i in ids if i in scored[arm]]
            out["arms"][arm][f"{g}_recall"] = statistics.fmean(got)
    for on, off in contrasts:
        for g, ids in groups.items():
            a, b = runs[on], runs[off]
            row = {"on": on, "off": off, "group": g}
            tops = [
                (
                    [h["id"] for h in a[i]["hits"][:k]],
                    [h["id"] for h in b[i]["hits"][:k]],
                )
                for i in ids
            ]
            row["set_changed"] = sum(set(x) != set(y) for x, y in tops) / len(ids)
            row["order_changed"] = sum(x != y for x, y in tops) / len(ids)
            row["ms"] = interval([a[i]["ms"] - b[i]["ms"] for i in ids], draws)
            gold = [i for i in ids if i in scored[on]]
            row["n_gold"] = len(gold)
            for m in ("recall", "any", "all", "mrr"):
                d = [scored[on][i][m] - scored[off][i][m] for i in gold]
                row[m] = interval(d, draws)
                if m == "recall":
                    row["wins"], row["losses"] = (
                        sum(x > 0 for x in d),
                        sum(x < 0 for x in d),
                    )
                    row["verdict"] = verdict(row[m][1], row[m][2], margin)
            out["contrasts"].append(row)
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("items")
    p.add_argument("runs")
    p.add_argument("--contrast", action="append", required=True, metavar="ON:OFF")
    p.add_argument("--k", type=int, default=5)
    p.add_argument("--margin", type=float, default=0.02)
    args = p.parse_args()
    items, runs = load(args.items, args.runs)
    pairs = [tuple(c.split(":")) for c in args.contrast]
    print(json.dumps(report(items, runs, pairs, args.k, args.margin), indent=1))


if __name__ == "__main__":
    main()
