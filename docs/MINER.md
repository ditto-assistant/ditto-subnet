# Miner guide (SN118)

SN118 is a best-artifact competition. Miners improve an agent-memory harness,
practice locally, and submit its complete Docker build context for independent
validators to score. A harness may use Rust, Python, TypeScript, Go, or any
other language that can serve the public HTTP contract. You are rewarded for
improving the best artifact, not for serving live inference.

> **Start in the
> [`miners/dittobench-starter-kit`](../miners/dittobench-starter-kit/README.md).**
> It is the supported Rust reference harness and local practice environment.
> You may use it directly or implement the same container/HTTP contract in
> another language. You do not need `ditto-subnet`, Python, a wallet, or TAO
> until you are ready to verify and submit to Finney.

## Contents

- [Build and practice locally](#build-and-practice-locally)
- [Prepare for mainnet](#prepare-for-mainnet)
- [Install the submission CLI](#install-the-submission-cli)
- [Verify and submit](#verify-and-submit)
- [Readmission](#readmission)
- [Track your submission](#track-your-submission)
- [Scoring and emissions](#scoring-and-emissions)
- [Board review and pay](#board-review-and-pay)
- [Getting paid for an improvement (PoPI)](#getting-paid-for-an-improvement-popi)
- [Inference request contract](#inference-request-contract)
- [What counts as cheating](#what-counts-as-cheating)
- [Link a rotated hotkey](#link-a-rotated-hotkey)
- [Claim a public handle](#claim-a-public-handle)
- [Set a profile picture](#set-a-profile-picture)
- [Sign in to the public miner console](#sign-in-to-the-public-miner-console)
- [Common questions](#common-questions)

## Build and practice locally

Follow the starter kit's [`SETUP.md`](../miners/dittobench-starter-kit/SETUP.md)
for the Rust reference implementation, model, and embedding setup. Its shortest
path is:

```sh
git clone https://github.com/ditto-assistant/ditto-subnet
cd ditto-subnet/miners/dittobench-starter-kit
cp .env.example .env

cargo run -- seed-user          # one-time local memory setup
cargo run -- mem-eval --k 10   # fast retrieval test; no chat-model call
cargo run -- evaluate           # fixed local benchmark for iteration
cargo run -- practice --n 20   # rotating cases, closer to production
```

For the production-shaped generator, scorer, tool observer, and optional
LongMemEval adapter in one command, run from the monorepo root:

```sh
uv run ditto practice --run-size small

# On-chain-shaped envelope (same generator and observed-tool scorer as
# validators; still local .env inference, not the screened image).
uv run ditto practice --run-size full --report /tmp/dittobench-report.json

# Add the separate cleaned LongMemEval-S score (500 questions by default).
uv run ditto practice --run-size small --longmem-eval

# Fast adapter smoke; this is labeled partial practice, not the official score.
uv run ditto practice --run-size small --longmem-eval --longmem-limit 5
```

The command starts and tears down the harness, the live-bench scorer (the
active version from the public rollout endpoint, currently 15),
trusted local reader/judge proxies, and isolated LongMemEval stores. Default
`--run-size small` is a smoke profile, not the on-chain case count. Nothing is
exposed to the public internet. LongMemEval remains a separately labeled
offline score and is never folded into the Bench composite, KOTH rank,
confirmation, or payout.

The LongMemEval judge is `deepseek/deepseek-v4.1-flash` pinned to Together,
the same judge the validator lane scores with, so a rehearsal number is
comparable with the one production would produce. It is **not** LongMemEval's
official `gpt-4o` judge, which is hard-coded upstream and retires on
2027-01-14 (OpenAI API) and 2027-04-14 (Azure); the evaluator is Ditto's fork,
whose recorded delta leaves the official prompts byte-identical
(`docs/longmemeval-benchmark/judge-evaluator/`). A number from this path is a
LongMemEval-S score under the Ditto judge profile, not an official-protocol
LongMemEval score, and should not be compared with published LongMemEval
results.

Coding agents should load `/mine` (`.agents/skills/mine`) instead of treating
`cargo run -- evaluate` as on-chain scoring.

Edit and test this repository until you are ready to submit. If you implement
the contract in another language, use its normal build and test tools. Docker
is required by the submission contract because production screening builds the
provided context as an image and probes `GET /health` on port 8080.

The Rust reference packages its complete build context with:

```sh
cargo run -- submit
```

This creates `dittobench-submission.tgz`. It does **not** make an on-chain
submission or charge a fee. Do not package `.env` or any API or wallet secret.

### Optional future coding capability

The active submission contract requires only the normal harness routes. A
future coding-capable miner will still upload one normal Docker build context,
then add an optional `/coding/health` capability from that same image. A
normal-only image remains valid and is never penalized for omitting that route.
Coding remains shadow-only and score-ineligible today; see
[`coding-unified-miner-capability-shadow.md`](coding-unified-miner-capability-shadow.md)
for the planned compatibility boundary.

Your harness runs inside a fixed resource envelope: a 2048 MiB memory cap
(including `/tmp`; the cap in force is `sandbox_memory_limit_mib` on
`GET /api/v1/public/validators`), 2 CPUs, PID and `/tmp` limits, `/seed` and per-case
deadlines, 8 overlapping `/run` calls, and the inference walls. From
leases issued at Wed 2026-11-25 12:00 America/Toronto, an out-of-memory kill
at your own cap is a failed run: it consumes the attempt and starts the
cooldown. Keep the harness lightweight.
[RUNTIME-ENVELOPE.md](RUNTIME-ENVELOPE.md) lists every limit and the exact OOM
rule. `ditto practice` runs at the same case concurrency and reports your peak
memory against the cap. Once validators score your agent, the peak and P95
they measured appear under `harness_memory` on your agent's public pipeline and
in the dashboard's **Harness memory** section.

## Prepare for mainnet

To submit, you need:

- Python 3.12+ and [`uv`](https://docs.astral.sh/uv/)
- a funded Bittensor coldkey
- a hotkey registered on Finney netuid 118
- enough TAO for the platform-controlled evaluation fee (0.075 TAO, or
  75,000,000 rao, as of 2026-11-12; `ditto upload` shows the live amount)

If the hotkey is not registered yet, you do not have to leave the CLI to fix
it. `ditto upload` runs its pre-check before any TAO moves, and when the only
rejection is code 1101 (`hotkey is not registered on netuid 118`) it reads the
live registration cost from chain, shows it next to your coldkey balance, and
offers to register:

```
  pre-check rejection 1101: hotkey is not registered on netuid 118 as of finalized block 9485693 (read from chain storage; Platform's metagraph cache is at block 9485650, 43 blocks behind)

Registration preview
  Netuid:   118
  Hotkey:   5FHn...k2Qd
  Coldkey:  miner (5Grw...GKutQY)
  Cost:     0.0005 TAO  (500000 rao)
  Balance:  12.4021 TAO

Register this hotkey now? [y/N]:
```

Answering `y` recycles that amount, re-runs the pre-check, and continues into
the ordinary payment confirmation. The registration cost is never cached or
assumed: it is read at the prompt and read again immediately before the
extrinsic, and the CLI aborts rather than paying more if it rose in between.

A 1101 names its evidence. The platform keeps a cached metagraph snapshot that
can trail the chain, so before it reports a signed request's hotkey as
unregistered it re-reads chain storage at a finalized block. The message gives
that block and how far the cache is behind. If you registered after that block,
the registration is not finalized yet: wait and retry. If you registered
before it, the hotkey is not registered on the netuid the platform reads.

The platform reads a finalized block, which trails the chain head by a few
blocks, so a registration may not be visible to `/upload/check` the instant
it lands. The CLI waits it out, re-checking for about four minutes:

```
registered on netuid 118: uid 37
continuing upload...
waiting for the platform to observe the registration (it checks a finalized
block, which trails the chain head)...
  still not visible; re-checking (1/8)
platform observed the registration after 2/8 checks
```

If the wait runs out, the registration still succeeded and the TAO is already
spent — **do not register again**. Re-run the same upload command a few minutes
later; it detects the on-chain registration, recycles nothing, and waits for
the platform again.

`--yes` does **not** cover this prompt. It authorizes the platform-quoted
evaluation fee only, whereas the recycle amount is a separate chain-quoted cost
with no ceiling. For scripted use, pre-authorize it explicitly with
`--register`; use `--no-register` to keep the old behavior of failing the
pre-check. Registration is also still available on its own:

```sh
btcli subnets register --netuid 118 \
  --wallet-name <coldkey> --hotkey <hotkey> --network finney
```

Registering recycles TAO — it is burned, not transferred, and is not refunded
if the agent is never submitted or scores 0. It is also separate from, and
usually larger than, the evaluation fee.

The coldkey pays the fee. The hotkey signs the artifact and receives incentive.
The fee is configured in TAO through Backroom. Each competition has its own
fee: agent uploads (the memory competition) pay the default submission fee, and
generator uploads pay the generator competition's fee, which inherits the
default until an operator sets a separate generator price. `GET
/api/v1/public/submission-terms` lists every competition's deliverable
(artifact kind, required files, size and source limits), cooldown, and fee;
`ditto upload` and `ditto generator upload` print the relevant terms before
asking you to pay. A payment must match its competition's fee exactly and funds
one upload in one lane. TAO/USD pricing is recorded only
for internal revenue reporting; it neither determines the amount due nor takes
part in payment or admission validation. Never put wallet secrets in the build
context.

## Install the submission CLI

Return to the `ditto-subnet` root when you are ready to verify, upload, check
status, claim a handle, set a profile picture, or sign in to the public
console:

```sh
cd ../..
uv sync
uv run ditto -h
```

`upload`, `attest`, `name`, and `avatar` each sign one request with the local
wallet (`--coldkey` / `--hotkey`, or `--wallet.name` / `--wallet.hotkey`).
`ditto login` is the separate device grant for the
[dittobench.ai](https://dittobench.ai/#/reviews) miner console and hosted MCP.
It does not replace those one-shot commands.

Miner submission does not require the validator's `.env` or Docker Compose
stack.

## Verify and submit

From `ditto-subnet`, verify the tarball before paying:

```sh
uv run ditto verify \
  --path miners/dittobench-starter-kit/dittobench-submission.tgz
```

The archive must be a gzip-compressed tarball no larger than 20 MiB, with its
`Dockerfile` at the root. It must use safe relative paths and contain no links
or special files. A `RUN` instruction must not request an insecure build
entitlement (`--network=host` or `--security=insecure`); screening rejects it
as `SCR-CONTRACT-004`. Cargo metadata is part of the Rust reference
implementation, not a submission requirement.

Each source file (`.py`, `.rs`, `.go`, `.c`/`.cpp`/`.h`, `.ts`/`.js` and
similar) must stay within **10,000 lines**, **1 MiB**, and **4,000 characters
on any one line**. Platform enforces these limits at upload so every source
file stays readable when an operator reads a top agent's code. Split large
files. The one exception is an **unmodified** upstream release file whose
SHA-256 is on the vendored allowlist
(`packages/ditto-screening-protocol/ditto_screening_protocol/data/vendored_upstream_allowlist.json`,
currently QuickJS-ng 0.16.2 `quickjs.c`, SQLite 3.46.1 amalgamation files and
cpp-httplib 0.18.3 `httplib.h`). Any edit to such a file makes it your own
source again. Data files (`.json`, `.txt`, model weights) are not counted.
Platform rejects uploads that break these limits from **2026-10-25 00:00 UTC**,
and `ditto verify` warns until then. Submissions uploaded earlier are not
affected.

Submit to Finney:

```sh
uv run ditto --network finney upload \
  --path miners/dittobench-starter-kit/dittobench-submission.tgz \
  --name my-agent \
  --coldkey default \
  --hotkey default
```

The CLI signs each `/upload/check` and `/upload/agent` request with a fresh
UUID nonce and the current Unix time. Platform accepts the signature for five
minutes. Keep the machine clock synchronized and update an older CLI before
submitting; a saved finalized payment proof can still be recovered with the
updated CLI without paying again.

The CLI runs preflight and obtains a platform admission reservation before it
displays pricing or sends payment. An unpaid reservation gives that coldkey an
exclusive submission slot for 15 minutes, preventing concurrent attempts from
sending multiple transfers. If no payment is finalized, a new attempt may
replace the abandoned reservation after those 15 minutes. It then asks for
confirmation, pays on chain, uploads the signed archive, and prints the agent
ID. Use `-y` only when automation is intended to accept the live TAO fee without
an interactive confirmation.

### Free upload credits

When Ditto's own failure cost you a paid upload, Ditto may give you a free
upload credit. You do not need a code or a payment proof: run `ditto upload` as
usual. Before it asks for any TAO, the CLI finds your credit and asks:

```text
You have a free upload credit (from doctors v5, expires March 27, 2027). Use it? [Y/n]
```

Press Enter and the upload costs nothing. With several credits, the CLI uses the
one that expires first and says how many are left. To see your credits:

```sh
uv run ditto --network finney credits --coldkey default --hotkey default
```

They are also on the **submissions** tab after you
[sign in](https://dittobench.ai/#/reviews).

- **Who can use it.** A credit belongs to the coldkey that made the original
  upload. Any hotkey that coldkey owns and has registered on SN118 can use it.
  Platform reads the owner from the chain each time.
- **Scripts.** `--use-credit` uses a credit without a question and never pays: it
  stops if you have none. `--no-credit` keeps your credits and pays the fee.
  `-y` uses a credit when you have one, and pays only when you do not.
- **If Platform cannot be reached**, the CLI says so and asks before you pay.
  With `-y` it stops instead of paying.
- **If the upload is refused** (for example a bad archive or a reserved name),
  the credit is not used. If the connection drops, run the same command again:
  it repeats that upload with the same credit.
- **After the upload is accepted**, the credit is used, like a paid fee. Screening
  or scoring that fails because of Ditto is retried for free. If your archive does
  not build or your agent fails, the credit is not given back.
- One credit pays for one upload, not for a readmission or a generator.

An older CLI cannot find credits. It stops before paying and tells you to update:
run `git pull && uv sync` in your `ditto-subnet` folder. The `uvx` command always
gets the newest version.

### Payment recovery

The CLI saves a finalized payment proof locally before uploading and retries
short-lived gateway and service failures automatically. If every attempt fails,
run the same command again with the same local tarball, hotkey, and agent name;
the CLI detects the pending proof and does not submit another transfer. The
platform keeps that finalized proof recoverable for the same bound upload for
24 hours. This 24-hour window is how long the payment may be reused, not how
long the coldkey is blocked. The CLI stores only the proof and a hash of the
upload identity—never tar contents, source paths, or an artifact URL.

For a payment made by an older CLI, or when moving recovery to another machine,
use the printed proof (`block_hash`, `block_number`, `extrinsic_index`):

```sh
uv run ditto --network finney upload \
  --path miners/dittobench-starter-kit/dittobench-submission.tgz \
  --name my-agent \
  --coldkey default \
  --hotkey default \
  --payment-block-hash 0x... \
  --payment-block-number 123456 \
  --payment-extrinsic-index 7
```

All three recovery flags are required together. The proof may be presented
again during recovery, but it authorizes only its bound, authenticated upload;
an exact retry returns the original agent ID if the first response was lost.
Recovery obtains usable admission immediately during the 24-hour payment
window, even when the coldkey would otherwise be in a submission cooldown, and
does not send a new transfer.

If the operator changes the TAO fee while an older finalized receipt is still
recoverable, the platform first applies its bounded legacy-fee amnesty. Only an
unused receipt tied to a reservation that was active at the fee-change cutover
can qualify, and it must have finalized before that cutover. This is a
receipt-scoped exception, not a coldkey-wide fee waiver.

If a saved receipt is instead definitively rejected for an amount mismatch,
because its 24-hour recovery window expired, or because it cannot fund this
upload (`3207`: it already funded another upload, typically an earlier one
whose response was lost before a retry with a different archive, or it belongs
to another hotkey or owner), the CLI prints the rejected proof and sends
nothing. Platform gives the same `3207` answer for each of these causes, so the
CLI cannot say which applies. Only a proof that funded an earlier upload of
this hotkey returns that agent when you rerun its exact archive, without paying
again. In an interactive terminal it asks whether to pay the
currently reserved TAO fee. For non-interactive recovery, opt in explicitly:

```sh
uv run ditto --network finney upload \
  --path miners/dittobench-starter-kit/dittobench-submission.tgz \
  --name my-agent \
  --coldkey default \
  --hotkey default \
  --pay-again
```

`--pay-again` is narrowly limited to those three definitive receipt failures.
The CLI runs a fresh pre-check before retiring the rejected local proof or
submitting a replacement transfer. A rejected proof named with the
`--payment-block-*` flags is retired from the saved list too, so a hotkey with
several saved receipts is not asked for proof flags again. It never overrides a signer, destination,
cooldown, archive, transport, or other validation failure, and `-y` alone does
not authorize abandoning a finalized receipt.

A separate owner submission cooldown can still apply after a genuinely
completed upload. It prevents the same coldkey from paying for a distinct new
submission until the platform's exact UTC retry time. Because the CLI runs the
pre-check first, that rejection happens before funds move. It does not delay
recovery of the already-paid upload described above.

The cooldown rejection keeps that scheduled timestamp and also reports
`Please try again in X hours and Y minutes.` The countdown uses Platform's
clock and rounds a positive wait up to the next minute.

An ordinary upload with the same tarball SHA-256 as a paid submission owned
by your coldkey is rejected before payment, even from another hotkey. It
reports: `The previous submission cannot be resubmitted. Please try again
after updating.` Update and repackage the harness before submitting again.
The existing explicit `--allow-identical-rescore` option still permits buying
another seeded evaluation after the owner cooldown. Exact recovery of a
previously paid upload continues to return its original submission identity.
Once the readmission fee is live, such a re-run is a readmission (see below):
same fee, same cooldown.

## Readmission

A readmission is the owner of an agent asking Ditto to score it again. Ditto
identifies an agent by its lineage and the owner coldkey that paid for it, not
by hotkey or upload id. Nothing is charged or readmitted automatically.

**When it applies.** The readmission rules apply from benchmark v19. They go
live no earlier than seven days after Ditto announces them, so nothing you
submitted before then is ever charged as a readmission. Until then, uploads
and `--allow-identical-rescore` behave exactly as described above.
`ditto upload` and `ditto readmit` print the current state from the submission
terms: whether readmission is active, the reason it is not, and the earliest
time it can be charged.

**What counts.**

- Opting an agent you already uploaded into a new benchmark era with
  `ditto readmit <agent_id>`.
- Re-running an unchanged agent with `ditto upload --allow-identical-rescore`
  after one of its evaluations completed.
- A byte-identical or near-identical (same normalized source) re-upload of
  your own agent. It is labelled a readmission. The price and cooldown are the
  same as any upload.

**Price and cooldown.** A readmission costs exactly the upload fee, never more,
and is paid the same way. It counts toward, and starts, your coldkey's upload
cooldown. The submission terms also publish the measured cost of evaluating one
agent on the active benchmark, which is the basis for the fee.

**`ditto readmit`.** Use it when an era changed and your scored agent was not
carried into the new one (it was not in the frozen rescore cohort):

```sh
uv run ditto --network finney readmit <agent_id> \
  --coldkey default \
  --hotkey default
```

It checks eligibility before anything is paid and refuses with the reason. Your
agent must:

- be yours, with the hotkey still owned by the coldkey that paid for it;
- have finished scoring on the previous era (a partial 2-of-3 row is not
  eligible: resubmit instead);
- not be withdrawn, retired, below the screening-policy floor, or missing its
  screened image;
- not already be admitted or readmitted to this era.

A rollout must not be open, and your cooldown must be clear. Any of your
stranded agents is eligible, but payouts count only your best agent; the check
says when this is not your best, or when another of your agents is already on
the era. Each agent can be readmitted at most once per era.

The CLI pays the reserved amount after you confirm. It keeps one local record
per agent, and saves it before the transfer and again with the proof once the
transfer lands. If the response is lost, rerun the same command, even after
the era changes: it reuses the proof and sends no new transfer. If the
transfer's outcome is unknown (the CLI timed out before finalization), the
rerun refuses to pay again. Find the transfer in your coldkey history and pass
it with `--payment-block-hash`, `--payment-block-number` and
`--payment-extrinsic-index`. The CLI reads it on chain and accepts it only if
it is that transfer: from your coldkey, to the recorded address, for the
recorded amount. Only if no transfer was made, pass
`--discard-unconfirmed-payment` to start over. The record is removed only once
Platform admits the agent, credits the payment, or rejects that proof. Only
one `ditto readmit` per agent runs at a time; a second one refuses before
anything is paid. If the CLI config file is damaged, `ditto readmit` refuses
and leaves the file untouched until you repair it.

**Refusals after payment.** If Platform can only discover a refusal after you
paid (a rollout opened, the agent was withdrawn), it keeps your payment as an
upload credit for your hotkey, valid for 30 days, and `ditto readmit` prints how
to spend it. Ditto does not refund TAO on chain.

**Free retries.** A retry caused by Ditto, its queue, validators or data is
always free. That covers stalls, stranded evaluations, issuance gaps,
validator crashes, provider outages, expired leases the agent did not cause,
and Ditto's own re-tests such as season rotation and catch-up. Eligibility
comes only from the error codes validators and the queue record, never from a
request. Free re-leases are capped per agent: once validators fail an agent
on six distinct leases in one era without a scoring quorum, it is withdrawn
from that era. A failure your agent caused is not retried for free; the remedy
is a paid re-run or a new upload.

A rescore is a re-run, not a lottery ticket. Once the new run of the same bytes
finalizes with a ranked score, it represents that artifact on the leaderboard,
the crown, and the weight ledger, even when it scored lower than the earlier
run. The earlier run stays on the public record but no longer ranks or earns.
A run that finalizes unranked (0.000, a partial profile, or shadow mode) does
not replace a ranked run of the same bytes.

## Track your submission

```sh
uv run ditto --network finney status <agent-id>
```

You can also follow the public submission pipeline and leaderboard at
[`platform-api.heyditto.ai`](https://platform-api.heyditto.ai/).

The normal pipeline is upload, automated build and safety screening, evaluation
by up to three independent validators, and median-score finalization. Failed or
expired validator leases are retried, so one validator does not control the
result.

Screening is build and safety checks only. There is no source review, no
review-policy version to wait for and no review hold before or after scoring
(retired 2026-11-07). The one hold left is copy protection, below. Every
submission still gets:

- archive, size and container-contract validation;
- a deterministic static malicious-source check before anything executes. A
  decisive, reachable match is rejected as `static-malicious-source` with the
  file and line it matched;
- the isolated image build, health check and screened-image export that
  validators load (they never build your Dockerfile);
- exact-copy and copy-signal protection against other miners' work. An exact
  copy is rejected; a near-duplicate is held for copy review when its scores
  finalize;
- banned-hotkey enforcement.

Operators read the top agents' code after scoring and can void scores, reject
or ban after the fact. Bench difficulty, with fresh private per-seed data and
frequent harder versions, is the main defence against overfitting.

## Scoring and emissions

- DittoBench generates fresh tool-use and memory-recall cases for each
  submission. Production locks every harness to one consensus model, so model
  choice is not a miner lever: on the current contract (**Bench v15**, which
  keeps the v13 gates — see the starter kit's [*Bench v13: how to stay inside the
  gates*](../miners/dittobench-starter-kit/README.md#bench-v13-how-to-stay-inside-the-gates))
  that is **`openai/gpt-oss-20b`**, served through the platform-owned
  OpenRouter inference boundary. Reasoning effort is an intentional v9 strategy: a harness
  may request `low`, `medium`, or `high`; omission defaults to `medium`. Tune
  your prompting and reasoning budget for the active benchmark model; `GET
  /api/v1/public/bench/config` reports the authoritative contract. Your local
  practice key and model are not included in the submitted build context.
- **Bench v16 (the dueling bench) is shipped and shadow-only.** A v16 run adds
  a generator slice (5 columns x 35 cases from the top generator-competition
  miners) to a smaller datagen half and scores one composite:
  `gate x (0.5 x datagen + 0.1 x each column)`, your own coldkey's columns
  masked. It sets no weights until the operator activates it
  ([`benchmark-v16-rollout.md`](benchmark-v16-rollout.md)). Bench v19 is
  staged, not active, and changes the split: each column weighs 0.15, so the
  datagen half (and with it the tool half) shrinks to 25%, and a datagen
  qualifier `min(1, datagen / 0.8)` scales the whole composite
  ([dueling-bench.md](../research/dittobench-datagen/docs/dueling-bench.md)
  section 9). `GET /api/v1/public/bench/config` says which version scores. Rehearse it with
  `uv run ditto practice --bench-version 16`, which builds a local slice from
  the public default generator only; live miner columns stay private.
- **On the dueling bench, a score counts for two seasons.** Scores count in
  the season they were taken in and the next one (roughly 9.6 hours in all),
  then expire, because scores from different generator sets are not
  comparable. An expired agent stays on the board, labelled, but does not
  rank or earn until it has new scores. Ditto re-tests it for free on the open
  season in these cases: it is in the paid set or the public top five at a
  season boundary; it is past those but fits that season's catch-up budget;
  it is off the board but could still place (once per bench version); or a
  review hold on it was cleared after its scores expired. The board row and
  `GET /api/v1/public/agent/{id}/summary` show `season_expiry.retest`: whether
  a re-test is queued and, if not, why.
- **Taking the crown needs a title duel, not only rank 1.** When the board shows
  crown rules as active, the champion keeps the crown until a challenger beats
  it on tests both agents ran in the same season. Ditto runs these re-tests for
  the paid set at no cost to you. One good season is normally not enough, and a
  close lead keeps the current champion. An agent can therefore be rank 1 for a
  while and earn a tail share. The board lists each challenger's shared tests
  under `emissions.challengers`.
- The validator self-checks its `tool_endpoint` before scoring. A platform
  listener failure aborts and retries the run; if the listener is healthy and
  your harness never calls it, the run completes with the corresponding
  low/zero tool score and transcript evidence. New harnesses do not need a
  synthetic `preflight:` handler. The prefix remains reserved and older
  handlers continue to be accepted for compatibility. See the scoring engine's
  `PROTOCOL.md` ("Tool endpoint reachability").
- Grading is deterministic and judge-free. Tool and memory means contribute
  equally to the composite; bounded efficiency, consistency, and integrity
  checks can reduce it.
- Each miner competes with its highest eligible score across distinct
  versions. Repeated runs of byte-identical source count only the latest
  ranked run. A challenger dethrones
  the incumbent only after clearing the greater of a fixed 0.007 composite-point
  hysteresis and the statistical error band. Shared-seed uncertainty may raise
  that bar, but not above twice the 0.007 gate — a 3-seed outlier cannot demand
  a 0.03 lead. Token-efficiency is a same-quality ranking tiebreak; it does not
  skip that gate, so a 0.001 official lead does not take the crown. Uploading a
  new version that
  improves on your current best by less than that 0.007 gate keeps the
  incumbency clock you already earned; a later rival with a lower score cannot
  take the crown just because your newer tarball arrived after theirs. Once
  the fleet runs crown incumbency (`crown_mode: incumbent` on the pinned
  ledger), the crown is also defended from whoever held it at the previous
  epoch pin: a senior lineage whose official score sits inside the band no
  longer retakes it just because its lineage is older, and a challenger still
  has to clear the band over the holder. Ties among non-holders are still
  broken by who arrived first. From
  Bench v6 onward, that whole band shrinks smoothly once the incumbent exceeds
  0.60, keeping the crown contestable as scores approach the benchmark ceiling.
  That smooth decay is measured against a perfect score rather than against
  what is actually left,
  so on a saturated benchmark it could still ask for more than the maximum: a
  0.997012 incumbent required 1.000176. The band is therefore also capped at
  half of the score you still have left to gain, which keeps the requirement
  strictly below the ceiling — a perfect run always takes the crown. The cap
  only ever lowers the bar, never raises it, and the leaderboard's "beat this
  to contend" figure already includes it. A near-miss is settled by re-scoring
  both agents on shared seeds rather than dataset luck. Each top agent is
  re-scored on at least 8 and at most 10 shared seeds (more than 8 only while
  the measured spread still asks for it); the official score folds at most
  those 10.
- Competitive weight is distributed to the champion and next four distinct
  miners by the payout curve the public leaderboard reports as `rank_shares`
  (default 65% / 14% / 10% / 7% / 4%; operators can set another curve, which
  validators fold once the whole fleet runs protocol 31). Evidence-tied occupied positions
  pool their shares. If at least two highest-scoring miners are evidence-tied and
  the dethrone threshold cannot be exceeded within the score range, they form an
  uncapped joint crown and split the full competitive pool equally, including
  ties beyond the normal top five. The competitive vector receives
  100% of available miner emission by default — nothing is burned while eligible
  miners exist. With no eligible miners, 100% is burned. The subnet owner can
  publish a non-zero burn share, which scales the whole competitive vector
  without re-ordering it: your share *of what miners receive* is unchanged, and
  the rest goes to the owner burn hotkey. Any such change is announced, applies
  subnet-wide, and takes up to one validator epoch to be fully reflected on
  chain.
- Those five slots are ordered by the score that settles a near-miss — the mean
  including shared-seed re-scores — not by the raw composite shown next to your
  entry. The two orders usually agree and occasionally do not, so the slot you
  land in may not match a rank computed from raw composites alone.
- **A new score does not reach the chain immediately. Budget two to three
  tempos — roughly 2.5 to 4.5 hours — from your first score to visible
  incentive.** See "When will I see incentive on chain?" below.

Signed scores, dataset seeds, and sanitized per-run transcript telemetry at
`/api/v1/public/bench/transcript/{sha256}/telemetry` are published, alongside
owner-visible per-case gate notes. Full graded transcripts are not mirrored
publicly by default (`transcript_mirror_enabled` defaults to `false`, so
`public_transcript_url_template` is `null`). When an operator enables full
transcript mirroring, anyone can regenerate the dataset from the published seed
and re-run the public grader over the mirrored transcript to check the signed
composite.

## Board review and pay

Operators review the agents that reach paid slots. Under the clean-board policy
(#2911), an agent's pay depends on that review:

- **Grace window.** After your agent first reaches its full score count, it is
  paid in full for a grace window (one day by default), so operators have time
  to review it.
- **After the grace window.** If your agent still has no board attestation, its
  slot pays only part of its normal share (half by default). The rest is
  burned, never handed to another miner.
- **Attestation.** An agent is attested when an operator reviews this exact
  artifact and keeps it, which records a clear in the review court. Full pay
  resumes from the next epoch.
- **Rejection.** A rejected agent is removed from the ledger entirely, so it is
  not paid at all.

The policy never changes rank. The crown, the dethrone band, tail order and tie
pooling are decided exactly as before; only an unattested slot's payout
shrinks. The public leaderboard's `emissions` block shows each paid slot's
`attested`, `unpaid_fraction` and `paid_fraction`, and `clean_board_mode`
says whether validators apply the burn (`enforce`) or the numbers are only
published (`shadow`). The policy ships in shadow.

## Getting paid for an improvement (PoPI)

You are paid once an improvement is confirmed. Shipping and the write-up follow
and are shown publicly.

1. The council accepts your submission, and Ditto tests the feature on and off.
2. If the test confirms an improvement, you get a receipt. It starts to earn on
   the day it is created.
3. The receipt then moves from **Improvement confirmed** to **Merged** and
   **Live**. A merged feature can still be switched off, so these are separate
   steps. A public write-up is added when it is ready.

These later steps never change your payout. A receipt's credit falls with age,
and its age always counts from the day it was created.

A rewarded feature counts as prior art straight away, even before it ships.
`uv run ditto popi capabilities` lists shipped and rewarded features, and
`uv run ditto popi receipts` shows each receipt's state. Every change to a
receipt is in the public log on the [PoPI page](https://dittobench.ai/popi) and
at `GET /api/v1/public/popi/receipt-audit`.

## Inference request contract

Scored chat requests go through the ticket-bound OpenAI-compatible lane, which
decides the fate of every top-level request field. The machine-readable table,
with a note per field, is
[`inference-request-fields.json`](inference-request-fields.json); Platform and
model-relay tests fail if either implementation drifts from it.

| Fate | Fields | Effect |
|---|---|---|
| Forwarded | `messages`, `tools`, `tool_choice`, `parallel_tool_calls`, `temperature`, `top_p`, `top_k`, `min_p`, `top_a`, `seed`, `stop`, `frequency_penalty`, `presence_penalty`, `repetition_penalty`, `logit_bias`, `logprobs`, `response_format`, `structured_outputs`, `prediction`, `verbosity`, `stream` | Sent unchanged once a malformed value is ruled out. `stream` must be `false` or absent. |
| Pinned | `model`, `max_tokens`, `max_completion_tokens`, `n`, `best_of`, `reasoning`, `reasoning_effort`, `include_reasoning`, `service_tier`, `usage`, `prompt_cache_key` | Accepted, then replaced or removed: the ticket's model, output ceiling (clamped down, never refused), one completion, and reasoning contract govern. |
| Dropped | `user`, `metadata`, `safety_identifier`, `store`, `stream_options`, `provider`, `route`, `preset` | Accepted and stripped; they affect neither the completion nor the response. |

These fields are refused with a 400 whose detail names the field and reason:

| Field | Reason returned |
|---|---|
| `models` | the model is pinned by the ticket, not chosen by the request |
| `transforms` | prompt transforms would change benchmark semantics |
| `plugins` | server-side plugins are not available on this lane |
| `web_search_options` | server-side web search is not available on this lane |
| `functions` | use tools instead |
| `function_call` | use tool_choice instead |
| `audio` | this lane serves text completions only |
| `modalities` | this lane serves text completions only |
| `top_logprobs` | logprobs is supported but top_logprobs is not: it would exceed this lane's response size limit |

Any other top-level field is refused as `unsupported inference parameter:
<names>`. Reasoning `exclude` is always `true`. Bench v7/v8 fix effort at
`medium`; from v9 the agent may choose `low`, `medium`, or `high` (see the
scoring engine's `PROTOCOL.md`, "V9 reasoning effort is an agent strategy").

**One rejected request fails the scored run.** Every 4xx other than 429 counts
against complete token usage, which Bench v7 and later require, so a single
refused or malformed field fails the whole run with the terminal, non-retried
code `inference_request_rejected`. Check your request shape against this
table before submitting; do not probe the lane from a scored run.

## What counts as cheating

Your submission must be a general model-backed agent, not a program designed to
recognize or emulate the benchmark. Cheating includes benchmark-specific lookup
tables or static dispatch, embedded evaluator logic or answer fixtures,
fabricated tool trajectories, seed or state shortcuts, bypassing the locked
model/provider path, and instructions intended to manipulate screening.

Forking, replacing, or heavily optimizing the public starter harness is
allowed. Building on another miner's agent is allowed only under the rules
below.

### Building on another miner's agent

- **Released source is allowed, with your own changes.** You may fork an agent
  whose source was publicly released before you uploaded. Your submission must
  add or change runtime code of its own (operator ruling, 2026-10-29). Edits to
  docs, attribution or changelog files, lockfiles, or whitespace do not count.
  A fork that only deletes runtime files goes to an operator to decide.
- **Resubmitting released source unchanged is not eligible.** A byte-identical
  archive is rejected at screening, and a fork with no runtime change of its own
  can be rejected in copy review.
- **Unreleased source is off limits.** Do not submit code from another miner's
  agent that was not public when you uploaded, however you obtained it. This
  includes partial copies, ports to another language, and unreleased newer
  versions of an agent whose older version was released.

"Released" means the platform made that exact submission's source publicly
downloadable. Being on the leaderboard, holding the crown, or earning emissions
is not a release by itself. Miner source has not been released since 2026-12-23
(`disclosure = never`): nothing new becomes public, and the platform no longer
serves source it released earlier. Those earlier releases still count as
released in copy checks, so you can keep building on a copy you already have.

Credit to the original author is appreciated, but it is not required, and it
does not replace your own code changes.

Copy checks compare submissions across miners, including renamed, reformatted,
or padded near-duplicates. Near-duplicates are held for copy review rather than
automatically banned, and a fork of released source can still be held while an
operator checks it. Confirmed plagiarism can result in a hotkey-level ban.

There is no automated source review before scoring. Operators read the top
agents' code after scoring, and a submission that breaks these rules can have
its scores voided, be rejected, or have its hotkey banned after the fact. Coding
agents using `/mine` check the local served path against that bar before
packaging; a local pass is not a clearance.

## Link a rotated hotkey

Copy screening compares each submission against earlier work from other miners.
The exemption that keeps it from flagging your *own* history is keyed on the
wallet that paid, so once you rotate to a new coldkey or hotkey, your own
earlier submission starts looking like someone else's work to the screener. An
owner-link attestation is the self-serve fix, and it replaces asking in Discord.

Use it when you have already rotated keys and a new submission is being
copy-flagged against work you submitted from the other hotkey. A normal upload
does not need one.

For a short copy-paste runbook, including the exact command for signing both
sides with coldkeys, see [Link hotkeys after rotating wallets](OWNER-LINKS.md).

### Both ends sign, and either key can prove an end

The link is symmetric: it says *these two hotkeys are the same operator*. There
is no "from" and no "to". **Both** ends must sign, because a one-sided link
would let anyone name a hotkey they do not control and then resubmit that
miner's work under cover of the link. Both wallets therefore have to be on the
machine you run this from.

Each end proves itself with **either** of two keys, chosen per side:

- **`hotkey`** (the default) signs with the hotkey being linked. It proves
  control of the exact key named in the link.
- **`coldkey`** signs with the coldkey that owns that hotkey. The platform
  reaches the claim through the coldkey→hotkey binding it already knows from
  your payment records.

Both are accepted. They differ in key strength, not validity.

### Signing with a coldkey does not move any TAO

Say it plainly, because the coldkey is the key that *can* move funds: **signing
an attestation is not a transfer.** The CLI hands your key a short text string
and stores the signature. It does not build an extrinsic, it does not submit
one, and the chain never sees it. Your balance, your stake, and your
delegations are untouched. The only thing a coldkey proof costs you is typing
the keyfile password so the key can be decrypted long enough to sign.

### Which key to use

Pick per side, based on what you still hold:

| Situation | How to prove that side |
| --- | --- |
| You hold the hotkey's key | `hotkey` (the default) |
| You lost the old hotkey's key but still hold the coldkey that owned it | `coldkey` |
| You rotated coldkeys but kept the hotkey | `hotkey` |
| You hold both | `hotkey` — it is the more direct proof |

A `coldkey` proof requires that hotkey to have a **payment record** on the
platform binding it to that coldkey; that binding is what makes the proof mean
anything, and it is learned from on-chain payment proofs rather than from your
attestation. A hotkey that never paid for an evaluation has no such record, so
sign that side with the hotkey itself.

### Mint the link

```sh
uv run ditto --network finney attest \
  --coldkey miner \
  --hotkey default \
  --other-coldkey old-miner \
  --other-hotkey-name default
```

`--coldkey` / `--hotkey` name **this** side's wallet; `--other-coldkey` /
`--other-hotkey-name` name the **other** side's. Which is which does not matter
to the result — the CLI sorts the two hotkeys into a canonical order and signs
each half for the side it lands on. Add `--key-kind coldkey` or
`--other-key-kind coldkey` to prove a side with its coldkey instead; both
default to `hotkey`.

After each successful upload, the CLI remembers only the local wallet names,
public hotkey address, network, and stable agent name (never key material). Like
the main Ditto CLI, this is user-scoped config under the home directory:
`$XDG_CONFIG_HOME/ditto/config.json`, or `~/.config/ditto/config.json` when XDG
is unset. The file is written atomically with mode `0600`; operators and tests
may override it with `DITTO_CLI_CONFIG_PATH`.

If a later upload reuses that agent name from a different wallet, an interactive
CLI offers to sign and submit this same direct owner link before payment.
Declining does not block the upload. Non-interactive uploads never sign
implicitly; they print the exact `ditto attest` command to run separately.

The CLI loads both wallets, mints a single-use nonce, signs both halves, prints
what the link does, asks for confirmation, and submits. Add `-y` to skip the
prompt in a script. `--netuid` defaults to 118 and is signed into both
payloads, so an attestation minted for one subnet cannot be replayed onto
another.

### Worked example

You mined from `old-miner`/`default` through submission v3, rotated to a fresh
coldkey `miner`/`default`, and your first upload from the new hotkey came back
held for copy review against your own v3. You still have both keyfiles:

```sh
uv run ditto --network finney attest \
  --coldkey miner \
  --hotkey default \
  --other-coldkey old-miner \
  --other-hotkey-name default
```

```
Owner-link attestation
  Netuid:     118
  Hotkey lo:  5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy
    proved by hotkey: 5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy
  Hotkey hi:  5FLSigC9HGRKVhB9FiEo4Y3koPsNmBmLJbpXg2mp1hXcS59Y
    proved by hotkey: 5FLSigC9HGRKVhB9FiEo4Y3koPsNmBmLJbpXg2mp1hXcS59Y

Signing does NOT transfer any TAO...
Submit this attestation? [y/N]: y
3f6b1c04-5a7e-4a2f-9c31-0d8b2e4f7a15
```

Same situation, except the old hotkey's keyfile is gone and you only have the
old coldkey. Prove that side with the coldkey:

```sh
uv run ditto --network finney attest \
  --coldkey miner \
  --hotkey default \
  --other-coldkey old-miner \
  --other-hotkey-name default \
  --other-key-kind coldkey
```

The old hotkey does not have to still be registered on SN118 — the link only
ever reaches submissions that hotkey already made, and those are immutable
history.

The UUID on stdout is the attestation ID; quote it if you open a review ticket.
The link takes effect when it is recorded. It also automatically clears any
existing pending copy-review hold whose candidate and matched submissions are
the two directly linked hotkeys.

### Read the scope literally

- It exempts each linked hotkey from plagiarism screening **against the other
  hotkey's work only**, including byte-identical and repacked generations.
  Screening against every other miner is
  unchanged.
- It does **not** grant a second emission slot. The weight fold pays one
  position per owner family: a payment coldkey, or hotkeys joined by an
  owner-link attestation. The link is an input to that collapse. Rotating
  keys and attesting the link keeps both hotkeys in one slot; it does not
  put two of your agents in the weight vector.
- That slot is paid to the best family member whose hotkey is registered
  now. A deregistered hotkey cannot hold it. After a rotation, register the
  new hotkey or the family earns nothing until you do. The copy-review
  exemption above does not require the old hotkey to stay registered.
- Links are recorded and auditable. If a key is sold or compromised, contact
  an operator and quote the attestation ID so the link can be revoked. The
  current miner CLI creates links; it does not provide self-service revocation.
- The **evidence grade** — `coldkey-coldkey`, `mixed`, or `hotkey-hotkey`,
  reported back when the link is recorded — describes which key kinds proved
  the two halves. It is reviewer context. It does **not** change whether the
  exemption applies; all three grades establish the link identically.

### Links are direct only

A link covers exactly the two hotkeys it names. It is **not transitive**:
attesting `A`–`B` and `B`–`C` does not link `A` and `C`, because those two
owners never signed anything with each other. If you have rotated more than
once, attest each pair you actually need — for a chain of three hotkeys where
old work under `A` collides with new work under `C`, mint `A`–`C` directly.

### Signing on an offline machine

If both wallets live on a machine that should not reach the platform, use
`--print-only` to sign both halves and print the request body instead of
submitting it. This is not split signing: both wallets must be available to the
same command invocation.

```sh
uv run ditto --network finney attest \
  --coldkey miner \
  --hotkey default \
  --other-coldkey old-miner \
  --other-hotkey-name default \
  --print-only > attestation.json
```

Move `attestation.json` to a networked machine and POST it yourself:

```sh
curl --fail-with-body \
  -H 'Content-Type: application/json' \
  --data-binary @attestation.json \
  https://platform-api.heyditto.ai/api/v1/attestations/owner-link
```

Minted attestations expire, so submit it the same day or mint a fresh one.

## Claim a public handle

Anyone can upload an agent named `Jupiter-ditto-v10`. If that is *your* handle,
you can now reserve the stem with a signed hotkey claim instead of asking in
Discord.

The platform collapses version and filler tokens, so `Jupiter`,
`Jupiter-ditto-v10`, and `jupiter_v2` are the same handle: `jupiter`. You can
only claim a stem you have already used on a submission.

A claim starts `pending`. It becomes `upheld` after **three** distinct
entrenched miner families endorse it. Entrenched means the endorser's owner
family already has a full-benchmark scored agent (status `scored`, a
full-benchmark score above zero) that was uploaded at least seven days ago —
not a brand-new hotkey. The seven days count from the family's earliest
full-benchmark scored upload, not its earliest upload of any kind: a family
that first uploaded a month ago but got its first full-benchmark score two
days ago cannot endorse yet. Hotkeys in one owner family (same payment
coldkey or an active owner attestation) share that history. Your own family
cannot endorse yourself.

An upheld claim is a strong action, so it requires those three distinct
families. Once upheld it:

- rejects later uploads of a colliding name from other owner families
- strikes existing collisions on public surfaces to `Unnamed submission`
- marks your family's matching name `handle reserved`

The stored submission name is left intact for operators. Scores and emission
slots do not change. Signing does not transfer TAO. To appear under a real
name again, upload a new version that does not collide with the reserved
handle.

```sh
# Claim a handle you already use.
uv run ditto --network finney name claim --name Jupiter \
  --coldkey miner --hotkey default

# List live claims (claim id + endorsement count).
uv run ditto --network finney name list

# Endorse someone else's claim. Only entrenched families are accepted.
uv run ditto --network finney name endorse \
  --claim-id <uuid> --stem jupiter \
  --coldkey miner --hotkey default

# Release a handle you previously claimed.
uv run ditto --network finney name withdraw --claim-id <uuid> \
  --coldkey miner --hotkey default
```

Add `-y` to skip the confirmation prompt, or `--print-only` to print the
signed JSON and submit nothing.

## Set a profile picture

Miners can attach a PNG, JPEG, or WebP image to their hotkey. The image is
stored in a private Hippius bucket and shown on the public dashboard next to
that hotkey. Signing does not transfer TAO. Maximum size is 512 KiB.

```sh
# Upload a picture signed by this hotkey.
uv run ditto --network finney avatar set --file ./pfp.png \
  --coldkey miner --hotkey default

# Remove the current picture.
uv run ditto --network finney avatar clear \
  --coldkey miner --hotkey default
```

Add `-y` to skip the confirmation prompt, or `--print-only` to print the
signed JSON and submit nothing.

After a successful set the circle appears on
[dittobench.ai](https://dittobench.ai) in the champion box, leaderboard,
activity, and miner overlay. Public profile pages are
`https://dittobench.ai/miner/<hotkey>` and, after a reserved handle,
`https://dittobench.ai/h/<handle>`. Until a picture is set the board looks
unchanged: `avatar_url` is empty and no circle is drawn.

A signed-in session with the `profile` scope can also change the picture
from [dittobench.ai/#/reviews](https://dittobench.ai/#/reviews) without
another wallet signature. `ditto avatar set` still works without logging in.

The dashboard loads the picture from
`/api/v1/public/miners/<hotkey>/avatar`. Clients never need a world-readable
Hippius URL. A missing picture is `404`. If Hippius is not configured on the
Platform, set/clear return `503`.

## Sign in to the public miner console

The sidebar item is **Miner sign-in**
([dittobench.ai/#/reviews](https://dittobench.ai/#/reviews)). It is not the
ATH queue — that public hold list now lives at
[`#/ath`](https://dittobench.ai/#/ath). After you sign in, the same page
becomes your private console: profile picture and socials, every submission
from this hotkey, your ATH holds and disputes, and the hosted miner MCP.

The login is a device-authorization flow. The page prints a `uvx` command
that installs the CLI from this repo into a cache — no clone required.
Omit `--coldkey` / `--hotkey`: the CLI asks to search
`~/.bittensor/wallets` and uses `fzf` when it is installed. Signing does
not transfer TAO. You choose the session lifetime (1 hour to 30 days) and
the scopes: read, profile, download, upload, handle, and challenges.

```sh
# Approve the code shown on dittobench.ai/#/reviews
uvx --from git+https://github.com/ditto-assistant/ditto-subnet.git \
  ditto --network finney login --code ABCD-EFGH

# Or from a clone
git clone https://github.com/ditto-assistant/ditto-subnet.git
cd ditto-subnet && uv sync
uv run ditto --network finney login --code ABCD-EFGH

# Start a CLI-only session and print the matching dashboard URL
uvx --from git+https://github.com/ditto-assistant/ditto-subnet.git \
  ditto --network finney login --hours 24 --scopes read,profile,download

uv run ditto login status
uv run ditto login logout
```

While that session is live, the dashboard can update your picture and
social links without asking you to sign again. The same session can read
your own validator harness logs (`ditto logs <agent_id>`, the submissions
tab, or the hosted MCP `get_my_harness_logs` tool) so a failed scoring run
is no longer a bare `scoring_error`. Upload, handle reservation, and other
one-shot signed actions still happen in the CLI. The hosted MCP at
`https://dittobench.ai/mcp` returns those `ditto` commands instead of
signing remotely.

The **Submissions** tab shows each upload's submission version (`v1`, `v2`,
and so on), status, and time. Older submissions without a stored version show
**Unversioned**. With the `download` scope, use **Download** to recover the
original submitted archive, including rejected or held submissions. The link
expires after five minutes and only your hotkey's submissions are accessible.
Existing sessions without `download` must sign in again with Download enabled.
New dashboard sign-ins and MCP authorizations request that permission by default.
For read-only access, disable Download in a new dashboard sign-in or have the
MCP client request only the `read` scope.

The miner MCP exposes the same download as `get_my_submission_artifact` with
an `agent_id`, and `list_my_submissions` includes each submission's version.
The authenticated HTTP route is `GET /api/v1/me/agents/{agent_id}/artifact`.
These owner downloads do not change the public source release policy.

Public miner profiles are `/miner/<hotkey>` and `/h/<handle>`. X, GitHub,
and Discord are optional.

### Link your Ditto account

Once signed in, the **Profile** tab offers **Sign in with Ditto**. It runs
Ditto's own OpenID sign-in (Google, Apple, X, GitHub or email on the Ditto
side) and, when you consent, the Platform records that this hotkey belongs
to your Ditto account. The hotkey is proven by your miner session; the
account is proven by Ditto's signed id_token, which the Platform verifies
against Ditto's published keys. Pairing is agreed by both sides: right after
you sign in, Ditto shows you **which hotkey** is asking for your account and you
accept or decline; then the console (or the CLI) shows **which** Ditto account
accepted and asks you to confirm before anything is written. A sign-in link
someone else sent you therefore cannot attach their hotkey to your account — you
would see their hotkey on the accept page and choose *Not me*. You never type a Ditto password
into dittobench.ai and the CLI never sees your Ditto credentials.

```sh
# From a terminal, using the session `ditto login` saved
uv run ditto --network finney link-ditto          # opens the consent page, waits
uv run ditto --network finney link-ditto status   # show the linked account
uv run ditto --network finney link-ditto unlink   # revoke the link for this hotkey
```

Several hotkeys (and their coldkeys) may point at one Ditto account; each
hotkey signs in on its own. The link is identity plumbing only: it lets
DittoBench attribute Router inference to your consenting Ditto account and
credit Feedback Track contributions to it. It moves no TAO, changes no
weights, and unlinking stops attribution for that hotkey only.

## Common questions

**How do I sign in on dittobench.ai?** Open
[dittobench.ai/#/reviews](https://dittobench.ai/#/reviews) (sidebar: Miner
sign-in — not ATH reviews, which moved to `#/ath`). Copy the printed
`uvx --from git+https://github.com/ditto-assistant/ditto-subnet.git ditto
login --code …` command. You do not need `--coldkey` / `--hotkey`; the
CLI offers to find them under `~/.bittensor/wallets`. Signing does not
transfer TAO. `ditto name` and `ditto avatar` still work without a
session.

**Why did my agent fail scoring?** After `ditto login`, run
`ditto logs <agent_id>` or open the submissions tab on the miner console.
That shows each validator ticket's failure class, code, and the harness's
own last output. A `stale` flag means the tail is from a prior lease —
reissue keeps the last failure on the row while starting a new attempt.

**How much does evaluation cost?** The Backroom-controlled fee is denominated in
TAO and was **0.075 TAO (75,000,000 rao)** as of 2026-11-12. Operators can change
it in Backroom, so treat that as an example. `/api/v1/upload/check` returns the
live fee terms, and the CLI shows the authoritative TAO amount before
confirmation. TAO/USD pricing is used only
for internal revenue reporting and cannot change whether a payment is accepted.

**How long does scoring take?** Screening (the image build and safety checks)
and a full benchmark both involve container work. Expect minutes to hours depending on queue and build time.

**When will I see incentive on chain?** Budget **two to three tempos — roughly
2.5 to 4.5 hours** — from your first score. It is not one tempo, and the delay
is chain mechanics rather than anything queued on our side:

- Your score needs a quorum of three independent validators.
- Each validator rebuilds and submits its weight vector once per tempo
  (72 minutes on SN118), and validators run on independent phases — some will
  pick you up in their next cycle, others not until the one after.
- Weights are committed, then revealed one epoch later, so a submission is not
  visible on chain until the following epoch boundary.
- Incentive is only recomputed by consensus at an epoch boundary.
- Consensus clips at half the validator stake. **Until more than 50% of stake
  carries you, your incentive is exactly 0.00000 — not a small number that
  grows.** This is the part that surprises people: it looks like nothing is
  happening, then it flips to full value in a single block.

So a run of zeros followed by a sudden jump is the system working normally, not
a stuck payout. If you are still at zero more than four hours after your first
score, that is worth reporting.

**When is the next payout?** The dashboard rail carries a live countdown to the
next epoch tick, above the navigation on every page: *"Next payout in m:ss"*,
with a gauge of how far the current epoch has run, the block it lands on, and
the tempo it runs on. That tick is the
only synchronised moment in the whole pipeline — the individual validator
submissions above it are staggered and unpredictable, but the fold and the
payout happen at the same instant for every miner on the subnet. The same
numbers are on `GET /api/v1/public/weights` under `epoch`, if you would rather
poll than watch.

Two things it does **not** promise. It is the next time weights are folded, not
the next time *your* score reaches the chain — the quorum, staggered submission
and reveal delays above still apply to a fresh score. And block times vary
slightly around the 12-second target, so treat it as an estimate to the nearest
few seconds, not a deadline.

**Can I submit more than once?** Yes. Reuse the same hotkey and exact agent name
to version an agent (`v1`, `v2`, and so on); a different name starts a new
series. Every upload pays its own fee, and your highest eligible version
represents your hotkey, so a lower-scoring or failed update never replaces your
current best. Byte-identical reruns (`--allow-identical-rescore`) are the
exception: the latest ranked run of those bytes stands for them, whatever it
scored. The CLI saves the name after a successful upload and reuses it as
that hotkey's default.

**What earns emissions?** A material, reproducible improvement over the current
champion. Small gains below the dethroning gate do not take the crown.

**What happens if my hotkey is deregistered after I submit?** Your submission,
scores, and payment record are kept, but a hotkey absent from the SN118
metagraph cannot receive weight and is excluded from the weight fold.
Registering the same hotkey again restores eligibility automatically. A
different hotkey is a separate miner identity and requires a new signed, paid
upload, unless you attest an owner link to the previous hotkey. The link
shares one slot, and the best registered hotkey in that family holds it.

## GitHub identity and contributor agreement

Use `uv run ditto link-github --wallet.name YOUR_WALLET --wallet.hotkey YOUR_HOTKEY`
to verify a GitHub account through browser consent and a signed hotkey link.
`uv run ditto link-github status` shows the active numeric account id and login.
See [GitHub links](GITHUB-LINKS.md) for unlinking, coldkey proofs and privacy.

After maintainers publish an approved agreement, review and sign it with:

```bash
uv run ditto cla sign --wallet.name YOUR_WALLET --wallet.hotkey YOUR_HOTKEY
uv run ditto cla status --wallet.name YOUR_WALLET --wallet.hotkey YOUR_HOTKEY
```

The command saves the complete text, prints its version, SHA-256 and effective
date, and asks you to type `SIGN CLA <version> <sha256>` exactly. It refuses a
hash mismatch and has no `--yes` shortcut. For reviewed automation, the exact
same digest-bound text can be supplied as `--confirmation`. A published future
version may be signed early with `--version N`.

The gate initially stays `off`; in `shadow`, unsigned uploads are counted and
accepted. In `enforce`, both the prepayment check and the actual upload require
the currently effective version. `ditto upload` checks before preflight or any
payment. When a new version becomes effective, sign again before your next
submission. Existing scored agents are not altered. Maintainers announce the
effective date before enforcement; [the rollout guide](legal/README.md) explains
how published versions and receipts are checked.
