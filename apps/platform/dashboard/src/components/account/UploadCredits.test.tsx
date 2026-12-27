import { cleanup, render, waitFor } from "@solidjs/testing-library";
import { afterEach, describe, expect, it, vi } from "vitest";

import { UploadCredits } from "./UploadCredits";

const CREDIT = {
  original_agent_name: "doctors",
  original_agent_version: 5,
  state: "unspent",
  expires_at: "2027-03-27T12:00:00Z",
  used_by_agent_name: null,
  used_by_agent_version: null,
};

function answer(status: number, credits: unknown[] = [], registered = true): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      Response.json({ hotkey_registered: registered, owner_known: true, credits }, { status }),
    ),
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("UploadCredits", () => {
  it("shows what is left, what was used, and the one command to run", async () => {
    answer(200, [
      CREDIT,
      { ...CREDIT, state: "spent", used_by_agent_name: "doctors", used_by_agent_version: 6 },
    ]);
    render(() => <UploadCredits />);
    await waitFor(() => expect(document.body.textContent).toContain("From doctors v5"));
    expect(document.body.textContent).toContain("expires March 27, 2027");
    expect(document.body.textContent).toContain("used for doctors v6");
    expect(document.body.textContent).toContain("ditto upload");
    expect(document.body.textContent).not.toContain("not registered");
  });

  it("says when the hotkey still has to be registered", async () => {
    answer(200, [CREDIT], false);
    render(() => <UploadCredits />);
    await waitFor(() => expect(document.body.textContent).toContain("not registered"));
  });

  it("takes no space for a miner who never had a credit", async () => {
    answer(200);
    render(() => <UploadCredits />);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(document.body.textContent).toBe("");
  });

  it("does not read a failure as no credits", async () => {
    answer(503);
    render(() => <UploadCredits />);
    await waitFor(() => expect(document.body.textContent).toContain("Could not load"));
  });
});
