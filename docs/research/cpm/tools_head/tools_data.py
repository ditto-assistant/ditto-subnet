"""Build the tool-selector ("tools head") dataset from v18 tool cases.

Each row is one tool case: the user's request, the seed's whole tool catalog
(as the Code Mode executor sees it), and the gold tools (`expected`). The
selector encodes every tool on its own, so which apps a user has connected
cannot change a tool's vector; only the candidate set changes.

Splits:
- train: seeds --train-seeds (default 1000-1063, the executor's training
  seeds and more), with every tool of the held-out apps removed from the
  catalog and every case whose gold uses one dropped;
- eval: seeds --eval-seeds (default 42,7,1234,2026, the executor's held-out
  seeds), full catalogs.

App of a tool: "core" when the tool is in every seed's catalog (Ditto's own
tools), else its name prefix (`hubspot_list_deals` -> hubspot). Held-out apps
are recurring connector apps picked by a hash of the name, so the split is a
pure function of the app set. Eval rows tag each gold tool as `core`, `seen`
(its app is gold somewhere in train), `heldout` (a held-out app), `novel` (an
app that never appears in a training catalog, e.g. a seed-invented one) or
`catalog_only` (in training catalogs, but never a gold app there).

Negatives for training, per case: up to 8 tools of the gold tools' apps
(look-alikes such as send vs draft), the top 24 IDF matches (what keyword
search confuses it with) and 24 random catalog tools. Restraint cases (no gold
tool) are kept out of training and reported separately in eval.

    python3 -I tools_data.py --raw ~/cpm-poc/tools/raw --out ~/cpm-poc/tools/data
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import random
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location(
    "cm_run", HERE.parent / "codemode" / "cm_run.py"
)
cm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cm)

N_APP_NEG, N_IDF_NEG, N_RAND_NEG = 8, 24, 24


def seeds_of(s: str) -> list[int]:
    out: list[int] = []
    for part in s.split(","):
        if "-" in part:
            a, b = map(int, part.split("-"))
            out += list(range(a, b + 1))
        elif part:
            out.append(int(part))
    return out


def app_of(name: str, core: set[str]) -> str:
    return "core" if name in core else name.split("_")[0].lower()


def heldout(app: str, frac: int) -> bool:
    return int(hashlib.sha256(app.encode()).hexdigest(), 16) % frac == 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--train-seeds", default="1000-1063")
    ap.add_argument("--eval-seeds", default="42,7,1234,2026")
    ap.add_argument("--heldout-frac", type=int, default=5, help="1 in N recurring apps")
    args = ap.parse_args()
    tr, ev = seeds_of(args.train_seeds), seeds_of(args.eval_seeds)
    raw = {s: json.loads((args.raw / f"{s}.json").read_text()) for s in tr + ev}
    presence = Counter(t["name"] for s in raw for t in raw[s]["catalog"])
    core = {n for n, k in presence.items() if k == len(raw)}
    # recurring connector apps: gold in at least 2 training seeds
    gold_seeds: dict[str, set[int]] = {}
    for s in tr:
        for c in raw[s]["cases"]:
            for g in c["expected"] or []:
                gold_seeds.setdefault(app_of(g, core), set()).add(s)
    recurring = sorted(
        a for a, ss in gold_seeds.items() if a != "core" and len(ss) >= 2
    )
    held = {a for a in recurring if heldout(a, args.heldout_frac)}
    train_apps = {
        app_of(t["name"], core)
        for s in tr
        for t in raw[s]["catalog"]
        if app_of(t["name"], core) not in held
    }
    gold_train_apps = {a for a in gold_seeds if a not in held}
    args.out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(7)
    stats: Counter = Counter()
    with (args.out / "train.jsonl").open("w") as f:
        for s in tr:
            cat = [t for t in raw[s]["catalog"] if app_of(t["name"], core) not in held]
            by = {t["name"]: t for t in cat}
            short = cm.Shortlist(cat)
            for c in raw[s]["cases"]:
                gold = c["expected"] or []
                if not gold:
                    stats["train:restraint_skipped"] += 1
                    continue
                if any(app_of(g, core) in held for g in gold) or not all(
                    g in by for g in gold
                ):
                    stats["train:heldout_or_missing_skipped"] += 1
                    continue
                gapps = {app_of(g, core) for g in gold} - {"core"}
                same = [n for n in by if app_of(n, core) in gapps and n not in gold]
                rng.shuffle(same)
                idf = [
                    t["name"]
                    for t in short.pick(
                        c["prompt"], [], 4 + N_IDF_NEG + len(gold), gold=False
                    )
                    if t["name"] not in gold and t["name"] not in cm.MEMORY_TOOLS
                ][:N_IDF_NEG]
                pool = [n for n in by if n not in gold]
                neg = list(
                    dict.fromkeys(same[:N_APP_NEG] + idf + rng.sample(pool, N_RAND_NEG))
                )
                f.write(
                    json.dumps(
                        {
                            "seed": s,
                            "case_id": c["id"],
                            "category": c["category"],
                            "query": c["prompt"],
                            "pos": [cm.signature(by[g]) for g in gold],
                            "neg": [cm.signature(by[n]) for n in neg],
                        }
                    )
                    + "\n"
                )
                stats["train:rows"] += 1
    with (args.out / "eval.jsonl").open("w") as f:
        for s in ev:
            for c in raw[s]["cases"]:
                gold = c["expected"] or []
                tags = []
                for g in gold:
                    a = app_of(g, core)
                    tags.append(
                        "core"
                        if a == "core"
                        else "heldout"
                        if a in held
                        else "seen"
                        if a in gold_train_apps
                        else "novel"
                        if a not in train_apps
                        else "catalog_only"  # in train catalogs, never gold there
                    )
                stats[
                    "eval:" + ("restraint" if not gold else "+".join(sorted(set(tags))))
                ] += 1
                f.write(
                    json.dumps(
                        {
                            "seed": s,
                            "case_id": c["id"],
                            "category": c["category"],
                            "query": c["prompt"],
                            "gold": gold,
                            "gold_tags": tags,
                        }
                    )
                    + "\n"
                )
    for s in ev:
        (args.out / f"catalog-{s}.json").write_text(json.dumps(raw[s]["catalog"]))
    meta = {
        "core_tools": len(core),
        "recurring_apps": len(recurring),
        "heldout_apps": sorted(held),
        "stats": dict(sorted(stats.items())),
    }
    (args.out / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
