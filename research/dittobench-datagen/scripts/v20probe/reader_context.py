"""Retrieval contexts for a general memory-agent stand-in, plus a BM25 baseline.

The general reader is retrieve-then-read: BM25 over the user's visible memory
(waves up to run_after_wave), top-K records with their timestamps, then a
model answers from those records only. This file builds the retrieval half
and a model-free baseline that answers with the top record verbatim.

Usage:
  python3 reader_context.py contexts K OUT.jsonl PACK.json [...]
  python3 reader_context.py bm25echo OUT_ANSWERS.json PACK.json
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter

TOK = re.compile(r"[a-z0-9']+")
STOP_WORDS = """
    the a an of to in on at for and or is are was were be been it its this that with
    as by from which what who whom whose when where how do does did i me my we our
    you your they their them he she his her now these days moment give whatever have
    """
STOP = set(STOP_WORDS.split())


def toks(text: str) -> list[str]:
    return [t for t in TOK.findall(text.lower()) if t not in STOP]


def visible_pairs(pack: dict, case: dict) -> list[dict]:
    uid = case.get("user_id") or ""
    out = []
    for wi, w in enumerate(pack.get("memory_waves", [])):
        if wi > int(case.get("run_after_wave") or 0):
            break
        if (w.get("user_id") or "") != uid:
            continue
        out.extend(w.get("pairs", []))
    return out


def bm25(query: str, docs: list[str], k1: float = 1.2, b: float = 0.75) -> list[float]:
    dt = [toks(d) for d in docs]
    n = len(dt)
    avg = sum(len(d) for d in dt) / max(1, n)
    df = Counter(t for d in dt for t in set(d))
    q = toks(query)
    scores = []
    for d in dt:
        tf = Counter(d)
        s = 0.0
        for t in q:
            if t not in tf:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += (
                idf
                * tf[t]
                * (k1 + 1)
                / (tf[t] + k1 * (1 - b + b * len(d) / max(1, avg)))
            )
        scores.append(s)
    return scores


def retrieve(pack: dict, case: dict, k: int) -> list[dict]:
    pairs = visible_pairs(pack, case)
    docs = [p.get("prompt", "") + " " + p.get("response", "") for p in pairs]
    sc = bm25(case["question"], docs)
    top = sorted(range(len(pairs)), key=lambda i: -sc[i])[:k]
    top.sort(key=lambda i: pairs[i].get("timestamp", ""))
    return [pairs[i] for i in top]


def cmd_contexts(k: int, out_path: str, paths: list[str]) -> int:
    n = 0
    with open(out_path, "w", encoding="utf-8") as out:
        for p in paths:
            with open(p, encoding="utf-8") as f:
                pack = json.load(f)
            # Case ids repeat across seeds of one generator: qualify them.
            tag = p.rsplit("/", 1)[-1].split(".")[0]
            for c in pack["cases"]:
                recs = retrieve(pack, c, k)
                out.write(
                    json.dumps(
                        {
                            "id": f"{tag}::{c['id']}",
                            "question": c["question"],
                            "records": [
                                f"[{r.get('timestamp', '')}] {r.get('prompt', '')}"
                                for r in recs
                            ],
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                n += 1
    print(f"{n} cases -> {out_path}")
    return 0


def cmd_bm25echo(out_path: str, pack_path: str) -> int:
    with open(pack_path, encoding="utf-8") as f:
        pack = json.load(f)
    answers = {}
    for c in pack["cases"]:
        recs = retrieve(pack, c, 1)
        answers[c["id"]] = recs[0].get("prompt", "") if recs else ""
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(answers, f)
    return 0


def main(argv: list[str]) -> int:
    if argv[1] == "contexts":
        return cmd_contexts(int(argv[2]), argv[3], argv[4:])
    if argv[1] == "bm25echo":
        return cmd_bm25echo(argv[2], argv[3])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
