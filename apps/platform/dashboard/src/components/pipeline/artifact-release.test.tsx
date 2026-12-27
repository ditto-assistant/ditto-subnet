import { cleanup, render, screen } from "@solidjs/testing-library";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ArtifactReleaseCard } from "../evidence/ArtifactRelease";
import { artifactReleaseCopy, artifactReleaseNote } from "./artifact-release";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("completed winner earnings source release", () => {
  it("promises no release while the subnet withholds source", () => {
    const release = { status: "withheld", disclosure: "never" };
    render(() => <ArtifactReleaseCard agentId="agent" release={release} />);
    expect(screen.getByText("Source private")).toBeTruthy();
    expect(screen.queryByText(/ever released|privacy window/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Download submitted source" })).toBeNull();
    expect(artifactReleaseNote(release)).toBeNull();
  });
  it.each([undefined, null, "", "invalid"])(
    "withholds old available responses without payout proof (%s)",
    (emission_confirmed_at) => {
      const release = {
        status: "available",
        download_available: true,
        weight_confirmed_at: "2026-09-01T12:00:00Z",
        available_at: "2026-09-03T12:00:00Z",
        emission_confirmed_at,
        embargo_hours: 48,
      };
      render(() => <ArtifactReleaseCard agentId="agent" release={release} />);
      expect(screen.getByText("Awaiting winner earnings")).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Download submitted source" })).toBeNull();
      expect(artifactReleaseNote(release)).toBeNull();
    },
  );
  it("does not show an old weight-based embargo timer", () => {
    expect(
      artifactReleaseCopy({
        status: "embargoed",
        weight_confirmed_at: "2026-09-01T12:00:00Z",
        available_at: "2026-09-03T12:00:00Z",
        embargo_hours: 48,
      }),
    ).toMatchObject({
      state: "unavailable",
      label: "Awaiting winner earnings",
      detail: expect.stringContaining("48-hour privacy window"),
    });
  });
  it("says the pipeline paused instead of implying a broken promise (#2704)", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-09-17T12:00:00Z"));
    const paused = artifactReleaseCopy({
      status: "embargoed",
      embargo_hours: 48,
      pipeline_paused: true,
      pipeline_paused_since: "2026-09-17T09:00:00Z",
    });
    expect(paused).toMatchObject({ state: "paused", label: "Release pipeline paused" });
    expect(paused?.detail).toContain(
      "pipeline that confirms winner emissions has paused (last advanced 3h ago)",
    );
    expect(paused?.detail).toContain("48-hour privacy window");
    // The activity table's stage note surfaces the stall, not only the card.
    expect(
      artifactReleaseNote({ status: "embargoed", embargo_hours: 48, pipeline_paused: true }),
    ).toEqual({ state: "paused", text: "Release pipeline paused" });
    expect(artifactReleaseNote({ status: "embargoed", embargo_hours: 48 })).toBeNull();
    // An earned release is past the stage the pipeline gates: no pause copy.
    expect(
      artifactReleaseCopy({
        status: "embargoed",
        emission_confirmed_at: "2026-09-17T12:00:00Z",
        available_at: "2026-09-19T12:00:00Z",
        embargo_hours: 48,
        pipeline_paused: true,
      })?.label,
    ).toBe("Pending disclosure");
    expect(artifactReleaseCopy({ status: "embargoed", embargo_hours: 48 })?.label).toBe(
      "Awaiting winner earnings",
    );
  });
  it("shows the authoritative 48-hour deadline after completed winner earnings", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-09-17T12:00:00Z"));
    const release = {
      status: "embargoed",
      emission_confirmed_at: "2026-09-17T12:00:00Z",
      available_at: "2026-09-19T12:00:00Z",
      embargo_hours: 48,
    };
    expect(artifactReleaseCopy(release)).toMatchObject({
      state: "embargoed",
      detail: expect.stringContaining(
        "48 hours after this submission earned winner emissions in a completed tempo",
      ),
    });
    expect(artifactReleaseNote(release)?.text).toBe(
      "Pending disclosure · Downloadable Sep 19, 2026, 12:00 UTC",
    );
  });
  it("offers the download when the server confirms earnings and release availability", () => {
    render(() => (
      <ArtifactReleaseCard
        agentId="agent"
        release={{
          status: "available",
          emission_confirmed_at: "2026-09-15T12:00:00Z",
          embargo_hours: 48,
          download_available: true,
        }}
      />
    ));
    expect(screen.getByRole("button", { name: "Download submitted source" })).toBeTruthy();
    expect(
      screen.getByText(/48-hour privacy window after this submission earned winner emissions/),
    ).toBeTruthy();
  });
  it("does not promise immediate post-review disclosure using an old weight deadline", () => {
    expect(
      artifactReleaseCopy({
        status: "under_review",
        weight_confirmed_at: "2020-01-01T00:00:00Z",
        available_at: "2020-01-03T00:00:00Z",
      })?.detail,
    ).not.toContain("public immediately");
  });
});
