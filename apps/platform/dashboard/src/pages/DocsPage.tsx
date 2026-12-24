// Subnet documentation (/docs and /docs/{section}). The copy lives in
// lib/docs-content.ts as data so quick search covers all of it; the numbers
// come from public endpoints through components/docs/DocsLive.
import { For, Match, Show, Switch, createMemo, createSignal, createUniqueId } from "solid-js";
import type { JSX } from "solid-js";

import { DocsLink } from "../components/DocsLink";
import { DocsLive, DocsLiveProvider } from "../components/docs/DocsLive";
import { DocsText } from "../components/docs/DocsText";
import { copyText } from "../lib/copy";
import { DOCS, docsSection, searchDocs } from "../lib/docs-content";
import type { DocsBlock, DocsNode, DocsSectionContent } from "../lib/docs-content";
import { docsSectionRoute } from "../stores/routeStore";

const blockElementId = (id: string): string => "docs-" + id;

/** Bring one block to the top and move keyboard focus to its heading. */
function revealBlock(id: string): void {
  const heading = document.getElementById(blockElementId(id));
  if (!heading) return;
  // On narrow screens the site rail is a sticky top bar whose height depends on
  // how its rows wrap, so measure what it covers instead of guessing.
  const rail = document.querySelector<HTMLElement>(".sidebar");
  const covered = rail && rail.offsetWidth > window.innerWidth / 2 ? rail.offsetHeight : 0;
  heading.style.scrollMarginTop = covered + 24 + "px";
  heading.scrollIntoView?.({ block: "start" });
  heading.focus({ preventScroll: true });
}

function CodeBlock(props: { label: string; text: string }): JSX.Element {
  const [state, setState] = createSignal<"idle" | "copied" | "failed">("idle");
  const copy = (): void => {
    copyText(props.text).then(
      () => setState("copied"),
      () => setState("failed"),
    );
    window.setTimeout(() => setState("idle"), 2000);
  };
  return (
    <figure class="docs-code">
      <figcaption>
        <span>{props.label}</span>
        <button type="button" onClick={copy} aria-label={"Copy: " + props.label}>
          <span aria-live="polite">
            {state() === "copied" ? "Copied" : state() === "failed" ? "Select and copy" : "Copy"}
          </span>
        </button>
      </figcaption>
      <pre tabindex="0">
        <code>{props.text}</code>
      </pre>
    </figure>
  );
}

/** Narrow a node to one kind for a typed <Match>. */
function as<K extends DocsNode["kind"]>(
  node: DocsNode,
  kind: K,
): Extract<DocsNode, { kind: K }> | false {
  return node.kind === kind ? (node as Extract<DocsNode, { kind: K }>) : false;
}

function Node(props: { node: DocsNode }): JSX.Element {
  return (
    <Switch>
      <Match when={as(props.node, "p")}>
        {(node) => (
          <p>
            <DocsText text={node().text} />
          </p>
        )}
      </Match>
      <Match when={as(props.node, "ul")}>
        {(node) => (
          <ul>
            <For each={node().items}>
              {(item) => (
                <li>
                  <DocsText text={item} />
                </li>
              )}
            </For>
          </ul>
        )}
      </Match>
      <Match when={as(props.node, "ol")}>
        {(node) => (
          <ol>
            <For each={node().items}>
              {(item) => (
                <li>
                  <DocsText text={item} />
                </li>
              )}
            </For>
          </ol>
        )}
      </Match>
      <Match when={as(props.node, "code")}>
        {(node) => <CodeBlock label={node().label} text={node().text} />}
      </Match>
      <Match when={as(props.node, "table")}>
        {(node) => (
          <div class="docs-table-scroll">
            <table class="docs-table stack">
              <caption>{node().caption}</caption>
              <thead>
                <tr>
                  <For each={node().head}>{(cell) => <th scope="col">{cell}</th>}</For>
                </tr>
              </thead>
              <tbody>
                <For each={node().rows}>
                  {(row) => (
                    <tr>
                      <For each={row}>
                        {(cell, index) =>
                          index() === 0 ? (
                            <th scope="row">
                              <DocsText text={cell} />
                            </th>
                          ) : (
                            <td>
                              <DocsText text={cell} />
                            </td>
                          )
                        }
                      </For>
                    </tr>
                  )}
                </For>
              </tbody>
            </table>
          </div>
        )}
      </Match>
      <Match when={as(props.node, "callout")}>
        {(node) => (
          <div class={"docs-callout " + node().tone} role="note">
            <strong>{node().title}</strong>
            <p>
              <DocsText text={node().text} />
            </p>
            <Show when={node().href}>
              {(href) => (
                <a class="btn" href={href()} target="_blank" rel="noopener noreferrer">
                  {node().action} ↗
                </a>
              )}
            </Show>
          </div>
        )}
      </Match>
      <Match when={as(props.node, "live")}>{(node) => <DocsLive view={node().view} />}</Match>
    </Switch>
  );
}

function Block(props: { block: DocsBlock }): JSX.Element {
  return (
    <section class="docs-block" aria-labelledby={blockElementId(props.block.id)}>
      <h3 id={blockElementId(props.block.id)} tabindex="-1">
        {props.block.title}
      </h3>
      <For each={props.block.nodes}>{(node) => <Node node={node} />}</For>
    </section>
  );
}

function Section(props: { section: DocsSectionContent }): JSX.Element {
  const index = () => DOCS.findIndex((entry) => entry.id === props.section.id);
  const neighbour = (offset: number) => DOCS[index() + offset];
  const topics = () => props.section.blocks.filter((block) => !block.faq);
  const questions = () => props.section.blocks.filter((block) => block.faq);
  return (
    <article class="docs-article" data-section={props.section.id}>
      <header class="docs-article-head">
        <h2>{props.section.title}</h2>
        <p>{props.section.summary}</p>
      </header>
      <For each={topics()}>{(block) => <Block block={block} />}</For>
      <Show when={questions().length > 0}>
        <div class="docs-questions">
          <p class="docs-questions-title">Common questions</p>
          <For each={questions()}>{(block) => <Block block={block} />}</For>
        </div>
      </Show>
      <nav class="docs-pager" aria-label="Previous and next section">
        <Show when={neighbour(-1)} fallback={<span />}>
          {(prev) => (
            <DocsLink section={prev().id}>
              <small>Previous</small>
              {prev().title}
            </DocsLink>
          )}
        </Show>
        <Show when={neighbour(1)}>
          {(next) => (
            <DocsLink section={next().id} class="next">
              <small>Next</small>
              {next().title}
            </DocsLink>
          )}
        </Show>
      </nav>
    </article>
  );
}

export function DocsPage(): JSX.Element {
  const [query, setQuery] = createSignal("");
  const searchId = createUniqueId();
  const searching = () => query().trim() !== "";
  const results = createMemo(() => searchDocs(query()));
  const active = createMemo(() => docsSection(docsSectionRoute()));
  const topics = () => active().blocks.filter((block) => !block.faq);

  return (
    <section
      class="page active docs-page"
      classList={{ searching: searching() }}
      data-page="docs"
      aria-label="Subnet documentation"
    >
      <DocsLiveProvider>
        <div class="docs-layout">
          <div class="docs-rail">
            <label class="visually-hidden" for={searchId}>
              Search the docs
            </label>
            <input
              id={searchId}
              type="search"
              class="docs-search"
              placeholder="Search the docs"
              autocomplete="off"
              value={query()}
              onInput={(ev) => setQuery(ev.currentTarget.value)}
              onKeyDown={(ev) => {
                if (ev.key === "Escape") setQuery("");
              }}
            />
            <nav class="docs-nav" aria-label="Documentation sections">
              <ul>
                <For each={DOCS}>
                  {(section) => (
                    <li>
                      <DocsLink
                        section={section.id}
                        current={!searching() && active().id === section.id}
                        onNavigate={() => setQuery("")}
                      >
                        {section.title}
                      </DocsLink>
                      <Show when={!searching() && active().id === section.id}>
                        <ul class="docs-toc" aria-label="On this page">
                          <For each={topics()}>
                            {(block) => (
                              <li>
                                <button type="button" onClick={() => revealBlock(block.id)}>
                                  {block.title}
                                </button>
                              </li>
                            )}
                          </For>
                        </ul>
                      </Show>
                    </li>
                  )}
                </For>
              </ul>
            </nav>
          </div>

          <div class="docs-main">
            <p class="visually-hidden" role="status">
              {searching()
                ? `${results().length} ${results().length === 1 ? "result" : "results"}`
                : ""}
            </p>
            <Show
              when={searching()}
              fallback={
                // Keyed: a new section is new content, not a patched old one.
                <Show when={active()} keyed>
                  {(section) => <Section section={section} />}
                </Show>
              }
            >
              <h2 class="docs-results-title">
                {results().length > 0 ? "Search results" : "Nothing matches"}
              </h2>
              <Show when={results().length === 0}>
                <p>
                  Try fewer or shorter words, or{" "}
                  <DocsLink
                    section="validators-and-api"
                    onNavigate={() => {
                      setQuery("");
                      revealBlock("get-help");
                    }}
                  >
                    ask in Discord
                  </DocsLink>
                  .
                </p>
              </Show>
              <ul class="docs-results" data-testid="docs-results">
                <For each={results()}>
                  {(result) => (
                    <li>
                      <DocsLink
                        section={result.section}
                        onNavigate={() => {
                          setQuery("");
                          revealBlock(result.blockId);
                        }}
                      >
                        {result.title}
                      </DocsLink>
                      <small>{result.sectionTitle}</small>
                      <p>{result.snippet}</p>
                    </li>
                  )}
                </For>
              </ul>
            </Show>
          </div>
        </div>
      </DocsLiveProvider>
    </section>
  );
}
