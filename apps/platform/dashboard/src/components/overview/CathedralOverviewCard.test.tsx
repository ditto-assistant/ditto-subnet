import { cleanup, render, screen } from "@solidjs/testing-library";
import { afterEach, expect, it, vi } from "vitest";
import { queryClient } from "../../data/queryClient";
import { getJSON } from "../../lib/api";
import { CathedralAgentRow } from "../evidence/CathedralAgentRow";
import { CathedralOverviewCard, type PublicCathedralEvalStatus } from "./CathedralOverviewCard";

vi.mock("../../lib/api", () => ({ getJSON: vi.fn() }));
afterEach(() => {
  cleanup();
  queryClient.clear();
  vi.clearAllMocks();
});

function makeStatus(
  overrides: Partial<PublicCathedralEvalStatus> = {},
): PublicCathedralEvalStatus {
  return {
    mode: "off",
    verified_count: 0,
    rejected_count: 0,
    last_verified_at: null,
    shadow_agents_compared: 0,
    shadow_agreement_rate: null,
    ...overrides,
  };
}

it("stays hidden when Cathedral mode is off with zero attestations", async () => {
  vi.mocked(getJSON).mockResolvedValue(makeStatus());
  render(() => <CathedralOverviewCard />);
  await Promise.resolve();
  expect(screen.queryByLabelText("Cathedral attested evals")).not.toBeInTheDocument();
});

it("renders mode, verified count, and shadow agreement rate when active", async () => {
  vi.mocked(getJSON).mockResolvedValue(
    makeStatus({
      mode: "shadow",
      verified_count: 14,
      rejected_count: 1,
      last_verified_at: "2026-12-15T12:00:00Z",
      shadow_agents_compared: 10,
      shadow_agreement_rate: 0.9,
    }),
  );
  render(() => <CathedralOverviewCard />);
  await screen.findByText("Cathedral evals");
  expect(screen.getByText("shadow")).toBeInTheDocument();
  expect(screen.getByText("14 verified")).toBeInTheDocument();
  expect(screen.getByText("90% shadow agreement (10)")).toBeInTheDocument();
});

it("renders per-agent Cathedral attestation row when present", async () => {
  vi.mocked(getJSON).mockResolvedValue({
    agent_id: "11111111-1111-4111-8111-111111111111",
    mode: "shadow",
    verified: 2,
    rejected: 0,
    pending: 1,
    latest_bundle_sha256: "a".repeat(64),
    latest_verdict: "verified",
    latest_at: "2026-12-15T12:00:00Z",
  });
  render(() => <CathedralAgentRow agentId={() => "11111111-1111-4111-8111-111111111111"} />);
  await screen.findByText("Cathedral attestation");
  expect(screen.getByText(/2 verified · 1 pending · bundle aaaaaaaaaaaa/)).toBeInTheDocument();
});

it("hides per-agent Cathedral row when off and empty", async () => {
  vi.mocked(getJSON).mockResolvedValue({
    agent_id: "11111111-1111-4111-8111-111111111111",
    mode: "off",
    verified: 0,
    rejected: 0,
    pending: 0,
    latest_bundle_sha256: null,
    latest_verdict: null,
    latest_at: null,
  });
  render(() => <CathedralAgentRow agentId={() => "11111111-1111-4111-8111-111111111111"} />);
  await Promise.resolve();
  expect(screen.queryByText("Cathedral attestation")).not.toBeInTheDocument();
});
