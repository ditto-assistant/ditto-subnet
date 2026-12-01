# ruff: noqa: E501 -- long command lines in the docstring
"""All three models resident in one process, one end-to-end local episode
at a time: tools head (query embed + dot product over cached tool vectors)
-> shortlist -> Code Mode executor turns over cmsim, plus one CPM pack per
episode on a held-out memory document (round-robin over --cpm-data), as the
memory-packing step would add.

All three run on MLX (Metal). Tool vectors are built once per seed (timed:
the "first launch / new app connected" cost) and cached. The live shortlist
is checked against the reference file when one is given.

    uv run --project services/cpm-scorer --with mlx-lm==0.32.2 python \\
        docs/research/cpm/local/e2e_local.py \\
        --mlx-path ~/cpm-poc/local/models/q2b-v3-q4 \\
        --tools-model ~/cpm-poc/local/models/t08-q8 \\
        --cpm-model ~/cpm-poc/local/models/cpm-r24-q8 \\
        --cpm-data ~/cpm-poc/span/data/wide-long.jsonl \\
        --ref-shortlists ~/cpm-poc/tools/eval/t08-short.json \\
        --model mlx --seeds 42,7,1234,2026 --limit 10 \\
        --out ~/cpm-poc/local/runs/e2e-q4.jsonl [--prefix-cache]
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "span_v2"))
sys.path.insert(0, str(HERE.parent / "tools_head"))

import local_cm_run as lcr  # noqa: E402  (patches cm_run; strips --prefix-cache)
import tools_model as tm  # noqa: E402
from memfoot import footprint_gb, peak_footprint_gb  # noqa: E402

cm = lcr.cm

# MLX keeps freed Metal buffers for reuse; with three models and the prefix
# cache's snapshots that pool, not the models, sets the process peak. A
# desktop app would cap it, so the stack runs with a cap (MLX_CACHE_LIMIT_GB).
lcr.mx.set_cache_limit(int(float(os.environ.get("MLX_CACHE_LIMIT_GB", "1")) * 2**30))


def pop_opt(name: str) -> str | None:
    if name in sys.argv:
        i = sys.argv.index(name)
        val = sys.argv[i + 1]
        del sys.argv[i : i + 2]
        return val
    return None


TOOLS_MODEL = pop_opt("--tools-model")
CPM_MODEL = pop_opt("--cpm-model")
CPM_DATA = pop_opt("--cpm-data")
REF_SHORT = pop_opt("--ref-shortlists")


class Stack:
    def __init__(self) -> None:
        import mlx.core as mx
        import multi_model as mm
        import torch
        from cpm_scorer import model as m
        from cpm_scorer.bases import get_base
        from mlx_lm import load
        from safetensors.torch import load_file

        self.mx, self.torch, self.mm = mx, torch, mm
        t0 = time.perf_counter()
        self.tools, self.tools_tok = load(TOOLS_MODEL)
        self.cpm, _ = load(CPM_MODEL)
        self.load_s = time.perf_counter() - t0
        st = load_file(str(Path(CPM_MODEL) / "span_head.safetensors"))
        self.w = mx.array(st["weight"].float().numpy())
        self.b = mx.array(st["bias"].float().numpy())
        self.meta = json.loads((Path(CPM_MODEL) / "head_meta.json").read_text())
        tok = m.load_tokenizer(m.download_base(get_base("qwen3.5-0.8b")))
        rows = [json.loads(x) for x in Path(CPM_DATA).read_text().splitlines() if x]
        self.docs = []
        for r in rows[::20]:
            e = mm.encode(tok, r, self.meta["level"], 96)
            self.docs.append((e, mm.segments(e, r["pairs"])))
        self.vecs: dict[int, tuple[list[str], np.ndarray]] = {}
        self.ref = json.loads(Path(REF_SHORT).read_text()) if REF_SHORT else None
        self.n_pack = 0

    def embed(self, texts: list[str], max_tokens: int) -> np.ndarray:
        mx = self.mx
        rows = [
            self.tools_tok.encode(t, add_special_tokens=False)[:max_tokens]
            for t in texts
        ]
        width = max(len(r) for r in rows)
        ids = mx.array([r + [0] * (width - len(r)) for r in rows])
        h = self.tools.model(ids)
        v = h[mx.arange(len(rows)), mx.array([len(r) - 1 for r in rows])].astype(
            mx.float32
        )
        v = v / mx.linalg.norm(v, axis=-1, keepdims=True)
        mx.eval(v)
        return np.array(v)

    def catalog(self, seed: int, catalog: list[dict]) -> float:
        if seed in self.vecs:
            return 0.0
        t0 = time.perf_counter()
        tools = [t for t in catalog if t["name"] not in cm.MEMORY_TOOLS]
        texts = [tm.tool_text(cm.signature(t)) for t in tools]
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        parts = []
        for i in range(0, len(order), 32):
            idx = order[i : i + 32]
            parts.append((idx, self.embed([texts[j] for j in idx], tm.MAX_TOOL_TOKENS)))
            self.mx.clear_cache()
        out = np.zeros((len(texts), parts[0][1].shape[1]), dtype=np.float32)
        for idx, v in parts:
            out[idx] = v
        self.vecs[seed] = ([t["name"] for t in tools], out)
        return time.perf_counter() - t0

    def shortlist(
        self, seed: int, names_all: set[str], query: str, k: int
    ) -> list[str]:
        names, tv = self.vecs[seed]
        qv = self.embed([tm.query_text(query)], tm.MAX_QUERY_TOKENS)
        top = np.argsort(-(qv @ tv.T)[0])[:k]
        mem = [n for n in cm.MEMORY_TOOLS if n in names_all]
        return mem + sorted(names[i] for i in top[: k - len(mem)])

    def pack(self) -> tuple[float, int]:
        mx = self.mx
        e, seg = self.docs[self.n_pack % len(self.docs)]
        self.n_pack += 1
        t0 = time.perf_counter()
        h = self.cpm.model(mx.array([e.input_ids]))[0].astype(mx.float32)
        lg = h @ self.w.T + self.b
        mx.eval(lg)
        lg = self.torch.from_numpy(np.array(lg))
        buf = self.mm.decode(
            self.meta["head"],
            lg,
            e,
            self.meta["k"],
            self.meta["max_span"],
            seg=seg,
            matching=self.meta.get("matching", "set"),
            use_count=bool(self.meta.get("count")),
        )
        self.mm.live(buf)
        mx.clear_cache()
        return time.perf_counter() - t0, len(e.input_ids)


STACK: Stack | None = None
_episode = cm.episode  # local_cm_run's timed episode


def episode(args, seed, case, short):
    global STACK
    if STACK is None:
        STACK = Stack()
        print(
            f"tools head + CPM loaded in {STACK.load_s:.1f}s; footprint "
            f"{footprint_gb():.2f} GB (executor included)",
            flush=True,
        )
    cat_s = STACK.catalog(seed, short.catalog)
    t0 = time.perf_counter()
    sl = STACK.shortlist(seed, set(short.by_name), case["prompt"], args.k)
    shortlist_s = time.perf_counter() - t0
    args.shortlists.setdefault(str(seed), {})[case["id"]] = sl
    pack_s, pack_tokens = STACK.pack()
    rec = _episode(args, seed, case, short)
    rec.update(
        catalog_embed_s=round(cat_s, 3),
        shortlist_s=round(shortlist_s, 4),
        cpm_pack_s=round(pack_s, 4),
        cpm_pack_tokens=pack_tokens,
        e2e_s=round(shortlist_s + pack_s + rec["episode_wall"], 3),
        live_shortlist=sl,
        shortlist_matches_ref=(
            STACK.ref is not None
            and sorted(STACK.ref[str(seed)][case["id"]]) == sorted(sl)
        ),
        stack_footprint_gb=round(footprint_gb(), 3),
        stack_peak_footprint_gb=round(peak_footprint_gb(), 3),
    )
    return rec


cm.episode = episode

if __name__ == "__main__":
    # cm_run needs a shortlist dict to take the learned-selector path; the
    # stack fills it per case before the executor runs.
    empty = Path(sys.argv[sys.argv.index("--out") + 1]).with_suffix(
        ".empty-shortlists.json"
    )
    empty.parent.mkdir(parents=True, exist_ok=True)
    empty.write_text("{}")
    sys.argv += ["--shortlist-file", str(empty)]
    sys.exit(cm.main())
