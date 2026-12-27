import { For, Show } from "solid-js";
import type { JSX } from "solid-js";

import { useEndpoint } from "../../data/useEndpoint";
import { fmtBpsPct, num, pct, relTime } from "../../lib/format";
import type { PopiContributionPreview, PopiContributionTaskPage } from "../../types/popi";

const STATUS_TONE = { ready: "status-good", waiting: "status-neutral", blocked: "status-warn" };

const TIER_BASIS = {
  proposed: "Tier proposed",
  approved: "Tier approved",
  receipt: "Receipt minted",
};

/** Merged pull requests for published tasks, and what each would have received. */
export function PopiContributions(): JSX.Element {
  const preview = useEndpoint<PopiContributionPreview>("/public/popi/contributions/preview");
  const tasks = useEndpoint<PopiContributionTaskPage>("/public/popi/contributions/tasks?limit=50");

  return (
    <section class="popi-section popi-contributions" aria-label="Merged contributions">
      <div class="popi-section-title">
        <h3>Merged contributions</h3>
        <span>Preview, not paid</span>
      </div>
      <Show when={preview.error()}>
        <p class="popi-note" role="alert">
          The contribution preview could not be loaded.{" "}
          <button class="btn" type="button" onClick={() => preview.refresh()}>
            Try again
          </button>
        </p>
      </Show>
      <Show when={!preview.error() && preview.data()}>
        {(data) => (
          <>
            <p class="popi-note">
              Take a published task, open a pull request after it was published, and get it merged
              into {data().target_repos.join(" or ")}. It must then stand for {data().hold_days}{" "}
              days without being reverted. Other pull requests are welcome but do not count here.
            </p>
            <div class="popi-preview-banner" role="status">
              <strong>{data().label}</strong>
              <p>
                {data().notice} Live share {fmtBpsPct(data().paid_share_bps)}, pretend share{" "}
                {fmtBpsPct(data().preview_share_bps)} of PoPI.
              </p>
              <Show when={!data().agreement_published}>
                <p>
                  <b>Blocked:</b> no contributor agreement is published yet, so no contribution can
                  qualify.
                </p>
              </Show>
              <Show when={!data().policy_owner_confirmed}>
                <p>These rules and numbers are proposed and may change.</p>
              </Show>
            </div>
            <p class="popi-note">
              <strong>Registration matters.</strong> {data().registration_notice}
            </p>

            <h4>Open tasks</h4>
            <Show
              when={!tasks.error()}
              fallback={
                <p class="popi-note" role="alert">
                  The task list could not be loaded.
                </p>
              }
            >
              <Show
                when={(tasks.data()?.items.length ?? 0) > 0}
                fallback={
                  <p class="popi-note">
                    {tasks.loading() ? "Loading tasks…" : "No task is open right now."}
                  </p>
                }
              >
                <ul>
                  <For each={tasks.data()?.items}>
                    {(task) => (
                      <li>
                        <a href={task.issue_url} target="_blank" rel="noopener noreferrer">
                          {task.title} ({task.repo}#{task.issue_number}) ↗
                        </a>{" "}
                        up to {task.max_tier}
                      </li>
                    )}
                  </For>
                </ul>
              </Show>
            </Show>

            <h4>What merged work would have received</h4>
            <Show
              when={data().entries.length > 0}
              fallback={<p class="popi-note">No merged contribution has a tier yet.</p>}
            >
              <div class="popi-receipt-list">
                <For each={data().entries}>
                  {(entry) => (
                    <div class="popi-receipt-item">
                      <div class="popi-receipt-top">
                        <span class={"popi-badge tier-" + entry.tier}>{entry.tier}</span>
                        <span class={"popi-badge " + STATUS_TONE[entry.status]}>
                          {entry.status}
                        </span>
                        <strong>{entry.task_title}</strong>
                        <a href={entry.pr_url} target="_blank" rel="noopener noreferrer">
                          #{entry.pr_number} by {entry.github_login} ↗
                        </a>
                      </div>
                      <p class="popi-cap-summary">
                        Would have received {pct(entry.would_have_received_share)} of PoPI at the
                        pretend share. {TIER_BASIS[entry.tier_basis]}, {num(entry.counted_credit)}{" "}
                        credits counted.
                      </p>
                      <Show when={entry.blockers.length > 0}>
                        <ul>
                          <For each={entry.blockers}>{(note) => <li>{note.message}</li>}</For>
                        </ul>
                      </Show>
                      <Show when={entry.hotkey && entry.hotkey_registered == null}>
                        <p class="popi-note">
                          SN118 registration of the linked hotkey could not be checked.
                        </p>
                      </Show>
                      <Show when={entry.hotkey_registered === false}>
                        <p class="popi-note">
                          The linked hotkey is not registered on SN118, so its share would have gone
                          to other miners.
                        </p>
                      </Show>
                      <div class="popi-receipt-meta">
                        <span title={entry.merged_at}>Merged {relTime(entry.merged_at)}</span>
                        <span title={entry.checked_at}>Checked {relTime(entry.checked_at)}</span>
                      </div>
                    </div>
                  )}
                </For>
              </div>
            </Show>
            <Show when={data().awaiting_tier > 0}>
              <p class="popi-note">
                Merged and waiting for a tier proposal: {data().awaiting_tier}.
              </p>
            </Show>
          </>
        )}
      </Show>
    </section>
  );
}
