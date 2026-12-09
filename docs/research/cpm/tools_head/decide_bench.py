"""Tool selection with hosted decision models (Jev, Mercury Decide) and with
Mercury 3 reading the whole catalog, scored like tools_eval.py so the numbers
compare with the tools head.

Each case is two decision requests:
1. Screen: the seed's catalog (memory tools excluded) is split into chunks of
   at most --chunk tools; each chunk is one `choice` question (label = tool
   name, criteria = its signature) in a single request (<= 32 questions).
2. Final: one `choice` question over the --keep best tools of every chunk.
The shortlist is the memory tools plus the top (k - 4) tools by final
probability, then by screen probability, sorted by name like cm_run.py.
Latency is the wall time of both requests; cost is what the API reports.

mercury3 (Vercel AI Gateway, inception/mercury-3; Mercury Decide is not on the
gateway) instead gets every tool's signature in one system message (73-104k
tokens, so the prefix is cached per seed) and returns its --k - 4 best
non-memory tools as JSON, best first.

    python3 -I decide_bench.py --provider jev --data data --out eval/jev.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tools_data import cm  # noqa: E402
from tools_eval import TOPS, group_of  # noqa: E402

PROVIDERS = {
    "jev": (
        "https://openrouter.ai/api/alpha/decisions",
        "typesafe/jev-1.13",
        "OPENROUTER_API_KEY",
    ),
    "mercury": (
        "https://api.inceptionlabs.ai/v1/decisions",
        "mercury-decide",
        "INCEPTION_API_KEY",
    ),
    "mercury3": (
        "https://ai-gateway.vercel.sh/v1/chat/completions",
        "inception/mercury-3",
        "AI_GATEWAY_API_KEY",
    ),
}
PICK = (
    "You choose tools for an assistant. Below is every tool the user has "
    "connected, one per line. Given the user's request, list the {n} tools the "
    "assistant is most likely to need, best first. Use exact tool names from "
    "the list. Do not list memory tools.\n\nTools:\n{tools}"
)
# Strict json_schema output made Mercury 3 sometimes answer with an error
# object instead of a list; a plain instruction parses reliably.
ANSWER = '\n\nAnswer with JSON only: {"tools": [tool names, best first]}'

SCREEN = (
    "Which of these tools should an assistant call to carry out the user's "
    "request? Pick the most useful one."
)
FINAL = (
    "Which tool should an assistant call first to carry out the user's request? "
    "Pick the single most useful tool."
)


def criterion(t: dict) -> str:
    return cm.signature(t)[:300]


def post(provider: str, payload: dict) -> tuple[dict, float]:
    url, model, env = PROVIDERS[provider]
    body = json.dumps({"model": model, **payload}).encode()
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + os.environ[env],
        },
    )
    t0 = time.time()
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r), time.time() - t0
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < 4:
                time.sleep(2 * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {e.code}: {e.read()[:300]!r}") from None
        except (urllib.error.URLError, OSError, TimeoutError):
            if attempt < 4:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    raise RuntimeError("unreachable")


def decide(provider: str, state: dict, questions: dict) -> tuple[dict, dict, float]:
    out, wall = post(provider, {"state": state, "questions": questions})
    return out.get("answers", {}), out.get("usage", {}), wall


def run_case_chat(provider: str, row: dict, catalog: list[dict], args) -> dict:
    tools = [t for t in catalog if t["name"] not in cm.MEMORY_TOOLS]
    by = {t["name"]: t for t in tools}
    n = args.k - 4
    system = PICK.format(n=n, tools="\n".join(cm.signature(t) for t in tools))
    out, wall = post(
        provider,
        {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": row["query"] + ANSWER},
            ],
            "temperature": 0.5,
            "max_tokens": 512,
            "reasoning": {"effort": "none"},
        },
    )
    try:
        text = out["choices"][0]["message"]["content"] or "{}"
        names = json.loads(text[text.index("{") : text.rindex("}") + 1])["tools"]
    except (KeyError, IndexError, TypeError, ValueError):
        names = []
    picked = [x.removeprefix("mcp.").split("(")[0] for x in names if isinstance(x, str)]
    picked = [x for x in dict.fromkeys(picked) if x in by]
    u = out.get("usage") or {}
    return {
        "ranked": picked[: max(TOPS)],
        "wall": wall,
        "cost": float(u.get("cost") or 0),
        "input_tokens": int(u.get("prompt_tokens") or 0),
        "invalid": len(names) - len(picked),
    }


def run_case(provider: str, row: dict, catalog: list[dict], args) -> dict:
    tools = [t for t in catalog if t["name"] not in cm.MEMORY_TOOLS]
    chunks = [tools[i : i + args.chunk] for i in range(0, len(tools), args.chunk)]
    state = {"user_request": row["query"]}
    qs = {
        f"chunk{i}": {
            "type": "choice",
            "instructions": SCREEN,
            "criteria": {t["name"]: criterion(t) for t in ch},
        }
        for i, ch in enumerate(chunks)
    }
    a1, u1, w1 = decide(provider, state, qs)
    screen: dict[str, float] = {}
    for ans in a1.values():
        for name, p in (ans.get("probabilities") or {}).items():
            screen[name] = max(screen.get(name, 0.0), float(p))
    finalists: list[str] = []
    for i in range(len(chunks)):
        probs = (a1.get(f"chunk{i}") or {}).get("probabilities") or {}
        finalists += [
            n for n, _ in sorted(probs.items(), key=lambda kv: -kv[1])[: args.keep]
        ]
    by = {t["name"]: t for t in tools}
    finalists = [n for n in dict.fromkeys(finalists) if n in by]
    a2, u2, w2 = decide(
        provider,
        state,
        {
            "final": {
                "type": "choice",
                "instructions": FINAL,
                "criteria": {n: criterion(by[n]) for n in finalists},
            }
        },
    )
    final = (a2.get("final") or {}).get("probabilities") or {}
    ranked = sorted(by, key=lambda n: (-final.get(n, -1.0), -screen.get(n, 0.0), n))
    cost = float(u1.get("cost") or 0) + float(u2.get("cost") or 0)
    toks = int(u1.get("input_tokens") or 0) + int(u2.get("input_tokens") or 0)
    return {
        "ranked": ranked[: max(TOPS)],
        "wall": w1 + w2,
        "cost": cost,
        "input_tokens": toks,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=sorted(PROVIDERS), required=True)
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--k", type=int, default=16)
    ap.add_argument("--chunk", type=int, default=255)
    ap.add_argument("--keep", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    rows = [
        json.loads(x) for x in (args.data / "eval.jsonl").read_text().splitlines() if x
    ]
    if args.limit:
        rows = rows[: args.limit]
    cats = {
        s: json.loads((args.data / f"catalog-{s}.json").read_text())
        for s in {r["seed"] for r in rows}
    }
    cache = args.out.with_suffix(".cases.jsonl")
    done: dict[str, dict] = {}
    if cache.exists():
        for line in cache.read_text().splitlines():
            c = json.loads(line)
            done[c["key"]] = c
    lock = threading.Lock()

    def one(r: dict) -> dict:
        key = f"{r['seed']}:{r['case_id']}"
        if key in done:
            return done[key]
        fn = run_case_chat if args.provider == "mercury3" else run_case
        out = fn(args.provider, r, cats[r["seed"]], args)
        out["key"] = key
        with lock, cache.open("a") as f:
            f.write(json.dumps(out) + "\n")
        return out

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(args.workers) as ex:
        res = list(ex.map(one, rows))
    groups: dict[str, list[dict]] = {}
    walls, costs, toks = [], [], []
    for r, out in zip(rows, res, strict=True):
        walls.append(out["wall"])
        costs.append(out["cost"])
        toks.append(out["input_tokens"])
        names = {t["name"] for t in cats[r["seed"]]}
        mem = [n for n in cm.MEMORY_TOOLS if n in names]
        short = mem + out["ranked"][: args.k - len(mem)]
        if not r["gold"]:
            continue
        need = [g for g in r["gold"] if g not in cm.MEMORY_TOOLS]
        rec = {f"gold_in@{args.k}": all(g in short for g in r["gold"])}
        for n in TOPS:
            rec[f"recall@{n}"] = all(g in out["ranked"][:n] for g in need)
        groups.setdefault(group_of(r["gold_tags"]), []).append(rec)
        groups.setdefault("all", []).append(rec)
    walls.sort()
    table = {
        g: {"n": len(v), **{k: round(sum(x[k] for x in v) / len(v), 3) for k in v[0]}}
        for g, v in sorted(groups.items())
    }
    out = {
        "provider": args.provider,
        "model": PROVIDERS[args.provider][1],
        "cases": len(rows),
        "latency_s": {
            "p50": round(walls[len(walls) // 2], 3),
            "p95": round(walls[int(len(walls) * 0.95) - 1], 3),
        },
        "cost_usd": {
            "total": round(sum(costs), 4),
            "per_1k_requests": round(1000 * sum(costs) / len(rows), 3),
        },
        "input_tokens_per_request": round(sum(toks) / len(rows)),
        "groups": table,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
