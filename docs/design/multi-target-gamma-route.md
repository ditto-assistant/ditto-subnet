# Multi-Target Gamma Routing (`SN118 -> SN117 / SN94 / SN75`)

This design extends Ditto's dry-run SN118 Gamma route controller (`docs/design/sn117-gamma-route.md`) from a single-target EveryFrame (SN117) controller to a multi-target Gamma Integration Standard V1.3 controller supporting:

- **SN117 (EveryFrame)** — video evaluation spend
- **SN94 (Cathedral)** — dedicated AMD SEV-SNP enclave capacity for SN118 builds and scoring
- **SN75 (Hippius)** — decentralized S3 artifact storage (future target)
- Up to 16 total whitelisted Bittensor Gamma targets (`MAX_GAMMA_SHARES = 16`)

## Key Invariants

1. **Dry-run only (no signer in Platform):** `mode` remains `Literal["off", "dry_run"]`. Platform never loads a coldkey or signs an extrinsic; every `would_set` decision emits an unsigned `AdminUtils.sudo_set_subnet_emission_weights_v2` signing request with canonical SHA-256 `digest`.
2. **Owner-slot funding only:** All Gamma shares are funded exclusively from the SN118 Owner slot (18%). Burn, Recycle, Validator (49%), and Miner (33% floor) stay byte-identical.
3. **Aggregate cap (`max_total_gamma_bps <= 1000`):** Combined Gamma emissions across SN117 + SN94 + SN75 (and any other target) are bounded by `max_total_gamma_bps` (default `1000` bps = 10% of SN118 total emission). When another target already consumes part of the budget, increases on the active target are clamped to the remaining step-aligned headroom and stamped with `"aggregate_gamma_cap_reached"`.
4. **Zero-migration backwards compatibility:** Existing single-target SN117 settings revisions continue to validate unchanged via `GammaRouteSettings.effective_targets()`. Usage history queries filter by `evidence->>'target_netuid'` (defaulting legacy rows without `target_netuid` to `117`), so spend series remain isolated per target without requiring a schema migration.

## SN94 (Cathedral) Default Preset

`cathedral_default_target_settings()` provides the initial Phase 2 SN118 -> SN94 dry-run policy:

| Parameter | Value | Rationale |
|---|---|---|
| `target_netuid` | `94` | Cathedral subnet on Finney |
| `service_hotkey` | `5FQsFkui1UvS7S7Sf3JAqN9FPCR7RmufSEZTGuVPPN5EDmsN` | On-chain `Services(94, ...)` |
| `balance_url` | `https://cathedral.computer/v1/gamma/balance` | Gamma V1.3 public balance endpoint |
| `low_watermark_usd` | `$100.0` | Pilot dedicated-hotel floor |
| `high_watermark_usd` | `$300.0` | ~2–4 weeks of pilot spend reserve |
| `cap_bps` | `100` (1.0%) | Hard per-target ceiling (~$22/day @ 0.95 eff) |
| `step_bps` | `25` (0.25%) | Quarter-percent discrete steps |
| `mode` | `"off"` | Explicit operator activation required |
