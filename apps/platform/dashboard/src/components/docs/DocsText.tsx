// Inline markup for documentation copy: `code`, **bold**, and [label](href).
// Parsed into elements, never into innerHTML.
import { For } from "solid-js";
import type { JSX } from "solid-js";

import { pageFromPathname } from "../../lib/router";
import { PageLink } from "../DocsLink";

const TOKEN = /(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\([^)\s]+\))/g;
const LINK = /^\[([^\]]+)\]\(([^)\s]+)\)$/;

function Token(props: { text: string }): JSX.Element {
  const text = props.text;
  const link = LINK.exec(text);
  if (link) {
    const href = link[2] ?? "";
    const label = <DocsText text={link[1] ?? ""} />;
    const page = href.startsWith("/") ? pageFromPathname(href) : null;
    if (page) return <PageLink page={page}>{label}</PageLink>;
    // API routes and other sites open beside the docs, so the reader keeps
    // their place.
    return (
      <a href={href} target="_blank" rel="noopener noreferrer">
        {label}
      </a>
    );
  }
  if (text.startsWith("`") && text.endsWith("`") && text.length > 2) {
    return <code>{text.slice(1, -1)}</code>;
  }
  if (text.startsWith("**") && text.endsWith("**") && text.length > 4) {
    return (
      <strong>
        <DocsText text={text.slice(2, -2)} />
      </strong>
    );
  }
  return <>{text}</>;
}

export function DocsText(props: { text: string }): JSX.Element {
  return (
    <For each={props.text.split(TOKEN).filter((part) => part !== "")}>
      {(part) => <Token text={part} />}
    </For>
  );
}
