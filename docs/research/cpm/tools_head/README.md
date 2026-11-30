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

**Caveat.** v18 prompts name the app, so the selector saturates. Harder
discovery cases are needed before this becomes a competition objective:
requests that don't name the app, and more look-alike tools.
