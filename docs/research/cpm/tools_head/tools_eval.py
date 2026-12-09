"""Score a tool selector on the held-out v18 tool cases.

--model is a tools_train.py adapter dir, `base` (the untrained encoder) or
`idf` (cm_run.py's keyword Shortlist, the executor's current baseline).
Each case's shortlist is built the way cm_run.py builds one: the 4 memory
tools, then the selector's top k-4 other tools. `gold_in@k` is the share of
cases (with a gold tool) whose every gold tool is in that shortlist; recall@N
is the same over the selector's raw top N. Results are split by the gold
tools' tags from tools_data.py. --shortlist-out writes
{seed: {case_id: [tool names]}} for cm_run.py --shortlist-file.

    uv run --project services/cpm-scorer python \\
        docs/research/cpm/tools_head/tools_eval.py \\
        --data data --model runs/t08/final --device cuda --out eval/t08.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import tools_model as tm  # noqa: E402
from tools_data import cm  # noqa: E402

TOPS = (8, 16, 32, 64)


def group_of(tags: list[str]) -> str:
    s = set(tags)
    for g in ("heldout", "novel", "catalog_only", "seen"):
        if g in s:
            return g
    return "core"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--base", default="qwen3.5-0.8b")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--bf16", action="store_true")
    ap.add_argument("--k", type=int, default=16)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--shortlist-out", type=Path)
    args = ap.parse_args()
    rows = [
        json.loads(x) for x in (args.data / "eval.jsonl").read_text().splitlines() if x
    ]
    seeds = sorted({r["seed"] for r in rows})
    cats = {s: json.loads((args.data / f"catalog-{s}.json").read_text()) for s in seeds}
    t0 = time.time()
    rank: dict[tuple[int, str], list[str]] = {}
    if args.model == "idf":
        for s in seeds:
            short = cm.Shortlist(cats[s])
            for r in (r for r in rows if r["seed"] == s):
                # Shortlist.pick's own scoring, kept in rank order (pick sorts
                # its output alphabetically); zero-score tools never qualify.
                q = set(cm.words(r["query"]))
                scored = sorted(
                    (
                        (-sum(short.idf.get(w, 0) for w in q & d), i)
                        for i, d in enumerate(short.docs)
                    )
                )
                rank[(s, r["case_id"])] = [
                    cats[s][i]["name"]
                    for sc, i in scored
                    if sc < 0 and cats[s][i]["name"] not in cm.MEMORY_TOOLS
                ][: max(TOPS)]
    else:
        import torch
        from cpm_scorer import model as m
        from cpm_scorer.bases import get_base

        base_dir = m.download_base(get_base(args.base))
        tok = m.load_tokenizer(base_dir)
        net = m.load_base_model(base_dir)
        if args.model != "base":
            from peft import PeftModel

            net = PeftModel.from_pretrained(net, args.model).get_base_model()
        net.to(device=args.device, dtype=torch.float32).eval()
        decoder = net.model
        with torch.no_grad():
            for s in seeds:
                tools = [t for t in cats[s] if t["name"] not in cm.MEMORY_TOOLS]
                texts = [tm.tool_text(cm.signature(t)) for t in tools]
                tv = torch.cat(
                    [
                        tm.embed(
                            decoder,
                            tok,
                            texts[i : i + 128],
                            tm.MAX_TOOL_TOKENS,
                            args.device,
                            args.bf16,
                        )
                        for i in range(0, len(texts), 128)
                    ]
                )
                case_rows = [r for r in rows if r["seed"] == s]
                qv = tm.embed(
                    decoder,
                    tok,
                    [tm.query_text(r["query"]) for r in case_rows],
                    tm.MAX_QUERY_TOKENS,
                    args.device,
                    args.bf16,
                )
                top = (qv @ tv.T).topk(max(TOPS), dim=1).indices.tolist()
                for r, idx in zip(case_rows, top, strict=True):
                    rank[(s, r["case_id"])] = [tools[i]["name"] for i in idx]
    shortlists: dict[str, dict[str, list[str]]] = defaultdict(dict)
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        names = {t["name"] for t in cats[r["seed"]]}
        mem = [n for n in cm.MEMORY_TOOLS if n in names]
        ranked = rank[(r["seed"], r["case_id"])]
        short = mem + sorted(ranked[: args.k - len(mem)])
        shortlists[str(r["seed"])][r["case_id"]] = short
        if not r["gold"]:
            continue
        need = [g for g in r["gold"] if g not in cm.MEMORY_TOOLS]
        res = {f"gold_in@{args.k}": all(g in short for g in r["gold"])}
        for n in TOPS:
            res[f"recall@{n}"] = all(g in ranked[:n] for g in need)
        groups[group_of(r["gold_tags"])].append(res)
        groups["all"].append(res)
    table = {
        g: {"n": len(v), **{k: round(sum(x[k] for x in v) / len(v), 3) for k in v[0]}}
        for g, v in sorted(groups.items())
    }
    out = {
        "model": args.model,
        "k": args.k,
        "seconds": round(time.time() - t0, 1),
        "groups": table,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2) + "\n")
    if args.shortlist_out:
        args.shortlist_out.write_text(json.dumps(shortlists) + "\n")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
