import { useState } from 'react'
import { useServerFn } from '@tanstack/react-start'
import { AlertTriangle, CheckCircle2, RefreshCw } from 'lucide-react'
import type { PopiReadyToRewardItem, PopiReadyToRewardPage } from '../lib/popi.schemas'
import { listPopiReadyToReward, mintPopiReceipt } from '../server/admin.functions'

const TIERS = ['T1', 'T2', 'T3'] as const
type Tier = (typeof TIERS)[number]

const FIELD =
  'mt-2 w-full rounded-lg border border-[var(--line)] bg-[var(--panel-soft)] px-3 py-2.5 text-sm outline-none transition-colors focus:border-[var(--cyan)] disabled:opacity-45'
const LABEL = 'block text-xs font-medium text-[var(--muted-strong)]'

const points = (value: number) => `${(value * 100).toFixed(1)}`

export function PopiRewardsPanel({
  initialPage,
  readOnly,
}: {
  initialPage: PopiReadyToRewardPage
  readOnly: boolean
}) {
  const reload = useServerFn(listPopiReadyToReward)
  const [page, setPage] = useState(initialPage)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')

  const refresh = async () => {
    setLoading(true)
    setError('')
    try {
      setPage(await reload({ data: {} }))
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to refresh the list')
    } finally {
      setLoading(false)
    }
  }

  const minted = (item: PopiReadyToRewardItem, receiptId: string) => {
    setPage((current) => {
      const items = current.items.filter(
        (other) => other.impact.impact_record_id !== item.impact.impact_record_id,
      )
      // A refresh may have dropped it already, with a count that says so.
      const removed = current.items.length - items.length
      return { ...current, items, count: current.count - removed }
    })
    setSuccess(
      `Receipt ${receiptId} minted for ${item.mint_request.feature_slug}. Its payout clock has started.`,
    )
  }

  return (
    <div className="mt-6 space-y-5">
      <div className="flex items-center justify-between gap-3">
        <p className="text-xs text-[var(--muted)]">
          {page.count} ready
          {page.count > page.items.length ? `, showing ${page.items.length}` : ''}
        </p>
        <button
          type="button"
          onClick={() => void refresh()}
          disabled={loading}
          className="inline-flex min-h-11 items-center gap-2 rounded-lg border border-[var(--line)] px-3 text-xs font-medium text-[var(--muted-strong)] transition-colors hover:border-[var(--line-strong)] hover:bg-white/5 disabled:opacity-40"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          Refresh
        </button>
      </div>
      {success ? (
        <p role="status" className="flex items-start gap-2 text-xs text-[var(--acid)]">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          {success}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="text-xs text-[var(--red)]">
          {error}
        </p>
      ) : null}
      {page.items.length === 0 ? (
        <p className="rounded-xl border border-[var(--line)] bg-[var(--panel)] px-5 py-8 text-sm text-[var(--muted)]">
          Nothing is ready. An improvement appears here when the council accepts it and its on/off
          test qualifies.
        </p>
      ) : (
        page.items.map((item) => (
          <RewardCard
            key={item.impact.impact_record_id}
            item={item}
            readOnly={readOnly}
            onMinted={(receiptId) => minted(item, receiptId)}
          />
        ))
      )}
    </div>
  )
}

function RewardCard({
  item,
  readOnly,
  onMinted,
}: {
  item: PopiReadyToRewardItem
  readOnly: boolean
  onMinted: (receiptId: string) => void
}) {
  const mint = useServerFn(mintPopiReceipt)
  const draft = item.mint_request
  const [title, setTitle] = useState(draft.feature_title)
  const [summary, setSummary] = useState(draft.feature_summary)
  const [tier, setTier] = useState<Tier | ''>(draft.impact_tier ?? '')
  const [confirmation, setConfirmation] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const ready =
    title.trim() !== '' && summary.trim() !== '' && tier !== '' && confirmation === item.confirmation

  const submit = async () => {
    if (tier === '' || !ready) return
    setSaving(true)
    setError('')
    try {
      const receipt = await mint({
        data: {
          ...draft,
          feature_title: title.trim(),
          feature_summary: summary.trim(),
          impact_tier: tier,
          confirmation,
        },
      })
      onMinted(receipt.receipt_id)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to mint the receipt')
      setSaving(false)
    }
  }

  const { impact } = item
  const disabled = readOnly || saving
  return (
    <section
      aria-label={draft.feature_slug}
      className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)]"
    >
      <div className="border-b border-[var(--line)] px-5 py-4">
        <h2 className="break-all font-mono text-sm font-semibold">{draft.feature_slug}</h2>
        <p className="mt-1 text-xs leading-5 text-[var(--muted)]">
          {impact.label}: {impact.metric} went from {points(impact.off_value)} to{' '}
          {points(impact.on_value)} ({impact.effect >= 0 ? '+' : ''}
          {points(impact.effect)} points, interval {points(impact.interval_low)} to{' '}
          {points(impact.interval_high)}, {impact.sample_size.toLocaleString()} questions)
        </p>
        <dl className="mt-3 grid gap-2 text-[11px] text-[var(--muted)] sm:grid-cols-2">
          {(
            [
              ['Hotkey', draft.miner_hotkey],
              ['Coldkey', draft.miner_coldkey],
              ['Submission', draft.submission_id],
              ['Source hash', draft.source_sha256],
            ] as const
          ).map(([name, value]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd className="break-all font-mono text-[var(--muted-strong)]">{value}</dd>
            </div>
          ))}
        </dl>
        {item.catalog_state ? (
          <p className="mt-3 flex items-start gap-2 text-xs text-[var(--amber)]">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            The catalog already has this feature ({item.catalog_state}). Check for prior art first.
          </p>
        ) : null}
      </div>
      <div className="space-y-4 p-5">
        <p className="text-xs leading-5 text-[var(--muted)]">
          The title and summary are public. Rewrite them in plain words. The write-up, merge proof
          and shipped date can be added later.
        </p>
        <div className="grid gap-4 sm:grid-cols-[1fr_8rem]">
          <label className={LABEL}>
            Title
            <input
              value={title}
              maxLength={200}
              disabled={disabled}
              onChange={(event) => setTitle(event.target.value)}
              className={FIELD}
            />
          </label>
          <label className={LABEL}>
            Tier
            <select
              value={tier}
              disabled={disabled}
              onChange={(event) => setTier(event.target.value as Tier | '')}
              className={FIELD}
            >
              <option value="">Choose</option>
              {TIERS.map((value) => (
                <option key={value}>{value}</option>
              ))}
            </select>
          </label>
        </div>
        <label className={LABEL}>
          Summary
          <textarea
            value={summary}
            maxLength={2000}
            rows={3}
            disabled={disabled}
            onChange={(event) => setSummary(event.target.value)}
            className={FIELD}
          />
        </label>
        <label className={LABEL}>
          Type <code className="text-white">{item.confirmation}</code> to confirm
          <input
            value={confirmation}
            autoComplete="off"
            disabled={disabled}
            onChange={(event) => setConfirmation(event.target.value)}
            className={FIELD}
          />
        </label>
        {error ? (
          <p role="alert" className="text-xs text-[var(--red)]">
            {error}
          </p>
        ) : null}
        <button
          type="button"
          onClick={() => void submit()}
          disabled={disabled || !ready}
          className="min-h-11 rounded-lg bg-[var(--acid)] px-4 text-xs font-semibold text-black transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-35"
        >
          {saving ? 'Minting…' : 'Mint receipt'}
        </button>
      </div>
    </section>
  )
}
