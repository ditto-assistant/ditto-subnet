# Model Training Competition v1 (`model_training`): Contract & Cross-Subnet Research Synthesis

Status: **build contract, 2026-12-13 (shadow first, 0 bps, non-payable).**

This document specifies the `model_training` track in SN118: a **data + methodology + verified weights** competition where miners submit inert declarative training recipes and curated datasets (`dmt1:<manifest_sha256>`) rather than opaque raw weights or arbitrary training code. Ditto's trusted GPU trainer replays the miner's recipe on top of the season's rolling **King `M`** (or allowlisted base), merges `round_bf16(fp32_king + lora)` so **evaluated == deployed bit-for-bit**, verifies KL drift, recitation/memorization caps, and paired statistical improvement over `King M`, and **publicly releases crowned winners' datasets and recipes** while keeping losing research private.

Admission is gated through **connected Ditto accounts (`ColdkeyDittoLink` / `MinerDittoLink`)** and **Ditto Credits** (leveraging Ditto's managed Bittensor wallets and credit billing), removing the friction of raw TAO fee extrinsics while still preventing spam and compute DoS.

The track ships **in shadow at 0 bps**: `mode` defaults to `"off"`, the track is `KNOWN` but **not** `PAYABLE`, and validators fold it in `SHADOW` (`weight_eligible = False`, `unclaimed_share_to = "memory"`). No emission moves until a reviewed validator release enables payout and an owner explicitly sets a track share.

---

## 1. Cross-Subnet & SN118 Research Synthesis

Before choosing the `model_training` contract, we audited the live designs and failure modes of four production Bittensor training/evaluation subnets alongside SN118's own commit history, `heyditto` CLI workflows, and miner Discord precedents.

| Source | Core Mechanism | What We Adopt in SN118 `model_training` | What We Explicitly Reject / Harden Against |
| --- | --- | --- | --- |
| **Affine SN120 v2** (`affine-batch-v4`) | Miners submit inert JSON batches combining **data + declarative multi-stage recipe** (1–5 ordered SFT/GRPO stages, per-stage LR/steps/warmup/LoRA rank/alpha). Trusted GPU box trains on rolling **King `M`**, evaluates `round_bf16(fp32_king + lora)` bit-exact, enforces KL drift (`0.0014..0.25`) + recitation (`<= 5%`) + rollout dedup (`<= 50%`), crowns via paired SPRT / statistical significance + confirmation, and **publishes crowned winners' data+recipe byte-exact while keeping losers private**. | **Primary architectural blueprint.** Inert declarative multi-stage recipe + pinned JSONL data; rolling King `M` compounding; exact merged `round_bf16` evaluation; KL/recitation/overlap gates; paired `z`-score crown gate; **crowned-only public data+recipe release** so Ditto and the ecosystem compound methodology & data without killing losing miners' R&D moat. | Never trust miner-reported metrics or unverified raw weights alone; never publish losing submissions' private data. |
| **Gradients SN56** (`rayonlabs/G.O.D`) | Miners submit pinned GitHub training-recipe repos; validators run them on identical hardware/tasks; head-to-head Boss round (5/7 wins); winning recipes open-sourced; entry fee spam gate; strict Apache/MIT license + obfuscation check. | Strict `apache-2.0`/`mit` license enforcement; identical pinned `gpu_sku` per season; head-to-head comparison against incumbent King; spam-gating admission fee; open-sourcing winners' methodology. | **No arbitrary Python/GitHub training scripts.** Executing untrusted `train.py` opens RCE, obfuscated benchmark-emulation, and supply-chain attacks. Declarative JSON recipes eliminate the RCE/obfuscation surface entirely. |
| **Templar / Crusades SN3** (`one-covenant/crusades`) | Pivoted from decentralized gradient averaging (Covenant-72B) to timelock commit-reveal (`set_reveal_commitment`) of training artifacts scored in isolated containers. | Commit-before-reveal priority (`dmt1:<manifest_sha256>` committed on-chain while repo is private) so earlier commitment block owns priority and stops front-running when repos open. | No decentralized gradient averaging (network/straggler/Byzantine overhead); trusted deterministic single-node replay on pinned hardware gives exact reproducibility. |
| **Score SN44** (`score-vision`) & **Teutonic** | Verifiable domain-specific scoring against real operational media/tasks with tight latency & quality checks rather than static public benchmarks. | Pair public DittoBench v19+ `cmsim` evaluation with a **permanently private frozen-replay real-account holdout** (derived from sanitized real user/operator tool & memory episodes) so benchmark overfitting fails the crown gate. | Never let a static public eval be the sole crown criterion; rotate public seeds every season and keep the real-world holdout private. |
| **SN118 Commit History & Discord Precedents** (`#3680`, `#3724–#3752`, `november-16-released-sibling-copy-backfill`, `october-29-unmodified-fork`, `october-30-crown-churn`) | 10 hard-won lessons from running SN118 live: global lock storms, holding DB txns over I/O, hot-table migrations, JS `2^53` integer precision, copy-hold false positives from incomplete release indexes, unmodified forks, crown churn on unshared seeds, credit-cap accounting, coldkey-swap guards on Ditto links, and Backroom visibility. | Every single lesson baked in from Day 1 (§8): narrow advisory locks, 2-tx screening leases, 7 cold tables (zero hot tables), `seed_strings` alongside `uint64` seeds, canonical dataset+recipe hashes, index ALL crowned releases for provenance, shared-seed + pinned-`gpu_sku` paired King evaluation, fail-closed `ColdkeyDittoLink`/`MinerDittoLink` coldkey-swap check, commit-before-send credit charges, full 10-tool Backroom MCP surface. | Zero hot-table DDL locks; zero silent truncation of fault details; zero `extra="forbid"` wire models; zero miner rejection on host/scorer `infra` faults. |

### Why Data + Methodology Beats Weights-Only for Ditto

1. **Future-base transferability:** When Qwen4 or a new 2B/4B base drops next quarter, raw LoRA weights for `Qwen3.5-2B` are obsolete on day 1. Crowned **curated datasets + multi-stage SFT/DPO/GRPO recipes** immediately re-train onto the new base in under an hour.
2. **Compounding data flywheel:** Every crowned season appends high-signal verified trajectories and preference pairs to Ditto's open corpus (while losing experiments remain private to their authors).
3. **Zero weight-laundering / hidden-eval leakage:** Because the trusted GPU box trains the candidate from `King M` using *only* the submitted dataset and declarative recipe, a miner cannot secretly train on leaked eval answers and upload opaque weights.
4. **Multi-role extensibility:** The exact same contract scales cleanly from **Code Mode Executor (`qwen3.5-2b`)** to **Long-Context CPM (`qwen3.5-0.8b` / `2b`)**, **DocPointer**, and **Tools Head** simply by allowlisting new `target_role` + `base_id` entries.

---

## 2. Artifact Contract (contract)

### 2.1 Target Roles & Allowlisted Bases

| `base_id` | `target_role` | Hugging Face / Hippius Repo | Pinned Revision | Parameters |
| --- | --- | --- | --- | --- |
| `qwen3.5-2b` | `executor` | `Qwen/Qwen3.5-2B` | `15852e8c163646a192a3572f9f7b7a05a170e1c9` | 2.27B |
| `qwen3.5-0.8b` | `cpm` | `Qwen/Qwen3.5-0.8B` | `2fc06364715b967f1860aea9cf38778875588b17` | 0.87B |

- Every allowlisted base is Apache-2.0.
- The allowlist lives in Platform settings (`ModelTrainingSettings.base_allowlist`).
- A season tracks a rolling `king_submission_id` (nullable; `null` means season 1 starts from the unmodified allowlisted base).

### 2.2 Submission Kinds

- **`recipe_data` (primary, recommended):** `training-manifest.json` + `recipe.json` + one or more `data/*.jsonl` files. The trusted GPU trainer replays `recipe.json` on `data/*.jsonl` starting from the season's `King M` (or allowlisted base) and evaluates `round_bf16(fp32_king + lora)`.
- **`recipe_data_weights` (submitted adapter):** Same `recipe.json` + `data/*.jsonl` plus the miner-trained LoRA (`adapter_config.json`, `adapter_model.safetensors` at the repo root). With both verification lanes off (the shipped default) it is retrained like `recipe_data`. With Lane 1 or Lane 2 on, the submitted adapter is evaluated first and verified only as section 9 requires, so the platform no longer pays for a second training run on every submission.
- **Strict static safety:**
  - Allowed file types: `.json`, `.jsonl`, and (for `recipe_data_weights` only) `.safetensors`.
  - Zero executable or pickle formats anywhere in the repo (`.py`, `.pyc`, `.so`, `.pkl`, `.bin`, `.pt`, `.pth`, `.ckpt`, `.npy`, `.npz`, `.h5`, `.sh`, etc.).
  - `license` must be `apache-2.0` or `mit`.
  - Total dataset bytes ≤ `max_dataset_bytes` (default `512 MiB`); total examples across stages ≤ `max_examples` (default `50,000`).

### 2.3 Declarative Recipe Schema (`recipe.json`)

```json
{
  "schema": "ditto-training-recipe-v1",
  "target_role": "executor",
  "base_id": "qwen3.5-2b",
  "parent_king_id": "base",
  "stages": [
    {
      "name": "real-account-sft",
      "method": "sft",
      "dataset_file": "data/sft_train.jsonl",
      "steps": 400,
      "learning_rate": 5e-5,
      "warmup_ratio": 0.05,
      "lr_schedule": "cosine",
      "batch_size": 16,
      "max_seq_len": 6144,
      "lora_rank": 32,
      "lora_alpha": 64,
      "lora_dropout": 0.05,
      "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
      "loss_weighting": "assistant_only",
      "kl_coef": 0.0,
      "beta": 0.1,
      "seed": 42
    }
  ],
  "methodology_notes": "Multi-turn Code Mode trajectories grounded in synthetic + verified tool sandboxes with error-recovery filtering."
}
```

- `stages`: 1 to 5 ordered stages (`sft`, `dpo`, or `grpo`).
- Every stage's `dataset_file` must be listed in `training-manifest.json`'s `files[]` with exact byte length and SHA-256.
- `steps` bounded by `max_total_steps` across all stages (default `2,000`), `lora_rank <= max_lora_rank` (default `64`), `max_seq_len <= max_seq_len` (default `16,384` for executor, extensible up to `131,072` for long-context CPM).
- Every stage's `target_modules` must be a subset of the allowlisted base's `lora_target_modules`.

### 2.4 Manifest (`training-manifest.json`, repo root)

```json
{
  "schema": "ditto-model-training-manifest-v1",
  "track": "model_training",
  "target_role": "executor",
  "base_id": "qwen3.5-2b",
  "kind": "recipe_data",
  "recipe_file": "recipe.json",
  "files": [
    {"path": "recipe.json", "sha256": "<hex>", "bytes": 1024},
    {"path": "data/sft_train.jsonl", "sha256": "<hex>", "bytes": 4812345}
  ],
  "license": "apache-2.0",
  "data_provenance_attestation": "All examples generated via DittoBench v19 simulator and synthetic tool sandboxes; zero private user data."
}
```

- `manifest_sha256` is the SHA-256 of the exact raw bytes of `training-manifest.json`.
- On-chain commitment: `dmt1:<manifest_sha256>` via `Commitments.set_commitment` while the repo is still private.
- Submission signature payload (`ditto-model-training-v1`):
  `ditto-model-training-v1:{hotkey}:{hf_repo}:{revision}:{manifest_sha256}:{ts}:{nonce}`

### 2.5 Canonical Digests & Anti-Copy Rules

During static screening, Platform computes three order/formatting-invariant digests:

1. **`canonical_recipe_sha256`**: SHA-256 of the normalized `recipe.json` (sorted keys, stripped whitespace, normalized stage list excluding `methodology_notes`).
2. **`canonical_dataset_sha256`**: Each JSONL example across all stage datasets is canonically serialized (`json.dumps(obj, sort_keys=True, separators=(",", ":"))`) and hashed; the sorted list of unique example hashes is hashed into `canonical_dataset_sha256`. Immune to line shuffling, blank lines, or key reordering.
3. **`canonical_bundle_sha256`**: `sha256(canonical_recipe_sha256 + ":" + canonical_dataset_sha256)`.

Duplicate and unmodified-fork enforcement:
- Priority is `(commitment_block, created_at, str(submission_id))` (earlier `commitment_block` wins even if screened second).
- Exact duplicate `canonical_bundle_sha256` from a later commitment is rejected as `duplicate_bundle`.
- Exact duplicate `canonical_dataset_sha256` with identical `canonical_recipe_sha256` to a previously crowned public release is rejected as `unmodified_fork` (a fork of a released winner must carry a non-empty substantive dataset or recipe delta).
- Near-duplicate dataset Jaccard/containment overlap (`dataset_overlap_ratio > max_dataset_overlap`, default `0.85`) against an earlier *unreleased* submission from another hotkey is rejected as `dataset_copy`. Overlap explained by a previously crowned public release is excluded from the copy penalty (preventing the SN118 Nov-16 public-release false-positive bug).

---

## 3. Connected Ditto Account & Ditto Credits Admission

1. **Managed Wallet & Identity Binding:**
   - Miners link their Bittensor coldkey or hotkey to their Ditto account via the existing `ColdkeyDittoLink` / `MinerDittoLink` OIDC + PKCE consent flow (`#3680`, `#3732`, `#3733`), including the fail-closed coldkey-swap guard (`resolve_ditto_account_for_hotkey`).
   - When `settings.require_ditto_account_link` is `True` (default `True`), `POST /api/v1/model-training/submissions` resolves the active Ditto account (`ditto_user_id` + link source) and refuses unlinked hotkeys with `403` and an actionable link URL.
2. **Ditto Credits Admission Fee (Spam Gate, Refundable on Infra Fault):**
   - `settings.admission_fee_mode`: `"off"` (shipped shadow default) or `"ditto_credits"`.
   - `settings.admission_fee_microusd`: integer micro-USD (default `2_000_000` = $2.00; capped at `100_000_000` = $100.00).
   - Every charge is persisted in `model_training_credit_charges` with a deterministic `idempotency_key` (`mtrain-fee:{submission_id}`) **committed as `pending` before any outbound billing call** (same commit-before-send & `uncertain` reconciliation discipline as `bounty_credits.py`).
   - Live billing is guarded behind `DITTO_MODEL_TRAINING_CREDITS_ENABLED` + `DITTO_MODEL_TRAINING_CREDITS_CHARGE_URL` + `DITTO_MODEL_TRAINING_CREDITS_API_TOKEN`; while unconfigured, `admission_fee_mode="ditto_credits"` refuses with `422` on settings write and `503` on submit (fail closed).
   - If a submission's run terminates due to scorer `infra` fault (never miner fault), its credit charge is marked `refund_pending` so miners never pay for Platform/GPU outages.

---

## 4. Seasons, Paired King `M` Evaluation & Crown Gate

### 4.1 Commit-Then-Open Seasons

- Seasons rotate every `season_days` (default `7` days) or on operator-confirmed `ROTATE MODEL TRAINING SEASON`.
- Opening a season reads the finalized chain head `(open_block, open_block_hash)` **outside** any DB transaction, generates a 32-byte server `season_secret` stored with its public commitment `sha256("dmt-season-commit:" || season || ":" || secret)`, and derives `SEEDS_PER_SEASON = 3` deterministic `uint64` public eval seeds:
  `seed_k = uint64(sha256("dmt-season:{season}:{k}:{open_block_hash}")[:8])`
- Both `seeds: list[int]` and `seed_strings: list[str]` are served on every season view (JS `2^53 - 1` safety).
- First result posted in a season pins `season.gpu_sku`; any scorer reporting a different `gpu_sku` is rejected with `409` so every candidate and the King reference run on identical hardware.

### 4.2 Scoring & Paired Crown Gate (Affine SN120 v2 + SN118)

Every season first runs a **reference evaluation** of the current **King `M`** (or allowlisted base if no King yet) on the season's exact public seeds + private frozen-replay holdout.

For each screened submission, the trusted GPU trainer:
1. Replays `recipe.json` on `data/*.jsonl` starting from `King M` (`fp32` master weights).
2. Merges `round_bf16(fp32_king + lora)` so the evaluated weights equal the exact deployable artifact bit-for-bit.
3. Measures safety & anti-gaming metrics:
   - `kl_tok`: mean per-token KL divergence vs `King M` on calibration prompts (must satisfy `min_kl_tok <= kl_tok <= max_kl_tok`, default `[0.0014, 0.25]` — rejects no-op copies and collapsed models).
   - `recitation_share`: fraction of eval outputs exhibiting verbatim training-set memorization/recitation (must satisfy `recitation_share <= max_recitation_share`, default `0.05`).
   - `public_score`: composite on DittoBench v19+ `cmsim` across the season's 3 public seeds.
   - `holdout_score`: composite on the permanently private frozen-replay real-account holdout.
   - `score`: weighted composite `0.50 * public_score + 0.50 * holdout_score`.
   - `paired_z`: paired z-statistic over per-task score deltas `(candidate_i - king_i)` across shared tasks.
4. **Eligibility & Crowning:**
   - A scored submission is `eligible` iff:
     - `kl_tok` is within `[min_kl_tok, max_kl_tok]`,
     - `recitation_share <= max_recitation_share`,
     - `score >= king_score + crown_margin` (default `crown_margin = 0.015`), and
     - `paired_z >= min_crown_z` (default `min_crown_z = 1.96`).
   - The highest-scoring eligible submission in the season (tie-break: `commitment_block` ascending, then `submission_id` ascending) is **crowned** when the season closes (or promoted as provisional leader on the board), advancing `King M -> M'` for the next season.

---

## 5. Crowned-Only Public Data & Methodology Release

- **Losing / non-crowned submissions remain private** (`release_status = "private"`). Platform never exposes a non-crowned submission's dataset URL or raw recipe contents on public endpoints, protecting miners' research investment.
- **Crowned winners are scheduled for public release:**
  - `release_status = "embargoed"` with `release_at = crowned_at + embargo_hours` (default `24` hours).
  - Once `now >= release_at`, the background loop stamps `released_at` monotonically (`release_status = "released"`) and exposes the winner's `hf_repo`, `revision`, `recipe`, `canonical_recipe_sha256`, `canonical_dataset_sha256`, and `methodology_notes` on `GET /api/v1/model-training/releases`.
  - Once stamped, `released_at` is permanent regardless of later policy changes, and every released bundle is indexed into the public provenance set so future miners can build directly on top of prior winners without triggering false-positive copy rejections.

---

## 6. Platform Tables, Endpoints & Backroom Surface

### 6.1 Seven Cold Tables (Zero Hot Tables Touched)

1. `model_training_settings_revisions` — append-only whole-object CAS revisions (`UNIQUE(scope, parent_revision)`).
2. `model_training_submissions` — signed, committed recipe+data submissions with linked `ditto_user_id`, canonical recipe/dataset/bundle SHA-256s, screening lease/attempts, and crowned-only release state (`private|embargoed|released`).
3. `model_training_seasons` — at most one open season (`closed_at IS NULL` partial unique index), `open_block_hash`, `seeds`, `king_submission_id`, `king_scores`, `gpu_sku`, `settings_revision`.
4. `model_training_runs` — queued/leased/scored/failed/abandoned training+eval runs (`reference` runs first), scores, `kl_tok`, `recitation_share`, `paired_z`, `components`, `per_seed`, `fault`.
5. `model_training_credit_charges` — commit-before-send Ditto Credits fee ledger (`pending|charged|refund_pending|refunded|failed|uncertain`), unique `idempotency_key`.
6. `model_training_scorer_heartbeats` — live trainer/scorer fleet visibility (`scorer_id`, `scorer_version`, `gpu_sku`, `last_poll`, `last_seen_at`).
7. `model_training_operator_actions` — append-only audit log (`rotate_season|rescore|reject|crown`).

### 6.2 Endpoints

- **Public & Miner (`/api/v1/model-training`):**
  - `GET /upload-terms` — active bases, mode, credit fee policy, cooldown, limits.
  - `POST /submissions` — signed `ditto-model-training-v1` submit with `dmt1:` commitment + linked Ditto account check.
  - `GET /submissions` — miner/public status listing (hides private recipe/dataset details for non-crowned submissions).
  - `GET /board` — open season rankings, King baseline, eligibility, and paired deltas.
  - `GET /seasons` — season history.
  - `GET /releases` — public library of crowned winners' datasets and methodologies.
- **Trusted Trainer/Scorer (`/api/v1/model-training-scorer`):**
  - Bearer token `DITTO_MODEL_TRAINING_SCORER_TOKEN` (constant-time, unset → `503`).
  - `GET /work`, `POST /results`, `POST /fault`, `GET /reference-work`.
- **Validator Ledger (`/api/v1/scoring/model-training-ledger`):**
  - Guarded by `_authorize_ledger_request`, `Cache-Control: no-store`.
- **Admin & Backroom MCP (`/api/v1/admin/model-training` + 10 Backroom MCP tools):**
  - Read (`backroom:read`): `get_model_training_settings`, `list_model_training_submissions`, `get_model_training_submission`, `get_model_training_run`, `get_model_training_board`, `get_model_training_scorer`.
  - Write (`backroom:write`, CAS + exact confirmation + audited reason): `set_model_training_settings`, `rescore_model_training_submission`, `reject_model_training_submission`, `rotate_model_training_season`.

---

## 7. Validator Shadow Integration

- Registered in `ditto/validator/tracks.py` as `TRACK_MODEL_TRAINING = "model_training"`, `state = TrackState.SHADOW`, `emission_share_bps = 0`, `weight_eligible = False`, `unclaimed_share_to = TRACK_MEMORY`.
- Added to Platform `KNOWN_TRACKS` (NOT `PAYABLE_TRACKS`), so any attempt to assign nonzero emission bps fails with `422`.
- While effective bps == 0, any ledger read failure folds safely to `{}` without disturbing the memory track or aborting `put_weights`.
- `compute_model_training_weights` ranks eligible positive-score entries by `(score desc, commitment_block asc, submission_id asc)`, dedupes to one slot per hotkey, and never raises on malformed inputs.

---

## 8. Baked-In SN118 Guardrails Checklist

1. **Forward-compatible JSON everywhere:** `ConfigDict(extra="ignore")` on every Pydantic wire model; loose `mode: str` and unvalidated `rank_shares` on validator ledger model.
2. **Zero hot-table locks:** 7 brand-new cold tables only.
3. **Zero DB txns across I/O:** explicit rollback before chain RPCs, 2-tx screening claim/apply, commit-before-send credit charges.
4. **Narrow advisory locks:** per-hotkey (`model-training-upload:{hotkey}`), per-bundle (`model-training-bundle:{sha}`), and season rotation only — never a global lock.
5. **Host fault isolation:** `infra` faults re-queue up to `max_attempts` and trigger credit refund, never rejecting the miner.
6. **Public provenance completeness:** copy checks exclude overlap explained by *any* previously crowned public release, not just current leaders.
7. **JS integer safety:** `seed_strings` alongside `uint64` `seeds`; credit caps stay well below `2^53 - 1`.
8. **Never expose `lease_id`** on any public or admin endpoint.
9. **Backroom visibility from day 1:** full read/write MCP coverage including `loop_running`, `loop_last_error`, credit charges, screening lease/attempts, and per-run KL/recitation/paired-z diagnostics.
10. **Strict shadow default:** empty or corrupt settings resolve to `mode="off"`, changing zero live behavior on deploy.

---

## 9. Verification Lanes: Eliminating Duplicate GPU Spend (DITTO-3938)

Status: **build contract, 2026-12-13; every setting below is off by default.**

Retraining every `recipe_data_weights` submission spends GPU twice: once by the miner, once by Platform. Two optional lanes remove that second run without trusting miner-reported weights. `recipe_data` is unchanged: it is always retrained, and a lane that is switched off, or an adapter trained on a stale King, falls back to that retrain, so no submission is stranded.

### 9.1 Run work kinds and verification state

`model_training_runs.work_kind` says what a lease asks the GPU box to do:

| `work_kind` | Trainer does | Reports to |
| --- | --- | --- |
| `train_and_eval` | Replay the recipe from King `M`, merge, evaluate (v1 behavior). | `POST /results` |
| `eval_only` | Load the submitted adapter, merge onto King `M`, evaluate. Also used for King reference runs. | `POST /results` with `evaluated_weights_sha256` |
| `verify_spot_check` | Replay the leased Proof-of-Learning segments and compare trajectories. | `POST /spot-check-results` |
| `verify_full_retrain` | Retrain from the recipe and data, evaluate, and measure probe-batch KL against the submitted adapter. | `POST /results` with `probe_kl_tok` |

Each submission carries `verification_lane` (`retrain`, `optimistic`, `attested`) and `verification_status` (`not_required`, `pending`, `verified`, `skipped`, `failed`). **Only `not_required` and `verified` can be crowned**; the board, the season leader, the validator ledger and every summary apply this gate. An `eval_only` lease waits until the season's King reference score exists, so the eval-first decision is never taken against a missing baseline.

### 9.2 Lane 1: optimistic eval-first verification

Enabled by `optimistic_eval_enabled`. For a `recipe_data_weights` submission whose `recipe.parent_king_id` names the current King:

1. **Evaluate first.** An `eval_only` run scores the submitted adapter. The scorer must echo `evaluated_weights_sha256 = file_set_sha256({adapter_config.json, adapter_model.safetensors})`, which Platform checks against the pinned manifest.
2. **Decide.** If the result does not clear the crown gate (section 4.2) and the audit lottery does not select it, the submission finishes `scored` with `verification_status = skipped`. It cost one evaluation and **$0 of training GPU**.
3. **Verify candidates and audits.** A crown candidate, or a submission drawn by the audit lottery, gets a verification run chosen by `verification_mode`:
   - `spot_check_then_full_crown` (default): spot-check first; a crown candidate that passes is then retrained in full, so the weights that can be crowned are always Platform-produced. An audited non-candidate that passes is `verified` after the spot-check alone.
   - `spot_check_only`: a passing spot-check verifies.
   - `full_retrain`: always retrain.
   Without a usable checkpoint chain, spot-check modes fall back to the full retrain.
4. **Reproducibility gate.** A full retrain passes when `|score_retrained - score_submitted| <= repro_score_tolerance` (default `0.02`) and `probe_kl_tok <= repro_max_kl_tok` (default `0.02`). A spot-check passes when every replayed segment has `cosine >= pol_min_cosine` (`0.98`), `rel_l2 <= pol_max_rel_l2` (`0.10`) and `loss_delta <= pol_max_loss_delta` (`0.10`). On a pass, a retrain run becomes the submission's latest scored run, so the board ranks the Platform-retrained score.
5. **Anti-cheat penalty.** A mismatch, or a miner fault (`invalid_checkpoint`, `invalid_weights`) during verification, rejects the submission as `reproducibility_mismatch: ...`. Its admission fee stays charged (unlike an `infra` fault, this one is the miner's doing), and a row in the cold `model_training_penalties` table puts the hotkey **and its owner coldkey** on cooldown for `fraud_cooldown_seconds` (default 30 days). Submission admission refuses either key with `403` until then.

**Audit lottery.** `audit_draw = uint64(sha256("dmt-audit:{season}:{submission_id}:{season_secret}")[:8]) / 2^64`, selected iff `audit_draw < audit_sample_rate` (default `0.05`). `season_secret` is the 32-byte value behind the season's published `secret_commitment`. It is stored server-side and served on season views (`revealed_secret`) only after the season closes. A miner cannot predict the draw before submitting, and anyone can recompute it afterwards. Seasons opened before this change have no stored secret and draw from the OS CSPRNG instead.

### 9.3 Proof-of-Learning checkpoint chain

`training-manifest.json` may commit an ordered chain for `recipe_data_weights`:

```json
"checkpoints": {
  "every_n_steps": 50,
  "entries": [
    {"step": 50, "stage": "sft-exec", "path": "ckpt/step-50.safetensors", "sha256": "<hex>", "loss": 1.41, "data_seed": 42, "batch_offset": 800},
    {"step": 100, "stage": "sft-exec", "path": "ckpt/step-100.safetensors", "sha256": "<hex>", "loss": 1.12, "data_seed": 42, "batch_offset": 1600},
    {"step": 150, "stage": "sft-exec", "path": "adapter_model.safetensors", "sha256": "<hex>", "loss": 0.93, "data_seed": 42, "batch_offset": 2400}
  ]
}
```

Rules: 1 to 32 entries, strictly increasing steps, no gap larger than `every_n_steps`, every path listed in `files[]` with the same SHA-256, the last entry is the submitted `adapter_model.safetensors` at the recipe's total step count, and every `stage` names a recipe stage. Platform checks all of these at screening.

A `verify_spot_check` lease carries `verification.segments`: up to `pol_segments` (default 3) consecutive checkpoint pairs no longer than `pol_max_segment_steps` (default 100). They are picked by `sha256("dmt-pol:{season}:{submission_id}:{season_secret}:{attempt}")`. The first segment may start at step 0 (a fresh LoRA on the King, `start_path = null`). The scorer loads `start_path`, replays steps `start_step+1 .. end_step` with the recipe's deterministic data order, compares the result with `end_path`, and reports `cosine`, `rel_l2`, `loss_delta` and optionally `kl_tok` per segment. The results must cover exactly the leased segments.

### 9.4 Lane 2: attested hosted training sandboxes (1.0x GPU)

Enabled by `attested_sandbox_enabled`. Turning it on requires at least one `attestation_public_keys` entry and one `attestation_image_allowlist` digest. A miner trains **once** inside Ditto's training control plane (`backend/pkg/services/trainingattest`): it launches an allowlisted, network-isolated trainer image with the miner's pinned recipe and data, hashes every input it hands in and every adapter byte it streams out, and signs a receipt with the platform Ed25519 key. The key is loaded from the environment or Secret Manager, and the signer fails closed without it. The miner publishes the returned adapter files unchanged and embeds the envelope in the manifest:

```json
"attestation": {
  "receipt": {
    "schema": "ditto-training-attestation-v1",
    "issuer": "ditto-compute-router", "kid": "dta-2026-12", "run_id": "dta-<uuid>",
    "hotkey": "<miner ss58>", "issued_at": 1765600000, "expires_at": 1766204800,
    "container_image_digest": "sha256:<hex>", "gpu_sku": "NVIDIA H200",
    "base_id": "qwen3.5-2b", "base_revision": "<40 hex>", "parent_king_id": "base",
    "recipe_sha256": "<hex>", "dataset_sha256": "<hex>",
    "adapter_config_sha256": "<hex>", "adapter_model_sha256": "<hex>", "weights_sha256": "<hex>",
    "network_isolated": true, "trainer_version": "dta-trainer/1.0.0",
    "total_steps": 150, "wall_seconds": 1834
  },
  "signature": "<128 hex Ed25519>"
}
```

- **Signed bytes:** `b"ditto-training-attestation-v1\n" + canonical_json(receipt)`, where canonical JSON is the raw receipt object with sorted keys and no whitespace. The receipt must be flat, with ASCII strings in `[A-Za-z0-9 ._:/@+=-]`, integers within `±(2^53-1)`, and booleans. Under those limits Go `encoding/json` and Python `json.dumps(..., ensure_ascii=True)` produce identical bytes. A shared golden vector (fixed seed and receipt, expected signature) is asserted in both repositories. A field a verifier does not know is still covered by the signature but never trusted.
- **Digests:** `recipe_sha256` and the adapter digests are raw-file SHA-256s. `dataset_sha256` and `weights_sha256` are `file_set_sha256`: SHA-256 over sorted `path\tsha256\n` lines. Raw-byte digests are used instead of the canonical recipe/dataset digests (section 2.5) because canonical JSON of floats and non-ASCII text differs between Go and Python. Raw digests bind the same bytes, because screening verifies every manifest digest against the pinned revision before the canonical digests are derived from those bytes.
- **Platform checks:** the signature against a trusted `kid` whose `issuer` matches and whose optional `not_after` is not before `issued_at`; image digest allowlisted; `network_isolated` true; `hotkey` equal to the submitter; validity window (`issued_at - 300s <= submitted_at <= expires_at`); base and revision; `parent_king_id` and `total_steps` equal to the recipe; every digest equal to the pinned manifest. Signature, hotkey and expiry are checked at `POST /submissions` (fail fast with `422`); the full binding is checked at screening.
- **Replay protection:** `model_training_submissions.attestation_run_id` has a partial unique index. A `run_id` backs at most one submission, even after that submission is rejected or superseded (`attestation_replay`).
- **When valid:** the submission is `attested`, `verification_status = verified`, and its only run is `eval_only`. It can be crowned directly on the paired King `M` gate. A receipt checked while Lane 2 is off is not trusted, and the adapter is handled under Lane 1 or the retrain fallback instead.

### 9.5 Threat model

| Attack | Defense |
| --- | --- |
| Train on leaked eval answers, submit those weights, declare a clean dataset | Crown candidates are always verified. A retrain on the declared data cannot reproduce the leaked gain (score delta and probe KL), and a PoL replay of committed segments diverges. The mismatch costs the fee and a 30-day hotkey+coldkey cooldown. |
| Submit weak weights to dodge verification, then swap them in later | The manifest SHA-256 is committed on chain (`dmt1:`) and the scorer must echo the evaluated adapter digest; a different adapter is a different submission. |
| Fabricate a checkpoint chain | Segments are chosen from a secret revealed only after the season, so every committed gap must be honest. With `k` of `n` gaps forged, a spot-check misses all of them with probability `C(n-k, s) / C(n, s)` for `s` sampled segments. Crown candidates also get a full retrain under the default mode. |
| Predict or grind the audit lottery | The draw is keyed on a server secret committed at season open; neither resubmitting nor choosing a submission time changes the outcome a miner can see in advance. |
| Forge or reuse a sandbox receipt | Ed25519 over the canonical receipt with keys from settings (rotation by `kid`, retirement by `not_after`); the receipt binds the hotkey, every input and output digest, the image and the base. A `run_id` is single-use. |
| Escape the sandbox during training (fetch leaked data) | The control plane launches only allowlisted image digests with networking disabled and refuses to sign unless the provider reports isolation. Inputs are fixed by the control plane, not the sandbox. |
| Steal the signing key | It never enters a sandbox or a miner-visible payload; it is loaded from Secret Manager in the backend process only. Rotation is a new `kid` in Backroom settings followed by `not_after` on the old one. |

**Expected GPU spend per submission** (one training run = 1.0, one evaluation = `e`, typically `e` is about 0.05 to 0.1 of a training run): v1 retrain lane `1 + e`. Lane 1: `e + (p_candidate + (1 - p_candidate) * audit_sample_rate) * v`, where `v` is about `0.1` for a 3-segment spot-check of a 1,500-step run (plus `1 + e` for a candidate's crown retrain). With 10% candidates and a 5% audit that is about `e + 0.15 * 0.1 + 0.1 * (1 + e)`, roughly 0.2 instead of 1.05. Lane 2: `e` (true 1.0x end to end: the miner's one training run is the only one).

### 9.6 Settings (all in `ModelTrainingSettings`, Backroom-visible)

`optimistic_eval_enabled` (false), `verification_mode` (`spot_check_then_full_crown`), `audit_sample_rate` (0.05), `repro_score_tolerance` (0.02), `repro_max_kl_tok` (0.02), `pol_segments` (3), `pol_max_segment_steps` (100), `pol_min_cosine` (0.98), `pol_max_rel_l2` (0.10), `pol_max_loss_delta` (0.10), `fraud_cooldown_seconds` (2,592,000), `attested_sandbox_enabled` (false), `attestation_public_keys` ([]), `attestation_image_allowlist` ([]). Settings revisions written before this change parse with both lanes off.

### 9.7 Schema (migration `9e3d5b7a1c42`, cold tables only)

- `model_training_submissions`: `coldkey`, `verification_lane`, `verification_status`, `audit_selected`, `attestation_run_id` (partial unique index).
- `model_training_seasons`: `secret` (revealed after close).
- `model_training_runs`: `work_kind`, `verification` (JSONB), status `verified` for finished spot-check runs.
- New `model_training_penalties` (hotkey, coldkey, submission, reason, until).

### 9.8 Not yet live

The trusted GPU scorer that executes `eval_only`, `verify_spot_check` and `verify_full_retrain` leases is outside this repository. Lane 1 stays off until it implements these work kinds. Lane 2 stays off until the backend runner has a Lium / Compute Router GPU sandbox adapter, the platform signing key is provisioned in Secret Manager, and its public key and the trainer image digest are added in Backroom.
