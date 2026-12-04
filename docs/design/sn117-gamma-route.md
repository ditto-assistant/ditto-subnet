# SN118 emission to SN117 gamma: on-demand routing

Status: dry-run only. The code observes the chain and records decisions.
Nothing in this repository signs, holds a key, or changes the SN118 emission
split. A human turns routing on by signing a request the controller
prepares (see [Runbook](#runbook-turning-it-on)).

Owner direction (2026-12-04): route SN118 emission into SN117 gamma so Ditto
can pay EveryFrame for video. Route only as much as needed, on demand, and
keep a reserve. Do not overpay SN117.

Related: Jira SN-501 (chain gamma standard), the research note
`~/.t3/video-platform/research/bittensor-video-subnets.md`, and
[`omniaura/gamma-go`](https://github.com/omniaura/gamma-go) (Gamma
Integration Standard V1.3).

## Summary

- One extrinsic sets the share: `AdminUtils.sudo_set_subnet_emission_weights_v2`.
  It replaces SN118's whole emission split, and the gamma share is the slot
  `Gamma { netuid: 117 }`. The share can be at most 10%. The owner may change
  the split at most once every 360 blocks, and never in the last 10 blocks of
  a tempo.
- The signer is the SN118 owner **coldkey**, or a delegate holding its `Owner`
  proxy. No proxy type allows only this call. `Owner` also covers every other
  owner hyperparameter. So the controller cannot run unattended without
  holding broad owner authority. Instead it produces signing requests for a
  human.
- The reserve has two parts, and the controller counts both:
  - unspent SN117 gamma in the SN118 owner hotkey's deposit, read from chain
    storage `GammaDeposits(117, owner_hotkey)`;
  - EveryFrame's `remaining_usd` for that hotkey, read from its public
    `/gamma/balance` endpoint.
- At today's prices, 1% of SN118 emission is worth about **$25/day** of SN117
  gamma.
- The controller is a watermark controller with a forecast horizon:
  - 0% when the reserve is at or above the high watermark;
  - ramp up when spend would breach the low watermark within the horizon;
  - ramp down when the forecast would overshoot the high watermark.

  It changes the share in steps of 25 bps, at most once a day, with an
  emergency stop. Across five 60-day synthetic demand traces it was never
  short of funds. It routed 25% less than the smallest single static share
  that is safe for all five traces. It came within 1.4% of the total routed by
  a per-trace static share chosen with perfect hindsight.
- Platform owns the controller: policy revisions, audited decisions and the
  loop. Backroom MCP exposes it through `get_gamma_route` and
  `set_gamma_route_settings`.

## 1. The extrinsic (verified)

All facts below were checked at Finney finalized blocks 9,650,519–9,650,605
(runtime `specVersion` 498). They were checked against
[RaoFoundation/subtensor](https://github.com/RaoFoundation/subtensor) `main`
@ `24df82f1` (2026-12-02), whose `runtime/src/lib.rs` declares
`spec_version: 498`.

| Fact | Value | Source |
|---|---|---|
| Call | `AdminUtils.sudo_set_subnet_emission_weights_v2(netuid, split)`, pallet 19, `call_index(120)` | `pallets/admin-utils/src/lib.rs` ~L3035–3070. The encoded call starts `0x1378` (live metadata, `compose_call`, read-only) |
| `split` | `BoundedVec<(EmissionSlot, u64), 21>`. Slots must be strictly ascending: `Burn < Recycle < Owner < Validator < Miner < Gamma{netuid}`. A slot left out is zero | `pallets/subtensor/src/subnets/emission_weights.rs` L86–89, L208–225, L597–660 |
| Granularity | Each slot is a `u64` part of `u64::MAX`. The five slots plus the gamma shares must sum to **exactly** `u64::MAX` | `validate_subnet_emission_weights` L488–535 |
| Gamma cap | Each share is at most `floor(u64::MAX·10/100)` (10%). A subnet may have at most 16 shares, and a target must be whitelisted and have gamma enabled | `MAX_GAMMA_EMISSION`, L79–81, L621–640 |
| Other slot rules | owner ≤ 33%; burn + recycle ≤ 33%; validator ≤ 50% and above root's live baseline; miner ≥ 33%; no gamma shares on a leased subnet | L495–523, L547+ |
| Rate limit | `SubnetEmissionWeightsRateLimit` = **360 blocks** (live). The limit is per subnet and applies to the owner. Root is exempt | `utils/rate_limiting.rs` L41–46; storage `lib.rs` L4036–4044 |
| Freeze window | Refused during the last `AdminFreezeWindow` = **10 blocks** of the SN118 tempo (`AdminActionProhibitedDuringWeightsWindow`) | `utils/misc.rs` L56–81 |
| Last change | `LastRateLimitedBlock{OwnerHyperparamUpdate: (118, EmissionWeights)}` = block 9,412,610 | live storage |
| Signer | `ensure_subnet_owner_or_root`: a signed origin equal to `SubnetOwner(118)` = `5HGXqHbQ…UYiAN` (coldkey). The owner **hotkey** cannot sign it | `utils/misc.rs` L12–23 |
| Proxy | `ProxyType::Owner` (index 1) allows `SubnetManagementCalls`, which include the v2 call. So do `NonCritical`, `NonTransfer` and `NonFungible` (`AdminAll`), and `Any` | `runtime/src/proxy_filters/mod.rs` L45, L82–150; `call_groups.rs` L684–736 |
| Narrow proxy? | **None.** `Owner` also allows tempo, burn, mechanisms, identity, gamma enable and the rest. `GammaSpend` denies everything (`proxy_type_filter` L187). An `Owner` proxy can have an announcement delay (`docs/guides/proxies.mdx`, "Subnet owners specifically") | as above |

### Current state (live, block 9,650,554)

| Item | Value |
|---|---|
| `SubnetGammaEmission(118)` | `[]`. **The current share is 0%** |
| `SubnetEmissionWeights(118)` | `[0, 0, 3320413933267719290, 9038904596117680291, 6087425544324152034]` = burn 0, recycle 0, owner 18%, validator 49%, miner 33% |
| `SubnetGammaEmissionWhitelisted(117)` / `SubnetGammaEnabled(117)` / `GammaEnabled` | true / true / true |
| SN117 service | `Services(117, 5G9K4zDr…iptHEf)` = `https://app.everyframe.studio/services.json` (btauth/1, `max_spend` 1000, "1 Gamma = 1 USD") |
| SN118 owner hotkey | `5HEouuDa…B2jPRReb`, owned by the owner coldkey (conversion would credit it) |
| `GammaDeposits(117, owner hotkey)` | none. **Chain reserve $0** |
| EveryFrame `/gamma/balance?hotkey=<owner hotkey>` | `credited_usd 0.00, used_usd 0.00, remaining_usd 0.00`. **EveryFrame reserve $0** |
| SN118 leased | no (`SubnetUidToLeaseId` absent) |

**Which slot pays.** The miner slot is at its 33% floor, and validator dividends
are not ours to cut. So the gamma share comes out of the **owner** slot (18%),
and goes back into it when the share drops. Routing converts part of the
owner cut into SN117 gamma, which the chain credits to the owner hotkey
anyway. Every other slot stays byte-identical. See `route_split` in
`apps/platform/ditto/chain_gamma_route/split.py`.

Do not use `btcli subnets emission set-value --slot gamma:117`. It rescales
all five slots proportionally, which would push the miner slot below 33%, and
the chain would refuse it. Sign the exact whole split in the signing request.

## 2. The reserve and accrual

**Reserve = chain deposit + EveryFrame credit**, in USD (1 gamma = $1):

1. `GammaDeposits(117, hotkey).balance / 1e9` for the SN118 owner hotkey, plus
   any `reserve_hotkeys` the owner later moves gamma to (`move_gamma`). This
   is gamma not yet spent at EveryFrame.
2. EveryFrame `GET /api/v1/gamma/balance?hotkey=…` → `remaining_usd`. This is
   gamma already spent at EveryFrame's service (`GammaSpent(117, service,
   hotkey)`) and credited by EveryFrame, but not yet used by renders.

The two can disagree only in timing. A `spend_gamma` is credited on
EveryFrame's next finalized read. `used_usd` is the cumulative render spend,
and the controller derives Ditto's spend rate from it.

**How conversion works.** Source: `run_coinbase.rs` L383–391, `gamma.rs`
L306–392 and `docs/concepts/emission-weights.mdx` "Gamma shares".

1. Every block, `share · alpha_out` accrues to `PendingGammaEmission(118)`.
2. At each SN118 epoch (tempo 360 blocks, about 72 minutes), the pending alpha
   is allotted to `UnconvertedGammaEmission(118, 117)`.
3. That alpha is sold for TAO, with a floor 2% below the higher of SN118's
   fast-moving and spot prices.
4. The TAO buys SN117 alpha, with a ceiling 2% above the lower of SN117's two
   prices. The SN117 alpha is burned.
5. The SN117 alpha is valued at `min(SubnetGammaPrice(117), spot) × TAO/USD`
   and credited as gamma to the owner deposit at the owner hotkey on SN117.
6. From runtime 495, a deposit that the conversion opens has no daily spend
   cap.
7. Any alpha the pools cannot absorb waits for the next epoch. It also waits
   while a price is outside its bounds, the TAO/USD feed is stale, or the
   owner coldkey does not own the owner hotkey.

Accrual estimate, in USD per hour per basis point:

```
alpha_out_per_block × 300 blocks/h × SN118 spot (TAO/alpha) × TAO/USD × efficiency / 10_000
```

Live inputs:
- `SubnetAlphaOutEmission(118)` = 1.0 alpha per block;
- SN118 spot = 3,587.68 TAO / 1,596,881 alpha = 0.0022467;
- `TaoUsdPrice.accepted` = $160.87–162.19;
- `efficiency` = 0.95, which covers the two bounded trades, swap fees and the
  gamma mark.

**Result: about $0.0103/h per bps, about $24.8/day per 1%, and about $124/day
at a 5% share.** The full 10% cap is about $248/day. Every decision records
the estimate, so the operator can recalibrate `conversion_efficiency` against
real `GammaEmissionMinted` events once routing runs.

## 3. The controller

Pure code with no I/O: `apps/platform/ditto/chain_gamma_route/controller.py`.

**Inputs.**
- `reserve_usd`, from §2.
- `spend_usd_per_hour`: the larger of the 24-hour and 7-day growth rates of
  EveryFrame `used_usd`. These come from the controller's own audited
  readings, so it reacts to a burst within a day, and a quiet day does not
  erase the week. With fewer than two readings since the last counter reset,
  spend is *unknown*, not zero, and the controller holds. Only an emergency
  stop or a reserve at or above the high watermark still act then.
- `current_bps`, read from chain.
- `accrual_usd_per_hour_per_bps`, from §2.
- The last change block and the chain rate limit, both read from chain.

**Policy (defaults).**

| Parameter | Default | Why |
|---|---|---|
| `low_watermark_usd` | 150 | Covers about 2.5 days at the 60 USD/day demo pace, longer than a weekend without a signer |
| `high_watermark_usd` | 600 | Above this we stop routing. At most about 10 days of typical spend is ever pre-paid to SN117 |
| `horizon_hours` | 72 | Longer than the human signing latency plus a tempo of conversion lag |
| `cap_bps` | 500 (5%) | Half the chain's 10%; keeps 13% of the owner cut. Raise only by policy revision |
| `step_bps` | 25 | The share moves in 0.25% steps (≈ $6/day); smaller moves are noise |
| `min_change_blocks` | 7,200 (~1 day) | At most one signature a day; the chain floor is 360 |
| `emergency_stop` | false | When true the target is 0%, waiting only for the chain floor |

**Rule** (`decide`):

```
forecast = reserve + (accrual·current − spend)·horizon
mid      = (low + high) / 2

emergency_stop                 → target 0                        (urgent)
reserve ≥ high                 → target 0
forecast < low                 → target = ceil_step((mid − reserve)/horizon + spend) / accrual,
                                  capped; never below current     (urgent if reserve < low)
forecast > high and current>0  → target = same formula, never above current
otherwise                      → hold
```

- **Hysteresis.** The controller acts only when the forecast leaves the band
  `[low, high]`, and changes come in whole `step_bps` steps. When it acts, it
  aims at the middle of the band, not at the edge it crossed, so the next
  decision has room before it acts again.
- **Change interval.** A change waits for `max(min_change_blocks, chain rate
  limit)` after the last change. Three kinds of change wait only for the
  chain limit:
  - an emergency stop;
  - a ramp-up while the reserve is already below the low watermark;
  - a cut back down to a lowered cap.
- **Cap shortfall.** If even the cap cannot reach the band within the horizon,
  the decision is flagged `cap_insufficient`.

**Checks that block an increase** (a decrease is always allowed). An increase
is held if any of these is true:
- the target is not whitelisted or has gamma disabled;
- SN118 is leased;
- the owner coldkey does not own the owner hotkey;
- EveryFrame's service is not registered;
- there is no TAO/USD feed;
- the accrual estimate is zero (no SN118 price or emission).

If the EveryFrame balance or the stored spend history cannot be read, the
controller records a **hold** and never ramps.

**Signing requests.** A decision that would change the share produces a
`SigningRequest` (`apply_path.py`). It contains:
- the exact `sudo_set_subnet_emission_weights_v2` call, as the whole split in
  u64 parts;
- the chain split it was computed against;
- a sha256 `digest` of the canonical call;
- the earliest block it may be signed;
- the preconditions the signer must re-check.

`ProtectedApplyPath` is the typed interface a real signer would implement.
The only implementation is `RefusingApplyPath`, which always raises.

### Simulation (`chain_gamma_route/simulation.py`, asserted in `ditto/tests/chain_gamma_route/test_simulation.py`)

**Setup.**
- 60 days per trace, one step per SN118 tempo.
- Accrual at the live price.
- The reserve starts at the band middle ($375).
- The controller sees only past spend.
- A human signs each request 6 tempos (≈7 h) after the decision.

**Traces.**
- `steady`: about $40/day ± 50%.
- `weekly_campaigns`: $15/day, plus two $150/day campaign days each week.
- `growth`: ramps from $10 to $120/day.
- `idle_then_spike`: $2/day, then one $200 day, then $20/day.
- `diurnal`: about $60/day, concentrated in eight hours.

**Baselines.**
- *hindsight*: the smallest static share that keeps the reserve at or above
  $150 on that trace, chosen knowing the whole trace.
- *robust*: one static share that is safe for every trace (2.50%). This is
  what an operator has to pick without knowing demand in advance.

Results: total gamma routed in USD (equal to SN118 emission sold), with the
reserve's range over the run.

| Trace | Demand | Dynamic routed | Dynamic reserve min–max | Changes | Hindsight static | Robust 2.50% routed (final unspent) |
|---|---:|---:|---:|---:|---:|---:|
| steady | 2,421 | **2,301** | 220–485 | 8 | 1.50% → 2,243 | 3,739 (1,693) |
| weekly_campaigns | 3,357 | **3,378** | 143–610 | 20 | 2.25% → 3,365 | 3,739 (756) |
| growth | 3,873 | **3,740** | 214–518 | 5 | 2.50% → 3,739 | 3,739 (241) |
| idle_then_spike | 832 | **861** | 161–518 | 6 | 0.50% → 748 | 3,739 (3,282) |
| diurnal | 3,706 | **3,742** | 256–566 | 9 | 2.50% → 3,739 | 3,739 (408) |
| **total** | | **14,022** | | | 13,833 | 18,693 |

**What the results show.**
- No trace had a shortfall.
- The reserve stayed within 0.9×low and 1.1×high, and inside the band for
  97.7% or more of every trace.
- The controller routed 25% less than the robust static share; the excess
  static routing piles up as unspent SN117 gamma.
- It came within 1.4% of the hindsight optimum in total. The worst single
  trace was 15% over hindsight: `idle_then_spike`, where the week-long spend
  window keeps the share up after the spike.
- It made at most 20 changes in 60 days. That is the human signing load at
  these defaults. Raising `min_change_blocks` lowers it, at the cost of a
  wider reserve swing.

## 4. Where it runs

The controller sits in **Platform**, with **Backroom** as its read and control
surface. This follows the CLAUDE.md ownership map:
- Platform owns durable policy, persistence and audit.
- The validator stays stateless.
- Backroom is the operator console and MCP. CLAUDE.md says to err toward more
  Backroom visibility.

| Piece | Path |
|---|---|
| Pure controller, split math, simulation, signing request, apply-path interface | `apps/platform/ditto/chain_gamma_route/` |
| Read-only chain snapshot (one finalized block hash) | `apps/platform/ditto/chain/gamma_route_read.py` |
| EveryFrame balance reader (public GET, no credential) | `apps/platform/ditto/chain_gamma_route/everyframe.py` |
| Dry-run evaluation and loop | `apps/platform/ditto/api_server/gamma_route.py` (`GammaRouteLoop`, started with the other Platform background tasks) |
| Admin API | `GET/POST /api/v1/admin/gamma-route` (`endpoints/admin_gamma_route.py`) |
| Config | `gamma_route_settings_revisions`: append-only policy revisions with checksum, actor and reason; `expected_revision` guard; confirmation `APPLY GAMMA ROUTE SETTINGS` |
| Audit trail | `gamma_route_decisions`: one append-only row per evaluation. It holds the block, inputs, reasons, forecast, the full chain evidence, and the signing request on `would_set`. UPDATE and DELETE are rejected by trigger |
| Backroom MCP | `get_gamma_route` (read), `set_gamma_route_settings` (write; partial settings merge onto the effective policy) |

**Default after deploy.** No revision is seeded, so `mode` is `off` and the
loop only re-reads the settings once a minute. Setting `dry_run` starts
chain and EveryFrame reads every `interval_seconds` (default 15 min) through
Platform's existing finalized-read substrate transport. There is no `apply`
mode; adding one would need a new reviewed change.

## Runbook: turning it on

Every step is a human action. Keys never touch Platform, Backroom or an agent.

1. **Observe.** In Backroom, call
   `set_gamma_route_settings{expectedRevision: 0, settings: {mode: "dry_run"},
   reason, confirmation: "APPLY GAMMA ROUTE SETTINGS"}`. Then use
   `get_gamma_route` to watch decisions for a day or more, so the spend
   estimate has history. An empty reserve gives
   `would_set 0 → 500 bps (cap_insufficient)`. That is the bootstrap fill.
2. **Choose the policy.** Adjust the watermarks, cap and interval with further
   revisions. To fund the first fill without emission, mint SN117 gamma with
   TAO instead: `btcli gamma mint --netuid 117 …` to a hotkey listed in
   `reserve_hotkeys`.
3. **Sign a request.** Take the newest `would_set` decision's
   `signing_request`, then:
   - Re-read SN118's split on chain. It must equal `current_split`, and the
     runtime must still be `spec_version` 498. If either differs, wait for
     the next decision.
   - Build the exact `call` with the owner coldkey's offline or hardware
     wallet, or with a dedicated `Owner` proxy delegate. The proxy is
     preferable; add an announcement delay to it. polkadot.js "Extrinsics"
     → `adminUtils.sudoSetSubnetEmissionWeightsV2` works for this.
   - Check that the encoded call starts with `0x1378`, and that the u64 parts
     match `proposed_split` digit for digit. They must sum to
     18446744073709551615.
   - Submit at or after `earliest_block`, and not in the last 10 blocks of
     the SN118 tempo.
4. **Verify.** The next decision reads the new `current_bps` from chain. After
   the next SN118 epoch, check for a `GammaEmissionMinted` event and the
   deposit growing in `evidence.deposits`.
5. **Spend.** The owner hotkey, or a hotkey the owner coldkey `move_gamma`s
   to, signs `spend_gamma(5G9K4zDr…iptHEf, 117, amount)`. The amount can be
   at most EveryFrame's `max_spend` of 1000, and at least 0.1 gamma. The same
   hotkey then calls EveryFrame with btauth/1. Spending is outside this
   controller.
6. **Stop.** Set `emergency_stop: true`. The next decision is a signing
   request to 0%, and the chain returns any unconverted alpha to the miners'
   pending emission. Sign that request as in step 3.

**Automating the signer later** needs three things:
- an explicit owner decision to put an `Owner` proxy (broad owner authority)
  under a service key, or a future narrow proxy type in subtensor;
- an implementation of `ProtectedApplyPath` outside Platform, behind the
  protected signing path that re-checks every precondition;
- a reviewed PR adding a mode that calls it.

None of that exists today.

## Open questions

1. Which hotkey spends at EveryFrame: the owner hotkey itself, or a dedicated
   video hotkey funded by `move_gamma`? A dedicated hotkey limits what a
   compromised video service could spend. It goes in `reserve_hotkeys`.
2. Is 5% the right default cap, and 18% → 13% the right floor for the owner
   cut?
3. Should the TAO-mint path (no emission) fund the initial fill, with
   emission routing used only to sustain the reserve?
4. How should EveryFrame credit appear in the public treasury audit feed
   (SN-501 question 17)?
