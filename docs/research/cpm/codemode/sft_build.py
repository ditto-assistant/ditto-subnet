"""Turn passing teacher episodes into per-turn SFT examples for the executor.

Each assistant turn of a passing episode (score >= --min-score) becomes one
example: the prompt is the chat template up to that turn (with the generation
prompt the executor sees at inference), the completion is the turn as the
template renders it. Training puts loss on the completion only.

    mlxenv/bin/python -I sft_build.py runs/teacher-gptoss.jsonl --out sft/train.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from transformers import AutoTokenizer


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--tokenizer", default="Qwen/Qwen3.5-2B")
    ap.add_argument("--min-score", type=float, default=0.99)
    ap.add_argument("--max-tokens", type=int, default=12000)
    ap.add_argument("--val-frac", type=float, default=0.05)
    ap.add_argument(
        "--exclude-families",
        default="",
        help="comma-separated category prefixes to leave out (holdout test)",
    )
    args = ap.parse_args()
    tok = AutoTokenizer.from_pretrained(args.tokenizer)
    examples, kept, seen, skipped_long, mismatch = [], 0, 0, 0, 0
    for path in args.runs:
        for line in path.read_text().splitlines():
            r = json.loads(line)
            seen += 1
            if r.get("score", 0) < args.min_score or "messages" not in r:
                continue
            if r["category"].split("_")[0] in {
                f for f in args.exclude_families.split(",") if f
            }:
                continue
            kept += 1
            tools = [
                t for t in r["tools_offered"] if t["function"]["name"] == "run_code"
            ]
            msgs = []
            for m in r["messages"]:
                m = {
                    k: v for k, v in m.items() if k in ("role", "content", "tool_calls")
                }
                if m.get("tool_calls"):
                    m["tool_calls"] = [
                        {
                            "type": "function",
                            "function": {
                                "name": c["function"]["name"],
                                "arguments": c["function"]["arguments"],
                            },
                        }
                        for c in m["tool_calls"]
                    ]
                msgs.append(m)
            for i, m in enumerate(msgs):
                if m["role"] != "assistant":
                    continue
                prompt = tok.apply_chat_template(
                    msgs[:i],
                    tools=tools,
                    tokenize=False,
                    add_generation_prompt=True,
                    enable_thinking=False,
                )
                full = tok.apply_chat_template(
                    msgs[: i + 1], tools=tools, tokenize=False
                )
                if not full.startswith(prompt):
                    mismatch += 1
                    continue
                completion = full[len(prompt) :].rstrip("\n")
                n = len(tok.encode(full))
                if n > args.max_tokens:
                    skipped_long += 1
                    continue
                examples.append(
                    {
                        "prompt": prompt,
                        "completion": completion,
                        "seed": r["seed"],
                        "case_id": r["case_id"],
                        "category": r["category"],
                        "tokens": n,
                    }
                )
    # Split by episode, never by turn.
    eps = sorted({(e["seed"], e["case_id"]) for e in examples})
    random.Random(7).shuffle(eps)
    val = set(eps[: max(1, int(len(eps) * args.val_frac))])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with (
        args.out.open("w") as f,
        args.out.with_name(args.out.stem + "-val.jsonl").open("w") as g,
    ):
        for e in examples:
            (g if (e["seed"], e["case_id"]) in val else f).write(
                json.dumps(e, ensure_ascii=False) + "\n"
            )
    print(
        json.dumps(
            {
                "episodes_seen": seen,
                "episodes_kept": kept,
                "examples": len(examples),
                "val_episodes": len(val),
                "skipped_long": skipped_long,
                "template_mismatch": mismatch,
                "mean_tokens": round(
                    sum(e["tokens"] for e in examples) / max(1, len(examples))
                ),
            }
        )
    )


if __name__ == "__main__":
    main()
