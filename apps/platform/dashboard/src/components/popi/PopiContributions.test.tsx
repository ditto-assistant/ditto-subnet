import { cleanup, render, screen } from "@solidjs/testing-library";
import { afterEach, describe, expect, it, vi } from "vitest";

import { getJSON } from "../../lib/api";
import type { PopiContributionPreview } from "../../types/popi";
import { PopiContributions } from "./PopiContributions";

vi.mock("../../lib/api", async (original) => ({
  ...(await original<typeof import("../../lib/api")>()),
  getJSON: vi.fn(),
}));

const PREVIEW: PopiContributionPreview = {
  as_of: "2026-12-27T00:00:00Z",
  label: "Preview, not paid",
  notice: "This bucket pays nothing.",
  registration_notice: "While a hotkey is not registered, its share goes to others.",
  paid_share_bps: 0,
  preview_share_bps: 500,
  policy_owner_confirmed: false,
  agreement_published: false,
  target_repos: ["ditto-assistant/ditto-subnet"],
  hold_days: 7,
  max_active_credits_per_person: 12,
  target_active_credits: 4,
  tier_credits: { T1: 1, T2: 3, T3: 8 },
  open_tasks: 0,
  awaiting_tier: 0,
  entries: [
    {
      pr_url: "https://github.com/ditto-assistant/ditto-subnet/pull/7",
      pr_number: 7,
      github_login: "dev",
      task_slug: "fix-one",
      task_title: "Fix one",
      tier: "T2",
      tier_basis: "proposed",
      status: "blocked",
      blockers: [{ code: "cla_not_published", message: "Ditto has to publish one first." }],
      checked_at: "2026-12-27T00:00:00Z",
      merged_at: "2026-12-19T00:00:00Z",
      hotkey: "5F",
      hotkey_registered: false,
      active_credit: 3,
      counted_credit: 3,
      would_have_received_share: 0.0375,
    },
  ],
};

function serve(preview: PopiContributionPreview | Error): void {
  vi.mocked(getJSON).mockImplementation(async (path: string) => {
    if (path.startsWith("/public/popi/contributions/tasks")) {
      return { items: [], count: 0, limit: 50, offset: 0 };
    }
    if (preview instanceof Error) throw preview;
    return preview;
  });
}

describe("PopiContributions", () => {
  afterEach(cleanup);

  it("says nothing is paid, what blocks work and where an unregistered share goes", async () => {
    serve(PREVIEW);
    const { container } = render(() => <PopiContributions />);
    expect(await screen.findByText(/no contributor agreement is published yet/)).toBeVisible();
    expect(screen.getAllByText("Preview, not paid")).toHaveLength(2);
    expect(screen.getByText(/Would have received 3\.8% of PoPI|3\.75% of PoPI/)).toBeVisible();
    expect(screen.getByText(/its share goes to others/)).toBeVisible();
    expect(screen.getByText(/The linked hotkey is not registered/)).toBeVisible();
    expect(screen.getByText("Ditto has to publish one first.")).toBeVisible();
    expect(await screen.findByText("No task is open right now.")).toBeVisible();
    expect(container.textContent?.toLowerCase()).not.toMatch(/earned|owed/);
  });

  it("tells a proposal, an approval and a receipt apart", async () => {
    const entry = PREVIEW.entries[0]!;
    serve({
      ...PREVIEW,
      entries: [
        { ...entry, tier_basis: "proposed" },
        { ...entry, tier_basis: "approved", hotkey_registered: null },
        { ...entry, tier_basis: "receipt", hotkey_registered: true },
      ],
    });
    render(() => <PopiContributions />);
    expect(await screen.findByText(/Tier proposed, 3/)).toBeVisible();
    expect(screen.getByText(/Tier approved, 3/)).toBeVisible();
    expect(screen.getByText(/Receipt minted, 3/)).toBeVisible();
    expect(screen.getAllByText(/registration of the linked hotkey could not/)).toHaveLength(1);
  });

  it("offers a retry when the preview fails", async () => {
    serve(new Error("offline"));
    render(() => <PopiContributions />);
    expect(await screen.findByRole("button", { name: "Try again" })).toBeVisible();
  });
});
