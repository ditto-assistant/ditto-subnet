# CPM v2 span extraction: Mac mini PoC

Research code for the span-extraction proof of concept in
[`../span-v2.md`](../span-v2.md). Nothing here touches a score path: it lives
under `docs/` (release-ignored) like `export_cpm.py`, uses only public
`cmd/generate` seeds, and runs in the `services/cpm-scorer` environment.

| File | Role |
| --- | --- |
| `span_data.py` | Builds the raw-text span dataset from generator seeds (deterministic; split by seed) |
| `span_model.py` | Template, encoding, span head, decoding, metrics and bootstrap summary |
| `train_span.py` | LoRA plus span head (or `--head-only`), gradient checkpointing, resumable checkpoints |
| `eval_span.py` | `span`, `zeroshot`, `chunk` (v1 top pair) and `packall` predictors, same metrics |
| `multi_data.py` | Multi-span dataset: answer, absence (grounding) and null documents, gold at three widths |
| `multi_model.py` | Fixed buffer of K spans: `slots` and `pointer` heads, losses, decoding, set metrics |
| `train_multi.py` | LoRA plus a K-span head at one gold width, resumable |
| `eval_multi.py` | `multi` (optionally saving logits), `redecode` (decoding variants from saved logits), `single`, `chunk --top N` and `packall`; set metrics and packer-date cost |
| `calibrate.py` | Picks a null margin or pointer threshold on a calibration seed's saved logits |
| `recall.py` | Recall-oriented decoding from saved logits (span-v2.md §14): several proposals per slot, a margin threshold, a count-head gate, an optional ensemble; `sweep` picks the rule on the calibration seed, `apply` runs it, `curve` traces containment against tokens |
| `reader_eval.py` | Reader test: a pinned small model (Qwen3.5-2B) answers from each packet; answer and decline accuracy |

```bash
R="uv run --project services/cpm-scorer python docs/research/cpm/span_v2"
$R/span_data.py --seeds 101,102,103,104,105,106 --variants 2 --out /tmp/span/train.jsonl
$R/span_data.py --seeds 42,7 --out /tmp/span/heldout.jsonl
$R/train_span.py --data /tmp/span/train.jsonl --device mps --epochs 2 --out /tmp/span/lora
$R/train_span.py --data /tmp/span/train.jsonl --device mps --epochs 2 --head-only --out /tmp/span/probe
$R/eval_span.py span --model /tmp/span/lora/final --data /tmp/span/heldout.jsonl --device mps --out /tmp/span/eval/span-lora.json
$R/eval_span.py chunk --model base --data /tmp/span/heldout.jsonl --device mps --out /tmp/span/eval/chunk-v1-base.json
$R/eval_span.py zeroshot --data /tmp/span/heldout.jsonl --device mps --out /tmp/span/eval/zeroshot-base.json
$R/eval_span.py packall --data /tmp/span/heldout.jsonl --out /tmp/span/eval/packall.json
```

Multi-span (span-v2.md §7 to §9):

```bash
$R/multi_data.py --seeds 101,102,103,104,105,106 --variants 2 --null-rate 0.35 --out /tmp/span2/train.jsonl
$R/multi_data.py --seeds 42,7 --out /tmp/span2/heldout.jsonl
$R/train_multi.py --head slots --level needle --k 12 --data /tmp/span2/train.jsonl --device mps --out /tmp/span2/slots-needle
$R/train_multi.py --head slots --level anchored --k 16 --data /tmp/span2/train.jsonl --device mps --out /tmp/span2/slots-anchored
$R/train_multi.py --head slots --level clause --k 12 --max-span 96 --data /tmp/span2/train.jsonl --device mps --out /tmp/span2/slots-clause
$R/eval_multi.py multi --model /tmp/span2/slots-needle/final --data /tmp/span2/heldout.jsonl --device mps --out /tmp/span2/eval/slots-needle.json
$R/multi_data.py --seeds 108 --out /tmp/span2/calib.jsonl   # calibration seed, in neither split
$R/train_multi.py --head slots --level history --k 12 --max-span 96 --data /tmp/span2/train.jsonl --device mps --out /tmp/span2/slots-history
$R/train_multi.py --head slots --matching set --level needle --k 12 --data /tmp/span2/train.jsonl --device mps --out /tmp/span2/set-needle
$R/eval_multi.py multi --model /tmp/span2/slots-history/final --data /tmp/span2/calib.jsonl --device mps --dump-logits /tmp/span2/calib-history.safetensors --out /tmp/span2/eval/history-calib.json
$R/calibrate.py --model /tmp/span2/slots-history/final --data /tmp/span2/calib.jsonl --logits /tmp/span2/calib-history.safetensors --param null_margin --clip-pairs
$R/eval_multi.py multi --model /tmp/span2/slots-history/final --data /tmp/span2/heldout.jsonl --device mps --dump-logits /tmp/span2/history.safetensors --out /tmp/span2/eval/history.json
$R/eval_multi.py redecode --model /tmp/span2/slots-history/final --logits /tmp/span2/history.safetensors --data /tmp/span2/heldout.jsonl --null-margin -4 --clip-pairs --out /tmp/span2/eval/history-margin-clip.json
$R/train_multi.py --head slots --matching set --count --level history --k 12 --max-span 96 --data /tmp/span2/train.jsonl --device mps --out /tmp/span2/history-set-count
$R/reader_eval.py --data /tmp/span2/heldout.jsonl --device mps --out-dir /tmp/span2/reader --packet closed --packet gold:history --packet count=/tmp/span2/eval/history-set-count.preds.jsonl --packet packall
$R/eval_multi.py chunk --model base --top 3 --data /tmp/span2/heldout.jsonl --device mps --out /tmp/span2/eval/chunk-top3.json
# Long haystacks (span-v2.md §11): 4–8k-token documents, DATA_VERSION 5
$R/multi_data.py --seeds 101,102,103,104,105,106,107,109,110,111,112,113 --variants 2 --null-rate 0.35 --doc-tokens 4096,8192 --out /tmp/span3/train-long.jsonl
$R/multi_data.py --seeds 1,2,3,4,5 --doc-tokens 4096,8192 --null-rate 0.3 --out /tmp/span3/wide-long.jsonl
$R/train_multi.py --head slots --matching set --count --level history --k 12 --max-span 96 --base qwen3.5-2b --data /tmp/span3/train-long.jsonl --device mps --out /tmp/span3/long2b
# Curriculum: start from another run's weights (fresh optimiser)
$R/train_multi.py --head slots --matching set --count --level history --k 12 --max-span 96 --init /tmp/span2/history-set-count/ckpt.pt --data /tmp/span3/train-long.jsonl --device mps --out /tmp/span3/curriculum
```

Recall decoding and the §14 training options:

```bash
# 4-8k version of the calibration seed (tuning only)
$R/multi_data.py --seeds 108 --doc-tokens 4096,8192 --out /tmp/span4/calib-long.jsonl
# dump logits once per set (calib, calib-long, held-out ...), then decode on the CPU
$R/eval_multi.py multi --model RUN/final --data /tmp/span4/calib-long.jsonl --device cuda --clip-pairs --dump-logits /tmp/span4/run-calib-long.safetensors --out /tmp/span4/eval/run-calib-long.json
$R/recall.py sweep --model RUN/final --set /tmp/span2/calib.jsonl:/tmp/span4/run-calib.safetensors --set /tmp/span4/calib-long.jsonl:/tmp/span4/run-calib-long.safetensors --out /tmp/span4/sweep.json
$R/recall.py apply --model RUN/final --set /tmp/span3/wide.jsonl:/tmp/span4/run-wide.safetensors --rule "$(jq -c .best.rule /tmp/span4/sweep.json)" --out /tmp/span4/eval/run-wide-recall.json
# ensemble: join several checkpoints' logits for the same set with "+"
$R/recall.py apply --model RUN/final --set /tmp/span3/wide.jsonl:/tmp/span4/a-wide.safetensors+/tmp/span4/b-wide.safetensors --rule '{...}' --out /tmp/span4/eval/ens-wide.json
# graded relevance: no loss on evidence memories without gold; fla kernels for training only
$R/train_multi.py --head slots --matching set --count --level history --k 12 --max-span 96 --ignore-unlabelled --fast-kernels --data /tmp/span2/train.jsonl --device cuda --out /tmp/span4/masked
```

`--fast-kernels` lets transformers use `flash-linear-attention` when it is
installed in a separate environment (the scorer refuses it). Score with the
default environment.

`--device cuda` works the same way. On Apple silicon, the trainer keeps
gradient checkpointing on: without it, one step of about 1.6k tokens used
44.6 GB of MPS memory on an M4 Pro and macOS killed the process.

Run long jobs detached (`nohup … &`). A rerun of `train_span.py` or `train_multi.py` with the same
arguments resumes from `OUT/ckpt.pt`.
