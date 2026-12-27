import { cleanup, fireEvent, render } from "@solidjs/testing-library";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { PageName } from "../../lib/router";
import { currentPage, syncFromLocation } from "../../stores/routeStore";
import { SiteFooter, Sidebar } from "./Sidebar";

beforeEach(() => {
  history.replaceState(null, "", "/#/overview");
  syncFromLocation();
});

afterEach(cleanup);

const BENCH = { active: 7, desired: 7, status: "activated", hasOlderRuns: false };

function renderSidebar(onRefresh: () => void = () => undefined): void {
  render(() => (
    <Sidebar bench={BENCH} displayVersion={7} epoch={() => null} onRefresh={onRefresh} />
  ));
}

describe("Sidebar routes every section (row 28)", () => {
  it("is a sidebar shell with a nav item per hash-routed page", () => {
    renderSidebar();
    expect(document.querySelector('aside.sidebar[aria-label="Site sections"]')).toBeTruthy();
    const pages: PageName[] = [
      "overview",
      "leaderboard",
      "pipeline",
      "operations",
      "submissions",
      "reviews",
      "ath",
      "bounties",
      "generators",
      "context-models",
      "popi",
      "docs",
      "mac-compute",
      "activity",
      "gamma",
      "benchmark",
    ];
    pages.forEach((page) => {
      const item = document.querySelector(`.nav-item[data-page="${page}"]`);
      expect(item, page).toBeTruthy();
      expect(item).toHaveAttribute("href", page === "overview" ? "/" : `/${page}`);
    });
  });

  it("keeps the theme switcher wired inside the sidebar", () => {
    renderSidebar();
    expect(document.querySelector('.sidebar [data-theme-choice="system"]')).toBeTruthy();
  });

  it("marks the current page active with aria-current and navigates on click", () => {
    renderSidebar();
    const overview = document.querySelector('.nav-item[data-page="overview"]');
    expect(overview).toHaveAttribute("aria-current", "page");
    expect(overview?.classList.contains("active")).toBe(true);
    const leaderboard = document.querySelector<HTMLAnchorElement>(
      '.nav-item[data-page="leaderboard"]',
    );
    if (!leaderboard) throw new Error("missing leaderboard nav item");
    fireEvent.click(leaderboard);
    expect(location.pathname + location.search + location.hash).toBe("/leaderboard");
    expect(currentPage()).toBe("leaderboard");
    expect(leaderboard).toHaveAttribute("aria-current", "page");
    expect(overview?.classList.contains("active")).toBe(false);
  });

  it("labels each section with the monolith's copy and fills the benchmark version from data", () => {
    renderSidebar();
    const labels = Array.from(document.querySelectorAll(".ni-label")).map((el) => el.textContent);
    expect(labels).toEqual([
      "Overview",
      "Leaderboard",
      "Pipeline",
      "Fleet",
      "Submissions",
      "Sign in",
      "ATH reviews",
      "Bounties",
      "Generators",
      "Context models",
      "PoPI",
      "Docs",
      "Mac Compute (Shadow)",
      "Admin activity",
      "Gamma · Beta",
      "Benchmark",
    ]);
    const benchmarkDesc = document.querySelector('.nav-item[data-page="benchmark"] .ni-desc');
    expect(benchmarkDesc).toHaveTextContent("What v7 measures");
  });

  it("names no version in the benchmark description before live data arrives", () => {
    render(() => (
      <Sidebar bench={BENCH} displayVersion={null} epoch={() => null} onRefresh={() => undefined} />
    ));
    const benchmarkDesc = document.querySelector('.nav-item[data-page="benchmark"] .ni-desc');
    expect(benchmarkDesc).toHaveTextContent("Scoring benchmark");
  });

  it("carries the bench badge and the refresh control", () => {
    const onRefresh = vi.fn();
    renderSidebar(onRefresh);
    expect(document.getElementById("bench-badge")).toHaveTextContent("DittoBench v7");
    const refresh = document.getElementById("refresh");
    if (!refresh) throw new Error("missing refresh button");
    fireEvent.click(refresh);
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it("links the configured wandb telemetry target", () => {
    renderSidebar();
    const wandb = document.getElementById("wandb-link");
    expect(wandb).toHaveAttribute("href", "https://wandb.ai/");
    expect(wandb).toHaveAttribute("aria-label", "Full telemetry (wandb)");
    expect(wandb).toHaveAttribute("rel", "noopener");
  });

  it("toggles the mobile navigation drawer and dismisses on navigate, backdrop click, or Escape", () => {
    renderSidebar();
    const sidebar = document.querySelector("aside.sidebar");
    const toggle = document.querySelector<HTMLButtonElement>(".mobile-menu-toggle");
    const current = document.querySelector(".mobile-current-page");
    if (!sidebar || !toggle) throw new Error("missing sidebar or mobile menu toggle");

    expect(current).toHaveTextContent("Overview");
    expect(sidebar.classList.contains("mobile-open")).toBe(false);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(document.querySelector(".sidebar-backdrop")).toBeNull();

    fireEvent.click(toggle);
    expect(sidebar.classList.contains("mobile-open")).toBe(true);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const backdrop = document.querySelector(".sidebar-backdrop");
    expect(backdrop).toBeTruthy();

    // Backdrop click closes the drawer.
    if (backdrop) fireEvent.click(backdrop);
    expect(sidebar.classList.contains("mobile-open")).toBe(false);
    expect(toggle).toHaveAttribute("aria-expanded", "false");

    // Escape closes the drawer.
    fireEvent.click(toggle);
    expect(sidebar.classList.contains("mobile-open")).toBe(true);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(sidebar.classList.contains("mobile-open")).toBe(false);

    // Selecting a section navigates, updates the compact mobile label, and closes the drawer.
    fireEvent.click(toggle);
    const docs = document.querySelector<HTMLAnchorElement>('.nav-item[data-page="docs"]');
    if (!docs) throw new Error("missing docs nav item");
    fireEvent.click(docs);
    expect(currentPage()).toBe("docs");
    expect(current).toHaveTextContent("Docs");
    expect(sidebar.classList.contains("mobile-open")).toBe(false);
  });
});

describe("Public source repositories (row 29)", () => {
  it("advertises the open-source stack with accessible labels", () => {
    render(() => (
      <>
        <Sidebar bench={BENCH} displayVersion={7} epoch={() => null} onRefresh={() => undefined} />
        <SiteFooter />
      </>
    ));
    expect(document.querySelector('[aria-label="Platform source on GitHub"]')).toBeTruthy();
    // The platform source appears exactly twice: the sidebar GitHub button and
    // the footer's "Platform source" link.
    const platformLinks = document.querySelectorAll(
      'a[href="https://github.com/ditto-assistant/ditto-subnet/tree/main/apps/platform"]',
    );
    expect(platformLinks.length).toBe(2);
    expect(
      document.querySelector('a[href="https://github.com/ditto-assistant/ditto-subnet"]'),
    ).toBeTruthy();
    expect(
      document.querySelector(
        'a[href="https://github.com/ditto-assistant/ditto-subnet/tree/main/workers/screener"]',
      ),
    ).toBeTruthy();
    expect(
      document.querySelector(
        'a[href="https://github.com/ditto-assistant/ditto-subnet/tree/main/research/dittobench-datagen"]',
      ),
    ).toBeTruthy();
    expect(
      document.querySelector(
        'a[href="https://github.com/ditto-assistant/ditto-subnet/tree/main/miners/dittobench-starter-kit"]',
      ),
    ).toBeTruthy();
    expect(document.querySelector('[aria-label="Open-source Ditto repositories"]')).toBeTruthy();
  });
});
