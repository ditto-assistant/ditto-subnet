import { For, Show } from "solid-js";
import type { JSX } from "solid-js";

import { useEndpoint } from "../data/useEndpoint";

export interface PublicSubmissionFeeBuybackReceipt {
  execution_id: string;
  policy_revision: number;
  burn_action: "burn_alpha" | "recycle_alpha";
  target_netuid: number;
  tao_spent_rao: number;
  alpha_burned_rao: number;
  block_number: number;
  block_hash: string;
  extrinsic_index: number;
  extrinsic_hash: string;
  executor_coldkey: string;
  created_at: string;
}

export interface PublicSubmissionFeeBuybackAccounting {
  generated_at: string;
  deposit_address: string;
  upload_fees_rao: number;
  readmission_fees_rao: number;
  gross_eligible_fees_rao: number;
  buyback_burn_bps: number;
  buyback_burn_pct: number;
  target_buyback_rao: number;
  executed_tao_rao: number;
  pending_obligation_rao: number;
  total_alpha_burned_rao: number;
  receipt_count: number;
  last_execution_at: string | null;
}

export interface PublicSubmissionFeeBuyback {
  policy_revision: number;
  mode: "off" | "shadow" | "enforce";
  buyback_burn_bps: number;
  buyback_burn_pct: number;
  burn_action: "burn_alpha" | "recycle_alpha";
  include_readmissions: boolean;
  target_netuid: number;
  accounting: PublicSubmissionFeeBuybackAccounting;
  recent_receipts: PublicSubmissionFeeBuybackReceipt[];
}

const RAO_PER_UNIT = 1_000_000_000n;

export function formatRaoAmount(rao: number | string | null | undefined, unit: string): string {
  if (rao === null || rao === undefined) return "–";
  const raw = typeof rao === "number" ? Math.trunc(rao).toString() : String(rao);
  if (!/^-?[0-9]+$/.test(raw)) return "–";
  const value = BigInt(raw);
  const sign = value < 0n ? "-" : "";
  const magnitude = value < 0n ? -value : value;
  const whole = new Intl.NumberFormat().format(magnitude / RAO_PER_UNIT);
  const fraction = (magnitude % RAO_PER_UNIT).toString().padStart(9, "0");
  let shown = fraction.slice(0, 4).replace(/0+$/, "");
  if (!shown && magnitude > 0n && magnitude < RAO_PER_UNIT) {
    shown = fraction.slice(0, 6).replace(/0+$/, "") || fraction.replace(/0+$/, "");
  }
  return `${sign}${whole}${shown ? "." + shown : ""} ${unit}`;
}

export function isBuybackPayload(value: unknown): value is PublicSubmissionFeeBuyback {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return (
    (record.mode === "off" || record.mode === "shadow" || record.mode === "enforce") &&
    typeof record.buyback_burn_bps === "number" &&
    record.accounting !== null &&
    typeof record.accounting === "object" &&
    Array.isArray(record.recent_receipts)
  );
}

const MODE_LABELS: Record<PublicSubmissionFeeBuyback["mode"], string> = {
  off: "Disabled",
  shadow: "Shadow (dry-run)",
  enforce: "Active (enforce)",
};

const ACTION_LABELS: Record<PublicSubmissionFeeBuyback["burn_action"], string> = {
  burn_alpha: "burn_alpha (permanent burn)",
  recycle_alpha: "recycle_alpha (subnet recycle)",
};

export function SubmissionFeeBuybackSection(): JSX.Element {
  const resource = useEndpoint<PublicSubmissionFeeBuyback>("/public/submission-fee-buyback", {
    pollMs: 60_000,
  });

  const data = (): PublicSubmissionFeeBuyback | undefined => {
    if (resource.error()) return undefined;
    const raw = resource.data();
    return isBuybackPayload(raw) ? raw : undefined;
  };

  return (
    <section
      class="gamma-policy"
      id="submission-fee-buyback"
      aria-label="Submission-fee buyback and burn"
    >
      <div class="gamma-section-title">
        <h3>Submission-fee buyback &amp; burn</h3>
        <Show when={data()}>
          {(view) => (
            <span>
              Policy revision {view().policy_revision} · SN{view().target_netuid}
            </span>
          )}
        </Show>
      </div>
      <p>
        Verified miner submission fees earmarked to buy back SN118 Alpha on Subtensor and burn or
        recycle it on chain. Every completed sweep publishes its finalized Finney proof below.
      </p>
      <Show when={resource.loading()}>
        <p role="status">Loading submission-fee buyback status…</p>
      </Show>
      <Show when={resource.error()}>
        <div role="alert">
          Submission-fee buyback status could not be loaded.{" "}
          <button class="btn" onClick={() => resource.refresh()}>
            Retry buyback status
          </button>
        </div>
      </Show>
      <Show when={data()}>
        {(view) => {
          const isIdleOff = () => view().mode === "off" && view().accounting.receipt_count === 0;
          const pctText = () => `${(view().buyback_burn_bps / 100).toFixed(2)}%`;
          return (
            <Show
              when={!isIdleOff()}
              fallback={
                <p class="gamma-notice">
                  Disabled (0%) · Submission-fee buyback-and-burn is currently off and no sweeps
                  have been executed yet. Verified eligible fees on deposit:{" "}
                  {formatRaoAmount(view().accounting.gross_eligible_fees_rao, "TAO")}.
                </p>
              }
            >
              <p class="gamma-notice">
                <strong>{MODE_LABELS[view().mode]}</strong> · {pctText()} of verified miner{" "}
                {view().include_readmissions ? "upload and readmission" : "upload"} fees via{" "}
                {ACTION_LABELS[view().burn_action]}.
              </p>
              <dl class="gamma-split">
                <div>
                  <dt>Buyback &amp; burn share</dt>
                  <dd>{pctText()}</dd>
                </div>
                <div>
                  <dt>TAO bought back</dt>
                  <dd>{formatRaoAmount(view().accounting.executed_tao_rao, "TAO")}</dd>
                </div>
                <div>
                  <dt>
                    SN{view().target_netuid} Alpha{" "}
                    {view().burn_action === "recycle_alpha" ? "recycled" : "burned"}
                  </dt>
                  <dd>{formatRaoAmount(view().accounting.total_alpha_burned_rao, "α")}</dd>
                </div>
                <div>
                  <dt>Pending obligation</dt>
                  <dd>{formatRaoAmount(view().accounting.pending_obligation_rao, "TAO")}</dd>
                </div>
              </dl>
              <p class="gamma-caption">
                Target buyback: {formatRaoAmount(view().accounting.target_buyback_rao, "TAO")} out
                of {formatRaoAmount(view().accounting.gross_eligible_fees_rao, "TAO")} gross
                eligible fees ({view().accounting.receipt_count}{" "}
                {view().accounting.receipt_count === 1 ? "sweep" : "sweeps"} recorded). Fee deposit
                address: <span class="gamma-address">{view().accounting.deposit_address}</span>.
              </p>
              <Show
                when={view().recent_receipts.length > 0}
                fallback={
                  <p class="gamma-caption">
                    No finalized on-chain buyback-and-burn sweeps have been recorded yet.
                  </p>
                }
              >
                <div class="gamma-table-scroll">
                  <table class="gamma-table">
                    <caption>Verified on-chain buyback &amp; burn receipts</caption>
                    <thead>
                      <tr>
                        <th>Time &amp; action</th>
                        <th>TAO spent</th>
                        <th>SN{view().target_netuid} Alpha</th>
                        <th>On-chain proof</th>
                      </tr>
                    </thead>
                    <tbody>
                      <For each={view().recent_receipts}>
                        {(receipt) => (
                          <tr>
                            <td>
                              <strong>{receipt.burn_action}</strong> · rev {receipt.policy_revision}
                              <small>{receipt.created_at}</small>
                            </td>
                            <td>{formatRaoAmount(receipt.tao_spent_rao, "TAO")}</td>
                            <td>{formatRaoAmount(receipt.alpha_burned_rao, "α")}</td>
                            <td class="gamma-address">
                              <a
                                href={`https://taostats.io/extrinsic/${encodeURIComponent(receipt.extrinsic_hash)}`}
                                target="_blank"
                                rel="noopener noreferrer"
                                title="View extrinsic on Taostats (opens in a new tab)"
                              >
                                {receipt.extrinsic_hash}
                              </a>
                              <small>
                                Block {receipt.block_number} · extrinsic {receipt.extrinsic_index} ·{" "}
                                {receipt.executor_coldkey}
                              </small>
                            </td>
                          </tr>
                        )}
                      </For>
                    </tbody>
                  </table>
                </div>
              </Show>
            </Show>
          );
        }}
      </Show>
    </section>
  );
}
