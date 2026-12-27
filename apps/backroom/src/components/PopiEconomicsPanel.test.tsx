// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  INFRA_COST_CONFIRMATION,
  type PopiEconomicsSnapshot,
  type Sn118InfraCostScheduleView,
} from '../lib/popi.schemas'
import { PopiEconomicsPanel } from './PopiEconomicsPanel'

const getPopiEconomicsMock = vi.fn()
const updateSn118InfraCostsMock = vi.fn()

vi.mock('@tanstack/react-start', () => ({ useServerFn: (value: unknown) => value }))
vi.mock('../server/admin.functions', () => ({
  getPopiEconomics: (input: unknown) => getPopiEconomicsMock(input),
  updateSn118InfraCosts: (input: unknown) => updateSn118InfraCostsMock(input),
}))

const baseSnapshot: PopiEconomicsSnapshot = {
  window: 'since_popi_enforce',
  window_start: '2026-12-20T00:00:00Z',
  window_end: '2026-12-23T00:00:00Z',
  window_hours: 72,
  popi_enforced_at: '2026-12-20T00:00:00Z',
  tao_usd: 400,
  tao_usd_source: 'live_spot',
  tao_usd_observed_at: '2026-12-23T00:00:00Z',
  fee_revenue: {
    total_fees_rao: 2_000_000_000,
    total_fees_tao: 2,
    total_fees_usd_micros: 800_000_000,
    agent_uploads_count: 10,
    agent_uploads_rao: 1_500_000_000,
    generator_uploads_count: 2,
    generator_uploads_rao: 400_000_000,
    readmissions_count: 1,
    readmissions_rao: 100_000_000,
    other_count: 0,
    other_rao: 0,
    buyback_obligation_rao: 400_000_000,
    buyback_obligation_usd_micros: 160_000_000,
    net_retained_fees_rao: 1_600_000_000,
    net_retained_fees_tao: 1.6,
    net_retained_fees_usd_micros: 640_000_000,
  },
  variable_costs: {
    hosted_inference: {
      grants_count: 12,
      chat_calls: 100,
      chat_prompt_tokens: 10000,
      chat_completion_tokens: 5000,
      chat_cost_microusd: 50_000_000,
      embedding_calls: 20,
      embedding_tokens: 4000,
      embedding_cost_microusd: 2_000_000,
      decision_calls: 10,
      decision_tokens: 2000,
      decision_cost_microusd: 3_000_000,
      seed_chat_platform_calls: 5,
      seed_chat_platform_tokens: 1000,
      seed_chat_platform_cost_microusd: 5_000_000,
      seed_chat_miner_paid_calls: 4,
      seed_chat_miner_paid_tokens: 800,
      seed_chat_miner_paid_cost_microusd: 4_000_000,
      platform_actual_cost_microusd: 60_000_000,
      miner_paid_seed_cost_microusd: 4_000_000,
      ledger_cost_microusd: 65_000_000,
      by_purpose: [],
    },
    council_llm: {
      evaluations_count: 3,
      total_votes: 9,
      metered_votes: 6,
      unmetered_votes: 3,
      prompt_tokens: 25000,
      completion_tokens: 4000,
      reasoning_tokens: 1000,
      total_cost_microusd: 1_200_000,
      cash_cost_microusd: 1_200_000,
      by_billing_mode: [
        {
          billing_mode: 'manual_local',
          votes: 3,
          metered_votes: 3,
          unmetered_votes: 0,
          prompt_tokens: 10000,
          completion_tokens: 1000,
          reasoning_tokens: 0,
          total_cost_microusd: 0,
          cash_cost_microusd: 0,
        },
      ],
      by_model_family: [
        {
          model_family: 'openai',
          votes: 3,
          metered_votes: 3,
          unmetered_votes: 0,
          prompt_tokens: 10000,
          completion_tokens: 1000,
          reasoning_tokens: 0,
          total_cost_microusd: 0,
          cash_cost_microusd: 0,
        },
      ],
    },
    cathedral_eval: {
      bundles_count: 2,
      accepted_bundles_count: 2,
      unmetered_bundles_count: 0,
      total_cost_microusd: 800_000,
    },
    total_variable_cost_actual_microusd: 62_000_000,
    total_variable_cost_ledger_microusd: 67_000_000,
  },
  variable_profit: {
    variable_profit_actual_usd_micros: 578_000_000,
    variable_margin_actual_bps: 9031,
    variable_profit_ledger_usd_micros: 573_000_000,
    variable_margin_ledger_bps: 8953,
  },
  fixed_infra: {
    revision: 0,
    configured: false,
    monthly_total_usd_micros: 0,
    prorated_window_usd_micros: 0,
    items: [],
  },
  net_profit: {
    excludes_unconfigured_fixed_infra: true,
    net_profit_actual_usd_micros: 578_000_000,
    net_margin_actual_bps: 9031,
    net_profit_ledger_usd_micros: 573_000_000,
    net_margin_ledger_bps: 8953,
  },
  deferred_liability: {
    paid_unscored_agents_count: 2,
    paid_unscored_generators_count: 1,
    agent_median_cost_microusd: 5_000_000,
    generator_median_cost_microusd: 2_000_000,
    estimated_agent_liability_microusd: 10_000_000,
    estimated_generator_liability_microusd: 2_000_000,
    total_estimated_liability_microusd: 12_000_000,
    basis_note: 'Trailing 14d median completed grant cost.',
  },
  pre_vs_post_popi: {
    available: true,
    pre_popi: {
      window_start: '2026-12-17T00:00:00Z',
      window_end: '2026-12-20T00:00:00Z',
      window_hours: 72,
      daily_fees_rao: 1_000_000_000,
      daily_fees_usd_micros: 400_000_000,
      daily_hosted_inference_actual_microusd: 100_000_000,
      daily_hosted_inference_ledger_microusd: 110_000_000,
    },
    post_popi: {
      window_start: '2026-12-20T00:00:00Z',
      window_end: '2026-12-23T00:00:00Z',
      window_hours: 72,
      daily_fees_rao: 666_666_667,
      daily_fees_usd_micros: 266_666_667,
      daily_hosted_inference_actual_microusd: 20_000_000,
      daily_hosted_inference_ledger_microusd: 21_666_667,
    },
    daily_fees_pct_change: -33.3,
    daily_hosted_inference_actual_pct_change: -80.0,
    daily_hosted_inference_ledger_pct_change: -80.3,
  },
  popi_context: {
    mode: 'enforce',
    effective_burn_bps: 4000,
    active_agent_receipts: 3,
    active_generator_receipts: 1,
    active_security_receipts: 0,
    gate_slice_active_submissions: 5,
    council_loop_enabled: false,
  },
}

const baseInfra: Sn118InfraCostScheduleView = {
  revision: 0,
  configured: false,
  monthly_total_usd_micros: 0,
  items: [],
  updated_by: null,
  updated_at: null,
  confirmation_hint: INFRA_COST_CONFIRMATION,
  recent_revisions: [],
}

describe('PopiEconomicsPanel', () => {
  afterEach(cleanup)

  beforeEach(() => {
    getPopiEconomicsMock.mockReset().mockResolvedValue(baseSnapshot)
    updateSn118InfraCostsMock.mockReset().mockResolvedValue({
      ...baseInfra,
      revision: 1,
      configured: true,
      monthly_total_usd_micros: 500_000_000,
      items: [
        {
          key: 'hetzner_screeners',
          label: 'Hetzner screeners',
          category: 'screener',
          monthly_usd_micros: 500_000_000,
          notes: null,
          active: true,
        },
      ],
    })
  })

  it('surfaces unconfigured fixed infra and unmetered council vote warnings alongside KPIs', () => {
    render(
      <PopiEconomicsPanel
        initialSnapshot={baseSnapshot}
        initialInfraCosts={baseInfra}
        readOnly={true}
      />,
    )

    expect(screen.getByText(/Fixed infrastructure schedule is not configured yet/)).toBeTruthy()
    expect(screen.getByText(/3 unmetered PoPI council votes in window/)).toBeTruthy()
    expect(screen.getByText('$640.00')).toBeTruthy()
    expect(screen.getByText('$62.00')).toBeTruthy()
    expect(screen.getByText('Disabled (desktop/manual)')).toBeTruthy()
    expect(screen.getByText('Read-only access')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Save infra schedule' })).toBeNull()
  })

  it('switches windows and saves CAS-confirmed fixed infrastructure schedule', async () => {
    render(
      <PopiEconomicsPanel
        initialSnapshot={baseSnapshot}
        initialInfraCosts={baseInfra}
        readOnly={false}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: '24h' }))
    await waitFor(() =>
      expect(getPopiEconomicsMock).toHaveBeenCalledWith({
        data: { window: '24h' },
      }),
    )

    fireEvent.click(screen.getByRole('button', { name: /Add infra item/ }))
    fireEvent.change(screen.getByLabelText('Item 1 key'), {
      target: { value: 'hetzner_screeners' },
    })
    fireEvent.change(screen.getByLabelText('Item 1 label'), {
      target: { value: 'Hetzner screeners' },
    })
    fireEvent.change(screen.getByLabelText('Item 1 category'), {
      target: { value: 'screener' },
    })
    fireEvent.change(screen.getByLabelText('Item 1 monthly USD'), {
      target: { value: '500' },
    })

    const saveBtn = screen.getByRole('button', { name: 'Save infra schedule' })
    expect((saveBtn as HTMLButtonElement).disabled).toBe(true)

    fireEvent.change(screen.getByLabelText('Infra change reason'), {
      target: { value: 'Initial Hetzner screener monthly baseline' },
    })
    fireEvent.change(screen.getByLabelText('Infra change confirmation'), {
      target: { value: INFRA_COST_CONFIRMATION },
    })
    fireEvent.click(saveBtn)

    await waitFor(() => expect(updateSn118InfraCostsMock).toHaveBeenCalledTimes(1))
    expect(updateSn118InfraCostsMock).toHaveBeenCalledWith({
      data: {
        expectedRevision: 0,
        items: [
          {
            key: 'hetzner_screeners',
            label: 'Hetzner screeners',
            category: 'screener',
            monthly_usd_micros: 500_000_000,
            notes: null,
            active: true,
          },
        ],
        configured: true,
        reason: 'Initial Hetzner screener monthly baseline',
        confirmation: INFRA_COST_CONFIRMATION,
      },
    })
  })

  it('rejects blank monthly USD while allowing explicit 0', () => {
    render(
      <PopiEconomicsPanel
        initialSnapshot={baseSnapshot}
        initialInfraCosts={baseInfra}
        readOnly={false}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Add infra item/ }))
    fireEvent.change(screen.getByLabelText('Item 1 key'), {
      target: { value: 'hetzner_screeners' },
    })
    fireEvent.change(screen.getByLabelText('Item 1 label'), {
      target: { value: 'Hetzner screeners' },
    })
    fireEvent.change(screen.getByLabelText('Infra change reason'), {
      target: { value: 'Validate blank vs explicit zero cost' },
    })
    fireEvent.change(screen.getByLabelText('Infra change confirmation'), {
      target: { value: INFRA_COST_CONFIRMATION },
    })

    const saveBtn = screen.getByRole('button', { name: 'Save infra schedule' }) as HTMLButtonElement
    fireEvent.change(screen.getByLabelText('Item 1 monthly USD'), {
      target: { value: '   ' },
    })
    expect(saveBtn.disabled).toBe(true)

    fireEvent.change(screen.getByLabelText('Item 1 monthly USD'), {
      target: { value: '0' },
    })
    expect(saveBtn.disabled).toBe(false)
  })

  it('ignores stale overlapping window responses during infra save refresh', async () => {
    let resolveSlow!: (value: PopiEconomicsSnapshot) => void
    let resolveFast!: (value: PopiEconomicsSnapshot) => void
    const slowPromise = new Promise<PopiEconomicsSnapshot>((resolve) => {
      resolveSlow = resolve
    })
    const fastPromise = new Promise<PopiEconomicsSnapshot>((resolve) => {
      resolveFast = resolve
    })

    getPopiEconomicsMock
      .mockReturnValueOnce(slowPromise)
      .mockReturnValueOnce(fastPromise)

    render(
      <PopiEconomicsPanel
        initialSnapshot={baseSnapshot}
        initialInfraCosts={baseInfra}
        readOnly={false}
      />,
    )

    // Trigger an in-flight window refresh that will resolve late
    fireEvent.click(screen.getByRole('button', { name: '24h' }))

    // Save fixed infra schedule while the 24h refresh is still pending
    fireEvent.click(screen.getByRole('button', { name: /Add infra item/ }))
    fireEvent.change(screen.getByLabelText('Item 1 key'), {
      target: { value: 'hetzner_screeners' },
    })
    fireEvent.change(screen.getByLabelText('Item 1 label'), {
      target: { value: 'Hetzner screeners' },
    })
    fireEvent.change(screen.getByLabelText('Item 1 monthly USD'), {
      target: { value: '500' },
    })
    fireEvent.change(screen.getByLabelText('Infra change reason'), {
      target: { value: 'Trigger overlapping save refresh' },
    })
    fireEvent.change(screen.getByLabelText('Infra change confirmation'), {
      target: { value: INFRA_COST_CONFIRMATION },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Save infra schedule' }))

    await waitFor(() => expect(getPopiEconomicsMock).toHaveBeenCalledTimes(2))

    resolveFast({
      ...baseSnapshot,
      window: 'since_popi_enforce',
      fee_revenue: {
        ...baseSnapshot.fee_revenue,
        net_retained_fees_usd_micros: 999_000_000,
      },
    })
    await waitFor(() => expect(screen.getByText('$999.00')).toBeTruthy())

    resolveSlow({
      ...baseSnapshot,
      window: '24h',
      fee_revenue: {
        ...baseSnapshot.fee_revenue,
        net_retained_fees_usd_micros: 111_000_000,
      },
    })
    await new Promise((r) => setTimeout(r, 20))
    expect(screen.getByText('$999.00')).toBeTruthy()
    expect(screen.queryByText('$111.00')).toBeNull()
  })

  it('generates a unique infra key when adding a row after removing an earlier row', () => {
    render(
      <PopiEconomicsPanel
        initialSnapshot={baseSnapshot}
        initialInfraCosts={baseInfra}
        readOnly={false}
      />,
    )

    const addBtn = screen.getByRole('button', { name: /Add infra item/ })
    fireEvent.click(addBtn)
    fireEvent.click(addBtn)

    expect((screen.getByLabelText('Item 1 key') as HTMLInputElement).value).toBe('infra_item_1')
    expect((screen.getByLabelText('Item 2 key') as HTMLInputElement).value).toBe('infra_item_2')

    fireEvent.click(screen.getByRole('button', { name: 'Remove infra_item_1' }))
    fireEvent.click(addBtn)

    const key1 = (screen.getByLabelText('Item 1 key') as HTMLInputElement).value
    const key2 = (screen.getByLabelText('Item 2 key') as HTMLInputElement).value
    expect(key1).toBe('infra_item_2')
    expect(key2).toBe('infra_item_3')
    expect(key1).not.toBe(key2)

    fireEvent.change(screen.getByLabelText('Item 1 label'), {
      target: { value: 'Screeners' },
    })
    fireEvent.change(screen.getByLabelText('Item 2 label'), {
      target: { value: 'Validators' },
    })
    fireEvent.change(screen.getByLabelText('Infra change reason'), {
      target: { value: 'Confirm unique keys after row removal' },
    })
    fireEvent.change(screen.getByLabelText('Infra change confirmation'), {
      target: { value: INFRA_COST_CONFIRMATION },
    })
    const saveBtn = screen.getByRole('button', { name: 'Save infra schedule' }) as HTMLButtonElement
    expect(saveBtn.disabled).toBe(false)
  })

  it('rejects invalid non-empty TAO/USD overrides without refreshing at live spot, while allowing valid overrides and blank input', async () => {
    render(
      <PopiEconomicsPanel
        initialSnapshot={baseSnapshot}
        initialInfraCosts={baseInfra}
        readOnly={false}
      />,
    )

    const overrideInput = screen.getByLabelText('TAO/USD override')

    // Zero or negative non-empty override stops refresh and displays error
    fireEvent.change(overrideInput, { target: { value: '0' } })
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
    expect(getPopiEconomicsMock).not.toHaveBeenCalled()
    expect(
      screen.getByText(/TAO\/USD override must be a positive number/),
    ).toBeTruthy()

    fireEvent.change(overrideInput, { target: { value: '-25' } })
    fireEvent.click(screen.getByRole('button', { name: '24h' }))
    expect(getPopiEconomicsMock).not.toHaveBeenCalled()

    // Post-save refresh also respects invalid override instead of silently falling back
    fireEvent.click(screen.getByRole('button', { name: /Add infra item/ }))
    fireEvent.change(screen.getByLabelText('Item 1 key'), {
      target: { value: 'hetzner_screeners' },
    })
    fireEvent.change(screen.getByLabelText('Item 1 label'), {
      target: { value: 'Hetzner screeners' },
    })
    fireEvent.change(screen.getByLabelText('Item 1 monthly USD'), {
      target: { value: '500' },
    })
    fireEvent.change(screen.getByLabelText('Infra change reason'), {
      target: { value: 'Verify post-save respects invalid override' },
    })
    fireEvent.change(screen.getByLabelText('Infra change confirmation'), {
      target: { value: INFRA_COST_CONFIRMATION },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Save infra schedule' }))
    await waitFor(() => expect(updateSn118InfraCostsMock).toHaveBeenCalledTimes(1))
    expect(getPopiEconomicsMock).not.toHaveBeenCalled()

    // Valid positive override succeeds and passes tao_usd
    fireEvent.change(overrideInput, { target: { value: '425.5' } })
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
    await waitFor(() =>
      expect(getPopiEconomicsMock).toHaveBeenCalledWith({
        data: { window: 'since_popi_enforce', tao_usd: 425.5 },
      }),
    )

    // Blank override succeeds and omits tao_usd (live spot)
    fireEvent.change(overrideInput, { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: '7d' }))
    await waitFor(() =>
      expect(getPopiEconomicsMock).toHaveBeenLastCalledWith({
        data: { window: '7d' },
      }),
    )
  })
})
