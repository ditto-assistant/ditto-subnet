import type {
  ContributionPage,
  ContributionPreview,
  ContributionTaskPage,
} from '../lib/popi-contributions.schemas'

const STATUS_COLOR = {
  ready: 'text-[var(--acid)]',
  waiting: 'text-[var(--muted-strong)]',
  blocked: 'text-[var(--red)]',
} as const

const cell = 'px-3 py-2 align-top'
const heading = 'px-3 py-2 text-left font-medium'

function percent(value: number) {
  return `${(value * 100).toFixed(2)}%`
}

function day(value: string | null | undefined) {
  return value ? value.slice(0, 10) : 'not yet'
}

/** Read-only. Operators publish, check, decide and mint through the MCP tools. */
export function PopiContributionsPanel({
  preview,
  contributions,
  tasks,
}: {
  preview: ContributionPreview
  contributions: ContributionPage
  tasks: ContributionTaskPage
}) {
  return (
    <div className="space-y-8">
      <section
        aria-label="Preview"
        className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-5"
      >
        <h2 className="text-lg font-semibold">{preview.label}</h2>
        <p className="mt-2 text-sm text-[var(--muted-strong)]">{preview.notice}</p>
        <p className="mt-2 text-sm text-[var(--muted-strong)]">
          Live share {percent(preview.paid_share_bps / 10_000)}. Pretend share{' '}
          {percent(preview.preview_share_bps / 10_000)} of PoPI. Hold {preview.hold_days} days. Cap{' '}
          {preview.max_active_credits_per_person} active credits per person.
        </p>
        <p className="mt-2 text-sm text-[var(--muted-strong)]">{preview.registration_notice}</p>
        {!preview.agreement_published && (
          <p role="status" className="mt-3 text-sm font-medium text-[var(--red)]">
            Blocked: no contributor agreement is published, so no contribution can qualify.
          </p>
        )}
        {!preview.policy_owner_confirmed && (
          <p role="status" className="mt-3 text-sm font-medium text-[var(--red)]">
            The rules and numbers are pending owner confirmation. No receipt can be minted.
          </p>
        )}
        {preview.awaiting_tier > 0 && (
          <p className="mt-3 text-sm">
            Merged and waiting for a tier proposal: {preview.awaiting_tier}
          </p>
        )}
        {preview.entries.length === 0 ? (
          <p className="mt-4 text-sm text-[var(--muted)]">No merged work has a tier yet.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr>
                  <th className={heading}>Contribution</th>
                  <th className={heading}>Tier</th>
                  <th className={heading}>Status</th>
                  <th className={heading}>Counted credit</th>
                  <th className={heading}>Would have received</th>
                </tr>
              </thead>
              <tbody>
                {preview.entries.map((entry) => (
                  <tr key={entry.pr_url} className="border-t border-[var(--line)]">
                    <td className={cell}>
                      <a href={entry.pr_url} target="_blank" rel="noreferrer">
                        #{entry.pr_number} {entry.task_title}
                      </a>
                      <div className="text-xs text-[var(--muted)]">{entry.github_login}</div>
                    </td>
                    <td className={cell}>
                      {entry.tier} ({entry.tier_basis})
                    </td>
                    <td className={`${cell} ${STATUS_COLOR[entry.status]}`}>
                      {entry.status}
                      {entry.hotkey_registered === false && (
                        <div className="text-xs">Hotkey not registered on SN118</div>
                      )}
                      {entry.hotkey && entry.hotkey_registered == null && (
                        <div className="text-xs">Could not check SN118 registration</div>
                      )}
                    </td>
                    <td className={cell}>{entry.counted_credit.toFixed(2)}</td>
                    <td className={cell}>{percent(entry.would_have_received_share)} of PoPI</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section aria-label="Pull requests">
        <h2 className="text-lg font-semibold">Pull requests ({contributions.count})</h2>
        {contributions.items.length === 0 && (
          <p className="mt-2 text-sm text-[var(--muted)]">None registered yet.</p>
        )}
        <ul className="mt-3 space-y-3">
          {contributions.items.map((item) => (
            <li
              key={item.contribution_id}
              className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4 text-sm"
            >
              <a href={item.pr_url} target="_blank" rel="noreferrer" className="font-medium">
                {item.repo}#{item.pr_number}
              </a>{' '}
              by {item.github_login} for {item.task.title}
              {item.latest_check ? (
                <>
                  <p className={`mt-1 ${STATUS_COLOR[item.latest_check.status]}`}>
                    {item.latest_check.status}, checked {day(item.latest_check.checked_at)}, merged{' '}
                    {day(item.latest_check.merged_at)}, hold ends{' '}
                    {day(item.latest_check.hold_ends_at)}
                  </p>
                  <ul className="mt-1 list-disc pl-5 text-[var(--muted-strong)]">
                    {[...item.latest_check.blockers, ...item.latest_check.flags].map((note) => (
                      <li key={note.code}>{note.message}</li>
                    ))}
                  </ul>
                </>
              ) : (
                <p className="mt-1 text-[var(--muted)]">Not checked yet.</p>
              )}
              <p className="mt-1">
                {item.approval.rejected
                  ? 'Rejected.'
                  : `Tier ${item.approval.proposed_tier ?? 'not proposed'}. Approvals from people: ${item.approval.human_approvals} of ${item.approval.human_approvals_required}. ${item.approval.rule}`}
              </p>
              {item.receipt_id && (
                <p className="mt-1">
                  Receipt {item.receipt_id}
                  {item.receipt_revoked && ' (revoked)'}
                </p>
              )}
              {item.attention.length > 0 && (
                <div role="alert" className="mt-1 font-medium text-[var(--red)]">
                  {item.receipt_needs_review
                    ? 'A later check no longer supports this receipt. Review it for revocation.'
                    : 'This contribution lost something it had. Review it.'}
                  <ul className="list-disc pl-5">
                    {item.attention.map((reason) => (
                      <li key={reason.code}>{reason.message}</li>
                    ))}
                  </ul>
                </div>
              )}
            </li>
          ))}
        </ul>
      </section>

      <section aria-label="Tasks">
        <h2 className="text-lg font-semibold">Published tasks ({tasks.count})</h2>
        {tasks.items.length === 0 && (
          <p className="mt-2 text-sm text-[var(--muted)]">
            None published. Only work on a published task counts.
          </p>
        )}
        <ul className="mt-3 space-y-2 text-sm">
          {tasks.items.map((task) => (
            <li key={task.task_id}>
              <a href={task.issue_url} target="_blank" rel="noreferrer">
                {task.repo}#{task.issue_number}
              </a>{' '}
              {task.title}, up to {task.max_tier}, {task.closed_at ? 'closed' : 'open'}
            </li>
          ))}
        </ul>
      </section>
    </div>
  )
}
