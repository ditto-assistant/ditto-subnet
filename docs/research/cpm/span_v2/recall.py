#!/usr/bin/env python3
"""Recall-oriented decoding of a K-slot span head from saved logits (span-v2.md §14).

`eval_multi.py multi --dump-logits` saves every document's head logits. This
script decodes them again on the CPU with rules that trade tokens for recall,
without another forward pass:

1. **Proposals.** Every slot proposes its `top_m` best non-overlapping spans
   (each inside one memory, at most `max_span` tokens), scored by margin over
   that slot's null score. Proposals from all slots are ranked by margin and
   deduplicated greedily (no overlaps).
2. **Gate.** "No answer" is decided first: by the count head (n̂ = 0), by the
   top proposal's margin (`margin`, at most `gate_tau`), or by either
   (`both`).
3. **Keep.** The top n̂ + `extra` proposals, plus every proposal with margin
   above `tau`, in rank order, while the packet stays within `budget` tokens.
4. **Widen.** Each kept span may grow to its sentence (`clause`, the
   `multi_data.clause_bounds` rule inside its memory), or by `pad` tokens on
   each side, never past its memory.

Modes:

- `sweep --set CALIB.jsonl:CALIB.safetensors [--set ...]`: every rule on a
  grid, scored on each set (needle containment, null correct, tokens over
  positive documents). The best rule whose worst set stays within
  `--max-tokens` and `--min-null` is printed as JSON (highest worst-set
  containment, ties to fewer tokens). Run this on the calibration seed only.
- `curve --set ... --rule BASE --vary KEY --values V1,V2,...`: the
  containment-vs-tokens curve of one rule family, varying one parameter
  (for example `tau`, or `budget` with `extra` 72). Nothing is picked here.
- `apply --set DATA.jsonl:LOGITS.safetensors --rule JSON`: one rule on one
  set; writes the same summary and `.preds.jsonl` as `eval_multi.py`, so
  `reader_eval.py` can read it.

    uv run --project services/cpm-scorer python \\
        docs/research/cpm/span_v2/recall.py sweep --model runs/r24/final \\
        --set calib.jsonl:r24-calib.safetensors \\
        --set calib-long.jsonl:r24-calib-long.safetensors --out sweep.json
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import pickle
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import multi_model as mm  # noqa: E402
from cpm_scorer import model as m  # noqa: E402
from cpm_scorer.bases import get_base  # noqa: E402
from multi_data import clause_bounds  # noqa: E402

TOP_M = 6  # proposals cached per slot; a rule may use fewer


def log(msg: str) -> None:
    print(f"[recall {time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def slot_proposals(logits, e: mm.EncodedMulti, k: int, max_span: int, seg, top_m: int):
    """[(margin, i, j, slot, rank)] in input-token positions, plus count logits."""
    import torch

    first, last = e.doc_tokens
    n = last - first + 1
    pos = torch.tensor(mm._slot_positions(e))
    full = logits[pos].detach().cpu().to(torch.float64)
    sub = full[:, : 2 * k]
    count = full[n, 2 * k :].tolist() if full.shape[1] > 2 * k else None
    ok = mm._same_segment(torch.as_tensor(seg, dtype=torch.long), max_span)
    ii = torch.arange(n)[:, None]
    jj = ii + torch.arange(max_span)[None, :]
    neg = torch.full((n,), float("-inf"), dtype=torch.float64)
    out = []
    for slot in range(k):
        s, t = sub[:n, 2 * slot], sub[:n, 2 * slot + 1]
        null = float(sub[n, 2 * slot] + sub[n, 2 * slot + 1])
        cols = [s + (torch.cat([t[o:], neg[:o]]) if o else t) for o in range(max_span)]
        grid = torch.stack(cols, 1)
        grid[~ok] = float("-inf")
        for rank in range(top_m):
            flat = int(torch.argmax(grid.reshape(-1)))
            i, o = divmod(flat, max_span)
            score = float(grid[i, o])
            if score == float("-inf"):
                break
            j = i + o
            out.append((score - null, first + i, first + j, slot, rank))
            grid[(ii <= j) & (jj >= i)] = float("-inf")
    return out, count


def widen(span, mode: str, pad: int, e: mm.EncodedMulti, seg, doc: str, pairs):
    """Grow one token span to its sentence or by `pad` tokens, inside its memory."""
    a, b = span
    first, last = e.doc_tokens
    mem = seg[a - first]
    lo = a
    while lo > first and seg[lo - 1 - first] == mem:
        lo -= 1
    hi = b
    while hi < last and seg[hi + 1 - first] == mem:
        hi += 1
    if mode == "clause" and mem >= 0:
        p = pairs[mem]
        text = doc[p["start"] : p["end"]]
        ca = max(e.offsets[a][0], p["start"]) - p["start"]
        cb = min(e.offsets[b][1], p["end"]) - p["start"]
        sa, sb = clause_bounds(text, ca, cb)
        sa, sb = sa + p["start"], sb + p["start"]
        na = next(x for x in range(lo, a + 1) if e.offsets[x][1] > sa)
        nb = next(x for x in range(hi, b - 1, -1) if e.offsets[x][0] < sb)
        a, b = min(a, na), max(b, nb)
    if pad:
        a, b = max(lo, a - pad), min(hi, b + pad)
    return a, b


def merge(spans):
    out: list[list[int]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [tuple(x) for x in out]


def select(props, count, rule: dict, wid):
    """Apply one rule to a document's cached proposals; returns token spans."""
    top_m = rule.get("top_m", 1)
    ranked = sorted(
        (p for p in props if p[4] < top_m), key=lambda p: (-p[0], p[1], p[2])
    )
    taken = []
    for p in ranked:
        if any(p[1] <= q[2] and q[1] <= p[2] for q in taken):
            continue
        taken.append(p)
    gate = rule.get("gate", "count" if count is not None else "margin")
    n_hat = max(range(len(count)), key=lambda c: (count[c], -c)) if count else None
    if gate == "count" and n_hat == 0:
        return []
    if gate in ("margin", "both") and (
        not taken or taken[0][0] <= rule.get("gate_tau", 0.0)
    ):
        return []
    if gate == "both" and n_hat == 0:
        return []
    keep = []
    for r, p in enumerate(taken):
        by_count = n_hat is not None and r < n_hat + rule.get("extra", 0)
        by_tau = rule.get("tau") is not None and p[0] > rule["tau"]
        if by_count or by_tau:
            keep.append(p)
    budget = rule.get("budget")
    chosen: list[tuple[int, int]] = []
    for p in keep:
        trial = merge([*chosen, wid((p[1], p[2]))])
        if budget and chosen and sum(b - a + 1 for a, b in trial) > budget:
            continue
        chosen = trial
    return chosen


class Doc:
    def __init__(self, r, e, en, seg, props, count):
        self.r, self.e, self.en, self.seg = r, e, en, seg
        self.props, self.count = props, count
        self._w: dict = {}

    def wid(self, mode: str, pad: int):
        def f(span):
            key = (span, mode, pad)
            if key not in self._w:
                if mode == "none" and not pad:
                    self._w[key] = span
                else:
                    self._w[key] = widen(
                        span,
                        mode,
                        pad,
                        self.e,
                        self.seg,
                        self.r["doc"],
                        self.r["pairs"],
                    )
            return self._w[key]

        return f


def load_docs(args, meta, data: Path, logits_path: Path) -> list[Doc]:
    from safetensors.torch import load_file

    raw = data.read_bytes()
    cache = logits_path.with_suffix(f".props{TOP_M}.pkl")
    rows = [json.loads(x) for x in raw.decode().splitlines() if x]
    tok = m.load_tokenizer(m.download_base(get_base(args.base)))
    enc = [mm.encode(tok, r, meta["level"], 96) for r in rows]
    encn = [mm.encode(tok, r, "needle", 96) for r in rows]
    segs = [mm.segments(e, r["pairs"]) for r, e in zip(rows, enc, strict=True)]
    with logits_path.open("rb") as fh:
        head = json.dumps([meta["k"], meta["max_span"], meta["level"]]).encode()
        key = hashlib.sha256(raw + fh.read(1 << 16) + head).hexdigest()
    if cache.exists():
        saved = pickle.loads(cache.read_bytes())
        if saved["key"] == key:
            return [
                Doc(r, e, en, s, *pc)
                for r, e, en, s, pc in zip(
                    rows, enc, encn, segs, saved["props"], strict=True
                )
            ]
    logits = load_file(str(logits_path))
    props = []
    t0 = time.time()
    for i, e in enumerate(enc):
        props.append(
            slot_proposals(
                logits[str(i)], e, meta["k"], meta["max_span"], segs[i], TOP_M
            )
        )
        if (i + 1) % 100 == 0:
            log(f"proposals {i + 1}/{len(enc)} ({time.time() - t0:.0f}s)")
    cache.write_bytes(pickle.dumps({"key": key, "props": props}))
    return [
        Doc(r, e, en, s, *pc)
        for r, e, en, s, pc in zip(rows, enc, encn, segs, props, strict=True)
    ]


def pool(members: list[list[Doc]]) -> list[Doc]:
    """Ensemble several checkpoints' proposals on the same documents.

    Proposals are pooled (slot ids kept apart) and ranked by their own margins;
    the count is the argmax of the mean count distribution.
    """
    import math

    out = []
    for docs in zip(*members, strict=True):
        props = [
            (mg, i, j, 1000 * n + slot, rank)
            for n, d in enumerate(docs)
            for mg, i, j, slot, rank in d.props
        ]
        count = None
        if all(d.count for d in docs):
            probs = []
            for d in docs:
                z = max(d.count)
                ex = [math.exp(c - z) for c in d.count]
                probs.append([x / sum(ex) for x in ex])
            count = [sum(col) / len(col) for col in zip(*probs, strict=True)]
        d0 = docs[0]
        out.append(Doc(d0.r, d0.e, d0.en, d0.seg, props, count))
    return out


def run_rule(docs: list[Doc], rule: dict):
    out = []
    w = (rule.get("widen", "none"), rule.get("pad", 0))
    for d in docs:
        pred = select(d.props, d.count, rule, d.wid(*w))
        mets = mm.example_metrics(pred, d.e.gold)
        nm = mm.example_metrics(pred, d.en.gold)
        out.append(
            {
                "seed_key": d.r["seed_key"],
                "case_id": d.r["case_id"],
                "variant": d.r["variant"],
                "kind": d.r["kind"],
                "family": d.r["family"],
                "pred": [list(x) for x in pred],
                **mets,
                **{
                    f"needle_{k}": v
                    for k, v in nm.items()
                    if k in ("gold_contained", "all_contained", "f1")
                },
            }
        )
    return out


def headline(rows) -> dict:
    pos = [r for r in rows if r["n_gold"]]
    nul = [r for r in rows if not r["n_gold"]]
    return {
        "contained": sum(r["needle_gold_contained"] for r in pos) / len(pos),
        "all_contained": sum(r["needle_all_contained"] for r in pos) / len(pos),
        "null_correct": sum(r["null_correct"] for r in nul) / len(nul) if nul else None,
        "tokens": sum(r["tokens"] for r in pos) / len(pos),
        "tokens_all": sum(r["tokens"] for r in rows) / len(rows),
    }


def quick_headline(docs: list[Doc], rule: dict) -> dict:
    """`headline(run_rule(...))` without the full metric rows (for sweeps)."""
    w = (rule.get("widen", "none"), rule.get("pad", 0))
    cont, allc, toks, ntoks, nulls, npos, nnull = 0.0, 0, 0, 0, 0, 0, 0
    for d in docs:
        pred = select(d.props, d.count, rule, d.wid(*w))  # merged, disjoint
        t = sum(b - a + 1 for a, b in pred)
        ntoks += t
        if not d.e.gold:
            nnull += 1
            nulls += not pred
            continue
        npos += 1
        toks += t
        hit = [any(a <= ga and gb <= b for a, b in pred) for ga, gb in d.en.gold]
        cont += sum(hit) / len(hit)
        allc += all(hit)
    return {
        "contained": cont / npos,
        "all_contained": allc / npos,
        "null_correct": nulls / nnull if nnull else None,
        "tokens": toks / npos,
        "tokens_all": ntoks / len(docs),
    }


def grid():
    for gate, top_m, (wmode, pad), extra, tau, budget in itertools.product(
        (("count", None), ("both", 0.0), ("both", 2.0), ("both", 4.0)),
        (1, 2, 3, 4, 6),
        (("none", 0), ("clause", 0), ("none", 8)),
        (0, 1, 2, 4, 8, 72),
        (None, 2.0, 0.0, -2.0, -4.0, -6.0, -8.0, -12.0),
        (None, 100, 150, 200),
    ):
        yield {
            "gate": gate[0],
            "gate_tau": gate[1],
            "top_m": top_m,
            "widen": wmode,
            "pad": pad,
            "extra": extra,
            "tau": tau,
            "budget": budget,
        }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("mode", choices=["sweep", "apply", "curve"])
    ap.add_argument(
        "--model",
        type=Path,
        action="append",
        required=True,
        help="run dir with head_meta.json; repeat once per '+' logits file "
        "when an ensemble mixes heads",
    )
    ap.add_argument(
        "--set",
        action="append",
        required=True,
        help="DATA.jsonl:LOGITS.safetensors[+LOGITS2...] (several logits files "
        "pool their checkpoints' proposals); sweep needs the rule to hold on each",
    )
    ap.add_argument("--base", default="qwen3.5-0.8b")
    ap.add_argument("--rule", help="apply: JSON rule; curve: base rule")
    ap.add_argument("--vary", default="tau", help="curve: the parameter to vary")
    ap.add_argument("--values", default="4,2,0,-2,-4,-6,-8,-12,-16")
    ap.add_argument("--max-tokens", type=float, default=150.0)
    ap.add_argument("--min-null", type=float, default=0.95)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)

    metas = [json.loads((p / "head_meta.json").read_text()) for p in args.model]
    meta = metas[0]
    if len({x["level"] for x in metas}) > 1:
        raise SystemExit("ensemble members must share a gold level")
    sets = [tuple(spec.split(":")) for spec in args.set]
    all_docs = [
        pool(
            [
                load_docs(args, metas[n if len(metas) > 1 else 0], Path(d), Path(lg))
                for n, lg in enumerate(lgs.split("+"))
            ]
        )
        for d, lgs in sets
    ]
    if args.mode == "sweep":
        results = []
        for rule in grid():
            per = [quick_headline(docs, rule) for docs in all_docs]
            results.append(
                {
                    "rule": rule,
                    "contained": min(h["contained"] for h in per),
                    "tokens": max(h["tokens"] for h in per),
                    "null_correct": min(h["null_correct"] or 1.0 for h in per),
                    "sets": per,
                }
            )
        ok = [
            x
            for x in results
            if x["tokens"] <= args.max_tokens and x["null_correct"] >= args.min_null
        ]
        if not ok:  # no rule meets both: keep the token cap, best null first
            log("no rule meets --min-null on every set; relaxing it")
            top = max(
                x["null_correct"] for x in results if x["tokens"] <= args.max_tokens
            )
            ok = [
                x
                for x in results
                if x["tokens"] <= args.max_tokens and x["null_correct"] >= top - 0.005
            ]
        # Best worst-set containment under the constraint; ties to fewer tokens.
        best = max(ok, key=lambda x: (round(x["contained"], 4), -x["tokens"]))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps({"best": best, "all": results}, indent=1) + "\n")
        print(json.dumps(best))
        return 0
    if args.mode == "curve":
        base = json.loads(args.rule or '{"top_m": 4}')
        curve = []
        for v in [float(x) for x in args.values.split(",")]:
            rule = {**base, args.vary: v}
            curve.append(
                {args.vary: v, "sets": [quick_headline(d, rule) for d in all_docs]}
            )
            log(
                f"{args.vary} {v:+g}: "
                + " | ".join(
                    f"{h['contained']:.3f} @ {h['tokens']:.0f}"
                    for h in curve[-1]["sets"]
                )
            )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps({"base": base, "sets": args.set, "curve": curve}, indent=1)
            + "\n"
        )
        return 0
    rule = json.loads(args.rule)
    (data, _), docs = sets[0], all_docs[0]
    rows = run_rule(docs, rule)
    raw = Path(data).read_bytes()
    pos = [x for x in rows if x["n_gold"]]
    summary = {
        "mode": "recall",
        "model": [str(p) for p in args.model],
        "rule": rule,
        "head": meta,
        "data_sha256": hashlib.sha256(raw).hexdigest(),
        "preds_sha256": hashlib.sha256(
            json.dumps([x["pred"] for x in rows]).encode()
        ).hexdigest(),
        "headline": headline(rows),
        "overall": mm.summarize(rows),
        "needle": mm.boot(
            pos, ("needle_gold_contained", "needle_all_contained", "needle_f1")
        ),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(summary, indent=2) + "\n")
    args.out.with_suffix(".preds.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in rows)
    )
    h = summary["headline"]
    log(
        f"contained={h['contained']:.3f} all={h['all_contained']:.3f} "
        f"null={h['null_correct']} tokens={h['tokens']:.1f}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
