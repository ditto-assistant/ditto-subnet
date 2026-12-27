import { For, Show, createResource, type JSX } from "solid-js";
import { getJSON } from "../../lib/api";
import { API_BASE } from "../../lib/config";
import { relTime } from "../../lib/format";
import type { PopiReceiptAuditPage, PopiReceiptAuditRow } from "../../types/popi";

const PAGE_SIZE = 25;

const ACTIONS: Record<PopiReceiptAuditRow["action"], string> = {
  mint: "Minted",
  update: "Updated",
  revoke: "Revoked",
};

const FIELDS: Record<string, string> = {
  blog_post_url: "Write-up",
  private_merge_attestation_sha: "Merge proof",
  shipped_at: "Live since",
  taper_started_at: "Payout clock",
  revoked_at: "Revoked",
  feature_slug: "Feature",
  impact_tier: "Tier",
  miner_hotkey: "Hotkey",
  track: "Track",
};

/** The append-only receipt log, for one receipt or for all of them. */
export function ReceiptLog(props: { receiptId?: string }): JSX.Element {
  const [log] = createResource(
    () => props.receiptId ?? "",
    (id) =>
      getJSON<PopiReceiptAuditPage>(
        `/public/popi/receipt-audit?limit=${PAGE_SIZE}` +
          (id ? `&receipt_id=${encodeURIComponent(id)}` : ""),
      ),
  );
  const page = () => (log.error ? undefined : log());
  return (
    <>
      <Show when={log.error}>
        <p class="popi-note" role="alert">
          The receipt log could not be loaded.
        </p>
      </Show>
      <Show when={log.loading}>
        <p class="popi-note">Loading the receipt log…</p>
      </Show>
      <Show when={page()}>
        {(data) => (
          <>
            <Show when={data().items.length === 0}>
              <p class="popi-note">No entries yet.</p>
            </Show>
            <ol class="popi-log">
              <For each={data().items}>
                {(entry) => (
                  <li data-testid="popi-log-entry">
                    <strong>{ACTIONS[entry.action]}</strong>{" "}
                    <span title={entry.created_at}>{relTime(entry.created_at)}</span> by{" "}
                    {entry.operator_role}
                    <Show when={!props.receiptId}>
                      {" "}
                      · receipt <code class="popi-mono">{entry.receipt_id.slice(0, 8)}</code>
                    </Show>
                    <Show when={entry.backfilled}>
                      {" "}
                      <span class="popi-badge status-neutral">Backfilled</span>
                    </Show>
                    <p>{entry.reason}</p>
                    <ul>
                      <For each={entry.changes}>
                        {(change) => (
                          <li>
                            {FIELDS[change.field] ?? change.field}: {change.old ?? "not set"} →{" "}
                            {change.new ?? "not set"}
                          </li>
                        )}
                      </For>
                    </ul>
                  </li>
                )}
              </For>
            </ol>
            <Show when={data().count > data().items.length}>
              <p class="popi-note">
                Showing the newest {data().items.length} of {data().count}. Read the rest at{" "}
                <a href={API_BASE + "/public/popi/receipt-audit?limit=200"}>/popi/receipt-audit</a>.
              </p>
            </Show>
          </>
        )}
      </Show>
    </>
  );
}
