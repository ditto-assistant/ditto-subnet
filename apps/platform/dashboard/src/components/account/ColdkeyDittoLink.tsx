import { For, Show, createEffect, createSignal, onCleanup } from "solid-js";
import type { JSX } from "solid-js";
import {
  checkColdkeyLink,
  coldkeyLinkNetwork,
  confirmColdkeyLink,
  connectColdkeyWallet,
  pollColdkeyLink,
  startColdkeyLink,
  unlinkColdkeyLink,
} from "../../lib/ditto-link";
import type {
  ColdkeyAccount,
  ColdkeyLink,
  ColdkeyLinkAttempt,
  ColdkeyLinkStart,
  ColdkeyLinkStatus,
  DittoAccountLink,
} from "../../lib/ditto-link";

export function DittoLinkBadge(props: { enabled?: boolean }): JSX.Element {
  return (
    <span class="ditto-link-badge" classList={{ spending: props.enabled }}>
      {props.enabled ? "Credits spending enabled" : "Identity only"}
    </span>
  );
}

export function PaymentConsent(props: {
  allowed?: boolean;
  checked: boolean;
  disabled?: boolean;
  description?: string;
  onChange: (checked: boolean) => void;
}): JSX.Element {
  return (
    <Show
      when={props.allowed === true}
      fallback={<p class="muted">Ditto credits spending is unavailable on this deployment.</p>}
    >
      <label class="account-scope">
        <input
          type="checkbox"
          checked={props.checked}
          disabled={props.disabled}
          onChange={(event) => props.onChange(event.currentTarget.checked)}
        />
        <span>
          Allow Ditto credits spending (<code>credits:spend</code>)
          <em>
            {props.description ?? "Lets DittoBench charge Ditto credits for eligible inference."}
          </em>
        </span>
      </label>
    </Show>
  );
}

export function DittoLinkedAccount(props: { link: DittoAccountLink }): JSX.Element {
  return (
    <p class="ditto-link-identity">
      Linked to <strong>{props.link.ditto_email || props.link.ditto_user_id}</strong>
      <DittoLinkBadge enabled={props.link.credits_spend_enabled} />
    </p>
  );
}

interface PendingLink {
  start: ColdkeyLinkStart;
  expiresAt: number;
}

const POLL_MS = 2_000;

export function ColdkeyDittoLink(props: {
  linked?: ColdkeyLink | null;
  enabled?: boolean;
  onChange?: () => void;
}): JSX.Element {
  const [accounts, setAccounts] = createSignal<ColdkeyAccount[]>([]);
  const [selected, setSelected] = createSignal("");
  const [checked, setChecked] = createSignal<{ netuid: number; status: ColdkeyLinkStatus }>();
  const [enablePayments, setEnablePayments] = createSignal(false);
  const [pending, setPending] = createSignal<PendingLink>();
  const [ready, setReady] = createSignal<ColdkeyLinkAttempt>();
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal("");
  const [notice, setNotice] = createSignal("");
  const account = () => (selected() === "" ? undefined : accounts()[Number(selected())]);
  const linked = () => {
    const initial = props.linked;
    const current = checked();
    return current && (!initial || initial.miner_coldkey === account()?.address)
      ? current.status.link
      : initial;
  };
  let popup: Window | null = null;
  let disposed = false;

  function clearAttempt(): void {
    setPending(undefined);
    setReady(undefined);
    popup?.close();
    popup = null;
  }

  onCleanup(() => {
    disposed = true;
    popup?.close();
  });

  createEffect(() => {
    const attempt = pending();
    if (!attempt || ready()) return;
    const currentAttempt = attempt;
    let stopped = false;
    let timer: number;
    onCleanup(() => {
      stopped = true;
      window.clearTimeout(timer);
    });

    async function poll(): Promise<void> {
      if (Date.now() >= currentAttempt.expiresAt) {
        clearAttempt();
        setError("The Ditto sign-in expired. Start a new link.");
        return;
      }
      try {
        const result = await pollColdkeyLink(currentAttempt.start);
        if (stopped) return;
        setError("");
        if (
          (result.status === "authenticated" || result.status === "linked") &&
          result.ditto_user_id
        ) {
          setReady(result);
          return;
        }
        // The callback marks the attempt in progress while exchanging its OAuth code.
        if (
          result.status === "expired" ||
          (result.status === "failed" && result.error !== "in progress")
        ) {
          clearAttempt();
          setError(result.error || "The Ditto sign-in ended. Start a new link.");
          return;
        }
      } catch {
        if (stopped) return;
        setError("Could not check the Ditto sign-in. Retrying…");
      }
      timer = window.setTimeout(() => void poll(), POLL_MS);
    }

    void poll();
  });

  async function run(action: () => Promise<void>): Promise<void> {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (err) {
      setError(err instanceof Error ? err.message : "The wallet request failed. Try again.");
    } finally {
      setBusy(false);
    }
  }

  async function connect(): Promise<void> {
    await run(async () => {
      const available = await connectColdkeyWallet();
      const matching = available.findIndex(
        (entry) => entry.address === props.linked?.miner_coldkey,
      );
      setAccounts(available);
      setSelected(matching >= 0 ? String(matching) : available.length === 1 ? "0" : "");
    });
  }

  function select(value: string): void {
    setSelected(value);
    setChecked(undefined);
    setEnablePayments(false);
    setError("");
    setNotice("");
  }

  async function checkWalletLink(): Promise<void> {
    const wallet = account();
    if (!wallet) return;
    await run(async () => {
      const netuid = await coldkeyLinkNetwork();
      const status = await checkColdkeyLink(wallet, netuid);
      setChecked({ netuid, status });
      setEnablePayments(false);
    });
  }

  async function start(): Promise<void> {
    const wallet = account();
    const check = checked();
    if (!wallet || !check?.status.enabled) return;
    // Open while the click still grants popup access. A regular link below
    // is also available when the browser blocks opening a new tab.
    popup = window.open("about:blank", "_blank");
    if (popup) popup.opener = null;
    await run(async () => {
      try {
        const started = await startColdkeyLink(
          wallet,
          check.netuid,
          check.status.allow_spend_scope === true && enablePayments(),
        );
        if (disposed) return;
        const authorize = new URL(started.authorize_url);
        if (authorize.protocol !== "https:")
          throw new Error("Ditto returned an invalid sign-in URL.");
        if (popup && !popup.closed) popup.location.replace(authorize.href);
        setPending({ start: started, expiresAt: Date.now() + started.expires_in * 1000 });
      } catch (err) {
        clearAttempt();
        throw err;
      }
    });
  }

  async function confirm(): Promise<void> {
    const wallet = account();
    const check = checked();
    const attempt = pending();
    if (!wallet || !check || !attempt) return;
    if (Date.now() >= attempt.expiresAt) {
      clearAttempt();
      setError("The Ditto sign-in expired. Start a new link.");
      return;
    }
    await run(async () => {
      const result = await confirmColdkeyLink(wallet, check.netuid, attempt.start.attempt_id);
      if (result.status !== "linked" || !result.coldkey_link) {
        throw new Error(result.error || "Could not confirm the coldkey link.");
      }
      setChecked({ ...check, status: { ...check.status, link: result.coldkey_link } });
      clearAttempt();
      setEnablePayments(false);
      setNotice("Coldkey linked to Ditto.");
      props.onChange?.();
    });
  }

  async function unlink(): Promise<void> {
    const wallet = account();
    const check = checked();
    if (!wallet || !check?.status.link) return;
    await run(async () => {
      await unlinkColdkeyLink(wallet, check.netuid);
      setChecked({ ...check, status: { ...check.status, link: null } });
      setNotice("Coldkey unlinked from Ditto.");
      props.onChange?.();
    });
  }

  return (
    <section class="ditto-link-section" aria-label="Coldkey Ditto account">
      <h4>Coldkey</h4>
      <Show when={linked()}>
        {(link) => (
          <>
            <p class="mono">{link().miner_coldkey}</p>
            <DittoLinkedAccount link={link()} />
          </>
        )}
      </Show>
      <Show
        when={props.enabled !== false || props.linked}
        fallback={<p class="muted">Coldkey linking is unavailable on this deployment.</p>}
      >
        <Show
          when={accounts().length}
          fallback={
            <>
              <p class="muted">Connect a Bittensor wallet to manage your coldkey link.</p>
              <button class="btn ghost" disabled={busy()} onClick={() => void connect()}>
                Connect Bittensor wallet
              </button>
            </>
          }
        >
          <label class="account-field ditto-link-wallet">
            Bittensor coldkey
            <select
              disabled={busy() || Boolean(pending())}
              value={selected()}
              onChange={(event) => select(event.currentTarget.value)}
            >
              <option value="">Choose an account</option>
              <For each={accounts()}>
                {(entry, index) => (
                  <option value={String(index())}>
                    {entry.name || entry.source} · {entry.address}
                  </option>
                )}
              </For>
            </select>
          </label>
          <Show
            when={checked()}
            fallback={
              <button
                class="btn ghost"
                disabled={busy() || !account()}
                onClick={() => void checkWalletLink()}
              >
                Check coldkey link
              </button>
            }
          >
            {(current) => (
              <Show
                when={pending()}
                fallback={
                  <Show
                    when={current().status.link}
                    fallback={
                      <Show
                        when={current().status.enabled}
                        fallback={
                          <p class="muted">Coldkey linking is unavailable on this deployment.</p>
                        }
                      >
                        <PaymentConsent
                          allowed={current().status.allow_spend_scope}
                          checked={enablePayments()}
                          disabled={busy()}
                          description="Covers eligible inference for agents on any hotkey with no link of its own whose latest evaluation payment came from this coldkey."
                          onChange={setEnablePayments}
                        />
                        <button class="btn" disabled={busy()} onClick={() => void start()}>
                          Link coldkey to Ditto
                        </button>
                      </Show>
                    }
                  >
                    {(link) => (
                      <>
                        <Show
                          when={props.linked && props.linked.miner_coldkey !== link().miner_coldkey}
                        >
                          <DittoLinkedAccount link={link()} />
                        </Show>
                        <button class="btn ghost" disabled={busy()} onClick={() => void unlink()}>
                          Unlink coldkey
                        </button>
                      </>
                    )}
                  </Show>
                }
              >
                {(attempt) => (
                  <>
                    <Show
                      when={ready()}
                      fallback={
                        <p role="status">
                          Sign in to Ditto and approve the link in the other tab.{" "}
                          <a
                            href={attempt().start.authorize_url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            Open Ditto sign-in
                          </a>
                        </p>
                      }
                    >
                      {(verified) => (
                        <div>
                          <p class="ditto-link-identity">
                            Confirm the link to{" "}
                            <strong>{verified().ditto_email || verified().ditto_user_id}</strong>
                            <DittoLinkBadge enabled={verified().credits_spend_enabled} />
                          </p>
                          <button class="btn" disabled={busy()} onClick={() => void confirm()}>
                            Confirm coldkey link
                          </button>{" "}
                        </div>
                      )}
                    </Show>
                    <button class="btn ghost" disabled={busy()} onClick={clearAttempt}>
                      Cancel coldkey link
                    </button>
                  </>
                )}
              </Show>
            )}
          </Show>
        </Show>
      </Show>
      <Show when={notice()}>
        <p role="status">{notice()}</p>
      </Show>
      <Show when={error()}>
        <p role="alert" class="account-error">
          {error()}
        </p>
      </Show>
    </section>
  );
}
