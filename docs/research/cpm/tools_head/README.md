# Tools head: a learned tool selector for the Code Mode executor

This is a contrastive LoRA bi-encoder on Qwen3.5-0.8B.
- **Encoding.** Each tool is encoded on its own, without the rest of the
  catalog, so the apps a user has connected change only which tools are
  scored. Tool vectors can be cached by a hash of the definition; a request
  is encoded once and scored by a dot product.
- **Results.** See `../codemode/README.md` §9.

| File | Role |
| --- | --- |
| `tools_data.py` | Builds the dataset from v18 tool cases. Six recurring apps are held out by name hash, and their tools are removed from training catalogs. Negatives: same-app, IDF and random. |
| `tools_model.py` | Pools the last real token, right-padded. Holds the query and tool prefixes. |
| `tools_train.py` | InfoNCE per gold tool (τ 0.05, 48 negatives). Resumable checkpoints. |
| `tools_eval.py` | Scores `gold_in@k` and recall@N by gold-tool tag (core, seen, held-out, novel). Writes shortlists for `cm_run.py --shortlist-file`. `--model idf` reproduces cm_run's keyword shortlist exactly. |

```bash
# export cases and catalogs from cmsim (codemode/cmsim) for seeds 42,7,1234,2026 and 1000-1063 into raw/<seed>.json
python3 -I tools_data.py --raw raw --out data
R="uv run --project services/cpm-scorer python docs/research/cpm/tools_head"
$R/tools_train.py --data data/train.jsonl --out runs/t08 --device cuda --bf16
$R/tools_eval.py --data data --model runs/t08/final --device cuda --bf16 --out eval/t08.json --shortlist-out eval/t08-short.json
python3 -I tools_eval.py --data data --model idf --out eval/idf.json
# end to end: cm_run.py --shortlist-file eval/t08-short.json --mlx-path <merged executor> --seeds 42,7,1234,2026
```

## Hosted selectors (2026-12-01)

`decide_bench.py` runs hosted models on the same 200 held-out cases and the
same `gold_in@16` metric (memory tools plus 12 picks). Of the 200 cases, 186
have a gold tool.

| Selector | gold_in@16 | Held-out apps | p50 latency | Cost per 1k requests |
| --- | --- | --- | --- | --- |
| **Tools head t08 (0.8B, ours)** | **1.000** | **1.000** | 54 ms query embed (RTX 5090) | hosting only |
| Mercury 3, whole catalog in context | 0.860 | 0.857 | 1.07 s | $1.23 |
| Jev 1.13 (`typesafe/jev-1.13`, chunked `choice`) | 0.817 | 0.750 | 1.61 s | $5.10 |

- **Mercury 3** runs through Vercel AI Gateway (`--provider mercury3`). It
  reads every tool signature, 71–104k tokens. Gateway prefix caching cuts
  the list price from about $7 to $1.23 per 1k requests.
  - It returned 6.3 tools on average, not 12.
  - It produced 49 names that are not in the catalog, and 6 empty answers.
  - Strict `json_schema` output was worse: it sometimes answered with an
    error object claiming that a listed tool was missing.
- **Mercury Decide** could not be run. It was served only by Inception's
  API, and by OpenRouter until 2026-11-08. Inception sign-ups are closed,
  and the whole Mercury API shuts down after 2026-12-28.

**Caveat.** v18 prompts name the app, so the selector saturates. Harder
discovery cases are needed before this becomes a competition objective:
requests that don't name the app, and more look-alike tools.
