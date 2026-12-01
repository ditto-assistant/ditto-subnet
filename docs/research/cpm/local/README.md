# Local Ditto on a Mac: the executor, tools head and CPM on device

Research only. Nothing here touches a validator, score path or live
`score_version`. It lives under `docs/` (release-ignored).

**Question.** Can Ditto's three small models run on a Mac for a local Ditto
desktop experience? And what is the smallest stack that still matches the
cloud numbers on 16 GB and 8 GB Macs? The three models:
- **Executor v3.** A Qwen3.5-2B that writes Code Mode programs. It scores
  0.852 on the 200 held-out v18 tool cases.
- **Tools head t08.** A Qwen3.5-0.8B bi-encoder that picks the 16-tool
  shortlist.
- **CPM span model r24.** A Qwen3.5-0.8B with a LoRA and a span head.

**Machine.** A Mac mini (M4 Pro, 64 GB unified memory, macOS 27.2), MLX
0.32.5 with mlx-lm 0.32.2, and torch 2.15 MPS. One GPU job ran at a time.
Memory is the process **footprint** (`phys_footprint`, which counts
Metal/MPS memory), not RSS (`memfoot.py`).

## TL;DR

**Yes.** All three run on MLX on the Mac, at the cloud scores, in under
4.5 GB resident.
- **Recommended stack.** The executor at 6- or 8-bit, plus the tools head
  and CPM at 8-bit.
- **Quality.** It scores the same as bf16 on all three tasks.
- **Speed.** An end-to-end episode takes **2.8–3.0 s p50 and 7 s p95**. That
  covers the query embed and shortlist, one CPM pack of a 5k-token document,
  and every executor turn.
- **Memory.** 3.9–4.4 GB resident, with a 5.2–6.4 GB transient peak.

| Finding | Evidence |
| --- | --- |
| **Executor: 6-bit is the floor.** bf16, 8-bit and 6-bit score 0.851 / 0.854 / 0.850 (base 0.852). 5-bit drops 0.020 (not significant). Every 4-bit variant loses 0.06–0.08 (significant). | §1 |
| **The prefix cache is free speed.** Reusing the model state across run_code turns cuts time to first token from 0.63 s to 0.15 s and episode p95 from 12–13 s to about 7 s. The score is unchanged. | §1 |
| **Tools head: MLX at 8-bit.** It embeds about 90–100 tools/s (a full 1,450–1,982-tool catalog in 15–22 s, once, cacheable). A query takes 15–17 ms. At least 99.85% of vectors are within cosine 0.999 of the fp32 reference, and recall reproduces tools_eval (1.000). At 4-bit the vectors drift (mean cosine 0.95). | §2 |
| **CPM: MLX at 8-bit.** A pack takes 0.33 s for a 1.6k-token document and 1.4 s for a 6k one; torch MPS fp32 takes 0.61 s and 2.9 s. 95–98% of spans are identical to the reference. On 4–8k documents, 4-bit drops containment from 0.788 to 0.734. | §3 |
| **One shared 0.8B backbone works.** The tools head and CPM run as two switchable LoRAs on one base (1.34 GB at 8-bit), with no loss of parity. The adapters are unmerged, so each call is 20–40% slower. | §4 |
| **All three resident.** Scores are unchanged inside the stack: 0.901 and 0.910 on 48 cases, within 0.002 of each executor alone on those cases (0.901 and 0.912, §5). A live shortlist takes 15 ms, and the gold tool was in every one. | §5 |
| **A 0.8B executor is fast but behind.** It was trained on v3's data for $0.71 on a rented RTX 5090. At 8-bit with the prefix cache it scores 0.777 [0.72, 0.83], −0.075 vs the 2B. That is level with a 4-bit 2B and above v1 (0.651) and GLM-5.3-Flash (0.675). Its episodes take 1.0 s p50 and 4.5 s p95, and it is 0.78 GB on disk. | §6 |

## 1. Executor v3: quantization and the prefix cache

The run uses `local_cm_run.py`, which is `cm_run.py` unchanged: same prompt,
parsing, rounds and cmsim scoring. Generation is swapped for a timed loop
that records every model call. All 200 cases use
`--shortlist-file t08-short.json` and seeds 42, 7, 1234 and 2026. Models
come from `mlx_lm.convert` (affine quantization, group 64 unless noted).
Δ is paired against the earlier bf16 run (`th-t08-mlx-q2b-v3`, 0.852).

| Executor | Disk | Score [95% CI] | Δ vs base [95% CI] | Same score | Call s p50 / p95 | TTFT s p50 / p95 | Episode s p50 / p95 | Prefill tok/s | Decode tok/s | Peak GB |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| bf16 | 3.5 GB | 0.851 [0.80, 0.90] | −0.001 [−0.016, +0.014] | 196/200 | 1.54 / 3.55 | 0.61 / 1.53 | 4.7 / 14.4 | 2,254 | 55 | 5.65 |
| 8-bit | 1.9 GB | **0.854** [0.81, 0.90] | +0.002 [−0.014, +0.021] | 192/200 | 1.17 / 2.64 | 0.63 / 1.56 | 3.4 / 11.8 | 2,165 | 99 | 4.15 |
| 6-bit | 1.4 GB | **0.850** [0.80, 0.90] | −0.001 [−0.025, +0.023] | 187/200 | 1.08 / 2.48 | 0.63 / 1.72 | 3.2 / 13.4 | 2,161 | 114 | 3.83 |
| 5-bit | 1.2 GB | 0.831 [0.78, 0.88] | −0.020 [−0.056, +0.016] | 178/200 | 1.02 / 2.34 | 0.64 / 1.70 | 3.1 / 11.3 | 2,183 | 140 | 3.77 |
| 4-bit, group 32 | 1.1 GB | 0.778 [0.72, 0.83] | −0.073 [−0.117, −0.029] | 171/200 | 0.92 / 2.03 | 0.61 / 1.58 | 2.8 / 10.2 | 2,225 | 164 | 3.56 |
| 4/6 mixed | 1.0 GB | 0.789 [0.73, 0.84] | −0.062 [−0.107, −0.017] | 167/200 | 0.96 / 2.16 | 0.63 / 1.68 | 2.8 / 11.2 | 2,214 | 158 | 3.53 |
| 4-bit | 1.0 GB | 0.769 [0.71, 0.82] | −0.083 [−0.129, −0.035] | 162/200 | 0.95 / 2.34 | 0.63 / 1.83 | 2.7 / 12.5 | 2,207 | 163 | 3.50 |
| **8-bit + prefix cache** | 1.9 GB | 0.847 [0.80, 0.89] | −0.005 [−0.016, +0.001] | 195/200 | 0.91 / 1.83 | **0.15** / 0.61 | **2.3 / 7.0** | — | 97 | 5.71 |
| **6-bit + prefix cache** | 1.4 GB | 0.851 [0.80, 0.89] | −0.001 [−0.025, +0.024] | 186/200 | 0.82 / 1.68 | **0.14** / 0.61 | **2.1 / 6.7** | — | 120 | 5.25 |

An episode averages about 3.3 model calls, with prompts of 1–7k tokens and
outputs of 20–150 tokens.

**Reading the table.**
- **Time goes to prefill.** Prefill runs at about 2,200 tok/s at every
  precision, so a 3k-token turn costs about 1.4 s before the first output
  token. Decode adds only 0.3–1 s.
- **Quantization speeds decode, not prefill.** Decode runs at 55 tok/s for
  bf16 and 99 for 8-bit; prefill stays flat.
- **4-bit fails broadly.** Its losses are spread across categories: restraint
  (the calendar), errata and reconcile chains, and state-dependent routing.
  It needed the forced-final turn 28 times, against 11 for bf16. It also had
  7 script errors where bf16 had none. Grouping by 32, or the 4/6 mix, does
  not recover it.

**The prefix cache (`--prefix-cache`).** The chat template is append-only
across run_code turns, so the model state after `prompt[:-1]` is snapshotted
and reused when the next prompt extends it.
- **What is reused.** Qwen3.5's linear-attention state cannot be rewound, so
  reuse needs an exact token prefix. Nothing the model generated is reused.
- **What it costs.** 64% of prompt tokens are reused. Only the
  forced-final turn (which has no tools block) and the first turn prefill in
  full. Its prefill runs through the backbone only, without 248k-vocabulary
  logits for every prompt token.
- **What it changes.** 197/200 scores and 145/200 final texts are identical
  to the uncached run. The rest differ by bf16 rounding between chunked and
  whole prefill.
- **Memory.** The process peak rises (5.7 GB vs 4.2 GB at 8-bit). This is
  MLX's freed-buffer pool holding snapshots, not live memory: the MLX
  active-memory peak per call is lower (p50 2.55 GB vs 3.10 GB, max 3.6 GB
  in both). A cache cap (`mx.set_cache_limit`) bounds it (§5).

## 2. Tools head locally

`tools_local.py` loads the merged checkpoint and uses tools_eval's vectors
and ranking: the last real token, L2-normalized, with no special tokens, and
a shortlist of the 4 memory tools plus the top 12.
- **Timings.** The catalog embed is batched 32 at a time and length-sorted.
  It is a one-off per tool definition and can be cached by hash. The query
  embed runs at batch 1 and includes the dot product and ranking over the
  whole catalog.
- **Reference.** The reference vectors are torch fp32 on MPS. The original
  tools_eval reference ran on CUDA with bf16 autocast, which is why its
  shortlist file differs in non-gold slots (below).

| Backend | Disk | Catalog embed (1,450 / 1,817 / 1,950 / 1,982 tools) | Tools/s | Query s p50 / p95 | Loaded / peak GB | Cosine vs fp32: mean, min, share ≥ 0.999 | Recall@8, gold_in@16 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| torch MPS fp32 (reference) | 1.7 GB | 38 / 47 / 48 / 47 s | 40 | 0.037 / 0.054 | 4.4 / 6.8 | — | 1.000, 1.000 |
| torch MPS fp16 | | 33 / 42 / 43 / 42 s | 45 | 0.037 / 0.064 | 3.1 / 4.8 | 0.999999, 0.999997, 100% | 1.000, 1.000 |
| MLX bf16 | 1.4 GB | 16 / 19 / 20 / 20 s | 97 | 0.017 / 0.020 | 2.0 / 3.2 | 0.99989, 0.998, ≥ 99.95% | 1.000, 1.000 |
| **MLX 8-bit** | 0.78 GB | 17 / 21 / 22 / 22 s | 88 | **0.015** / 0.019 | 1.3 / 4.0 | 0.99957, 0.9989, ≥ 99.85% | 1.000, 1.000 |
| MLX 4-bit | 0.42 GB | 17 / 21 / 22 / 21 s | 89 | 0.015 / 0.021 | 1.0 / 3.6 | 0.953, 0.673, 0% | 1.000, 1.000 |

- **Recall reproduces.** It is 1.000 in every group, as `t08.json` reports.
- **Shortlists.** These compare whole 16-tool lists on the 200 cases.
  - Against the reference file: fp32 MPS matches 187/200 and MLX bf16
    174/200, with every gold tool present.
  - Against fp32 MPS: MLX bf16 matches 178/200, 8-bit 161/200 and 4-bit
    17/200.
  - Why the reference file differs: cases that differ do so in tail slots
    whose scores sit within rounding of each other.
- **4-bit is a trap.** Recall stays 1.000 only because v18 prompts name the
  app (tools_head/README caveat). Its vectors have moved, which a harder
  discovery set would expose. It also saves only 0.36 GB over 8-bit.
- **Torch CPU is not an option.** On CPU, the pure-torch gated-delta path
  embeds 0.2 tools/s.

## 3. CPM span model locally

`cpm_local.py` uses eval_multi's `multi` settings (slots head, set matching,
count head, `--clip-pairs`). It runs every third row of the held-out wide
set (209 documents, about 1.6k tokens) and of wide-long (218 documents,
4–8k tokens, p50 6.3k).
- **Reference.** Predictions are compared row by row with r24's reference
  `*.preds.jsonl`, which was evaluated on a CUDA run in fp32.
- **MLX backend.** It is the LoRA merged into the base (`merge_cpm.py`) and
  converted by `mlx_lm.convert`. The span head (a Linear) runs in fp32 on its
  hidden states.

| Backend | Disk | Wide: pack s p50 / p95 | Wide: same spans | Wide: contained / null correct | Long: pack s p50 / p95 | Long: same spans | Long: contained / null correct | Packet tokens | Loaded / peak GB (long) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Reference (CUDA fp32), same rows | | | | 0.769 / 0.965 | | | 0.788 / 0.940 | 68 / 66 | |
| torch MPS fp32 | 2.8 GB | 0.61 / 0.63 | 100% | 0.769 / 0.965 | 2.90 / 3.88 | 100% | 0.788 / 0.940 | 68 / 66 | 4.9 / 7.2 |
| MLX fp32 | 2.8 GB | 0.39 / 0.42 | 100% | 0.769 / 0.965 | 1.91 / 2.59 | 100% | 0.788 / 0.940 | 68 / 66 | 3.8 / 8.1 |
| MLX bf16 | 1.4 GB | 0.30 / 0.33 | 97.1% | 0.773 / 0.982 | 1.28 / 1.68 | 98.6% | 0.786 / 0.940 | 69 / 66 | 2.4 / 3.8 |
| **MLX 8-bit** | 0.78 GB | **0.33** / 0.34 | 95.2% | 0.784 / 0.965 | **1.37** / 1.79 | 98.2% | 0.783 / 0.920 | 69 / 66 | 1.8 / 3.2 |
| MLX 4-bit | 0.42 GB | 0.32 / 0.33 | 71.3% | 0.811 / 1.000 | 1.39 / 1.79 | 69.3% | **0.734** / 0.980 | 66 / 66 | 1.4 / 2.9 |

- **The eval numbers reproduce.** torch MPS fp32 and MLX fp32 give
  byte-identical spans on every subset row.
- **Pack time.** The forward pass is all of it: decoding takes 13–40 ms on
  the CPU.
- **MLX vs torch.** MLX is about 1.5× faster than torch MPS at the same
  precision (fp32: 0.61 → 0.39 s short, 2.90 → 1.91 s long), and about 2×
  faster at its recommended 8-bit (0.33 s, 1.37 s). Quantization adds no speed
  past bf16 (about 200 ms per 1k tokens).
- **4-bit.** It changes 30% of spans. Its short-set gain is within noise on
  this subset; its long-set loss (−0.054 contained) is not.

## 4. One shared 0.8B backbone for the tools head and CPM

Both models are LoRAs on the same Qwen3.5-0.8B. `shared_backbone.py` loads
the base once in MLX and wraps the 186 targeted linear layers. Each layer
computes `W x + s · B(A x)` for the active adapter, so switching models is an
attribute write.
- **CPM adapter.** Its PEFT adapter is used as is.
- **Tools-head adapter.** Only the merged checkpoint is local, so
  `extract_lora.py` recovers its adapter as a rank-16 SVD of
  `merged − base`.
  - Coverage: the top 16 singular values hold at least 98.1% of every
    delta's energy.
  - No other tensor changed.
  - The residual (up to 14% relative) is the bf16 rounding of the merged
    weights, and the SVD drops it.

| Shared base | Loaded GB (both models) | Peak GB | Tools: cosine vs fp32 (mean, share ≥ 0.999) | Tools: query s p50, catalog s | Tools: shortlists = fp32 | CPM same spans (wide / long) | CPM pack s p50 (wide / long) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| bf16 | 2.0 | 4.4 | 0.99989, 100% | 0.025, 22–27 | 175/200 | 97.1% / 97.7% | 0.39 / 1.66 |
| **8-bit** | **1.34** | 4.4 | 0.99963, 99.55% | 0.019, 22–28 | 158/200 | 96.2% / 98.6% | 0.42 / 1.75 |
| *(separate merged 8-bit models)* | *1.3 + 1.8* | | *0.99957, ≥ 99.85%* | *0.015, 17–22* | *161/200* | *95.2% / 98.2%* | *0.33 / 1.37* |

- **Parity matches the separate merged models.** The bf16 tools head is
  slightly better than merged bf16, because it carries no merge rounding.
- **Cost.** About 0.8 GB of weights less than two separate copies, but each
  call is 20–40% slower: the unmerged LoRA matmuls run in fp32 (this
  prototype casts them).
- **Remaining work.** Merging per call, or a fused LoRA kernel, would close
  the speed gap. Sharing with the executor is not possible: it is a 2B, a
  different base.

## 5. All three resident: an end-to-end local episode

`e2e_local.py` runs all three models in one process, in this order, for each
case:
1. The tools head embeds the seed's catalog once, then embeds the query and
   picks a live 16-tool shortlist.
2. CPM packs one held-out 4–8k memory document (round-robin over wide-long),
   standing in for the memory-packing step.
3. The executor runs its turns over cmsim, with the prefix cache.

The first 12 cases of each seed (48 cases) were run, with MLX's buffer pool
capped at 1 GB. The executor alone, with the prefix cache, scores 0.901 and
0.912 on these 48 cases.

| Stack (executor / tools / CPM) | Score (48) | Catalog embed, once per seed | Shortlist s | CPM pack s p50 / p95 | Executor turns s p50 / p95 | **End-to-end s p50 / p95** | Resident GB p50 | Peak GB |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 8-bit / 8-bit / 8-bit | 0.901 | 16–21 s | 0.015 | 1.07 / 1.73 | 1.44 / 5.69 | **3.0 / 6.8** | 4.4 | 6.4 |
| **6-bit / 8-bit / 8-bit** | 0.910 | 16–21 s | 0.015 | 1.06 / 1.71 | 1.43 / 6.15 | **2.8 / 7.2** | **3.9** | 5.8 |
| 6-bit / 8-bit / 8-bit, buffer pool capped at 0.25 GB (24 cases) | 0.917 | | | | | 3.1 / 6.2 | 3.9 | **5.2** |

- **Shortlists.** Every live shortlist held the gold tool (48/48), and 40/48
  match the reference file exactly.
- **Loading.** The tools head and CPM load in 1.5 s. The executor takes a few
  more seconds.
- **The 5–6 GB peak is transient.** It comes from one 8k-token CPM forward
  (full-attention scores) and long-prompt prefill. The resident set stays
  under 4.5 GB.

## 6. A 0.8B executor (Lium RTX 5090)

**Training.** The recipe is the same as v3.
- **Data.** v3's SFT data (3,933 per-turn examples, with 4 over 6,144
  tokens dropped).
- **Settings.** `sft_train_torch.py --base qwen3.5-0.8b`: LoRA r16/α32 on
  every allowed target, lr 1e-4, accumulation 4, 2 epochs, 1,966 steps.
- **Hardware and cost.** One Lium RTX 5090 in fp32 with the reference
  gated-delta kernels: 2.5 s/step, 82 min, $0.71 in total.
- **Loss.** Validation loss went from 0.704 to 0.246.

**Scoring.** The adapter is merged with `sft_merge.py --snapshot <0.8B>`
and scored like §1: 200 cases on the t08 shortlists.

| Executor | Disk | Score [95% CI] | Δ vs 2B base [95% CI] | Same score | Call s p50 / p95 | TTFT s p50 / p95 | Episode s p50 / p95 | Prefill tok/s | Decode tok/s | Peak GB |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0.8B bf16 | 1.4 GB | 0.778 [0.72, 0.83] | −0.073 [−0.118, −0.028] | 165/200 | 0.69 / 1.70 | 0.27 / 0.90 | 1.8 / 9.1 | 5,189 | 132 | 3.95 |
| 0.8B 8-bit | 0.78 GB | 0.776 [0.72, 0.83] | −0.076 [−0.122, −0.030] | 165/200 | 0.53 / 1.35 | 0.27 / 0.89 | 1.5 / 7.4 | 5,082 | 219 | 3.46 |
| **0.8B 8-bit + prefix cache** | 0.78 GB | 0.777 [0.72, 0.83] | −0.075 [−0.121, −0.029] | 165/200 | 0.41 / 0.96 | 0.10 / 0.28 | **1.0 / 4.5** | — | 217 | 5.24 |
| *2B 6-bit + prefix cache (§1)* | *1.4 GB* | *0.851* | *−0.001* | | *0.82 / 1.68* | *0.14 / 0.61* | *2.1 / 6.7* | | *120* | *5.25* |

**Findings.**
- **Where it loses.** The losses concentrate in multi-hop `encounter`
  chains: errata, job follow-through, reconciling sources and status triage.
  It needed the forced-final turn 27 times, against 11 for the 2B.
- **It quantizes well.** 8-bit costs nothing.
- **The weight saving is small.** Against the 2B at 6-bit, the 0.8B at 8-bit
  saves only 0.6 GB of weights and halves latency, but gives up 0.074.
- **The peak is not the weights.** The 3.5 GB peak is mostly mlx_lm's
  full-vocabulary prefill logits (2,048 tokens × 248k vocabulary per chunk),
  which the prefix cache's backbone-only prefill avoids. The 5.2 GB
  footprint with the cache is the buffer pool (see §1).
- **Possible levers.** Distillation from the 2B, or more multi-hop data,
  might close the gap. Neither was tried here.

## 7. Recommended profiles

Assumptions:
- **GPU memory.** Metal's recommended working set is about 81% of RAM on this
  64 GB Mac. It is a smaller share on small Macs, which was not measured
  here.
- **Headroom.** Ditto desktop shares memory with macOS and the user's apps.
  The budget below keeps the models' resident set to about a quarter of RAM
  or less.

| Mac | Executor | Tools head + CPM | Expected resident / peak | Notes |
| --- | --- | --- | --- | --- |
| **32–64 GB** | 8-bit + prefix cache | separate merged 8-bit models (or bf16) | 4.4 / 6.4 GB | Measured (§5). bf16 everywhere also fits (about 6–8 GB) and buys nothing. |
| **16 GB** | **6-bit + prefix cache** | shared 8-bit backbone + two LoRAs | ≈ 3.2 / ≈ 5 GB (estimate) | §5's 6-bit stack measured 3.9 / 5.2–5.8 GB with separate models. The shared backbone saves about 0.8 GB more (§4). Cap the MLX buffer pool, keep the tool-vector cache on disk, and cap the CPM document at about 4k tokens per forward pass to trim the peak. |
| **8 GB** | **2B 6-bit + prefix cache** (1.4 GB, 0.851). Fallback: the 0.8B at 8-bit (0.78 GB, 0.777, 2× faster). | tools head on the shared 8-bit backbone; **CPM off device** (it is a cloud shadow today) or 4k-token chunks | ≈ 2.5–3 GB resident (estimate) | Don't use a 4-bit 2B: at 1.0 GB it scores about what the 0.8B does (0.77–0.79). The 0.8B saves only 0.6 GB against the 2B at 6-bit, so it only makes sense if the 2B does not fit or speed matters more than 0.07. Load models on demand and unload the CPM adapter between uses. |

What not to do:
- **No 4-bit anywhere.** The executor loses 0.06–0.08, the tools-head
  vectors drift, and CPM containment drops on long documents.
- **No torch on device.** It is 2× slower than MLX at a higher footprint;
  use MLX for all three.
- **Keep the prefix cache.** It halves episode p95 at no quality cost.

## 8. Caveats

- **A saturated selector.** The tools head is at 1.000 on v18 because the
  prompts name the app. Quantization parity is shown on vectors, not on a
  hard discovery set.
- **cmsim, not production.** Episodes run against cmsim: tool latency is
  near zero, and real tools add network time on top of §5.
- **Some profiles are estimates.** The 16 GB and 8 GB profiles extrapolate
  from measured components on the 64 GB machine. Memory pressure, wired
  limits and thermal throttling on small Macs were not tested. Run §5 on the
  target hardware before committing to a profile.
- **A proxy for CPM in the loop.** The CPM pack in §5 is a fixed held-out
  document per episode, a latency proxy for the memory step. CPM output is
  not wired into the executor's prompt.
- **One run per arm.** There is one run per arm on 200 cases. 5-bit's −0.020
  is not separable from noise.

## Files

| File | Role |
| --- | --- |
| `memfoot.py` | Process footprint and lifetime peak via `proc_pid_rusage` (counts Metal/MPS memory) |
| `local_cm_run.py` | `cm_run.py` with per-call timing and memory, plus `--prefix-cache` |
| `local_table.py` | Executor run tables: score CI, paired Δ, latency and memory |
| `tools_local.py` | Tools head on MLX or torch: catalog and query timing, tools_eval metrics, shortlists, vector parity |
| `merge_cpm.py` | Merges a span_v2 LoRA into its base (HF checkpoint, for `mlx_lm.convert`) |
| `cpm_local.py` | CPM span model on torch (MPS) or MLX: per-pack timing, spans vs reference predictions |
| `extract_lora.py` | Recovers a LoRA from a merged checkpoint by truncated SVD |
| `shared_backbone.py` | Tools head and CPM as two switchable LoRAs on one MLX backbone |
| `e2e_local.py` | All three resident: live shortlist, CPM pack, executor turns, per stage |
| `results/` | The measured data behind every table: `results/README.md` is `local_table.py` over each executor and end-to-end run (the arm name is the run id), and the `*.json` files are the tools-head, CPM and shared-backbone summaries. Per-case vectors, predictions and shortlists are not committed. |

## Reproduce

```bash
P=~/cpm-poc/cm/mlxenv/bin/python               # mlx-lm 0.32.2
R="uv run --project services/cpm-scorer --with mlx-lm==0.32.2 python"
L=docs/research/cpm/local
M=~/cpm-poc/local/models
# convert (executor shown; same for the merged tools head, and CPM after merge_cpm.py)
$P -m mlx_lm convert --hf-path ~/cpm-poc/cm/merged/q2b-v3 --mlx-path $M/q2b-v3-q6 -q --q-bits 6
# executor over cmsim (simulator on :8765), with or without --prefix-cache
$P $L/local_cm_run.py --model mlx --mlx-path $M/q2b-v3-q6 --prefix-cache \
  --shortlist-file ~/cpm-poc/tools/eval/t08-short.json --seeds 42,7,1234,2026 \
  --sim http://127.0.0.1:8765 --out ~/cpm-poc/local/runs/exec-q6-pc.jsonl
python3 -I $L/local_table.py ~/cpm-poc/local/runs/exec-*.jsonl --base ~/cpm-poc/cm/runs/th-t08-mlx-q2b-v3.jsonl
# tools head (torch fp32 reference vectors first)
$R $L/tools_local.py --backend torch --device mps --dtype fp32 --model ~/cpm-poc/tools/merged/t08 \
  --data ~/cpm-poc/tools/data --out ~/cpm-poc/local/runs/tools-fp32.json --vectors-out ~/cpm-poc/local/runs/tools-ref.npz
$R $L/tools_local.py --backend mlx --model $M/t08-q8 --data ~/cpm-poc/tools/data \
  --ref-vectors ~/cpm-poc/local/runs/tools-ref.npz --out ~/cpm-poc/local/runs/tools-mlx-q8.json
# CPM
$R $L/merge_cpm.py --model ~/cpm-poc/span/pods/pod1/runs/r24/final --out $M/cpm-r24-hf
$R $L/cpm_local.py --backend mlx --model $M/cpm-r24-q8 --data ~/cpm-poc/span/data/wide-long.jsonl --stride 3 \
  --ref-preds <r24-wide-long.preds.jsonl> --out ~/cpm-poc/local/runs/cpm-mlx-q8-wide-long.json
# shared backbone and the end-to-end stack
$R $L/extract_lora.py --merged ~/cpm-poc/tools/merged/t08 --out $M/t08-lora.safetensors
$R $L/shared_backbone.py --base $M/base08-q8 --tools-lora $M/t08-lora.safetensors --cpm-lora <r24 final> ...
MLX_CACHE_LIMIT_GB=1 $R $L/e2e_local.py --model mlx --mlx-path $M/q2b-v3-q6 --tools-model $M/t08-q8 \
  --cpm-model $M/cpm-r24-q8 --cpm-data ~/cpm-poc/span/data/wide-long.jsonl --seeds 42,7,1234,2026 --limit 12 \
  --prefix-cache --sim http://127.0.0.1:8765 --out ~/cpm-poc/local/runs/e2e-q6.jsonl
```

Run one GPU job at a time: the Mac mini has kernel-panicked under
concurrent GPU load. Watch `top -l 1 -pid <pid> -stats mem` (RSS hides Metal
memory).
