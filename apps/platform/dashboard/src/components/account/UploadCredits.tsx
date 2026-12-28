import { For, Show, createSignal, onMount } from "solid-js";
import type { JSX } from "solid-js";

import { authJSON } from "../../lib/api";
import { sessionAuthHeader } from "../../stores/sessionStore";

interface UploadCredit {
  original_agent_name: string;
  original_agent_version: number | null;
  state: "unspent" | "spent" | "expired";
  expires_at: string;
  used_by_agent_name: string | null;
  used_by_agent_version: number | null;
}

interface UploadCreditsStatus {
  hotkey_registered: boolean;
  owner_known: boolean;
  credits: UploadCredit[];
}

function uploadLabel(name: string, version: number | null): string {
  return version == null ? name : `${name} v${version}`;
}

function day(value: string): string {
  return new Date(value).toLocaleDateString("en-US", {
    day: "numeric",
    month: "long",
    timeZone: "UTC",
    year: "numeric",
  });
}

function outcome(credit: UploadCredit): string {
  if (credit.state === "unspent") return `expires ${day(credit.expires_at)}`;
  if (credit.state === "expired") return `expired ${day(credit.expires_at)}`;
  return credit.used_by_agent_name
    ? `used for ${uploadLabel(credit.used_by_agent_name, credit.used_by_agent_version)}`
    : "used";
}

/** Free uploads of the signed-in miner. Hidden for the many who never had one. */
export function UploadCredits(): JSX.Element {
  const [status, setStatus] = createSignal<UploadCreditsStatus | null>(null);
  const [failed, setFailed] = createSignal(false);
  const unspent = () => (status()?.credits ?? []).filter((credit) => credit.state === "unspent");

  onMount(async () => {
    try {
      setStatus(
        await authJSON<UploadCreditsStatus>("/me/upload-credits", {
          headers: sessionAuthHeader(),
        }),
      );
    } catch {
      setFailed(true);
    }
  });

  return (
    <Show when={failed() || status()?.credits?.length}>
      <div class="account-card">
        <h3>Free upload credits</h3>
        <Show
          when={!failed()}
          fallback={<p class="muted">Could not load your free upload credits. Try again later.</p>}
        >
          <Show when={unspent().length}>
            <p>
              Run <code>ditto upload</code> as usual. It uses the credit that expires first, and you
              pay no TAO.
            </p>
            <Show when={!status()?.hotkey_registered}>
              <p class="muted">
                This hotkey is not registered on the subnet. Register it, or use a registered hotkey
                of the same coldkey.
              </p>
            </Show>
          </Show>
          <ul class="account-list">
            <For each={status()?.credits}>
              {(credit) => (
                <li>
                  From {uploadLabel(credit.original_agent_name, credit.original_agent_version)}
                  <span class="muted">{outcome(credit)}</span>
                </li>
              )}
            </For>
          </ul>
        </Show>
      </div>
    </Show>
  );
}
