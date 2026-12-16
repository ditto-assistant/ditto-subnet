// Compact overview strip for Cathedral (SN94) AMD SEV-SNP attested evals.
// Renders nothing while mode is off with zero attestations (or if the endpoint
// is absent), matching BuybackOverviewCard so the overview stays uncluttered.
import { Show } from "solid-js";
import type { JSX } from "solid-js";

import { useEndpoint } from "../../data/useEndpoint";
import { REFRESH_MS } from "../../lib/config";
import { relTime } from "../../lib/format";

export type CathedralEvalMode = "off" | "shadow" | "canary" | "cutover";

export interface PublicCathedralEvalStatus {
  mode: CathedralEvalMode;
  verified_count: number;
  rejected_count: number;
  last_verified_at?: string | null;
  shadow_agents_compared: number;
  shadow_agreement_rate?: number | null;
}

const MODES = new Set<string>(["off", "shadow", "canary", "cutover"]);

export function isCathedralStatusPayload(value: unknown): value is PublicCathedralEvalStatus {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.mode === "string" &&
    MODES.has(candidate.mode) &&
    typeof candidate.verified_count === "number" &&
    typeof candidate.rejected_count === "number" &&
    typeof candidate.shadow_agents_compared === "number"
  );
}

export function CathedralOverviewCard(): JSX.Element {
  const resource = useEndpoint<PublicCathedralEvalStatus>("/public/cathedral-eval/status", {
    pollMs: REFRESH_MS,
  });

  const data = (): PublicCathedralEvalStatus | undefined => {
    if (resource.error()) return undefined;
    const raw = resource.data();
    return isCathedralStatusPayload(raw) ? raw : undefined;
  };

  const visible = (): boolean => {
    const view = data();
    if (!view) return false;
    return view.mode !== "off" || view.verified_count > 0 || view.rejected_count > 0;
  };

  return (
    <Show when={visible() && data()}>
      {(view) => (
        <section class="gen-overview" aria-label="Cathedral attested evals">
          <div class="gen-overview-link">
            <strong>Cathedral evals</strong>
            <span>{view().mode}</span>
            <span>{view().verified_count} verified</span>
            <Show when={view().shadow_agreement_rate != null}>
              <span>
                {Math.round((view().shadow_agreement_rate as number) * 100)}% shadow agreement (
                {view().shadow_agents_compared})
              </span>
            </Show>
            <Show when={view().last_verified_at}>
              {(ts) => <span>last {relTime(ts())}</span>}
            </Show>
          </div>
        </section>
      )}
    </Show>
  );
}
