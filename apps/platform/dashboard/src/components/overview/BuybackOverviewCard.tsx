// Compact overview strip for SN118 submission-fee buyback-and-burn.
// Renders nothing while buyback is off with zero receipts (or if the endpoint
// is absent), matching GeneratorOverviewCard so the overview stays uncluttered.
import { Show } from "solid-js";
import type { JSX } from "solid-js";

import { useEndpoint } from "../../data/useEndpoint";
import { REFRESH_MS } from "../../lib/config";
import { dashboardHref } from "../../lib/router";
import {
  formatRaoAmount,
  isBuybackPayload,
  type PublicSubmissionFeeBuyback,
} from "../SubmissionFeeBuybackSection";

export function BuybackOverviewCard(): JSX.Element {
  const resource = useEndpoint<PublicSubmissionFeeBuyback>("/public/submission-fee-buyback", {
    pollMs: REFRESH_MS,
  });

  const data = (): PublicSubmissionFeeBuyback | undefined => {
    if (resource.error()) return undefined;
    const raw = resource.data();
    return isBuybackPayload(raw) ? raw : undefined;
  };

  const visible = (): boolean => {
    const view = data();
    if (!view) return false;
    return view.mode !== "off" || view.accounting.receipt_count > 0;
  };

  return (
    <Show when={visible() && data()}>
      {(view) => (
        <section class="gen-overview" aria-label="Submission-fee buyback and burn">
          <a class="gen-overview-link" href={dashboardHref("gamma")}>
            <strong>Fee buyback &amp; burn</strong>
            <span>
              {(view().buyback_burn_bps / 100).toFixed(0)}% ({view().mode})
            </span>
            <Show
              when={view().accounting.receipt_count > 0}
              fallback={
                <span>
                  Pending {formatRaoAmount(view().accounting.pending_obligation_rao, "TAO")}
                </span>
              }
            >
              <span>
                {formatRaoAmount(view().accounting.total_alpha_burned_rao, "α")}{" "}
                {view().burn_action === "recycle_alpha" ? "recycled" : "burned"}
              </span>
            </Show>
            <span class="gen-overview-go" aria-hidden="true">
              →
            </span>
          </a>
        </section>
      )}
    </Show>
  );
}
