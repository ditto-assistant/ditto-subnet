"""Seed-sensitivity ("hash property") metrics for generator packs.

For packs of one generator on different seeds, measures how much of the
surface a lookup table learned on one seed still matches on another:

- record/question template coverage: share of seed-B skeletons whose template
  key already appeared on seed A (the upper bound on exact-template regex
  transfer);
- template 4-gram Jaccard between the two seeds' skeleton sets;
- distinct template keys per seed.

Usage: python3 -I surface.py OUT.json GEN=packA.json,packB.json,... [...]
"""

from __future__ import annotations

import itertools
import json
import sys

import skeleton as sk


def ngrams(text: str, n: int = 4) -> set[tuple[str, ...]]:
    toks = text.lower().split()
    return {tuple(toks[i : i + n]) for i in range(max(0, len(toks) - n + 1))}


def pack_surface(pack: dict) -> dict:
    recs = [
        sk.template_key(s) for _, f, s in sk.record_skeletons(pack) if f == "prompt"
    ]
    qs = [sk.template_key(s) for _, s in sk.question_skeletons(pack)]
    grams: set = set()
    for t in recs + qs:
        grams |= ngrams(t)
    return {"records": recs, "questions": qs, "grams": grams}


def coverage(train: list[str], test: list[str]) -> float:
    seen = set(train)
    return sum(1 for t in test if t in seen) / max(1, len(test))


def jaccard(a: set, b: set) -> float:
    return len(a & b) / max(1, len(a | b))


def compare(packs: list[dict]) -> dict:
    surf = [pack_surface(p) for p in packs]
    rows = []
    for i, j in itertools.permutations(range(len(packs)), 2):
        a, b = surf[i], surf[j]
        rows.append(
            {
                "record_cov": coverage(a["records"], b["records"]),
                "question_cov": coverage(a["questions"], b["questions"]),
                "gram_jaccard": jaccard(a["grams"], b["grams"]),
            }
        )

    def mean(k: str) -> float:
        return round(sum(r[k] for r in rows) / max(1, len(rows)), 4)

    return {
        "seeds": len(packs),
        "record_template_coverage": mean("record_cov"),
        "question_template_coverage": mean("question_cov"),
        "template_4gram_jaccard": mean("gram_jaccard"),
        "distinct_record_templates_per_seed": round(
            sum(len(set(s["records"])) for s in surf) / len(surf), 1
        ),
        "distinct_question_templates_per_seed": round(
            sum(len(set(s["questions"])) for s in surf) / len(surf), 1
        ),
        "records_per_seed": round(sum(len(s["records"]) for s in surf) / len(surf), 1),
    }


def main(argv: list[str]) -> int:
    out_path, specs = argv[1], argv[2:]
    result = {}
    for spec in specs:
        name, paths = spec.split("=", 1)
        packs = [sk.load(p) for p in paths.split(",")]
        result[name] = compare(packs)
        print(name, json.dumps(result[name]))
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
