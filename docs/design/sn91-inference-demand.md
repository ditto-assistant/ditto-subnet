# Forecast inference demand and simulate Gamma routes

Run from apps/platform with Python 3.12 or newer. This command never submits
an extrinsic or changes routing. It monitors one complete UTC hour at a time.
Pipe a fresh snapshot from a read-only meter after usage has settled.

## Try a synthetic replay

```sh
python3 - <<'PY' > sample.json
import json
one = 2**64 - 1
owner, validator = one * 18 // 100, one * 49 // 100
route = dict(eligible=True, traffic_bps=5000, gamma=0, credit_usd=10,
             usd_per_gamma=1, usd_per_bps_day=0.5, cap_bps=80)
print(json.dumps(dict(start_utc="2026-01-01T00:00:00Z",
    hourly_usd=[1.0]*168 + [2.0]*24 + [0.4]*24,
    weights=[0,0,owner,validator,one-owner-validator], gamma=[],
    owner_floor_bps=1500, routes={"28":route,"53":route})))
PY
python3 -m ditto.chain_gamma_route.inference --replay < sample.json
```

Supply exact integer chain weights in burn, recycle, owner, validator, miner
order and all existing Gamma entries as sorted [netuid, parts] pairs. Avoid
rounding u64 values through a floating-point JSON processor. Use balances at
the first decision. Confirm live route eligibility and provider acceptance
before setting eligible. Refresh quotes, weights and balances independently.

Reprice eligible requests in USD at the intended provider rates. Deduplicate
requests and count cache hits separately. Supply one number per UTC hour,
oldest first. Zero means confirmed idle. Reject incomplete telemetry upstream.
For two routes use a blended series and split by expected cost share totaling
10,000 bps. Each route takes unredeemed Gamma, its USD conversion, separate
spendable credit, a cap in bps of total emissions and the estimated daily USD
credit from one bp including conversion. Never count redeemed Gamma twice.

## Monitor and compare

```sh
python3 -m ditto.chain_gamma_route.inference < current.json
python3 -m ditto.chain_gamma_route.inference --recorded --replay < archive.json
```

Current mode needs at least 168 hours ending at the current UTC hour boundary.
Default demand is the median of seven daily totals. Stress uses their maximum.
Inspect reserve_hours (null for idle), forecast_gap_usd, stress_gap_usd and
cap_insufficient. A cap warning can mean the reserve cannot be replenished
even if today's demand is covered. The existing reserve controller targets
three days outside a two-to-four day band with one bp granularity. Idle demand
sets a zero target. Combined caps must preserve the owner floor. Other shares
stay fixed. Replay advances a day at a time, starting after seven days. Each
hour consumes available credit first, records uncovered demand as fallback,
then receives credit. Quotes stay constant. Settlement delays and competing
usage can increase shortfalls.

## Opt in to one paid SN91 forecast

See [Ephemeris](https://ephemeris.cascade.industries/docs) and the
[service manifest](https://api.cascade.industries/services.json).
Use --sn91 with EPHEMERIS_API_KEY or --gamma-signer /absolute/path/to/signer
with SN91_SPENDING_HOTKEY set to a dedicated funded public spending address.
The trusted executable reads the exact btauth/1 bytes from stdin and writes
a 0x-prefixed sr25519 signature. Keep owner keys out of this process.

Only enable this with approval to spend and disclose the last 168 aggregate
hourly amounts. The client requests 24 hourly ensemble predictions once.
Hourly medians are summed for planning. Summed hourly p90 values model stress
without estimating a daily percentile. Provider failure stops the run.
Save the private output and merge its recordings by cutoff into archive.json
alongside the complete series and initial snapshot. Use one forecast per
daily cutoff. Replay checks the input digest and never calls the provider.
Compare forecast.median_usd and baseline_usd against actual_usd on identical
days before relying on the forecasts.
