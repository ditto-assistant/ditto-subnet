import { cleanup, render, screen } from "@solidjs/testing-library";
import { afterEach, expect, it, vi } from "vitest";
import {
  formatRaoAmount,
  SubmissionFeeBuybackSection,
  type PublicSubmissionFeeBuyback,
} from "./SubmissionFeeBuybackSection";
import { BuybackOverviewCard } from "./overview/BuybackOverviewCard";
import { getJSON } from "../lib/api";

vi.mock("../lib/api", () => ({ getJSON: vi.fn() }));
afterEach(cleanup);

function makePayload(
  overrides: Partial<PublicSubmissionFeeBuyback> = {},
): PublicSubmissionFeeBuyback {
  return {
    policy_revision: 0,
    mode: "off",
    buyback_burn_bps: 0,
    buyback_burn_pct: 0,
    burn_action: "burn_alpha",
    include_readmissions: true,
    target_netuid: 118,
    accounting: {
      generated_at: "2026-12-13T17:00:00Z",
      deposit_address: "5DepositTestAddress",
      upload_fees_rao: 308_713_515_381,
      readmission_fees_rao: 0,
      gross_eligible_fees_rao: 308_713_515_381,
      buyback_burn_bps: 0,
      buyback_burn_pct: 0,
      target_buyback_rao: 0,
      executed_tao_rao: 0,
      pending_obligation_rao: 0,
      total_alpha_burned_rao: 0,
      receipt_count: 0,
      last_execution_at: null,
    },
    recent_receipts: [],
    ...overrides,
  };
}

it("shows a compact Disabled (0%) notice when off with zero receipts", async () => {
  vi.mocked(getJSON).mockResolvedValue(makePayload());
  render(() => <SubmissionFeeBuybackSection />);
  await screen.findByText(/Disabled \(0%\)/);
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});

it("shows metrics and verified Taostats receipt links when enforced", async () => {
  const txHash = "0x" + "ab".repeat(32);
  vi.mocked(getJSON).mockResolvedValue(
    makePayload({
      policy_revision: 4,
      mode: "enforce",
      buyback_burn_bps: 5000,
      buyback_burn_pct: 50,
      accounting: {
        generated_at: "2026-12-13T17:10:00Z",
        deposit_address: "5DepositTestAddress",
        upload_fees_rao: 10_000_000_000,
        readmission_fees_rao: 0,
        gross_eligible_fees_rao: 10_000_000_000,
        buyback_burn_bps: 5000,
        buyback_burn_pct: 50,
        target_buyback_rao: 5_000_000_000,
        executed_tao_rao: 100_000_000,
        pending_obligation_rao: 4_900_000_000,
        total_alpha_burned_rao: 38_200_000_000,
        receipt_count: 1,
        last_execution_at: "2026-12-13T17:09:00Z",
      },
      recent_receipts: [
        {
          execution_id: "11111111-1111-4111-8111-111111111111",
          policy_revision: 4,
          burn_action: "burn_alpha",
          target_netuid: 118,
          tao_spent_rao: 100_000_000,
          alpha_burned_rao: 38_200_000_000,
          block_number: 9_714_810,
          block_hash: "0x" + "cd".repeat(32),
          extrinsic_index: 5,
          extrinsic_hash: txHash,
          executor_coldkey: "5ExecutorTestAddress",
          created_at: "2026-12-13T17:09:00Z",
        },
      ],
    }),
  );
  render(() => <SubmissionFeeBuybackSection />);
  await screen.findByText("50.00%");
  expect(screen.getByText("Active (enforce)")).toBeInTheDocument();
  expect(screen.getAllByText("0.1 TAO").length).toBeGreaterThanOrEqual(1);
  expect(screen.getAllByText("38.2 α").length).toBeGreaterThanOrEqual(1);
  const link = screen.getByRole("link", { name: txHash });
  expect(link).toHaveAttribute(
    "href",
    `https://taostats.io/extrinsic/${encodeURIComponent(txHash)}`,
  );
  expect(screen.getByText(/Block 9714810 · extrinsic 5/)).toBeInTheDocument();
});

it("reports explicit unavailability on API error", async () => {
  vi.mocked(getJSON).mockRejectedValue(new Error("offline"));
  render(() => <SubmissionFeeBuybackSection />);
  await screen.findByRole("alert");
  expect(screen.getByText(/Submission-fee buyback status could not be loaded/)).toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});

it("hides BuybackOverviewCard when off with zero receipts and shows it when active", async () => {
  vi.mocked(getJSON).mockResolvedValue(makePayload());
  const first = render(() => <BuybackOverviewCard />);
  await Promise.resolve();
  expect(screen.queryByText(/Fee buyback/)).not.toBeInTheDocument();
  first.unmount();

  vi.mocked(getJSON).mockResolvedValue(
    makePayload({
      mode: "enforce",
      buyback_burn_bps: 5000,
      buyback_burn_pct: 50,
      accounting: {
        ...makePayload().accounting,
        buyback_burn_bps: 5000,
        buyback_burn_pct: 50,
        total_alpha_burned_rao: 38_200_000_000,
        receipt_count: 1,
      },
    }),
  );
  render(() => <BuybackOverviewCard />);
  const link = await screen.findByRole("link", { name: /Fee buyback & burn/ });
  expect(link).toHaveAttribute("href", "/gamma");
  expect(link).toHaveTextContent("50% (enforce)");
  expect(link).toHaveTextContent("38.2 α burned");
});

it("preserves full fractional rao precision while trimming trailing zeroes", () => {
  expect(formatRaoAmount(1_000_000_100, "TAO")).toBe("1.0000001 TAO");
  expect(formatRaoAmount(1_000_000_000, "TAO")).toBe("1 TAO");
  expect(formatRaoAmount(500, "TAO")).toBe("0.0000005 TAO");
});
