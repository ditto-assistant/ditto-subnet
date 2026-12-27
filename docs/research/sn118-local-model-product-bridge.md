# SN118 Local-Model Product Bridge: From Winning Open Weights to `ditto-harness` and `ditto-app`

Status: **engineering bridge contract (DITTO-3569 / Epic DITTO-3566, 2026-12-04).**
Additive specification only — nothing here alters live SN118 scoring, weights,
validator protocol, or `infra/` state.

Cross-references:
- [SN118 model competition memo](sn118-model-competition.md) (Part 0 decisions, Part I CPM architecture, Part II mechanism)
- [CPM competition v1 build contract](cpm/competition-v1.md) (`cpm-manifest.json`, `dcpm1:<manifest_sha256>`, Ditto HF mirror)
- [Local Ditto on a Mac measurements](cpm/local/README.md) (MLX/torch quantization parity, resident/peak memory profiles, latency)
- `ditto-harness` contract implementation: `crates/harness/src/local_models/` and `schemas/local-model-manifest.v1.schema.json`

---

## 1. Purpose and Scope

Bittensor SN118's `model_context` competition trains small, permissive
open-weight models (starting with 0.8B–2B Context-Packet Models / rerankers /
extractors, scaling to local task and chat models) whose weights become public
immediately after on-chain commitment and screening
([sn118-model-competition.md §R3.2](sn118-model-competition.md#r32-open-weights-public-at-submit)).

This document specifies the **product bridge** that turns an SN118 winning
submission (`safetensors` + `cpm-manifest.json`) into a checksum-verified,
hardware-tiered `LocalModelManifest` (`ditto-local-model-manifest-v1`) that
drops directly into `ditto-harness`, `@ditto/harness-node`, and `ditto-app`
personal nodes (Mac Mini / MacBook first, mobile NPU later) with **zero code
changes**.

---

## 2. Schema Bridge: SN118 `cpm-manifest.json` → `ditto-harness` `LocalModelManifest`

SN118 miners submit `cpm-manifest.json` (`ditto-cpm-manifest-v1`,
[competition-v1.md §2.3](cpm/competition-v1.md#23-manifest-cpm-manifestjson-repo-root))
describing unquantized `safetensors` weights (LoRA or full fine-tune). Once an
epoch's winning model passes promotion gating (§6), the release pipeline emits
one or more quantized runtime artifacts and one `LocalModelManifest` JSON file
per target format/quantization (`ditto-local-model-manifest-v1`, canonical JSON
Schema at `ditto-harness/schemas/local-model-manifest.v1.schema.json`).

### 2.1 Field Mapping

| `LocalModelManifest` field (`ditto-harness`) | Type / Constraint | Source in SN118 (`competition-v1.md`) | Purpose at Local Runtime |
| --- | --- | --- | --- |
| `schema_version` | `"ditto-local-model-manifest-v1"` | Fixed contract version | Fail-fast schema version guard |
| `model_id` | Stable ASCII slug (`1..=160`, no whitespace/`..`) | Derived: `ditto-sn118/<role>-<base_id>-e<epoch>-<quant>` | Display, logging, and default served model tag |
| `sn118_epoch` | `u64` (`0` for reference baselines) | `model_context_seasons.season` / winning epoch | Provenance and rollback pinning |
| `hf_repo` | `owner/name` (no scheme) | Ditto HF mirror `<ditto-org>/<base_id>-<hotkey[:8]>-<manifest_sha256[:8]>` (§6.4) | Public open-weight mirror source |
| `revision` | **40-char lowercase hex Git SHA** | Pinned mirror commit SHA (never `main` or a floating tag) | Immutable weight provenance |
| `role` | `context_packet` \| `reranker` \| `extractor` \| `chat` | Track / model slot (`model_context` → `context_packet` / `reranker`) | Enforces runtime slot compatibility in `LocalModelResolver` |
| `format` | `gguf` \| `onnx` \| `ollama` \| `openai_compatible` | Packaging output of §3 | Selects transport (`Ollama` `/api/chat` vs OpenAI-compatible `/v1/chat/completions`) |
| `sha256` | **64-char lowercase hex** | Streaming SHA-256 of the packaged local artifact | Fail-closed integrity check before loading |
| `quantization` | Non-empty string (`Q8_0`, `Q6_K`, `mlx-8bit`, `mlx-6bit`, `bf16`, `fp16`) | Quantization recipe (§3) | Parity tracking and hardware-tier matching |
| `context_window` | `u32` (`> 0`) | Base model / validated local serving window (e.g. `16384`) | Prompt chunking and KV-cache bounds |
| `memory_mb_estimate` | `u32` (`> 0`, MiB) | Measured resident footprint (`phys_footprint` / RSS) | Hardware-tier admission on user nodes (§5) |
| `license` | Strict permissive SPDX allowlist | `cpm-manifest.json` `license` (verified against base) | Legal gate rejecting copyleft / non-commercial / proprietary weights |
| `base_model` *(optional)* | String | `base_allowlist[base_id].hf_repo` (e.g. `Qwen/Qwen3.5-0.8B`) | Auditability |
| `weights_sha256` *(optional)* | 64-char lowercase hex | Canonical tensor digest ([competition-v1.md §3.3](cpm/competition-v1.md#33-duplicates)) | Links quantized artifact back to exact pre-quantization `safetensors` |
| `commitment_block` *(optional)* | `u64` | Bittensor subtensor `Commitments` block (`dcpm1:<manifest_sha256>`) | On-chain priority and timestamp proof |
| `budget_tokens` *(optional)* | `usize` (`> 0`, default `2048`) | Season `settings.budget_tokens` (`2,048` in v1) | Default context-packet token cap for `ContextPacketProvider` |
| `runtime` *(optional)* | `{base_url, served_model, api_key_env, artifact_path, timeout_ms}` | Target node deployment profile | Zero-code drop-in endpoint binding |

Forward compatibility: `ditto-harness` ignores unknown JSON properties during
deserialization (matching `ditto-subnet`'s `extra="ignore"` wire policy) while
validating every known field strictly.

### 2.2 Reference Manifest Example

```json
{
  "schema_version": "ditto-local-model-manifest-v1",
  "model_id": "ditto-sn118/cpm-qwen3.5-0.8b-e14-mlx-8bit",
  "sn118_epoch": 14,
  "hf_repo": "heyditto/qwen3.5-0.8b-5f3a19bc-9e42d1a0",
  "revision": "2fc06364715b9c0f3f7b0a5e8c2d9a1e4b6f8c0d",
  "role": "context_packet",
  "format": "openai_compatible",
  "sha256": "8b7df143d91c716ecfa5fc1730022f6b421b05cedee8fd52b1fc65a96030ad52",
  "quantization": "mlx-8bit",
  "context_window": 16384,
  "memory_mb_estimate": 1800,
  "license": "Apache-2.0",
  "base_model": "Qwen/Qwen3.5-0.8B",
  "weights_sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "commitment_block": 4812900,
  "budget_tokens": 2048,
  "runtime": {
    "base_url": "http://127.0.0.1:8080/v1",
    "served_model": "ditto-sn118/cpm-qwen3.5-0.8b-e14-mlx-8bit",
    "timeout_ms": 15000
  }
}
```

---

## 3. Quantization & Packaging Pipeline (HF `safetensors` → MLX / GGUF / ONNX)

Every SN118 submission arrives as inert `safetensors` (no pickle, no `*.py`,
no `trust_remote_code`) plus the base tokenizer. The release packaging pipeline
runs deterministically from the pinned Ditto HF mirror revision:

```text
SN118 Winner (HF mirror @ 40-hex revision, safetensors + cpm-manifest.json)
  │
  ├─ 1. Verify cpm-manifest.json sha256 == on-chain dcpm1:<manifest_sha256>
  ├─ 2. Recompute canonical weights_sha256 over safetensors tensors
  ├─ 3. If kind == "lora": merge LoRA into pinned base (merge_cpm.py / peft merge_and_unload)
  │     (or retain unmerged LoRA adapter for shared-backbone 16 GB Mac profile)
  │
  ├─ 4a. Apple Silicon (MLX — primary macOS personal-node target)
  │      mlx_lm convert --hf-path <merged> --mlx-path <out> -q --q-bits <8|6>
  │      • CPM & tools head: 8-bit affine (group 64)
  │      • 2B executor / chat: 8-bit (32–64 GB Mac) or 6-bit (16 GB Mac), prefix cache ON
  │      • Served locally via `mlx_lm.server` (OpenAI-compatible `/v1/chat/completions`)
  │
  ├─ 4b. Cross-Platform GGUF (llama.cpp / Ollama — Linux, Windows, non-MLX)
  │      convert_hf_to_gguf.py --outtype bf16 → llama-quantize Q8_0 (CPM/reranker/extractor)
  │      or Q6_K / Q8_0 (2B chat/executor)
  │      • Served locally via `llama-server` (`format: "gguf"`) or `ollama` (`format: "ollama"`)
  │
  ├─ 4c. ONNX (future encoder / mobile NPU track)
  │      Export static-shape encoder or KV-cached subgraph → INT8/INT6 weight-only ONNX
  │      • Served via host runtime adapter or local OpenAI-compatible sidecar (`format: "onnx"`)
  │
  └─ 5. Hash final artifact (streaming SHA-256), run post-quantization parity gate (§6.3),
        emit LocalModelManifest JSON, and validate with `ditto-harness model validate`.
```

### Empirical Quantization Floor (Measured in `cpm/local/README.md`)

Local Mac mini M4 Pro measurements establish hard floors that the packaging
pipeline enforces:

- **Never ship 4-bit for CPM, tools head, or 2B executor.**
  - 2B executor: 4-bit loses **−0.062 to −0.083** vs bf16 (0.851 → 0.769–0.789);
    **6-bit (0.850)** and **8-bit (0.854)** preserve full bf16 parity.
  - Tools head (0.8B): 8-bit keeps ≥99.85% of vectors at cosine ≥0.999 vs fp32;
    4-bit drifts to mean cosine 0.953 (0% ≥0.999).
  - CPM (0.8B): 8-bit matches 95–98% of spans and keeps long-document
    containment at 0.783 vs 0.788 reference; 4-bit drops long-doc containment
    to **0.734** and mutates ~30% of spans.
- **Prefix caching stays enabled** for multi-turn local executors (cuts episode
  p95 from ~12–13 s to ~6.7–7.0 s at unchanged score).
- **Avoid PyTorch MPS for desktop serving:** MLX 8-bit is ~2× faster than torch
  MPS fp32 at less than half the memory footprint (0.33 s vs 0.61 s wide;
  1.37 s vs 2.90 s long).

---

## 4. Integrity, Provenance, and License Verification

`ditto-harness` enforces fail-closed security and legal invariants before any
local model is resolved or wired into retrieval:

1. **Immutable revision pinning.** `revision` must be a full 40-character
   lowercase hex Git commit SHA. Branch names (`main`), tags, and abbreviated
   SHAs are rejected by `LocalModelManifest::validate()`.
2. **Artifact SHA-256 verification.** Before loading a local weights file
   (GGUF, ONNX, or archived MLX bundle), `ditto-harness` computes a streaming
   64 KiB buffered SHA-256 (`verify_file_sha256` / `LocalModelManifest::verify_artifact_file`)
   and fails closed on any byte mismatch. In `@ditto/harness-node`, verification
   runs on a Tokio blocking thread (`verifyLocalModelArtifact` / `Harness.open`)
   so multi-gigabyte files never stall the Node/Electron event loop.
3. **Zero untrusted code execution.** SN118 screening rejects pickle files,
   custom Python modules, and `trust_remote_code`
   ([competition-v1.md §2.2](cpm/competition-v1.md#22-submission-kinds)). Local
   runtimes load inert weight tensors only.
4. **Strict permissive open-weight license allowlist.** `LocalModelManifest`
   accepts only:
   `Apache-2.0`, `MIT`, `BSD-2-Clause`, `BSD-3-Clause`, `ISC`, `Unlicense`,
   `CC0-1.0`, `0BSD`, `BSL-1.0`, `Zlib`.
   Copyleft (`AGPL-*`, `GPL-*`, `LGPL-*`, `MPL-*`, `SSPL-*`), non-commercial
   (`CC-BY-NC-*`), revenue-threshold (`LFM2.5`), custom vendor (`Llama-3.2`,
   `NVIDIA-Open-Model`), and proprietary licenses are unconditionally rejected.
5. **Privacy sovereignty boundary.** Public SN118 weights are trained strictly
   on synthetic and public datasets — never on private user or team traces
   ([sn118-model-competition.md §R3.2](sn118-model-competition.md#r32-open-weights-public-at-submit)).
   When a promoted manifest runs on a user's Mac Mini / MacBook via
   `ditto-harness`, user memories never leave the local machine for reranking,
   pruning, or extraction.

---

## 5. Hardware Tiers and Memory Budgets

Grounded in `cpm/local/README.md` §7 (`phys_footprint` measurements on Apple
Silicon) plus projected mobile NPU envelopes:

| Tier | Target Hardware | Memory Envelope (`memory_mb_estimate` sum) | Recommended Quantization & Residency | Expected Latency (p50 / p95) | Runtime Transport (`format`) |
| --- | --- | --- | --- | --- | --- |
| **Tier 1 — Personal Node (High)** | Mac Mini / Mac Studio / MacBook Pro (32–64 GB Unified Memory) | ≤ 4,500 MiB resident / ≤ 6,500 MiB peak | Separate merged **8-bit MLX** (or `Q8_0` GGUF) for CPM (0.8B), tools head (0.8B), and 2B executor + prefix cache | CPM pack: 0.33 s (1.6k) / 1.37 s (6k); Full episode: **2.8–3.0 s / 6.8–7.2 s** | `openai_compatible` (`mlx_lm.server`) or `gguf` / `ollama` |
| **Tier 2 — Laptop / Standard Node** | MacBook Air / Mac Mini (16 GB Unified Memory) | ≤ 3,500 MiB resident / ≤ 5,500 MiB peak | **6-bit** 2B executor + prefix cache; **shared 8-bit 0.8B backbone** with switchable tools + CPM LoRAs; cap MLX buffer pool at 0.25–1 GB; chunk CPM docs at ≤ 4k tokens | CPM pack: ~0.42 s (1.6k) / ~1.75 s (6k); Full episode: ~3.1 s / ~7.2 s | `openai_compatible` (`mlx_lm.server`) or `gguf` |
| **Tier 3 — Entry Laptop** | 8 GB RAM Mac / Linux / Windows | ≤ 2,500–3,000 MiB resident | **6-bit** 2B executor (or **8-bit 0.8B** fallback at 780 MiB disk) + on-demand CPM loaded/unloaded per turn (4k chunks) or cloud shadow fallback | 0.8B episode: 1.0 s / 4.5 s | `gguf` / `ollama` / `openai_compatible` |
| **Tier 4 — Future Mobile NPU** *(not yet shipped)* | iOS (Apple Neural Engine via CoreML / MLX-Swift) & Android (NNAPI / Qualcomm QNN via ONNX Runtime) | ≤ 1,000–1,500 MiB resident (strict OS jetsam limit) | ≤ 1B parameter CPM / encoder (`format: "onnx"` or CoreML), INT8/INT6 weight-only with FP16 activations; background indexing throttled on battery/thermal state | Target ≤ 500 ms per 2k-token pack | `onnx` (host native adapter) |

`ditto-app` reads `memory_mb_estimate` and `context_window` from
`LocalModelManifest` to auto-select the highest-quality manifest tier that fits
within ≤ 25% of the host's physical RAM (leaving headroom for macOS and user
apps).

---

## 6. Evaluation Gating Before Promoting a Winning Epoch to `ditto-app`

An SN118 epoch winner is **never** auto-promoted straight to `ditto-app` users.
Promotion requires clearing all six gates in order:

| Gate | Requirement | Evidence / Command |
| --- | --- | --- |
| **G1. SN118 Crown & Anti-Copy Clearance** | Eligible on `/model-context/board` (`score >= floor(base) + 0.01`), bitwise determinism re-run passed (`nondeterministic` absent), and no open `review_kind: copy` hold. | Platform ledger + Backroom `get_model_context_board` / `get_model_context_submission` |
| **G2. Private Trace Track Bar (`P0-T`)** | Evaluated privately on Ditto's consented team trace track ([sn118-model-competition.md §R3.7](sn118-model-competition.md#r37-p0-runbook-approved-not-started)): beats or matches production rerank at ≤ 60% packet tokens (or +0.02 Q@B at equal tokens), team-labeled needed-memory recall@B ≥ 0.90, p95 latency within budget. | Private AWS eval lane signed score report |
| **G3. Post-Quantization Parity Gate** | Quantized MLX (`mlx-8bit` / `mlx-6bit`) and GGUF (`Q8_0` / `Q6_K`) artifacts evaluated against the bf16 reference on held-out seeds: `|Δ memory_recall@B| <= 0.01`, `|Δ tool_recall@8| <= 0.01`, span agreement ≥ 95% (CPM), vector cosine ≥ 0.999 (bi-encoder heads). | `cpm_local.py` / `tools_local.py` / `local_cm_run.py` parity table |
| **G4. Manifest Integrity & License Audit** | `LocalModelManifest` passes strict schema, immutable 40-hex revision, permissive SPDX license allowlist, and artifact SHA-256 verification. | `ditto-harness model validate --manifest <path> --artifact <weights> --json` |
| **G5. Host Hardware Smoke** | End-to-end memory retrieval + context-packet execution verified on target hardware tier (Tier 1/2 Mac Mini/MacBook) within `memory_mb_estimate` and latency caps. | `ditto-harness search --context-manifest <path>` & `@ditto/harness-node` smoke |
| **G6. Canary Rollout & Instant Rollback** | Manifest published to `ditto-app`'s signed release catalog; canary cohort monitors local latency/OOM error rates (zero user memory content leaves the device). Rollback is swapping the catalog pointer back to the previous `sn118_epoch` manifest. | Release manifest PR + rollback check |

---

## 7. Zero-Code Drop-In Integration (`ditto-harness`, CLI, and `@ditto/harness-node`)

Once promoted, the exact same `LocalModelManifest` JSON file plugs into every
surface without code changes:

### Rust (`ditto-harness`)

```rust
use ditto_harness::local_models::{LocalModelManifest, LocalRuntimeOptions};

let manifest = LocalModelManifest::load("./manifests/sn118-e14-cpm-q8.json")?;
let store = store.with_local_model_manifest(manifest, LocalRuntimeOptions::default())?;
// Composite searches and `store.build_context_packet(...)` now route through the SN118 CPM.
```

### Node.js / `ditto-app` (`@ditto/harness-node`)

```ts
import {
  Harness,
  validateLocalModelManifest,
  verifyLocalModelArtifact,
} from "@ditto/harness-node";

await verifyLocalModelArtifact(manifestPath, weightsPath);
const harness = await Harness.open("./ditto.db", {
  contextModelManifestPath: manifestPath,
  contextModelArtifactPath: weightsPath,
});
```

### CLI (`ditto-harness`)

```bash
ditto-harness model validate --manifest ./sn118-e14-cpm-q8.json --artifact ./cpm-q8.gguf
ditto-harness model inspect  --manifest ./sn118-e14-cpm-q8.json
ditto-harness chat --db ./ditto.db --user alice --message "Where is my flight gate?" \
  --context-manifest ./sn118-e14-cpm-q8.json
```
