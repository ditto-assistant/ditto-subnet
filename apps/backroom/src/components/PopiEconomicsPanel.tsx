import { useRef, useState } from 'react'
import { useServerFn } from '@tanstack/react-start'
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  CircleDollarSign,
  Cpu,
  Hourglass,
  Layers,
  Plus,
  RefreshCw,
  Server,
  Trash2,
  TrendingDown,
  TrendingUp,
} from 'lucide-react'
import {
  INFRA_COST_CONFIRMATION,
  type InfraCostItem,
  type PopiEconomicsSnapshot,
  type Sn118InfraCostScheduleView,
} from '../lib/popi.schemas'
import {
  getPopiEconomics,
  updateSn118InfraCosts,
} from '../server/admin.functions'
import { MetricCard } from './MetricCard'

const MICROS_PER_USD = 1_000_000
const RAO_PER_TAO = 1_000_000_000

const WINDOWS = [
  { id: 'since_popi_enforce' as const, label: 'Since PoPI enforce' },
  { id: '7h' as const, label: '7h' },
  { id: '24h' as const, label: '24h' },
  { id: '7d' as const, label: '7d' },
  { id: '30d' as const, label: '30d' },
]

const INFRA_CATEGORIES: Array<InfraCostItem['category']> = [
  'platform',
  'inference_relay',
  'screener',
  'validator',
  'challenge_scorer',
  'cathedral',
  'storage',
  'database',
  'other',
]

function fmtUsdMicros(micros: number | null | undefined, digits = 2): string {
  if (micros === null || micros === undefined) return 'N/A'
  const usd = micros / MICROS_PER_USD
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(usd)
}

function fmtSignedUsdMicros(micros: number | null | undefined): string {
  if (micros === null || micros === undefined) return 'N/A'
  const prefix = micros > 0 ? '+' : ''
  return `${prefix}${fmtUsdMicros(micros)}`
}

function fmtBps(bps: number | null | undefined): string {
  if (bps === null || bps === undefined) return 'N/A'
  return `${(bps / 100).toFixed(1)}%`
}

function fmtTao(rao: number, digits = 4): string {
  return `${new Intl.NumberFormat('en-US', {
    maximumFractionDigits: digits,
  }).format(rao / RAO_PER_TAO)} TAO`
}

function fmtPctChange(pct: number | null | undefined): string {
  if (pct === null || pct === undefined) return 'N/A'
  const prefix = pct > 0 ? '+' : ''
  return `${prefix}${pct.toFixed(1)}%`
}

function fmtDate(value: string | null | undefined): string {
  if (!value) return '—'
  return `${new Intl.DateTimeFormat('en-US', {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: 'UTC',
  }).format(new Date(value))} UTC`
}

interface EditableInfraRow {
  key: string
  label: string
  category: InfraCostItem['category']
  monthlyUsd: string
  notes: string
  active: boolean
}

function toEditableRows(items: InfraCostItem[]): EditableInfraRow[] {
  return items.map((item) => ({
    key: item.key,
    label: item.label,
    category: item.category,
    monthlyUsd: (item.monthly_usd_micros / MICROS_PER_USD).toFixed(2),
    notes: item.notes ?? '',
    active: item.active,
  }))
}

export function PopiEconomicsPanel({
  initialSnapshot,
  initialInfraCosts,
  readOnly,
}: {
  initialSnapshot: PopiEconomicsSnapshot
  initialInfraCosts: Sn118InfraCostScheduleView
  readOnly: boolean
}) {
  const fetchEconomics = useServerFn(getPopiEconomics)
  const saveInfraCosts = useServerFn(updateSn118InfraCosts)

  const [snapshot, setSnapshot] = useState<PopiEconomicsSnapshot>(initialSnapshot)
  const [infraSchedule, setInfraSchedule] =
    useState<Sn118InfraCostScheduleView>(initialInfraCosts)

  const [selectedWindow, setSelectedWindow] = useState<
    'since_popi_enforce' | '7h' | '24h' | '7d' | '30d'
  >(
    initialSnapshot.window === 'custom'
      ? 'since_popi_enforce'
      : initialSnapshot.window,
  )
  const [taoUsdOverride, setTaoUsdOverride] = useState('')
  const [loadingEconomics, setLoadingEconomics] = useState(false)
  const [economicsError, setEconomicsError] = useState('')

  const [rows, setRows] = useState<EditableInfraRow[]>(() =>
    toEditableRows(initialInfraCosts.items),
  )
  const [configured, setConfigured] = useState(initialInfraCosts.configured)
  const [reason, setReason] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [savingInfra, setSavingInfra] = useState(false)
  const [infraError, setInfraError] = useState('')
  const [infraSuccess, setInfraSuccess] = useState('')
  const loadWindowRequestIdRef = useRef(0)

  const parseTaoOverride = ():
    | { ok: true; value: number | undefined }
    | { ok: false; error: string } => {
    const trimmed = taoUsdOverride.trim()
    if (!trimmed) return { ok: true, value: undefined }
    const parsed = Number(trimmed)
    if (!Number.isFinite(parsed) || parsed <= 0) {
      return {
        ok: false,
        error: 'TAO/USD override must be a positive number (or leave blank for live spot).',
      }
    }
    return { ok: true, value: parsed }
  }

  const refreshWindow = async (
    nextWindow: 'since_popi_enforce' | '7h' | '24h' | '7d' | '30d',
  ) => {
    const parsed = parseTaoOverride()
    if (!parsed.ok) {
      setEconomicsError(parsed.error)
      return
    }
    await loadWindow(nextWindow, parsed.value)
  }

  const loadWindow = async (
    nextWindow: 'since_popi_enforce' | '7h' | '24h' | '7d' | '30d',
    overrideValue?: number,
  ) => {
    const requestId = ++loadWindowRequestIdRef.current
    setLoadingEconomics(true)
    setEconomicsError('')
    try {
      const next = await fetchEconomics({
        data: {
          window: nextWindow,
          ...(overrideValue !== undefined ? { tao_usd: overrideValue } : {}),
        },
      })
      if (requestId !== loadWindowRequestIdRef.current) return
      setSnapshot(next)
      setSelectedWindow(nextWindow)
    } catch (cause) {
      if (requestId !== loadWindowRequestIdRef.current) return
      setEconomicsError(
        cause instanceof Error ? cause.message : 'Unable to refresh PoPI economics',
      )
    } finally {
      if (requestId === loadWindowRequestIdRef.current) {
        setLoadingEconomics(false)
      }
    }
  }

  const updateRow = <K extends keyof EditableInfraRow>(
    index: number,
    field: K,
    value: EditableInfraRow[K],
  ) => {
    setRows((prev) =>
      prev.map((row, i) => (i === index ? { ...row, [field]: value } : row)),
    )
  }

  const addRow = () => {
    setConfigured(true)
    setRows((prev) => {
      const used = new Set(prev.map((row) => row.key.trim()))
      let n = prev.length + 1
      while (used.has(`infra_item_${n}`)) n += 1
      return [
        ...prev,
        {
          key: `infra_item_${n}`,
          label: '',
          category: 'other',
          monthlyUsd: '0.00',
          notes: '',
          active: true,
        },
      ]
    })
  }

  const removeRow = (index: number) => {
    setRows((prev) => prev.filter((_, i) => i !== index))
  }

  const draftMonthlyMicros = rows.reduce((sum, row) => {
    if (!row.active) return sum
    const parsed = Number(row.monthlyUsd)
    if (!Number.isFinite(parsed) || parsed < 0) return sum
    return sum + Math.round(parsed * MICROS_PER_USD)
  }, 0)

  const canSaveInfra =
    !readOnly &&
    !savingInfra &&
    reason.trim().length >= 8 &&
    confirmation.trim() === INFRA_COST_CONFIRMATION &&
    new Set(rows.map((row) => row.key.trim())).size === rows.length &&
    rows.every((row) => {
      const trimmed = row.monthlyUsd.trim()
      const parsed = Number(trimmed)
      return (
        /^[a-z0-9][a-z0-9_-]{0,63}$/.test(row.key.trim()) &&
        row.label.trim().length > 0 &&
        trimmed !== '' &&
        Number.isFinite(parsed) &&
        parsed >= 0
      )
    })

  const handleSaveInfra = async () => {
    if (!canSaveInfra) return
    setSavingInfra(true)
    setInfraError('')
    setInfraSuccess('')
    try {
      const payloadItems: InfraCostItem[] = rows.map((row) => ({
        key: row.key.trim(),
        label: row.label.trim(),
        category: row.category,
        monthly_usd_micros: Math.round(Number(row.monthlyUsd) * MICROS_PER_USD),
        notes: row.notes.trim() ? row.notes.trim() : null,
        active: row.active,
      }))
      const updated = await saveInfraCosts({
        data: {
          expectedRevision: infraSchedule.revision,
          items: payloadItems,
          configured,
          reason: reason.trim(),
          confirmation: confirmation.trim(),
        },
      })
      setInfraSchedule(updated)
      setRows(toEditableRows(updated.items))
      setConfigured(updated.configured)
      setReason('')
      setConfirmation('')
      setInfraSuccess(
        `Saved fixed infra schedule revision ${updated.revision} (${fmtUsdMicros(updated.monthly_total_usd_micros)}/mo).`,
      )
      await refreshWindow(selectedWindow)
    } catch (cause) {
      setInfraError(
        cause instanceof Error ? cause.message : 'Unable to save fixed infra schedule',
      )
    } finally {
      setSavingInfra(false)
    }
  }

  const {
    fee_revenue: fees,
    variable_costs: vc,
    variable_profit: vp,
    fixed_infra: fixed,
    net_profit: np,
    deferred_liability: deferred,
    pre_vs_post_popi: delta,
    popi_context: ctx,
  } = snapshot

  const hosted = vc.hosted_inference
  const council = vc.council_llm
  const cathedral = vc.cathedral_eval

  const inferenceDeltaText = delta.available
    ? fmtPctChange(delta.daily_hosted_inference_actual_pct_change)
    : 'N/A'

  return (
    <div className="space-y-6">
      {/* Window controls & context bar */}
      <section className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Economics time window">
            {WINDOWS.map((win) => {
              const active = selectedWindow === win.id
              return (
                <button
                  key={win.id}
                  type="button"
                  disabled={loadingEconomics}
                  onClick={() => void refreshWindow(win.id)}
                  className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
                    active
                      ? 'border-[var(--acid)]/50 bg-[var(--acid-dim)] text-[var(--acid)]'
                      : 'border-[var(--line)] bg-white/[0.02] text-[var(--muted-strong)] hover:border-[var(--line-strong)] hover:text-white'
                  }`}
                >
                  {win.label}
                </button>
              )
            })}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-2 text-xs text-[var(--muted)]">
              <span>TAO/USD override</span>
              <input
                type="number"
                step="0.01"
                min="0.01"
                placeholder={snapshot.tao_usd ? String(snapshot.tao_usd) : 'Live spot'}
                value={taoUsdOverride}
                onChange={(e) => setTaoUsdOverride(e.target.value)}
                className="w-28 rounded-lg border border-[var(--line)] bg-[var(--panel-soft)] px-2.5 py-1.5 text-xs text-white placeholder:text-[var(--muted)]"
              />
            </label>
            <button
              type="button"
              disabled={loadingEconomics}
              onClick={() => void refreshWindow(selectedWindow)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--line)] bg-white/[0.04] px-3 py-1.5 text-xs font-medium text-white hover:border-[var(--line-strong)] disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loadingEconomics ? 'animate-spin' : ''}`} />
              Refresh
            </button>
          </div>
        </div>

        <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-1.5 border-t border-[var(--line)] pt-3 text-[11px] text-[var(--muted)]">
          <span>
            Window: <strong className="text-[var(--muted-strong)]">{fmtDate(snapshot.window_start)}</strong> →{' '}
            <strong className="text-[var(--muted-strong)]">{fmtDate(snapshot.window_end)}</strong> (
            {snapshot.window_hours.toFixed(1)}h)
          </span>
          <span>
            TAO/USD:{' '}
            <strong className="text-[var(--muted-strong)]">
              {snapshot.tao_usd !== null && snapshot.tao_usd !== undefined
                ? `$${snapshot.tao_usd.toFixed(2)}`
                : 'Unavailable'}
            </strong>{' '}
            ({snapshot.tao_usd_source})
          </span>
          <span>
            PoPI mode: <strong className="uppercase text-[var(--acid)]">{ctx.mode}</strong>
          </span>
          <span>
            Hosted council loop:{' '}
            <strong className={ctx.council_loop_enabled ? 'text-[var(--cyan)]' : 'text-[var(--amber)]'}>
              {ctx.council_loop_enabled ? 'Enabled' : 'Disabled (desktop/manual)'}
            </strong>
          </span>
          <span>
            Effective burn: <strong className="text-[var(--muted-strong)]">{fmtBps(ctx.effective_burn_bps)}</strong>
          </span>
          <span>
            Active receipts:{' '}
            <strong className="text-[var(--muted-strong)]">
              {ctx.active_agent_receipts}A / {ctx.active_generator_receipts}G / {ctx.active_security_receipts}S
            </strong>
          </span>
        </div>

        {economicsError ? (
          <p className="mt-3 rounded-lg border border-[var(--red)]/30 bg-[var(--red-dim)] px-3 py-2 text-xs text-[var(--red)]">
            {economicsError}
          </p>
        ) : null}
      </section>

      {/* Explicit truth-in-accounting warning banners */}
      {np.excludes_unconfigured_fixed_infra ? (
        <section
          role="status"
          className="flex items-start gap-3 rounded-xl border border-[var(--amber)]/35 bg-[var(--amber-dim)] px-4 py-3 text-xs leading-5 text-[var(--muted-strong)]"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-[var(--amber)]" />
          <div>
            <span className="font-semibold text-[var(--amber)]">
              Fixed infrastructure schedule is not configured yet.
            </span>{' '}
            Net profit currently excludes fixed infrastructure ($0.00/mo placeholder). Configure your monthly servers,
            screeners, validators, and database line items below for true fully-loaded net profit.
          </div>
        </section>
      ) : null}

      {snapshot.tao_usd_source === 'unavailable' ? (
        <section
          role="status"
          className="flex items-start gap-3 rounded-xl border border-[var(--amber)]/35 bg-[var(--amber-dim)] px-4 py-3 text-xs leading-5 text-[var(--muted-strong)]"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-[var(--amber)]" />
          <div>
            <span className="font-semibold text-[var(--amber)]">Live TAO/USD spot is unavailable.</span>{' '}
            Exact TAO fees and USD variable costs are shown, while USD revenue and profit margins are withheld. Enter a
            TAO/USD override above to compute USD P&amp;L.
          </div>
        </section>
      ) : null}

      {council.unmetered_votes > 0 ? (
        <section
          role="status"
          className="flex items-start gap-3 rounded-xl border border-[var(--cyan)]/35 bg-[var(--cyan-dim)] px-4 py-3 text-xs leading-5 text-[var(--muted-strong)]"
        >
          <Cpu className="mt-0.5 h-4 w-4 shrink-0 text-[var(--cyan)]" />
          <div>
            <span className="font-semibold text-[var(--cyan)]">
              {council.unmetered_votes.toLocaleString()} unmetered PoPI council vote
              {council.unmetered_votes === 1 ? '' : 's'} in window.
            </span>{' '}
            Legacy pre-metering evaluations or manual votes without token telemetry are tracked explicitly and never
            silently folded into metered cash spend.
          </div>
        </section>
      ) : null}

      {/* Top KPI Summary Strip */}
      <section className="summary-strip overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)]">
        <MetricCard
          label="Net retained fee revenue"
          value={fmtUsdMicros(fees.net_retained_fees_usd_micros)}
          note={`${fmtTao(fees.net_retained_fees_rao)} retained (${fmtTao(fees.buyback_obligation_rao)} buyback-burn)`}
          icon={CircleDollarSign}
          tone="acid"
        />
        <MetricCard
          label="Platform variable cost"
          value={fmtUsdMicros(vc.total_variable_cost_actual_microusd)}
          note={`Ledger ceiling ${fmtUsdMicros(vc.total_variable_cost_ledger_microusd)} · Miner-paid seed ${fmtUsdMicros(hosted.miner_paid_seed_cost_microusd)}`}
          icon={Layers}
          tone="cyan"
        />
        <MetricCard
          label="Variable profit"
          value={fmtSignedUsdMicros(vp.variable_profit_actual_usd_micros)}
          note={`Margin ${fmtBps(vp.variable_margin_actual_bps)} (ledger ${fmtBps(vp.variable_margin_ledger_bps)})`}
          icon={
            (vp.variable_profit_actual_usd_micros ?? 0) >= 0
              ? TrendingUp
              : TrendingDown
          }
          tone={(vp.variable_profit_actual_usd_micros ?? 0) >= 0 ? 'acid' : 'amber'}
        />
        <MetricCard
          label="Fully-loaded net profit"
          value={fmtSignedUsdMicros(np.net_profit_actual_usd_micros)}
          note={
            np.excludes_unconfigured_fixed_infra
              ? `Margin ${fmtBps(np.net_margin_actual_bps)} · excludes unconfigured fixed infra`
              : `Margin ${fmtBps(np.net_margin_actual_bps)} after ${fmtUsdMicros(fixed.prorated_window_usd_micros)} prorated infra`
          }
          icon={BarChart3}
          tone={
            np.excludes_unconfigured_fixed_infra
              ? 'amber'
              : (np.net_profit_actual_usd_micros ?? 0) >= 0
                ? 'acid'
                : 'amber'
          }
        />
        <MetricCard
          label="Deferred scoring liability"
          value={fmtUsdMicros(deferred.total_estimated_liability_microusd)}
          note={`${deferred.paid_unscored_agents_count} paid unscored agents · ${deferred.paid_unscored_generators_count} generators`}
          icon={Hourglass}
          tone={deferred.total_estimated_liability_microusd > 0 ? 'amber' : 'neutral'}
        />
        <MetricCard
          label="Pre vs post PoPI inference/day"
          value={inferenceDeltaText}
          note={
            delta.available && delta.pre_popi && delta.post_popi
              ? `${fmtUsdMicros(delta.pre_popi.daily_hosted_inference_actual_microusd)}/d → ${fmtUsdMicros(delta.post_popi.daily_hosted_inference_actual_microusd)}/d`
              : 'Waiting for PoPI enforce transition history'
          }
          icon={TrendingDown}
          tone={
            delta.available &&
            (delta.daily_hosted_inference_actual_pct_change ?? 0) < 0
              ? 'acid'
              : 'neutral'
          }
        />
      </section>

      {/* Fee Revenue + Pre vs Post PoPI */}
      <div className="grid gap-6 lg:grid-cols-2">
        <section className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)]">
          <div className="border-b border-[var(--line)] px-5 py-4">
            <h2 className="text-sm font-semibold">Exact on-chain fee revenue</h2>
            <p className="mt-1 text-xs text-[var(--muted)]">
              Agent uploads, generator uploads, and fresh admitted readmissions net of buyback-and-burn obligation.
            </p>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-[var(--panel-soft)] text-[var(--muted)]">
                <tr>
                  <th className="px-5 py-2.5 font-medium">Source</th>
                  <th className="px-5 py-2.5 text-right font-medium">Count</th>
                  <th className="px-5 py-2.5 text-right font-medium">TAO</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--line)] text-[var(--muted-strong)]">
                <tr>
                  <td className="px-5 py-2.5 text-white">Agent submission fees</td>
                  <td className="px-5 py-2.5 text-right tabular-nums">{fees.agent_uploads_count}</td>
                  <td className="px-5 py-2.5 text-right font-mono tabular-nums">{fmtTao(fees.agent_uploads_rao, 6)}</td>
                </tr>
                <tr>
                  <td className="px-5 py-2.5 text-white">Generator submission fees</td>
                  <td className="px-5 py-2.5 text-right tabular-nums">{fees.generator_uploads_count}</td>
                  <td className="px-5 py-2.5 text-right font-mono tabular-nums">{fmtTao(fees.generator_uploads_rao, 6)}</td>
                </tr>
                <tr>
                  <td className="px-5 py-2.5 text-white">Fresh readmission fees</td>
                  <td className="px-5 py-2.5 text-right tabular-nums">{fees.readmissions_count}</td>
                  <td className="px-5 py-2.5 text-right font-mono tabular-nums">{fmtTao(fees.readmissions_rao, 6)}</td>
                </tr>
                <tr className="bg-white/[0.02]">
                  <td className="px-5 py-2.5 font-medium text-white">Gross fees</td>
                  <td className="px-5 py-2.5 text-right tabular-nums">
                    {fees.agent_uploads_count + fees.generator_uploads_count + fees.readmissions_count + fees.other_count}
                  </td>
                  <td className="px-5 py-2.5 text-right font-mono font-medium tabular-nums text-white">
                    {fmtTao(fees.total_fees_rao, 6)} ({fmtUsdMicros(fees.total_fees_usd_micros)})
                  </td>
                </tr>
                <tr>
                  <td className="px-5 py-2.5 text-[var(--amber)]">Less: buyback &amp; burn obligation</td>
                  <td className="px-5 py-2.5 text-right">—</td>
                  <td className="px-5 py-2.5 text-right font-mono tabular-nums text-[var(--amber)]">
                    -{fmtTao(fees.buyback_obligation_rao, 6)} ({fmtUsdMicros(fees.buyback_obligation_usd_micros)})
                  </td>
                </tr>
                <tr className="bg-[var(--acid-dim)]/40">
                  <td className="px-5 py-2.5 font-semibold text-[var(--acid)]">Net retained fee revenue</td>
                  <td className="px-5 py-2.5 text-right">—</td>
                  <td className="px-5 py-2.5 text-right font-mono font-semibold tabular-nums text-[var(--acid)]">
                    {fmtTao(fees.net_retained_fees_rao, 6)} ({fmtUsdMicros(fees.net_retained_fees_usd_micros)})
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)]">
          <div className="border-b border-[var(--line)] px-5 py-4">
            <h2 className="text-sm font-semibold">Pre-PoPI vs Post-PoPI daily run-rates</h2>
            <p className="mt-1 text-xs text-[var(--muted)]">
              Equal-duration comparison anchored at PoPI enforce transition ({fmtDate(snapshot.popi_enforced_at)}).
            </p>
          </div>
          {delta.available && delta.pre_popi && delta.post_popi ? (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="bg-[var(--panel-soft)] text-[var(--muted)]">
                  <tr>
                    <th className="px-5 py-2.5 font-medium">Metric / day</th>
                    <th className="px-5 py-2.5 text-right font-medium">Pre-PoPI</th>
                    <th className="px-5 py-2.5 text-right font-medium">Post-PoPI</th>
                    <th className="px-5 py-2.5 text-right font-medium">Delta</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--line)] text-[var(--muted-strong)]">
                  <tr>
                    <td className="px-5 py-2.5 text-white">Gross fees / day</td>
                    <td className="px-5 py-2.5 text-right font-mono tabular-nums">
                      {fmtTao(delta.pre_popi.daily_fees_rao, 4)}
                    </td>
                    <td className="px-5 py-2.5 text-right font-mono tabular-nums">
                      {fmtTao(delta.post_popi.daily_fees_rao, 4)}
                    </td>
                    <td className="px-5 py-2.5 text-right font-mono tabular-nums">
                      {fmtPctChange(delta.daily_fees_pct_change)}
                    </td>
                  </tr>
                  <tr>
                    <td className="px-5 py-2.5 text-white">Hosted inference actual / day</td>
                    <td className="px-5 py-2.5 text-right tabular-nums">
                      {fmtUsdMicros(delta.pre_popi.daily_hosted_inference_actual_microusd)}
                    </td>
                    <td className="px-5 py-2.5 text-right tabular-nums">
                      {fmtUsdMicros(delta.post_popi.daily_hosted_inference_actual_microusd)}
                    </td>
                    <td className="px-5 py-2.5 text-right font-mono tabular-nums text-[var(--acid)]">
                      {fmtPctChange(delta.daily_hosted_inference_actual_pct_change)}
                    </td>
                  </tr>
                  <tr>
                    <td className="px-5 py-2.5 text-white">Hosted inference ledger / day</td>
                    <td className="px-5 py-2.5 text-right tabular-nums">
                      {fmtUsdMicros(delta.pre_popi.daily_hosted_inference_ledger_microusd)}
                    </td>
                    <td className="px-5 py-2.5 text-right tabular-nums">
                      {fmtUsdMicros(delta.post_popi.daily_hosted_inference_ledger_microusd)}
                    </td>
                    <td className="px-5 py-2.5 text-right font-mono tabular-nums">
                      {fmtPctChange(delta.daily_hosted_inference_ledger_pct_change)}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          ) : (
            <p className="px-5 py-8 text-xs text-[var(--muted)]">
              Pre- vs post-PoPI run-rate comparison becomes available once PoPI has entered enforce mode.
            </p>
          )}
          <div className="border-t border-[var(--line)] bg-[var(--panel-soft)] px-5 py-3 text-[11px] text-[var(--muted)]">
            <strong className="text-[var(--muted-strong)]">Deferred liability basis:</strong> {deferred.basis_note}
          </div>
        </section>
      </div>

      {/* 4-Lane Hosted Inference Cost Meter */}
      <section className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)]">
        <div className="flex flex-col gap-2 border-b border-[var(--line)] px-5 py-4 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <h2 className="text-sm font-semibold">Hosted inference 4-lane cost meter</h2>
            <p className="mt-1 text-xs text-[var(--muted)]">
              Complete metered spend across chat, embedding, decision, and seed_chat (platform-paid vs miner-paid Ditto
              balance).
            </p>
          </div>
          <p className="text-xs text-[var(--muted-strong)]">
            {hosted.grants_count.toLocaleString()} grants · Platform actual{' '}
            <strong className="text-white">{fmtUsdMicros(hosted.platform_actual_cost_microusd)}</strong>
          </p>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[40rem] text-left text-xs">
            <thead className="bg-[var(--panel-soft)] text-[var(--muted)]">
              <tr>
                <th className="px-5 py-2.5 font-medium">Lane</th>
                <th className="px-5 py-2.5 text-right font-medium">Calls</th>
                <th className="px-5 py-2.5 text-right font-medium">Tokens</th>
                <th className="px-5 py-2.5 text-right font-medium">Cost (USD)</th>
                <th className="px-5 py-2.5 text-right font-medium">Payer</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--line)] text-[var(--muted-strong)]">
              <tr>
                <td className="px-5 py-2.5 font-medium text-white">Chat</td>
                <td className="px-5 py-2.5 text-right tabular-nums">{hosted.chat_calls.toLocaleString()}</td>
                <td className="px-5 py-2.5 text-right tabular-nums">
                  {(hosted.chat_prompt_tokens + hosted.chat_completion_tokens).toLocaleString()}
                </td>
                <td className="px-5 py-2.5 text-right font-mono tabular-nums">
                  {fmtUsdMicros(hosted.chat_cost_microusd, 4)}
                </td>
                <td className="px-5 py-2.5 text-right">Platform</td>
              </tr>
              <tr>
                <td className="px-5 py-2.5 font-medium text-white">Embedding</td>
                <td className="px-5 py-2.5 text-right tabular-nums">{hosted.embedding_calls.toLocaleString()}</td>
                <td className="px-5 py-2.5 text-right tabular-nums">{hosted.embedding_tokens.toLocaleString()}</td>
                <td className="px-5 py-2.5 text-right font-mono tabular-nums">
                  {fmtUsdMicros(hosted.embedding_cost_microusd, 4)}
                </td>
                <td className="px-5 py-2.5 text-right">Platform</td>
              </tr>
              <tr>
                <td className="px-5 py-2.5 font-medium text-white">Decision</td>
                <td className="px-5 py-2.5 text-right tabular-nums">{hosted.decision_calls.toLocaleString()}</td>
                <td className="px-5 py-2.5 text-right tabular-nums">{hosted.decision_tokens.toLocaleString()}</td>
                <td className="px-5 py-2.5 text-right font-mono tabular-nums">
                  {fmtUsdMicros(hosted.decision_cost_microusd, 4)}
                </td>
                <td className="px-5 py-2.5 text-right">Platform</td>
              </tr>
              <tr>
                <td className="px-5 py-2.5 font-medium text-white">Seed chat (platform-paid)</td>
                <td className="px-5 py-2.5 text-right tabular-nums">
                  {hosted.seed_chat_platform_calls.toLocaleString()}
                </td>
                <td className="px-5 py-2.5 text-right tabular-nums">
                  {hosted.seed_chat_platform_tokens.toLocaleString()}
                </td>
                <td className="px-5 py-2.5 text-right font-mono tabular-nums">
                  {fmtUsdMicros(hosted.seed_chat_platform_cost_microusd, 4)}
                </td>
                <td className="px-5 py-2.5 text-right">Platform</td>
              </tr>
              <tr className="text-[var(--muted)]">
                <td className="px-5 py-2.5">Seed chat (miner Ditto balance)</td>
                <td className="px-5 py-2.5 text-right tabular-nums">
                  {hosted.seed_chat_miner_paid_calls.toLocaleString()}
                </td>
                <td className="px-5 py-2.5 text-right tabular-nums">
                  {hosted.seed_chat_miner_paid_tokens.toLocaleString()}
                </td>
                <td className="px-5 py-2.5 text-right font-mono tabular-nums">
                  {fmtUsdMicros(hosted.seed_chat_miner_paid_cost_microusd, 4)}
                </td>
                <td className="px-5 py-2.5 text-right">Miner (excluded)</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      {/* PoPI Council LLM Metering & Cathedral Attestations */}
      <div className="grid gap-6 lg:grid-cols-2">
        <section className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)]">
          <div className="border-b border-[var(--line)] px-5 py-4">
            <h2 className="text-sm font-semibold">PoPI Council LLM metering</h2>
            <p className="mt-1 text-xs text-[var(--muted)]">
              {council.evaluations_count} evaluations · {council.metered_votes}/{council.total_votes} votes metered ·
              Cash spend <strong className="text-white">{fmtUsdMicros(council.cash_cost_microusd, 4)}</strong> (total
              notional {fmtUsdMicros(council.total_cost_microusd, 4)}).
            </p>
          </div>
          {council.by_billing_mode.length > 0 ? (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="bg-[var(--panel-soft)] text-[var(--muted)]">
                  <tr>
                    <th className="px-5 py-2.5 font-medium">Billing mode</th>
                    <th className="px-5 py-2.5 text-right font-medium">Votes (M/U)</th>
                    <th className="px-5 py-2.5 text-right font-medium">Tokens</th>
                    <th className="px-5 py-2.5 text-right font-medium">Cash USD</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--line)] text-[var(--muted-strong)]">
                  {council.by_billing_mode.map((row) => (
                    <tr key={row.billing_mode}>
                      <td className="px-5 py-2.5 font-mono text-white">{row.billing_mode}</td>
                      <td className="px-5 py-2.5 text-right tabular-nums">
                        {row.metered_votes}/{row.unmetered_votes}
                      </td>
                      <td className="px-5 py-2.5 text-right tabular-nums">
                        {(row.prompt_tokens + row.completion_tokens).toLocaleString()}
                      </td>
                      <td className="px-5 py-2.5 text-right font-mono tabular-nums">
                        {fmtUsdMicros(row.cash_cost_microusd, 4)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="px-5 py-6 text-xs text-[var(--muted)]">No council votes recorded in this window.</p>
          )}
        </section>

        <section className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)]">
          <div className="border-b border-[var(--line)] px-5 py-4">
            <h2 className="text-sm font-semibold">Council by model family &amp; Cathedral eval</h2>
            <p className="mt-1 text-xs text-[var(--muted)]">
              Cathedral bundles: {cathedral.accepted_bundles_count}/{cathedral.bundles_count} verified (
              {cathedral.unmetered_bundles_count} unmetered) · Cost{' '}
              <strong className="text-white">{fmtUsdMicros(cathedral.total_cost_microusd, 4)}</strong>.
            </p>
          </div>
          {council.by_model_family.length > 0 ? (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="bg-[var(--panel-soft)] text-[var(--muted)]">
                  <tr>
                    <th className="px-5 py-2.5 font-medium">Model family</th>
                    <th className="px-5 py-2.5 text-right font-medium">Votes</th>
                    <th className="px-5 py-2.5 text-right font-medium">Tokens</th>
                    <th className="px-5 py-2.5 text-right font-medium">Cash USD</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--line)] text-[var(--muted-strong)]">
                  {council.by_model_family.map((row) => (
                    <tr key={row.model_family}>
                      <td className="px-5 py-2.5 font-mono text-white">{row.model_family}</td>
                      <td className="px-5 py-2.5 text-right tabular-nums">{row.votes}</td>
                      <td className="px-5 py-2.5 text-right tabular-nums">
                        {(row.prompt_tokens + row.completion_tokens).toLocaleString()}
                      </td>
                      <td className="px-5 py-2.5 text-right font-mono tabular-nums">
                        {fmtUsdMicros(row.cash_cost_microusd, 4)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="px-5 py-6 text-xs text-[var(--muted)]">No model-family council activity in this window.</p>
          )}
        </section>
      </div>

      {/* Fixed Infrastructure Cost Schedule (CAS-audited) */}
      <section className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)]">
        <div className="flex flex-col gap-3 border-b border-[var(--line)] px-5 py-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-start gap-3">
            <div className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-white/5 text-[var(--acid)]">
              <Server className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold">Fixed infrastructure cost schedule</h2>
              <p className="mt-1 text-xs text-[var(--muted)]">
                Revision #{infraSchedule.revision} ·{' '}
                {infraSchedule.configured ? 'Configured' : 'Unconfigured placeholder'} · Saved total{' '}
                <strong className="text-white">{fmtUsdMicros(infraSchedule.monthly_total_usd_micros)}/mo</strong>{' '}
                (prorated for window: {fmtUsdMicros(fixed.prorated_window_usd_micros)})
              </p>
            </div>
          </div>
          {!readOnly ? (
            <button
              type="button"
              onClick={addRow}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--line)] bg-white/[0.04] px-3 py-1.5 text-xs font-medium text-white hover:border-[var(--line-strong)]"
            >
              <Plus className="h-3.5 w-3.5" />
              Add infra item
            </button>
          ) : (
            <span className="rounded-full border border-[var(--line)] bg-white/[0.03] px-3 py-1 text-[11px] text-[var(--muted)]">
              Read-only access
            </span>
          )}
        </div>

        <div className="p-5">
          {rows.length === 0 ? (
            <p className="text-xs text-[var(--muted)]">
              No fixed infrastructure line items are configured. Add servers, database, screener, validator, or storage
              costs to compute fully-loaded net profit.
            </p>
          ) : (
            <div className="space-y-2.5">
              {rows.map((row, idx) => (
                <div
                  key={`${idx}-${row.key}`}
                  className="grid gap-2 rounded-lg border border-[var(--line)] bg-[var(--panel-soft)] p-3 md:grid-cols-[1fr_1.3fr_0.9fr_0.8fr_1.2fr_auto]"
                >
                  <input
                    aria-label={`Item ${idx + 1} key`}
                    disabled={readOnly}
                    placeholder="slug_key"
                    value={row.key}
                    onChange={(e) => updateRow(idx, 'key', e.target.value)}
                    className="rounded-md border border-[var(--line)] bg-[var(--panel)] px-2.5 py-1.5 font-mono text-xs text-white disabled:opacity-60"
                  />
                  <input
                    aria-label={`Item ${idx + 1} label`}
                    disabled={readOnly}
                    placeholder="Label (e.g. Hetzner screeners)"
                    value={row.label}
                    onChange={(e) => updateRow(idx, 'label', e.target.value)}
                    className="rounded-md border border-[var(--line)] bg-[var(--panel)] px-2.5 py-1.5 text-xs text-white disabled:opacity-60"
                  />
                  <select
                    aria-label={`Item ${idx + 1} category`}
                    disabled={readOnly}
                    value={row.category}
                    onChange={(e) =>
                      updateRow(idx, 'category', e.target.value as InfraCostItem['category'])
                    }
                    className="rounded-md border border-[var(--line)] bg-[var(--panel)] px-2.5 py-1.5 text-xs text-white disabled:opacity-60"
                  >
                    {INFRA_CATEGORIES.map((cat) => (
                      <option key={cat} value={cat}>
                        {cat}
                      </option>
                    ))}
                  </select>
                  <input
                    aria-label={`Item ${idx + 1} monthly USD`}
                    type="number"
                    step="0.01"
                    min="0"
                    disabled={readOnly}
                    value={row.monthlyUsd}
                    onChange={(e) => updateRow(idx, 'monthlyUsd', e.target.value)}
                    className="rounded-md border border-[var(--line)] bg-[var(--panel)] px-2.5 py-1.5 text-right font-mono text-xs text-white disabled:opacity-60"
                  />
                  <input
                    aria-label={`Item ${idx + 1} notes`}
                    disabled={readOnly}
                    placeholder="Notes (optional)"
                    value={row.notes}
                    onChange={(e) => updateRow(idx, 'notes', e.target.value)}
                    className="rounded-md border border-[var(--line)] bg-[var(--panel)] px-2.5 py-1.5 text-xs text-[var(--muted-strong)] disabled:opacity-60"
                  />
                  <div className="flex items-center justify-end gap-2">
                    <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--muted-strong)]">
                      <input
                        type="checkbox"
                        disabled={readOnly}
                        checked={row.active}
                        onChange={(e) => updateRow(idx, 'active', e.target.checked)}
                      />
                      Active
                    </label>
                    {!readOnly ? (
                      <button
                        type="button"
                        aria-label={`Remove ${row.label || row.key}`}
                        onClick={() => removeRow(idx)}
                        className="rounded-md p-1.5 text-[var(--muted)] hover:bg-[var(--red-dim)] hover:text-[var(--red)]"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    ) : null}
                  </div>
                </div>
              ))}
            </div>
          )}

          {!readOnly ? (
            <div className="mt-4 space-y-3 border-t border-[var(--line)] pt-4">
              <div className="flex flex-wrap items-center justify-between gap-3 text-xs">
                <label className="inline-flex items-center gap-2 text-[var(--muted-strong)]">
                  <input
                    type="checkbox"
                    checked={configured}
                    onChange={(e) => setConfigured(e.target.checked)}
                  />
                  Mark fixed infrastructure schedule as configured
                </label>
                <span className="text-[var(--muted)]">
                  Draft active total:{' '}
                  <strong className="font-mono text-white">{fmtUsdMicros(draftMonthlyMicros)}/mo</strong>
                </span>
              </div>

              <div className="grid gap-3 md:grid-cols-[1.5fr_1fr_auto]">
                <input
                  aria-label="Infra change reason"
                  placeholder="Audit reason (min 8 chars)"
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  className="rounded-lg border border-[var(--line)] bg-[var(--panel-soft)] px-3 py-2 text-xs text-white placeholder:text-[var(--muted)]"
                />
                <input
                  aria-label="Infra change confirmation"
                  placeholder={`Type ${INFRA_COST_CONFIRMATION}`}
                  value={confirmation}
                  onChange={(e) => setConfirmation(e.target.value)}
                  className="rounded-lg border border-[var(--line)] bg-[var(--panel-soft)] px-3 py-2 font-mono text-xs text-white placeholder:text-[var(--muted)]"
                />
                <button
                  type="button"
                  disabled={!canSaveInfra}
                  onClick={() => void handleSaveInfra()}
                  className="rounded-lg bg-[var(--acid)] px-4 py-2 text-xs font-semibold text-black transition-opacity disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {savingInfra ? 'Saving…' : 'Save infra schedule'}
                </button>
              </div>
            </div>
          ) : null}

          {infraError ? (
            <p className="mt-3 rounded-lg border border-[var(--red)]/30 bg-[var(--red-dim)] px-3 py-2 text-xs text-[var(--red)]">
              {infraError}
            </p>
          ) : null}
          {infraSuccess ? (
            <p className="mt-3 flex items-center gap-2 rounded-lg border border-[var(--acid)]/30 bg-[var(--acid-dim)] px-3 py-2 text-xs text-[var(--acid)]">
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
              {infraSuccess}
            </p>
          ) : null}

          {infraSchedule.recent_revisions.length > 0 ? (
            <div className="mt-5 border-t border-[var(--line)] pt-4">
              <h3 className="text-xs font-semibold text-[var(--muted-strong)]">Recent schedule revisions</h3>
              <ul className="mt-2 space-y-1.5 text-[11px] text-[var(--muted)]">
                {infraSchedule.recent_revisions.slice(0, 5).map((rev) => (
                  <li key={rev.revision} className="flex flex-wrap items-center justify-between gap-2">
                    <span>
                      <strong className="font-mono text-white">rev {rev.revision}</strong> ·{' '}
                      {fmtUsdMicros(rev.monthly_total_usd_micros)}/mo ({rev.item_count} items) · {rev.reason}
                    </span>
                    <span className="font-mono">
                      {rev.actor} · {fmtDate(rev.created_at)}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      </section>
    </div>
  )
}
