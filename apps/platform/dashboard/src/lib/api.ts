// All network access goes through here: GET/POST against the configured API
// base with bounded abort timeouts, plus a small promise pool for fan-out.

import { API_BASE } from "./config";
import { sharedOperationsJSON } from "../data/operations-cache";

const TIMEOUT_MS = 8000;
// A cold public board read can take longer than the write/auth deadline. If
// the browser aborts it first, a successful response becomes "Data unavailable"
// and the next poll may start the same expensive read all over again.
const PUBLIC_READ_TIMEOUT_MS = 30_000;
// Public, user-agnostic GET prefixes that get the longer deadline. The
// generator competition's board and rounds are public reads like the rest;
// on the 8s write deadline a slow board read rendered as a missing section.
// The model_context (CPM) board, seasons and terms are public reads too.
const PUBLIC_READ_PREFIXES = [
  "/public/",
  "/generator/",
  "/model-context/",
  "/mac-compute/",
] as const;

function readTimeoutMs(path: string): number {
  return PUBLIC_READ_PREFIXES.some((prefix) => path.startsWith(prefix))
    ? PUBLIC_READ_TIMEOUT_MS
    : TIMEOUT_MS;
}

export class HTTPError extends Error {
  constructor(
    public readonly status: number,
    message?: string,
  ) {
    super(message ?? "HTTP " + status);
    this.name = "HTTPError";
  }
}

/** GET API_BASE+path as JSON. Non-2xx rejects with `Error("HTTP <status>")`.
 * A caller signal (Solid Query supplies one per query) cancels obsolete route
 * reads; the local controller still enforces the dashboard-wide deadline. */
async function fetchJSON<T>(path: string, signal?: AbortSignal): Promise<T> {
  const ctrl = new AbortController();
  const abortFromCaller = (): void => ctrl.abort(signal?.reason);
  if (signal?.aborted) abortFromCaller();
  else signal?.addEventListener("abort", abortFromCaller, { once: true });
  const to = setTimeout(() => {
    ctrl.abort();
  }, readTimeoutMs(path));
  let response: Response;
  try {
    response = await fetch(API_BASE + path, {
      signal: ctrl.signal,
      headers: { accept: "application/json" },
    });
  } finally {
    // Cleared on both fulfillment and rejection; the timer only guards the
    // fetch itself, not the body parse.
    clearTimeout(to);
    signal?.removeEventListener("abort", abortFromCaller);
  }
  if (!response.ok) throw new HTTPError(response.status);
  return (await response.json()) as T;
}

export function getJSON<T>(path: string, signal?: AbortSignal): Promise<T> {
  if (path === "/public/operations") {
    // The payload is public and user-agnostic. One same-origin tab performs
    // each refresh; every other loaded dashboard reuses its broadcast result.
    // The shared request owns its timeout so one component abort cannot cancel
    // the snapshot all other tabs are waiting for.
    return sharedOperationsJSON(() => fetchJSON<T>(path));
  }
  return fetchJSON<T>(path, signal);
}

/** The API's typed error detail when it sent one, else a generic message. */
function errorDetail(data: unknown, status: number): string {
  if (typeof data === "object" && data !== null) {
    const detail = (data as { detail?: unknown }).detail;
    if (typeof detail === "string") return detail;
  }
  return "Request failed (HTTP " + status + ").";
}

/** POST a JSON body to API_BASE+path. The response body is parsed even on
 * error responses (tolerating non-JSON bodies) so the API's `detail` message
 * can surface to the caller. */
export async function authJSON<T>(
  path: string,
  init: RequestInit & { timeoutMs?: number } = {},
): Promise<T> {
  const ctrl = new AbortController();
  const to = setTimeout(() => {
    ctrl.abort();
  }, init.timeoutMs ?? TIMEOUT_MS);
  let response: Response;
  try {
    const headers = new Headers(init.headers);
    if (!headers.has("accept")) headers.set("accept", "application/json");
    response = await fetch(API_BASE + path, {
      ...init,
      signal: ctrl.signal,
      headers,
    });
  } finally {
    clearTimeout(to);
  }
  const data: unknown = await response.json().catch(() => ({}));
  if (!response.ok) throw new HTTPError(response.status, errorDetail(data, response.status));
  return data as T;
}

export async function postJSON<T>(path: string, body: unknown): Promise<T> {
  const ctrl = new AbortController();
  const to = setTimeout(() => {
    ctrl.abort();
  }, TIMEOUT_MS);
  let response: Response;
  try {
    response = await fetch(API_BASE + path, {
      method: "POST",
      signal: ctrl.signal,
      headers: { accept: "application/json", "content-type": "application/json" },
      body: JSON.stringify(body),
    });
  } finally {
    clearTimeout(to);
  }
  const data: unknown = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(errorDetail(data, response.status));
  return data as T;
}

/** Run `worker` over `items` with at most `limit` promises in flight;
 * results preserve input order. */
export function poolMap<T, R>(
  items: T[],
  limit: number,
  worker: (item: T) => Promise<R>,
): Promise<R[]> {
  const results: R[] = [];
  results.length = items.length;
  let cursor = 0;
  function step(): Promise<void> {
    if (cursor >= items.length) return Promise.resolve();
    const i = cursor;
    cursor += 1;
    return worker(items[i] as T).then((value) => {
      results[i] = value;
      return step();
    });
  }
  const runners: Array<Promise<void>> = [];
  for (let k = 0; k < Math.min(limit, items.length); k += 1) runners.push(step());
  return Promise.all(runners).then(() => results);
}
