import { useState } from 'react'
import { useServerFn } from '@tanstack/react-start'
import { CheckCircle2, Flame, RefreshCw } from 'lucide-react'
import {
  BURN_ACTIONS,
  BUYBACK_MODES,
  submissionFeeBuybackConfirmation,
  type SubmissionFeeBuybackControl as Control,
} from '../lib/submission-fee-buyback.schemas'
import {
  getSubmissionFeeBuybackControl,
  setSubmissionFeeBuybackControl,
} from '../server/admin.functions'

const RAO_PER_TAO = 1_000_000_000
const fmtTao = (rao: number, digits = 6) =>
  new Intl.NumberFormat('en-US', { maximumFractionDigits: digits }).format(
    rao / RAO_PER_TAO,
  )

export function SubmissionFeeBuybackControl({
  initialState,
  initialError,
  readOnly,
}: {
  initialState: Control | null
  initialError?: string | null
  readOnly: boolean
}) {
  const refreshControl = useServerFn(getSubmissionFeeBuybackControl)
  const applyPolicy = useServerFn(setSubmissionFeeBuybackControl)
  const [state, setState] = useState<Control | null>(initialState)
  const [mode, setMode] = useState(initialState?.current.policy.mode ?? 'off')
  const [bps, setBps] = useState(
    initialState?.current.policy.buyback_burn_bps ?? 0,
  )
  const [burnAction, setBurnAction] = useState(
    initialState?.current.policy.burn_action ?? 'burn_alpha',
  )
  const [includeReadmissions, setIncludeReadmissions] = useState(
    initialState?.current.policy.include_readmissions ?? true,
  )
  const [reason, setReason] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(initialError ?? '')
  const [success, setSuccess] = useState('')

  const expectedConfirmation = submissionFeeBuybackConfirmation(
    mode,
    bps,
    burnAction,
    includeReadmissions,
  )
  const validEnforce = mode !== 'enforce' || bps > 0
  const ready =
    state !== null &&
    validEnforce &&
    reason.trim().length >= 8 &&
    confirmation.trim() === expectedConfirmation

  const syncFrom = (next: Control) => {
    setState(next)
    setMode(next.current.policy.mode)
    setBps(next.current.policy.buyback_burn_bps)
    setBurnAction(next.current.policy.burn_action)
    setIncludeReadmissions(next.current.policy.include_readmissions)
    setReason('')
    setConfirmation('')
  }

  const refresh = async () => {
    setLoading(true)
    setError('')
    setSuccess('')
    try {
      syncFrom(await refreshControl())
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : 'Unable to refresh buyback-and-burn policy',
      )
    } finally {
      setLoading(false)
    }
  }

  const submit = async () => {
    if (!ready || !state) return
    setLoading(true)
    setError('')
    setSuccess('')
    try {
      const next = await applyPolicy({
        data: {
          expectedRevision: state.current.revision,
          policy: {
            ...state.current.policy,
            mode,
            buyback_burn_bps: bps,
            burn_action: burnAction,
            include_readmissions: includeReadmissions,
          },
          reason,
          confirmation: confirmation.trim(),
        },
      })
      syncFrom(next)
      setSuccess(
        `Updated submission-fee buyback-and-burn to ${mode} at ${(bps / 100).toFixed(2)}% (${burnAction}).`,
      )
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : 'Unable to update buyback-and-burn policy',
      )
    } finally {
      setLoading(false)
    }
  }

  if (!state) {
    return (
      <section className="overflow-hidden rounded-xl border border-[var(--red)]/25 bg-[var(--panel)] p-5">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="flex items-start gap-3">
            <div className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-[var(--red-dim)] text-[var(--red)]">
              <Flame className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold">
                Submission-fee buyback &amp; burn unavailable
              </h2>
              <p className="mt-1 text-xs leading-5 text-[var(--muted-strong)]">
                {error || 'Unable to load buyback-and-burn policy state.'}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={refresh}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--line)] bg-white/[0.03] px-3 py-1.5 text-xs font-medium text-[var(--muted-strong)] hover:bg-white/[0.06] disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            Retry
          </button>
        </div>
      </section>
    )
  }

  const { accounting } = state

  return (
    <section className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)]">
      <div className="flex flex-col gap-4 border-b border-[var(--line)] px-5 py-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex items-start gap-3">
          <div className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-[var(--amber-dim)] text-[var(--amber)]">
            <Flame className="h-4 w-4" />
          </div>
          <div>
            <h2 className="text-sm font-semibold">
              Submission-fee buyback &amp; burn
            </h2>
            <p className="mt-1 max-w-[72ch] text-xs leading-5 text-[var(--muted)]">
              Allocate a Backroom-controlled percentage of new miner submission
              fees (forward-only from activation; prior historical fees are
              excluded) to buy back SN118 Alpha and burn or recycle it on
              Subtensor. Policy revisions are CAS-guarded; custody signing
              remains separate.
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => void refresh()}
          disabled={loading}
          className="inline-flex min-h-11 shrink-0 items-center justify-center gap-2 rounded-lg border border-[var(--line)] px-3 text-xs font-medium text-[var(--muted-strong)] transition-colors hover:border-[var(--line-strong)] hover:bg-white/5 disabled:opacity-40"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          Refresh
        </button>
      </div>

      <dl className="grid gap-px border-b border-[var(--line)] bg-[var(--line)] sm:grid-cols-2 lg:grid-cols-4">
        {[
          [
            'Active policy',
            `${state.current.policy.mode.toUpperCase()} · ${(state.current.policy.buyback_burn_bps / 100).toFixed(2)}% (${state.current.policy.burn_action})`,
          ],
          [
            'Target buyback',
            `${fmtTao(accounting.target_buyback_rao, 6)} TAO`,
          ],
          [
            'Pending obligation',
            `${fmtTao(accounting.pending_obligation_rao, 6)} TAO`,
          ],
          [
            'SN118 Alpha burned',
            `${fmtTao(accounting.total_alpha_burned_rao, 4)} α (${accounting.receipt_count} receipts)`,
          ],
        ].map(([label, value]) => (
          <div key={label} className="min-w-0 bg-[var(--panel)] px-5 py-4">
            <dt className="text-[11px] text-[var(--muted)]">{label}</dt>
            <dd className="mt-1 truncate font-mono text-xs text-white">
              {value}
            </dd>
          </div>
        ))}
      </dl>

      {!readOnly ? (
        <div className="space-y-4 p-5 text-xs">
          <div className="grid gap-4 sm:grid-cols-3">
            <label className="space-y-1">
              <span className="text-[var(--muted)]">Mode</span>
              <select
                value={mode}
                onChange={(e) =>
                  setMode(e.target.value as (typeof BUYBACK_MODES)[number])
                }
                className="w-full rounded-lg border border-[var(--line)] bg-[var(--panel-soft)] px-3 py-2 text-white"
              >
                {BUYBACK_MODES.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-[var(--muted)]">
                Buyback &amp; burn % ({(bps / 100).toFixed(2)}% / {bps} bps)
              </span>
              <input
                type="number"
                min={0}
                max={10000}
                step={50}
                value={bps}
                onChange={(e) =>
                  setBps(
                    Math.max(0, Math.min(10000, Number(e.target.value) || 0)),
                  )
                }
                className="w-full rounded-lg border border-[var(--line)] bg-[var(--panel-soft)] px-3 py-2 font-mono text-white"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[var(--muted)]">Subtensor burn action</span>
              <select
                value={burnAction}
                onChange={(e) =>
                  setBurnAction(e.target.value as (typeof BURN_ACTIONS)[number])
                }
                className="w-full rounded-lg border border-[var(--line)] bg-[var(--panel-soft)] px-3 py-2 text-white"
              >
                {BURN_ACTIONS.map((a) => (
                  <option key={a} value={a}>
                    {a}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <label className="inline-flex items-center gap-2 text-[var(--muted-strong)]">
            <input
              type="checkbox"
              checked={includeReadmissions}
              onChange={(e) => setIncludeReadmissions(e.target.checked)}
            />
            Include freshly paid readmission fees in buyback-and-burn basis
          </label>

          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1">
              <span className="text-[var(--muted)]">
                Operator reason (min 8 chars)
              </span>
              <input
                type="text"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="Adjust SN118 fee buyback-and-burn share"
                className="w-full rounded-lg border border-[var(--line)] bg-[var(--panel-soft)] px-3 py-2 text-white"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[var(--muted)]">
                Type exact confirmation:{' '}
                <code className="text-[var(--amber)]">{expectedConfirmation}</code>
              </span>
              <input
                type="text"
                value={confirmation}
                onChange={(e) => setConfirmation(e.target.value)}
                placeholder={expectedConfirmation}
                className="w-full rounded-lg border border-[var(--line)] bg-[var(--panel-soft)] px-3 py-2 font-mono text-white"
              />
            </label>
          </div>

          {error ? (
            <p className="text-[var(--red)]">{error}</p>
          ) : null}
          {success ? (
            <p className="inline-flex items-center gap-1.5 text-[var(--acid)]">
              <CheckCircle2 className="h-3.5 w-3.5" />
              {success}
            </p>
          ) : null}

          <button
            type="button"
            disabled={!ready || loading}
            onClick={() => void submit()}
            className="inline-flex min-h-10 items-center justify-center rounded-lg bg-[var(--acid)] px-4 text-xs font-semibold text-black disabled:opacity-40"
          >
            Save buyback policy (rev {state.current.revision} →{' '}
            {state.current.revision + 1})
          </button>
        </div>
      ) : null}
    </section>
  )
}
