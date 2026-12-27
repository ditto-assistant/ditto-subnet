# LongMemEval v9 confirmation core

This package is the bounded Go runtime for issue #385. It remains a shadow-only
confirmation dimension until calibration and activation work explicitly promote
a profile. It does not change v8 scoring or run for ordinary base-v9 jobs.

## Imported provenance

The runtime preserves the LongMemEval adapter condition already audited in this
monorepo under `integrations/longmemeval` and dittobench-api#78:

- cleaned LongMemEval-S SHA-256:
  `d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`;
- Hugging Face revision:
  `98d7416c24c778c2fee6e6f3006e7a073259d48f`;
- LongMemEval source revision:
  `9e0b455f4ef0e2ab8f2e582289761153549043fc`;
- public harness revision:
  `c3caa8e2c19f8a41a0610b9f7db774f97643dd9c`;
- public tool-catalog dependency revision: `ef3af0387b46`; and
- adapter condition: `longmemeval-s-cleaned-native-memory-tools-v2`.

The loader verifies the complete source bytes against the frozen profile before
returning a selected case set. It streams metadata and then retains only the
selected rows, avoiding expansion of the roughly 265 MiB JSON file into the
multi-gigabyte in-memory form seen by the research Python adapter.

## Preserved adapter behavior

- Each selected question receives one isolated user/store namespace.
- User, case, session, and pair identifiers are keyed UUID-shaped aliases.
- Case execution order is independently keyed; history order is not changed.
- Assistant-first, user-only, odd-length, and same-role-adjacent histories are
  represented without inventing turns.
- Contentless pairs are removed.
- Reused logical pair identities use last-write-wins, matching harness upsert
  behavior.
- `/run` receives the original question, the question date in the established
  system prompt, and the exact four native memory tools.
- Question type, question ID, answer-session IDs, `has_answer`, source session
  IDs, answer provenance, profile/dataset identity, and grader state never cross
  the harness boundary.

The `Judge` interface is deliberately trusted and receives the complete private
row plus hypothesis. Its production implementation must call the pinned,
unmodified official LongMemEval evaluator behavior. The core does not invent a
replacement heuristic or edit the official prompt.

## Budget and evidence boundary

`Executor.Execute` requires:

- a caller-supplied cryptographic projection key of at least 32 bytes;
- a positive wall-clock limit derived by #387 from the remaining ticket TTL;
- frozen request, prompt-token, completion-token, total-token, and authoritative
  USD-micro cost limits in the profile; and
- a dedicated trusted `ProviderMeter` session beginning at zero.

The meter is sampled after every seed, run, and judge operation. Provider/model
identity drift, fallback, missing receipts, non-authoritative cost, counter
rollback, or a cap overrun aborts the bundle. Harness-reported token counts are
ignored. No partial score or evidence is returned.

Signed evidence uses schema version 2. Its canonical typed JSON binds the
validator-observed total `latency_ms` together with artifact, bench version,
profile, dataset, case-set, score, ordered capability, and every provider lane
field. Decoding is presence-sensitive: a measured score or provider cost of
zero is valid, while an omitted/null zero-valued field, unknown or duplicate
field, or trailing JSON is rejected before signature verification.

The final scheduler/signer integration is intentionally small: #387 opens a
dedicated provider-accounting session, supplies the remaining ticket duration,
the content-addressed dataset reader, artifact SHA-256, frozen shadow profile,
and projection key, then calls `Execute`. `ExecutionResult` retains the raw
selection privately and exposes validation-gated `Validate`/`Digest` methods;
only its `Evidence` field may enter the signed report. The durable cache key remains
`(artifact_sha256, bench_version, profile_checksum)`.

## Private Bench v10 deep-history profile

The same trusted executor can validate an offline Bench v10 profile without
making v10 reachable from the active v9 confirmation transport. V10 uses
independent selection, case-set, and projection domains; at least eight cases
from each of the six capability strata; and content-bound per-case floors of 55
sessions and 400,000 UTF-8 history bytes (roughly the 100k-token scale). A selected row below either floor
fails before projection or harness seeding. V9 omits these fields, retains its
frozen checksum and domains, and remains the only advertised confirmation wire.

The checked-in `testdata/profile-v1.json` caps are fixture values, not launch
calibration. No p50/p95 runtime, provider cost, or composite weight is claimed
here.

## Trusted provider runtime

`NewProviderSession` is the production transport boundary for one confirmation
bundle. A session exposes an OpenAI-compatible reader handler for the screened
harness, the pinned official LongMemEval judge, and the `ProviderMeter` sampled
by `Executor`. The reader and judge lanes each require:

- the exact model and profile revision frozen by the LongMemEval profile;
- an exact OpenRouter route and exact response-provider identity;
- `provider.only` and `provider.order` with fallbacks disabled and provider data
  collection denied;
- a unique response ID plus authoritative prompt, completion, total-token, and
  `usage.cost` fields on every request; and
- the profile's request, token, integer USD-micro cost, and per-request deadline
  caps.

Receipt cost is accumulated as an exact rational from the provider response and
conservatively rounded up only when projected to signed integer USD micros. The
receipt-set digest commits the exact rational cost and every other receipt
field. A missing, duplicated, ambiguous, identity-drifting, or over-budget
receipt permanently poisons that session; no evidence can be produced.
Before authorization or provider contact, the session reserves request count,
the JSON body byte length as a conservative prompt-token upper bound, the
requested completion-token maximum, and their total against the remaining
frozen caps. If the public starter harness omits a completion maximum, the
relay injects the deterministic nonzero floor of the signed reader policy's
`MaxCompletionTokens / MaxRequests`; explicit maxima must be positive,
consistent, and no larger than that same signed-policy-derived limit. This
behavior adds no activation-only runtime knob. Concurrent calls reserve
independently. Exact provider
cost and exact prompt tokenization exist only on the authoritative receipt, so
a single dispatched request can still cross the remaining cost cap (or reveal
a provider contract violation); that unavoidable overshoot poisons the session
and can never become signed evidence.

The official judge reproduces the five upstream `officialJudgePrompt` branches
and `temperature: 0` / `n: 1` calling convention from LongMemEval revision
`9e0b455f4ef0e2ab8f2e582289761153549043fc`, while running the pinned production
judge model `deepseek/deepseek-v4.1-flash`
(`longmemeval-deepseek-v41-flash-together-v1`, routed via OpenRouter to
`together` / receipt provider `Together` with `allow_fallbacks: false`,
`require_parameters: true`, `data_collection: "deny"`, and `zdr: true`) at a
per-call completion cap of `officialJudgeMaxTokens = 8192` (sized for reasoning
tokens; see `docs/longmemeval-benchmark/judge-study/`). It fails closed on
malformed responses, empty completions, and completions truncated at the token
cap (`finish_reason == "length"`), and preserves upstream LongMemEval verdict
extraction by matching case-insensitive `"yes"` substring containment on the
trimmed completion. Reference answers and question types remain inside the
trusted judge and never cross the harness reader route.

Before invoking the judge, `Executor.Execute` runs the deterministic heuristic
pre-flagger `DetectJudgeInjectionSignals` (`injection.go`) over each untrusted
miner hypothesis to flag prompt-injection attempts (`instruction_override`,
`prompt_boundary_spoof`, `role_delimiter_spoof`, `verdict_forcing`). Flagged
cases are recorded strictly as non-scoring observational telemetry—emitting
allowlisted structured warning logs (never logging hypothesis text, questions,
or answers) and incrementing unsigned `ExecutionDiagnostics` counters
(`judge_injection_flagged_cases`, `judge_injection_signals`) outside `Evidence`
and canonical digests. The five `officialJudgePrompt` templates and substring
verdict parsing remain frozen in place to preserve upstream LongMemEval parity
and live scoring comparability; stronger scoring-path defenses such as
hardened/delimited judge prompts, dual-judge verification, or strict verdict
enforcement require a new versioned confirmation profile rather than an
in-place change to live scoring.

Provider credentials, cloud identities, and cloud secret references are not
accepted in execution profiles, environment variables, CLI flags, job payloads,
or scorer installation files. The validator signs its Platform lease. Platform
then issues three short-lived, ticket-scoped lane capabilities; the broker
exchanges the matching lane capability for each outbound reader, judge, or
embedding request and removes the authorization header after transport.

LongMem projection and ablation selection/projection material grants no access
to any service. The scorer derives domain-separated 32-byte values from the
stable signed bundle identity (bundle, agent, artifact, profile, settings, and
retest generation), and zeroes those runtime buffers during cleanup. Transport
retry changes to the ticket, slot, session, or deadline do not reshuffle the
selected population. No key file, GCP metadata call, Secret Manager client,
provider API key, or durable credential is present on a validator.
