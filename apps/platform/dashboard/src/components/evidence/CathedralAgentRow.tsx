// Per-agent Cathedral attestation summary row for the agent evidence drawer.
// Stays hidden when mode is off and no attestations/leases exist for the agent
// (or when the endpoint is unavailable).
import { createQuery } from "@tanstack/solid-query";
import { Show } from "solid-js";
import type { Accessor, JSX } from "solid-js";

import { queryClient } from "../../data/queryClient";
import { getJSON } from "../../lib/api";
import { relTime } from "../../lib/format";
import type { CathedralEvalMode } from "../overview/CathedralOverviewCard";

export interface PublicCathedralAgentStatus {
  agent_id: string;
  mode: CathedralEvalMode;
  verified: number;
  rejected: number;
  pending: number;
  latest_bundle_sha256?: string | null;
  latest_verdict?: "verified" | "rejected" | null;
  latest_at?: string | null;
}

export function isCathedralAgentStatus(value: unknown): value is PublicCathedralAgentStatus {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.agent_id === "string" &&
    typeof candidate.mode === "string" &&
    typeof candidate.verified === "number" &&
    typeof candidate.rejected === "number" &&
    typeof candidate.pending === "number"
  );
}

export function CathedralAgentRow(props: { agentId: Accessor<string> }): JSX.Element {
  const query = createQuery<PublicCathedralAgentStatus>(
    () => {
      const id = props.agentId();
      return {
        queryKey: ["public", "cathedral-eval", "agent", id] as const,
        queryFn: ({ signal }) =>
          getJSON<PublicCathedralAgentStatus>(
            `/public/cathedral-eval/agents/${encodeURIComponent(id)}`,
            signal,
          ),
        enabled: Boolean(id),
        retry: false,
        staleTime: 60_000,
      };
    },
    () => queryClient,
  );

  const status = (): PublicCathedralAgentStatus | undefined => {
    if (query.isError) return undefined;
    return isCathedralAgentStatus(query.data) ? query.data : undefined;
  };

  const visible = (): boolean => {
    const view = status();
    if (!view) return false;
    return view.mode !== "off" || view.verified > 0 || view.rejected > 0 || view.pending > 0;
  };

  const summaryParts = (view: PublicCathedralAgentStatus): string[] => {
    const parts: string[] = [];
    if (view.verified > 0) parts.push(`${view.verified} verified`);
    if (view.pending > 0) parts.push(`${view.pending} pending`);
    if (view.rejected > 0) parts.push(`${view.rejected} rejected`);
    if (parts.length === 0) parts.push(`no bundles (${view.mode})`);
    if (view.latest_bundle_sha256) {
      parts.push(`bundle ${view.latest_bundle_sha256.slice(0, 12)}`);
    }
    if (view.latest_at) parts.push(relTime(view.latest_at));
    return parts;
  };

  return (
    <Show when={visible() && status()}>
      {(view) => (
        <div data-cathedral-agent-status={view().agent_id}>
          <dt>Cathedral attestation</dt>
          <dd>{summaryParts(view()).join(" · ")}</dd>
        </div>
      )}
    </Show>
  );
}
