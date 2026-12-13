# DittoBench Lean Memory-Only Frontier Oracle Harness

A minimal, zero-dependency Go harness built specifically for the SN118 generator
competition's **frontier oracle** lane (`generator-frontier-oracle-v1`).

## Why this exists

General scored-path harnesses (such as `dan0l` v50) receive the full v18 tool
catalog (1,400–2,000 tools, ~120K–180K tokens) on `/run`, run embedding/SQLite
pipelines over `/seed`, and take multi-turn agent loops—spending **~24.9M prompt
tokens per round** (~122K mean / 156K median / 228K max prompt tokens per call,
~$1.29/round = ~$6.45/day on `z-ai/glm-5.3-flash`).

Every frontier oracle case is a **memory-only** question. Under oracle contract
v2 the oracle seeds the round column's whole memory, exactly as the panel did
(`challenge.OraclePack`: at most 4 users and 2,000 pairs per column pack), so
it has to retrieve like any panel agent. This harness:

- **Sends zero tool definitions** (`tools` and `tool_choice` are completely
  omitted from chat completion requests). Every call's memory block stays
  within 96,000 chars (~24K tokens), well below any 100K long-context cliff.
- **Makes zero embedding calls and writes nothing to disk**: seeded pairs live
  in RAM per `user_id` with idempotent upsert semantics and chronological
  ordering.
- **Reads the whole column memory, ranks nothing**: a user's memory that fits
  the default 96,000-character budget is included verbatim in one completion.
  A larger one is swept whole. It is cut into chronological chunks of that
  size, the model reads every chunk (4 at a time) and copies out the records
  relevant to the question, and the answering call sees those excerpts. No
  record is dropped by a question-ranked window a generator could predict (the
  retired BM25-over-question fallback did that). A failed chunk read fails the
  `/run`, which the scorer records as a fault. Cost is about the user's memory
  size in prompt tokens per case (~45K for a typical ~170 KB column user).
- **Advertises `memory_only_oracle_v1` on `GET /health`**: updated
  `dittobench-api` scorers skip tool-catalog generation and tool-endpoint setup
  on `generator-frontier-oracle-v1` runs for harnesses advertising this
  capability (while leaving panel, scored, dueling, and legacy oracle harnesses
  completely untouched). Even on older scorers that still post the v18 tool
  catalog to `/run`, this harness skips `tools` during JSON decode and sends
  zero tool definitions to the model.
- **Hardened admission & credential safety**:
  - Validates caller-supplied `inference_base_url` against the configured
    gateway's exact parsed origin and base path prefix before forwarding any
    request or bearer credential, and disables HTTP redirects.
  - Enforces bounded `/seed` heap limits (32 MiB request cap, 1,024 users,
    4,096 pairs/user, 32,768 total pairs, 64 MiB retained text) atomically.
  - Enforces fail-closed bearer authentication on `POST /seed` and `POST /run`
    via `DITTOBENCH_ORACLE_AUTH_TOKEN` (minted per run by the validator and
    screener), requires an explicit trusted `DITTOBENCH_INFERENCE_BASE_URL`,
    enforces `/run` rate and lifetime spend budgets (120 runs/min, 2,000 total
    runs, 20M total tokens per container), and defaults to `127.0.0.1` outside
    the validator/screener sandbox (`DITTOBENCH_PROVIDER=platform|chutes`).

## Local testing

```bash
cd miners/dittobench-frontier-oracle
go test -v -race ./...
```

Build and smoke-test the Docker image:

```bash
docker build -t dittobench-frontier-oracle .
```

## Packaging & Production Cutover Runbook (Operator)

1. Package the submission tarball (`Dockerfile` at root, ~15 KB):
   ```bash
   bash miners/dittobench-frontier-oracle/package.sh
   uv run ditto verify --path miners/dittobench-frontier-oracle/dittobench-frontier-oracle.tgz
   ```
2. Upload under the subnet-owned reference miner hotkey:
   ```bash
   uv run ditto upload \
     --path miners/dittobench-frontier-oracle/dittobench-frontier-oracle.tgz \
     --name frontier-oracle-memonly \
     --coldkey <subnet-coldkey> \
     --hotkey <subnet-hotkey>
   ```
3. Screening & `SCORED` readiness:
   - Automated build, `/health`, `/seed`, and v18 `tool_catalog_probe` pass
     directly (`0` tools sent, `<500` tokens on the 2,000-tool probe).
   - If automated L2 source review quarantines the submission for ignoring
     `tools[]` (policy v14 I7, expected for a memory-only oracle that never
     competes for emissions), release it in Backroom as a subnet-owned frontier
     oracle reference agent.
   - Wait for validators to score the submission so its `Agent.status` reaches
     `SCORED` (required by `issue_generator_round_ticket`; the chunked
     full-memory sweep keeps every call inside the context budget, so
     canonical scoring completes without overflowing context).
4. Cut over `frontier_oracle_agent_id` in Backroom:
   - Call `set_generator_competition_settings` (with current `expected_revision`
     and exact mode confirmation phrase) setting `frontier_oracle_agent_id` to
     the new agent UUID while keeping `frontier_oracle_model: "z-ai/glm-5.3-flash"`.
   - Verify the next round's oracle runs stay under ~24K prompt tokens per
     call (about the user's memory size per case in total) and that no run
     hits the 20M lifetime token cap. Expect fewer attestations than the
     retired windowed oracle gave.
