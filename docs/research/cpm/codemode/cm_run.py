# ruff: noqa: E501 -- the executor prompt must stay byte-identical to training
"""Drive a local model as a Fast-tools-shaped Code Mode executor over cmsim.

Each DittoBench tool case becomes one episode: the executor gets the user's
message and a shortlist of tool signatures, writes run_code scripts (native
tool calls), sees the results, and answers in plain text. At most --rounds
script rounds; after that the executor must answer from the evidence (the
Fast tools final step). An optional advisor model may be consulted once.

Inference is a local Ollama server; nothing leaves the machine.

    python3 -I cm_run.py --model qwen3.5:2b --seeds 42,7 --out runs/q2b.jsonl
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SIM = "http://127.0.0.1:8765"
OLLAMA = "http://127.0.0.1:11434"
MEMORY_TOOLS = [
    "search_memories",
    "fetch_memories",
    "search_subjects",
    "search_memories_in_subjects",
]
RESULT_CHARS = 4000

SYSTEM = """You are Ditto's fast tool executor. You act for the user by writing short JavaScript programs with the run_code tool.

run_code calling convention: bindings live on global `mcp` (alias `tools`): `mcp.<tool>(args)` with one object argument, or `mcp.call("<name>", args)`. Calls return their result directly (already parsed). Batch independent calls with `await Promise.all([...])`. Other JS is sync. Unknown tools throw; a failed tool returns an object with an `error` field (check it). End the program with `return <value>`; that value (and any console.log lines) comes back to you.

How to work:
- Use only the tools listed below. Pass every required argument with exact values taken from the user's message, from memory, or from earlier results. Never invent IDs, emails or numbers.
- The user's personal facts (people, emails, projects, earlier notes) live in memory: search_memories returns pair_ids with short summaries; fetch_memories expands pair_ids into the full text. Newer memories supersede older ones.
- Do what the user asked: when they ask you to send, create, update or delete something, call that tool. When they only ask a question, do not take actions they did not ask for. If no tool is needed, just answer.
- When you have what you need, stop calling run_code and reply to the user in plain text. Quote exact values (numbers, names, IDs) from the results.

Tools you can call:
{tools}"""

ADVISOR_SYSTEM = """You advise a fast tool executor working for a user. You see the user's request, the tool list, and the executor's work so far. In at most 6 short lines, say what the executor should do next: which tools to call with which exact arguments, or what the final answer should contain. Do not write the final reply yourself."""

RUN_CODE = {
    "type": "function",
    "function": {
        "name": "run_code",
        "description": "Run sandboxed JS to call tools and chain results. Use `return <value>` for the result.",
        "parameters": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "JavaScript source to execute.",
                }
            },
            "required": ["code"],
        },
    },
}
ASK_ADVISOR = {
    "type": "function",
    "function": {
        "name": "ask_advisor",
        "description": "Ask the stronger advisor model once for guidance when you are unsure what to do next.",
        "parameters": {
            "type": "object",
            "properties": {"question": {"type": "string"}},
            "required": ["question"],
        },
    },
}


def post(url: str, body: dict, timeout: float = 600) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def get(url: str) -> object:
    with urllib.request.urlopen(url, timeout=120) as r:
        return json.load(r)


WORD = re.compile(r"[a-z0-9]+")


def words(s: str) -> list[str]:
    return WORD.findall(s.lower())


def signature(t: dict) -> str:
    props = t.get("parameters", {}).get("properties", {}) or {}
    req = set(t.get("parameters", {}).get("required", []) or [])
    parts = []
    for k in sorted(props, key=lambda k: (k not in req, k)):
        typ = props[k].get("type", "any")
        if typ == "array":
            typ = f"{props[k].get('items', {}).get('type', 'any')}[]"
        enum = props[k].get("enum")
        if enum:
            typ = "|".join(json.dumps(e) for e in enum[:8])
        parts.append(f"{k}{'' if k in req else '?'}: {typ}")
    return f"mcp.{t['name']}({{{', '.join(parts)}}}) — {t.get('description', '')[:240]}"


class Shortlist:
    """IDF ranking over the catalog, like Ditto's search_tools index."""

    def __init__(self, catalog: list[dict]):
        self.catalog = catalog
        self.by_name = {t["name"]: t for t in catalog}
        self.docs = [
            set(words(t["name"].replace("_", " ") + " " + t.get("description", "")))
            for t in catalog
        ]
        df: dict[str, int] = {}
        for d in self.docs:
            for w in d:
                df[w] = df.get(w, 0) + 1
        n = len(catalog)
        self.idf = {w: math.log(n / c) for w, c in df.items()}

    def pick(
        self, prompt: str, expected: list[str], k: int, gold: bool = True
    ) -> list[dict]:
        q = set(words(prompt))
        scored = sorted(
            (
                (sum(self.idf.get(w, 0) for w in q & d), i)
                for i, d in enumerate(self.docs)
            ),
            key=lambda x: -x[0],
        )
        names = [n for n in MEMORY_TOOLS if n in self.by_name]
        for n in expected if gold else []:
            if n in self.by_name and n not in names:
                names.append(n)
        for s, i in scored:
            if len(names) >= k:
                break
            n = self.catalog[i]["name"]
            if s > 0 and n not in names:
                names.append(n)
        # Stable, uninformative order: gold tools must not sit in a telltale slot.
        mem = [n for n in names if n in MEMORY_TOOLS]
        rest = sorted(n for n in names if n not in MEMORY_TOOLS)
        return [self.by_name[n] for n in mem + rest]


FENCE = re.compile(r"```(?:js|javascript)?\s*\n(.*?)```", re.S)


def recover_code(content: str) -> str | None:
    """A script the model wrote outside a well-formed run_code call."""
    m = FENCE.search(content)
    if m and "mcp." in m.group(1):
        return m.group(1)
    if "<tool_call>" in content or "<function=" in content:
        body = re.sub(
            r"</?tool_call>|</function>|</parameter>|<parameter=[\w.-]+>", "", content
        )
        body = re.sub(r"<function=(run_code)?", "", body).strip()
        if "mcp." in body:
            return body
    return None


TOOL_CALL = re.compile(
    r"<tool_call>\s*<function=([\w.-]+)>(.*?)</function>\s*</tool_call>", re.S
)
PARAM = re.compile(r"<parameter=([\w.-]+)>\n?(.*?)\n?</parameter>", re.S)


class MLX:
    """In-process MLX generation for a (possibly LoRA-adapted) Qwen3.5 model."""

    def __init__(self, path: str, adapter: str | None):
        from mlx_lm import load

        self.model, self.tok = load(path, adapter_path=adapter)

    def chat(
        self, messages: list[dict], tools: list[dict] | None, num_predict: int
    ) -> dict:
        from mlx_lm import generate

        prompt = self.tok.apply_chat_template(
            messages,
            tools=tools,
            add_generation_prompt=True,
            tokenize=False,
            enable_thinking=False,
        )
        n_prompt = len(self.tok.encode(prompt))
        t0 = time.time()
        out = generate(
            self.model, self.tok, prompt, max_tokens=num_predict, verbose=False
        )
        wall = time.time() - t0
        calls = []
        for name, body in TOOL_CALL.findall(out):
            calls.append(
                {
                    "function": {
                        "name": name,
                        "arguments": dict(PARAM.findall(body)),
                    }
                }
            )
        content = TOOL_CALL.sub("", out).strip()
        return {
            "message": {"content": content, "tool_calls": calls},
            "prompt_eval_count": n_prompt,
            "eval_count": len(self.tok.encode(out)),
            "_wall": wall,
        }


MLX_BACKEND: MLX | None = None


def to_openai(messages: list[dict]) -> list[dict]:
    out, pending, n = [], [], 0
    for m in messages:
        if m["role"] == "assistant" and m.get("tool_calls"):
            calls = []
            for c in m["tool_calls"]:
                n += 1
                cid = f"call_{n}"
                pending.append(cid)
                calls.append(
                    {
                        "id": cid,
                        "type": "function",
                        "function": {
                            "name": c["function"]["name"],
                            "arguments": json.dumps(
                                c["function"].get("arguments") or {}
                            ),
                        },
                    }
                )
            out.append(
                {
                    "role": "assistant",
                    "content": m.get("content") or "",
                    "tool_calls": calls,
                }
            )
        elif m["role"] == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": pending.pop(0) if pending else "call_0",
                    "content": m["content"],
                }
            )
        else:
            out.append({"role": m["role"], "content": m.get("content") or ""})
    return out


def chat_openrouter(
    model: str,
    messages: list[dict],
    tools: list[dict] | None,
    think,
    num_predict: int,
    gateway: bool = False,
) -> dict:
    """OpenRouter, or Vercel AI Gateway when gateway is set (Mercury 3 lives
    only there; its temperature floor is 0.5 and "none" disables reasoning)."""
    import os

    body = {
        "model": model,
        "messages": to_openai(messages),
        "temperature": 0.5 if gateway else 0,
        "max_tokens": max(num_predict, 4096) if think else num_predict,
    }
    if gateway:
        body["reasoning"] = {"effort": think or "none"}
        url, key = (
            "https://ai-gateway.vercel.sh/v1/chat/completions",
            os.environ["AI_GATEWAY_API_KEY"],
        )
    else:
        body["provider"] = {"data_collection": "deny"}
        body["usage"] = {"include": True}
        body["reasoning"] = {"effort": think} if think else {"enabled": False}
        url, key = (
            "https://openrouter.ai/api/v1/chat/completions",
            os.environ["OPENROUTER_API_KEY"],
        )
    if tools:
        body["tools"] = tools
    req_headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key}
    t0 = time.time()
    for attempt in range(5):
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(body).encode(),
                headers=req_headers,
            )
            with urllib.request.urlopen(req, timeout=300) as r:
                data = json.load(r)
            if "choices" not in data:
                raise RuntimeError(str(data.get("error"))[:300])
            break
        except Exception:
            if attempt == 4:
                raise
            time.sleep(2**attempt * 3)
    msg = data["choices"][0]["message"]
    calls = []
    for c in msg.get("tool_calls") or []:
        a = c["function"].get("arguments") or "{}"
        try:
            a = json.loads(a)
        except json.JSONDecodeError:
            a = {"code": a}
        calls.append({"function": {"name": c["function"]["name"], "arguments": a}})
    u = data.get("usage") or {}
    return {
        "message": {"content": msg.get("content") or "", "tool_calls": calls},
        "prompt_eval_count": u.get("prompt_tokens", 0),
        "eval_count": u.get("completion_tokens", 0),
        "cost": u.get("cost", 0.0) or 0.0,
        "_wall": time.time() - t0,
    }


def chat_vllm(
    model: str, messages: list[dict], tools: list[dict] | None, num_predict: int
) -> dict:
    """A vLLM OpenAI-compatible server, called the way the backend calls the
    Fast Code Mode executor: temperature 0, thinking off, server-side tool
    parsing. Base URL from VLLM_BASE_URL (default http://127.0.0.1:8000)."""
    import os

    base = os.environ.get("VLLM_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
    body = {
        "model": model,
        "messages": to_openai(messages),
        "temperature": 0,
        "max_tokens": num_predict,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if tools:
        body["tools"] = tools
    t0 = time.time()
    for attempt in range(4):
        try:
            data = post(base + "/v1/chat/completions", body, timeout=300)
            break
        except Exception:
            if attempt == 3:
                raise
            time.sleep(2**attempt * 2)
            t0 = time.time()
    choice = data["choices"][0]
    msg = choice["message"]
    calls = []
    for c in msg.get("tool_calls") or []:
        a = c["function"].get("arguments") or "{}"
        try:
            a = json.loads(a)
        except json.JSONDecodeError:
            a = {"code": a}
        calls.append({"function": {"name": c["function"]["name"], "arguments": a}})
    u = data.get("usage") or {}
    return {
        "message": {"content": msg.get("content") or "", "tool_calls": calls},
        "prompt_eval_count": u.get("prompt_tokens", 0),
        "eval_count": u.get("completion_tokens", 0),
        "finish_reason": choice.get("finish_reason"),
        "_wall": time.time() - t0,
    }


DITTO_ROUTER = "https://router.heyditto.ai/v1"


def _ditto_router_key() -> str:
    """DITTO_API_KEY, else the heyditto CLI's saved key. Never printed."""
    import os

    k = os.environ.get("DITTO_API_KEY")
    if k:
        return k
    with open(os.path.expanduser("~/.config/heyditto/cli/config.json")) as f:
        return json.load(f)["apiKey"]


def chat_ditto_router(
    endpoint: str,
    messages: list[dict],
    tools: list[dict] | None,
    think,
    num_predict: int,
) -> dict:
    """Ditto Router, `dr:<endpoint slug>`. The slug selects the endpoint and
    its model. Use a memory-off endpoint (recall and record disabled, no
    system prompt or tools): a bare model id runs the default profile, which
    recalls the account's memories into the prompt and records the bench
    prompts. A reply that reports injected memories stops the run."""
    body = {
        "model": endpoint,
        "messages": to_openai(messages),
        "temperature": 0,
        "max_tokens": max(num_predict, 4096) if think else num_predict,
        "reasoning": {"effort": think} if think else {"enabled": False},
    }
    if tools:
        body["tools"] = tools
    hdr = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + _ditto_router_key(),
    }
    t0 = time.time()
    for attempt in range(5):
        try:
            req = urllib.request.Request(
                DITTO_ROUTER + "/chat/completions",
                data=json.dumps(body).encode(),
                headers=hdr,
            )
            with urllib.request.urlopen(req, timeout=300) as r:
                data = json.load(r)
                injected = r.headers.get("X-Ditto-Memory-Injected") or "0"
            if "choices" not in data:
                raise RuntimeError(str(data.get("error"))[:300])
            break
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403, 404, 413) or attempt == 4:
                raise RuntimeError(
                    f"Ditto Router HTTP {e.code}: {e.read()[:300]!r}"
                ) from e
            time.sleep(2**attempt * 3)
        except Exception:
            if attempt == 4:
                raise
            time.sleep(2**attempt * 3)
    if injected.strip() not in ("", "0"):
        raise SystemExit(
            f"Ditto Router endpoint {endpoint!r} injected {injected} memories; use a memory-off endpoint"
        )
    choice = data["choices"][0]
    msg = choice["message"]
    calls = []
    for c in msg.get("tool_calls") or []:
        a = c["function"].get("arguments") or "{}"
        try:
            a = json.loads(a)
        except json.JSONDecodeError:
            a = {"code": a}
        calls.append({"function": {"name": c["function"]["name"], "arguments": a}})
    u = data.get("usage") or {}
    return {
        "message": {"content": msg.get("content") or "", "tool_calls": calls},
        "prompt_eval_count": u.get("prompt_tokens", 0),
        "eval_count": u.get("completion_tokens", 0),
        "cost": u.get("cost", 0.0) or 0.0,
        "finish_reason": choice.get("finish_reason"),
        "_wall": time.time() - t0,
    }


def chat(
    model: str, messages: list[dict], tools: list[dict] | None, think, num_predict: int
) -> dict:
    if MLX_BACKEND is not None and model == "mlx":
        return MLX_BACKEND.chat(messages, tools, num_predict)
    if model.startswith("vllm:"):
        return chat_vllm(model[5:], messages, tools, num_predict)
    if model.startswith("dr:"):
        return chat_ditto_router(model[3:], messages, tools, think, num_predict)
    if model.startswith("or:"):
        return chat_openrouter(model[3:], messages, tools, think, num_predict)
    if model.startswith("vg:"):
        return chat_openrouter(model[3:], messages, tools, think, num_predict, True)
    body = {
        "model": model,
        "messages": messages,
        "stream": False,
        "think": think,
        "keep_alive": "30m",
        "options": {
            "temperature": 0,
            "num_predict": num_predict,
            "num_ctx": 16384,
            "seed": 7,
        },
    }
    if tools:
        body["tools"] = tools
    t0 = time.time()
    r = post(OLLAMA + "/api/chat", body)
    r["_wall"] = time.time() - t0
    return r


THINK = "auto"


def think_for(model: str):
    if THINK != "auto":
        return False if THINK == "off" else THINK
    return "low" if "gpt-oss" in model else False


def episode(args, seed: int, case: dict, short: Shortlist) -> dict:
    listed = (args.shortlists or {}).get(str(seed), {}).get(case["id"])
    shortlist_source = (
        "file"
        if listed is not None
        else "idf"
        if args.shortlists is not None or args.no_gold
        else "idf+gold"
    )
    if listed is not None:
        # a learned selector's shortlist (tools_head/tools_eval.py), gold-free
        tools = [short.by_name[n] for n in listed]
    elif args.shortlists is not None:
        # a case the file does not list (a v19 -memory case): IDF, gold-free
        tools = short.pick(case["prompt"], [], args.k, gold=False)
    else:
        tools = short.pick(
            case["prompt"], case["expected"], args.k, gold=not args.no_gold
        )
    system = SYSTEM.replace("{tools}", "\n".join(signature(t) for t in tools))
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": case["prompt"]},
    ]
    ep = post(SIM + "/begin", {"seed": seed, "case_id": case["id"]})["episode"]
    rec = {
        "seed": seed,
        "case_id": case["id"],
        "category": case["category"],
        "kind": case.get("kind") or "tool",
        "bench": args.bench,
        "shortlist": shortlist_source,
        "model": args.model
        if args.model != "mlx"
        else f"mlx:{args.mlx_path}+{args.adapter or 'base'}",
        "advisor": args.advisor or None,
        "no_gold": args.no_gold,
        "gold_in_shortlist": all(
            n in {t["name"] for t in tools} for n in case["expected"]
        ),
        "scripts": [],
        "calls_model": 0,
        "advisor_calls": 0,
        "prompt_tokens": 0,
        "output_tokens": 0,
        "model_wall": 0.0,
        "advisor_wall": 0.0,
        "format_fallback": 0,
        "final": "",
        "forced_final": False,
    }
    offered = [RUN_CODE] + ([ASK_ADVISOR] if args.advisor else [])
    t_start = time.time()
    final = None
    for rnd in range(args.rounds + 1):
        last = rnd == args.rounds
        r = chat(
            args.model,
            messages,
            None if last else offered,
            think_for(args.model),
            args.num_predict,
        )
        rec["calls_model"] += 1
        rec["prompt_tokens"] += r.get("prompt_eval_count", 0)
        rec["output_tokens"] += r.get("eval_count", 0)
        rec["model_wall"] += r["_wall"]
        rec["cost_usd"] = rec.get("cost_usd", 0.0) + r.get("cost", 0.0)
        if r.get("finish_reason") == "length":
            rec["length_stops"] = rec.get("length_stops", 0) + 1
        msg = r.get("message", {})
        calls = msg.get("tool_calls") or []
        content = msg.get("content") or ""
        if last:
            final = content
            break
        if not calls:
            code = recover_code(content)
            if code:
                rec["format_fallback"] += 1
                calls = [
                    {"function": {"name": "run_code", "arguments": {"code": code}}}
                ]
                msg = {"role": "assistant", "content": "", "tool_calls": calls}
            else:
                final = content
                break
        calls = calls[:2]
        messages.append(
            {
                "role": "assistant",
                "content": msg.get("content") or "",
                "tool_calls": calls,
            }
        )
        for c in calls:
            fn = c.get("function", {})
            fargs = fn.get("arguments") or {}
            if isinstance(fargs, str):
                try:
                    fargs = json.loads(fargs)
                except json.JSONDecodeError:
                    fargs = {"code": fargs}
            if (
                fn.get("name") == "ask_advisor"
                and args.advisor
                and rec["advisor_calls"] < 1
            ):
                rec["advisor_calls"] += 1
                transcript = json.dumps(messages[1:], ensure_ascii=False)[-12000:]
                a = chat(
                    args.advisor,
                    [
                        {"role": "system", "content": ADVISOR_SYSTEM},
                        {
                            "role": "user",
                            "content": f"Tools:\n{chr(10).join(signature(t) for t in tools)}\n\nWork so far (JSON):\n{transcript}",
                        },
                    ],
                    None,
                    think_for(args.advisor),
                    512,
                )
                rec["advisor_wall"] += a["_wall"]
                rec["cost_usd"] = rec.get("cost_usd", 0.0) + a.get("cost", 0.0)
                rec["advisor_tokens"] = rec.get("advisor_tokens", 0) + a.get(
                    "eval_count", 0
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_name": "ask_advisor",
                        "content": a.get("message", {}).get("content", ""),
                    }
                )
                continue
            if fn.get("name") != "run_code":
                messages.append(
                    {
                        "role": "tool",
                        "tool_name": fn.get("name", ""),
                        "content": json.dumps({"error": "unknown tool; use run_code"}),
                    }
                )
                continue
            code = str(fargs.get("code", ""))
            res = post(SIM + "/exec", {"episode": ep, "code": code})
            rec["scripts"].append(
                {
                    "code": code,
                    "engine": res.get("engine"),
                    "error": res.get("error"),
                    "calls": res.get("calls"),
                }
            )
            out = {"result": res.get("value")}
            if res.get("console"):
                out["console"] = res["console"]
            if res.get("error"):
                out = {"error": res["error"]}
            text = json.dumps(out, ensure_ascii=False)
            if len(text) > RESULT_CHARS:
                text = text[:RESULT_CHARS] + " …[truncated]"
            messages.append({"role": "tool", "tool_name": "run_code", "content": text})
        if rnd == args.rounds - 1:
            rec["forced_final"] = True
            messages.append(
                {
                    "role": "user",
                    "content": "Stop calling tools now and reply to me in plain text from what you found.",
                }
            )
    rec["final"] = final or ""
    if args.save_messages:
        rec["messages"] = messages + [{"role": "assistant", "content": rec["final"]}]
        rec["tools_offered"] = offered
    rec["episode_wall"] = time.time() - t_start
    s = post(SIM + "/score", {"episode": ep, "final_text": rec["final"]})
    sc = s["score"]
    rec.update(
        score=sc.get("score", 0.0),
        tool_score=sc.get("tool_score", 0.0),
        notes=sc.get("notes"),
        called=[c["name"] for c in s.get("calls") or []],
        expected=case["expected"],
    )
    return rec


def main() -> None:
    global MLX_BACKEND, SIM, THINK
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--advisor", default="")
    ap.add_argument("--seeds", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--rounds", type=int, default=6)
    ap.add_argument("--k", type=int, default=16)
    ap.add_argument("--num-predict", type=int, default=1024)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument(
        "--mlx-path", default="", help="serve --model mlx in-process from this HF path"
    )
    ap.add_argument(
        "--adapter", default="", help="LoRA adapter directory for --mlx-path"
    )
    ap.add_argument(
        "--no-gold",
        action="store_true",
        help="shortlist by IDF only; do not force the expected tools in",
    )
    ap.add_argument("--sim", default=SIM, help="cmsim base URL")
    ap.add_argument(
        "--save-messages",
        action="store_true",
        help="keep full transcripts (for SFT data)",
    )
    ap.add_argument(
        "--shortlist-file",
        type=Path,
        help="use these per-case shortlists ({seed: {case_id: [names]}}) instead of IDF",
    )
    ap.add_argument(
        "--think",
        default="auto",
        choices=["auto", "off", "low", "medium", "high"],
        help="OpenRouter reasoning effort (auto: low for gpt-oss, else off)",
    )
    ap.add_argument(
        "--bench",
        type=int,
        default=18,
        help="bench_version cmsim must be serving (checked against GET /info; a binary without it is v18)",
    )
    ap.add_argument(
        "--kinds",
        default="tool,memory",
        help="case kinds to run: tool, memory (memory needs cmsim -memory)",
    )
    ap.add_argument(
        "--case-ids",
        default="",
        help="run only these case ids (comma-separated; for smoke runs)",
    )
    args = ap.parse_args()
    THINK = args.think
    args.shortlists = (
        json.loads(args.shortlist_file.read_text()) if args.shortlist_file else None
    )
    if args.shortlists is not None:
        args.no_gold = True
    SIM = args.sim
    try:
        info = get(f"{SIM}/info")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        info = {"bench": 18, "memory": False}
    if info.get("bench") != args.bench:
        sys.exit(
            f"cmsim at {SIM} serves bench {info.get('bench')}, not --bench {args.bench}"
        )
    kinds = {k.strip() for k in args.kinds.split(",") if k.strip()}
    if args.mlx_path:
        args.model = "mlx"
        MLX_BACKEND = MLX(args.mlx_path, args.adapter or None)
    done = set()
    if args.out.exists():
        for line in args.out.read_text().splitlines():
            r = json.loads(line)
            done.add((r["seed"], r["case_id"]))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("a") as f:
        for seed in [int(s) for s in args.seeds.split(",")]:
            short = Shortlist(get(f"{SIM}/catalog?seed={seed}"))
            cases = get(f"{SIM}/cases?seed={seed}")
            for c in cases:
                c["expected"] = c.get("expected") or []
            cases = [c for c in cases if (c.get("kind") or "tool") in kinds]
            if args.case_ids:
                want = set(args.case_ids.split(","))
                cases = [c for c in cases if c["id"] in want]
            if args.limit:
                cases = cases[: args.limit]
            for case in cases:
                if (seed, case["id"]) in done:
                    continue
                try:
                    rec = episode(args, seed, case, short)
                except Exception as e:  # keep the run going; record the failure
                    rec = {
                        "seed": seed,
                        "case_id": case["id"],
                        "category": case["category"],
                        "model": args.model
                        if args.model != "mlx"
                        else f"mlx:{args.mlx_path}+{args.adapter or 'base'}",
                        "advisor": args.advisor or None,
                        "error": repr(e)[:500],
                        "score": 0.0,
                        "tool_score": 0.0,
                    }
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                print(
                    f"{seed} {case['category'][:34]:34s} score={rec['score']:.2f} rounds={len(rec.get('scripts', []))} wall={rec.get('episode_wall', 0):.1f}s",
                    flush=True,
                )


if __name__ == "__main__":
    sys.exit(main())
