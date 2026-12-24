// In-app links into and out of the documentation. Plain clicks route without a
// reload; modified clicks keep native navigation so a reader can open the
// target in a new tab.
import type { JSX } from "solid-js";

import { dashboardHref, docsHref } from "../lib/router";
import type { DocsSection, PageName } from "../lib/router";
import { navigateToDocsSection, navigateToPage } from "../stores/routeStore";
import { plainClick } from "./generators/GeneratorIdentity";

export function DocsLink(props: {
  section: DocsSection;
  class?: string;
  current?: boolean;
  /** Runs after the section is on screen, e.g. to reveal one block in it. */
  onNavigate?: () => void;
  children: JSX.Element;
}): JSX.Element {
  return (
    <a
      class={props.class}
      href={docsHref(props.section)}
      aria-current={props.current ? "page" : undefined}
      onClick={(ev) => {
        if (!plainClick(ev)) return;
        ev.preventDefault();
        navigateToDocsSection(props.section);
        props.onNavigate?.();
      }}
    >
      {props.children}
    </a>
  );
}

/** A link from the documentation to another dashboard page. */
export function PageLink(props: { page: PageName; children: JSX.Element }): JSX.Element {
  return (
    <a
      href={dashboardHref(props.page)}
      onClick={(ev) => {
        if (!plainClick(ev)) return;
        ev.preventDefault();
        navigateToPage(props.page);
      }}
    >
      {props.children}
    </a>
  );
}
