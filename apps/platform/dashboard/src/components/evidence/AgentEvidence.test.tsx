import { cleanup, render } from "@solidjs/testing-library";
import { afterEach, describe, expect, it } from "vitest";

import { ConfirmationScores } from "./AgentEvidence";
import type { PipelineDetailPayload } from "./AgentEvidence";

afterEach(cleanup);

const AGENT_ID = "6d0aa2f5-492b-4510-9bcb-129ff4e1e353";
// A live Bench v12 report: eight degraded samples, then seven sound ones.
const SAMPLES = [
  0.143, 0.137, 0.141, 0.143, 0.294, 0.007, 0.014, 0.0, 0.793, 0.849, 0.815, 0.812, 0.81, 0.813,
  0.811,
];

const pipeline = {
  agent_id: AGENT_ID,
  active_bench_version: 12,
  confirmation_sample_composites: SAMPLES,
  validation_attempts: [],
} as unknown as PipelineDetailPayload;

/** Renders the card and returns its stats, keyed by label. */
function stats(entry: Record<string, unknown> | null, settledView = false) {
  const entries = () => (entry ? [{ agent_id: AGENT_ID, ...entry }] : []) as never;
  const { container } = render(() => (
    <ConfirmationScores pipeline={pipeline} entries={entries} settledView={settledView} />
  ));
  return Object.fromEntries(
    [...container.querySelectorAll(".retest-summary > div")].map((stat) => [
      stat.querySelector("span")?.textContent,
      stat.querySelector("strong")?.textContent,
    ]),
  );
}

describe("ConfirmationScores current score", () => {
  it.each([undefined, null])("falls back to composite when official_composite is %s", (value) => {
    expect(stats({ composite: 0.818274, official_composite: value })["Current score"]).toBe(
      "0.818",
    );
  });

  it("prefers official_composite once it is set", () => {
    expect(stats({ composite: 0.818274, official_composite: 0.7391 })["Current score"]).toBe(
      "0.739",
    );
  });

  it("matches the board's settled score during a rollout", () => {
    const entry = { composite: 0.9, official_composite: 0.9, settled_composite: 0.65 };
    expect(stats(entry, true)["Current score"]).toBe("0.650");
  });

  it("shows a dash for an agent outside the board", () => {
    expect(stats(null)["Current score"]).toBe("—");
  });
});

describe("ConfirmationScores sample mean", () => {
  it("does not call a mean over pending seeds a retest mean", () => {
    const card = stats({ composite: 0.818274, completed_wave_count: 0 });
    expect(card["Retest samples"]).toBe("0");
    expect(card).not.toHaveProperty("Retest mean");
    expect(card["Pending mean"]).toBe("0.439");
  });

  it("calls it a retest mean once waves have completed", () => {
    const card = stats({
      composite: 0.818274,
      official_composite: 0.815,
      aggregate_method: "continual_mean",
      completed_wave_composites: SAMPLES,
      completed_wave_count: SAMPLES.length,
    });
    expect(card["Retest samples"]).toBe("15");
    expect(card["Retest mean"]).toBe("0.439");
    expect(card).not.toHaveProperty("Pending mean");
  });
});
